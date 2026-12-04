"""Kartografik jeodezi: görüntü CRS'i, kapsam, graticule, gerçek kuzey ve jeodezik ölçek.

Bütün yardımcı hesaplar görüntü CRS'inin KENDİ coğrafi tabanında (``CloneGeogCS``) yapılır: izdüşümün tersi kesin
bir dönüşümdür; datum dönüşümü YOKTUR. Mesafeler PROJ/GeographicLib jeodezik çözümüyle (``GeodesicLength``)
ölçülür; derece hiçbir zaman metre sayılmaz. Antimeridyeni kesen ve |enlem| > 84° kapsamlar V1'de açıkça
desteklenmez (``CartographyError``).
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from osgeo import ogr, osr

from ..heat import crs as hcrs
from .errors import CartographyError

ogr.UseExceptions()
osr.UseExceptions()


def traditional(s: osr.SpatialReference) -> osr.SpatialReference:
    c = s.Clone()
    c.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return c


def geographic_base(display: osr.SpatialReference) -> osr.SpatialReference:
    g = osr.SpatialReference()
    g.CopyGeogCSFrom(display)
    return traditional(g)


class GeoFrame:
    """Görüntü CRS'i ↔ kendi coğrafi tabanı (kesin, datum dönüşümsüz)."""

    def __init__(self, display: osr.SpatialReference):
        if not (display.IsProjected() or display.IsGeographic()):
            raise CartographyError("unsupported_display_crs_type")
        self.display = traditional(display)
        self.geog = geographic_base(display)
        self._to_geo = osr.CoordinateTransformation(self.display, self.geog)
        self._from_geo = osr.CoordinateTransformation(self.geog, self.display)
        self.projected = bool(display.IsProjected())
        self.unit_m = display.GetLinearUnits() if self.projected else None

    def to_geo(self, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        out = []
        for x, y in pts:
            r = self._to_geo.TransformPoint(float(x), float(y))
            if not all(math.isfinite(v) for v in r[:2]):
                raise CartographyError("geographic_transform_non_finite")
            out.append((r[0], r[1]))
        return out

    def from_geo(self, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        out = []
        for lon, lat in pts:
            r = self._from_geo.TransformPoint(float(lon), float(lat))
            if not all(math.isfinite(v) for v in r[:2]):
                raise CartographyError("projection_non_finite")
            out.append((r[0], r[1]))
        return out

    def geodesic_m(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        """İki görüntü noktası arasındaki elipsoit üzeri jeodezik mesafe (m)."""
        (la, pa), (lb, pb) = self.to_geo([a, b])
        line = ogr.Geometry(ogr.wkbLineString)
        line.AddPoint_2D(la, pa); line.AddPoint_2D(lb, pb)
        line.AssignSpatialReference(self.geog)
        return float(line.GeodesicLength())

    def record(self) -> dict[str, Any]:
        return {"display_crs_id": hcrs.crs_id(self.display), "geographic_base_crs_id": hcrs.crs_id(self.geog),
                "geographic_base_name": self.geog.GetName(),
                "datum_transformation": "none (inverse projection to the display CRS's own geographic base)",
                "geodesic_engine": "OGR GeodesicLength (PROJ / GeographicLib)"}


def _densify_edges(b: Sequence[float], n: int) -> list[tuple[float, float]]:
    x0, y0, x1, y1 = b
    pts = []
    for i in range(n):
        t = i / n
        pts += [(x0 + (x1 - x0) * t, y0), (x1, y0 + (y1 - y0) * t), (x1 - (x1 - x0) * t, y1), (x0, y1 - (y1 - y0) * t)]
    return pts


def geographic_bounds(gf: GeoFrame, frame: Sequence[float], n: int = 64) -> tuple[float, float, float, float]:
    pts = gf.to_geo(_densify_edges(frame, n))
    lons = [p[0] for p in pts]; lats = [p[1] for p in pts]
    # çerçeve içinden de örnek: kenarda olmayan uç değerler (ör. kutup) için
    inner = gf.to_geo([(frame[0] + (frame[2] - frame[0]) * i / 8, frame[1] + (frame[3] - frame[1]) * j / 8)
                       for i in range(9) for j in range(9)])
    lons += [p[0] for p in inner]; lats += [p[1] for p in inner]
    if max(lons) - min(lons) > 180:
        raise CartographyError("antimeridian_extent_unsupported")
    from . import registry
    rules, _ = registry.qa_rules()
    lim = rules["geodesy"]["unsupported_abs_latitude_deg"]["value"]
    if max(abs(min(lats)), abs(max(lats))) > lim:
        raise CartographyError("polar_extent_unsupported", round(max(abs(min(lats)), abs(max(lats))), 3))
    return min(lons), min(lats), max(lons), max(lats)


def nice_step(span: float, candidates: Sequence[float], target: Sequence[int]) -> float:
    lo, hi = target
    best = None
    for s in candidates:
        n = span / s
        if lo <= n <= hi:
            best = s
            break  # en küçük adım ↔ en çok çizgi; adaylar artan sırada
    if best is None:  # aralığa giren yok: hedefe en yakın
        best = min(candidates, key=lambda s: abs(span / s - (lo + hi) / 2))
    return float(best)


def _frame_poly(frame: Sequence[float]) -> ogr.Geometry:
    x0, y0, x1, y1 = frame
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(ring)
    return p


def _lines(g: ogr.Geometry) -> list[list[tuple[float, float]]]:
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbLineString:
        return [[(g.GetX(i), g.GetY(i)) for i in range(g.GetPointCount())]]
    if t in (ogr.wkbMultiLineString, ogr.wkbGeometryCollection):
        out = []
        for i in range(g.GetGeometryCount()):
            out += _lines(g.GetGeometryRef(i))
        return out
    return []


def _points(g: ogr.Geometry) -> list[tuple[float, float]]:
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbPoint:
        return [(g.GetX(), g.GetY())]
    out = []
    for i in range(g.GetGeometryCount()):
        out += _points(g.GetGeometryRef(i))
    return out


def graticule(gf: GeoFrame, frame: Sequence[float], *, steps: Sequence[float], target: Sequence[int],
              densify: int) -> dict[str, Any]:
    """Gerçek meridyen/paralel çizgileri (eğri, yoğunlaştırılmış), çerçeveyle kırpılmış; etiket konumları çizgilerin
    çerçeve kenarlarıyla GERÇEK kesişimlerinden. Meridyenler üst/alt, paraleller sol/sağ kenarda etiketlenir."""
    lon0, lat0, lon1, lat1 = geographic_bounds(gf, frame)
    span = min(lon1 - lon0, lat1 - lat0)
    step = nice_step(span if span > 0 else 1.0, steps, target)
    poly = _frame_poly(frame)
    x0, y0, x1, y1 = frame
    eps = 1e-6 * max(x1 - x0, y1 - y0)
    edges = {"bottom": ((x0, y0), (x1, y0)), "top": ((x0, y1), (x1, y1)),
             "left": ((x0, y0), (x0, y1)), "right": ((x1, y0), (x1, y1))}

    def edge_line(name: str) -> ogr.Geometry:
        (a, b) = edges[name]
        ln = ogr.Geometry(ogr.wkbLineString)
        ln.AddPoint_2D(*a); ln.AddPoint_2D(*b)
        return ln

    out: dict[str, Any] = {"step_deg": step, "geographic_bounds": [lon0, lat0, lon1, lat1], "meridians": [],
                           "parallels": [], "labels": []}
    pad = step
    first_lon = math.floor((lon0 - pad) / step) * step
    first_lat = math.floor((lat0 - pad) / step) * step
    lons = [round(first_lon + i * step, 10) for i in range(int((lon1 + pad - first_lon) / step) + 2)]
    lats = [round(first_lat + i * step, 10) for i in range(int((lat1 + pad - first_lat) / step) + 2)]
    lat_lo, lat_hi = max(-89.0, lat0 - 2 * pad), min(89.0, lat1 + 2 * pad)
    lon_lo, lon_hi = lon0 - 2 * pad, lon1 + 2 * pad
    for kind, values in (("meridians", lons), ("parallels", lats)):
        for val in values:
            if kind == "meridians":
                geo = [(val, lat_lo + (lat_hi - lat_lo) * i / (densify - 1)) for i in range(densify)]
            else:
                geo = [(lon_lo + (lon_hi - lon_lo) * i / (densify - 1), val) for i in range(densify)]
            pts = gf.from_geo(geo)
            ln = ogr.Geometry(ogr.wkbLineString)
            for x, y in pts:
                ln.AddPoint_2D(x, y)
            clipped = ln.Intersection(poly)
            segs = [s for s in _lines(clipped) if len(s) >= 2]
            if not segs:
                continue
            out[kind].append({"value": val, "segments": segs})
            label_edges = ("bottom", "top") if kind == "meridians" else ("left", "right")
            for e in label_edges:
                hit = ln.Intersection(edge_line(e))
                for (hx, hy) in _points(hit):
                    # kenarın köşelerine çok yakın kesişimler etiketlenmez (köşe çakışması)
                    if e in ("bottom", "top") and (abs(hx - x0) < eps or abs(hx - x1) < eps):
                        continue
                    if e in ("left", "right") and (abs(hy - y0) < eps or abs(hy - y1) < eps):
                        continue
                    out["labels"].append({"axis": "lon" if kind == "meridians" else "lat", "value": val,
                                          "edge": e, "x": hx, "y": hy})
    out["labels"].sort(key=lambda d: (d["axis"], d["edge"], d["value"], d["x"], d["y"]))
    return out


def north_angle_deg(gf: GeoFrame, ref: tuple[float, float], dlat: float = 1e-3) -> float:
    """Grid kuzeyinden gerçek kuzeye açı (derece, saat yönünde pozitif): yerel meridyenin görüntü düzlemindeki
    yönü. İzdüşüm yakınsaması ve CRS eksen yönü dahildir. Harita döndürmesi V1'de 0'dır."""
    (lon, lat), = gf.to_geo([ref])
    sgn = 1.0 if lat + dlat <= 89.9 else -1.0
    (xa, ya), (xb, yb) = gf.from_geo([(lon, lat), (lon, lat + sgn * dlat)])
    dx, dy = (xb - xa) * sgn, (yb - ya) * sgn
    return math.degrees(math.atan2(dx, dy))


def north_angle_verification_deg(gf: GeoFrame, ref: tuple[float, float], step: float | None = None) -> float:
    """``north_angle_deg``'den BAĞIMSIZ doğrulama: ızgara kuzeyine küçük bir öteleme ters izdüşümle coğrafyaya
    taşınır ve elipsoit üzerinde yerel azimutu (meridyen/ilk düşey eğrilik yarıçapları M, N) hesaplanır. Izgara
    kuzeyinin azimutu α ise gerçek kuzey ızgara kuzeyinden saat yönünde −α'dır."""
    if step is None:
        step = 10.0 if gf.projected else 1e-4
    (l0, p0), (l1, p1) = gf.to_geo([ref, (ref[0], ref[1] + step)])
    a = gf.geog.GetSemiMajor()
    inv_f = gf.geog.GetInvFlattening()
    e2 = 0.0 if inv_f == 0 else (2 - 1 / inv_f) / inv_f
    phi = math.radians((p0 + p1) / 2)
    w = 1 - e2 * math.sin(phi) ** 2
    M = a * (1 - e2) / w ** 1.5
    N = a / math.sqrt(w)
    dl = (l1 - l0 + 540.0) % 360.0 - 180.0
    az = math.degrees(math.atan2(math.radians(dl) * math.cos(phi) * N, math.radians(p1 - p0) * M))
    return -az


def ground_per_display_unit(gf: GeoFrame, ref: tuple[float, float], half: float) -> float:
    a = (ref[0] - half, ref[1]); b = (ref[0] + half, ref[1])
    return gf.geodesic_m(a, b) / (2 * half)


def scale_bar(gf: GeoFrame, frame: Sequence[float], frame_width_mm: float, ref: tuple[float, float], *,
              nice_lengths: Sequence[float], target_fraction: Sequence[float], segments: int,
              split_first: bool = True) -> dict[str, Any]:
    """Referans konumunda yatay jeodezik ölçek. Uzunluk 'güzel' değerlerden, çubuk çerçeve genişliğinin hedef
    oranında seçilir. Ölçüm: çubuğun uç noktaları arasındaki jeodezik mesafe."""
    if not gf.projected:
        raise CartographyError("scale_bar_not_meaningful_for_geographic_display")
    width = frame[2] - frame[0]
    k = ground_per_display_unit(gf, ref, width * 0.05)
    lo, hi = target_fraction
    best = None
    for L in nice_lengths:
        frac = (L / k) / width
        if lo <= frac <= hi:
            best = L
    if best is None:
        best = min(nice_lengths, key=lambda L: abs((L / k) / width - (lo + hi) / 2))
    disp = best / k
    a = (ref[0] - disp / 2, ref[1]); b = (ref[0] + disp / 2, ref[1])
    measured = gf.geodesic_m(a, b)
    # çerçeve içinde ölçek değişimi (bilgi): 5×5 ızgarada yerel yatay ölçek
    ks = []
    for i in range(5):
        for j in range(5):
            p = (frame[0] + width * (0.1 + 0.2 * i), frame[1] + (frame[3] - frame[1]) * (0.1 + 0.2 * j))
            ks.append(ground_per_display_unit(gf, p, width * 0.02))
    var = (max(ks) - min(ks)) / k
    ticks = scale_ticks(best, segments, split_first=split_first)
    unit = "km" if best >= 1000 else "m"
    return {"length_m": float(best), "display_length": disp, "display_length_mm": disp / width * frame_width_mm,
            "reference_location_display": list(ref), "reference_location_geographic": list(gf.to_geo([ref])[0]),
            "measured_geodesic_m": measured, "relative_error": abs(measured - best) / best,
            "segments": len(ticks) - 1, "segment_m": ticks[-1] - ticks[-2], "ticks_m": ticks, "label_unit": unit,
            "scale_variation_within_frame": var}


def _is_round(v: float) -> bool:
    """1, 2 veya 5 × 10^k (yuvarlak bölüm aralığı)."""
    if v <= 0:
        return False
    e = math.floor(math.log10(v) + 1e-12)
    m = v / 10 ** e
    return any(abs(m - c) < 1e-9 for c in (1.0, 2.0, 5.0, 10.0))


def scale_ticks(length: float, max_segments: int = 5, *, split_first: bool = True) -> list[float]:
    """Ölçek çubuğu bölüm sınırları: ana aralık yuvarlak (1/2/5 × 10^k) ve uzunluğu tam böler; 2–``max_segments``
    bölüm, 4'e en yakın tercih (eşitlikte büyük aralık). Üç veya daha az ana bölümde ilk bölüm, yarısı da yuvarlaksa
    ikiye ayrılır (ör. 0, 5, 10, 20, 30 km). 6,25 / 18,75 gibi aralıklar oluşmaz; yuvarlak aralık yoksa tek bölüm."""
    cands = []
    for n in range(2, max(2, max_segments) + 1):
        s = length / n
        if _is_round(s):
            cands.append((abs(n - 4), -s, n, s))
    if not cands:
        return [0.0, float(length)]
    _, _, n, s = min(cands)
    ticks = [round(s * i, 9) for i in range(n + 1)]
    if split_first and n <= 3 and _is_round(s / 2):
        ticks = [0.0, round(s / 2, 9)] + ticks[1:]
    return ticks


def scale_denominator(gf: GeoFrame, frame: Sequence[float], frame_width_mm: float) -> float | None:
    if not gf.projected:
        return None
    ref = ((frame[0] + frame[2]) / 2, (frame[1] + frame[3]) / 2)
    k = ground_per_display_unit(gf, ref, (frame[2] - frame[0]) * 0.05)
    return (frame[2] - frame[0]) * k / (frame_width_mm / 1000.0)


def expand_to_aspect(bounds: Sequence[float], aspect_w_over_h: float) -> list[float]:
    """Kapsamı çerçeve oranına GENİŞLETİR (asla daraltmaz/esnetmez): geometri bozulmaz, tüm alan sığar."""
    x0, y0, x1, y1 = bounds
    w, h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if w / h < aspect_w_over_h:
        w = h * aspect_w_over_h
    else:
        h = w / aspect_w_over_h
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]
