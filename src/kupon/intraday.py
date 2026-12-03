"""Gün içi çalışma (yarım saatte bir): maç önü bilgileri ve kupon sonuçları.

1) Maç önü: kuponumuzdaki maçlardan 30-100 dk içinde başlayacak olanlar için ilk 11'ler
   açıklandı mı, düzenli oynayıp bugün ilk 11'de olmayan oyuncular, son haber başlıkları.
2) Sonuçlar: biten maçları ESPN'den (skor + korner) sonuçlandırır; sonucu kesinleşen
   kuponları "tuttu / tutmadı" olarak paylaşır.

Kullanım: PYTHONPATH=src python -m kupon.intraday [--no-send]
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from zoneinfo import ZoneInfo

import requests
import yaml

from . import espn, telegram, tracker

STATE = Path("data/intraday_state.json")


def _load_state() -> dict:
    s = json.loads(STATE.read_text()) if STATE.exists() else {}
    return {"previewed": s.get("previewed", []), "reported": s.get("reported", [])}


def _kickoff(p: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(p["kickoff"])
    except (KeyError, ValueError, TypeError):
        return None


def _code(fid: str) -> str:
    return str(fid).split(":")[0]


def previews(items: list[dict], state: dict, now: datetime) -> list[dict]:
    """30-100 dk içinde başlayacak kupon maçları için maç önü blokları."""
    matches: dict[str, dict] = {}
    for h in items:
        for p in h["picks"]:
            k = _kickoff(p)
            if p["result"] is not None or k is None or p["fixture_id"] in state["previewed"]:
                continue
            if not (now < k <= now + timedelta(minutes=100)):
                continue
            m = matches.setdefault(p["fixture_id"], {"kickoff": p["kickoff"], "home": p["home"],
                                                     "away": p["away"], "selections": [], "k": k})
            label = telegram.sel_label(p["selection"])
            tag = f"{label} ({telegram.TITLES_PLAIN.get(h['coupon'], h['coupon'])})"
            if tag not in m["selections"]:
                m["selections"].append(tag)
    blocks = []
    for fid, m in sorted(matches.items(), key=lambda x: x[1]["k"]):
        minutes = (m["k"] - now).total_seconds() / 60
        lineup, missing = False, {}
        try:
            ev = espn.find_event(_code(fid), m["k"], m["home"], m["away"])
            if ev:
                summ = espn.summary(ev)
                lu = espn.lineups(summ)
                lineup = bool(lu)
                if lu:
                    names = {tid: v["team"] for tid, v in lu.items()}
                    missing = {names[t]: v for t, v in espn.missing_regulars(ev, summ).items() if v}
        except requests.RequestException as e:
            print(f"  ! ESPN {fid}: {e}")
        if not lineup and minutes > 35:
            continue          # kadro henüz yok; bir sonraki çalışmada tekrar bak
        m["lineups"], m["missing"] = lineup, missing
        m["news"] = espn.headlines(m["home"], m["away"], now=now)
        blocks.append(m)
        state["previewed"].append(fid)
    return blocks


def espn_results(items: list[dict], now: datetime) -> dict:
    """Bekleyen seçimlerin maçları bittiyse ESPN'den skor + korner."""
    out, seen = {}, set()
    for h in items:
        for p in h["picks"]:
            k = _kickoff(p)
            fid = p["fixture_id"]
            if p["result"] is not None or k is None or fid in seen or now < k + timedelta(minutes=110):
                continue
            seen.add(fid)
            try:
                ev = espn.find_event(_code(fid), k, p["home"], p["away"])
                res = espn.final_score(espn.summary(ev)) if ev else None
            except requests.RequestException as e:
                print(f"  ! ESPN {fid}: {e}")
                continue
            if res:
                out[fid] = res
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--now", help="Test için şimdiki zaman (ISO)")
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    channels = cfg.get("telegram", {}).get("channels")
    state = _load_state()

    def send(msg: str) -> None:
        print(msg + "\n") if args.no_send else telegram.send(msg, channels)

    # 1) Sonuçlar
    res = espn_results(tracker.load(), now)
    if res:
        tracker.settle_from_scores(res)
        print(f"{len(res)} maç sonuçlandı")
    recent = {(now - timedelta(days=d)).date().isoformat() for d in range(4)}
    done = [h for h in tracker.load() if h["status"] != "bekliyor" and h["day"] in recent
            and f"{h['day']}:{h['coupon']}" not in state["reported"]]
    if done:
        stake = cfg.get("strategy", {}).get("stake_tl", 1000)
        today = now.astimezone(ZoneInfo(cfg["timezone"])).date().isoformat()
        send(telegram.format_results(done, stake, tracker.money(stake, today)))
        state["reported"] += [f"{h['day']}:{h['coupon']}" for h in done]

    # 2) Maç önü
    blocks = previews(tracker.load(), state, now)
    if blocks:
        send(telegram.format_preview(blocks))

    state["previewed"] = state["previewed"][-300:]
    state["reported"] = state["reported"][-300:]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
