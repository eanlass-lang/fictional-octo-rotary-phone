"""Kupon geçmişini kaydeder, sonuçları kontrol eder, tutma oranı ve ROI hesaplar."""
from __future__ import annotations

import json
from pathlib import Path

from .api_football import ApiFootball
from .coupon import Coupon

HISTORY = Path("data/history.json")
FINISHED = {"FT", "AET", "PEN"}
VOID = {"PST", "CANC", "ABD", "AWD", "WO"}


def load() -> list[dict]:
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


def save(items: list[dict]) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(items, ensure_ascii=False, indent=1))


def record(day: str, coupons: list[Coupon]) -> None:
    items = [h for h in load() if h["day"] != day]  # aynı gün yeniden çalışırsa üzerine yaz
    for c in coupons:
        if c.picks:
            items.append({"day": day, "coupon": c.name, "total_odds": c.total_odds,
                          "status": "bekliyor", "picks": [p.to_dict() | {"result": None} for p in c.picks]})
    save(items)


def pick_won(sel: str, hg: int, ag: int) -> bool:
    return {
        "1": hg > ag, "X": hg == ag, "2": hg < ag,
        "Ü2.5": hg + ag >= 3, "A2.5": hg + ag <= 2,
        "KG Var": hg > 0 and ag > 0, "KG Yok": hg == 0 or ag == 0,
    }[sel]


def settle_from_scores(scores: dict) -> None:
    """football-data kaynağı: {fixture_id: (hg, ag)} ile bekleyen kuponları sonuçlandır."""
    items = load()
    for h in items:
        if h["status"] != "bekliyor":
            continue
        for p in h["picks"]:
            if p["result"] is None and p["fixture_id"] in scores:
                hg, ag = scores[p["fixture_id"]]
                p["score"] = f"{hg}-{ag}"
                p["result"] = "kazandı" if pick_won(p["selection"], hg, ag) else "kaybetti"
        _finalize(h)
    save(items)


def _finalize(h: dict) -> None:
    res = [p["result"] for p in h["picks"]]
    if "kaybetti" in res:
        h["status"] = "kaybetti"
    elif all(r is not None for r in res):
        h["status"] = "kazandı"
        odds = 1.0
        for p in h["picks"]:
            if p["result"] == "kazandı":
                odds *= p["odds"]
        h["settled_odds"] = round(odds, 2)


def settle(api: ApiFootball) -> None:
    items = load()
    pending = {p["fixture_id"] for h in items if h["status"] == "bekliyor"
               for p in h["picks"] if p["result"] is None}
    if not pending:
        return
    results = {f["fixture"]["id"]: f for f in api.fixtures_by_ids(sorted(pending))}
    for h in items:
        if h["status"] != "bekliyor":
            continue
        for p in h["picks"]:
            f = results.get(p["fixture_id"])
            if not f or p["result"] is not None:
                continue
            st = f["fixture"]["status"]["short"]
            if st in FINISHED:
                # Not: AET/PEN durumunda 90 dk skoru kullanılır
                ft = f["score"]["fulltime"]
                hg, ag = ft["home"], ft["away"]
                p["score"] = f"{hg}-{ag}"
                p["result"] = "kazandı" if pick_won(p["selection"], hg, ag) else "kaybetti"
            elif st in VOID:
                p["result"] = "iptal"
        _finalize(h)
    save(items)


def summary(last_n_days: int = 30) -> str:
    items = load()
    days = sorted({h["day"] for h in items})[-last_n_days:]
    done = [h for h in items if h["day"] in days and h["status"] in ("kazandı", "kaybetti")]
    if not done:
        return ""
    won = [h for h in done if h["status"] == "kazandı"]
    profit = sum(h.get("settled_odds", h["total_odds"]) for h in won) - len(done)
    parts = [f"Son {len(days)} gün: {len(won)}/{len(done)} kupon tuttu, ROI %{profit / len(done) * 100:+.0f}"]
    for name in ("banko", "orta", "value"):
        sub = [h for h in done if h["coupon"] == name]
        if sub:
            w = [h for h in sub if h["status"] == "kazandı"]
            pr = sum(h.get("settled_odds", h["total_odds"]) for h in w) - len(sub)
            parts.append(f"{name} {len(w)}/{len(sub)} (%{pr / len(sub) * 100:+.0f})")
    return " · ".join(parts)
