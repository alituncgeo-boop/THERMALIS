"""HEAT CP01 Kapı 1 düzeltmesi — tam arşiv tanısal geçişi (sahip incelemesi için kanıt; ÜRÜN DEĞİLDİR).

Tamamlanmış kanonik CP01 çalıştırmasının girdilerini (aynı sabitlenmiş DATA sürümü, üye SHA-256 doğrulamalı) aynı
okuma (`CP01Run.read_scene`) ve aynı yöntemle (`analyse_scene`) yeniden okur; yeni eşik, katsayı veya sınıflama
üretmez. Ek olarak yalnız şunları ölçer:

- kapsam semantiği: kaynak raster dışı / edinim izi dışı (QA_PIXEL bit 0) / iz içinde ST dolgu / kalite maskesi /
  geçerli — sahne ve arşiv düzeyinde; kapsam sayısı rasterı ve hiç kapsanmayan bölgenin poligonu;
- kara/su: yalnız kaynağın kendi QA_PIXEL su biti (bit 7, sahne başına) — doğrulanmış kıyı çizgisi değildir;
  "kıyı" tanısı = su bitli hücreye Chebyshev uzaklığı ≤ ``coastal_cells`` olan su bitsiz hücre (TIRS ~100 m desteği
  içinde karışım tanısı; sınıflama ürünü değil);
- bulut kenarı: Q0-geçerli su bitsiz hücrelerde sahne medyanına göre LST sapması, ST_CDIST ve ST_QA DN kutularına göre;
- zamansal destek: hücre başına profil geçerli gözlem sayısı, yıl ve ay kapsamı (su bitsiz gözlemler);
- normalizasyon: profil × yüzey sahne yüzdelikleri ve 0,1 °C histogramları (değerler değiştirilmez);
- DSP-01 tartışmalı DN hücrelerinin tam bağlamı; kalıcı boşluk adaylarının bağlantılı bileşenleri;
- resmî USGS WRS-2 sahne poligonlarıyla (yalnız destekleyici) kapsam karşılaştırması.

Koordinatlar: ızgara CRS'i (WGS 84 / UTM 35N) → WGS 84 coğrafi yalnız izdüşüm dönüşümüdür (aynı datum); ITRF96
geometrisi kullanılmaz (OD-2). Çıktılar veri kökünde kalır (RESTRICTED türetilmiş içerik).
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..heat import cp01
from ..heat import landsat_l2 as L2

SCHEMA = "thermalis.analysis.review.heat-cp01-gate1-correction/1"
HIST_EDGES = (-40.0, 100.0, 0.1)          # °C, yalnız dağılım özeti için (değerler değişmez)
PCTS = (1, 2, 5, 10, 25, 50, 75, 90, 95, 98, 99)
CDIST_BINS = (0, 10, 25, 50, 100, 200, 32768)   # DN (0,01 km): 0–0,1–0,25–0,5–1–2 km–
STQA_BINS = (0, 200, 300, 400, 500, 32768)        # DN (0,01 K)
SURFACES = ("land", "water", "coastal_land", "inland_land")


def _stats(v: np.ndarray) -> dict[str, Any]:
    n = int(v.size)
    if n == 0:
        return {"n": 0}
    x = v.astype(np.float64)
    q = np.percentile(x, PCTS)   # numpy varsayılanı: Hyndman–Fan tip 7
    return {"n": n, "min": float(x.min()), "max": float(x.max()), "mean": float(x.mean()),
            **{f"p{p:02d}": float(val) for p, val in zip(PCTS, q)}}


def _hist(v: np.ndarray) -> np.ndarray:
    lo, hi, step = HIST_EDGES
    nb = int(round((hi - lo) / step))
    h, _ = np.histogram(v.astype(np.float64), bins=nb, range=(lo, hi))
    under, over = int(np.count_nonzero(v < lo)), int(np.count_nonzero(v >= hi))
    return np.concatenate([[under], h, [over]]).astype(np.int64)


def dilate(m: np.ndarray, r: int) -> np.ndarray:
    """Kare (Chebyshev) genişletme, yarıçap r hücre; kenarda sarma yok."""
    out = m.copy()
    for axis in (0, 1):
        src = out.copy()
        for s in range(1, r + 1):
            if axis == 0:
                out[s:, :] |= src[:-s, :]; out[:-s, :] |= src[s:, :]
            else:
                out[:, s:] |= src[:, :-s]; out[:, :-s] |= src[:, s:]
    return out


def frontier(opp: np.ndarray) -> np.ndarray:
    """Edinim desteğinin iç sınırı: 4-komşularından biri ızgara içinde ve destek dışı olan destek hücreleri."""
    nb = np.zeros_like(opp)
    nb[1:, :] |= ~opp[:-1, :]; nb[:-1, :] |= ~opp[1:, :]
    nb[:, 1:] |= ~opp[:, :-1]; nb[:, :-1] |= ~opp[:, 1:]
    return opp & nb


def _binned_anomaly(anom: np.ndarray, key: np.ndarray, edges: tuple[int, ...]) -> list[dict[str, Any]]:
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        sel = (key >= a) & (key < b)
        v = anom[sel]
        out.append({"dn_range": [a, b], "n": int(v.size),
                    "median": float(np.median(v)) if v.size else None,
                    "p10": float(np.percentile(v, 10)) if v.size else None,
                    "frac_below_minus3": float(np.count_nonzero(v < -3.0) / v.size) if v.size else None})
    return out


class _Geo:
    """Izgara CRS'i → WGS 84 coğrafi (yalnız izdüşüm dönüşümü; datum aynı)."""

    def __init__(self, grid: Any):
        from osgeo import osr
        osr.UseExceptions()
        self.src = osr.SpatialReference(); self.src.ImportFromWkt(grid.crs_wkt2)
        self.dst = osr.SpatialReference(); self.dst.ImportFromEPSG(4326)
        for s in (self.src, self.dst):
            s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        self.datum_src = self.src.GetAttrValue("DATUM")
        self.datum_dst = self.dst.GetAttrValue("DATUM")
        self.tr = osr.CoordinateTransformation(self.src, self.dst)
        self.inv = osr.CoordinateTransformation(self.dst, self.src)
        self.grid = grid

    def cell_lonlat(self, r: float, c: float) -> list[float]:
        x0, dx, _, y0, _, dy = self.grid.geotransform
        lon, lat, _ = self.tr.TransformPoint(x0 + (c + 0.5) * dx, y0 + (r + 0.5) * dy)
        return [round(lon, 5), round(lat, 5)]


def _polygonize(mask: np.ndarray, grid: Any, path: Path, layer: str) -> list[dict[str, Any]]:
    """Maske → 8-bağlantılı poligonlar (GPKG, ızgara CRS'i). Bileşen listesi (hücre, alan, sınır kutusu) döner."""
    from osgeo import gdal, ogr, osr
    gdal.UseExceptions(); ogr.UseExceptions()
    H, W = mask.shape
    mem = gdal.GetDriverByName("MEM").Create("", W, H, 1, gdal.GDT_Byte)
    mem.SetGeoTransform(list(grid.geotransform)); mem.SetProjection(grid.crs_wkt2)
    mem.GetRasterBand(1).WriteArray(mask.astype(np.uint8))
    mem.GetRasterBand(1).SetNoDataValue(0)
    srs = osr.SpatialReference(); srs.ImportFromWkt(grid.crs_wkt2)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.gpkg")
    if tmp.exists():
        tmp.unlink()
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(tmp))
    lyr = ds.CreateLayer(layer, srs, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn("value", ogr.OFTInteger))
    gdal.Polygonize(mem.GetRasterBand(1), mem.GetRasterBand(1), lyr, 0, ["8CONNECTED=8"])
    comps = []
    for f in lyr:
        g = f.GetGeometryRef()
        e = g.GetEnvelope()
        comps.append({"area_m2": g.GetArea(), "bbox_xy": [e[0], e[2], e[1], e[3]]})
    ds = None
    import os
    os.replace(tmp, path)
    return comps



def wrs2_coverage(zip_path: Path, grid: Any, geo: _Geo, never: np.ndarray, union_opp: np.ndarray,
                  path_row: tuple[int, int]) -> dict[str, Any]:
    """Resmî USGS WRS-2 (alçalan) poligonları: ızgarayı kesen yol/satırlar, ızgara ve hiç kapsanmayan bölgede pay.
    WRS-2 nominal sahne merkezli bir çerçevedir; gerçek piksel kapsamını kanıtlamaz (yalnız destekleyici)."""
    from osgeo import gdal, ogr
    gdal.UseExceptions(); ogr.UseExceptions()
    ds = ogr.Open(f"/vsizip/{zip_path.as_posix()}")
    lyr = ds.GetLayer(0)
    x0, y0, x1, y1 = grid.extent
    corners = [geo.tr.TransformPoint(x, y)[:2] for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    lo0, lo1 = min(c[0] for c in corners), max(c[0] for c in corners)
    la0, la1 = min(c[1] for c in corners), max(c[1] for c in corners)
    lyr.SetSpatialFilterRect(lo0 - 0.5, la0 - 0.5, lo1 + 0.5, la1 + 0.5)
    H, W = never.shape
    cell = abs(grid.cell_width * grid.cell_height)
    out = []
    fields = [lyr.GetLayerDefn().GetFieldDefn(i).GetName() for i in range(lyr.GetLayerDefn().GetFieldCount())]
    for f in lyr:
        p, r = int(f.GetField("PATH")), int(f.GetField("ROW"))
        g = f.GetGeometryRef().Clone()
        g.Transform(geo.inv)   # WGS 84 coğrafi → WGS 84 / UTM 35N (izdüşüm)
        mem = gdal.GetDriverByName("MEM").Create("", W, H, 1, gdal.GDT_Byte)
        mem.SetGeoTransform(list(grid.geotransform)); mem.SetProjection(grid.crs_wkt2)
        mds = ogr.GetDriverByName("Memory").CreateDataSource("m")
        ml = mds.CreateLayer("w", geo.src, ogr.wkbPolygon)
        ff = ogr.Feature(ml.GetLayerDefn()); ff.SetGeometry(g); ml.CreateFeature(ff)
        gdal.RasterizeLayer(mem, [1], ml, burn_values=[1])
        m = mem.ReadAsArray().astype(bool)
        if not m.any():
            continue
        out.append({"path": p, "row": r, "grid_cells_inside": int(m.sum()),
                    "grid_fraction_inside": float(m.sum() / m.size),
                    "never_covered_cells_inside": int(np.count_nonzero(m & never)),
                    "never_covered_fraction_inside": float(np.count_nonzero(m & never) / max(1, never.sum())),
                    "observed_union_cells_outside_polygon": int(np.count_nonzero(union_opp & ~m)) if (p, r) == path_row else None,
                    "polygon_cells_never_observed": int(np.count_nonzero(m & ~union_opp)) if (p, r) == path_row else None,
                    "area_inside_grid_km2": float(m.sum() * cell / 1e6)})
    return {"source": "USGS WRS-2 descending (WRS2_descending_0.zip)", "fields": fields,
            "rasterized_on": "registered CP01 grid (cell centre rule)", "tiles": sorted(out, key=lambda t: (t["path"], t["row"])),
            "caveat": "nominal WRS-2 scene polygons; actual Collection 2 pixel coverage differs and is taken from QA_PIXEL"}


def run_review(*, run_dir: Path, out_dir: Path, source: Any, analysis_root: Path, city_id: str = "istanbul",
               wrs2_zip: Path | None = None, coastal_cells: int = 3, scene_limit: int | None = None,
               city_config: Path | None = None, log: Callable[[str], None] = print) -> dict[str, Any]:
    t_start = time.perf_counter()
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    canon = json.loads((run_dir / "evidence" / "scene_metrics.json").read_text(encoding="utf-8"))["scenes"]
    canon = {m["product_id"]: m for m in canon}
    reader = cp01.CP01Run(city_id=city_id, source=source, out_root=out_dir / "_reader", analysis_root=analysis_root,
                          scene_limit=scene_limit, city_config=city_config, min_free_gib=0.0, log=log)
    reader.work.mkdir(parents=True, exist_ok=True)
    reader.stage_setup()
    reader.stage_inventory()
    grid = reader.grid
    geo = _Geo(grid)
    H, W = grid.height, grid.width
    elig = [r for r in reader.records if r["eligible"]]
    if {r["product_id"] for r in elig} != set(canon) and scene_limit is None:
        raise cp01.CP01Error("review_inventory_differs_from_canonical_run")
    years = sorted({int(r["year"]) for r in elig})
    yidx = {y: i for i, y in enumerate(years)}
    cnt = {k: np.zeros((H, W), dtype=np.uint8) for k in
           ("opp", "q0", "q1", "q2", "q0_land", "q1_land", "q2_land", "water_q0", "clear", "st_fill_clear",
            "st_fill_emis_clear", "water_in_clear")}
    ymask = {p: np.zeros((H, W), dtype=np.uint16) for p in ("Q0", "Q1", "Q2")}
    mmask = {p: np.zeros((H, W), dtype=np.uint8) for p in ("Q0", "Q1", "Q2")}
    hists: dict[str, np.ndarray] = {}
    scenes: list[dict[str, Any]] = []
    disputed: list[dict[str, Any]] = []
    for i, rec in enumerate(elig):
        t0 = time.perf_counter()
        pid = rec["product_id"]
        bands, foot = reader.read_scene(rec)
        metrics, d = cp01.analyse_scene(bands, foot, cell_area_m2=reader.cell_area)
        if pid in canon and cp01.canonical_json(cp01._strip(metrics)) != cp01.canonical_json(cp01._strip(canon[pid])):
            raise cp01.CP01Error("review_recompute_differs_from_canonical", pid)
        reasons, lst, opp = d["reasons"], d["lst"], d["opportunity"]
        qa = bands["QA_PIXEL"]
        acq_fill = foot & ((qa & 1) != 0)
        water = (reasons & L2.BIT["WATER_FLAG"]) != 0
        st_fill = d["st_fill"]
        valid = {p: d[f"valid_{p}"] for p in cp01.PROFILE_IDS}
        q0_masked = opp & ~valid["Q0"] & ~st_fill
        land = opp & ~water
        coastal = land & dilate(opp & water, coastal_cells)
        inland = land & ~coastal
        surf = {"land": land, "water": opp & water, "coastal_land": coastal, "inland_land": inland}
        fr = frontier(opp)
        cov = {"grid_cells": int(H * W), "outside_source_raster": int(np.count_nonzero(~foot)),
               "outside_acquisition_in_raster": int(np.count_nonzero(acq_fill)),
               "opportunity": int(np.count_nonzero(opp)), "st_fill_in_opportunity": int(np.count_nonzero(st_fill & opp)),
               "q0_masked_in_opportunity": int(np.count_nonzero(q0_masked)),
               "valid": {p: int(np.count_nonzero(valid[p])) for p in cp01.PROFILE_IDS},
               "frontier_cells": int(np.count_nonzero(fr)),
               "frontier_q0_valid_land_cells": int(np.count_nonzero(fr & valid["Q0"] & ~water)),
               "frontier_q0_valid_water_cells": int(np.count_nonzero(fr & valid["Q0"] & water)),
               "frontier_q0_invalid_cells": int(np.count_nonzero(fr & ~valid["Q0"]))}
        cov["partition_ok"] = (cov["outside_source_raster"] + cov["outside_acquisition_in_raster"] + cov["opportunity"]
                               == cov["grid_cells"])
        if not cov["partition_ok"]:
            raise cp01.CP01Error("review_coverage_partition_failed", pid)
        by_surface: dict[str, Any] = {}
        for s, m in surf.items():
            row = {"opportunity": int(np.count_nonzero(m))}
            for p in cp01.PROFILE_IDS:
                row[p] = {"valid": int(np.count_nonzero(valid[p] & m)), "lst": _stats(lst[valid[p] & m])}
            n0 = row["Q0"]["valid"]
            row["loss_q0_q1_of_q0"] = ((n0 - row["Q1"]["valid"]) / n0) if n0 else None
            row["loss_q1_q2_of_q0"] = ((row["Q1"]["valid"] - row["Q2"]["valid"]) / n0) if n0 else None
            by_surface[s] = row
        for p in cp01.PROFILE_IDS:
            for s in ("land", "water"):
                hists[f"{pid}|{p}|{s}"] = _hist(lst[valid[p] & surf[s]])
        lv = valid["Q0"] & land
        excl = {"land_q0_not_q1": _stats(lst[lv & ~valid["Q1"]]), "land_q1": _stats(lst[valid["Q1"] & land]),
                "land_q1_not_q2": _stats(lst[valid["Q1"] & land & ~valid["Q2"]]), "land_q2": _stats(lst[valid["Q2"] & land])}
        edge: dict[str, Any] = {"n_land_q0": int(np.count_nonzero(lv))}
        if lv.any():
            med = float(np.median(lst[lv].astype(np.float64)))
            anom = lst[lv].astype(np.float64) - med
            cd, sq = bands["ST_CDIST"], bands["ST_QA"]
            cdv = cd[lv].astype(np.int32) if cd is not None else None
            sqv = sq[lv].astype(np.int32) if sq is not None else None
            edge["scene_land_q0_median"] = med
            if cdv is not None:
                ok = cdv >= 0
                edge["by_cdist_dn"] = _binned_anomaly(anom[ok], cdv[ok], CDIST_BINS)
            if sqv is not None:
                ok = sqv >= 0
                edge["by_st_qa_dn"] = _binned_anomaly(anom[ok], sqv[ok], STQA_BINS)
            if cdv is not None and sqv is not None:
                ok = (cdv >= 0) & (sqv >= 0)
                edge["corr_cdist_dn_vs_st_qa_dn_spearman_proxy"] = float(np.corrcoef(
                    np.argsort(np.argsort(cdv[ok])), np.argsort(np.argsort(sqv[ok])))[0, 1]) if ok.sum() > 2 else None
        # DSP-01 bağlamı
        disp = opp & ((reasons & L2.BIT["ST_DISPUTED_RANGE"]) != 0)
        if disp.any():
            rr, cc = np.nonzero(disp)
            for r_, c_ in zip(rr.tolist(), cc.tolist()):
                q = int(qa[r_, c_])
                win = (slice(max(0, r_ - 3), r_ + 4), slice(max(0, c_ - 3), c_ + 4))
                nbv = lst[win][valid["Q0"][win]]
                disputed.append({
                    "product_id": pid, "row": r_, "col": c_, "lonlat_wgs84": geo.cell_lonlat(r_, c_),
                    "st_b10_dn": int(bands["ST_B10"][r_, c_]),
                    "lst_equivalent_degC": float(L2.st_dn_to_celsius(np.array(int(bands["ST_B10"][r_, c_])))),
                    "reasons_bits": [x.code for x in L2.REASONS if int(reasons[r_, c_]) & (1 << x.bit)],
                    "qa_pixel": q, "qa_pixel_decoded": {k: int((q >> b) & 1) for k, b in L2.QA_PIXEL_BITS.items()},
                    "qa_pixel_confidence": {k: int((q >> b) & 3) for k, b in L2.QA_PIXEL_CONF.items()},
                    "qa_radsat": int(bands["QA_RADSAT"][r_, c_]),
                    "st_qa_dn": None if bands["ST_QA"] is None else int(bands["ST_QA"][r_, c_]),
                    "st_cdist_dn": None if bands["ST_CDIST"] is None else int(bands["ST_CDIST"][r_, c_]),
                    "st_emis_dn": None if bands["ST_EMIS"] is None else int(bands["ST_EMIS"][r_, c_]),
                    "st_emsd_dn": None if bands["ST_EMSD"] is None else int(bands["ST_EMSD"][r_, c_]),
                    "neighbourhood_7x7_q0_valid_lst": _stats(nbv)})
        # hücre birikimleri
        cnt["opp"] += opp
        for p in cp01.PROFILE_IDS:
            cnt[p.lower()] += valid[p]
            cnt[f"{p.lower()}_land"] += valid[p] & ~water
            ymask[p] |= np.where(valid[p] & ~water, np.uint16(1 << yidx[int(rec["year"])]), np.uint16(0))
            mmask[p] |= np.where(valid[p] & ~water, np.uint8(1 << (int(rec["month"]) - 6)), np.uint8(0))
        cnt["water_q0"] += valid["Q0"] & water
        clear = d["clear_opportunity"]
        cnt["clear"] += clear
        cnt["st_fill_clear"] += st_fill & clear
        cnt["st_fill_emis_clear"] += st_fill & d["emis_missing"] & clear
        cnt["water_in_clear"] += water & clear
        scenes.append({"product_id": pid, "acquisition_date": rec["acquisition_date"], "spacecraft": rec["spacecraft"],
                       "year": rec["year"], "month": rec["month"], "aux_period": rec.get("aux_period_by_date"),
                       "cloud_cover": rec.get("cloud_cover"), "wrs_path_row": [rec.get("wrs_path"), rec.get("wrs_row")],
                       "data_footprint_source": rec.get("footprint_source"), "coverage": cov, "by_surface": by_surface,
                       "excluded_vs_retained_land": excl, "cloud_edge": edge})
        log(f"[review] {i + 1}/{len(elig)} {pid} {time.perf_counter() - t0:.1f}s")
        del bands, d, lst, reasons
    # ---- arşiv düzeyi
    import os
    ev = out_dir / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    tmp = ev / "histograms_0p1C.npz.tmp"
    with open(tmp, "wb") as fh:
        np.savez_compressed(fh, edges=np.array(HIST_EDGES), **{k.replace("|", "__"): v for k, v in hists.items()})
    os.replace(tmp, ev / "histograms_0p1C.npz")
    n_sc = len(elig)
    opp_c = cnt["opp"]
    never = opp_c == 0
    always = opp_c == n_sc
    tags = {"THERMALIS_GRID_ID": grid.grid_id, "SCOPE": f"full_archive:{n_sc}_scenes", "REVIEW_ONLY": "not a scientific product"}
    for k in ("opp", "q0_land", "q1_land", "q2_land"):
        cp01.write_geotiff(ev / f"count_{k}.tif", cnt[k], grid, nodata=255, valid_mask=None, tags=tags, predictor=2,
                           band_description=f"full-archive count: {k}")
    never_comps = _polygonize(never, grid, ev / "never_observed.gpkg", "never_observed")
    union_opp = ~never
    rr, cc = np.nonzero(never)
    never_info = {"cells": int(never.sum()), "area_km2": float(never.sum() * reader.cell_area / 1e6),
                  "components": sorted(never_comps, key=lambda c: -c["area_m2"])[:10]}
    if never.any():
        # hiç kapsanmayan bölgenin köşe noktaları (ızgara hücresi merkezleri → WGS 84 coğrafi)
        never_info["extreme_cells_lonlat"] = {
            "westmost": geo.cell_lonlat(int(rr[np.argmin(cc)]), int(cc.min())),
            "eastmost": geo.cell_lonlat(int(rr[np.argmax(cc)]), int(cc.max())),
            "northmost": geo.cell_lonlat(int(rr.min()), int(cc[np.argmin(rr)])),
            "southmost": geo.cell_lonlat(int(rr.max()), int(cc[np.argmax(rr)]))}
        rows_touched = {"top_row": bool(never[0].any()), "bottom_row": bool(never[-1].any()),
                        "left_col": bool(never[:, 0].any()), "right_col": bool(never[:, -1].any())}
        never_info["grid_edges_touched"] = rows_touched
        # her sütunda hiç kapsanmayan hücrelerin en üst satırı (köşegen sınırın biçimi)
        cols = np.linspace(0, W - 1, 12).astype(int)
        never_info["boundary_profile"] = [
            {"col": int(c), "lonlat_at_boundary": geo.cell_lonlat(int(np.argmax(never[:, c])), int(c)) if never[:, c].any() else None,
             "never_cells_in_col": int(never[:, c].sum())} for c in cols]
    hist_opp = np.bincount(opp_c.ravel(), minlength=n_sc + 1)
    # zamansal destek (su bitsiz gözlemler; "kara ağırlıklı" hücre = Q0-geçerli gözlemlerinin <%50'si su bitli)
    q0n = cnt["q0"].astype(np.int32)
    land_dom = (q0n > 0) & (cnt["water_q0"].astype(np.int32) * 2 < q0n)
    temporal: dict[str, Any] = {"land_dominant_cells": int(land_dom.sum()),
                                "definition": "cells with >=1 Q0-valid observation and water flag in <50% of them"}
    for p in cp01.PROFILE_IDS:
        c = cnt[f"{p.lower()}_land"][land_dom].astype(np.int32)
        ny = np.zeros(c.shape, dtype=np.int32)
        ym = ymask[p][land_dom]
        for b in range(len(years)):
            ny += ((ym >> b) & 1).astype(np.int32)
        mm = mmask[p][land_dom]
        nm = ((mm & 1) > 0).astype(int) + ((mm & 2) > 0).astype(int) + ((mm & 4) > 0).astype(int)
        temporal[p] = {"count_percentiles": {f"p{q:02d}": float(v) for q, v in zip((5, 10, 25, 50, 75, 90),
                                                                                  np.percentile(c, (5, 10, 25, 50, 75, 90)))},
                       "count_mean": float(c.mean()),
                       "frac_cells_ge": {str(k): float(np.count_nonzero(c >= k) / c.size) for k in (1, 5, 10, 20, 30)},
                       "years_with_obs_percentiles": {f"p{q:02d}": float(v) for q, v in zip((5, 10, 25, 50), np.percentile(ny, (5, 10, 25, 50)))},
                       "frac_cells_all_years": float(np.count_nonzero(ny == len(years)) / ny.size),
                       "frac_cells_ge_10_years": float(np.count_nonzero(ny >= 10) / ny.size),
                       "frac_cells_all_3_months": float(np.count_nonzero(nm == 3) / nm.size),
                       "frac_cells_zero_obs": float(np.count_nonzero(c == 0) / c.size)}
    # kalıcı boşluk adayları (CP01 ön kayıtlı tanımın aynısı) + bağlantılı bileşenler
    clr, fill = cnt["clear"], cnt["st_fill_clear"]
    cand = (opp_c >= 5) & (clr >= 5) & (fill == clr)
    comps = _polygonize(cand, grid, ev / "persistent_gap_candidates.gpkg", "gap_candidates") if cand.any() else []
    gap = {"candidate_cells": int(cand.sum()),
           "with_emis_missing_in_all_clear": int(np.count_nonzero(cand & (cnt["st_fill_emis_clear"] == clr))),
           "water_flag_in_all_clear": int(np.count_nonzero(cand & (cnt["water_in_clear"] == clr))),
           "water_flag_in_no_clear": int(np.count_nonzero(cand & (cnt["water_in_clear"] == 0))),
           "water_flag_mixed": int(np.count_nonzero(cand & (cnt["water_in_clear"] > 0) & (cnt["water_in_clear"] < clr))),
           "clear_opportunity_percentiles": ({f"p{q:02d}": float(v) for q, v in zip((0, 50, 100), np.percentile(clr[cand], (0, 50, 100)))}
                                             if cand.any() else None),
           "components": len(comps),
           "largest_components": [{**c, "centroid_lonlat": None} for c in sorted(comps, key=lambda c: -c["area_m2"])[:15]]}
    for c in gap["largest_components"]:
        x0, y0, x1, y1 = c["bbox_xy"]
        lon, lat, _ = geo.tr.TransformPoint((x0 + x1) / 2, (y0 + y1) / 2)
        c["centroid_lonlat"] = [round(lon, 5), round(lat, 5)]
    canon_gap = json.loads((run_dir / "evidence" / "gap_diagnostics.json").read_text(encoding="utf-8"))
    if scene_limit is None and canon_gap["candidate_cells"] != gap["candidate_cells"]:
        raise cp01.CP01Error("review_gap_candidates_differ_from_canonical")
    wrs = None
    if wrs2_zip is not None:
        flt = reader.cfg["acquisition_filter"]
        pr = (int(flt["wrs_path"]), int(flt["wrs_row"]))
        wrs = wrs2_coverage(Path(wrs2_zip), grid, geo, never, union_opp, pr)
        wrs["zip_sha256"] = hashlib.sha256(Path(wrs2_zip).read_bytes()).hexdigest()
    out = {"schema": SCHEMA, "run_id": run_dir.name, "city_id": city_id, "scenes": n_sc, "years": years,
           "grid": {"grid_id": grid.grid_id, "width": W, "height": H, "cell_m": grid.cell_width,
                    "extent_xy": list(grid.extent), "crs_datum": geo.datum_src,
                    "corners_lonlat": {k: geo.cell_lonlat(r, c) for k, (r, c) in
                                       {"nw": (0, 0), "ne": (0, W - 1), "sw": (H - 1, 0), "se": (H - 1, W - 1)}.items()}},
           "coordinate_conversion": {"from": geo.datum_src, "to": geo.datum_dst, "kind": "projection only (same datum)"},
           "coastal_definition": {"cells": coastal_cells, "metric": "Chebyshev distance to a water-flag cell in the same scene",
                                  "basis": "diagnostic of mixed pixels within the ~100 m TIRS support; not a coastline"},
           "coverage_archive": {"opportunity_count_histogram": {str(i): int(c) for i, c in enumerate(hist_opp) if c},
                                "never_observed": never_info, "always_observed_cells": int(always.sum())},
           "temporal_support": temporal, "persistent_gap_candidates": gap, "disputed_cells": disputed, "wrs2": wrs,
           "per_scene": scenes, "elapsed_s": round(time.perf_counter() - t_start, 1)}
    cp01.write_json(ev / "review.json", out)
    import shutil
    shutil.rmtree(out_dir / "_reader", ignore_errors=True)
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys
    from ..heat.data_client import HttpDataSource
    ap = argparse.ArgumentParser(description="HEAT CP01 Gate 1 correction review pass (evidence only)")
    ap.add_argument("--run", required=True, help="completed CP01 run id")
    ap.add_argument("--city", default="istanbul")
    ap.add_argument("--api", default="http://127.0.0.1:8765")
    ap.add_argument("--wrs2-zip", default=None)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not cp01.RUN_ID_RE.fullmatch(a.run):
        raise SystemExit("invalid run id")
    ar = cp01.default_analysis_root()
    src = HttpDataSource(a.api)
    try:
        res = run_review(run_dir=cp01.default_out_root(a.city) / a.run, out_dir=Path(a.out), source=src, analysis_root=ar,
                         city_id=a.city, wrs2_zip=Path(a.wrs2_zip) if a.wrs2_zip else None,
                         log=lambda m: print(m, file=sys.stderr, flush=True))
    finally:
        src.close()
    print(json.dumps({"scenes": res["scenes"], "elapsed_s": res["elapsed_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
