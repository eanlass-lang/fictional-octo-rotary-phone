"""Günlük çalışma: önceki kuponları değerlendir → analiz → yorumlar → kupon → Telegram."""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import commentary, telegram, tracker
from .analysis import analyse_day
from .api_football import ApiFootball, BudgetExceeded
from .coupon import build_coupons


def main() -> None:
    ap = argparse.ArgumentParser(description="Günlük kupon üretici")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--date", help="YYYY-AA-GG (varsayılan: bugün)")
    ap.add_argument("--no-send", action="store_true", help="Telegram'a gönderme, sadece yazdır")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    day = args.date or datetime.now(ZoneInfo(cfg["timezone"])).date().isoformat()
    api = ApiFootball(daily_budget=cfg["api"]["daily_request_budget"])

    print("Önceki kuponlar kontrol ediliyor")
    try:
        tracker.settle(api)
    except BudgetExceeded as e:
        print(f"  ! {e}")

    picks = analyse_day(api, cfg, day)
    print(f"{len(picks)} seçim adayı")

    print("Yorumlar toplanıyor")
    notes = commentary.gather(picks, cfg)
    for p in picks:
        if p.fixture_id in notes:
            p.commentary = notes[p.fixture_id]["summary"]

    coupons = build_coupons(picks, cfg, {fid: n["stances"] for fid, n in notes.items()})
    tracker.record(day, coupons)

    out = Path("data/daily") / f"{day}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"day": day, "picks": [p.to_dict() for p in picks],
                               "commentary": {str(k): v for k, v in notes.items()}},
                              ensure_ascii=False, indent=1))

    msg = telegram.format_message(day, coupons, tracker.summary())
    if args.no_send:
        print(msg)
    else:
        telegram.send(msg)
    print(f"Kalan API isteği: {api.remaining()}")


if __name__ == "__main__":
    main()
