"""Günlük çalışma: önceki kuponları değerlendir → analiz → yorumlar → kupon → Telegram."""
from __future__ import annotations

import argparse
import json
import traceback
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import analyst, claude_coupon, commentary, telegram, tracker
from .coupon import build_corner_coupon, build_coupons, build_focus_singles, build_play, build_value_double
from .engine import Engine


def run_fd(cfg: dict, day: str, now: datetime):
    """Plan B: football-data.co.uk (anahtar gerekmez, backtest ile aynı veri)."""
    from . import live_fd
    leagues = cfg["backtest"]["leagues"]
    print("Sonuçlar indiriliyor")
    history, scores = live_fd.load_results(leagues, now)
    tracker.settle_from_scores(scores)
    analyst.settle(scores)
    print(f"  {len(history)} oynanmış maç")
    fixtures, odds = live_fd.load_fixtures(leagues, day, cfg["timezone"], now)
    print(f"{day}: {len(fixtures)} maç (oranlı)")
    corner_preds = []
    if cfg.get("corners", {}).get("enabled", True):
        from .corners import predict_corners
        corner_preds = predict_corners(now, fixtures, history, cfg)
    return Engine(cfg).generate_picks(now, fixtures, odds, history), corner_preds, (fixtures, odds)


def run_api(cfg: dict, day: str, now: datetime):
    """API-Football (anahtar gerekir; sakat/cezalı verisi içerir)."""
    from .analysis import analyse_day
    from .api_football import ApiFootball, BudgetExceeded
    api = ApiFootball(daily_budget=cfg["api"]["daily_request_budget"])
    try:
        tracker.settle(api)
    except BudgetExceeded as e:
        print(f"  ! {e}")
    return analyse_day(api, cfg, day, as_of=now), [], ([], {})


def main() -> None:
    ap = argparse.ArgumentParser(description="Günlük kupon üretici")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--date", help="YYYY-AA-GG (varsayılan: bugün)")
    ap.add_argument("--source", choices=["fd", "api"], default=None,
                    help="Veri kaynağı (varsayılan: config.yaml → data_source)")
    ap.add_argument("--no-send", action="store_true", help="Telegram'a gönderme, sadece yazdır")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    day = args.date or now.astimezone(ZoneInfo(cfg["timezone"])).date().isoformat()
    source = args.source or cfg.get("data_source", "fd")

    picks, corner_preds, (fixtures, odds) = run_fd(cfg, day, now) if source == "fd" else run_api(cfg, day, now)
    print(f"{len(picks)} seçim adayı")

    print("Yorumlar toplanıyor")
    notes = commentary.gather(picks, cfg)
    for p in picks:
        if p.fixture_id in notes:
            p.commentary = notes[p.fixture_id]["summary"]

    stances = {fid: n["stances"] for fid, n in notes.items()}
    coupons = build_coupons(picks, cfg, stances)
    strat = cfg.get("strategy", {})
    focus = build_focus_singles(picks, cfg, stances)
    used = tracker.week_used(day)
    play = build_play(focus, used, strat.get("weekly_max", 5))
    extra = [play, focus]
    if cfg.get("strategy", {}).get("value_double", True):
        extra.append(build_value_double(coupons))
    coupons = extra + coupons
    tracker.record(day, coupons)
    corner_cfg = cfg.get("corners", {})
    corner_picks = build_corner_coupon(corner_preds, corner_cfg.get("coupon_picks", 3),
                                       corner_cfg.get("coupon_min_prob", 0.65)) if corner_preds else []
    kick = {p.fixture_id: p.kickoff for p in picks}
    corner_picks = [c | {"kickoff": kick.get(c["fixture_id"], "")} for c in corner_picks]
    tracker.record_corners(day, corner_picks)

    out = Path("data/daily") / f"{day}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"day": day, "generated_at": now.isoformat(),
                               "picks": [p.to_dict() for p in picks],
                               "corners": corner_preds,
                               "corner_coupon": corner_picks,
                               "commentary": {str(k): v for k, v in notes.items()}},
                              ensure_ascii=False, indent=1))

    msgs = [telegram.format_message(day, coupons, tracker.summary(), stake=strat.get("stake_tl", 1000),
                                    week=(used, strat.get("weekly_max", 5)), money=tracker.money(strat.get("stake_tl", 1000), day))]
    if corner_cfg.get("enabled", True) and corner_preds:
        msgs.append(telegram.format_corner_message(
            day, corner_picks, corner_preds, {p.fixture_id: p.kickoff for p in picks},
            tracker.summary(coupons=("korner",))))
    # Claude bölümleri ek özellik: hata verirlerse normal kupon mesajları yine gönderilir
    if cfg.get("claude_coupon", {}).get("enabled"):
        print("Claude'un kuponu")
        try:
            cmsg = claude_coupon.run(cfg, day)
            if cmsg:
                msgs.insert(0, cmsg)
        except Exception:
            traceback.print_exc()
    if fixtures and cfg.get("analyst", {}).get("enabled"):
        print("Claude yorumcu (deneme)")
        try:
            new = analyst.run(cfg, day, fixtures, odds)
            if new:
                msgs.append(telegram.format_analyst(day, new, analyst.stats(), strat.get("stake_tl", 1000)))
        except Exception:
            traceback.print_exc()
    for msg in msgs:
        if args.no_send:
            print(msg + "\n")
        else:
            telegram.send(msg, cfg.get("telegram", {}).get("channels"))


if __name__ == "__main__":
    main()
