"""PKG-06 — entegrasyon kilidi sınıflaması (RT-H12).

Bayat kilit dürüstçe ``stale_lock`` / ``blocked_stale_lock`` olarak gösterilir; kilit ASLA kendiliğinden kaldırılmaz.
Açık kaldırma komutu sahibi çalışan kilidi reddeder. Tüm testler sentetik kilit dosyalarıyla ``tmp_path`` altında koşar.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from thermalis.data.ingest import IngestLock, LockStillActive, ingest_dir, lock_status, release_stale_lock
from thermalis.data.intake import INTAKE_STATES, IntakeWatcher, WatcherStatus, intake_state
from thermalis.settings import Settings

DEAD_PID = 2_000_000_000  # hiçbir platformda geçerli bir süreç kimliği değildir


def _lock(root: Path, pid: int, started_at: str = "2026-12-08T07:20:18Z") -> Path:
    p = ingest_dir(root) / "ingest.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pid": pid, "started_at": started_at}), encoding="utf-8")
    return p


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _events(root: Path) -> list[dict]:
    p = ingest_dir(root) / "events.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.is_file() else []


def test_no_lock_is_none(tmp_path: Path) -> None:
    assert lock_status(tmp_path)["classification"] == "none"


def test_rt_h12_dead_owner_is_stale_and_lock_is_untouched(tmp_path: Path) -> None:
    p = _lock(tmp_path, DEAD_PID)
    before = p.read_bytes()
    st = lock_status(tmp_path)
    assert st["classification"] == "stale" and st["reason"] == "owner_process_gone"
    assert st["pid"] == DEAD_PID and st["started_at"] == "2026-12-08T07:20:18Z" and st["age_seconds"] > 0
    assert p.read_bytes() == before  # sınıflama salt okunur


def test_live_owner_is_active(tmp_path: Path) -> None:
    _lock(tmp_path, os.getpid(), _now())
    st = lock_status(tmp_path)
    assert st["classification"] == "active" and st["reason"] == "owner_process_running"


def test_pid_reuse_is_detected_as_stale(tmp_path: Path) -> None:
    _lock(tmp_path, 1234, "2026-12-08T07:20:18Z")
    st = lock_status(tmp_path, pid_alive=lambda _p: True, process_started_at=lambda _p: time.time())
    assert st["classification"] == "stale" and st["reason"] == "pid_reused"
    st = lock_status(tmp_path, pid_alive=lambda _p: True, process_started_at=lambda _p: None)
    assert st["classification"] == "active"  # başlangıç zamanı bilinmiyorsa bayat SAYILMAZ


@pytest.mark.parametrize("content", ["", "not json", '{"pid": "x"}', '{"started_at": "2026-12-08T07:20:18Z"}',
                                     '{"pid": 1, "started_at": "yesterday"}'])
def test_malformed_lock_is_unknown_not_stale(tmp_path: Path, content: str) -> None:
    p = ingest_dir(tmp_path) / "ingest.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    st = lock_status(tmp_path)
    assert st["classification"] == "unknown" and st["reason"] == "lock_unreadable"


def test_release_refuses_active_lock_and_keeps_file(tmp_path: Path) -> None:
    p = _lock(tmp_path, os.getpid(), _now())
    with pytest.raises(LockStillActive):
        release_stale_lock(tmp_path)
    assert p.is_file()


def test_release_removes_stale_lock_and_records_classification(tmp_path: Path) -> None:
    p = _lock(tmp_path, DEAD_PID)
    assert release_stale_lock(tmp_path) is True and not p.exists()
    ev = [e for e in _events(tmp_path) if e["event"] == "stale_lock_released"]
    assert len(ev) == 1 and ev[0]["classification"] == "stale" and ev[0]["reason"] == "owner_process_gone"
    assert release_stale_lock(tmp_path) is False


def test_held_in_process_lock_is_active(tmp_path: Path) -> None:
    with IngestLock(tmp_path):
        assert lock_status(tmp_path)["classification"] == "active"
    assert lock_status(tmp_path)["classification"] == "none"


def _watcher(tmp_path: Path) -> tuple[IntakeWatcher, Path]:
    incoming = tmp_path / "INCOMING"
    incoming.mkdir()
    root = tmp_path / "data_root"
    root.mkdir()
    settings = Settings(data_root=str(root), transfer_incoming_dir=str(incoming), transfer_settle_seconds=0)
    return IntakeWatcher(lambda: settings), root


def test_rt_h12_watcher_reports_stale_lock_without_removing_it(tmp_path: Path) -> None:
    w, root = _watcher(tmp_path)
    p = _lock(root, DEAD_PID)
    w.scan_once()
    w.scan_once()
    d = w.as_dict()
    assert d["last_result"] == "stale_lock" and d["state"] == "blocked_stale_lock"
    assert d["lock"]["classification"] == "stale" and d["lock"]["pid"] == DEAD_PID
    assert "path" not in json.dumps(d["lock"])
    assert p.is_file()  # otomatik kaldırma yok
    assert [e["event"] for e in _events(root)].count("stale_lock_detected") == 1  # tekrar tekrar günlüğe yazılmaz


def test_watcher_with_active_lock_stays_busy(tmp_path: Path) -> None:
    w, root = _watcher(tmp_path)
    with IngestLock(root):
        w.scan_once()
    assert w.status.last_result == "busy" and intake_state(w.status) == "locked_active"
    w.scan_once()  # kilit bırakıldı → sonraki tarama normal
    assert w.status.last_result == "ok" and w.status.lock is None and intake_state(w.status) == "idle"


def test_intake_state_mapping() -> None:
    assert intake_state(WatcherStatus(enabled=False)) == "disabled"
    assert intake_state(WatcherStatus(enabled=True, running=True)) == "ingesting"
    assert intake_state(WatcherStatus(enabled=True)) == "starting"
    assert intake_state(WatcherStatus(enabled=True, last_result="incoming_missing")) == "unavailable"
    assert intake_state(WatcherStatus(enabled=True, last_result="error")) == "unavailable"
    assert set(INTAKE_STATES) >= {intake_state(WatcherStatus(enabled=True, last_result=r))
                                  for r in ("ok", "busy", "stale_lock", "error", "weird")}
