"""Coğrafi bağlam kaynak kaydı (Geographic Context Registry): sürümü sabitlenmiş, çevrimdışı çalışan kartografik bağlam.

Bağlam kaynakları (ör. Natural Earth) yalnız **kartografik bağlamdır**: konum haritası, komşu ülke, okyanus/göl dolgusu,
deniz adlarının dil karşılıkları. Bilimsel kara/su maskesi, idari sınır veya analiz girdisi DEĞİLDİR; çözümleme
(``resolve``) bu kaynakları tematik katman, maske veya çalışma alanı olarak kabul etmez.

Hazırlık (ağ erişimi YALNIZ burada, açık komutla): ``thermalis analysis carto context prepare``. Her arşiv kayıtlı
URL'den TLS doğrulamalı indirilir, SHA-256'sı kayıttaki sabitle karşılaştırılır, gereken katman dosyaları
``<veri kökü>/analysis_lab/cartography/context/<kaynak>/<sürüm>/`` altına açılır ve dosya özetleri bir makbuza yazılır.
Pafta üretimi yalnız bu yerel kopyaları okur; makbuz/özet uyuşmazlığı veya eksik kaynak açık hatadır (canlı indirme yok).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.request
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from osgeo import ogr, osr

from .errors import CartographyError

ogr.UseExceptions(); osr.UseExceptions()

REGISTRY_FILE = Path(__file__).resolve().parent / "resources" / "context_registry.json"
RECEIPT = "receipt.json"
SAFE_MEMBER = re.compile(r"^[A-Za-z0-9_.\-]+$")


@lru_cache(maxsize=1)
def registry() -> dict[str, Any]:
    return json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))


def resource(rid: str) -> dict[str, Any]:
    r = registry()["resources"].get(rid)
    if r is None:
        raise CartographyError("unknown_context_resource", rid)
    return r


def resource_dir(root: Path, rid: str) -> Path:
    r = resource(rid)
    return Path(root) / rid / r["version"]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write_atomic(p: Path, data: bytes) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)


def prepare(root: Path, ids: list[str] | None = None, *, fetch: Any = None) -> list[dict[str, Any]]:
    """Kayıtlı arşivleri indirir (veya ``fetch(url) -> bytes`` ile alır), SHA-256 sabitini doğrular, gereken üyeleri
    açar. Zaten hazır ve makbuzu tutarlı kaynak yeniden indirilmez. Döner: kaynak başına makbuz."""
    out = []
    for rid in ids or sorted(registry()["resources"]):
        r = resource(rid)
        d = resource_dir(root, rid)
        try:
            out.append(verify(root, rid)); continue
        except CartographyError:
            pass
        data = (fetch or _download)(r["url"])
        got = _sha(data)
        if got != r["archive_sha256"]:
            raise CartographyError("context_archive_hash_mismatch", {"resource": rid, "expected": r["archive_sha256"],
                                                                     "actual": got})
        d.mkdir(parents=True, exist_ok=True)
        files = {}
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = {Path(n).name: n for n in z.namelist() if not n.endswith("/")}
            version_txt = next((names[n] for n in names if n.endswith(".VERSION.txt")), None)
            actual_version = z.read(version_txt).decode("utf-8", "replace").strip() if version_txt else None
            if actual_version is not None and actual_version != r["version"]:
                raise CartographyError("context_version_mismatch", {"resource": rid, "registry": r["version"],
                                                                    "archive": actual_version})
            for m in r["members"]:
                if not SAFE_MEMBER.match(m) or m not in names:
                    raise CartographyError("context_member_missing", {"resource": rid, "member": m})
                b = z.read(names[m])
                _write_atomic(d / m, b)
                files[m] = _sha(b)
        rec = {"resource": rid, "version": r["version"], "archive_version_file": actual_version,
               "source_url": r["url"], "archive_sha256": got, "files": files}
        _write_atomic(d / RECEIPT, (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode("utf-8"))
        out.append(rec)
    return out


def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise CartographyError("context_url_not_https", url)
    req = urllib.request.Request(url, headers={"User-Agent": "thermalis-cartography-context/1"})
    with urllib.request.urlopen(req, timeout=120) as resp:  # varsayılan bağlam: TLS sertifika doğrulaması açık
        return resp.read()


def verify(root: Path, rid: str) -> dict[str, Any]:
    """Yerel kopyanın makbuzunu ve dosya özetlerini doğrular (çevrimdışı)."""
    r = resource(rid)
    d = resource_dir(root, rid)
    rp = d / RECEIPT
    if not rp.is_file():
        raise CartographyError("context_resource_not_prepared",
                               {"resource": rid, "hint": "run: thermalis analysis carto context prepare"})
    rec = json.loads(rp.read_text(encoding="utf-8"))
    if rec.get("archive_sha256") != r["archive_sha256"] or rec.get("version") != r["version"]:
        raise CartographyError("context_receipt_mismatch", rid)
    for m in r["members"]:
        p = d / m
        if not p.is_file() or _sha(p.read_bytes()) != rec["files"].get(m):
            raise CartographyError("context_file_integrity_failure", {"resource": rid, "member": m})
    return rec


@dataclass
class ContextLayer:
    resource_id: str
    record: dict[str, Any]
    features: list[tuple[ogr.Geometry, dict[str, Any]]]
    crs: osr.SpatialReference

    def ref(self) -> dict[str, Any]:
        return resource_ref(self.resource_id)


def load(root: Path | None, rid: str, *, where: dict[str, Any] | None = None,
         bbox: tuple[float, float, float, float] | None = None, fields: list[str] | None = None) -> ContextLayer:
    """Doğrulanmış yerel bağlam katmanı. ``where``: alan eşitlikleri; ``bbox``: kaynak CRS'te ön süzgeç."""
    if root is None:
        raise CartographyError("context_root_not_configured", rid)
    verify(root, rid)
    r = resource(rid)
    ds = ogr.Open(str(resource_dir(root, rid) / r["layer_file"]), 0)
    lyr = ds.GetLayer(0)
    if bbox is not None:
        lyr.SetSpatialFilterRect(*bbox)
    s = lyr.GetSpatialRef().Clone()
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    keep = fields or r.get("fields") or []
    feats = []
    for f in lyr:
        a = {k: f.GetField(k) for k in keep if f.GetFieldIndex(k) >= 0}
        if where and any(f.GetField(k) != v for k, v in where.items()):
            continue
        g = f.GetGeometryRef()
        feats.append((g.Clone() if g is not None else None, a))
    lyr.SetSpatialFilter(None)
    return ContextLayer(rid, r, feats, s)


LOCATOR_RESOURCES = {"country": "natural_earth.admin0_countries_50m", "ocean": "natural_earth.ocean_50m",
                     "lakes": "natural_earth.lakes_50m", "place": "natural_earth.populated_places_50m"}
CODE = re.compile(r"^[A-Z]{3}$")


def _rect(b: tuple[float, float, float, float]) -> ogr.Geometry:
    r = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3]), (b[0], b[1])):
        r.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon); p.AddGeometry(r)
    return p


def _clip(lay: ContextLayer, window: ogr.Geometry) -> list[ogr.Geometry]:
    out = []
    for g, _ in lay.features:
        if g is None or g.IsEmpty():
            continue
        if not g.IsValid():
            g = g.MakeValid()
        c = g.Intersection(window)
        if c is not None and not c.IsEmpty():
            out.append(c)
    return out


def locator_context(root: Path | None, spec: dict[str, Any]) -> dict[str, Any]:
    """Ülke konum haritası bağlamı (genel; şehir/ülke sabit kodlanmaz). ``spec``:
    ``{"country_code": ISO3 (Natural Earth ADM0_A3), "place": Natural Earth nameascii}``.
    Her şey WGS 84 (EPSG:4326) coğrafi koordinattadır; kısıtlı girdiler bu fonksiyona hiç girmez.
    Döner: odak ülke, pencereye kırpılmış çevre kara/okyanus/göl geometrileri, yer noktası ve kaynak kayıtları."""
    code, place = spec.get("country_code"), spec.get("place")
    if not (isinstance(code, str) and CODE.match(code)):
        raise CartographyError("invalid_locator_country_code", code)
    if not (isinstance(place, str) and 0 < len(place) <= 80):
        raise CartographyError("invalid_locator_place", place)
    country = load(root, LOCATOR_RESOURCES["country"], where={"ADM0_A3": code})
    if len(country.features) != 1:
        raise CartographyError("locator_country_not_found", {"country_code": code, "matches": len(country.features)})
    cg = country.features[0][0]
    x0, x1, y0, y1 = cg.GetEnvelope()
    mx, my = (x1 - x0) * 0.35 + 1.0, (y1 - y0) * 0.35 + 1.0
    win = (max(-180.0, x0 - mx), max(-89.0, y0 - my), min(180.0, x1 + mx), min(89.0, y1 + my))
    wg = _rect(win)
    land = load(root, LOCATOR_RESOURCES["country"], bbox=win)
    others = [(g, a) for g, a in land.features if a.get("ADM0_A3") != code]
    land_others = _clip(ContextLayer(land.resource_id, land.record, others, land.crs), wg)
    ocean = _clip(load(root, LOCATOR_RESOURCES["ocean"], bbox=win), wg)
    lakes = _clip(load(root, LOCATOR_RESOURCES["lakes"], bbox=win), wg)
    from ...text import match_key

    pl = load(root, LOCATOR_RESOURCES["place"], where={"adm0_a3": code})
    hits = [(g, a) for g, a in pl.features if match_key(a.get("nameascii") or "") == match_key(place)]
    if len(hits) != 1:
        raise CartographyError("locator_place_not_found", {"place": place, "country_code": code, "matches": len(hits)})
    pg, pa = hits[0]
    refs = [country.ref(), resource_ref(LOCATOR_RESOURCES["ocean"]), resource_ref(LOCATOR_RESOURCES["lakes"]),
            pl.ref()]
    a0 = country.features[0][1]
    ov = (country.record.get("name_overrides") or {}).get(code)
    if ov:
        names = {"tr": ov["tr-TR"], "en": ov["en-US"], "case_locale": ov.get("case_locale"),
                 "source": "context registry name_overrides (owner decision)", "basis": ov.get("basis"),
                 "natural_earth": {"tr": a0.get("NAME_TR"), "en": a0.get("NAME_EN")}}
    else:
        names = {"tr": a0.get("NAME_TR"), "en": a0.get("NAME_EN"), "case_locale": None,
                 "source": "Natural Earth NAME_TR / NAME_EN"}
    return {"country_code": code, "country": cg, "country_names": names,
            "window_lonlat": list(win), "land_others": land_others, "ocean": ocean, "lakes": lakes,
            "place": {"name": pa.get("name"), "lon": pg.GetX(), "lat": pg.GetY(),
                      "semantics": pl.record.get("positional_semantics"), "featurecla": pa.get("featurecla")},
            "crs": country.crs, "resources": refs,
            "boundary_representation": country.record.get("boundary_representation")}


def resource_ref(rid: str) -> dict[str, Any]:
    r = resource(rid)
    return {"resource": rid, "provider": r["provider"], "dataset": r["dataset"], "version": r["version"],
            "archive_sha256": r["archive_sha256"], "nominal_scale": r["nominal_scale"], "license": r["license"],
            "use": "cartographic context only (not a scientific mask or boundary)"}


def exonym(root: Path | None, name: str, locale: str, rid: str = "natural_earth.marine_polys_10m") -> str | None:
    """Coğrafi adın dil karşılığı (yalnız ad sözlüğü; geometri kullanılmaz). Eşleşme Türkçe-farkında büyük/küçük harf
    duyarsız tam ad eşitliğiyle; eşleşme yoksa None (çağıran özgün adı kullanır, ad çevrilmez)."""
    if root is None:
        return None
    from ...text import match_key  # Türkçe karakter güvenli eşleştirme

    r = resource(rid)
    src_f, tgt_f = r["name_fields"]["tr-TR"], r["name_fields"].get(locale)
    if not tgt_f:
        return None
    lay = load(root, rid, fields=[src_f, tgt_f])
    key = match_key(name)
    hits = sorted({a.get(tgt_f) for _, a in lay.features
                   if a.get(src_f) and match_key(a[src_f]) == key and a.get(tgt_f)})
    return hits[0] if len(hits) == 1 else None
