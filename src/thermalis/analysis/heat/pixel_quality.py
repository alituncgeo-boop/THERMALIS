"""Sahip kararıyla hücre düzeyinde geçersizleştirme (CP01-D5). Evrensel eşik YOKTUR: karar, ürün kimliği + üye SHA'sı
ile bağlı tek tek sayılmış ızgara hücrelerini içerir (hücre listesi veri kökünde, SHA-256 ile sabit).

Uygulama ``cp01.analyse_scene``'e dokunmaz: sahne iki kez çözümlenir — özgün bantlarla ve karar hücrelerinde ST_B10 =
kaynak dolgu (0) ile — ve yalnız karar hücrelerinde farkın ``ST_FILL`` olduğu doğrulanır. Ardından neden biti
``ST_FILL`` yerine ``OWNER_INVALIDATED`` (bit 23) olur; özgün nedenler korunur, LST NaN olur, tüm profillerden çıkar ve
toplayıcılara/haritalara/tablolara giremez. Özgün gözlem kaynak üyede ve önceki yürütmede değişmeden kalır.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np

from . import landsat_l2 as L2

DECISION_ID = "CP01-D5"
OWNER_INVALIDATED_BIT = 23
OWNER_INVALIDATED = np.uint32(1 << OWNER_INVALIDATED_BIT)
if any(int(v) == int(OWNER_INVALIDATED) for v in L2.BIT.values()):
    raise RuntimeError("owner_invalidation_bit_collides_with_source_reason")
SOURCE_CODE_FILE = Path(__file__).resolve()


class PixelDecisionError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def profile_valid(reasons: np.ndarray, profile_id: str) -> np.ndarray:
    """Üretim geçerliliği: kaynak QA profili VE sahip geçersizleştirmesi yok."""
    return L2.profile_valid(reasons, profile_id) & ((reasons & OWNER_INVALIDATED) == 0)


def code_sha256() -> str:
    return hashlib.sha256(SOURCE_CODE_FILE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load(decisions: Mapping[str, Any] | None, analysis_root: Path, grid_id: str) -> dict[str, dict[str, Any]]:
    """Kabul edilmiş D5 kararından ürün → {hücreler, kimlik}. Hücre dosyası SHA'sı ve ızgara kimliği doğrulanır."""
    d = ((decisions or {}).get("decisions") or {}).get(DECISION_ID)
    if not d or d.get("status") not in ("ACCEPTED", "ACCEPTED_WITH_LIMITATIONS"):
        return {}
    out = {}
    for p in d.get("products") or []:
        f = Path(analysis_root) / p["cells_file"]["path"]
        if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != p["cells_file"]["sha256"]:
            raise PixelDecisionError("pixel_decision_cells_integrity", p["product_id"])
        rec = json.loads(f.read_text(encoding="utf-8"))
        if rec.get("grid_id") != grid_id or rec.get("product_id") != p["product_id"]:
            raise PixelDecisionError("pixel_decision_grid_or_product_mismatch", p["product_id"])
        rows, cols = np.asarray(rec["rows"], dtype=np.int64), np.asarray(rec["cols"], dtype=np.int64)
        if rows.size != p["cells"] or rows.size != cols.size:
            raise PixelDecisionError("pixel_decision_cell_count_mismatch", p["product_id"])
        out[p["product_id"]] = {"decision": DECISION_ID, "member_sha256": p["member_sha256"], "rows": rows, "cols": cols,
                                "cells": int(rows.size), "cells_sha256": p["cells_file"]["sha256"],
                                "reason_code": p.get("reason_code")}
    return out


def check_identity(records: list[Mapping[str, Any]], decided: Mapping[str, Mapping[str, Any]]) -> None:
    """Karar yalnız aynı içerikli ürüne uygulanır; farklı üye içeriği veya uygun olmayan ürün → hata (sessiz yok)."""
    by = {r["product_id"]: r for r in records}
    for pid, d in decided.items():
        r = by.get(pid)
        if r is None or not r["eligible"]:
            raise PixelDecisionError("pixel_decision_product_not_eligible", pid)
        got = {b: ((r.get("members") or {}).get(b) or {}).get("sha256") for b in d["member_sha256"]}
        if got != d["member_sha256"]:
            raise PixelDecisionError("pixel_decision_identity_conflict", pid)


def spec_parameter(d: Mapping[str, Any]) -> dict[str, Any]:
    """Sahne hesap kimliğine giren karar parametresi (yalnız etkilenen sahne)."""
    return {"decision": d["decision"], "cells": d["cells"], "cells_sha256": d["cells_sha256"],
            "implementation_sha256": code_sha256()}


def analyse(analyse_scene: Callable[..., tuple[dict[str, Any], dict[str, np.ndarray]]], bands: Mapping[str, Any],
            footprint: np.ndarray, d: Mapping[str, Any], *, cell_area_m2: float
            ) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    mask = np.zeros(footprint.shape, dtype=bool)
    mask[d["rows"], d["cols"]] = True
    m0, d0 = analyse_scene(bands, footprint, cell_area_m2=cell_area_m2)
    if not bool(d0["valid_Q0"][mask].all()):
        raise PixelDecisionError("pixel_decision_cells_not_q0_valid", int((~d0["valid_Q0"][mask]).sum()))
    b2 = dict(bands)
    st = np.array(bands["ST_B10"], copy=True)
    st[mask] = 0
    b2["ST_B10"] = st
    m1, d1 = analyse_scene(b2, footprint, cell_area_m2=cell_area_m2)
    fill = L2.BIT["ST_FILL"]
    diff = d1["reasons"] ^ d0["reasons"]
    if not (bool((diff[mask] == fill).all()) and not bool(diff[~mask].any())
            and np.array_equal(d1["lst"][~mask].view(np.uint32), d0["lst"][~mask].view(np.uint32))
            and bool(np.isnan(d1["lst"][mask]).all())):
        raise PixelDecisionError("pixel_invalidation_invariant_failed")
    reasons = d0["reasons"].copy()
    reasons[mask] |= OWNER_INVALIDATED
    opp = d1["opportunity"]
    d1["reasons"] = reasons
    d1["st_fill"] = (reasons & fill) != 0
    n = int(mask.sum())
    rc = L2.reason_counts(reasons, opp)
    rc["OWNER_INVALIDATED"] = int((mask & opp).sum())
    ex = L2.exclusive_invalidation_counts(reasons, opp)
    ex["OWNER_INVALIDATED"] = n           # bu hücreler kaynak QA'ya göre Q0-geçerliydi: tek neden sahip kararı
    m1["reason_counts_in_opportunity"] = rc
    m1["exclusive_q0_invalidation_in_opportunity"] = ex
    m1["reconciliation"]["exclusive_plus_multiple_equals_q0_invalid"] = sum(ex.values()) == m1["profiles"]["Q0"]["invalid_cells"]
    clear = d1["clear_opportunity"]
    m1["gap_evidence"] = {**m1["gap_evidence"],
                          "st_fill_in_clear_opportunity": int(np.count_nonzero(d1["st_fill"] & clear)),
                          "st_fill_and_emis_missing_in_clear_opportunity": int(np.count_nonzero(d1["st_fill"] & d1["emis_missing"] & clear)),
                          "st_fill_with_emis_present_in_clear_opportunity": int(np.count_nonzero(d1["st_fill"] & ~d1["emis_missing"] & clear))}
    orig = d0["lst"][mask].astype(np.float64)
    m1["owner_invalidation"] = {"decision": d["decision"], "reason_code": d.get("reason_code"), "cells": n,
                                "cells_sha256": d["cells_sha256"], "bit": OWNER_INVALIDATED_BIT,
                                "original_lst_degC": {"min": float(orig.min()), "max": float(orig.max()),
                                                      "median": float(np.median(orig))},
                                "q0_valid_cells_before": m0["profiles"]["Q0"]["valid_cells"],
                                "q0_valid_cells_after": m1["profiles"]["Q0"]["valid_cells"]}
    if m0["profiles"]["Q0"]["valid_cells"] - m1["profiles"]["Q0"]["valid_cells"] != n:
        raise PixelDecisionError("pixel_invalidation_count_mismatch")
    d1["owner_invalidated"] = mask
    return m1, d1
