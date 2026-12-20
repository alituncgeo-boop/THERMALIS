"""Nesne deposu sözleşmesi: her arka uç (yerel + S3/R2 sahte istemcisi) aynı testlerden geçer.

Sahte S3 istemcisi R2'nin belgelenmiş koşullu işlem davranışını taklit eder; bu testler gerçek R2
uyumluluğunu KANITLAMAZ. Gerçek R2 için elle çalıştırılan ``scripts/r2_smoke_test.py`` vardır.
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import pytest

from thermalis.objectstore.base import CancelToken
from thermalis.objectstore.errors import (AlreadyExists, Cancelled, CapabilityNotSupported, ChecksumMismatch, InvalidKey,
                                          NotFound, PreconditionFailed, RangeNotSatisfiable)
from thermalis.objectstore.local import LocalBackend

BACKENDS = ["local", "s3"]


def _make(kind: str, tmp_path: Path):
    if kind == "local":
        store = LocalBackend(tmp_path / "store")

        def tamper(key: str, data: bytes) -> None:
            path = store.root.joinpath(*key.split("/"))
            path.write_bytes(data)

        return store, tamper
    from s3fake import make_s3_backend

    store, server = make_s3_backend(tmp_path)

    def tamper(key: str, data: bytes) -> None:
        server.objects[key]["body"] = data  # metadata/ETag aynı kalır: yalnız tam doğrulama yakalar

    return store, tamper


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path: Path):
    return _make(request.param, tmp_path)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_create_only_write_and_metadata(backend) -> None:
    store, _ = backend
    info = store.put_bytes("a/b/c.json", b'{"x": 1}', create_only=True, operation_id="op-1", metadata={"role": "test"})
    head = store.head("a/b/c.json")
    assert head is not None and store.exists("a/b/c.json") and not store.exists("a/b/missing.json")
    assert (head.size, head.sha256, head.operation_id) == (8, _sha(b'{"x": 1}'), "op-1")
    assert head.metadata.get("role") == "test" and head.etag == info.etag and head.etag
    assert store.capabilities.delete is False  # uygulama arayüzünde silme yok


def test_create_only_collision_and_idempotent_retry(backend) -> None:
    store, _ = backend
    first = store.put_bytes("k/x.bin", b"one", create_only=True, operation_id="op-1")
    again = store.put_bytes("k/x.bin", b"one", create_only=True, operation_id="op-1")  # belirsiz yazımın tekrarı
    assert again.etag == first.etag and again.operation_id == "op-1"
    with pytest.raises(AlreadyExists):
        store.put_bytes("k/x.bin", b"two", create_only=True, operation_id="op-2")
    with pytest.raises(AlreadyExists):
        store.put_bytes("k/x.bin", b"one", create_only=True, operation_id="op-other")  # başka işlem: çakışma
    with store.open_read("k/x.bin") as handle:
        assert handle.read() == b"one"  # üzerine yazılmadı


def test_unconditional_write_is_refused(backend) -> None:
    store, _ = backend
    with pytest.raises(CapabilityNotSupported):
        store.put_bytes("k/y.bin", b"z")
    with pytest.raises(CapabilityNotSupported):
        store.put_bytes("k/y.bin", b"z", create_only=True, if_match='"x"')


def test_conditional_update_with_etag(backend) -> None:
    store, _ = backend
    v1 = store.put_bytes("state/dataset.json", b"v1", create_only=True, operation_id="op-1")
    v2 = store.put_bytes("state/dataset.json", b"v2", if_match=v1.etag, operation_id="op-2")
    assert v2.etag != v1.etag
    with pytest.raises(PreconditionFailed):
        store.put_bytes("state/dataset.json", b"v3", if_match=v1.etag, operation_id="op-3")  # eski sürüm
    with pytest.raises(PreconditionFailed):
        store.put_bytes("state/none.json", b"v1", if_match=v1.etag)  # nesne yok
    with store.open_read("state/dataset.json") as handle:
        assert handle.read() == b"v2"


def test_concurrent_conditional_updates_have_one_winner(backend) -> None:
    store, _ = backend
    base = store.put_bytes("state/counter.json", b"0", create_only=True, operation_id="op-0")
    outcomes: list[str] = []

    def writer(n: int) -> None:
        try:
            store.put_bytes("state/counter.json", str(n).encode(), if_match=base.etag, operation_id=f"op-{n}")
            outcomes.append("won")
        except PreconditionFailed:
            outcomes.append("lost")

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(1, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("won") == 1 and outcomes.count("lost") == 5


def test_listing_is_sorted_paginated_and_prefix_scoped(backend) -> None:
    store, _ = backend
    for name in ("p/e", "p/a", "p/c/d", "p/b", "q/z", "p/ç"):
        store.put_bytes(name, name.encode(), create_only=True, operation_id="op")
    keys = [i.key for i in store.list("p/", page_size=2)]
    assert keys == sorted(["p/a", "p/b", "p/c/d", "p/e", "p/ç"], key=lambda k: k.encode("utf-8"))
    assert [i.key for i in store.list("p/c/")] == ["p/c/d"]
    assert list(store.list("nothing/")) == []
    with pytest.raises(InvalidKey):
        list(store.list("p"))  # önek '/' ile bitmeli: dosya sistemi taklidi yok


def test_streaming_and_range_reads(backend) -> None:
    store, _ = backend
    data = bytes(range(256)) * 40
    store.put_bytes("r/blob", data, create_only=True, operation_id="op")
    with store.open_read("r/blob") as handle:
        assert handle.read(10) == data[:10] and handle.read() == data[10:]
    assert store.read_range("r/blob", 100, 199) == data[100:200]
    assert store.read_range("r/blob", len(data) - 5, len(data) + 100) == data[-5:]  # HTTP gibi uca kırpılır
    with pytest.raises(RangeNotSatisfiable):
        store.read_range("r/blob", len(data), len(data) + 1)
    with pytest.raises(RangeNotSatisfiable):
        store.read_range("r/blob", 5, 4)
    with pytest.raises(NotFound):
        store.read_range("r/missing", 0, 1)
    with pytest.raises(NotFound):
        store.open_read("r/missing")


def test_upload_file_verifies_source_before_publication(backend, tmp_path: Path) -> None:
    store, _ = backend
    src = tmp_path / "src.bin"
    src.write_bytes(b"payload" * 1000)
    good = _sha(src.read_bytes())
    info = store.upload_file("u/ok.bin", src, expected_sha256=good, operation_id="op-u1")
    assert info.sha256 == good and store.verify_object("u/ok.bin", good).ok
    with pytest.raises(ChecksumMismatch):
        store.upload_file("u/bad.bin", src, expected_sha256="0" * 64, operation_id="op-u2")
    assert not store.exists("u/bad.bin")  # doğrulanamayan nesne görünür olmaz


def test_metadata_check_is_not_full_verification(backend) -> None:
    store, tamper = backend
    data = b"scientific bytes"
    store.put_bytes("v/x", data, create_only=True, operation_id="op")
    tamper("v/x", b"scientific BYTES")  # aynı boyut
    meta = store.check_metadata("v/x", expected_size=len(data), expected_sha256=_sha(data))
    full = store.verify_object("v/x", _sha(data), expected_size=len(data))
    assert meta.level == "metadata" and full.level == "full"
    assert full.ok is False and full.problem == "SHA256_MISMATCH"
    with pytest.raises(ChecksumMismatch):
        store.require_verified("v/x", _sha(data))
    assert store.verify_object("v/none", _sha(data)).problem == "MISSING"


@pytest.mark.parametrize("key", ["../x", "a/../b", "/abs", "a/", "a//b", "a/./b", "C:/x", "a\\b", "CON", "a/nul.txt",
                                 "a/b.", "a/b ", "a\x00b", "a\nb", "a:b", ".thermalis-store/x", "x" * 1100, ""])
def test_invalid_keys_are_rejected(backend, key: str) -> None:
    store, _ = backend
    with pytest.raises(InvalidKey):
        store.put_bytes(key, b"x", create_only=True, operation_id="op")
    with pytest.raises(InvalidKey):
        store.head(key)


def test_cancellation_stops_long_operations(backend, tmp_path: Path) -> None:
    store, _ = backend
    src = tmp_path / "big.bin"
    src.write_bytes(b"x" * (9 * 1024 * 1024))
    token = CancelToken()
    token.cancel()
    with pytest.raises(Cancelled):
        store.upload_file("c/big.bin", src, expected_sha256=_sha(src.read_bytes()), operation_id="op-c", cancel=token)
    assert not store.exists("c/big.bin")




class _FakeTime:
    """Sentetik saat: sleep saati ilerletir, gerçekte beklemez."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _lock_env(tmp_path: Path):
    from thermalis.objectstore import local as local_mod

    return local_mod, tmp_path / "locks" / "k.lock"


def test_keylock_retries_transient_windows_denial_then_succeeds(tmp_path: Path, monkeypatch) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    real_open = local_mod._open_lock_fd
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "denied")
        return real_open(path)

    with monkeypatch.context() as m:
        m.setattr(local_mod, "_WINDOWS", True)
        m.setattr(local_mod, "_open_lock_fd", flaky)
        m.setattr(local_mod, "time", _FakeTime())
        with local_mod._KeyLock(lock_path, "k"):
            assert lock_path.exists()
    assert calls["n"] == 3 and not lock_path.exists()


def test_keylock_persistent_denial_is_bounded_and_raised(tmp_path: Path, monkeypatch) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    calls = {"n": 0}

    def denied(path):
        calls["n"] += 1
        raise PermissionError(13, "denied")

    with monkeypatch.context() as m:
        m.setattr(local_mod, "_WINDOWS", True)
        m.setattr(local_mod, "_open_lock_fd", denied)
        m.setattr(local_mod, "time", _FakeTime())
        with pytest.raises(PermissionError):
            local_mod._KeyLock(lock_path, "k").__enter__()
    assert calls["n"] == local_mod.LOCK_PERMISSION_RETRIES and not lock_path.exists()


def test_keylock_permission_error_not_retried_off_windows(tmp_path: Path, monkeypatch) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    calls = {"n": 0}

    def denied(path):
        calls["n"] += 1
        raise PermissionError(13, "denied")

    with monkeypatch.context() as m:
        m.setattr(local_mod, "_WINDOWS", False)
        m.setattr(local_mod, "_open_lock_fd", denied)
        m.setattr(local_mod, "time", _FakeTime())
        with pytest.raises(PermissionError):
            local_mod._KeyLock(lock_path, "k").__enter__()
    assert calls["n"] == 1


def test_keylock_denial_near_deadline_does_not_acquire_after_deadline(tmp_path: Path, monkeypatch) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    real_open = local_mod._open_lock_fd
    calls = {"n": 0}
    first = PermissionError(13, "denied")

    def flaky(path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise first
        return real_open(path)

    with monkeypatch.context() as m:
        m.setattr(local_mod, "_WINDOWS", True)
        m.setattr(local_mod, "_open_lock_fd", flaky)
        m.setattr(local_mod, "time", _FakeTime())
        m.setattr(local_mod, "LOCK_TIMEOUT_SECONDS", 0.01)  # tek uykudan kısa
        with pytest.raises(PermissionError) as exc_info:
            local_mod._KeyLock(lock_path, "k").__enter__()
    assert exc_info.value is first
    assert calls["n"] == 1
    assert not lock_path.exists()


def test_keylock_foreign_lock_times_out_with_transient_error_and_is_kept(tmp_path: Path, monkeypatch) -> None:
    from thermalis.objectstore.errors import TransientError

    local_mod, lock_path = _lock_env(tmp_path)
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("foreign")
    clock = _FakeTime()
    with monkeypatch.context() as m:
        m.setattr(local_mod, "time", clock)
        m.setattr(local_mod, "LOCK_TIMEOUT_SECONDS", 0.1)
        with pytest.raises(TransientError):
            local_mod._KeyLock(lock_path, "k").__enter__()
    assert clock.now > 0.1
    assert lock_path.read_text() == "foreign"


@pytest.mark.parametrize("case", ["write", "close", "both"])
def test_keylock_post_open_failure_reports_exact_error_once(tmp_path: Path, monkeypatch, case: str) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    orig_os_write = local_mod.os.write
    orig_os_close = local_mod.os.close
    real_open = local_mod._open_lock_fd
    real_write = local_mod._write_lock_fd
    real_close = local_mod._close_lock_fd
    write_err = OSError(5, "write failed") if case in ("write", "both") else None
    close_err = OSError(28, "close failed") if case in ("close", "both") else None
    state = {"opens": 0, "writes": 0, "closes": 0}

    def counting_open(path):
        state["opens"] += 1
        return real_open(path)

    def fake_write(fd, data):
        state["writes"] += 1
        if write_err is not None:
            raise write_err
        return real_write(fd, data)

    def fake_close(fd):
        state["closes"] += 1
        real_close(fd)  # tanıtıcı sızmasın
        if close_err is not None:
            raise close_err

    with monkeypatch.context() as m:
        m.setattr(local_mod, "_WINDOWS", True)
        m.setattr(local_mod, "_open_lock_fd", counting_open)
        m.setattr(local_mod, "_write_lock_fd", fake_write)
        m.setattr(local_mod, "_close_lock_fd", fake_close)
        m.setattr(local_mod, "time", _FakeTime())
        assert local_mod.os.write is orig_os_write and local_mod.os.close is orig_os_close
        with pytest.raises(OSError) as exc_info:
            local_mod._KeyLock(lock_path, "k").__enter__()
        assert local_mod.os.write is orig_os_write and local_mod.os.close is orig_os_close
    expected = write_err if write_err is not None else close_err
    assert exc_info.value is expected
    assert state == {"opens": 1, "writes": 1, "closes": 1}
    assert not lock_path.exists()


def test_keylock_cleanup_failure_does_not_replace_original_write_error(tmp_path: Path, monkeypatch) -> None:
    local_mod, lock_path = _lock_env(tmp_path)
    orig_os_write = local_mod.os.write
    orig_os_close = local_mod.os.close
    real_close = local_mod._close_lock_fd
    real_unlink = local_mod._unlink_lock
    write_err = OSError(5, "write failed")
    close_err = OSError(28, "close failed")
    unlink_err = OSError(13, "unlink denied")
    state = {"writes": 0, "closes": 0, "unlinks": 0}

    def fake_write(fd, data):
        state["writes"] += 1
        raise write_err

    def fake_close(fd):
        state["closes"] += 1
        real_close(fd)
        raise close_err

    def fake_unlink(path):
        state["unlinks"] += 1
        raise unlink_err

    try:
        with monkeypatch.context() as m:
            m.setattr(local_mod, "_WINDOWS", True)
            m.setattr(local_mod, "_write_lock_fd", fake_write)
            m.setattr(local_mod, "_close_lock_fd", fake_close)
            m.setattr(local_mod, "_unlink_lock", fake_unlink)
            m.setattr(local_mod, "time", _FakeTime())
            with pytest.raises(OSError) as exc_info:
                local_mod._KeyLock(lock_path, "k").__enter__()
        assert local_mod.os.write is orig_os_write and local_mod.os.close is orig_os_close
        assert exc_info.value is write_err
        assert state == {"writes": 1, "closes": 1, "unlinks": 1}
        notes = getattr(exc_info.value, "__notes__", None)
        if notes is not None:
            assert any("cleanup failed" in n for n in notes)
    finally:
        real_unlink(lock_path)  # geçici kilit gerçek işlemle kaldırılır
    assert not lock_path.exists()
