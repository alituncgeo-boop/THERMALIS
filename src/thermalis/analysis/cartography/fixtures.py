"""Kamuya açık, SENTETİK test verisi (yalnız analitik fonksiyonlar; rastgelelik yok → platformdan bağımsız).

İki kurgusal çalışma alanı açık okyanusta konumlandırılır (gerçek kara yoktur):
- ``coastal``: UTM 24N (EPSG:32624), ~40° B / 35° K; çok parçalı ana kara + iki ada + göl deliği + koy.
- ``elongate``: özel (EPSG kodu olmayan) Enine Merkator CRS, International 1924 elipsoidi, ~10° D / 48° G; uzun,
  dar, delikli.
Hiçbir değer bilimsel gözlem değildir; her katman ``synthetic=True`` ve erişim ``SYNTHETIC`` ile işaretlenir.
"""

from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from typing import Any, Callable

import numpy as np
from osgeo import gdal, ogr, osr

from ..heat import crs as hcrs
from .errors import CartographyError
from .layers import Provenance, RasterLayer, VectorLayer

gdal.UseExceptions(); ogr.UseExceptions(); osr.UseExceptions()

LICENSE = "CC0-1.0 (THERMALIS synthetic test data)"
ATTRIBUTION = {"tr": "Sentetik test verisi (CC0; gerçek gözlem değildir)",
               "en": "Synthetic test data (CC0; not real observations)"}

ELONGATE_WKT = ('PROJCRS["Synthetic Transverse Mercator (test)",BASEGEOGCRS["Synthetic International 1924",'
                'DATUM["Synthetic datum (test)",ELLIPSOID["International 1924",6378388,297,LENGTHUNIT["metre",1]]],'
                'PRIMEM["Greenwich",0,ANGLEUNIT["degree",0.0174532925199433]]],CONVERSION["Synthetic TM 10E",'
                'METHOD["Transverse Mercator",ID["EPSG",9807]],PARAMETER["Latitude of natural origin",0,'
                'ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Longitude of natural origin",10,'
                'ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Scale factor at natural origin",1,'
                'SCALEUNIT["unity",1]],PARAMETER["False easting",500000,LENGTHUNIT["metre",1]],'
                'PARAMETER["False northing",10000000,LENGTHUNIT["metre",1]]],CS[Cartesian,2],'
                'AXIS["easting (E)",east,ORDER[1],LENGTHUNIT["metre",1]],'
                'AXIS["northing (N)",north,ORDER[2],LENGTHUNIT["metre",1]]]')

AREAS = {
    "coastal": {"crs": "EPSG:32624", "origin_lonlat": (-40.0, 35.0)},
    "elongate": {"crs": ELONGATE_WKT, "origin_lonlat": (10.0, -48.0)},
}


def _srs(defn: str) -> osr.SpatialReference:
    s = hcrs.parse(defn)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


@lru_cache(maxsize=None)
def origin(area: str) -> tuple[float, float]:
    a = AREAS[area]
    s = _srs(a["crs"])
    g = osr.SpatialReference(); g.CopyGeogCSFrom(s); g.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    x, y, _ = osr.CoordinateTransformation(g, s).TransformPoint(*a["origin_lonlat"])
    return round(x, -2), round(y, -2)


def _ring(pts: list[tuple[float, float]]) -> ogr.Geometry:
    r = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in pts + [pts[0]]:
        r.AddPoint_2D(x, y)
    return r


def _poly(pts: list[tuple[float, float]]) -> ogr.Geometry:
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(_ring(pts))
    return p


def _circle(cx: float, cy: float, r: float, n: int = 72) -> ogr.Geometry:
    return _poly([(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)])


def _rect(x0: float, y0: float, x1: float, y1: float) -> ogr.Geometry:
    return _poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


KM = 1000.0


@lru_cache(maxsize=None)
def _study_area_wkb(area: str) -> bytes:
    ox, oy = origin(area)
    if area == "coastal":
        n = 180
        pts = []
        for i in range(n):
            t = 2 * math.pi * i / n
            r = 22 * KM * (1 + 0.16 * math.sin(3 * t) + 0.09 * math.cos(5 * t + 0.6) + 0.04 * math.sin(11 * t))
            pts.append((ox + r * math.cos(t) * 1.25, oy + r * math.sin(t)))
        main = _poly(pts)
        main = main.Difference(_circle(ox + 2 * KM, oy - 25 * KM, 11 * KM))        # koy
        main = main.Difference(_circle(ox + 7 * KM, oy + 6 * KM, 3.2 * KM))        # göl (delik)
        g = ogr.Geometry(ogr.wkbMultiPolygon)
        for part in _parts(main):
            g.AddGeometry(part)
        g.AddGeometry(_circle(ox + 22 * KM, oy - 22 * KM, 2.6 * KM))               # ada
        g.AddGeometry(_circle(ox + 29 * KM, oy - 17 * KM, 0.9 * KM, 36))           # küçük ada
    else:
        pts = []
        n = 120
        for i in range(n):  # uzun, dar, hafif kıvrık şerit
            t = i / (n - 1)
            x = ox + (t - 0.5) * 70 * KM
            pts.append((x, oy + 5 * KM * math.sin(2 * math.pi * t) + 3.5 * KM))
        for i in range(n):
            t = 1 - i / (n - 1)
            x = ox + (t - 0.5) * 70 * KM
            pts.append((x, oy + 5 * KM * math.sin(2 * math.pi * t) - 3.5 * KM - 1.2 * KM * math.cos(6 * math.pi * t)))
        t_hole = 0.5 - 10 / 70  # x = ox − 10 km noktasında şerit ekseni
        p = _poly(pts).Difference(_circle(ox - 10 * KM, oy + 5 * KM * math.sin(2 * math.pi * t_hole), 1.4 * KM))
        g = ogr.Geometry(ogr.wkbMultiPolygon)
        for part in _parts(p):
            g.AddGeometry(part)
    return g.ExportToWkb()


def _parts(g: ogr.Geometry) -> list[ogr.Geometry]:
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbPolygon:
        return [g.Clone()]
    return [g.GetGeometryRef(i).Clone() for i in range(g.GetGeometryCount())
            if ogr.GT_Flatten(g.GetGeometryRef(i).GetGeometryType()) == ogr.wkbPolygon]


def study_area(area: str) -> ogr.Geometry:
    return ogr.CreateGeometryFromWkb(_study_area_wkb(area))


DISTRICT_NAMES = {
    "coastal": ["Çeltikova", "Işılköy", "İğdebaşı", "Şahinyurt", "Dağüstü", "Öztepe", "Ulubağ", "Yeniçam", "Gülsuyu-Sentetik"],
    "elongate": ["Kuzeyşerit", "Ortaçay", "Güneyburun", "Ilgın-Sentetik"],
}


def districts(area: str) -> list[tuple[ogr.Geometry, dict[str, Any]]]:
    sa = study_area(area)
    x0, x1, y0, y1 = sa.GetEnvelope()
    out = []
    names = DISTRICT_NAMES[area]
    if area == "coastal":
        nx, ny = 3, 3
        cells = [(i, j) for j in range(ny) for i in range(nx)]
    else:
        nx, ny = 4, 1
        cells = [(i, 0) for i in range(nx)]
    w, h = (x1 - x0) / nx, (y1 - y0) / ny
    for n, (i, j) in enumerate(cells):
        part = sa.Intersection(_rect(x0 + i * w - 1, y0 + j * h - 1, x0 + (i + 1) * w + (1 if i == nx - 1 else 0),
                                     y0 + (j + 1) * h + (1 if j == ny - 1 else 0)))
        if part.IsEmpty():
            continue
        out.append((part, {"name": names[n], "district_id": f"D{n + 1:02d}",
                           "density": round(2000 + 900 * math.sin(n * 1.7) + 400 * n, 1)}))
    return out


def country(area: str) -> ogr.Geometry:
    """Konum haritası için kurgusal 'ülke': çalışma alanını kapsayan büyük, düzensiz poligon."""
    ox, oy = origin(area)
    n = 90
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        r = 260 * KM * (1 + 0.22 * math.sin(2 * t + 0.3) + 0.12 * math.cos(5 * t))
        pts.append((ox + 120 * KM + r * math.cos(t) * 1.8, oy + 40 * KM + r * math.sin(t) * 0.8))
    return _poly(pts).Union(study_area(area).Buffer(2 * KM))


def sea(area: str) -> ogr.Geometry:
    sa = study_area(area)
    x0, x1, y0, y1 = sa.GetEnvelope()
    pad = 60 * KM
    return _rect(x0 - pad, y0 - pad, x1 + pad, y1 + pad).Difference(sa.Buffer(0))


def place_names(area: str) -> list[tuple[ogr.Geometry, dict[str, Any]]]:
    sa = study_area(area)
    x0, x1, y0, y1 = sa.GetEnvelope()
    p = ogr.Geometry(ogr.wkbPoint)
    p.AddPoint_2D((x0 + x1) / 2 + 0.05 * (x1 - x0), y0 - 0.02 * (y1 - y0))
    return [(p, {"name_tr": "Sentetik Deniz", "name_en": "Synthetic Sea", "class": "sea"})]


# --- rasterlar ---------------------------------------------------------------------------------------------------------

def _grid(area: str, cell: float = 100.0, pad: float = 3 * KM) -> tuple[tuple[float, ...], int, int]:
    x0, x1, y0, y1 = study_area(area).GetEnvelope()
    gx0 = math.floor((x0 - pad) / cell) * cell
    gy1 = math.ceil((y1 + pad) / cell) * cell
    w = int(math.ceil((x1 + pad - gx0) / cell)); h = int(math.ceil((gy1 - (y0 - pad)) / cell))
    return (gx0, cell, 0.0, gy1, 0.0, -cell), w, h


def _coords(area: str, cell: float = 100.0) -> tuple[np.ndarray, np.ndarray, tuple[float, ...]]:
    gt, w, h = _grid(area, cell)
    xs = gt[0] + (np.arange(w) + 0.5) * gt[1]
    ys = gt[3] + (np.arange(h) + 0.5) * gt[5]
    X, Y = np.meshgrid(xs, ys)
    ox, oy = origin(area)
    return (X - ox) / KM, (Y - oy) / KM, gt


def _thermal(X: np.ndarray, Y: np.ndarray, shift: float = 0.0) -> np.ndarray:
    core = 9.5 * np.exp(-((X + 4) ** 2 + (Y + 3) ** 2) / (2 * 8.0 ** 2))
    core2 = 5.0 * np.exp(-((X - 14) ** 2 + (Y + 12) ** 2) / (2 * 4.0 ** 2))
    waves = 2.6 * np.sin(X / 5.3) * np.cos(Y / 4.1) + 1.2 * np.sin((X + Y) / 2.2)
    grad = -0.12 * Y
    return 25.0 + core + core2 + waves + grad + shift


def _cloud(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    return ((X - 14) / 7.5) ** 2 + ((Y - 10) / 4.0) ** 2 <= 1.0


def _quality(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    return ((X + 18) / 4.0) ** 2 + ((Y - 2) / 6.0) ** 2 <= 1.0


RASTER_FIXTURES: dict[str, Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, float | None, str]]] = {
    "lst": lambda X, Y: (np.where(_cloud(X, Y), -9999.0, _thermal(X, Y)), -9999.0, "Float32"),
    "lst_b": lambda X, Y: (np.where(_cloud(X, Y), -9999.0, _thermal(X, Y, shift=1.8) - 0.04 * X), -9999.0, "Float32"),
    "anomaly": lambda X, Y: (_thermal(X, Y) - 29.0, -9999.0, "Float32"),
    "landcover": lambda X, Y: (np.select([_thermal(X, Y) > 31, _thermal(X, Y) > 26.5, np.sin(X / 3) > 0.6],
                                         [1, 3, 4], 2).astype(float), 0.0, "Byte"),
    "rank": lambda X, Y: (np.clip(np.floor((_thermal(X, Y) - 18) / 4.5) + 1, 1, 5), 0.0, "Byte"),
    "flag": lambda X, Y: ((_thermal(X, Y) > 30).astype(float), 255.0, "Byte"),
    "direction": lambda X, Y: ((np.degrees(np.arctan2(Y, X)) + 360) % 360, -9999.0, "Float32"),
    "stderr": lambda X, Y: (0.2 + 2.3 * (1 - np.exp(-((X - 10) ** 2 + (Y - 8) ** 2) / 200)), -9999.0, "Float32"),
    "quality_mask": lambda X, Y: (_quality(X, Y).astype(float), None, "Byte"),
    "dem": lambda X, Y: (np.clip(180 + 160 * np.sin(X / 6) * np.cos(Y / 7) + 4 * (Y + 25), 0, None), -9999.0, "Float32"),
    "all_nodata": lambda X, Y: (np.full(X.shape, -9999.0), -9999.0, "Float32"),
    "constant": lambda X, Y: (np.full(X.shape, 27.0), -9999.0, "Float32"),
    "outlier": lambda X, Y: (np.where((np.abs(X - 3) < 0.15) & (np.abs(Y) < 0.15), 950.0, _thermal(X, Y)), -9999.0, "Float32"),
    "nan_inf": lambda X, Y: (np.where(_cloud(X, Y), np.nan, np.where(_quality(X, Y), np.inf, _thermal(X, Y))), None, "Float32"),
    "negative": lambda X, Y: (_thermal(X, Y) - 40.0, -9999.0, "Float32"),
    "blocks": lambda X, Y: (np.select([X < -10, X < 0, X < 10], [19.0, 24.0, 33.0], 39.0), -9999.0, "Float32"),
}

GDAL_TYPES = {"Float32": gdal.GDT_Float32, "Byte": gdal.GDT_Byte}


def _raster(area: str, name: str) -> tuple[gdal.Dataset, str]:
    X, Y, gt = _coords(area)
    arr, nodata, dtype = RASTER_FIXTURES[name](X, Y)
    ds = gdal.GetDriverByName("MEM").Create("", X.shape[1], X.shape[0], 1, GDAL_TYPES[dtype])
    ds.SetGeoTransform(gt)
    ds.SetProjection(_srs(AREAS[area]["crs"]).ExportToWkt())
    b = ds.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(nodata)
    b.WriteArray(arr.astype(np.float32 if dtype == "Float32" else np.uint8))
    h = hashlib.sha256(b.ReadAsArray().tobytes()).hexdigest()
    return ds, h


def _prov(fid: str, sha: str) -> Provenance:
    return Provenance(kind="fixture", ident={"fixture_id": fid}, access="SYNTHETIC", license=LICENSE,
                      content_sha256=sha, attribution=ATTRIBUTION, scientific_status="SYNTHETIC_FIXTURE",
                      approval_status="NOT_APPLICABLE", limitations=["synthetic test data; not a scientific observation"],
                      synthetic=True)


def _wkb_sha(feats: list[tuple[ogr.Geometry, dict[str, Any]]]) -> str:
    h = hashlib.sha256()
    for g, a in feats:
        h.update(g.ExportToIsoWkb()); h.update(repr(sorted(a.items())).encode("utf-8"))
    return h.hexdigest()


VECTOR_FIXTURES = ("study_area", "districts", "country", "sea", "names", "lake")


def list_fixtures() -> list[str]:
    out = []
    for area in AREAS:
        out += [f"synthetic.{area}.{n}" for n in VECTOR_FIXTURES]
        out += [f"synthetic.{area}.{n}" for n in RASTER_FIXTURES]
    out += ["synthetic.coastal.lst_utm25", "synthetic.coastal.no_crs", "synthetic.coastal.rotated"]
    return out


def load(fid: str, *, layer_id: str, role: str, kind: str, band: int = 1) -> RasterLayer | VectorLayer:
    """Sentetik katman. Bilinmeyen kimlik → ``unknown_fixture`` (dosya yolu veya URL kabul edilmez)."""
    parts = fid.split(".")
    if len(parts) != 3 or parts[0] != "synthetic" or parts[1] not in AREAS:
        raise CartographyError("unknown_fixture", fid)
    area, name = parts[1], parts[2]
    s = _srs(AREAS[area]["crs"])
    if name in VECTOR_FIXTURES:
        if name == "study_area":
            feats = [(study_area(area), {"name": "Synthetic study area"})]
        elif name == "districts":
            feats = districts(area)
        elif name == "country":
            feats = [(country(area), {"name_tr": "Sentetik Ülke", "name_en": "Synthetic Country"})]
        elif name == "sea":
            feats = [(sea(area), {"name_tr": "Sentetik Deniz", "name_en": "Synthetic Sea"})]
        elif name == "names":
            feats = place_names(area)
        else:  # lake = study area holes
            sa = study_area(area)
            feats = []
            for p in _parts(sa):
                for i in range(1, p.GetGeometryCount()):
                    hole = ogr.Geometry(ogr.wkbPolygon); hole.AddGeometry(p.GetGeometryRef(i).Clone())
                    feats.append((hole, {"name": "lake"}))
        return VectorLayer(layer_id, role, kind, feats, s, _prov(fid, _wkb_sha(feats)))
    if name in RASTER_FIXTURES:
        ds, sha = _raster(area, name)
        return RasterLayer(layer_id, role, kind, ds, band, s, _prov(fid, sha))
    if area == "coastal" and name == "lst_utm25":   # aynı alan, farklı CRS (UTM 25N): yeniden izdüşüm testi
        src, sha = _raster(area, "landcover")
        t = _srs("EPSG:32625")
        ds = gdal.Warp("", src, format="MEM", dstSRS=t.ExportToWkt(), xRes=100, yRes=100, resampleAlg="near",
                       targetAlignedPixels=True)
        return RasterLayer(layer_id, role, kind, ds, band, t, _prov(fid, sha))
    if area == "coastal" and name == "no_crs":
        ds, sha = _raster(area, "lst")
        ds.SetProjection("")
        raise CartographyError("missing_crs", fid)
    if area == "coastal" and name == "rotated":
        ds, sha = _raster(area, "lst")
        gt = list(ds.GetGeoTransform()); gt[2] = 5.0
        ds.SetGeoTransform(gt)
        return RasterLayer(layer_id, role, kind, ds, band, s, _prov(fid, sha))
    raise CartographyError("unknown_fixture", fid)
