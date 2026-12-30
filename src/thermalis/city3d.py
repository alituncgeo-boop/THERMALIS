"""Immutable, local-first 3D CITY ENGINE model receiver; independent of DATA catalog.

Only a verified release marker can authorize a cloud pull. Assets stay on the
operator's configured data root and never enter source control.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from .objectstore.base import CHUNK, ObjectStore, is_sha256_hex, sha256_stream

PREFIX = "models/CITY3D_VIEWER/"
MARKER_SCHEMA = "thermalis.city3d.release.v1"
MANIFEST_SCHEMAS = {f"thermalis.local-3d-release-manifest.v{n}" for n in (1, 2, 3)}
RECEIPT_SCHEMA = "thermalis.city3d.installed.v1"
MAX_MANIFEST = 16 * 1024**2
MAX_ARCHIVE = 25 * 1024**3
MAX_ASSETS = 100_000
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{x}" for x in range(1, 10)), *(f"LPT{x}" for x in range(1, 10))}
CSP = ("default-src 'self' data: blob:; script-src 'self' blob: 'unsafe-inline' 'unsafe-eval'; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "worker-src 'self' blob:; connect-src 'self' data: blob:; font-src 'self' data:; "
       "frame-ancestors 'self'; object-src 'none'; base-uri 'self'")
MIME = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".json": "application/json",
        ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".wasm": "application/wasm",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
        ".webp": "image/webp", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
        ".ktx2": "image/ktx2", ".gz": "application/octet-stream"}


class City3dError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def identifier(value: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value) or value.upper() in WINDOWS_RESERVED:
        raise City3dError("city3d_invalid_identity")
    return value


def member_path(value: str) -> str:
    """Strict portable relative paths, including Windows reserved/case aliases."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise City3dError("city3d_invalid_path")
    parts = value.split("/")
    if any(not p or p in (".", "..") or p.endswith((".", " ")) or
           p.split(".")[0].upper() in WINDOWS_RESERVED or
           any(ord(ch) < 32 or ch in '\\:*?"<>|' for ch in p) for p in parts):
        raise City3dError("city3d_invalid_path")
    if PurePosixPath(value).as_posix() != value:
        raise City3dError("city3d_invalid_path")
    return value


def prefix(city: str, release: str) -> str:
    return f"{PREFIX}{identifier(city)}/{identifier(release)}/"


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise City3dError("city3d_invalid_manifest")
        result[key] = value
    return result


def _json(data: bytes) -> dict:
    try:
        value = json.loads(data, object_pairs_hook=_unique_pairs)
    except (ValueError, UnicodeError) as exc:
        raise City3dError("city3d_invalid_manifest") from exc
    if not isinstance(value, dict):
        raise City3dError("city3d_invalid_manifest")
    return value


def _size(value, limit: int, *, allow_zero: bool = False) -> int:
    if type(value) is not int or value < (0 if allow_zero else 1) or value > limit:
        raise City3dError("city3d_invalid_manifest")
    return value


def _digest(value: str) -> str:
    if not is_sha256_hex(value):
        raise City3dError("city3d_invalid_manifest")
    return value


def _read_limited(stream: BinaryIO, limit: int) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise City3dError("city3d_invalid_manifest")
    return data


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Asset:
    size: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    release: str
    runtime: str
    entrypoint: str
    asset_bytes: int
    assets: dict[str, Asset]


def parse_manifest(raw: bytes, release: str) -> Manifest:
    if len(raw) > MAX_MANIFEST:
        raise City3dError("city3d_invalid_manifest")
    doc = _json(raw)
    if doc.get("schema") not in MANIFEST_SCHEMAS or doc.get("release") != identifier(release):
        raise City3dError("city3d_invalid_manifest")
    runtime = doc.get("runtime")
    if not isinstance(runtime, str) or not runtime or len(runtime) > 120:
        raise City3dError("city3d_invalid_manifest")
    entry = doc.get("entrypoint")
    if not isinstance(entry, str) or not entry.endswith("/"):
        raise City3dError("city3d_invalid_manifest")
    member_path(entry[:-1])
    count = _size(doc.get("asset_count"), MAX_ASSETS)
    total = _size(doc.get("asset_bytes"), MAX_ARCHIVE)
    files = doc.get("files")
    if not isinstance(files, list) or len(files) != count:
        raise City3dError("city3d_invalid_manifest")
    assets: dict[str, Asset] = {}
    aliases: set[str] = set()
    for row in files:
        if not isinstance(row, dict):
            raise City3dError("city3d_invalid_manifest")
        path = member_path(row.get("path"))
        if path.casefold() in aliases or path.casefold() == "manifest.json":
            raise City3dError("city3d_invalid_manifest")
        aliases.add(path.casefold())
        assets[path] = Asset(_size(row.get("bytes"), MAX_ARCHIVE, allow_zero=True), _digest(row.get("sha256")))
    # Refuse file-directory alias collisions on Windows and malformed archives.
    for path in assets:
        if any(str(parent).casefold() in aliases for parent in PurePosixPath(path).parents if str(parent) != "."):
            raise City3dError("city3d_invalid_manifest")
    if sum(a.size for a in assets.values()) != total or entry + "index.html" not in assets:
        raise City3dError("city3d_invalid_manifest")
    return Manifest(release, runtime, entry, total, assets)


def parse_marker(raw: bytes, city: str, release: str) -> dict:
    doc = _json(raw)
    expected = prefix(city, release)
    if (doc.get("schema") != MARKER_SCHEMA or doc.get("release") != release
            or doc.get("object_key") != expected + "model.zip"
            or doc.get("manifest_key") != expected + "MANIFEST.json"
            or doc.get("access_class") != "RESTRICTED" or doc.get("readback_verified") is not True
            or not isinstance(doc.get("verified_at_utc"), str)):
        raise City3dError("city3d_release_not_committed")
    _size(doc.get("archive_bytes"), MAX_ARCHIVE)
    _size(doc.get("asset_count"), MAX_ASSETS)
    _digest(doc.get("archive_sha256"))
    _digest(doc.get("manifest_sha256"))
    return doc


def _folder(root: Path, city: str, release: str) -> Path:
    root = root.resolve()
    dest = root / "city3d" / "models" / identifier(city) / identifier(release)
    # Resolve before use; an operator alias outside the configured root is never served.
    if not dest.resolve().is_relative_to(root):
        raise City3dError("city3d_invalid_path")
    return dest


def _check_free(parent: Path, required: int) -> None:
    if shutil.disk_usage(parent).free < required:
        raise City3dError("insufficient_disk_space")


def _extract(handle: BinaryIO, payload: Path, raw: bytes, manifest: Manifest) -> None:
    try:
        with zipfile.ZipFile(handle) as archive:
            infos = archive.infolist()
            if len(infos) != len(manifest.assets) + 1:
                raise City3dError("city3d_invalid_archive")
            names: set[str] = set()
            for info in infos:
                path = member_path(info.filename)
                mode = (info.external_attr >> 16) & 0o170000
                if path in names or info.is_dir() or mode not in (0, stat.S_IFREG) or info.flag_bits & 1:
                    raise City3dError("city3d_invalid_archive")
                names.add(path)
                expected = manifest.assets.get(path)
                if path == "MANIFEST.json":
                    if info.file_size != len(raw) or archive.read(info) != raw:
                        raise City3dError("city3d_integrity_failed")
                elif expected is None or info.file_size != expected.size:
                    raise City3dError("city3d_invalid_archive")
            if names != set(manifest.assets) | {"MANIFEST.json"}:
                raise City3dError("city3d_invalid_archive")
            for path, expected in manifest.assets.items():
                dest = payload / path
                if not dest.resolve().is_relative_to(payload.resolve()):
                    raise City3dError("city3d_invalid_path")
                dest.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                total = 0
                with archive.open(path) as source, dest.open("xb") as output:
                    while block := source.read(CHUNK):
                        total += len(block)
                        if total > expected.size:
                            raise City3dError("city3d_integrity_failed")
                        digest.update(block)
                        output.write(block)
                if total != expected.size or digest.hexdigest() != expected.sha256:
                    raise City3dError("city3d_integrity_failed")
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        raise City3dError("city3d_invalid_archive") from exc


def install_archive(root: Path, city: str, release: str, archive: Path, raw_manifest: bytes,
                    archive_sha256: str, manifest_sha256: str, *, source: str = "local",
                    expected_archive_bytes: int | None = None) -> dict:
    """Verify source before any publication; atomic new release, never overwrite."""
    if _hash(raw_manifest) != _digest(manifest_sha256):
        raise City3dError("city3d_integrity_failed")
    manifest = parse_manifest(raw_manifest, release)
    dest = _folder(root, city, release)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected_archive_sha = _digest(archive_sha256)
    # A same-identity reinstall is safe only if the existing physical files still verify.
    if dest.exists():
        receipt, installed = installed_model(root, city, release)
        if receipt["archive_sha256"] != expected_archive_sha or receipt["manifest_sha256"] != manifest_sha256:
            raise City3dError("city3d_release_conflict")
        _verify_payload(dest / "payload", installed)
        return receipt
    _check_free(dest.parent, manifest.asset_bytes)
    if not archive.is_file():
        raise City3dError("city3d_invalid_archive")
    with archive.open("rb") as handle:
        archive_size = archive.stat().st_size
        _size(archive_size, MAX_ARCHIVE)
        if expected_archive_bytes is not None and archive_size != expected_archive_bytes:
            raise City3dError("city3d_integrity_failed")
        digest, size = sha256_stream(handle)
        if digest != expected_archive_sha or size != archive_size:
            raise City3dError("city3d_integrity_failed")
        handle.seek(0)
        with tempfile.TemporaryDirectory(prefix=".install-", dir=dest.parent) as work:
            pending = Path(work) / "release"
            payload = pending / "payload"
            payload.mkdir(parents=True)
            _extract(handle, payload, raw_manifest, manifest)
            # Verify the actual local reads, not just bytes before writing.
            _verify_payload(payload, manifest)
            receipt = {"schema": RECEIPT_SCHEMA, "city": city, "release": release,
                       "access_class": "RESTRICTED", "archive_sha256": digest, "archive_bytes": size,
                       "manifest_sha256": manifest_sha256, "asset_count": len(manifest.assets),
                       "asset_bytes": manifest.asset_bytes, "runtime": manifest.runtime,
                       "entrypoint": manifest.entrypoint, "source": source, "verified": True,
                       "verified_at_utc": datetime.now(timezone.utc).isoformat()}
            (pending / "MANIFEST.json").write_bytes(raw_manifest)
            (pending / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
            if dest.exists():
                raise City3dError("city3d_release_conflict")
            # A verified directory becomes visible in a single rename within its parent.
            pending.rename(dest)
    return receipt


def _verify_payload(payload: Path, manifest: Manifest) -> None:
    for path, expected in manifest.assets.items():
        file = _payload_file(payload, path, expected)
        with file.open("rb") as handle:
            digest, size = sha256_stream(handle)
        if digest != expected.sha256 or size != expected.size:
            raise City3dError("city3d_integrity_failed")


def pull_release(root: Path, store: ObjectStore, city: str, release: str) -> dict:
    """Commit marker is read first; only exact release objects are downloaded."""
    with store.open_read(prefix(city, release) + "release.json") as stream:
        marker = parse_marker(_read_limited(stream, 64 * 1024), city, release)
    with store.open_read(marker["manifest_key"]) as stream:
        raw = _read_limited(stream, MAX_MANIFEST)
    if _hash(raw) != marker["manifest_sha256"]:
        raise City3dError("city3d_integrity_failed")
    manifest = parse_manifest(raw, release)
    if (len(manifest.assets) != marker["asset_count"] or manifest.entrypoint != marker.get("entrypoint")
            or manifest.runtime != marker.get("runtime")):
        raise City3dError("city3d_release_not_committed")
    dest = _folder(root, city, release)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        receipt, installed = installed_model(root, city, release)
        if receipt["archive_sha256"] != marker["archive_sha256"] or receipt["manifest_sha256"] != marker["manifest_sha256"]:
            raise City3dError("city3d_release_conflict")
        _verify_payload(dest / "payload", installed)
        return receipt
    _check_free(dest.parent, marker["archive_bytes"] + manifest.asset_bytes)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=dest.parent) as tmp:
        archive = Path(tmp) / "model.zip"
        digest, size = hashlib.sha256(), 0
        with store.open_read(marker["object_key"]) as stream, archive.open("xb") as output:
            while block := stream.read(CHUNK):
                size += len(block)
                if size > marker["archive_bytes"]:
                    raise City3dError("city3d_integrity_failed")
                digest.update(block)
                output.write(block)
        if size != marker["archive_bytes"] or digest.hexdigest() != marker["archive_sha256"]:
            raise City3dError("city3d_integrity_failed")
        return install_archive(root, city, release, archive, raw, marker["archive_sha256"],
                               marker["manifest_sha256"], source="r2", expected_archive_bytes=size)


@lru_cache(maxsize=12)
def _installed_cached(folder: str, receipt_stamp: tuple[int, int], manifest_stamp: tuple[int, int]):
    # Stamps are cache keys; no cached filesystem path originates in browser input.
    base = Path(folder)
    receipt = _json((base / "receipt.json").read_bytes())
    raw = (base / "MANIFEST.json").read_bytes()
    if (receipt.get("schema") != RECEIPT_SCHEMA or receipt.get("verified") is not True
            or receipt.get("access_class") != "RESTRICTED" or _hash(raw) != receipt.get("manifest_sha256")):
        raise City3dError("city3d_integrity_failed")
    manifest = parse_manifest(raw, base.name)
    if (receipt.get("release") != base.name or receipt.get("city") != base.parent.name
            or receipt.get("asset_count") != len(manifest.assets) or receipt.get("asset_bytes") != manifest.asset_bytes
            or receipt.get("entrypoint") != manifest.entrypoint or receipt.get("runtime") != manifest.runtime):
        raise City3dError("city3d_integrity_failed")
    _digest(receipt.get("archive_sha256"))
    return receipt, manifest


def installed_model(root: Path, city: str, release: str) -> tuple[dict, Manifest]:
    base = _folder(root, city, release)
    try:
        paths = [base / "receipt.json", base / "MANIFEST.json"]
        stamps = []
        for f in paths:
            if f.is_symlink() or not f.resolve().is_relative_to(base.resolve()):
                raise City3dError("city3d_invalid_path")
            s = f.stat()
            if s.st_size > MAX_MANIFEST:
                raise City3dError("city3d_invalid_manifest")
            stamps.append((s.st_mtime_ns, s.st_size))
        return _installed_cached(str(base), *stamps)
    except FileNotFoundError as exc:
        raise City3dError("city3d_not_installed") from exc


def _payload_file(payload: Path, path: str, expected: Asset) -> Path:
    candidate = payload / member_path(path)
    if candidate.is_symlink() or not payload.resolve().is_relative_to(payload.parent.resolve()) or not candidate.resolve().is_relative_to(payload.resolve()):
        raise City3dError("city3d_invalid_path")
    if not candidate.is_file() or candidate.stat().st_size != expected.size:
        raise City3dError("city3d_integrity_failed")
    return candidate


@lru_cache(maxsize=4096)
def _verified_asset_cached(path: str, size: int, mtime_ns: int, expected: str) -> None:
    # First read after install/restart or a file metadata change: do not serve
    # a same-size but modified executable/model asset. Metadata is only a cache key.
    with Path(path).open("rb") as stream:
        actual, actual_size = sha256_stream(stream)
    if actual != expected or actual_size != size:
        raise City3dError("city3d_integrity_failed")


def resolve_asset(root: Path, city: str, release: str, requested: str) -> Path:
    _, manifest = installed_model(root, city, release)
    # Directory landing path is permitted only for manifest-declared entrypoint.
    path = manifest.entrypoint + "index.html" if requested == manifest.entrypoint else member_path(requested)
    expected = manifest.assets.get(path)
    if expected is None:
        raise City3dError("city3d_asset_not_found")
    candidate = _payload_file(_folder(root, city, release) / "payload", path, expected)
    stamp = candidate.stat()
    _verified_asset_cached(str(candidate), stamp.st_size, stamp.st_mtime_ns, expected.sha256)
    return candidate


def list_models(root: Path) -> list[dict]:
    base = root.resolve() / "city3d" / "models"
    models = []
    if not base.is_dir() or not base.resolve().is_relative_to(root.resolve()):
        return models
    for city in sorted(base.iterdir()):
        if not city.is_dir() or not IDENTIFIER.fullmatch(city.name):
            continue
        for release in sorted(city.iterdir(), reverse=True):
            if not release.is_dir() or not IDENTIFIER.fullmatch(release.name):
                continue
            try:
                receipt, manifest = installed_model(root, city.name, release.name)
                _payload_file(release / "payload", manifest.entrypoint + "index.html",
                              manifest.assets[manifest.entrypoint + "index.html"])
            except (City3dError, OSError):
                continue
            models.append({"city": city.name, "release": release.name, "runtime": receipt["runtime"],
                           "asset_count": receipt["asset_count"], "asset_bytes": receipt["asset_bytes"],
                           "manifest_sha256": receipt["manifest_sha256"], "source": receipt["source"],
                           "verified_at_utc": receipt["verified_at_utc"],
                           "viewer_url": f"/api/city3d/v1/viewer/{city.name}/{release.name}/{manifest.entrypoint}"})
    return models
