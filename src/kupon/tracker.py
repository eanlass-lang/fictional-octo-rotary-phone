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
    # aynı gün yeniden çalışırsa üzerine yaz (korner kuponu ayrı kaydedilir)
    items = [h for h in load() if h["day"] != day or h["coupon"] == "korner"]
    for c in coupons:
        if c.picks:
            items.append({"day": day, "coupon": c.name, "total_odds": c.total_odds,
                          "status": "bekliyor", "picks": [p.to_dict() | {"result": None} for p in c.picks]})
    save(items)


def record_corners(day: str, picks: list[dict]) -> None:
    items = [h for h in load() if not (h["day"] == day and h["coupon"] == "korner")]
    if picks:
        total = 1.0
        for p in picks:
            total *= p["odds"]
        items.append({"day": day, "coupon": "korner", "total_odds": round(total, 2),
                      "status": "bekliyor", "picks": [p | {"result": None} for p in picks]})
    save(items)


def corner_pick_won(p: dict, hc: int, ac: int) -> bool:
    value = {"ev": hc, "dep": ac, "toplam": hc + ac}[p["scope"]]
    return value > p["line"] if p["side"] == "ust" else value < p["line"]


def pick_won(sel: str, hg: int, ag: int) -> bool:
    return {
        "1": hg > ag, "X": hg == ag, "2": hg < ag,
        "Ü2.5": hg + ag >= 3, "A2.5": hg + ag <= 2,
        "KG Var": hg > 0 and ag > 0, "KG Yok": hg == 0 or ag == 0,
    }[sel]


def settle_from_scores(scores: dict) -> None:
    """football-data kaynağı: {fixture_id: (hg, ag, hc, ac)} ile bekleyen kuponları sonuçlandır."""
    items = load()
    for h in items:
        if h["status"] != "bekliyor":
            continue
        for p in h["picks"]:
            if p["result"] is None and p["fixture_id"] in scores:
                hg, ag, hc, ac = (tuple(scores[p["fixture_id"]]) + (None, None))[:4]
                p["score"] = f"{hg}-{ag}"
                if h["coupon"] == "korner":
                    if hc is None or ac is None:
                        p["result"] = "iptal"      # korner verisi yayınlanmadı
                        continue
                    p["corners"] = f"{hc}-{ac}"
                    p["result"] = "kazandı" if corner_pick_won(p, hc, ac) else "kaybetti"
                else:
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


def summary(last_n_days: int = 30, coupons: tuple = ("banko", "orta", "value")) -> str:
    """Son günlerin tutma oranı. Korner kuponu sadece adil oranla izlendiği için ROI'siz."""
    items = load()
    days = sorted({h["day"] for h in items})[-last_n_days:]
    done = [h for h in items if h["day"] in days and h["coupon"] in coupons
            and h["status"] in ("kazandı", "kaybetti")]
    if not done:
        return ""
    won = [h for h in done if h["status"] == "kazandı"]
    if coupons == ("korner",):
        picks = [p for h in done for p in h["picks"] if p["result"] in ("kazandı", "kaybetti")]
        pw = sum(p["result"] == "kazandı" for p in picks)
        return (f"Son {len(days)} gün: {len(won)}/{len(done)} korner kuponu tuttu · "
                f"tek tek seçimler {pw}/{len(picks)}")
    profit = sum(h.get("settled_odds", h["total_odds"]) for h in won) - len(done)
    parts = [f"Son {len(days)} gün: {len(won)}/{len(done)} kupon tuttu, ROI %{profit / len(done) * 100:+.0f}"]
    for name in coupons:
        sub = [h for h in done if h["coupon"] == name]
        if sub:
            w = [h for h in sub if h["status"] == "kazandı"]
            pr = sum(h.get("settled_odds", h["total_odds"]) for h in w) - len(sub)
            parts.append(f"{name} {len(w)}/{len(sub)} (%{pr / len(sub) * 100:+.0f})")
    return " · ".join(parts)
