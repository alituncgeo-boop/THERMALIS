"""CP00-C — bilimsel koordinat referans sistemi kaydı ve dönüşüm doğrulaması.

İlkeler:
- CRS kimliği görünen ada göre DEĞİL, PROJ'un anlamsal eşdeğerlik ölçütüne (``CRITERION=EQUIVALENT``) göre belirlenir.
  Aynı ad + farklı parametre → eşit değil (T00.1); özel CRS'e eşdeğerliği kanıtlanmadan EPSG kodu atanmaz.
- Kaynak WKT olduğu gibi saklanır; WKT2:2019 ve PROJJSON türetilmiş kanonik gösterimdir.
- Dönüşümler varsayılan olarak **ballpark (kaba) işlemi reddeder**; izin verilirse bu açıkça kaydedilir.
- Gidiş-dönüş sayısal tutarlılığı jeodezik doğruluğun kanıtı değildir; ikisi ayrı raporlanır.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from osgeo import ogr, osr

from .contracts import fingerprint

osr.UseExceptions()
ogr.UseExceptions()

ESRI_SUFFIX = re.compile(r"\];(?P<suffix>[^\[\]]*)$")


class CRSError(ValueError):
    """Eksik, çözümlenemeyen veya desteklenmeyen CRS / dönüşüm."""


def split_esri_suffix(raw: str) -> tuple[str, dict[str, Any] | None]:
    """ESRI FileGDB WKT'sindeki ``;xmin ymin xyscale;...;xytol;ztol;mtol;IsHighPrecision`` ekini ayırır."""
    m = ESRI_SUFFIX.search(raw)
    if not m:
        return raw, None
    wkt = raw[: m.start() + 1]
    parts = m.group("suffix").split(";")
    info: dict[str, Any] = {"raw": m.group("suffix")}
    try:
        xmin, ymin, xyscale = (float(x) for x in parts[0].split())
        info.update({"x_origin": xmin, "y_origin": ymin, "xy_scale": xyscale,
                     "xy_resolution_m": 1.0 / xyscale if xyscale else None})
        if len(parts) >= 7:
            info["xy_tolerance_m"] = float(parts[3])
        info["high_precision"] = parts[-1].strip() == "IsHighPrecision"
    except (ValueError, IndexError):
        info["parse_error"] = True
    return wkt, info


AUTHORITY_CODE = re.compile(r"[A-Za-z]+:[A-Za-z0-9]+(\+[A-Za-z0-9]+)?")  # AUTH:CODE, OGC:CRS84, EPSG:a+b (bileşik)
_AUTHORITY_CACHE: dict[str, str] = {}


def resolve_authority(code: str) -> tuple[str, str]:
    """Yetkili kodun tanımı DOĞRUDAN PROJ veritabanından (``projinfo``, ayrı süreç) alınır ve kod başına önbelleğe alınır.

    Gerekçe (2026-12-02 bulgusu): GDAL GTiff sürücüsünde bir GeoTIFF'in ``GetProjection()`` çağrısı, aynı süreçte sonraki
    ``SetFromUserInput/ImportFromEPSG`` çözümlemesini (ör. WGS 84 / UTM kodları) datum ensemble yerine tek datumlu WGS 84'e çevirir;
    anlamsal CRS kimliği süreç geçmişine bağlı kalmamalıdır. ``projinfo`` yoksa GDAL çözümlemesi kullanılır ve yöntem
    ``authority_resolution_method`` ile kaydedilir. Döner: (WKT2:2019, yöntem)."""
    if code in _AUTHORITY_CACHE:
        return _AUTHORITY_CACHE[code], "projinfo_proj_db"
    exe = _projinfo()
    if exe:
        r = subprocess.run([exe, "-o", "WKT2_2019", "--single-line", "-q", code], capture_output=True, text=True, timeout=60)
        w = r.stdout.strip()
        if r.returncode == 0 and w:
            _AUTHORITY_CACHE[code] = w
            return w, "projinfo_proj_db"
    s = osr.SpatialReference()
    s.SetFromUserInput(code)
    return wkt2(s), "gdal_osr_fallback"


def parse(definition: str | None) -> osr.SpatialReference:
    """WKT (1/2/ESRI) veya ``AUTH:CODE``. Eksik/çözümlenemez tanım → ``CRSError`` (sessiz varsayım yok).
    Yetkili kodlar ``resolve_authority`` ile süreç durumundan bağımsız çözülür."""
    if definition is None or not str(definition).strip():
        raise CRSError("missing_crs")
    s = osr.SpatialReference()
    text, _ = split_esri_suffix(str(definition).strip())
    try:
        if AUTHORITY_CODE.fullmatch(text):
            w, _method = resolve_authority(text)
            s.ImportFromWkt(w)
        else:
            s.ImportFromWkt(text)
    except RuntimeError as exc:
        raise CRSError(f"unparseable_crs:{exc}") from exc
    if not (s.IsProjected() or s.IsGeographic() or s.IsGeocentric() or s.IsCompound()):
        raise CRSError("unsupported_crs_type")
    return s


def wkt2(s: osr.SpatialReference) -> str:
    return s.ExportToWkt(["FORMAT=WKT2_2019", "MULTILINE=NO"])


USAGE_KEYS = ("$schema", "id", "ids", "remarks", "scope", "area", "bbox", "usages")
# Adı yalnız GÖRÜNEN ETİKET olan düğüm türleri (adları anlam taşımaz). Datum, elipsoit, başlangıç meridyeni, ensemble
# üyeleri, yöntem ve parametre adları ANLAMLIDIR ve korunur.
LABEL_NAMED_TYPES = ("GeographicCRS", "GeodeticCRS", "ProjectedCRS", "VerticalCRS", "CompoundCRS", "BoundCRS",
                     "EngineeringCRS", "DerivedGeographicCRS", "DerivedProjectedCRS", "Conversion", "Transformation",
                     "CoordinateSystem")
SEMANTIC_SCHEMA = "thermalis.analysis.heat.crs-semantic/2"


def semantic_form(s: osr.SpatialReference) -> dict[str, Any]:
    """Anlamsal kanonik biçim (kayıpsız): tam PROJJSON'dan YALNIZ görüntü etiketleri ve kullanım/kimlik meta verisi atılır.

    KORUNAN: datum/referans çerçevesi adı (yazım biçimi normalize: büyük/küçük harf, ``_``/boşluk), datum ensemble
    üyeleri ve doğruluğu, dinamik çerçeve ve çerçeve referans epoku, elipsoit, başlangıç meridyeni, eksen sırası ve
    yönleri, izdüşüm yöntemi ve parametreleri, birim çarpanları (12 anlamlı basamak; maddi fark korunur), düşey/bileşik
    CRS, bağlı (bound) CRS dönüşümü ve koordinat epoku. ATILAN: CRS/dönüşüm/koordinat sistemi adları, eksen adları ve
    kısaltmaları, yetkili kimlikleri (``id``; kimlik tespiti ayrıca ``identify`` ile kayıtlıdır), kullanım alanı.

    Kayıplı (WKT1) normalizasyon KULLANILMAZ: datum ensemble ile tek gerçekleştirim, dinamik ile statik çerçeve, farklı
    epoklar farklı kimlik alır; PROJ eşdeğerliği ve yetkili kimlik tespiti ayrı alanlarda raporlanır.
    """
    pj = json.loads(s.ExportToPROJJSON())

    def unit(u: Any) -> Any:
        """Birim yazımı normalize edilir: PROJJSON kısaltması ("degree"/"metre"/"unity") ≡ nesne; ad atılır, çarpan 12
        anlamlı basamağa yuvarlanır (ESRI 0.0174532925199433 ≡ π/180)."""
        short = {"degree": ("angle", math.pi / 180), "metre": ("length", 1.0), "unity": ("scale", 1.0)}
        if isinstance(u, str) and u in short:
            kind, f = short[u]
        elif isinstance(u, dict) and "conversion_factor" in u:
            kind = {"AngularUnit": "angle", "LinearUnit": "length", "ScaleUnit": "scale"}.get(u.get("type"), u.get("type"))
            f = float(u["conversion_factor"])
        else:
            return u
        return {"kind": kind, "factor": float(f"{f:.12g}")}

    def spelling(name: str) -> str:
        return " ".join(name.replace("_", " ").lower().split())

    def strip(node: Any, parent_key: str | None) -> Any:
        if isinstance(node, dict):
            label_named = node.get("type") in LABEL_NAMED_TYPES or parent_key in ("coordinate_system",)
            is_axis = parent_key == "axis"
            out = {}
            for k, v in node.items():
                if k in USAGE_KEYS:
                    continue
                if k == "name" and (label_named or is_axis):
                    continue
                if k == "abbreviation" and is_axis:
                    continue
                if k == "unit":
                    out[k] = unit(v)
                    continue
                out[k] = strip(v, k)
            if isinstance(out.get("name"), str) and (
                    node.get("type") in ("GeodeticReferenceFrame", "DynamicGeodeticReferenceFrame", "VerticalReferenceFrame",
                                         "DynamicVerticalReferenceFrame", "DatumEnsemble")
                    or parent_key in ("ellipsoid", "prime_meridian", "datum", "members")):
                out["name"] = spelling(out["name"])  # yazım biçimi: "Frame_1996" ≡ "frame 1996"
            return out
        if isinstance(node, list):
            return [strip(v, parent_key) for v in node]
        return node

    form = strip(pj, None)
    canonicalize_base_axes(form)
    form = {"schema": SEMANTIC_SCHEMA, "definition": form}
    epoch = s.GetCoordinateEpoch()
    if epoch:
        form["coordinate_epoch"] = float(epoch)
    return form


def canonicalize_base_axes(node: Any) -> None:
    """Türetilmiş/izdüşümlü CRS'in TEMEL coğrafi CRS eksen sırası anlamsızdır (dönüşüm jeodezik enlem/boylam üzerinde
    tanımlıdır; parametreler kendi birimlerini taşır). WKT1 içe aktarımı (doğu, kuzey), WKT2 (kuzey, doğu) yazar; bu
    yalnız temel CRS'te yöne göre sıralanır. Bağımsız coğrafi CRS'in eksen sırası korunur (EPSG:4326 ≠ OGC:CRS84)."""
    if isinstance(node, dict):
        if node.get("type") in ("ProjectedCRS", "DerivedGeographicCRS", "DerivedProjectedCRS"):
            cs = (node.get("base_crs") or {}).get("coordinate_system") or {}
            if isinstance(cs.get("axis"), list):
                cs["axis"] = sorted(cs["axis"], key=lambda a: json.dumps(a, sort_keys=True))
        for v in node.values():
            canonicalize_base_axes(v)
    elif isinstance(node, list):
        for v in node:
            canonicalize_base_axes(v)


def crs_id(s: osr.SpatialReference) -> str:
    """Anlamsal CRS kimliği (kayıpsız kanonik biçimin özeti). Yalnız görüntü adı farklı tanımlar aynı kimliği alır;
    parametre, datum/çerçeve, ensemble/gerçekleştirim, epok, eksen, düşey veya bound farkı farklı kimlik verir."""
    return "crs:" + fingerprint(semantic_form(s))[:20]


def raw_definition_id(raw: str) -> str:
    """Ham tanım kimliği: özgün metnin (ESRI eki dahil) özeti; anlamsal kimlikten ayrı tutulur."""
    return "crsdef:" + fingerprint(raw)[:20]


def equivalence_evidence(a: osr.SpatialReference, b: osr.SpatialReference) -> dict[str, Any]:
    """İki tanımın ilişkisi: anlamsal kimlik eşitliği ve PROJ eşdeğerlik ölçütleri ayrı raporlanır (biri diğerini
    ima etmez; ör. WKT1 'WGS_1984' ile EPSG ensemble PROJ'a göre eşdeğer, anlamsal kimlikleri farklıdır)."""
    return {"same_semantic_id": crs_id(a) == crs_id(b),
            "proj_equivalent": equivalent(a, b),
            "proj_equivalent_except_axis_order": bool(a.IsSame(b, ["CRITERION=EQUIVALENT_EXCEPT_AXIS_ORDER_GEOGCRS"]))}


def equivalent(a: osr.SpatialReference, b: osr.SpatialReference) -> bool:
    """PROJ anlamsal eşdeğerliği; veri ekseni eşlemesi yok sayılır. Ad tek başına belirleyici değildir."""
    return bool(a.IsSame(b, ["IGNORE_DATA_AXIS_TO_SRS_AXIS_MAPPING=YES", "CRITERION=EQUIVALENT"]))


def identify(s: osr.SpatialReference) -> dict[str, Any]:
    """Yetkili kimlik yalnız %100 güvenli ve anlamsal olarak eşdeğer eşleşmede kabul edilir."""
    candidates = []
    try:
        matches = s.FindMatches() or []
    except RuntimeError:
        matches = []
    for m, conf in matches:
        candidates.append({"authority": m.GetAuthorityName(None), "code": m.GetAuthorityCode(None),
                           "name": m.GetName(), "confidence": conf, "equivalent": equivalent(s, m)})
    confirmed = [c for c in candidates if c["confidence"] == 100 and c["equivalent"]]
    return {"confirmed": confirmed[0] if confirmed else None, "candidates": candidates}


def _axes(s: osr.SpatialReference) -> list[dict[str, Any]]:
    names = {osr.OAO_East: "east", osr.OAO_North: "north", osr.OAO_West: "west", osr.OAO_South: "south",
             osr.OAO_Up: "up", osr.OAO_Down: "down", osr.OAO_Other: "other"}
    out = []
    target = "PROJCS" if s.IsProjected() else ("GEOGCS" if s.IsGeographic() else None)
    for i in range(s.GetAxesCount()):
        out.append({"order": i + 1, "name": s.GetAxisName(target, i), "direction": names.get(s.GetAxisOrientation(target, i))})
    return out


def record(raw_wkt: str, *, used_by: Iterable[str] = (), label_in_source: str | None = None) -> dict[str, Any]:
    """CRS kaydı: özgün WKT, kanonik WKT2/PROJJSON, datum/elipsoit, izdüşüm ve parametreleri, eksenler, birim, kimlik."""
    s = parse(raw_wkt)
    _, suffix = split_esri_suffix(raw_wkt)
    pj = json.loads(s.ExportToPROJJSON())
    conv = (pj.get("conversion") or {})
    params = {p["name"]: {"value": p["value"], "unit": (p.get("unit") if isinstance(p.get("unit"), str)
                                                        else (p.get("unit") or {}).get("name"))}
              for p in conv.get("parameters", [])}
    base = pj.get("base_crs") or pj
    datum = base.get("datum") or base.get("datum_ensemble") or {}
    ell = datum.get("ellipsoid") or {}
    try:
        aou = s.GetAreaOfUse()
        area = None if aou is None else {"name": aou.name, "west": aou.west_lon_degree, "south": aou.south_lat_degree,
                                         "east": aou.east_lon_degree, "north": aou.north_lat_degree}
    except RuntimeError:
        area = None
    ident = identify(s)
    return {
        "crs_id": crs_id(s),
        "semantic_schema": SEMANTIC_SCHEMA,
        "raw_definition_id": raw_definition_id(raw_wkt),
        "data_axis_to_srs_axis_mapping": list(s.GetDataAxisToSRSAxisMapping()),
        "axis_mapping_policy_in_use": "OAMS_TRADITIONAL_GIS_ORDER (x=east/lon, y=north/lat) for all transformations",
        "name_in_source": label_in_source or s.GetName(),
        "original_wkt": raw_wkt,
        "original_wkt_sha256": fingerprint(raw_wkt),
        "esri_precision": suffix,
        "wkt2_2019": wkt2(s),
        "projjson": pj,
        "type": pj.get("type"),
        "datum": {"name": datum.get("name"), "id": datum.get("id")},
        "ellipsoid": {"name": ell.get("name"), "semi_major_axis": ell.get("semi_major_axis"),
                      "inverse_flattening": ell.get("inverse_flattening")},
        "projection_method": (conv.get("method") or {}).get("name"),
        "parameters": params,
        "axes": _axes(s),
        "linear_unit": s.GetLinearUnitsName() if s.IsProjected() else None,
        "coordinate_epoch": s.GetCoordinateEpoch() or None,
        "area_of_use": area,
        "authority": ident["confirmed"],
        "authority_candidates": ident["candidates"],
        "vertical": None,
        "used_by": sorted(set(used_by)),
    }


# --- PROJ koordinat işlemleri -----------------------------------------------------------------------------------

def _projinfo() -> str | None:
    for cand in (os.path.join(sys.prefix, "Library", "bin", "projinfo.exe"), os.path.join(sys.prefix, "bin", "projinfo")):
        if os.path.isfile(cand):
            return cand
    return shutil.which("projinfo")


OP_LINE = re.compile(r"^(?P<id>[^,]+), (?P<name>.+?), (?P<acc>unknown accuracy|[0-9.]+ m), (?P<rest>.*)$")


def operations(src: osr.SpatialReference, dst: osr.SpatialReference, bbox_wgs84: Sequence[float] | None = None) -> dict[str, Any]:
    """PROJ'un aday koordinat işlemlerini listeler (``projinfo``): doğruluk, ballpark ve eksik grid bayrakları."""
    exe = _projinfo()
    if not exe:
        return {"status": "projinfo_unavailable", "operations": []}
    cmd = [exe, "-s", wkt2(src), "-t", wkt2(dst), "--spatial-test", "intersects", "--summary", "-o", "PROJ"]
    if bbox_wgs84:
        cmd += ["--bbox", ",".join(f"{v:.6f}" for v in bbox_wgs84)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    ops = []
    for line in r.stdout.splitlines():
        m = OP_LINE.match(line.strip())
        if not m:
            continue
        rest = m.group("rest")
        acc = m.group("acc")
        ops.append({"id": m.group("id"), "name": m.group("name"),
                    "accuracy_m": None if acc == "unknown accuracy" else float(acc.split()[0]),
                    "ballpark": "ballpark" in rest.lower() or "ballpark" in m.group("name").lower(),
                    "grid_missing": "grid missing" in rest.lower(), "time_dependent": "time-dependent" in rest.lower(),
                    "area": rest})
    return {"status": "ok" if r.returncode == 0 else "projinfo_error", "returncode": r.returncode,
            "proj_version": ".".join(str(f()) for f in (osr.GetPROJVersionMajor, osr.GetPROJVersionMinor, osr.GetPROJVersionMicro)),
            "proj_network": bool(osr.GetPROJEnableNetwork()) if hasattr(osr, "GetPROJEnableNetwork") else None,
            "bbox_wgs84": list(bbox_wgs84) if bbox_wgs84 else None, "operations": ops,
            "only_ballpark": bool(ops) and all(o["ballpark"] for o in ops),
            "stderr": r.stderr.strip()[:500] or None}


@dataclass(frozen=True)
class Transformer:
    """Geleneksel GIS eksen sırası (x=doğu/boylam, y=kuzey/enlem) ile açık, kayıtlı dönüşüm."""

    src: osr.SpatialReference
    dst: osr.SpatialReference
    allow_ballpark: bool = False

    def _ct(self, inverse: bool = False) -> osr.CoordinateTransformation:
        a, b = (self.dst, self.src) if inverse else (self.src, self.dst)
        a = a.Clone(); b = b.Clone()
        a.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        b.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        opts = osr.CoordinateTransformationOptions()
        opts.SetBallparkAllowed(self.allow_ballpark)
        try:
            return osr.CoordinateTransformation(a, b, opts)
        except RuntimeError as exc:
            raise CRSError(f"no_valid_transformation:{exc}") from exc

    def forward(self, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        return self._apply(self._ct(), pts)

    def inverse(self, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        return self._apply(self._ct(inverse=True), pts)

    @staticmethod
    def _apply(ct: osr.CoordinateTransformation, pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        out = []
        for x, y in pts:
            try:
                r = ct.TransformPoint(float(x), float(y))
            except RuntimeError as exc:
                raise CRSError(f"transformation_failed:{exc}") from exc
            if not all(math.isfinite(v) for v in r[:2]):
                raise CRSError("transformation_non_finite")
            out.append((r[0], r[1]))
        return out


def epoch_sensitivity(source: str, target: str, lonlat: Sequence[float], epochs: Iterable[float]) -> list[dict[str, Any]]:
    """Zamana bağlı çerçeve dönüşümünün varsayılan koordinat epokuna göre yatay kayması (ballpark YASAK).
    Yalnız çerçeve (Helmert) bileşenidir; noktaların tektonik hareketi modellenmez."""
    rows = []
    for ep in epochs:
        a, b = parse(source), parse(target)
        a.SetCoordinateEpoch(float(ep)); b.SetCoordinateEpoch(float(ep))
        try:
            (x, y), = Transformer(a, b, allow_ballpark=False).forward([tuple(lonlat)])
        except CRSError as exc:
            rows.append({"epoch": ep, "error": str(exc)[:120]})
            continue
        line = ogr.Geometry(ogr.wkbLineString)
        line.AddPoint_2D(*lonlat); line.AddPoint_2D(x, y)
        g = parse("EPSG:4326"); g.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        line.AssignSpatialReference(g)
        rows.append({"epoch": ep, "horizontal_shift_m": line.GeodesicLength()})
    return rows


def round_trip(t: Transformer, pts: Sequence[tuple[float, float]]) -> dict[str, Any]:
    """İleri+geri sayısal tutarlılık (jeodezik doğruluk kanıtı DEĞİL)."""
    fwd = t.forward(pts)
    back = t.inverse(fwd)
    errs = [math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(pts, back)]
    return {"n": len(pts), "max_error_source_units": max(errs), "mean_error_source_units": sum(errs) / len(errs),
            "interpretation": "numerical_consistency_only"}


def repeatability(t: Transformer, pts: Sequence[tuple[float, float]], repeats: int = 3) -> bool:
    first = t.forward(pts)
    return all(t.forward(pts) == first for _ in range(repeats - 1))


# --- bağımsız referans: GRS80 meridyen yayı ---------------------------------------------------------------------

def meridian_arc(lat_deg: float, a: float, inv_f: float, steps: int = 20000) -> float:
    """M(φ)=a(1−e²)∫₀^φ (1−e²sin²t)^(−3/2) dt — Simpson integrasyonu; PROJ'dan bağımsız referans."""
    f = 1.0 / inv_f
    e2 = f * (2 - f)
    phi = math.radians(lat_deg)
    if steps % 2:
        steps += 1
    h = phi / steps
    s = 0.0
    for i in range(steps + 1):
        t = i * h
        v = (1 - e2 * math.sin(t) ** 2) ** -1.5
        s += v if i in (0, steps) else (4 * v if i % 2 else 2 * v)
    return a * (1 - e2) * s * h / 3


def central_meridian_check(s: osr.SpatialReference, lats: Iterable[float]) -> dict[str, Any]:
    """Merkez meridyende Transverse Mercator: E = FE, N = FN + k0·M(φ). Bağımsız sayısal kontrol."""
    rec = json.loads(s.ExportToPROJJSON())
    conv = rec.get("conversion") or {}
    if (conv.get("method") or {}).get("name") != "Transverse Mercator":
        return {"status": "not_applicable"}
    p = {x["name"]: x["value"] for x in conv["parameters"]}
    lon0, k0, fe, fn = p["Longitude of natural origin"], p["Scale factor at natural origin"], p["False easting"], p["False northing"]
    geog = s.CloneGeogCS()
    a, inv_f = geog.GetSemiMajor(), geog.GetInvFlattening()
    t = Transformer(geog, s)
    rows = []
    for lat in lats:
        (e, n), = t.forward([(lon0, lat)])
        ref_n = fn + k0 * meridian_arc(lat, a, inv_f)
        rows.append({"lat": lat, "easting_error_m": e - fe, "northing_error_m": n - ref_n})
    worst = max(max(abs(r["easting_error_m"]), abs(r["northing_error_m"])) for r in rows)
    return {"status": "ok", "rows": rows, "max_abs_error_m": worst, "reference": "independent Simpson integration of GRS80 meridian arc"}


def point_scale_factor(s: osr.SpatialReference, lon: float, lat: float, step_m: float = 10.0) -> dict[str, float]:
    """Nokta ölçek faktörü: izdüşüm uzaklığı / jeodezik uzaklık (OGR GeodesicLength, GeographicLib). Doğu ve kuzey."""
    geog = s.CloneGeogCS()
    t = Transformer(geog, s)
    (x, y), = t.forward([(lon, lat)])
    out = {}
    for key, (dx, dy) in {"east": (step_m, 0.0), "north": (0.0, step_m)}.items():
        (lon2, lat2), = t.inverse([(x + dx, y + dy)])
        line = ogr.Geometry(ogr.wkbLineString)
        line.AddPoint_2D(lon, lat); line.AddPoint_2D(lon2, lat2)
        g = geog.Clone(); g.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        line.AssignSpatialReference(g)
        out[key] = step_m / line.GeodesicLength()
    return out


def scale_distortion_over(s: osr.SpatialReference, lonlats: Sequence[tuple[float, float]]) -> dict[str, Any]:
    ks = [point_scale_factor(s, lon, lat) for lon, lat in lonlats]
    lin = [v for k in ks for v in k.values()]
    areal = [k["east"] * k["north"] for k in ks]
    return {"n_points": len(lonlats), "linear_scale_min": min(lin), "linear_scale_max": max(lin),
            "linear_distortion_ppm_max_abs": max(abs(v - 1) for v in lin) * 1e6,
            "areal_scale_min": min(areal), "areal_scale_max": max(areal),
            "areal_distortion_ppm_max_abs": max(abs(v - 1) for v in areal) * 1e6,
            "method": "finite 10 m steps; projected length / geodesic length (GeographicLib via OGR)"}


def load_wkt_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")
