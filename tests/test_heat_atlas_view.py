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
