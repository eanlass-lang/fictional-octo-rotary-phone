import numpy as np
import yaml
from pathlib import Path

from kupon.analysis import Pick, analyse_day, devig, parse_odds
from kupon.coupon import build_coupons
from kupon.model import DixonColes, Match, market_probs
from kupon.telegram import format_message
from kupon.tracker import pick_won

CFG = yaml.safe_load(Path(__file__).parent.parent.joinpath("config.yaml").read_text(encoding="utf-8"))


def synthetic_league(seed=1, n_teams=10, rounds=4):
    rng = np.random.default_rng(seed)
    att = np.linspace(0.5, -0.5, n_teams)   # takım 0 en güçlü
    dfn = np.linspace(-0.4, 0.4, n_teams)
    ms = []
    for r in range(rounds):
        for h in range(n_teams):
            for a in range(n_teams):
                if h == a:
                    continue
                lh = np.exp(att[h] + dfn[a] + 0.25)
                la = np.exp(att[a] + dfn[h])
                ms.append(Match(h, a, int(rng.poisson(lh)), int(rng.poisson(la)), days_ago=r * 30))
    return ms


def test_model_recovers_strength_order():
    m = DixonColes.fit(synthetic_league())
    assert m.attack[0] > m.attack[9]
    assert m.defence[0] < m.defence[9]
    assert 0.1 < m.home_adv < 0.4
    probs = market_probs(m.score_matrix(*m.expected_goals(0, 9)))
    assert probs["1"] > 0.6
    assert abs(probs["1"] + probs["X"] + probs["2"] - 1) < 1e-9


def test_devig_and_parse():
    items = [{"fixture": {"id": 7}, "bookmakers": [
        {"bets": [{"id": 1, "values": [{"value": "Home", "odd": "2.0"}, {"value": "Draw", "odd": "3.4"},
                                       {"value": "Away", "odd": "3.8"}]}]},
        {"bets": [{"id": 1, "values": [{"value": "Home", "odd": "2.1"}, {"value": "Draw", "odd": "3.3"},
                                       {"value": "Away", "odd": "3.6"}]}]},
    ]}]
    odds = parse_odds(items)[7]
    assert odds["1"] == 2.05
    fair = devig(odds)
    assert abs(sum(fair.values()) - 1) < 1e-9


def mk(fid, sel, odds, prob, edge, market="1X2"):
    return Pick(fid, "2026-12-02T20:00:00+03:00", "Süper Lig", f"Ev{fid}", f"Dep{fid}", sel, market,
                odds, prob, prob, prob, edge)


def test_coupons_unique_matches():
    picks = [mk(1, "1", 1.4, 0.72, 0.01), mk(2, "1", 1.5, 0.68, 0.02), mk(3, "Ü2.5", 1.6, 0.66, 0.05, "OU25"),
             mk(4, "2", 2.0, 0.55, 0.10), mk(5, "X", 3.4, 0.33, 0.12), mk(1, "Ü2.5", 2.0, 0.55, 0.1, "OU25")]
    coupons = build_coupons(picks, CFG)
    ids = [p.fixture_id for c in coupons for p in c.picks]
    assert len(ids) == len(set(ids))
    assert [c.name for c in coupons] == ["banko", "orta", "value"]
    assert format_message("2026-12-02", coupons)


def test_sentiment_filter():
    picks = [mk(1, "1", 1.4, 0.72, 0.01)]
    assert not build_coupons(picks, CFG, {1: {"1": "karşı"}})[0].picks


def test_pick_won():
    assert pick_won("KG Var", 1, 1) and not pick_won("A2.5", 2, 1) and pick_won("X", 0, 0)


class FakeApi:
    """API-Football yanıtlarını taklit eder."""
    def __init__(self):
        self.ms = synthetic_league(seed=3)

    def fixtures_by_date(self, day, tz):
        return [{"fixture": {"id": 100, "date": f"{day}T20:00:00+03:00", "status": {"short": "NS"}},
                 "league": {"id": 203, "name": "Süper Lig"},
                 "teams": {"home": {"id": 0, "name": "Güçlü SK"}, "away": {"id": 9, "name": "Zayıf FK"}}}]

    def get_all_pages(self, endpoint, params, max_pages=10, max_age_hours=6):
        return [{"fixture": {"id": 100}, "bookmakers": [{"bets": [
            {"id": 1, "values": [{"value": "Home", "odd": "1.45"}, {"value": "Draw", "odd": "4.5"},
                                 {"value": "Away", "odd": "7.0"}]},
            {"id": 5, "values": [{"value": "Over 2.5", "odd": "1.7"}, {"value": "Under 2.5", "odd": "2.15"}]}]}]}]

    def get(self, endpoint, params, max_age_hours=6):
        return {"response": [{"fixture": {"id": 100}, "team": {"id": 0},
                              "player": {"name": "Golcü", "type": "Missing Fixture", "reason": "Kırmızı kart"}}]}

    def league_season_fixtures(self, league, season, max_age_days):
        if season != 2026 or league != 203:
            return []
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        return [{"fixture": {"date": (now - timedelta(days=m.days_ago + 1)).isoformat(), "status": {"short": "FT"}},
                 "league": {"name": "Süper Lig"},
                 "teams": {"home": {"id": m.home}, "away": {"id": m.away}},
                 "goals": {"home": m.hg, "away": m.ag}} for m in self.ms]


def test_analyse_day_end_to_end():
    from datetime import datetime, timedelta, timezone
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    picks = analyse_day(FakeApi(), CFG, tomorrow)
    sels = {p.selection: p for p in picks}
    assert set(sels) == {"1", "X", "2", "Ü2.5", "A2.5"}
    assert sels["1"].model_prob is not None and sels["1"].missing_home
    assert abs(sum(sels[s].prob for s in "1X2") - 1) < 1e-6
