"""Backtest koşucusu: ajanı geçmişte gün gün yaşatır, kararlarını mühürlü sonuçlarla puanlar.

Kullanım:
  PYTHONPATH=src python -m kupon.backtest.run --period dev
  KUPON_HOLDOUT_UNLOCK=1 PYTHONPATH=src python -m kupon.backtest.run --period holdout
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from ..coupon import build_coupons
from ..engine import Engine, devig
from ..tracker import pick_return
from .data import UTC, load
from .vault import LookaheadError, Vault

ROOT = Path(__file__).resolve().parents[3]


def decision_time(kickoff: datetime, odds_at: datetime | None, cfg: dict) -> datetime:
    """Ajanın bu maç için karar verdiği an: Türkiye saatiyle sabah çalışması,
    oran o saatte henüz yayınlanmamışsa oranın yayınlanmasından 1 dk sonra."""
    tz = ZoneInfo(cfg["timezone"])
    hh, mm = (int(x) for x in cfg["backtest"]["decision_time_local"].split(":"))
    local_day = kickoff.astimezone(tz).date()
    morning = datetime(local_day.year, local_day.month, local_day.day, hh, mm, tzinfo=tz).astimezone(UTC)
    if odds_at is not None and odds_at >= morning:
        return odds_at + timedelta(minutes=1)
    return morning


def plan(events, cfg, start: datetime, end: datetime) -> dict:
    """Karar anı -> o anda karar verilecek fikstür kimlikleri (sadece takvime bakılarak)."""
    from .data import FixtureEvent, OddsEvent
    odds_at = {e.fixture_id: e.available_at for e in events if isinstance(e, OddsEvent)}
    gap = timedelta(minutes=cfg["backtest"]["min_minutes_before_kickoff"])
    batches = defaultdict(list)
    for e in events:
        if isinstance(e, FixtureEvent) and start <= e.kickoff < end and e.fixture_id in odds_at:
            t = decision_time(e.kickoff, odds_at[e.fixture_id], cfg)
            if t <= e.kickoff - gap:
                batches[t].append(e.fixture_id)
    return dict(sorted(batches.items()))


def run_backtest(cfg: dict, vault: Vault, batches: dict, engine: Engine | None = None,
                 progress: bool = False) -> list[dict]:
    """Her karar anında: kasa → anlık görüntü → ajan → kupon. Sonuçları burada GÖRMEZ."""
    engine = engine or Engine(cfg)
    decisions = []
    t0 = time.time()
    for i, (t, fids) in enumerate(batches.items()):
        snap = vault.snapshot(t)
        fixtures = []
        for fid in fids:
            if fid not in snap.fixtures or fid not in snap.odds:
                raise LookaheadError(f"{fid} karar anında bilinmiyor")
            if fid in snap.finished_ids:
                raise LookaheadError(f"{fid} sonucu karar anında görünüyor")
            fixtures.append(snap.fixtures[fid])
        picks = engine.generate_picks(t, fixtures, {f: snap.odds[f] for f in fids}, list(snap.history))
        coupons = build_coupons(picks, cfg)
        decisions.append({"as_of": t.isoformat(), "candidates": [p.to_dict() for p in picks],
                          "coupons": [{"name": c.name, "picks": [p.to_dict() for p in c.picks]}
                                      for c in coupons if c.picks]})
        if progress and i % 50 == 0:
            print(f"  {i}/{len(batches)} karar anı  ({time.time() - t0:.0f} sn)", flush=True)
    return decisions


# ----------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - r) / d, (c + r) / d)


def evaluate(decisions: list[dict], sealed: dict) -> dict:
    """Mühürlü sonuçlarla puanlama (ajan çalışması bittikten sonra)."""
    def ret(p, odds=None):
        s = sealed[p["fixture_id"]]
        return pick_return(p["selection"], s.hg, s.ag, odds or p["odds"])

    def won(p):
        return ret(p) > 1

    def clv(p):
        close = dict(sealed[p["fixture_id"]].closing_odds)
        fair = devig(close)
        if p["selection"] not in fair:
            return None
        return p["odds"] * fair[p["selection"]] - 1   # kapanış adil olasılığına göre beklenen değer

    rep = {"karar_anı": len(decisions)}
    # Kupon bazında
    per = defaultdict(lambda: {"n": 0, "won": 0, "profit": 0.0, "odds": []})
    picks_all = []
    for d in decisions:
        for c in d["coupons"]:
            back = math.prod(ret(p) for p in c["picks"])
            tot = math.prod(p["odds"] for p in c["picks"])
            g = per[c["name"]]
            g["n"] += 1
            g["won"] += back > 1
            g["profit"] += back - 1
            g["odds"].append(tot)
            picks_all += [(c["name"], p) for p in c["picks"]]
    rep["kuponlar"] = {}
    for name in ("banko", "orta", "value"):
        g = per.get(name)
        if not g or not g["n"]:
            continue
        lo, hi = wilson(g["won"], g["n"])
        rep["kuponlar"][name] = {
            "kupon": g["n"], "tutan": g["won"], "isabet": round(g["won"] / g["n"], 4),
            "isabet_95ga": [round(lo, 3), round(hi, 3)],
            "ort_oran": round(sum(g["odds"]) / g["n"], 2), "roi": round(g["profit"] / g["n"], 4),
        }
    # Seçim (maç) bazında: tekli bahis gibi
    def pick_stats(items):
        n = len(items)
        if not n:
            return {}
        k = sum(won(p) for p in items)
        profit = sum(ret(p) - 1 for p in items)
        clvs = [c for c in (clv(p) for p in items) if c is not None]
        lo, hi = wilson(k, n)
        return {"secim": n, "tutan": k, "isabet": round(k / n, 4), "isabet_95ga": [round(lo, 3), round(hi, 3)],
                "beklenen_isabet": round(sum(p["prob"] for p in items) / n, 4),
                "ort_oran": round(sum(p["odds"] for p in items) / n, 3),
                "roi_tekli": round(profit / n, 4),
                "ort_clv": round(sum(clvs) / len(clvs), 4) if clvs else None}
    rep["secimler_tum"] = pick_stats([p for _, p in picks_all])
    rep["secimler"] = {name: pick_stats([p for n, p in picks_all if n == name]) for name in ("banko", "orta", "value")}
    rep["secimler_pazar"] = {m: pick_stats([p for _, p in picks_all if p["market"] == m])
                             for m in sorted({p["market"] for _, p in picks_all})}

    # Olasılık kalitesi: tüm adaylarda Brier (ajan vs. sadece piyasa)
    br_a = br_m = 0.0
    n = 0
    for d in decisions:
        for p in d["candidates"]:
            if p["market"] == "AH":
                continue
            y = 1.0 if won(p) else 0.0
            br_a += (p["prob"] - y) ** 2
            br_m += (p["market_prob"] - y) ** 2
            n += 1
    if n:
        rep["brier_ajan"] = round(br_a / n, 5)
        rep["brier_piyasa"] = round(br_m / n, 5)
        rep["aday_secim"] = n
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--period", choices=["dev", "holdout"], default="dev")
    ap.add_argument("--data", default=str(ROOT / "data/fd"))
    ap.add_argument("--out", help="Rapor JSON yolu")
    args = ap.parse_args()

    if args.period == "holdout" and os.environ.get("KUPON_HOLDOUT_UNLOCK") != "1":
        raise SystemExit("Kilitli test dönemi. Sadece hakem açabilir (KUPON_HOLDOUT_UNLOCK=1).")

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    per = cfg["backtest"][args.period]
    start = datetime.fromisoformat(per["start"]).replace(tzinfo=UTC)
    end = datetime.fromisoformat(per["end"]).replace(tzinfo=UTC)

    events, sealed = load(Path(args.data), cfg["backtest"]["leagues"])
    if args.period == "dev":
        # Geliştirme döneminde kilitli dönemin verisi kasaya hiç girmez
        events = [e for e in events if e.available_at < end]
    vault = Vault(events)
    batches = plan(events, cfg, start, end)
    print(f"{args.period}: {start:%Y-%m-%d} → {end:%Y-%m-%d}, {len(batches)} karar anı, "
          f"{sum(len(v) for v in batches.values())} maç")
    t0 = time.time()
    decisions = run_backtest(cfg, vault, batches, progress=True)
    rep = evaluate(decisions, sealed)
    rep["sure_sn"] = round(time.time() - t0)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps({"rapor": rep, "kararlar": decisions}, ensure_ascii=False))


if __name__ == "__main__":
    main()
