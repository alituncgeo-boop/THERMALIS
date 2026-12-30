"""Koleksiyon öncelikli bilimsel katalog: gruplama, sunum metadata'sı, hazırlık dürüstlüğü, arama ve güvenlik sınırları."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from s3fake import make_s3_backend
from thermalis.cloud.catalog_sync import sync_catalog
from thermalis.cloud.e2e import prepare_legacy_release
from thermalis.data import collections as C
from thermalis.data import catalog
from thermalis.data.catalog_index import _query

BUCKET = "thermalis-test-bucket"
LEGACY = "THERMALIS_DATA/SYN93_CATALOG/TESTKENT"


@pytest.fixture()
def populated(tmp_path: Path, data_root: Path):
    """Yerel eski biçimli bir sürüm + sahte R2'ye doğrudan yayımlanmış bir kaynak paketi (vektör + raster + tablo)."""
    from bundlefake import build_bundle, bundle_declaration
    from thermalis.cloud.direct import plan_collection, publish_collection

    prepare_legacy_release(tmp_path / "legacy", data_root, dataset_id=LEGACY, package_id="SYN93_CATALOG_v1.0.0", restricted=True)
    bundle = build_bundle(tmp_path / "in")
    store, _ = make_s3_backend(tmp_path)
    plan = plan_collection(bundle, bundle_declaration(bundle), data_root=data_root, work_root=tmp_path / "work", provider="r2", bucket=BUCKET)
    assert publish_collection(store, plan, machine="m1")["status"] == "PUBLISHED"
    assert sync_catalog(store, data_root, provider="r2", bucket=BUCKET).status == "ok"
    return data_root, plan.dataset_id


def _client(tmp_path: Path, monkeypatch, data_root: Path):
    from fastapi.testclient import TestClient

    from thermalis.app import create_app
    from thermalis.settings import CacheSettings, Settings, save_settings

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "config"))
    save_settings(Settings(data_root=str(data_root), cache=CacheSettings(cache_dir=str(tmp_path / "cache"))))
    return TestClient(create_app(watch=False))


def test_every_cataloged_layer_is_a_component_of_exactly_one_collection(populated) -> None:
    root, bundle_ds = populated
    cat = C.build_catalog(root)
    ids = [c["id"] for c in cat["collections"]]
    assert sorted(ids) == sorted({LEGACY, bundle_ds}) and len(ids) == len(set(ids))
    components = [x for c in cat["collections"] for x in c["components"]]
    layers = _query(root, "SELECT layer_dataset_id, published FROM layers")
    assert sorted(x["id"] for x in components) == sorted(r["layer_dataset_id"] for r in layers)  # hiçbiri gizlenmez
    assert sum(x["published"] for x in components) == sum(r["published"] for r in layers)
    ov = C.overview(root)
    assert ov["counts"]["collections"] == 2 and ov["counts"]["published_components"] == sum(r["published"] for r in layers)
    assert ov["counts"]["components"] == len(layers)
    bundle = next(c for c in cat["collections"] if c["id"] == bundle_ds)
    assert {"vector", "raster", "table"} <= set(bundle["data_types"])  # karma koleksiyon: tür bileşenden çıkar
    raster = next(x for x in bundle["components"] if x["kind"] == "raster")
    assert raster["resolution"] and raster["feature_count"] is None  # rastere nesne sayısı uydurulmaz
    vector = next(x for x in bundle["components"] if x["kind"] == "vector")
    assert vector["resolution"] is None and vector["feature_count"] is not None


def test_status_dimensions_are_independent_and_readiness_is_never_invented(populated) -> None:
    root, bundle_ds = populated
    cat = C.build_catalog(root)
    for c in cat["collections"]:
        s = c["status"]
        assert set(s) == {"publication", "integrity", "quality", "semantics", "access", "readiness", "accessibility", "format_support"}
        # Erişilebilirlik ve biçim desteği hazırlık beyanını DEĞİŞTİRMEZ; ayrı kavramlardır.
        if s["publication"]["state"] == "COMMITTED" and s["integrity"]["status"] == "PASS":
            assert s["accessibility"]["state"] == "VERIFIED_RETRIEVABLE"
        assert s["format_support"]["readable"] <= s["format_support"]["published"]
        assert s["readiness"]["state"] in ("NOT_DECLARED", "NOT_READY") or s["readiness"]["source"]  # yalnız paket beyanı
    bundle = next(c for c in cat["collections"] if c["id"] == bundle_ds)
    assert bundle["status"]["publication"]["state"] == "COMMITTED"
    assert bundle["status"]["integrity"] == {"status": "PASS", "last_successful_at": bundle["status"]["publication"]["committed_at"],
                                            "checks": 1, "method": "commit_full_sha256_read_back"}
    legacy = next(c for c in cat["collections"] if c["id"] == LEGACY)
    assert legacy["status"]["access"] == {"classification": "RESTRICTED", "physical_access": "token_required"}
    assert legacy["status"]["publication"]["state"] == "REGISTERED_LOCAL"
    assert any(l["code"] == "READINESS_NOT_DECLARED" for l in legacy["limitations"])
    # Paket analiz hazırlığını beyan ederse aynen alınır (yükseltilmez).
    folder = catalog.version_dir(root, LEGACY, "1.0.0")
    doc = folder / "payload" / "PACKAGE" / "RELEASE_STATUS.json"
    import os, stat

    os.chmod(doc, stat.S_IREAD | stat.S_IWRITE)
    data = json.loads(doc.read_text(encoding="utf-8"))
    doc.write_text(json.dumps({**data, "analysis_readiness": "NOT_READY"}), encoding="utf-8")
    from thermalis.data.catalog_index import rebuild_index

    rebuild_index(root)
    legacy = next(c for c in C.build_catalog(root)["collections"] if c["id"] == LEGACY)
    assert legacy["status"]["readiness"] == {"state": "NOT_READY", "source": "payload/PACKAGE/RELEASE_STATUS.json",
                                             "release_readiness": data.get("release_readiness") or data.get("status")}


def test_presentation_metadata_is_generic_and_overridable_without_code(populated) -> None:
    root, bundle_ds = populated
    family = bundle_ds.split("/")[1]
    base = next(c for c in C.build_catalog(root)["collections"] if c["id"] == bundle_ds)
    assert base["theme"] == "unclassified" and base["title"]["source"] in ("record", "identifier")  # bilinmeyen aile: kayıttan
    override = {"themes": [{"id": "synthetic", "order": 1, "title": {"tr": "Sentetik", "en": "Synthetic"}}],
                "collections": {family: {"theme": "synthetic", "title": {"tr": "Sentetik paket", "en": "Synthetic bundle"},
                                         "summary": {"tr": "Özet", "en": "Summary"}, "summary_source": "test",
                                         "components": {"NEIGHBORHOODS": {"tr": "Mahalleler", "en": "Neighbourhoods"}},
                                         "component_patterns": [{"pattern": "^(SURFACE)_(\\d+)M$", "title": {"tr": "Yüzey {2} m", "en": "Surface {2} m"}}]}}}
    (catalog.data_dir(root) / C.OVERRIDE_NAME).write_text(json.dumps(override, ensure_ascii=False), encoding="utf-8")
    cat = C.build_catalog(root)
    c = next(x for x in cat["collections"] if x["id"] == bundle_ds)
    assert c["theme"] == "synthetic" and c["title"] == {"tr": "Sentetik paket", "en": "Synthetic bundle", "source": "presentation"}
    assert c["theme_title"] == {"tr": "Sentetik", "en": "Synthetic"}
    names = {x["name"]: x["title"] for x in c["components"]}
    assert names["NEIGHBORHOODS"]["en"] == "Neighbourhoods"
    assert names["SURFACE_30M"] == {"tr": "Yüzey 30 m", "en": "Surface 30 m", "source": "presentation_pattern"}
    assert c["id"] == bundle_ds and all(x["id"].startswith(bundle_ds + "/") for x in c["components"])  # kimlikler değişmez
    assert cat["themes"][0]["id"] == "synthetic"


def test_collections_of_one_family_can_carry_their_own_sensor_text() -> None:
    pres = json.loads(C.DEFAULT_PRESENTATION.read_text(encoding="utf-8"))
    oli, etm = (C._collection_presentation(pres, "HD02_LANDSAT_LST", p) for p in ("ISTANBUL_180031", "ISTANBUL_ETM_PLUS_DISTRICT_FILL"))
    assert oli["title"]["en"] == "Landsat Surface Temperature" and "Blue (B2)" in oli["variables"]["SR_B2"]["en"]
    assert "Landsat 7" in etm["title"]["en"] and "ETM+" in etm["summary"]["tr"]
    assert "Blue (B1)" in etm["variables"]["SR_B1"]["en"] and "Near Infrared (B4)" in etm["variables"]["SR_B4"]["en"]
    assert etm["theme"] == "climate" and etm["variables"]["QA_PIXEL"] == oli["variables"]["QA_PIXEL"]  # kalan metin aileden
    assert C._collection_presentation(pres, "UNKNOWN", "X") == {}


def test_api_exposes_metadata_only_and_respects_access_boundaries(populated, tmp_path: Path, monkeypatch) -> None:
    root, bundle_ds = populated
    client = _client(tmp_path, monkeypatch, root)
    responses = [client.get("/api/data/v1/catalog/overview"), client.get("/api/data/v1/catalog/collections"),
                 client.get("/api/data/v1/catalog/collection", params={"id": LEGACY}),
                 client.get("/api/data/v1/catalog/collection", params={"id": bundle_ds}),
                 client.get("/api/data/v1/catalog/variables", params={"q": "yaka"})]
    assert [r.status_code for r in responses] == [200] * 5
    blob = json.dumps([r.json() for r in responses], ensure_ascii=False)
    for forbidden in ("/vsis3/", "/vsizip/", "object_key", "gdal_path", "release_prefix", "origin_path", "ingested_from",
                      str(root), str(root).replace("\\", "/"), "releases/"):
        assert forbidden not in blob, forbidden  # yol, nesne anahtarı veya önek sızmaz (yetkisiz istek)
    detail = responses[2].json()
    assert detail["access_detail"]["physical_access"] == "token_required"
    assert detail["access_detail"]["redistribution"] == "not_permitted"
    hits = responses[4].json()
    assert hits["total"] >= 1 and all(set(h) == {"dataset_id", "layer_dataset_id", "layer_name", "field", "alias", "meaning", "unit", "status",
                                                 "domain_name", "null_meaning", "field_role", "category"} for h in hits["fields"])  # kayıt değeri yok
    assert client.get("/api/data/v1/catalog/collection", params={"id": "THERMALIS_DATA/NOPE/X"}).status_code == 404
    # Mevcut erişim sözleşmesi değişmedi: kısıtlı veri için jetonsuz fiziksel yol verilmez.
    layer = next(x["id"] for x in responses[2].json()["components"] if x["published"])
    access = client.get("/api/data/v1/access", params={"id": layer}).json()
    assert access["absolute_path"] is None
    # Katman metadata görünümü de aynı kuralı izler: yerel köken/aktarım yolu yalnız yetkili yerel kanala.
    from thermalis.settings import component_token

    hidden = client.get("/api/data/dataset", params={"id": layer}).json()["source"]
    assert hidden["origin_path"] is None and hidden["ingested_from"] is None and hidden["paths_hidden"] is True
    shown = client.get("/api/data/dataset", params={"id": layer}, headers={"X-Thermalis-Component-Token": component_token()}).json()["source"]
    assert shown.get("paths_hidden") is None and shown["ingested_from"]


def test_variable_dictionary_paginates_completely_and_separates_technical_fields(populated) -> None:
    root, _ = populated
    all_fields = C.variables(root, "", limit=1000)
    total = all_fields["total"]
    assert total >= 2 and len(all_fields["fields"]) == total
    # Sayfalar örtüşmeden ve eksiksiz tüm alanları kapsar (500 sonuçta kesilme yok).
    seen = []
    for offset in range(0, total, 3):
        page = C.variables(root, "", limit=3, offset=offset)
        assert page["total"] == total and page["offset"] == offset
        seen += [(f["layer_dataset_id"], f["field"]) for f in page["fields"]]
    assert seen == [(f["layer_dataset_id"], f["field"]) for f in all_fields["fields"]]
    assert C.variables(root, "", limit=3, offset=total - 1)["truncated"] is False
    assert C.variables(root, "YAKA")["total"] == C.variables(root, "yaka")["total"] >= 1
    # Teknik alanlar (nesne kimliği, geometri, düzenleyici izleme) ayrı kategoridir; bilimsel değişken sayılmaz.
    tech = C.variables(root, "", category="technical", limit=1000)["fields"]
    assert tech and all(f["field_role"] in C.TECHNICAL_ROLES or f["field"] in ("CREATED_USER", "CREATED_DATE", "LAST_EDITED_USER",
                                                                                "LAST_EDITED_DATE") for f in tech)
    assert {"OBJECTID", "Shape"} & {f["field"] for f in tech}
    facets = all_fields["facets"]
    assert sum(facets["category"].values()) == total and sum(facets["status"].values()) == total
    only_unknown = C.variables(root, "", status="UNKNOWN", limit=1000)
    assert only_unknown["total"] == facets["status"].get("UNKNOWN", 0)
