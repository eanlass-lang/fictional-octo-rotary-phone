"""Korner tahmini: takım bazlı korner üretme/yeme gücü modeli.

Saf fonksiyonlar: saat/ağ/disk okunmaz; "şimdi" yalnızca `as_of` parametresidir ve
sadece `kickoff < as_of` olan, korner verisi (hc/ac) bulunan geçmiş maçlar kullanılır.

Model (Dixon-Coles'un korner karşılığı, log-lineer):
    log E[ev korner]   = lig_L + ev_avantajı_L + üret[ev]  + ye[dep]
    log E[dep korner]  = lig_L                 + üret[dep] + ye[ev]
Parametreler zaman ağırlıklı (w = exp(-xi * gün)) Poisson yarı-olabilirliği ile ve takım
parametrelerine L2 (sıfıra doğru büzme) cezasıyla kestirilir. Ortalamalar kestirildikten sonra
dağılımın aşırı yayılımı (negatif binom α, Var = μ + α μ²) ev, deplasman ve toplam için ayrı ayrı
ağırlıklı en çok olabilirlikle bulunur. α ≈ 0 çıkarsa dağılım Poisson'a indirgenir.
Toplam korner, ev/dep kornerlerinin (negatif) korelasyonu nedeniyle iki marjinalin
evrişimi olarak değil, kendi ortalaması (μ_ev + μ_dep) ve kendi α'sı ile modellenir.
Toplam için aynı model daha güçlü L2 (l2_total) ile ikinci kez kestirilir: takım etkileri
toplamda büyük ölçüde birbirini götürdüğünden zayıf büzmede toplam tahminleri aşırı yayılıyor
(dev'in iki yarısında da güçlü büzme toplam çizgilerinde daha iyi Brier verdi).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from scipy.optimize import minimize, minimize_scalar
from scipy.special import gammaln

# (kapsam, çizgi): kapsam T=toplam, H=ev, A=deplasman
LINES = (("T", 7.5), ("T", 8.5), ("T", 9.5), ("T", 10.5), ("T", 11.5),
         ("H", 4.5), ("H", 5.5), ("A", 3.5), ("A", 4.5))

DEFAULTS = {"time_decay_xi": 0.0019, "l2": 20.0, "l2_total": 50.0, "history_days": 730, "max_alpha": 1.0}


def line_key(scope: str, line: float) -> str:
    return f"{ {'T': 'toplam', 'H': 'ev', 'A': 'dep'}[scope] }_{line}"


def _cfg(cfg: dict | None) -> dict:
    c = dict(DEFAULTS)
    if cfg:
        c.update(cfg.get("corners", cfg) if isinstance(cfg, dict) else {})
    return c


# ----------------------------------------------------------------------------
def nb_logpmf(y, mu, alpha):
    """Negatif binom (NB2) log-olasılık; alpha<=1e-8 ise Poisson."""
    y = np.asarray(y, float)
    mu = np.asarray(mu, float)
    if alpha <= 1e-8:
        return y * np.log(mu) - mu - gammaln(y + 1)
    r = 1.0 / alpha
    return (gammaln(y + r) - gammaln(r) - gammaln(y + 1)
            + r * np.log(r / (r + mu)) + y * np.log(mu / (r + mu)))


def prob_over(mu: float, alpha: float, line: float) -> float:
    """P(X > line), line x.5 biçiminde."""
    k = np.arange(0, int(np.floor(line)) + 1)
    return float(max(0.0, 1.0 - np.exp(nb_logpmf(k, mu, alpha)).sum()))


def _fit_alpha(y, mu, w, max_alpha: float) -> float:
    if max_alpha <= 1e-6:            # Poisson zorla (karşılaştırma için)
        return 0.0
    def f(la):
        return -(w * nb_logpmf(y, mu, float(np.exp(la)))).sum()
    res = minimize_scalar(f, bounds=(np.log(1e-6), np.log(max_alpha)), method="bounded",
                          options={"xatol": 1e-4})
    a = float(np.exp(res.x))
    # Poisson'dan anlamlı fark yoksa Poisson kullan
    if f(np.log(1e-6)) - res.fun < 0.5:
        return 0.0
    return a


@dataclass
class CornerModel:
    attack: dict = field(default_factory=dict)      # korner üretme gücü
    defence: dict = field(default_factory=dict)     # korner yeme (rakibe verme) gücü
    league_base: dict = field(default_factory=dict)
    league_home: dict = field(default_factory=dict)
    alpha_home: float = 0.0
    alpha_away: float = 0.0
    alpha_total: float = 0.0
    global_base: float = float(np.log(4.6))
    global_home: float = 0.2
    n_matches: int = 0

    @classmethod
    def fit(cls, rows: list, xi: float = 0.0019, l2: float = 5.0, max_alpha: float = 1.0) -> "CornerModel":
        """rows: (lig, ev, dep, hc, ac, gün_önce) demetleri."""
        if not rows:
            return cls()
        teams = sorted({r[1] for r in rows} | {r[2] for r in rows}, key=str)
        leagues = sorted({r[0] for r in rows}, key=str)
        ti = {t: i for i, t in enumerate(teams)}
        li = {l: i for i, l in enumerate(leagues)}
        n, m = len(teams), len(leagues)
        L = np.array([li[r[0]] for r in rows])
        h = np.array([ti[r[1]] for r in rows])
        a = np.array([ti[r[2]] for r in rows])
        yh = np.array([r[3] for r in rows], float)
        ya = np.array([r[4] for r in rows], float)
        w = np.exp(-xi * np.array([r[5] for r in rows], float))

        def f(p):
            att, dfn, base, home = p[:n], p[n:2 * n], p[2 * n:2 * n + m], p[2 * n + m:]
            eh = base[L] + home[L] + att[h] + dfn[a]
            ea = base[L] + att[a] + dfn[h]
            mh, ma = np.exp(eh), np.exp(ea)
            obj = -(w * (yh * eh - mh + ya * ea - ma)).sum() + l2 * (p[:2 * n] ** 2).sum()
            gh, ga = w * (yh - mh), w * (ya - ma)
            g_att = np.bincount(h, gh, n) + np.bincount(a, ga, n)
            g_dfn = np.bincount(a, gh, n) + np.bincount(h, ga, n)
            g_base = np.bincount(L, gh, m) + np.bincount(L, ga, m)
            g_home = np.bincount(L, gh, m)
            grad = -np.concatenate([g_att, g_dfn, g_base, g_home])
            grad[:2 * n] += 2 * l2 * p[:2 * n]
            return obj, grad

        x0 = np.concatenate([np.zeros(2 * n), np.full(m, np.log(4.6)), np.full(m, 0.2)])
        res = minimize(f, x0, jac=True, method="L-BFGS-B",
                       options={"maxiter": 2000, "gtol": 1e-7, "ftol": 1e-12})
        p = res.x
        att, dfn, base, home = p[:n], p[n:2 * n], p[2 * n:2 * n + m], p[2 * n + m:]
        mh = np.exp(base[L] + home[L] + att[h] + dfn[a])
        ma = np.exp(base[L] + att[a] + dfn[h])
        wsum = w.sum()
        return cls(
            attack={t: float(att[i]) for t, i in ti.items()},
            defence={t: float(dfn[i]) for t, i in ti.items()},
            league_base={l: float(base[i]) for l, i in li.items()},
            league_home={l: float(home[i]) for l, i in li.items()},
            alpha_home=_fit_alpha(yh, mh, w, max_alpha),
            alpha_away=_fit_alpha(ya, ma, w, max_alpha),
            alpha_total=_fit_alpha(yh + ya, mh + ma, w, max_alpha),
            global_base=float((base * np.bincount(L, w, m)).sum() / wsum),
            global_home=float((home * np.bincount(L, w, m)).sum() / wsum),
            n_matches=len(rows),
        )

    def expected(self, league, home, away) -> tuple[float, float]:
        base = self.league_base.get(league, self.global_base)
        hadv = self.league_home.get(league, self.global_home)
        lh = np.exp(base + hadv + self.attack.get(home, 0.0) + self.defence.get(away, 0.0))
        la = np.exp(base + self.attack.get(away, 0.0) + self.defence.get(home, 0.0))
        return float(lh), float(la)


def history_rows(as_of: datetime, history: list, history_days: int) -> list:
    """Geçmiş ResultIn listesinden, as_of'tan ÖNCE başlamış ve korner verisi olan maçlar."""
    lo = as_of - timedelta(days=history_days)
    out = []
    for r in history:
        hc, ac = getattr(r, "hc", None), getattr(r, "ac", None)
        if hc is None or ac is None or not (lo <= r.kickoff < as_of):
            continue
        out.append((r.league, r.home, r.away, int(hc), int(ac),
                    (as_of - r.kickoff).total_seconds() / 86400))
    return out


@dataclass
class CornerModels:
    """side: ev/dep kornerleri için model; total: toplam korner için (daha güçlü büzülmüş) model."""
    side: CornerModel
    total: CornerModel


def fit_corner_model(as_of: datetime, history: list, cfg: dict | None = None) -> CornerModels:
    c = _cfg(cfg)
    rows = history_rows(as_of, history, c["history_days"])
    side = CornerModel.fit(rows, xi=c["time_decay_xi"], l2=c["l2"], max_alpha=c["max_alpha"])
    l2t = c.get("l2_total")
    if l2t is None or l2t == c["l2"]:
        return CornerModels(side, side)
    total = CornerModel.fit(rows, xi=c["time_decay_xi"], l2=l2t, max_alpha=c["max_alpha"])
    return CornerModels(side, total)


def line_probs(mh: float, ma: float, mt: float, models: CornerModels) -> dict:
    mu = {"T": mt, "H": mh, "A": ma}
    al = {"T": models.total.alpha_total, "H": models.side.alpha_home, "A": models.side.alpha_away}
    out = {}
    for scope, line in LINES:
        p = prob_over(mu[scope], al[scope], line)
        p = min(max(p, 1e-6), 1 - 1e-6)
        out[line_key(scope, line)] = {"ust": round(p, 6), "alt": round(1 - p, 6),
                                      "adil_ust": round(1 / p, 3), "adil_alt": round(1 / (1 - p), 3)}
    return out


def predict_corners(as_of: datetime, fixtures: list, history: list, cfg: dict | None = None,
                    model: CornerModels | None = None) -> list[dict]:
    """Her fikstür için beklenen ev/dep/toplam korner ve çizgi olasılıkları + adil oranlar.

    fixtures: FixtureIn listesi (league, home, away, fixture_id, kickoff alanları).
    history: ResultIn listesi (hc/ac opsiyonel alanlarıyla). Sadece kickoff < as_of kullanılır.
    cfg: tam config (içinde `corners:` bölümü) ya da doğrudan corners ayarları.
    model: önceden kestirilmiş modeller (aynı as_of/history ile); verilmezse burada kestirilir.

    Not: `beklenen_toplam` toplam-modelinden gelir (takım etkileri daha güçlü büzülür), bu yüzden
    beklenen_ev + beklenen_dep'e birebir eşit olmayabilir.
    """
    models = model or fit_corner_model(as_of, history, cfg)
    out = []
    for f in fixtures:
        if f.kickoff <= as_of:          # başlamış maça tahmin yok
            continue
        mh, ma = models.side.expected(f.league, f.home, f.away)
        th, ta = models.total.expected(f.league, f.home, f.away)
        out.append({"fixture_id": f.fixture_id, "league": f.league,
                    "home": getattr(f, "home_name", "") or str(f.home),
                    "away": getattr(f, "away_name", "") or str(f.away),
                    "beklenen_ev": round(mh, 4), "beklenen_dep": round(ma, 4),
                    "beklenen_toplam": round(th + ta, 4),
                    "cizgiler": line_probs(mh, ma, th + ta, models)})
    return out


# ----------------------------------------------------------------------------
# Basit kıyas yöntemleri (aynı geçmiş kısıtıyla; sadece kickoff < as_of)
def baseline_predictions(as_of: datetime, fixtures: list, history: list, cfg: dict | None = None,
                         last_n: int = 10) -> list[dict]:
    """(a) lig geneli frekans: o ligde geçmiş maçlarda çizginin Üst bitme oranı;
    (b) son-N: iki takımın son N maçındaki korner ortalamalarına dayalı Poisson
        (ev λ = ev takımının son N maçta kazandığı korner ort., dep λ benzer, toplam λ = toplamı)."""
    c = _cfg(cfg)
    lo = as_of - timedelta(days=c["history_days"])
    past = sorted((r for r in history if getattr(r, "hc", None) is not None
                   and getattr(r, "ac", None) is not None and lo <= r.kickoff < as_of),
                  key=lambda r: r.kickoff)
    by_league: dict = {}
    team_for: dict = {}
    for r in past:
        by_league.setdefault(r.league, []).append((r.hc, r.ac))
        team_for.setdefault(r.home, []).append(r.hc)
        team_for.setdefault(r.away, []).append(r.ac)
    allm = [x for v in by_league.values() for x in v]
    out = []
    for f in fixtures:
        if f.kickoff <= as_of:
            continue
        lg = by_league.get(f.league) or allm
        freq = {}
        if lg:
            arr = np.array(lg, float)
            vals = {"T": arr.sum(1), "H": arr[:, 0], "A": arr[:, 1]}
            for scope, line in LINES:
                # Laplace düzeltmesi: 0/1 olasılığı önler
                freq[line_key(scope, line)] = float(((vals[scope] > line).sum() + 1) / (len(arr) + 2))
            lg_h, lg_a = float(arr[:, 0].mean()), float(arr[:, 1].mean())
        else:
            lg_h, lg_a = 5.3, 4.4
            freq = {line_key(s, l): 0.5 for s, l in LINES}
        lh_hist = team_for.get(f.home, [])[-last_n:]
        la_hist = team_for.get(f.away, [])[-last_n:]
        lam_h = float(np.mean(lh_hist)) if len(lh_hist) >= 3 else lg_h
        lam_a = float(np.mean(la_hist)) if len(la_hist) >= 3 else lg_a
        lam = {"T": lam_h + lam_a, "H": lam_h, "A": lam_a}
        last = {line_key(s, l): prob_over(lam[s], 0.0, l) for s, l in LINES}
        out.append({"fixture_id": f.fixture_id,
                    "lig_frekans": {k: round(v, 6) for k, v in freq.items()},
                    "lig_ort_toplam": round(lg_h + lg_a, 4),
                    "son10": {k: round(min(max(v, 1e-6), 1 - 1e-6), 6) for k, v in last.items()},
                    "son10_toplam": round(lam_h + lam_a, 4)})
    return out
