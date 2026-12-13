"""CP02 — önceden kayıtlı tutarlılık tanıları (saf numpy; G/Ç yok). DOĞRULAMA DEĞİLDİR.

- Değişmez hedef seçimi: YALNIZ taban rejim (A) verisinden; hedef listesi karşılaştırmadan önce dondurulur (SHA-256).
- Rejim tutarlılığı: ay eşlemeli karşılaştırma, hedef başına ay farklarının medyanı, hedefler üzerinden medyan; belirsizlik
  mekânsal blok bootstrap ile (iid piksel aralığı yok). Yetersiz destek → INSUFFICIENT_EVIDENCE; ölçüt gevşetilmez.
- Yakın tarihli L8/L9 çiftleri: sensörler arası sayısal tutarlılık; yüzey değişimi ve bulut kenarı ayrılamaz.

BLAS'a dayalı korelasyon/kovaryans çağrıları kullanılmaz (bu ortamda yerel çökme kaydı var); yalnız sıralama/medyan.
"""

from __future__ import annotations

import hashlib
import warnings
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

PASS, FAIL, INSUFFICIENT = "PASS", "FAIL", "INSUFFICIENT_EVIDENCE"
WITHIN, OUTSIDE = "WITHIN_TOLERANCE", "OUTSIDE_TOLERANCE"
REFLECTANCE_QUANTITIES = ("SR_B3", "SR_B4", "SR_B5", "SR_B6")


def _nanmedian(a: np.ndarray, axis: int | None = None) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmedian(a, axis=axis)


def dilate(mask: np.ndarray, n: int) -> np.ndarray:
    """8-bağlantılı ikili genişletme (n hücre)."""
    out = mask.astype(bool).copy()
    for _ in range(int(n)):
        s = out.copy()
        s[1:, :] |= out[:-1, :]; s[:-1, :] |= out[1:, :]; s[:, 1:] |= out[:, :-1]; s[:, :-1] |= out[:, 1:]
        s[1:, 1:] |= out[:-1, :-1]; s[:-1, :-1] |= out[1:, 1:]; s[1:, :-1] |= out[:-1, 1:]; s[:-1, 1:] |= out[1:, :-1]
        out = s
    return out


def mad(yearly: np.ndarray, min_years: int) -> np.ndarray:
    """Yıllık medyanların medyan mutlak sapması (medyan etrafında); geçerli yıl < ``min_years`` → NaN."""
    n = np.isfinite(yearly).sum(axis=0)
    med = _nanmedian(yearly, 0)
    out = _nanmedian(np.abs(yearly - med), 0)
    return np.where(n >= int(min_years), out, np.nan)


def select_targets(*, domain: np.ndarray, opportunity: np.ndarray, valid: np.ndarray, water_flag: np.ndarray,
                   yearly: Mapping[str, np.ndarray], min_valid_share: float, decile: float, water_buffer_cells: int,
                   min_years: int, chunk: int = 1_000_000) -> dict[str, Any]:
    """Taban rejim (A) sayımları ve yıllık medyanlarından hedef seçimi. Sayımlar ve ``yearly[q]`` (yıl, alan hücresi)
    ALAN hücresi vektörleridir (``domain`` ızgarasındaki True hücrelerin satır sırası); bellek için parça parça işlenir.

    Ölçütler: geçerlilik payı >= ``min_valid_share``; su (alan dışı veya su bayrağı geçerli gözlemlerin yarısından
    fazlası) ve ``water_buffer_cells`` hücrelik genişletmesi dışında; her nicelik için yıllar arası MAD, aday kümedeki
    ``decile`` yüzdelik sınırının altında veya eşit (TÜM nicelikler için birlikte)."""
    dflat = np.flatnonzero(domain.ravel())
    n = dflat.size
    for a in (opportunity, valid, water_flag):
        if a.shape != (n,):
            raise ValueError("domain_vector_shape_mismatch")
    share = np.where(opportunity > 0, valid / np.maximum(opportunity, 1), 0.0)
    water_grid = ~domain
    water_grid.ravel()[dflat] |= (water_flag.astype(np.int64) * 2 > valid.astype(np.int64))
    near_water = dilate(water_grid, water_buffer_cells)
    base = (opportunity > 0) & (share >= float(min_valid_share)) & ~near_water.ravel()[dflat]
    mads = {}
    for q, a in sorted(yearly.items()):
        if a.ndim != 2 or a.shape[1] != n:
            raise ValueError("yearly_shape_mismatch")
        m = np.full(n, np.nan, dtype=np.float32)
        for s in range(0, n, int(chunk)):
            m[s:s + chunk] = mad(a[:, s:s + chunk], min_years)
        mads[q] = m
        base &= np.isfinite(m)
    thresholds = {}
    target = base.copy()
    for q, m in mads.items():
        vals = m[base]
        if vals.size == 0:
            thresholds[q] = None
            target[:] = False
            continue
        thr = float(np.percentile(vals, 100.0 * float(decile)))
        thresholds[q] = thr
        target &= m <= thr
    flat = np.sort(dflat[target]).astype(np.int64)
    return {"flat_index": flat, "count": int(flat.size), "sha256": hashlib.sha256(flat.tobytes()).hexdigest(),
            "candidates_after_validity_water_years": int(base.sum()), "mad_thresholds": thresholds,
            "water_cells_grid": int(water_grid.sum()), "near_water_excluded_in_domain": int(near_water.ravel()[dflat].sum())}


def block_ids(flat_index: np.ndarray, width: int, block: int) -> np.ndarray:
    r, c = np.divmod(np.asarray(flat_index, dtype=np.int64), int(width))
    return (r // block) * (int(width) // block + 1) + (c // block)


def block_bootstrap_median(values: np.ndarray, blocks: np.ndarray, *, replicates: int, seed: int,
                           level: float = 0.95) -> tuple[float, float] | None:
    ok = np.isfinite(values)
    v, bl = values[ok], blocks[ok]
    if v.size == 0:
        return None
    order = np.argsort(bl, kind="stable")
    v, bl = v[order], bl[order]
    ub, start = np.unique(bl, return_index=True)
    ends = np.append(start[1:], v.size)
    groups = [v[s:e] for s, e in zip(start, ends)]
    rng = np.random.default_rng(int(seed))
    meds = np.empty(int(replicates))
    for i in range(int(replicates)):
        pick = rng.integers(0, len(groups), size=len(groups))
        meds[i] = np.median(np.concatenate([groups[j] for j in pick]))
    a = (1.0 - level) / 2.0
    return float(np.quantile(meds, a)), float(np.quantile(meds, 1.0 - a))


def regime_month_medians(values: np.ndarray, obs: Sequence[Mapping[str, Any]], regime: str, month: int) -> np.ndarray:
    """``values``: (sahne, hedef) geçersiz NaN. Rejim+ay grubundaki gözlemlerin hedef başına medyanı."""
    idx = [i for i, o in enumerate(obs) if o.get("regime") == regime and int(o["month"]) == int(month)]
    if not idx:
        return np.full(values.shape[1], np.nan)
    return _nanmedian(values[idx], 0)


def regime_contrast(values: np.ndarray, obs: Sequence[Mapping[str, Any]], *, later: str, earlier: str,
                    months: Sequence[int] = (6, 7, 8)) -> np.ndarray:
    """Hedef başına ay eşlemeli fark: her ayda iki rejimin hedef medyanı varsa (later − earlier); hedefin kontrastı bu
    farkların medyanı (eşleşen ay yoksa NaN)."""
    diffs = np.stack([regime_month_medians(values, obs, later, m) - regime_month_medians(values, obs, earlier, m)
                      for m in months])
    return _nanmedian(diffs, 0)


def evaluate(per_target: np.ndarray, blocks: np.ndarray, *, tolerance: float, min_targets: int, min_blocks: int,
             replicates: int, seed: int) -> dict[str, Any]:
    ok = np.isfinite(per_target)
    n_t = int(ok.sum())
    n_b = int(np.unique(blocks[ok]).size) if n_t else 0
    med = float(np.median(per_target[ok])) if n_t else None
    ci = block_bootstrap_median(per_target, blocks, replicates=replicates, seed=seed) if n_t else None
    if n_t < int(min_targets) or n_b < int(min_blocks):
        status = INSUFFICIENT
    else:
        status = PASS if abs(med) <= float(tolerance) else FAIL
    return {"targets": n_t, "blocks": n_b, "median": med, "ci95_block_bootstrap": list(ci) if ci else None,
            "tolerance": float(tolerance), "status": status}


def combine(statuses: Iterable[str]) -> str:
    s = list(statuses)
    if any(x == FAIL for x in s):
        return FAIL
    if any(x == INSUFFICIENT for x in s) or not s:
        return INSUFFICIENT
    return PASS


def near_date_pairs(records: Sequence[Mapping[str, Any]], max_days: int) -> list[dict[str, Any]]:
    """Uygun (L8, L9) sahne çiftleri, |tarih farkı| <= ``max_days`` (her sahne birden çok çifte girebilir)."""
    l8 = [r for r in records if r.get("spacecraft") == "LANDSAT_8"]
    l9 = [r for r in records if r.get("spacecraft") == "LANDSAT_9"]
    out = []
    for a in sorted(l8, key=lambda r: r["product_id"]):
        for b in sorted(l9, key=lambda r: r["product_id"]):
            d = abs((date.fromisoformat(b["acquisition_date"]) - date.fromisoformat(a["acquisition_date"])).days)
            if d <= int(max_days):
                out.append({"l8": a["product_id"], "l9": b["product_id"], "days_apart": d})
    return out


def pair_consistency(v8: np.ndarray, v9: np.ndarray) -> dict[str, Any]:
    ok = np.isfinite(v8) & np.isfinite(v9)
    d = v9[ok] - v8[ok]
    return {"common_targets": int(ok.sum()), "median_l9_minus_l8": float(np.median(d)) if d.size else None}


def sensitivity_stats(diff: np.ndarray) -> dict[str, Any]:
    x = diff[np.isfinite(diff)].astype(np.float64)
    if x.size == 0:
        return {"n": 0}
    return {"n": int(x.size), "mae": float(np.abs(x).mean()), "median": float(np.median(x)),
            "p05": float(np.percentile(x, 5)), "p95": float(np.percentile(x, 95)),
            "share_abs_gt_0.02": float((np.abs(x) > 0.02).mean())}
