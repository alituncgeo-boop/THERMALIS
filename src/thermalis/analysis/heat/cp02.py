"""HEAT CP02 — Spectral Environment (Landsat dalı): sahne düzeyinde NDVI / NDMI / MNDWI, ortak girdi QA + indekse özgü
geçerlilik, destek farkında dönem bileşkeleri ve önceden kayıtlı tutarlılık tanıları.

Kapsam sınırları: CP02-S2 BLOKE (DATA'da MTD meta verili S2 L2A yok); trend, nedensel değişim, boşluk doldurma, bant
medyanı indeksi, NDBI arşivi, spektral×termal ortak analiz YOK. Sonraki checkpoint'e geçilmez.

Yöntem parametreleri (kanonik aerosol politikası, fiziksel aralık, dönemler, destek eşikleri, rejim tanımları, sahne
dışlamaları) kodda değil, sahip onaylı ÖZEL yöntem kaydındadır (veri kökü altında). Kayıt ve donmuş doğrulama tasarımı
şehir yapılandırmasındaki SHA-256 değerleriyle bağlanır; uyuşmazlık çalıştırmayı durdurur (sessiz değişiklik yok).

Veri yolu: yalnız DATA ``/api/data/v1`` (doğrulanmış üye malzemeleştirme). Izgara: CP00 kayıtlı 30 m ızgarası, tam sayı
ofsetli pencere, yeniden örnekleme yok. Yürütme ``.partial-<run_id>`` içinde, sahne düzeyinde doğrulanmış devam, atomik
tamamlanma. Bellek: sahne analizi satır şeritleriyle, bileşkeler satır karolarıyla yapılır.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import time
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping

import numpy as np

from . import cp01 as C1
from . import crs as hcrs
from . import landsat_l2 as L2
from . import spectral_composite as SC
from . import spectral_l2 as S
from . import spectral_validation as SV
from .acceptance import gates as acceptance_gates
from .acceptance import load_owner_decisions
from .contracts import (InputPin, ResultSpec, code_fingerprint, environment_fingerprint, fingerprint, git_provenance,
                        result_record, sha256_file)
from .cp00 import ACCESS_RANK, derived_access, load_city
from .data_client import DataAccessError, DataSource, resolve_pinned
from .dependencies import RESOURCES, Graph, load_methodology

ANALYSIS_ID = "HEAT"
CHECKPOINT = "CP02"
NODE = "CP02.landsat_spectral"
METHOD_ID = "thermalis.analysis.heat.cp02.spectral-method/1"
SCENE_METRICS_SCHEMA = "thermalis.analysis.heat.cp02.scene-metrics/1"
RECORD_SCHEMA = "thermalis.analysis.heat.cp02.method-record/1"
DESIGN_SCHEMA = "thermalis.analysis.heat.cp02.validation-design/1"
RUN_ID_RE = re.compile(r"cp02-\d{8}T\d{6}Z-[0-9a-f]{6}")
RUN_MODES = ("production", "smoke")
DEFAULT_MIN_FREE_GIB = 20.0
STRIP_ROWS = 512
TILE_ROWS = 128
FINALIZATION_FILES = ("manifest.json", "run_summary.json")
REVIEW_REQUIRED = "REVIEW_REQUIRED"
POLICY_IDS = ("P0", "P1", "P3")
ACCUM_KEYS = ("opportunity", "valid_P0", "valid_P1", "valid_P3")
MEMBERS_USED = ("MTL.json",) + S.RASTER_BANDS
IDENTITY_ONLY_MEMBERS = ("ST_B10",)   # sahne dışlama kimliği bağlamı için (okunmaz)
SR_NODATA = 0.0
QUANTITIES = S.SR_BANDS + S.INDEX_IDS


class CP02Error(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


write_json = C1.write_json


def _savez_atomic(path: Path, arrays: Mapping[str, np.ndarray]) -> None:
    """NPZ önbelleğini geçici dosyaya yazar, ``os.replace`` ile yerine koyar (yarım arşiv kalmaz)."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        np.savez(f, **arrays)
    os.replace(tmp, path)


def _load_scene_caches(acc_path: Path, sample_path: Path) -> dict[str, np.ndarray] | None:
    """Sahne önbelleklerini tam okur; okunamayan/eksik arşivde ``None`` döner (sahne yeniden üretilir)."""
    try:
        with np.load(acc_path, allow_pickle=False) as z:
            acc = {k: z[k] for k in ACCUM_KEYS}
        with np.load(sample_path, allow_pickle=False) as z:
            for k in z.files:
                z[k]
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile, zlib.error):
        return None
    return acc


# ======================================================================================================================
# Yapılandırma ve özel kayıtlar

def load_config(city_id: str, path: Path | None = None) -> dict[str, Any]:
    p = path or RESOURCES / "cp02" / f"{city_id}.json"
    if not p.is_file():
        raise CP02Error("cp02_city_config_missing", city_id)
    cfg = json.loads(p.read_text(encoding="utf-8"))
    if cfg.get("city_id") != city_id or cfg.get("checkpoint") != CHECKPOINT:
        raise CP02Error("cp02_city_config_mismatch", {"city_id": cfg.get("city_id"), "checkpoint": cfg.get("checkpoint")})
    return cfg


def _private_path(analysis_root: Path, rel: str) -> Path:
    pp = PurePosixPath(rel)
    if pp.is_absolute() or ".." in pp.parts or not pp.parts or ":" in rel or "\\" in rel:
        raise CP02Error("private_record_path_invalid", rel)
    p = (Path(analysis_root) / Path(*pp.parts)).resolve()
    if Path(analysis_root).resolve() not in p.parents:
        raise CP02Error("private_record_path_invalid", rel)
    return p


def load_bound_record(analysis_root: Path, ref: Mapping[str, Any], *, schema: str, city_id: str) -> tuple[dict[str, Any], str]:
    """Veri kökündeki özel kaydı okur; bayt SHA-256'sı yapılandırmadaki değerle eşleşmezse durur."""
    p = _private_path(analysis_root, str(ref.get("path") or ""))
    if not p.is_file():
        raise CP02Error("private_record_missing", ref.get("path"))
    got = sha256_file(p)
    if got != ref.get("sha256"):
        raise CP02Error("private_record_sha256_mismatch", {"path": ref.get("path")})
    rec = json.loads(p.read_text(encoding="utf-8"))
    if rec.get("schema") != schema or rec.get("city_id") != city_id or rec.get("checkpoint") != CHECKPOINT:
        raise CP02Error("private_record_identity_mismatch", ref.get("path"))
    return rec, got


def method_parameters(record: Mapping[str, Any]) -> dict[str, Any]:
    """Özel yöntem kaydından (doğrulanmış) çalıştırma parametreleri. Eksik alan → hata (varsayılan yok)."""
    if record.get("status") != "OWNER_APPROVED":
        raise CP02Error("method_record_not_approved", record.get("status"))
    d = record.get("decisions") or {}
    try:
        d1, d3, d79 = d["D1"], d["D3"], d["D7_D9"]
        regimes = d["processing_regimes"]["regimes"]
        canonical = d1["canonical_policy"]
        policies = {k: d1["policies"][k] for k in POLICY_IDS}
        interval = tuple(float(x) for x in d3["physical_reflectance_interval"])
        periods = {k: {"years": [int(v["years"][0]), int(v["years"][1])],
                       "min_complete_seasons": int(v["min_complete_seasons"]),
                       "sensitivity_min_complete_seasons": v.get("sensitivity_min_complete_seasons")}
                   for k, v in d79["periods"].items()}
        coverage = float(d79["coverage_candidate"])
        excluded = list(d["D2"]["excluded_products"])
        restricted = [str(x) for x in d["D5"]["domain_restricted_indices"]]
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise CP02Error("method_record_incomplete", str(exc)) from None
    if canonical not in POLICY_IDS or len(interval) != 2 or not interval[0] < interval[1]:
        raise CP02Error("method_record_invalid", {"canonical": canonical, "interval": interval})
    for p in policies.values():
        S.validate_policy(p)
    if not set(restricted) <= set(S.INDEX_IDS):
        raise CP02Error("method_record_invalid", {"domain_restricted_indices": restricted})
    return {"canonical_policy": canonical, "policies": policies, "interval": interval, "periods": periods,
            "coverage_candidate": coverage, "excluded_products": excluded, "regimes": regimes,
            "domain_restricted_indices": sorted(restricted)}


def exclusion_decisions(params: Mapping[str, Any]) -> dict[str, Any]:
    """Özel kayıttaki ürün dışlamaları → CP01 dışlama mekanizmasının girdi biçimi (kimlik bağlamalı)."""
    return {"decisions": {"CP02-D2": {"status": "ACCEPTED", "excluded_products": [
        {"product_id": e["product_id"], "observation_id": e.get("observation_id"),
         "member_sha256": dict(e.get("member_sha256") or {}), "reason_code": "owner_excluded_cp02_d2"}
        for e in params["excluded_products"]]}}}


# ======================================================================================================================
# Envanter

def scene_record(item: Mapping[str, Any], mtl: Mapping[str, Any] | None, pin: InputPin, grid: Any, grid_crs: Any,
                 cfg: Mapping[str, Any], regimes: Mapping[str, Any]) -> dict[str, Any]:
    it, p = item["item"], item.get("properties") or {}
    issues: list[str] = []
    flt = cfg["acquisition_filter"]
    lm = (mtl or {}).get(S.MTL_ROOT, {})
    ia = lm.get("IMAGE_ATTRIBUTES", {})
    pc = lm.get("PRODUCT_CONTENTS", {})
    acq = p.get("acquisition_date") or it.get("acquisition_date")
    rad = S.mtl_reflectance(mtl)
    reg = S.processing_regime(mtl, regimes)
    rec: dict[str, Any] = {
        "item_id": it["item_id"], "product_id": it.get("product_id"), "scene_id": it.get("scene_id"),
        "observation_id": C1.observation_identity(item), "spacecraft": p.get("platform"), "sensor": p.get("sensor"),
        "acquisition_date": acq, "acquisition_datetime_utc": p.get("datetime"),
        "processing_date_utc": p.get("date_product_generated"), "collection_number": p.get("collection_number"),
        "collection_category": p.get("collection_category"), "processing_level": p.get("processing_level"),
        "wrs_path": p.get("wrs_path"), "wrs_row": p.get("wrs_row"), "year": int(acq[:4]), "month": int(acq[5:7]),
        "cloud_cover": p.get("cloud_cover"), "cloud_cover_land": p.get("cloud_cover_land"),
        "regime": reg["regime"], "regime_fields": reg["fields"], "regime_reason": reg["reason"],
        "radiometry": {b: {"mult": v["mult"], "add": v["add"], "qmin": v["qmin"], "qmax": v["qmax"]}
                       for b, v in rad["bands"].items()},
        "l1_toa_keys_with_identical_names_present": rad.get("l1_toa_keys_with_identical_names_present"),
        "release": {"dataset_id": pin.dataset_id, "dataset_version": pin.dataset_version, "content_id": pin.content_id,
                    "package_id": pin.package_id},
        "members": {}, "issues": issues}
    if mtl is None:
        issues.append("mtl_unavailable")
    else:
        issues.extend(rad["issues"])
        cross = {"product_id": pc.get("LANDSAT_PRODUCT_ID") == rec["product_id"], "date": ia.get("DATE_ACQUIRED") == acq,
                 "spacecraft": ia.get("SPACECRAFT_ID") == rec["spacecraft"],
                 "path": str(ia.get("WRS_PATH")) == str(rec["wrs_path"]), "row": str(ia.get("WRS_ROW")) == str(rec["wrs_row"])}
        issues.extend(f"mtl_contract_mismatch:{k}" for k, ok in cross.items() if not ok)
    checks = {"spacecraft": rec["spacecraft"] in flt["spacecraft"], "collection_number": rec["collection_number"] == flt["collection_number"],
              "processing_level": rec["processing_level"] == flt["processing_level"],
              "collection_category": rec["collection_category"] == flt["collection_category"],
              "wrs_path": str(rec["wrs_path"]) == flt["wrs_path"], "wrs_row": str(rec["wrs_row"]) == flt["wrs_row"],
              "month": rec["month"] in flt["months"], "year": flt["years"][0] <= rec["year"] <= flt["years"][1]}
    issues.extend(f"filter_mismatch:{k}" for k, ok in checks.items() if not ok)
    ref_geo = None
    for band in MEMBERS_USED + IDENTITY_ONLY_MEMBERS:
        a = C1._asset(item, band)
        if a is None:
            if band not in IDENTITY_ONLY_MEMBERS:
                issues.append(f"member_missing:{band}")
            continue
        mem = {"member": a.get("member"), "sha256": a.get("sha256"), "bytes": a.get("bytes"),
               "used": band not in IDENTITY_ONLY_MEMBERS}
        if not a.get("sha256"):
            issues.append(f"member_sha256_missing:{band}")
        ras = a.get("raster")
        if band != "MTL.json" and band not in IDENTITY_ONLY_MEMBERS:
            if not ras:
                issues.append(f"raster_metadata_missing:{band}")
            else:
                b0 = ras["bands"][0]
                geo = {"geotransform": [float(v) for v in ras["geotransform"]], "width": ras["width"],
                       "height": ras["height"], "epsg": (ras.get("crs") or {}).get("epsg"),
                       "wkt_sha256": (ras.get("crs") or {}).get("wkt_sha256")}
                mem.update({"dtype": b0.get("dtype"), "nodata": b0.get("nodata"), **geo,
                            "scale": a.get("scale"), "add_offset": a.get("add_offset")})
                if b0.get("dtype") != S.EXPECTED_DTYPES[band]:
                    issues.append(f"dtype_contract_mismatch:{band}:{b0.get('dtype')}")
                if band in S.SR_BANDS:
                    if b0.get("nodata") is None or float(b0["nodata"]) != SR_NODATA:
                        issues.append(f"nodata_contract_mismatch:{band}:{b0.get('nodata')}")
                    sc, of = a.get("scale"), a.get("add_offset")
                    if sc is None or of is None or abs(float(sc) - S.SR_SCALE) > 1e-15 or abs(float(of) - S.SR_OFFSET) > 1e-12:
                        issues.append(f"data_asset_scale_mismatch:{band}")
                if ref_geo is None:
                    ref_geo = geo
                elif geo != ref_geo:
                    issues.append(f"paired_band_support_mismatch:{band}")
        rec["members"][band] = mem
    if ref_geo:
        rec["raster"] = ref_geo
        if ref_geo["epsg"] != cfg["native_crs_epsg"]:
            issues.append(f"crs_epsg_mismatch:{ref_geo['epsg']}")
        win = C1.grid_window(ref_geo["geotransform"], ref_geo["width"], ref_geo["height"], grid)
        rec["grid_window"] = win
        if not win["aligned"]:
            issues.append(f"grid_misaligned:{win['reason']}")
        elif win["intersection_source"] is None:
            issues.append("grid_window_outside_source")
    wkts = item.get("crs_wkt") or {}
    wkt = wkts.get((ref_geo or {}).get("wkt_sha256")) if isinstance(wkts, dict) else wkts
    if wkt:
        s = hcrs.parse(wkt)
        rec["crs"] = {"crs_ref": hcrs.crs_id(s), "equivalent_to_grid_crs": hcrs.equivalent(s, grid_crs)}
        if not rec["crs"]["equivalent_to_grid_crs"]:
            issues.append("crs_not_equivalent_to_grid_crs")
    else:
        issues.append("crs_wkt_missing")
    rec["eligible"] = not issues
    rec["exclusion_reasons"] = list(issues)
    return rec


# ======================================================================================================================
# Sahne analizi (şerit tabanlı; saf hesap — G/Ç çağıranda)

def describe(v: np.ndarray) -> dict[str, Any]:
    return C1.describe(v[np.isfinite(v)] if v.size else v)


def _q(v: np.ndarray, qs: Iterable[float]) -> list[float] | None:
    v = v[np.isfinite(v)]
    return [float(x) for x in np.percentile(v.astype(np.float64), list(qs))] if v.size else None


def analyse_scene(bands: Mapping[str, np.ndarray], footprint: np.ndarray, domain: np.ndarray, *,
                  radiometry: Mapping[str, Mapping[str, float]], params: Mapping[str, Any], strip_rows: int = STRIP_ROWS,
                  sample_index: np.ndarray | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Tek sahne: neden bit maskesi, kanonik indeks rasterleri (float32, NaN), politika maskeleri, metrikler ve frozen
    örneklem değerleri. Satır şeritleriyle işlenir (float64 ara dizileri şerit boyutundadır)."""
    H, W = footprint.shape
    reasons = np.empty((H, W), dtype=S.QA_DTYPE)
    canon = {idx: np.full((H, W), np.nan, dtype=np.float32) for idx in S.INDEX_IDS}
    pmask = {p: np.zeros((H, W), dtype=bool) for p in POLICY_IDS}
    dom_idx_vals: dict[str, list[np.ndarray]] = {idx: [] for idx in S.INDEX_IDS}
    bound_vals: dict[str, list[np.ndarray]] = {idx: [] for idx in S.INDEX_IDS}
    samp = np.asarray(sample_index, dtype=np.int64) if sample_index is not None else None
    p0_samp: dict[str, np.ndarray] = {idx: np.full(samp.size, np.nan, dtype=np.float32) for idx in S.INDEX_IDS} \
        if samp is not None else {}
    restricted = set(params.get("domain_restricted_indices") or [])
    lo, hi = params["interval"]
    dn_lo, dn_hi = {}, {}
    for b in S.SR_BANDS:
        dn_lo[b], dn_hi[b] = S.physical_dn_bounds(radiometry[b]["mult"], radiometry[b]["add"], (lo, hi))
    dn_class = {b: {"physical": 0, "below_physical": 0, "above_physical": 0, "min_dn": None, "max_dn": None} for b in S.SR_BANDS}
    for r0 in range(0, H, strip_rows):
        r1 = min(H, r0 + strip_rows)
        sl = slice(r0, r1)
        rs, vals, bnds = S.spectral_reasons(sr={b: bands[b][sl] for b in S.SR_BANDS}, qa_pixel=bands["QA_PIXEL"][sl],
                                            qa_radsat=bands["QA_RADSAT"][sl], aerosol=bands["SR_QA_AEROSOL"][sl],
                                            footprint=footprint[sl], domain=domain[sl], radiometry=radiometry,
                                            interval=(lo, hi))
        reasons[sl] = rs
        for p in POLICY_IDS:
            pmask[p][sl] = S.policy_valid(rs, params["policies"][p])
        p0d = pmask["P0"][sl] & domain[sl]
        for idx in S.INDEX_IDS:
            ok = pmask[params["canonical_policy"]][sl] & S.index_valid(rs, idx)
            if idx in restricted:
                ok &= domain[sl]
            canon[idx][sl] = np.where(ok, vals[idx], np.nan).astype(np.float32)
            dom_idx_vals[idx].append(canon[idx][sl][domain[sl] & ok])
            bound_vals[idx].append(bnds[idx][p0d].astype(np.float32))
            if samp is not None:      # dondurulmuş örneklem: P0 ∩ indeks geçerli değerler (yalnız şeritteki örnekler)
                sel = (samp >= r0 * W) & (samp < r1 * W)
                if sel.any():
                    okp0 = pmask["P0"][sl] & S.index_valid(rs, idx) & (domain[sl] if idx in restricted else True)
                    loc = samp[sel] - r0 * W
                    p0_samp[idx][sel] = np.where(okp0.ravel()[loc], vals[idx].ravel()[loc], np.nan).astype(np.float32)
        for b in S.SR_BANDS:
            dn = bands[b][sl][p0d]
            dc = dn_class[b]
            dc["below_physical"] += int(np.count_nonzero(dn < dn_lo[b]))
            dc["above_physical"] += int(np.count_nonzero(dn > dn_hi[b]))
            dc["physical"] += int(np.count_nonzero((dn >= dn_lo[b]) & (dn <= dn_hi[b])))
            if dn.size:
                dc["min_dn"] = int(dn.min()) if dc["min_dn"] is None else min(dc["min_dn"], int(dn.min()))
                dc["max_dn"] = int(dn.max()) if dc["max_dn"] is None else max(dc["max_dn"], int(dn.max()))
        del rs, vals, bnds
    opp = footprint & ~L2.bit(bands["QA_PIXEL"], L2.QA_PIXEL_BITS["fill"])   # gözlem fırsatı: iz içi, QA dolgu değil
    dfoot = domain & footprint
    nd = int(dfoot.sum())
    pol = {}
    for p in POLICY_IDS:
        n = int(np.count_nonzero(pmask[p] & domain))
        pol[p] = {"valid_cells_domain": n, "valid_cells_grid": int(np.count_nonzero(pmask[p])),
                  "valid_fraction_of_domain_footprint": (n / nd) if nd else None}
    n0 = pol["P0"]["valid_cells_domain"]
    for p in ("P1", "P3"):
        n = pol[p]["valid_cells_domain"]
        pol[p]["relative_loss_of_P0"] = (1 - n / n0) if n0 else None
        pol[p]["percentage_point_loss_of_domain"] = (100.0 * (n0 - n) / nd) if nd else None
    p0d = pmask["P0"] & domain
    rcd = S.reason_counts(reasons, dfoot)
    attr = {k: int(np.count_nonzero(p0d & ((reasons & S.BIT[k]) != 0)))
            for k in ("AEROSOL_LEVEL_HIGH", "AEROSOL_RETRIEVAL_NOT_VALID", "AEROSOL_INTERPOLATED", "AEROSOL_THIRD_STATE",
                      "WATER_FLAG")}
    high_valid = p0d & ((reasons & S.BIT["AEROSOL_LEVEL_HIGH"]) != 0) & ((reasons & S.BIT["AEROSOL_RETRIEVAL_NOT_VALID"]) == 0)
    attr["high_aerosol_with_valid_retrieval_retained_under_canonical"] = int(np.count_nonzero(high_valid & pmask[params["canonical_policy"]]))
    idxm = {}
    canon_p = pmask[params["canonical_policy"]]
    for idx in S.INDEX_IDS:
        v = np.concatenate(dom_idx_vals[idx]) if dom_idx_vals[idx] else np.zeros(0, np.float32)
        bv = np.concatenate(bound_vals[idx]) if bound_vals[idx] else np.zeros(0, np.float32)
        inv = {code: int(np.count_nonzero(canon_p & domain & ((reasons & S.BIT[f"{idx}_{code}"]) != 0)))
               for code in ("INPUT_OUTSIDE_PHYSICAL", "DENOMINATOR_NONPOSITIVE", "DENOMINATOR_QUANTIZATION_SPAN")}
        idxm[idx] = {"valid_cells_domain": int(v.size), "invalid_on_canonical_support_domain": inv,
                     "values_domain": describe(v), "abs_gt_1_cells": int(np.count_nonzero(np.abs(v) > 1)),
                     "quantization_bound_p0_domain": {"quantiles_50_95_99": _q(bv, (50, 95, 99)),
                                                      "max": float(np.nanmax(bv)) if np.isfinite(bv).any() else None,
                                                      "note": "first-order encoding bound; NOT a physical uncertainty"},
                     "domain_restricted": idx in restricted,
                     "cells_outside_domain_written": int(np.count_nonzero(np.isfinite(canon[idx]) & ~domain))}
    nest = {"P1_not_in_P0": int(np.count_nonzero(pmask["P1"] & ~pmask["P0"])),
            "P3_not_in_P1": int(np.count_nonzero(pmask["P3"] & ~pmask["P1"])),
            "index_written_outside_canonical": {idx: int(np.count_nonzero(np.isfinite(canon[idx]) & ~canon_p)) for idx in S.INDEX_IDS}}
    metrics = {"schema": SCENE_METRICS_SCHEMA, "grid_cells": int(H * W), "footprint_cells": int(footprint.sum()),
               "observation_opportunity_cells": int(opp.sum()), "domain_footprint_cells": nd,
               "policies": pol, "reason_counts_domain_footprint": rcd, "aerosol_attributes_p0_domain": attr,
               "dn_classes_p0_domain": dn_class, "dn_physical_bounds": {b: [dn_lo[b], dn_hi[b]] for b in S.SR_BANDS},
               "indices": idxm, "nesting": nest}
    derived: dict[str, Any] = {"reasons": reasons, "canonical": canon, "opportunity": opp,
                               **{f"valid_{p}": pmask[p] for p in POLICY_IDS}}
    if samp is not None:
        derived["sample"] = {"reasons": reasons.ravel()[samp].copy(), **p0_samp}
    return metrics, derived


# ======================================================================================================================
# Şerit yazıcı (bileşkeler için; tam ızgara dizisi bellekte tutulmaz)

class StripWriter:
    def __init__(self, path: Path, grid: Any, *, dtype: np.dtype, bands: int, nodata: float | int,
                 tags: Mapping[str, str], predictor: int, descriptions: Iterable[str], with_mask: bool):
        gdal = C1._gdal()
        types = {np.dtype(np.float32): gdal.GDT_Float32, np.dtype(np.uint16): gdal.GDT_UInt16,
                 np.dtype(np.uint32): gdal.GDT_UInt32}
        self.path, self.tmp = path, path.with_name(path.name + ".tmp.tif")
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.tmp.exists():
            self.tmp.unlink()
        self.with_mask = with_mask
        with gdal.config_options({"GDAL_TIFF_INTERNAL_MASK": "YES"}):
            ds = gdal.GetDriverByName("GTiff").Create(str(self.tmp), grid.width, grid.height, bands, types[np.dtype(dtype)],
                                                      options=C1.GTIFF_COMMON + [f"PREDICTOR={predictor}", "INTERLEAVE=BAND"])
            ds.SetGeoTransform(list(grid.geotransform)); ds.SetProjection(grid.crs_wkt2)
            ds.SetMetadata({k: str(v) for k, v in sorted(tags.items())})
            for i, d in enumerate(descriptions, start=1):
                b = ds.GetRasterBand(i)
                b.SetNoDataValue(float(nodata) if isinstance(nodata, float) else int(nodata))
                b.SetDescription(d)
            if with_mask:
                ds.CreateMaskBand(gdal.GMF_PER_DATASET)
        self.ds = ds

    def write(self, row0: int, arrays: list[np.ndarray], mask: np.ndarray | None = None) -> None:
        gdal = C1._gdal()
        with gdal.config_options({"GDAL_TIFF_INTERNAL_MASK": "YES"}):
            for i, a in enumerate(arrays, start=1):
                self.ds.GetRasterBand(i).WriteArray(a, 0, row0)
            if self.with_mask and mask is not None:
                self.ds.GetRasterBand(1).GetMaskBand().WriteArray(np.where(mask, 255, 0).astype(np.uint8), 0, row0)

    def close(self) -> None:
        gdal = C1._gdal()
        with gdal.config_options({"GDAL_TIFF_INTERNAL_MASK": "YES"}):
            self.ds.FlushCache()
            self.ds = None
        os.replace(self.tmp, self.path)


def read_window(path: str, win: Mapping[str, Any], shape: tuple[int, int], dtype: Any, fill: int,
                expect: Mapping[str, Any]) -> np.ndarray:
    gdal = C1._gdal()
    H, W = shape
    c0, r0, cw, ch = win["intersection_source"]
    dc, dr = c0 - win["col_off"], r0 - win["row_off"]
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    gt = [float(v) for v in ds.GetGeoTransform()]
    if gt != expect["geotransform"] or ds.RasterXSize != expect["width"] or ds.RasterYSize != expect["height"]:
        raise CP02Error("member_geometry_differs_from_record", Path(path).name)
    a = ds.GetRasterBand(1).ReadAsArray(c0, r0, cw, ch)
    ds = None
    if a.dtype != dtype:
        raise CP02Error("member_dtype_differs", f"{Path(path).name}:{a.dtype}")
    out = np.full((H, W), fill, dtype=dtype)
    out[dr:dr + ch, dc:dc + cw] = a
    return out


# ======================================================================================================================
# Yürütme

def default_analysis_root() -> Path:
    return C1.default_analysis_root()


def default_out_root(city_id: str) -> Path:
    return default_analysis_root() / ANALYSIS_ID / city_id / CHECKPOINT / "runs"


class CP02Run:
    """CP02 Landsat dalı aday üretimi + önceden kayıtlı tutarlılık tanıları. Yayın yok; sahip kabulü yok."""

    def __init__(self, *, city_id: str, source: DataSource, out_root: Path, analysis_root: Path,
                 log: Callable[[str], None] = print, resume_run_id: str | None = None, scene_limit: int | None = None,
                 min_free_gib: float = DEFAULT_MIN_FREE_GIB, verify_local_sha: bool = True,
                 config: Path | None = None, city_config: Path | None = None, owner_decisions: Path | None = None,
                 domain_provider: Callable[[Any], np.ndarray] | None = None, cancel: Any = None,
                 bootstrap_replicates: int | None = None, strip_rows: int = STRIP_ROWS, tile_rows: int = TILE_ROWS):
        if resume_run_id is not None and not RUN_ID_RE.fullmatch(resume_run_id):
            raise CP02Error("invalid_run_id", resume_run_id)
        self.mode = "smoke" if scene_limit else "production"
        self.city_id = city_id
        self.cfg = load_config(city_id, config)
        self.city = load_city(city_id, city_config)
        self.src = source
        self.out_root, self.analysis_root = Path(out_root), Path(analysis_root)
        self.log = log
        self.scene_limit = scene_limit
        self.min_free = min_free_gib * 2 ** 30
        self.verify_local_sha = verify_local_sha
        self.decisions = load_owner_decisions(city_id, owner_decisions)
        self.domain_provider = domain_provider
        self.cancel = cancel
        self.strip_rows, self.tile_rows = int(strip_rows), int(tile_rows)
        self.bootstrap_override = bootstrap_replicates
        self.run_id = resume_run_id or f"cp02-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        self.resume = resume_run_id is not None
        self.work = self.out_root / f".partial-{self.run_id}"
        self.final = self.out_root / self.run_id
        self.code = code_fingerprint()
        self.env = environment_fingerprint()
        self.timings: dict[str, float] = {}
        self.resource: dict[str, Any] = {"disk_free_bytes_samples": []}
        self.bytes_materialized = 0

    # ---------------------------------------------------------------------------------------------------------------
    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise CP02Error("cancelled", "partial state preserved (resumable)")

    def _disk(self, stage: str) -> None:
        free = shutil.disk_usage(self.out_root).free
        self.resource["disk_free_bytes_samples"].append({"stage": stage, "free": free, "at": _now()})
        if free < self.min_free:
            raise CP02Error("insufficient_disk_reserve", {"free": free, "reserve": self.min_free})

    def _index(self, state: str, info: dict[str, Any]) -> None:
        p = self.out_root / "runs_index.json"
        idx = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"schema": C1.RUN_INDEX_SCHEMA, "runs": []}
        idx["runs"].append({"run_id": self.run_id, "state": state, "at": _now(), "mode": self.mode,
                            "computation_fingerprints": info.get("computation_fingerprints"),
                            "error": info.get("error"), "detail": info.get("detail"), "resumable": info.get("resumable"),
                            "resumed": self.resume})
        write_json(p, idx)

    def execute(self) -> dict[str, Any]:
        self.out_root.mkdir(parents=True, exist_ok=True)
        if self.final.exists():
            raise CP02Error("run_already_completed", self.run_id)
        if self.resume and not self.work.is_dir():
            raise CP02Error("resume_partial_missing", self.run_id)
        if not self.resume and self.work.exists():
            raise CP02Error("run_dir_exists", self.run_id)
        self.work.mkdir(exist_ok=True)
        started = _now()
        try:
            self._disk("start")
            for name, fn in (("S0_setup", self.stage_setup), ("S1_inventory", self.stage_inventory),
                             ("S2_stream", self.stage_stream), ("S3_composites", self.stage_composites),
                             ("S4_validation", self.stage_validation), ("S5_records", self.stage_records)):
                t0 = time.perf_counter()
                self.log(f"[CP02] {name} …")
                fn()
                self.timings[name] = round(time.perf_counter() - t0, 3)
            summary = self.stage_finalize(started)
            if (self.work / "state").exists():
                shutil.rmtree(self.work / "state")
            os.replace(self.work, self.final)
            self._index("completed", summary)
            return summary
        except BaseException as exc:
            code = getattr(exc, "code", type(exc).__name__)
            try:
                write_json(self.work / "state" / "failure.json", {"error": code, "detail": str(getattr(exc, "detail", "")),
                                                                  "at": _now(), "timings": self.timings})
            except OSError:
                pass
            self._index("failed", {"error": code, "detail": getattr(exc, "detail", None), "resumable": self.work.is_dir()})
            raise

    # ---------------------------------------------------------------------------------------------------------------
    def stage_setup(self) -> None:
        self.record, self.record_sha = load_bound_record(self.analysis_root, self.cfg["method_record"],
                                                         schema=RECORD_SCHEMA, city_id=self.city_id)
        self.design, self.design_sha = load_bound_record(self.analysis_root, self.cfg["validation_design"],
                                                         schema=DESIGN_SCHEMA, city_id=self.city_id)
        if self.design.get("status") != "FROZEN" or self.design.get("method_record") != self.record.get("record_id"):
            raise CP02Error("validation_design_not_frozen_or_unbound")
        self.params = method_parameters(self.record)
        cp00_run = (self.record.get("upstream") or {}).get("cp00_run_id")
        if not cp00_run:
            raise CP02Error("cp00_run_not_recorded")
        g = C1.load_cp00_grid(self.analysis_root, self.city_id, self.cfg["grid_alias"], run_id=cp00_run)
        self.g, self.grid = g, g["grid"]
        self.grid_crs = hcrs.parse(self.grid.crs_wkt2)
        self.cell_area = abs(self.grid.cell_width * self.grid.cell_height)
        gates = acceptance_gates(Graph(load_methodology()), self.decisions, cross_crs_unresolved=True)
        if NODE not in gates:
            raise CP02Error("gate_missing", NODE)
        self.gate = gates[NODE]
        self.domain, self.domain_ev = self._domain()
        sample = self._sample()
        self.sample_index, self.sample_ev = sample
        self.method = {
            "method_id": METHOD_ID,
            "product_contract": {"id": S.PRODUCT_CONTRACT_ID, "sr_scale": S.SR_SCALE, "sr_offset": S.SR_OFFSET,
                                 "quantize": list(S.SR_QUANTIZE), "bands": list(S.SR_BANDS), "indices": {k: list(v) for k, v in S.INDICES.items()},
                                 "radiometry_source": f"MTL {S.MTL_SR_SECTION} (section-qualified), reconciled with DATA asset scale/offset"},
            "qa_schema": S.qa_schema(), "parameters": self.params,
            "method_record": {"record_id": self.record.get("record_id"), "sha256": self.record_sha},
            "validation_design": {"design_id": self.design.get("design_id"), "sha256": self.design_sha},
            "spatial": {"grid": self.grid.grid_id, "extraction": "exact integer-offset window", "resampling": "none",
                        "domain": self.domain_ev},
            "aggregation": "index per scene -> monthly median -> complete-season median of month medians -> equal-year period median",
            "ndbi": "not stored; NDBI = -NDMI derived on demand",
            "sentinel2": "BLOCKED (not produced)"}
        self.method_sha = fingerprint(self.method)
        write_json(self.work / "method_config.json", self.method)

    def _domain(self) -> tuple[np.ndarray, dict[str, Any]]:
        if self.domain_provider is not None:
            m = np.asarray(self.domain_provider(self.grid), dtype=bool)
            return m, {"source": "injected (tests)", "cells": int(m.sum())}
        from . import domain as D
        od2 = (load_owner_decisions(self.city_id).get("decisions") or {}).get("OD-2") or {}
        run = self.analysis_root / ANALYSIS_ID / self.city_id / "CP00" / "runs" / self.g["cp00_run_id"]
        man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        want = next((f["sha256"] for f in man["files"] if f["path"] == "spatial_reference.gpkg"), None)
        sref = run / "spatial_reference.gpkg"
        if want is None or not sref.is_file() or sha256_file(sref) != want:
            raise CP02Error("cp00_artifact_integrity_failure", "spatial_reference.gpkg")
        m = D.domain_mask(sref, self.grid, pipeline=D.authorized_pipeline(od2), target_epsg=int(self.cfg["native_crs_epsg"]))
        return m, {"layer": "admin_union_domain", "rule": "cell centre", "cells": int(m.sum()),
                   "operation": "OD-2 authorized_operation.proj_pipeline", "od2_sha256": fingerprint(od2),
                   "cp00_spatial_reference_sha256": want, "domain_result_id": self.g["cp00_results"].get("CP00.domain")}

    def _sample(self) -> tuple[np.ndarray, dict[str, Any]]:
        ref = (self.record.get("basis") or {}).get("frozen_pixel_sample") or {}
        p = _private_path(self.analysis_root, str(ref["file"])) if ref.get("file") else None
        if p is None or not p.is_file():
            if self.mode == "smoke" or self.domain_provider is not None:
                flat = np.flatnonzero(self.domain.ravel())[:: max(1, int(self.domain.sum()) // 1000)].astype(np.int64)
                return flat, {"source": "smoke/test deterministic sub-sample", "n": int(flat.size)}
            raise CP02Error("frozen_sample_missing", ref.get("file"))
        if sha256_file(p) != ref.get("sha256"):
            raise CP02Error("frozen_sample_sha256_mismatch")
        with np.load(p, allow_pickle=False) as z:
            flat = z["flat_index"].astype(np.int64)
        if flat.size != int(ref.get("n", -1)) or not self.domain.ravel()[flat].all():
            raise CP02Error("frozen_sample_not_in_domain")
        return flat, {"source": "frozen preflight sample", "n": int(flat.size), "sha256": ref.get("sha256")}

    def stage_inventory(self) -> None:
        dsl = self.city["sources"][self.cfg["source_role"]]["datasets"]
        if len(dsl) != 1:
            raise CP02Error("source_role_not_single_dataset", dsl)
        ds_id = dsl[0]
        self.desc, self.pin = resolve_pinned(self.src, ds_id, self.cfg["dataset_version"])
        items = self.src.collection(ds_id, self.pin.dataset_version).get("items", [])
        records, classes = [], set()
        for it in items:
            item = self.src.collection_item(ds_id, it["item_id"], self.pin.dataset_version)
            classes.add((item.get("access") or {}).get("classification"))
            mtl = None
            a = C1._asset(item, "MTL.json")
            if a:
                try:
                    mtl = json.loads(Path(self._member_path(ds_id, it["item_id"], "MTL.json", a)).read_text(encoding="utf-8"))
                except (DataAccessError, ValueError) as exc:
                    if isinstance(exc, DataAccessError) and exc.status != 404:
                        raise
            records.append(scene_record(item, mtl, self.pin, self.grid, self.grid_crs, self.cfg, self.params["regimes"]))
        self.access_class = max(({c or "UNKNOWN" for c in classes} or {"UNKNOWN"}), key=lambda c: ACCESS_RANK.get(c, 1))
        dedup = C1.deduplicate(records)
        self.exclusions = C1.apply_owner_exclusions(records, exclusion_decisions(self.params), strict=True)
        recon = C1.reconcile(records, self.cfg["expected_inventory"])
        self.dataset_id = ds_id
        self.records = sorted(records, key=lambda r: (r["acquisition_date"], r["product_id"]))
        if self.scene_limit:
            keep = [r["product_id"] for r in self.records if r["eligible"]][: self.scene_limit]
            for r in self.records:
                if r["eligible"] and r["product_id"] not in keep:
                    r["eligible"] = False
                    r["exclusion_reasons"] = r["exclusion_reasons"] + ["smoke_scene_limit"]
        self.inventory_ev = {"dataset": self.pin.as_dict(), "access_class": self.access_class, "dedup": dedup,
                             "reconciliation": recon, "owner_exclusions": self.exclusions, "mode": self.mode,
                             "regimes": {k: sum(1 for r in self.records if r["eligible"] and r["regime"] == k)
                                         for k in sorted({r["regime"] for r in self.records})}}
        write_json(self.work / "evidence" / "source_inventory.json", {"scenes": self.records, **self.inventory_ev})
        self.log(f"[CP02] inventory: {recon['eligible']}/{recon['listed_items']} eligible; regimes {self.inventory_ev['regimes']}")
        if self.mode == "production" and not recon["matches_expected"]:
            raise CP02Error("inventory_does_not_match_expected", recon)

    def _member_path(self, ds_id: str, item_id: str, band: str, asset: Mapping[str, Any]) -> str:
        r = self.src.materialize_member(ds_id, self.pin.dataset_version, item_id, band)  # type: ignore[attr-defined]
        path = r.get("path")
        if not path or not Path(path).is_file():
            raise CP02Error("member_materialization_failed", f"{item_id}/{band}")
        if r.get("verification") not in (None, "member_sha256_against_collection_record"):
            raise CP02Error("unexpected_member_verification", r.get("verification"))
        if self.verify_local_sha and sha256_file(Path(path)) != asset.get("sha256"):
            raise CP02Error("member_sha256_mismatch", f"{item_id}/{band}")
        self.bytes_materialized += int(asset.get("bytes") or 0)
        return path

    # ---------------------------------------------------------------------------------------------------------------
    def scene_spec(self, rec: Mapping[str, Any]) -> ResultSpec:
        pins = tuple(InputPin(dataset_id=self.pin.dataset_id, package_version=self.pin.package_version,
                              dataset_version=self.pin.dataset_version, content_id=self.pin.content_id,
                              package_id=self.pin.package_id, package_fingerprint_sha256=self.pin.package_fingerprint_sha256,
                              item_id=rec["item_id"], member=m["member"], member_sha256=m["sha256"])
                     for b, m in sorted(rec["members"].items()) if m and m.get("used"))
        ups = (self.g["grid_result_id"],) + ((self.domain_ev["domain_result_id"],) if self.domain_ev.get("domain_result_id") else ())
        return ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=CHECKPOINT, subtask_id="spectral_scene",
                          metric_id="spectral_indices_scene", city_id=self.city_id, quantity="spectral_index",
                          unit="1", spatial_support="landsat_oli_30m_grid_cell", evidence_kind="observation", inputs=pins,
                          upstream_result_ids=ups, method={"method_sha256": self.method_sha},
                          parameters={"indices": list(S.INDEX_IDS), "canonical_policy": self.params["canonical_policy"]},
                          grid_ref=self.grid.grid_id, crs_ref=self.grid.crs_ref,
                          temporal={"acquisition_datetime_utc": rec["acquisition_datetime_utc"],
                                    "observation_id": rec["observation_id"]},
                          code=self.code, environment=self.env)

    def read_scene(self, rec: Mapping[str, Any]) -> tuple[dict[str, np.ndarray], np.ndarray]:
        win = rec["grid_window"]
        H, W = self.grid.height, self.grid.width
        c0, r0, cw, ch = win["intersection_source"]
        foot = np.zeros((H, W), dtype=bool)
        foot[r0 - win["row_off"]:r0 - win["row_off"] + ch, c0 - win["col_off"]:c0 - win["col_off"] + cw] = True
        out = {}
        for band in S.RASTER_BANDS:
            m = rec["members"][band]
            path = self._member_path(self.dataset_id, rec["item_id"], band, m)
            dt = S.NP_DTYPES[S.EXPECTED_DTYPES[band]]
            fill = {"QA_PIXEL": 1, "SR_QA_AEROSOL": 1}.get(band, 0)
            out[band] = read_window(path, win, (H, W), dt, fill, m)
        return out, foot

    def _radiometry(self, rec: Mapping[str, Any]) -> dict[str, dict[str, float]]:
        return {b: {"mult": float(rec["radiometry"][b]["mult"]), "add": float(rec["radiometry"][b]["add"])} for b in S.SR_BANDS}

    def _scene_outputs(self, rec: Mapping[str, Any], d: Mapping[str, Any]) -> list[dict[str, Any]]:
        pid = rec["product_id"]
        rid = self.scene_spec(rec).result_id()
        tags = {"THERMALIS_RESULT_ID": rid, "THERMALIS_GRID_ID": self.grid.grid_id, "PRODUCT_ID": pid,
                "OBSERVATION_ID": rec["observation_id"], "ACQUISITION_DATETIME_UTC": rec["acquisition_datetime_utc"],
                "SPACECRAFT": rec["spacecraft"], "PROCESSING_REGIME": rec["regime"], "METHOD_SHA256": self.method_sha}
        outs = []
        for idx in S.INDEX_IDS:
            rel = f"spectral_scene/{pid}_{idx}.tif"
            arr = d["canonical"][idx]
            C1.write_geotiff(self.work / rel, arr, self.grid, nodata=float("nan"), valid_mask=np.isfinite(arr),
                             tags={**tags, "QUANTITY": idx, "UNITS": "1", "POLICY": self.params["canonical_policy"],
                                   "VALUES": "canonical support with index-specific validity; no clipping"},
                             predictor=3, band_description=f"{idx} (canonical support)")
            outs.append({"item": "spectral_scene", "index": idx, "path": rel, "kind": "raster", "band": 1,
                         "quantity": idx, "unit": "1", "nodata": "NaN + internal mask", "product_id": pid})
        qrel = f"qa_scene/{pid}_spectral_qa.tif"
        C1.write_geotiff(self.work / qrel, d["reasons"], self.grid, nodata=int(S.QA_NODATA), valid_mask=None,
                         tags={**tags, "QA_SCHEMA": S.QA_SCHEMA_ID}, predictor=2,
                         band_description=f"{S.QA_SCHEMA_ID} UInt32 reason bitmask")
        outs.append({"item": "qa_scene", "path": qrel, "kind": "raster", "band": 1, "quantity": "quality_reason_bitmask",
                     "unit": "1", "schema": S.QA_SCHEMA_ID, "nodata": int(S.QA_NODATA), "product_id": pid})
        for o in outs:
            o["sha256"] = sha256_file(self.work / o["path"])
            o["bytes"] = (self.work / o["path"]).stat().st_size
        return outs

    def _check_scene_outputs(self, pids: Iterable[str], *, allow_temporaries: bool = False) -> None:
        """Kısmi çalışmada güncel uygun sahne kümesine ait olmayan sahne çıktısı varsa durur (silme yok).

        ``allow_temporaries``: kesintiye uğramış atomik yazımın bıraktığı ``<çıktı>.tmp.tif`` dosyası, yalnız
        güncel kümedeki bir sahneye aitse kabul edilir (o sahne yeniden üretilir; yazıcı geçici dosyayı değiştirir).
        Dışlanmış sahnelere ait geçiciler ve sonlandırmada kalan geçiciler yine reddedilir.
        """
        pids = list(pids)
        want = {f"spectral_scene/{pid}_{idx}.tif" for pid in pids for idx in S.INDEX_IDS}
        want |= {f"qa_scene/{pid}_spectral_qa.tif" for pid in pids}
        if allow_temporaries:
            want |= {p + ".tmp.tif" for p in want}
        stale = sorted(p.relative_to(self.work).as_posix() for sub in ("spectral_scene", "qa_scene")
                       if (self.work / sub).is_dir() for p in (self.work / sub).rglob("*") if p.is_file()
                       and p.relative_to(self.work).as_posix() not in want)
        if stale:
            raise CP02Error("resume_scene_selection_changed", stale)

    def stage_stream(self) -> None:
        sdir = self.work / "state" / "scenes"
        sdir.mkdir(parents=True, exist_ok=True)
        elig = [r for r in self.records if r["eligible"]]
        self._check_scene_outputs((r["product_id"] for r in elig), allow_temporaries=True)
        keys = {r["product_id"]: self.scene_spec(r).computation_fingerprint() for r in elig}
        H, W = self.grid.height, self.grid.width
        acc = {k: np.zeros((H, W), dtype=np.uint16) for k in ACCUM_KEYS}
        self.scene_metrics: dict[str, dict[str, Any]] = {}
        for i, rec in enumerate(elig):
            pid = rec["product_id"]
            self._check_cancel()
            self._disk(f"scene:{pid}")
            mp, sp, ap = sdir / f"{pid}.json", sdir / f"{pid}_sample.npz", sdir / f"{pid}_acc.npz"
            if self.resume and mp.is_file() and sp.is_file() and ap.is_file():
                m = json.loads(mp.read_text(encoding="utf-8"))
                if m.get("scene_key") == keys[pid] and all((self.work / o["path"]).is_file()
                                                           and not (self.work / (o["path"] + ".tmp.tif")).exists()
                                                           and sha256_file(self.work / o["path"]) == o["sha256"]
                                                           for o in m.get("outputs") or []):
                    cached = _load_scene_caches(ap, sp)
                    if cached is not None:
                        for k in ACCUM_KEYS:
                            acc[k] += cached[k].astype(np.uint16)
                        self.scene_metrics[pid] = m
                        self.log(f"[CP02] {i + 1}/{len(elig)} {pid} reused (verified)")
                        continue
                    self.log(f"[CP02] {i + 1}/{len(elig)} {pid} cache unreadable; regenerating")
            t0 = time.perf_counter()
            bands, foot = self.read_scene(rec)
            metrics, d = analyse_scene(bands, foot, self.domain, radiometry=self._radiometry(rec), params=self.params,
                                       strip_rows=self.strip_rows, sample_index=self.sample_index)
            del bands
            metrics["outputs"] = self._scene_outputs(rec, d)
            for k in ACCUM_KEYS:
                acc[k] += d[k].astype(np.uint16)
            _savez_atomic(ap, {k: d[k].astype(bool) for k in ACCUM_KEYS})
            _savez_atomic(sp, d["sample"])
            metrics.update({"product_id": pid, "observation_id": rec["observation_id"], "scene_key": keys[pid],
                            "regime": rec["regime"], "year": rec["year"], "month": rec["month"],
                            "elapsed_s": round(time.perf_counter() - t0, 3)})
            write_json(mp, metrics)
            self.scene_metrics[pid] = metrics
            del d
            p = metrics["policies"]
            self.log(f"[CP02] {i + 1}/{len(elig)} {pid} P0={p['P0']['valid_cells_domain']} "
                     f"P1={p['P1']['valid_cells_domain']} ({metrics['elapsed_s']} s)")
        self.acc = acc
        self.scene_keys = keys
        self.resource["peak_memory_bytes_after_stream"] = C1.peak_memory_bytes()
        self._write_coverage()

    def _write_coverage(self) -> None:
        tags = {"THERMALIS_GRID_ID": self.grid.grid_id, "METHOD_SHA256": self.method_sha}
        self.coverage_outputs = []
        for k in ACCUM_KEYS:
            rel = f"coverage/{k}_count.tif"
            C1.write_geotiff(self.work / rel, self.acc[k], self.grid, nodata=65535, valid_mask=None,
                             tags={**tags, "QUANTITY": f"{k}_count", "UNITS": "scenes"}, predictor=2,
                             band_description=f"{k} count over eligible scenes")
            self.coverage_outputs.append({"item": "coverage", "path": rel, "kind": "raster", "quantity": f"{k}_count",
                                          "unit": "scenes", "sha256": sha256_file(self.work / rel),
                                          "bytes": (self.work / rel).stat().st_size})

    # ---------------------------------------------------------------------------------------------------------------
    def _obs(self) -> list[dict[str, Any]]:
        return [{"product_id": r["product_id"], "year": r["year"], "month": r["month"], "regime": r["regime"]}
                for r in self.records if r["eligible"]]

    def stage_composites(self) -> None:
        gdal = C1._gdal()
        obs = self._obs()
        periods = self.params["periods"]
        H, W = self.grid.height, self.grid.width
        dom = self.domain
        self.period_products: list[dict[str, Any]] = []
        for idx in S.INDEX_IDS:
            self._check_cancel()
            paths = [str(self.work / next(o["path"] for o in self.scene_metrics[o_["product_id"]]["outputs"]
                                          if o.get("index") == idx)) for o_ in obs]
            dss = [gdal.Open(p, gdal.GA_ReadOnly) for p in paths]
            writers, stats = {}, {}
            for pid_, p in periods.items():
                base = {"THERMALIS_GRID_ID": self.grid.grid_id, "METHOD_SHA256": self.method_sha, "PERIOD": pid_,
                        "YEARS": f"{p['years'][0]}-{p['years'][1]}", "MIN_COMPLETE_SEASONS": str(p["min_complete_seasons"]),
                        "QUANTITY": idx}
                writers[pid_] = (
                    StripWriter(self.work / f"spectral_period/{pid_}_{idx}.tif", self.grid, dtype=np.float32, bands=1,
                                nodata=float("nan"), tags={**base, "UNITS": "1",
                                                           "VALUES": "complete-season equal-year median; NoData where support is below the criterion"},
                                predictor=3, descriptions=[f"{idx} {pid_} complete-season composite"], with_mask=True),
                    StripWriter(self.work / f"spectral_period/support/{pid_}_{idx}_support.tif", self.grid, dtype=np.uint16,
                                bands=len(SC.SUPPORT_LAYERS), nodata=65535, tags={**base, "LAYERS": ",".join(SC.SUPPORT_LAYERS)},
                                predictor=2, descriptions=list(SC.SUPPORT_LAYERS), with_mask=False))
                stats[pid_] = {"published_domain": 0, "complete_ge_sensitivity_domain": 0,
                               "support_sum_domain": {k: 0 for k in SC.SUPPORT_LAYERS}, "values": [],
                               "n_complete_hist_domain": {}}
            for r0 in range(0, H, self.tile_rows):
                self._check_cancel()
                r1 = min(H, r0 + self.tile_rows)
                h = r1 - r0
                stack = np.stack([ds.GetRasterBand(1).ReadAsArray(0, r0, W, h).reshape(-1) for ds in dss]) if dss \
                    else np.zeros((0, h * W), np.float32)
                res = SC.composites(stack, obs, periods)
                dm = dom[r0:r1].reshape(-1)
                for pid_, rr in res.items():
                    v = rr["value"]
                    writers[pid_][0].write(r0, [v.reshape(h, W)], mask=np.isfinite(v).reshape(h, W))
                    writers[pid_][1].write(r0, [rr["support"][k].reshape(h, W) for k in SC.SUPPORT_LAYERS])
                    st = stats[pid_]
                    st["published_domain"] += int(np.count_nonzero(rr["published"] & dm))
                    sens = periods[pid_].get("sensitivity_min_complete_seasons")
                    if sens:
                        st["complete_ge_sensitivity_domain"] += int(np.count_nonzero((rr["support"]["n_complete_seasons"] >= int(sens)) & dm))
                    for k in SC.SUPPORT_LAYERS:
                        st["support_sum_domain"][k] += int(rr["support"][k][dm].sum(dtype=np.int64))
                    nc = np.bincount(rr["support"]["n_complete_seasons"][dm].astype(np.int64))
                    for j, c in enumerate(nc):
                        if c:
                            st["n_complete_hist_domain"][str(j)] = st["n_complete_hist_domain"].get(str(j), 0) + int(c)
                    st["values"].append(v[dm & np.isfinite(v)])
                del stack, res
            dss.clear()
            for pid_, (wv, ws) in writers.items():
                wv.close(); ws.close()
                st = stats[pid_]
                vals = np.concatenate(st.pop("values")) if st.get("values") is not None else np.zeros(0)
                ndom = int(dom.sum())
                share = st["published_domain"] / ndom if ndom else None
                regs = {k: st["support_sum_domain"][k] for k in ("n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C", "n_obs_regime_unknown")}
                cross = sum(1 for v in regs.values() if v > 0) > 1
                p = periods[pid_]
                status = "FULL" if share is not None and share >= self.params["coverage_candidate"] else "PARTIAL_CONDITIONAL"
                vrel, srel = f"spectral_period/{pid_}_{idx}.tif", f"spectral_period/support/{pid_}_{idx}_support.tif"
                self.period_products.append({
                    "period": pid_, "index": idx, "years": p["years"], "min_complete_seasons": p["min_complete_seasons"],
                    "domain_cells": ndom, "published_domain_cells": st["published_domain"], "published_share_of_domain": share,
                    "coverage_candidate": self.params["coverage_candidate"], "product_status": status,
                    "sensitivity_min_complete_seasons": p.get("sensitivity_min_complete_seasons"),
                    "sensitivity_share_of_domain": (st["complete_ge_sensitivity_domain"] / ndom) if (ndom and p.get("sensitivity_min_complete_seasons")) else None,
                    "n_complete_seasons_histogram_domain": st["n_complete_hist_domain"],
                    "support_sum_domain": st["support_sum_domain"], "regime_observations_domain": regs, "cross_regime": cross,
                    "restriction": ("spans more than one processing regime: no period contrast or trend across regimes unless the "
                                    "regime-consistency diagnostic passes; never causal" if cross else None),
                    "values_published_domain": describe(vals),
                    "outputs": [{"item": "spectral_period", "path": vrel, "kind": "raster", "quantity": idx, "unit": "1",
                                 "nodata": "NaN + internal mask", "period": pid_,
                                 "sha256": sha256_file(self.work / vrel), "bytes": (self.work / vrel).stat().st_size},
                                {"item": "period_support", "path": srel, "kind": "raster", "layers": list(SC.SUPPORT_LAYERS),
                                 "unit": "count", "period": pid_, "nodata": 65535,
                                 "sha256": sha256_file(self.work / srel), "bytes": (self.work / srel).stat().st_size}]})
                self.log(f"[CP02] {idx} {pid_}: published {share:.3f} of domain ({status})" if share is not None else f"[CP02] {idx} {pid_}")
        self.resource["peak_memory_bytes_after_composites"] = C1.peak_memory_bytes()
        self.sensitivity = self._policy_sensitivity(obs)
        write_json(self.work / "validation" / "V6_policy_sensitivity.json", self.sensitivity)

    def _policy_sensitivity(self, obs: list[dict[str, Any]]) -> dict[str, Any]:
        sdir = self.work / "state" / "scenes"
        reasons, vals = [], {idx: [] for idx in S.INDEX_IDS}
        for o in obs:
            with np.load(sdir / f"{o['product_id']}_sample.npz", allow_pickle=False) as z:
                reasons.append(z["reasons"])
                for idx in S.INDEX_IDS:
                    vals[idx].append(z[idx])
        out: dict[str, Any] = {"design": "V6_policy_sensitivity", "sample": self.sample_ev, "comparators": {}, "support": {}}
        if not obs:
            return out
        R = np.stack(reasons)
        for idx in S.INDEX_IDS:
            V = np.stack(vals[idx]).astype(np.float32)
            comp = {}
            for p in POLICY_IDS:
                keep = S.policy_valid(R.reshape(-1), self.params["policies"][p]).reshape(R.shape)
                comp[p] = SC.composites(np.where(keep, V, np.nan), obs, self.params["periods"])
            for per in self.params["periods"]:
                c = self.params["canonical_policy"]
                out["support"].setdefault(idx, {})[per] = {p: int(comp[p][per]["published"].sum()) for p in POLICY_IDS}
                for p in POLICY_IDS:
                    if p == c:
                        continue
                    a, b = comp[p][per]["value"], comp[c][per]["value"]
                    both = np.isfinite(a) & np.isfinite(b)
                    out["comparators"].setdefault(idx, {}).setdefault(per, {})[f"{p}_minus_{c}"] = \
                        {"common_support_pixels": int(both.sum()), **SV.sensitivity_stats(np.where(both, a - b, np.nan))}
        out["interpretation"] = "sensitivity only; no accuracy ranking"
        return out

    # ---------------------------------------------------------------------------------------------------------------
    def _bootstrap_reps(self) -> int:
        if self.bootstrap_override is not None:      # yalnız testler; üretimde tasarım değeri
            if self.mode == "production" and self.domain_provider is None:
                raise CP02Error("bootstrap_override_not_allowed_in_production")
            return int(self.bootstrap_override)
        return int(self._design_numbers()["replicates"])

    def _design_numbers(self) -> dict[str, Any]:
        mp = self.design.get("machine_parameters") or {}
        try:
            return {"baseline_regime": str(mp["baseline_regime"]), "min_valid_share": float(mp["min_valid_share"]),
                    "decile": float(mp["variability_decile"]), "water_buffer_cells": int(mp["water_buffer_cells"]),
                    "min_years": int(mp["min_years"]), "block": int(mp["block_cells"]),
                    "replicates": int(mp["bootstrap_replicates"]), "seed": int(mp["bootstrap_seed"]),
                    "pair_days": int(mp["near_date_max_days"]),
                    "tolerance": {"reflectance": float(mp["tolerance_reflectance"]), "index": float(mp["tolerance_index"])},
                    "v3_tolerance": {"reflectance": float(mp["tolerance_reflectance"]), "index": float(mp["tolerance_index"])},
                    "adequacy": {"min_targets_per_contrast_quantity": int(mp["min_targets"]),
                                 "min_blocks_per_contrast_quantity": int(mp["min_blocks"])}}
        except (KeyError, TypeError, ValueError) as exc:
            raise CP02Error("validation_design_incomplete", str(exc)) from None

    def _analyse_for_validation(self, rec: Mapping[str, Any], phys_excluded: dict[str, int] | None = None
                                ) -> tuple[dict[str, Any], dict[str, np.ndarray], np.ndarray]:
        """Tanılama nicelikleri. Yansıtım, ortak QA (kanonik destek) VE yöntem kaydının fiziksel yorumlanabilirlik
        aralığı (D3) ile maskelenir: aralık dışı değer kırpılmaz, tanılamadan dışlanır (NaN) ve alan içi sayısı
        ``phys_excluded`` içinde bant başına raporlanır."""
        bands, foot = self.read_scene(rec)
        rad = self._radiometry(rec)
        _, d = analyse_scene(bands, foot, self.domain, radiometry=rad, params=self.params, strip_rows=self.strip_rows)
        canon = d["valid_" + self.params["canonical_policy"]]
        lo, hi = self.params["interval"]
        refl = {}
        for b in S.SR_BANDS:
            r = np.full(foot.shape, np.nan, dtype=np.float32)
            r[canon] = S.reflectance(bands[b][canon], rad[b]["mult"], rad[b]["add"]).astype(np.float32)
            outside = canon & ~((r >= lo) & (r <= hi))
            r[outside] = np.nan
            if phys_excluded is not None:
                phys_excluded[b] = phys_excluded.get(b, 0) + int(np.count_nonzero(outside & self.domain))
            refl[b] = r
        water = (d["reasons"] & S.BIT["WATER_FLAG"]) != 0
        return d, {**refl, **d["canonical"]}, water

    def stage_validation(self) -> None:
        dn = self._design_numbers()
        reps = self._bootstrap_reps()
        vdir = self.work / "validation"
        vdir.mkdir(parents=True, exist_ok=True)
        elig = [r for r in self.records if r["eligible"]]
        base = [r for r in elig if r["regime"] == dn["baseline_regime"]]
        H, W = self.grid.height, self.grid.width
        dom = self.domain
        out: dict[str, Any] = {"design_id": self.design.get("design_id"), "design_sha256": self.design_sha,
                               "parameters_from_design": dn}
        # ---- adım 1: taban rejimden hedef seçimi (yalnız A) ----
        nd = int(dom.sum())
        opp = np.zeros(nd, np.int64); val = np.zeros(nd, np.int64); wat = np.zeros(nd, np.int64)
        years = sorted({r["year"] for r in base})
        yearly = {"NDVI": np.full((len(years), nd), np.nan, np.float32), "SR_B6": np.full((len(years), nd), np.nan, np.float32)}
        phys_sel: dict[str, int] = {b: 0 for b in S.SR_BANDS}
        for yi, y in enumerate(years):
            buf: dict[str, list[np.ndarray]] = {"NDVI": [], "SR_B6": []}
            for rec in [r for r in base if r["year"] == y]:
                self._check_cancel()
                d, q, water = self._analyse_for_validation(rec, phys_sel)
                canon = d["valid_" + self.params["canonical_policy"]][dom]
                opp += d["opportunity"][dom]; val += canon; wat += canon & water[dom]
                buf["NDVI"].append(q["NDVI"][dom]); buf["SR_B6"].append(q["SR_B6"][dom])
                del d, q, water
            for k in buf:
                if buf[k]:
                    yearly[k][yi] = SV._nanmedian(np.stack(buf[k]), 0).astype(np.float32)
            del buf
        if years:
            sel = SV.select_targets(domain=dom, opportunity=opp, valid=val, water_flag=wat, yearly=yearly,
                                    min_valid_share=dn["min_valid_share"], decile=dn["decile"],
                                    water_buffer_cells=dn["water_buffer_cells"], min_years=dn["min_years"])
            del yearly
        else:
            sel = {"flat_index": np.zeros(0, np.int64), "count": 0, "sha256": hashlib.sha256(b"").hexdigest()}
        targets = sel["flat_index"]
        np.save(vdir / "V4_targets_flat_index.npy", targets)
        freeze = {"frozen_before_contrast": True, "baseline_regime": dn["baseline_regime"], "baseline_scenes": len(base),
                  "baseline_years": years, **{k: v for k, v in sel.items() if k != "flat_index"},
                  "physical_reflectance_interval": list(self.params["interval"]),
                  "reflectance_outside_physical_interval_excluded_domain": phys_sel,
                  "file_sha256": sha256_file(vdir / "V4_targets_flat_index.npy")}
        write_json(vdir / "V4_target_freeze.json", freeze)
        self.log(f"[CP02] V4 targets frozen: {freeze['count']} (sha {freeze['sha256'][:12]})")
        # ---- adım 2: tüm sahnelerden hedef değerleri ----
        n_t = int(targets.size)
        Q = {q: np.full((len(elig), n_t), np.nan, np.float32) for q in QUANTITIES}
        obs = []
        phys_all: dict[str, int] = {b: 0 for b in S.SR_BANDS}
        for i, rec in enumerate(elig):
            self._check_cancel()
            if n_t:
                _, q, _ = self._analyse_for_validation(rec, phys_all)
                for k in QUANTITIES:
                    Q[k][i] = q[k].ravel()[targets]
                del q
            obs.append({"product_id": rec["product_id"], "spacecraft": rec["spacecraft"], "month": rec["month"],
                        "regime": rec["regime"], "acquisition_date": rec["acquisition_date"]})
        blocks = SV.block_ids(targets, W, dn["block"])
        v4: dict[str, Any] = {"contrasts": {}}
        for later, earlier in (("B", "A"), ("C", "B"), ("C", "A")):
            res = {}
            for k in QUANTITIES:
                tol = dn["tolerance"]["reflectance"] if k in S.SR_BANDS else dn["tolerance"]["index"]
                pt = SV.regime_contrast(Q[k], obs, later=later, earlier=earlier) if n_t else np.zeros(0)
                res[k] = SV.evaluate(pt, blocks, tolerance=tol, min_targets=dn["adequacy"]["min_targets_per_contrast_quantity"],
                                     min_blocks=dn["adequacy"]["min_blocks_per_contrast_quantity"], replicates=reps,
                                     seed=dn["seed"])
            v4["contrasts"][f"{later}-{earlier}"] = {"quantities": res, "status": SV.combine(r["status"] for r in res.values())}
        v4["interpretation"] = self.design["levels"]["V4_regime_consistency"]["interpretation_limits"]
        v4["cross_regime_contrasts_permitted"] = {k: v["status"] == SV.PASS for k, v in v4["contrasts"].items()}
        v4["reflectance_support"] = {"physical_reflectance_interval": list(self.params["interval"]),
                                     "rule": "reflectance outside the method-record interval is excluded (never clipped) "
                                             "from target selection and contrasts",
                                     "outside_interval_excluded_domain_all_scenes": phys_all}
        self.v4_status = {k: v["status"] for k, v in v4["contrasts"].items()}
        write_json(vdir / "V4_regime_consistency.json", v4)
        # ---- V3: yakın tarihli L8/L9 ----
        pairs = SV.near_date_pairs(elig, dn["pair_days"])
        pos = {o["product_id"]: i for i, o in enumerate(obs)}
        v3 = {"pairs": [], "summary": {}}
        for pr in pairs:
            row = dict(pr)
            for k in QUANTITIES:
                row[k] = SV.pair_consistency(Q[k][pos[pr["l8"]]], Q[k][pos[pr["l9"]]]) if n_t else {"common_targets": 0, "median_l9_minus_l8": None}
            v3["pairs"].append(row)
        for k in QUANTITIES:
            meds = [p[k]["median_l9_minus_l8"] for p in v3["pairs"] if p[k]["median_l9_minus_l8"] is not None]
            tol = dn["v3_tolerance"]["reflectance"] if k in S.SR_BANDS else dn["v3_tolerance"]["index"]
            s = float(np.median(meds)) if meds else None
            v3["summary"][k] = {"pairs_with_data": len(meds), "median_of_pair_medians": s, "tolerance": tol,
                                "status": (SV.WITHIN if abs(s) <= tol else SV.OUTSIDE) if s is not None else SV.INSUFFICIENT}
        v3["interpretation"] = self.design["levels"]["V3_intersensor_near_date"]["interpretation"]
        write_json(vdir / "V3_intersensor_near_date.json", v3)
        self.validation = {"V3": v3["summary"], "V4": {k: v["status"] for k, v in v4["contrasts"].items()},
                           "V4_targets": freeze["count"], "V5": "OPEN_SLOT (no independent reference)",
                           "V6": "see validation/V6_policy_sensitivity.json"}
        write_json(vdir / "validation_summary.json", self.validation)
        del Q

    # ---------------------------------------------------------------------------------------------------------------
    def _limitations(self) -> list[str]:
        return list(self.record.get("limitations") or []) + [
            "candidate production result: scientific status EXPERIMENTAL until the owner records acceptance",
            "Sentinel-2 branch (CP02.s2_spectral) BLOCKED and not produced"]

    def _apply_downstream_restrictions(self) -> None:
        """Ön kayıtlı, sonuca bağlı kullanım kısıtlarını makinece okunur olarak ürün kaydına yazar (kapalı başarısızlık).

        - destek sınırlı (FULL olmayan) ürün alan geneli kestirim olarak temsil edilemez;
        - birden çok işleme rejimini içeren ya da farklı rejim geçmişli ürünlerle karşılaştırma, ilgili TÜM rejim
          çiftlerinin V4 durumu PASS değilse yasaktır; bilinmeyen rejim ya da eksik durum = yasak;
        - fiziksel değişim / eğilim / nedensellik çıkarımı hiçbir durumda izinli değildir (PASS yalnız tutarlılıktır);
        - dönem içi betimleyici kullanım fiziksel doğrulama değildir (bağımsız referans yok)."""
        v4 = getattr(self, "v4_status", None) or {}
        for pp in self.period_products:
            regs = sorted(k[len("n_obs_regime_"):] for k, v in pp["regime_observations_domain"].items() if v > 0)
            pairs = [f"{b}-{a}" for i, a in enumerate(regs) for b in regs[i + 1:]]
            pair_status = {p: v4.get(p, "NOT_EVALUATED") for p in pairs}
            within_ok = "unknown" not in regs and all(s == SV.PASS for s in pair_status.values())
            pp["downstream_restrictions"] = {
                "support_limited": pp["product_status"] != "FULL",
                "domain_wide_estimate_permitted": pp["product_status"] == "FULL",
                "regimes_present": regs,
                "regime_pair_v4_status": pair_status,
                "cross_regime_comparison_permitted": bool(within_ok) if len(regs) > 1 else None,
                "comparison_rule": "a comparison with another product is permitted only if every regime pair across "
                                   "both products has V4 PASS; otherwise FORBIDDEN (fail closed)",
                "physical_change_inference_permitted": False,
                "trend_permitted": False,
                "within_period_descriptive_use": "PERMITTED_ON_PUBLISHED_SUPPORT_ONLY",
                "physical_validation": "NOT_ESTABLISHED (no independent reference)"}

    def temporal_output_contract(self) -> dict[str, Any]:
        d79 = (self.record.get("decisions") or {}).get("D7_D9") or {}
        return {"basis": f"method record {self.record.get('record_id')} D7_D9",
                "produced": ["per-scene index rasters on canonical support",
                             "complete-season equal-year period median per period and index",
                             "per-period support layers"],
                "intermediate_not_persisted": ["monthly median per pixel", "single-year complete-season value"],
                "intermediate_basis": "the approved order defines monthly and seasonal medians as aggregation steps; "
                                      "the approved product list is the period products only",
                "partial_season_products": "NOT_PRODUCED",
                "partial_season_basis": d79.get("partial_season") or "not authorized by the method record",
                "partial_season_support": "counted only (n_partial_seasons support layer); never relabelled complete"}

    def delivery_status(self) -> dict[str, Any]:
        return {"final_delivery": False,
                "sce_maps": "NOT_PRODUCED (spectral-index presentation parameters need an owner decision)",
                "checkpoint_acceptance": "PENDING_OWNER_REVIEW",
                "derived_integration": "NOT_INTEGRATED", "publication": None}

    def stage_records(self) -> None:
        self._apply_downstream_restrictions()
        da = derived_access({self.pin.dataset_id: self.access_class,
                             f"upstream:{self.g['grid_result_id']}": self.g["grid_result_access"]})
        self.derived = da
        lic = "USGS Landsat Collection 2 (public domain; retain USGS attribution); derived access per CP00 policy"
        lims = self._limitations()
        recs = []
        scene_ids = []
        for r in self.records:
            if not r["eligible"]:
                continue
            m = self.scene_metrics[r["product_id"]]
            spec = self.scene_spec(r)
            rr = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL", outputs=m["outputs"],
                               coverage={"domain_footprint_cells": m["domain_footprint_cells"],
                                         **{f"{p}_valid_cells_domain": m["policies"][p]["valid_cells_domain"] for p in POLICY_IDS}},
                               limitations=lims + [f"processing regime {r['regime']}"], license_note=lic, gate=self.gate)
            rr["derived_access"] = da
            recs.append(rr)
            scene_ids.append(rr["result_id"])
        for pp in self.period_products:
            spec = ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=CHECKPOINT, subtask_id="spectral_period",
                              metric_id=f"{pp['index'].lower()}_complete_season_period_median", city_id=self.city_id,
                              quantity=pp["index"], unit="1", spatial_support="landsat_oli_30m_grid_cell",
                              evidence_kind="derived", upstream_result_ids=tuple(sorted(scene_ids)),
                              method={"method_sha256": self.method_sha}, parameters={"period": pp["period"]},
                              grid_ref=self.grid.grid_id, crs_ref=self.grid.crs_ref,
                              temporal={"years": pp["years"], "season_months": list(SC.SEASON_MONTHS)},
                              code=self.code, environment=self.env)
            extra = [f"product status {pp['product_status']} (published share of domain vs coverage candidate)"]
            if pp["restriction"]:
                extra.append(pp["restriction"])
            if pp["downstream_restrictions"]["support_limited"]:
                extra.append("support-limited: not a domain-wide estimate")
            rr = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL", outputs=pp["outputs"],
                               coverage={k: pp[k] for k in ("domain_cells", "published_domain_cells", "published_share_of_domain",
                                                            "product_status")},
                               limitations=lims + extra, license_note=lic, gate=self.gate)
            rr["derived_access"] = da
            rr["downstream_restrictions"] = pp["downstream_restrictions"]
            recs.append(rr)
        self.result_records = recs
        write_json(self.work / "evidence" / "results.json", {"schema": "thermalis.analysis.heat.results/1", "records": recs})
        write_json(self.work / "evidence" / "scene_metrics.json",
                   {"schema": SCENE_METRICS_SCHEMA, "scenes": [self.scene_metrics[k] for k in sorted(self.scene_metrics)]})
        write_json(self.work / "evidence" / "period_products.json", {"products": self.period_products})
        self._write_tables()

    def _write_tables(self) -> None:
        rows = []
        for r in self.records:
            if not r["eligible"]:
                continue
            m = self.scene_metrics[r["product_id"]]
            for idx in S.INDEX_IDS:
                im = m["indices"][idx]
                rows.append({"product_id": r["product_id"], "index": idx, "acquisition_date": r["acquisition_date"],
                             "spacecraft": r["spacecraft"], "regime": r["regime"],
                             "domain_footprint_cells": m["domain_footprint_cells"],
                             "p0_valid_domain": m["policies"]["P0"]["valid_cells_domain"],
                             "p1_valid_domain": m["policies"]["P1"]["valid_cells_domain"],
                             "p3_valid_domain": m["policies"]["P3"]["valid_cells_domain"],
                             "p1_relative_loss_of_p0": m["policies"]["P1"]["relative_loss_of_P0"],
                             "high_aerosol_valid_retained": m["aerosol_attributes_p0_domain"]["high_aerosol_with_valid_retrieval_retained_under_canonical"],
                             "aerosol_third_state_p0": m["aerosol_attributes_p0_domain"]["AEROSOL_THIRD_STATE"],
                             "index_valid_domain": im["valid_cells_domain"],
                             "input_outside_physical": im["invalid_on_canonical_support_domain"]["INPUT_OUTSIDE_PHYSICAL"],
                             "denominator_nonpositive": im["invalid_on_canonical_support_domain"]["DENOMINATOR_NONPOSITIVE"],
                             "denominator_quantization_span": im["invalid_on_canonical_support_domain"]["DENOMINATOR_QUANTIZATION_SPAN"],
                             "index_median_domain": im["values_domain"]["median"],
                             "index_p05_domain": im["values_domain"]["p05"], "index_p95_domain": im["values_domain"]["p95"]})
        schema = [("product_id", "string", False, ""), ("index", "string", False, ""), ("acquisition_date", "string", False, ""),
                  ("spacecraft", "string", False, ""), ("regime", "string", False, "A/B/C/unknown"),
                  ("domain_footprint_cells", "int64", False, "cells"), ("p0_valid_domain", "int64", False, "cells"),
                  ("p1_valid_domain", "int64", False, "cells"), ("p3_valid_domain", "int64", False, "cells"),
                  ("p1_relative_loss_of_p0", "float64", True, "1"), ("high_aerosol_valid_retained", "int64", False, "cells"),
                  ("aerosol_third_state_p0", "int64", False, "cells"), ("index_valid_domain", "int64", False, "cells"),
                  ("input_outside_physical", "int64", False, "cells on canonical support"),
                  ("denominator_nonpositive", "int64", False, "cells on canonical support"),
                  ("denominator_quantization_span", "int64", False, "cells on canonical support"),
                  ("index_median_domain", "float64", True, "1"), ("index_p05_domain", "float64", True, "1"),
                  ("index_p95_domain", "float64", True, "1")]
        w = C1.write_table(self.work / "tables" / "spectral_quality", rows, schema, ("product_id", "index"))
        os.replace(w["csv_tmp"], self.work / "tables" / "spectral_quality.csv")
        inv = [{"product_id": r["product_id"], "observation_id": r["observation_id"], "item_id": r["item_id"],
                "spacecraft": r["spacecraft"], "acquisition_date": r["acquisition_date"], "regime": r["regime"],
                "eligible": bool(r["eligible"]), "exclusion_reasons": ";".join(r["exclusion_reasons"]),
                "scene_key": self.scene_keys.get(r["product_id"])} for r in self.records]
        ischema = [("product_id", "string", False, ""), ("observation_id", "string", False, ""), ("item_id", "string", False, ""),
                   ("spacecraft", "string", True, ""), ("acquisition_date", "string", False, ""), ("regime", "string", False, ""),
                   ("eligible", "bool", False, ""), ("exclusion_reasons", "string", False, "';'-joined"),
                   ("scene_key", "string", True, "computation fingerprint")]
        w = C1.write_table(self.work / "source_inventory", inv, ischema, ("product_id",))
        w["csv_tmp"].unlink()

    def stage_finalize(self, started: str) -> dict[str, Any]:
        checks = acceptance_checks(self)
        write_json(self.work / "evidence" / "checks.json", {"checks": checks})
        tech = "TECHNICAL_PASS" if all(c["result"] in ("PASS", "NOT_APPLICABLE", REVIEW_REQUIRED) for c in checks) else "TECHNICAL_FAIL"
        self._check_scene_outputs(r["product_id"] for r in self.records if r["eligible"])
        files = []
        for p in sorted(self.work.rglob("*")):
            rel = p.relative_to(self.work)
            if p.is_file() and "state" not in rel.parts and rel.as_posix() not in FINALIZATION_FILES:
                files.append({"path": rel.as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)})
        self.resource.update({"peak_memory_bytes": C1.peak_memory_bytes(), "bytes_materialized_verified": self.bytes_materialized,
                              "output_bytes": sum(f["bytes"] for f in files)})
        fps = sorted(r["computation_fingerprint"] for r in self.result_records)
        summary = {"run_id": self.run_id, "city_id": self.city_id, "checkpoint": CHECKPOINT, "node": NODE, "mode": self.mode,
                   "implementation_acceptance": tech,
                   "review_required": [c for c in checks if c["result"] == REVIEW_REQUIRED],
                   "scientific_status": "EXPERIMENTAL", "approval_status": "PENDING_OWNER_REVIEW",
                   "gate": {k: self.gate[k] for k in ("ceiling", "approval_allowed", "constraints")},
                   "derived_access": self.derived, "publication_id": None, "inventory": self.inventory_ev["reconciliation"],
                   "regimes": self.inventory_ev["regimes"], "method_record_sha256": self.record_sha,
                   "validation_design_sha256": self.design_sha, "validation": self.validation,
                   "period_products": [{k: p[k] for k in ("period", "index", "product_status", "published_share_of_domain",
                                                          "cross_regime", "downstream_restrictions")}
                                       for p in self.period_products],
                   "temporal_output_contract": self.temporal_output_contract(),
                   "delivery_status": self.delivery_status(),
                   "computation_fingerprints": fps, "method_sha256": self.method_sha, "code": self.code, "environment": self.env,
                   "git": git_provenance(), "cp00": {k: self.g.get(k) for k in ("cp00_run_id", "grid_result_id", "grid_registry_sha256",
                                                                               "cp00_results", "cp00_manifest_sha256")},
                   "grid_id": self.grid.grid_id, "started_at": started, "finished_at": _now(),
                   "stage_timings_s": self.timings, "resources": self.resource, "platform": platform.system()}
        write_json(self.work / "run_summary.json", summary)
        files.append({"path": "run_summary.json", "bytes": (self.work / "run_summary.json").stat().st_size,
                      "sha256": sha256_file(self.work / "run_summary.json")})
        write_json(self.work / "manifest.json", {"schema": "thermalis.analysis.heat.cp02.manifest/1", "run_id": self.run_id,
                                                 "publication_id": None, "derived_access": self.derived,
                                                 "files": sorted(files, key=lambda f: f["path"])})
        return summary


# ======================================================================================================================
# Kabul denetimleri (uygulama; bilimsel kabul değildir)

def acceptance_checks(run: CP02Run) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(tid: str, desc: str, expected: Any, actual: Any, passed: bool | str) -> None:
        res = passed if isinstance(passed, str) else ("PASS" if passed else "FAIL")
        out.append({"test_id": tid, "description": desc, "expected": expected, "actual": actual, "result": res})

    # T02.1 / T02.2 / T02.3 (yöntem testleri, çalışma zamanında da)
    a = np.array([0.6]); b = np.array([0.2])
    v, _, _ = S.index_values(a, b, q=S.SR_SCALE, interval=(0.0, 1.0))
    add("T02.1", "NDVI(NIR .6, RED .2)", 0.5, float(v[0]), abs(float(v[0]) - 0.5) < 1e-12)
    add("T02.2", "NDMI(NIR .6, SWIR1 .2) and NDBI = -NDMI", [0.5, -0.5], [float(v[0]), float(S.ndbi_from_ndmi(v)[0])],
        abs(float(S.ndbi_from_ndmi(v)[0]) + 0.5) < 1e-12)
    z, why, _ = S.index_values(np.array([0.0]), np.array([0.0]), q=S.SR_SCALE, interval=(0.0, 1.0))
    add("T02.3", "zero denominator -> NoData", "NaN + nonpositive reason",
        ["NaN" if np.isnan(z[0]) else float(z[0]), bool(why["nonpositive"][0])],
        bool(np.isnan(z[0])) and bool(why["nonpositive"][0]))
    add("T02.4", "S2 offset applied once / metadata required", "Sentinel-2 branch blocked", "not produced", "NOT_APPLICABLE")
    add("T02.5", "S2 same-day/tile overlap not independent", "Sentinel-2 branch blocked", "not produced", "NOT_APPLICABLE")
    recon = run.inventory_ev["reconciliation"]
    add("CP02-INV", "inventory matches expected after owner exclusions", True, recon["matches_expected"],
        recon["matches_expected"] or run.mode == "smoke")
    elig = [r for r in run.records if r["eligible"]]
    rad_ok = all(abs(r["radiometry"][b]["mult"] - S.SR_SCALE) < 1e-15 and abs(r["radiometry"][b]["add"] - S.SR_OFFSET) < 1e-12
                 for r in elig for b in S.SR_BANDS)
    add("CP02-RAD", "section-qualified L2 radiometry equals the product contract for every eligible scene", True,
        rad_ok, rad_ok)
    unk = [r["product_id"] for r in elig if r["regime"] == S.UNKNOWN]
    add("CP02-REG", "every eligible scene has a processing regime (unknown is reported, never defaulted)", "no unknown",
        unk, True if not unk else REVIEW_REQUIRED)
    nest = [(pid, m["nesting"]) for pid, m in run.scene_metrics.items()]
    add("CP02-NEST", "P3 ⊆ P1 ⊆ P0 and index values only on canonical support", 0,
        sum(n["P1_not_in_P0"] + n["P3_not_in_P1"] + sum(n["index_written_outside_canonical"].values()) for _, n in nest),
        all(n["P1_not_in_P0"] == 0 and n["P3_not_in_P1"] == 0 and not any(n["index_written_outside_canonical"].values()) for _, n in nest))
    restricted = run.params.get("domain_restricted_indices") or []
    add("CP02-DOM", "domain-restricted indices have no value outside the CP00 domain", 0,
        sum(m["indices"][i]["cells_outside_domain_written"] for m in run.scene_metrics.values() for i in restricted),
        all(m["indices"][i]["cells_outside_domain_written"] == 0 for m in run.scene_metrics.values() for i in restricted))
    add("CP02-NOCLIP", "no index value outside [-1, 1] (inputs in the physical interval, positive denominator)", 0,
        sum(m["indices"][i]["abs_gt_1_cells"] for m in run.scene_metrics.values() for i in S.INDEX_IDS),
        all(m["indices"][i]["abs_gt_1_cells"] == 0 for m in run.scene_metrics.values() for i in S.INDEX_IDS))
    ok_out = all((run.work / o["path"]).is_file() and sha256_file(run.work / o["path"]) == o["sha256"]
                 for m in run.scene_metrics.values() for o in m["outputs"])
    add("CP02-OUT", "every scene output present with recorded SHA-256", True, ok_out, ok_out)
    exp_products = len(run.params["periods"]) * len(S.INDEX_IDS)
    add("CP02-PER", "one complete-season product per period and index", exp_products, len(run.period_products),
        len(run.period_products) == exp_products)
    add("CP02-EXCL", "owner exclusions applied from the private record (never hard-coded)",
        len(run.params["excluded_products"]), len(run.exclusions["excluded"]),
        len(run.exclusions["excluded"]) == len(run.params["excluded_products"]) or run.mode == "smoke")
    add("CP02-V4-FREEZE", "V4 targets frozen and hashed before contrasts", True,
        (run.work / "validation" / "V4_target_freeze.json").is_file(), (run.work / "validation" / "V4_target_freeze.json").is_file())
    bad = []
    for p in run.period_products:
        dr = p.get("downstream_restrictions")
        if (not dr or dr["domain_wide_estimate_permitted"] != (p["product_status"] == "FULL")
                or dr["physical_change_inference_permitted"] or dr["trend_permitted"]
                or (dr["cross_regime_comparison_permitted"]
                    and ("unknown" in dr["regimes_present"]
                         or any(s != SV.PASS for s in dr["regime_pair_v4_status"].values())))):
            bad.append(f"{p['period']}:{p['index']}")
    add("CP02-RESTRICT", "machine-readable downstream restrictions on every period product (fail closed)", [], bad, not bad)
    return out
