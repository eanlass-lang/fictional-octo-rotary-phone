"""Seçim adaylarından Banko / Orta / Value kuponları oluşturur."""
from __future__ import annotations

from dataclasses import dataclass, field

from .engine import Pick


@dataclass
class Coupon:
    name: str
    picks: list[Pick] = field(default_factory=list)

    @property
    def total_odds(self) -> float:
        t = 1.0
        for p in self.picks:
            t *= p.odds
        return round(t, 2)

    @property
    def hit_prob(self) -> float:
        t = 1.0
        for p in self.picks:
            t *= p.prob
        return round(t, 4)


def _eligible(p: Pick, rule: dict, allowed_markets: set[str], sentiment: dict | None) -> bool:
    if p.market not in allowed_markets:
        return False
    if not (rule["min_odds"] <= p.odds <= rule["max_odds"]):
        return False
    if p.prob < rule["min_prob"] or p.edge < rule["min_edge"]:
        return False
    if rule.get("require_model", True) and p.model_prob is None:
        return False
    # Yorumcular bu seçime açıkça karşıysa ele
    if sentiment and sentiment.get(p.selection) == "karşı":
        return False
    return True


def build_coupons(picks: list[Pick], cfg: dict, sentiments: dict | None = None) -> list[Coupon]:
    """Her kupon için en iyi seçimleri al; bir maç sadece bir kuponda ve bir kez yer alır."""
    sentiments = sentiments or {}
    allowed = set(cfg["markets"])
    used: set[int] = set()
    coupons = []
    # Önce value (en seçici), sonra banko, sonra orta
    order = ["value", "banko", "orta"]
    for name in order:
        rule = cfg["coupons"][name]
        cands = [p for p in picks if p.fixture_id not in used
                 and _eligible(p, rule, allowed, sentiments.get(p.fixture_id))]
        key = (lambda p: p.edge) if name == "value" else (lambda p: (p.prob, p.edge))
        cands.sort(key=key, reverse=True)
        chosen, seen = [], set()
        for p in cands:
            if p.fixture_id in seen:
                continue
            chosen.append(p)
            seen.add(p.fixture_id)
            if len(chosen) == rule["picks"]:
                break
        used |= seen
        coupons.append(Coupon(name=name, picks=chosen))
    return [c for n in ("banko", "orta", "value") for c in coupons if c.name == n]


def build_focus_singles(picks: list[Pick], cfg: dict, sentiments: dict | None = None) -> Coupon:
    """Robotun iki dönemde de kârda olduğu liglerden (config: strategy.focus_leagues)
    kupon kriterlerine uyan tüm seçimler — kombine değil, TEKLİ oynanır."""
    focus = set(cfg.get("strategy", {}).get("focus_leagues", []))
    sub = [p for p in picks if p.league in focus]
    chosen = [p for c in build_coupons(sub, cfg, sentiments) for p in c.picks]
    return Coupon(name="odak", picks=sorted(chosen, key=lambda p: p.kickoff))


def build_play(focus: Coupon, used_this_week: int, weekly_max: int) -> Coupon:
    """Gerçekten oynanacaklar: haftalık hakkın kalanı kadar odak tekli, en değerliden başlayarak."""
    left = max(0, weekly_max - used_this_week)
    picks = sorted(focus.picks, key=lambda p: p.edge, reverse=True)[:left]
    return Coupon(name="oyun", picks=sorted(picks, key=lambda p: p.kickoff))


def build_value_double(coupons: list[Coupon]) -> Coupon:
    """Value kuponundan en yüksek değerli iki seçimle ikili kupon."""
    value = next((c for c in coupons if c.name == "value"), None)
    picks = sorted(value.picks, key=lambda p: p.edge, reverse=True)[:2] if value else []
    return Coupon(name="ikili", picks=picks if len(picks) == 2 else [])


# ---------------------------------------------------------------- Korner kuponu
LINE_NAMES = {"toplam": "Toplam", "ev": "Ev", "dep": "Dep"}
# Kilitli dönemde en güçlü sinyal ev/deplasman çizgilerinde; toplam çizgiler ikinci planda
CORNER_PRIORITY = {"ev": 0.02, "dep": 0.02, "toplam": 0.0}


def best_corner_pick(pred: dict, min_prob: float = 0.65) -> dict | None:
    """Bir maç için en güvenli korner seçimi (olasılık ≥ min_prob)."""
    best = None
    for key, v in pred["cizgiler"].items():
        scope, line = key.split("_")
        for side, label, fair in (("ust", "Üst", "adil_ust"), ("alt", "Alt", "adil_alt")):
            p = v[side]
            score = p + CORNER_PRIORITY[scope]
            if p >= min_prob and (best is None or score > best["score"]):
                best = {"score": score, "scope": scope, "line": float(line), "side": side,
                        "selection": f"{LINE_NAMES[scope]} {line} {label}",
                        "prob": round(p, 4), "odds": round(v[fair], 2)}
    return best


def build_corner_coupon(corners: list[dict], picks: int = 3, min_prob: float = 0.65) -> list[dict]:
    """Ayrı korner kuponu: her maçtan en fazla bir seçim, en güvenli `picks` tanesi."""
    cands = []
    for c in corners:
        b = best_corner_pick(c, min_prob)
        if b:
            cands.append(b | {"fixture_id": c["fixture_id"], "league": c.get("league", ""),
                              "home": c["home"], "away": c["away"]})
    cands.sort(key=lambda b: b["score"], reverse=True)
    return [{k: v for k, v in b.items() if k != "score"} for b in cands[:picks]]
