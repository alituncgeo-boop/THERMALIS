"""ANALYSIS LAB ortak dosya yardımcıları: atomik JSON yazımı, süreçler arası özel kilit, süreç canlılığı.

Kilit: ``O_CREAT | O_EXCL`` ile oluşturulan dosya; içinde sahibi (pid, etiket, başlangıç). Sahibi artık yaşamıyorsa
kilit **bayat** sayılır ve açık bir kayıtla devralınır (sessiz silme yok). Windows'ta ``os.kill(pid, 0)`` KULLANILMAZ
(sinyal 0 orada CTRL_C_EVENT'tir); canlılık ``OpenProcess`` + ``GetExitCodeProcess`` ile sorgulanır.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class LockError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# Windows: hedef dosya başka bir tanıtıcıda kısa süre açıkken (okuyucu, virüs tarayıcı, dizinleyici) ``os.replace`` ve
# okuma geçici paylaşım ihlaliyle (PermissionError) başarısız olabilir. Bu geçici durum sınırlı kez yeniden denenir;
# kalıcı hata yine yükseltilir (sessiz yutma yok).
SHARING_RETRIES = 8
SHARING_BACKOFF_S = 0.01


def _retry_sharing(fn, *args):
    for attempt in range(SHARING_RETRIES):
        try:
            return fn(*args)
        except PermissionError:
            if attempt == SHARING_RETRIES - 1:
                raise
            time.sleep(SHARING_BACKOFF_S * (attempt + 1))
    return None  # pragma: no cover


def atomic_write_json(path: Path, data: Any, *, sort_keys: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False, sort_keys=sort_keys) + "\n",
                   encoding="utf-8", newline="\n")
    try:
        _retry_sharing(os.replace, tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # kalıcı hata: yarım geçici dosya bırakılmaz
        raise


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.is_file():
        return default
    return json.loads(_retry_sharing(path.read_text, "utf-8"))


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_HELD: set[str] = set()   # bu süreçte tutulan kilit belirteçleri (iş parçacıkları arası)


def acquire(path: Path, label: str) -> dict[str, Any]:
    """Kilidi alır; başkası tutuyorsa ``LockError('locked', sahibi)``. Sahibi ölmüşse bayat kilit devralınır ve
    dönüş kaydında ``recovered_stale_lock`` bulunur."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"pid": os.getpid(), "label": label, "acquired_at": now_utc(), "token": uuid.uuid4().hex}
    recovered = None
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                owner = json.loads(path.read_text(encoding="utf-8") or "{}")
            except (OSError, ValueError):
                owner = {}
            pid = int(owner.get("pid") or 0)
            if pid and pid != os.getpid() and pid_alive(pid):
                raise LockError("locked", {k: owner.get(k) for k in ("label", "acquired_at", "pid")}) from None
            if pid == os.getpid() and owner.get("token") in _HELD:
                # aynı süreçte başka bir iş parçacığı tutuyor (etiket ne olursa olsun)
                raise LockError("locked", {k: owner.get(k) for k in ("label", "acquired_at")}) from None
            # bayat: sahibi yaşamıyor (veya okunamayan kayıt) → açık devralma
            recovered = owner or {"unreadable": True}
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec))
        _HELD.add(rec["token"])
        if recovered is not None:
            rec["recovered_stale_lock"] = recovered
        return rec
    raise LockError("lock_contention", str(path.name))


def release(path: Path, rec: dict[str, Any]) -> None:
    path = Path(path)
    _HELD.discard(rec.get("token"))
    try:
        owner = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return
    if owner.get("token") == rec.get("token"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


@contextmanager
def locked(path: Path, label: str, timeout_s: float = 0.0) -> Iterator[dict[str, Any]]:
    t0 = time.monotonic()
    while True:
        try:
            rec = acquire(path, label)
            break
        except LockError as exc:
            if exc.code != "locked" or time.monotonic() - t0 >= timeout_s:
                raise
            time.sleep(0.05)
    try:
        yield rec
    finally:
        release(path, rec)
