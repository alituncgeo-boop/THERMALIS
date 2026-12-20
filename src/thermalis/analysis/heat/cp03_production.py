"""CP03 — betimsel termal zaman serisi ÜRETİM yürütücüsü (CP03-PROD-AUTH-01; yayın yok, kayıt yok).

Hesap yolu pilotla AYNIDIR: :func:`cp03.run_pilot` karo karo çalışır ve her karonun ara sonuçlarını (dönemler,
aylık/yıllık önbellek, P90 tanısı) ``tile_sink`` ile bu modüle verir; toplayıcı sayımları ile yazılan rasterler aynı
dizilerden gelir. Girdi kapıları (G-IN-1…4), CP01-G1 kapı hücreleri, karo özetleri ve alan maskesi :func:`cp03.resolve_inputs`
ile doğrulanır. Eşikler YALNIZ ``cp03_protocol.json`` K03'ünden gelir; düşürülmez. Türdeşlik kanıtı daima boştur.

Ürünler (``cp03_production.json``): A1–A5 Q0 dönem medyanları, A6 aylık M(y,m) + tam yaz M(y) (kısmi yaz yalnız durum),
A7 eşlik katmanları (destek, neden kodu, rejim bileşimi, katkı veren yıllar), A8 Q1 duyarlılık dönemleri. Engelli:
anomali, eğilim, temporal P90 ürünü (yalnız ÖZEL TANI), Q2 dönemleri, CP03-D, birim istatistikleri, CP04.

Hücre–idari birim örtüşme ağırlıkları (CP03.unit altyapısı; birim istatistiği ÜRETİLMEZ): OD-2 yetkili işlemiyle
ızgara CRS'ine taşınan birim poligonu ile her hücrenin kesin düzlemsel kesişim alanı.

Rasterler kayıpsız DEFLATE COG (genel görünüm YOK → bilimsel değer/sayım yeniden örneklenmez); yazım geçici dosya +
``os.replace``. Üretim kipi temiz git çalışma ağacı ister (kapalı başarısızlık); commit manifest/özete yazılır.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from . import cp03 as C3
from . import cp03_temporal as T
from . import st_regime as R
from .contracts import (ResultSpec, code_fingerprint, environment_fingerprint, fingerprint, git_provenance,
                        result_record, sha256_file)

ANALYSIS_ID = "HEAT"
CHECKPOINT = "CP03"
RESOURCES = Path(__file__).resolve().parent / "resources"
PRODUCTION_FILE = RESOURCES / "cp03_production.json"
PROTOCOL_FILE = RESOURCES / "cp03_protocol.json"
RUN_INDEX_SCHEMA = "thermalis.analysis.heat.runs-index/1"
SUMMARY_SCHEMA = "thermalis.analysis.heat.cp03.run-summary/1"
MANIFEST_SCHEMA = "thermalis.analysis.heat.cp03.manifest/1"
RESULTS_SCHEMA = "thermalis.analysis.heat.results/1"
FINALIZATION_FILES = ("manifest.json", "run_summary.json")
RUN_ID_RE = re.compile(r"^cp03-\d{8}T\d{6}Z-[0-9a-f]{6}$")
F32_NODATA = float("nan")
U16_NODATA = 65535
SUPPORT_LAYERS = ("reason", "n_complete_seasons", "n_partial_seasons", "n_obs", "n_low_support_months",
                  "n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C", "n_obs_regime_unknown", "n_regimes",
                  "complete_years_bitmask")
P90_LAYERS = ("temporal_p90", "n_obs", "n_years", "max_year_share")
SUMMER_STATUS = {"none": 0, "partial": 1, "complete": 2}
DISPLAY_RANGE_C = (15.0, 55.0)
ALLOWED_RESULT_SUBTASKS = ("period_composite", "monthly_median", "annual_summer")
LIMITATIONS = [
    "descriptive and support-limited: K03_ELIGIBLE_DESCRIPTIVE means the K03 count is met, not a publication authorization",
    "spans processing regimes; cross-regime homogeneity is not demonstrated: no anomaly, trend or physical-change reading (OD-C3)",
    "retrieval uncertainty NOT_PROPAGATED; CP01 ST_QA references are carried and not merged with sampling variability",
    "Landsat TIRS is acquired at 100 m and distributed on the 30 m grid: 30 m cells are not independent thermal measurements",
    "no independent physical validation reference; values are mapped estimates",
    "candidate production result: scientific status EXPERIMENTAL until the owner records acceptance; publication NOT_AUTHORIZED",
]


class CP03ProductionError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def load_production() -> dict[str, Any]:
    return json.loads(PRODUCTION_FILE.read_text(encoding="utf-8"))


def default_out_root(analysis_root: Path, city_id: str) -> Path:
    return Path(analysis_root) / ANALYSIS_ID / city_id / CHECKPOINT / "runs"


# ======================================================================================================================
# Raster yazımı (şerit → geçici GTiff → kayıpsız COG)

def _gdal():
    from osgeo import gdal
    gdal.UseExceptions()
    return gdal


class BandWriter:
    """Çok bantlı ızgara rasteri; satır şeritleri halinde yazılır, ``close`` ile COG'a dönüştürülür."""

    def __init__(self, path: Path, grid: Any, *, dtype: Any, bands: Sequence[str], tags: Mapping[str, Any]):
        gdal = _gdal()
        self.dtype = np.dtype(dtype)
        types = {np.dtype(np.float32): gdal.GDT_Float32, np.dtype(np.uint16): gdal.GDT_UInt16}
        if self.dtype not in types:
            raise CP03ProductionError("unsupported_dtype", str(self.dtype))
        self.nodata = F32_NODATA if self.dtype == np.float32 else U16_NODATA
        self.path, self.bands = Path(path), list(bands)
        self.stage = self.path.with_name(self.path.name + ".stage.tif")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for p in (self.stage, self.path):
            if p.exists():
                raise CP03ProductionError("output_exists", p.name)
        pred = 3 if self.dtype == np.float32 else 2
        ds = gdal.GetDriverByName("GTiff").Create(
            str(self.stage), grid.width, grid.height, len(self.bands), types[self.dtype],
            options=["TILED=YES", "BLOCKXSIZE=256", "BLOCKYSIZE=256", "COMPRESS=DEFLATE", "ZLEVEL=1",
                     f"PREDICTOR={pred}", "INTERLEAVE=BAND", "BIGTIFF=YES", "SPARSE_OK=FALSE"])
        ds.SetGeoTransform(list(grid.geotransform))
        ds.SetProjection(grid.crs_wkt2)
        ds.SetMetadata({k: str(v) for k, v in sorted(tags.items())})
        for i, d in enumerate(self.bands, start=1):
            b = ds.GetRasterBand(i)
            b.SetNoDataValue(float(self.nodata))
            b.SetDescription(d)
        self.ds, self.width, self.rows_written = ds, grid.width, 0

    def write(self, row0: int, arrays: Sequence[np.ndarray]) -> None:
        if len(arrays) != len(self.bands):
            raise CP03ProductionError("band_count_mismatch", self.path.name)
        if row0 != self.rows_written:
            raise CP03ProductionError("non_sequential_strip", {"file": self.path.name, "row0": row0})
        h = None
        for i, a in enumerate(arrays, start=1):
            if a.dtype != self.dtype or a.ndim != 2 or a.shape[1] != self.width:
                raise CP03ProductionError("strip_shape_or_dtype", self.path.name)
            h = a.shape[0]
            self.ds.GetRasterBand(i).WriteArray(a, 0, row0)
        self.rows_written += int(h or 0)

    def close(self, height: int) -> None:
        gdal = _gdal()
        if self.rows_written != height:
            raise CP03ProductionError("raster_incomplete", {"file": self.path.name, "rows": self.rows_written})
        self.ds.FlushCache()
        self.ds = None
        tmp = self.path.with_name(self.path.name + ".tmp.tif")
        if tmp.exists():
            tmp.unlink()
        src = gdal.Open(str(self.stage))
        out = gdal.Translate(str(tmp), src, format="COG",
                             creationOptions=["COMPRESS=DEFLATE", "LEVEL=6", "PREDICTOR=YES", "OVERVIEWS=NONE",
                                              "BLOCKSIZE=256", "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"])
        if out is None:
            raise CP03ProductionError("cog_translate_failed", self.path.name)
        out = None
        src = None
        os.replace(tmp, self.path)
        self.stage.unlink()   # bu yürütmenin kendi ara dosyası


def cog_layout(path: Path) -> str | None:
    gdal = _gdal()
    info = gdal.Info(str(path), format="json")
    return ((info.get("metadata") or {}).get("IMAGE_STRUCTURE") or {}).get("LAYOUT")


def _scatter(n: int, cols: np.ndarray, vals: np.ndarray | None, fill: float, dtype: Any, width: int) -> np.ndarray:
    out = np.full(n, fill, dtype=dtype)
    if vals is not None and cols.size:
        out[cols] = vals
    return out.reshape(-1, width)


# ======================================================================================================================
# Hücre–birim örtüşme ağırlıkları

def cell_overlaps(geom: Any, grid: Any, *, shrink_margin_m: float = 0.5) -> dict[str, np.ndarray]:
    """Tek poligon (ızgara CRS'inde OGR geometrisi) için kesin örtüşme alanları.

    İç hücre: merkezi, yarım hücre köşegeninden (+ pay) daha fazla içeri çekilmiş poligonun içinde → tam hücre alanı.
    Sınır hücresi: ``ALL_TOUCHED`` adayları − iç hücreler → hücre poligonuyla kesin kesişim alanı (blok başına
    kırpılmış geometriyle). Sıfır alanlı adaylar atılır. Izgara dışı kalan alan ``outside_grid_m2`` olarak döner."""
    from osgeo import gdal, ogr
    gdal.UseExceptions(); ogr.UseExceptions()
    if geom is None or geom.IsEmpty():
        return {"row": np.empty(0, np.int32), "col": np.empty(0, np.int32), "area": np.empty(0, np.float64),
                "interior": np.empty(0, bool), "polygon_area_m2": 0.0, "outside_grid_m2": 0.0}
    if not geom.IsValid():
        geom = geom.MakeValid()
    cw, ch = float(grid.cell_width), abs(float(grid.cell_height))
    x0, y0 = float(grid.origin_x), float(grid.origin_y)
    cell_area = cw * ch
    minx, maxx, miny, maxy = geom.GetEnvelope()
    c0 = max(0, int(math.floor((minx - x0) / cw)))
    c1 = min(grid.width, int(math.ceil((maxx - x0) / cw)))
    r0 = max(0, int(math.floor((y0 - maxy) / ch)))
    r1 = min(grid.height, int(math.ceil((y0 - miny) / ch)))
    gridbox = ogr.CreateGeometryFromWkt(
        f"POLYGON(({x0} {y0},{x0 + grid.width * cw} {y0},{x0 + grid.width * cw} {y0 - grid.height * ch},"
        f"{x0} {y0 - grid.height * ch},{x0} {y0}))")
    poly_area = float(geom.GetArea())
    outside = poly_area - float(geom.Intersection(gridbox).GetArea())
    if c1 <= c0 or r1 <= r0:
        return {"row": np.empty(0, np.int32), "col": np.empty(0, np.int32), "area": np.empty(0, np.float64),
                "interior": np.empty(0, bool), "polygon_area_m2": poly_area, "outside_grid_m2": outside}
    w, h = c1 - c0, r1 - r0
    gt = (x0 + c0 * cw, cw, 0.0, y0 - r0 * ch, 0.0, -ch)

    def burn(g: Any, all_touched: bool) -> np.ndarray:
        mem = ogr.GetDriverByName("MEM").CreateDataSource("m")
        lay = mem.CreateLayer("l", None, ogr.wkbUnknown)
        f = ogr.Feature(lay.GetLayerDefn()); f.SetGeometry(g); lay.CreateFeature(f)
        r = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Byte)
        r.SetGeoTransform(gt)
        gdal.RasterizeLayer(r, [1], lay, burn_values=[1], options=["ALL_TOUCHED=TRUE"] if all_touched else [])
        return r.ReadAsArray() == 1

    cand = burn(geom, True)
    d = 0.5 * math.hypot(cw, ch) + float(shrink_margin_m)
    inner = geom.Buffer(-d, 16)
    interior = burn(inner, False) if (inner is not None and not inner.IsEmpty()) else np.zeros((h, w), bool)
    interior &= cand
    edge = cand & ~interior
    rows, cols, areas, inside = [], [], [], []
    ir, ic = np.nonzero(interior)
    rows.append(ir + r0); cols.append(ic + c0); areas.append(np.full(ir.size, cell_area)); inside.append(np.ones(ir.size, bool))
    er, ec = np.nonzero(edge)
    blk = 64
    keys = (er // blk) * ((w + blk - 1) // blk) + (ec // blk)
    order = np.argsort(keys, kind="stable")
    er, ec, keys = er[order], ec[order], keys[order]
    starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]]) if keys.size else np.empty(0, int)
    for si, s in enumerate(starts):
        e = starts[si + 1] if si + 1 < len(starts) else keys.size
        br, bc = int(er[s] // blk), int(ec[s] // blk)
        bx0 = gt[0] + bc * blk * cw
        by0 = gt[3] - br * blk * ch
        bw, bh = min(blk, w - bc * blk) * cw, min(blk, h - br * blk) * ch
        rect = ogr.CreateGeometryFromWkt(f"POLYGON(({bx0} {by0},{bx0 + bw} {by0},{bx0 + bw} {by0 - bh},{bx0} {by0 - bh},{bx0} {by0}))")
        part = geom.Intersection(rect)
        a = np.zeros(e - s)
        if part is not None and not part.IsEmpty():
            for k in range(s, e):
                cx, cy = gt[0] + ec[k] * cw, gt[3] - er[k] * ch
                cell = ogr.CreateGeometryFromWkt(f"POLYGON(({cx} {cy},{cx + cw} {cy},{cx + cw} {cy - ch},{cx} {cy - ch},{cx} {cy}))")
                a[k - s] = part.Intersection(cell).GetArea()
        keep = a > 0
        rows.append(er[s:e][keep] + r0); cols.append(ec[s:e][keep] + c0); areas.append(a[keep])
        inside.append(np.zeros(int(keep.sum()), bool))
    return {"row": np.concatenate(rows).astype(np.int32), "col": np.concatenate(cols).astype(np.int32),
            "area": np.concatenate(areas).astype(np.float64), "interior": np.concatenate(inside),
            "polygon_area_m2": poly_area, "outside_grid_m2": outside}


def unit_weights(spatial_reference: Path, grid: Any, *, pipeline: str, target_epsg: int, layer: str, key: str,
                 domain: np.ndarray | None = None, log: Callable[[str], None] = lambda m: None) -> dict[str, Any]:
    """Bir CP00 idari katmanı için tüm birimlerin ağırlık tablosu + birim başına kapanış özeti."""
    from osgeo import ogr, osr
    ogr.UseExceptions(); osr.UseExceptions()
    ds = ogr.Open(str(spatial_reference))
    lay = ds.GetLayerByName(layer)
    if lay is None:
        raise CP03ProductionError("unit_layer_missing", layer)
    dst = osr.SpatialReference(); dst.ImportFromEPSG(int(target_epsg)); dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    src = lay.GetSpatialRef().Clone(); src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    opt = osr.CoordinateTransformationOptions(); opt.SetOperation(pipeline)
    ct = osr.CoordinateTransformation(src, dst, opt)
    ids, rows, cols, areas, interior, units = [], [], [], [], [], []
    cell_area = abs(float(grid.cell_width) * float(grid.cell_height))
    seen: set[str] = set()
    n = lay.GetFeatureCount()
    for i, f in enumerate(lay):
        raw = f.GetField(key)
        uid = "" if raw is None else str(raw)
        if not uid.strip() or uid in seen:
            raise CP03ProductionError("unit_key_missing_or_duplicate", {"layer": layer, "key": uid})
        seen.add(uid)
        g = f.GetGeometryRef().Clone()
        g.Transform(ct)
        r = cell_overlaps(g, grid)
        s = float(r["area"].sum())
        rec = {"unit_id": uid, "polygon_area_m2": r["polygon_area_m2"], "weight_sum_m2": s,
               "outside_grid_m2": r["outside_grid_m2"], "n_cells": int(r["area"].size),
               "n_interior_cells": int(r["interior"].sum()),
               "closure_rel_error": (abs(s + r["outside_grid_m2"] - r["polygon_area_m2"]) / r["polygon_area_m2"])
               if r["polygon_area_m2"] > 0 else None,
               "max_cell_weight_m2": float(r["area"].max()) if r["area"].size else None}
        if domain is not None and r["area"].size:
            rec["cells_with_centre_in_domain"] = int(domain[r["row"], r["col"]].sum())
        units.append(rec)
        ids.append(np.full(r["area"].size, len(units) - 1, np.int32))
        rows.append(r["row"]); cols.append(r["col"]); areas.append(r["area"]); interior.append(r["interior"])
        if (i + 1) % 100 == 0:
            log(f"[CP03] unit weights {layer}: {i + 1}/{n}")
    uidx = np.concatenate(ids) if ids else np.empty(0, np.int32)
    row = np.concatenate(rows) if rows else np.empty(0, np.int32)
    col = np.concatenate(cols) if cols else np.empty(0, np.int32)
    area = np.concatenate(areas) if areas else np.empty(0, np.float64)
    inner = np.concatenate(interior) if interior else np.empty(0, bool)
    # hücre başına katman toplamı (birim örtüşmeleri dışında hücre alanını aşmamalı) ve alan kapsaması
    flat = row.astype(np.int64) * grid.width + col
    tot = np.bincount(flat, weights=area, minlength=grid.width * grid.height) if area.size else np.zeros(grid.width * grid.height)
    over = tot > cell_area * (1 + 1e-9)
    qa = {"rows": int(area.size), "units": len(units),
          "max_closure_rel_error": max((u["closure_rel_error"] or 0.0) for u in units) if units else None,
          "weights_positive": bool((area > 0).all()), "max_weight_m2": float(area.max()) if area.size else None,
          "max_weight_le_cell_area": bool(area.size == 0 or area.max() <= cell_area * (1 + 1e-9)),
          "cells_total_above_cell_area": int(over.sum()), "excess_area_m2": float((tot[over] - cell_area).sum()),
          "outside_grid_m2": float(sum(u["outside_grid_m2"] for u in units))}
    if domain is not None:
        dflat = domain.reshape(-1)
        qa["domain_cells_without_weight"] = int((dflat & (tot <= 0)).sum())
    return {"unit_ids": [u["unit_id"] for u in units], "unit_index": uidx, "row": row, "col": col, "area": area,
            "interior": inner, "units": units, "qa": qa}


def write_weights(path: Path, layer: str, w: Mapping[str, Any]) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    uid = pa.DictionaryArray.from_arrays(pa.array(np.asarray(w["unit_index"], np.int32), type=pa.int32()),
                                         pa.array(list(w["unit_ids"]), type=pa.string()))
    t = pa.table({"unit_id": uid,
                  "row": pa.array(w["row"], type=pa.int32()), "col": pa.array(w["col"], type=pa.int32()),
                  "overlap_m2": pa.array(w["area"], type=pa.float64()),
                  "cell_fully_inside": pa.array(w["interior"], type=pa.bool_())},
                 metadata={"thermalis.schema": json.dumps({"layer": layer, "key": "unit_id (CP00 analytical_id)",
                                                           "overlap_m2": "planar overlap area in the grid CRS (m2)",
                                                           "row_col": "registered grid cell indices"}),
                           "thermalis.status": "geometric infrastructure for CP03.unit; no unit statistic"})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    pq.write_table(t, str(tmp), compression="zstd")
    os.replace(tmp, path)


# ======================================================================================================================
# V01–V10 (pilot doğrulamasının aynısı; üretim toplayıcısına uygulanır)

def verify_accumulators(pilot: Mapping[str, Any], scene_quality: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    a = pilot["accumulators"]
    N = a["domain_cells"]
    checks: list[dict[str, Any]] = []

    def add(cid: str, desc: str, ok: bool, detail: Any) -> None:
        checks.append({"id": cid, "check": desc, "status": "PASS" if ok else "FAIL", "detail": detail})

    csvc = {(r["product_id"], r["profile"]): int(float(r["valid_cells"])) for r in scene_quality}
    sc = pilot["scene_valid_counts_full_grid"]
    mism = {q: [p for p, v in sc.items() if v[k] != csvc.get((p, q))] for q, k in (("Q0", "Q0_raw"), ("Q1", "Q1"), ("Q2", "Q2"))}
    add("V01", "per-scene Q0/Q1/Q2 valid cells (full grid, window reader) equal CP01 scene_quality.csv",
        not any(mism.values()), {**{q: len(v) for q, v in mism.items()}, "scenes": len(sc)})
    gate = {p: v["Q0_raw"] - v["Q0_after_gate"] for p, v in sc.items()}
    acc_ok = all(sc[p]["Q0_after_gate"] == pilot["accepted_reader_valid_counts"][p] for p in sc)
    g1 = pilot["cp01_g1"]
    add("V02", "window reader valid cells after CP01-G1 equal accepted raster reader valid cells (every scene); cells "
               "removed by the gate equal the record-based newly-excluded count",
        acc_ok and sum(gate.values()) == g1["newly_excluded_valid_cells"],
        {"window_removed": sum(gate.values()), "record_newly_excluded": g1["newly_excluded_valid_cells"]})
    add("V03", "CP01-G1 listed records come from SHA-bound gate records and reconcile (listed = newly excluded + already invalid)",
        g1["listed_cells"] == g1["newly_excluded_valid_cells"] + g1["listed_on_native_invalid"]
        and g1["source"].startswith("SHA-bound gate records"), g1)
    tiles = pilot["tiles_processed"]
    add("V04", "every tile of every scene matched the accepted reader digest",
        pilot["reader_verification"]["tile_digest_matches"] == tiles * pilot["scenes"],
        {"matches": pilot["reader_verification"]["tile_digest_matches"], "expected": tiles * pilot["scenes"]})
    q2_total = sum(v["Q2"] for v in sc.values())
    q2_csv = sum(n for (p, q), n in csvc.items() if q == "Q2")
    add("V05", "Q2 total valid cells equal CP01", q2_total == q2_csv, {"computed": q2_total, "cp01_csv": q2_csv})
    area = pilot["domain_area_m2"]
    add("V06", "domain area = domain cells x cell area", abs(area - N * pilot["cell_area_m2"]) < 1e-6,
        {"cells": N, "cell_area_m2": pilot["cell_area_m2"], "area_km2": area / 1e6})
    per = {}
    for q in C3.QUALITY_LEVELS:
        for pid, e in a["quality"][q]["periods"].items():
            per[f"{q}:{pid}"] = {"published": e["published"], "share": e["published"] / N if N else None,
                                 "reason_sum_equals_domain": sum(e["reason"]) == N,
                                 "max_complete": max((i for i, c in enumerate(e["n_complete_hist"]) if c), default=0),
                                 "n_regimes_published": {str(i): c for i, c in enumerate(e["n_regimes_published_hist"]) if c}}
    add("V07", "reason counts partition the domain for every period and quality level",
        all(v["reason_sum_equals_domain"] for v in per.values()), {})
    years_with_complete = sum(1 for d in a["quality"]["Q0"]["annual"].values() if d["complete"] > 0)
    mx = max(v["max_complete"] for k, v in per.items() if k.startswith("Q0:historical"))
    add("V08", "maximum complete summers per pixel (Q0, historical) does not exceed the years with any complete summer",
        mx <= years_with_complete, {"max": mx, "years_with_any_complete_summer": years_with_complete})
    regs = sorted({r for rs in pilot["regime_by_year"].values() for r in rs})
    defined = sorted(R.protocol()["st_regimes"]["definitions"])
    add("V09", "only defined ST regimes, no unknown", set(regs) <= set(defined) and not pilot["unknown_regime_products"],
        {"regimes": regs})
    v10 = regime_consistency(pilot)
    add("V10", "regime information of every published period value is valid (at least one defined regime, no unknown-regime "
               "observation), consistent with the source scenes of the period, and usage restrictions are preserved "
               "(no homogeneity evidence, so cross-regime anomaly/trend stay withheld); single- and multi-regime "
               "K03-eligible descriptive values are both valid", v10["ok"], v10)
    return {"all_pass": all(c["status"] == "PASS" for c in checks), "checks": checks, "periods": per}


def regime_consistency(pilot: Mapping[str, Any]) -> dict[str, Any]:
    """V10 (sahip kararı 2026-12-16): rejim bilgisinin geçerliliği, kaynakla tutarlılığı ve kullanım kısıtlarının korunması.

    Çok rejimlilik ZORUNLU DEĞİLDİR: K03'ü karşılayan tek rejimli betimsel değer geçerlidir; rejim bileşimi yalnız
    tanısal olarak raporlanır. Her nitelik düzeyi ve dönem için reddedilenler: rejimsiz yayımlanan değer, tanımlı rejim
    sayısını aşan rejim sayısı, histogram toplamı ≠ yayımlanan, ``unknown`` rejimden gözlem, dönemin kaynak sahnelerinde
    bulunmayan bir rejimden gözlem veya dönem kaynağındaki rejim sayısını aşan rejim sayısı, gözlemsiz yayımlanan
    değer. Kısıt: türdeşlik kanıtı boş olmalıdır (rejimler arası anomali/eğilim alıkonur); tanımsız rejim → ret."""
    defined = set(R.protocol()["st_regimes"]["definitions"])
    a = pilot["accumulators"]
    rby = {int(y): set(rs) for y, rs in (pilot.get("regime_by_year") or {}).items()}
    problems: list[str] = []
    composition: dict[str, Any] = {}
    undefined = sorted({r for rs in rby.values() for r in rs} - defined)
    if undefined or pilot.get("unknown_regime_products"):
        problems.append(f"source:undefined_or_unknown_regime:{undefined}")
    if pilot.get("homogeneity_evidence"):
        problems.append("restriction:homogeneity_evidence_present (cross-regime anomaly/trend would not stay withheld)")
    for q in C3.QUALITY_LEVELS:
        for pid, e in a["quality"][q]["periods"].items():
            key = f"{q}:{pid}"
            yrs = (pilot.get("periods") or {}).get(pid, {}).get("years")
            if not yrs:
                problems.append(f"{key}:period_years_missing")
                continue
            src = set().union(*[rby.get(y, set()) for y in range(int(yrs[0]), int(yrs[1]) + 1)])
            def _cnt(x: Any) -> int:
                # strict non-negative integer count; no truncation of floats, no bool, no NaN/inf
                if isinstance(x, bool) or not isinstance(x, (int, float, np.integer)):
                    raise ValueError("count_type")
                if isinstance(x, float) and not (math.isfinite(x) and x.is_integer()):
                    raise ValueError("count_value")
                if x < 0:
                    raise ValueError("negative")
                return int(x)

            try:
                raw_h, raw_o = e["n_regimes_published_hist"], e["regime_obs_published"]
                if not isinstance(raw_h, (list, tuple)) or not isinstance(raw_o, dict):
                    raise TypeError("shape")
                hist = [_cnt(x) for x in raw_h]
                obs = {str(r): _cnt(n) for r, n in raw_o.items()}
                pub = _cnt(e["published"])
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                problems.append(f"{key}:regime_info_malformed")
                continue
            if sum(hist) != pub:
                problems.append(f"{key}:regime_histogram_sum_differs_from_published")
            if hist and hist[0]:
                problems.append(f"{key}:published_without_regime")
            if any(hist[i] for i in range(len(defined) + 1, len(hist))):
                problems.append(f"{key}:more_regimes_than_defined")
            if any(hist[i] for i in range(len(src) + 1, len(hist))):
                problems.append(f"{key}:more_regimes_than_period_source")
            if obs.get(R.UNKNOWN, 0):
                problems.append(f"{key}:unknown_regime_observations_on_published")
            foreign = sorted(r for r, n in obs.items() if n and r != R.UNKNOWN and r not in src)
            if foreign:
                problems.append(f"{key}:observations_from_regime_absent_in_period_source:{foreign}")
            undeclared = sorted(r for r, n in obs.items() if n and r != R.UNKNOWN and r not in defined)
            if undeclared:
                problems.append(f"{key}:undeclared_regime_observations:{undeclared}")
            if pub and sum(n for r, n in obs.items() if r != R.UNKNOWN) < pub:
                problems.append(f"{key}:published_values_without_observations")
            obs_def = [n for r, n in obs.items() if r != R.UNKNOWN]
            caps = [n for n in obs_def if n > 0]
            degs = [(i, hist[i]) for i in range(len(hist) - 1, 0, -1) if hist[i]]
            total = sum(c for _, c in degs)
            pts = {min(n, total) for n in caps}
            cum = 0
            for _, c in degs:
                cum += c
                pts.add(cum)
            pts.add(total)
            # Gale-Ryser feasibility: the t most regime-rich cells need sum(degree) distinct (cell, regime)
            # assignments, and each regime supplies at most min(its observations, t) of them
            infeasible = sum(i * c for i, c in degs) < len(caps)   # every observed regime needs at least one histogram slot
            # K03 feasibility. Only regimes declared by the trusted protocol definitions are ever enumerated.
            # (a) a single-regime published cell needs min_complete_seasons complete summers from the years of ONE regime
            # (b) for every subset S of observed regimes whose distinct source years are fewer than the K03 count, each
            #     published cell needs a regime outside S, so S can fill at most (degree - 1) slots per cell, every
            #     regime in S needs a slot, and regimes outside S must supply at least `pub` observations
            mcs_raw = (pilot.get("periods") or {}).get(pid, {}).get("min_complete_seasons")
            mcs_v = int(mcs_raw) if (isinstance(mcs_raw, float) and math.isfinite(mcs_raw) and mcs_raw.is_integer()) else mcs_raw
            if mcs_raw is not None and (isinstance(mcs_v, bool) or not isinstance(mcs_v, int) or mcs_v < 1):
                problems.append(f"{key}:min_complete_seasons_malformed")
            if isinstance(mcs_v, int) and not isinstance(mcs_v, bool) and mcs_v >= 1 and pub:
                import itertools as _it
                yr_rng = range(int(yrs[0]), int(yrs[1]) + 1)
                obs_reg = sorted(r_ for r_, n_ in obs.items() if n_ > 0 and r_ != R.UNKNOWN and r_ in defined)
                yrs_by = {r_: sum(1 for y_ in yr_rng if r_ in rby.get(y_, set())) for r_ in obs_reg}
                # every published cell needs >= min_complete_seasons complete summers, each with one observation per season month
                if sum(n_ for r_, n_ in obs.items() if r_ != R.UNKNOWN) < pub * mcs_v * len(T.SEASON_MONTHS):
                    infeasible = True
                if len(hist) > 1 and hist[1] and not any(v_ >= mcs_v for v_ in yrs_by.values()):
                    infeasible = True
                # complete summers need three same-year observations from regimes present in that year. Group observed
                # regimes into components linked by shared source years; each component supplies at most
                # floor(sum(obs)/3) complete summers and at most (its years x published cells)
                comps: list[list[Any]] = []
                for y_ in yr_rng:
                    s_y = rby.get(y_, set()) & set(obs_reg)
                    if not s_y:
                        continue
                    hit = [c_ for c_ in comps if c_[0] & s_y]
                    comps = [c_ for c_ in comps if not (c_[0] & s_y)]
                    comps.append([set(s_y).union(*[c_[0] for c_ in hit]), 1 + sum(c_[1] for c_ in hit)])
                cap_sum = sum(min(c_[1] * pub, sum(obs[r_] for r_ in c_[0]) // len(T.SEASON_MONTHS)) for c_ in comps)
                if cap_sum < pub * mcs_v:
                    infeasible = True
                for sz in range(1, len(obs_reg) + 1):
                    for sub in _it.combinations(obs_reg, sz):
                        ss_ = set(sub)
                        union_y = sum(1 for y_ in yr_rng if rby.get(y_, set()) & ss_)
                        if union_y >= mcs_v:
                            continue
                        cap_s = sum(c_ * min(sz, d_ - 1) for d_, c_ in enumerate(hist) if d_ >= 1)
                        out_obs = sum(n_ for r_, n_ in obs.items() if r_ != R.UNKNOWN and r_ not in ss_)
                        # years outside the subset's source years carry no subset regime: every one of the (mcs - union_y)
                        # complete summers needed there takes one outside-subset observation per season month, per published cell
                        if cap_s < sz or out_obs < pub * (mcs_v - union_y) * len(T.SEASON_MONTHS):
                            infeasible = True
            for t in sorted(x for x in pts if 0 < x <= total):
                rem, lhs = t, 0
                for i, c in degs:
                    k = min(rem, c)
                    lhs += i * k
                    rem -= k
                    if rem == 0:
                        break
                if lhs > sum(min(n, t) for n in caps):
                    infeasible = True
                    break
            if infeasible:
                problems.append(f"{key}:regime_histogram_exceeds_observed_regimes")
            composition[key] = {"published": pub, "single_regime": hist[1] if len(hist) > 1 else 0,
                                "multi_regime": sum(hist[2:]), "source_regimes": sorted(src)}
    return {"ok": not problems, "problems": problems, "composition_diagnostic": composition,
            "rule": "multi-regime support is not required; composition is diagnostic only"}


def _finite_close(a: Any, b: Any) -> bool:
    """Kayan nokta karşılaştırması öncesi tür/sonluluk/dönüştürülebilirlik denetimi (R6 P2): bool, sayı olmayan, sonsuz,
    NaN veya float'a dönüştürülemeyen (ör. 10**400) değer eşleşme DEĞİLDİR; istisna fırlatılmaz."""
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return False
    try:
        fa, fb = float(a), float(b)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(fa) and math.isfinite(fb) and math.isclose(fa, fb, rel_tol=1e-12, abs_tol=1e-12)


def period_coverage(agg: Any, products: Any = None) -> dict[str, Any]:
    """Beklenen nitelik profilleri ve dönem anahtarları GÜVENİLİR protokolden türetilir (R6 P1): K03 dönemleri, duyarlılık
    dönemleri ve tam olarak bir hareketli referans (protokol uzunluğunda). Toplayıcıdaki her profil ve dönem kümesi buna
    birebir eşit olmalı; boş veya eksik küme reddedilir. Sıfır yayımlanan hücre geçerlidir (eksik dönem değildir).
    ``products`` (özet ürünleri) verilirse yayımlanan hücre sayıları toplayıcıyla aynı olmalıdır."""
    problems: list[str] = []
    k03 = R.protocol()["k03"]
    roll = int(k03["rolling_reference"]["length_years"])
    pers = agg.get("periods") if isinstance(agg, dict) else None
    acc = agg.get("accumulators") if isinstance(agg, dict) else None
    qual = acc.get("quality") if isinstance(acc, dict) else None
    if not isinstance(pers, dict) or not pers or not isinstance(qual, dict):
        return {"ok": False, "problems": ["period_or_quality_structure_missing"]}
    rolling = [m for m in (re.fullmatch(r"rolling_reference_(\d{4})_(\d{4})", str(k)) for k in pers) if m]
    if len(rolling) != 1 or int(rolling[0][2]) - int(rolling[0][1]) + 1 != roll:
        return {"ok": False, "problems": ["rolling_reference_period_invalid"]}
    want = T.period_definitions(k03, int(rolling[0][2]))
    if set(pers) != set(want):
        problems.append("period_keys_differ_from_protocol")
    for pid, d in want.items():
        got = pers.get(pid)
        if not isinstance(got, dict) or got.get("years") != list(d["years"]) \
                or type(got.get("min_complete_seasons")) is not int \
                or got.get("min_complete_seasons") != d["min_complete_seasons"]:
            problems.append(f"period_definition_differs:{pid}")
    if set(qual) != set(C3.QUALITY_LEVELS):
        problems.append("quality_profiles_differ_from_protocol")
    for q in C3.QUALITY_LEVELS:
        qp = qual.get(q).get("periods") if isinstance(qual.get(q), dict) else None
        if not isinstance(qp, dict) or set(qp) != set(want):
            problems.append(f"{q}:period_keys_differ_from_protocol")
            continue
        for pid in want:
            if not isinstance(qp[pid], dict) or "published" not in qp[pid]:
                problems.append(f"{q}:{pid}:period_entry_malformed")
    for p in products if isinstance(products, list) else []:
        try:
            if p["published_cells"] != qual[p["quality"]]["periods"][p["period"]]["published"]:
                problems.append(f"summary_published_cells_differ:{p['product']}")
            d_ = want[p["period"]]
            mcs_s = p["min_complete_seasons"]
            if type(mcs_s) is not int or mcs_s != d_["min_complete_seasons"]:
                problems.append(f"summary_min_complete_seasons_differs:{p['product']}")
            if p["years"] != list(d_["years"]):
                problems.append(f"summary_years_differ:{p['product']}")
        except (KeyError, TypeError, AttributeError):
            problems.append("summary_product_period_unresolvable")
    return {"ok": not problems, "problems": problems}


def compare_with_reference(prod: Mapping[str, Any], ref: Mapping[str, Any]) -> dict[str, Any]:
    """Üretim toplayıcısı ile kayıtlı pilotun (R3) toplu sayımları birebir aynı mı (kayan noktada göreli 1e-12)."""
    diffs: list[str] = []

    def cmp(a: Any, b: Any, path: str) -> None:
        if len(diffs) >= 50:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                if k not in a or k not in b:
                    diffs.append(f"{path}/{k}: key")
                else:
                    cmp(a[k], b[k], f"{path}/{k}")
        elif isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                diffs.append(f"{path}: length")
            else:
                for i, (x, y) in enumerate(zip(a, b)):
                    cmp(x, y, f"{path}[{i}]")
        elif isinstance(a, float) or isinstance(b, float):
            if not _finite_close(a, b):
                diffs.append(f"{path}: {a} != {b}")
        elif a != b:
            diffs.append(f"{path}: {a} != {b}")

    keys = ("accumulators", "scenes", "observations_after_same_date", "regime_scene_counts", "unknown_regime_products",
            "cp01_g1", "scene_valid_counts_full_grid", "accepted_reader_valid_counts", "tiles_processed", "periods",
            "domain_area_m2", "grid", "identities")
    for k in keys:
        cmp(prod.get(k), ref.get(k), k)
    return {"identical": not diffs, "compared_fields": list(keys), "differences": diffs}


# ======================================================================================================================
# Yürütme

class CP03ProductionRun:
    """A1–A8 üretimi + eşlik katmanları + örtüşme ağırlıkları + doğrulama. Yayın, kayıt ve sahip kabulü YOK."""

    def __init__(self, *, city_id: str, analysis_root: Path, out_root: Path | None = None,
                 reference_pilot: Path | None = None, log: Callable[[str], None] = print,
                 tile_rows: int = C3.TILE_ROWS, allow_dirty_tree: bool = False,
                 inputs_provider: Callable[[], dict[str, Any]] | None = None,
                 unit_source: Callable[[], dict[str, Any]] | None = None):
        self.city_id = city_id
        self.analysis_root = Path(analysis_root)
        self.out_root = Path(out_root) if out_root else default_out_root(self.analysis_root, city_id)
        self.reference_pilot = Path(reference_pilot) if reference_pilot else None
        self.log = log
        self.tile_rows = int(tile_rows)
        self.mode = "test" if (allow_dirty_tree or inputs_provider is not None or unit_source is not None) else "production"
        self.allow_dirty = bool(allow_dirty_tree)
        self.inputs_provider, self.unit_source = inputs_provider, unit_source
        self.run_id = f"cp03-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        self.work = self.out_root / f".partial-{self.run_id}"
        self.final = self.out_root / self.run_id
        self.timings: dict[str, float] = {}
        self.writers: dict[str, BandWriter] = {}
        self.outputs: dict[str, dict[str, Any]] = {}

    def _pinned_entry(self, cp: str) -> dict[str, Any]:
        """Kabul edilmiş kaydı yeniden çözer; ilk girdi çözümündeki kimlikle (entry_id + manifest SHA-256) eşleşmelidir."""
        e = C3._entry(self.analysis_root, self.city_id, cp)
        ent = e.get("entry") if isinstance(e, dict) else None
        want = (self.inp.get("identities") or {}).get(cp)
        if not isinstance(ent, dict) or not isinstance(want, dict) or not ent.get("entry_id") \
                or not ent.get("manifest_sha256") or ent.get("entry_id") != want.get("entry_id") \
                or ent.get("manifest_sha256") != want.get("manifest_sha256"):
            raise CP03ProductionError("input_identity_drift", cp)
        return e

    # ---------------------------------------------------------------------------------------------------------------
    def _index(self, state: str, info: dict[str, Any]) -> None:
        p = self.out_root / "runs_index.json"
        idx = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"schema": RUN_INDEX_SCHEMA, "runs": []}
        idx["runs"].append({"run_id": self.run_id, "state": state, "at": _now(), "mode": self.mode,
                            "error": info.get("error"), "detail": info.get("detail"), "resumable": False})
        write_json(p, idx)

    def execute(self) -> dict[str, Any]:
        self.git = git_provenance()
        if self.mode == "production" and (self.git.get("commit") is None or self.git.get("analysis_package_dirty") is not False):
            raise CP03ProductionError("production_requires_clean_git_tree", self.git)
        self.out_root.mkdir(parents=True, exist_ok=True)
        if self.work.exists() or self.final.exists():
            raise CP03ProductionError("run_dir_exists", self.run_id)
        self.work.mkdir()
        started = _now()
        try:
            for name, fn in (("S0_setup", self.stage_setup), ("S1_compute", self.stage_compute),
                             ("S2_unit_weights", self.stage_unit_weights), ("S3_records", self.stage_records),
                             ("S4_validation", self.stage_validation)):
                t0 = time.perf_counter()
                self.log(f"[CP03] {name} …")
                fn()
                self.timings[name] = round(time.perf_counter() - t0, 3)
            summary = self.stage_finalize(started)
            os.replace(self.work, self.final)
            self._index("completed", summary)
            return summary
        except BaseException as exc:
            code = getattr(exc, "code", type(exc).__name__)
            for w in self.writers.values():
                w.ds = None
            try:
                write_json(self.work / "state" / "failure.json", {"error": code, "detail": str(getattr(exc, "detail", "")),
                                                                  "at": _now(), "timings": self.timings})
            except OSError:
                pass
            self._index("failed", {"error": code, "detail": str(getattr(exc, "detail", ""))[:500]})
            raise

    # ---------------------------------------------------------------------------------------------------------------
    def stage_setup(self) -> None:
        from .acceptance import gates as acceptance_gates
        from .acceptance import load_owner_decisions
        from .dependencies import Graph, load_methodology

        self.protocol = R.protocol()
        self.k03 = self.protocol["k03"]
        if self.k03.get("automatic_threshold_lowering") is not False:
            raise CP03ProductionError("protocol_permits_threshold_lowering")
        self.production = load_production()
        self.inp = self.inputs_provider() if self.inputs_provider else C3.resolve_inputs(
            self.analysis_root, self.city_id, tile_rows=self.tile_rows, log=self.log)
        if self.inp["unknown_regime_products"]:
            raise CP03ProductionError("unknown_regime_in_production_inputs", self.inp["unknown_regime_products"])
        self.grid = self.inp["grid"]
        obs = self.inp["obs"]
        _, cobs = T.collapse_same_date(np.zeros((len(obs), 1)), obs)
        self.years = sorted({o["year"] for o in cobs})
        if len(self.years) > 15:
            raise CP03ProductionError("too_many_years_for_bitmask", len(self.years))
        self.base_year = self.years[0]
        self.latest = max(o["year"] for o in obs)
        self.defs = T.period_definitions(self.k03, self.latest)
        self.rolling_id = next(k for k, d in self.defs.items() if d.get("rolling"))
        self.month_keys = [(y, m) for y in self.years for m in T.SEASON_MONTHS]
        prod = self.production["products"]
        self.period_products: list[dict[str, Any]] = []
        for code in ("A1", "A2", "A3", "A4", "A5"):
            pid = self.rolling_id if prod[code]["period"] == "rolling_reference" else prod[code]["period"]
            self.period_products.append({"product": code, "quality": "Q0", "period": pid})
        for pid in prod["A8"]["periods"]:
            self.period_products.append({"product": "A8", "quality": "Q1", "period": pid})
        for p in self.period_products:
            if p["period"] not in self.defs:
                raise CP03ProductionError("period_not_in_protocol", p["period"])
        decisions = load_owner_decisions(self.city_id)
        g = acceptance_gates(Graph(load_methodology()), decisions, cross_crs_unresolved=True)
        self.gates = {n: g[n] for n in ("CP03.A_monthly", "CP03.B_annual_period", "CP03.unit")}
        self.cp01_scene_results = self._cp01_scene_results()
        self.cp00_results: dict[str, str] = {}
        if self.inputs_provider is None:
            e0 = self._pinned_entry("CP00")
            r0 = json.loads(C3._member(e0["run"], e0["manifest"], "evidence/results.json").read_text(encoding="utf-8"))["records"]
            self.cp00_results = {f"CP00.{x['identity']['subtask_id']}": x["result_id"] for x in r0}
        tags ={"THERMALIS_CHECKPOINT": CHECKPOINT, "THERMALIS_RUN_ID": self.run_id, "THERMALIS_GRID": self.grid.grid_id,
                "THERMALIS_PUBLICATION": "NOT_AUTHORIZED"}
        for p in self.period_products:
            base = f"period/{p['quality']}/{p['period']}"
            t = {**tags, "THERMALIS_PRODUCT": p["product"], "THERMALIS_QUALITY": p["quality"], "THERMALIS_PERIOD": p["period"]}
            self._writer(f"{base}.tif", np.float32, ["lst_period_median_degC"], {**t, "UNIT": "degC"})
            self._writer(f"{base}_support.tif", np.uint16, list(SUPPORT_LAYERS),
                         {**t, "UNIT": "count / code", "COMPLETE_YEARS_BITMASK_BIT0_YEAR": self.base_year,
                          "REASON_CODES": "0 published (K03 met), 1 complete summers below K03, 2 no complete summer"})
        mk = [f"{y}-{m:02d}" for y, m in self.month_keys]
        yk = [str(y) for y in self.years]
        a6 = {**tags, "THERMALIS_PRODUCT": "A6", "THERMALIS_QUALITY": "Q0"}
        self._writer("monthly/Q0/monthly_median.tif", np.float32, mk, {**a6, "UNIT": "degC"})
        self._writer("monthly/Q0/monthly_obs_count.tif", np.uint16, mk, {**a6, "UNIT": "count (same-date collapsed)"})
        self._writer("annual/Q0/complete_summer_median.tif", np.float32, yk, {**a6, "UNIT": "degC"})
        self._writer("annual/Q0/summer_status.tif", np.uint16, yk,
                     {**a6, "UNIT": "code", "CODES": "0 no valid summer month, 1 partial summer (support only, no value), 2 complete summer"})
        self._writer("diagnostics/temporal_p90_historical_Q0.tif", np.float32, list(P90_LAYERS),
                     {**tags, "THERMALIS_CLASS": "PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION", "UNIT": "degC / count / share",
                      "ESTIMAND": "observation-date weighted; not year-balanced (OD-C10 conditional, D6)"})
        write_json(self.work / "evidence" / "inputs.json", {
            "identities": self.inp["identities"], "scenes": len(obs), "regime_scene_counts": self.inp["regime_counts"],
            "unknown_regime_products": self.inp["unknown_regime_products"], "grid_id": self.grid.grid_id,
            "domain_cells": int(np.asarray(self.inp["domain"]).sum()), "tile_rows": self.tile_rows,
            "periods": {k: {**v, "years": list(v["years"])} for k, v in self.defs.items()},
            "cp01_scene_result_ids": len(self.cp01_scene_results["ids"]), "gates": self.gates})

    def _writer(self, rel: str, dtype: Any, bands: list[str], tags: dict[str, Any]) -> None:
        self.writers[rel] = BandWriter(self.work / rel, self.grid, dtype=dtype, bands=bands, tags=tags)

    def _cp01_scene_results(self) -> dict[str, Any]:
        if self.inputs_provider is not None:
            return {"ids": [], "access": "RESTRICTED"}
        e = self._pinned_entry("CP01")
        recs = json.loads(C3._member(e["run"], e["manifest"], "evidence/results.json").read_text(encoding="utf-8"))["records"]
        want = {o["product_id"] for o in self.inp["obs"]}
        ids, access, covered = [], set(), []
        for r in recs:
            if r["identity"]["subtask_id"] != "scene_lst":
                continue
            pid = next((o.get("product_id") for o in r["outputs"] if o.get("item") == "lst_scene"), None)
            if pid in want:
                ids.append(r["result_id"])
                covered.append(pid)
                access.add((r.get("derived_access") or {}).get("classification") or "UNKNOWN")
        if len(ids) != len(want) or len(covered) != len(set(covered)) or set(covered) != want:
            raise CP03ProductionError("cp01_scene_results_incomplete", {"found": len(ids), "expected": len(want)})
        from .cp00 import ACCESS_RANK
        return {"ids": sorted(ids), "access": max(access, key=lambda c: ACCESS_RANK.get(c, 1))}

    # ---------------------------------------------------------------------------------------------------------------
    def _sink(self, t: dict[str, Any]) -> None:
        W = self.grid.width
        r0, h, cols = int(t["r0"]), int(t["h"]), np.asarray(t["cols"])
        n = h * W
        per, caches, p90 = t["periods"], t["caches"], t["p90"]
        f32 = lambda v: _scatter(n, cols, None if v is None else np.asarray(v, np.float32), F32_NODATA, np.float32, W)  # noqa: E731

        def u16(v: Any) -> np.ndarray:
            if v is None:
                return _scatter(n, cols, None, U16_NODATA, np.uint16, W)
            a = np.asarray(v)
            if a.size and (int(a.max()) >= U16_NODATA or int(a.min()) < 0):
                raise CP03ProductionError("support_value_collides_with_nodata")
            return _scatter(n, cols, a.astype(np.uint16), U16_NODATA, np.uint16, W)

        for p in self.period_products:
            base = f"period/{p['quality']}/{p['period']}"
            if per is None:
                self.writers[f"{base}.tif"].write(r0, [f32(None)])
                self.writers[f"{base}_support.tif"].write(r0, [u16(None)] * len(SUPPORT_LAYERS))
                continue
            r = per[p["quality"]][p["period"]]
            ss = caches[p["quality"]]["ss"]
            a, b = r["definition"]["years"]
            bits = np.zeros(cols.size, np.int64)
            for y in sorted(ss):
                if a <= y <= b:
                    bits |= np.asarray(ss[y]["complete"], bool).astype(np.int64) << (y - self.base_year)
            sup = r["support"]
            layers = {"reason": r["reason"], "n_regimes": r["n_regimes"], "complete_years_bitmask": bits,
                      **{k: sup[k] for k in SUPPORT_LAYERS if k in sup}}
            self.writers[f"{base}.tif"].write(r0, [f32(r["value"])])
            self.writers[f"{base}_support.tif"].write(r0, [u16(layers[k]) for k in SUPPORT_LAYERS])
        if per is None:
            for rel, nb in (("monthly/Q0/monthly_median.tif", len(self.month_keys)), ("annual/Q0/complete_summer_median.tif", len(self.years)),
                            ("diagnostics/temporal_p90_historical_Q0.tif", len(P90_LAYERS))):
                self.writers[rel].write(r0, [f32(None)] * nb)
            for rel, nb in (("monthly/Q0/monthly_obs_count.tif", len(self.month_keys)), ("annual/Q0/summer_status.tif", len(self.years))):
                self.writers[rel].write(r0, [u16(None)] * nb)
            return
        mm, ss = caches["Q0"]["mm"], caches["Q0"]["ss"]
        if set(mm) != set(self.month_keys) or set(ss) != set(self.years):
            raise CP03ProductionError("tile_month_or_year_keys_differ")
        self.writers["monthly/Q0/monthly_median.tif"].write(r0, [f32(mm[k]["median"]) for k in self.month_keys])
        self.writers["monthly/Q0/monthly_obs_count.tif"].write(r0, [u16(mm[k]["count"]) for k in self.month_keys])
        self.writers["annual/Q0/complete_summer_median.tif"].write(r0, [f32(ss[y]["value"]) for y in self.years])
        self.writers["annual/Q0/summer_status.tif"].write(
            r0, [u16(np.where(ss[y]["complete"], SUMMER_STATUS["complete"],
                              np.where(ss[y]["partial"], SUMMER_STATUS["partial"], SUMMER_STATUS["none"])))
                 for y in self.years])
        self.writers["diagnostics/temporal_p90_historical_Q0.tif"].write(
            r0, [f32(p90["value"]), f32(p90["n_obs"]), f32(p90["n_years"]), f32(p90["max_year_share"])])

    def stage_compute(self) -> None:
        pilot = C3.run_pilot(self.inp, tile_rows=self.tile_rows, log=self.log, tile_sink=self._sink)
        self.pilot = pilot
        write_json(self.work / "evidence" / "aggregate_counts.json", pilot)
        for rel, w in self.writers.items():
            self.log(f"[CP03] COG {rel}")
            w.close(self.grid.height)
            p = self.work / rel
            self.outputs[rel] = {"path": rel, "bands": w.bands, "dtype": str(w.dtype),
                                 "nodata": "NaN" if w.dtype == np.float32 else U16_NODATA,
                                 "sha256": sha256_file(p), "bytes": p.stat().st_size}

    # ---------------------------------------------------------------------------------------------------------------
    def stage_unit_weights(self) -> None:
        cfg = self.production["unit_weights"]
        if self.unit_source is not None:
            if self.mode == "production" and self.inputs_provider is None:
                raise CP03ProductionError("unit_source_requires_test_mode")
            src = self.unit_source()
        else:
            from . import domain as D
            from .acceptance import load_owner_decisions
            from .cp00 import load_city
            cp00 = self._pinned_entry("CP00")
            od2 = (load_owner_decisions(self.city_id).get("decisions") or {}).get("OD-2") or {}
            src = {"path": C3._member(cp00["run"], cp00["manifest"], "spatial_reference.gpkg"),
                   "pipeline": D.authorized_pipeline(od2),
                   "epsg": int(load_city(self.city_id)["cp01"]["native_crs_epsg"]), "od2_sha256": fingerprint(od2)}
        ev: dict[str, Any] = {"rule": cfg["rule"], "domain": cfg["domain"], "status": cfg["status"],
                              "operation": "OD-2 authorized_operation.proj_pipeline",
                              "od2_sha256": src.get("od2_sha256"), "layers": {}}
        for layer in cfg["layers"]:
            w = unit_weights(src["path"], self.grid, pipeline=src["pipeline"], target_epsg=src["epsg"], layer=layer,
                             key=cfg["key"], domain=np.asarray(self.inp["domain"], bool), log=self.log)
            rel = f"unit_weights/{layer}.parquet"
            write_weights(self.work / rel, layer, w)
            ev["layers"][layer] = {"file": rel, "qa": w["qa"], "units": w["units"]}
            self.outputs[rel] = {"path": rel, "sha256": sha256_file(self.work / rel), "bytes": (self.work / rel).stat().st_size}
        self.weights_ev = ev
        write_json(self.work / "evidence" / "unit_weights.json", ev)

    # ---------------------------------------------------------------------------------------------------------------
    def _input_binding(self) -> dict[str, Any]:
        """Sonuç kimliğine bağlanan kabul edilmiş girdi kanıtı (CP03-PROD-AUTH-01 D2 P1).

        Kabul edilmiş CP00/CP01 kayıt kimlikleri (giriş + manifest SHA-256), CP00 sonuç kimlikleri, hesapta kullanılan
        alan maskesinin parmak izi ve CP01-G1 kapı kayıtlarından listelenen hücrelerin parmak izi. Bunlardan herhangi
        biri değişirse CP03 sonuç kimliği değişir; aynı girdiler aynı kimliği verir."""
        dom = np.ascontiguousarray(np.asarray(self.inp["domain"], dtype=bool))
        gate = {str(p): np.asarray(v, dtype=np.int64).reshape(-1, 2).tolist()
                for p, v in sorted(self.inp["gate_cells"].items())}
        ids = self.inp["identities"]
        return {"accepted_entries": {cp: {"entry_id": ids[cp]["entry_id"], "manifest_sha256": ids[cp]["manifest_sha256"]}
                                     for cp in ("CP00", "CP01")},
                "cp00_result_ids": dict(sorted(self.cp00_results.items())),
                "domain_mask_sha256": fingerprint({"shape": list(dom.shape),
                                                   "packed": np.packbits(dom.reshape(-1)).tobytes().hex()}),
                "cp01_g1_listed_cells_sha256": fingerprint(gate)}

    def _spec(self, subtask: str, metric: str, params: dict[str, Any], temporal: dict[str, Any]) -> ResultSpec:
        binding = self._input_binding()
        return ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=CHECKPOINT, subtask_id=subtask, metric_id=metric,
                          city_id=self.city_id, quantity="land_surface_temperature", unit="degC",
                          spatial_support="landsat_30m_delivered_grid_cell (nominal TIRS support ~100 m)",
                          evidence_kind="derived",
                          upstream_result_ids=tuple(self.cp01_scene_results["ids"]) + tuple(binding["cp00_result_ids"].values()),
                          method={"protocol_sha256": sha256_file(PROTOCOL_FILE), "production_sha256": sha256_file(PRODUCTION_FILE),
                                  "homogeneity_evidence": {}, "accepted_inputs": binding},
                          parameters=params, grid_ref=self.grid.grid_id, crs_ref=self.grid.crs_ref, temporal=temporal,
                          code=self.code, environment=self.env)

    def _restrictions(self, regimes: list[str]) -> dict[str, Any]:
        return {"support_limited": True, "domain_wide_estimate_permitted": False, "regimes_present": regimes,
                "homogeneity_evidence": {}, "cross_regime_comparison_permitted": False if len(regimes) > 1 else None,
                "anomaly_permitted": False, "trend_permitted": False, "physical_change_inference_permitted": False,
                "within_period_descriptive_use": "PERMITTED_ON_PUBLISHED_SUPPORT_ONLY",
                "physical_validation": "NOT_ESTABLISHED (no independent reference)", "publication": "NOT_AUTHORIZED"}

    def stage_records(self) -> None:
        from .cp00 import derived_access
        self.code, self.env = code_fingerprint(), environment_fingerprint()
        cp00 = self.inp["identities"]["CP00"]["entry_id"]
        da = derived_access({"upstream:CP01.scene_lst": self.cp01_scene_results["access"], f"upstream:{cp00}": "RESTRICTED"})
        acc = self.pilot["accumulators"]
        N = acc["domain_cells"]
        regs = sorted(k for k, v in self.inp["regime_counts"].items() if v)
        recs = []

        def out(rel: str, item: str, **kw: Any) -> dict[str, Any]:
            o = self.outputs[rel]
            d = {"item": item, "path": rel, "kind": "raster", "sha256": o["sha256"], "bytes": o["bytes"], "nodata": o["nodata"], **kw}
            if len(o["bands"]) > 1:
                d["layers"] = list(o["bands"])
            else:
                d["band"] = 1
            return d

        for p in self.period_products:
            q, pid = p["quality"], p["period"]
            d = self.defs[pid]
            e = acc["quality"][q]["periods"][pid]
            base = f"period/{q}/{pid}"
            spec = self._spec("period_composite", f"lst_{q.lower()}_complete_summer_period_median",
                              {"product": p["product"], "quality": q, "period": pid,
                               "min_complete_seasons": d["min_complete_seasons"]},
                              {"years": list(d["years"]), "season_months": list(T.SEASON_MONTHS)})
            lims = LIMITATIONS + (["Q1 sensitivity product with a distinct identity; Q0 is the primary profile"] if q == "Q1" else [])
            if pid == "fixed_reference":
                lims = lims + ["fixed reference years come from the protocol and are immutable (OD-C4)"]
            rr = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL",
                               outputs=[out(f"{base}.tif", "period_value", quantity="land_surface_temperature", unit="degC",
                                            period=pid, quality=q),
                                        out(f"{base}_support.tif", "period_support", unit="count / code", period=pid, quality=q)],
                               coverage={"domain_cells": N, "published_domain_cells": e["published"],
                                         "published_share_of_domain": e["published"] / N if N else None,
                                         "status_label": "K03_ELIGIBLE_DESCRIPTIVE"},
                               limitations=lims, license_note="USGS Landsat Collection 2 (public domain); derived access per CP00 policy",
                               gate=self.gates["CP03.B_annual_period"])
            rr["derived_access"] = da
            rr["downstream_restrictions"] = self._restrictions(regs)
            recs.append(rr)
        months = [f"{y}-{m:02d}" for y, m in self.month_keys]
        spec = self._spec("monthly_median", "lst_q0_monthly_median", {"product": "A6", "quality": "Q0"},
                          {"months": months, "season_months": list(T.SEASON_MONTHS)})
        rr = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL",
                           outputs=[out("monthly/Q0/monthly_median.tif", "monthly_median", unit="degC"),
                                    out("monthly/Q0/monthly_obs_count.tif", "monthly_support", unit="count")],
                           coverage={"domain_cells": N, "valid_cells_by_month": {k: v["valid"] for k, v in acc["quality"]["Q0"]["monthly"].items()}},
                           limitations=LIMITATIONS + ["a month with one valid observation is low support (count = 1)"],
                           license_note="USGS Landsat Collection 2 (public domain); derived access per CP00 policy",
                           gate=self.gates["CP03.A_monthly"])
        rr["derived_access"], rr["downstream_restrictions"] = da, self._restrictions(regs)
        recs.append(rr)
        spec = self._spec("annual_summer", "lst_q0_complete_summer_median", {"product": "A6", "quality": "Q0"},
                          {"years": [self.years[0], self.years[-1]], "season_months": list(T.SEASON_MONTHS)})
        rr = result_record(spec, run_id=self.run_id, status="EXPERIMENTAL",
                           outputs=[out("annual/Q0/complete_summer_median.tif", "complete_summer_median", unit="degC"),
                                    out("annual/Q0/summer_status.tif", "summer_status", unit="code")],
                           coverage={"domain_cells": N, "by_year": acc["quality"]["Q0"]["annual"]},
                           limitations=LIMITATIONS + ["partial summers are support status only and never carry a full-season value"],
                           license_note="USGS Landsat Collection 2 (public domain); derived access per CP00 policy",
                           gate=self.gates["CP03.B_annual_period"])
        rr["derived_access"], rr["downstream_restrictions"] = da, self._restrictions(regs)
        recs.append(rr)
        self.result_records = recs
        self.derived = da
        write_json(self.work / "evidence" / "results.json", {"schema": RESULTS_SCHEMA, "records": recs})

    # ---------------------------------------------------------------------------------------------------------------
    def _read_band(self, rel: str, band: int) -> np.ndarray:
        gdal = _gdal()
        ds = gdal.Open(str(self.work / rel))
        try:
            return ds.GetRasterBand(band).ReadAsArray()
        finally:
            ds = None

    def readback_checks(self) -> list[dict[str, Any]]:
        gdal = _gdal()
        from osgeo import osr
        acc = self.pilot["accumulators"]
        dom = np.asarray(self.inp["domain"], bool)
        out: list[dict[str, Any]] = []

        def add(tid: str, desc: str, ok: bool, detail: Any) -> None:
            out.append({"test_id": tid, "description": desc, "result": "PASS" if ok else "FAIL", "actual": detail})

        gs = osr.SpatialReference(); gs.ImportFromWkt(self.grid.crs_wkt2)
        geo_bad, cog_bad = [], []
        for rel in self.outputs:
            if not rel.endswith(".tif"):
                continue
            ds = gdal.Open(str(self.work / rel))
            s = osr.SpatialReference(); s.ImportFromWkt(ds.GetProjection())
            if (ds.RasterXSize, ds.RasterYSize) != (self.grid.width, self.grid.height) or \
                    [float(v) for v in ds.GetGeoTransform()] != [float(v) for v in self.grid.geotransform] or not s.IsSame(gs):
                geo_bad.append(rel)
            want_nan = self.outputs[rel].get("nodata") == "NaN"
            for b in range(1, ds.RasterCount + 1):
                band = ds.GetRasterBand(b)
                nd = band.GetNoDataValue()
                ok_nd = nd is not None and (math.isnan(nd) if want_nan else (not math.isnan(nd) and nd == U16_NODATA))
                if not ok_nd:
                    geo_bad.append(f"{rel}:nodata:band{b}")
                    break
            ovr = any(ds.GetRasterBand(b).GetOverviewCount() for b in range(1, ds.RasterCount + 1))
            ds = None
            if cog_layout(self.work / rel) != "COG" or ovr:
                cog_bad.append(rel)
        add("R01", "every output raster is on the registered grid (size, geotransform, CRS) with declared NoData", not geo_bad, geo_bad)
        add("R02", "every output raster is a lossless COG without overviews", not cog_bad, cog_bad)
        bad: list[str] = []
        ranges: dict[str, Any] = {}
        lo, hi = DISPLAY_RANGE_C
        for p in self.period_products:
            q, pid = p["quality"], p["period"]
            e = acc["quality"][q]["periods"][pid]
            v = self._read_band(f"period/{q}/{pid}.tif", 1)
            fin = ~np.isnan(v)          # +/-inf is not NoData: it stays "valid" here and is rejected explicitly
            if np.isinf(v).any():
                bad.append(f"{q}:{pid}:value_not_finite")
            reason = self._read_band(f"period/{q}/{pid}_support.tif", SUPPORT_LAYERS.index("reason") + 1)
            ncs = self._read_band(f"period/{q}/{pid}_support.tif", SUPPORT_LAYERS.index("n_complete_seasons") + 1)
            rh = np.bincount(reason[dom], minlength=3)[:3].tolist()
            nh = np.bincount(np.minimum(ncs[dom], 31), minlength=32).tolist()
            if int(fin.sum()) != e["published"] or (fin & ~dom).any() or not np.array_equal(fin[dom], reason[dom] == 0):
                bad.append(f"{q}:{pid}:value")
            mn = int(self.defs[pid]["min_complete_seasons"])
            nd_ = ncs[dom].astype(np.int64)
            want_r = np.where(nd_ >= mn, 0, np.where(nd_ > 0, 1, 2))
            if not np.array_equal(reason[dom].astype(np.int64), want_r) or not np.array_equal(fin[dom], nd_ >= mn):
                bad.append(f"{q}:{pid}:k03_threshold")
            if rh != list(e["reason"]) or nh != list(e["n_complete_hist"]) or (reason[~dom] != U16_NODATA).any() \
                    or (reason[dom] == U16_NODATA).any():
                bad.append(f"{q}:{pid}:support")
            for k, name in enumerate(SUPPORT_LAYERS, start=1):
                sb = self._read_band(f"period/{q}/{pid}_support.tif", k)
                if (sb[~dom] != U16_NODATA).any() or (sb[dom] == U16_NODATA).any():
                    bad.append(f"{q}:{pid}:support:{name}")
            if (self._read_band(f"period/{q}/{pid}_support.tif", SUPPORT_LAYERS.index("n_obs_regime_unknown") + 1)[fin & dom] != 0).any():
                bad.append(f"{q}:{pid}:regime_unknown_observations")
            sup_rel = f"period/{q}/{pid}_support.tif"
            bm = self._read_band(sup_rel, SUPPORT_LAYERS.index("complete_years_bitmask") + 1).astype(np.int64)
            ya, yb = int(self.defs[pid]["years"][0]), int(self.defs[pid]["years"][1])
            allowed = sum(1 << (y_ - self.base_year) for y_ in self.years if ya <= y_ <= yb)
            pcnt = np.array([bin(int(x)).count("1") for x in bm[dom]], np.int64)
            bm_bad = bool((bm[dom] & ~np.int64(allowed)).any()) or not np.array_equal(pcnt, ncs[dom].astype(np.int64))
            if q == "Q0" and not bm_bad:
                want_bm = np.zeros(bm.shape, np.int64)
                for y_ in self.years:
                    if ya <= y_ <= yb:
                        stt = self._read_band("annual/Q0/summer_status.tif", self.years.index(y_) + 1)
                        want_bm |= (stt == SUMMER_STATUS["complete"]).astype(np.int64) << (y_ - self.base_year)
                bm_bad = not np.array_equal(bm[dom], want_bm[dom])
            if bm_bad:
                bad.append(f"{q}:{pid}:bitmask")
            rb = {nm: self._read_band(sup_rel, SUPPORT_LAYERS.index(f"n_obs_regime_{nm}") + 1).astype(np.int64)
                  for nm in ("A", "B", "C", "unknown")}
            nob = self._read_band(sup_rel, SUPPORT_LAYERS.index("n_obs") + 1).astype(np.int64)
            pm0 = fin & dom
            if (nob[pm0] < ncs[pm0].astype(np.int64) * len(T.SEASON_MONTHS)).any():
                bad.append(f"{q}:{pid}:observations_below_complete_summers")
            try:
                want_o = {str(k_): int(v_) for k_, v_ in e["regime_obs_published"].items()}
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                want_o = None
            caps_r = {nm: sum(1 for o_ in self.inp["obs"] if o_.get("regime") == nm
                              and int(self.defs[pid]["years"][0]) <= int(o_["year"]) <= int(self.defs[pid]["years"][1]))
                      for nm in ("A", "B", "C")}
            if want_o is None or (sum(rb.values())[pm0] != nob[pm0]).any() \
                    or any(int(rb[nm][pm0].sum()) != want_o.get(nm, 0) for nm in rb) \
                    or any(int(rb[nm][pm0].max(initial=0)) > caps_r[nm] for nm in caps_r):
                bad.append(f"{q}:{pid}:regime_observations")
            pm = fin & dom
            seen_n = sum((self._read_band(f"period/{q}/{pid}_support.tif", SUPPORT_LAYERS.index(nm) + 1) > 0).astype(np.int64)
                         for nm in ("n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C"))
            nrg = self._read_band(f"period/{q}/{pid}_support.tif", SUPPORT_LAYERS.index("n_regimes") + 1).astype(np.int64)
            got_h = np.bincount(np.minimum(nrg[pm], 64), minlength=65).tolist()
            want_h = [int(x) for x in e["n_regimes_published_hist"]]
            want_h = want_h + [0] * max(0, len(got_h) - len(want_h))
            got_h = got_h + [0] * max(0, len(want_h) - len(got_h))
            if (nrg[pm] != seen_n[pm]).any() or (nrg[pm] == 0).any() or got_h != want_h:
                bad.append(f"{q}:{pid}:n_regimes")
            vv = v[fin & np.isfinite(v)]
            ranges[f"{q}:{pid}"] = {"min": float(vv.min()) if vv.size else None, "max": float(vv.max()) if vv.size else None,
                                     "below_display_min": int((vv < lo).sum()), "above_display_max": int((vv > hi).sum()),
                                     "valid_cells": int(vv.size)}
        mon = acc["quality"]["Q0"]["monthly"]
        for i, (y, m) in enumerate(self.month_keys, start=1):
            k = f"{y}-{m:02d}"
            v = self._read_band("monthly/Q0/monthly_median.tif", i)
            c = self._read_band("monthly/Q0/monthly_obs_count.tif", i)
            nn = ~np.isnan(v)
            if np.isinf(v).any() or int(nn.sum()) != mon[k]["valid"] or int((c[dom] == 1).sum()) != mon[k]["low_support"] \
                    or not np.array_equal(nn[dom], c[dom] > 0) or (nn & ~dom).any() \
                    or (c[~dom] != U16_NODATA).any() or (c[dom] == U16_NODATA).any():
                bad.append(f"monthly:{k}")
        ann = acc["quality"]["Q0"]["annual"]
        for i, y in enumerate(self.years, start=1):
            v = self._read_band("annual/Q0/complete_summer_median.tif", i)
            s = self._read_band("annual/Q0/summer_status.tif", i)
            nn = ~np.isnan(v)
            if np.isinf(v).any() or int((s[dom] == 2).sum()) != ann[str(y)]["complete"] \
                    or int((s[dom] == 1).sum()) != ann[str(y)]["partial"] \
                    or not np.array_equal(nn, s == 2) or (s[~dom] != U16_NODATA).any() \
                    or (s[dom] == U16_NODATA).any():
                bad.append(f"annual:{y}")
        p90_bad = False
        for b_ in range(1, len(P90_LAYERS) + 1):
            pb = self._read_band("diagnostics/temporal_p90_historical_Q0.tif", b_)
            # outside the domain every band must be NaN NoData (+/-inf is not NoData); no infinite value anywhere
            if (~np.isnan(pb[~dom])).any() or np.isinf(pb).any():
                p90_bad = True
        p90 = self._read_band("diagnostics/temporal_p90_historical_Q0.tif", 1)
        if int(np.isfinite(p90).sum()) != acc["temporal_p90_historical_Q0"]["eligible"]:
            bad.append("diagnostic:temporal_p90")
        if p90_bad:
            bad.append("diagnostic:temporal_p90_masking")
        add("R03", "raster read-back equals the aggregate counts (published cells, reason and complete-season histograms, "
                   "monthly valid/low-support, annual complete/partial, P90 eligibility); NoData exactly outside the domain",
            not bad, bad)
        self.value_ranges = ranges
        return out

    def stage_validation(self) -> None:
        checks: list[dict[str, Any]] = []

        def add(tid: str, desc: str, expected: Any, actual: Any, ok: bool | str) -> None:
            checks.append({"test_id": tid, "description": desc, "expected": expected, "actual": actual,
                           "result": ok if isinstance(ok, str) else ("PASS" if ok else "FAIL")})

        inp, pil = self.inp, self.pilot
        add("P01", "inputs: accepted CP01/CP00 entries (G-IN-1/2), gate records (G-IN-3), every scene labelled with a defined regime (G-IN-4)",
            "no unknown regime", {"scenes": len(inp["obs"]), "regimes": inp["regime_counts"], "unknown": inp["unknown_regime_products"]},
            not inp["unknown_regime_products"] and sum(inp["regime_counts"].values()) == len(inp["obs"]))
        tiles = pil["tiles_processed"]
        add("P02", "every tile of every scene matched the accepted reader digest", tiles * pil["scenes"],
            pil["reader_verification"]["tile_digest_matches"], pil["reader_verification"]["tile_digest_matches"] == tiles * pil["scenes"])
        ref_bytes, ref, ref_err = None, None, None
        if self.reference_pilot is not None:
            # read the reference bytes exactly once; parse and hash those very bytes (no re-read)
            try:
                ref_bytes = self.reference_pilot.read_bytes()
                ref = json.loads(ref_bytes.decode("utf-8"))
                if not isinstance(ref, dict):
                    raise ValueError("reference_not_object")
            except (OSError, ValueError, RecursionError) as ex:
                ref, ref_err = None, type(ex).__name__
        sq, src_label, v = None, None, None
        if self.inputs_provider is None:
            e = self._pinned_entry("CP01")
            import csv
            sq = list(csv.DictReader(C3._member(e["run"], e["manifest"], "tables/scene_quality.csv").open(encoding="utf-8")))
            src_label = "CP01 tables/scene_quality.csv (accepted entry)"
            v = verify_accumulators(pil, sq)
        elif ref is not None:
            try:
                sq = [{"product_id": p, "profile": q, "valid_cells": cnt[k]}
                      for p, cnt in sorted(ref["scene_valid_counts_full_grid"].items())
                      for q, k in (("Q0", "Q0_raw"), ("Q1", "Q1"), ("Q2", "Q2"))]
                src_label = "SYNTHETIC comparison data derived from the synthetic reference pilot; not CP01 scene_quality.csv"
                v = verify_accumulators(pil, sq)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                v = None
        if v is None:
            add("P03", "V01-V10 rerun on the production aggregate counts", "all PASS",
                "no usable comparison data (synthetic run without a usable reference pilot)", False)
        else:
            write_json(self.work / "evidence" / "verification_v01_v10.json", {**v, "comparison_source": src_label})
            add("P03", "V01-V10 rerun on the production aggregate counts", "all PASS",
                {c["id"]: c["status"] for c in v["checks"]}, v["all_pass"])
        if self.reference_pilot is None:
            add("P04", "aggregate counts identical to the reference pilot", "identical", "no reference given", "NOT_APPLICABLE")
        elif ref is None:
            add("P04", "aggregate counts identical to the reference pilot", "identical",
                {"reference": "unreadable_or_malformed", "error": ref_err}, False)
        else:
            cmpr = compare_with_reference(pil, ref)
            write_json(self.work / "evidence" / "reference_pilot_comparison.json",
                       {"reference_sha256": hashlib.sha256(ref_bytes).hexdigest(), **cmpr})
            add("P04", "aggregate counts identical to the reference pilot", "identical",
                {"identical": cmpr["identical"], "differences": cmpr["differences"][:10]}, cmpr["identical"])
        checks += [{"test_id": c["test_id"], "description": c["description"], "expected": "PASS", "actual": c["actual"],
                    "result": c["result"]} for c in self.readback_checks()]
        k03 = self.k03
        mins = {pid: d["min_complete_seasons"] for pid, d in self.defs.items()}
        proto = {pid: p["min_complete_seasons"] for pid, p in k03["periods"].items()}
        proto.update({f"{pid}_sensitivity": p["sensitivity"]["min_complete_seasons"] for pid, p in k03["periods"].items() if p.get("sensitivity")})
        proto[self.rolling_id] = k03["rolling_reference"]["min_complete_seasons"]
        add("P05", "thresholds used equal the protocol K03 values; automatic lowering disabled; homogeneity evidence empty",
            proto, mins, mins == proto and k03["automatic_threshold_lowering"] is False and pil["homogeneity_evidence"] == {})
        subtasks = sorted({r["identity"]["subtask_id"] for r in self.result_records})
        blocked_files = [r for r in self.outputs if any(s in r for s in ("anomal", "trend")) or (r.startswith("period/Q2"))]
        add("P06", "no anomaly, trend, Q2 period or temporal-P90 result is produced; temporal P90 exists only as a private diagnostic",
            {"result_subtasks": list(ALLOWED_RESULT_SUBTASKS), "blocked_files": []},
            {"result_subtasks": subtasks, "blocked_files": blocked_files},
            set(subtasks) <= set(ALLOWED_RESULT_SUBTASKS) and not blocked_files
            and all(not str(o.get("path", "")).startswith("diagnostics/") for r in self.result_records for o in r["outputs"]))
        git = self.git
        add("P07", "run from a committed, clean analysis package; commit recorded", "clean",
            git, "PASS" if (git.get("commit") and git.get("analysis_package_dirty") is False) else
            ("NOT_APPLICABLE" if self.mode == "test" else "FAIL"))
        wq = {k: v["qa"] for k, v in self.weights_ev["layers"].items()}
        want_layers = list(self.production["unit_weights"]["layers"])

        def _bad_closure(u: Any) -> bool:
            c = u.get("closure_rel_error") if isinstance(u, dict) else None
            return isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c)

        undefined = {k: [str(u.get("unit_id")) if isinstance(u, dict) else "?" for u in v["units"] if _bad_closure(u)]
                     for k, v in self.weights_ev["layers"].items()}
        ok_w = set(wq) == set(want_layers) and all(v["units"] for v in self.weights_ev["layers"].values()) \
            and not any(undefined.values()) \
            and all(q["weights_positive"] and q["max_weight_le_cell_area"] and (q["max_closure_rel_error"] or 0) <= 1e-6
                    and q.get("domain_cells_without_weight", 0) == 0 for q in wq.values())
        add("P08", "unit weights: positive, at most one cell area, defined per-unit area closure <= 1e-6, every domain cell weighted",
            "PASS", {"qa": wq, "undefined_closure_units": undefined}, ok_w)
        add("P09", "no unit statistic, anomaly map, registry entry or publication is produced", "none",
            {"unit_statistics": "NOT_PRODUCED (B7)", "registry": "NOT_REGISTERED", "publication": "NOT_AUTHORIZED"}, True)
        self.checks = checks
        write_json(self.work / "evidence" / "checks.json", {"checks": checks})
        write_json(self.work / "evidence" / "value_ranges.json",
                   {"display_range_degC": list(DISPLAY_RANGE_C), "policy": "D4: fixed display range; raw values unclipped; "
                    "cells outside the range are shown with the end colours (extend_end_colors) and counted here",
                    "products": self.value_ranges})

    # ---------------------------------------------------------------------------------------------------------------
    def stage_finalize(self, started: str) -> dict[str, Any]:
        tech = "TECHNICAL_PASS" if all(c["result"] in ("PASS", "NOT_APPLICABLE") for c in self.checks) else "TECHNICAL_FAIL"
        files = []
        for p in sorted(self.work.rglob("*")):
            rel = p.relative_to(self.work)
            if p.is_file() and "state" not in rel.parts and rel.as_posix() not in FINALIZATION_FILES:
                files.append({"path": rel.as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p),
                              **({"class": "PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION"} if rel.parts[0] == "diagnostics" else {})})
        acc = self.pilot["accumulators"]
        N = acc["domain_cells"]
        summary = {"schema": SUMMARY_SCHEMA, "run_id": self.run_id, "city_id": self.city_id, "checkpoint": CHECKPOINT,
                   "mode": self.mode, "implementation_acceptance": tech,
                   "failed_checks": [c["test_id"] for c in self.checks if c["result"] == "FAIL"],
                   "scientific_status": "EXPERIMENTAL", "approval_status": "PENDING_OWNER_REVIEW",
                   "publication": "NOT_AUTHORIZED", "registry": "NOT_REGISTERED",
                   "authorization": self.production["authorization"]["id"], "derived_access": self.derived,
                   "products": [{"product": p["product"], "quality": p["quality"], "period": p["period"],
                                 "years": list(self.defs[p["period"]]["years"]),
                                 "min_complete_seasons": self.defs[p["period"]]["min_complete_seasons"],
                                 "published_cells": acc["quality"][p["quality"]]["periods"][p["period"]]["published"],
                                 "published_share_of_domain": acc["quality"][p["quality"]]["periods"][p["period"]]["published"] / N if N else None}
                                for p in self.period_products],
                   "blocked": self.production["blocked"], "domain_cells": N,
                   "result_ids": [r["result_id"] for r in self.result_records],
                   "inputs": self.inp["identities"],
                   "cp00": {"entry_id": self.inp["identities"]["CP00"]["entry_id"], "cp00_results": self.cp00_results},
                   "value_ranges_degC": self.value_ranges, "git": self.git, "code": self.code, "environment": self.env,
                   "grid_id": self.grid.grid_id, "started_at": started, "finished_at": _now(),
                   "stage_timings_s": self.timings, "platform": platform.system()}
        write_json(self.work / "run_summary.json", summary)
        files.append({"path": "run_summary.json", "bytes": (self.work / "run_summary.json").stat().st_size,
                      "sha256": sha256_file(self.work / "run_summary.json")})
        write_json(self.work / "manifest.json", {"schema": MANIFEST_SCHEMA, "run_id": self.run_id, "publication_id": None,
                                                 "git": self.git, "derived_access": self.derived,
                                                 "files": sorted(files, key=lambda f: f["path"])})
        if (self.work / "state").exists():
            shutil.rmtree(self.work / "state")
        return summary


def verify_run(run: Path) -> dict[str, Any]:
    """Tamamlanmış yürütmenin bütünlüğü ve TAMLIĞI (CP03-PROD-AUTH-01 D2 P2).

    Geçerli manifest (şema, yürütme kimliği, boş olmayan dosya listesi, güvenli göreli yollar, her dosyanın SHA-256'sı),
    listelenmiş ve tutarlı ``run_summary.json``, zorunlu kanıt dosyaları, her sonuç kaydının çıktıları, özetteki her
    dönem ürünü ile sabit A6/tanı rasterları ve kayıtlı birim ağırlık katmanları manifestte bulunmalıdır. Eksik veya
    boş envanter, listelenmemiş dosya ya da okunamayan manifest ``ok=False`` verir (kapalı başarısızlık)."""
    run = Path(run)
    problems: list[str] = []
    res: dict[str, Any] = {"files": 0, "integrity_failures": [], "unlisted_files": [], "missing_expected": [],
                           "problems": problems, "ok": False}

    def _load(rel: str) -> Any:
        try:
            return json.loads((run / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append(f"unreadable:{rel}")
            return None

    man = _load("manifest.json")
    files = man.get("files") if isinstance(man, dict) else None
    if not isinstance(man, dict) or man.get("schema") != MANIFEST_SCHEMA or man.get("run_id") != run.name:
        problems.append("manifest_schema_or_run_id")
    if not isinstance(files, list) or not files:
        problems.append("manifest_files_empty")
        files = []
    entries: dict[str, dict[str, Any]] = {}
    for f in files:
        rel = f.get("path") if isinstance(f, dict) else None
        if not isinstance(rel, str) or not rel or rel.startswith(("/", "\\")) or ".." in Path(rel).parts \
                or ":" in rel or not isinstance(f.get("sha256"), str) or rel in entries:
            problems.append(f"manifest_entry_invalid:{rel}")
            continue
        entries[rel] = f
    res["files"] = len(entries)
    res["integrity_failures"] = bad = [rel for rel, f in entries.items()
                                       if not (run / rel).is_file() or sha256_file(run / rel) != f["sha256"]]
    listed = set(entries) | {"manifest.json"}
    res["unlisted_files"] = [p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file()
                             and p.relative_to(run).as_posix() not in listed]
    expected = {"run_summary.json", "evidence/results.json", "evidence/checks.json", "evidence/aggregate_counts.json",
                "evidence/inputs.json", "evidence/unit_weights.json", "evidence/value_ranges.json",
                "monthly/Q0/monthly_median.tif", "monthly/Q0/monthly_obs_count.tif",
                "annual/Q0/complete_summer_median.tif", "annual/Q0/summer_status.tif",
                "diagnostics/temporal_p90_historical_Q0.tif"}
    ok_files = set(entries) - set(bad)
    summary = _load("run_summary.json") if "run_summary.json" in ok_files else None
    if not isinstance(summary, dict) or summary.get("schema") != SUMMARY_SCHEMA or summary.get("run_id") != run.name \
            or not isinstance(summary.get("products"), list) or not summary.get("products") \
            or not isinstance(summary.get("result_ids"), list) or not summary.get("result_ids"):
        problems.append("run_summary_missing_or_invalid")
        summary = {}
    try:
        prod_c = load_production()
        roll = int(R.protocol()["k03"]["rolling_reference"]["length_years"])
        required = [(c, prod_c["products"][c]["quality"], prod_c["products"][c]["period"]) for c in ("A1", "A2", "A3", "A4", "A5")]
        required += [("A8", prod_c["products"]["A8"]["quality"], str(pid)) for pid in prod_c["products"]["A8"]["periods"]]
        req_layers = [str(x) for x in prod_c["unit_weights"]["layers"]]
    except (OSError, ValueError, KeyError, TypeError):
        problems.append("production_contract_unreadable")
        required, req_layers, roll = [], [], 0

    def _norm(code: str, period: str) -> str:
        m = re.fullmatch(r"rolling_reference_(\d{4})_(\d{4})", period)
        if code != "A3":
            return period
        return "rolling_reference" if m and int(m[2]) - int(m[1]) + 1 == roll else "invalid_rolling_period"

    def _key(d: Any) -> tuple[str, str, str] | None:
        if isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("product", "quality", "period")):
            return (d["product"], d["quality"], _norm(d["product"], d["period"]))
        return None

    actual: dict[tuple[str, str, str], str] = {}
    got = []
    for p in summary.get("products") or []:
        k = _key(p)
        if k is None:
            problems.append("products_malformed")
            continue
        got.append(k)
        actual[k] = p["period"]
    if summary and sorted(got) != sorted(required):
        problems.append("required_products_mismatch")
    for k in required:
        per = actual.get(k, k[2])
        expected |= {f"period/{k[1]}/{per}.tif", f"period/{k[1]}/{per}_support.tif"}
    results = _load("evidence/results.json") if "evidence/results.json" in ok_files else None
    recs = results.get("records") if isinstance(results, dict) and results.get("schema") == RESULTS_SCHEMA else None
    if not isinstance(recs, list) or not recs:
        problems.append("results_missing_or_empty")
        recs = []
    allowed = {x for x in expected if x.startswith(("period/", "monthly/", "annual/"))}
    fixed_items = {"monthly/Q0/monthly_median.tif": "monthly_median", "monthly/Q0/monthly_obs_count.tif": "monthly_support",
                   "annual/Q0/complete_summer_median.tif": "complete_summer_median",
                   "annual/Q0/summer_status.tif": "summer_status"}
    agg0 = _load("evidence/aggregate_counts.json") if "evidence/aggregate_counts.json" in ok_files else None
    try:
        src_regs = sorted({str(x) for rs in agg0["regime_by_year"].values() if isinstance(rs, list) for x in rs})
        def_regs = set(R.protocol()["st_regimes"]["definitions"])
    except (KeyError, TypeError, AttributeError):
        src_regs, def_regs = None, set()
    agg_periods = agg0.get("periods") if isinstance(agg0, dict) else None
    sum_in = summary.get("inputs") if isinstance(summary, dict) else None
    rec_keys, subs = [], []
    for r in recs:
        if not isinstance(r, dict):
            problems.append("results_malformed")
            continue
        ident = r.get("identity") if isinstance(r.get("identity"), dict) else {}
        prm = ident.get("parameters") if isinstance(ident.get("parameters"), dict) else {}
        k = _key(prm) if ident.get("subtask_id") == "period_composite" else None
        exp_pairs = None
        if k is not None:
            rec_keys.append(k)
            pdef = agg_periods.get(prm["period"]) if isinstance(agg_periods, dict) else None
            mcs = prm.get("min_complete_seasons")
            if not isinstance(pdef, dict) or isinstance(mcs, bool) or mcs != pdef.get("min_complete_seasons"):
                problems.append("result_identity_parameters_mismatch")
            tmp_ = ident.get("temporal")
            tyrs = tmp_.get("years") if isinstance(tmp_, dict) else None
            pyrs = pdef.get("years") if isinstance(pdef, dict) else None
            if not isinstance(tyrs, list) or not isinstance(pyrs, (list, tuple)) \
                    or any(isinstance(x_, bool) or not isinstance(x_, int) for x_ in tyrs) or tyrs != list(pyrs):
                problems.append("result_identity_years_mismatch")
            sm_ = tmp_.get("season_months") if isinstance(tmp_, dict) else None
            if not isinstance(sm_, list) or any(isinstance(x_, bool) or not isinstance(x_, int) for x_ in sm_) \
                    or sm_ != list(T.SEASON_MONTHS):
                problems.append("result_identity_season_months_mismatch")
            if actual.get(k) != prm["period"]:
                problems.append("summary_record_period_mismatch")
            exp_pairs = [(f"period/{k[1]}/{prm['period']}.tif", "period_value"),
                         (f"period/{k[1]}/{prm['period']}_support.tif", "period_support")]
        else:
            subs.append(str(ident.get("subtask_id")) if ident.get("subtask_id") != "period_composite" else "malformed")
            if ident.get("subtask_id") == "monthly_median":
                exp_pairs = [(p, i) for p, i in fixed_items.items() if p.startswith("monthly/")]
            elif ident.get("subtask_id") == "annual_summer":
                exp_pairs = [(p, i) for p, i in fixed_items.items() if p.startswith("annual/")]
        outs = r.get("outputs")
        got_pairs = []
        for o in outs if isinstance(outs, list) and outs else [None]:
            if isinstance(o, dict) and isinstance(o.get("path"), str):
                if o["path"] not in allowed:
                    problems.append(f"result_output_unauthorized:{o['path']}")
                ent = entries.get(o["path"])
                if not isinstance(ent, dict) or o.get("sha256") != ent.get("sha256"):
                    problems.append(f"result_output_digest_mismatch:{o['path']}")
                got_pairs.append((o["path"], o.get("item")))
            else:
                problems.append("result_output_malformed")
        if exp_pairs is not None and sorted(got_pairs, key=str) != sorted(exp_pairs, key=str):
            problems.append("result_output_item_mismatch")
        dr = r.get("downstream_restrictions")
        # internal record rule (_restrictions): key always present; explicit False for more than one regime, None otherwise
        rp = dr.get("regimes_present") if isinstance(dr, dict) else None
        xr_ok = isinstance(rp, list) and all(isinstance(x, str) for x in rp) and len(set(rp)) == len(rp) \
            and "cross_regime_comparison_permitted" in dr \
            and dr["cross_regime_comparison_permitted"] is (False if len(rp) > 1 else None)
        # source rule: the regimes come from the aggregate source evidence (separate problem code)
        if not (isinstance(rp, list) and all(isinstance(x, str) for x in rp) and src_regs is not None
                and sorted(rp) == src_regs and set(rp) <= def_regs):
            problems.append("result_regime_source_mismatch")
        meth = ident.get("method") if isinstance(ident.get("method"), dict) else {}
        ai = meth.get("accepted_inputs") if isinstance(meth.get("accepted_inputs"), dict) else {}
        ae = ai.get("accepted_entries")
        if not isinstance(ae, dict) or not isinstance(sum_in, dict) or not all(
                isinstance(ae.get(cp), dict) and isinstance(sum_in.get(cp), dict)
                and ae[cp].get("entry_id") == sum_in[cp].get("entry_id")
                and ae[cp].get("manifest_sha256") == sum_in[cp].get("manifest_sha256") for cp in ("CP00", "CP01")):
            problems.append("result_identity_inputs_mismatch")
        # canonical recomputation: stored id and computation fingerprint must derive from the stored identity
        try:
            fp = fingerprint(ident)
            want_id = ":".join(str(ident[x]) for x in ("analysis_id", "city_id", "checkpoint_id", "subtask_id")) + f":{fp[:24]}"
            id_ok = r.get("result_id") == want_id and r.get("computation_fingerprint") == fp
        except Exception:
            id_ok = False
        sub_id = ident.get("subtask_id")
        if k is not None:
            want_metric = f"lst_{k[1].lower()}_complete_summer_period_median"
        elif sub_id == "monthly_median":
            want_metric = "lst_q0_monthly_median"
        elif sub_id == "annual_summer":
            want_metric = "lst_q0_complete_summer_median"
        else:
            want_metric = None
        if want_metric is None or ident.get("metric_id") != want_metric:
            problems.append("result_metric_unauthorized")
        if not id_ok:
            problems.append("result_id_identity_mismatch")
        if not isinstance(dr, dict) or dr.get("anomaly_permitted") is not False or dr.get("trend_permitted") is not False \
                or dr.get("physical_change_inference_permitted") is not False \
                or dr.get("domain_wide_estimate_permitted") is not False \
                or not xr_ok \
                or dr.get("publication") != "NOT_AUTHORIZED" or dr.get("homogeneity_evidence") != {}:
            problems.append("downstream_restrictions_invalid")
    if recs and (sorted(rec_keys) != sorted(required) or sorted(subs) != ["annual_summer", "monthly_median"]):
        problems.append("required_results_mismatch")
    ids = [r.get("result_id") for r in recs if isinstance(r, dict)]
    if summary and (not all(isinstance(x, str) and x for x in ids + summary["result_ids"])
                    or len(set(ids)) != len(ids) or sorted(ids) != sorted(summary["result_ids"])):
        problems.append("summary_result_ids_differ_from_records")
    weights = _load("evidence/unit_weights.json") if "evidence/unit_weights.json" in ok_files else None
    layers = weights.get("layers") if isinstance(weights, dict) else None
    if not isinstance(layers, dict) or set(layers) != set(req_layers):
        problems.append("unit_weight_layers_mismatch")
    else:
        for name, v in layers.items():
            if not isinstance(v, dict) or v.get("file") != f"unit_weights/{name}.parquet":
                problems.append(f"unit_weight_layer_invalid:{name}")
    expected |= {f"unit_weights/{n}.parquet" for n in req_layers}
    chk = _load("evidence/checks.json") if "evidence/checks.json" in ok_files else None
    cl = chk.get("checks") if isinstance(chk, dict) else None
    p03s = [c for c in cl if isinstance(c, dict) and c.get("test_id") == "P03"] if isinstance(cl, list) else []
    ev_rel = "evidence/verification_v01_v10.json"
    acc_state = summary.get("implementation_acceptance")
    if summary and acc_state not in ("TECHNICAL_PASS", "TECHNICAL_FAIL"):
        problems.append("implementation_acceptance_invalid")
    if acc_state == "TECHNICAL_PASS":
        # no exemption: every TECHNICAL_PASS needs a complete, consistent P03 and V01-V10 evidence (no registry lookup)
        expected.add(ev_rel)
        want_ids = [f"V{i:02d}" for i in range(1, 11)]
        if isinstance(cl, list) and any(isinstance(c, dict) and c.get("result") == "FAIL" for c in cl):
            problems.append("technical_pass_with_failed_check")
        if not p03s:
            problems.append("p03_check_missing")
        elif len(p03s) > 1:
            problems.append("p03_check_duplicate")
        elif p03s[0].get("result") != "PASS" or p03s[0].get("actual") != {i: "PASS" for i in want_ids}:
            problems.append("p03_check_not_passing")
        want_chk = [f"P{i:02d}" for i in range(1, 10)] + ["R01", "R02", "R03"]
        cl_ = cl if isinstance(cl, list) else []
        cids = sorted(str(c.get("test_id")) if isinstance(c, dict) else "?" for c in cl_)
        if cids != sorted(want_chk):
            problems.append("checks_inventory_incomplete")
        else:
            res_by = {c["test_id"]: c.get("result") for c in cl_}
            cmp_rel = "evidence/reference_pilot_comparison.json"
            has_ref = cmp_rel in entries
            need_pass = set(want_chk) - {"P04", "P07"}
            bad_r = [t for t in sorted(need_pass) if res_by[t] != "PASS"]
            if res_by["P04"] != ("PASS" if has_ref else "NOT_APPLICABLE"):
                bad_r.append("P04")
            p07_ok = ("PASS", "NOT_APPLICABLE") if summary.get("mode") == "test" else ("PASS",)
            if res_by["P07"] not in p07_ok:
                bad_r.append("P07")
            if bad_r:
                problems.append("mandatory_check_not_passing")
            if has_ref:
                cmpd = _load(cmp_rel) if cmp_rel in ok_files else None
                if not isinstance(cmpd, dict) or cmpd.get("identical") is not True:
                    problems.append("reference_comparison_not_identical")
        if ev_rel not in ok_files:
            problems.append("v01_v10_evidence_missing")
        else:
            ev = _load(ev_rel)
            evc = ev.get("checks") if isinstance(ev, dict) else None
            good = isinstance(ev, dict) and ev.get("all_pass") is True and isinstance(evc, list) and len(evc) == 10 \
                and all(isinstance(c, dict) and c.get("status") == "PASS" for c in evc) \
                and sorted(str(c.get("id")) for c in evc) == want_ids
            if not good:
                problems.append("v01_v10_evidence_invalid")
        # mandatory V10: recomputed from the aggregate counts, independent of the evidence file
        agg = _load("evidence/aggregate_counts.json") if "evidence/aggregate_counts.json" in ok_files else None
        try:
            if not regime_consistency(agg)["ok"]:
                problems.append("v10_regime_consistency_failed")
        except Exception:
            problems.append("v10_regime_recompute_failed")
        try:
            cov = period_coverage(agg, summary.get("products"))
            problems += [f"period_coverage:{p}" for p in cov["problems"]]
        except Exception:
            problems.append("period_coverage_recompute_failed")
    res["missing_expected"] = missing = sorted(str(x) for x in expected if x not in entries)
    optional = {"evidence/verification_v01_v10.json", "evidence/reference_pilot_comparison.json"}
    res["unexpected_files"] = unexpected = sorted(str(x) for x in entries if x not in expected and x not in optional)
    res["implementation_acceptance"] = acc_state
    res["ok"] = not problems and not bad and not res["unlisted_files"] and not missing and not unexpected
    return res


__all__ = ["CP03ProductionRun", "CP03ProductionError", "BandWriter", "cell_overlaps", "unit_weights", "verify_accumulators",
           "compare_with_reference", "verify_run", "load_production", "default_out_root"]
