"""Yetkili girdi çözümleme + bilimsel sonuç adaptörü + kapı/statü/erişim kalıtımı + CRS işlem denetimi.

Girdi yalnız üç başvuru türüyle gelir: ``fixture`` (paket içi sentetik), ``heat_result`` (ANALYSIS LAB sonuç
kaydı; yalnız veri kökündeki ``analysis_lab`` altında, manifest SHA-256 doğrulamasıyla) ve ``data_source`` (yalnız
``/api/data/v1`` + açık sürüm sabitleme + ``materialize``). Dosya yolu/URL kabul edilmez.

Kalıtım kuralları (kod + test):
- Bilimsel statü ve sahip onayı girdiden gelir; MapSpec bunu YÜKSELTEMEZ.
- Girdi sınırlılıkları ve kabul kapısı sınırlılıkları MapSpec'te eksiksiz yer almalıdır.
- Türetilmiş erişim sınıfı en kısıtlayıcı girdidir (CP00 ``derived_access`` politikası).
- Görüntü CRS'inden farklı CRS'teki katman yalnız (a) aynı coğrafi datum (yalnız izdüşüm dönüşümü) veya (b) doğruluğu
  bilinen, ballpark OLMAYAN PROJ işlemi ile bindirilir. Aksi hâlde BLOCKED; yalnız ``local_provisional_preview``
  politikası + ``local_preview`` çıktı sınıfı ile, yayına uygun olmayan ön izleme olarak işaretlenir (CP00 OD-2).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from osgeo import gdal, ogr, osr

from ..heat import crs as hcrs
from ..heat.contracts import fingerprint, sha256_file
from . import fixtures
from .errors import CartographyError
from .layers import Provenance, RasterLayer, VectorLayer

gdal.UseExceptions(); ogr.UseExceptions(); osr.UseExceptions()

ACCESS_RANK = {"PUBLIC": 0, "SYNTHETIC": 0, None: 1, "UNKNOWN": 2, "RESTRICTED": 3}

# HEAT CP00 uzamsal çıktıları: sonuç alt görevi → (çıktı dosyası, katman(lar))
CP00_ITEMS = {
    "admin_districts": ("admin_units", "spatial_reference.gpkg", ["admin_districts"]),
    "admin_neighborhoods": ("admin_units", "spatial_reference.gpkg", ["admin_neighborhoods"]),
    "admin_union_domain": ("admin_units", "spatial_reference.gpkg", ["admin_union_domain"]),
    "domain_partition": ("domain", "spatial_reference.gpkg",
                         ["domain_land_provisional", "domain_sea", "domain_inland_water", "domain_unresolved"]),
    "domain_sea": ("domain", "spatial_reference.gpkg", ["domain_sea"]),
    "domain_inland_water": ("domain", "spatial_reference.gpkg", ["domain_inland_water"]),
    "domain_land_provisional": ("domain", "spatial_reference.gpkg", ["domain_land_provisional"]),
}
DOMAIN_CODES = {"domain_land_provisional": 1, "domain_sea": 2, "domain_inland_water": 3, "domain_unresolved": 4}


@dataclass
class ResolveContext:
    data_source: Any = None            # thermalis.analysis.heat.data_client.DataSource
    analysis_root: Path | None = None  # <veri kökü>/analysis_lab
    context_root: Path | None = None   # <veri kökü>/analysis_lab/cartography/context (yalnız kartografik bağlam)
    # sahibin yetkilendirdiği açık koordinat işlemleri (çağıran sağlar; motor şehir/karar bilmez). Yalnız PROJ doğruluğu
    # bilinen ballpark-dışı işlem bulamadığında ve kaynak/hedef CRS kimliği birebir eşleştiğinde kullanılır.
    authorized_operations: tuple[dict[str, Any], ...] = ()


@dataclass
class Resolved:
    spec: dict[str, Any]
    layers: dict[str, RasterLayer | VectorLayer]
    display_crs: osr.SpatialReference
    operations: list[dict[str, Any]]
    provisional_overlay: bool
    statuses: dict[str, Any]
    access: dict[str, Any]
    limitations: list[str]
    licenses: list[str]
    attribution: list[dict[str, str]]
    inputs: list[dict[str, Any]]
    scientific_identity: dict[str, Any]
    gates: list[dict[str, Any]] = field(default_factory=list)
    blockers: list[dict[str, Any]] = field(default_factory=list)
    # kartografik bağlam (Natural Earth vb.): bilimsel kimliğe, maskelere ve erişim sınıfına GİRMEZ
    context: dict[str, Any] | None = None


# --- HEAT sonuç adaptörü -------------------------------------------------------------------------------------------

RESULT_ID = re.compile(r"^(?P<analysis>[A-Z][A-Z0-9_]*):(?P<city>[a-z0-9_\-]+):(?P<cp>CP\d{2}):(?P<sub>[a-z0-9_]+):[0-9a-f]{24}$")


def _verified(run: Path, rel: str, manifest: dict[str, Any]) -> Path:
    entry = next((f for f in manifest["files"] if f["path"] == rel), None)
    p = (run / rel).resolve()
    if entry is None or not p.is_file() or not p.is_relative_to(run.resolve()):
        raise CartographyError("result_artifact_missing", rel)
    if sha256_file(p) != entry["sha256"]:
        raise CartographyError("result_artifact_integrity_failure", rel)
    return p


def find_heat_result(analysis_root: Path, result_id: str) -> tuple[dict[str, Any], Path, dict[str, Any]]:
    """Sonuç kaydını yalnız ``analysis_root`` altındaki tamamlanmış ve manifesti doğrulanan yürütmelerde arar."""
    m = RESULT_ID.match(result_id)
    if not m:
        raise CartographyError("invalid_result_id")
    root = (analysis_root / m["analysis"] / m["city"] / m["cp"] / "runs").resolve()
    if not root.is_relative_to(analysis_root.resolve()):
        raise CartographyError("result_root_outside_analysis_lab")
    idx = root / "runs_index.json"
    if not idx.is_file():
        raise CartographyError("scientific_result_not_found", result_id)
    runs = json.loads(idx.read_text(encoding="utf-8"))["runs"]
    for r in reversed([r for r in runs if r.get("state") == "completed"]):
        run = (root / r["run_id"]).resolve()
        if not run.is_relative_to(root) or not (run / "manifest.json").is_file():
            continue
        manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        res_path = _verified(run, "evidence/results.json", manifest)
        recs = json.loads(res_path.read_text(encoding="utf-8"))["records"]
        rec = next((x for x in recs if x["result_id"] == result_id), None)
        if rec is not None:
            return rec, run, manifest
    raise CartographyError("scientific_result_not_found", result_id)


def _result_prov(rec: dict[str, Any], run: Path, manifest: dict[str, Any], item: str, rel: str) -> Provenance:
    sha = next(f["sha256"] for f in manifest["files"] if f["path"] == rel)
    da = rec.get("derived_access") or {}
    return Provenance(
        kind="heat_result",
        ident={"result_id": rec["result_id"], "run_id": run.name, "item": item,
               "computation_fingerprint": rec.get("computation_fingerprint"), "artifact_sha256": sha},
        access=da.get("classification") or "UNKNOWN", license=rec.get("license") or "unknown",
        content_sha256=sha, attribution=None, scientific_status=rec.get("scientific_status"),
        approval_status=rec.get("approval_status"), limitations=list(rec.get("limitations") or []),
        gate=rec.get("acceptance_gate"))


def declared_output_layer(rec: dict[str, Any], run: Path, manifest: dict[str, Any], ref: dict[str, Any], *,
                          layer_id: str, role: str, kind: str) -> RasterLayer | VectorLayer:
    """Genel sonuç çıktısı: sonuç kaydının ``outputs`` listesinde ``item`` adıyla BİLDİRİLMİŞ, manifestte SHA'lı
    dosya (raster: ``band``; vektör: ``layers``). Kayıtta bildirilmeyen dosya okunmaz; bant/katman seçimi kayıttan gelir."""
    out = next((o for o in rec.get("outputs") or [] if o.get("item") == ref["item"]), None)
    if out is None:
        raise CartographyError("result_item_mismatch", {"item": ref["item"], "subtask": rec["identity"]["subtask_id"]})
    rel = str(out.get("path") or "")
    p = _verified(run, rel, manifest)
    prov = _result_prov(rec, run, manifest, ref["item"], rel)
    if out.get("kind") == "raster":
        if not kind.startswith("raster") and role not in ("valid_data_mask", "quality_exclusion_mask"):
            raise CartographyError("result_item_kind_mismatch", {"item": ref["item"], "kind": kind})
        ds = gdal.Open(str(p), gdal.GA_ReadOnly)
        w = ds.GetProjection()
        if not w:
            raise CartographyError("missing_crs", ref["item"])
        s = hcrs.parse(w); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        band = int(out.get("band") or 1)
        if "layer" in ref:
            # adlandırılmış katman yalnız kayıtta bildirilmiş katman listesinden ve dosyadaki bant açıklamasıyla eşleşirse
            names = list(out.get("layers") or [])
            if ref["layer"] not in names or len(names) != ds.RasterCount:
                raise CartographyError("result_layer_missing", {"item": ref["item"], "layer": ref["layer"]})
            band = names.index(ref["layer"]) + 1
            if (ds.GetRasterBand(band).GetDescription() or ref["layer"]) != ref["layer"]:
                raise CartographyError("result_layer_mismatch", {"item": ref["item"], "layer": ref["layer"]})
            prov.ident["layer"] = ref["layer"]
        return RasterLayer(layer_id, role, kind, ds, band, s, prov)
    if out.get("kind") == "vector":
        ds = ogr.Open(str(p), 0)
        feats: list[tuple[ogr.Geometry, dict[str, Any]]] = []
        srs = None
        for lname in out.get("layers") or []:
            lyr = ds.GetLayerByName(lname)
            if lyr is None:
                raise CartographyError("result_layer_missing", lname)
            srs = srs or lyr.GetSpatialRef()
            feats.extend((f.GetGeometryRef().Clone() if f.GetGeometryRef() else None, {k: f.GetField(k) for k in f.keys()})
                         for f in lyr)
        if srs is None:
            raise CartographyError("missing_crs", ref["item"])
        s = srs.Clone(); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return VectorLayer(layer_id, role, kind, feats, s, prov)
    raise CartographyError("result_item_kind_unsupported", {"item": ref["item"], "kind": out.get("kind")})


def heat_result_layer(ctx: ResolveContext, ref: dict[str, Any], *, layer_id: str, role: str, kind: str
                      ) -> RasterLayer | VectorLayer:
    if ctx.analysis_root is None:
        raise CartographyError("analysis_root_not_configured")
    rec, run, manifest = find_heat_result(ctx.analysis_root, ref["result_id"])
    if ref["item"] not in CP00_ITEMS and rec["identity"].get("checkpoint_id") != "CP00":
        return declared_output_layer(rec, run, manifest, ref, layer_id=layer_id, role=role, kind=kind)
    item = CP00_ITEMS.get(ref["item"])
    sub = rec["identity"]["subtask_id"]
    if item is None or item[0] != sub:
        raise CartographyError("result_item_mismatch", {"item": ref["item"], "subtask": sub})
    gpkg = _verified(run, item[1], manifest)
    ds = ogr.Open(str(gpkg), 0)
    feats: list[tuple[ogr.Geometry, dict[str, Any]]] = []
    srs = None
    for lname in item[2]:
        lyr = ds.GetLayerByName(lname)
        if lyr is None:
            raise CartographyError("result_layer_missing", lname)
        srs = srs or lyr.GetSpatialRef()
        for f in lyr:
            g = f.GetGeometryRef()
            attrs = {k: f.GetField(k) for k in f.keys()}
            if lname in DOMAIN_CODES:
                attrs["domain_code"] = DOMAIN_CODES[lname]
            feats.append((g.Clone() if g else None, attrs))
    if srs is None:
        raise CartographyError("missing_crs", ref["item"])
    gate = rec.get("acceptance_gate")
    da = rec.get("derived_access") or {}
    prov = Provenance(
        kind="heat_result",
        ident={"result_id": rec["result_id"], "run_id": run.name, "item": ref["item"],
               "computation_fingerprint": rec.get("computation_fingerprint"),
               "artifact_sha256": next(f["sha256"] for f in manifest["files"] if f["path"] == item[1])},
        access=da.get("classification") or "UNKNOWN", license=rec.get("license") or "unknown",
        content_sha256=next(f["sha256"] for f in manifest["files"] if f["path"] == item[1]),
        attribution=None, scientific_status=rec.get("scientific_status"), approval_status=rec.get("approval_status"),
        limitations=list(rec.get("limitations") or []), gate=gate)
    s = srs.Clone(); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return VectorLayer(layer_id, role, kind, feats, s, prov)


# --- DATA kaynağı ------------------------------------------------------------------------------------------------------

def source_limitations(raw: Any) -> list[str]:
    """DATA tanımlayıcısındaki sınırlılıkların TAMAMI, sırası korunarak. Metin olmayan öğe atlanmaz: kanonik JSON
    metnine çevrilir (kısaltma veya sessiz düşürme yok). Liste olmayan, boş olmayan değer temsil edilemez → hata."""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise CartographyError("unrepresentable_source_limitations", type(raw).__name__)
    out: list[str] = []
    for x in raw:
        s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, sort_keys=True)
        if s.strip() and s not in out:
            out.append(s)
    return out


def source_attribution(desc: dict[str, Any]) -> dict[str, str]:
    """Paftadaki kaynak satırı: gerçek sağlayıcı (DATA tanımlayıcısındaki ``provenance.owner``). Sağlayıcı DATA'da
    doğrulanmamışsa bu açıkça yazılır; katalog/ürün adı (marka) sağlayıcı yerine kullanılmaz."""
    owner = str(((desc.get("provenance") or {}).get("owner")) or "").strip()
    verified = bool(owner) and not owner.upper().startswith("UNVERIFIED")
    if verified:
        return {"tr": owner, "en": owner}
    did = str(desc.get("dataset_id") or "")
    code = did.split("/")[1].split("_")[0] if did.count("/") >= 1 else did
    return {k: f"{code}: {v}" for k, v in UNVERIFIED_PROVIDER.items()}


# otomatik "sağlayıcı doğrulanmamış" kaynak satırı (paftada tekrar ayıklaması bu metinlere dayanır)
UNVERIFIED_PROVIDER = {"tr": "sağlayıcı doğrulanmamış", "en": "provider unverified"}
UNVERIFIED_STEM = {"tr": "doğrulanmamış", "en": "unverified"}


def data_source_layer(ctx: ResolveContext, ref: dict[str, Any], *, layer_id: str, role: str, kind: str, band: int
                      ) -> RasterLayer | VectorLayer:
    if ctx.data_source is None:
        raise CartographyError("data_source_not_configured")
    from ..heat.data_client import DataAccessError, resolve_pinned
    try:
        desc, pin = resolve_pinned(ctx.data_source, ref["dataset_id"], ref["version"])
        acc = ctx.data_source.access(ref["dataset_id"], pin.dataset_version)
        path = ctx.data_source.materialize(ref["dataset_id"], pin.dataset_version)["path"]
    except DataAccessError as exc:
        raise CartographyError("data_access_denied" if exc.status in (401, 403) else "data_access_error", exc.code)
    access = ((desc.get("access") or {}).get("classification") or (acc.get("conditions") or {}).get("classification")
              or (acc.get("access") or {}).get("classification") or "UNKNOWN")
    attribution = source_attribution(desc)
    prov = Provenance(kind="data_source", ident=pin.as_dict(), access=access,
                      license=str((desc.get("license") or {}).get("name") if isinstance(desc.get("license"), dict)
                                  else desc.get("license") or "unknown: not recorded in DATA descriptor"),
                      content_sha256=pin.content_id or "", attribution=attribution,
                      scientific_status="SOURCE_REFERENCE", approval_status="NOT_APPLICABLE",
                      limitations=source_limitations(desc.get("limitations")))
    if kind.startswith("raster") or role == "hillshade":
        ds = gdal.Open(path, gdal.GA_ReadOnly)
        w = ds.GetProjection()
        if not w:
            raise CartographyError("missing_crs", ref["dataset_id"])
        s = hcrs.parse(w); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return RasterLayer(layer_id, role, kind, ds, band, s, prov)
    ds = ogr.Open(path, 0)
    lname = ref.get("sublayer") or (desc.get("layer") or {}).get("name")
    lyr = ds.GetLayerByName(lname) if lname else ds.GetLayer(0)
    if lyr is None:
        raise CartographyError("source_layer_missing", lname)
    s = lyr.GetSpatialRef()
    if s is None:
        raise CartographyError("missing_crs", ref["dataset_id"])
    s = s.Clone(); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    feats = [(f.GetGeometryRef().Clone() if f.GetGeometryRef() else None, {k: f.GetField(k) for k in f.keys()})
             for f in lyr]
    v = VectorLayer(layer_id, role, kind, feats, s, prov)
    if role in COVERAGE_ROLES:
        v.coverage = declared_coverage(desc, v, ref["dataset_id"])
    return v


# kapsamı bağlam dolgusu olarak anlamlı roller: bu katmanların kapsamı dışı "bağlam verisi yok" olarak gösterilir
COVERAGE_ROLES = ("sea", "context_land", "inland_water")


def declared_coverage(desc: dict[str, Any], v: VectorLayer, dataset_id: str) -> dict[str, Any] | None:
    """DATA tanımlayıcısının bildirdiği kapsam dikdörtgeni (``spatial_extent``), yalnız katmanın kendi CRS'inde
    bildirildiyse ve tüm nesneleri kapsıyorsa kabul edilir (aksi halde None: kapsam bilinmiyor, iddia edilmez).
    Geometri uydurulmaz: dikdörtgen kaynağın kendi beyanıdır; yalnız görüntüde "bilgi yok" alanını ayırmak için."""
    ext = desc.get("spatial_extent") or {}
    try:
        b = [float(ext[k]) for k in ("minx", "miny", "maxx", "maxy")]
    except (KeyError, TypeError, ValueError):
        return None
    rec = {"source": "DATA descriptor spatial_extent", "dataset_id": dataset_id, "bbox_layer_crs": b,
           "declared_crs": ext.get("crs"), "layer_crs": v.crs.GetName(), "reprojected": ext.get("reprojected")}
    if ext.get("crs") != v.crs.GetName() or ext.get("reprojected"):
        return {"geometry": None, "record": {**rec, "accepted": False, "reason": "extent not declared in the layer's own CRS"}}
    try:
        fb = v.bounds()
    except CartographyError:
        return None
    eps = 1e-6 * max(abs(x) for x in b + [1.0])
    if not (b[0] - eps <= fb[0] and b[1] - eps <= fb[1] and fb[2] <= b[2] + eps and fb[3] <= b[3] + eps):
        return {"geometry": None, "record": {**rec, "accepted": False, "reason": "features extend beyond the declared extent",
                                             "feature_bounds": list(fb)}}
    ring = ogr.Geometry(ogr.wkbLinearRing)
    n = 64  # yoğunlaştırılmış kenarlar: CRS taşımasında eğrilik korunur
    pts = [(b[0] + (b[2] - b[0]) * i / n, b[1]) for i in range(n)] + [(b[2], b[1] + (b[3] - b[1]) * i / n) for i in range(n)] \
        + [(b[2] - (b[2] - b[0]) * i / n, b[3]) for i in range(n)] + [(b[0], b[3] - (b[3] - b[1]) * i / n) for i in range(n)]
    for x, y in pts + [pts[0]]:
        ring.AddPoint_2D(x, y)
    g = ogr.Geometry(ogr.wkbPolygon); g.AddGeometry(ring)
    return {"geometry": g, "record": {**rec, "accepted": True}}


def context_resource_layer(ctx: ResolveContext, ref: dict[str, Any], *, layer_id: str, role: str, kind: str
                           ) -> VectorLayer:
    """Coğrafi bağlam kaydından YEDEK arka plan katmanı (ör. Natural Earth okyanus/ülke). Yalnız kaydın bu rol için
    açıkça izin verdiği kaynak (``main_map_fallback_role``) kullanılır; doğrulanmış yerel kopya okunur, ağ yok.
    Geometri ``clip_lonlat`` penceresine kırpılır (kaynak CRS'te); kapsam = bu pencere. Bilimsel maske değildir."""
    from . import context as gctx
    rid = ref["resource_id"]
    try:
        r = gctx.resource(rid)
    except CartographyError:
        raise
    except Exception:
        raise CartographyError("unknown_context_resource", rid) from None
    if r.get("main_map_fallback_role") != role:
        raise CartographyError("context_resource_not_authorized_for_role", {"resource": rid, "role": role})
    b = tuple(float(x) for x in ref["clip_lonlat"])
    cl = gctx.load(ctx.context_root, rid, bbox=b)
    win = gctx._rect(b)
    feats = []
    for g in gctx._clip(cl, win):
        feats.append((g, {}))
    rec = gctx.verify(ctx.context_root, rid)
    content = fingerprint({"resource": rid, "version": r["version"], "archive_sha256": r["archive_sha256"],
                           "clip_lonlat": list(b)})
    prov = Provenance(kind="context_resource",
                      ident={"resource_id": rid, "version": r["version"], "archive_sha256": r["archive_sha256"],
                             "clip_lonlat": list(b), "nominal_scale": r["nominal_scale"]},
                      access="PUBLIC", license=f"{r['provider']}: {r['license']}", content_sha256=content,
                      attribution={"tr": r["attribution"], "en": r["attribution"]},
                      scientific_status="CARTOGRAPHIC_CONTEXT", approval_status="NOT_APPLICABLE",
                      limitations=[r["main_map_fallback_limitation"]] if r.get("main_map_fallback_limitation") else [])
    v = VectorLayer(layer_id, role, kind, feats, cl.crs, prov)
    dens = win.Clone(); dens.Segmentize(0.05)
    v.coverage = {"geometry": dens, "record": {"source": "context registry (clip window of a global resource)",
                                               "resource_id": rid, "bbox_layer_crs": list(b),
                                               "layer_crs": cl.crs.GetName(), "accepted": True,
                                               "receipt_archive_sha256": rec.get("archive_sha256")}}
    return v


def _upstream_attribution(ctx: ResolveContext, rec: dict[str, Any]) -> dict[str, str] | None:
    """Başvuru (tematik olmayan) sonuç katmanının kaynak satırı: kaydın bildirdiği DATA girdilerinin tanımlayıcısındaki
    kurum (``provenance.source_institution``, yoksa ``owner``). Uydurulmaz: DATA erişimi yoksa veya kaynak
    doğrulanmamışsa ``source_attribution`` kuralı uygulanır."""
    if ctx.data_source is None or not rec.get("inputs"):
        return None
    from ..heat.data_client import DataAccessError, resolve_pinned
    parts: dict[str, list[str]] = {"tr": [], "en": []}
    for i in rec["inputs"]:
        did, ver = i.get("dataset_id"), i.get("dataset_version")
        if not did or not ver:
            continue
        try:
            desc, _pin = resolve_pinned(ctx.data_source, did, ver)
        except DataAccessError as exc:
            raise CartographyError("data_access_error", exc.code) from None
        prov = desc.get("provenance") or {}
        owner = str(prov.get("owner") or "").strip()
        inst = str(prov.get("source_institution") or "").strip()
        code = did.split("/")[1].split("_")[0] if did.count("/") >= 1 else did
        if owner and not owner.upper().startswith("UNVERIFIED"):
            txt = {"tr": f"{code}: {inst or owner}", "en": f"{code}: {inst or owner}"}
        else:
            txt = source_attribution(desc)
        for loc in ("tr", "en"):
            if txt[loc] not in parts[loc]:
                parts[loc].append(txt[loc])
    if not parts["en"]:
        return None
    return {loc: "; ".join(v) for loc, v in parts.items()}


def load_layer(ctx: ResolveContext, lay: dict[str, Any]) -> RasterLayer | VectorLayer:
    ref = lay["ref"]
    args = dict(layer_id=lay["layer_id"], role=lay["role"], kind=lay.get("kind", "polygon_outline"))
    if ref["kind"] == "fixture":
        out = fixtures.load(ref["fixture_id"], band=lay.get("band", 1), **args)
    elif ref["kind"] == "heat_result":
        out = heat_result_layer(ctx, ref, **args)
        if lay["role"] != "thematic" and out.prov.attribution is None:
            out.prov.attribution = _upstream_attribution(ctx, find_heat_result(ctx.analysis_root, ref["result_id"])[0])
    elif ref["kind"] == "data_source":
        out = data_source_layer(ctx, ref, band=lay.get("band", 1), **args)
    elif ref["kind"] == "context_resource":
        if not lay.get("context_fallback"):
            raise CartographyError("context_resource_requires_fallback_layer", lay["layer_id"])
        out = context_resource_layer(ctx, ref, **args)
    else:
        raise CartographyError("unauthorized_ref_kind", ref["kind"])
    if isinstance(out, VectorLayer):
        out.context_fallback = bool(lay.get("context_fallback"))
    if isinstance(out, VectorLayer):
        out = linearize_curves(out)
    return out


def linearize_curves(v: VectorLayer) -> VectorLayer:
    """Eğrisel geometriler (CurvePolygon, MultiSurface …) çizim, rasterleştirme ve kesişim için doğrusal halkalara
    çevrilir (GDAL varsayılan yay adımı). Kaynak dosya değişmez; sayı geometri kalite kaydına yazılır."""
    n = 0
    feats = []
    for g, a in v.features:
        if g is not None and g.HasCurveGeometry():
            g = g.GetLinearGeometry(); n += 1
        feats.append((g, a))
    if not n:
        return v
    v.features = feats
    v.curved_features_linearized = n  # type: ignore[attr-defined]
    return v


# --- CRS işlemleri ----------------------------------------------------------------------------------------------------

def _geog(s: osr.SpatialReference) -> osr.SpatialReference:
    g = osr.SpatialReference(); g.CopyGeogCSFrom(s)
    return g


AUTH_OP_KEYS = ("operation_id", "source_crs_id", "target_crs_id", "proj_pipeline", "decision_ref", "decision_status",
                "authorized_applications", "accuracy_statement")


def validate_authorized_operation(op: dict[str, Any]) -> dict[str, Any]:
    """Sahip yetkili işlem kaydı: zorunlu alanlar, açık PROJ boru hattı (ballpark/sınırsız işlem değil) ve doğruluk
    beyanı. Kayıt bir doğruluk İDDİASI üretmez; manifeste olduğu gibi yazılır."""
    if not isinstance(op, dict) or any(k not in op for k in AUTH_OP_KEYS):
        raise CartographyError("invalid_authorized_operation", sorted(set(AUTH_OP_KEYS) - set(op or {})))
    pipe = op["proj_pipeline"]
    if not (isinstance(pipe, str) and pipe.startswith("+proj=pipeline") and "ballpark" not in pipe.lower()):
        raise CartographyError("invalid_authorized_operation_pipeline", pipe)
    for k in ("source_crs_id", "target_crs_id"):
        if not (isinstance(op[k], str) and op[k].startswith("crs:")):
            raise CartographyError("invalid_authorized_operation_crs", {k: op[k]})
    if not (isinstance(op["authorized_applications"], list) and op["authorized_applications"]):
        raise CartographyError("invalid_authorized_operation_applications", op["authorized_applications"])
    return op


def coordinate_operation(src: osr.SpatialReference, dst: osr.SpatialReference, bbox: list[float] | None,
                         authorized: tuple[dict[str, Any], ...] | list[dict[str, Any]] = ()) -> dict[str, Any]:
    rec: dict[str, Any] = {"source_crs_id": hcrs.crs_id(src), "target_crs_id": hcrs.crs_id(dst)}
    if hcrs.equivalent(src, dst):
        rec.update({"kind": "identity", "authorized": True, "basis": "PROJ equivalent CRS"})
        return rec
    if hcrs.equivalent(_geog(src), _geog(dst)):
        rec.update({"kind": "conversion_only", "authorized": True,
                    "basis": "same geographic CRS/datum; map projection conversion is exact"})
        return rec
    ops = hcrs.operations(src, dst, bbox)
    cands = ops.get("operations", [])
    good = [i for i, o in enumerate(cands) if not o["ballpark"] and o["accuracy_m"] is not None
            and not o["grid_missing"]]
    rec.update({"kind": "transformation", "candidates": cands,
                "only_ballpark": ops.get("only_ballpark"), "proj_version": ops.get("proj_version")})
    if good:
        bi = min(good, key=lambda i: cands[i]["accuracy_m"])
        best = dict(cands[bi])
        pipes = operation_pipelines(src, dst, bbox)
        # projinfo özet ve tam çıktısı aynı sırayı verir; yine de özet satırıyla birebir eşleşme şartı aranır
        if bi < len(pipes) and pipes[bi][0] == (best["id"], best["name"]):
            best["proj_pipeline"] = pipes[bi][1]
            rec.update({"authorized": True, "selected": best, "candidate_index": bi,
                        "basis": "PROJ operation with stated accuracy, not ballpark; this exact pipeline is applied"})
        else:
            rec.update({"authorized": False, "selected": best,
                        "basis": "selected PROJ operation could not be bound to an explicit pipeline — unresolved"})
    else:
        rec.update({"authorized": False, "basis": "no operation with known accuracy (ballpark/unknown) — unresolved"})
    if not rec["authorized"]:
        hit = [o for o in authorized if o["source_crs_id"] == rec["source_crs_id"] and o["target_crs_id"] == rec["target_crs_id"]]
        if len(hit) > 1:
            raise CartographyError("ambiguous_authorized_operation", [o["operation_id"] for o in hit])
        if hit:
            o = hit[0]
            rec.update({"authorized": True, "authorization": "owner_decision", "candidate_index": None,
                        "selected": {"id": o["operation_id"], "name": o.get("name") or o["operation_id"],
                                     "accuracy_m": None, "ballpark": False, "grid_missing": False,
                                     "time_dependent": False, "proj_pipeline": o["proj_pipeline"],
                                     "decision_ref": o["decision_ref"], "decision_status": o["decision_status"],
                                     "authorized_applications": list(o["authorized_applications"]),
                                     "accuracy_statement": o["accuracy_statement"]},
                        "basis": f"owner-authorized coordinate operation ({o['decision_ref']}, {o['decision_status']}); "
                                 "this exact pipeline is applied; fit-for-purpose authorization, not a proven positional "
                                 "accuracy"})
    return rec


_OP_HEADER = re.compile(r"^Operation No\. \d+:\s*$")


def operation_pipelines(src: osr.SpatialReference, dst: osr.SpatialReference, bbox: list[float] | None
                        ) -> list[tuple[tuple[str, str], str]]:
    """Aynı ``projinfo`` sorgusunun (``hcrs.operations`` ile aynı argümanlar, özetsiz) her aday için açık PROJ boru
    hattı: [((id, ad), boru hattı)], aday sırasıyla."""
    import subprocess

    exe = hcrs._projinfo()
    if not exe:
        return []
    cmd = [exe, "-s", hcrs.wkt2(src), "-t", hcrs.wkt2(dst), "--spatial-test", "intersects", "-o", "PROJ"]
    if bbox:
        cmd += ["--bbox", ",".join(f"{v:.6f}" for v in bbox)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    out: list[tuple[tuple[str, str], str]] = []
    lines = r.stdout.splitlines()
    i = 0
    while i < len(lines):
        if not _OP_HEADER.match(lines[i].strip()):
            i += 1; continue
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        m = hcrs.OP_LINE.match(lines[j].strip()) if j < len(lines) else None
        k = j + 1
        while k < len(lines) and lines[k].strip() != "PROJ string:":
            k += 1
        body = []
        k += 1
        while k < len(lines) and lines[k].strip() and not lines[k].startswith("---"):
            body.append(lines[k].strip()); k += 1
        if m and body:
            out.append(((m.group("id"), m.group("name")), " ".join(body)))
        else:
            out.append((("", ""), ""))
        i = k
    return out


def transform_vector(v: VectorLayer, dst: osr.SpatialReference, op: dict[str, Any]) -> VectorLayer:
    """Vektörü görüntü CRS'ine taşır. Yetkili ``transformation`` → çözümlemede seçilip kaydedilen PROJ boru hattı
    birebir uygulanır (ballpark kapalı); ``conversion_only`` → ballpark kapalı; yetkisiz (yalnız yerel ön izleme)
    → ballpark açık."""
    src = v.crs.Clone(); src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    d = dst.Clone(); d.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    opts = osr.CoordinateTransformationOptions()
    opts.SetBallparkAllowed(not op["authorized"])
    if op["authorized"] and op["kind"] == "transformation":
        pipe = (op.get("selected") or {}).get("proj_pipeline")
        if not pipe:
            raise CartographyError("authorized_operation_not_bound", v.layer_id)
        opts.SetOperation(pipe)
    ct = osr.CoordinateTransformation(src, d, opts)
    feats = []
    for g, a in v.features:
        if g is None:
            feats.append((None, a)); continue
        g2 = g.Clone()
        g2.Transform(ct)
        feats.append((g2, a))
    cov = v.coverage
    if cov and cov.get("geometry") is not None:
        cg = cov["geometry"].Clone(); cg.Transform(ct)  # kapsam, katmanla AYNI işlemle taşınır
        cov = {"geometry": cg, "record": {**cov["record"], "coordinate_operation": op.get("kind")}}
    return VectorLayer(v.layer_id, v.role, v.kind, feats, d, v.prov, cov, v.context_fallback)


# --- ana çözümleme ----------------------------------------------------------------------------------------------------

def _bbox_wgs84(layer: RasterLayer | VectorLayer) -> list[float] | None:
    try:
        b = layer.bounds()
        src = layer.crs.Clone(); src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        g = _geog(layer.crs); g.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ct = osr.CoordinateTransformation(src, g)
        pts = [ct.TransformPoint(x, y)[:2] for x in (b[0], b[2]) for y in (b[1], b[3])]
        return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]
    except RuntimeError:
        return None


def resolve_map_inputs(spec: dict[str, Any], ctx: ResolveContext | None = None) -> Resolved:
    """Doğrulanmış MapSpec → yetkili girdiler. Uyumsuz statü/erişim/sınırlılık veya yetkisiz CRS işlemi → hata."""
    ctx = ctx or ResolveContext()
    from .spec import layers as spec_layers
    lays = spec_layers(spec)
    loaded: dict[str, RasterLayer | VectorLayer] = {}
    for lid, lay in lays.items():
        loaded[lid] = load_layer(ctx, lay)
    th_id = spec["spatial"]["thematic_layers"][0]["layer_id"]
    th = loaded[th_id]
    kind = spec["spatial"]["thematic_layers"][0]["kind"]
    if kind.startswith("raster") and not isinstance(th, RasterLayer):
        raise CartographyError("thematic_kind_mismatch", kind)
    if not kind.startswith("raster") and not isinstance(th, VectorLayer):
        raise CartographyError("thematic_kind_mismatch", kind)

    # görüntü CRS'i
    dc = spec["spatial"]["display_crs"]
    if "native_of" in dc:
        display = loaded[dc["native_of"]].crs.Clone()
    else:
        display = hcrs.parse(dc["definition"])
    display.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    sc = spec["spatial"]["source_crs"]
    if sc != "from_inputs" and sc != hcrs.crs_id(th.crs):
        raise CartographyError("declared_source_crs_mismatch", {"declared": sc, "actual": hcrs.crs_id(th.crs)})

    # koordinat işlemleri
    preview = spec["spatial"]["overlay_policy"] == "local_provisional_preview"
    ops, blockers, provisional = [], [], False
    auth_ops = tuple(validate_authorized_operation(o) for o in ctx.authorized_operations)
    for lid, layer in sorted(loaded.items()):
        if layer.role == "locator_country":
            continue  # konum haritası kendi izdüşümünü kullanır (render aşamasında, aynı datum şartı)
        op = coordinate_operation(layer.crs, display, _bbox_wgs84(layer), auth_ops)
        op["layer_id"] = lid
        ops.append(op)
        if not op["authorized"]:
            if preview:
                op["policy"] = "local_provisional_preview: ballpark operation used; NOT a verified overlay"
                provisional = True
            else:
                raise CartographyError("unverified_coordinate_operation", {"layer_id": lid, "basis": op["basis"]})
        if op["kind"] != "identity" and isinstance(layer, VectorLayer):
            loaded[lid] = transform_vector(layer, display, op)
    declared_ops = spec["spatial"].get("coordinate_operation_refs") or []
    for d in declared_ops:
        if not any(d.get("layer_id") == o["layer_id"] and d.get("kind") == o["kind"] for o in ops):
            raise CartographyError("declared_coordinate_operation_mismatch", d)

    # ızgara
    gref = spec["spatial"]["grid_ref"]
    if isinstance(th, RasterLayer):
        gid = "grid:" + fingerprint(th.grid_record())[:20]
        if gref not in ("from_input", gid):
            raise CartographyError("grid_ref_mismatch", {"declared": gref, "actual": gid})
    else:
        gid = None
        if gref not in ("not_applicable", "from_input"):
            raise CartographyError("grid_ref_mismatch", {"declared": gref, "actual": None})

    # statüler ve kalıtım
    ptype = spec["identity"]["product_type"]
    tprov = th.prov
    if ptype == "scientific_result":
        if tprov.kind != "heat_result":
            raise CartographyError("scientific_result_requires_result_input")
        if tprov.ident["result_id"] != spec["identity"]["scientific_result_id"]:
            raise CartographyError("scientific_result_id_mismatch")
        sci_status, approval = tprov.scientific_status, tprov.approval_status
    elif ptype == "source_reference":
        if tprov.kind != "data_source":
            raise CartographyError("source_reference_requires_data_source_input")
        sci_status, approval = "SOURCE_REFERENCE", "NOT_APPLICABLE"
    else:
        sci_status, approval = "SYNTHETIC_FIXTURE", "NOT_APPLICABLE"
    derived_status = f"{sci_status}:{approval}"
    if spec["semantics"]["scientific_acceptance_status"] != derived_status:
        raise CartographyError("declared_acceptance_status_mismatch",
                               {"declared": spec["semantics"]["scientific_acceptance_status"], "derived": derived_status})
    gates = []
    inherited: list[str] = []
    for lid, layer in sorted(loaded.items()):
        p = layer.prov
        for lim in p.limitations:
            if lim not in inherited:
                inherited.append(lim)
        if p.gate:
            gates.append({"layer_id": lid, **p.gate})
            for lim in p.gate.get("required_limitations", []) or []:
                if lim not in inherited:
                    inherited.append(lim)
    psm = spec["masks"]["physical_surface_mask"]
    if isinstance(psm, dict):
        mlayer = loaded[psm["layer_id"]]
        if psm["status"] == "verified" and any("provisional" in x.lower() for x in mlayer.prov.limitations):
            raise CartographyError("provisional_surface_mask_declared_verified", psm["layer_id"])
    missing = [x for x in inherited if x not in spec["semantics"]["validity_limitations"]]
    if missing:
        raise CartographyError("inherited_limitation_missing", missing)
    if provisional:
        msg = "provisional overlay: unverified coordinate operation (ballpark); local preview only"
        if msg not in inherited:
            inherited.append(msg)
    for o in ops:
        sel = o.get("selected") or {}
        if o.get("authorization") == "owner_decision":
            msg = (f"overlay coordinate operation {sel['id']} authorized by {sel['decision_ref']} ({sel['decision_status']}) "
                   f"for {', '.join(sel['authorized_applications'])} only; not a proven positional accuracy")
            if msg not in inherited:
                inherited.append(msg)

    # erişim
    classes = {lid: lay.prov.access for lid, lay in loaded.items()}
    worst = max(classes.values(), key=lambda c: ACCESS_RANK.get(c, 2))
    derived_access = "PUBLIC" if worst in ("PUBLIC", "SYNTHETIC") else worst
    decl = spec["governance"]["derived_access_class"]
    if decl != "inherit" and decl != derived_access:
        raise CartographyError("declared_access_class_mismatch", {"declared": decl, "derived": derived_access})
    access = {"classification": derived_access, "inputs": classes,
              "redistribution": "permitted_with_attribution" if derived_access == "PUBLIC" else "not_permitted",
              "synthetic_only": all(c == "SYNTHETIC" for c in classes.values())}
    licenses = sorted({lay.prov.license for lay in loaded.values()} | set(spec["governance"]["licenses"]))
    attribution = list(spec["governance"]["required_attribution"])
    for lay in loaded.values():
        if lay.prov.attribution and lay.prov.attribution not in attribution:
            attribution.append(lay.prov.attribution)

    # konum haritası bağlamı (yalnız kartografik; bilimsel kimlik ve erişim sınıfı dışında)
    context = None
    lspec = spec["presentation"].get("locator")
    if lspec:
        from . import context as gctx
        try:
            context = {"locator": gctx.locator_context(ctx.context_root, lspec)}
        except CartographyError as exc:
            blockers.append({"code": "locator_context_missing", "element": "locator",
                             "detail": {"error": exc.code, "info": exc.detail}})
        if context:
            for r in context["locator"]["resources"]:
                lic = f"{r['provider']}: {r['license']}"
                if lic not in licenses:
                    licenses.append(lic)
            ne = {"tr": "Natural Earth", "en": "Natural Earth"}
            if ne not in attribution:
                attribution.append(ne)
    # su alanı adlarının dil karşılıkları (yalnız ad sözlüğü; Natural Earth geometrisi ana haritada kullanılmaz).
    # Kaynak ad (ör. HD10 ADI) özgün dilde kalır; başka dilde etiket yalnız tekil ve doğrulanmış eşleşmeyle yazılır.
    labelled = {}
    for lay in spec["spatial"]["reference_layers"]:
        lf = lay.get("label_field")
        if lf and lay["role"] in ("sea", "inland_water"):
            for _g, a in loaded[lay["layer_id"]].features:
                if a.get(lf):
                    labelled[str(a[lf])] = None
    if labelled:
        from . import context as gctx
        ex = {}
        for n in sorted(labelled):
            try:
                ex[n] = {"en": gctx.exonym(ctx.context_root, n, "en-US"),
                         "source": "natural_earth.marine_polys_10m (name dictionary only)"}
            except CartographyError as exc:
                ex[n] = {"en": None, "source": exc.code}
        context = dict(context or {})
        if (spec["identity"].get("analysis_stage"),spec["identity"]["study_area_id"]) == ("CP03","istanbul"):
            for n,v in {"BOĞAZ":"Bosphorus","HALİÇ":"Golden Horn"}.items():
                if n in ex:
                    ex[n] = dict(en=v,source="https://www.ktb.gov.tr/EN-120287/turkiye-on-the-world-heritage-list.html")
        context["exonyms"] = ex
        if any(v["en"] for v in ex.values()):
            context["exonym_resource"] = gctx.resource_ref("natural_earth.marine_polys_10m")
            ne = {"tr": "Natural Earth", "en": "Natural Earth"}
            if ne not in attribution:
                attribution.append(ne)

    gate_blocks_approval = any(g.get("approval_allowed") is False for g in gates)
    statuses = {
        "scientific_input_status": sci_status,
        "scientific_acceptance_status": approval,
        "acceptance_gate_ceiling": max((g.get("ceiling") for g in gates if g.get("ceiling")), default=None,
                                       key=lambda c: ("PASS", "PASS_WITH_LIMITATIONS", "INSUFFICIENT_EVIDENCE").index(c)
                                       if c in ("PASS", "PASS_WITH_LIMITATIONS", "INSUFFICIENT_EVIDENCE") else 3),
        "gate_blocks_owner_approval": gate_blocks_approval,
        "provisional_overlay": provisional,
    }
    inputs = [{"layer_id": lid, "role": lay.role, **lay.prov.record()} for lid, lay in sorted(loaded.items())]
    th_spec = spec["spatial"]["thematic_layers"][0]
    # bilimsel nicelik = girdi + seçilen alan (bant / alt katman / öznitelik) + değişken anlamı.
    # Sunum ayarları (palet, sınıflama, düzen, dil) burada YOKTUR.
    selection = {"layer_kind": kind, "ref": th_spec["ref"],
                 "band": th.band if isinstance(th, RasterLayer) else None,
                 "sublayer": th_spec["ref"].get("sublayer"), "value_field": th_spec.get("value_field")}
    variable = {"variable_id": spec["identity"].get("variable_id"),
                **{k: spec["semantics"].get(k) for k in ("quantity_kind", "quantity_semantics", "unit",
                                                          "measurement_support")}}
    sci_identity = {"product_type": ptype,
                    "scientific_result_id": spec["identity"].get("scientific_result_id"),
                    "thematic_input": tprov.record(), "thematic_selection": selection, "variable": variable,
                    "grid_id": gid,
                    "source_identity_sha256": fingerprint(sorted((i["layer_id"], i["content_sha256"]) for i in inputs))}
    return Resolved(spec=spec, layers=loaded, display_crs=display, operations=ops, provisional_overlay=provisional,
                    statuses=statuses, access=access, limitations=inherited, licenses=licenses,
                    attribution=attribution, inputs=inputs, scientific_identity=sci_identity, gates=gates,
                    blockers=blockers, context=context)
