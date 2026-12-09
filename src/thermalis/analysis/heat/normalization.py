"""CP01 gösterim normalizasyonu — üretim kodu (Kapı 1 çalışma betiklerinin test edilmiş karşılığı).

Kural (sahip kararı CP01-D4): her sahnenin idari alan içi Q0-geçerli hücrelerinde, alt ve üst kuyruğun her biri o
sahnenin hücrelerinin ``tail_fraction_max`` oranını aşmayacak biçimde, tüm sahnelerde ortak EN DAR tam-derece aralığı:
``lo = floor(min_s q_lo(s))``, ``hi = ceil(max_s q_hi(s))``; ``q_lo`` = ``tail`` birikimli oranına ulaşan kutunun alt
kenarı, ``q_hi`` = ``1 - tail`` oranına ulaşan kutunun üst kenarı (0.1 °C kutular, -40 °C başlangıç).

Yalnız GÖSTERİM: GeoTIFF değerleri değişmez; aralık dışı değerler uç renklerle gösterilir. Onaylı aralık (karar
kaydı) kural sonucundan farklıysa üretim aralığı KENDİLİĞİNDEN değiştirmez: ``proposal`` üretir ve durum
``REQUIRES_OWNER_APPROVAL`` olur.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np

from .contracts import fingerprint

SCHEMA = "thermalis.analysis.heat.cp01.display-normalization/1"
METHOD_VERSION = "1"


def histogram(values: np.ndarray, *, start: float, step: float, nbins: int) -> tuple[np.ndarray, int, int]:
    x = np.asarray(values, dtype=np.float64)
    idx = np.floor((x - start) / step).astype(np.int64)
    under, over = int(np.count_nonzero(idx < 0)), int(np.count_nonzero(idx >= nbins))
    return np.bincount(np.clip(idx, 0, nbins - 1), minlength=nbins).astype(np.int64), under, over


def _edges(start: float, step: float, nbins: int) -> np.ndarray:
    return start + step * np.arange(nbins + 1)


def lo_quantile_edge(h: np.ndarray, q: float, edges: np.ndarray) -> float:
    c = np.cumsum(h)
    return float(edges[int(np.searchsorted(c, q * c[-1], side="left"))])


def hi_quantile_edge(h: np.ndarray, q: float, edges: np.ndarray) -> float:
    c = np.cumsum(h)
    return float(edges[int(np.searchsorted(c, (1 - q) * c[-1], side="left")) + 1])


def rule_range(hists: np.ndarray, *, start: float, step: float, tail: float) -> tuple[int, int]:
    if hists.ndim != 2 or hists.shape[0] == 0 or np.any(hists.sum(axis=1) == 0):
        raise ValueError("every scene needs a non-empty histogram")
    e = _edges(start, step, hists.shape[1])
    return (math.floor(min(lo_quantile_edge(h, tail, e) for h in hists)),
            math.ceil(max(hi_quantile_edge(h, tail, e) for h in hists)))


def tails(h: np.ndarray, lo: float, hi: float, *, start: float, step: float) -> tuple[float, float]:
    i0, i1 = int(round((lo - start) / step)), int(round((hi - start) / step))
    n = h.sum()
    return float(h[:i0].sum() / n), float(h[i1:].sum() / n)


def evaluate(scene_values: Iterable[tuple[str, np.ndarray]], decision: Mapping[str, Any]) -> dict[str, Any]:
    """``scene_values``: (ürün kimliği, idari alan içi Q0-geçerli LST değerleri). ``decision``: CP01-D4 kaydı."""
    p = decision["rule_parameters"]
    start, step, tail = float(p["histogram_start_degC"]), float(p["histogram_bin_degC"]), float(p["tail_fraction_max"])
    nb = int(round((100.0 - start) / step))
    pids, H, under, over = [], [], 0, 0
    for pid, v in scene_values:
        h, u, o = histogram(v, start=start, step=step, nbins=nb)
        pids.append(pid); H.append(h); under += u; over += o
    if not pids:
        raise ValueError("no scenes")
    Hm = np.stack(H)
    lo, hi = rule_range(Hm, start=start, step=step, tail=tail)
    alo, ahi = (float(x) for x in decision["range_degC"])
    per = []
    for pid, h in zip(pids, Hm):
        b, a = tails(h, alo, ahi, start=start, step=step)
        per.append({"product_id": pid, "valid_cells": int(h.sum()), "below_fraction": b, "above_fraction": a})
    pb, pa = tails(Hm.sum(axis=0), alo, ahi, start=start, step=step)
    ok_rule = (lo, hi) == (int(alo), int(ahi))
    worst_b = max(per, key=lambda r: r["below_fraction"])
    worst_a = max(per, key=lambda r: r["above_fraction"])
    rec = {"schema": SCHEMA, "method_version": METHOD_VERSION, "rule": decision["rule"],
           "rule_parameters": dict(p), "scene_set": sorted(pids), "scenes": len(pids),
           "rule_range_degC": [lo, hi], "approved_range_degC": [alo, ahi],
           "approved_by": {"decision": "CP01-D4", "status": decision.get("status"),
                           "decision_sha256": fingerprint(dict(decision))},
           "per_scene_tails_at_approved_range": per,
           "archive_tails_at_approved_range": {"below": pb, "above": pa},
           "worst_scene": {"below": {"product_id": worst_b["product_id"], "fraction": worst_b["below_fraction"]},
                           "above": {"product_id": worst_a["product_id"], "fraction": worst_a["above_fraction"]}},
           "scenes_with_tail_above_limit": {"below": sum(r["below_fraction"] > tail for r in per),
                                            "above": sum(r["above_fraction"] > tail for r in per)},
           "histogram_out_of_range_values": {"below_start": under, "above_end": over},
           "display_only": "GeoTIFF values are never altered; values outside the range use the end colours",
           "status": "APPROVED_RANGE_CONFIRMED" if ok_rule else "REQUIRES_OWNER_APPROVAL",
           "proposal": None if ok_rule else {"range_degC": [lo, hi], "basis": "same rule on the current scene set",
                                             "note": "not applied; the approved range stays in force until the owner approves a new range"}}
    return {"record": rec, "pids": pids, "hist": Hm, "start": start, "step": step}


def scene_values_from_run(run: Path, product_ids: list[str], mask: np.ndarray, lst_path: Any) -> Iterable[tuple[str, np.ndarray]]:
    """``lst_path(pid) -> Path`` (manifest-doğrulanmış). Değerler alan içi ve sonlu (Q0-geçerli) hücrelerdir."""
    from osgeo import gdal
    gdal.UseExceptions()
    for pid in product_ids:
        ds = gdal.Open(str(lst_path(pid)), gdal.GA_ReadOnly)
        a = ds.GetRasterBand(1).ReadAsArray()
        ds = None
        if a.shape != mask.shape:
            raise ValueError(f"grid_shape_mismatch:{pid}")
        yield pid, a[mask & np.isfinite(a)]
