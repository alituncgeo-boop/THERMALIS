"""CP00-C/D — idari geometri QA, mekânsal kimlik, alan alanı ve kara/su bölümlemesi (OGR/GEOS).

Kurallar:
- Kaynak geometriler değişmez; onarım yalnız kayıtlı türetilmiş çalışma kopyasında yapılır (``MakeValid``), öncesi/sonrası
  geçerlilik, alan ve tip değişimi kaydedilir. Tampon/snap ile sorun gizleme yoktur; kayıt silinmez.
- Şehir toplamı union ile çift sayımsız; idari birim toplamları kimliği korur ve çakışma ayrıca raporlanır.
- Eşlenmemiş su alanının tümleyeni **doğrulanmış kara değildir**: "provisional land" (su olarak haritalanmamış) olarak
  ayrı etiketlenir.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from osgeo import ogr, osr

from .numerics import AreaErrorBudget

ogr.UseExceptions()


class GeometryError(ValueError):
    pass


@dataclass
class Feature:
    fid: int
    attrs: dict[str, Any]
    geom: ogr.Geometry | None
    analytical_id: str | None = None
    unit_type: str | None = None
    repaired: bool = False
    notes: list[str] = field(default_factory=list)
    linearization: dict[str, Any] | None = None
    curve_geom: ogr.Geometry | None = None  # özgün eğri geometri (yalnız yakınsama analizi için; kaynak değişmez)


def arc_radii(g: ogr.Geometry) -> list[float]:
    """Eğri geometrideki her yayın (CircularString üçlüsü) çember yarıçapı; kiriş sapması = R(1−cos(θ/2))."""
    out: list[float] = []

    def walk(x: ogr.Geometry) -> None:
        if ogr.GT_Flatten(x.GetGeometryType()) == ogr.wkbCircularString:
            pts = [(x.GetX(i), x.GetY(i)) for i in range(x.GetPointCount())]
            for i in range(0, len(pts) - 2, 2):
                (ax, ay), (bx, by), (cx, cy) = pts[i], pts[i + 1], pts[i + 2]
                # ölçek kararlılığı için ilk noktaya göre yerel koordinat
                bx, by, cx, cy = bx - ax, by - ay, cx - ax, cy - ay
                d = 2 * (bx * cy - by * cx)
                if abs(d) < 1e-12:
                    continue
                ux = (cy * (bx * bx + by * by) - by * (cx * cx + cy * cy)) / d
                uy = (bx * (cx * cx + cy * cy) - cx * (bx * bx + by * by)) / d
                out.append(math.hypot(ux, uy))
        else:
            for i in range(x.GetGeometryCount()):
                walk(x.GetGeometryRef(i))

    walk(g)
    return out


def chord_deviation_m(radius: float, step_deg: float) -> float:
    """Yay adımı θ ile en büyük kiriş-yay sapması (sagitta)."""
    return radius * (1 - math.cos(math.radians(step_deg) / 2))


def open_layer(path: Path | str, layer: str) -> tuple[ogr.DataSource, ogr.Layer]:
    ds = ogr.Open(str(path), 0)  # salt okunur
    if ds is None:
        raise GeometryError(f"cannot_open:{layer}")
    lyr = ds.GetLayerByName(layer)
    if lyr is None:
        raise GeometryError(f"layer_not_found:{layer}")
    return ds, lyr


def read_features(path: Path | str, layer: str, fields: Sequence[str] | None = None,
                  warnings: list[str] | None = None, arc_step_deg: float = 0.25,
                  source_area_field: str | None = None) -> tuple[list[Feature], str]:
    """Katmanı belleğe okur (kaynak değişmez). Döner: (özellikler, katman CRS WKT'si).

    Eğri geometriler (CurvePolygon/MultiSurface; FileGDB gerçek yayları) GEOS işlemlerinden önce ``arc_step_deg`` adımıyla
    AÇIKÇA doğrusallaştırılır; hiçbir özellik sessizce dışarıda kalmaz. Her eğri özellik için yaklaşım hatası
    ``|A(step) − A(step/2)|`` ile tahmin edilir ve ``linearization`` alanında kaydedilir. ``source_area_field`` verilirse
    (ör. ArcGIS ``Shape_Area``: gerçek yay alanı) bağımsız karşılaştırma için okunur.
    ``warnings`` verilirse okuyucu uyarıları (ör. kapanmamış halka) toplanır.
    """
    feats, wkt = _read_with_warnings(path, layer, fields, warnings, source_area_field)
    for f in feats:
        g = f.geom
        if g is not None and not g.IsEmpty() and g.HasCurveGeometry():
            lin = g.GetLinearGeometry(arc_step_deg)
            half = g.GetLinearGeometry(arc_step_deg / 2)
            f.linearization = {"step_deg": arc_step_deg, "ogr_curve_area_m2": g.GetArea(), "linear_area_m2": lin.GetArea(),
                               "error_estimate_m2": abs(lin.GetArea() - half.GetArea()),
                               "source_area_m2": f.attrs.get(source_area_field) if source_area_field else None}
            f.curve_geom = g
            f.geom = lin
            f.notes.append("curve_linearized")
    return feats, wkt


def _read_with_warnings(path: Path | str, layer: str, fields: Sequence[str] | None, warnings: list[str] | None,
                        source_area_field: str | None) -> tuple[list[Feature], str]:
    if source_area_field and fields is not None and source_area_field not in fields:
        fields = [*fields, source_area_field]
    from osgeo import gdal

    collected: list[str] = []

    def handler(cls: int, _no: int, msg: str) -> None:
        if cls in (gdal.CE_Warning, gdal.CE_Debug):
            collected.append(msg)

    gdal.PushErrorHandler(handler)
    try:
        return _read(path, layer, fields)
    finally:
        gdal.PopErrorHandler()
        if warnings is not None:
            warnings.extend(sorted(set(collected)))


def _read(path: Path | str, layer: str, fields: Sequence[str] | None) -> tuple[list[Feature], str]:
    ds, lyr = open_layer(path, layer)
    srs = lyr.GetSpatialRef()
    wkt = srs.ExportToWkt() if srs else ""
    defn = lyr.GetLayerDefn()
    names = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
    want = list(fields) if fields else names
    missing = [f for f in want if f not in names]
    if missing:
        raise GeometryError(f"missing_fields:{missing}")
    out = []
    for f in lyr:
        g = f.GetGeometryRef()
        out.append(Feature(fid=f.GetFID(), attrs={k: (f.GetField(k) if f.IsFieldSet(k) and not f.IsFieldNull(k) else None) for k in want},
                           geom=g.Clone() if g is not None else None))
    ds = None
    return out, wkt


# --- tek özellik QA -------------------------------------------------------------------------------------------

def _ring_stats(g: ogr.Geometry) -> tuple[int, int]:
    """(parça sayısı, iç halka/delik sayısı) — Polygon/MultiPolygon."""
    t = ogr.GT_Flatten(g.GetGeometryType())
    polys = [g] if t == ogr.wkbPolygon else [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())] if t == ogr.wkbMultiPolygon else []
    holes = sum(max(0, p.GetGeometryCount() - 1) for p in polys)
    return len(polys), holes


def feature_qa(f: Feature) -> dict[str, Any]:
    g = f.geom
    if g is None:
        return {"fid": f.fid, "null_geometry": True}
    if g.IsEmpty():
        return {"fid": f.fid, "null_geometry": False, "empty": True}
    parts, holes = _ring_stats(g)
    return {"fid": f.fid, "null_geometry": False, "empty": False, "valid": bool(g.IsValid()),
            "geometry_type": g.GetGeometryName(), "parts": parts, "holes": holes,
            "area_m2": g.GetArea(), "perimeter_m": g.Boundary().Length()}


def geometry_hash(g: ogr.Geometry) -> str:
    """Tam kopya geometri adayı: normalize edilmiş WKB özeti (eşitlik ayrıca ``Equals`` ile doğrulanır)."""
    n = g.Clone()
    try:
        n = n.Normalize() or n
    except (AttributeError, RuntimeError):
        pass
    return hashlib.sha256(bytes(n.ExportToIsoWkb())).hexdigest()


def layer_qa(features: Sequence[Feature], *, id_field: str | None, stable_id_field: str | None) -> dict[str, Any]:
    rows = [feature_qa(f) for f in features]
    ids = Counter(f.attrs.get(id_field) for f in features if id_field and f.attrs.get(id_field) is not None)
    sids = Counter(f.attrs.get(stable_id_field) for f in features if stable_id_field and f.attrs.get(stable_id_field) is not None)
    by_hash: dict[str, list[Feature]] = defaultdict(list)
    for f in features:
        if f.geom is not None and not f.geom.IsEmpty():
            by_hash[geometry_hash(f.geom)].append(f)
    dup_geom = [[x.fid for x in grp] for grp in by_hash.values() if len(grp) > 1 and all(grp[0].geom.Equals(x.geom) for x in grp[1:])]
    return {
        "feature_count": len(features),
        "null_geometries": sum(1 for r in rows if r.get("null_geometry")),
        "empty_geometries": sum(1 for r in rows if r.get("empty")),
        "invalid_geometries": [r["fid"] for r in rows if r.get("valid") is False],
        "multipart_features": sum(1 for r in rows if r.get("parts", 0) > 1),
        "features_with_holes": sum(1 for r in rows if r.get("holes", 0) > 0),
        "total_holes": sum(r.get("holes", 0) for r in rows),
        "id_field": id_field,
        "null_ids": sum(1 for f in features if id_field and f.attrs.get(id_field) is None),
        "unique_non_null_ids": len(ids),
        "duplicate_ids": sorted([k for k, c in ids.items() if c > 1], key=str),
        "stable_id_field": stable_id_field,
        "null_stable_ids": sum(1 for f in features if stable_id_field and f.attrs.get(stable_id_field) is None),
        "duplicate_stable_ids": sorted([k for k, c in sids.items() if c > 1], key=str),
        "duplicate_geometries": dup_geom,
        "area_sum_m2": math.fsum(r.get("area_m2", 0.0) for r in rows),
        "perimeter_sum_m": math.fsum(r.get("perimeter_m", 0.0) for r in rows),
        "curve_features_linearized": sum(1 for f in features if f.linearization),
        "linearization_error_estimate_m2": math.fsum(f.linearization["error_estimate_m2"] for f in features if f.linearization),
        "per_feature": rows,
    }


# --- onarım (yalnız çalışma kopyası) -------------------------------------------------------------------------------

def repair_invalid(features: Sequence[Feature], max_rel_area_change: float = 1e-6,
                   coordinate_resolution_m: float | None = None) -> list[dict[str, Any]]:
    """Geçersiz geometrileri GEOS ``MakeValid`` ile çalışma kopyasında onarır; kaynak nesneye dokunmaz.

    Özellik başına eşik = max(``max_rel_area_change``, P·δ/A): geçerli bir onarım alanı kaynak koordinat nicemlemesinin
    (δ = koordinat çözünürlüğü, P çevre) ötesinde değiştirmemelidir. Eşiği aşan veya alanı tanımsız onarım REDDEDİLİR.
    """
    log = []
    for f in features:
        g = f.geom
        if g is None or g.IsEmpty() or g.IsValid():
            continue
        before = g.GetArea()
        fixed = g.MakeValid()
        polys = _polygonal_part(fixed)
        after = polys.GetArea() if polys is not None else 0.0
        rel = abs(after - before) / before if before else math.inf
        quant = (g.Boundary().Length() * coordinate_resolution_m / before) if (coordinate_resolution_m and before) else 0.0
        threshold = max(max_rel_area_change, quant)
        accepted = polys is not None and polys.IsValid() and rel <= threshold
        entry = {"fid": f.fid, "analytical_id": f.analytical_id, "operation": "GEOS MakeValid (linework) + polygonal extraction",
                 "valid_before": False, "valid_after": bool(polys is not None and polys.IsValid()),
                 "type_before": g.GetGeometryName(), "type_after": polys.GetGeometryName() if polys is not None else None,
                 "area_before_m2": before, "area_after_m2": after, "relative_area_change": rel,
                 "accepted": accepted, "threshold_relative_area_change": threshold,
                 "threshold_rule": "max(policy_floor, perimeter*coordinate_resolution/area)"}
        if accepted:
            f.geom = polys
            f.repaired = True
        else:
            f.notes.append("repair_rejected")
        log.append(entry)
    return log


def _polygonal_part(g: ogr.Geometry | None) -> ogr.Geometry | None:
    if g is None:
        return None
    if g.HasCurveGeometry():
        raise GeometryError("curve_geometry_must_be_linearized_explicitly")  # sessiz düşürme yok
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
        return g
    if t == ogr.wkbGeometryCollection:
        mp = ogr.Geometry(ogr.wkbMultiPolygon)
        for i in range(g.GetGeometryCount()):
            sub = _polygonal_part(g.GetGeometryRef(i))
            if sub is None:
                continue
            if ogr.GT_Flatten(sub.GetGeometryType()) == ogr.wkbPolygon:
                mp.AddGeometry(sub)
            else:
                for j in range(sub.GetGeometryCount()):
                    mp.AddGeometry(sub.GetGeometryRef(j))
        return mp if mp.GetGeometryCount() else None
    return None


# --- ilişkiler ----------------------------------------------------------------------------------------------------

def empty() -> ogr.Geometry:
    return ogr.Geometry(ogr.wkbMultiPolygon)


def poly(g: ogr.Geometry | None) -> ogr.Geometry:
    """Overlay sonucunun alansal kısmı (çizgi/nokta artıkları alan taşımaz). Boşsa boş MultiPolygon."""
    p = _polygonal_part(g)
    return p if p is not None else empty()


def area(g: ogr.Geometry | None) -> float:
    """Alan YALNIZ alansal kısımdan ölçülür.

    Dikkat: OGR ``GetArea()`` kapalı bir LINESTRING için çevrelediği alanı döndürür. Yalnız sınırda değen iki poligonun
    kesişimi (ör. delik ↔ göl) kapalı çizgi olabilir ve doğrudan ``GetArea()`` sahte alan verir. Tüm overlay alanları bu
    fonksiyonla ölçülür.
    """
    return poly(g).GetArea()


def union_all(geoms: Iterable[ogr.Geometry]) -> ogr.Geometry:
    """Çift sayımsız birleşim (GEOS cascaded union)."""
    mp = ogr.Geometry(ogr.wkbMultiPolygon)
    for g in geoms:
        if g is None or g.IsEmpty():
            continue
        p = _polygonal_part(g)
        if p is None:
            continue
        if ogr.GT_Flatten(p.GetGeometryType()) == ogr.wkbPolygon:
            mp.AddGeometry(p)
        else:
            for i in range(p.GetGeometryCount()):
                mp.AddGeometry(p.GetGeometryRef(i))
    if mp.GetGeometryCount() == 0:
        return ogr.Geometry(ogr.wkbMultiPolygon)
    return mp.UnionCascaded()


def _env_overlap(a: tuple, b: tuple) -> bool:
    return not (a[1] < b[0] or b[1] < a[0] or a[3] < b[2] or b[3] < a[2])


def pairwise_overlaps(features: Sequence[Feature], min_area_m2: float, *, label: str = "id") -> list[dict[str, Any]]:
    """İkili poligon kesişimleri; sayım kuralı: kesişim alanı > ``min_area_m2`` (kesin büyüktür)."""
    items = [(f, f.geom.GetEnvelope()) for f in features if f.geom is not None and not f.geom.IsEmpty()]
    items.sort(key=lambda t: t[1][0])
    out = []
    for i, (fa, ea) in enumerate(items):
        for fb, eb in items[i + 1:]:
            if eb[0] > ea[1]:
                break
            if not _env_overlap(ea, eb):
                continue
            inter = fa.geom.Intersection(fb.geom)
            a_m2 = area(inter)
            if a_m2 > min_area_m2:
                a, b = sorted([fa, fb], key=lambda f: f.fid)
                out.append({"fid_a": a.fid, "fid_b": b.fid, "id_a": a.analytical_id, "id_b": b.analytical_id,
                            "area_m2": a_m2, "_geom": poly(inter)})
    out.sort(key=lambda r: (r["fid_a"], r["fid_b"]))
    return out


def outside_parent(children: Sequence[Feature], parents: dict[Any, Feature], parent_key: str,
                   min_area_m2: float) -> dict[str, Any]:
    """Ebeveyn ilişkisi ve ebeveyn dışı alan. Ebeveyni olmayan/çözülemeyen çocuk ayrı raporlanır (sessizce atanmaz)."""
    unresolved, outside = [], []
    for c in children:
        key = c.attrs.get(parent_key)
        p = parents.get(key)
        if p is None:
            unresolved.append({"fid": c.fid, "analytical_id": c.analytical_id, "parent_key": key})
            continue
        if c.geom is None or c.geom.IsEmpty():
            continue
        diff = c.geom.Difference(p.geom)
        a_m2 = area(diff)
        if a_m2 > min_area_m2:
            outside.append({"fid": c.fid, "analytical_id": c.analytical_id, "parent_key": key,
                            "outside_area_m2": a_m2, "child_area_m2": area(c.geom), "_geom": poly(diff)})
    return {"unresolved_parent": unresolved, "outside_parent": outside}


# --- kara / su bölümlemesi -------------------------------------------------------------------------------------------

CATEGORIES = ("land_provisional", "sea", "inland_water", "unresolved")


def partition_domain(domain: ogr.Geometry, sea: Sequence[ogr.Geometry], inland_water: Sequence[ogr.Geometry],
                     budget: AreaErrorBudget) -> dict[str, Any]:
    """Alanı ``land_provisional + sea + inland_water + unresolved`` olarak ayırır ve korunumu sınar.

    - sea / inland_water: kaynak geometrinin alanla kesişimi (union, çift sayımsız).
    - unresolved: deniz ve iç su kaynaklarının çakıştığı alan (çelişkili sınıf; keyfî atama yok).
    - land_provisional: su olarak haritalanmamış kalan alan — **doğrulanmış kara değildir** (su envanteri tamlığı
      doğrulanmadı).
    Korunum: |A(domain) − ΣA(kategori)| ≤ bütçe; kategoriler ikili çakışmamalı (≤ bütçe).
    """
    sea_u = poly(union_all(sea).Intersection(domain)) if sea else empty()
    wat_u = poly(union_all(inland_water).Intersection(domain)) if inland_water else empty()
    conflict = poly(sea_u.Intersection(wat_u))
    sea_only = poly(sea_u.Difference(conflict))
    wat_only = poly(wat_u.Difference(conflict))
    water_any = poly(sea_u.Union(wat_u))
    land = poly(domain.Difference(water_any))
    geoms = {"land_provisional": land, "sea": sea_only, "inland_water": wat_only, "unresolved": conflict}
    areas = {k: area(g) for k, g in geoms.items()}
    total = area(domain)
    residual = total - math.fsum(areas.values())
    overlaps = {}
    keys = list(geoms)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            ga, gb = geoms[a], geoms[b]
            overlaps[f"{a}&{b}"] = area(ga.Intersection(gb)) if (not ga.IsEmpty() and not gb.IsEmpty()) else 0.0
    tol = budget.tolerance_m2
    return {
        "domain_area_m2": total, "areas_m2": areas, "residual_m2": residual,
        "max_pairwise_overlap_m2": max(overlaps.values()) if overlaps else 0.0, "pairwise_overlaps_m2": overlaps,
        "tolerance": budget.as_dict(),
        "conserved": abs(residual) <= tol and all(v <= tol for v in overlaps.values()),
        "verified_land_area_m2": None,
        "land_semantics": "land_provisional = domain minus mapped sea/inland water; NOT verified land (water inventory completeness unverified)",
        "_geoms": geoms,
    }


def cell_fractions(cell: ogr.Geometry, domain: ogr.Geometry, parts: dict[str, ogr.Geometry]) -> dict[str, float]:
    """Karışık hücre desteği: hücre alanının kategori ve alan-dışı payları (toplam 1). Kara payı termal karışımı gidermez."""
    a = area(cell)
    if a <= 0:
        raise GeometryError("zero_area_cell")
    fr = {k: (area(cell.Intersection(g)) / a if g is not None and not g.IsEmpty() else 0.0) for k, g in parts.items()}
    fr["outside_domain"] = area(cell.Difference(domain)) / a
    return fr


def polygon(coords: Sequence[tuple[float, float]], holes: Sequence[Sequence[tuple[float, float]]] = ()) -> ogr.Geometry:
    p = ogr.Geometry(ogr.wkbPolygon)
    for ring_coords in (coords, *holes):
        r = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in ring_coords:
            r.AddPoint_2D(float(x), float(y))
        r.CloseRings()
        p.AddGeometry(r)
    return p


def write_gpkg(path: Path, layers: dict[str, tuple[list[dict[str, Any]], osr.SpatialReference]]) -> None:
    """Türetilmiş çalışma katmanları (GPKG). Her kayıt ``geometry`` + öznitelik sözlüğüdür. Boş katman YAZILMAZ."""
    drv = ogr.GetDriverByName("GPKG")
    if path.exists():
        raise GeometryError("output_exists")
    ds = drv.CreateDataSource(str(path))
    try:
        for name, (rows, srs) in layers.items():
            rows = [r for r in rows if r.get("geometry") is not None and not r["geometry"].IsEmpty()]
            if not rows:
                continue
            lyr = ds.CreateLayer(name, srs, ogr.wkbMultiPolygon)
            keys = [k for k in rows[0] if k != "geometry"]
            for k in keys:
                v = next((r[k] for r in rows if r.get(k) is not None), None)
                ft = ogr.OFTReal if isinstance(v, float) else ogr.OFTInteger64 if isinstance(v, int) and not isinstance(v, bool) else ogr.OFTString
                lyr.CreateField(ogr.FieldDefn(k, ft))
            for r in rows:
                feat = ogr.Feature(lyr.GetLayerDefn())
                for k in keys:
                    if r.get(k) is not None:
                        feat.SetField(k, r[k] if not isinstance(r[k], bool) else str(r[k]).lower())
                feat.SetGeometry(ogr.ForceToMultiPolygon(r["geometry"]))
                lyr.CreateFeature(feat)
    finally:
        ds = None
