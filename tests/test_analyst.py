from datetime import datetime, timezone
from types import SimpleNamespace as NS

from kupon import analyst, telegram
from kupon.engine import FixtureIn


def _resp(stop, content, searches=0):
    return NS(stop_reason=stop, content=content,
              usage=NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0, server_tool_use=NS(web_search_requests=searches)))


FC = {"p_home": 0.6, "p_draw": 0.25, "p_away": 0.15, "p_over25": 0.55, "confidence": "orta",
      "key_news": ["Rakibin golcüsü sakat"], "summary": "Ev sahibi formda."}


class FakeClient:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw | {"messages": list(kw["messages"])})
        return self.script.pop(0)


FX = FixtureIn("D1:20261205:Bayern:Mainz", datetime(2026, 12, 5, 14, 30, tzinfo=timezone.utc),
               "Bundesliga", "Bayern", "Mainz", "Bayern", "Mainz")
ODDS = {"1": 1.8, "X": 3.8, "2": 4.5, "Ü2.5": 1.9, "A2.5": 1.9}


def test_forecast_handles_pause_and_nudge():
    text = NS(type="text", text="araştırıyorum")
    call = NS(type="tool_use", name="submit_forecast", input=FC)
    client = FakeClient([_resp("pause_turn", [text], 2), _resp("end_turn", [text], 1), _resp("tool_use", [call])])
    m = analyst._market(ODDS)
    res = analyst.forecast(client, FX, ODDS, m, "05.12 17:30", {})
    assert res["forecast"] == FC
    assert res["usage"]["search"] == 3 and res["usage"]["in"] == 3000
    # pause_turn'den sonra ek kullanıcı mesajı yok; end_turn'den sonra hatırlatma var
    assert client.calls[1]["messages"][-1]["role"] == "assistant"
    assert client.calls[2]["messages"][-1]["role"] == "user"


def test_refusal_returns_none():
    client = FakeClient([_resp("refusal", [])])
    assert analyst.forecast(client, FX, ODDS, analyst._market(ODDS), "", {}) is None


def test_paper_bet_and_settle(tmp_path, monkeypatch):
    monkeypatch.setattr(analyst, "FILE", tmp_path / "a.json")
    m = analyst._market(ODDS)
    c = analyst._probs(FC)
    bet = analyst.paper_bet(c, m, ODDS, {})
    assert bet["selection"] == "1"           # 0.6*1.8 = 1.08 ve piyasa ~%53
    assert analyst.paper_bet(m, m, ODDS, {}) is None   # piyasayla aynıysa bahis yok
    analyst.save([{"fixture_id": FX.fixture_id, "claude": c, "market": m, "paper": bet,
                   "result": None, "cost_usd": 0.2}])
    closing = {"1": 1.7, "X": 3.9, "2": 5.0}
    assert analyst.settle({FX.fixture_id: (2, 1, None, None, closing)}) == 1
    st = analyst.stats()
    assert st["n"] == 1 and st["bets"] == 1 and st["bets_won"] == 1 and st["profit_tl"] == 800
    assert st["ll_claude"] < st["ll_market"] and "ll_closing" in st
    assert analyst.settle({FX.fixture_id: (2, 1)}) == 0   # tekrar sonuçlandırmaz


def test_format_analyst():
    m = analyst._market(ODDS)
    c = analyst._probs(FC)
    row = {"kickoff": FX.kickoff.isoformat(), "home": "Bayern", "away": "Mainz", "claude": c, "market": m,
           "summary": "Ev sahibi formda.", "news": ["Rakibin golcüsü sakat"], "league": "Bundesliga", "paper": analyst.paper_bet(c, m, ODDS, {})}
    msg = telegram.format_analyst("2026-12-05", [row], {"n": 0})
    assert "MS 1" in msg and "Claude %60" in msg and "Rakibin golcüsü sakat" in msg and "Ev sahibi formda" in msg
    msg = telegram.format_analyst("2026-12-05", [row | {"paper": None}],
                                  {"n": 10, "ll_claude": 0.98, "ll_market": 1.0, "bets": 4, "bets_won": 2, "profit_tl": 1250})
    assert "piyasadan iyi" in msg and "+1.250 TL" in msg
