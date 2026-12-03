"""Asya handikabı: seçim adları, getiri hesabı ve skor matrisinden model olasılığı.

Seçim adı: "AH1 -0.75" (ev sahibi -0.75) / "AH2 +0.75" (deplasman +0.75).
Çeyrek çizgiler (±0.25, ±0.75 ...) bahsi iki yarıya böler: yarım kazanç / yarım iade olabilir.
"Etkin olasılık" p_e = 1 / adil_oran; iki tarafın p_e'leri toplamı 1'dir, böylece
piyasa tarafında iki yönlü marj arındırma ile birebir karşılaştırılabilir.
"""
from __future__ import annotations

import numpy as np


def fmt_line(h: float) -> str:
    return f"{h:+g}" if h else "0"


def selections(home_line: float) -> tuple[str, str]:
    return f"AH1 {fmt_line(home_line)}", f"AH2 {fmt_line(-home_line)}"


def is_ah(sel: str) -> bool:
    return sel.startswith("AH")


def parse(sel: str) -> tuple[int, float]:
    side, line = sel.split()
    return (1 if side == "AH1" else 2), float(line)


def _parts(line: float) -> list[float]:
    q = round(line * 4)
    return [(q - 1) / 4, (q + 1) / 4] if q % 2 else [line]   # çeyrek çizgi → iki yarı


def side_return(sel: str, hg: int, ag: int, odds: float) -> float:
    """1 birim bahsin geri dönüşü (kazanç: odds, iade: 1, kayıp: 0, yarımlar ortalama)."""
    side, line = parse(sel)
    diff = hg - ag if side == 1 else ag - hg
    rets = []
    for part in _parts(line):
        r = diff + part
        rets.append(odds if r > 1e-9 else (1.0 if abs(r) <= 1e-9 else 0.0))
    return sum(rets) / len(rets)


def label(ret: float, odds: float) -> str:
    if ret == 0:
        return "kaybetti"
    if abs(ret - 1) < 1e-9:
        return "iade"
    if abs(ret - odds) < 1e-9:
        return "kazandı"
    return "yarım kazandı" if ret > 1 else "yarım kaybetti"


def effective_prob(matrix: np.ndarray, sel: str) -> float:
    """Skor matrisinden p_e = 1/adil_oran. Getiri oranla doğrusal: E(o) = A*o + B → o* = (1-B)/A."""
    side, line = parse(sel)
    g = np.arange(matrix.shape[0])
    diff = g[:, None] - g[None, :]
    if side == 2:
        diff = -diff
    a = b = 0.0
    parts = _parts(line)
    for part in parts:
        r = diff + part
        a += float(matrix[r > 1e-9].sum()) / len(parts)
        b += float(matrix[np.abs(r) <= 1e-9].sum()) / len(parts)
    return a / (1 - b) if b < 1 else 0.5
