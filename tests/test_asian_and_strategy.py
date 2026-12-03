"""Asya handikabı, tekli/ikili kupon yapısı ve sonuç takibi testleri."""
import numpy as np
import pytest

from kupon import asian, tracker
from kupon.coupon import Coupon, build_focus_singles, build_value_double
from kupon.engine import Pick, devig
from kupon.model import DixonColes
from kupon.telegram import format_message, format_results


@pytest.mark.parametrize("sel,hg,ag,odds,ret", [
    ("AH1 -0.5", 1, 0, 2.0, 2.0), ("AH1 -0.5", 1, 1, 2.0, 0.0),
    ("AH1 -1", 2, 1, 2.0, 1.0),                    # tam çizgi: iade
    ("AH1 -0.75", 2, 1, 2.0, 1.5),                 # yarım kazanç
    ("AH1 -0.25", 1, 1, 2.0, 0.5),                 # yarım kayıp
    ("AH2 +0.25", 1, 1, 1.8, 1.4),
    ("AH2 +0.75", 2, 1, 2.0, 0.5), ("AH2 +1.5", 2, 1, 1.5, 1.5),
])
def test_ah_returns(sel, hg, ag, odds, ret):
    assert asian.side_return(sel, hg, ag, odds) == pytest.approx(ret)


def test_ah_effective_probs_sum_to_one_and_match_ev():
    mat = DixonColes().score_matrix(1.7, 1.1)
    for h in (-1.75, -1, -0.75, -0.25, 0, 0.5, 1.25):
        s1, s2 = asian.selections(h)
        p1, p2 = asian.effective_prob(mat, s1), asian.effective_prob(mat, s2)
        assert p1 + p2 == pytest.approx(1.0)
        # adil oranda (1/p) beklenen getiri tam 1 olmalı
        o = 1 / p1
        g = np.arange(mat.shape[0])
        ev = sum(mat[i, j] * asian.side_return(s1, i, j, o) for i in g for j in g)
        assert ev == pytest.approx(1.0, abs=1e-9)


def test_devig_handles_ah_pair():
    fair = devig({"1": 2.0, "X": 3.4, "2": 3.9, "AH1 -0.25": 1.9, "AH2 +0.25": 1.95}, "power")
    assert fair["AH1 -0.25"] + fair["AH2 +0.25"] == pytest.approx(1.0)


def _pick(fid, league, sel="1", odds=2.2, prob=0.5, edge=0.1, kickoff="2026-12-05T15:00:00+00:00"):
    return Pick(fixture_id=fid, kickoff=kickoff, league=league, home=f"H{fid}", away=f"A{fid}",
                selection=sel, market="1X2", odds=odds, model_prob=prob, market_prob=prob, prob=prob,
                edge=edge, xg_home=1.5, xg_away=1.0)


CFG = {"markets": ["1X2"], "strategy": {"focus_leagues": ["Süper Lig"]},
       "coupons": {"banko": {"picks": 3, "min_odds": 1.25, "max_odds": 1.75, "min_prob": 0.68, "min_edge": -0.1},
                   "orta": {"picks": 4, "min_odds": 1.5, "max_odds": 2.3, "min_prob": 0.48, "min_edge": 0.0},
                   "value": {"picks": 3, "min_odds": 1.9, "max_odds": 4.5, "min_prob": 0.33, "min_edge": 0.0}}}


def test_focus_singles_only_focus_leagues_and_value_double():
    picks = [_pick("a", "Süper Lig"), _pick("b", "Premier Lig", edge=0.2), _pick("c", "Süper Lig", edge=0.05),
             _pick("d", "Ligue 1", edge=0.15)]
    focus = build_focus_singles(picks, CFG)
    assert {p.fixture_id for p in focus.picks} == {"a", "c"}
    dbl = build_value_double([Coupon("value", [picks[0], picks[1], picks[3]])])
    assert [p.fixture_id for p in dbl.picks] == ["b", "d"]
    assert "ODAK" in format_message("2026-12-05", [focus, dbl])


def test_singles_settlement_and_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(tracker, "HISTORY", tmp_path / "h.json")
    ah = _pick("x", "Süper Lig", sel="AH1 -0.75", odds=2.0)
    tracker.record("2026-12-05", [Coupon("odak", [_pick("a", "Süper Lig"), ah]),
                                  Coupon("banko", [_pick("a", "Süper Lig", odds=1.5), _pick("b", "Bundesliga", odds=1.4)])])
    fin = tracker.settle_from_scores({"a": (2, 0, 5, 3, {"1": 2.0}), "x": (2, 1)})
    assert ("2026-12-05", "odak") in fin
    odak, banko = tracker.load()
    assert odak["status"] == "kazandı" and odak["settled_return"] == pytest.approx(2.2 + 1.5)
    assert banko["status"] == "bekliyor"            # b henüz oynanmadı
    assert odak["picks"][0]["closing_odds"] == 2.0  # oran 2.2 → 2.0 düştü
    s = tracker.summary()
    assert "odak tekli 2/2" in s and "oran düşen seçim %50" in s   # odak 2.2→2.0 düştü, banko 1.5→2.0 yükseldi
    tracker.settle_from_scores({"b": (0, 1)})
    assert tracker.load()[1]["status"] == "kaybetti"
    assert "TUTMADI" in format_results([tracker.load()[1]])


def test_weekly_cap_and_money(tmp_path, monkeypatch):
    from kupon.coupon import build_play
    monkeypatch.setattr(tracker, "HISTORY", tmp_path / "h.json")
    focus = Coupon("odak", [_pick(f, "Süper Lig", odds=1.8, edge=e) for f, e in (("a", .05), ("b", .2), ("c", .1), ("d", .01))])
    # Pazartesi 3 oyun oynandı → Çarşamba sadece 2 hak kalır, en değerli 2 seçim
    tracker.record("2026-11-30", [Coupon("oyun", focus.picks[:3])])
    assert tracker.week_used("2026-12-02") == 3
    play = build_play(focus, tracker.week_used("2026-12-02"), 5)
    assert {p.fixture_id for p in play.picks} == {"b", "c"}
    assert tracker.week_used("2026-12-07") == 0          # yeni hafta
    tracker.settle_from_scores({"a": (1, 0), "b": (0, 1), "c": (2, 2)})
    assert tracker.money(1000, "2026-12-02") == "💰 Toplam: 3 kupon, -1.200 TL · bu hafta -1.200 TL"
    msg = format_message("2026-12-02", [play], stake=1000, week=(3, 5))
    assert "1.000 TL" in msg and "haftalık hak 5/5" in msg and "+800 TL" in msg
