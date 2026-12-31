"""PKG-13: yayın ölçümü + sınırlı eşzamanlılık (yalnız sentetik; gerçek bulut yok).

Güvenceler: işaret içeriği ve nesne sırası işçi sayısından bağımsız; tam SHA-256 geri okuma korunur; tek bir bozuk
nesne işareti engeller; eşzamanlılık üst sınırı aşılmaz; ölçümler aşama başına doldurulur.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

from s3fake import make_s3_backend
from thermalis.objectstore.errors import PublicationError
from thermalis.objectstore.local import LocalBackend
from thermalis.objectstore.publication import (COMMIT_NAME, MAX_WORKERS, PublicationPolicy, ReleaseFile, publish_release,
                                               read_commit, release_prefix)

DS = "THERMALIS_DATA/SYN01_SYNTHETIC/TESTKENT"
ALLOW = PublicationPolicy(allow_cloud_publication=True)
RECORDS = {n: json.dumps({"synthetic": True, "name": n}).encode() for n in ("version.json", "quality.json", "integrity.json")}


def _files(tmp_path: Path, n: int = 9) -> list[ReleaseFile]:
    out = []
    for i in range(n):
        data = os.urandom(2000 + 17 * i)
        path = tmp_path / f"f{i}.bin"
        path.write_bytes(data)
        out.append(ReleaseFile(f"layer/f{i:02d}.bin", path, hashlib.sha256(data).hexdigest(), len(data)))
    return out


class Tracking:
    """Eşzamanlı çağrı sayısını ölçen saydam sarmalayıcı (yükleme + tam okuma)."""

    def __init__(self, inner, delay: float = 0.01) -> None:
        self.inner, self.delay = inner, delay
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def _enter(self) -> None:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    def _leave(self) -> None:
        with self.lock:
            self.active -= 1

    def upload_file(self, *a, **k):
        self._enter()
        try:
            time.sleep(self.delay)
            return self.inner.upload_file(*a, **k)
        finally:
            self._leave()

    def open_read(self, *a, **k):
        self._enter()
        try:
            time.sleep(self.delay)
            return self.inner.open_read(*a, **k)
        finally:
            self._leave()

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _publish(store, files, **kw):
    return publish_release(store, dataset_id=DS, version="1.0.0", access_class="SYNTHETIC", files=files, records=RECORDS,
                           operation_id="op-1", policy=ALLOW, **kw)


@pytest.mark.parametrize("backend", ["local", "s3"])
def test_commit_is_identical_for_any_worker_count(tmp_path: Path, backend: str) -> None:
    files = _files(tmp_path / "src") if (tmp_path / "src").mkdir() is None else None
    commits = {}
    for w in (1, 4):
        store = LocalBackend(tmp_path / f"b{w}") if backend == "local" else make_s3_backend(tmp_path / f"s{w}")[0]
        m: dict = {}
        c = _publish(store, files, workers=w, metrics=m)
        commits[w] = {k: v for k, v in c.items() if k != "committed_at"}
        assert m["workers"] == w
        assert m["stages"]["upload"]["objects"] == len(files) and m["stages"]["upload"]["bytes"] == sum(f.size for f in files)
        assert m["stages"]["records"]["objects"] == len(RECORDS)
        assert m["stages"]["verify"]["objects"] == len(files) + len(RECORDS)  # her nesne tam okundu
        assert all(m["stages"][s]["seconds"] >= 0 for s in ("upload", "records", "verify"))
    assert commits[1] == commits[4]  # aynı nesneler, aynı sıra


def test_concurrency_is_bounded(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    files = _files(tmp_path / "src", 12)
    store = Tracking(LocalBackend(tmp_path / "b"))
    _publish(store, files, workers=3)
    assert 1 < store.peak <= 3
    seq = Tracking(LocalBackend(tmp_path / "b1"))
    _publish(seq, files, workers=1)
    assert seq.peak == 1  # varsayılan: önceki sıralı davranış


def test_single_corrupt_object_blocks_commit_under_concurrency(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    files = _files(tmp_path / "src")
    store = LocalBackend(tmp_path / "b")
    original = store.upload_file

    def corrupting_upload(key, path, **kw):
        out = original(key, path, **kw)
        if key.endswith("f04.bin"):
            p = tmp_path / "b" / Path(*key.split("/"))
            p.chmod(0o600)
            data = bytearray(p.read_bytes())
            data[0] ^= 0xFF  # aynı boyut, farklı içerik: yalnız tam SHA-256 okuma yakalar
            p.write_bytes(bytes(data))
        return out

    store.upload_file = corrupting_upload  # type: ignore[method-assign]
    with pytest.raises(PublicationError) as exc:
        _publish(store, files, workers=4)
    assert "verification_failed_release_not_committed" in exc.value.detail and "f04.bin" in exc.value.detail
    assert read_commit(store, release_prefix(DS, "1.0.0")) is None
    assert store.head(release_prefix(DS, "1.0.0") + COMMIT_NAME) is None


def test_upload_error_propagates_and_nothing_is_committed(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    files = _files(tmp_path / "src")
    store = LocalBackend(tmp_path / "b")
    original = store.upload_file

    def failing(key, path, **kw):
        if key.endswith("f02.bin"):
            raise OSError("synthetic network failure")
        return original(key, path, **kw)

    store.upload_file = failing  # type: ignore[method-assign]
    with pytest.raises(OSError, match="synthetic network failure"):
        _publish(store, files, workers=4)
    assert read_commit(store, release_prefix(DS, "1.0.0")) is None


def test_progress_and_heartbeat_are_serialized(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    files = _files(tmp_path / "src")
    seen: list[tuple[str, int, int]] = []
    inside = threading.Lock()
    overlaps = []

    def progress(stage, done, total):
        if not inside.acquire(blocking=False):
            overlaps.append(stage)
            return
        try:
            seen.append((stage, done, total))
        finally:
            inside.release()

    _publish(LocalBackend(tmp_path / "b"), files, workers=4, progress=progress, heartbeat=lambda: None)
    assert not overlaps
    up = [d for s, d, _ in seen if s == "upload"]
    assert up == sorted(up) and up[-1] == sum(f.size for f in files)  # tekdüze artan, tam toplam


@pytest.mark.parametrize("w", [0, MAX_WORKERS + 1, "2"])
def test_workers_out_of_range_is_refused(tmp_path: Path, w) -> None:
    with pytest.raises(PublicationError) as exc:
        _publish(LocalBackend(tmp_path / "b"), [], workers=w)
    assert exc.value.detail.startswith("workers_out_of_range")


def test_concurrent_multipart_uploads_do_not_share_resumable_state(tmp_path: Path) -> None:
    """Codex PKG-13 R1: çok parçalı yükleme durumu yayın düzeyindeki ``operation_id`` ile anahtarlanır; eşzamanlı büyük
    yüklemeler aynı durumu paylaşmamalı (yükleme ``workers>1`` iken bu nesneler için sıraya alınır)."""
    from s3fake import _MIN_PART

    src = tmp_path / "src"
    src.mkdir()
    files = []
    for i in range(3):
        data = os.urandom(5 * 1024 * 1024 + 1 + i)  # her biri çok parçalı eşiğin üstünde
        path = src / f"big{i}.bin"
        path.write_bytes(data)
        files.append(ReleaseFile(f"layer/big{i}.bin", path, hashlib.sha256(data).hexdigest(), len(data)))
    files += _files(src, 4)  # küçük nesneler eşzamanlı kalır
    store, _server = make_s3_backend(tmp_path / "s3")
    assert store.multipart_threshold >= _MIN_PART
    m: dict = {}
    c = _publish(store, files, workers=4, metrics=m)
    assert m["stages"]["verify"]["objects"] == len(files) + len(RECORDS)
    assert len(c["objects"]) == len(files) + len(RECORDS)
    assert not list((tmp_path / "s3" / "upload-state").glob("*.json"))  # tamamlanan durum temizlendi, sızıntı yok


def test_concurrent_resume_uploads_the_checkpoint_owner_first(tmp_path: Path) -> None:
    """Codex PKG-13 R2: kesilmiş çok parçalı yüklemenin durumu (yayın operation_id'si) varken ``workers>1`` ile sürdürme,
    başka bir büyük nesne önce HEAD'i bitirse bile durum sahibini önce yükler (workers=1 sırası)."""
    from s3fake import make_s3_backend as mk
    from thermalis.objectstore.errors import TransientError
    from thermalis.objectstore.multipart import UploadStateStore
    from thermalis.objectstore.s3 import S3Backend

    src = tmp_path / "src"
    src.mkdir()
    files = []
    for name in ("a", "b"):
        data = os.urandom(11 * 1024 * 1024)
        path = src / f"{name}.bin"
        path.write_bytes(data)
        files.append(ReleaseFile(f"layer/{name}.bin", path, hashlib.sha256(data).hexdigest(), len(data)))
    store, server = mk(tmp_path / "s3")
    original = server.upload_part

    def flaky(**kw):  # a'nın 2. parçası her denemede düşer: a için kayıtlı durum kalır
        if kw["PartNumber"] == 2:
            server.fail_next("upload_part", "before")
        return original(**kw)

    server.upload_part = flaky
    with pytest.raises(TransientError):
        _publish(store, files, workers=1)
    assert UploadStateStore(tmp_path / "s3" / "upload-state").load("op-1") is not None
    server.upload_part = original

    restarted = S3Backend(server, store.bucket, retry=store.retry, state_store=UploadStateStore(tmp_path / "s3" / "upload-state"),
                          part_size=store.part_size, multipart_threshold=store.multipart_threshold)

    class SlowHeadA:  # a'nın HEAD'i gecikir: b önce hazır olur
        def __init__(self, inner):
            self.inner = inner

        def head(self, key, *a, **k):
            if key.endswith("payload/layer/a.bin"):
                time.sleep(0.2)
            return self.inner.head(key, *a, **k)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    m: dict = {}
    c = _publish(SlowHeadA(restarted), files, workers=4, metrics=m)
    assert [o["key"].rsplit("/", 1)[-1] for o in c["objects"][:2]] == ["a.bin", "b.bin"]
    assert m["stages"]["verify"]["objects"] == len(files) + len(RECORDS)
