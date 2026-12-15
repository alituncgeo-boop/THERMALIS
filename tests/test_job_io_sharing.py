"""İş kaydı G/Ç: Windows paylaşım ihlali yarışı (REMEDIATION-01 bulgusu: test_v23_jobs_lifecycle_single yük altında
PermissionError). Geçici ihlal sınırlı kez yeniden denenir; kalıcı hata yükseltilir; okuma/yazma aynı kilitte."""

from __future__ import annotations

import os
import threading

import pytest

from thermalis.analysis import fsutil
from thermalis.analysis.jobs import JobManager


def test_transient_sharing_violation_on_replace_is_retried(tmp_path, monkeypatch):
    real, calls = os.replace, {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "sharing violation (synthetic)")
        return real(src, dst)

    monkeypatch.setattr(fsutil.os, "replace", flaky)
    monkeypatch.setattr(fsutil, "SHARING_BACKOFF_S", 0.0)
    p = tmp_path / "j.json"
    fsutil.atomic_write_json(p, {"a": 1})
    assert fsutil.read_json(p) == {"a": 1} and calls["n"] == 3
    assert not list(tmp_path.glob(".*.tmp"))


def test_permanent_permission_error_is_raised_and_leaves_no_temp(tmp_path, monkeypatch):
    def denied(src, dst):
        raise PermissionError(13, "denied (synthetic)")

    monkeypatch.setattr(fsutil.os, "replace", denied)
    monkeypatch.setattr(fsutil, "SHARING_BACKOFF_S", 0.0)
    with pytest.raises(PermissionError):
        fsutil.atomic_write_json(tmp_path / "j.json", {"a": 1})
    assert not list(tmp_path.glob(".*.tmp"))  # yarım geçici dosya kalmaz
    assert not (tmp_path / "j.json").exists()


def test_transient_sharing_violation_on_read_is_retried(tmp_path, monkeypatch):
    p = tmp_path / "j.json"
    fsutil.atomic_write_json(p, {"b": 2})
    real, calls = type(p).read_text, {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(13, "sharing violation (synthetic)")
        return real(self, *a, **k)

    monkeypatch.setattr(type(p), "read_text", flaky)
    monkeypatch.setattr(fsutil, "SHARING_BACKOFF_S", 0.0)
    assert fsutil.read_json(p) == {"b": 2} and calls["n"] == 2


def test_concurrent_status_reads_during_updates_never_fail(tmp_path):
    """Duman testi: yarış nadirdir ve deterministik değildir (eski kodda da çoğu zaman geçer). Düzeltmenin kanıtı yukarıdaki
    deterministik sentetik PermissionError testleridir; bu test yalnız kilit altında okuma/yazmanın kilitlenmediğini gösterir."""
    jm = JobManager(tmp_path)
    stop = threading.Event()

    def busy(cancel, progress):
        i = 0
        while not stop.is_set():
            i += 1
            progress({"stage": "S", "done": i, "total": 10**9})
        return {"status": "completed"}

    j = jm.start(city_id="tv", checkpoint="CP01", kind="k", params={}, requested_by="test", fn=busy)
    errors: list[BaseException] = []
    try:
        for _ in range(300):  # arayüz yoklaması: get + list, iş kaydı sürekli yeniden yazılırken
            try:
                jm.get("tv", j["job_id"])
                jm.list("tv")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
    finally:
        stop.set()
    assert errors == []
