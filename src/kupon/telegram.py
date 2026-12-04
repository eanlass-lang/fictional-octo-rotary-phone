"""Kuponları Telegram'a gönderir."""
from __future__ import annotations

import html
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from .coupon import Coupon, best_corner_pick

TITLES = {"oyun": "💰 BUGÜN OYNANACAKLAR", "odak": "⭐ ODAK TEKLİLER (Süper Lig + Bundesliga)", "value": "🔴 VALUE TEKLİLER",
          "ikili": "🎯 VALUE İKİLİ", "banko": "🟢 BANKO (kombine)", "orta": "🟡 ORTA (kombine)"}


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


def sel_label(sel: str, home: str = "", away: str = "") -> str:
    if sel.startswith("AH"):
        side, line = sel.split()
        return f"Asya {'Ev' if side == 'AH1' else 'Dep'} {line}"
    return {"1": "MS 1", "X": "MS X", "2": "MS 2"}.get(sel, sel)


ORDER = ("oyun", "odak", "value", "ikili", "banko", "orta")
NOTES = {
    "odak": "Takip amaçlı: oynanacaklar yukarıda (haftalık hak dolunca buradakiler oynanmaz).",
    "value": "Takip amaçlı, oynamıyoruz (son 3 ayda zararda).",
    "ikili": "Takip amaçlı, oynamıyoruz.",
    "banko": "Takip amaçlı, oynamıyoruz (kombineler testte zararda).",
    "orta": "Takip amaçlı, oynamıyoruz (kombineler testte zararda).",
}


def format_message(day: str, coupons: list[Coupon], record: str = "", stake: float = 1000,
                   week: tuple | None = None, money: str = "") -> str:
    e = html.escape
    lines = [f"<b>⚽ Günün Kuponları – {day}</b>"]
    if money:
        lines.append(f"<b>{e(money)}</b>")
    if record:
        lines.append(f"<i>{e(record)}</i>")
    by = {c.name: c for c in coupons}
    for name in ORDER:
        c = by.get(name)
        if c is None:
            continue
        lines.append("")
        if name == "oyun":
            used, mx = week or (0, 5)
            if not c.picks:
                reason = "bu haftanın hakkı doldu" if used >= mx else "bugün kriterlere uyan odak maçı yok"
                lines.append(f"<b>{TITLES[name]}</b>: yok ({reason}, haftalık {used}/{mx})")
                continue
            amount = f"{stake:,.0f}".replace(",", ".")
            lines.append(f"<b>{TITLES[name]}</b> — her biri <b>{amount} TL</b>, tekli "
                         f"(haftalık hak {used + len(c.picks)}/{mx})")
            for p in c.picks:
                lines.append(f"• {_time(p.kickoff)} {e(p.home)} – {e(p.away)} <i>({e(p.league)})</i>")
                lines.append(f"   ➜ <b>{e(sel_label(p.selection))}</b> @ {p.odds} (en az {1 / p.prob:.2f}) "
                             f"| olasılık %{p.prob * 100:.0f} | kazanırsa +{stake * (p.odds - 1):,.0f} TL".replace(",", "."))
            continue
        if not c.picks:
            lines.append(f"<b>{TITLES[name]}</b>: bugün kriterlere uyan maç yok")
            continue
        if name in ("odak", "value"):
            lines.append(f"<b>{TITLES[name]}</b>")
        else:
            lines.append(f"<b>{TITLES[name]}</b> — toplam oran <b>{c.total_odds}</b> "
                         f"(tutma ihtimali ~%{c.hit_prob * 100:.0f})")
        lines.append(f"<i>{NOTES[name]}</i>")
        for p in c.picks:
            lines.append(f"• {_time(p.kickoff)} {e(p.home)} – {e(p.away)} "
                         f"<i>({e(p.league)})</i>")
            info = (f"   ➜ <b>{e(sel_label(p.selection))}</b> @ {p.odds} (en az {1 / p.prob:.2f}) "
                    f"| olasılık %{p.prob * 100:.0f}, değer {p.edge * 100:+.0f}%")
            if p.xg_home is not None:
                info += f" | xG {p.xg_home}-{p.xg_away}"
            lines.append(info)
            missing = p.missing_home + p.missing_away
            if missing:
                lines.append(f"   🚑 {e(', '.join(m.split(' – ')[0] for m in missing[:6]))}")
            if p.commentary:
                lines.append(f"   💬 {e(p.commentary)}")
    lines.append("")
    lines.append("<i>\"En az\" oranın altındaysa o maçı oynama. Oranlar piyasa ortalaması; "
                 "birkaç sitede bakıp en yüksek oranı al. Sorumlu oyna.</i>")
    return "\n".join(lines)


ICON = {"kazandı": "✅", "kaybetti": "❌", "iade": "↩️", "yarım kazandı": "🟢", "yarım kaybetti": "🟠",
        "iptal": "⛔", None: "⏳"}
TITLES_PLAIN = {"oyun": "💰 OYNADIKLARIMIZ", "odak": "⭐ ODAK TEKLİLER", "value": "🔴 VALUE TEKLİLER", "ikili": "🎯 VALUE İKİLİ",
                "banko": "🟢 BANKO", "orta": "🟡 ORTA", "korner": "🚩 KORNER",
                "claude": "🎯 CLAUDE'UN KUPONU"}


def format_results(items: list[dict], stake: float = 1000, money: str = "") -> str:
    """Sonuçlanan kuponlar: tuttu mu, maç maç skorlar."""
    e = html.escape
    lines = ["<b>📊 Kupon Sonuçları</b>"]
    for h in items:
        lines.append("")
        title = TITLES_PLAIN.get(h["coupon"], h["coupon"])
        if h["coupon"] in ("oyun", "odak", "value"):
            done = [p for p in h["picks"] if p["result"] not in (None, "iptal")]
            back = sum(p.get("return", p["odds"] if p["result"] == "kazandı" else 0) for p in done)
            w = sum(p["result"] in ("kazandı", "yarım kazandı") for p in done)
            gain = (f"<b>{(back - len(done)) * stake:+,.0f} TL</b>".replace(",", ".") if h["coupon"] == "oyun"
                    else f"<b>{back - len(done):+.2f}</b> birim")
            lines.append(f"<b>{title}</b> ({h['day']}): {w}/{len(done)} tuttu, kâr {gain}")
        else:
            st = h["status"]
            head = {"kazandı": "TUTTU ✅", "kaybetti": "TUTMADI ❌", "kısmi kayıp": "kısmen kaybetti 🟠",
                    "iade": "iade ↩️"}.get(st, st)
            odds = f" — oran {h.get('settled_odds', h['total_odds'])}" if st == "kazandı" else ""
            lines.append(f"<b>{title}</b> ({h['day']}) {head}{odds}")
        for p in h["picks"]:
            score = p.get("corners") and f"korner {p['corners']}" or p.get("score", "")
            lines.append(f"{ICON.get(p['result'], '⏳')} {e(p['home'])} – {e(p['away'])} {e(score)} · "
                         f"{e(sel_label(p['selection']))} @ {p['odds']}")
    if money:
        lines += ["", f"<b>{e(money)}</b>"]
    return "\n".join(lines)


def format_preview(blocks: list[dict]) -> str:
    """Maç önü: kadro açıklandı, düzenli oyunculardan eksikler, son haber başlıkları."""
    e = html.escape
    lines = ["<b>📋 Maç Önü Bilgileri</b>"]
    for b in blocks:
        lines.append("")
        lines.append(f"<b>{_time(b['kickoff'])} {e(b['home'])} – {e(b['away'])}</b>")
        for sel in b["selections"]:
            lines.append(f"   🎯 Seçimimiz: {e(sel)}")
        if b.get("lineups"):
            lines.append("   ✅ İlk 11'ler açıklandı")
        else:
            lines.append("   ⏳ İlk 11'ler henüz açıklanmadı")
        for team, names in b.get("missing", {}).items():
            if names:
                lines.append(f"   🚑 {e(team)}: düzenli oynayıp bugün ilk 11'de yok → {e(', '.join(names[:6]))}")
        for t in b.get("news", []):
            lines.append(f"   📰 {e(t)}")
    lines.append("")
    lines.append("<i>Önemli bir oyuncu eksikse seçimi tekrar düşün.</i>")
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


def format_analyst(day: str, new: list[dict], st: dict, stake: float = 1000) -> str:
    """Claude yorumcu: her maç için bulduğu haberler + yorumu, kağıt bahisler ve karne (para yok)."""
    e = html.escape
    pct = lambda d: " · ".join(f"{k} %{d[k] * 100:.0f}" for k in ("1", "X", "2") if k in d)
    lines = [f"🧠 <b>CLAUDE YORUMCU</b> ({day})",
             "<i>Deneme: Claude'un kağıt üzerindeki bahislerine para koymuyoruz.</i>", ""]
    for r in sorted(new, key=lambda r: r["kickoff"]):
        lines.append(f"⚽ <b>{_time(r['kickoff'])} {e(r['home'])} - {e(r['away'])}</b> ({e(r.get('league', ''))})")
        lines.append(f"Piyasa: {pct(r['market'])}")
        lines.append(f"Claude: {pct(r['claude'])}")
        for n in r.get("news", [])[:4]:
            lines.append(f"• {e(n)}")
        lines.append(f"💬 <i>{e(r['summary'])}</i>")
        p = r.get("paper")
        if p:
            s_ = p["selection"]
            lines.append(f"🎯 Kağıt bahis: <b>{e(sel_label(s_))}</b> @ {p['odds']:.2f} "
                         f"(Claude %{r['claude'][s_] * 100:.0f} / piyasa %{r['market'][s_] * 100:.0f})")
        lines.append("")
    if not new:
        lines += ["Bugün yorumlanacak maç yok.", ""]
    if st.get("n"):
        better = st["ll_claude"] < st["ll_market"]
        lines.append(f"📊 Karne: {st['n']} maç sonuçlandı · isabet "
                     f"{'piyasadan iyi ✅' if better else 'piyasadan kötü ❌'} "
                     f"({st['ll_claude']:.3f} / {st['ll_market']:.3f}, düşük iyi)")
        if st.get("bets"):
            amount = f"{st['profit_tl']:+,}".replace(",", ".")
            lines.append(f"💵 Kağıt bahis: {st['bets']} bahis, {st['bets_won']} tuttu, {amount} TL")
    else:
        lines.append("📊 Karne: henüz sonuçlanan maç yok.")
    return "\n".join(lines)
