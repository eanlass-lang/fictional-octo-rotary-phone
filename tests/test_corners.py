"""Korner modeli birim testleri (sentetik veri)."""
from datetime import datetime, timedelta

import numpy as np

from kupon.backtest.data import UTC
from kupon.corners import LINES, CornerModel, line_key, nb_logpmf, predict_corners, prob_over
from kupon.engine import FixtureIn, ResultIn

T0 = datetime(2024, 6, 1, tzinfo=UTC)


def _history(rng, alpha=0.0, n=1500):
    teams = list(range(12))
    power = {t: 0.25 if t < 3 else (-0.25 if t >= 9 else 0.0) for t in teams}   # 0-2 güçlü, 9-11 zayıf
    hist = []
    for i in range(n):
        h, a = rng.choice(12, 2, replace=False)
        mh = np.exp(np.log(5.0) + power[h] - 0.5 * power[a])
        ma = np.exp(np.log(4.2) + power[a] - 0.5 * power[h])
        if alpha > 0:
            hc, ac = (int(rng.negative_binomial(1 / alpha, (1 / alpha) / (1 / alpha + m))) for m in (mh, ma))
        else:
            hc, ac = int(rng.poisson(mh)), int(rng.poisson(ma))
        k = T0 - timedelta(days=700 * (n - i) / n)
        hist.append(ResultIn("L", int(h), int(a), k, 1, 1, hc=hc, ac=ac))
    return hist


def test_nb_pmf_and_tail():
    k = np.arange(0, 200)
    for a in (0.0, 0.1, 0.5):
        assert abs(np.exp(nb_logpmf(k, 9.7, a)).sum() - 1) < 1e-9
    assert prob_over(10, 0.0, 7.5) > prob_over(10, 0.0, 9.5) > prob_over(10, 0.0, 11.5)
    # aynı ortalamada aşırı yayılım kuyrukları kalınlaştırır
    assert prob_over(10, 0.2, 14.5) > prob_over(10, 0.0, 14.5)


def test_model_recovers_strengths_and_dispersion():
    rng = np.random.default_rng(0)
    m = CornerModel.fit([(r.league, r.home, r.away, r.hc, r.ac, (T0 - r.kickoff).days) for r in _history(rng)],
                        xi=0.0, l2=1.0)
    assert m.attack[0] > m.attack[5] > m.attack[10]
    assert m.league_home["L"] > 0.1
    assert m.alpha_home < 0.02          # Poisson veriden Poisson'a yakın çıkmalı
    m2 = CornerModel.fit([(r.league, r.home, r.away, r.hc, r.ac, (T0 - r.kickoff).days)
                          for r in _history(np.random.default_rng(1), alpha=0.15)], xi=0.0, l2=1.0)
    assert 0.08 < m2.alpha_home < 0.25  # aşırı yayılım yakalanmalı


def test_predict_ignores_future_and_outputs_all_lines():
    rng = np.random.default_rng(2)
    hist = _history(rng)
    fx = [FixtureIn("f1", T0 + timedelta(days=1), "L", 0, 11)]
    base = predict_corners(T0, fx, hist, {"time_decay_xi": 0.002, "l2": 5})
    future = [ResultIn("L", 0, 11, T0 + timedelta(hours=h), 0, 0, hc=0, ac=30) for h in (0, 1, 5)]
    assert predict_corners(T0, fx, hist + future, {"time_decay_xi": 0.002, "l2": 5}) == base
    p = base[0]
    assert p["beklenen_ev"] > p["beklenen_dep"]
    assert abs(p["beklenen_toplam"] - p["beklenen_ev"] - p["beklenen_dep"]) < 1.0
    for s, l in LINES:
        c = p["cizgiler"][line_key(s, l)]
        assert abs(c["ust"] + c["alt"] - 1) < 1e-9 and abs(c["adil_ust"] - 1 / c["ust"]) < 1e-2
    # başlamış maça tahmin yok
    assert predict_corners(T0, [FixtureIn("f0", T0, "L", 0, 1)], hist) == []


def _pred(fid, ev_ust, top_alt):
    return {"fixture_id": fid, "league": "L", "home": f"H{fid}", "away": f"A{fid}",
            "beklenen_ev": 5.5, "beklenen_dep": 4.0, "beklenen_toplam": 9.5,
            "cizgiler": {"ev_4.5": {"ust": ev_ust, "alt": 1 - ev_ust, "adil_ust": 1 / ev_ust, "adil_alt": 1 / (1 - ev_ust)},
                         "toplam_10.5": {"ust": 1 - top_alt, "alt": top_alt,
                                         "adil_ust": 1 / (1 - top_alt), "adil_alt": 1 / top_alt}}}


def test_corner_coupon_and_settlement(tmp_path, monkeypatch):
    from kupon import tracker
    from kupon.coupon import build_corner_coupon
    from kupon.telegram import format_corner_message
    preds = [_pred("a", 0.70, 0.60), _pred("b", 0.50, 0.80), _pred("c", 0.55, 0.55), _pred("d", 0.72, 0.50)]
    picks = build_corner_coupon(preds, picks=3, min_prob=0.65)
    assert [p["fixture_id"] for p in picks] == ["b", "d", "a"]      # c: eşik altı, maç başına 1 seçim
    assert picks[0]["selection"] == "Toplam 10.5 Alt" and picks[1]["selection"] == "Ev 4.5 Üst"
    assert "Korner Kuponu" in format_corner_message("2026-12-03", picks, preds)

    monkeypatch.setattr(tracker, "HISTORY", tmp_path / "h.json")
    tracker.record("2026-12-03", [])
    tracker.record_corners("2026-12-03", picks)
    tracker.record("2026-12-03", [])                     # maç kuponu yeniden yazılınca korner silinmemeli
    assert len(tracker.load()) == 1
    tracker.settle_from_scores({"b": (1, 1, 4, 5), "d": (2, 0, 6, 2), "a": (0, 0, 5, 3)})
    h = tracker.load()[0]
    assert h["status"] == "kazandı" and h["picks"][0]["corners"] == "4-5"
    assert "1/1 korner kuponu" in tracker.summary(coupons=("korner",))
    assert tracker.summary() == ""                       # maç kuponu özetine karışmaz
    tracker.settle_from_scores({})
    tracker.record_corners("2026-12-04", picks)
    tracker.settle_from_scores({"b": (1, 1, 6, 5)})       # toplam 11 > 10.5 → Alt kaybetti
    assert tracker.load()[-1]["status"] == "kaybetti"
