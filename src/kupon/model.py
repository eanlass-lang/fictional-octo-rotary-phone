"""Dixon-Coles skor modeli: takım hücum/savunma gücünden maç olasılıkları."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import minimize
from scipy.stats import poisson

MAX_GOALS = 10
L2 = 0.01


@dataclass
class Match:
    home: object
    away: object
    hg: int
    ag: int
    days_ago: float
    # Poisson hedefi: gol yerine golle şut-tabanlı beklenen golün karışımı verilebilir
    # (None → gerçek gol). Dixon-Coles tau düzeltmesi her zaman gerçek skoru kullanır.
    th: float | None = None
    ta: float | None = None


def _tau_and_grads(hg, ag, lh, la, rho):
    """tau düzeltmesi ve lh, la, rho'ya göre türevleri."""
    tau = np.ones_like(lh)
    d_lh = np.zeros_like(lh)
    d_la = np.zeros_like(lh)
    d_rho = np.zeros_like(lh)
    m00 = (hg == 0) & (ag == 0)
    m01 = (hg == 0) & (ag == 1)
    m10 = (hg == 1) & (ag == 0)
    m11 = (hg == 1) & (ag == 1)
    tau[m00] = 1 - lh[m00] * la[m00] * rho
    d_lh[m00] = -la[m00] * rho
    d_la[m00] = -lh[m00] * rho
    d_rho[m00] = -lh[m00] * la[m00]
    tau[m01] = 1 + lh[m01] * rho
    d_lh[m01] = rho
    d_rho[m01] = lh[m01]
    tau[m10] = 1 + la[m10] * rho
    d_la[m10] = rho
    d_rho[m10] = la[m10]
    tau[m11] = 1 - rho
    d_rho[m11] = -1
    return tau, d_lh, d_la, d_rho


@dataclass
class DixonColes:
    attack: dict = field(default_factory=dict)
    defence: dict = field(default_factory=dict)
    home_adv: float = 0.25
    rho: float = -0.05
    match_counts: dict = field(default_factory=dict)

    @classmethod
    def fit(cls, matches: list[Match], xi: float = 0.0019, min_matches: int = 5,
            warm_start: "DixonColes | None" = None, l2: float = L2) -> "DixonColes":
        counts: dict = {}
        for m in matches:
            counts[m.home] = counts.get(m.home, 0) + 1
            counts[m.away] = counts.get(m.away, 0) + 1
        teams = sorted((t for t, c in counts.items() if c >= min_matches), key=str)
        idx = {t: i for i, t in enumerate(teams)}
        ms = [m for m in matches if m.home in idx and m.away in idx]
        if len(teams) < 2 or not ms:
            return cls(match_counts=counts)

        n = len(teams)
        h = np.array([idx[m.home] for m in ms])
        a = np.array([idx[m.away] for m in ms])
        hg = np.array([m.hg for m in ms])
        ag = np.array([m.ag for m in ms])
        th = np.array([m.hg if m.th is None else m.th for m in ms], dtype=float)
        ta = np.array([m.ag if m.ta is None else m.ta for m in ms], dtype=float)
        w = np.exp(-xi * np.array([m.days_ago for m in ms]))

        def f(params):
            raw_att, dfn = params[:n], params[n:2 * n]
            home, rho = params[2 * n], params[2 * n + 1]
            att = raw_att - raw_att.mean()  # tanımlanabilirlik kısıtı
            loglh = att[h] + dfn[a] + home
            logla = att[a] + dfn[h]
            lh, la = np.exp(loglh), np.exp(logla)
            tau, t_lh, t_la, t_rho = _tau_and_grads(hg, ag, lh, la, rho)
            tau = np.clip(tau, 1e-10, None)
            # log(k!) sabit terimleri optimizasyonu etkilemediği için atlanır
            ll = np.log(tau) + th * loglh - lh + ta * logla - la
            obj = -(w * ll).sum() + l2 * (params[:2 * n] ** 2).sum()

            g_lh = w * (th - lh + lh * t_lh / tau)   # d ll / d log(lh)
            g_la = w * (ta - la + la * t_la / tau)
            g_att = np.bincount(h, g_lh, n) + np.bincount(a, g_la, n)
            g_att = g_att - g_att.mean()
            g_dfn = np.bincount(a, g_lh, n) + np.bincount(h, g_la, n)
            grad = np.concatenate([-g_att, -g_dfn, [-g_lh.sum(), -(w * t_rho / tau).sum()]])
            grad[:2 * n] += 2 * l2 * params[:2 * n]
            return obj, grad

        x0 = np.concatenate([np.zeros(2 * n), [0.25, -0.05]])
        if warm_start is not None:
            for t, i in idx.items():
                x0[i] = warm_start.attack.get(t, 0.0)
                x0[n + i] = warm_start.defence.get(t, 0.0)
            x0[2 * n], x0[2 * n + 1] = warm_start.home_adv, warm_start.rho
        bounds = [(-3, 3)] * (2 * n) + [(-1, 1), (-0.3, 0.3)]
        res = minimize(f, x0, jac=True, method="L-BFGS-B", bounds=bounds)
        p = res.x
        att = p[:n] - p[:n].mean()
        return cls(
            attack={t: float(att[i]) for t, i in idx.items()},
            defence={t: float(p[n + i]) for t, i in idx.items()},
            home_adv=float(p[2 * n]),
            rho=float(p[2 * n + 1]),
            match_counts=counts,
        )

    # ------------------------------------------------------------------
    def knows(self, team) -> bool:
        return team in self.attack

    def expected_goals(self, home, away, neutral: bool = False,
                       home_att_mult: float = 1.0, away_att_mult: float = 1.0):
        ha = 0.0 if neutral else self.home_adv
        lh = np.exp(self.attack[home] + self.defence[away] + ha) * home_att_mult
        la = np.exp(self.attack[away] + self.defence[home]) * away_att_mult
        return float(lh), float(la)

    def score_matrix(self, lh: float, la: float) -> np.ndarray:
        g = np.arange(MAX_GOALS + 1)
        m = np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))
        m[0, 0] *= 1 - lh * la * self.rho
        m[0, 1] *= 1 + lh * self.rho
        m[1, 0] *= 1 + la * self.rho
        m[1, 1] *= 1 - self.rho
        return m / m.sum()


def market_probs(matrix: np.ndarray) -> dict[str, float]:
    """Skor matrisinden bahis pazarı olasılıkları."""
    home = float(np.tril(matrix, -1).sum())
    draw = float(np.trace(matrix))
    away = float(np.triu(matrix, 1).sum())
    g = np.arange(matrix.shape[0])
    total = g[:, None] + g[None, :]
    over25 = float(matrix[total >= 3].sum())
    btts = float(matrix[1:, 1:].sum())
    return {
        "1": home, "X": draw, "2": away,
        "Ü2.5": over25, "A2.5": 1 - over25,
        "KG Var": btts, "KG Yok": 1 - btts,
    }
