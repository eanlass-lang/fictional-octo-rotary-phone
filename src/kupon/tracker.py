"""Kupon geçmişini kaydeder, sonuçları kontrol eder, tutma oranı, ROI ve oran düşüşünü (CLV) hesaplar."""
from __future__ import annotations

import json
from pathlib import Path

from . import asian
from .api_football import ApiFootball
from .coupon import Coupon

HISTORY = Path("data/history.json")
FINISHED = {"FT", "AET", "PEN"}
VOID = {"PST", "CANC", "ABD", "AWD", "WO"}
FINAL = ("kazandı", "kaybetti", "kısmi kayıp", "iade")
SINGLES = ("oyun", "odak", "value")          # tekli oynanan gruplar: kâr seçim başına hesaplanır
NAMES = {"oyun": "💰 oyun", "odak": "⭐ odak tekli", "value": "value tekli", "ikili": "value ikili",
         "banko": "banko", "orta": "orta", "korner": "korner", "claude": "claude kuponu"}


def load() -> list[dict]:
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


def save(items: list[dict]) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(items, ensure_ascii=False, indent=1))


def record(day: str, coupons: list[Coupon]) -> None:
    # aynı gün yeniden çalışırsa üzerine yaz (korner kuponu ayrı kaydedilir)
    items = [h for h in load() if h["day"] != day or h["coupon"] in ("korner", "claude")]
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
    if sel[:1] in ("Ü", "A") and sel[1:].replace(".", "", 1).isdigit():   # Ü1.5, A3.5 ...
        line = float(sel[1:])
        return hg + ag > line if sel[0] == "Ü" else hg + ag < line
    return {
        "1": hg > ag, "X": hg == ag, "2": hg < ag,
        "Ü2.5": hg + ag >= 3, "A2.5": hg + ag <= 2,
        "KG Var": hg > 0 and ag > 0, "KG Yok": hg == 0 or ag == 0,
    }[sel]


def pick_return(sel: str, hg: int, ag: int, odds: float) -> float:
    """1 birimlik bahsin geri dönüşü (Asya handikabında yarım/iade olabilir)."""
    if asian.is_ah(sel):
        return asian.side_return(sel, hg, ag, odds)
    return odds if pick_won(sel, hg, ag) else 0.0


def _settle_pick(p: dict, hg: int, ag: int) -> None:
    ret = pick_return(p["selection"], hg, ag, p["odds"])
    p["return"] = round(ret, 4)
    p["result"] = asian.label(ret, p["odds"])


def _ret(p: dict) -> float | None:
    if p.get("result") in (None, "iptal"):
        return None
    if "return" in p:
        return p["return"]
    return p["odds"] if p["result"] == "kazandı" else 0.0


def settle_from_scores(scores: dict) -> list[tuple]:
    """{fixture_id: (hg, ag[, hc, ac[, kapanış_oranları]])} ile bekleyen kuponları sonuçlandır.
    ("iptal",) → ertelendi/iptal. Yeni biten kuponların (gün, kupon) listesini döner."""
    items = load()
    finished = []
    for h in items:
        was = h["status"]
        for p in h["picks"]:
            s = scores.get(p["fixture_id"])
            if s is None:
                continue
            if s[0] == "iptal":
                if p["result"] is None:
                    p["result"] = "iptal"
                continue
            hg, ag, hc, ac, close = (tuple(s) + (None, None, None))[:5]
            if close and "closing_odds" not in p and p["selection"] in close:
                p["closing_odds"] = close[p["selection"]]        # oran maç başına kadar düştü mü?
            if p["result"] is not None:
                continue
            p["score"] = f"{hg}-{ag}"
            if h["coupon"] == "korner":
                if hc is None or ac is None:
                    continue                    # korner verisi henüz yok; sonra tekrar denenir
                p["corners"] = f"{hc}-{ac}"
                p["result"] = "kazandı" if corner_pick_won(p, hc, ac) else "kaybetti"
                p["return"] = p["odds"] if p["result"] == "kazandı" else 0.0
            else:
                _settle_pick(p, hg, ag)
        if h["status"] == "bekliyor":
            _finalize(h)
        if was == "bekliyor" and h["status"] != "bekliyor":
            finished.append((h["day"], h["coupon"]))
    save(items)
    return finished


def _finalize(h: dict) -> None:
    res = [p["result"] for p in h["picks"]]
    if h["coupon"] not in SINGLES and "kaybetti" in res:
        h["status"] = "kaybetti"
    elif all(r is not None for r in res):
        rets = [r for r in (_ret(p) for p in h["picks"]) if r is not None]
        if h["coupon"] in SINGLES:           # tekliler: her seçime 1 birim
            back = sum(rets)
            h["settled_return"] = round(back, 2)
            h["status"] = "kazandı" if back > len(rets) else ("kaybetti" if back < len(rets) else "iade")
            return
        odds = 1.0
        for r in rets:
            odds *= r
        h["settled_odds"] = round(odds, 2)
        h["status"] = "kazandı" if odds >= 1 else "kısmi kayıp"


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
                _settle_pick(p, hg, ag)
            elif st in VOID:
                p["result"] = "iptal"
        _finalize(h)
    save(items)


def week_used(day: str) -> int:
    """Bu hafta (Pazartesi'den bu yana, bugün hariç) oynanan kupon sayısı."""
    from datetime import date, timedelta
    d = date.fromisoformat(day)
    start = (d - timedelta(days=d.weekday())).isoformat()
    return sum(len(h["picks"]) for h in load() if h["coupon"] == "oyun" and start <= h["day"] < day)


def money(stake: float, day: str | None = None) -> str:
    """Oynanan kuponların TL sonucu: bu hafta ve toplam."""
    from datetime import date, timedelta
    items = [h for h in load() if h["coupon"] == "oyun"]
    def pnl(hs):
        rets = [r for h in hs for r in (_ret(p) for p in h["picks"]) if r is not None]
        return len(rets), sum(rets) - len(rets)
    n, tot = pnl(items)
    if not n:
        return ""
    tl = lambda x: f"{x:+,.0f}".replace(",", ".") + " TL"
    out = f"💰 Toplam: {n} kupon, {tl(tot * stake)}"
    if day:
        d = date.fromisoformat(day)
        start = (d - timedelta(days=d.weekday())).isoformat()
        wn, wt = pnl([h for h in items if h["day"] >= start])
        if wn:
            out += f" · bu hafta {tl(wt * stake)}"
    return out


def summary(last_n_days: int = 30, coupons: tuple = ("oyun", "odak", "value", "ikili", "banko", "orta")) -> str:
    """Son günlerin sonuçları. Tekli gruplar seçim başına 1 birim; kombineler kupon başına 1 birim.
    Korner kuponu sadece adil oranla izlendiği için ROI'siz."""
    items = load()
    days = sorted({h["day"] for h in items})[-last_n_days:]
    items = [h for h in items if h["day"] in days and h["coupon"] in coupons]
    if coupons == ("korner",):
        done = [h for h in items if h["status"] in FINAL]
        if not done:
            return ""
        won = sum(h["status"] == "kazandı" for h in done)
        picks = [p for h in done for p in h["picks"] if p["result"] in ("kazandı", "kaybetti")]
        pw = sum(p["result"] == "kazandı" for p in picks)
        return (f"Son {len(days)} gün: {won}/{len(done)} korner kuponu tuttu · "
                f"tek tek seçimler {pw}/{len(picks)}")
    parts = []
    for name in coupons:
        sub = [h for h in items if h["coupon"] == name]
        if name in SINGLES:
            rets = [r for h in sub for r in (_ret(p) for p in h["picks"]) if r is not None]
            if rets:
                parts.append(f"{NAMES[name]} {sum(r > 1 for r in rets)}/{len(rets)} "
                             f"(%{(sum(rets) - len(rets)) / len(rets) * 100:+.0f})")
        else:
            done = [h for h in sub if h["status"] in FINAL]
            if done:
                w = sum(h["status"] == "kazandı" for h in done)
                pr = sum(h.get("settled_odds", 0.0) for h in done if h["status"] != "kaybetti") - len(done)
                parts.append(f"{NAMES[name]} {w}/{len(done)} (%{pr / len(done) * 100:+.0f})")
    clv = [p for h in items for p in h["picks"] if p.get("closing_odds")]
    if clv:
        drop = sum(p["closing_odds"] < p["odds"] for p in clv)
        parts.append(f"oran düşen seçim %{drop / len(clv) * 100:.0f}")
    return (f"Son {len(days)} gün: " + " · ".join(parts)) if parts else ""
