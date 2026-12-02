"""Kuponları Telegram'a gönderir."""
from __future__ import annotations

import html
import os
from datetime import datetime

import requests

from .coupon import Coupon

TITLES = {"banko": "🟢 BANKO", "orta": "🟡 ORTA", "value": "🔴 VALUE / SÜRPRİZ"}


def _time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%H:%M")
    except ValueError:
        return ""


def format_message(day: str, coupons: list[Coupon], record: str = "") -> str:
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
