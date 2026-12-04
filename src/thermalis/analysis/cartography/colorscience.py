"""Renk bilimi yardımcıları: sRGB ↔ CIELAB (D65), CIEDE2000, renk görme eksikliği benzetimi, gri ton.

Kaynaklar (docs/analysis-lab/cartography/DESIGN-RATIONALE.md §Renk):
- sRGB: IEC 61966-2-1 (doğrusallaştırma ve D65 matrisi).
- CIELAB / CIEDE2000: CIE 15:2004; Sharma, Wu & Dalal (2005) uygulama notları ve test verisi.
- CVD benzetimi: Machado, Oliveira & Fernandes (2009), şiddet 1.0 matrisleri (doğrusal RGB'de uygulanır).
Bu modül yalnız ölçer; renk üretmez veya paleti değiştirmez.
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

_M_RGB2XYZ = np.array([[0.4124564, 0.3575761, 0.1804375],
                       [0.2126729, 0.7151522, 0.0721750],
                       [0.0193339, 0.1191920, 0.9503041]])
_WHITE_D65 = np.array([0.95047, 1.0, 1.08883])

# Machado et al. (2009), Table 1, severity = 1.0 (doğrusal RGB)
CVD_MATRICES = {
    "protanopia": np.array([[0.152286, 1.052583, -0.204868],
                            [0.114503, 0.786281, 0.099216],
                            [-0.003882, -0.048116, 1.051998]]),
    "deuteranopia": np.array([[0.367322, 0.860646, -0.227968],
                              [0.280085, 0.672501, 0.047413],
                              [-0.011820, 0.042940, 0.968881]]),
    "tritanopia": np.array([[1.255528, -0.076749, -0.178779],
                            [-0.078411, 0.930809, 0.147602],
                            [0.004733, 0.691367, 0.303900]]),
}


def hex_to_rgb(h: str) -> tuple[float, float, float]:
    h = h.strip().lstrip("#")
    if len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
        raise ValueError(f"invalid_hex_color:{h}")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    rgb = np.asarray(rgb, dtype=float)
    return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(np.asarray(lin, dtype=float), 0.0, 1.0)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """(..., 3) sRGB [0, 1] → CIELAB (D65)."""
    xyz = srgb_to_linear(rgb) @ _M_RGB2XYZ.T / _WHITE_D65
    d = 6 / 29
    f = np.where(xyz > d ** 3, np.cbrt(xyz), xyz / (3 * d * d) + 4 / 29)
    L = 116 * f[..., 1] - 16
    a = 500 * (f[..., 0] - f[..., 1])
    b = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def delta_e2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 (kL = kC = kH = 1). Sharma et al. (2005) ile doğrulanır (testte bağımsız referans değerleri)."""
    lab1 = np.asarray(lab1, dtype=float); lab2 = np.asarray(lab2, dtype=float)
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
    C1 = np.hypot(a1, b1); C2 = np.hypot(a2, b2)
    Cm = (C1 + C2) / 2
    G = 0.5 * (1 - np.sqrt(Cm ** 7 / (Cm ** 7 + 25.0 ** 7)))
    a1p = (1 + G) * a1; a2p = (1 + G) * a2
    C1p = np.hypot(a1p, b1); C2p = np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360
    dLp = L2 - L1
    dCp = C2p - C1p
    dh = h2p - h1p
    dh = np.where(C1p * C2p == 0, 0.0, np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh)))
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dh / 2))
    Lm = (L1 + L2) / 2
    Cmp = (C1p + C2p) / 2
    hsum = h1p + h2p
    hm = np.where(C1p * C2p == 0, hsum,
                  np.where(np.abs(h1p - h2p) <= 180, hsum / 2,
                           np.where(hsum < 360, (hsum + 360) / 2, (hsum - 360) / 2)))
    T = (1 - 0.17 * np.cos(np.radians(hm - 30)) + 0.24 * np.cos(np.radians(2 * hm))
         + 0.32 * np.cos(np.radians(3 * hm + 6)) - 0.20 * np.cos(np.radians(4 * hm - 63)))
    dtheta = 30 * np.exp(-(((hm - 275) / 25) ** 2))
    Rc = 2 * np.sqrt(Cmp ** 7 / (Cmp ** 7 + 25.0 ** 7))
    Sl = 1 + 0.015 * (Lm - 50) ** 2 / np.sqrt(20 + (Lm - 50) ** 2)
    Sc = 1 + 0.045 * Cmp
    Sh = 1 + 0.015 * Cmp * T
    Rt = -np.sin(np.radians(2 * dtheta)) * Rc
    return np.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh))


def simulate_cvd(rgb: np.ndarray, kind: str) -> np.ndarray:
    """Doğrusal RGB'de Machado (2009) matrisi; sonuç sRGB [0, 1]."""
    m = CVD_MATRICES[kind]
    return linear_to_srgb(srgb_to_linear(rgb) @ m.T)


def grayscale(rgb: np.ndarray) -> np.ndarray:
    """Gri tonlu baskı yaklaşımı: CIE L* (göreli parlaklık Y'den)."""
    return srgb_to_lab(rgb)[..., 0]


def neutral_gray_same_lightness(rgb: np.ndarray) -> np.ndarray:
    """(..., 3) sRGB [0, 1] → aynı CIE L*'ye sahip nötr gri (sRGB [0, 1]). Nötr gride Y = doğrusal kanal değeri."""
    L = srgb_to_lab(rgb)[..., 0]
    fy = (L + 16) / 116
    d = 6 / 29
    Y = np.where(fy > d, fy ** 3, 3 * d * d * (fy - 4 / 29))
    g = linear_to_srgb(Y)
    return np.stack([g, g, g], axis=-1)


def min_pairwise_de(rgbs: Sequence[Sequence[float]]) -> float:
    lab = srgb_to_lab(np.asarray(rgbs, dtype=float))
    n = len(lab)
    best = math.inf
    for i in range(n):
        for j in range(i + 1, n):
            best = min(best, float(delta_e2000(lab[i], lab[j])))
    return best
