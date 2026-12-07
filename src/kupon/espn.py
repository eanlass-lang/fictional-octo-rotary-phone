"""ESPN açık verisi (anahtarsız): kadrolar, eksik düzenli oyuncular, maç sonu skor + korner.

football-data sonuçları bir-iki gün gecikebilir; ESPN maç biter bitmez skor ve korner verir.
Bu modül sadece CANLI kullanım içindir (backtest'te kullanılmaz: geçmiş kadro verisi yok).
"""
from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
SLUGS = {"E0": "eng.1", "E1": "eng.2", "SP1": "esp.1", "I1": "ita.1", "D1": "ger.1",
         "F1": "fra.1", "N1": "ned.1", "P1": "por.1", "T1": "tur.1"}
FINISHED = {"STATUS_FULL_TIME", "STATUS_FINAL", "STATUS_FINAL_AET", "STATUS_FINAL_PEN"}
VOID = {"STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED", "STATUS_FORFEIT"}
_STOP = {"fc", "cf", "ac", "sc", "afc", "as", "ss", "us", "sv", "vfl", "vfb", "fk", "sk", "bk",
         "cd", "ud", "rc", "rcd", "club", "de", "the", "1", "ca", "ogc", "stade", "real"}


def _get(url: str, params: dict | None = None) -> dict:
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def _norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    words = [w for w in s.split() if w not in _STOP]
    return " ".join(words) or s.strip()


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def _team_sim(name: str, team: dict) -> float:
    return max(_sim(name, team.get(k, "") or "") for k in ("displayName", "shortDisplayName", "name", "location"))


def find_event(code: str, kickoff: datetime, home: str, away: str) -> dict | None:
    """football-data maçını ESPN etkinliğine eşle (aynı gün ±3 saat, isim benzerliği)."""
    slug = SLUGS.get(code)
    if not slug:
        return None
    best, best_s = None, 0.0
    for day in {kickoff.date(), (kickoff - timedelta(hours=6)).date()}:
        try:
            data = _get(f"{BASE}/{slug}/scoreboard", {"dates": f"{day:%Y%m%d}"})
        except requests.RequestException:
            continue
        for e in data.get("events", []):
            try:
                t = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if abs((t - kickoff).total_seconds()) > 3 * 3600:
                continue
            comp = {c["homeAway"]: c["team"] for c in e["competitions"][0]["competitors"]}
            s = (_team_sim(home, comp.get("home", {})) + _team_sim(away, comp.get("away", {}))) / 2
            if s > best_s:
                best, best_s = e, s
    if best is None or best_s < 0.6:
        return None
    return {"id": best["id"], "slug": slug, "status": best["status"]["type"]["name"]}


def summary(ev: dict) -> dict:
    return _get(f"{BASE}/{ev['slug']}/summary", {"event": ev["id"]})


def final_score(summ: dict) -> tuple | None:
    """Bitmiş maç → (hg, ag, hc, ac); korner yoksa hc=ac=None. Bitmemişse None."""
    comp = summ["header"]["competitions"][0]
    status = comp["status"]["type"]["name"]
    if status in VOID:
        return ("iptal",)
    if status not in FINISHED:
        return None
    score = {c["homeAway"]: int(c["score"]) for c in comp["competitors"]}
    corners = {}
    for t in summ.get("boxscore", {}).get("teams", []):
        side = t.get("homeAway")
        for s in t.get("statistics", []):
            if s.get("name") == "wonCorners":
                try:
                    corners[side] = int(float(s["displayValue"]))
                except (TypeError, ValueError):
                    pass
    return score["home"], score["away"], corners.get("home"), corners.get("away")


def _starters(summ: dict) -> dict:
    out = {}
    for r in summ.get("rosters", []):
        names = [p["athlete"]["displayName"] for p in r.get("roster", []) if p.get("starter")]
        if names:
            out[str(r["team"]["id"])] = {"team": r["team"]["displayName"], "side": r.get("homeAway"),
                                         "starters": names}
    return out


def lineups(summ: dict) -> dict:
    """{team_id: {team, side, starters}} — kadro açıklanmadıysa boş."""
    return _starters(summ)


def missing_regulars(ev: dict, summ: dict, last_n: int = 3) -> dict:
    """Son maçlarda düzenli ilk 11'de olup bugün ilk 11'de olmayan oyuncular.
    Kadro açıklanmadıysa boş döner."""
    today = _starters(summ)
    if not today:
        return {}
    out = {}
    for block in summ.get("lastFiveGames", []):
        tid = str(block.get("team", {}).get("id"))
        if tid not in today:
            continue
        counts: dict[str, int] = {}
        used = 0
        for g in block.get("events", [])[:last_n]:
            try:
                st = _starters(_get(f"{BASE}/{ev['slug']}/summary", {"event": g["id"]})).get(tid)
            except requests.RequestException:
                continue
            if st:
                used += 1
                for n in st["starters"]:
                    counts[n] = counts.get(n, 0) + 1
        if used >= 2:
            need = max(2, used - 1)
            regs = [n for n, c in counts.items() if c >= need]
            out[tid] = [n for n in regs if n not in today[tid]["starters"]]
    return out


def headlines(home: str, away: str, limit: int = 3, max_age_h: int = 72, now: datetime | None = None) -> list[str]:
    """Google News'ten maçla ilgili son başlıklar (Türkçe)."""
    q = quote_plus(f'"{home}" "{away}"')
    try:
        r = requests.get(f"https://news.google.com/rss/search?q={q}&hl=tr&gl=TR&ceid=TR:tr", timeout=30)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except (requests.RequestException, ET.ParseError):
        return []
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        try:
            pub = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            pub = None
        if now and pub and (now - pub).total_seconds() > max_age_h * 3600:
            continue
        if title:
            out.append(title)
        if len(out) >= limit:
            break
    return out


LEAGUE_TR = {"E0": "Premier Lig", "E1": "Championship", "SP1": "La Liga", "I1": "Serie A", "D1": "Bundesliga",
             "F1": "Ligue 1", "N1": "Eredivisie", "P1": "Liga Portugal", "T1": "Süper Lig"}


def _dec(american: str | None) -> float | None:
    """Amerikan oranı (+400 / -215) → ondalık oran."""
    try:
        a = float(str(american).replace("+", ""))
    except (TypeError, ValueError):
        return None
    if a == 0:
        return None
    return round(1 + (a / 100 if a > 0 else 100 / -a), 2)


def _odds(comp: dict) -> dict:
    """ESPN oran bloğu; eksik/bozuk veride ne varsa onu döndürür, asla hata vermez."""
    try:
        return _parse_odds(comp)
    except (AttributeError, TypeError, KeyError, IndexError, ValueError):
        return {}


def _parse_odds(comp: dict) -> dict:
    out = {}
    for o in (comp.get("odds") or [])[:1]:
        if not isinstance(o, dict):
            continue
        ml = o.get("moneyline") or {}
        for side, key in (("home", "1"), ("draw", "X"), ("away", "2")):
            v = _dec(((ml.get(side) or {}).get("close") or {}).get("odds"))
            if v:
                out[key] = v
        tot = o.get("total") or {}
        line = o.get("overUnder")
        ov = _dec(((tot.get("over") or {}).get("close") or {}).get("odds"))
        un = _dec(((tot.get("under") or {}).get("close") or {}).get("odds"))
        if line and ov and un:
            out[f"Ü{line}"], out[f"A{line}"] = ov, un
    return out


def day_fixtures(day: str, tz: str = "Europe/Istanbul") -> list[dict]:
    """Verilen günün (yerel saat) başlamamış maçları + DraftKings oranları (varsa)."""
    from datetime import date
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(tz)
    d = date.fromisoformat(day)
    out, seen = [], set()
    for code, slug in SLUGS.items():
        for q in (d - timedelta(days=1), d, d + timedelta(days=1)):
            try:
                data = _get(f"{BASE}/{slug}/scoreboard", {"dates": f"{q:%Y%m%d}"})
            except requests.RequestException:
                continue
            for e in data.get("events", []):
                if e["id"] in seen:
                    continue
                try:
                    k = datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(zone)
                except (KeyError, ValueError):
                    continue
                if k.date() != d or e["status"]["type"]["name"] in VOID:
                    continue
                seen.add(e["id"])
                comp = e["competitions"][0]
                teams = {c["homeAway"]: c["team"]["displayName"] for c in comp["competitors"]}
                out.append({"code": code, "league": LEAGUE_TR[code], "home": teams.get("home", ""),
                            "away": teams.get("away", ""), "kickoff_tr": k.strftime("%H:%M"),
                            "odds": _odds(comp)})
    return sorted(out, key=lambda m: (m["kickoff_tr"], m["league"]))
