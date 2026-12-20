"""PKG-07 — işaret (``_COMMIT.json``) yansısı bayt-birebir (RT-H11).

Yansı R2 nesnesinin AYNI baytlarını saklar: boşluk, anahtar sırası, satır sonu (LF/CRLF) ve ASCII dışı karakterler
korunur; SHA-256 kimliği değişmez. Eşitleme sırasında işaret değişirse/kaybolursa kapalı-başarısız; kesilen yansıtma
önceki yansıyı bozmaz. Sentetik bellek içi depo; gerçek bulut yok.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from thermalis.cloud import catalog_sync
from thermalis.cloud.catalog_sync import LOCATION_NAME, mirror_folder
from thermalis.objectstore.errors import NotFound, PublicationError
from thermalis.objectstore.publication import (COMMIT_NAME, COMMIT_SCHEMA, REQUIRED_RECORDS, commit_bytes_for_mirror,
                                               read_commit, release_prefix)

DS = "THERMALIS_DATA/SYN01_SYNTHETIC/TESTKENT"
PREFIX = release_prefix(DS, "1.0.0")


class MemStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_on: str | None = None

    def open_read(self, key: str):
        if key == self.fail_on:
            raise OSError("interrupted")
        if key not in self.objects:
            raise NotFound(key)
        return io.BytesIO(self.objects[key])


def _records() -> dict[str, bytes]:
    out = {name: json.dumps({"n": name}).encode() for name in REQUIRED_RECORDS}
    out["version.json"] = json.dumps({"dataset_id": DS, "version": "1.0.0",
                                      "registration": {"status": "REGISTERED"}}).encode()
    for name in ("quality.json", "integrity.json"):
        out.setdefault(name, b"{}")
    return out


def _release(store: MemStore, marker_format) -> tuple[dict, bytes]:
    objs = []
    for name, data in _records().items():
        key = PREFIX + "records/" + name
        store.objects[key] = data
        objs.append({"key": key, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    commit = {"schema": COMMIT_SCHEMA, "dataset_id": DS, "version": "1.0.0", "operation_id": "op-1",
              "committed_at": "2026-12-12T00:00:00Z", "access_class": "RESTRICTED", "objects": objs,
              "note": "İstanbul — ğüşıöç"}
    raw = marker_format(commit)
    store.objects[PREFIX + COMMIT_NAME] = raw
    return commit, raw


FORMATS = {
    "canonical_lf": lambda c: (json.dumps(c, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8"),
    "crlf": lambda c: (json.dumps(c, ensure_ascii=False, sort_keys=True, indent=1) + "\n").replace("\n", "\r\n").encode("utf-8"),
    "compact_unsorted": lambda c: json.dumps(c, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
    "ascii_escaped_no_newline": lambda c: json.dumps(c, ensure_ascii=True, indent=4).encode("ascii"),
}


@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_rt_h11_mirror_preserves_marker_bytes(tmp_path: Path, fmt: str) -> None:
    store = MemStore()
    commit, raw = _release(store, FORMATS[fmt])
    parsed = read_commit(store, PREFIX)
    assert parsed == commit
    folder = catalog_sync.mirror_release(store, tmp_path, PREFIX, parsed, provider="r2", bucket="b")
    assert (folder / COMMIT_NAME).read_bytes() == raw  # birebir; Windows'ta da CRLF eklenmez
    loc = json.loads((folder / LOCATION_NAME).read_text(encoding="utf-8"))
    assert loc["commit_sha256"] == hashlib.sha256(raw).hexdigest()


def test_marker_changed_during_sync_fails_closed(tmp_path: Path) -> None:
    store = MemStore()
    commit, _ = _release(store, FORMATS["canonical_lf"])
    stale = {**commit, "operation_id": "op-0"}  # listelenen işaret ≠ şimdiki işaret
    with pytest.raises(PublicationError) as exc:
        catalog_sync.mirror_release(store, tmp_path, PREFIX, stale, provider="r2", bucket="b")
    assert exc.value.detail == "commit_changed_during_sync"
    assert not mirror_folder(tmp_path, DS, "1.0.0").exists()


def test_marker_bytes_changed_after_discovery_fails_closed(tmp_path: Path) -> None:
    """Codex PR #33 (P2): aynı içerik, farklı bayt (LF → CRLF) keşiften sonra yazılırsa da kapalı-başarısız."""
    store = MemStore()
    _release(store, FORMATS["canonical_lf"])
    discovered = read_commit(store, PREFIX)  # bayt kimliği keşifte yakalanır
    store.objects[PREFIX + COMMIT_NAME] = FORMATS["crlf"](dict(discovered))
    with pytest.raises(PublicationError) as exc:
        catalog_sync.mirror_release(store, tmp_path, PREFIX, discovered, provider="r2", bucket="b")
    assert exc.value.detail == "commit_changed_during_sync"
    assert not mirror_folder(tmp_path, DS, "1.0.0").exists()


class _Info:
    def __init__(self, key: str, etag: str) -> None:
        self.key, self.etag = key, etag


class ListingStore(MemStore):
    def list(self, prefix: str):
        return [_Info(k, hashlib.sha256(v).hexdigest()) for k, v in sorted(self.objects.items()) if k.startswith(prefix)]


def test_full_sync_upgrades_legacy_mirror_without_byte_identity(tmp_path: Path, monkeypatch) -> None:
    """Codex PR #33 (P2): ``commit_sha256`` taşımayan (eski, yeniden serileştirilmiş) yansı tam eşitlemede yenilenir."""
    monkeypatch.setattr(catalog_sync, "rebuild_index", lambda *a, **k: None, raising=False)
    store = ListingStore()
    _, raw = _release(store, FORMATS["crlf"])
    first = catalog_sync.sync_catalog(store, tmp_path, provider="r2", bucket="b", full=True, rebuild=False)
    assert first.mirrored == [f"{DS}@1.0.0"]
    folder = mirror_folder(tmp_path, DS, "1.0.0")
    # Eski yansıyı taklit et: yeniden serileştirilmiş işaret + bayt kimliği yok
    loc = json.loads((folder / LOCATION_NAME).read_text(encoding="utf-8"))
    loc.pop("commit_sha256")
    for name, data in ((LOCATION_NAME, json.dumps(loc).encode()), (COMMIT_NAME, json.dumps(json.loads(raw)).encode())):
        (folder / name).chmod(0o644)
        (folder / name).write_bytes(data)
    again = catalog_sync.sync_catalog(store, tmp_path, provider="r2", bucket="b", full=True, rebuild=False)
    assert again.unchanged == 0 and again.mirrored == [f"{DS}@1.0.0"]
    assert (folder / COMMIT_NAME).read_bytes() == raw
    assert json.loads((folder / LOCATION_NAME).read_text(encoding="utf-8"))["commit_sha256"] == hashlib.sha256(raw).hexdigest()
    third = catalog_sync.sync_catalog(store, tmp_path, provider="r2", bucket="b", full=True, rebuild=False)
    assert third.unchanged == 1 and third.mirrored == []  # yükseltilmiş yansı artık kısayolu alır


def test_marker_removed_during_sync_fails_closed(tmp_path: Path) -> None:
    store = MemStore()
    commit, _ = _release(store, FORMATS["canonical_lf"])
    del store.objects[PREFIX + COMMIT_NAME]
    with pytest.raises(PublicationError) as exc:
        commit_bytes_for_mirror(store, PREFIX, commit)
    assert exc.value.detail == "release_not_committed"


def test_invalid_marker_content_is_rejected(tmp_path: Path) -> None:
    store = MemStore()
    _release(store, FORMATS["canonical_lf"])
    store.objects[PREFIX + COMMIT_NAME] = b"\xff\xfe not json"
    with pytest.raises(PublicationError) as exc:
        read_commit(store, PREFIX)
    assert exc.value.detail == "commit_not_json"


def test_record_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    store = MemStore()
    commit, _ = _release(store, FORMATS["canonical_lf"])
    store.objects[PREFIX + "records/quality.json"] = b'{"tampered": true}'
    with pytest.raises(PublicationError) as exc:
        catalog_sync.mirror_release(store, tmp_path, PREFIX, commit, provider="r2", bucket="b")
    assert exc.value.detail == "mirrored_object_does_not_match_commit"


def test_interrupted_mirror_keeps_existing_mirror_and_leaves_no_staging(tmp_path: Path) -> None:
    store = MemStore()
    commit, raw = _release(store, FORMATS["canonical_lf"])
    folder = catalog_sync.mirror_release(store, tmp_path, PREFIX, commit, provider="r2", bucket="b")
    before = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    store.fail_on = PREFIX + "records/integrity.json"
    with pytest.raises(OSError):
        catalog_sync.mirror_release(store, tmp_path, PREFIX, commit, provider="r2", bucket="b")
    after = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    assert after == before  # mevcut (çakışan) hedef yansı bozulmadı
    assert not [p for p in catalog_sync.mirror_root(tmp_path).iterdir() if p.name.startswith(".tmp-")]


def test_existing_destination_is_replaced_atomically_with_new_bytes(tmp_path: Path) -> None:
    store = MemStore()
    commit, _ = _release(store, FORMATS["canonical_lf"])
    catalog_sync.mirror_release(store, tmp_path, PREFIX, commit, provider="r2", bucket="b")
    store.objects[PREFIX + COMMIT_NAME] = FORMATS["crlf"](commit)  # aynı içerik, farklı bayt
    folder = catalog_sync.mirror_release(store, tmp_path, PREFIX, commit, provider="r2", bucket="b")
    assert (folder / COMMIT_NAME).read_bytes() == FORMATS["crlf"](commit)


def test_writers_never_reserialize_markers() -> None:
    src = Path(__file__).resolve().parents[1] / "src" / "thermalis" / "cloud"
    for name in ("catalog_sync.py", "derived.py"):
        text = src.joinpath(name).read_text(encoding="utf-8")
        assert "COMMIT_NAME).write_text(" not in text and "COMMIT_NAME).write_bytes((json.dumps" not in text, name
