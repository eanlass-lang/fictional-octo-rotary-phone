"""Canlı veri kaynağı (Plan B): football-data.co.uk.

Anahtar/üyelik gerektirmez ve backtest'in kullandığı verinin birebir aynısıdır:
  - fixtures.csv: önümüzdeki maçlar + maç öncesi oranlar
  - mmz4281/<sezon>/<lig>.csv: oynanmış maçların sonuçları (model geçmişi ve kupon sonuçları)
"""
from __future__ import annotations

import csv
import io
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from .backtest.data import LEAGUE_NAMES, LONDON, UTC, _int, _odds, _shots
from .engine import FixtureIn, ResultIn

BASE = "https://www.football-data.co.uk"
CACHE = Path("data/fd_live")


def _get(url: str, path: Path, max_age_h: float) -> str:
    if path.exists() and (time.time() - path.stat().st_mtime) / 3600 < max_age_h:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    for attempt in range(4):
        try:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(r.content)
            return r.content.decode("utf-8-sig", errors="replace")
        except requests.RequestException:
            if attempt == 3:
                if path.exists():
                    return path.read_text(encoding="utf-8-sig", errors="replace")
                raise
            time.sleep(5 * 2 ** attempt)
    raise RuntimeError(url)


def season_codes(now: datetime) -> list[str]:
    """Şimdiki ve önceki sezon kodları, ör. 2026-12 → ['2627', '2526']."""
    y = now.year if now.month >= 7 else now.year - 1
    return [f"{y % 100:02d}{(y + 1) % 100:02d}", f"{(y - 1) % 100:02d}{y % 100:02d}"]


def _kickoff(row) -> datetime:
    try:
        d = datetime.strptime(row["Date"], "%d/%m/%Y")
    except ValueError:
        d = datetime.strptime(row["Date"], "%d/%m/%y")
    hh, mm = (int(x) for x in (row.get("Time") or "15:00").split(":"))
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=LONDON).astimezone(UTC)


def fixture_id(code: str, kickoff: datetime, home: str, away: str) -> str:
    # Saat değişebildiği için kimlikte sadece tarih var
    return f"{code}:{kickoff.astimezone(LONDON):%Y%m%d}:{home}:{away}"


def load_results(leagues: list[str], now: datetime) -> tuple[list[ResultIn], dict]:
    """Oynanmış maçlar → (model geçmişi, {fixture_id: (hg, ag, hc, ac, kapanış oranları)})."""
    history, scores = [], {}
    for season in season_codes(now):
        for code in leagues:
            max_age = 3 if season == season_codes(now)[0] else 24 * 30
            try:
                text = _get(f"{BASE}/mmz4281/{season}/{code}.csv", CACHE / f"{code}_{season}.csv", max_age)
            except requests.RequestException as e:
                print(f"  ! {code} {season} indirilemedi: {e}")
                continue
            for row in csv.DictReader(io.StringIO(text)):
                if not row.get("HomeTeam") or not row.get("FTHG"):
                    continue
                k = _kickoff(row)
                if k + timedelta(hours=2, minutes=30) >= now:   # backtest ile aynı kural
                    continue
                home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
                hg, ag = int(float(row["FTHG"])), int(float(row["FTAG"]))
                hc, ac = _int(row, "HC"), _int(row, "AC")
                if hc is None or ac is None:
                    hc = ac = None
                history.append(ResultIn(LEAGUE_NAMES.get(code, code), home, away, k, hg, ag,
                                        shots=_shots(row), hc=hc, ac=ac))
                scores[fixture_id(code, k, home, away)] = (hg, ag, hc, ac, dict(_odds(row, closing=True)))
    return history, scores


def load_fixtures(leagues: list[str], day: str, tz: str, now: datetime):
    """Belirtilen günün (yerel saat) başlamamış maçları ve oranları."""
    text = _get(f"{BASE}/fixtures.csv", CACHE / "fixtures.csv", 1)
    zone = ZoneInfo(tz)
    fixtures, odds = [], {}
    for row in csv.DictReader(io.StringIO(text)):
        code = (row.get("Div") or "").strip()
        if code not in leagues or not row.get("HomeTeam"):
            continue
        k = _kickoff(row)
        if k.astimezone(zone).date().isoformat() != day or k <= now:
            continue
        o = dict(_odds(row, closing=False))
        if not o:
            continue
        home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
        fid = fixture_id(code, k, home, away)
        fixtures.append(FixtureIn(fid, k, LEAGUE_NAMES.get(code, code), home, away, home, away))
        odds[fid] = o
    return fixtures, odds
