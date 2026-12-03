"""Karar motoru: kupon ajanının beyni.

Canlı sistem ve backtest AYNI fonksiyonu çağırır. Fonksiyon saf bir fonksiyondur:
sadece kendisine verilen girdileri kullanır, saat/ağ/disk okumaz. "Şimdi" kavramı
yalnızca `as_of` parametresidir; böylece backtest'te ajana geleceği göstermek imkânsızdır.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from . import asian
from .model import DixonColes, Match, market_probs

MARKET_GROUPS = {"1X2": ["1", "X", "2"], "OU25": ["Ü2.5", "A2.5"], "BTTS": ["KG Var", "KG Yok"]}
SEL_TO_MARKET = {s: m for m, sels in MARKET_GROUPS.items() for s in sels}


def market_groups(odds_or_probs: dict) -> dict[str, list[str]]:
    """Sabit pazarlar + (varsa) bu maçın Asya handikabı çifti."""
    groups = dict(MARKET_GROUPS)
    ah = sorted(s for s in odds_or_probs if asian.is_ah(s))
    if len(ah) == 2 and ah[0].startswith("AH1") and ah[1].startswith("AH2"):
        groups["AH"] = ah
    return groups


def market_of(sel: str) -> str:
    return "AH" if asian.is_ah(sel) else SEL_TO_MARKET[sel]


@dataclass(frozen=True)
class FixtureIn:
    fixture_id: object
    kickoff: datetime
    league: str
    home: object          # takım kimliği (ID veya ad)
    away: object
    home_name: str = ""
    away_name: str = ""


@dataclass(frozen=True)
class ResultIn:
    league: str
    home: object
    away: object
    kickoff: datetime
    hg: int
    ag: int
    shots: tuple | None = None   # (ev şut, dep şut, ev isabetli, dep isabetli); bilinmiyorsa None
    hc: int | None = None   # ev korner (opsiyonel; sadece korner modeli kullanır)
    ac: int | None = None   # deplasman korner


@dataclass
class Pick:
    fixture_id: object
    kickoff: str
    league: str
    home: str
    away: str
    selection: str
    market: str
    odds: float
    model_prob: float | None
    market_prob: float
    prob: float
    edge: float
    xg_home: float | None = None
    xg_away: float | None = None
    missing_home: list[str] = field(default_factory=list)
    missing_away: list[str] = field(default_factory=list)
    commentary: str = ""

    def to_dict(self):
        return asdict(self)


def _power_k(inv: list[float]) -> float:
    """sum(inv_i ** k) = 1 olacak k üssü (ikiye bölme ile; sum monoton azalan)."""
    lo, hi = 0.2, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if sum(x ** mid for x in inv) > 1:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def devig(odds: dict[str, float], method: str = "proportional") -> dict[str, float]:
    """Oranlardan bahis şirketi marjı arındırılmış (adil) olasılıklar.

    proportional: 1/oran'ı toplam ile böler (marjı her seçime orantılı dağıtır).
    power: p_i = (1/oran_i)^k, sum = 1. Marjın daha büyük kısmını sürpriz (yüksek oranlı)
    seçimlere yükler; favori-sürpriz yanlılığını düzeltir ve dev'de Brier'i iyileştirir.
    """
    fair = {}
    for group in market_groups(odds).values():
        if all(s in odds and odds[s] > 1 for s in group):
            inv = [1 / odds[s] for s in group]
            if method == "power":
                k = _power_k(inv)
                inv = [x ** k for x in inv]
            total = sum(inv)
            fair.update({s: p / total for s, p in zip(group, inv)})
    return fair


def _logit(p: float) -> float:
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def combine(fair: dict[str, float], model_p: dict[str, float], mcfg: dict) -> dict[str, float]:
    """Piyasa ve model olasılıklarını birleştirir.

    blend: "logit" (varsayılan) → her pazar grubunda
        z = s * logit(piyasa) + k * (logit(model) - logit(piyasa)),  sonra grup içinde normalize.
      s (market_slope): piyasa kalibrasyonu (s>1: marj arındırılmış oranlar favoriyi hafif hafife alıyor).
      k (model_coef): modelin piyasadan sapmasına verilen ağırlık. Dev döneminde iki yarıda da
      1X2 için NEGATİF çıktı: model piyasadan ayrıştığında piyasa haklı çıkıyor, hatta sonuç
      piyasanın da ötesine gidiyor (piyasa, modelin bilmediği haberi eksik fiyatlıyor).
    blend: "linear" → eski davranış: w*piyasa + (1-w)*model."""
    if mcfg.get("blend", "linear") == "linear":
        return {s: q if s not in model_p else w * q + (1 - w) * model_p[s] for s, q in fair.items()}
    coefs = mcfg.get("blend_coefs", {})
    out: dict[str, float] = {}
    for group, sels in market_groups(fair).items():
        if not all(s in fair for s in sels):
            continue
        c = coefs.get(group, {})
        slope, k = c.get("market_slope", 1.0), c.get("model_coef", 0.0)
        use_model = all(s in model_p for s in sels)
        e = {}
        for s in sels:
            z = slope * _logit(fair[s])
            if use_model:
                z += k * (_logit(model_p[s]) - _logit(fair[s]))
            e[s] = 1 / (1 + math.exp(-z))
        tot = sum(e.values())
        out.update({s: v / tot for s, v in e.items()})
    return out


def injury_multiplier(missing: list[str], per_player: float, cap: float) -> float:
    weight = sum(0.5 if "(şüpheli)" in m else 1.0 for m in missing)
    return 1 - min(weight * per_player, cap)


def _model_matches(rs: list[ResultIn], as_of: datetime, shots_weight: float) -> list[Match]:
    """Sonuçları model maçlarına çevirir. Şut verisi olan maçlarda Poisson hedefi
    (1-a)*gol + a*psödo-xG olur; psödo-xG = c * isabetli şut, c bu bileşenin geçmişinde
    gol/isabetli-şut oranıdır (yalnızca verilen geçmişten). Şut verisi yoksa gerçek gol."""
    c = None
    if shots_weight > 0:
        with_s = [r for r in rs if r.shots is not None]
        sot = sum(r.shots[2] + r.shots[3] for r in with_s)
        if len(with_s) >= 50 and sot > 0:
            c = sum(r.hg + r.ag for r in with_s) / sot
    out = []
    for r in rs:
        days = (as_of - r.kickoff).total_seconds() / 86400
        if c is not None and r.shots is not None:
            th = (1 - shots_weight) * r.hg + shots_weight * c * r.shots[2]
            ta = (1 - shots_weight) * r.ag + shots_weight * c * r.shots[3]
            out.append(Match(r.home, r.away, r.hg, r.ag, days, th, ta))
        else:
            out.append(Match(r.home, r.away, r.hg, r.ag, days))
    return out


def _components(results: list[ResultIn]) -> dict:
    """Takımları maç ağına göre bağlı bileşenlere ayırır (lig + kupa bağlantıları)."""
    parent: dict = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in results:
        ra, rb = find(r.home), find(r.away)
        if ra != rb:
            parent[ra] = rb
    return {t: find(t) for t in parent}


class Engine:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._warm: dict = {}   # bileşen -> önceki model (sadece hız için başlangıç noktası)

    def fit_models(self, as_of: datetime, history: list[ResultIn], needed_teams: set) -> dict:
        mcfg = self.cfg["model"]
        window = timedelta(days=mcfg.get("history_days", 730))
        hist = [r for r in history if as_of - window <= r.kickoff and r.kickoff < as_of]
        comp = _components(hist)
        groups: dict = {}
        for r in hist:
            groups.setdefault(comp[r.home], []).append(r)
        models = {}
        roots = {comp[t] for t in needed_teams if t in comp}
        for root in roots:
            rs = groups[root]
            key = frozenset(r.league for r in rs)
            ms = _model_matches(rs, as_of, mcfg.get("shots_weight", 0.0))
            model = DixonColes.fit(ms, xi=mcfg["time_decay_xi"], min_matches=mcfg["min_matches_per_team"],
                                   warm_start=self._warm.get(key), l2=mcfg.get("l2", 0.01))
            self._warm[key] = model
            for t in model.attack:
                models[t] = model
        return models

    def generate_picks(self, as_of: datetime, fixtures: list[FixtureIn],
                       odds: dict[object, dict[str, float]], history: list[ResultIn],
                       injuries: dict | None = None) -> list[Pick]:
        mcfg = self.cfg["model"]
        injuries = injuries or {}
        fixtures = [f for f in fixtures if f.kickoff > as_of]   # başlamış maça bahis yok
        needed = {t for f in fixtures for t in (f.home, f.away)}
        models = self.fit_models(as_of, history, needed)
        picks: list[Pick] = []
        for f in fixtures:
            fodds = odds.get(f.fixture_id)
            if not fodds:
                continue
            fair = devig(fodds, mcfg.get("devig", "proportional"))
            miss = injuries.get(f.fixture_id, {})
            mh, ma = miss.get(f.home, []), miss.get(f.away, [])
            model_p, xg = {}, (None, None)
            m = models.get(f.home)
            if m is not None and models.get(f.away) is m:
                lh, la = m.expected_goals(
                    f.home, f.away,
                    home_att_mult=injury_multiplier(mh, mcfg["injury_penalty_per_player"], mcfg["injury_penalty_cap"]),
                    away_att_mult=injury_multiplier(ma, mcfg["injury_penalty_per_player"], mcfg["injury_penalty_cap"]),
                )
                matrix = m.score_matrix(lh, la)
                model_p = market_probs(matrix)
                for sel in fodds:
                    if asian.is_ah(sel):
                        model_p[sel] = asian.effective_prob(matrix, sel)
                xg = (round(lh, 2), round(la, 2))
            final = combine(fair, model_p, mcfg)
            for sel, o in fodds.items():
                if sel not in fair:
                    continue
                mp = model_p.get(sel)
                prob = final[sel]
                picks.append(Pick(
                    fixture_id=f.fixture_id, kickoff=f.kickoff.isoformat(), league=f.league,
                    home=f.home_name or str(f.home), away=f.away_name or str(f.away),
                    selection=sel, market=market_of(sel), odds=round(o, 2),
                    model_prob=None if mp is None else round(mp, 4), market_prob=round(fair[sel], 4),
                    prob=round(prob, 9), edge=round(prob * o - 1, 4),
                    xg_home=xg[0], xg_away=xg[1], missing_home=mh, missing_away=ma,
                ))
        return picks
