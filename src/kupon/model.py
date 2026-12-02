"""Dixon-Coles skor modeli: takım hücum/savunma gücünden maç olasılıkları."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import minimize
from scipy.stats import poisson

MAX_GOALS = 10


@dataclass
class Match:
    home: int
    away: int
    hg: int
    ag: int
    days_ago: float


@dataclass
class DixonColes:
    attack: dict[int, float] = field(default_factory=dict)
    defence: dict[int, float] = field(default_factory=dict)
    home_adv: float = 0.25
    rho: float = -0.05
    match_counts: dict[int, int] = field(default_factory=dict)

    # ------------------------------------------------------------------
    @staticmethod
    def _tau(hg, ag, lh, la, rho):
        t = np.ones_like(lh, dtype=float)
        t = np.where((hg == 0) & (ag == 0), 1 - lh * la * rho, t)
        t = np.where((hg == 0) & (ag == 1), 1 + lh * rho, t)
        t = np.where((hg == 1) & (ag == 0), 1 + la * rho, t)
        t = np.where((hg == 1) & (ag == 1), 1 - rho, t)
        return t

    @classmethod
    def fit(cls, matches: list[Match], xi: float = 0.0019, min_matches: int = 5) -> "DixonColes":
        counts: dict[int, int] = {}
        for m in matches:
            counts[m.home] = counts.get(m.home, 0) + 1
            counts[m.away] = counts.get(m.away, 0) + 1
        teams = sorted(t for t, c in counts.items() if c >= min_matches)
        idx = {t: i for i, t in enumerate(teams)}
        ms = [m for m in matches if m.home in idx and m.away in idx]
        if len(teams) < 2 or not ms:
            return cls(match_counts=counts)

        n = len(teams)
        h = np.array([idx[m.home] for m in ms])
        a = np.array([idx[m.away] for m in ms])
        hg = np.array([m.hg for m in ms])
        ag = np.array([m.ag for m in ms])
        w = np.exp(-xi * np.array([m.days_ago for m in ms]))

        def nll(params):
            att = params[:n]
            dfn = params[n:2 * n]
            home, rho = params[2 * n], params[2 * n + 1]
            att = att - att.mean()  # tanımlanabilirlik kısıtı
            lh = np.exp(att[h] + dfn[a] + home)
            la = np.exp(att[a] + dfn[h])
            tau = np.clip(cls._tau(hg, ag, lh, la, rho), 1e-10, None)
            ll = (np.log(tau) + poisson.logpmf(hg, lh) + poisson.logpmf(ag, la))
            return -(w * ll).sum() + 0.01 * (params[:2 * n] ** 2).sum()  # hafif L2

        x0 = np.concatenate([np.zeros(2 * n), [0.25, -0.05]])
        bounds = [(-3, 3)] * (2 * n) + [(-1, 1), (-0.3, 0.3)]
        res = minimize(nll, x0, method="L-BFGS-B", bounds=bounds)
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
    def knows(self, team: int) -> bool:
        return team in self.attack

    def expected_goals(self, home: int, away: int, neutral: bool = False,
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
