"""HEAT final atlas view: verification gate, lazy thumbnail, id validation. Uses a synthetic sheet folder."""

from __future__ import annotations

import hashlib
import io
import json

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from thermalis.analysis import heat_atlas_view as A
from thermalis.analysis.heat_atlas_view import ATLAS_DIR, register_heat_atlas

MAP = "heat-istanbul-cp01-test-cov1"
BASE = "/api/analysis/v1/heat/istanbul/atlas"


def _client(tmp_path, verified=True) -> TestClient:
    folder = tmp_path / "_reports" / ATLAS_DIR / "sheets" / "cp01"
    bundle = f"production/{MAP}/pres_{'a' * 24}"
    (folder / "receipts").mkdir(parents=True)
    (folder / "bundles" / bundle).mkdir(parents=True)
    Image.new("RGB", (1040, 520), "white").save(folder / "bundles" / bundle / "tr-TR_screen_preview.png")
    (folder / "receipts" / f"{MAP}.json").write_text(json.dumps({
        "map_id": MAP, "slug": "test", "title_tr": "Deneme", "title_en": "Test",
        "render": {"bundle": bundle, "qa_status": "PASS", "statuses": {}}}), "utf-8")
    app = FastAPI()
    register_heat_atlas(app, lambda: tmp_path, lambda _r: "ui" if verified else None,
                        lambda status, code: HTTPException(status, code))
    return TestClient(app)


def test_listing_and_lazy_thumbnail(tmp_path):
    client = _client(tmp_path)
    listing = client.get(f"{BASE}/CP01").json()
    assert [i["id"] for i in listing["items"]] == [MAP] and listing["qa"] is None
    assert not (tmp_path / "_reports" / ATLAS_DIR / "sheets" / "cp01" / "thumbs").exists()
    r = client.get(f"{BASE}/CP01/{MAP}/thumb?locale=tr")
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (520, 260)


def test_rejects_unverified_and_unknown(tmp_path):
    assert _client(tmp_path / "a", verified=False).get(f"{BASE}/CP01").status_code == 403
    client = _client(tmp_path / "b")
    assert client.get(f"{BASE}/CP09").status_code == 404
    assert client.get(f"{BASE}/CP01/..%5Csecret/thumb").status_code == 404
    assert client.get(f"{BASE}/CP01/{MAP}/thumb?locale=de").status_code == 404
    assert client.get(f"{BASE}/CP01/{MAP}/sheet?locale=tr").status_code == 404


def test_released_sheet_must_equal_the_published_object(tmp_path, monkeypatch):
    client = _client(tmp_path)
    assert client.get(f"{BASE}/CP01").json()["release"] is None
    sheet = tmp_path / "_reports" / ATLAS_DIR / "sheets/cp01/bundles/production" / MAP / f"pres_{'a' * 24}" / "tr-TR_publication_300_png.png"
    sheet.write_bytes(b"\x89PNG released")
    release = {"version": "4.0.0", "status": "authorized_current"}
    monkeypatch.setattr(A, "_release", lambda _root: release)
    obj = {"key": f"derived/x/payload/archive_figures/cp01/test/{sheet.name}", "sha256": hashlib.sha256(sheet.read_bytes()).hexdigest()}
    monkeypatch.setattr("thermalis.cloud.derived._mirror_state",
                        lambda *_a: (tmp_path, {"release_prefix": "derived/x/"}, {"objects": [obj]}))
    assert client.get(f"{BASE}/CP01").json()["release"] == release
    assert client.get(f"{BASE}/CP01/{MAP}/sheet?locale=tr").status_code == 200
    sheet.write_bytes(b"\x89PNG changed")
    assert client.get(f"{BASE}/CP01/{MAP}/sheet?locale=tr").status_code == 502


def test_cp03_families_are_labelled(tmp_path):
    folder = tmp_path / "_reports" / ATLAS_DIR / "sheets" / "cp03" / "receipts"
    folder.mkdir(parents=True)
    for slug in ("jja-historical", "lst-historical"):
        (folder / f"{slug}.json").write_text(json.dumps({"map_id": slug, "slug": slug, "title_tr": "", "title_en": "", "render": {}}), "utf-8")
    items = A._listing(tmp_path, "CP03")["items"]
    assert {i["slug"]: i["family"] for i in items} == {"jja-historical": "complete_summer", "lst-historical": "descriptive"}


def _cp06(tmp_path) -> tuple[TestClient, str, str]:
    folder, ids = tmp_path / "_reports" / A.CP06_DIR / "sheets", {}
    (folder / "receipts").mkdir(parents=True)
    for slug, family in (("a-chart", "chart"), ("b-annual", "annual"), ("c-period", "period"), ("d-other", "unknown")):
        ids[slug] = f"heat-istanbul-cp06-{slug}"
        bundle = f"production/{ids[slug]}/pres_{'b' * 24}"
        (folder / "bundles" / bundle).mkdir(parents=True)
        (folder / "bundles" / bundle / "en_publication_300_png.png").write_bytes(b"\x89PNG working")
        (folder / "receipts" / f"{ids[slug]}.json").write_text(json.dumps({
            "map_id": ids[slug], "slug": slug, "family": family, "title_tr": "", "title_en": "",
            "render": {"bundle": bundle, "qa_status": "PASS"}}), "utf-8")
    (folder / "qa.json").write_text(json.dumps({"CHELSA": {"coverage_pct": 100.0}}), "utf-8")
    app = FastAPI()
    register_heat_atlas(app, lambda: tmp_path, lambda _r: "ui", lambda status, code: HTTPException(status, code))
    return TestClient(app), ids["c-period"], f"production/{ids['c-period']}/pres_{'b' * 24}"


def test_cp06_working_package_is_grouped_and_never_accepted(tmp_path, monkeypatch):
    client, map_id, bundle = _cp06(tmp_path)
    listing = client.get(f"{BASE}/CP06").json()
    assert [i["family"] for i in listing["items"]] == ["period", "annual", "chart", None]
    assert listing["release"] is None and listing["qa"]["CHELSA"]["coverage_pct"] == 100.0
    assert client.get(f"{BASE}/CP06/{map_id}/sheet?locale=en").status_code == 200

    described = {"version": A.CP06_VERSION, "release_id": "r", "status": "historical", "access_class": "RESTRICTED",
                 "committed_at": "", "acceptance": {"state": "pending_owner_acceptance"}}
    monkeypatch.setattr("thermalis.cloud.derived.describe", lambda *_a, **_k: described)
    sheet = tmp_path / "_reports" / A.CP06_DIR / "sheets/bundles" / bundle / "en_publication_300_png.png"
    obj = {"key": f"derived/y/payload/archive_figures/c-period/{sheet.name}", "sha256": hashlib.sha256(sheet.read_bytes()).hexdigest()}
    monkeypatch.setattr("thermalis.cloud.derived._mirror_state",
                        lambda *_a: (tmp_path, {"release_prefix": "derived/y/"}, {"objects": [obj]}))
    release = client.get(f"{BASE}/CP06").json()["release"]
    assert (release["status"], release["acceptance"], release["dataset_id"]) == ("historical", "pending_owner_acceptance", A.CP06_DATASET)
    assert client.get(f"{BASE}/CP06/{map_id}/sheet?locale=en").status_code == 200
    sheet.write_bytes(b"\x89PNG changed")
    assert client.get(f"{BASE}/CP06/{map_id}/sheet?locale=en").status_code == 502


def test_cp06_unreadable_release_is_not_reported_as_unpublished(tmp_path, monkeypatch):
    from thermalis.cloud.derived import DerivedError

    client, _map_id, _bundle = _cp06(tmp_path)

    def tampered(*_a, **_k):
        raise DerivedError("derived_mirror_tampered")

    monkeypatch.setattr("thermalis.cloud.derived.describe", tampered)
    assert client.get(f"{BASE}/CP06").status_code == 503


def _cp02_successor(tmp_path, monkeypatch, *, activated=True):
    client = _client(tmp_path)
    from thermalis.analysis.accepted import AcceptedRegistry
    release_id = "b" * 64
    source_id = "c" * 64
    source_manifest = "d" * 64
    old = tmp_path / "_reports" / ATLAS_DIR / "sheets/cp02/receipts"
    old.mkdir(parents=True)
    old_map = "heat-istanbul-cp02-ndvi-2013-cov1"
    (old / f"{old_map}.json").write_text(json.dumps({"map_id": old_map, "slug": "ndvi-2013", "title_tr": "Eski", "title_en": "Old", "render": {}}), "utf-8")
    pub = {"dataset_id": A.CP02_PRESENTATION_DATASET, "version": "2.0.1", "release_id": release_id}
    sci_pub = {"dataset_id": A.RELEASE_DATASET, "version": "4.0.0", "release_id": source_id}
    entry = {"entry_id": "CP01-CP04:rev4-4.0.0-rc1", "manifest_sha256": source_manifest,
             "publications": [sci_pub] + ([pub] if activated else [])}
    monkeypatch.setattr(AcceptedRegistry, "current", lambda _self, _checkpoint: entry)
    def desc(_root, dataset, version):
        return {"dataset_id": dataset, "version": version, "release_id": release_id if dataset == A.CP02_PRESENTATION_DATASET else source_id,
                "status": "authorized_current", "access_class": "RESTRICTED", "committed_at": "2026-12-31T00:00:00Z",
                "acceptance": {"entry_id": entry["entry_id"], "state": "accepted_with_limitations"}}
    monkeypatch.setattr("thermalis.cloud.derived.describe", desc)
    mir = tmp_path / "mirror"; (mir / "records").mkdir(parents=True)
    folder = tmp_path / "_reports" / A.CP02_PRESENTATION_ROOT / "2.0.1" / "sheets/cp02"
    (folder / "receipts").mkdir(parents=True)
    rows = []
    for map_id, slug in A.CP02_MAPS.items():
        bundle = f"previews/{map_id}/pres_{'e' * 24}"
        receipt = folder / "receipts" / f"{map_id}.json"
        receipt.write_text(json.dumps({"map_id": map_id, "slug": slug, "title_tr": slug, "title_en": slug,
                                      "render": {"bundle": bundle, "qa_status": "PASS", "statuses": {}}}), "utf-8")
        rows.append({"map_id": map_id, "slug": slug, "receipt_sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
                     "science_raster_sha256": "f" * 64})
    current = rows[0]["map_id"]
    b = folder / "bundles" / f"previews/{current}/pres_{'e' * 24}"
    b.mkdir(parents=True)
    for name in ("tr-TR_screen_preview.png", "tr-TR_publication_300_png.png"):
        Image.new("RGB", (1040, 520), "green").save(b / name)
    ip = mir / "records" / A.CP02_INDEX_RECORD
    index = {"schema": "thermalis.heat.cp02-presentation-atlas/1", "dataset_id": A.CP02_PRESENTATION_DATASET,
             "version": "2.0.1", "source_release_id": source_id, "source_dataset_id": A.RELEASE_DATASET,
             "source_version": "4.0.0", "source_manifest_sha256": source_manifest, "audit_status": "PASS",
             "scope": "presentation_only", "style_version": "2.0.1-rc1", "maps": rows}
    ip.write_text(json.dumps(index), "utf-8")
    prefix = "derived/cp02/"
    commit = {"objects": [{"key": prefix + "records/" + A.CP02_INDEX_RECORD,
                            "sha256": hashlib.sha256(ip.read_bytes()).hexdigest()}] + [
              {"key": prefix + "payload/archive_figures/cp02/" + rows[0]["slug"] + "/" + name,
               "sha256": hashlib.sha256((b / name).read_bytes()).hexdigest()}
              for name in ("tr-TR_screen_preview.png", "tr-TR_publication_300_png.png")]}
    monkeypatch.setattr("thermalis.cloud.derived._mirror_state", lambda *_args: (mir, {"release_prefix": prefix}, commit))
    return client, old_map, current, folder, b, ip, index, commit, entry


def test_cp02_successor_is_explicit_and_does_not_change_cp01(tmp_path, monkeypatch):
    c, old, cur, folder, b, ip, idx, commit, entry = _cp02_successor(tmp_path, monkeypatch)
    r = c.get(f"{BASE}/CP02"); assert r.status_code == 200
    result = r.json(); assert len(result["items"]) == 42 and {x["id"] for x in result["items"]} == set(A.CP02_MAPS)
    assert result["release"]["dataset_id"] == A.CP02_PRESENTATION_DATASET
    assert result["science_release"]["dataset_id"] == A.RELEASE_DATASET
    assert result["presentation"]["scientific_products_unchanged"] is True
    assert c.get(f"{BASE}/CP02/{old}/thumb").status_code == 404
    assert c.get(f"{BASE}/CP02/{cur}/thumb").status_code == 200
    assert c.get(f"{BASE}/CP02/{cur}/sheet").status_code == 200
    cp01 = c.get(f"{BASE}/CP01").json(); assert [x["id"] for x in cp01["items"]] == [MAP]
    assert cp01["release"]["dataset_id"] == A.RELEASE_DATASET and "presentation" not in cp01
    assert (tmp_path / "_reports" / ATLAS_DIR / "sheets/cp02/receipts" / f"{old}.json").is_file()


def test_unpublished_successor_does_not_replace_old_cp02(tmp_path, monkeypatch):
    c, old, cur, *_ = _cp02_successor(tmp_path, monkeypatch, activated=False)
    r = c.get(f"{BASE}/CP02").json(); assert [x["id"] for x in r["items"]] == [old]
    assert r["release"]["dataset_id"] == A.RELEASE_DATASET


def test_cp02_successor_tampered_fail_closed(tmp_path, monkeypatch):
    c, old, cur, folder, b, ip, idx, commit, entry = _cp02_successor(tmp_path, monkeypatch)
    screen = b / "tr-TR_screen_preview.png"; screen.write_bytes(b"tampered")
    assert c.get(f"{BASE}/CP02/{cur}/thumb").status_code == 502
    sheet = b / "tr-TR_publication_300_png.png"; sheet.write_bytes(b"tampered")
    assert c.get(f"{BASE}/CP02/{cur}/sheet").status_code == 502
    receipt = folder / "receipts" / f"{cur}.json"; receipt.write_bytes(b"tampered")
    assert c.get(f"{BASE}/CP02").status_code == 502
    ip.write_bytes(b"tampered")
    assert c.get(f"{BASE}/CP02").status_code == 502
    assert c.get(f"{BASE}/CP01").status_code == 200


def test_cp02_wrong_science_release_or_incomplete_committed_index_fails_closed(tmp_path, monkeypatch):
    c, old, cur, folder, b, ip, idx, commit, entry = _cp02_successor(tmp_path, monkeypatch)
    idx["source_release_id"] = "9" * 64
    ip.write_text(json.dumps(idx), "utf-8"); commit["objects"][0]["sha256"] = hashlib.sha256(ip.read_bytes()).hexdigest()
    assert c.get(f"{BASE}/CP02").status_code == 409
    idx["source_release_id"] = "c" * 64; idx["maps"].pop()
    ip.write_text(json.dumps(idx), "utf-8"); commit["objects"][0]["sha256"] = hashlib.sha256(ip.read_bytes()).hexdigest()
    assert c.get(f"{BASE}/CP02").status_code == 502
    assert c.get(f"{BASE}/CP02/{old}/thumb").status_code != 200
