"""Türetilmiş bilimsel veri sürümleri: ayrı kök, v2 işaret ve başvurular, saklama, kurtarılabilir geçişler,
kapalı-başarısız okuyucu kapıları (yerel ve S3 uyumlu arka uç; yalnız sentetik veri)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest

from s3fake import make_s3_backend
from thermalis.cloud import derived as D
from thermalis.cloud import grants, ledger
from thermalis.objectstore.cache import ObjectCache
from thermalis.objectstore.errors import AlreadyExists, PublicationError, PublicationNotAuthorized
from thermalis.objectstore.local import LocalBackend
from thermalis.objectstore.publication import (COMMIT_SCHEMA, COMMIT_SCHEMA_V2, PublicationPolicy, ReleaseFile,
                                               ReleaseReference, inspect_release, publish_release, read_commit,
                                               referencing_releases, release_prefix)

DS = "THERMALIS_DERIVED/SYN_CP01/TESTKENT"
SRC = "THERMALIS_DATA/SYN01_SYNTHETIC/TESTKENT"
PROV, BUCKET = "r2", "synthetic-bucket"


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path: Path):
    if request.param == "local":
        return LocalBackend(tmp_path / "bucket")
    return make_s3_backend(tmp_path)[0]


def _file(tmp_path: Path, rel: str, data: bytes) -> ReleaseFile:
    p = tmp_path / "src" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return ReleaseFile(rel, p, hashlib.sha256(data).hexdigest(), len(data))


def _raster(tmp_path: Path, rel: str) -> ReleaseFile:
    from osgeo import gdal

    p = tmp_path / "src" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(p), 4, 3, 1, gdal.GDT_Float32)
    ds.GetRasterBand(1).WriteArray(np.arange(12, dtype=np.float32).reshape(3, 4) - 2)
    ds = None
    data = p.read_bytes()
    return ReleaseFile(rel, p, hashlib.sha256(data).hexdigest(), len(data))


CELLS = b"product_id,row,col,lst_degC\nSCENE_A,0,0,-2.0000\nSCENE_A,0,1,-1.0000\nSCENE_B,2,3,9.0000\n"


def _records(version: str, *, state: str = "accepted_with_limitations", gates: list | None = None, ds: str = DS) -> dict[str, bytes]:
    j = lambda d: (json.dumps(d, sort_keys=True) + "\n").encode("utf-8")
    if gates is None:
        gates = [{"id": "G1", "enforcement": "exclude_cells", "applies_to": ["scientific/lst/*.tif"], "key": "stem",
                  "cells": {"path": "records/gates/G1.csv", "sha256": hashlib.sha256(CELLS).hexdigest()}, "rule": "suspect"},
                 {"id": "STALE-CRS", "enforcement": "not_authorized_input", "applies_to": ["scientific/evidence/crs.json"]}]
    return {"version.json": j({"dataset_id": ds, "version": version}), "quality.json": j({}), "integrity.json": j({}),
            "lineage.json": j({"inputs": [{"dataset_id": SRC, "version": "1.0.0"}]}),
            "gates.json": j({"schema": D.GATES_SCHEMA, "gates": gates}), "gates/G1.csv": CELLS,
            "derived.json": j({"schema": D.DERIVED_SCHEMA, "dataset_id": ds, "version": version, "kind": "scientific_derived",
                               "analysis_id": "SYN", "checkpoint": "CP01", "city_id": "testkent",
                               "acceptance": {"state": state, "entry_id": "CP01:run-x", "decision_ref": "closure.json#sha256=" + "0" * 64},
                               "identities": {"scientific_result_ids": ["SYN:r1"], "presentation_ids": []}})}


def _publish(store, root: Path, tmp_path: Path, version="1.0.0", op="op-1", refs=(), files=None, **kw):
    files = files if files is not None else [_raster(tmp_path, "scientific/lst/SCENE_A.tif"),
                                             _file(tmp_path, "scientific/evidence/crs.json", b"{}"),
                                             _file(tmp_path, "archive_figures/m1/en.png", b"png" + version.encode())]
    ds = kw.pop("ds", DS)
    return D.publish(store, root, dataset_id=ds, version=version, access_class=kw.pop("access_class", "SYNTHETIC"),
                     files=files, records=kw.pop("records", _records(version, ds=ds)), operation_id=op, provider=PROV,
                     bucket=BUCKET, references=refs, allow_publication=True, **kw)


def _cache(tmp_path: Path) -> ObjectCache:
    return ObjectCache(tmp_path / "cache", 50 * 1024 * 1024)


def _source_release(store, tmp_path: Path, access="SYNTHETIC") -> tuple[str, dict]:
    f = _file(tmp_path, "layer/shared.bin", os.urandom(2000))
    recs = {n: b"{}" for n in ("version.json", "quality.json", "integrity.json")}
    commit = publish_release(store, dataset_id=SRC, version="1.0.0", access_class=access, files=[f], records=recs,
                             operation_id="src-1", policy=PublicationPolicy(True, (access,)))
    return release_prefix(SRC, "1.0.0"), commit


def test_source_release_contract_unchanged_and_derived_root_separate(store, tmp_path: Path) -> None:
    prefix, commit = _source_release(store, tmp_path)
    assert prefix.startswith("releases/") and commit["schema"] == COMMIT_SCHEMA and "references" not in commit
    out = _publish(store, tmp_path / "root", tmp_path)
    assert out["release_prefix"].startswith("derived/SYN_CP01/TESTKENT/1.0.0/")
    c = read_commit(store, out["release_prefix"])
    assert c["schema"] == COMMIT_SCHEMA_V2 and c["references"] == [] and c["retention"]["referenced_prefixes"] == []
    with pytest.raises(PublicationError):  # başvuru yalnız türetilmiş sürümde
        publish_release(store, dataset_id=SRC, version="2.0.0", access_class="SYNTHETIC", files=[], records={},
                        operation_id="x", policy=PublicationPolicy(True), references=[ReleaseReference("a", prefix, prefix + "x", "0" * 64, 1)])


def test_references_dedup_integrity_authorization_and_retention(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sprefix, scommit = _source_release(store, tmp_path)
    phys = scommit["objects"][0] if scommit["objects"][0]["key"].endswith(".bin") else scommit["objects"][1]
    ref = ReleaseReference("scientific/shared.bin", sprefix, phys["key"], phys["sha256"], phys["size"])
    out = _publish(store, root, tmp_path, refs=[ref])
    c = read_commit(store, out["release_prefix"])
    assert [r["target_key"] for r in c["references"]] == [phys["key"]]
    assert not any(o["key"].endswith("shared.bin") for o in c["objects"])  # yeniden yüklenmedi
    assert c["retention"]["referenced_prefixes"] == [sprefix]
    assert referencing_releases(store, sprefix) == [out["release_prefix"]]
    assert [h["holder_prefix"] for h in D.holds_on(root, sprefix)] == [out["release_prefix"]]
    assert inspect_release(store, out["release_prefix"], full=True).status == "COMMITTED"
    bad = [ReleaseReference("scientific/x.bin", sprefix, phys["key"], "f" * 64, phys["size"]),            # SHA farklı
           ReleaseReference("scientific/x.bin", "releases/SYN01_SYNTHETIC/NONE/1.0.0/", "releases/SYN01_SYNTHETIC/NONE/1.0.0/payload/a", phys["sha256"], phys["size"])]
    for i, b in enumerate(bad):
        with pytest.raises(PublicationError):
            _publish(store, root, tmp_path, version=f"2.0.{i}", op=f"bad-{i}", refs=[b])


def test_reference_cannot_escalate_access(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    sprefix, scommit = _source_release(store, tmp_path, access="RESTRICTED")
    phys = next(o for o in scommit["objects"] if o["key"].endswith(".bin"))
    _grant(store, root, SRC, ["scientific_analysis_internal"])  # hedef yetkisi olsa bile SYNTHETIC sürüm RESTRICTED'e başvuramaz
    with pytest.raises(PublicationNotAuthorized):
        _publish(store, root, tmp_path, refs=[ReleaseReference("scientific/s.bin", sprefix, phys["key"], phys["sha256"], phys["size"])])


def test_restricted_derived_requires_grant_and_binds_authorization(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    with pytest.raises(PublicationNotAuthorized):
        _publish(store, root, tmp_path, access_class="RESTRICTED")
    grants.save(root, grants.build_grant(granted_by="owner", attestation="synthetic", attestation_date="2026-12-09",
                                         operations=["cloud_storage"], destinations=[{"provider": PROV, "bucket": BUCKET}],
                                         datasets=[{"dataset_id": DS, "version": "1.0.0"}]))
    with pytest.raises(PublicationNotAuthorized):  # yalnız yerelde duran (itilmemiş) yetki yetkili değildir
        _publish(store, root, tmp_path, access_class="RESTRICTED")
    ledger.push_pending(store, root)
    out = _publish(store, root, tmp_path, access_class="RESTRICTED")
    c = read_commit(store, out["release_prefix"])
    assert any(o["key"].endswith("records/THERMALIS_AUTHORIZATION.json") for o in c["objects"])
    # okuma ayrı işlem yetkisi ister (scientific_analysis_internal): yoksa kapalı
    with pytest.raises(D.DerivedError) as e:
        D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", "archive_figures/m1/en.png")
    assert e.value.code == "derived_access_denied"


def test_recoverable_transitions_and_idempotence(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    recs = _records("1.0.0")
    files = [_raster(tmp_path, "scientific/lst/SCENE_A.tif")]
    # çökme benzetimi: commit yazıldı, defter/katalog/yansı yok → görünmez ve yetkisiz
    publish_release(store, dataset_id=DS, version="1.0.0", access_class="SYNTHETIC", files=files, records=recs,
                    operation_id="op-1", policy=PublicationPolicy(True))
    assert D.list_releases(root) == []
    with pytest.raises(D.DerivedError):
        D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_A.tif", purpose="archive")
    rep = D.reconcile(store, root, provider=PROV, bucket=BUCKET)
    assert rep["completed"] == [f"{DS}@1.0.0"] and not rep["problems"]
    assert D.describe(root, DS, "1.0.0")["status"] == "authorized_current"
    rid = D.describe(root, DS, "1.0.0")["release_id"]
    again = _publish(store, root, tmp_path, files=files, records=recs)  # aynı işlem: eşgüçlü
    assert again["release_id"] == rid and again["catalog_entry"] in ("written", "exists")
    with pytest.raises(AlreadyExists):
        _publish(store, root, tmp_path, files=files, records=recs, op="op-other")
    # başka iş istasyonu: boş veri kökü yalnız buluttan kurulur
    other = tmp_path / "other"
    ledger.pull(store, other)
    assert D.sync(store, other, provider=PROV, bucket=BUCKET)["mirrored"] == [f"{DS}@1.0.0"]
    assert D.describe(other, DS, "1.0.0")["status"] == "authorized_current"


def test_status_supersession_stale_and_unaccepted(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    _publish(store, root, tmp_path, version="1.0.0", op="a")
    _publish(store, root, tmp_path, version="1.1.0", op="b")
    assert D.describe(root, DS, "1.0.0")["status"] == "superseded"
    assert D.describe(root, DS, "1.1.0")["status"] == "authorized_current"
    with pytest.raises(D.DerivedError) as e:
        D.read_raster(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_A.tif")
    assert e.value.code == "derived_not_authorized"
    arch = D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_A.tif", purpose="archive")
    assert arch["authorized_input"] is False and arch["gates_unapplied"] == ["G1"]
    commit = read_commit(store, release_prefix(DS, "1.1.0"))
    with pytest.raises(D.DerivedError):
        D.mark_status(root, commit, "authorized_current", decided_by="x", reason="y")
    D.mark_status(root, commit, "stale", decided_by="owner", reason="upstream decision changed")
    assert D.describe(root, DS, "1.1.0")["status"] == "stale"
    _publish(store, root, tmp_path, version="2.0.0", op="c", records=_records("2.0.0", state="technically_validated"))
    assert D.describe(root, DS, "2.0.0")["status"] == "historical"


def test_gates_fail_closed(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    _publish(store, root, tmp_path)
    cache = _cache(tmp_path)
    with pytest.raises(D.DerivedError) as e:
        D.materialize(root, store, cache, DS, "1.0.0", "scientific/lst/SCENE_A.tif")
    assert e.value.code == "derived_gate_requires_gated_reader"
    with pytest.raises(D.DerivedError) as e:
        D.materialize(root, store, cache, DS, "1.0.0", "scientific/evidence/crs.json")
    assert e.value.code == "derived_input_not_authorized_by_gate"
    arr, meta = D.read_raster(root, store, cache, DS, "1.0.0", "scientific/lst/SCENE_A.tif")
    assert meta["gates_applied"] == [{"id": "G1", "cells": 2}] and arr.mask[0, 0] and arr.mask[0, 1] and not arr.mask[2, 3]
    assert D.materialize(root, store, cache, DS, "1.0.0", "archive_figures/m1/en.png")["authorized_input"]
    # yansıdaki kapı hücre dosyası değiştirilirse okuma durur
    p = D.mirror_folder(root, DS, "1.0.0") / "records" / "gates" / "G1.csv"
    os.chmod(p, 0o666)
    p.write_bytes(CELLS + b"SCENE_A,1,1,0\n")
    with pytest.raises(D.DerivedError) as e:
        D.read_raster(root, store, cache, DS, "1.0.0", "scientific/lst/SCENE_A.tif")
    assert e.value.code == "derived_mirror_tampered"


def test_invalid_gates_and_kinds_refused_before_upload(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    for recs in (_records("1.0.0", gates=[{"id": "X", "enforcement": "advisory", "applies_to": ["*"]}]),
                 {**_records("1.0.0"), "gates/G1.csv": CELLS + b"x"}):
        with pytest.raises(D.DerivedError):
            _publish(store, root, tmp_path, records=recs)
    d = json.loads(_records("1.0.0")["derived.json"])
    for change in ({"kind": "publication_figures"}, {"acceptance": {"state": "accepted_with_limitations"}}):
        with pytest.raises(D.DerivedError):
            _publish(store, root, tmp_path, records={**_records("1.0.0"), "derived.json": json.dumps({**d, **change}).encode()})
    with pytest.raises(D.DerivedError):
        _publish(store, root, tmp_path, files=[_file(tmp_path, "figures/a.png", b"x")])
    assert read_commit(store, release_prefix(DS, "1.0.0")) is None


def test_broken_reference_target_refused_on_read(tmp_path: Path) -> None:
    store, root = LocalBackend(tmp_path / "bucket"), tmp_path / "root"
    sprefix, scommit = _source_release(store, tmp_path)
    phys = next(o for o in scommit["objects"] if o["key"].endswith(".bin"))
    _publish(store, root, tmp_path, refs=[ReleaseReference("scientific/shared.bin", sprefix, phys["key"], phys["sha256"], phys["size"])])
    target = tmp_path / "bucket" / Path(*(sprefix + "_COMMIT.json").split("/"))
    os.chmod(target, 0o666)
    target.unlink()  # yalnız test: hedef işaretin yokluğu (uygulamada silme yolu yoktur)
    with pytest.raises(D.DerivedError) as e:
        D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/shared.bin")
    assert e.value.code == "derived_reference_broken"
    assert inspect_release(store, release_prefix(DS, "1.0.0")).status == "CORRUPT"


def test_read_api_exposes_no_storage_keys(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from thermalis.app import create_app
    from thermalis.settings import CacheSettings, Settings, save_settings

    store, root = LocalBackend(tmp_path / "bucket"), tmp_path / "root"
    _publish(store, root, tmp_path)
    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "config"))
    save_settings(Settings(data_root=str(root), cache=CacheSettings(cache_dir=str(tmp_path / "cache"))))
    client = TestClient(create_app(watch=False))
    rel = client.get("/api/data/v1/derived").json()["releases"]
    assert [(r["dataset_id"], r["status"], r["authorized_input"]) for r in rel] == [(DS, "authorized_current", True)]
    d = client.get("/api/data/v1/derived/release", params={"id": DS, "version": "1.0.0"})
    assert d.status_code == 200 and d.json()["gates"][0]["id"] == "G1" and "lineage" in d.json()
    assert "derived/" not in d.text and "referenced_prefixes" not in d.text
    assert client.get("/api/data/v1/derived/release", params={"id": DS, "version": "9.9.9"}).status_code == 404
    assert client.get("/api/data/v1/derived/release", params={"id": "../x", "version": "1.0.0"}).status_code == 404
    # doğrulanamayan yansı: depolama yolu olmadan, ayırt edilebilir güvenli kimlikle listelenir
    p = D.mirror_folder(root, DS, "1.0.0") / "records" / "gates" / "G1.csv"
    os.chmod(p, 0o666)
    p.write_bytes(CELLS + b"SCENE_A,1,1,0\n")
    resp = client.get("/api/data/v1/derived")
    assert resp.json()["releases"] == [{"problem": "derived_mirror_tampered", "release_ref": f"{DS}@1.0.0"}]
    assert "derived/" not in resp.text


@pytest.mark.parametrize("commit", [
    None, "x", [], {}, {"dataset_id": DS}, {"dataset_id": DS, "version": 1},
    {"dataset_id": "derived/SYN_CP01/TESTKENT/1.0.0", "version": "1.0.0"},
    {"dataset_id": "THERMALIS_DERIVED/../TESTKENT", "version": "1.0.0"},
    {"dataset_id": SRC, "version": "1.0.0"},
    {"dataset_id": DS, "version": "../../etc"},
    {"dataset_id": DS, "version": "1.0.0/payload"},
    {"dataset_id": DS, "version": ""},
])
def test_problem_ref_rejects_malformed_marker(commit) -> None:
    # doğrulanamayan işaretten keyfi metin (depolama yolu dahil) API'ye sızmaz
    assert D._problem_ref(commit) is None


def test_problem_ref_accepts_canonical_identity() -> None:
    assert D._problem_ref({"dataset_id": DS, "version": "1.0.0"}) == f"{DS}@1.0.0"

DS2 = "THERMALIS_DERIVED/SYN_CP02/TESTKENT"


def _grant(store, root: Path, ds: str, ops: list[str]) -> dict:
    """Sentetik operatör yetkisi; paylaşılan deftere itilir (yalnız yerel yetki karar için yetkili değildir)."""
    body = grants.build_grant(granted_by="owner", attestation="synthetic", attestation_date="2026-12-09",
                              operations=ops, destinations=[{"provider": PROV, "bucket": BUCKET}],
                              datasets=[{"dataset_id": ds, "version": "1.0.0"}])
    grants.save(root, body)
    ledger.push_pending(store, root)
    return body


def _revoke(store, root: Path, grant: dict, *, push: bool = True) -> None:
    grants.save(root, grants.build_revocation(grant["id"], revoked_by="owner", reason="synthetic revocation"))
    if push:
        ledger.push_pending(store, root)


def test_reference_requires_target_authorization_and_grant_revocation_is_fresh(store, tmp_path: Path) -> None:
    root, cache = tmp_path / "root", _cache(tmp_path)
    sprefix, scommit = _source_release(store, tmp_path, access="RESTRICTED")
    phys = next(o for o in scommit["objects"] if o["key"].endswith(".bin"))
    ref = [ReleaseReference("scientific/shared.bin", sprefix, phys["key"], phys["sha256"], phys["size"])]
    g_ds = _grant(store, root, DS, ["cloud_storage", "scientific_analysis_internal"])
    with pytest.raises(D.DerivedError) as e:  # türetilmiş sürüm yetkisi, kaynak hedefin yetkisinin yerine geçmez
        _publish(store, root, tmp_path, access_class="RESTRICTED", refs=ref)
    assert e.value.code == "derived_reference_access_denied"
    g_src = _grant(store, root, SRC, ["scientific_analysis_internal"])
    _publish(store, root, tmp_path, access_class="RESTRICTED", refs=ref)
    # ikinci iş istasyonu: eşitlendikten sonra okuyabilir
    other = tmp_path / "other"
    ledger.pull(store, other)
    D.sync(store, other, provider=PROV, bucket=BUCKET)
    read = lambda r, rel, p="analysis_input": D.materialize(r, store, cache, DS, "1.0.0", rel, purpose=p)
    assert read(other, "scientific/shared.bin", "archive")["path"] and read(other, "archive_figures/m1/en.png")["path"]
    # A, kaynak hedefin yetkisini geri alır ve iter → B eşitlemeden başvurulan üyeyi (arşiv dahil) okuyamaz
    _revoke(store, root, g_src)
    for p in ("archive", "analysis_input"):
        with pytest.raises(D.DerivedError) as e:
            read(other, "scientific/shared.bin", p)
        assert e.value.code == "derived_reference_access_denied"
    assert read(other, "archive_figures/m1/en.png")["path"]  # kendi üyesi hâlâ yetkili
    # B'de yerel, henüz itilmemiş geri alma kısıtlayıcıdır ve uygulanır
    _revoke(store, other, g_ds, push=False)
    with pytest.raises(D.DerivedError) as e:
        read(other, "archive_figures/m1/en.png")
    assert e.value.code == "derived_access_denied"
    # A tarafında da (paylaşılan deftere itilince) kendi kısıtlı üyesi reddedilir
    _revoke(store, root, g_ds)
    with pytest.raises(D.DerivedError) as e:
        read(root, "archive_figures/m1/en.png", "archive")
    assert e.value.code == "derived_access_denied"
    # yetki akışı doğrulanamıyorsa (biçimsiz listelenmiş girdi) karar verilmez
    store.put_bytes("state/ledger/authorizations/grant-bogus.json", b'{"schema": "x"}\n', create_only=True, operation_id="t-bad")
    with pytest.raises(D.DerivedError) as e:
        read(root, "archive_figures/m1/en.png", "archive")
    assert e.value.code == "derived_authorization_unverifiable"


def _push_grant_body(store, root: Path, body: dict) -> dict:
    body = {k: v for k, v in body.items() if k != "id"}
    body["id"] = "grant-" + ledger.content_id(body)
    grants.save(root, body)
    ledger.push_pending(store, root)
    return body


def test_manifest_bound_grant_never_authorizes_derived_decisions(store, tmp_path: Path) -> None:
    root, cache = tmp_path / "root", _cache(tmp_path)
    bound = lambda sha: grants.build_grant(granted_by="owner", attestation="synthetic", attestation_date="2026-12-09",
                                           operations=["cloud_storage", "scientific_analysis_internal"],
                                           destinations=[{"provider": PROV, "bucket": BUCKET}],
                                           datasets=[{"dataset_id": DS, "version": "1.0.0", "manifest_sha256": sha}])
    _push_grant_body(store, root, bound("a" * 64))
    # türetilmiş sürümde doğrulanmış bildirim özeti yok → bağlı kapsam bağlanamaz → yayın kapalı-başarısız
    with pytest.raises(PublicationNotAuthorized):
        _publish(store, root, tmp_path, access_class="RESTRICTED")
    auth = D.Authority(store, root)
    assert auth.grant(dataset_id=DS, version="1.0.0", operation="cloud_storage", provider=PROV, bucket=BUCKET) is None
    # kaynak davranışı değişmedi: özet verilmeyen kaynak araması bağlı kapsamı eşleştirmeye devam eder
    assert grants.find(root, dataset_id=DS, version="1.0.0", operation="cloud_storage", provider=PROV, bucket=BUCKET) is not None
    # türetilmiş katı mod: eksik veya uyuşmayan özet eşleşmez, eşleşen özet eşleşir
    entries = ledger.entries(root, "authorizations")
    strict = lambda sha: grants.find(root, dataset_id=DS, version="1.0.0", operation="cloud_storage", provider=PROV,
                                     bucket=BUCKET, manifest_sha256=sha, entries=entries, require_manifest_binding=True)
    assert strict(None) is None and strict("b" * 64) is None and strict("a" * 64) is not None
    # bağsız dataset/version yetkisi çalışmaya devam eder (yayın + okuma)
    _grant(store, root, DS, ["cloud_storage", "scientific_analysis_internal"])
    _publish(store, root, tmp_path, access_class="RESTRICTED")
    assert D.materialize(root, store, cache, DS, "1.0.0", "archive_figures/m1/en.png", purpose="archive")["path"]


def test_well_formed_content_id_valid_but_malformed_grant_confers_no_authority(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    good = grants.build_grant(granted_by="owner", attestation="synthetic", attestation_date="2026-12-09",
                              operations=["cloud_storage"], destinations=[{"provider": PROV, "bucket": BUCKET}],
                              datasets=[{"dataset_id": DS, "version": "1.0.0"}])
    assert grants.is_well_formed(good)
    malformed = [{**good, "operations": "cloud_storage"},                       # liste değil (alt dizgi eşleşmesi)
                 {**good, "destinations": [{"provider": PROV}]},                 # kova yok
                 {**good, "datasets": [{"dataset_id": DS, "version": "1.0.0", "manifest_sha256": 7}]},
                 {**good, "evidence_type": "rumour"},
                 {**good, "granted_by": ""}]
    for i, bad in enumerate(malformed):
        r = tmp_path / f"r{i}"
        s = LocalBackend(tmp_path / f"b{i}") if isinstance(store, LocalBackend) else make_s3_backend(tmp_path / f"s{i}")[0]
        body = _push_grant_body(s, r, bad)
        assert not grants.is_well_formed(body) and body["id"] == "grant-" + ledger.content_id({k: v for k, v in body.items() if k != "id"})
        with pytest.raises(D.DerivedError) as e:  # içerik kimliği geçerli ama biçimsiz → yetki akışı doğrulanamaz
            D.Authority(s, r).grant(dataset_id=DS, version="1.0.0", operation="cloud_storage", provider=PROV, bucket=BUCKET)
        assert e.value.code == "derived_authorization_unverifiable"
        with pytest.raises((D.DerivedError, PublicationNotAuthorized)):
            _publish(s, r, tmp_path, access_class="RESTRICTED")
    assert not grants.is_well_formed({"schema": grants.REVOKE_SCHEMA, "id": "revoke-x", "grant_id": 5,
                                      "revoked_by": "owner", "reason": "x", "revoked_at": "2026-12-09T00:00:00Z"})


def test_status_decisions_use_verified_shared_entries(store, tmp_path: Path) -> None:
    a_root, b_root, cache = tmp_path / "a", tmp_path / "b", _cache(tmp_path)
    a = _publish(store, a_root, tmp_path)
    ca = read_commit(store, a["release_prefix"])
    free = next(o for o in ca["objects"] if o["key"].endswith("payload/archive_figures/m1/en.png"))
    _publish(store, a_root, tmp_path, ds=DS2, op="b", files=[_file(tmp_path, "archive_figures/x.png", b"x")],
             refs=[ReleaseReference("archive_figures/m1/en.png", a["release_prefix"], free["key"], free["sha256"], free["size"])])
    ledger.pull(store, b_root)
    D.sync(store, b_root, provider=PROV, bucket=BUCKET)
    own = lambda: D.materialize(b_root, store, cache, DS, "1.0.0", "archive_figures/m1/en.png")
    via_ref = lambda: D.materialize(b_root, store, cache, DS2, "1.0.0", "archive_figures/m1/en.png")
    assert own()["authorized_input"] and via_ref()["authorized_input"]
    rev = D.mark_status(a_root, ca, "revoked", decided_by="owner", reason="synthetic revocation")
    ledger.push_pending(store, a_root)
    for fn, code in ((own, "derived_not_authorized"), (via_ref, "derived_reference_target_not_authorized")):
        with pytest.raises(D.DerivedError) as e:
            fn()
        assert e.value.code == code
    # B'nin yerel iptal kopyası bozulur (kabul satırı sağlam) → paylaşılan girdi yine uygulanır ve kopya onarılır
    local = ledger.ledger_dir(b_root, "derived_status") / f"{rev}.json"
    assert local.is_file()
    local.write_text('{"schema": "corrupted"}', encoding="utf-8")
    for fn, code in ((own, "derived_not_authorized"), (via_ref, "derived_reference_target_not_authorized")):
        with pytest.raises(D.DerivedError) as e:
            fn()
        assert e.value.code == code
    assert json.loads(local.read_text(encoding="utf-8"))["status"] == "revoked"
    local.unlink()  # yerel kopya tamamen kaybolsa da sonuç değişmez
    with pytest.raises(D.DerivedError) as e:
        own()
    assert e.value.code == "derived_not_authorized"
    # paylaşılan defterde biçimsiz (geçerli JSON, yanlış şema/kimlik) durum girdisi → karar verilmez
    store.put_bytes("state/ledger/derived_status/ds-bogus.json", b'{"schema": "x"}\n', create_only=True, operation_id="t-bad")
    with pytest.raises(D.DerivedError) as e:
        via_ref()
    assert e.value.code == "derived_status_unverifiable"


def test_local_only_acceptance_row_never_authorizes(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    recs = _records("1.0.0")
    publish_release(store, dataset_id=DS, version="1.0.0", access_class="SYNTHETIC", files=[_file(tmp_path, "archive_figures/a.png", b"a")],
                    records=recs, operation_id="op-1", policy=PublicationPolicy(True))
    c = read_commit(store, release_prefix(DS, "1.0.0"))
    D.sync(store, root, provider=PROV, bucket=BUCKET, full=True)  # yansı var, paylaşılan defterde kabul yok
    eid, body = D.status_entry(c, "authorized_current", {"synthetic": "local only"})
    ledger.record_local(root, "derived_status", eid, body, pending=False)
    for pending in (False, True):
        if pending:
            pdir = ledger.pending_dir(root, "derived_status")  # bekleyen izin verici satır da yetkili değil
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{eid}.json").write_text(json.dumps(body), encoding="utf-8")
        with pytest.raises(D.DerivedError) as e:
            D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", "archive_figures/a.png")
        assert (e.value.code, e.value.detail) == ("derived_not_authorized", "unverified")

def test_reference_cannot_strip_target_gates(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    a = _publish(store, root, tmp_path)
    ca = read_commit(store, a["release_prefix"])
    obj = lambda rel: next(o for o in ca["objects"] if o["key"] == a["release_prefix"] + "payload/" + rel)
    gated, free = obj("scientific/lst/SCENE_A.tif"), obj("archive_figures/m1/en.png")
    own = [_file(tmp_path, "archive_figures/x.png", b"x")]
    for i, (o, rel) in enumerate([(gated, "scientific/raw/a.tif"), (obj("scientific/evidence/crs.json"), "records/crs.json")]):
        with pytest.raises(D.DerivedError) as e:  # yeniden adlandırma kapıyı atlatamaz
            _publish(store, root, tmp_path, ds=DS2, op=f"g{i}", files=own,
                     refs=[ReleaseReference(rel, a["release_prefix"], o["key"], o["sha256"], o["size"])])
        assert e.value.code == "derived_reference_target_gated"
    out = _publish(store, root, tmp_path, ds=DS2, op="ok", files=own,
                   refs=[ReleaseReference("archive_figures/m1/en.png", a["release_prefix"], free["key"], free["sha256"], free["size"])])
    assert D.materialize(root, store, _cache(tmp_path), DS2, "1.0.0", "archive_figures/m1/en.png")["authorized_input"]
    assert read_commit(store, release_prefix(DS2, "1.0.0"))["references"][0]["target_key"] == free["key"]  # zincir yok: fiziksel hedef
    assert out["release_id"]

def test_cache_tamper_never_served(store, tmp_path: Path) -> None:
    root, cache = tmp_path / "root", _cache(tmp_path)
    _publish(store, root, tmp_path)
    first = Path(D.materialize(root, store, cache, DS, "1.0.0", "archive_figures/m1/en.png")["path"])
    good = first.read_bytes()
    os.chmod(first, 0o666)
    first.write_bytes(bytes(b ^ 1 for b in good))  # aynı boyut, farklı içerik (yalnız boyut denetimi bunu kaçırır)
    try:
        again = Path(D.materialize(root, store, cache, DS, "1.0.0", "archive_figures/m1/en.png")["path"])
        assert again.read_bytes() == good
    except D.DerivedError as exc:
        assert exc.code == "derived_cache_integrity_failed"


def test_out_of_order_publication_supersedes_older(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    _publish(store, root, tmp_path, version="2.0.0", op="new")
    _publish(store, root, tmp_path, version="1.0.0", op="backfill")
    assert D.describe(root, DS, "2.0.0")["status"] == "authorized_current"
    assert D.describe(root, DS, "1.0.0")["status"] == "superseded"


def test_raster_internal_mask_preserved(store, tmp_path: Path) -> None:
    from osgeo import gdal

    root = tmp_path / "root"
    p = tmp_path / "src" / "scientific/lst/SCENE_C.tif"
    p.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(p), 4, 3, 1, gdal.GDT_Float32)
    ds.GetRasterBand(1).WriteArray(np.ones((3, 4), dtype=np.float32))
    ds.CreateMaskBand(gdal.GMF_PER_DATASET)
    m = np.full((3, 4), 255, dtype=np.uint8)
    m[1, 2] = 0
    ds.GetRasterBand(1).GetMaskBand().WriteArray(m)
    ds = None
    for side in p.parent.glob("SCENE_C.tif.msk"):
        pytest.skip("GDAL wrote an external mask; internal-mask case not exercised")
    data = p.read_bytes()
    _publish(store, root, tmp_path, files=[ReleaseFile("scientific/lst/SCENE_C.tif", p, hashlib.sha256(data).hexdigest(), len(data))])
    arr, meta = D.read_raster(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_C.tif")
    assert arr.mask[1, 2] and int(arr.mask.sum()) == 1 and meta["gates_applied"] == [{"id": "G1", "cells": 0}]

def test_reference_target_status_policy_at_consumption(store, tmp_path: Path) -> None:
    root, cache = tmp_path / "root", _cache(tmp_path)
    a = _publish(store, root, tmp_path)
    ca = read_commit(store, a["release_prefix"])
    free = next(o for o in ca["objects"] if o["key"].endswith("payload/archive_figures/m1/en.png"))
    ref = ReleaseReference("archive_figures/m1/en.png", a["release_prefix"], free["key"], free["sha256"], free["size"])
    own = [_file(tmp_path, "archive_figures/x.png", b"x")]
    _publish(store, root, tmp_path, ds=DS2, op="b", files=own, refs=[ref])
    read = lambda purpose="analysis_input": D.materialize(root, store, cache, DS2, "1.0.0", "archive_figures/m1/en.png", purpose=purpose)
    assert read()["reference_target_status"] == "authorized_current"
    _publish(store, root, tmp_path, version="1.1.0", op="a2")  # hedef yerini aldı: aynı içeriğin meşru yeniden kullanımı sürer
    assert D.describe(root, DS, "1.0.0")["status"] == "superseded" and read()["reference_target_status"] == "superseded"
    D.mark_status(root, ca, "stale", decided_by="owner", reason="synthetic stale decision")  # yayından SONRA değişen durum
    with pytest.raises(D.DerivedError) as e:
        read()
    assert e.value.code == "derived_reference_target_not_authorized"
    arch = read("archive")
    assert arch["reference_target_status"] == "stale" and arch["authorized_input"] is False
    with pytest.raises(D.DerivedError) as e:  # bayat hedefe yeni başvuru yayımlanamaz
        _publish(store, root, tmp_path, ds=DS2, version="2.0.0", op="b2", files=own, refs=[ref])
    assert e.value.code == "derived_reference_target_not_authorized"
    D.mark_status(root, ca, "revoked", decided_by="owner", reason="synthetic revocation")
    for purpose in ("analysis_input", "archive"):
        with pytest.raises(D.DerivedError) as e:
            read(purpose)
        assert e.value.code == "derived_reference_target_not_authorized"


def test_gated_multiband_raster_refused(store, tmp_path: Path) -> None:
    from osgeo import gdal

    root = tmp_path / "root"
    p = tmp_path / "src" / "scientific/lst/SCENE_A.tif"
    p.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(p), 4, 3, 2, gdal.GDT_Float32)
    for i in (1, 2):
        ds.GetRasterBand(i).WriteArray(np.full((3, 4), float(i), dtype=np.float32))
    ds = None
    data = p.read_bytes()
    _publish(store, root, tmp_path, files=[ReleaseFile("scientific/lst/SCENE_A.tif", p, hashlib.sha256(data).hexdigest(), len(data))])
    for band in (1, 2):
        with pytest.raises(D.DerivedError) as e:
            D.read_raster(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_A.tif", band=band)
        assert e.value.code == "derived_gate_unsupported_raster_layout"


def test_gated_single_band_rejects_other_band(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    _publish(store, root, tmp_path)
    with pytest.raises(D.DerivedError) as e:
        D.read_raster(root, store, _cache(tmp_path), DS, "1.0.0", "scientific/lst/SCENE_A.tif", band=2)
    assert e.value.code == "derived_gate_unsupported_raster_layout"

def test_unaccepted_version_never_becomes_reference_eligible(store, tmp_path: Path) -> None:
    root = tmp_path / "root"
    _publish(store, root, tmp_path, version="1.0.0", op="v1", records=_records("1.0.0", state="technically_validated"))
    _publish(store, root, tmp_path, version="2.0.0", op="v2")
    assert D.describe(root, DS, "1.0.0")["status"] == "historical"
    c1 = read_commit(store, release_prefix(DS, "1.0.0"))
    eid, body = D.status_entry(c1, "superseded", {"synthetic": "pre-fix supersession row"})  # eski davranış kalıntısı
    ledger.record_local(root, "derived_status", eid, body)
    assert D.describe(root, DS, "1.0.0")["status"] == "historical"
    free = next(o for o in c1["objects"] if o["key"].endswith("payload/archive_figures/m1/en.png"))
    with pytest.raises(D.DerivedError) as e:
        _publish(store, root, tmp_path, ds=DS2, op="b", files=[_file(tmp_path, "archive_figures/x.png", b"x")],
                 refs=[ReleaseReference("archive_figures/m1/en.png", release_prefix(DS, "1.0.0"), free["key"], free["sha256"], free["size"])])
    assert e.value.code == "derived_reference_target_not_authorized"


class _ListFails:
    """Paylaşılan defter okunamıyor (ağ/yetki hatası benzetimi); diğer işlemler asıl depoya gider."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def list(self, *args, **kwargs):
        from thermalis.objectstore.errors import StorageError

        raise StorageError("synthetic_unavailable")


def test_status_freshness_across_workstations_and_failure(store, tmp_path: Path) -> None:
    a_root, b_root, cache = tmp_path / "a", tmp_path / "b", _cache(tmp_path)
    a = _publish(store, a_root, tmp_path)
    ca = read_commit(store, a["release_prefix"])
    free = next(o for o in ca["objects"] if o["key"].endswith("payload/archive_figures/m1/en.png"))
    _publish(store, a_root, tmp_path, ds=DS2, op="b", files=[_file(tmp_path, "archive_figures/x.png", b"x")],
             refs=[ReleaseReference("archive_figures/m1/en.png", a["release_prefix"], free["key"], free["sha256"], free["size"])])
    ledger.pull(store, b_root)
    D.sync(store, b_root, provider=PROV, bucket=BUCKET)
    own = lambda r, s=store, p="analysis_input": D.materialize(r, s, cache, DS, "1.0.0", "archive_figures/m1/en.png", purpose=p)
    via_ref = lambda r, s=store: D.materialize(r, s, cache, DS2, "1.0.0", "archive_figures/m1/en.png")
    assert own(b_root)["authorized_input"] and via_ref(b_root)["reference_target_status"] == "authorized_current"
    # durum doğrulanamıyorsa (paylaşılan defter okunamıyor) yerel 'yetkili' kayıt yeterli değildir
    for fn in (lambda: own(b_root, _ListFails(store)), lambda: via_ref(b_root, _ListFails(store))):
        with pytest.raises(D.DerivedError) as e:
            fn()
        assert e.value.code == "derived_status_unverifiable"
    # A istasyonu iptal kaydını paylaşılan deftere iter; B eşitleme yapmadan okur → reddedilir
    D.mark_status(a_root, ca, "revoked", decided_by="owner", reason="synthetic revocation")
    assert ledger.push_pending(store, a_root)["pushed"] >= 1
    for fn, code in ((lambda: own(b_root), "derived_not_authorized"), (lambda: own(b_root, store, "archive"), "derived_not_authorized"),
                     (via_ref_b := (lambda: via_ref(b_root)), "derived_reference_target_not_authorized")):
        with pytest.raises(D.DerivedError) as e:
            fn()
        assert e.value.code == code
    # yerel, henüz itilmemiş kısıtlayıcı karar taze çekmeyle silinmez
    c_root = tmp_path / "c"
    ledger.pull(store, c_root)
    D.sync(store, c_root, provider=PROV, bucket=BUCKET)
    c2 = read_commit(store, release_prefix(DS2, "1.0.0"))
    D.mark_status(c_root, c2, "stale", decided_by="owner", reason="local pending decision")
    with pytest.raises(D.DerivedError) as e:
        D.materialize(c_root, store, cache, DS2, "1.0.0", "archive_figures/x.png")
    assert e.value.code == "derived_not_authorized"


def test_presentation_only_release_is_current_for_display_not_analysis(store, tmp_path: Path):
    root = tmp_path / "root"
    rel = "archive_figures/m1/en.png"
    records = _records("1.0.0", gates=[{"id": "DISPLAY_ONLY", "enforcement": "not_authorized_input",
                                       "applies_to": ["archive_figures/*"]}])
    doc = json.loads(records["derived.json"]); doc["scope"] = "presentation_only"
    records["derived.json"] = json.dumps(doc).encode("utf8")
    _publish(store, root, tmp_path, files=[_file(tmp_path, rel, b"presentation")], records=records)
    d = D.describe(root, DS, "1.0.0")
    assert d["status"] == "authorized_current" and d["scope"] == "presentation_only"
    assert d["authorized_input"] is False
    with pytest.raises(D.DerivedError, match="derived_input_not_authorized_by_gate"):
        D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", rel)
    a = D.materialize(root, store, _cache(tmp_path), DS, "1.0.0", rel, purpose="archive")
    assert not a["authorized_input"]
