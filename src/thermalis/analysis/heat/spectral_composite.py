"""CP02 — destek farkında zamansal toplama (saf numpy; G/Ç yok).

Sıra (sahip onaylı yöntem kaydı): sahne düzeyinde indeks → piksel başına aylık medyan (o yıl ve takvim ayındaki geçerli
sahne indeksleri) → tam sezon değeri = Haziran/Temmuz/Ağustos ay medyanlarının medyanı (üç ay ŞART) → dönem değeri =
dönemdeki tam sezon değerlerinin medyanı (her yıl bir kez; eşit yıl temsili).

Kısmi sezon tam sezon ürününe hiçbir zaman girmez; yalnız destek katmanında sayılır. Bant medyanından türetilen indeks
farklı ürün kimliğidir ve burada üretilmez. Eşik (dönem başına en az tam sezon sayısı) çağırandan gelir ve ASLA
gevşetilmez: destek yetersizse değer NoData, sayımlar destek katmanlarında korunur.
"""

from __future__ import annotations

import warnings
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

SEASON_MONTHS = (6, 7, 8)
SUPPORT_LAYERS = ("n_obs", "n_complete_seasons", "n_low_support_months", "n_partial_seasons",
                  "n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C", "n_obs_regime_unknown")
REGIME_LAYER = {"A": "n_obs_regime_A", "B": "n_obs_regime_B", "C": "n_obs_regime_C"}


def _nanmedian(a: np.ndarray, axis: int) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmedian(a, axis=axis)


def month_medians(stack: np.ndarray, obs: Sequence[Mapping[str, Any]], months: Iterable[int] = SEASON_MONTHS
                  ) -> dict[tuple[int, int], dict[str, np.ndarray]]:
    """(yıl, ay) → {"median": float64 (NaN: gözlem yok), "count": int (geçerli gözlem sayısı),
    "regime_counts": {rejim: int}}. ``stack``: (gözlem, hücre), geçersiz = NaN."""
    if stack.ndim != 2 or stack.shape[0] != len(obs):
        raise ValueError("stack_obs_mismatch")
    n = stack.shape[1]
    finite = np.isfinite(stack)
    out: dict[tuple[int, int], dict[str, np.ndarray]] = {}
    years = sorted({int(o["year"]) for o in obs})
    for y in years:
        for m in months:
            idx = [i for i, o in enumerate(obs) if int(o["year"]) == y and int(o["month"]) == m]
            if not idx:
                out[(y, m)] = {"median": np.full(n, np.nan), "count": np.zeros(n, dtype=np.int32),
                               "regime_counts": {}}
                continue
            sub = stack[idx]
            rc: dict[str, np.ndarray] = {}
            for i in idx:
                reg = str(obs[i].get("regime") or "unknown")
                rc[reg] = rc.get(reg, np.zeros(n, dtype=np.int32)) + finite[i].astype(np.int32)
            out[(y, m)] = {"median": _nanmedian(sub.astype(np.float64), 0) if len(idx) > 1 else sub[0].astype(np.float64),
                           "count": finite[idx].sum(axis=0).astype(np.int32), "regime_counts": rc}
    return out


def seasons(mm: Mapping[tuple[int, int], Mapping[str, Any]], years: Iterable[int], months: Sequence[int] = SEASON_MONTHS
            ) -> dict[int, dict[str, np.ndarray]]:
    """Yıl → {"value": tam sezon medyanı (NaN: tam değil), "complete": bool, "partial": bool}."""
    out: dict[int, dict[str, np.ndarray]] = {}
    for y in years:
        meds = np.stack([mm[(y, m)]["median"] for m in months])
        has = np.isfinite(meds)
        complete = has.all(axis=0)
        partial = has.any(axis=0) & ~complete
        val = np.full(meds.shape[1], np.nan)
        if complete.any():
            val[complete] = np.median(meds[:, complete], axis=0)
        out[y] = {"value": val, "complete": complete, "partial": partial}
    return out


def period_composite(stack: np.ndarray, obs: Sequence[Mapping[str, Any]], *, years: tuple[int, int],
                     min_complete_seasons: int, months: Sequence[int] = SEASON_MONTHS,
                     _cache: dict[str, Any] | None = None) -> dict[str, Any]:
    """Tek dönem: değer (float32; destek yetersizse NaN), yayımlanma maskesi ve destek katmanları (uint16).

    ``min_complete_seasons`` yöntem kaydından gelir; hücre en az bu kadar tam sezona sahip değilse değer yazılmaz."""
    if int(min_complete_seasons) < 1:
        raise ValueError("min_complete_seasons_must_be_positive")
    if _cache is not None and "mm" in _cache:
        mm, ss = _cache["mm"], _cache["ss"]
    else:
        mm = month_medians(stack, obs, months)
        ss = seasons(mm, sorted({int(o["year"]) for o in obs}), months)
        if _cache is not None:
            _cache.update({"mm": mm, "ss": ss})
    n = stack.shape[1]
    a, b = int(years[0]), int(years[1])
    yrs = [y for y in sorted(ss) if a <= y <= b]
    sup = {k: np.zeros(n, dtype=np.int64) for k in SUPPORT_LAYERS}
    vals = []
    for y in yrs:
        c = ss[y]["complete"]
        sup["n_complete_seasons"] += c
        sup["n_partial_seasons"] += ss[y]["partial"]
        for m in months:
            cnt = mm[(y, m)]["count"]
            sup["n_obs"] += np.where(c, cnt, 0)
            sup["n_low_support_months"] += c & (cnt == 1)
            for reg, rc in mm[(y, m)]["regime_counts"].items():
                sup[REGIME_LAYER.get(reg, "n_obs_regime_unknown")] += np.where(c, rc, 0)
        vals.append(ss[y]["value"])
    value = _nanmedian(np.stack(vals), 0) if vals else np.full(n, np.nan)
    published = sup["n_complete_seasons"] >= int(min_complete_seasons)
    value = np.where(published, value, np.nan).astype(np.float32)
    for k, v in sup.items():
        if int(v.max(initial=0)) > np.iinfo(np.uint16).max:
            raise OverflowError(f"support_layer_overflow:{k}")
    return {"value": value, "published": published, "support": {k: v.astype(np.uint16) for k, v in sup.items()},
            "years": yrs, "min_complete_seasons": int(min_complete_seasons)}


def composites(stack: np.ndarray, obs: Sequence[Mapping[str, Any]], periods: Mapping[str, Mapping[str, Any]],
               months: Sequence[int] = SEASON_MONTHS) -> dict[str, dict[str, Any]]:
    cache: dict[str, Any] = {}
    return {pid: period_composite(stack, obs, years=tuple(p["years"]), min_complete_seasons=p["min_complete_seasons"],
                                  months=months, _cache=cache)
            for pid, p in sorted(periods.items())}
