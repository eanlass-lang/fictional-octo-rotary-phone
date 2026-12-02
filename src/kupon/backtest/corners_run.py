"""Korner tahminlerinin geriye dönük doğruluk testi.

Aynı zaman kasası (Vault), aynı karar anları (plan/decision_time) kullanılır: her karar anında
ajan sadece o andan önce bitmiş maçların kornerlerini görür. Korner oranı verisi olmadığından
ROI değil, olasılık kalitesi (Brier, log-loss), kalibrasyon ve MAE ölçülür.

Kullanım:
  PYTHONPATH=src python -m kupon.backtest.corners_run --period dev --out reports/korner.json
  KUPON_HOLDOUT_UNLOCK=1 PYTHONPATH=src python -m kupon.backtest.corners_run --period holdout
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import yaml

from ..corners import LINES, baseline_predictions, fit_corner_model, line_key, predict_corners
from .data import UTC, load
from .run import plan, wilson
from .vault import LookaheadError, Vault

ROOT = Path(__file__).resolve().parents[3]
DEV_HALVES = (("2023-08-01", "2024-07-01"), ("2024-07-01", "2025-07-01"))
SAFE = 0.65


def run_corners(cfg: dict, vault: Vault, batches: dict, ccfgs: list[dict] | None = None,
                progress: bool = False) -> list[list[dict]]:
    """Her karar anında: kasa → anlık görüntü → korner tahmini. Sonuçları burada GÖRMEZ.
    ccfgs: denenecek korner ayarları listesi (varsayılan: cfg['corners']). Dönüş: ayar başına karar listesi."""
    ccfgs = ccfgs or [cfg.get("corners", {})]
    out = [[] for _ in ccfgs]
    t0 = time.time()
    for i, (t, fids) in enumerate(batches.items()):
        snap = vault.snapshot(t)
        fixtures = []
        for fid in fids:
            if fid not in snap.fixtures:
                raise LookaheadError(f"{fid} karar anında bilinmiyor")
            if fid in snap.finished_ids:
                raise LookaheadError(f"{fid} sonucu karar anında görünüyor")
            fixtures.append(snap.fixtures[fid])
        hist = list(snap.history)
        base = baseline_predictions(t, fixtures, hist, ccfgs[0])
        for j, cc in enumerate(ccfgs):
            model = fit_corner_model(t, hist, cc)
            preds = predict_corners(t, fixtures, hist, cc, model=model)
            out[j].append({"as_of": t.isoformat(), "kickoffs": {f.fixture_id: f.kickoff.isoformat() for f in fixtures},
                           "alpha": [round(model.side.alpha_home, 5), round(model.side.alpha_away, 5),
                                     round(model.total.alpha_total, 5)],
                           "tahmin": preds, "kiyas": base})
        if progress and i % 100 == 0:
            print(f"  {i}/{len(batches)} karar anı  ({time.time() - t0:.0f} sn)", flush=True)
    return out


# ----------------------------------------------------------------------------
def _rows(decisions: list[dict], sealed: dict):
    """Değerlendirme satırları: (lig, kickoff, tahmin, kıyas, hc, ac). Korner verisi olmayan maç atlanır."""
    rows = []
    for d in decisions:
        base = {b["fixture_id"]: b for b in d["kiyas"]}
        for p in d["tahmin"]:
            s = sealed[p["fixture_id"]]
            if s.hc is None or s.ac is None:
                continue
            rows.append((p["league"], d["kickoffs"][p["fixture_id"]], p, base[p["fixture_id"]], s.hc, s.ac))
    return rows


def _outcome(scope, line, hc, ac):
    v = {"T": hc + ac, "H": hc, "A": ac}[scope]
    return 1.0 if v > line else 0.0


def _ll(p, y):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def metrics(rows) -> dict:
    n = len(rows)
    if not n:
        return {"mac": 0}
    rep = {"mac": n, "cizgiler": {}}
    for scope, line in LINES:
        k = line_key(scope, line)
        acc = defaultdict(float)
        for _, _, p, b, hc, ac in rows:
            y = _outcome(scope, line, hc, ac)
            probs = {"model": p["cizgiler"][k]["ust"], "lig_frekans": b["lig_frekans"][k], "son10": b["son10"][k]}
            for name, q in probs.items():
                acc[f"brier_{name}"] += (q - y) ** 2
                acc[f"logloss_{name}"] += _ll(q, y)
            acc["ust_orani"] += y
            acc["model_ort_ust"] += probs["model"]
        rep["cizgiler"][k] = {kk: round(v / n, 5) for kk, v in acc.items()}
    # Toplam korner MAE
    rep["mae_toplam"] = {
        "model": round(sum(abs(p["beklenen_toplam"] - hc - ac) for _, _, p, _, hc, ac in rows) / n, 4),
        "lig_ort": round(sum(abs(b["lig_ort_toplam"] - hc - ac) for _, _, _, b, hc, ac in rows) / n, 4),
        "son10": round(sum(abs(b["son10_toplam"] - hc - ac) for _, _, _, b, hc, ac in rows) / n, 4),
    }
    rep["mae_ev"] = round(sum(abs(p["beklenen_ev"] - hc) for _, _, p, _, hc, _ in rows) / n, 4)
    rep["mae_dep"] = round(sum(abs(p["beklenen_dep"] - ac) for _, _, p, _, _, ac in rows) / n, 4)
    # Güvenli seçimler: model olasılığı >= SAFE olan Üst/Alt
    def safe(source):
        per_line, per_league = defaultdict(lambda: [0, 0, 0.0]), defaultdict(lambda: [0, 0, 0.0])
        for lg, _, p, b, hc, ac in rows:
            for scope, line in LINES:
                k = line_key(scope, line)
                q = p["cizgiler"][k]["ust"] if source == "model" else b[source][k]
                y = _outcome(scope, line, hc, ac)
                for side, prob, hit in (("Ü", q, y), ("A", 1 - q, 1 - y)):
                    if prob >= SAFE:
                        for g in (per_line[f"{k}_{side}"], per_league[lg], per_line["TUMU"]):
                            g[0] += 1
                            g[1] += hit
                            g[2] += prob
        def fmt(g):
            lo, hi = wilson(int(g[1]), g[0])
            return {"secim": g[0], "isabet": round(g[1] / g[0], 4), "beklenen": round(g[2] / g[0], 4),
                    "isabet_95ga": [round(lo, 3), round(hi, 3)]} if g[0] else {"secim": 0}
        return {"cizgi": {k: fmt(g) for k, g in sorted(per_line.items())},
                "lig": {k: fmt(g) for k, g in sorted(per_league.items())}}
    rep["guvenli_model"] = safe("model")
    rep["guvenli_son10"] = {"TUMU": safe("son10")["cizgi"].get("TUMU")}
    return rep


def evaluate(decisions: list[dict], sealed: dict, halves=None) -> dict:
    rows = _rows(decisions, sealed)
    rep = {"tum": metrics(rows)}
    for a, b in halves or ():
        rep[f"{a}→{b}"] = metrics([r for r in rows if a <= r[1][:10] < b])
    rep["alpha_son"] = decisions[-1]["alpha"] if decisions else None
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
        events = [e for e in events if e.available_at < end]
    vault = Vault(events)
    batches = plan(events, cfg, start, end)
    print(f"{args.period}: {start:%Y-%m-%d} → {end:%Y-%m-%d}, {len(batches)} karar anı, "
          f"{sum(len(v) for v in batches.values())} maç")
    t0 = time.time()
    decisions = run_corners(cfg, vault, batches, progress=True)[0]
    rep = evaluate(decisions, sealed, DEV_HALVES if args.period == "dev" else None)
    rep["sure_sn"] = round(time.time() - t0)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"rapor": rep, "kararlar": decisions}, ensure_ascii=False))


if __name__ == "__main__":
    main()
