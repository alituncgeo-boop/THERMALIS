"""Saklama / mezar taşı (tombstone) kaydı — ANALYSIS LAB veri kökündeki emekliye ayrılmış dosyalar.

Bir dosya veya dizin bilinçli olarak kaldırıldığında burada kaydedilir; manifestler yeniden yazılmaz. Bütünlük ve
keşif araçları bu kayda bakarak **emekliye ayrılmış** (kayıtlı, SHA-256'sı manifestle eşleşen) bir eseri
**bozulmadan** (kayıtsız eksik dosya veya SHA uyuşmazlığı) ayırır.

Kayıt: ``<analysis_lab>/_retention/retention_register.json`` — şema ``thermalis.analysis-lab.retention/1``.
* Yalnız eklemeli: girdiler değiştirilmez/silinmez; her ekleme ``register_version``'ı bir artırır.
* Eşzamanlılık: özel kilit dosyası (``O_EXCL``); yazım geçici dosya + ``os.replace``.
* Yollar veri köküne göre görelidir, ``/`` ayırıcılı; mutlak yol, ``..`` veya sürücü harfi reddedilir.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator

SCHEMA = "thermalis.analysis-lab.retention/1"
DIRNAME = "_retention"
REGISTER = "retention_register.json"
KINDS = ("file", "directory")
REQUIRED = ("path", "kind", "sha256", "bytes", "reason", "decision_ref", "tier")


class RetentionError(ValueError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(f"{code}: {detail}" if detail is not None else code)
        self.code = code
        self.detail = detail


def register_path(root: Path) -> Path:
    return Path(root) / DIRNAME / REGISTER


def normalize_rel(rel: str) -> str:
    """Göreli, ``/`` ayırıcılı, kök dışına çıkmayan yol; aksi hâlde ``RetentionError``."""
    if not isinstance(rel, str) or not rel.strip():
        raise RetentionError("invalid_path", rel)
    s = rel.replace("\\", "/")
    p = PurePosixPath(s)
    if p.is_absolute() or ":" in s or any(part in ("", ".", "..") for part in s.split("/")):
        raise RetentionError("invalid_path", rel)
    return str(p)


def _empty() -> dict[str, Any]:
    return {"schema": SCHEMA, "register_version": 0, "entries": []}


def load(root: Path) -> dict[str, Any]:
    p = register_path(root)
    if not p.is_file():
        return _empty()
    reg = json.loads(p.read_text(encoding="utf-8"))
    if reg.get("schema") != SCHEMA:
        raise RetentionError("unknown_register_schema", reg.get("schema"))
    return reg


@contextmanager
def _lock(root: Path, timeout_s: float = 30.0) -> Iterator[None]:
    d = Path(root) / DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    lk = d / ".lock"
    t0 = time.monotonic()
    while True:
        try:
            fd = os.open(lk, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.monotonic() - t0 > timeout_s:
                raise RetentionError("register_locked", str(lk.name)) from None
            time.sleep(0.05)
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        try:
            lk.unlink()
        except FileNotFoundError:
            pass


def _validate_entry(e: dict[str, Any]) -> dict[str, Any]:
    missing = [k for k in REQUIRED if k not in e]
    if missing:
        raise RetentionError("entry_missing_fields", missing)
    if e["kind"] not in KINDS:
        raise RetentionError("invalid_kind", e["kind"])
    sha = e["sha256"]
    if not (isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        raise RetentionError("invalid_sha256", sha)
    if not isinstance(e["bytes"], int) or e["bytes"] < 0:
        raise RetentionError("invalid_bytes", e["bytes"])
    out = dict(e)
    out["path"] = normalize_rel(e["path"])
    return out


def append(root: Path, entries: Iterable[dict[str, Any]], *, receipt_id: str | None = None) -> dict[str, Any]:
    """Girdileri atomik ve kilitli olarak ekler. Aynı yol zaten emekliyse ve SHA aynıysa yinelenmez (idempotent);
    SHA farklıysa ``RetentionError('conflicting_tombstone')``. Döndürür: güncel kayıt."""
    new = [_validate_entry(e) for e in entries]
    with _lock(root):
        reg = load(root)
        have = {e["path"]: e for e in reg["entries"]}
        now = datetime.now(timezone.utc).isoformat()
        rid = receipt_id or f"ret-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
        added = 0
        for e in new:
            old = have.get(e["path"])
            if old is not None:
                if old["sha256"] != e["sha256"]:
                    raise RetentionError("conflicting_tombstone", e["path"])
                continue
            rec = {**e, "retired_at_utc": now, "receipt_id": rid}
            reg["entries"].append(rec)
            have[e["path"]] = rec
            added += 1
        if added:
            reg["register_version"] = int(reg.get("register_version", 0)) + 1
            p = register_path(root)
            tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(reg, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, p)
        return reg


def lookup(root: Path) -> dict[str, dict[str, Any]]:
    return {e["path"]: e for e in load(root)["entries"]}


def find_root(start: Path, max_up: int = 12) -> Path | None:
    """``start``'tan yukarı doğru ``_retention/retention_register.json`` taşıyan ilk dizin (yoksa None)."""
    p = Path(start).resolve()
    for q in (p, *list(p.parents)[:max_up]):
        if register_path(q).is_file():
            return q
    return None


def retired_in(bundle_dir: Path, root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Bundle dizinindeki (düz dosya adı → mezar taşı) eşlemesi; ayrıca emekli ata dizinleri kapsanır."""
    bundle_dir = Path(bundle_dir).resolve()
    root = Path(root).resolve() if root is not None else find_root(bundle_dir)
    if root is None:
        return {}
    try:
        rel = bundle_dir.relative_to(root).as_posix()
    except ValueError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for path, e in lookup(root).items():
        if e["kind"] == "file" and path.rsplit("/", 1)[0] == rel:
            out[path.rsplit("/", 1)[1]] = e
    return out


def classify(path_rel: str, expected_sha256: str, exists: bool, actual_sha256: str | None,
             tombstones: dict[str, dict[str, Any]]) -> str:
    """``present`` | ``retired`` | ``missing`` (bozulma) | ``mismatch`` (bozulma) | ``tombstone_mismatch``."""
    if exists:
        return "present" if actual_sha256 == expected_sha256 else "mismatch"
    t = tombstones.get(path_rel)
    if t is None:
        return "missing"
    return "retired" if t["sha256"] == expected_sha256 else "tombstone_mismatch"
