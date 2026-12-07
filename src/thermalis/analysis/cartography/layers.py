"""Katman modeli ve görüntü (display) raster üretimi.

Bilimsel raster ≠ kartografik görüntü rasterı. Görüntü rasterı kaynak kafes üzerinde k×k blok toplamasıdır
(aynı CRS'te yeniden izdüşüm YOK): sürekli değerlerde geçerli hücrelerin ortalaması (maske farkında), sınıflı ve
kategorik haritalarda kaynak çözünürlükte sınıflandırma + çoğunluk (mode). Sınıflı RGBA hiçbir zaman yeniden
enterpole edilmez; ortalama yeni uç değer üretemez (QA doğrular). Okuma satır blokları hâlindedir (sınırlı bellek).
Durum kodları (NoData, kalite, alan dışı, su, bilinmeyen yüzey) değerlerden bağımsız taşınır.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
from osgeo import gdal, ogr, osr

from ..heat import crs as hcrs
from . import symbology as sym
from .errors import CartographyError

gdal.UseExceptions()
ogr.UseExceptions()

MAX_DISPLAY_CELLS = 30_000_000


@dataclass
class Provenance:
    kind: str                      # fixture | heat_result | data_source
    ident: dict[str, Any]          # kimlikler (yol İÇERMEZ)
    access: str                    # PUBLIC | RESTRICTED | UNKNOWN | SYNTHETIC
    license: str
    content_sha256: str
    attribution: dict[str, str] | None = None
    scientific_status: str | None = None
    approval_status: str | None = None
    limitations: list[str] = field(default_factory=list)
    gate: dict[str, Any] | None = None
    synthetic: bool = False

    def record(self) -> dict[str, Any]:
        return {"kind": self.kind, "ident": self.ident, "access": self.access, "license": self.license,
                "content_sha256": self.content_sha256, "scientific_status": self.scientific_status,
                "approval_status": self.approval_status, "limitations": list(self.limitations),
                "acceptance_gate": self.gate, "synthetic": self.synthetic}


@dataclass
class RasterLayer:
    layer_id: str
    role: str
    kind: str
    ds: gdal.Dataset
    band: int
    crs: osr.SpatialReference
    prov: Provenance
    nodata: float | None = None

    def __post_init__(self) -> None:
        gt = self.ds.GetGeoTransform(can_return_null=True)
        if gt is None:
            raise CartographyError("raster_without_geotransform", self.layer_id)
        if gt[2] != 0 or gt[4] != 0 or gt[1] <= 0 or gt[5] >= 0:
            raise CartographyError("unsupported_raster_orientation", self.layer_id)
        if not (1 <= self.band <= self.ds.RasterCount):
            raise CartographyError("invalid_band", self.layer_id)
        self.gt = gt
        b = self.ds.GetRasterBand(self.band)
        self.nodata = b.GetNoDataValue() if self.nodata is None else self.nodata

    @property
    def shape(self) -> tuple[int, int]:
        return self.ds.RasterYSize, self.ds.RasterXSize

    def bounds(self) -> tuple[float, float, float, float]:
        x0, dx, _, y0, _, dy = self.gt
        return x0, y0 + dy * self.ds.RasterYSize, x0 + dx * self.ds.RasterXSize, y0

    def grid_record(self) -> dict[str, Any]:
        b = self.ds.GetRasterBand(self.band)
        return {"crs_id": hcrs.crs_id(self.crs), "geotransform": [float(v) for v in self.gt],
                "size": [self.ds.RasterXSize, self.ds.RasterYSize], "dtype": gdal.GetDataTypeName(b.DataType),
                # NaN NoData (kayan noktalı bilimsel raster) kanonik JSON'da sayı olamaz → açık "NaN" belirteci
                "nodata": "NaN" if isinstance(self.nodata, float) and self.nodata != self.nodata else self.nodata,
                "orientation": "north_up",
                "pixel_registration": (self.ds.GetMetadataItem("AREA_OR_POINT") or "Area").lower(),
                "cell_size": [float(self.gt[1]), float(-self.gt[5])]}

    def same_grid(self, other: "RasterLayer") -> bool:
        return (self.shape == other.shape and all(abs(a - b) < 1e-9 for a, b in zip(self.gt, other.gt))
                and hcrs.equivalent(self.crs, other.crs))


@dataclass
class VectorLayer:
    layer_id: str
    role: str
    kind: str
    features: list[tuple[ogr.Geometry, dict[str, Any]]]
    crs: osr.SpatialReference
    prov: Provenance
    # kaynağın BİLDİRDİĞİ kapsam (ör. DATA tanımlayıcısı spatial_extent): bu alan dışında katman "bilgi yok" demektir,
    # "deniz/su yok" değil. {"geometry": ogr.Geometry (katman CRS'inde), "record": {...}} veya None (bilinmiyor)
    coverage: dict[str, Any] | None = None
    # MapSpec'te ``context_fallback`` bildirilen bağlam katmanı: yalnız diğer bağlam katmanlarının bildirilmiş kapsamı
    # DIŞINDA çizilir (ör. yerel deniz verisinin kapsamı bittiği yerde genelleştirilmiş küresel kaynak)
    context_fallback: bool = False

    def union(self) -> ogr.Geometry:
        geoms = [g for g, _ in self.features if g is not None and not g.IsEmpty()]
        if not geoms:
            raise CartographyError("empty_vector_layer", self.layer_id)
        u = geoms[0].Clone()
        for g in geoms[1:]:
            u = u.Union(g)
        return u

    def bounds(self) -> tuple[float, float, float, float]:
        xs0, xs1, ys0, ys1 = [], [], [], []
        for g, _ in self.features:
            if g is None or g.IsEmpty():
                continue
            a, b, c, d = g.GetEnvelope()
            xs0.append(a); xs1.append(b); ys0.append(c); ys1.append(d)
        if not xs0:
            raise CartographyError("empty_vector_layer", self.layer_id)
        return min(xs0), min(ys0), max(xs1), max(ys1)


def _mem_layer(features: list[ogr.Geometry], s: osr.SpatialReference) -> tuple[Any, Any]:
    drv = ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")
    ds = drv.CreateDataSource("mask")
    lyr = ds.CreateLayer("m", srs=s, geom_type=ogr.wkbUnknown)
    for g in features:
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    return ds, lyr


@dataclass
class DisplayRaster:
    rgba: np.ndarray
    extent: tuple[float, float, float, float]   # x0, x1, y0, y1 (imshow sırası)
    k: int
    idx: np.ndarray
    state: np.ndarray
    stats: dict[str, Any]


CODE_BASE = 1 << 16   # ön sınıflı kod: durum * CODE_BASE + (sınıf indeksi + 1); indeks −1 → 0
CLASS_STATES = (sym.VALID, sym.UNDER, sym.OVER)


def _block_state_mode(blk_s: np.ndarray, inside: np.ndarray, k: int, nc: int, n_codes: int) -> np.ndarray:
    """k×k blok çoğunluk durumu. Kaynak penceresinin dışındaki DOLGU hücreleri (son kısmi blok) oy vermez: aksi hâlde
    kenar sütunu/satırı dolgu çoğunluğuyla "veri yok" görünür ve raster kapsam kenarı sahte bir NoData çizgisi olarak
    okunur. Gerçek NoData hücreleri sayılmaya devam eder; tamamen dolgu bir blok (olmaz) NODATA kalır."""
    blk_in = inside.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
    s_counts = np.stack([((blk_s == c) & blk_in).sum(axis=1) for c in range(n_codes)])
    mode = np.argmax(s_counts, axis=0).astype(np.uint8)
    mode[s_counts.sum(axis=0) == 0] = sym.NODATA
    return mode


def _apply_raster_masks(state: np.ndarray, inside: np.ndarray, mv: np.ndarray | None, mq: np.ndarray | None) -> None:
    if mv is not None:
        state[(state == sym.VALID) & (mv == 0)] = sym.NODATA
    if mq is not None:
        state[inside & (mq != 0) & (state != sym.NODATA)] = sym.QUALITY_EXCLUDED


def classify_to_codes(th: RasterLayer, mapping: sym.ColorMapping, masks: dict[str, "RasterLayer"]
                      ) -> tuple[RasterLayer, dict[str, Any]]:
    """Kaynak kafeste maske + sınıflandırma (sınıflı/kategorik haritalar, farklı CRS'e taşımadan ÖNCE).

    Çıktı Int32 kod rasterıdır (``durum * CODE_BASE + sınıf + 1``); yeniden izdüşüm bu kodlar üzerinde çoğunluk
    (mode) ile yapılır. Böylece sınıf kapsamı kaynak çözünürlükte belirlenir, tek bir en yakın komşu hücreye bağlı
    kalmaz ve ham değerler hiçbir zaman yeniden örneklenmez. Okuma satır blokları hâlindedir (sınırlı bellek)."""
    for name, m in masks.items():
        if not th.same_grid(m):
            raise CartographyError("mask_grid_mismatch", name)
    H, W = th.shape
    out = gdal.GetDriverByName("MEM").Create("", W, H, 1, gdal.GDT_Int32)
    out.SetGeoTransform(th.gt)
    out.SetProjection(th.crs.ExportToWkt())
    band, ob = th.ds.GetRasterBand(th.band), out.GetRasterBand(1)
    mb = {name: m.ds.GetRasterBand(m.band) for name, m in masks.items()}
    step = max(1, 4_000_000 // max(1, W))
    smin, smax, nonfinite = math.inf, -math.inf, 0
    classes: set[int] = set()
    state_counts: dict[str, int] = {}
    for r in range(0, H, step):
        n = min(step, H - r)
        vals = band.ReadAsArray(0, r, W, n).astype(np.float64)
        fin = np.isfinite(vals)
        nonfinite += int((~fin).sum())
        valid = fin.copy()
        if th.nodata is not None and math.isfinite(th.nodata):
            valid &= vals != th.nodata
        state = np.where(valid, sym.VALID, sym.NODATA).astype(np.uint8)
        _apply_raster_masks(state, np.ones_like(valid),
                            mb["valid_data_mask"].ReadAsArray(0, r, W, n) if "valid_data_mask" in mb else None,
                            mb["quality_exclusion_mask"].ReadAsArray(0, r, W, n) if "quality_exclusion_mask" in mb else None)
        ok = state == sym.VALID
        if ok.any():
            smin, smax = min(smin, float(vals[ok].min())), max(smax, float(vals[ok].max()))
        idx, state = mapping.classify(vals, state)
        classes.update(int(x) for x in np.unique(idx[idx >= 0]))
        for s_, c_ in zip(*np.unique(state, return_counts=True)):
            nm = sym.STATE_NAMES[int(s_)]
            state_counts[nm] = state_counts.get(nm, 0) + int(c_)
        ob.WriteArray((state.astype(np.int64) * CODE_BASE + (idx.astype(np.int64) + 1)).astype(np.int32), 0, r)
    stats = {"source_min": smin if math.isfinite(smin) else None, "source_max": smax if math.isfinite(smax) else None,
             "non_finite_source_cells": nonfinite, "source_classes": sorted(classes),
             "source_grid_state_counts": dict(sorted(state_counts.items())),
             "classification_grid": th.grid_record()}
    return RasterLayer(th.layer_id, th.role, th.kind, out, 1, th.crs, th.prov), stats


def display_raster(th: RasterLayer, frame: tuple[float, float, float, float], target_px: int,
                   mapping: sym.ColorMapping, *, masks: dict[str, Any], vector_masks: dict[str, Any],
                   precoded: dict[str, Any] | None = None) -> DisplayRaster:
    """Aynı CRS'teki tematik rasterın çerçeve penceresi için görüntü rasterı. ``masks``: aynı kafesteki maske
    rasterları; ``vector_masks``: {"outside_domain": geom|None, "water": geom|None, "surface": geom|None}.
    ``precoded``: ``th`` bir ``classify_to_codes`` kod rasterıdır (kaynakta sınıflanmış, çoğunlukla taşınmış);
    değer ``classify_to_codes`` istatistikleridir. Bu durumda yalnız vektör maskeleri ve k×k çoğunluk uygulanır."""
    if precoded is not None and masks:
        raise CartographyError("precoded_raster_masks_already_applied")
    x0g, dx, _, y0g, _, dy = th.gt
    H, W = th.shape
    fx0, fy0, fx1, fy1 = frame
    c0 = max(0, int(math.floor((fx0 - x0g) / dx)))
    c1 = min(W, int(math.ceil((fx1 - x0g) / dx)))
    r0 = max(0, int(math.floor((y0g - fy1) / -dy)))
    r1 = min(H, int(math.ceil((y0g - fy0) / -dy)))
    if c1 <= c0 or r1 <= r0:
        raise CartographyError("thematic_raster_outside_map_frame", th.layer_id)
    wc, wr = c1 - c0, r1 - r0
    k = max(1, int(math.ceil(wc / max(1, target_px))))
    while (wc / k) * (wr / k) > MAX_DISPLAY_CELLS:
        k += 1
    nc, nr = int(math.ceil(wc / k)), int(math.ceil(wr / k))
    band = th.ds.GetRasterBand(th.band)
    mask_bands = {name: (m.ds.GetRasterBand(m.band), m) for name, m in masks.items()}
    for name, (_, m) in mask_bands.items():
        if not th.same_grid(m):
            raise CartographyError("mask_grid_mismatch", name)
    vec = {k_: v for k_, v in vector_masks.items() if v is not None}
    mem_layers = {name: _mem_layer([g], th.crs) for name, g in vec.items()}

    classify_at_source = mapping.kind in ("classified", "categorical")
    if precoded is not None and not classify_at_source:
        raise CartographyError("precoded_raster_requires_classes")
    out_state = np.zeros((nr, nc), dtype=np.uint8)
    out_val = np.full((nr, nc), np.nan)
    out_idx = np.full((nr, nc), -1, dtype=np.int32)
    src_counts = np.zeros(8, dtype=np.int64)
    src_min, src_max = math.inf, -math.inf
    nonfinite = 0
    src_classes: set[int] = set()
    sample: list[np.ndarray] = []
    n_codes = 8

    for br in range(nr):
        rr0 = r0 + br * k
        rows = min(k, r1 - rr0)
        block_w = nc * k
        vals = np.full((k, block_w), np.nan)
        raw = band.ReadAsArray(c0, rr0, wc, rows).astype(np.float64)
        vals[:rows, :wc] = raw
        state = np.full((k, block_w), sym.NODATA, dtype=np.uint8)
        inside = np.zeros((k, block_w), dtype=bool)
        inside[:rows, :wc] = True
        pre_idx = None
        if precoded is not None:
            codes = np.full((k, block_w), sym.NODATA * CODE_BASE, dtype=np.int64)
            codes[:rows, :wc] = raw.astype(np.int64)
            state = (codes // CODE_BASE).astype(np.uint8)
            pre_idx = (codes % CODE_BASE - 1).astype(np.int32)
        else:
            fin = np.isfinite(vals)
            nonfinite += int((~np.isfinite(raw)).sum())  # NaN/±Inf: geçerli veri gibi boyanmaz (NODATA durumu)
            valid = inside & fin
            if th.nodata is not None and math.isfinite(th.nodata):
                valid &= vals != th.nodata
            state[valid] = sym.VALID
            mv = mq = None
            if "valid_data_mask" in mask_bands:
                mv = np.zeros((k, block_w)); mv[:rows, :wc] = mask_bands["valid_data_mask"][0].ReadAsArray(c0, rr0, wc, rows)
            if "quality_exclusion_mask" in mask_bands:
                mq = np.zeros((k, block_w)); mq[:rows, :wc] = mask_bands["quality_exclusion_mask"][0].ReadAsArray(c0, rr0, wc, rows)
            _apply_raster_masks(state, inside, mv, mq)
        if mem_layers:
            bgt = (x0g + c0 * dx, dx, 0.0, y0g + rr0 * dy, 0.0, dy)
            for name, (_ds, lyr) in mem_layers.items():
                mds = gdal.GetDriverByName("MEM").Create("", block_w, k, 1, gdal.GDT_Byte)
                mds.SetGeoTransform(bgt)
                mds.SetProjection(th.crs.ExportToWkt())
                gdal.RasterizeLayer(mds, [1], lyr, burn_values=[1])
                m = mds.ReadAsArray().astype(bool)
                if name == "outside_domain":
                    state[inside & ~m] = sym.OUTSIDE_DOMAIN
                elif name == "water":
                    state[inside & m & (state != sym.OUTSIDE_DOMAIN)] = sym.WATER
                elif name == "surface":
                    state[inside & ~m & np.isin(state, CLASS_STATES)] = sym.UNKNOWN_SURFACE
        state[~inside] = sym.NODATA
        if pre_idx is not None:
            pre_idx[~np.isin(state, CLASS_STATES)] = -1
            # kaynak sayımları: sınıflamadan önceki anlamla (aralık dışı hücreler de geçerli veridir)
            cnt_state = np.where(np.isin(state, CLASS_STATES), sym.VALID, state)
        else:
            cnt_state = state
            v_ok = state == sym.VALID
            if v_ok.any():
                src_min = min(src_min, float(vals[v_ok].min())); src_max = max(src_max, float(vals[v_ok].max()))
                sample.append(vals[v_ok][:: max(1, int(v_ok.sum() // 2000))])
        for c in range(n_codes):
            src_counts[c] += int(((cnt_state == c) & inside).sum())
        if classify_at_source:
            idx, state = (pre_idx, state) if pre_idx is not None else mapping.classify(vals, state)
            src_classes.update(int(x) for x in np.unique(idx[idx >= 0]))
            # çoğunluk: sınıf indeksi (geçerli/uzatılmış hücreler) ve durum ayrı ayrı
            blk_i = idx.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
            blk_s = state.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
            s_mode = _block_state_mode(blk_s, inside, k, nc, n_codes)
            n_cls = len(mapping.classes)
            c_counts = np.stack([(blk_i == c).sum(axis=1) for c in range(n_cls)])
            c_mode = np.argmax(c_counts, axis=0).astype(np.int32)
            has = c_counts.sum(axis=0) > 0
            use_cls = np.isin(s_mode, (sym.VALID, sym.UNDER, sym.OVER)) & has
            out_state[br] = s_mode
            out_idx[br] = np.where(use_cls, c_mode, -1)
        else:
            blk_v = vals.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
            blk_s = state.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
            s_mode = _block_state_mode(blk_s, inside, k, nc, n_codes)
            vmask = blk_s == sym.VALID
            cnt = vmask.sum(axis=1)
            with np.errstate(invalid="ignore", divide="ignore"):
                mean = np.where(cnt > 0, np.where(vmask, blk_v, 0.0).sum(axis=1) / np.maximum(cnt, 1), np.nan)
            out_state[br] = s_mode
            out_val[br] = np.where(s_mode == sym.VALID, mean, np.nan)

    if not classify_at_source:
        out_idx, out_state = mapping.classify(out_val, out_state)
    rgba = mapping.colorize(out_idx, out_state)
    ex = (x0g + c0 * dx, x0g + (c0 + nc * k) * dx, y0g + (r0 + nr * k) * dy, y0g + r0 * dy)
    disp_valid = out_state == sym.VALID
    stats = {
        "window": {"col0": c0, "row0": r0, "cols": wc, "rows": wr}, "aggregation_factor_k": k,
        "display_size": [nc, nr], "display_cell_size": [dx * k, -dy * k],
        "source_counts": {sym.STATE_NAMES[c]: int(src_counts[c]) for c in range(n_codes) if src_counts[c]},
        "display_counts": {sym.STATE_NAMES[c]: int((out_state == c).sum()) for c in range(n_codes) if (out_state == c).any()},
        "source_min": src_min if math.isfinite(src_min) else None,
        "source_max": src_max if math.isfinite(src_max) else None,
        "display_min": float(np.nanmin(out_val[disp_valid])) if (not classify_at_source and disp_valid.any()) else None,
        "display_max": float(np.nanmax(out_val[disp_valid])) if (not classify_at_source and disp_valid.any()) else None,
        "source_classes": sorted(src_classes) if classify_at_source else None,
        "display_classes": sorted(int(x) for x in np.unique(out_idx[out_idx >= 0])),
        "class_counts": {str(int(c)): int(n) for c, n in zip(*np.unique(out_idx[(out_idx >= 0) & disp_valid],
                                                                         return_counts=True))},
        "resampling": ("source-resolution classification + k×k majority" if classify_at_source
                       else "k×k mean of VALID cells (mask-aware) then classification"),
        "non_finite_source_cells": nonfinite,
    }
    if precoded is not None:
        stats.update({k: precoded[k] for k in ("source_min", "source_max", "non_finite_source_cells", "source_classes")})
        stats["source_grid_state_counts"] = precoded.get("source_grid_state_counts", {})
        stats["classification_grid"] = precoded["classification_grid"]
        stats["source_counts_grid"] = "display reprojection grid (after mode reprojection of source classes)"
        stats["resampling"] = ("source-grid classification (raster masks applied at source) + mode reprojection of "
                               "joint state/class codes + k×k majority")
    stats["sample"] = np.concatenate(sample) if sample else np.empty(0)
    return DisplayRaster(rgba, ex, k, out_idx, out_state, stats)


def count_nonfinite(th: RasterLayer) -> dict[str, int]:
    """±Inf ve NaN hücre sayıları (satır blokları; sınırlı bellek)."""
    b = th.ds.GetRasterBand(th.band)
    H, W = th.shape
    nan = inf = 0
    step = max(1, 4_000_000 // max(1, W))
    for r in range(0, H, step):
        a = b.ReadAsArray(0, r, W, min(step, H - r)).astype(np.float64)
        nan += int(np.isnan(a).sum()); inf += int(np.isinf(a).sum())
    return {"nan": nan, "inf": inf}


def operation_warp_options(operation: dict[str, Any] | None) -> dict[str, Any]:
    """Kayıtlı ve yetkilendirilmiş koordinat işlemini GDAL Warp'a bağlar.

    ``transformation``: seçilen PROJ boru hattı (``coordinateOperation``) ve ballpark KAPALI; böylece uygulanan
    işlem manifestteki doğruluk/yetki kaydıyla aynıdır. ``conversion_only``/``identity``: ballpark kapalı (aynı datum).
    Yetkisiz işlem yalnız ``local_provisional_preview`` için ballpark ile uygulanır (çözümlemede kayıtlı)."""
    if operation is None:
        return {"transformerOptions": ["ALLOW_BALLPARK=NO"]}
    if not operation.get("authorized"):
        return {"transformerOptions": ["ALLOW_BALLPARK=YES"]}
    pipe = (operation.get("selected") or {}).get("proj_pipeline")
    if operation.get("kind") == "transformation":
        if not pipe:
            raise CartographyError("authorized_operation_not_bound", operation.get("layer_id"))
        return {"coordinateOperation": pipe, "transformerOptions": ["ALLOW_BALLPARK=NO"]}
    return {"transformerOptions": ["ALLOW_BALLPARK=NO"]}


def _frame_size(frame: tuple[float, float, float, float], target_px: int) -> tuple[int, int]:
    w = max(1, target_px)
    return w, max(1, int(round(w * (frame[3] - frame[1]) / (frame[2] - frame[0]))))


def warp_to_frame(th: RasterLayer, display: osr.SpatialReference, frame: tuple[float, float, float, float],
                  target_px: int, resample: str, operation: dict[str, Any] | None = None) -> RasterLayer:
    """Farklı CRS'teki rasterı görüntü kafesine taşır (yalnız yetkili koordinat işlemi sonrası çağrılır).
    ``operation``: çözümlemenin bu katman için kaydettiği koordinat işlemi (uygulanan işlem odur)."""
    w, h = _frame_size(frame, target_px)
    nd = th.nodata if th.nodata is not None else -3.4e38
    src_srs = th.crs.Clone(); src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    out = gdal.Warp("", th.ds, format="MEM", outputBounds=frame, width=w, height=h,
                    dstSRS=display.ExportToWkt(), srcSRS=src_srs.ExportToWkt(), resampleAlg=resample,
                    srcBands=[th.band], dstBands=[1], srcNodata=nd, dstNodata=nd, outputType=gdal.GDT_Float64,
                    **operation_warp_options(operation))
    return RasterLayer(th.layer_id, th.role, th.kind, out, 1, display, th.prov, nodata=nd)


def warp_codes_to_frame(codes: RasterLayer, display: osr.SpatialReference, frame: tuple[float, float, float, float],
                        target_px: int, operation: dict[str, Any] | None) -> RasterLayer:
    """``classify_to_codes`` kod rasterını çoğunluk (mode) ile görüntü kafesine taşır. Kaynak dışı alan NODATA kodu
    alır; kaynak NODATA/maske kodları da çoğunluğa katılır (yalnız geçerli hücreler sınıf kazanmaz)."""
    w, h = _frame_size(frame, target_px)
    src_srs = codes.crs.Clone(); src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    out = gdal.Warp("", codes.ds, format="MEM", outputBounds=frame, width=w, height=h,
                    dstSRS=display.ExportToWkt(), srcSRS=src_srs.ExportToWkt(), resampleAlg="mode",
                    srcBands=[codes.band], dstBands=[1], outputType=gdal.GDT_Int32,
                    warpOptions=[f"INIT_DEST={sym.NODATA * CODE_BASE}"], **operation_warp_options(operation))
    return RasterLayer(codes.layer_id, codes.role, codes.kind, out, 1, display, codes.prov)


def warp_mask_to_grid(mask: RasterLayer, like: RasterLayer, operation: dict[str, Any] | None) -> RasterLayer:
    """Maske rasterını tematik çıktı kafesine BİREBİR (aynı geotransform, boyut, CRS) en yakın komşu ile taşır.
    Maske kapsamı dışı: 0 (geçerli-veri maskesinde "geçersiz", kalite maskesinde "dışlanmamış")."""
    x0, y0, x1, y1 = like.bounds()
    src_srs = mask.crs.Clone(); src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    kw: dict[str, Any] = {}
    if mask.nodata is not None and math.isfinite(mask.nodata):
        kw["srcNodata"] = mask.nodata
    out = gdal.Warp("", mask.ds, format="MEM", outputBounds=(x0, y0, x1, y1), width=like.shape[1],
                    height=like.shape[0], dstSRS=like.crs.ExportToWkt(), srcSRS=src_srs.ExportToWkt(),
                    resampleAlg="near", srcBands=[mask.band], dstBands=[1], outputType=gdal.GDT_Float64,
                    warpOptions=["INIT_DEST=0"], **kw, **operation_warp_options(operation))
    out.SetGeoTransform(like.gt)
    b = out.GetRasterBand(1)
    if b.GetNoDataValue() is not None:
        b.DeleteNoDataValue()
    return RasterLayer(mask.layer_id, mask.role, mask.kind, out, 1, like.crs, mask.prov)
