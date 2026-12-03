"""Kuponları Telegram'a gönderir."""
from __future__ import annotations

import html
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from .coupon import Coupon, best_corner_pick

TITLES = {"banko": "🟢 BANKO", "orta": "🟡 ORTA", "value": "🔴 VALUE / SÜRPRİZ"}


LOCAL_TZ = ZoneInfo("Europe/Istanbul")   # Türkiye ve Moskova saati (UTC+3)


def _time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(LOCAL_TZ).strftime("%H:%M")
    except ValueError:
        return ""


def corner_section(corners: list[dict], kickoffs: dict, limit: int = 10) -> list[str]:
    e = html.escape
    rows = sorted(((kickoffs.get(c["fixture_id"], ""), c, best_corner_pick(c)) for c in corners),
                  key=lambda r: r[0])
    out = ["", "<b>📋 Maç maç korner beklentisi</b>"]
    for ko, c, b in rows[:limit]:
        out.append(f"• {_time(ko) if ko else ''} {e(c['home'])} – {e(c['away'])}: "
                   f"beklenen {c['beklenen_ev']:.1f} – {c['beklenen_dep']:.1f} (toplam {c['beklenen_toplam']:.1f})")
        if b:
            out.append(f"   ➜ {e(b['selection'])} %{b['prob'] * 100:.0f} | adil oran {b['odds']:.2f}")
    return out


def format_corner_message(day: str, picks: list[dict], corners: list[dict],
                          kickoffs: dict | None = None, record: str = "") -> str:
    e = html.escape
    kickoffs = kickoffs or {}
    lines = [f"<b>🚩 Günün Korner Kuponu – {day}</b>"]
    if record:
        lines.append(f"<i>{e(record)}</i>")
    lines.append("")
    if not picks:
        lines.append("Bugün %65 üstü güvenli korner seçimi yok.")
    else:
        total, hit = 1.0, 1.0
        for p in picks:
            total *= p["odds"]
            hit *= p["prob"]
        lines.append(f"<b>🚩 KORNER</b> — adil toplam oran <b>{total:.2f}</b> (tutma ihtimali ~%{hit * 100:.0f})")
        for p in sorted(picks, key=lambda p: kickoffs.get(p["fixture_id"], "")):
            ko = kickoffs.get(p["fixture_id"], "")
            lines.append(f"• {_time(ko) if ko else ''} {e(p['home'])} – {e(p['away'])} <i>({e(p['league'])})</i>")
            lines.append(f"   ➜ <b>{e(p['selection'])}</b> | olasılık %{p['prob'] * 100:.0f}, adil oran {p['odds']:.2f}")
    if corners:
        lines += corner_section(corners, kickoffs)
    lines.append("")
    lines.append("<i>Korner oranı verisi yok: sitedeki oran adil orandan yüksekse oyna, düşükse geç. "
                 "Sorumlu oyna.</i>")
    return "\n".join(lines)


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


def send(text: str, extra_chats: list | None = None) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    # Virgülle birden fazla hedef verilebilir: ör. "123456789,@kanaladi"; config'teki kanallar da eklenir
    chats = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
    chats += [str(c).strip() for c in (extra_chats or []) if str(c).strip() and str(c).strip() not in chats]
    if not token or not chats:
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
    errors = []
    for chat in chats:
        try:
            for c in chunks:
                r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                  json={"chat_id": chat, "text": c, "parse_mode": "HTML",
                                        "disable_web_page_preview": True}, timeout=30)
                r.raise_for_status()
        except requests.RequestException as ex:   # bir hedef bozuksa diğerlerine yine gönder
            print(f"  ! Telegram hedefi {chat}: {getattr(ex.response, 'text', ex)}")
            errors.append(chat)
    if errors and len(errors) == len(chats):
        raise RuntimeError("Telegram'a hiçbir hedefe gönderilemedi")
