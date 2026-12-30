"""Koleksiyon öncelikli bilimsel katalog (yalnız okuma; mevcut dizin kayıtları + sunum metadata'sı).

Hiyerarşi: şehir → tema → koleksiyon (sürüm paketi) → bileşen (katman, tablo, raster, sahne koleksiyonu) → varlık.

İlkeler:
- Kanonik kimlikler, şemalar, kalite ve erişim sınıfı DEĞİŞMEZ; sunum metadata'sı yalnız insan-okur başlık, kısa özet
  ve tema yerleşimi ekler (``presentation/catalog_presentation.json`` + isteğe bağlı veri kökü dosyası).
- Bilinmeyen değer bilinmiyor kalır. Analiz hazırlığı paketin kendi beyanıdır (``RELEASE_STATUS.json``); beyan yoksa
  ``NOT_DECLARED``. Yayın, bütünlük, bilimsel kalite, anlamsal doğrulama, erişim ve hazırlık ayrı kavramlardır.
- Yanıtlar fiziksel yol, nesne anahtarı veya önek İÇERMEZ (erişim denetimi gereken bilgiler yalnız mevcut erişim
  sözleşmesindedir); kayıt değerleri (konumlar, adlar) okunmaz.
"""

from __future__ import annotations

import csv
import functools
import io
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from . import catalog
from .catalog_index import _query, index_path

SCHEMA = "thermalis.data.collections/1"
DEFAULT_PRESENTATION = Path(__file__).with_name("presentation") / "catalog_presentation.json"
OVERRIDE_NAME = "catalog_presentation.json"
READINESS_DOCS = ("package/RELEASE_STATUS.json", "payload/RELEASE_STATUS.json", "payload/PACKAGE/RELEASE_STATUS.json")
QUALITY_ORDER = ("QA_PASS", "QA_CONDITIONAL", "QA_PENDING", "QA_FAIL")
LIMIT_COMPONENTS_FOR_SEARCH = 5000


# --------------------------------------------------------------------------- sunum metadata'sı

def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def presentation(data_root: Path) -> dict[str, Any]:
    """Varsayılan sunum dosyası + veri kökündeki isteğe bağlı genişletme (tema kimliğine / koleksiyon anahtarına göre)."""
    base = _read_json(DEFAULT_PRESENTATION)
    extra = _read_json(catalog.data_dir(data_root) / OVERRIDE_NAME)
    themes = {t["id"]: t for t in base.get("themes", []) if isinstance(t, dict) and t.get("id")}
    for t in extra.get("themes", []) or []:
        if isinstance(t, dict) and t.get("id"):
            themes[t["id"]] = {**themes.get(t["id"], {}), **t}
    return {"themes": sorted(themes.values(), key=lambda t: (t.get("order", 1000), t["id"])),
            "cities": {**base.get("cities", {}), **(extra.get("cities") or {})},
            "collections": {**base.get("collections", {}), **(extra.get("collections") or {})}}


def _collection_presentation(pres: dict[str, Any], family: str, place: str) -> dict[str, Any]:
    """Aile metni + varsa ``places.<YER>`` farkları (aynı ailede farklı algılayıcı: başlık, özet, bant adları)."""
    base = pres["collections"].get(family) or {}
    own = (base.get("places") or {}).get(place) or {}
    merged = {k: {**(base.get(k) or {}), **own[k]} for k in ("components", "variables") if own.get(k)}
    return {**base, **own, **merged}


def _split(dataset_id: str) -> tuple[str, str, str]:
    parts = dataset_id.split("/")
    family = parts[1] if len(parts) > 1 else dataset_id
    place = parts[2] if len(parts) > 2 else ""
    return family, place, place.split("_")[0] if place else ""


@functools.lru_cache(maxsize=64)
def _csv_lookup(path: str, mtime: float, key: str, value: str) -> dict[str, str]:
    try:
        rows = csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8-sig")))
        return {str(r.get(key, "")).strip(): str(r.get(value, "")).strip() for r in rows if r.get(key)}
    except (OSError, ValueError, csv.Error):
        return {}


def _component_title(pres: dict[str, Any], name: str, folder: Path | None) -> dict[str, Any]:
    exact = (pres.get("components") or {}).get(name)
    if exact:
        return {"tr": exact.get("tr"), "en": exact.get("en"), "source": "presentation"}
    for rule in pres.get("component_patterns") or []:
        m = re.match(rule.get("pattern", "$^"), name)
        if not m:
            continue
        groups = {str(i): g for i, g in enumerate(m.groups(), start=1)}
        lookup, label = rule.get("lookup") or {}, None
        if lookup and folder is not None:
            doc = folder.joinpath(*str(lookup.get("document", "")).split("/"))
            if doc.is_file():
                label = _csv_lookup(str(doc), doc.stat().st_mtime, lookup.get("key", ""), lookup.get("value", "")).get(
                    groups.get(str(lookup.get("group", 1)), ""))
        template = rule.get("title") if label else rule.get("fallback") or rule.get("title")
        out = {}
        for lang in ("tr", "en"):
            text = str((template or {}).get(lang) or name)
            for k, v in groups.items():
                text = text.replace("{" + k + "}", v)
            out[lang] = text.replace("{name}", label or name)
        return {**out, "source": "presentation_pattern" + ("+document" if label else "")}
    return {"tr": None, "en": None, "source": "identifier"}


# --------------------------------------------------------------------------- yardımcılar

def _component_kind(role: str | None, fmt: str | None, geometry: str | None) -> str:
    role, fmt = role or "", fmt or ""
    if role == "raster_collection" or geometry == "RasterCollection":
        return "raster_collection"
    if fmt == "directory_manifest":
        return "file_collection"
    if fmt == "geotiff" or geometry == "Raster":
        return "raster"
    if fmt == "csv_table":
        return "time_series" if "time_series" in role else "table"
    if fmt == "filegdb_vector" or (geometry and geometry not in ("None", "Raster")):
        return "vector"
    return "other"


def _readiness(folder: Path | None) -> dict[str, Any]:
    """Paketin kendi analiz hazırlığı beyanı (değiştirilmez, yükseltilmez)."""
    if folder is not None:
        for rel in READINESS_DOCS:
            doc = _read_json(folder.joinpath(*rel.split("/")))
            if not doc:
                continue
            value = doc.get("analysis_readiness")
            if value is None:
                value = next((v.get("analysis_readiness") for v in doc.values() if isinstance(v, dict) and v.get("analysis_readiness")), None)
            if value is None and doc.get("analysis_ready") is False:
                value = "NOT_READY"
            if value:
                return {"state": str(value), "source": rel, "release_readiness": doc.get("release_readiness") or doc.get("status")}
    return {"state": "NOT_DECLARED", "source": None, "release_readiness": None}


def _resolution(raster: dict[str, Any] | None, crs_name: str | None) -> dict[str, Any] | None:
    if not raster or not raster.get("resolution"):
        return None
    """Piksel boyutu ve birimi. Birim yalnız CRS'den çıkarılabiliyorsa verilir; çıkarılamazsa ``crs_unit`` (bilinmiyor)."""
    rx = abs(float(raster["resolution"][0]))
    epsg, kind, linear = raster.get("epsg"), None, None
    if epsg:
        try:
            from osgeo import osr

            osr.UseExceptions()
            srs = osr.SpatialReference()
            if srs.ImportFromEPSG(int(epsg)) == 0:
                kind = "projected" if srs.IsProjected() else "geographic" if (srs.IsGeographic() or srs.IsCompound()) else None
                linear = srs.GetLinearUnitsName() if srs.IsProjected() else None
        except Exception:  # noqa: BLE001 - bilinmiyor kalır
            kind = None
    gt = raster.get("geotransform") or []
    if kind is None and "utm" in (crs_name or "").lower():
        kind, linear = "projected", "metre"
    if kind is None and len(gt) >= 4 and (abs(float(gt[0])) > 360 or abs(float(gt[3])) > 90):
        kind = "projected"  # koordinatlar derece olamaz; doğrusal birim bilinmiyor
    if kind == "geographic":
        return {"value": round(rx * 3600, 3), "unit": "arcsec"}
    if kind == "projected" and str(linear or "").lower() in ("metre", "meter", "m"):
        return {"value": round(rx, 3), "unit": "m"}
    return {"value": round(rx, 6), "unit": "crs_unit"}


STRUCTURED_KINDS = ("vector", "raster", "raster_collection", "table", "time_series")


def _format_support(comps: list[dict[str, Any]]) -> dict[str, Any]:
    published = [c for c in comps if c["published"]]
    readable = sum(1 for c in published if c["kind"] in STRUCTURED_KINDS)
    state = ("STRUCTURED" if published and readable == len(published) else "FILE_ARCHIVE" if published and readable == 0
             else "PARTIAL" if published else "NONE")
    return {"state": state, "readable": readable, "published": len(published)}


def _has_gtiff(data_root: Path, ds: str, ver: str) -> bool:
    return bool(_query(data_root, "SELECT 1 FROM collection_assets WHERE dataset_id=? AND version=? AND driver='GTiff' LIMIT 1", (ds, ver)))


def _index_mtime(data_root: Path) -> float:
    p = index_path(data_root)
    return p.stat().st_mtime if p.is_file() else 0.0


# --------------------------------------------------------------------------- katalog

def build_catalog(data_root: Path) -> dict[str, Any]:
    pres_mtime = max((p.stat().st_mtime for p in (DEFAULT_PRESENTATION, catalog.data_dir(data_root) / OVERRIDE_NAME) if p.is_file()), default=0)
    return _build_cached(str(data_root), _index_mtime(data_root), pres_mtime)


@functools.lru_cache(maxsize=8)
def _build_cached(root: str, _index_mtime: float, _pres_mtime: float) -> dict[str, Any]:
    from .catalog_index import effective_record

    data_root = Path(root)
    pres = presentation(data_root)
    theme_by_category = {c: t["id"] for t in pres["themes"] for c in t.get("categories") or []}
    versions = _query(data_root, "SELECT * FROM dataset_versions ORDER BY dataset_id, registered_at")
    latest_rows = {d["dataset_id"]: d["latest_registered"] for d in _query(data_root, "SELECT dataset_id, latest_registered FROM datasets WHERE kind='dataset'")}
    by_ds: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in versions:
        by_ds[v["dataset_id"]].append(v)
    layers = defaultdict(list)
    for l in _query(data_root, "SELECT l.*, a.format AS format FROM layers l LEFT JOIN assets a ON a.asset_id=l.source_asset_id ORDER BY l.layer_name"):
        layers[(l["dataset_id"], l["version"])].append(l)
    storage = {(s["dataset_id"], s["version"]): s for s in _query(data_root, "SELECT * FROM storage_locations")}
    profile = {(p["dataset_id"], p["version"]): p for p in _query(data_root, "SELECT * FROM dataset_profile")}
    lmeta = {(m["layer_dataset_id"], m["version"]): m for m in _query(data_root, "SELECT * FROM layer_metadata")}
    temporal = defaultdict(list)
    for t in _query(data_root, "SELECT * FROM temporal_entries ORDER BY rowid"):
        temporal[(t["dataset_id"], t["version"])].append({k: t[k] for k in ("scope", "kind", "start_value", "end_value", "continuity", "status", "basis", "note")})
    verif = defaultdict(list)
    for r in _query(data_root, "SELECT dataset_id, version, at, status FROM verifications ORDER BY at"):
        verif[(r["dataset_id"], r["version"])].append(r)
    sem = defaultdict(Counter)
    for r in _query(data_root, "SELECT dataset_id, status, COUNT(*) AS n FROM semantic_fields GROUP BY dataset_id, status"):
        sem[r["dataset_id"]][r["status"]] += r["n"]
    undefined = defaultdict(int)
    for r in _query(data_root, "SELECT dataset_id, version, unexpected_codes FROM domain_details"):
        if str(r["unexpected_codes"] or "").startswith("{") and "UNEXPECTED_CODES_PRESENT" in r["unexpected_codes"]:
            undefined[(r["dataset_id"], r["version"])] += 1
    items_stats = {}
    for r in _query(data_root, "SELECT dataset_id, version, COUNT(*) AS n, MIN(acquisition_date) AS first, MAX(acquisition_date) AS last, "
                               "GROUP_CONCAT(DISTINCT substr(acquisition_date, 6, 2)) AS months, GROUP_CONCAT(DISTINCT platform) AS platforms "
                               "FROM collection_items GROUP BY dataset_id, version"):
        items_stats[(r["dataset_id"], r["version"])] = r
    bands = defaultdict(list)  # raster sahne koleksiyonu bantları: arama ve özet için (kod + kaynak başlığı)
    for r in _query(data_root, "SELECT DISTINCT dataset_id, version, band_code, title FROM collection_assets WHERE is_raster=1 ORDER BY band_code"):
        bands[(r["dataset_id"], r["version"])].append((r["band_code"], r["title"]))
    issues = Counter((r["dataset_id"], r["version"]) for r in _query(data_root, "SELECT dataset_id, version FROM record_issues"))
    revisions = Counter((r["dataset_id"], r["version"]) for r in _query(data_root, "SELECT dataset_id, version FROM metadata_revisions WHERE applied=1"))

    collections = []
    for ds, vs in sorted(by_ds.items()):
        latest_ver = latest_rows.get(ds) or vs[-1]["version"]
        dv = next((v for v in vs if v["version"] == latest_ver), vs[-1])
        ver = dv["version"]
        family, place, city = _split(ds)
        cp = _collection_presentation(pres, family, place)
        prof = profile.get((ds, ver)) or {}
        folder = Path(dv["record_dir"]) if dv.get("record_dir") else None
        record = {}
        if folder and (folder / "version.json").is_file():
            try:
                record = effective_record(data_root, folder, "version.json")
            except (OSError, ValueError):
                record = {}
        src = record.get("source") or {}
        comps = []
        for l in layers.get((ds, ver), []):
            kind = _component_kind(l["role"], l["format"], l["geometry_type"])
            lrec = (record.get("layers") or {}).get(l["layer_name"]) or {}
            meta = lmeta.get((l["layer_dataset_id"], ver)) or {}
            comps.append({
                "id": l["layer_dataset_id"], "name": l["layer_name"], "title": _component_title(cp, l["layer_name"], folder),
                "source_title": meta.get("title"), "kind": kind, "role": l["role"], "format": l["format"], "published": bool(l["published"]),
                "geometry_type": l["geometry_type"] if kind == "vector" else None,
                "feature_count": l["feature_count"] if kind in ("vector", "table", "time_series") else None,
                "item_count": l["feature_count"] if kind == "raster_collection" else None,
                "resolution": _resolution(lrec.get("raster"), l["crs_name"]) if kind == "raster" else None,
                "crs_name": l["crs_name"], "dataset_version": l["dataset_version"], "content_id": l["content_id"]})
        kinds = sorted({c["kind"] for c in comps})
        stats = items_stats.get((ds, ver))
        if stats and any(c["kind"] == "raster_collection" for c in comps):
            asset = _query(data_root, "SELECT res_x, epsg FROM collection_assets WHERE dataset_id=? AND version=? AND is_raster=1 AND res_x IS NOT NULL "
                                      "GROUP BY res_x, epsg ORDER BY COUNT(*) DESC LIMIT 1", (ds, ver))
            for c in comps:
                if c["kind"] == "raster_collection" and asset:
                    c["resolution"] = _resolution({"resolution": [asset[0]["res_x"]], "epsg": asset[0]["epsg"]}, None)
        resolutions = sorted({(c["resolution"]["value"], c["resolution"]["unit"]) for c in comps if c.get("resolution") and c["published"]})
        theme = cp.get("theme") or theme_by_category.get(prof.get("category") or "") or "unclassified"
        title = cp.get("title") or {}
        record_title = prof.get("title_tr") or prof.get("title") or dv.get("title_label")
        summary = cp.get("summary") or {}
        source_summary = next((lmeta.get((c["id"], ver), {}).get("description") for c in comps if lmeta.get((c["id"], ver), {}).get("description")), None)
        entries = temporal.get((ds, ver), [])
        known = [e for e in entries if e["status"] != "UNKNOWN" and e["kind"] != "validity_period"]
        starts = [e["start_value"] for e in known if e["start_value"]]
        ends = [e["end_value"] or e["start_value"] for e in known if e["end_value"] or e["start_value"]]
        loc = storage.get((ds, ver)) or {}
        v_hist = verif.get((ds, ver), [])
        last_ok = next((v["at"] for v in reversed(v_hist) if v["status"] == "PASS"), None)
        integrity = {"status": v_hist[-1]["status"] if v_hist else None, "last_successful_at": last_ok, "checks": len(v_hist),
                     "method": "reverification" if v_hist else None}
        commit = _read_json(folder / "_COMMIT.json") if folder else {}
        if commit.get("verification") == "full_sha256_read_back" and not v_hist:
            # Bulut işareti yalnız her nesne baştan sona yeniden okunup SHA-256 doğrulandıktan sonra yazılır.
            integrity = {"status": "PASS", "last_successful_at": commit.get("committed_at"), "checks": 1,
                         "method": "commit_full_sha256_read_back"}
        sem_c = sem.get(ds, Counter())
        readiness = _readiness(folder)
        months = sorted({int(m) for m in (stats or {}).get("months", "").split(",") if m.strip().isdigit()}) if stats else []
        collection = {
            "id": ds, "family": family, "place": place, "city": {"code": city, **(pres["cities"].get(city) or {})},
            "theme": theme, "theme_title": next((t.get("title") for t in pres["themes"] if t["id"] == theme), None),
            "title": {"tr": title.get("tr") or record_title, "en": title.get("en") or prof.get("title") or record_title,
                      "source": "presentation" if title else ("record" if record_title else "identifier")},
            "summary": {"tr": summary.get("tr") or source_summary, "en": summary.get("en") or (source_summary if not summary else None),
                        "source": cp.get("summary_source") if summary else ("source_description" if source_summary else None)},
            "source": {"organization": dv.get("owner") or prof.get("providing_organization"), "product": src.get("product"),
                       "citation": src.get("citation"), "doi": src.get("doi")},
            "version": ver, "versions": [v["version"] for v in vs], "registered_at": dv.get("registered_at"),
            "package_id": dv.get("package_id"), "data_types": kinds,
            "formats": sorted({c["format"] for c in comps if c["format"]} | ({"geotiff"} if bands.get((ds, ver)) and any(
                c["kind"] == "raster_collection" for c in comps) and _has_gtiff(data_root, ds, ver) else set())),
            "components": comps,
            "variables": [{"code": code, "source_title": title, "title": {k: ((cp.get("variables") or {}).get(code) or {}).get(k) for k in ("tr", "en")}}
                          for code, title in bands.get((ds, ver), [])],
            "counts": {"components": len(comps), "published": sum(c["published"] for c in comps),
                       "auxiliary": sum(not c["published"] for c in comps), "items": stats["n"] if stats else None,
                       "features": sum(c["feature_count"] or 0 for c in comps if c["published"] and c["feature_count"] is not None) or None},
            "temporal": {"entries": entries, "start": min(starts) if starts else None, "end": max(ends) if ends else None,
                         "continuity": sorted({e["continuity"] for e in known}), "acquisition_months": months,
                         "known": bool(known)},
            "spatial": {"crs": sorted({c["crs_name"] for c in comps if c["crs_name"]}) or ([dv["crs_name"]] if dv.get("crs_name") else []),
                        "resolutions": [{"value": v, "unit": u} for v, u in resolutions],
                        "geometry_types": sorted({c["geometry_type"] for c in comps if c["geometry_type"]})},
            "status": {
                "publication": {"state": "COMMITTED" if loc.get("backend") == "r2" else ("REGISTERED_LOCAL" if loc else "UNKNOWN"),
                                "backend": loc.get("backend"), "committed_at": loc.get("committed_at")},
                "integrity": integrity,
                "quality": {"status": dv.get("quality_status")},
                "semantics": {"verified": sem_c.get("USER_VERIFIED", 0), "declared": sem_c.get("SOURCE_DECLARED", 0),
                              "inferred": sem_c.get("INFERRED_UNVERIFIED", 0), "unknown": sem_c.get("UNKNOWN", 0), "total": sum(sem_c.values())},
                "access": {"classification": dv.get("access_class"), "physical_access": "open" if dv.get("access_class") == "PUBLIC" else "token_required"},
                "readiness": readiness,
                # Doğrulanmış erişilebilirlik: yayın + bütünlük kanıtı (bilimsel uygunluk DEĞİL).
                "accessibility": {"state": ("VERIFIED_RETRIEVABLE" if loc.get("backend") == "r2" and integrity["status"] == "PASS"
                                            else "LOCAL_VERIFIED" if loc.get("backend") == "local" and integrity["status"] == "PASS"
                                            else "NOT_VERIFIED")},
                # Biçim desteği: yayımlanmış bileşenlerden kaçının yapılandırılmış okuyucusu var (dosya arşivi yalnız korunur).
                "format_support": _format_support(comps),
            },
            "storage": {"backend": loc.get("backend"), "bytes": loc.get("total_bytes"), "objects": loc.get("object_count")},
            "record_issue_count": issues.get((ds, ver), 0), "revision_count": revisions.get((ds, ver), 0),
            "undefined_code_domains": undefined.get((ds, ver), 0),
        }
        collection["limitations"] = _limitations(collection, record, cp)
        collections.append(collection)
    themes_used = {c["theme"] for c in collections}
    themes = [{"id": t["id"], "order": t.get("order"), "title": t.get("title"), "summary": t.get("summary")}
              for t in pres["themes"] if t["id"] in themes_used]
    if "unclassified" in themes_used:
        themes.append({"id": "unclassified", "order": 10_000, "title": None, "summary": None})
    return {"schema": SCHEMA, "themes": themes, "cities": sorted({c["city"]["code"] for c in collections}), "collections": collections}


def _limitations(c: dict[str, Any], record: dict[str, Any], cp: dict[str, Any]) -> list[dict[str, Any]]:
    """Kayıtlardan türetilen sınırlamalar (kod + parametre; metni arayüz çevirir) + sunum dosyasındaki kaynaklı notlar."""
    out: list[dict[str, Any]] = []
    rd = c["status"]["readiness"]
    if rd["state"] != "NOT_DECLARED" and rd["state"].upper() not in ("READY", "ANALYSIS_READY"):
        out.append({"code": "READINESS_DECLARED", "params": {"state": rd["state"]}, "source": rd["source"]})
    elif rd["state"] == "NOT_DECLARED":
        out.append({"code": "READINESS_NOT_DECLARED", "params": {}, "source": None})
    if c["status"]["quality"]["status"] not in (None, "QA_PASS"):
        out.append({"code": "QUALITY_STATUS", "params": {"status": c["status"]["quality"]["status"]}, "source": "records/quality.json"})
    t = c["temporal"]
    if "selected_acquisitions" in t["continuity"]:
        out.append({"code": "SELECTED_ACQUISITIONS", "params": {"months": t["acquisition_months"], "items": c["counts"]["items"]},
                    "source": "records/collection.json"})
    if not t["entries"]:
        out.append({"code": "NO_TEMPORAL_METADATA", "params": {}, "source": None})
    unknown = sorted({e["kind"] for e in t["entries"] if e["status"] == "UNKNOWN"})
    if unknown:
        out.append({"code": "TEMPORAL_UNKNOWN", "params": {"kinds": unknown}, "source": "temporal_entries"})
    for name, layer in (record.get("layers") or {}).items():
        vr = ((layer or {}).get("raster") or {}).get("vertical_reference") or {}
        if vr.get("accuracy_status") == "NOT_VALIDATED" and not any(o["code"] == "VERTICAL_ACCURACY_NOT_VALIDATED" for o in out):
            out.append({"code": "VERTICAL_ACCURACY_NOT_VALIDATED", "params": {"datum": vr.get("datum_name"), "epsg": vr.get("epsg")},
                        "source": "metadata revision (vertical_reference)"})
        da = (layer or {}).get("data_availability") or {}
        if da.get("missing_semantics") == "NULL_NO_DATA_NOT_ZERO" and not any(o["code"] == "MISSING_IS_NULL" for o in out):
            out.append({"code": "MISSING_IS_NULL", "params": {}, "source": "metadata revision (data_availability)"})
    if c["undefined_code_domains"]:
        out.append({"code": "UNDEFINED_CODES", "params": {"domains": c["undefined_code_domains"]}, "source": "coded_value_assessment"})
    s = c["status"]["semantics"]
    if s["total"] and s["unknown"]:
        out.append({"code": "UNVERIFIED_MEANINGS", "params": {"unknown": s["unknown"], "total": s["total"]}, "source": "semantic dictionary"})
    if c["status"]["access"]["classification"] == "UNKNOWN":
        out.append({"code": "ACCESS_UNKNOWN", "params": {}, "source": "records/version.json access"})
    if "file_collection" in c["data_types"]:
        out.append({"code": "FILE_COLLECTION_ONLY", "params": {}, "source": "catalog component kinds"})
    if c["record_issue_count"]:
        out.append({"code": "RECORD_ISSUES", "params": {"count": c["record_issue_count"]}, "source": "record_issues"})
    for note in cp.get("limitations") or []:
        out.append({"code": note.get("code") or "NOTE", "params": {}, "text": note.get("text"), "source": note.get("source")})
    return out


def overview(data_root: Path) -> dict[str, Any]:
    cat = build_catalog(data_root)
    cols = cat["collections"]
    temporal_starts = [c["temporal"]["start"] for c in cols if c["temporal"]["start"]]
    temporal_ends = [c["temporal"]["end"] for c in cols if c["temporal"]["end"]]
    files = _query(data_root, "SELECT COUNT(*) AS n FROM assets WHERE kind <> 'container'")[0]["n"]
    scene_assets = _query(data_root, "SELECT COUNT(*) AS n FROM collection_assets")[0]["n"]
    return {
        "schema": SCHEMA, "cities": cat["cities"],
        "counts": {"collections": len(cols), "releases": sum(len(c["versions"]) for c in cols),
                   "themes": len(cat["themes"]), "components": sum(c["counts"]["components"] for c in cols),
                   "published_components": sum(c["counts"]["published"] for c in cols),
                   "auxiliary_components": sum(c["counts"]["auxiliary"] for c in cols),
                   "files": files, "scenes": sum(c["counts"]["items"] or 0 for c in cols), "scene_assets": scene_assets},
        "themes": [{**t, "collections": sum(1 for c in cols if c["theme"] == t["id"]),
                    "components": sum(c["counts"]["published"] for c in cols if c["theme"] == t["id"])} for t in cat["themes"]],
        "temporal": {"start": min(temporal_starts) if temporal_starts else None, "end": max(temporal_ends) if temporal_ends else None,
                     "without_known_dates": sum(1 for c in cols if not c["temporal"]["known"])},
        "quality": dict(Counter(c["status"]["quality"]["status"] or "UNKNOWN" for c in cols)),
        "readiness": dict(Counter(c["status"]["readiness"]["state"] for c in cols)),
        "accessibility": dict(Counter(c["status"]["accessibility"]["state"] for c in cols)),
        "format_support": dict(Counter(c["status"]["format_support"]["state"] for c in cols)),
        "access": dict(Counter(c["status"]["access"]["classification"] or "UNKNOWN" for c in cols)),
        "publication": {"committed": sum(c["status"]["publication"]["state"] == "COMMITTED" for c in cols),
                        "integrity_pass": sum(c["status"]["integrity"]["status"] == "PASS" for c in cols),
                        "verified_releases": sum(c["status"]["publication"]["state"] == "COMMITTED" and c["status"]["integrity"]["status"] == "PASS"
                                                 for c in cols),
                        "cloud_bytes": sum(c["storage"]["bytes"] or 0 for c in cols if c["storage"]["backend"] == "r2"),
                        "cloud_objects": sum(c["storage"]["objects"] or 0 for c in cols if c["storage"]["backend"] == "r2")},
        "semantics": {k: sum(c["status"]["semantics"][k] for c in cols) for k in ("verified", "declared", "inferred", "unknown", "total")},
    }


class NotFound(Exception):
    pass


def collection_detail(data_root: Path, dataset_id: str) -> dict[str, Any]:
    """Koleksiyon pasaportu: bilimsel özet, mekânsal/zamansal özellikler, bileşenler, kalite, erişim, teknik kayıtlar."""
    from .catalog_index import effective_record
    from .contract import READERS, release_copies, revisions_list, vertical_reference

    cat = build_catalog(data_root)
    c = next((x for x in cat["collections"] if x["id"] == dataset_id), None)
    if c is None:
        raise NotFound("collection_not_found")
    ver = c["version"]
    dv = _query(data_root, "SELECT * FROM dataset_versions WHERE dataset_id=? AND version=?", (dataset_id, ver))[0]
    folder = Path(dv["record_dir"]) if dv.get("record_dir") else None
    record = effective_record(data_root, folder, "version.json") if folder and (folder / "version.json").is_file() else {}
    quality = effective_record(data_root, folder, "quality.json") if folder and (folder / "quality.json").is_file() else {}
    sem_rows = _query(data_root, "SELECT layer_dataset_id, status, COUNT(*) AS n FROM semantic_fields WHERE dataset_id=? GROUP BY 1, 2", (dataset_id,))
    sem_by = defaultdict(Counter)
    for r in sem_rows:
        sem_by[r["layer_dataset_id"]][r["status"]] += r["n"]
    pres = _collection_presentation(presentation(data_root), c["family"], c["place"])
    components = []
    for comp in c["components"]:
        lrec = (record.get("layers") or {}).get(comp["name"]) or {}
        counts = sem_by.get(comp["id"], Counter())
        components.append({**comp, "fields": sum(counts.values()), "semantics": dict(counts),
                           "vertical_reference": vertical_reference(lrec.get("raster"), lrec),
                           "data_availability": lrec.get("data_availability"),
                           "reader": (READERS.get(comp["format"]) or {}).get("driver") or (READERS.get(comp["format"]) or {}).get("reader")})
    variables = []
    for r in _query(data_root, "SELECT band_code, stac_key, title, role, unit, MIN(res_x) AS res, COUNT(*) AS n FROM collection_assets "
                               "WHERE dataset_id=? AND version=? AND is_raster=1 GROUP BY band_code, stac_key, title, role, unit ORDER BY role, band_code",
                               (dataset_id, ver)):
        p = (pres.get("variables") or {}).get(r["band_code"]) or {}
        variables.append({"code": r["band_code"], "stac_key": r["stac_key"], "source_title": r["title"], "role": r["role"], "unit": r["unit"],
                          "occurrences": r["n"], "title": {"tr": p.get("tr"), "en": p.get("en"), "source": "presentation" if p else "source"}})
    # Ürün ızgarası (dağıtılan piksel aralığı) ile algılayıcının özgün yer örnekleme aralığı (GSD) ayrı kayıtlardır:
    # ızgara sahne özelliklerinden (grid_cell_size_*), GSD bant STAC kaydından (eo:bands.gsd). Bulunmayan değer verilmez.
    native_gsd: dict[str, float] = {}
    coll_doc = _read_json(folder / "collection.json") if folder else {}
    for item in (coll_doc.get("items") or [])[:1]:
        for asset in item.get("assets") or []:
            stac = asset.get("stac") or {}
            gsd = next((b.get("gsd") for b in stac.get("eo:bands") or [] if isinstance(b, dict) and b.get("gsd")), None)
            if stac.get("stac_key") and gsd:
                native_gsd[stac["stac_key"]] = gsd
    for v in variables:
        v["native_gsd_m"] = native_gsd.get(v["stac_key"] or "")
    product_grid = {}
    first = _query(data_root, "SELECT properties FROM collection_items WHERE dataset_id=? AND version=? LIMIT 1", (dataset_id, ver))
    if first and first[0]["properties"]:
        props = json.loads(first[0]["properties"])
        product_grid = {k[len("grid_cell_size_"):]: v for k, v in props.items() if k.startswith("grid_cell_size_") and v is not None}
    # Sıra: sunum dosyasındaki öncelik (ör. yüzey sıcaklığı, belirsizliği, kalite maskeleri), sonra rol ve kod.
    priority = {code: i for i, code in enumerate((pres.get("variables") or {}).keys())}
    role_rank = {"data": 0, "quality": 1, "auxiliary": 2}
    variables.sort(key=lambda v: (priority.get(v["code"], 10_000), role_rank.get(v["role"] or "", 9), v["code"]))
    items = _query(data_root, "SELECT platform, sensor, COUNT(*) AS n, MIN(acquisition_date) AS first, MAX(acquisition_date) AS last, "
                              "AVG(cloud_cover) AS cloud FROM collection_items WHERE dataset_id=? AND version=? GROUP BY platform, sensor ORDER BY platform",
                   (dataset_id, ver))
    domains = _query(data_root, "SELECT name, domain_kind, origin, semantic_status, unexpected_codes FROM domain_details WHERE dataset_id=? AND version=? "
                                "ORDER BY name", (dataset_id, ver))
    for d in domains:
        raw = d.pop("unexpected_codes") or ""
        parsed = json.loads(raw) if raw.startswith("{") else None
        d["assessment"] = parsed["status"] if parsed else raw or None
        d["undefined_codes"] = parsed.get("unexpected") if parsed else None
    gates = _query(data_root, "SELECT gate_id, status, detail FROM quality_gates WHERE dataset_id=? AND version=?", (dataset_id, ver))
    findings = _query(data_root, "SELECT category, COUNT(*) AS n FROM quality_findings WHERE dataset_id=? AND version=? GROUP BY category ORDER BY n DESC",
                      (dataset_id, ver))
    loc = _query(data_root, "SELECT backend, provider, bucket, committed_at, commit_operation, object_count, total_bytes, synced_at "
                            "FROM storage_locations WHERE dataset_id=? AND version=?", (dataset_id, ver))
    auth_conditions = []
    if folder is not None:
        auth = _read_json(folder / "THERMALIS_AUTHORIZATION.json")
        auth_conditions = [str(x) for x in auth.get("conditions") or []]
    access_class = c["status"]["access"]["classification"]
    kinds = set(c["data_types"])
    mechanisms = ["catalog_metadata"]
    if c["status"]["publication"]["backend"] == "r2":
        mechanisms.append("verified_materialization")
        if kinds & {"raster", "vector", "table", "time_series"}:
            mechanisms.append("remote_read")
        if "raster_collection" in kinds:
            mechanisms.append("scene_item_access")
    elif c["status"]["publication"]["backend"] == "local":
        mechanisms.append("local_read")
    if "file_collection" in kinds:
        mechanisms.append("raw_file_preservation")
    return {
        **c, "components": components, "variables": variables, "scene_groups": items, "domains": domains,
        "resolution_detail": {"product_grid_m": product_grid,
                              "native_gsd_m": sorted({(v["code"], v["native_gsd_m"]) for v in variables if v["native_gsd_m"]})},
        "quality_detail": {"status": quality.get("status") or dv.get("quality_status"), "fitness_for_use": quality.get("fitness_for_use"),
                           "steward_disposition": quality.get("steward_disposition"), "gates": gates, "findings_by_category": findings},
        "access_detail": {"classification": access_class, "physical_access": c["status"]["access"]["physical_access"],
                          "redistribution": "not_permitted" if access_class == "RESTRICTED" else ("per_source_license" if access_class == "PUBLIC" else "unknown"),
                          "policy": (record.get("access") or {}).get("policy"), "conditions": auth_conditions, "mechanisms": mechanisms},
        "technical": {"dataset_id": dataset_id, "package_id": dv.get("package_id"), "package_fingerprint": dv.get("package_fingerprint"),
                      "fingerprint_source": dv.get("fingerprint_source"), "ingest_id": dv.get("ingest_id"), "registered_at": dv.get("registered_at"),
                      "tool": dv.get("tool"), "gdal": dv.get("gdal"), "storage": loc[0] if loc else None,
                      "revisions": revisions_list(data_root, dataset_id, ver), "copies": release_copies(data_root, dataset_id, ver)},
    }


def with_analyses(data_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Katalog yanıtına analiz etiketlerini ekler (istek anında; önbelleklenmiş kataloğu değiştirmez)."""
    from . import analysis_tags

    tags = analysis_tags.collections_by_analysis(data_root)
    if "collections" in payload:
        payload = {**payload, "collections": [{**c, "analyses": tags.get(c["id"], [])} for c in payload["collections"]]}
    elif "id" in payload:
        payload = {**payload, "analyses": tags.get(payload["id"], [])}
    return payload


def analyses(data_root: Path) -> dict[str, Any]:
    """Kayıtlı analiz tanımları + ilişkili koleksiyon sayıları + etiketsiz koleksiyonlar."""
    from . import analysis_tags

    st = analysis_tags.state(data_root)
    ids = [c["id"] for c in build_catalog(data_root)["collections"]]
    tagged = {cid for members in st["associations"].values() for cid in members}
    defs = []
    for aid, d in st["definitions"].items():
        members = sorted(c for c in st["associations"].get(aid, {}) if c in ids)
        defs.append({**{k: v for k, v in d.items() if k != "event"}, "collections": members, "collection_count": len(members)})
    return {"schema": "thermalis.data.analyses/1", "definitions": defs, "collection_count": len(ids),
            "tagged_count": len([c for c in ids if c in tagged]), "untagged": sorted(c for c in ids if c not in tagged)}


def for_analysis(data_root: Path, analysis_id: str) -> dict[str, Any]:
    """ANALYSIS LAB keşif sözleşmesi: bir analizle ilişkili koleksiyonlar ve güncel sürüm metadata'sı.

    İlişki bir girdi ENVANTERİDİR: erişim izni, analiz hazırlığı veya aşamaya özgü gereklilik anlamına gelmez. Fiziksel erişim
    her zaman mevcut erişim sözleşmesinden (``/api/data/v1/access``, ``/materialize``) ve yetki kurallarından geçer. Bir analiz
    çalıştırmasının kullandığı kesin sürümler ayrı yürütme sözleşmesinde sabitlenir.
    """
    from . import analysis_tags

    st = analysis_tags.state(data_root)
    if analysis_id not in st["definitions"]:
        raise NotFound("analysis_not_found")
    members = st["associations"].get(analysis_id, {})
    cols = {c["id"]: c for c in build_catalog(data_root)["collections"]}
    out = []
    for cid in sorted(members):
        c = cols.get(cid)
        if c is None:
            out.append({"collection_id": cid, "status": "not_in_catalog"})  # kimlik korunur; sessizce düşürülmez
            continue
        out.append({
            "collection_id": cid, "title": c["title"], "theme": c["theme"], "data_types": c["data_types"], "formats": c["formats"],
            "current_version": c["version"], "versions": c["versions"], "package_id": c["package_id"],
            "association": members[cid],
            "status": {k: c["status"][k] for k in ("publication", "integrity", "quality", "access", "readiness", "accessibility", "format_support")},
            "temporal": {k: c["temporal"][k] for k in ("start", "end", "continuity", "acquisition_months")},
            "components": [{"dataset_id": x["id"], "name": x["name"], "kind": x["kind"], "published": x["published"],
                            "dataset_version": x["dataset_version"], "content_id": x["content_id"],
                            "links": {"descriptor": f"/api/data/v1/descriptor?id={x['id']}", "access": f"/api/data/v1/access?id={x['id']}"}}
                           for x in c["components"]],
            "links": {"collection": f"/api/data/v1/catalog/collection?id={cid}"},
        })
    return {"schema": "thermalis.data.analysis-inventory/1", "analysis": {k: v for k, v in st["definitions"][analysis_id].items() if k != "event"},
            "collections": out, "note": "Association = input inventory only. It grants no data access, does not imply analysis readiness, "
                                        "and does not define stage-specific required inputs; exact versions are pinned by the run contract."}


TECHNICAL_ROLES = ("structural", "geometry_measure")


def field_category(row: dict[str, Any]) -> str:
    """``technical``: veritabanı/yazılımın ürettiği yapısal alanlar (nesne kimliği, geometri, geometri ölçüleri, düzenleyici
    izleme). Bunlar bilimsel anlam doğrulaması gerektiren değişkenler değildir. Diğerleri ``attribute``."""
    if row.get("field_role") in TECHNICAL_ROLES or str(row.get("origin") or "").startswith("name_convention:"):
        return "technical"
    return "attribute"


def variables(data_root: Path, query: str = "", dataset_id: str | None = None, limit: int = 200, offset: int = 0,
              status: str | None = None, category: str | None = None) -> dict[str, Any]:
    """Bilimsel değişken/alan sözlüğü (yalnız metadata: ad, anlam, birim, durum; kayıt değerleri yok). Sayfalı."""
    from ..text import match_key

    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    sql = ("SELECT dataset_id, layer_dataset_id, layer_name, field, alias, meaning, unit, status, domain_name, null_meaning, "
           "field_role, origin FROM semantic_fields")
    params: tuple = ()
    if dataset_id:
        sql += " WHERE dataset_id=?"
        params = (dataset_id,)
    rows = _query(data_root, sql + " ORDER BY dataset_id, layer_name, rowid", params)
    terms = [t for t in match_key(query).split(" ") if t] if query else []
    matched = []
    for r in rows:
        if terms:
            hay = match_key(" ".join(str(r[k] or "") for k in ("field", "alias", "meaning", "layer_name", "dataset_id", "unit")))
            if not all(t in hay for t in terms):
                continue
        r["category"] = field_category(r)
        matched.append(r)
    # Yüzeyler (filtrelerden önce): durum ve kategori dağılımı — kullanıcı neyin daraltıldığını görür.
    facets = {"status": dict(Counter(r["status"] for r in matched)), "category": dict(Counter(r["category"] for r in matched))}
    out = [r for r in matched if (not status or r["status"] == status) and (not category or r["category"] == category)]
    for r in out:
        r.pop("origin", None)
    return {"schema": SCHEMA, "total": len(out), "offset": offset, "limit": limit, "fields": out[offset:offset + limit],
            "truncated": offset + limit < len(out), "facets": facets}
