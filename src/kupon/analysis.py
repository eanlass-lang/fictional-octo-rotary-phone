"""Günün maçlarını toplar, modeli kurar, oran/sakat bilgisiyle seçim adayları üretir."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

from .api_football import ApiFootball, BudgetExceeded
from .model import DixonColes, Match, market_probs

FINISHED = {"FT", "AET", "PEN"}
NOT_STARTED = {"NS", "TBD"}

# API-Football bahis ID'leri -> bizim seçim adlarımız
BET_MAP = {
    1: {"Home": "1", "Draw": "X", "Away": "2"},           # Match Winner
    5: {"Over 2.5": "Ü2.5", "Under 2.5": "A2.5"},          # Goals Over/Under
    8: {"Yes": "KG Var", "No": "KG Yok"},                  # Both Teams Score
}
MARKET_GROUPS = {"1X2": ["1", "X", "2"], "OU25": ["Ü2.5", "A2.5"], "BTTS": ["KG Var", "KG Yok"]}


@dataclass
class Pick:
    fixture_id: int
    kickoff: str
    league: str
    home: str
    away: str
    selection: str
    market: str
    odds: float
    model_prob: float | None
    market_prob: float
    prob: float
    edge: float
    xg_home: float | None = None
    xg_away: float | None = None
    missing_home: list[str] = field(default_factory=list)
    missing_away: list[str] = field(default_factory=list)
    commentary: str = ""

    def to_dict(self):
        return asdict(self)


# ----------------------------------------------------------------------
def build_history(api: ApiFootball, leagues: list[dict], refresh_days: float) -> list[Match]:
    now = datetime.now(timezone.utc)
    matches: list[Match] = []
    for lg in leagues:
        for season in (lg["season"], lg["season"] - 1):  # önceki sezon da (zaman ağırlıklı)
            try:
                fx = api.league_season_fixtures(lg["id"], season,
                                                refresh_days if season == lg["season"] else 60)
            except BudgetExceeded:
                print(f"  ! bütçe: {lg['name']} {season} geçmişi atlandı")
                continue
            for f in fx:
                if f["fixture"]["status"]["short"] not in FINISHED:
                    continue
                g = f["goals"]
                if g["home"] is None:
                    continue
                kickoff = datetime.fromisoformat(f["fixture"]["date"])
                matches.append(Match(
                    home=f["teams"]["home"]["id"], away=f["teams"]["away"]["id"],
                    hg=int(g["home"]), ag=int(g["away"]),
                    days_ago=max((now - kickoff).total_seconds() / 86400, 0),
                ))
    return matches


def parse_odds(odds_items: list) -> dict[int, dict[str, float]]:
    """Fikstür -> {seçim: medyan oran} (birden çok bahis şirketinin medyanı)."""
    out: dict[int, dict[str, list[float]]] = {}
    for item in odds_items:
        fid = item["fixture"]["id"]
        for bm in item.get("bookmakers", []):
            for bet in bm.get("bets", []):
                mapping = BET_MAP.get(bet["id"])
                if not mapping:
                    continue
                for v in bet["values"]:
                    sel = mapping.get(str(v["value"]))
                    if sel:
                        out.setdefault(fid, {}).setdefault(sel, []).append(float(v["odd"]))
    return {fid: {s: statistics.median(v) for s, v in sels.items()} for fid, sels in out.items()}


def devig(odds: dict[str, float]) -> dict[str, float]:
    """Oranlardan bahis şirketi marjı arındırılmış (adil) olasılıklar."""
    fair = {}
    for group in MARKET_GROUPS.values():
        if all(s in odds for s in group):
            inv = {s: 1 / odds[s] for s in group}
            total = sum(inv.values())
            fair.update({s: p / total for s, p in inv.items()})
    return fair


def parse_injuries(items: list) -> dict[int, dict[int, list[str]]]:
    """Fikstür -> takım -> eksik oyuncu listesi."""
    out: dict[int, dict[int, list[str]]] = {}
    for it in items:
        fid = it["fixture"]["id"]
        tid = it["team"]["id"]
        p = it["player"]
        tag = "" if p.get("type") == "Missing Fixture" else " (şüpheli)"
        out.setdefault(fid, {}).setdefault(tid, []).append(f"{p['name']} – {p.get('reason', '')}{tag}")
    return out


def injury_multiplier(missing: list[str], per_player: float, cap: float) -> float:
    weight = sum(0.5 if "(şüpheli)" in m else 1.0 for m in missing)
    return 1 - min(weight * per_player, cap)


# ----------------------------------------------------------------------
def analyse_day(api: ApiFootball, cfg: dict, day: str) -> list[Pick]:
    leagues = cfg["leagues"]
    league_ids = {lg["id"]: lg for lg in leagues}
    mcfg = cfg["model"]

    print(f"[1/4] {day} fikstürü alınıyor")
    fixtures = [f for f in api.fixtures_by_date(day, cfg["timezone"])
                if f["league"]["id"] in league_ids
                and f["fixture"]["status"]["short"] in NOT_STARTED]
    print(f"      takip edilen liglerde {len(fixtures)} maç")
    if not fixtures:
        return []
    active = sorted({f["league"]["id"] for f in fixtures})

    print(f"[2/4] oranlar ve sakat/cezalılar ({len(active)} lig)")
    odds_items, inj_items = [], []
    for lid in active:
        season = league_ids[lid]["season"]
        try:
            odds_items += api.get_all_pages("odds", {"league": lid, "season": season, "date": day},
                                            max_pages=cfg["api"]["max_odds_pages"], max_age_hours=3)
            inj_items += api.get("injuries", {"league": lid, "season": season, "date": day},
                                 max_age_hours=3)["response"]
        except BudgetExceeded as e:
            print(f"  ! {e}")
    odds = parse_odds(odds_items)
    injuries = parse_injuries(inj_items)

    print("[3/4] Dixon-Coles modeli kuruluyor")
    history = build_history(api, [league_ids[l] for l in active] +
                            [lg for lg in leagues if lg["id"] not in active and lg["id"] in (2, 3, 848)],
                            cfg["api"]["history_refresh_days"])
    model = DixonColes.fit(history, xi=mcfg["time_decay_xi"], min_matches=mcfg["min_matches_per_team"])
    print(f"      {len(history)} maç, {len(model.attack)} takım modellendi")

    print("[4/4] olasılıklar ve değer hesaplanıyor")
    picks: list[Pick] = []
    w = mcfg["market_weight"]
    for f in fixtures:
        fid = f["fixture"]["id"]
        fodds = odds.get(fid)
        if not fodds:
            continue
        fair = devig(fodds)
        h, a = f["teams"]["home"], f["teams"]["away"]
        miss = injuries.get(fid, {})
        mh, ma = miss.get(h["id"], []), miss.get(a["id"], [])

        model_p, xg = {}, (None, None)
        if model.knows(h["id"]) and model.knows(a["id"]):
            lh, la = model.expected_goals(
                h["id"], a["id"],
                home_att_mult=injury_multiplier(mh, mcfg["injury_penalty_per_player"], mcfg["injury_penalty_cap"]),
                away_att_mult=injury_multiplier(ma, mcfg["injury_penalty_per_player"], mcfg["injury_penalty_cap"]),
            )
            model_p = market_probs(model.score_matrix(lh, la))
            xg = (round(lh, 2), round(la, 2))

        for sel, o in fodds.items():
            if sel not in fair:
                continue
            mp = model_p.get(sel)
            prob = fair[sel] if mp is None else w * fair[sel] + (1 - w) * mp
            market = next(k for k, v in MARKET_GROUPS.items() if sel in v)
            picks.append(Pick(
                fixture_id=fid, kickoff=f["fixture"]["date"], league=f["league"]["name"],
                home=h["name"], away=a["name"], selection=sel, market=market, odds=round(o, 2),
                model_prob=None if mp is None else round(mp, 4), market_prob=round(fair[sel], 4),
                prob=round(prob, 4), edge=round(prob * o - 1, 4),
                xg_home=xg[0], xg_away=xg[1], missing_home=mh, missing_away=ma,
            ))
    return picks
