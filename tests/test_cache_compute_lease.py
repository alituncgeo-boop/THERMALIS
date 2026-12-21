"""Hesaplama süresince önbellek kirası: döndürülen yol tahliyeye karşı korunur (veri erişim standardı §6, T-CLOUD-03)."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from test_directory_source import DATASET, LAYER, VERSION, plan, source  # noqa: F401  (pytest fixture)
from thermalis.cloud.access import materialize_member
from thermalis.cloud.catalog_sync import sync_catalog
from thermalis.cloud.direct import publish_collection
from thermalis.objectstore.cache import MAX_LEASE_SECONDS, CacheFull, ObjectCache
from thermalis.objectstore.errors import InvalidKey, StorageError
from thermalis.objectstore.local import LocalBackend
from thermalis.objectstore.prefixed import namespaced

MIB = 1024 * 1024


def _put(store, key: str, data: bytes) -> tuple[str, int]:
    store.put_bytes(key, data, create_only=True, operation_id="op")
    return hashlib.sha256(data).hexdigest(), len(data)


@pytest.fixture()
def published(source, tmp_path):  # noqa: F811
    store = namespaced(LocalBackend(tmp_path / "objects"), "synthetic/")
    assert publish_collection(store, plan(source, tmp_path), machine="one")["status"] == "PUBLISHED"
    data = tmp_path / "registry"
    assert sync_catalog(store, data, provider="r2", bucket="fixture", namespace="synthetic/").status == "ok"
    return store, data, source[1]


def test_leased_member_survives_eviction_until_released(published, tmp_path: Path) -> None:
    store, data, files = published
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    rel = "nested/opaque.zip/file.nc"
    raw = materialize_member(data, store, cache, LAYER, VERSION, "files", rel, lease_seconds=600)
    lease = raw["compute_lease"]
    assert raw["lease"] == "compute_lease" and lease["objects"] == 1 and len(lease["lease_id"]) == 24
    filler_sha, filler_size = _put(store, "filler/big.bin", b"f" * (MIB - 4))  # sığması için kiralı içeriğin çıkması gerekir
    with pytest.raises(CacheFull, match="all_remaining_entries_are_in_use"):
        cache.fetch(store, "filler/big.bin", filler_sha, filler_size)
    assert Path(raw["path"]).read_bytes() == files[rel]  # hesaplama sürerken yol geçerli
    assert cache.release_lease(lease["lease_id"]) == 1
    cache.fetch(store, "filler/big.bin", filler_sha, filler_size)  # bırakıldıktan sonra tahliye edilebilir
    assert not cache.contains(hashlib.sha256(files[rel]).hexdigest())


def test_without_lease_behaviour_is_unchanged(published, tmp_path: Path) -> None:
    store, data, files = published
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    raw = materialize_member(data, store, cache, LAYER, VERSION, "files", "tiles/image.tif")
    assert raw["lease"] == "released_after_response" and "compute_lease" not in raw
    assert not list((cache.root / "leases").iterdir())


def test_expired_lease_no_longer_protects_and_cannot_be_renewed(tmp_path: Path) -> None:
    store = LocalBackend(tmp_path / "remote")
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    sha, size = _put(store, "a/x.bin", b"x" * 1000)
    cache.fetch(store, "a/x.bin", sha, size)
    lease = cache.acquire_lease([sha], 0.05)
    assert sha in cache._leased()
    time.sleep(0.15)
    assert sha not in cache._leased()  # çöken süreç içeriği kalıcı olarak kilitleyemez
    with pytest.raises(StorageError, match="lease_not_active"):
        cache.renew_lease(lease["lease_id"], 60)
    cache.cleanup_incomplete()
    assert not list((cache.root / "leases").iterdir())


def test_renewal_extends_and_cleanup_keeps_active_leases(tmp_path: Path) -> None:
    store = LocalBackend(tmp_path / "remote")
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    sha, size = _put(store, "a/x.bin", b"x" * 1000)
    cache.fetch(store, "a/x.bin", sha, size)
    lease = cache.acquire_lease([sha, sha], 0.2)
    assert lease["objects"] == 1
    renewed = cache.renew_lease(lease["lease_id"], 600)
    assert renewed["expires_at"] > lease["expires_at"]
    time.sleep(0.3)
    cache.cleanup_incomplete()
    assert sha in cache._leased()
    body = json.loads(next((cache.root / "leases").iterdir()).read_text(encoding="utf-8"))
    assert body["expires_at"] == renewed["expires_at"]


def test_lease_input_validation(tmp_path: Path) -> None:
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    missing = hashlib.sha256(b"not cached").hexdigest()
    with pytest.raises(StorageError, match="lease_content_not_cached"):
        cache.acquire_lease([missing], 60)
    with pytest.raises(InvalidKey, match="lease_requires_content"):
        cache.acquire_lease([], 60)
    for ttl in (0, -1, MAX_LEASE_SECONDS + 1):
        with pytest.raises(InvalidKey, match="invalid_lease_seconds"):
            cache.acquire_lease([missing], ttl)
    for bad in ("", "../x", "ABCDEF0123456789abcdef01", "0" * 23):
        with pytest.raises(InvalidKey, match="invalid_lease_id"):
            cache.release_lease(bad)


def test_lease_api_requires_component_token_and_reports_states(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from thermalis.app import create_app
    from thermalis.settings import CacheSettings, Settings, component_token, save_settings

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "config"))
    (tmp_path / "data").mkdir()
    save_settings(Settings(data_root=str(tmp_path / "data"), cache=CacheSettings(cache_dir=str(tmp_path / "cache"))))
    client = TestClient(create_app(watch=False))
    store = LocalBackend(tmp_path / "remote")
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    sha, size = _put(store, "a/x.bin", b"x" * 1000)
    cache.fetch(store, "a/x.bin", sha, size)
    lease = cache.acquire_lease([sha], 60)
    url, auth = "/api/data/v1/materialize/lease", {"X-Thermalis-Component-Token": component_token()}
    assert client.post(url, json={"lease_id": lease["lease_id"]}).status_code == 403
    assert client.post(url, json={"lease_id": "../../x"}, headers=auth).status_code == 422
    assert client.post(url, json={"lease_id": lease["lease_id"], "lease_seconds": MAX_LEASE_SECONDS + 1}, headers=auth).status_code == 422
    renewed = client.post(url, json={"lease_id": lease["lease_id"], "lease_seconds": 120}, headers=auth)
    assert renewed.status_code == 200 and renewed.json()["objects"] == 1
    assert client.post(url, json={"lease_id": lease["lease_id"]}, headers=auth).json()["released"] == 1
    assert client.post(url, json={"lease_id": lease["lease_id"], "lease_seconds": 60}, headers=auth).status_code == 409
    assert sha not in cache._leased()


def test_legacy_context_lease_still_protects(tmp_path: Path) -> None:
    store = LocalBackend(tmp_path / "remote")
    cache = ObjectCache(tmp_path / "cache", 1 * MIB)
    sha, size = _put(store, "a/x.bin", b"x" * 1000)
    cache.fetch(store, "a/x.bin", sha, size)
    with cache.lease(sha):
        assert sha in cache._leased()  # boş kira dosyası: eski biçim, dosya zamanına göre
    assert sha not in cache._leased()
