"""CP03.unit — idari birim termal özetleri (saf numpy; örtüşme ağırlıkları çağırandan gelir).

* Ağırlık: hücrenin birim poligonu ∩ CP00 alanı ile örtüşme alanı (m²). Hücre birden çok birimle örtüşebilir; her
  birime yalnız kendi örtüşme alanıyla katkı verir.
* Kapsama = geçerli değerli hücrelerin örtüşme alanı / birimdeki tüm hücre örtüşme alanı. K03 kapsama eşiğinin
  (protokolden) altında birim değeri ``INSUFFICIENT_EVIDENCE`` olur; eşik düşürülmez.
* Mekânsal P90 (alan ağırlıklı) zamansal P90'dan ayrı alandır; geri alım belirsizliği yayılmaz (``NOT_PROPAGATED``).
* Ağırlıklı nicelik tanımı: değerler sıralanır; birikimli ağırlığın toplamın ``q`` katına ilk ulaştığı/aştığı değer
  (ters dağılım fonksiyonu, ara değerleme yok).
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np

INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
COMPUTED = "COMPUTED"
NO_OVERLAP = "NO_OVERLAP"


def weighted_quantile(values: Sequence[float], weights: Sequence[float], q: float) -> float:
    v = np.asarray(values, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    if v.shape != w.shape:
        raise ValueError("values_weights_shape_mismatch")
    if not 0.0 <= float(q) <= 1.0:
        raise ValueError("quantile_out_of_range")
    ok = np.isfinite(v) & np.isfinite(w) & (w > 0)
    v, w = v[ok], w[ok]
    if v.size == 0:
        return float("nan")
    o = np.argsort(v, kind="stable")
    v, w = v[o], w[o]
    cw = np.cumsum(w)
    k = int(np.searchsorted(cw, float(q) * cw[-1], side="left"))
    return float(v[min(k, v.size - 1)])


def unit_statistics(values: Sequence[float], overlap_m2: Sequence[float], *, min_coverage: float,
                    support: Sequence[float] | None = None) -> dict[str, Any]:
    """Tek birim: alan ağırlıklı ortalama, medyan, mekânsal P90, kapsama ve destek özeti."""
    v = np.asarray(values, dtype=np.float64)
    w = np.asarray(overlap_m2, dtype=np.float64)
    if v.shape != w.shape:
        raise ValueError("values_weights_shape_mismatch")
    if np.any(w < 0) or not np.all(np.isfinite(w)):
        raise ValueError("invalid_overlap_weight")
    total = float(w.sum())
    valid = np.isfinite(v) & (w > 0)
    valid_area = float(w[valid].sum())
    rec: dict[str, Any] = {"n_cells": int(np.count_nonzero(w > 0)), "n_valid_cells": int(np.count_nonzero(valid)),
                           "overlap_area_m2": total, "valid_area_m2": valid_area,
                           "coverage": (valid_area / total) if total > 0 else None,
                           "min_coverage": float(min_coverage),
                           "retrieval_uncertainty": "NOT_PROPAGATED"}
    if support is not None:
        s = np.asarray(support, dtype=np.float64)
        if s.shape != v.shape:
            raise ValueError("support_shape_mismatch")
        rec["support_min"] = float(s[valid].min()) if valid.any() else None
        rec["support_median"] = float(np.median(s[valid])) if valid.any() else None
    if total <= 0:
        return {**rec, "status": NO_OVERLAP, "mean": None, "median": None, "spatial_p90": None}
    if valid_area / total < float(min_coverage):
        return {**rec, "status": INSUFFICIENT_EVIDENCE, "mean": None, "median": None, "spatial_p90": None}
    vv, ww = v[valid], w[valid]
    return {**rec, "status": COMPUTED, "mean": float(np.sum(vv * ww) / np.sum(ww)),
            "median": weighted_quantile(vv, ww, 0.5), "spatial_p90": weighted_quantile(vv, ww, 0.9)}


__all__ = ["weighted_quantile", "unit_statistics", "INSUFFICIENT_EVIDENCE", "COMPUTED", "NO_OVERLAP"]
