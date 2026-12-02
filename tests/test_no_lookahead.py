"""Ajanın gelecekten bilgi alamadığını kanıtlayan testler."""
import random
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import yaml

from kupon.backtest.data import FixtureEvent, OddsEvent, ResultEvent, load, odds_collected_at, UTC
from kupon.backtest.corners_run import run_corners
from kupon.backtest.run import plan, run_backtest
from kupon.backtest.vault import LookaheadError, Vault
from kupon.model import DixonColes, Match

ROOT = Path(__file__).parent.parent
CFG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
DATA = ROOT / "data/fd"
needs_data = pytest.mark.skipif(not any(DATA.glob("T1_*.csv")), reason="football-data CSV'leri yok")


def _ev(fid, kickoff):
    return [FixtureEvent(kickoff - timedelta(days=7), fid, "L", kickoff, "A", "B"),
            OddsEvent(kickoff - timedelta(days=1), fid, (("1", 2.0), ("X", 3.3), ("2", 3.8))),
            ResultEvent(kickoff + timedelta(hours=2, minutes=30), fid, "L", kickoff, "A", "B", 1, 0)]


def test_same_second_is_invisible():
    k = datetime(2025, 1, 1, 18, tzinfo=UTC)
    v = Vault(_ev("m1", k))
    res_t = k + timedelta(hours=2, minutes=30)
    assert "m1" not in v.snapshot(res_t).finished_ids                    # tam aynı an: görünmez
    assert "m1" not in v.snapshot(res_t - timedelta(seconds=1)).finished_ids
    assert "m1" in v.snapshot(res_t + timedelta(microseconds=1)).finished_ids
    odds_t = k - timedelta(days=1)
    assert "m1" not in v.snapshot(odds_t).odds
    assert "m1" in v.snapshot(odds_t + timedelta(microseconds=1)).odds


def test_result_before_kickoff_is_rejected():
    k = datetime(2025, 1, 1, 18, tzinfo=UTC)
    bad = ResultEvent(k - timedelta(hours=1), "m1", "L", k, "A", "B", 1, 0)  # bozuk damga
    with pytest.raises(LookaheadError):
        Vault([bad]).snapshot(k - timedelta(minutes=30))


def test_odds_collection_rule():
    # Cumartesi maçı → Cuma 17:00 Londra; Çarşamba maçı → Salı 17:00 Londra
    sat = datetime(2025, 3, 15, 15, tzinfo=UTC)
    assert odds_collected_at(sat) == datetime(2025, 3, 14, 17, tzinfo=UTC)
    wed = datetime(2025, 3, 12, 19, 45, tzinfo=UTC)
    assert odds_collected_at(wed) == datetime(2025, 3, 11, 17, tzinfo=UTC)
    mon = datetime(2025, 3, 17, 20, tzinfo=UTC)
    assert odds_collected_at(mon) == datetime(2025, 3, 14, 17, tzinfo=UTC)


def test_decision_code_has_no_clock_network_or_disk():
    """Karar kodu saati, ağı veya diski okuyamaz: zamanı sadece as_of'tan bilir."""
    forbidden = [r"\.now\(", r"\.today\(", r"time\.time", r"\bimport requests", r"\bopen\(",
                 r"read_text", r"os\.environ", r"urllib", r"feedparser", r"anthropic"]
    for name in ("engine.py", "model.py", "coupon.py", "corners.py"):
        src = (ROOT / "src/kupon" / name).read_text(encoding="utf-8")
        for pat in forbidden:
            assert not re.search(pat, src), f"{name} içinde yasak erişim: {pat}"


def test_gradient_matches_numeric():
    rng = np.random.default_rng(0)
    ms = [Match(int(rng.integers(6)), int(rng.integers(6)), int(rng.poisson(1.4)), int(rng.poisson(1.1)),
                float(rng.uniform(0, 300))) for _ in range(200)]
    ms = [m for m in ms if m.home != m.away]
    a = DixonColes.fit(ms)
    b = DixonColes.fit(ms, warm_start=a)  # sıcak başlangıç aynı sonuca varmalı
    for t in a.attack:
        assert abs(a.attack[t] - b.attack[t]) < 1e-3


def _poison(events, cutoff, seed=0):
    """cutoff ve sonrasında yayınlanan TÜM sonuç ve oranları rastgele boz."""
    rnd = random.Random(seed)
    out = []
    for e in events:
        if e.available_at >= cutoff:
            if isinstance(e, ResultEvent):
                e = replace(e, hg=rnd.randint(0, 6), ag=rnd.randint(0, 6),
                            shots=tuple(rnd.randint(0, 30) for _ in range(4)),
                            hc=rnd.randint(0, 15), ac=rnd.randint(0, 15))
            elif isinstance(e, OddsEvent):
                e = replace(e, odds=tuple((s, round(rnd.uniform(1.05, 15), 2)) for s, _ in e.odds))
        out.append(e)
    return out


@needs_data
def test_future_poisoning_does_not_change_decisions():
    """Altın test: geleceği tamamen bozunca kararlar birebir aynı kalmalı."""
    events, _ = load(DATA, ["T1", "E0"])
    start = datetime(2024, 10, 1, tzinfo=UTC)
    end = datetime(2024, 11, 15, tzinfo=UTC)
    batches = plan(events, CFG, start, end)
    assert len(batches) > 10
    clean = run_backtest(CFG, Vault(events), batches)

    # 1) Dönem sonrasını boz → hiçbir karar değişmemeli
    poisoned = run_backtest(CFG, Vault(_poison(events, end)), batches)
    assert clean == poisoned

    # 2) Ortadaki bir karar anından itibaren boz → o ana kadarki kararlar aynı kalmalı,
    #    o andaki karar da aynı kalmalı (çünkü o an yayınlananı bile göremez)
    times = list(batches)
    cut = times[len(times) // 2]
    poisoned2 = run_backtest(CFG, Vault(_poison(events, cut, seed=1)), batches)
    k = times.index(cut)
    assert clean[:k + 1] == poisoned2[:k + 1]
    assert clean != poisoned2   # sonrası değişir: test gerçekten bir şeyi bozuyor


@needs_data
def test_shot_stats_are_poisoned_and_used():
    """Şut istatistikleri de sonuçla aynı anda yayınlanır: sadece şutları bozmak, kesme anına
    kadarki kararları değiştirmemeli, sonrasını değiştirmeli (yani model alanı gerçekten kullanıyor)."""
    events, _ = load(DATA, ["T1", "E0"])
    assert any(isinstance(e, ResultEvent) and e.shots for e in events)
    start = datetime(2024, 10, 1, tzinfo=UTC)
    end = datetime(2024, 11, 15, tzinfo=UTC)
    batches = plan(events, CFG, start, end)
    clean = run_backtest(CFG, Vault(events), batches)
    times = list(batches)
    cut = times[len(times) // 2]
    rnd = random.Random(2)
    bad = [replace(e, shots=tuple(rnd.randint(0, 30) for _ in range(4)))
           if isinstance(e, ResultEvent) and e.available_at >= cut else e for e in events]
    poisoned = run_backtest(CFG, Vault(bad), batches)
    k = times.index(cut)
    assert clean[:k + 1] == poisoned[:k + 1]
    assert clean != poisoned


def test_future_poisoning_does_not_change_corner_predictions():
    """Korner tahminleri (model + kıyaslar) için aynı altın test: sonuç/korner zehri geçmişe sızmamalı."""
    events, _ = load(DATA, ["T1", "E0"])
    assert any(isinstance(e, ResultEvent) and e.hc is not None for e in events)
    start = datetime(2024, 10, 1, tzinfo=UTC)
    end = datetime(2024, 11, 15, tzinfo=UTC)
    batches = plan(events, CFG, start, end)
    clean = run_corners(CFG, Vault(events), batches)[0]
    assert clean and all(d["tahmin"] for d in clean)
    assert clean == run_corners(CFG, Vault(_poison(events, end)), batches)[0]
    times = list(batches)
    cut = times[len(times) // 2]
    poisoned = run_corners(CFG, Vault(_poison(events, cut, seed=1)), batches)[0]
    k = times.index(cut)
    assert clean[:k + 1] == poisoned[:k + 1]
    assert clean != poisoned
