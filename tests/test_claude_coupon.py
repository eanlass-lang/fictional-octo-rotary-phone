from types import SimpleNamespace as NS

from kupon import claude_coupon as cc
from kupon import tracker

DATA = {"picks": [
    {"league": "T1", "home": "Galatasaray", "away": "Rizespor", "kickoff_tr": "20:00", "selection": "1",
     "odds": 1.35, "prob": 0.68, "reason": "GS iç sahada yenilgisiz."},
    {"league": "D1", "home": "Bayern", "away": "Paderborn", "kickoff_tr": "22:30", "selection": "Ü2.5",
     "odds": 1.20, "prob": 0.78, "reason": "Bayern 5 maçta 17 gol."},
    {"league": "P1", "home": "Sporting", "away": "Maritimo", "kickoff_tr": "25:99", "selection": "Ü2.5",
     "odds": 1.42, "prob": 0.65, "reason": "geçersiz saat"},
    {"league": "P1", "home": "Sporting", "away": "Maritimo", "kickoff_tr": "23:15", "selection": "Ü2.5",
     "odds": 1.42, "prob": 0.65, "reason": "Sporting'in 8 maçının 7'si üst."}],
    "safer": [0, 1], "watch": "Osimhen'in durumunu kontrol et."}


def test_to_coupon_and_message(tmp_path, monkeypatch):
    monkeypatch.setattr(tracker, "HISTORY", tmp_path / "h.json", raising=False)
    c, safer = cc.to_coupon("2026-12-04", DATA, "Europe/Istanbul")
    assert len(c.picks) == 3 and safer == [0, 1]             # geçersiz saatli seçim atlandı
    p = c.picks[0]
    assert p.fixture_id == "T1:20261204:Galatasaray:Rizespor" and p.kickoff.startswith("2026-12-04T20:00")
    msg = cc.format_message("2026-12-04", c, safer, DATA["watch"])
    assert "4 Aralık 2026 (Cuma)" in msg and "MS 1 @1.35" in msg and "2.5 Üst @1.42" in msg
    assert "Toplam oran: ~2.30" in msg and "Daha güvenli alternatif" in msg and "@~1.62" in msg


def test_record_survives_rerun_and_settles(tmp_path, monkeypatch):
    path = tmp_path / "h.json"
    for name in dir(tracker):
        if isinstance(getattr(tracker, name), type(path)) and name.isupper():
            monkeypatch.setattr(tracker, name, path)
    c, _ = cc.to_coupon("2026-12-04", DATA, "Europe/Istanbul")
    cc.record("2026-12-04", c)
    tracker.record("2026-12-04", [])                          # günlük yeniden çalışma silmemeli
    assert [h["coupon"] for h in tracker.load()] == ["claude"]
    fids = [p.fixture_id for p in c.picks]
    tracker.settle_from_scores({fids[0]: (3, 0), fids[1]: (4, 1), fids[2]: (1, 1)})
    h = tracker.load()[0]
    assert h["status"] == "kaybetti"
    for x in h["picks"]:
        x.setdefault("score", "")
    lines = cc._history_lines("2026-12-05")
    assert "YATTI" in lines[0] and "seçim isabeti %67" in lines[1] and "net -1.00 birim" in lines[1]


def test_ask_claude_nudges_until_tool_call():
    calls = []

    class C:
        class messages:
            @staticmethod
            def stream(**kw):
                calls.append(kw)
                if len(calls) == 1:
                    msg = NS(stop_reason="end_turn", content=[NS(type="text", text="araştırdım")])
                else:
                    msg = NS(stop_reason="tool_use", content=[NS(type="tool_use", name="submit_coupon", input=DATA)])

                class S:
                    def __enter__(self):
                        return NS(get_final_message=lambda: msg)

                    def __exit__(self, *a):
                        return False
                return S()

    fx = [{"code": "T1", "league": "Süper Lig", "home": "Galatasaray", "away": "Rizespor", "kickoff_tr": "20:00",
           "odds": {"1": 1.35, "X": 5.0, "2": 8.0}}]
    assert cc.ask_claude("2026-12-04", {}, client=C(), fixtures=fx) == DATA
    u = calls[0]["messages"][0]["content"]
    assert "Cuma" in u and "Galatasaray - Rizespor" in u and "1:1.35" in u
    assert cc.ask_claude("2026-12-04", {}, client=C(), fixtures=[])["picks"] == []


def test_line_selections():
    assert tracker.pick_won("Ü3.5", 2, 2) and not tracker.pick_won("Ü3.5", 2, 1)
    assert tracker.pick_won("A1.5", 1, 0) and tracker.pick_won("Ü2.5", 2, 1)
    assert cc.LABEL["Ü3.5"] == "3.5 Üst" and cc.LABEL["A2.5"] == "2.5 Alt"


def test_espn_odds_tolerates_bad_data():
    from kupon import espn
    assert espn._odds({"odds": [None]}) == {}
    assert espn._odds({"odds": None}) == {}
    assert espn._odds({"odds": [{"moneyline": {"home": None, "away": {"close": None}}, "total": None}]}) == {}
    ok = {"odds": [{"moneyline": {"home": {"close": {"odds": "+150"}}, "draw": {"close": {"odds": "+220"}},
                                  "away": {"close": {"odds": "-120"}}}, "overUnder": 2.5,
                    "total": {"over": {"close": {"odds": "-110"}}, "under": {"close": {"odds": "-110"}}}}]}
    assert espn._odds(ok) == {"1": 2.5, "X": 3.2, "2": 1.83, "Ü2.5": 1.91, "A2.5": 1.91}
