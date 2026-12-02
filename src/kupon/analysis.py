"""Canlı sistem: API-Football'dan günün verisini toplar ve karar motoruna verir."""
from __future__ import annotations

import statistics
from datetime import datetime, timezone

from .api_football import ApiFootball, BudgetExceeded
from .engine import Engine, FixtureIn, Pick, ResultIn, devig  # noqa: F401  (dışa aktarım)

FINISHED = {"FT", "AET", "PEN"}
NOT_STARTED = {"NS", "TBD"}

# API-Football bahis ID'leri -> bizim seçim adlarımız
BET_MAP = {
    1: {"Home": "1", "Draw": "X", "Away": "2"},           # Match Winner
    5: {"Over 2.5": "Ü2.5", "Under 2.5": "A2.5"},          # Goals Over/Under
    8: {"Yes": "KG Var", "No": "KG Yok"},                  # Both Teams Score
}


def build_history(api: ApiFootball, leagues: list[dict], refresh_days: float) -> list[ResultIn]:
    out: list[ResultIn] = []
    for lg in leagues:
        for season in (lg["season"], lg["season"] - 1):
            try:
                fx = api.league_season_fixtures(lg["id"], season,
                                                refresh_days if season == lg["season"] else 60)
            except BudgetExceeded:
                print(f"  ! bütçe: {lg['name']} {season} geçmişi atlandı")
                continue
            for f in fx:
                g = f["goals"]
                if f["fixture"]["status"]["short"] not in FINISHED or g["home"] is None:
                    continue
                out.append(ResultIn(
                    league=f["league"]["name"], home=f["teams"]["home"]["id"], away=f["teams"]["away"]["id"],
                    kickoff=datetime.fromisoformat(f["fixture"]["date"]), hg=int(g["home"]), ag=int(g["away"]),
                ))
    return out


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


def parse_injuries(items: list) -> dict[int, dict[int, list[str]]]:
    """Fikstür -> takım -> eksik oyuncu listesi."""
    out: dict[int, dict[int, list[str]]] = {}
    for it in items:
        p = it["player"]
        tag = "" if p.get("type") == "Missing Fixture" else " (şüpheli)"
        out.setdefault(it["fixture"]["id"], {}).setdefault(it["team"]["id"], []).append(
            f"{p['name']} – {p.get('reason', '')}{tag}")
    return out


def analyse_day(api: ApiFootball, cfg: dict, day: str, as_of: datetime | None = None) -> list[Pick]:
    as_of = as_of or datetime.now(timezone.utc)
    league_ids = {lg["id"]: lg for lg in cfg["leagues"]}

    print(f"[1/4] {day} fikstürü alınıyor")
    raw = [f for f in api.fixtures_by_date(day, cfg["timezone"])
           if f["league"]["id"] in league_ids and f["fixture"]["status"]["short"] in NOT_STARTED]
    print(f"      takip edilen liglerde {len(raw)} maç")
    if not raw:
        return []
    active = sorted({f["league"]["id"] for f in raw})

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

    print("[3/4] geçmiş sonuçlar")
    cups = [lg for lg in cfg["leagues"] if lg["id"] in (2, 3, 848) and lg["id"] not in active]
    history = build_history(api, [league_ids[l] for l in active] + cups, cfg["api"]["history_refresh_days"])
    print(f"      {len(history)} maç")

    print("[4/4] karar motoru çalışıyor")
    fixtures = [FixtureIn(
        fixture_id=f["fixture"]["id"], kickoff=datetime.fromisoformat(f["fixture"]["date"]),
        league=f["league"]["name"], home=f["teams"]["home"]["id"], away=f["teams"]["away"]["id"],
        home_name=f["teams"]["home"]["name"], away_name=f["teams"]["away"]["name"]) for f in raw]
    return Engine(cfg).generate_picks(as_of, fixtures, parse_odds(odds_items), history,
                                      parse_injuries(inj_items))
