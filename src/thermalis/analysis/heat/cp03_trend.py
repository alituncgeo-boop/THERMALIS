"""CP03-C — mevsimsel Theil–Sen eğimi ve mevsimsel Mann–Kendall testi (saf numpy; tek piksel serileri).

* Mevsimsel Theil–Sen (ana yöntem metni): her mevsim (takvim ayı) içinde farklı yıllı tüm çiftler için
  (Tj − Ti)/(yj − yi); tüm mevsimlerin ortak medyanı; × ölçek (10 → °C/10 yıl).
* Mevsimsel Mann–Kendall (Hirsch, Slack & Smith 1982): S = Σ_g S_g; Var(S_g) bağ düzeltmeli
  n(n−1)(2n+5) − Σ t(t−1)(2t+5) / 18. Mevsimler arası bağımlılık: Hirsch & Slack (1984) kovaryans kestirimi
  (eksik değerler sıra ortalamasıyla); bağımsız ve bağımlılık düzeltmeli varyans AYRI raporlanır.
* Z süreklilik düzeltmeli; iki yönlü p normal yaklaşımla.
* Çoklu test: Benjamini–Hochberg q değerleri.

Bu modül uygunluk kararı VERMEZ; kapı (:func:`cp03_temporal.trend_gate`) kapalıysa çağrılmaz.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np


def _clean(years: Sequence[float], values: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    y = np.asarray(years, dtype=np.float64)
    v = np.asarray(values, dtype=np.float64)
    if y.shape != v.shape:
        raise ValueError("years_values_shape_mismatch")
    ok = np.isfinite(y) & np.isfinite(v)
    y, v = y[ok], v[ok]
    if len(np.unique(y)) != len(y):
        raise ValueError("duplicate_year_in_season")
    o = np.argsort(y, kind="stable")
    return y[o], v[o]


def seasonal_sen_slope(series: Mapping[int, tuple[Sequence[float], Sequence[float]]], scale: float = 1.0) -> dict:
    """``series``: mevsim → (yıllar, değerler). Döner: eğim (× ölçek), çift sayısı."""
    slopes: list[np.ndarray] = []
    for g in sorted(series):
        y, v = _clean(*series[g])
        if len(y) < 2:
            continue
        i, j = np.triu_indices(len(y), k=1)
        slopes.append((v[j] - v[i]) / (y[j] - y[i]))
    allp = np.concatenate(slopes) if slopes else np.array([], dtype=np.float64)
    if allp.size == 0:
        return {"slope": float("nan"), "n_pairs": 0}
    return {"slope": float(np.median(allp)) * float(scale), "n_pairs": int(allp.size)}


def mk_season(values: Sequence[float]) -> tuple[int, float, int]:
    """Tek mevsim (yıl sırasıyla, eksikler çıkarılmış): (S, bağ düzeltmeli Var(S), n)."""
    x = np.asarray(values, dtype=np.float64)
    n = len(x)
    if n < 2:
        return 0, 0.0, n
    i, j = np.triu_indices(n, k=1)
    s = int(np.sign(x[j] - x[i]).sum())
    _, t = np.unique(x, return_counts=True)
    var = (n * (n - 1) * (2 * n + 5) - float(np.sum(t * (t - 1) * (2 * t + 5)))) / 18.0
    return s, var, n


def _hs_cov(xg: np.ndarray, xh: np.ndarray) -> float:
    """Hirsch & Slack (1984) Cov(S_g, S_h); ``xg``/``xh`` aynı yıl ekseninde, eksik = NaN."""
    n = len(xg)
    sg = np.sign(xg[None, :] - xg[:, None])   # [i, j] = sgn(x_j − x_i)
    sh = np.sign(xh[None, :] - xh[:, None])
    sg[~np.isfinite(sg)] = 0.0
    sh[~np.isfinite(sh)] = 0.0
    iu = np.triu_indices(n, k=1)
    k = float(np.sum(sg[iu] * sh[iu]))
    ng = float(np.isfinite(xg).sum())
    nh = float(np.isfinite(xh).sum())
    # R_j = (n_g + 1 + Σ_i sgn(x_j − x_i)) / 2 ; eksik x_j için (n_g + 1)/2
    rg = (ng + 1.0 + sg.sum(axis=0)) / 2.0
    rh = (nh + 1.0 + sh.sum(axis=0)) / 2.0
    rg[~np.isfinite(xg)] = (ng + 1.0) / 2.0
    rh[~np.isfinite(xh)] = (nh + 1.0) / 2.0
    return (k + 4.0 * float(np.sum(rg * rh)) - n * (ng + 1.0) * (nh + 1.0)) / 3.0


def _p_two_sided(z: float) -> float:
    return float(math.erfc(abs(z) / math.sqrt(2.0)))


def _z(s: float, var: float) -> float:
    if var <= 0:
        return 0.0
    if s > 0:
        return (s - 1.0) / math.sqrt(var)
    if s < 0:
        return (s + 1.0) / math.sqrt(var)
    return 0.0


def seasonal_mann_kendall(series: Mapping[int, tuple[Sequence[float], Sequence[float]]]) -> dict:
    """Mevsimsel MK: S, bağımsızlık varsayımlı ve bağımlılık düzeltmeli varyans, Z ve p (ikisi ayrı)."""
    seasons = sorted(series)
    cleaned = {g: _clean(*series[g]) for g in seasons}
    s_tot, var_ind = 0, 0.0
    n_tot = 0
    for g in seasons:
        s, v, n = mk_season(cleaned[g][1])
        s_tot += s
        var_ind += v
        n_tot += n
    axis = sorted({float(y) for g in seasons for y in cleaned[g][0]})
    pos = {y: i for i, y in enumerate(axis)}
    aligned = {}
    for g in seasons:
        a = np.full(len(axis), np.nan)
        for y, v in zip(*cleaned[g]):
            a[pos[float(y)]] = v
        aligned[g] = a
    cov = 0.0
    for i, g in enumerate(seasons):
        for h in seasons[i + 1:]:
            cov += 2.0 * _hs_cov(aligned[g], aligned[h])
    var_dep = var_ind + cov
    z_ind, z_dep = _z(s_tot, var_ind), _z(s_tot, var_dep)
    return {"S": int(s_tot), "n": int(n_tot), "var_independent": var_ind, "var_dependence_corrected": var_dep,
            "z_independent": z_ind, "p_independent": _p_two_sided(z_ind) if var_ind > 0 else float("nan"),
            "z_dependence_corrected": z_dep,
            "p_dependence_corrected": _p_two_sided(z_dep) if var_dep > 0 else float("nan")}


def bh_qvalues(p: Sequence[float]) -> np.ndarray:
    """Benjamini–Hochberg q değerleri (NaN korunur, NaN olmayanlar arasında m sayılır)."""
    p = np.asarray(p, dtype=np.float64)
    q = np.full(p.shape, np.nan)
    ok = np.isfinite(p)
    m = int(ok.sum())
    if m == 0:
        return q
    pv = p[ok]
    o = np.argsort(pv, kind="stable")
    ranked = pv[o] * m / np.arange(1, m + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    out = np.empty(m)
    out[o] = np.minimum(ranked, 1.0)
    q[ok] = out
    return q


__all__ = ["seasonal_sen_slope", "mk_season", "seasonal_mann_kendall", "bh_qvalues"]
