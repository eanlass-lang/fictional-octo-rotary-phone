"""Kuponları Telegram'a gönderir."""
from __future__ import annotations

import html
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from .coupon import Coupon

TITLES = {"banko": "🟢 BANKO", "orta": "🟡 ORTA", "value": "🔴 VALUE / SÜRPRİZ"}


LOCAL_TZ = ZoneInfo("Europe/Istanbul")   # Türkiye ve Moskova saati (UTC+3)


def _time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(LOCAL_TZ).strftime("%H:%M")
    except ValueError:
        return ""


LINE_NAMES = {"toplam": "Toplam", "ev": "Ev", "dep": "Dep"}
# Kilitli dönemde en güçlü sinyal ev/deplasman çizgilerinde; toplam çizgiler ikinci planda
CORNER_PRIORITY = {"ev": 0.02, "dep": 0.02, "toplam": 0.0}


def best_corner_pick(pred: dict, min_prob: float = 0.65):
    best = None
    for key, v in pred["cizgiler"].items():
        scope, line = key.split("_")
        for side, label, fair in (("ust", "Üst", "adil_ust"), ("alt", "Alt", "adil_alt")):
            p = v[side]
            score = p + CORNER_PRIORITY[scope]
            if p >= min_prob and (best is None or score > best[0]):
                best = (score, f"{LINE_NAMES[scope]} {line} {label}", p, v[fair])
    return best


def corner_section(corners: list[dict], kickoffs: dict, limit: int = 10) -> list[str]:
    e = html.escape
    rows = []
    for c in corners:
        b = best_corner_pick(c)
        rows.append((kickoffs.get(c["fixture_id"], ""), c, b))
    rows.sort(key=lambda r: r[0])
    out = ["", "<b>🚩 KORNER TAHMİNLERİ</b>"]
    for ko, c, b in rows[:limit]:
        out.append(f"• {_time(ko) if ko else ''} {e(c['home'])} – {e(c['away'])}: "
                   f"beklenen {c['beklenen_ev']:.1f} – {c['beklenen_dep']:.1f} (toplam {c['beklenen_toplam']:.1f})")
        if b:
            out.append(f"   ➜ <b>{e(b[1])}</b> %{b[2] * 100:.0f} | adil oran {b[3]:.2f}")
    out.append("<i>Sitedeki korner oranı adil orandan yüksekse bahis değerli demektir.</i>")
    return out


def format_message(day: str, coupons: list[Coupon], record: str = "",
                   corners: list[dict] | None = None, kickoffs: dict | None = None) -> str:
    e = html.escape
    lines = [f"<b>⚽ Günün Kuponları – {day}</b>"]
    if record:
        lines.append(f"<i>{e(record)}</i>")
    for c in coupons:
        lines.append("")
        if not c.picks:
            lines.append(f"<b>{TITLES[c.name]}</b>: bugün kriterlere uyan maç yok")
            continue
        lines.append(f"<b>{TITLES[c.name]}</b> — toplam oran <b>{c.total_odds}</b> "
                     f"(tutma ihtimali ~%{c.hit_prob * 100:.0f})")
        for p in c.picks:
            lines.append(f"• {_time(p.kickoff)} {e(p.home)} – {e(p.away)} "
                         f"<i>({e(p.league)})</i>")
            info = f"   ➜ <b>{e(p.selection)}</b> @ {p.odds}  | olasılık %{p.prob * 100:.0f}, değer {p.edge * 100:+.0f}%"
            if p.xg_home is not None:
                info += f" | xG {p.xg_home}-{p.xg_away}"
            lines.append(info)
            missing = p.missing_home + p.missing_away
            if missing:
                lines.append(f"   🚑 {e(', '.join(m.split(' – ')[0] for m in missing[:6]))}")
            if p.commentary:
                lines.append(f"   💬 {e(p.commentary)}")
    if corners:
        lines += corner_section(corners, kickoffs or {})
    lines.append("")
    lines.append("<i>Oranlar uluslararası piyasa medyanıdır; İddaa oranını ve MBS'yi kontrol et. "
                 "Sorumlu oyna.</i>")
    return "\n".join(lines)


def send(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("(Telegram ayarlı değil, mesaj konsola yazıldı)\n")
        print(text)
        return
    # Telegram mesaj sınırı 4096 karakter: satır bazında böl
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 4000:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    chunks.append(cur)
    for c in chunks:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": c, "parse_mode": "HTML",
                                "disable_web_page_preview": True}, timeout=30)
        r.raise_for_status()
