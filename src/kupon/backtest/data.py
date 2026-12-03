"""football-data.co.uk CSV'lerini zaman damgalı olaylara dönüştürür.

Her olayın bir `available_at` anı vardır: bilginin dünyada ilk kez bilinebildiği an.
Ajan yalnızca available_at < karar_anı olan olayları görebilir.

Zaman damgası kuralları (temkinli):
  - Fikstür (kim kiminle ne zaman): maçtan 7 gün önce bilinir.
  - Maç öncesi oranlar: football-data notlarına göre hafta sonu maçları için Cuma öğleden
    sonra, hafta içi maçları için Salı öğleden sonra toplanır. Damga = o gün 17:00 Londra.
  - Sonuç: başlama + 2 saat 30 dk (uzatmalar ve veri gecikmesi payı).
  - Kapanış oranları: ajana HİÇ verilmez; sadece değerlendirme defterinde tutulur.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass

from .. import asian
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
UTC = ZoneInfo("UTC")
RESULT_DELAY = timedelta(hours=2, minutes=30)
FIXTURE_NOTICE = timedelta(days=7)

LEAGUE_NAMES = {
    "E0": "Premier Lig", "E1": "Championship", "SP1": "La Liga", "I1": "Serie A",
    "D1": "Bundesliga", "F1": "Ligue 1", "N1": "Eredivisie", "P1": "Portekiz Ligi", "T1": "Süper Lig",
}


@dataclass(frozen=True)
class FixtureEvent:
    available_at: datetime
    fixture_id: str
    league: str
    kickoff: datetime
    home: str
    away: str


@dataclass(frozen=True)
class OddsEvent:
    available_at: datetime
    fixture_id: str
    odds: tuple  # ((seçim, oran), ...) — değiştirilemez


@dataclass(frozen=True)
class ResultEvent:
    available_at: datetime
    fixture_id: str
    league: str
    kickoff: datetime
    home: str
    away: str
    hg: int
    ag: int
    shots: tuple | None = None   # (HS, AS, HST, AST): maç istatistiği, sonuçla AYNI anda bilinir
    hc: int | None = None   # ev korner (sonuçla aynı damga: maç bitimi)
    ac: int | None = None   # deplasman korner


@dataclass(frozen=True)
class SealedOutcome:
    """Sadece değerlendirme için: ajan bunu asla görmez."""
    fixture_id: str
    hg: int
    ag: int
    closing_odds: tuple
    hc: int | None = None
    ac: int | None = None


def odds_collected_at(kickoff_utc: datetime) -> datetime:
    """Maç öncesi oranların toplandığı an (Londra saatiyle Cuma/Salı 17:00)."""
    local = kickoff_utc.astimezone(LONDON)
    wd = local.weekday()  # Pzt=0 ... Paz=6
    if wd in (1, 2, 3):           # Salı-Perşembe: o haftanın Salısı
        back = wd - 1
    else:                         # Cuma-Pazartesi: en yakın önceki Cuma
        back = (wd - 4) % 7
    day = (local - timedelta(days=back)).date()
    return datetime(day.year, day.month, day.day, 17, 0, tzinfo=LONDON).astimezone(UTC)


def _f(row, *keys):
    for k in keys:
        v = row.get(k, "")
        if v not in ("", None):
            try:
                x = float(v)
                if x > 1:
                    return x
            except ValueError:
                pass
    return None


def _odds(row, closing: bool) -> tuple:
    c = "C" if closing else ""
    spec = {
        "1": [f"Avg{c}H", f"B365{c}H", f"PS{c}H"],
        "X": [f"Avg{c}D", f"B365{c}D", f"PS{c}D"],
        "2": [f"Avg{c}A", f"B365{c}A", f"PS{c}A"],
        "Ü2.5": [f"Avg{c}>2.5", f"B365{c}>2.5", f"P{c}>2.5"],
        "A2.5": [f"Avg{c}<2.5", f"B365{c}<2.5", f"P{c}<2.5"],
    }
    out = []
    for sel, keys in spec.items():
        v = _f(row, *keys)
        if v:
            out.append((sel, v))
    # Asya handikabı: ev sahibi çizgisi (AHh / kapanış AHCh) + iki tarafın ortalama oranı
    try:
        line = float(row.get("AHCh" if closing else "AHh") or "")
    except ValueError:
        line = None
    h, a = _f(row, f"Avg{c}AHH", f"B365{c}AHH"), _f(row, f"Avg{c}AHA", f"B365{c}AHA")
    if line is not None and h and a and abs(line * 4 - round(line * 4)) < 1e-9:
        s1, s2 = asian.selections(line)
        out += [(s1, h), (s2, a)]
    return tuple(out)


def _shots(row) -> tuple | None:
    """Şut / isabetli şut sayıları (yoksa None)."""
    try:
        return tuple(int(float(row[k])) for k in ("HS", "AS", "HST", "AST"))
    except (KeyError, TypeError, ValueError):
        return None


def _int(row, key):
    v = row.get(key, "")
    try:
        return int(float(v)) if v not in ("", None) else None
    except ValueError:
        return None


def load(data_dir: Path, leagues: list[str]):
    """CSV'leri okur → (görünür olaylar listesi, mühürlü sonuçlar sözlüğü)."""
    events, sealed = [], {}
    for path in sorted(data_dir.glob("*.csv")):
        code = path.stem.split("_")[0]
        if code not in leagues:
            continue
        with path.open(encoding="utf-8-sig", errors="replace") as fh:
            for row in csv.DictReader(fh):
                if not row.get("HomeTeam") or not row.get("FTHG"):
                    continue
                try:
                    d = datetime.strptime(row["Date"], "%d/%m/%Y")
                except ValueError:
                    d = datetime.strptime(row["Date"], "%d/%m/%y")
                t = row.get("Time") or "15:00"
                hh, mm = (int(x) for x in t.split(":"))
                kickoff = datetime(d.year, d.month, d.day, hh, mm, tzinfo=LONDON).astimezone(UTC)
                home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
                fid = f"{code}:{kickoff:%Y%m%d%H%M}:{home}:{away}"
                league = LEAGUE_NAMES.get(code, code)
                events.append(FixtureEvent(kickoff - FIXTURE_NOTICE, fid, league, kickoff, home, away))
                pre = _odds(row, closing=False)
                collected = odds_collected_at(kickoff)
                if pre and collected < kickoff:
                    events.append(OddsEvent(collected, fid, pre))
                hg, ag = int(float(row["FTHG"])), int(float(row["FTAG"]))
                hc, ac = _int(row, "HC"), _int(row, "AC")
                if hc is None or ac is None:
                    hc = ac = None
                events.append(ResultEvent(kickoff + RESULT_DELAY, fid, league, kickoff, home, away, hg, ag,
                                          shots=_shots(row), hc=hc, ac=ac))
                sealed[fid] = SealedOutcome(fid, hg, ag, _odds(row, closing=True), hc, ac)
    events.sort(key=lambda e: e.available_at)
    return events, sealed
