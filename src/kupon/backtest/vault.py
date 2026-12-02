"""Zaman kasası: ajanın sadece geçmişi görmesini garanti eden tek kapı."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime

from ..engine import FixtureIn, ResultIn
from .data import FixtureEvent, OddsEvent, ResultEvent


class LookaheadError(AssertionError):
    pass


@dataclass(frozen=True)
class Snapshot:
    """Karar anında dünyanın bilinen hali. Sadece okunur."""
    as_of: datetime
    fixtures: dict          # fixture_id -> FixtureIn
    odds: dict              # fixture_id -> {seçim: oran}
    history: tuple          # ResultIn, ...
    finished_ids: frozenset


class Vault:
    def __init__(self, events: list):
        self._events = sorted(events, key=lambda e: e.available_at)
        self._times = [e.available_at for e in self._events]

    def snapshot(self, t: datetime) -> Snapshot:
        # bisect_left: available_at == t olan olay bile GÖRÜNMEZ (kesin "önce")
        visible = self._events[:bisect_left(self._times, t)]
        fixtures, odds, history, finished = {}, {}, [], set()
        for e in visible:
            if not e.available_at < t:
                raise LookaheadError(f"{e} karar anından ({t}) önce değil")
            if isinstance(e, FixtureEvent):
                fixtures[e.fixture_id] = FixtureIn(e.fixture_id, e.kickoff, e.league, e.home, e.away,
                                                   e.home, e.away)
            elif isinstance(e, OddsEvent):
                odds[e.fixture_id] = dict(e.odds)
            elif isinstance(e, ResultEvent):
                if e.kickoff >= t:
                    raise LookaheadError(f"Başlamamış maçın sonucu görünür: {e.fixture_id}")
                history.append(ResultIn(e.league, e.home, e.away, e.kickoff, e.hg, e.ag,
                                        shots=e.shots, hc=e.hc, ac=e.ac))
                finished.add(e.fixture_id)
        return Snapshot(t, fixtures, odds, tuple(history), frozenset(finished))
