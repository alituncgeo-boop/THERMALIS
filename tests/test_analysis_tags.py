"""Analiz etiketleri: çoktan çoğa ilişki, eşgüçlülük, denetim, yetki, erişim sınırları ve buluttan yeniden kurulum."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from s3fake import make_s3_backend
from thermalis.cloud import ledger
from thermalis.cloud.catalog_sync import sync_catalog
from thermalis.cloud.e2e import prepare_legacy_release
from thermalis.cloud.migrate import migrate_release, plan_migration
from thermalis.data import analysis_tags as A
from thermalis.data import collections as C

BUCKET = "thermalis-test-bucket"
D1 = "THERMALIS_DATA/SYN91_TAGS/TESTKENT"
D2 = "THERMALIS_DATA/SYN92_TAGS/TESTKENT"


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    data_root = tmp_path / "THERMALIS_DATA"
    data_root.mkdir()
    prepare_legacy_release(tmp_path / "a", data_root, dataset_id=D1, package_id="SYN91_TAGS_v1.0.0", restricted=False)
    prepare_legacy_release(tmp_path / "b", data_root, dataset_id=D2, package_id="SYN92_TAGS_v1.0.0", restricted=True)
    return data_root


def _define(root: Path, aid: str = "HEAT") -> dict:
    return A.define(root, aid, title={"tr": "Kentsel Isı Analizi", "en": "Urban Heat Analysis"}, by="tester")


def test_definitions_associations_are_many_to_many_idempotent_and_audited(root: Path) -> None:
    assert _define(root)["changed"] is True
    assert _define(root)["changed"] is False  # aynı içerik: yeni olay yok
    A.define(root, "FLOOD_SYN", title={"tr": "Sel", "en": "Flood"}, by="tester")
    first = A.change(root, "HEAT", assign=[D1, D2], by="tester")
    assert sorted(first["assigned"]) == sorted([D1, D2])
    again = A.change(root, "HEAT", assign=[D1, D2, D1], by="tester")
    assert again["assigned"] == [] and sorted(again["unchanged"]) == sorted([D1, D2])  # kopya ilişki yok
    A.change(root, "FLOOD_SYN", assign=[D1], by="tester")
    by_col = A.collections_by_analysis(root)
    assert by_col[D1] == ["FLOOD_SYN", "HEAT"] and by_col[D2] == ["HEAT"]  # bir koleksiyon birden çok analizde
    A.change(root, "FLOOD_SYN", remove=[D1], by="tester")
    assert A.collections_by_analysis(root)[D1] == ["HEAT"]
    inv = C.analyses(root)
    heat = next(d for d in inv["definitions"] if d["id"] == "HEAT")
    assert heat["collection_count"] == 2 and heat["title"] == {"tr": "Kentsel Isı Analizi", "en": "Urban Heat Analysis"}
    flood = next(d for d in inv["definitions"] if d["id"] == "FLOOD_SYN")
    assert flood["collection_count"] == 0 and inv["untagged"] == []
    A.change(root, "HEAT", remove=[D2], by="tester")
    assert C.analyses(root)["untagged"] == [D2]  # etiketsiz koleksiyon katalogda kalır
    assert D2 in {c["id"] for c in C.build_catalog(root)["collections"]}
    ops = [(e["op"], e.get("collection_id")) for e in A.history(root, "HEAT")]
    assert ops == [("define", None), ("assign", D1), ("assign", D2), ("remove", D2)] or sorted(ops) == sorted(
        [("define", None), ("assign", D1), ("assign", D2), ("remove", D2)])
    # Tanım güncellemesi kimliği korur, denetim izine eklenir.
    A.define(root, "HEAT", title={"tr": "Kentsel Isı Analizi", "en": "Urban Heat Analysis"}, description={"en": "desc"}, by="editor")
    d = A.state(root)["definitions"]["HEAT"]
    assert d["description"] == {"en": "desc"} and d["created_by"] == "tester" and d["updated_by"] == "editor"


def test_validation_and_same_second_ordering(root: Path, monkeypatch) -> None:
    with pytest.raises(A.TagError):
        A.define(root, "heat", title={"tr": "x", "en": "y"}, by="t")  # kimlik biçimi
    with pytest.raises(A.TagError):
        A.define(root, "HEAT", title={"en": "only"}, by="t")  # iki dil zorunlu
    _define(root)
    with pytest.raises(A.TagError):
        A.change(root, "HEAT", assign=["THERMALIS_DATA/NOPE/X"], by="t")  # var olmayan koleksiyon
    with pytest.raises(A.TagError):
        A.change(root, "NOPE", assign=[D1], by="t")
    monkeypatch.setattr(A, "_now", lambda: "2026-12-01T00:00:00.000000Z")  # aynı an: zincir sırası belirler
    A.change(root, "HEAT", assign=[D1], by="t")
    A.change(root, "HEAT", remove=[D1], by="t")
    A.change(root, "HEAT", assign=[D1], by="t")
    assert A.collections_by_analysis(root).get(D1) == ["HEAT"]
    A.change(root, "HEAT", remove=[D1], by="t")
    assert D1 not in A.collections_by_analysis(root)
    # İçeriği sonradan değiştirilmiş olay yok sayılır.
    path = next(p for p in ledger.ledger_dir(root, A.STREAM).glob("adef-*.json"))
    body = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**body, "title": {"tr": "x", "en": "y"}}), encoding="utf-8")
    assert "HEAT" not in A.state(root)["definitions"]


def test_associations_survive_new_versions_and_never_change_status_or_access(root: Path) -> None:
    _define(root)
    before = {c["id"]: c["status"] for c in C.build_catalog(root)["collections"]}
    A.change(root, "HEAT", assign=[D1, D2], by="t")
    after = {c["id"]: c["status"] for c in C.build_catalog(root)["collections"]}
    assert before == after  # erişim, kalite, hazırlık, erişilebilirlik değişmez
    inv = C.for_analysis(root, "HEAT")
    assert [c["collection_id"] for c in inv["collections"]] == sorted([D1, D2])
    restricted = next(c for c in inv["collections"] if c["collection_id"] == D2)
    assert restricted["status"]["access"]["physical_access"] == "token_required"
    assert all("absolute_path" not in json.dumps(c) for c in inv["collections"])
    # İlişki koleksiyon kimliğine bağlıdır (sürüm değil): katalogdaki sürüm değişse de geçerli kalır.
    assoc = A.state(root)["associations"]["HEAT"]
    assert set(assoc) == {D1, D2} and all("@" not in cid and "1.0.0" not in cid for cid in assoc)
    assert restricted["current_version"] == "1.0.0" and restricted["versions"] == ["1.0.0"]


def test_api_requires_authorization_for_changes_and_exposes_contract(root: Path, tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from thermalis.app import create_app
    from thermalis.settings import CacheSettings, Settings, component_token, save_settings

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "config"))
    save_settings(Settings(data_root=str(root), cache=CacheSettings(cache_dir=str(tmp_path / "cache"))))
    client = TestClient(create_app(watch=False))
    body = {"id": "HEAT", "title": {"tr": "Kentsel Isı Analizi", "en": "Urban Heat Analysis"}}
    assert client.post("/api/data/v1/analyses", json=body).status_code == 403
    assert client.post("/api/data/v1/analyses/HEAT/associations", json={"assign": [D1]}).status_code == 403
    assert A.state(root)["definitions"] == {}  # reddedilen istek hiçbir şey yazmaz
    auth = {"X-Thermalis-Component-Token": component_token()}
    r = client.post("/api/data/v1/analyses", json=body, headers=auth)
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["cloud"] == "local_only"
    r = client.post("/api/data/v1/analyses/HEAT/associations", json={"assign": [D1, D2]}, headers=auth)
    assert r.status_code == 200 and sorted(r.json()["assigned"]) == sorted([D1, D2])
    assert client.post("/api/data/v1/analyses/NOPE/associations", json={"assign": [D1]}, headers=auth).status_code == 404
    inv = client.get("/api/data/v1/analyses").json()
    assert inv["definitions"][0]["collection_count"] == 2 and inv["untagged"] == []
    contract = client.get("/api/data/v1/analyses/HEAT/collections").json()
    assert contract["schema"] == "thermalis.data.analysis-inventory/1" and len(contract["collections"]) == 2
    assert all(c["components"] and c["status"]["readiness"] for c in contract["collections"])
    cols = client.get("/api/data/v1/catalog/collections").json()["collections"]
    assert all(c["analyses"] == ["HEAT"] for c in cols)
    assert client.get("/api/data/v1/catalog/collection", params={"id": D2}).json()["analyses"] == ["HEAT"]
    # Etiket erişim vermez: kısıtlı veri için jetonsuz fiziksel yol hâlâ yok.
    layer = next(x["dataset_id"] for c in contract["collections"] if c["collection_id"] == D2 for x in c["components"] if x["published"])
    assert client.get("/api/data/v1/access", params={"id": layer}).json()["absolute_path"] is None
    assert [e["op"] for e in client.get("/api/data/v1/analyses/HEAT/history").json()["events"]].count("assign") == 2


def test_tags_survive_reconstruction_from_cloud_without_payload(root: Path, tmp_path: Path) -> None:
    store, server = make_s3_backend(tmp_path)
    migrate_release(store, plan_migration(root, D1, "1.0.0", provider="r2", bucket=BUCKET))  # PUBLIC sürüm R2'ye
    _define(root)
    A.change(root, "HEAT", assign=[D1], by="t")
    assert sync_catalog(store, root, provider="r2", bucket=BUCKET).status == "ok"  # defter itilir
    fresh = tmp_path / "EMPTY"
    fresh.mkdir()
    result = sync_catalog(store, fresh, provider="r2", bucket=BUCKET, full=True)
    assert result.status == "ok" and result.ledger["status"] == "ok"
    assert A.state(fresh)["definitions"]["HEAT"]["title"]["en"] == "Urban Heat Analysis"
    assert A.collections_by_analysis(fresh) == {D1: ["HEAT"]}
    assert C.for_analysis(fresh, "HEAT")["collections"][0]["status"]["publication"]["state"] == "COMMITTED"
    mirrored = [p for p in (fresh / "data" / "_cloud").rglob("*") if p.is_file()]
    assert not [p for p in mirrored if p.suffix in (".gdbtable", ".gdbtablx", ".tif", ".zip")]  # yük indirilmedi
