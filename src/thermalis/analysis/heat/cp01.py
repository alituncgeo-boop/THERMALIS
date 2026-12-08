"""HEAT CP01 — Landsat Land Surface Temperature: kaynak envanteri, sahne LST, çok-nedenli QA, Q0/Q1/Q2 duyarlılık
deneyi (önceden kayıtlı protokol ``resources/cp01_protocol.json``) ve pilot çıktı paketi.

Kapsam sınırları (yöntem CP01 + sahip yönergesi): CP01 gözlem düzeyinde LST, kalite maskeleri, belirsizlik
referansları ve gözlem desteği kanıtı üretir. Aylık/yıllık bileşke, trend, SUHI, hava sıcaklığı, UTCI, maruziyet,
sıralama, indirgeme veya boşluk doldurma YAPMAZ. Sonraki checkpoint'lere geçmez.

Veri yolu: yalnız DATA ``/api/data/v1`` (doğrulanmış üye malzemeleştirme) — R2'ye doğrudan erişim yok. Kaynak baytları
değiştirilmez; her üye yerelde yeniden SHA-256 ile özetlenir ve koleksiyon kaydıyla karşılaştırılır.

Izgara: CP00 kayıtlı 30 m ızgarası (``grid_alias``); her sahneden tam sayı ofsetli pencere okunur, yeniden örnekleme
YOKTUR. Kaynak kafesi ızgara kafesiyle hizalı değilse sahne ``grid_misaligned`` ile dışlanır (belgelenmemiş
yeniden örnekleme politikası uygulanmaz).

Yürütme: ``<veri kökü>/analysis_lab/HEAT/<şehir>/CP01/runs/<run_id>/``; ``.partial-<run_id>`` içinde çalışır,
sahne düzeyinde doğrulanmış devam (aynı sahne anahtarı → yeniden kullanılır), atomik tamamlanma (``os.replace``).
Başarısız yürütme kısmi klasörünü ve kanıtını KORUR (``runs_index.json``: ``failed`` + ``resumable``).
"""

from __future__ import annotations

import csv
import ctypes
import hashlib
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import numpy as np

from . import crs as hcrs
from . import computation_identity as CI
from . import landsat_l2 as L2
from . import pixel_quality as PQ
from .acceptance import gates as acceptance_gates
from .acceptance import load_owner_decisions
from .contracts import (InputPin, ResultSpec, canonical_json, code_fingerprint, environment_fingerprint, fingerprint,
                        git_provenance, result_record, sha256_file)
from .cp00 import ACCESS_RANK, derived_access, load_city
from .data_client import DataAccessError, DataSource, resolve_pinned
from .dependencies import RESOURCES, Graph, load_methodology

ANALYSIS_ID = "HEAT"
CHECKPOINT = "CP01"
NODE = "CP01.scene_lst"
METHOD_ID = "thermalis.analysis.heat.cp01.lst-method/1"
SCENE_METRICS_SCHEMA = "thermalis.analysis.heat.cp01.scene-metrics/1"
RUN_INDEX_SCHEMA = "thermalis.analysis.heat.runs-index/1"
STAT_KEYS = ("n", "min", "max", "mean", "median", "std", "p05", "p25", "p75", "p95")
PROFILE_IDS = ("Q0", "Q1", "Q2")
CELL_AREA_NOTE = "projected grid area on the registered CRS (cells x cell area); not geodesic area"
DEFAULT_MIN_FREE_GIB = 30.0
PRODUCTION_MODES = ("pilot", "production")
RUN_ID_RE = re.compile(r"cp01-\d{8}T\d{6}Z-[0-9a-f]{6}")
REVIEW_REQUIRED = "REVIEW_REQUIRED"
CP00_GRID_USABLE_STATUSES = ("PASS", "PASS_WITH_LIMITATIONS")
FINALIZATION_FILES = ("manifest.json", "run_summary.json")  # kontrol sonucu: uygulama hatası değil, ilerlemeden önce sahip kararı gerekir
MEMBERS = ("MTL.json",) + L2.CORE_BANDS + L2.DIAGNOSTIC_BANDS
RASTER_BANDS = L2.CORE_BANDS + L2.DIAGNOSTIC_BANDS
EXPECTED_DTYPES = {"ST_B10": "UInt16", "QA_PIXEL": "UInt16", "QA_RADSAT": "UInt16", "ST_QA": "Int16",
                   "ST_CDIST": "Int16", "ST_EMIS": "Int16", "ST_EMSD": "Int16"}
EXPECTED_NODATA = {"ST_B10": 0.0, "ST_QA": -9999.0, "ST_CDIST": -9999.0, "ST_EMIS": -9999.0, "ST_EMSD": -9999.0}
NP_DTYPES = {"UInt16": np.uint16, "Int16": np.int16}
# "Açık" gözlem fırsatı: bulut ailesi / gölge / kar / arazi örtme nedeni taşımayan fırsat (kalıcı boşluk kanıtı için).
OBSCURING = L2._mask("DILATED_CLOUD", "CIRRUS", "CLOUD", "CLOUD_SHADOW", "SNOW_ICE", "TERRAIN_OCCLUSION")


class CP01Error(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
                   newline="\n")
    os.replace(tmp, path)


def load_protocol() -> dict[str, Any]:
    return json.loads((RESOURCES / "cp01_protocol.json").read_text(encoding="utf-8"))


def load_references() -> dict[str, Any]:
    return json.loads((RESOURCES / "cp01_references.json").read_text(encoding="utf-8"))


def resource_sha(name: str) -> str:
    return hashlib.sha256((RESOURCES / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def peak_memory_bytes() -> int | None:
    """İşlemin tepe çalışma kümesi (Windows) / maxrss (POSIX). Bilinmiyorsa None."""
    try:
        if sys.platform == "win32":
            class PMC(ctypes.Structure):
                _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            pmc = PMC(); pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            fn = k32.K32GetProcessMemoryInfo
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), ctypes.c_ulong]
            fn.restype = ctypes.c_int
            if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.PeakWorkingSetSize)
            return None
        import resource
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(r * (1 if sys.platform == "darwin" else 1024))
    except Exception:  # noqa: BLE001 — ölçüm yalnız kayıttır
        return None


# ======================================================================================================================
# Yöntem yapılandırması (bilimsel kimliğe girer)

def method_config() -> dict[str, Any]:
    return {
        "method_id": METHOD_ID,
        "product_contract": {"id": L2.PRODUCT_CONTRACT_ID, "bands": {k: {kk: (list(vv) if isinstance(vv, tuple) else vv)
                                                                          for kk, vv in v.items()}
                                                                      for k, v in L2.BANDS.items()},
                             "st_disputed_dn": list(L2.ST_DISPUTED), "decision": "ST-RANGE-01"},
        "conversion": {"formula": "ST_C = DN * 0.00341802 + 149 - 273.15", "intermediate": "float64",
                       "stored": "float32 degC, unrounded", "applied_once": True},
        "qa_schema": L2.qa_schema(),
        "profiles": {p: {"st_qa_max_dn": v.st_qa_max_dn, "cdist_min_dn": v.cdist_min_dn,
                         "requires_valid_ancillary": v.requires_ancillary, "note": v.note,
                         "invalidating_mask": int(L2.PROFILE_MASKS[p])} for p, v in L2.PROFILES.items()},
        "lst_raster_values": "Q0-valid cells only; Q1/Q2 are masks over the same LST values (computed once)",
        "spatial": {"grid": "CP00 registered 30 m grid (alias from city config)", "extraction": "exact integer-offset window",
                    "resampling": "none", "misaligned_source": "scene excluded (grid_misaligned); no undocumented resampling",
                    "support_note": "30 m delivered spacing; nominal TIRS thermal support ~100 m"},
        "observation_opportunity": "grid cell inside the verified acquisition footprint (QA_PIXEL fill bit clear and inside the source raster)",
        "statistics": load_protocol()["metrics"]["conventions"],
        "protocol": {"id": load_protocol()["protocol_id"], "version": load_protocol()["protocol_version"],
                     "sha256": resource_sha("cp01_protocol.json")},
        "references_sha256": resource_sha("cp01_references.json"),
    }


# ======================================================================================================================
# CP00 ızgara bağlantısı

def load_cp00_grid(analysis_root: Path, city_id: str, alias: str, run_id: str | None = None) -> dict[str, Any]:
    """CP00 ızgara tanımı + ``CP00:grids`` sonuç kaydı (manifest SHA doğrulamalı).

    ``run_id`` verilirse YALNIZ o CP00 yürütmesi kullanılır (üretim kipi: kabul edilmiş CP00 kaydının yürütmesi);
    verilmezse son tamamlanmış yürütme (pilot kipi, Kapı 1 davranışı)."""
    from .grids import GridDef

    root = analysis_root / ANALYSIS_ID / city_id / "CP00" / "runs"
    idx = root / "runs_index.json"
    if not idx.is_file():
        raise CP01Error("cp00_not_found", str(root))
    runs = [r for r in json.loads(idx.read_text(encoding="utf-8"))["runs"] if r.get("state") == "completed"]
    if run_id is not None:
        runs = [r for r in runs if r["run_id"] == run_id]
        if not runs:
            raise CP01Error("cp00_accepted_run_not_found", run_id)
    for r in reversed(runs):
        run = root / r["run_id"]
        man_p = run / "manifest.json"
        if not man_p.is_file():
            continue
        man = json.loads(man_p.read_text(encoding="utf-8"))
        files = {f["path"]: f["sha256"] for f in man["files"]}
        for rel in ("grid_registry.json", "evidence/results.json"):
            if rel not in files or sha256_file(run / rel) != files[rel]:
                raise CP01Error("cp00_artifact_integrity_failure", f"{r['run_id']}/{rel}")
        reg = json.loads((run / "grid_registry.json").read_text(encoding="utf-8"))
        g = next((x for x in reg["grids"] if x["alias"] == alias), None)
        if g is None:
            raise CP01Error("cp00_grid_alias_missing", alias)
        gd = GridDef(alias=g["alias"], city_id=g["city_id"], role=g["role"], crs_ref=g["crs_ref"], crs_wkt2=g["crs_wkt2"],
                     origin_x=g["origin_x"], origin_y=g["origin_y"], cell_width=g["cell_width"],
                     cell_height=g["cell_height"], width=g["width"], height=g["height"],
                     rotation_x=g["rotation_x"], rotation_y=g["rotation_y"],
                     pixel_interpretation=g["pixel_interpretation"])
        if gd.grid_id != g["grid_id"]:
            raise CP01Error("cp00_grid_identity_mismatch", {"recorded": g["grid_id"], "recomputed": gd.grid_id})
        recs = json.loads((run / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]
        grec = next((x for x in recs if x["identity"]["subtask_id"] == "grids"), None)
        if grec is None:
            raise CP01Error("cp00_grid_result_missing")
        # Yürütmenin tamamlanması bilimsel kullanılabilirlik değildir: en son tamamlanan CP00 temeli QA'dan geçmemişse
        # (ör. FAILED_QA) veya sahip reddettiyse CP01 durur; önceki bir çalıştırmaya sessizce geri düşülmez.
        if (grec["scientific_status"] not in CP00_GRID_USABLE_STATUSES
                or grec["approval_status"] == "OWNER_REJECTED"):
            raise CP01Error("cp00_grid_result_not_usable",
                            {"cp00_run_id": r["run_id"], "scientific_status": grec["scientific_status"],
                             "approval_status": grec["approval_status"]})
        return {"grid": gd, "record": g, "cp00_run_id": r["run_id"], "grid_result_id": grec["result_id"],
                "cp00_results": {f"CP00.{x['identity']['subtask_id']}": x["result_id"] for x in recs},
                "cp00_manifest_sha256": sha256_file(man_p),
                "grid_result_status": grec["scientific_status"], "grid_result_approval": grec["approval_status"],
                "grid_result_access": (grec.get("derived_access") or {}).get("classification"),
                "lattice_evidence": reg.get("lattice_evidence"),
                "grid_registry_sha256": files["grid_registry.json"]}
    raise CP01Error("cp00_no_completed_run")


def grid_window(gt: Iterable[float], width: int, height: int, grid: Any) -> dict[str, Any]:
    """Kaynak raster → kayıtlı ızgara penceresi. Tam sayı ofset değilse hizasız (yeniden örnekleme yok)."""
    gx0, gdx, grx, gy0, gry, gdy = (float(v) for v in gt)
    if grx or gry or grid.rotation_x or grid.rotation_y:
        return {"aligned": False, "reason": "rotated"}
    if abs(gdx - grid.cell_width) > 1e-9 or abs(gdy - grid.cell_height) > 1e-9:
        return {"aligned": False, "reason": "cell_size_mismatch", "source_cell": [gdx, gdy]}
    fx = (grid.origin_x - gx0) / gdx
    fy = (grid.origin_y - gy0) / gdy
    if abs(fx - round(fx)) > 1e-6 or abs(fy - round(fy)) > 1e-6:
        return {"aligned": False, "reason": "non_integer_offset", "offset": [fx, fy]}
    col, row = int(round(fx)), int(round(fy))
    # kesişim (kaynak koordinatında)
    c0, r0 = max(col, 0), max(row, 0)
    c1, r1 = min(col + grid.width, width), min(row + grid.height, height)
    inter = (c1 > c0) and (r1 > r0)
    return {"aligned": True, "col_off": col, "row_off": row, "width": grid.width, "height": grid.height,
            "fully_inside": col >= 0 and row >= 0 and col + grid.width <= width and row + grid.height <= height,
            "intersection_source": [c0, r0, c1 - c0, r1 - r0] if inter else None,
            "relationship": "identity lattice; result cell (i, j) = source cell (col_off + i, row_off + j); no resampling"}


# ======================================================================================================================
# Kaynak envanteri

def observation_identity(item: Mapping[str, Any]) -> str:
    """İşleme revizyonundan bağımsız gözlem kimliği: uzay aracı + WRS-2 yol/sıra + edinim tarihi + sahne merkez saati."""
    p = item.get("properties") or {}
    it = item.get("item") or {}
    sc = p.get("platform") or it.get("platform")
    path = int(p.get("wrs_path") or it.get("wrs_path"))
    row = int(p.get("wrs_row") or it.get("wrs_row"))
    return f"{sc}|WRS2:{path:03d}{row:03d}|{p.get('acquisition_date') or it.get('acquisition_date')}T{p.get('scene_center_time')}"


def aux_period(acq_date: str) -> str:
    return "GEOS_IT" if date.fromisoformat(acq_date) >= date(2024, 1, 1) else "GEOS_FP_IT"


def _asset(item: Mapping[str, Any], band: str) -> dict[str, Any] | None:
    return next((a for a in item.get("assets", []) if a.get("band_code") == band), None)


def scene_record(item: Mapping[str, Any], mtl: Mapping[str, Any] | None, pin: InputPin, grid: Any,
                 grid_crs: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Tek sahnenin envanter kaydı + sözleşme denetimi. ``eligible`` yalnız tüm denetimler geçerse True."""
    it, p = item["item"], item.get("properties") or {}
    issues: list[str] = []
    flt = cfg["acquisition_filter"]
    lm = (mtl or {}).get("LANDSAT_METADATA_FILE", {})
    l2rec = lm.get("LEVEL2_PROCESSING_RECORD", {})
    stp = lm.get("LEVEL2_SURFACE_TEMPERATURE_PARAMETERS", {})
    ia = lm.get("IMAGE_ATTRIBUTES", {})
    pc = lm.get("PRODUCT_CONTENTS", {})
    acq = p.get("acquisition_date") or it.get("acquisition_date")
    rec: dict[str, Any] = {
        "item_id": it["item_id"], "product_id": it.get("product_id"), "scene_id": it.get("scene_id"),
        "observation_id": observation_identity(item),
        "spacecraft": p.get("platform"), "sensor": p.get("sensor"), "acquisition_date": acq,
        "acquisition_datetime_utc": p.get("datetime"), "scene_center_time_utc": p.get("scene_center_time"),
        "processing_date_utc": p.get("date_product_generated"), "collection_number": p.get("collection_number"),
        "collection_category": p.get("collection_category"), "processing_level": p.get("processing_level"),
        "wrs_path": p.get("wrs_path"), "wrs_row": p.get("wrs_row"), "year": int(acq[:4]), "month": int(acq[5:7]),
        "cloud_cover": p.get("cloud_cover"), "cloud_cover_land": p.get("cloud_cover_land"),
        "processing_software_version": p.get("processing_software_version") or l2rec.get("PROCESSING_SOFTWARE_VERSION"),
        "algorithm_surface_temperature": p.get("algorithm_surface_temperature") or l2rec.get("ALGORITHM_SOURCE_SURFACE_TEMPERATURE"),
        "geometric_rmse_m": p.get("geometric_rmse"),
        "mtl_data_source_reanalysis": l2rec.get("DATA_SOURCE_REANALYSIS"),
        "aux_period_by_date": aux_period(acq),
        "mtl": {"DATE_ACQUIRED": ia.get("DATE_ACQUIRED"), "SCENE_CENTER_TIME": ia.get("SCENE_CENTER_TIME"),
                "SPACECRAFT_ID": ia.get("SPACECRAFT_ID"), "SENSOR_ID": ia.get("SENSOR_ID"),
                "WRS_PATH": ia.get("WRS_PATH"), "WRS_ROW": ia.get("WRS_ROW"), "CLOUD_COVER": ia.get("CLOUD_COVER"),
                "COLLECTION_NUMBER": pc.get("COLLECTION_NUMBER"), "COLLECTION_CATEGORY": pc.get("COLLECTION_CATEGORY"),
                "PROCESSING_LEVEL": pc.get("PROCESSING_LEVEL"), "LANDSAT_PRODUCT_ID": pc.get("LANDSAT_PRODUCT_ID"),
                "DATE_PRODUCT_GENERATED": l2rec.get("DATE_PRODUCT_GENERATED"),
                "TEMPERATURE_MULT_BAND_ST_B10": stp.get("TEMPERATURE_MULT_BAND_ST_B10"),
                "TEMPERATURE_ADD_BAND_ST_B10": stp.get("TEMPERATURE_ADD_BAND_ST_B10"),
                "QUANTIZE_CAL_MINIMUM_BAND_ST_B10": stp.get("QUANTIZE_CAL_MINIMUM_BAND_ST_B10"),
                "QUANTIZE_CAL_MAXIMUM_BAND_ST_B10": stp.get("QUANTIZE_CAL_MAXIMUM_BAND_ST_B10"),
                "TIRS_SSM_MODEL": ia.get("TIRS_SSM_MODEL"), "TIRS_SSM_POSITION_STATUS": ia.get("TIRS_SSM_POSITION_STATUS")},
        "release": {"dataset_id": pin.dataset_id, "dataset_version": pin.dataset_version, "content_id": pin.content_id,
                    "package_id": pin.package_id},
        "archive": it.get("archive"), "footprint_wgs84": item.get("footprint_wgs84"),
        "footprint_source": item.get("footprint_source"), "members": {}, "issues": issues,
    }
    if mtl is None:
        issues.append("mtl_unavailable")
    # kimlik / filtre denetimleri (MTL ile çapraz)
    checks = {"spacecraft": rec["spacecraft"] in flt["spacecraft"], "collection_number": rec["collection_number"] == flt["collection_number"],
              "processing_level": rec["processing_level"] == flt["processing_level"],
              "collection_category": rec["collection_category"] == flt["collection_category"],
              "wrs_path": str(rec["wrs_path"]) == flt["wrs_path"], "wrs_row": str(rec["wrs_row"]) == flt["wrs_row"],
              "month": rec["month"] in flt["months"], "year": flt["years"][0] <= rec["year"] <= flt["years"][1]}
    for k, ok in checks.items():
        if not ok:
            issues.append(f"filter_mismatch:{k}")
    if mtl is not None:
        m = rec["mtl"]
        cross = {"product_id": m["LANDSAT_PRODUCT_ID"] == rec["product_id"], "date": m["DATE_ACQUIRED"] == acq,
                 "spacecraft": m["SPACECRAFT_ID"] == rec["spacecraft"], "path": str(m["WRS_PATH"]) == str(rec["wrs_path"]),
                 "row": str(m["WRS_ROW"]) == str(rec["wrs_row"]),
                 "scale": m["TEMPERATURE_MULT_BAND_ST_B10"] is not None and abs(float(m["TEMPERATURE_MULT_BAND_ST_B10"]) - L2.BANDS["ST_B10"]["scale"]) < 1e-12,
                 "offset": m["TEMPERATURE_ADD_BAND_ST_B10"] is not None and abs(float(m["TEMPERATURE_ADD_BAND_ST_B10"]) - L2.BANDS["ST_B10"]["offset"]) < 1e-12}
        for k, ok in cross.items():
            if not ok:
                issues.append(f"mtl_contract_mismatch:{k}")
        src = (rec["mtl_data_source_reanalysis"] or "").upper()
        if src:
            says_it = "IT" in src.replace("FP-IT", "")
            if says_it != (rec["aux_period_by_date"] == "GEOS_IT"):
                issues.append("aux_lineage_inconsistent_with_date")
    # üyeler: varlık + sözleşme + eşleşik mekânsal destek
    ref_geo = None
    for band in MEMBERS:
        a = _asset(item, band)
        if a is None:
            if band in L2.DIAGNOSTIC_BANDS:
                rec["members"][band] = None
                issues.append(f"diagnostic_band_missing:{band}")
            else:
                issues.append(f"core_band_missing:{band}")
            continue
        mem = {"member": a.get("member"), "sha256": a.get("sha256"), "bytes": a.get("bytes"),
               "archive_offset": a.get("offset")}
        if not a.get("sha256"):
            issues.append(f"member_sha256_missing:{band}")
        ras = a.get("raster")
        if band != "MTL.json":
            if not ras:
                issues.append(f"raster_metadata_missing:{band}")
            else:
                b0 = ras["bands"][0]
                geo = {"geotransform": [float(v) for v in ras["geotransform"]], "width": ras["width"],
                       "height": ras["height"], "epsg": (ras.get("crs") or {}).get("epsg"),
                       "wkt_sha256": (ras.get("crs") or {}).get("wkt_sha256")}
                mem.update({"dtype": b0.get("dtype"), "nodata": b0.get("nodata"), "layout": ras.get("layout"),
                            "compression": ras.get("compression"), "overviews": b0.get("overviews"), **geo,
                            "scale": a.get("scale"), "add_offset": a.get("add_offset")})
                if b0.get("dtype") != EXPECTED_DTYPES[band]:
                    issues.append(f"dtype_contract_mismatch:{band}:{b0.get('dtype')}")
                if band in EXPECTED_NODATA and (b0.get("nodata") is None or float(b0["nodata"]) != EXPECTED_NODATA[band]):
                    issues.append(f"nodata_contract_mismatch:{band}:{b0.get('nodata')}")
                if band == "ST_B10" and (a.get("scale") != L2.BANDS["ST_B10"]["scale"] or a.get("add_offset") != L2.BANDS["ST_B10"]["offset"]):
                    issues.append("st_b10_scale_metadata_mismatch")
                if ref_geo is None:
                    ref_geo = geo
                elif geo != ref_geo:
                    issues.append(f"paired_band_support_mismatch:{band}")
        rec["members"][band] = mem
    if ref_geo:
        rec["raster"] = ref_geo
        if ref_geo["epsg"] != cfg["native_crs_epsg"]:
            issues.append(f"crs_epsg_mismatch:{ref_geo['epsg']}")
        win = grid_window(ref_geo["geotransform"], ref_geo["width"], ref_geo["height"], grid)
        rec["grid_window"] = win
        if not win["aligned"]:
            issues.append(f"grid_misaligned:{win['reason']}")
        elif win["intersection_source"] is None:
            issues.append("grid_window_outside_source")
    wkts = item.get("crs_wkt") or {}
    wkt = wkts.get((ref_geo or {}).get("wkt_sha256")) if isinstance(wkts, dict) else wkts
    if wkt:
        s = hcrs.parse(wkt)
        rec["crs"] = {"crs_ref": hcrs.crs_id(s), "raw_definition_id": hcrs.raw_definition_id(wkt),
                      "equivalent_to_grid_crs": hcrs.equivalent(s, grid_crs),
                      "identification": hcrs.identify(s)}
        if not rec["crs"]["equivalent_to_grid_crs"]:
            issues.append("crs_not_equivalent_to_grid_crs")
    else:
        issues.append("crs_wkt_missing")
    core_fail = [x for x in issues if not x.startswith(("diagnostic_band_missing", "aux_lineage_inconsistent"))]
    rec["eligible"] = not core_fail
    rec["exclusion_reasons"] = core_fail
    rec["diagnostics_available"] = all(rec["members"].get(b) for b in L2.DIAGNOSTIC_BANDS)
    return rec


def deduplicate(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aynı gözlem kimliğinin birden çok işleme revizyonu: hiçbiri sessizce seçilmez → hepsi dışlanır (karar gerekir).
    Aynı arşiv (SHA) iki kez listelenmişse ikinci kayıt yinelenen olarak dışlanır."""
    by_obs: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        by_obs.setdefault(r["observation_id"], []).append(r)
    seen_arch: dict[str, str] = {}
    conflicts = []
    for obs, rs in sorted(by_obs.items()):
        if len(rs) > 1:
            conflicts.append({"observation_id": obs, "products": sorted(r["product_id"] for r in rs)})
            for r in rs:
                r["eligible"] = False
                r["exclusion_reasons"] = r["exclusion_reasons"] + ["unresolved_processing_revision"]
    for r in sorted(records, key=lambda x: x["item_id"]):
        sha = (r.get("archive") or {}).get("sha256")
        if sha and sha in seen_arch:
            r["eligible"] = False
            r["exclusion_reasons"] = r["exclusion_reasons"] + [f"duplicate_archive_of:{seen_arch[sha]}"]
        elif sha:
            seen_arch[sha] = r["item_id"]
    return {"observations": len(by_obs), "records": len(records), "revision_conflicts": conflicts}


HELD_OUT_PREFIXES = ("owner_excluded:", "pending_owner_evaluation:")


def held_out(r: Mapping[str, Any]) -> bool:
    return any(str(x).startswith(HELD_OUT_PREFIXES) for x in r.get("exclusion_reasons") or [])


def reconcile(records: list[dict[str, Any]], expected: Mapping[str, Any]) -> dict[str, Any]:
    """Beklenen envanter (yöntemden) ile karşılaştırma. Sahip kararıyla dışarıda tutulan sahneler beklenen uygun
    sayıdan TÜRETİLEREK düşülür (sabit sayı yok): beklenen uygun = beklenen sahne − sahip kararıyla dışlanan."""
    elig = [r for r in records if r["eligible"]]
    by_sc: dict[str, int] = {}
    for r in elig:
        by_sc[r["spacecraft"]] = by_sc.get(r["spacecraft"], 0) + 1
    held = [r for r in records if held_out(r)]
    exp_sc = dict(expected["by_spacecraft"])
    for r in held:
        exp_sc[r["spacecraft"]] = exp_sc.get(r["spacecraft"], 0) - 1
    exp_sc = {k: v for k, v in exp_sc.items() if v}
    exp_eligible = expected["scenes"] - len(held)
    obs = {r["observation_id"] for r in records}
    return {"expected": {"scenes": expected["scenes"], "by_spacecraft": expected["by_spacecraft"]},
            "listed_items": len(records), "distinct_observations": len(obs), "eligible": len(elig),
            "eligible_by_spacecraft": dict(sorted(by_sc.items())),
            "owner_held_out": [{"product_id": r["product_id"], "reasons": [x for x in r["exclusion_reasons"]
                                                                          if str(x).startswith(HELD_OUT_PREFIXES)]}
                               for r in held],
            "expected_after_owner_decisions": {"eligible": exp_eligible, "by_spacecraft": dict(sorted(exp_sc.items()))},
            "excluded": [{"product_id": r["product_id"], "reasons": r["exclusion_reasons"]} for r in records if not r["eligible"]],
            "matches_expected": len(elig) == exp_eligible and by_sc == exp_sc}


# ======================================================================================================================
# Sahip kararları (CP01): kanonik profil, tam ürün dışlaması, sınırlılıklar, gösterim normalizasyonu

def load_cp01_decisions(city_id: str, path: Path | None = None) -> dict[str, Any]:
    p = path or RESOURCES / "owner_decisions" / f"{city_id}_cp01.json"
    if not p.is_file():
        return {"schema": "thermalis.analysis.heat.owner-decisions/1", "city_id": city_id, "checkpoint": "CP01",
                "decisions": {}}
    rec = json.loads(p.read_text(encoding="utf-8"))
    if rec.get("city_id") != city_id or rec.get("checkpoint") != CHECKPOINT:
        raise CP01Error("cp01_decision_record_mismatch", {"city_id": rec.get("city_id"), "checkpoint": rec.get("checkpoint")})
    return rec


def apply_owner_exclusions(records: list[dict[str, Any]], decisions: Mapping[str, Any], *,
                           strict: bool = True) -> dict[str, Any]:
    """Sahip kararındaki TAM ürün dışlamalarını uygular (yerinde). Genel tarih/sıcaklık kuralı yoktur.

    - ``product_id`` eşleşir ve kayıtlı üye SHA-256'ları eşleşirse: ``owner_excluded:<karar>``;
    - ``product_id`` eşleşir ama üye içeriği farklıysa: kimlik çatışması → ``strict`` ise hata (sessiz karar yok);
    - aynı ``observation_id`` için FARKLI ``product_id`` (yeniden işleme): ``pending_owner_evaluation:<karar>``."""
    excluded, pending, conflicts = [], [], []
    for did, d in sorted((decisions.get("decisions") or {}).items()):
        if d.get("status") not in ("ACCEPTED", "ACCEPTED_WITH_LIMITATIONS"):
            continue
        for ex in d.get("excluded_products") or []:
            for r in records:
                if r["product_id"] == ex["product_id"]:
                    got = {b: ((r.get("members") or {}).get(b) or {}).get("sha256") for b in ex.get("member_sha256", {})}
                    if got != ex.get("member_sha256", {}):
                        conflicts.append({"product_id": r["product_id"], "decision": did})
                        if strict:
                            raise CP01Error("exclusion_identity_conflict", {"product_id": r["product_id"], "decision": did})
                        r["eligible"] = False
                        r["exclusion_reasons"] = r["exclusion_reasons"] + [f"exclusion_identity_conflict:{did}"]
                        continue
                    r["eligible"] = False
                    r["exclusion_reasons"] = r["exclusion_reasons"] + [f"owner_excluded:{did}"]
                    excluded.append({"product_id": r["product_id"], "decision": did, "reason_code": ex.get("reason_code")})
                elif r.get("observation_id") == ex.get("observation_id"):
                    r["eligible"] = False
                    r["exclusion_reasons"] = r["exclusion_reasons"] + [f"pending_owner_evaluation:{did}"]
                    pending.append({"product_id": r["product_id"], "decision": did,
                                    "excluded_product_id": ex["product_id"]})
    return {"excluded": excluded, "pending_owner_evaluation": pending, "identity_conflicts": conflicts,
            "decision_record_sha256": fingerprint(decisions)}


# ======================================================================================================================
# Sahne analizi (saf; G/Ç yok) — sentetik testler doğrudan bu fonksiyonu kullanır

def describe(v: np.ndarray) -> dict[str, Any]:
    """Protokol: tip 7 quantile, ddof=0 std, float64; boş destek → tüm istatistikler null, n=0."""
    if v.size == 0:
        return {k: (0 if k == "n" else None) for k in STAT_KEYS}
    x = v.astype(np.float64, copy=False)
    q = np.percentile(x, [5, 25, 50, 75, 95], method="linear")
    return {"n": int(x.size), "min": float(x.min()), "max": float(x.max()), "mean": float(x.mean()),
            "median": float(q[2]), "std": float(x.std()), "p05": float(q[0]), "p25": float(q[1]),
            "p75": float(q[3]), "p95": float(q[4])}


def analyse_scene(bands: Mapping[str, np.ndarray | None], footprint: np.ndarray, *, cell_area_m2: float
                  ) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Tek sahne: nedenler, tek LST dizisi, profil maskeleri ve tüm metrikler.

    ``bands``: ızgara penceresine okunmuş diziler (ST_B10, QA_PIXEL, QA_RADSAT, ST_QA, ST_CDIST, ST_EMIS, ST_EMSD;
    eksik tanısal bant None). ``footprint``: kaynak raster kapsamı içinde olan hücreler.
    """
    st = bands["ST_B10"]
    reasons = L2.quality_reasons(st_b10=st, qa_pixel=bands["QA_PIXEL"], qa_radsat=bands["QA_RADSAT"],
                                 st_qa=bands.get("ST_QA"), st_cdist=bands.get("ST_CDIST"),
                                 st_emis=bands.get("ST_EMIS"), st_emsd=bands.get("ST_EMSD"), footprint=footprint)
    opp = (reasons & L2.BIT["OUTSIDE_FOOTPRINT"]) == 0
    valid = {p: L2.profile_valid(reasons, p) for p in PROFILE_IDS}
    lst = L2.lst_celsius_float32(st, valid["Q0"])  # BİR KEZ hesaplanır
    n_grid, n_opp = int(st.size), int(np.count_nonzero(opp))
    water = (reasons & L2.BIT["WATER_FLAG"]) != 0

    prof: dict[str, Any] = {}
    for p in PROFILE_IDS:
        v = valid[p]
        nv = int(np.count_nonzero(v))
        prof[p] = {"valid_cells": nv, "invalid_cells": n_opp - nv,
                   "valid_fraction": (nv / n_opp) if n_opp else None,
                   "valid_area_m2": nv * cell_area_m2,
                   "lst": describe(lst[v]),
                   "lst_water_flag_clear": describe(lst[v & ~water]),
                   "water_flag_cells": int(np.count_nonzero(v & water))}
    # iç içelik + ortak destek değişmezliği (profil rasterleri aynı LST dizisinden)
    lst_p = {p: np.where(valid[p], lst, np.float32(np.nan)) for p in PROFILE_IDS}
    common = valid["Q2"]
    inv = {
        "q1_not_in_q0": int(np.count_nonzero(valid["Q1"] & ~valid["Q0"])),
        "q2_not_in_q1": int(np.count_nonzero(valid["Q2"] & ~valid["Q1"])),
        "max_abs_diff_q0_q1_on_q1": float(np.max(np.abs(lst_p["Q0"][valid["Q1"]] - lst_p["Q1"][valid["Q1"]]))) if valid["Q1"].any() else None,
        "max_abs_diff_q0_q2_on_q2": float(np.max(np.abs(lst_p["Q0"][common] - lst_p["Q2"][common]))) if common.any() else None,
        "bitwise_identical_on_common_support": bool(np.array_equal(lst_p["Q0"][common].view(np.uint32), lst_p["Q2"][common].view(np.uint32))
                                                    and np.array_equal(lst_p["Q1"][valid["Q1"]].view(np.uint32), lst_p["Q0"][valid["Q1"]].view(np.uint32))),
    }
    loss01 = valid["Q0"] & ~valid["Q1"]
    loss12 = valid["Q1"] & ~valid["Q2"]
    n0, n1 = prof["Q0"]["valid_cells"], prof["Q1"]["valid_cells"]
    loss = {"q0_to_q1_cells": int(np.count_nonzero(loss01)), "q1_to_q2_cells": int(np.count_nonzero(loss12)),
            "q0_to_q1_fraction_of_q0": (int(np.count_nonzero(loss01)) / n0) if n0 else None,
            # protokol birincil metriği: her iki kayıp da Q0 desteğinin oranı; Q1 paydalı oran ek bilgi
            "q1_to_q2_fraction_of_q0": (int(np.count_nonzero(loss12)) / n0) if n0 else None,
            "q1_to_q2_fraction_of_q1": (int(np.count_nonzero(loss12)) / n1) if n1 else None}
    partitions = {"retained_q1": prof["Q1"]["lst"], "excluded_q0_not_q1": describe(lst[loss01]),
                  "retained_q2": prof["Q2"]["lst"], "excluded_q1_not_q2": describe(lst[loss12])}
    # ST_QA / ST_CDIST dağılımları (DN, Q0 desteğinde)
    anc: dict[str, Any] = {}
    for band, code in (("ST_QA", "ST_QA_MISSING"), ("ST_CDIST", "ST_CDIST_MISSING"),
                       ("ST_EMIS", "EMIS_MISSING"), ("ST_EMSD", "EMSD_MISSING")):
        arr = bands.get(band)
        miss = (reasons & L2.BIT[code]) != 0
        rec = {"available": arr is not None,
               "missing_in_opportunity": int(np.count_nonzero(miss & opp)),
               "missing_fraction_of_opportunity": (int(np.count_nonzero(miss & opp)) / n_opp) if n_opp else None,
               "missing_in_q0": int(np.count_nonzero(miss & valid["Q0"])),
               "missing_fraction_of_q0": (int(np.count_nonzero(miss & valid["Q0"])) / n0) if n0 else None}
        if arr is not None and band in ("ST_QA", "ST_CDIST"):
            rec["dn_in_q0_valid"] = describe(arr[valid["Q0"] & ~miss])
        anc[band] = rec
    # tartışmalı aralık (ST-RANGE-01)
    disp = (reasons & L2.BIT["ST_DISPUTED_RANGE"]) != 0
    other_q0 = np.uint32(L2.Q0_INVALID & ~L2.BIT["ST_DISPUTED_RANGE"])
    disp_elig = disp & opp & ((reasons & other_q0) == 0)
    disputed = {"cells_in_opportunity": int(np.count_nonzero(disp & opp)),
                "cells_otherwise_q0_eligible": int(np.count_nonzero(disp_elig)),
                "dn_otherwise_eligible": describe(st[disp_elig]),
                "lst_equivalent_degC_otherwise_eligible": describe(L2.st_dn_to_celsius(st[disp_elig])),
                "below_range_cells_in_opportunity": int(np.count_nonzero(((reasons & L2.BIT["ST_BELOW_VALID_RANGE"]) != 0) & opp))}
    if disp_elig.any():
        rr, cc = np.nonzero(disp_elig)
        disputed["bbox_rows_cols"] = [int(rr.min()), int(cc.min()), int(rr.max()), int(cc.max())]
    # neden sayımları + uzlaştırma
    rcount = L2.reason_counts(reasons, opp)
    excl = L2.exclusive_invalidation_counts(reasons, opp)
    q0_invalid = prof["Q0"]["invalid_cells"]
    recon = {"valid_plus_invalid_equals_opportunity": all(prof[p]["valid_cells"] + prof[p]["invalid_cells"] == n_opp for p in PROFILE_IDS),
             "exclusive_plus_multiple_equals_q0_invalid": sum(excl.values()) == q0_invalid,
             "opportunity_plus_outside_equals_grid": n_opp + int(np.count_nonzero(~opp)) == n_grid}
    clear_opp = opp & ((reasons & OBSCURING) == 0)
    st_fill = (reasons & L2.BIT["ST_FILL"]) != 0
    emis_miss = (reasons & L2.BIT["EMIS_MISSING"]) != 0
    gaps = {"clear_opportunity_cells": int(np.count_nonzero(clear_opp)),
            "st_fill_in_clear_opportunity": int(np.count_nonzero(st_fill & clear_opp)),
            "st_fill_and_emis_missing_in_clear_opportunity": int(np.count_nonzero(st_fill & emis_miss & clear_opp)),
            "st_fill_with_emis_present_in_clear_opportunity": int(np.count_nonzero(st_fill & ~emis_miss & clear_opp))}
    metrics = {"schema": SCENE_METRICS_SCHEMA, "grid_cells": n_grid, "opportunity_cells": n_opp,
               "outside_footprint_cells": n_grid - n_opp, "cell_area_m2": cell_area_m2, "area_note": CELL_AREA_NOTE,
               "profiles": prof, "support_loss": loss, "partitions": partitions, "nesting_and_invariance": inv,
               "ancillary": anc, "disputed_range": disputed, "reason_counts_in_opportunity": rcount,
               "exclusive_q0_invalidation_in_opportunity": excl, "reconciliation": recon, "gap_evidence": gaps}
    derived = {"reasons": reasons, "lst": lst, "opportunity": opp, "clear_opportunity": clear_opp,
               "st_fill": st_fill, "emis_missing": emis_miss, **{f"valid_{p}": valid[p] for p in PROFILE_IDS}}
    return metrics, derived


# ======================================================================================================================
# Tüm arşiv toplayıcıları (yalnız bellekte + devam için kısmi klasörde; ÜRETİM ürünü değildir)

ACCUM_KEYS = ("opportunity", "valid_Q0", "valid_Q1", "valid_Q2", "clear_opportunity", "st_fill_clear", "st_fill_emis_missing_clear")


def new_accumulators(shape: tuple[int, int]) -> dict[str, np.ndarray]:
    return {k: np.zeros(shape, dtype=np.uint16) for k in ACCUM_KEYS}


def accumulate(acc: dict[str, np.ndarray], d: Mapping[str, np.ndarray]) -> None:
    if int(acc["opportunity"].max(initial=0)) >= np.iinfo(np.uint16).max - 1:
        raise CP01Error("count_overflow_guard")
    acc["opportunity"] += d["opportunity"]
    for p in PROFILE_IDS:
        acc[f"valid_{p}"] += d[f"valid_{p}"]
    acc["clear_opportunity"] += d["clear_opportunity"]
    acc["st_fill_clear"] += d["st_fill"] & d["clear_opportunity"]
    acc["st_fill_emis_missing_clear"] += d["st_fill"] & d["emis_missing"] & d["clear_opportunity"]


def gap_diagnostics(acc: Mapping[str, np.ndarray], protocol: Mapping[str, Any], cell_area_m2: float) -> dict[str, Any]:
    """Önceden kayıtlı kalıcı boşluk ADAYI tanımı; nedensellik (ASTER GED) CP01 içinde kanıtlanamaz."""
    opp, clr, fill = acc["opportunity"], acc["clear_opportunity"], acc["st_fill_clear"]
    cand = (opp >= 5) & (clr >= 5) & (fill == clr)
    with_emis = cand & (acc["st_fill_emis_missing_clear"] == clr)
    zero_valid = (opp > 0) & (acc["valid_Q0"] == 0)
    hist = np.bincount(opp.ravel(), minlength=1)
    out = {"definition": protocol["diagnostic_thresholds"]["persistent_gap_candidate"],
           "candidate_cells": int(np.count_nonzero(cand)), "candidate_area_m2": int(np.count_nonzero(cand)) * cell_area_m2,
           "candidate_cells_with_emis_missing_in_all_clear_opportunities": int(np.count_nonzero(with_emis)),
           "cells_with_opportunity_and_zero_q0_valid": int(np.count_nonzero(zero_valid)),
           "cells_with_any_st_fill_in_clear_opportunity": int(np.count_nonzero(fill > 0)),
           "opportunity_count_histogram": {str(i): int(c) for i, c in enumerate(hist) if c},
           "area_note": CELL_AREA_NOTE}
    if cand.any():
        rr, cc = np.nonzero(cand)
        out["candidate_bbox_rows_cols"] = [int(rr.min()), int(cc.min()), int(rr.max()), int(cc.max())]
    return out


# ======================================================================================================================
# Deterministik tabakalı pilot seçimi (yalnız metadata + Q0 destek oranı; sıcaklık istatistiği GİRDİ DEĞİL)

def _tercile(values: list[float]) -> tuple[float, float]:
    from .numerics import temporal_quantile_type7
    return temporal_quantile_type7(values, 1 / 3), temporal_quantile_type7(values, 2 / 3)


def select_pilot(rows: list[dict[str, Any]], protocol: Mapping[str, Any]) -> dict[str, Any]:
    """``rows``: {product_id, year, month, spacecraft, cloud_cover, aux_period, q0_valid_fraction}. Sıcaklık alanı kabul
    edilmez (sızıntı koruması)."""
    banned = [k for r in rows for k in r if "lst" in k.lower() or "temperature" in k.lower()]
    if banned:
        raise CP01Error("temperature_field_in_selection_input", sorted(set(banned)))
    sp = protocol["sampling_strategy"]
    lo_n, hi_n = sp["detailed_pilot_size_target"]
    seed = sp["seed"]
    per = sp["strata"]["period"]
    cc = [float(r["cloud_cover"]) for r in rows if r.get("cloud_cover") is not None]
    sf = [float(r["q0_valid_fraction"]) for r in rows if r.get("q0_valid_fraction") is not None]
    t_cc, t_sf = (_tercile(cc) if cc else (None, None)), (_tercile(sf) if sf else (None, None))

    def lvl(v: float | None, t: tuple[float | None, float | None]) -> int | None:
        if v is None or t[0] is None:
            return None
        return 0 if v <= t[0] else (1 if v <= t[1] else 2)

    def levels(r: Mapping[str, Any]) -> set[str]:
        y = r["year"]
        period = next((k for k, (a, b) in per.items() if a <= y <= b), None)
        s = {f"period:{period}", f"spacecraft:{r['spacecraft']}", f"month:{r['month']}", f"aux:{r['aux_period']}"}
        c, f = lvl(r.get("cloud_cover"), t_cc), lvl(r.get("q0_valid_fraction"), t_sf)
        if c is not None:
            s.add(f"cloud_tercile:{c}")
        if f is not None:
            s.add(f"support_tercile:{f}")
        return s

    def tb(pid: str) -> str:
        return hashlib.sha256((seed + pid).encode("utf-8")).hexdigest()

    lv = {r["product_id"]: levels(r) for r in rows}
    achievable = set().union(*lv.values()) if lv else set()
    declared = ({f"period:{k}" for k in per} | {f"spacecraft:{s}" for s in sp["strata"]["spacecraft"]}
                | {f"month:{m}" for m in sp["strata"]["month"]} | {f"aux:{a}" for a in sp["strata"]["atmospheric_auxiliary_period"]}
                | {f"cloud_tercile:{i}" for i in range(3)} | {f"support_tercile:{i}" for i in range(3)})
    chosen: list[str] = []
    covered: set[str] = set()
    steps = []
    while len(chosen) < hi_n:
        if covered >= achievable and len(chosen) >= lo_n:
            break
        cands = [pid for pid in lv if pid not in chosen]
        if not cands:
            break
        best = min(cands, key=lambda pid: (-len(lv[pid] - covered), tb(pid)))
        steps.append({"product_id": best, "new_levels": sorted(lv[best] - covered), "tie_break_sha256": tb(best)})
        chosen.append(best)
        covered |= lv[best]
    return {"procedure": sp["procedure"], "seed": seed, "size_target": [lo_n, hi_n], "selected": chosen,
            "steps": steps, "tercile_bounds": {"cloud_cover": list(t_cc), "q0_valid_fraction": list(t_sf)},
            "declared_levels": sorted(declared), "achievable_levels": sorted(achievable),
            "not_achievable_levels": sorted(declared - achievable), "covered_levels": sorted(covered),
            "selection_inputs": sorted({k for r in rows for k in r})}


# ======================================================================================================================
# Yazıcılar (GeoTIFF + Parquet/CSV)

def _gdal():
    from osgeo import gdal
    gdal.UseExceptions()
    return gdal


GTIFF_COMMON = ["TILED=YES", "BLOCKXSIZE=256", "BLOCKYSIZE=256", "COMPRESS=DEFLATE", "ZLEVEL=6", "BIGTIFF=IF_SAFER"]


def write_geotiff(path: Path, arr: np.ndarray, grid: Any, *, nodata: float | int, valid_mask: np.ndarray | None,
                  tags: Mapping[str, str], predictor: int, band_description: str) -> None:
    """Kayıpsız, döşemeli GeoTIFF (COG iddiası YOK; genel görünüm YOK → QA/sayım bitleri yeniden örneklenmez).
    ``valid_mask`` verilirse dahili veri kümesi maskesi yazılır (255 geçerli / 0 geçersiz)."""
    gdal = _gdal()
    types = {np.dtype(np.float32): gdal.GDT_Float32, np.dtype(np.uint32): gdal.GDT_UInt32,
             np.dtype(np.uint16): gdal.GDT_UInt16, np.dtype(np.uint8): gdal.GDT_Byte}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.tif")
    with gdal.config_options({"GDAL_TIFF_INTERNAL_MASK": "YES"}):
        ds = gdal.GetDriverByName("GTiff").Create(str(tmp), grid.width, grid.height, 1, types[arr.dtype],
                                                  options=GTIFF_COMMON + [f"PREDICTOR={predictor}"])
        ds.SetGeoTransform(list(grid.geotransform))
        ds.SetProjection(grid.crs_wkt2)
        ds.SetMetadata({k: str(v) for k, v in sorted(tags.items())})
        b = ds.GetRasterBand(1)
        b.SetNoDataValue(float(nodata) if isinstance(nodata, float) else int(nodata))
        b.SetDescription(band_description)
        b.WriteArray(arr)
        if valid_mask is not None:
            ds.CreateMaskBand(gdal.GMF_PER_DATASET)
            ds.GetRasterBand(1).GetMaskBand().WriteArray(np.where(valid_mask, 255, 0).astype(np.uint8))
        ds.FlushCache()
        ds = None
    os.replace(tmp, path)


def write_grid_window(path: Path, grid: Any) -> None:
    """Kayıtlı analiz ızgarasının dış çerçevesi (ızgara CRS'inde; dönüşüm yok). Harita çalışma alanı katmanı içindir;
    kapsam CP00'da GEÇİCİ olarak kayıtlıdır (OD-2) ve idari sınır değildir."""
    from osgeo import ogr, osr

    ogr.UseExceptions()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.gpkg")
    if tmp.exists():
        tmp.unlink()
    srs = osr.SpatialReference(); srs.ImportFromWkt(grid.crs_wkt2)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(tmp))
    lyr = ds.CreateLayer("grid_window", srs, ogr.wkbPolygon)
    for name in ("grid_id", "extent_status"):
        lyr.CreateField(ogr.FieldDefn(name, ogr.OFTString))
    x0, y0, x1, y1 = grid.extent
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    poly = ogr.Geometry(ogr.wkbPolygon); poly.AddGeometry(ring)
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetField("grid_id", grid.grid_id); f.SetField("extent_status", "PROVISIONAL (CP00 OD-2/OD-3)")
    f.SetGeometry(poly); lyr.CreateFeature(f)
    ds = None
    os.replace(tmp, path)


def write_support_polygon(path: Path, mask: np.ndarray, grid: Any, *, layer: str, semantics: str) -> dict[str, Any]:
    """Hücre maskesinin (ızgara üzerinde True) tam hücre-kenarı poligonları (8-bağlantılı, GDAL Polygonize; ızgara
    CRS'inde, dönüşüm yok). Genelleştirme yok: poligon alanı = maske hücre sayısı × hücre alanı (doğrulanır).
    Harita için veri-kapsamı katmanıdır; idari sınır veya kıyı çizgisi DEĞİLDİR."""
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions(); ogr.UseExceptions()
    H, W = mask.shape
    mem = gdal.GetDriverByName("MEM").Create("", W, H, 1, gdal.GDT_Byte)
    mem.SetGeoTransform(list(grid.geotransform)); mem.SetProjection(grid.crs_wkt2)
    b = mem.GetRasterBand(1)
    b.WriteArray(mask.astype(np.uint8))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.gpkg")
    if tmp.exists():
        tmp.unlink()
    srs = osr.SpatialReference(); srs.ImportFromWkt(grid.crs_wkt2)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(tmp))
    lyr = ds.CreateLayer(layer, srs, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn("value", ogr.OFTInteger))
    gdal.Polygonize(b, b, lyr, 0, ["8CONNECTED=8"])   # maske bandı = kendisi: yalnız 1 değerli hücreler
    for name in ("grid_id", "semantics"):
        lyr.CreateField(ogr.FieldDefn(name, ogr.OFTString))
    area, parts = 0.0, 0
    lyr.ResetReading()
    for f in lyr:
        f.SetField("grid_id", grid.grid_id); f.SetField("semantics", semantics)
        lyr.SetFeature(f)
        area += f.GetGeometryRef().GetArea(); parts += 1
    ds = None
    cells = int(np.count_nonzero(mask))
    cell_area = abs(grid.cell_width * grid.cell_height)
    if abs(area - cells * cell_area) > 1e-6 * max(1.0, cells * cell_area):
        tmp.unlink(missing_ok=True)
        raise CP01Error("support_polygon_area_mismatch", {"cells": cells, "area_m2": area})
    os.replace(tmp, path)
    return {"cells": cells, "area_m2": area, "polygons": parts}


TABLE_SCHEMAS: dict[str, list[tuple[str, str, bool, str]]] = {}  # tablo → [(alan, tip, null olabilir, birim/açıklama)]


def _pa_type(t: str):
    import pyarrow as pa
    return {"string": pa.string(), "int64": pa.int64(), "float64": pa.float64(), "bool": pa.bool_()}[t]


def write_table(base: Path, rows: list[dict[str, Any]], schema: list[tuple[str, str, bool, str]],
                key: tuple[str, ...]) -> dict[str, Any]:
    """Kanonik Parquet + deterministik CSV görünümü (aynı satırlar, aynı sıra). Anahtar tekilliği zorunlu."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    keys = [tuple(r[k] for k in key) for r in rows]
    if len(set(keys)) != len(keys):
        raise CP01Error("table_key_not_unique", base.name)
    rows = sorted(rows, key=lambda r: tuple("" if r[k] is None else r[k] for k in key))
    fields = [pa.field(n, _pa_type(t), nullable=nl) for n, t, nl, _ in schema]
    cols = {}
    for n, t, nl, _ in schema:
        vals = [r.get(n) for r in rows]
        if not nl and any(v is None for v in vals):
            raise CP01Error("non_nullable_null", f"{base.name}.{n}")
        cols[n] = pa.array(vals, type=_pa_type(t))
    meta = {"thermalis.schema": json.dumps([{"name": n, "type": t, "nullable": nl, "unit_or_meaning": u}
                                            for n, t, nl, u in schema], ensure_ascii=False),
            "thermalis.key": json.dumps(list(key))}
    table = pa.Table.from_pydict(cols, schema=pa.schema(fields, metadata=meta))
    base.parent.mkdir(parents=True, exist_ok=True)
    tmp = base.with_name(base.name + ".parquet.tmp")
    pq.write_table(table, str(tmp), compression="zstd")
    os.replace(tmp, base.with_suffix(".parquet"))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([n for n, *_ in schema])
    for r in rows:
        w.writerow(["" if r.get(n) is None else (repr(float(r[n])) if t == "float64" else
                                                   ("true" if r[n] else "false") if t == "bool" else r[n])
                    for n, t, *_ in schema])
    tmpc = base.with_name(base.name + ".csv.tmp")
    tmpc.write_text(buf.getvalue(), encoding="utf-8", newline="\n")
    return {"rows": len(rows), "csv_tmp": tmpc}


# ======================================================================================================================
# Yürütme

def default_analysis_root() -> Path:
    from ...settings import effective_data_root, load_settings
    return effective_data_root(load_settings()) / "analysis_lab"


def default_out_root(city_id: str) -> Path:
    return default_analysis_root() / ANALYSIS_ID / city_id / CHECKPOINT / "runs"


class CP01Run:
    """Tam arşiv akış değerlendirmesi + deterministik pilot paketi. Yayın yok; sahip onayı yok (Kapı 1'de durur)."""

    def __init__(self, *, city_id: str, source: DataSource, out_root: Path, analysis_root: Path,
                 log: Callable[[str], None] = print, resume_run_id: str | None = None, scene_limit: int | None = None,
                 min_free_gib: float = DEFAULT_MIN_FREE_GIB, verify_local_sha: bool = True,
                 city_config: Path | None = None, owner_decisions: Path | None = None,
                 mode: str = "pilot", cp00_run_id: str | None = None, cp01_decisions: Path | None = None,
                 cancel: Any = None, progress: Callable[[dict[str, Any]], None] | None = None,
                 reuse_runs: Iterable[Path] = (), execution_mode: str | None = None):
        if resume_run_id is not None and not RUN_ID_RE.fullmatch(resume_run_id):
            raise CP01Error("invalid_run_id", resume_run_id)   # yol bileşeni olarak kullanılmadan önce doğrulanır
        if mode not in PRODUCTION_MODES:
            raise CP01Error("invalid_production_mode", mode)
        if mode == "production" and scene_limit:
            raise CP01Error("scene_limit_not_allowed_in_production")
        self.mode = mode
        self.execution_mode = execution_mode or ("resume" if resume_run_id else "initial")
        self.cp00_run_id = cp00_run_id
        self.cancel = cancel
        self.progress_cb = progress
        self.reuse_runs = [Path(p) for p in reuse_runs]
        self.reuse_report: dict[str, Any] = {"reused": [], "computed": [], "rejected": []}
        self.cp01_decisions = load_cp01_decisions(city_id, cp01_decisions) if mode == "production" else None
        self.city = load_city(city_id, city_config)
        if "cp01" not in self.city:
            raise CP01Error("city_config_missing_cp01")
        self.cfg = self.city["cp01"]
        self.city_id = city_id
        self.src = source
        self.out_root = Path(out_root)
        self.analysis_root = Path(analysis_root)
        self.log = log
        self.scene_limit = scene_limit
        self.min_free = min_free_gib * 2 ** 30
        self.verify_local_sha = verify_local_sha
        self.protocol = load_protocol()
        self.decisions = load_owner_decisions(city_id, owner_decisions)
        if resume_run_id is not None:
            self.run_id = resume_run_id
        else:
            self.run_id = f"cp01-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        self.work = self.out_root / f".partial-{self.run_id}"
        self.final = self.out_root / self.run_id
        self.resume = resume_run_id is not None
        self.code = code_fingerprint()
        # sahne düğümü: bağımlılık kapsamlı kimlik (kararlar/yaşam döngüsü değişikliği sahne anahtarını değiştirmez)
        self.scene_code = CI.code_identity("CP01.scene_lst")
        self.pixel_decisions: dict[str, dict[str, Any]] = {}
        self.env = environment_fingerprint()
        self.method = method_config()
        self.method_sha = fingerprint(self.method)
        self.timings: dict[str, float] = {}
        self.resource: dict[str, Any] = {"disk_free_bytes_samples": []}
        self.bytes_materialized = 0

    # ---------------------------------------------------------------------------------------------------------------
    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise CP01Error("cancelled", "cancellation requested; partial state preserved (resumable)")

    def _progress(self, stage: str, done: int | None, total: int | None, detail: str | None = None) -> None:
        rec = {"run_id": self.run_id, "stage": stage, "done": done, "total": total, "detail": detail, "at": _now(),
               "mode": self.mode, "execution_mode": self.execution_mode}
        try:
            write_json(self.work / "state" / "progress.json", rec)
        except OSError:
            pass
        if self.progress_cb is not None:
            self.progress_cb(rec)

    def _disk(self, stage: str) -> None:
        free = shutil.disk_usage(self.out_root).free
        self.resource["disk_free_bytes_samples"].append({"stage": stage, "free": free, "at": _now()})
        if free < self.min_free:
            raise CP01Error("insufficient_disk_reserve", {"free": free, "reserve": self.min_free})

    def _index(self, state: str, info: dict[str, Any]) -> None:
        p = self.out_root / "runs_index.json"
        idx = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"schema": RUN_INDEX_SCHEMA, "runs": []}
        prior = None
        fps = info.get("computation_fingerprints")
        if state == "completed" and fps:
            prior = next((r["run_id"] for r in idx["runs"] if r.get("state") == "completed"
                          and r.get("computation_fingerprints") == fps), None)
        idx["runs"].append({"run_id": self.run_id, "state": state, "at": _now(), "computation_fingerprints": fps,
                            "same_computation_as": prior, "error": info.get("error"), "detail": info.get("detail"),
                            "resumable": info.get("resumable"), "resumed": self.resume})
        write_json(p, idx)

    def execute(self) -> dict[str, Any]:
        self.out_root.mkdir(parents=True, exist_ok=True)
        if self.final.exists():
            raise CP01Error("run_already_completed", self.run_id)
        if self.resume and not self.work.is_dir():
            raise CP01Error("resume_partial_missing", self.run_id)
        if not self.resume and self.work.exists():
            raise CP01Error("run_dir_exists", self.run_id)
        self.work.mkdir(exist_ok=True)
        started = _now()
        try:
            self._disk("start")
            s4 = ("S4_pilot", self.stage_pilot) if self.mode == "pilot" else ("S4_production", self.stage_production)
            for name, fn in (("S0_setup", self.stage_setup), ("S1_inventory", self.stage_inventory),
                             ("S2_stream", self.stage_stream), ("S3_aggregate", self.stage_aggregate),
                             s4, ("S5_records", self.stage_records)):
                t0 = time.perf_counter()
                self.log(f"[CP01] {name} …")
                self._progress(name, None, None)
                fn()
                self.timings[name] = round(time.perf_counter() - t0, 3)
            self._progress("S6_finalize", None, None)
            summary = self.stage_finalize(started)
            # tam arşiv birikimleri yalnız sürdürme durumudur (Kapı 1 öncesi ürün değil): tamamlanmış çalıştırmada
            # manifest dışı içerik bırakılmaz
            if (self.work / "state").exists():
                shutil.rmtree(self.work / "state")
            os.replace(self.work, self.final)
            self._index("completed", summary)
            return summary
        except BaseException as exc:
            code = getattr(exc, "code", type(exc).__name__)
            # kısmi klasör ve kanıtı KORUNUR (doğrulanmış devam); hiçbir kısmi yürütme tamamlanmış sayılmaz
            try:
                write_json(self.work / "state" / "failure.json", {"error": code, "detail": str(getattr(exc, "detail", "")),
                                                                  "at": _now(), "timings": self.timings})
            except OSError:
                pass
            self._index("failed", {"error": code, "detail": getattr(exc, "detail", None), "resumable": self.work.is_dir()})
            raise

    # ---------------------------------------------------------------------------------------------------------------
    def stage_setup(self) -> None:
        if self.mode == "production" and not self.cp00_run_id:
            # üretim yalnız sahip tarafından kabul edilmiş CP00 temeline bağlanır (son tamamlanan yürütmeye düşülmez)
            raise CP01Error("cp00_not_accepted", "production requires the accepted CP00 run (accepted-result registry)")
        g = load_cp00_grid(self.analysis_root, self.city_id, self.cfg["grid_alias"], run_id=self.cp00_run_id)
        self.g = g
        self.grid = g["grid"]
        self.grid_crs = hcrs.parse(self.grid.crs_wkt2)
        self.cell_area = abs(self.grid.cell_width * self.grid.cell_height)
        graph = Graph(load_methodology())
        gates = acceptance_gates(graph, self.decisions, cross_crs_unresolved=True)
        if NODE not in gates:
            raise CP01Error("gate_missing", NODE)
        self.gate = gates[NODE]
        write_json(self.work / "method_config.json", self.method)

    def stage_inventory(self) -> None:
        role = self.cfg["source_role"]
        dsl = self.city["sources"][role]["datasets"]
        if len(dsl) != 1:
            raise CP01Error("source_role_not_single_dataset", dsl)
        ds_id = dsl[0]
        self.desc, self.pin = resolve_pinned(self.src, ds_id, self.cfg["dataset_version"])
        coll = self.src.collection(ds_id, self.pin.dataset_version)
        items = coll.get("items", [])
        if self.scene_limit:
            items = items[: self.scene_limit]
        records = []
        classes: set[str | None] = set()
        for it in items:
            item = self.src.collection_item(ds_id, it["item_id"], self.pin.dataset_version)
            classes.add((item.get("access") or {}).get("classification"))
            mtl = None
            if _asset(item, "MTL.json"):
                try:
                    p = self._member_path(ds_id, it["item_id"], "MTL.json", _asset(item, "MTL.json"))
                    mtl = json.loads(Path(p).read_text(encoding="utf-8"))
                except (DataAccessError, ValueError) as exc:
                    # yalnız gerçekten bulunamayan (404) veya doğrulanmış ama ayrıştırılamayan MTL dışlanır; bütünlük,
                    # bağlantı ve diğer tüm hatalar çalıştırmayı durdurur (sessiz envanter küçülmesi yok)
                    if isinstance(exc, DataAccessError) and exc.status != 404:
                        raise
                    self.log(f"[CP01] MTL unavailable {it['item_id']}: {getattr(exc, 'code', exc)}")
            records.append(scene_record(item, mtl, self.pin, self.grid, self.grid_crs, self.cfg))
        # erişim sınıfı: öğe kayıtlarının en kısıtlayıcısı (sınıfsız öğe → UNKNOWN; PUBLIC sayılmaz)
        self.access_class = max(({c or "UNKNOWN" for c in classes} or {"UNKNOWN"}), key=lambda c: ACCESS_RANK.get(c, 1))
        dedup = deduplicate(records)
        self.exclusions = (apply_owner_exclusions(records, self.cp01_decisions, strict=True)
                           if self.mode == "production" else None)
        if self.mode == "production":
            self.pixel_decisions = PQ.load(self.cp01_decisions, self.analysis_root, self.grid.grid_id)
            PQ.check_identity(records, self.pixel_decisions)
        recon = reconcile(records, self.cfg["expected_inventory"])
        self.dataset_id = ds_id
        self.records = sorted(records, key=lambda r: (r["acquisition_date"], r["product_id"]))
        self.inventory_ev = {"dataset": self.pin.as_dict(), "access_class": self.access_class, "dedup": dedup,
                             "reconciliation": recon, "scene_limit": self.scene_limit,
                             "decision_records": load_references()["decision_records"],
                             "production_mode": self.mode, "owner_exclusions": self.exclusions,
                             "owner_pixel_invalidation": {p: {"decision": d["decision"], "cells": d["cells"],
                                                              "cells_sha256": d["cells_sha256"]}
                                                          for p, d in self.pixel_decisions.items()},
                             "scene_code_identity": self.scene_code}
        write_json(self.work / "evidence" / "source_inventory.json", {"scenes": self.records, **self.inventory_ev})
        self.log(f"[CP01] inventory: {recon['eligible']}/{recon['listed_items']} eligible; by spacecraft {recon['eligible_by_spacecraft']}")

    def _member_path(self, ds_id: str, item_id: str, band: str, asset: Mapping[str, Any]) -> str:
        r = self.src.materialize_member(ds_id, self.pin.dataset_version, item_id, band)  # type: ignore[attr-defined]
        path = r.get("path")
        if not path or not Path(path).is_file():
            raise CP01Error("member_materialization_failed", f"{item_id}/{band}")
        if r.get("verification") not in (None, "member_sha256_against_collection_record"):
            raise CP01Error("unexpected_member_verification", r.get("verification"))
        if self.verify_local_sha:
            got = sha256_file(Path(path))
            if got != asset.get("sha256"):
                raise CP01Error("member_sha256_mismatch", f"{item_id}/{band}")
        self.bytes_materialized += int(asset.get("bytes") or 0)
        return path

    # ---------------------------------------------------------------------------------------------------------------
    def scene_spec(self, rec: Mapping[str, Any]) -> ResultSpec:
        pins = tuple(InputPin(dataset_id=self.pin.dataset_id, package_version=self.pin.package_version,
                              dataset_version=self.pin.dataset_version, content_id=self.pin.content_id,
                              package_id=self.pin.package_id, package_fingerprint_sha256=self.pin.package_fingerprint_sha256,
                              item_id=rec["item_id"], member=m["member"], member_sha256=m["sha256"])
                     for b, m in sorted(rec["members"].items()) if m)
        return ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=CHECKPOINT, subtask_id="scene_lst",
                          metric_id="lst_scene_degC", city_id=self.city_id, quantity="land_surface_temperature",
                          unit="degC", spatial_support="landsat_30m_delivered_grid_cell (nominal TIRS support ~100 m)",
                          evidence_kind="observation", inputs=pins, upstream_result_ids=(self.g["grid_result_id"],),
                          method={"method_sha256": self.method_sha}, parameters=self._scene_parameters(rec),
                          grid_ref=self.grid.grid_id, crs_ref=self.grid.crs_ref,
                          temporal={"acquisition_datetime_utc": rec["acquisition_datetime_utc"],
                                    "observation_id": rec["observation_id"]},
                          code=self.scene_code, environment=self.env)

    def _scene_parameters(self, rec: Mapping[str, Any]) -> dict[str, Any]:
        p: dict[str, Any] = {"profiles": list(PROFILE_IDS)}
        d = self.pixel_decisions.get(rec["product_id"])
        if d is not None:          # sahneye özgü karar yalnız etkilenen sahnenin kimliğine girer
            p["owner_pixel_invalidation"] = PQ.spec_parameter(d)
        return p

    def read_scene(self, rec: Mapping[str, Any]) -> tuple[dict[str, np.ndarray | None], np.ndarray]:
        gdal = _gdal()
        win = rec["grid_window"]
        H, W = self.grid.height, self.grid.width
        c0, r0, cw, ch = win["intersection_source"]
        dc, dr = c0 - win["col_off"], r0 - win["row_off"]  # hedefteki konum
        foot = np.zeros((H, W), dtype=bool)
        foot[dr:dr + ch, dc:dc + cw] = True
        out: dict[str, np.ndarray | None] = {}
        for band in RASTER_BANDS:
            m = rec["members"].get(band)
            if not m:
                out[band] = None
                continue
            path = self._member_path(self.dataset_id, rec["item_id"], band, m)
            ds = gdal.Open(path, gdal.GA_ReadOnly)
            gt = [float(v) for v in ds.GetGeoTransform()]
            if gt != m["geotransform"] or ds.RasterXSize != m["width"] or ds.RasterYSize != m["height"]:
                raise CP01Error("member_geometry_differs_from_record", f"{rec['item_id']}/{band}")
            dtype = NP_DTYPES[EXPECTED_DTYPES[band]]
            fill = {"QA_PIXEL": 1, "QA_RADSAT": 0}.get(band, int(EXPECTED_NODATA.get(band, 0)))
            arr = np.full((H, W), fill, dtype=dtype)
            a = ds.GetRasterBand(1).ReadAsArray(c0, r0, cw, ch)
            if a.dtype != dtype:
                raise CP01Error("member_dtype_differs", f"{rec['item_id']}/{band}:{a.dtype}")
            arr[dr:dr + ch, dc:dc + cw] = a
            out[band] = arr
            ds = None
        return out, foot

    def stage_stream(self) -> None:
        sdir = self.work / "state" / "scenes"
        sdir.mkdir(parents=True, exist_ok=True)
        acc_p = self.work / "state" / "accumulators.npz"
        elig = [r for r in self.records if r["eligible"]]
        keys = {r["product_id"]: self.scene_spec(r).computation_fingerprint() for r in elig}
        acc = None
        included: list[str] = []
        if self.resume and acc_p.is_file():
            # birikimler ve dahil sahne listesi TEK atomik dosyada; ayrıca toplamlar sahne kayıtlarıyla uzlaştırılır
            try:
                with np.load(acc_p, allow_pickle=False) as z:
                    acc_r = {k: z[k].copy() for k in ACCUM_KEYS}
                    listed = json.loads(str(z["included_json"]))
            except (OSError, ValueError, KeyError):
                acc_r, listed = {}, [{"product_id": "", "scene_key": ""}]  # okunamayan durum → hepsi yeniden hesaplanır
            ok = all(keys.get(x["product_id"]) == x["scene_key"] and (sdir / f"{x['product_id']}.json").is_file()
                     for x in listed)
            if ok:
                ms = {x["product_id"]: json.loads((sdir / f"{x['product_id']}.json").read_text(encoding="utf-8")) for x in listed}
                ok = (all(ms[x["product_id"]].get("scene_key") == x["scene_key"] for x in listed)
                      and int(acc_r["opportunity"].sum(dtype=np.int64)) == sum(m["opportunity_cells"] for m in ms.values())
                      and all(int(acc_r[f"valid_{p}"].sum(dtype=np.int64)) == sum(m["profiles"][p]["valid_cells"] for m in ms.values())
                              for p in PROFILE_IDS))
                if ok and self.mode == "production":
                    # üretimde sahne çıktıları akış sırasında yazılır: sürdürme yalnız SHA'sı doğrulanan çıktıları kabul eder
                    ok = all(m.get("outputs") and all((self.work / o["path"]).is_file()
                                                      and sha256_file(self.work / o["path"]) == o["sha256"]
                                                      for o in m["outputs"]) for m in ms.values())
            if ok:
                acc = acc_r
                included = [x["product_id"] for x in listed]
                self.log(f"[CP01] resume: {len(included)} verified scene states reused")
            else:
                self.log("[CP01] resume: state does not match current inputs/method → recomputing all scenes")
                shutil.rmtree(sdir); sdir.mkdir(parents=True)
        if acc is None:
            acc = new_accumulators((self.grid.height, self.grid.width))
        self.scene_metrics: dict[str, dict[str, Any]] = {}
        for pid in included:
            self.scene_metrics[pid] = json.loads((sdir / f"{pid}.json").read_text(encoding="utf-8"))
        for i, rec in enumerate(elig):
            pid = rec["product_id"]
            if pid in self.scene_metrics:
                continue
            self._check_cancel()
            self._progress("S2_stream", i, len(elig), pid)
            self._disk(f"scene:{pid}")
            t0 = time.perf_counter()
            reused = self._try_reuse(rec, keys[pid]) if (self.mode == "production" and self.reuse_runs) else None
            if reused is not None:
                metrics, derived = reused
                origin = "reused"
            else:
                bands, foot = self.read_scene(rec)
                pd = self.pixel_decisions.get(pid)
                if pd is not None:
                    metrics, derived = PQ.analyse(analyse_scene, bands, foot, pd, cell_area_m2=self.cell_area)
                else:
                    metrics, derived = analyse_scene(bands, foot, cell_area_m2=self.cell_area)
                del bands
                if self.mode == "production":
                    metrics["outputs"] = self._write_scene_outputs(rec, derived)
                    if pd is not None:
                        metrics["outputs"].append(self._write_owner_mask(rec, derived["owner_invalidated"], pd))
                    self.reuse_report["computed"].append(pid)
                origin = "computed"
            accumulate(acc, derived)
            metrics.update({"product_id": pid, "observation_id": rec["observation_id"], "scene_key": keys[pid],
                            "elapsed_s": round(time.perf_counter() - t0, 3)})
            write_json(sdir / f"{pid}.json", metrics)
            self.scene_metrics[pid] = metrics
            included.append(pid)
            tmp = self.work / "state" / "accumulators.tmp.npz"
            np.savez(tmp, **acc, included_json=np.array(json.dumps(
                [{"product_id": x, "scene_key": keys[x]} for x in included], sort_keys=True)))
            os.replace(tmp, acc_p)
            del derived
            self.log(f"[CP01] {i + 1}/{len(elig)} {pid} opp={metrics['opportunity_cells']} "
                     f"Q0={metrics['profiles']['Q0']['valid_cells']} ({metrics['elapsed_s']} s, {origin})")
        self._progress("S2_stream", len(elig), len(elig), None)
        self.acc = acc
        self.scene_keys = keys
        self.resource["peak_memory_bytes_after_stream"] = peak_memory_bytes()

    # ---------------------------------------------------------------------------------------------------------------
    def stage_aggregate(self) -> None:
        self.gap = gap_diagnostics(self.acc, self.protocol, self.cell_area)
        rows = []
        for r in self.records:
            if not r["eligible"]:
                continue
            m = self.scene_metrics[r["product_id"]]
            rows.append({"product_id": r["product_id"], "year": r["year"], "month": r["month"],
                         "spacecraft": r["spacecraft"], "cloud_cover": r["cloud_cover"],
                         "aux_period": r["aux_period_by_date"],
                         "q0_valid_fraction": m["profiles"]["Q0"]["valid_fraction"]})
        self.selection = select_pilot(rows, self.protocol)
        write_json(self.work / "evidence" / "pilot_selection.json", self.selection)
        write_json(self.work / "evidence" / "gap_diagnostics.json", self.gap)
        self.sensitivity = sensitivity_tables(self.records, self.scene_metrics)
        write_json(self.work / "evidence" / "sensitivity.json", self.sensitivity)

    def stage_pilot(self) -> None:
        sel = self.selection["selected"]
        by = {r["product_id"]: r for r in self.records}
        # sürdürmede önceki denemenin (farklı seçimli) pilot çıktıları manifeste sızmasın
        for d in ("lst_scene", "qa_scene", "maps", "coverage"):
            if (self.work / d).exists():
                shutil.rmtree(self.work / d)
        H, W = self.grid.height, self.grid.width
        cnt = {k: np.zeros((H, W), dtype=np.uint16) for k in ("opportunity", "valid_Q0")}
        self.pilot_outputs: dict[str, list[dict[str, Any]]] = {}
        for pid in sel:
            self._disk(f"pilot:{pid}")
            rec = by[pid]
            bands, foot = self.read_scene(rec)
            metrics, d = analyse_scene(bands, foot, cell_area_m2=self.cell_area)
            if canonical_json(_strip(metrics)) != canonical_json(_strip(self.scene_metrics[pid])):
                raise CP01Error("pilot_recompute_differs_from_stream", pid)
            spec = self.scene_spec(rec)
            tags = {"THERMALIS_RESULT_ID": spec.result_id(), "THERMALIS_GRID_ID": self.grid.grid_id,
                    "PRODUCT_ID": pid, "OBSERVATION_ID": rec["observation_id"],
                    "ACQUISITION_DATETIME_UTC": rec["acquisition_datetime_utc"], "SPACECRAFT": rec["spacecraft"]}
            lst_rel = f"lst_scene/{pid}.tif"
            qa_rel = f"qa_scene/{pid}_qa.tif"
            write_geotiff(self.work / lst_rel, d["lst"], self.grid, nodata=float("nan"), valid_mask=d["valid_Q0"],
                          tags={**tags, "UNITS": "degC", "QUANTITY": "land_surface_temperature",
                                "VALUES": "Q0-valid cells; Q1/Q2 via qa_scene bitmask", "METHOD_SHA256": self.method_sha},
                          predictor=3, band_description="LST degC (Q0 support)")
            write_geotiff(self.work / qa_rel, d["reasons"], self.grid, nodata=int(L2.QA_NODATA), valid_mask=None,
                          tags={**tags, "QA_SCHEMA": L2.QA_SCHEMA_ID}, predictor=2,
                          band_description=f"{L2.QA_SCHEMA_ID} UInt32 reason bitmask")
            disp_rel = f"maps/data/{pid}_qa_display.tif"
            write_geotiff(self.work / disp_rel, L2.display_class(d["reasons"]), self.grid, nodata=L2.DISPLAY_NODATA,
                          valid_mask=None, tags={**tags, "DISPLAY_SCHEMA": L2.DISPLAY_SCHEMA_ID,
                                                 "PRESENTATION_ONLY": "derived from qa_scene bitmask; not a scientific product"},
                          predictor=2, band_description=f"{L2.DISPLAY_SCHEMA_ID} presentation classes")
            sup_rel = f"coverage/scenes/{pid}_acquisition_support.gpkg"
            sup = write_support_polygon(self.work / sup_rel, d["opportunity"], self.grid, layer="acquisition_support",
                                        semantics="scene observation opportunity (inside source raster and "
                                                  "QA_PIXEL fill bit 0); not an administrative boundary or coastline")
            if sup["cells"] != self.scene_metrics[pid]["opportunity_cells"]:
                raise CP01Error("support_polygon_cells_differ_from_metrics", pid)
            # profil dışlama maskeleri (UInt8: 1 = Q0-geçerli ama profil dışı, 0 = değil); LST rasterı Q0 değerlerini
            # taşır, Q1/Q2 görünümü değer değiştirmeden bu maskeyle elde edilir (bit maskesinden deterministik türev)
            excl_out = []
            for prof in ("Q1", "Q2"):
                ex = (d["valid_Q0"] & ~d[f"valid_{prof}"]).astype(np.uint8)
                ex_rel = f"qa_scene/{pid}_{prof.lower()}_exclusion.tif"
                write_geotiff(self.work / ex_rel, ex, self.grid, nodata=255, valid_mask=None,
                              tags={**tags, "QA_SCHEMA": L2.QA_SCHEMA_ID, "PROFILE": prof,
                                    "VALUES": f"1 = Q0-valid cell excluded by {prof}; 0 otherwise"},
                              predictor=2, band_description=f"{prof} exclusion of Q0-valid cells")
                excl_out.append({"item": f"{prof.lower()}_exclusion", "path": ex_rel, "kind": "raster", "band": 1,
                                 "quantity": "profile_exclusion_mask", "unit": "1", "profile": prof,
                                 "cells": int(ex.sum()), "derived_from": "qa_scene bitmask", "product_id": pid})
            cnt["opportunity"] += d["opportunity"]
            cnt["valid_Q0"] += d["valid_Q0"]
            self.pilot_outputs[pid] = [
                {"item": "lst_scene", "path": lst_rel, "kind": "raster", "band": 1, "quantity": "land_surface_temperature",
                 "unit": "degC", "nodata": "NaN + internal mask", "profile_values": "Q0", "product_id": pid},
                {"item": "qa_scene", "path": qa_rel, "kind": "raster", "band": 1, "quantity": "quality_reason_bitmask",
                 "unit": "1", "schema": L2.QA_SCHEMA_ID, "nodata": int(L2.QA_NODATA), "product_id": pid},
                {"item": "qa_display", "path": disp_rel, "kind": "raster", "band": 1, "quantity": "lst_quality_class",
                 "unit": "1", "schema": L2.DISPLAY_SCHEMA_ID, "nodata": L2.DISPLAY_NODATA, "presentation_only": True,
                 "classes": {str(k): v for k, v in L2.DISPLAY_CLASSES.items()}, "product_id": pid},
                {"item": "acquisition_support", "path": sup_rel, "kind": "vector", "layers": ["acquisition_support"],
                 "quantity": "scene_observation_opportunity_extent", "cells": sup["cells"], "polygons": sup["polygons"],
                 "note": "exact cell-edge polygon of this scene's observation opportunity on the registered grid; "
                         "data-coverage layer for maps, not an administrative boundary or coastline", "product_id": pid},
                *excl_out]
            del bands, d
        # gözlem desteği ürünleri — YALNIZ pilot alt kümesi (üretim çapında ürün üretim kipindedir)
        self._write_support(cnt["opportunity"], cnt["valid_Q0"], scope="pilot_subset", n_scenes=len(sel))
        self.resource["peak_memory_bytes_after_pilot"] = peak_memory_bytes()

    def _write_support(self, opp: np.ndarray, val: np.ndarray, *, scope: str, n_scenes: int) -> None:
        """Gözlem fırsatı / geçerli gözlem sayısı / oranı + destek çokgeni. Payda: kapsama içindeki fırsatlar
        (kapsam dışı hücre payda DEĞİLDİR; NoData). Sahip kararıyla dışarıda tutulan sahneler ne paya ne paydaya girer."""
        if not np.all(val <= opp):
            raise CP01Error("support_invariant_violation")
        label = "pilot subset" if scope == "pilot_subset" else "all production scenes"
        frac = np.full(opp.shape, np.nan, dtype=np.float32)
        nz = opp > 0
        frac[nz] = (val[nz].astype(np.float64) / opp[nz].astype(np.float64)).astype(np.float32)
        vcount = np.where(nz, val, np.uint16(65535)).astype(np.uint16)
        stags = {"SUPPORT_SCOPE": f"{scope}:{n_scenes}_scenes", "PROFILE": "Q0", "THERMALIS_GRID_ID": self.grid.grid_id}
        write_geotiff(self.work / "coverage/observation_opportunity_count.tif", opp, self.grid, nodata=65535,
                      valid_mask=None, tags={**stags, "UNITS": "count"}, predictor=2,
                      band_description=f"observation opportunities (verified acquisition footprint), {label}")
        write_geotiff(self.work / "coverage/valid_observation_count.tif", vcount, self.grid, nodata=65535,
                      valid_mask=None, tags={**stags, "UNITS": "count", "NODATA_RULE": "65535 where opportunity == 0"},
                      predictor=2, band_description=f"Q0-valid observations, {label}")
        write_geotiff(self.work / "coverage/valid_observation_fraction.tif", frac, self.grid, nodata=float("nan"),
                      valid_mask=nz, tags={**stags, "UNITS": "1", "NODATA_RULE": "NaN where opportunity == 0"},
                      predictor=3, band_description=f"Q0-valid / opportunity, {label}")
        write_grid_window(self.work / "evidence" / "grid_window.gpkg", self.grid)
        usup = write_support_polygon(self.work / "coverage" / "observation_support.gpkg", nz, self.grid,
                                     layer="observation_support",
                                     semantics=f"union of observation opportunity over the {label}")
        self.support_outputs = [
            {"item": "observation_opportunity_count", "path": "coverage/observation_opportunity_count.tif", "kind": "raster",
             "band": 1, "quantity": "observation_count", "unit": "1", "nodata": 65535, "scope": scope},
            {"item": "valid_observation_count", "path": "coverage/valid_observation_count.tif", "kind": "raster", "band": 1,
             "quantity": "observation_count", "unit": "1", "nodata": 65535, "profile": "Q0", "scope": scope},
            {"item": "valid_observation_fraction", "path": "coverage/valid_observation_fraction.tif", "kind": "raster",
             "band": 1, "quantity": "valid_observation_fraction", "unit": "1", "nodata": "NaN + internal mask",
             "profile": "Q0", "scope": scope},
            {"item": "grid_window", "path": "evidence/grid_window.gpkg", "kind": "vector", "layers": ["grid_window"],
             "quantity": "registered_grid_window", "note": "outline of the registered analysis grid (PROVISIONAL extent)"},
            {"item": "observation_support", "path": "coverage/observation_support.gpkg", "kind": "vector",
             "layers": ["observation_support"], "quantity": "observation_opportunity_extent", "cells": usup["cells"],
             "polygons": usup["polygons"], "scope": scope,
             "note": "exact cell-edge polygon of cells with >=1 observation opportunity; not an administrative boundary"}]
        n_grid = int(opp.size)
        self.support_summary = {"scope": scope, "scenes": n_scenes, "profile": "Q0",
                                "cells_with_opportunity": int(nz.sum()), "max_opportunity": int(opp.max()),
                                "cells_zero_valid_with_opportunity": int(np.count_nonzero(nz & (val == 0))),
                                "fraction_range": [float(np.nanmin(frac)), float(np.nanmax(frac))] if nz.any() else None,
                                "invariants": {"valid_le_opportunity": True, "fraction_in_0_1": bool(np.all((frac[nz] >= 0) & (frac[nz] <= 1)))},
                                "persistent_gap_mask": {"produced": False,
                                                        "nonproduction_reason": "persistent source-gap classification requires causal evidence (ASTER GED coverage) not available through DATA; candidates are reported as unresolved source gaps in evidence/gap_diagnostics.json"}}
        if scope != "pilot_subset":
            self.support_summary["denominators"] = {
                "grid_cells": n_grid,
                "outside_footprint_cells": int(np.count_nonzero(~nz)),
                "cells_with_opportunity": int(nz.sum()),
                "cells_with_opportunity_and_zero_valid": int(np.count_nonzero(nz & (val == 0))),
                "total_opportunities": int(opp.sum(dtype=np.int64)),
                "total_valid_q0": int(val.sum(dtype=np.int64)),
                "total_invalid_in_opportunity": int(opp.sum(dtype=np.int64) - val.sum(dtype=np.int64)),
                "held_out_scenes_not_in_numerator_or_denominator": [r["product_id"] for r in self.records if held_out(r)],
                "outside_domain": "not applied in the run (grid-wide); the administrative-domain breakdown is in the presentation normalization record",
                "rule": "fraction = valid_Q0 / opportunity where opportunity > 0; NaN (NoData) where opportunity == 0"}

    # ---------------------------------------------------------------------------------------------------------------
    # Üretim kipi: tüm uygun sahneler (pilot seçimi yok), sahne çıktıları akışta yazılır, arşiv çapında destek
    def _write_scene_outputs(self, rec: Mapping[str, Any], d: Mapping[str, np.ndarray]) -> list[dict[str, Any]]:
        pid = rec["product_id"]
        spec = self.scene_spec(rec)
        tags = {"THERMALIS_RESULT_ID": spec.result_id(), "THERMALIS_GRID_ID": self.grid.grid_id,
                "PRODUCT_ID": pid, "OBSERVATION_ID": rec["observation_id"],
                "ACQUISITION_DATETIME_UTC": rec["acquisition_datetime_utc"], "SPACECRAFT": rec["spacecraft"]}
        lst_rel, qa_rel = f"lst_scene/{pid}.tif", f"qa_scene/{pid}_qa.tif"
        write_geotiff(self.work / lst_rel, d["lst"], self.grid, nodata=float("nan"), valid_mask=d["valid_Q0"],
                      tags={**tags, "UNITS": "degC", "QUANTITY": "land_surface_temperature",
                            "VALUES": "Q0-valid cells; Q1/Q2 via qa_scene bitmask", "METHOD_SHA256": self.method_sha},
                      predictor=3, band_description="LST degC (Q0 support)")
        write_geotiff(self.work / qa_rel, d["reasons"], self.grid, nodata=int(L2.QA_NODATA), valid_mask=None,
                      tags={**tags, "QA_SCHEMA": L2.QA_SCHEMA_ID}, predictor=2,
                      band_description=f"{L2.QA_SCHEMA_ID} UInt32 reason bitmask")
        sup_rel = f"coverage/scenes/{pid}_acquisition_support.gpkg"
        sup = write_support_polygon(self.work / sup_rel, d["opportunity"], self.grid, layer="acquisition_support",
                                    semantics="scene observation opportunity (inside source raster and "
                                              "QA_PIXEL fill bit 0); not an administrative boundary or coastline")
        outs = [{"item": "lst_scene", "path": lst_rel, "kind": "raster", "band": 1, "quantity": "land_surface_temperature",
                 "unit": "degC", "nodata": "NaN + internal mask", "profile_values": "Q0", "product_id": pid},
                {"item": "qa_scene", "path": qa_rel, "kind": "raster", "band": 1, "quantity": "quality_reason_bitmask",
                 "unit": "1", "schema": L2.QA_SCHEMA_ID, "nodata": int(L2.QA_NODATA), "product_id": pid},
                {"item": "acquisition_support", "path": sup_rel, "kind": "vector", "layers": ["acquisition_support"],
                 "quantity": "scene_observation_opportunity_extent", "cells": sup["cells"], "polygons": sup["polygons"],
                 "note": "exact cell-edge polygon of this scene's observation opportunity on the registered grid; "
                         "data-coverage layer for maps, not an administrative boundary or coastline", "product_id": pid}]
        for prof in ("Q1", "Q2"):
            ex = (d["valid_Q0"] & ~d[f"valid_{prof}"]).astype(np.uint8)
            ex_rel = f"qa_scene/{pid}_{prof.lower()}_exclusion.tif"
            write_geotiff(self.work / ex_rel, ex, self.grid, nodata=255, valid_mask=None,
                          tags={**tags, "QA_SCHEMA": L2.QA_SCHEMA_ID, "PROFILE": prof,
                                "VALUES": f"1 = Q0-valid cell excluded by {prof}; 0 otherwise"},
                          predictor=2, band_description=f"{prof} exclusion of Q0-valid cells (internal QA)")
            outs.append({"item": f"{prof.lower()}_exclusion", "path": ex_rel, "kind": "raster", "band": 1,
                         "quantity": "profile_exclusion_mask", "unit": "1", "profile": prof, "internal_qa": True,
                         "cells": int(ex.sum()), "derived_from": "qa_scene bitmask", "product_id": pid})
        for o in outs:
            o["sha256"] = sha256_file(self.work / o["path"])
            o["bytes"] = (self.work / o["path"]).stat().st_size
        return outs

    def _write_owner_mask(self, rec: Mapping[str, Any], mask: np.ndarray, d: Mapping[str, Any]) -> dict[str, Any]:
        pid = rec["product_id"]
        rel = f"qa_scene/{pid}_owner_invalidated.tif"
        write_geotiff(self.work / rel, mask.astype(np.uint8), self.grid, nodata=255, valid_mask=None,
                      tags={"THERMALIS_RESULT_ID": self.scene_spec(rec).result_id(), "THERMALIS_GRID_ID": self.grid.grid_id,
                            "PRODUCT_ID": pid, "DECISION": d["decision"], "CELLS_SHA256": d["cells_sha256"],
                            "QA_BIT": str(PQ.OWNER_INVALIDATED_BIT),
                            "VALUES": "1 = cell invalidated by owner decision (not usable in any profile); 0 otherwise"},
                      predictor=2, band_description=f"{d['decision']} owner pixel invalidation")
        return {"item": "owner_invalidation", "path": rel, "kind": "raster", "band": 1,
                "quantity": "owner_invalidation_mask", "unit": "1", "decision": d["decision"], "cells": int(mask.sum()),
                "qa_bit": PQ.OWNER_INVALIDATED_BIT, "product_id": pid,
                "sha256": sha256_file(self.work / rel), "bytes": (self.work / rel).stat().st_size}

    def _reuse_index(self) -> dict[str, tuple[Path, dict[str, Any], dict[str, str]]]:
        if hasattr(self, "_reuse_idx"):
            return self._reuse_idx
        idx: dict[str, tuple[Path, dict[str, Any], dict[str, str]]] = {}
        for run in self.reuse_runs:
            try:
                man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
                files = {f["path"]: f["sha256"] for f in man["files"]}
                summ = json.loads((run / "run_summary.json").read_text(encoding="utf-8"))
                if man.get("run_id") != run.name or summ.get("production_mode") != "production":
                    continue
                if sha256_file(run / "evidence" / "scene_metrics.json") != files.get("evidence/scene_metrics.json"):
                    self.reuse_report["rejected"].append({"run": run.name, "reason": "scene_metrics_integrity"})
                    continue
                for m in json.loads((run / "evidence" / "scene_metrics.json").read_text(encoding="utf-8"))["scenes"]:
                    if m.get("scene_key") and m.get("outputs"):
                        idx.setdefault(m["scene_key"], (run, m, files))
            except (OSError, ValueError, KeyError):
                self.reuse_report["rejected"].append({"run": run.name, "reason": "unreadable_run"})
        self._reuse_idx = idx
        return idx

    def _try_reuse(self, rec: Mapping[str, Any], key: str) -> tuple[dict[str, Any], dict[str, np.ndarray]] | None:
        """Doğrulanmış yürütmeler arası yeniden kullanım: aynı hesap kimliği (sahne anahtarı), önceki manifestle
        eşleşen çıktı SHA-256'ları ve QA bit maskesinden yeniden türetilen sayımların kayıtlı metriklerle eşleşmesi.
        Herhangi bir uyuşmazlıkta sahne yeniden HESAPLANIR (sessiz kabul yok)."""
        pid = rec["product_id"]
        hit = self._reuse_index().get(key)
        if hit is None:
            return None
        run, m, files = hit
        try:
            for o in m["outputs"]:
                src = run / o["path"]
                if files.get(o["path"]) != o["sha256"] or sha256_file(src) != o["sha256"]:
                    raise CP01Error("reuse_output_integrity", o["path"])
            gdal = _gdal()
            qa = next(o for o in m["outputs"] if o["item"] == "qa_scene")
            ds = gdal.Open(str(run / qa["path"]), gdal.GA_ReadOnly)
            reasons = ds.GetRasterBand(1).ReadAsArray().astype(np.uint32)
            ds = None
            opp = (reasons & L2.BIT["OUTSIDE_FOOTPRINT"]) == 0
            d = {"reasons": reasons, "opportunity": opp,
                 **{f"valid_{p}": PQ.profile_valid(reasons, p) for p in PROFILE_IDS},
                 "clear_opportunity": opp & ((reasons & OBSCURING) == 0),
                 "st_fill": (reasons & L2.BIT["ST_FILL"]) != 0, "emis_missing": (reasons & L2.BIT["EMIS_MISSING"]) != 0}
            if int(opp.sum()) != m["opportunity_cells"] or any(
                    int(d[f"valid_{p}"].sum()) != m["profiles"][p]["valid_cells"] for p in PROFILE_IDS):
                raise CP01Error("reuse_derivation_mismatch", pid)
            for o in m["outputs"]:
                dst = self.work / o["path"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst.unlink()
                try:
                    os.link(run / o["path"], dst)   # değişmez yürütme dosyası: sabit bağlantı (aynı birim), yoksa kopya
                except OSError:
                    shutil.copy2(run / o["path"], dst)
        except (CP01Error, OSError, StopIteration) as exc:
            self.reuse_report["rejected"].append({"product_id": pid, "run": run.name,
                                                  "reason": getattr(exc, "code", type(exc).__name__)})
            return None
        self.reuse_report["reused"].append({"product_id": pid, "from_run": run.name})
        metrics = {k: v for k, v in m.items() if k not in ("elapsed_s",)}
        return metrics, d

    def stage_production(self) -> None:
        self._check_cancel()
        elig = [r["product_id"] for r in self.records if r["eligible"]]
        missing = [p for p in elig if not self.scene_metrics.get(p, {}).get("outputs")]
        if missing:
            raise CP01Error("production_scene_outputs_missing", missing[:5])
        self.pilot_outputs = {p: self.scene_metrics[p]["outputs"] for p in elig}
        self.selection = {**self.selection, "selected": elig, "production": True,
                          "note": "production mode: every eligible scene (no pilot selection)"}
        self._write_support(self.acc["opportunity"], self.acc["valid_Q0"], scope="all_production_scenes",
                            n_scenes=len(elig))
        self.resource["peak_memory_bytes_after_outputs"] = peak_memory_bytes()

    # ---------------------------------------------------------------------------------------------------------------
    def stage_records(self) -> None:
        da = derived_access({self.pin.dataset_id: self.access_class, f"upstream:{self.g['grid_result_id']}": self.g["grid_result_access"]})
        self.derived = da
        lic = "USGS Landsat Collection 2 (public domain; retain USGS attribution); derived access per CP00 policy"
        if self.mode == "production":
            d3 = (self.cp01_decisions.get("decisions") or {}).get("CP01-D3") or {}
            lims = list(self.protocol["limitations"]) + list(d3.get("limitations") or []) + [
                "production result: scientific status EXPERIMENTAL until the owner records acceptance in the "
                "accepted-result registry; canonical profile Q0 (CP01-D1); Q1/Q2 are internal QA masks only",
                "no independent LST validation data"]
        else:
            lims = list(self.protocol["limitations"]) + [
                "pilot result: scientific status EXPERIMENTAL pending owner Gate 1 review; no production profile selected",
                "ST-RANGE-01 pending owner decision", "no independent LST validation data"]
        recs = []
        for pid in self.selection["selected"]:
            rec = next(r for r in self.records if r["product_id"] == pid)
            spec = self.scene_spec(rec)
            m = self.scene_metrics[pid]
            oi = m.get("owner_invalidation")
            extra = ([f"{oi['decision']}: {oi['cells']} grid cells invalidated by owner decision ({oi['reason_code']}); "
                      "excluded from every profile and all aggregates; original observations preserved in the source "
                      "member and prior runs"] if oi else [])
            r = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL", outputs=self.pilot_outputs[pid],
                              coverage={"opportunity_cells": m["opportunity_cells"],
                                        **{f"{p}_valid_cells": m["profiles"][p]["valid_cells"] for p in PROFILE_IDS}},
                              limitations=lims + extra, license_note=lic, gate=self.gate)
            r["derived_access"] = da
            recs.append(r)
        # pilot gözlem desteği (yalnız pilot alt kümesi; üretim çapında destek ürünü Kapı 1 yetkisi ister)
        sel_recs = [next(r for r in self.records if r["product_id"] == pid) for pid in self.selection["selected"]]
        pins = tuple(sorted({p for rr in sel_recs for p in self.scene_spec(rr).inputs}, key=lambda p: canonical_json(p.as_dict())))
        prod = self.mode == "production"
        scope = "all_production_scenes" if prod else "pilot_subset"
        sspec = ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=CHECKPOINT, subtask_id="observation_support",
                           metric_id="archive_observation_support" if prod else "pilot_observation_support",
                           city_id=self.city_id, quantity="observation_count",
                           unit="1", spatial_support="registered grid cell", evidence_kind="derived", inputs=pins,
                           upstream_result_ids=tuple(sorted([x["result_id"] for x in recs] + [self.g["grid_result_id"]])),
                           method={"method_sha256": self.method_sha, "scope": scope, "profile": "Q0"},
                           grid_ref=self.grid.grid_id, crs_ref=self.grid.crs_ref,
                           temporal={"scenes": sorted(self.selection["selected"])}, code=self.code, environment=self.env)
        sr = result_record(sspec, run_id=self.run_id, status="EXPERIMENTAL", outputs=self.support_outputs,
                           coverage={k: self.support_summary[k] for k in ("scenes", "cells_with_opportunity", "max_opportunity")},
                           limitations=lims + ([] if prod else ["pilot subset only (deterministic stratified selection); not a production-wide support product"]),
                           license_note=lic, gate=self.gate)
        sr["derived_access"] = da
        recs.append(sr)
        self.result_records = recs
        write_json(self.work / "evidence" / "results.json", {"schema": "thermalis.analysis.heat.results/1", "records": recs})
        self._write_tables()
        write_json(self.work / "evidence" / "scene_metrics.json",
                   {"schema": SCENE_METRICS_SCHEMA, "scenes": [self.scene_metrics[k] for k in sorted(self.scene_metrics)]})
        write_json(self.work / "evidence" / "references.json", load_references())
        write_json(self.work / "evidence" / "protocol.json", {"protocol": self.protocol, "sha256": resource_sha("cp01_protocol.json")})
        write_json(self.work / "evidence" / "observation_support.json", self.support_summary)

    def _write_tables(self) -> None:
        sq_rows, ref_rows, inv_rows = [], [], []
        for r in self.records:
            inv_rows.append(_inventory_row(r, self.scene_keys.get(r["product_id"])))
            if not r["eligible"]:
                continue
            m = self.scene_metrics[r["product_id"]]
            for p in PROFILE_IDS:
                sq_rows.append(_quality_row(r, m, p))
            for b in ("ST_QA", "ST_CDIST", "ST_B10", "QA_PIXEL", "QA_RADSAT", "ST_EMIS", "ST_EMSD"):
                mm = r["members"].get(b)
                if mm:
                    w = r["grid_window"]
                    ref_rows.append({"product_id": r["product_id"], "band": b, "dataset_id": self.pin.dataset_id,
                                     "dataset_version": self.pin.dataset_version, "item_id": r["item_id"],
                                     "member": mm["member"], "member_sha256": mm["sha256"], "bytes": mm["bytes"],
                                     "grid_id": self.grid.grid_id, "col_off": w["col_off"], "row_off": w["row_off"],
                                     "relationship": w["relationship"], "scale": L2.BANDS[b].get("scale"),
                                     "fill": L2.BANDS[b].get("fill"), "unit": L2.BANDS[b].get("unit"),
                                     "semantics": ("product uncertainty estimate (not independent validation error)" if b == "ST_QA" else None)})
        tdir = self.work / "tables"
        csvs = []
        csvs.append(write_table(tdir / "scene_quality", sq_rows, SCENE_QUALITY_SCHEMA, ("product_id", "profile"))["csv_tmp"])
        csvs.append(write_table(self.work / "source_inventory", inv_rows, INVENTORY_SCHEMA, ("product_id",))["csv_tmp"])
        csvs.append(write_table(self.work / "uncertainty" / "source_refs", ref_rows, SOURCE_REFS_SCHEMA, ("product_id", "band"))["csv_tmp"])
        csvs.append(write_table(tdir / "temporal_inventory", temporal_rows(self.records, self.scene_metrics),
                                TEMPORAL_SCHEMA, ("year", "month", "spacecraft"))["csv_tmp"])
        # CSV görünümü yalnız scene_quality için sözleşme gereği; diğerleri yalnız Parquet
        os.replace(csvs[0], tdir / "scene_quality.csv")
        for c in csvs[1:]:
            c.unlink()

    def stage_finalize(self, started: str) -> dict[str, Any]:
        checks = acceptance_checks(self)
        write_json(self.work / "evidence" / "checks.json", {"checks": checks})
        tech = ("TECHNICAL_PASS" if all(c["result"] in ("PASS", "SKIPPED", REVIEW_REQUIRED) for c in checks)
                else "TECHNICAL_FAIL")
        review = [{"test_id": c["test_id"], "description": c["description"], "actual": c["actual"]}
                  for c in checks if c["result"] == REVIEW_REQUIRED]
        manifest_files = []
        # önceki (kesilmiş) bir sonlandırmanın manifest/özet dosyaları taranmaz; özet aşağıda bir kez eklenir
        for p in sorted(self.work.rglob("*")):
            rel = p.relative_to(self.work)
            if p.is_file() and "state" not in rel.parts and rel.as_posix() not in FINALIZATION_FILES:
                manifest_files.append({"path": p.relative_to(self.work).as_posix(), "bytes": p.stat().st_size,
                                       "sha256": sha256_file(p)})
        sizes = {"total_bytes": sum(f["bytes"] for f in manifest_files),
                 "by_dir": {}}
        for f in manifest_files:
            top = f["path"].split("/")[0] if "/" in f["path"] else "."
            sizes["by_dir"][top] = sizes["by_dir"].get(top, 0) + f["bytes"]
        self.resource.update({"peak_memory_bytes": peak_memory_bytes(), "bytes_materialized_verified": self.bytes_materialized,
                              "output_sizes": sizes})
        fps = sorted(r["computation_fingerprint"] for r in self.result_records)
        prod = {}
        if self.mode == "production":
            from ..checkpoints import CheckpointRegistry, decision_hashes
            creg = CheckpointRegistry()
            refs = sorted({d for p in creg.products(CHECKPOINT).values() for d in p["decisions"]})
            prod = {"implementation": creg.implementation_identity(CHECKPOINT, city_id=self.city_id),
                    "decisions": decision_hashes(refs, self.city_id),
                    "owner_exclusions": self.exclusions, "reuse": self.reuse_report,
                    "production_scenes": len(self.selection["selected"])}
        summary = {"run_id": self.run_id, "city_id": self.city_id, "checkpoint": CHECKPOINT,
                   "production_mode": self.mode, "execution_mode": self.execution_mode, **prod,
                   "implementation_acceptance": tech, "review_required": review, "scientific_status": "EXPERIMENTAL",
                   "approval_status": "PENDING_OWNER_REVIEW", "gate": {k: self.gate[k] for k in ("ceiling", "approval_allowed", "constraints")},
                   "derived_access": self.derived, "publication_id": None,
                   "inventory": self.inventory_ev["reconciliation"],
                   "pilot": self.selection["selected"] if self.mode == "pilot" else None,
                   "computation_fingerprints": fps, "method_sha256": self.method_sha, "code": self.code, "environment": self.env,
                   "git": git_provenance(), "cp00": {k: self.g.get(k) for k in ("cp00_run_id", "grid_result_id", "grid_registry_sha256",
                                                                               "cp00_results", "cp00_manifest_sha256")},
                   "grid_id": self.grid.grid_id, "started_at": started, "finished_at": _now(),
                   "stage_timings_s": self.timings, "resources": self.resource, "platform": platform.system()}
        write_json(self.work / "run_summary.json", summary)
        manifest_files.append({"path": "run_summary.json", "bytes": (self.work / "run_summary.json").stat().st_size,
                               "sha256": sha256_file(self.work / "run_summary.json")})
        write_json(self.work / "manifest.json", {"schema": "thermalis.analysis.heat.cp01.manifest/1", "run_id": self.run_id,
                                                 "publication_id": None, "derived_access": self.derived,
                                                 "files": sorted(manifest_files, key=lambda f: f["path"])})
        return summary


def _strip(m: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in m.items() if k not in ("elapsed_s", "product_id", "observation_id", "scene_key")}


# ======================================================================================================================
# Tablolar

INVENTORY_SCHEMA = [
    ("product_id", "string", False, "Landsat product identifier (processing revision specific)"),
    ("observation_id", "string", False, "spacecraft|WRS2:pathrow|date T scene-centre time (revision independent)"),
    ("scene_id", "string", True, "Landsat scene id"), ("item_id", "string", False, "DATA collection item"),
    ("spacecraft", "string", False, ""), ("sensor", "string", True, ""),
    ("acquisition_date", "string", False, "ISO date (UTC)"), ("acquisition_datetime_utc", "string", True, "ISO-8601 UTC"),
    ("scene_center_time_utc", "string", True, "MTL SCENE_CENTER_TIME"), ("processing_date_utc", "string", True, "DATE_PRODUCT_GENERATED"),
    ("collection_number", "string", True, ""), ("collection_category", "string", True, ""), ("processing_level", "string", True, ""),
    ("wrs_path", "string", True, ""), ("wrs_row", "string", True, ""), ("year", "int64", False, ""), ("month", "int64", False, ""),
    ("cloud_cover", "float64", True, "MTL CLOUD_COVER percent (metadata only; not an exclusion criterion)"),
    ("cloud_cover_land", "float64", True, "percent"), ("processing_software_version", "string", True, ""),
    ("algorithm_surface_temperature", "string", True, ""), ("mtl_data_source_reanalysis", "string", True, "MTL lineage"),
    ("aux_period_by_date", "string", False, "GEOS_FP_IT | GEOS_IT by acquisition date"),
    ("archive_path", "string", True, "TAR within the release"), ("archive_sha256", "string", True, ""),
    ("archive_bytes", "int64", True, ""), ("dataset_id", "string", False, ""), ("dataset_version", "string", False, ""),
    ("content_id", "string", True, ""), ("crs_ref", "string", True, "semantic CRS id"),
    ("crs_equivalent_to_grid", "bool", True, "PROJ equivalence with the registered grid CRS"),
    ("geotransform", "string", True, "JSON array"), ("width", "int64", True, ""), ("height", "int64", True, ""),
    ("grid_col_off", "int64", True, ""), ("grid_row_off", "int64", True, ""), ("grid_window_fully_inside", "bool", True, ""),
    ("st_b10_sha256", "string", True, ""), ("qa_pixel_sha256", "string", True, ""), ("qa_radsat_sha256", "string", True, ""),
    ("st_qa_sha256", "string", True, ""), ("st_cdist_sha256", "string", True, ""), ("st_emis_sha256", "string", True, ""),
    ("st_emsd_sha256", "string", True, ""), ("mtl_json_sha256", "string", True, ""),
    ("diagnostics_available", "bool", False, "ST_EMIS and ST_EMSD present"),
    ("eligible", "bool", False, ""), ("exclusion_reasons", "string", True, "JSON array; empty when eligible"),
    ("issues", "string", True, "JSON array (includes informational issues)"), ("scene_result_key", "string", True, "computation fingerprint of the scene node"),
]


def _inventory_row(r: Mapping[str, Any], key: str | None) -> dict[str, Any]:
    ras = r.get("raster") or {}
    w = r.get("grid_window") or {}
    mem = r.get("members") or {}
    arch = r.get("archive") or {}

    def sha(b: str) -> str | None:
        return (mem.get(b) or {}).get("sha256")

    def f(v: Any) -> float | None:
        return None if v is None else float(v)

    return {"product_id": r["product_id"], "observation_id": r["observation_id"], "scene_id": r.get("scene_id"),
            "item_id": r["item_id"], "spacecraft": r["spacecraft"], "sensor": r.get("sensor"),
            "acquisition_date": r["acquisition_date"], "acquisition_datetime_utc": r.get("acquisition_datetime_utc"),
            "scene_center_time_utc": r.get("scene_center_time_utc"), "processing_date_utc": r.get("processing_date_utc"),
            "collection_number": r.get("collection_number"), "collection_category": r.get("collection_category"),
            "processing_level": r.get("processing_level"), "wrs_path": str(r.get("wrs_path")), "wrs_row": str(r.get("wrs_row")),
            "year": r["year"], "month": r["month"], "cloud_cover": f(r.get("cloud_cover")),
            "cloud_cover_land": f(r.get("cloud_cover_land")), "processing_software_version": r.get("processing_software_version"),
            "algorithm_surface_temperature": r.get("algorithm_surface_temperature"),
            "mtl_data_source_reanalysis": r.get("mtl_data_source_reanalysis"), "aux_period_by_date": r["aux_period_by_date"],
            "archive_path": arch.get("path"), "archive_sha256": arch.get("sha256"),
            "archive_bytes": None if arch.get("bytes") is None else int(arch["bytes"]),
            "dataset_id": r["release"]["dataset_id"], "dataset_version": r["release"]["dataset_version"],
            "content_id": r["release"]["content_id"], "crs_ref": (r.get("crs") or {}).get("crs_ref"),
            "crs_equivalent_to_grid": (r.get("crs") or {}).get("equivalent_to_grid_crs"),
            "geotransform": json.dumps(ras.get("geotransform")) if ras else None, "width": ras.get("width"),
            "height": ras.get("height"), "grid_col_off": w.get("col_off"), "grid_row_off": w.get("row_off"),
            "grid_window_fully_inside": w.get("fully_inside"), "st_b10_sha256": sha("ST_B10"), "qa_pixel_sha256": sha("QA_PIXEL"),
            "qa_radsat_sha256": sha("QA_RADSAT"), "st_qa_sha256": sha("ST_QA"), "st_cdist_sha256": sha("ST_CDIST"),
            "st_emis_sha256": sha("ST_EMIS"), "st_emsd_sha256": sha("ST_EMSD"), "mtl_json_sha256": sha("MTL.json"),
            "diagnostics_available": bool(r.get("diagnostics_available")), "eligible": bool(r["eligible"]),
            "exclusion_reasons": json.dumps(r["exclusion_reasons"]), "issues": json.dumps(r["issues"]),
            "scene_result_key": key}


SCENE_QUALITY_SCHEMA = [
    ("product_id", "string", False, ""), ("observation_id", "string", False, ""), ("profile", "string", False, "Q0 | Q1 | Q2"),
    ("spacecraft", "string", False, ""), ("acquisition_date", "string", False, "UTC date"),
    ("acquisition_datetime_utc", "string", True, "UTC"), ("year", "int64", False, ""), ("month", "int64", False, ""),
    ("aux_period", "string", False, ""), ("scene_cloud_cover", "float64", True, "percent (metadata)"),
    ("grid_cells", "int64", False, "registered grid cells"), ("opportunity_cells", "int64", False, "observation opportunities"),
    ("valid_cells", "int64", False, ""), ("invalid_cells", "int64", False, "opportunity - valid"),
    ("valid_fraction", "float64", True, "valid / opportunity; null when no opportunity"),
    ("valid_area_m2", "float64", False, "projected grid area on the registered CRS, not geodesic"),
    ("support_loss_from_previous_cells", "int64", True, "Q0->Q1 for Q1, Q1->Q2 for Q2; null for Q0"),
    ("support_loss_from_previous_fraction", "float64", True, "fraction of previous profile support"),
    ("support_loss_fraction_of_q0", "float64", True, "pre-registered primary metric: loss as a fraction of Q0 support; null for Q0"),
    ("lst_min_degC", "float64", True, ""), ("lst_max_degC", "float64", True, ""), ("lst_mean_degC", "float64", True, ""),
    ("lst_median_degC", "float64", True, "type 7"), ("lst_std_degC", "float64", True, "ddof 0"),
    ("lst_p05_degC", "float64", True, "type 7"), ("lst_p25_degC", "float64", True, ""), ("lst_p75_degC", "float64", True, ""),
    ("lst_p95_degC", "float64", True, ""), ("water_flag_valid_cells", "int64", False, "valid cells with QA_PIXEL water bit"),
    ("st_qa_missing_fraction_of_opportunity", "float64", True, ""), ("st_cdist_missing_fraction_of_opportunity", "float64", True, ""),
    ("disputed_dn_cells_otherwise_eligible", "int64", False, "ST-RANGE-01"),
    ("common_support_bitwise_identical", "bool", False, "nested profile LST invariance"),
    ("scene_result_key", "string", False, "scene node computation fingerprint"),
]


def _quality_row(r: Mapping[str, Any], m: Mapping[str, Any], p: str) -> dict[str, Any]:
    pr = m["profiles"][p]
    loss_c = {"Q0": None, "Q1": m["support_loss"]["q0_to_q1_cells"], "Q2": m["support_loss"]["q1_to_q2_cells"]}[p]
    loss_f = {"Q0": None, "Q1": m["support_loss"]["q0_to_q1_fraction_of_q0"], "Q2": m["support_loss"]["q1_to_q2_fraction_of_q1"]}[p]
    s = pr["lst"]
    return {"product_id": r["product_id"], "observation_id": r["observation_id"], "profile": p, "spacecraft": r["spacecraft"],
            "acquisition_date": r["acquisition_date"], "acquisition_datetime_utc": r.get("acquisition_datetime_utc"),
            "year": r["year"], "month": r["month"], "aux_period": r["aux_period_by_date"],
            "scene_cloud_cover": None if r.get("cloud_cover") is None else float(r["cloud_cover"]),
            "grid_cells": m["grid_cells"], "opportunity_cells": m["opportunity_cells"], "valid_cells": pr["valid_cells"],
            "invalid_cells": pr["invalid_cells"], "valid_fraction": pr["valid_fraction"], "valid_area_m2": float(pr["valid_area_m2"]),
            "support_loss_from_previous_cells": loss_c, "support_loss_from_previous_fraction": loss_f,
            "support_loss_fraction_of_q0": {"Q0": None, "Q1": m["support_loss"]["q0_to_q1_fraction_of_q0"],
                                            "Q2": m["support_loss"]["q1_to_q2_fraction_of_q0"]}[p],
            "lst_min_degC": s["min"], "lst_max_degC": s["max"], "lst_mean_degC": s["mean"], "lst_median_degC": s["median"],
            "lst_std_degC": s["std"], "lst_p05_degC": s["p05"], "lst_p25_degC": s["p25"], "lst_p75_degC": s["p75"],
            "lst_p95_degC": s["p95"], "water_flag_valid_cells": pr["water_flag_cells"],
            "st_qa_missing_fraction_of_opportunity": m["ancillary"]["ST_QA"]["missing_fraction_of_opportunity"],
            "st_cdist_missing_fraction_of_opportunity": m["ancillary"]["ST_CDIST"]["missing_fraction_of_opportunity"],
            "disputed_dn_cells_otherwise_eligible": m["disputed_range"]["cells_otherwise_q0_eligible"],
            "common_support_bitwise_identical": m["nesting_and_invariance"]["bitwise_identical_on_common_support"],
            "scene_result_key": m["scene_key"]}


SOURCE_REFS_SCHEMA = [
    ("product_id", "string", False, ""), ("band", "string", False, ""), ("dataset_id", "string", False, ""),
    ("dataset_version", "string", False, ""), ("item_id", "string", False, ""), ("member", "string", False, "TAR member"),
    ("member_sha256", "string", False, "authoritative collection-record SHA-256 (re-verified locally)"),
    ("bytes", "int64", True, ""), ("grid_id", "string", False, "result grid"), ("col_off", "int64", False, "source col of result col 0"),
    ("row_off", "int64", False, "source row of result row 0"), ("relationship", "string", False, "source-to-result support"),
    ("scale", "float64", True, "DN scale"), ("fill", "int64", True, "fill DN"), ("unit", "string", True, ""),
    ("semantics", "string", True, ""),
]

TEMPORAL_SCHEMA = [
    ("year", "int64", False, ""), ("month", "int64", False, ""), ("spacecraft", "string", False, ""),
    ("listed_scenes", "int64", False, "items in the release"), ("eligible_scenes", "int64", False, ""),
    ("aux_period", "string", False, ""), ("mean_q0_valid_fraction", "float64", True, "unweighted mean over scenes"),
    ("mean_q1_valid_fraction", "float64", True, ""), ("mean_q2_valid_fraction", "float64", True, ""),
]


def temporal_rows(records: list[dict[str, Any]], metrics: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: dict[tuple, dict[str, Any]] = {}
    for r in records:
        k = (r["year"], r["month"], r["spacecraft"])
        row = out.setdefault(k, {"year": k[0], "month": k[1], "spacecraft": k[2], "listed_scenes": 0, "eligible_scenes": 0,
                                 "aux_period": r["aux_period_by_date"], "_f": {p: [] for p in PROFILE_IDS}})
        row["listed_scenes"] += 1
        if r["eligible"] and r["product_id"] in metrics:
            row["eligible_scenes"] += 1
            for p in PROFILE_IDS:
                f = metrics[r["product_id"]]["profiles"][p]["valid_fraction"]
                if f is not None:
                    row["_f"][p].append(f)
    res = []
    for row in out.values():
        fr = row.pop("_f")
        for p in PROFILE_IDS:
            row[f"mean_{p.lower()}_valid_fraction"] = (sum(fr[p]) / len(fr[p])) if fr[p] else None
        res.append(row)
    return res


def sensitivity_tables(records: list[dict[str, Any]], metrics: Mapping[str, Any]) -> dict[str, Any]:
    """Sensör / yıl / ay / yardımcı dönem gruplarında profil desteği ve sahne medyan LST özetleri (sahne düzeyi;
    piksel bağımsızlığı varsayılmaz, anlamlılık testi YOK)."""
    from .numerics import median
    groups: dict[str, dict[str, list[Mapping[str, Any]]]] = {"spacecraft": {}, "year": {}, "month": {}, "aux_period": {}}
    for r in records:
        if not r["eligible"] or r["product_id"] not in metrics:
            continue
        m = metrics[r["product_id"]]
        for g, key in (("spacecraft", r["spacecraft"]), ("year", str(r["year"])), ("month", str(r["month"])),
                       ("aux_period", r["aux_period_by_date"])):
            groups[g].setdefault(key, []).append(m)
    out: dict[str, Any] = {"note": "scene-level summaries; each scene counts once; no inferential test (spatial autocorrelation)"}
    for g, d in groups.items():
        out[g] = {}
        for key, ms in sorted(d.items()):
            row: dict[str, Any] = {"scenes": len(ms)}
            for p in PROFILE_IDS:
                fr = [x["profiles"][p]["valid_fraction"] for x in ms if x["profiles"][p]["valid_fraction"] is not None]
                md = [x["profiles"][p]["lst"]["median"] for x in ms if x["profiles"][p]["lst"]["median"] is not None]
                row[p] = {"median_scene_valid_fraction": median(fr), "median_of_scene_median_lst": median(md),
                          "scenes_with_support": len(md)}
            l1 = [x["support_loss"]["q0_to_q1_fraction_of_q0"] for x in ms if x["support_loss"]["q0_to_q1_fraction_of_q0"] is not None]
            l2 = [x["support_loss"]["q1_to_q2_fraction_of_q1"] for x in ms if x["support_loss"]["q1_to_q2_fraction_of_q1"] is not None]
            l2q0 = [x["support_loss"]["q1_to_q2_fraction_of_q0"] for x in ms if x["support_loss"]["q1_to_q2_fraction_of_q0"] is not None]
            row["median_loss_q0_q1"] = median(l1)               # payda Q0 (protokol)
            row["median_loss_q1_q2_of_q0"] = median(l2q0)       # payda Q0 (protokol)
            row["median_loss_q1_q2"] = median(l2)               # payda Q1 (ek bilgi)
            row["median_shift_scene_median_q1_minus_q0"] = median(
                [x["profiles"]["Q1"]["lst"]["median"] - x["profiles"]["Q0"]["lst"]["median"] for x in ms
                 if x["profiles"]["Q1"]["lst"]["median"] is not None and x["profiles"]["Q0"]["lst"]["median"] is not None])
            row["median_shift_scene_median_q2_minus_q0"] = median(
                [x["profiles"]["Q2"]["lst"]["median"] - x["profiles"]["Q0"]["lst"]["median"] for x in ms
                 if x["profiles"]["Q2"]["lst"]["median"] is not None and x["profiles"]["Q0"]["lst"]["median"] is not None])
            out[g][key] = row
    return out


# ======================================================================================================================
# Gerçek veri kabul kontrolleri

def acceptance_checks(run: CP01Run) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(tid: str, desc: str, expected: str, actual: Any, passed: bool | str | None, kind: str = "implementation") -> None:
        result = passed if isinstance(passed, str) else ("SKIPPED" if passed is None else ("PASS" if passed else "FAIL"))
        rows.append({"test_id": tid, "kind": kind, "description": desc, "expected": expected, "actual": actual,
                     "result": result})

    rec = run.inventory_ev["reconciliation"]
    add("INV-01", "inventory reconciliation against expected values", json.dumps(rec["expected"]),
        {"eligible": rec["eligible"], "by_spacecraft": rec["eligible_by_spacecraft"]},
        rec["matches_expected"] if not run.scene_limit else None, "data_reconciliation")
    conflicts = {p for c in run.inventory_ev["dedup"]["revision_conflicts"] for p in c["products"]}
    elig_obs = [r["observation_id"] for r in run.records if r["eligible"]]
    add("INV-02", "no observation counted twice; no processing revision silently chosen (conflicting revisions excluded)",
        "eligible observation ids unique; every conflicting revision excluded",
        {"revision_conflicts": len(run.inventory_ev["dedup"]["revision_conflicts"]), "conflicting_products": sorted(conflicts)},
        len(elig_obs) == len(set(elig_obs)) and not any(r["eligible"] for r in run.records if r["product_id"] in conflicts),
        "data_reconciliation")
    ms = list(run.scene_metrics.values())
    add("NUM-01", "nesting Q2 ⊆ Q1 ⊆ Q0 in every scene", "0 violations",
        sum(m["nesting_and_invariance"]["q1_not_in_q0"] + m["nesting_and_invariance"]["q2_not_in_q1"] for m in ms),
        all(m["nesting_and_invariance"]["q1_not_in_q0"] == 0 and m["nesting_and_invariance"]["q2_not_in_q1"] == 0 for m in ms))
    add("NUM-02", "common-support LST bitwise identical across profiles", "all scenes",
        sum(m["nesting_and_invariance"]["bitwise_identical_on_common_support"] for m in ms),
        all(m["nesting_and_invariance"]["bitwise_identical_on_common_support"] for m in ms))
    add("NUM-03", "reason totals reconcile with valid/invalid support", "all scenes",
        sum(all(m["reconciliation"].values()) for m in ms), all(all(m["reconciliation"].values()) for m in ms))
    add("GRID-01", "every eligible scene on the registered lattice (integer window, no resampling)", "all eligible",
        sum(1 for r in run.records if r["eligible"]), all(r["grid_window"]["aligned"] for r in run.records if r["eligible"]))
    add("GRID-02", "source CRS PROJ-equivalent to registered grid CRS", "all eligible",
        sum(1 for r in run.records if r["eligible"] and r["crs"]["equivalent_to_grid_crs"]),
        all(r["crs"]["equivalent_to_grid_crs"] for r in run.records if r["eligible"]))
    sup = run.support_summary["invariants"]
    add("SUP-01", "0 <= valid_count <= opportunity_count; fraction in [0, 1]", "true", sup, all(sup.values()))
    add("GATE-01", "CP01.scene_lst gate applied (ceiling, limitations) and status not above ceiling", "EXPERIMENTAL under gate",
        run.gate["ceiling"], all(r["acceptance_gate"]["ceiling"] == run.gate["ceiling"] for r in run.result_records))
    add("ACC-01", "derived access inherits the most restrictive input", run.derived["classification"],
        run.derived["classification"], ACCESS_RANK.get(run.derived["classification"], 1) >= ACCESS_RANK.get(run.access_class, 1))
    disp = sum(m["disputed_range"]["cells_otherwise_q0_eligible"] for m in ms)
    # protokol: sıfır olmayan sayı yöntem kabulünden önce SAHİP İNCELEMESİ ister → ayrı sonuç (geçti sayılmaz, uygulama
    # hatası da değildir); run_summary.review_required içinde öne çıkarılır
    d3 = ((run.cp01_decisions or {}).get("decisions") or {}).get("CP01-D3") or {}
    if run.mode == "production" and d3.get("status") == "ACCEPTED" and any("ST-RANGE-01" in x for x in d3.get("limitations", [])):
        disp_result: bool | str = True  # CP01-D3: sahip ST-RANGE-01 hücrelerini bayraklı sınırlılık olarak kabul etti
    else:
        disp_result = REVIEW_REQUIRED if disp else True
    add("DSP-01", "disputed ST DN (61441-65535) in otherwise-eligible cells (ST-RANGE-01)",
        "reported; owner review if > 0" if run.mode == "pilot" else "reported; flagged limitation per CP01-D3",
        disp, disp_result, "data_reconciliation")
    if run.mode == "production":
        held = sorted(r["product_id"] for r in run.records if held_out(r))
        outs = set(run.pilot_outputs)
        add("EXC-01", "owner exclusions enforced by exact identity; held-out products produce no outputs",
            "no held-out product in outputs", {"held_out": held}, not (set(held) & outs))
        need = {"lst_scene", "qa_scene", "q1_exclusion", "q2_exclusion", "acquisition_support"}
        elig = [r["product_id"] for r in run.records if r["eligible"]]
        ok = all(need <= {o["item"] for o in run.pilot_outputs.get(p, [])}
                 and all(o.get("sha256") for o in run.pilot_outputs.get(p, [])) for p in elig)
        add("OUT-01", "every eligible scene has LST, QA bitmask, internal Q1/Q2 masks and support polygon (SHA-256 recorded)",
            f"{len(elig)} scenes", len([p for p in elig if p in outs]), ok and set(elig) == outs)
        den = run.support_summary.get("denominators") or {}
        tot_o = sum(run.scene_metrics[p]["opportunity_cells"] for p in elig)
        tot_v = sum(run.scene_metrics[p]["profiles"]["Q0"]["valid_cells"] for p in elig)
        add("SUP-02", "archive-wide count denominators reconcile with per-scene metrics",
            {"total_opportunities": tot_o, "total_valid_q0": tot_v},
            {k: den.get(k) for k in ("total_opportunities", "total_valid_q0")},
            den.get("total_opportunities") == tot_o and den.get("total_valid_q0") == tot_v)
    return rows
