"""HEAT CP04 özel inceleme görünümü: REVIEW_PENDING, SHA sabitli paket, yalnız seçilen üye, kapalı-başarısız."""

from __future__ import annotations

import hashlib
import json
import zipfile

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from thermalis.analysis import cp04_review_view as R

BASE = "/api/analysis/v1/heat/istanbul/cp04-review"
AUTH = {"x-auth": "1"}
SHEET = "absolute/heat-istanbul-cp04-terra-day-v1-locator/tr-TR_screen_preview.png"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"


def h(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def env(tmp_path, monkeypatch):
    folder = tmp_path / "_reports" / "pkg"
    prod = folder / R.PRODUCTS_DIR
    prod.mkdir(parents=True)
    members = {
        "manifest.json": json.dumps({"status": "REVIEW_PENDING", "science_accepted": False, "products": [
            {"product": "Terra_Day_K04_00_primary", "valid_cells": 3, "quantiles": [1.0, 2.0, 3.0], "unit": "C"}]}).encode(),
        "coverage.json": json.dumps([{"product": "Terra_Day_K04_00_primary", "layer": "admin_districts", "units": 2,
                                      "absent": 1, "less_than_half": 1, "median_fraction": 0.1}]).encode(),
        "Terra_Day_K04_00_primary.tif": b"tif-bytes",
    }
    for n, b in members.items():
        (prod / n).write_bytes(b)
    with zipfile.ZipFile(folder / R.ZIP_NAME, "w") as z:
        z.writestr(SHEET, PNG)
        z.writestr(SHEET.replace("_screen_preview.png", "_caption.txt"), "kaynak")
    ev = json.dumps({"files": {f"{R.PRODUCTS_DIR}\\{n}": h(b) for n, b in members.items()}}).encode()
    (folder / R.EVIDENCE_NAME).write_bytes(ev)
    monkeypatch.setattr(R, "ZIP_SHA", h((folder / R.ZIP_NAME).read_bytes()))
    monkeypatch.setattr(R, "EVIDENCE_SHA", h(ev))
    app = FastAPI()
    R.register_cp04_review(app, lambda: tmp_path, lambda r: "k" if r.headers.get("x-auth") else None,
                           lambda s, c: HTTPException(s, c))
    return TestClient(app, raise_server_exceptions=False), folder


def test_listing_and_selected_members(env):
    c, _folder = env
    assert c.get(BASE).status_code == 403
    b = c.get(BASE, headers=AUTH).json()
    assert b["status"] == "REVIEW_PENDING" and b["science_accepted"] is False
    assert b["sheets"][0]["platform"] == "Terra" and b["sheets"][0]["locale"] == "tr"
    assert b["products"][0]["supported_cells"] == 3 and b["coverage"][0]["absent"] == 1
    sid = b["sheets"][0]["id"]
    assert c.get(f"{BASE}/sheet/{sid}", headers=AUTH).content == PNG
    assert c.get(f"{BASE}/sheet/{sid}/caption", headers=AUTH).json()["caption"] == "kaynak"
    fid = next(f["id"] for f in b["files"] if f["name"].endswith(".tif"))
    r = c.get(f"{BASE}/file/{fid}", headers=AUTH)
    assert r.content == b"tif-bytes" and "attachment" in r.headers["content-disposition"]
    assert c.get(f"{BASE}/file/{'0' * 32}", headers=AUTH).status_code == 404


def test_tampering_fails_closed(env):
    c, folder = env
    fid = next(f["id"] for f in c.get(BASE, headers=AUTH).json()["files"] if f["name"].endswith(".tif"))
    (folder / R.PRODUCTS_DIR / "Terra_Day_K04_00_primary.tif").write_bytes(b"changed")
    assert c.get(f"{BASE}/file/{fid}", headers=AUTH).status_code == 502
    (folder / R.ZIP_NAME).write_bytes(b"not the package")
    assert c.get(BASE, headers=AUTH).status_code == 404
