from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from thermalis.app import create_app, issue_ui_code
from thermalis.city3d import City3dError, install_archive, list_models, member_path, prefix, pull_release, resolve_asset
from thermalis.objectstore.local import LocalBackend


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package(tmp_path: Path, *, extra_member: str | None = None):
    assets = {"viewer/index.html": b"<html><body>synthetic</body></html>",
              "runtime/Cesium.js": b"// synthetic", "tiles/tileset.json": b"{}"}
    doc = {"schema": "thermalis.local-3d-release-manifest.v3", "release": "DEMO_R3",
           "runtime": "synthetic", "entrypoint": "viewer/", "asset_count": len(assets),
           "asset_bytes": sum(map(len, assets.values())), "files": [
               {"path": k, "bytes": len(v), "sha256": sha(v)} for k, v in assets.items()]}
    raw = json.dumps(doc).encode()
    archive = tmp_path / "synthetic.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for k, v in assets.items():
            z.writestr(k, v)
        z.writestr("MANIFEST.json", raw)
        if extra_member:
            z.writestr(extra_member, b"unauthorized")
    return archive, raw, sha(archive.read_bytes()), sha(raw)


def test_install_and_idempotent(tmp_path):
    args = package(tmp_path)
    root = tmp_path / "data"
    receipt = install_archive(root, "DEMO", "DEMO_R3", *args)
    assert receipt["verified"] is True
    assert list_models(root)[0]["asset_count"] == 3
    assert resolve_asset(root, "DEMO", "DEMO_R3", "viewer/").read_bytes().startswith(b"<html>")
    assert install_archive(root, "DEMO", "DEMO_R3", *args) == receipt
    with pytest.raises(City3dError, match="city3d_asset_not_found"):
        resolve_asset(root, "DEMO", "DEMO_R3", "receipt.json")


@pytest.mark.parametrize("path", ["/a", "../escape", "a/../x", "C:/x", "a\\x", "a//x", "x/CON.txt", "x/end."])
def test_unsafe_paths(path):
    with pytest.raises(City3dError, match="city3d_invalid_path"):
        member_path(path)


def test_archive_extra_file_rejected(tmp_path):
    args = package(tmp_path, extra_member="../escape")
    root = tmp_path / "data"
    with pytest.raises(City3dError):
        install_archive(root, "DEMO", "DEMO_R3", *args)
    assert not list_models(root)
    assert not (tmp_path / "escape").exists()


def test_manifest_digest_and_release_conflict(tmp_path):
    archive, raw, zsha, msha = package(tmp_path)
    root = tmp_path / "data"
    with pytest.raises(City3dError, match="city3d_integrity_failed"):
        install_archive(root, "DEMO", "DEMO_R3", archive, raw, zsha, "0"*64)
    install_archive(root, "DEMO", "DEMO_R3", archive, raw, zsha, msha)
    with pytest.raises(City3dError, match="city3d_release_conflict"):
        install_archive(root, "DEMO", "DEMO_R3", archive, raw, "0"*64, msha)


def test_tamper_fails_idempotent_verification(tmp_path):
    args = package(tmp_path)
    root = tmp_path / "data"
    install_archive(root, "DEMO", "DEMO_R3", *args)
    file = resolve_asset(root, "DEMO", "DEMO_R3", "runtime/Cesium.js")
    file.write_bytes(b"// changed!!")
    with pytest.raises(City3dError, match="city3d_integrity_failed"):
        resolve_asset(root, "DEMO", "DEMO_R3", "runtime/Cesium.js")
    with pytest.raises(City3dError, match="city3d_integrity_failed"):
        install_archive(root, "DEMO", "DEMO_R3", *args)


def test_pull_marker_exact_prefix_and_readback(tmp_path):
    archive, raw, zsha, msha = package(tmp_path)
    store = LocalBackend(tmp_path / "objectstore")
    root = tmp_path / "data"
    path = prefix("DEMO", "DEMO_R3")
    marker = {"schema": "thermalis.city3d.release.v1", "release": "DEMO_R3",
              "object_key": path + "model.zip", "archive_bytes": archive.stat().st_size,
              "archive_sha256": zsha, "manifest_key": path + "MANIFEST.json",
              "manifest_sha256": msha, "asset_count": 3, "entrypoint": "viewer/",
              "runtime": "synthetic", "access_class": "RESTRICTED", "readback_verified": True,
              "verified_at_utc": "2026-12-30T00:00:00+00:00"}
    store.put_bytes(path + "model.zip", archive.read_bytes(), create_only=True)
    store.put_bytes(path + "MANIFEST.json", raw, create_only=True)
    store.put_bytes(path + "release.json", json.dumps(marker).encode(), create_only=True)
    receipt = pull_release(root, store, "DEMO", "DEMO_R3")
    assert receipt["source"] == "r2"
    assert receipt["archive_sha256"] == zsha


def test_authenticated_assets_and_relative_runtime(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr("thermalis.settings.default_data_root", lambda: root)
    install_archive(root, "DEMO", "DEMO_R3", *package(tmp_path))
    client = TestClient(create_app(watch=False))
    url = "/api/city3d/v1/viewer/DEMO/DEMO_R3/"
    assert client.get("/api/city3d/v1/models").status_code == 403
    assert client.get(url+"viewer/").status_code == 403
    assert client.post("/api/session/claim", json={"code": issue_ui_code()}).status_code == 200
    models = client.get("/api/city3d/v1/models").json()["models"]
    assert models[0]["viewer_url"] == url+"viewer/"
    doc = client.get(models[0]["viewer_url"])
    assert doc.status_code == 200 and doc.headers["cache-control"] == "private, no-store"
    assert "frame-ancestors 'self'" in doc.headers["content-security-policy"]
    assert "script-src 'self' blob:" in doc.headers["content-security-policy"]
    assert client.get(url+"runtime/Cesium.js").status_code == 200
    assert client.get(url+"receipt.json").status_code == 404
    assert client.get(url+"..%2F..%2Fsecret").status_code == 404
