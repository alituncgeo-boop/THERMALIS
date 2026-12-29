"""HEAT final atlas view: verification gate, lazy thumbnail, id validation. Uses a synthetic sheet folder."""

from __future__ import annotations

import io
import json

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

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
