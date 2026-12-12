"""P2 — ANALYSIS → DATA türetilmiş sürüm entegrasyonu: CP01-D7, kabul kaydından değişmez paket planı, kapılar (G1 hücre
kapısı, bayat CP00.crs_registry), ``accepted_product`` tek çözücü (yerel + türetilmiş sürüm) ve ``publications[]``.
Yalnız sentetik veri (yerel ve S3 benzeri arka uç)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from s3fake import make_s3_backend
from thermalis.analysis import derived_package as P
from thermalis.analysis.accepted import AcceptedRegistry, RegistryError
from thermalis.analysis.heat import cp01 as C1
from thermalis.analysis.heat import lifecycle as LC
from thermalis.analysis.heat.contracts import fingerprint
from thermalis.cloud import derived as D
from thermalis.objectstore.cache import ObjectCache
from thermalis.objectstore.local import LocalBackend

CITY, RUN, PRES = "testkent", "cp01-20261208T131212Z-abcdef", "pres-0123456789abcdef"
CP00_RUN = "cp00-20261203T061724Z-abcdef"
PROV, BUCKET = "r2", "synthetic-bucket"
D4_SHA_BOUND_IN_PRESENTATION = "d2598e6e8c7c1296ff1d5cdff7c1ba830bed53af0ba484d37537e21a2932537a"


@pytest.fixture(autouse=True)
def _no_city_resources(monkeypatch):
    # sentetik şehir için git'te karar kaydı/hücre kararı yok
    monkeypatch.setattr(P, "DECISION_RECORDS", {})
    monkeypatch.setattr(P, "CELL_DECISIONS", {})


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path: Path):
    if request.param == "local":
        return LocalBackend(tmp_path / "bucket")
    return make_s3_backend(tmp_path)[0]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _w(path: Path, data: bytes) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"bytes": len(data), "sha256": _sha(data)}


def _tif(path: Path) -> dict:
    from osgeo import gdal

    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(path), 4, 3, 1, gdal.GDT_Float32)
    ds.GetRasterBand(1).WriteArray(np.arange(12, dtype=np.float32).reshape(3, 4) - 2)
    ds = None
    data = path.read_bytes()
    return {"bytes": len(data), "sha256": _sha(data)}


def _manifest(folder: Path, rels: dict[str, dict], **extra) -> str:
    raw = json.dumps({"schema": "synthetic", "files": [{"path": k, **v} for k, v in sorted(rels.items())], **extra},
                     sort_keys=True).encode("utf-8")
    return _w(folder / "manifest.json", raw)["sha256"]


G1_CSV = b"product_id,row,col,lst_degC\nPROD_A,0,0,-2.0000\nPROD_A,0,1,-1.0000\n"


def _cp01(root: Path, *, gate_total: int = 2, referenced: bool = False, accept: bool = True, run_id: str = RUN) -> dict:
    base = root / "HEAT" / CITY / "CP01"
    run = base / "runs" / run_id
    access = {"classification": "SYNTHETIC"}
    rels = {"lst_scene/PROD_A.tif": _tif(run / "lst_scene" / "PROD_A.tif"),
            "coverage/summary.json": _w(run / "coverage" / "summary.json", b"{}\n"),
            "evidence/results.json": _w(run / "evidence" / "results.json", json.dumps(
                {"records": [{"result_id": "HEAT:testkent:CP01:scene_lst:x", "derived_access": access}]}).encode())}
    msha = _manifest(run, rels, derived_access=access)
    pres = base / "presentations" / run_id / PRES
    pfiles = {"maps/a.png": _w(pres / "maps" / "a.png", b"png")}
    psha = _manifest(pres, pfiles, referenced_files=[{"path": "x"}] if referenced else [])
    gate_csv = _w(base / "closure" / "g1.csv", G1_CSV)
    acc = {"schema": "synthetic-acceptance", "status": "OWNER_ACCEPTED_WITH_CONDITIONS",
           "accepted_run": {"code_commit": "0" * 40},
           "presentation": {"presentation_id": PRES, "manifest_sha256": psha},
           "downstream_gate": {"id": "CP01-G1", "rule": "synthetic suspect cells", "cells_total": gate_total,
                               "per_product": {"PROD_A": 2}, "grid_id": "grid:synthetic",
                               "cells_file": {"path": f"HEAT/{CITY}/CP01/closure/g1.csv", "sha256": gate_csv["sha256"]}}}
    acc_sha = _w(base / "closure" / "acc.json", json.dumps(acc, sort_keys=True).encode())["sha256"]
    reg = AcceptedRegistry(root, "HEAT", CITY)
    e = reg.register(checkpoint="CP01", run_id=run_id, run_dir=f"HEAT/{CITY}/CP01/runs/{run_id}", manifest_sha256=msha,
                     implementation_version="impl", method_sha256="m" * 64, implementation={"v": "2"},
                     computation_fingerprints=["fp"], inputs=[{"dataset_id": "THERMALIS_DATA/SYN", "dataset_version": "1"}],
                     limitations=["synthetic"], basis={}, production_mode="production",
                     origin={"kind": "run", "presentation_id": PRES})
    reg.technically_validate(e["entry_id"], passed=True, evidence={})
    ref = f"HEAT/{CITY}/CP01/closure/acc.json#sha256={acc_sha}"
    if accept:
        _accept(root, e["entry_id"], ref)
    return {"run": run, "entry_id": e["entry_id"], "decision_ref": ref}


def _accept(root: Path, entry_id: str, ref: str) -> None:
    AcceptedRegistry(root, "HEAT", CITY).owner_decide(entry_id, decision="accept_with_limitations", decided_by="owner",
                                                      channel="test", decision_ref=ref, limitations=["synthetic"])


def _cp00(root: Path) -> dict:
    run = root / "HEAT" / CITY / "CP00" / "runs" / CP00_RUN
    rels = {"evidence/crs_registry.json": _w(run / "evidence" / "crs_registry.json", b"{\"crs\": 1}\n"),
            "grid_registry.json": _w(run / "grid_registry.json", b"{}\n"),
            "evidence/results.json": _w(run / "evidence" / "results.json", json.dumps(
                {"records": [{"result_id": "HEAT:testkent:CP00:grids:x", "derived_access": {"classification": "SYNTHETIC"}}]}).encode())}
    msha = _manifest(run, rels)
    closure = _w(root / "HEAT" / CITY / "CP00" / "closure" / "c.json", b"{\"status\": \"OWNER_ACCEPTED_WITH_CONDITIONS\"}\n")
    reg = AcceptedRegistry(root, "HEAT", CITY)
    e = reg.register(checkpoint="CP00", run_id=CP00_RUN, run_dir=f"HEAT/{CITY}/CP00/runs/{CP00_RUN}", manifest_sha256=msha,
                     implementation_version="impl", method_sha256=None, implementation=None, computation_fingerprints=[],
                     inputs=[], limitations=["synthetic"], basis={}, production_mode=None, state="historical")
    reg.import_closure_acceptance(e["entry_id"], closure_path=f"HEAT/{CITY}/CP00/closure/c.json",
                                  closure_sha256=closure["sha256"], status="OWNER_ACCEPTED_WITH_CONDITIONS",
                                  decided_by="owner", decided_at="2026-12-03", limitations=["synthetic"])
    return {"run": run, "entry_id": e["entry_id"]}


# ---- CP01-D7 -----------------------------------------------------------------------------------------------------
def test_cp01_d7_confirms_fixed_range_and_d4_is_untouched() -> None:
    dec = C1.load_cp01_decisions("istanbul")
    d4, d7 = dec["decisions"]["CP01-D4"], dec["decisions"]["CP01-D7"]
    # D4 bayt-eş anlamda değişmedi: sunum kimliğine bağlı özet (pres-bd504…) aynı → yeniden çizim yok
    assert fingerprint(d4) == D4_SHA_BOUND_IN_PRESENTATION and d4["range_degC"] == [15, 55]
    assert d7["status"] == "ACCEPTED" and d7["range_degC"] == [15, 55]
    # D7 hiçbir ürünün bayatlık temeline bağlanmaz
    impl = json.loads((Path(C1.__file__).parent / "resources" / "checkpoint_implementations.json").read_text(encoding="utf-8"))
    assert not any("CP01-D7" in d for p in impl["implementations"]["CP01"]["products"].values() for d in p["decisions"])
    ok = {"status": "APPROVED_RANGE_CONFIRMED", "approved_range_degC": [15.0, 55.0]}
    req = {"status": "REQUIRES_OWNER_APPROVAL", "approved_range_degC": [15.0, 55.0]}
    other = {"status": "REQUIRES_OWNER_APPROVAL", "approved_range_degC": [20.0, 55.0]}
    no_d7 = {"decisions": {k: v for k, v in dec["decisions"].items() if k != "CP01-D7"}}
    pending_d7 = {"decisions": {**dec["decisions"], "CP01-D7": {**d7, "status": "PROPOSED"}}}
    assert LC.normalization_confirmed(ok, dec) and LC.normalization_confirmed(ok, no_d7)           # 1: kural = onaylı
    assert LC.normalization_confirmed(req, dec)                                                     # 2: D7 sabit aralık
    assert not LC.normalization_confirmed(other, dec)                                               # 3: farklı aralık
    assert not LC.normalization_confirmed(req, no_d7) and not LC.normalization_confirmed(req, pending_d7)
    assert not LC.normalization_confirmed({"status": "UNKNOWN", "approved_range_degC": [15, 55]}, dec)
    summary = {"implementation_acceptance": "TECHNICAL_PASS", "production_mode": "production"}
    tv = LC.technical_validation(summary, {"maps_valid": True, "normalization": req}, dec)
    assert tv["passed"] and tv["checks"]["normalization_confirmed"]
    assert not LC.technical_validation(summary, {"maps_valid": True, "normalization": req})["passed"]


# ---- paket planı ----------------------------------------------------------------------------------------------
def test_plan_from_acceptance_is_deterministic_gated_and_create_only(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    _cp01(root)
    p = P.plan(root, CITY, "CP01")
    assert (p["dataset_id"], p["version"], p["access_class"]) == ("THERMALIS_DERIVED/HEAT_CP01/TESTKENT", "1.0.0", "SYNTHETIC")
    assert p["inventory"]["scientific"]["files"] == 4 and p["inventory"]["archive_figures"]["files"] == 2
    assert [f["relpath"] for f in p["files"]][:2] == [f"archive_figures/{PRES}/manifest.json", f"archive_figures/{PRES}/maps/a.png"]
    g = next(x for x in p["gates"] if x["id"] == "CP01-G1")
    assert g["enforcement"] == "exclude_cells" and g["applies_to"] == ["scientific/lst_scene/*.tif"] and g["cells_total"] == 2
    assert p["records"]["gates/CP01-G1.csv"]["sha256"] == _sha(G1_CSV) and "acceptance.json" in p["records"]
    derived = json.loads(p["_records"]["derived.json"])
    assert derived["acceptance"]["ordinal"] == "a1" and derived["acceptance"]["state"] == "accepted_with_limitations" and derived["identities"]["presentation_ids"] == [PRES]
    assert P.plan(root, CITY, "CP01")["plan_sha256"] == p["plan_sha256"]  # deterministik
    path = P.write_plan(root, p)
    assert P.write_plan(root, p) == path  # aynı içerik → idempotent
    forged = {**P.public_plan(p), "access_class": "PUBLIC"}
    forged["plan_sha256"] = fingerprint({k: v for k, v in forged.items() if k != "plan_sha256"})
    with pytest.raises(P.PackageError) as e:
        P.write_plan(root, forged)
    assert e.value.code == "package_plan_conflict"
    # sonradan eklenen yayın kaydı planı değiştirmez (değişmez kimlik alanları)
    AcceptedRegistry(root, "HEAT", CITY).record_publication(p["entry_id"], dataset_id=p["dataset_id"], version="1.0.0",
                                                            release_id="f" * 64, provider=PROV, bucket=BUCKET,
                                                            published_at="2026-12-12T00:00:00Z", by="owner")
    assert P.plan(root, CITY, "CP01")["plan_sha256"] == p["plan_sha256"]


@pytest.mark.parametrize("case", ["not_accepted", "manifest", "file", "gate_sha", "gate_count", "presentation_refs"])
def test_plan_fails_closed(tmp_path: Path, case: str) -> None:
    root = tmp_path / "analysis"
    s = _cp01(root, accept=case != "not_accepted", gate_total=3 if case == "gate_count" else 2,
              referenced=case == "presentation_refs")
    if case == "manifest":
        (s["run"] / "manifest.json").write_bytes(b"{}")
    if case == "file":
        (s["run"] / "coverage" / "summary.json").write_bytes(b"[]\n")
    if case == "gate_sha":
        (root / "HEAT" / CITY / "CP01" / "closure" / "g1.csv").write_bytes(G1_CSV + b"PROD_A,1,1,-3.0\n")
    with pytest.raises(P.PackageError) as e:
        P.plan(root, CITY, "CP01")
    expected = {"not_accepted": "release_not_eligible", "manifest": "release_not_eligible", "file": "release_not_eligible",
                "gate_sha": "bound_file_sha_mismatch", "gate_count": "gate_cells_count_mismatch",
                "presentation_refs": "release_not_eligible"}[case]
    assert e.value.code == expected


def test_cp00_stale_crs_registry_is_never_a_current_input(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    _cp00(root)
    p = P.plan(root, CITY, "CP00")
    g = next(x for x in p["gates"] if x["enforcement"] == "not_authorized_input")
    assert g["id"] == "STALE-CP00.crs_registry" and g["applies_to"] == ["scientific/evidence/crs_registry.json"]
    with pytest.raises(P.PackageError) as e:  # bayat ürün yerel kopyadan da analiz girdisi olamaz
        P.accepted_product(root, CITY, "CP00", "evidence/crs_registry.json")
    assert e.value.code == "derived_input_not_authorized_by_gate"
    arch = P.accepted_product(root, CITY, "CP00", "evidence/crs_registry.json", purpose="archive")
    assert arch["source"] == "local" and arch["gates_unapplied"] == ["STALE-CP00.crs_registry"]
    assert P.accepted_product(root, CITY, "CP00", "grid_registry.json")["authorized_input"]
    with pytest.raises(P.PackageError) as e:  # eşlemesi bilinmeyen bayat ürün → paket uygun değil
        P.plan(root, CITY, "CP00", stale_products=["CP00.grids"])
    assert e.value.code == "release_not_eligible"


# ---- tek çözücü: yerel ve türetilmiş sürüm ---------------------------------------------------------------------
def test_accepted_product_local_then_derived_with_same_gates(store, tmp_path: Path) -> None:
    root, data_root = tmp_path / "analysis", tmp_path / "data"
    s = _cp01(root)
    cache = ObjectCache(tmp_path / "cache", 50 * 1024 * 1024)
    lst = "lst_scene/PROD_A.tif"
    with pytest.raises(P.PackageError) as e:  # kapılı katman ham yol olarak analiz girdisi olamaz
        P.accepted_product(root, CITY, "CP01", lst)
    assert e.value.code == "derived_gate_requires_gated_reader"
    arr, meta = P.accepted_raster(root, CITY, "CP01", lst)
    assert meta["source"] == "local" and meta["gates_applied"] == [{"id": "CP01-G1", "cells": 2}]
    assert arr.mask[0, 0] and arr.mask[0, 1] and not arr.mask[2, 3]
    assert P.accepted_product(root, CITY, "CP01", "coverage/summary.json")["source"] == "local"

    p = P.plan(root, CITY, "CP01")
    files, records = P.release_inputs(root, p)
    out = D.publish(store, data_root, dataset_id=p["dataset_id"], version=p["version"], access_class=p["access_class"],
                    files=files, records=records, operation_id="p2-op", provider=PROV, bucket=BUCKET, allow_publication=True)
    # başka iş istasyonu: yerel yürütme/kabul kaydı yok → DATA türetilmiş sürümü (SHA doğrulamalı)
    other = tmp_path / "other_analysis"
    got = P.accepted_product(other, CITY, "CP01", "coverage/summary.json", data_root=data_root, store=store, cache=cache)
    assert got["source"] == "derived" and got["release_id"] == out["release_id"] and got["status"] == "authorized_current"
    assert _sha(Path(got["path"]).read_bytes()) == _sha(b"{}\n")
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(other, CITY, "CP01", lst, data_root=data_root, store=store, cache=cache)
    assert e.value.code == "derived_gate_requires_gated_reader"
    darr, dmeta = P.accepted_raster(other, CITY, "CP01", lst, data_root=data_root, store=store, cache=cache)
    assert dmeta["source"] == "derived" and dmeta["gates_applied"] == [{"id": "CP01-G1", "cells": 2}]
    assert np.array_equal(darr.mask, arr.mask) and np.array_equal(darr.data, arr.data)
    with pytest.raises(P.PackageError) as e:  # yerel veri yok ve DATA yapılandırılmamış → açık hata
        P.accepted_product(other, CITY, "CP01", "coverage/summary.json")
    assert e.value.code == "accepted_product_unavailable"
    # yerel kopya bozulursa sessizce başka kaynağa geçilmez
    (s["run"] / "coverage" / "summary.json").write_bytes(b"[]\n")
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(root, CITY, "CP01", "coverage/summary.json", data_root=data_root, store=store, cache=cache)
    assert e.value.code == "local_product_integrity_failure"


def test_version_follows_acceptance_order_not_registration_order(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    run_b = "cp01-20261209T000000Z-bbbbbb"
    a = _cp01(root, accept=False)               # A önce kaydedilir
    b = _cp01(root, accept=False, run_id=run_b)  # B sonra kaydedilir
    _accept(root, b["entry_id"], b["decision_ref"])  # ... ama B önce kabul edilir
    pb = P.plan(root, CITY, "CP01")
    assert (pb["entry_id"], pb["version"]) == (b["entry_id"], "1.0.0")
    P.write_plan(root, pb)
    _accept(root, a["entry_id"], a["decision_ref"])  # A sonra kabul edilir → B yerini alır (superseded)
    pa = P.plan(root, CITY, "CP01")
    assert (pa["entry_id"], pa["version"]) == (a["entry_id"], "2.0.0")
    assert json.loads(pa["_records"]["derived.json"])["acceptance"]["ordinal"] == "a2"
    P.write_plan(root, pa)  # çakışma yok: farklı sürüm
    reg = AcceptedRegistry(root, "HEAT", CITY)
    assert reg.entry(b["entry_id"])["state"] == "superseded"
    # yerini alma sonrası B'nin sırası kararlı
    assert P._acceptance_ordinal(root, "HEAT", CITY, reg.entry(b["entry_id"])) == 1
    assert P._acceptance_ordinal(root, "HEAT", CITY, reg.entry(a["entry_id"])) == 2


def test_fallback_is_bound_to_local_current_acceptance(store, tmp_path: Path, monkeypatch) -> None:
    import shutil

    root, data_root = tmp_path / "analysis", tmp_path / "data"
    s = _cp01(root)
    cache = ObjectCache(tmp_path / "cache", 50 * 1024 * 1024)
    p = P.plan(root, CITY, "CP01")
    files, records = P.release_inputs(root, p)
    out = D.publish(store, data_root, dataset_id=p["dataset_id"], version=p["version"], access_class=p["access_class"],
                    files=files, records=records, operation_id="p2-op", provider=PROV, bucket=BUCKET, allow_publication=True)
    kw = dict(data_root=data_root, store=store, cache=cache)
    item = "coverage/summary.json"
    # bozuk yerel manifest (yürütme klasörü var) → geri dönüş yok
    good = (s["run"] / "manifest.json").read_bytes()
    (s["run"] / "manifest.json").write_bytes(b"{}")
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(root, CITY, "CP01", item, **kw)
    assert e.value.code == "local_manifest_integrity_failure"
    (s["run"] / "manifest.json").unlink()  # klasör var, manifest yok → yine bozuk sayılır
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(root, CITY, "CP01", item, **kw)
    assert e.value.code == "local_manifest_integrity_failure"
    (s["run"] / "manifest.json").write_bytes(good)
    # yerel yürütme klasörü yok → yalnız bu kabule bağlı türetilmiş sürüm
    shutil.rmtree(s["run"])
    got = P.accepted_product(root, CITY, "CP01", item, **kw)
    assert got["source"] == "derived" and got["release_id"] == out["release_id"]
    _, meta = P.accepted_raster(root, CITY, "CP01", "lst_scene/PROD_A.tif", **kw)
    assert meta["source"] == "derived"
    # çağıranın bayatlık kısıtı türetilmiş yolda da uygulanır
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP01.coverage", ("coverage/summary.json",))
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(root, CITY, "CP01", item, stale_products=["CP01.coverage"], **kw)
    assert e.value.code == "derived_input_not_authorized_by_gate"
    # yeni yerel kabul (B), yürütmesi yerelde yok; bulutta yalnız önceki kabulün (A) sürümü → ret, A sessizce verilmez
    b = _cp01(root, accept=False, run_id="cp01-20261209T000000Z-bbbbbb")
    shutil.rmtree(b["run"])
    _accept(root, b["entry_id"], b["decision_ref"])
    for fn, it in ((P.accepted_product, item), (P.accepted_raster, "lst_scene/PROD_A.tif")):
        with pytest.raises(P.PackageError) as e:
            fn(root, CITY, "CP01", it, **kw)
        assert e.value.code == "derived_release_acceptance_mismatch"


def test_caller_and_planned_stale_restrictions_hold_on_local_path(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "analysis"
    _cp00(root)
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP00.grids", ("grid_registry.json",))
    item = "grid_registry.json"
    assert P.accepted_product(root, CITY, "CP00", item)["authorized_input"]
    with pytest.raises(P.PackageError) as e:  # çağıranın kısıtı yerel yolda
        P.accepted_product(root, CITY, "CP00", item, stale_products=["CP00.grids"])
    assert e.value.code == "derived_input_not_authorized_by_gate"
    with pytest.raises(P.PackageError) as e:
        P.accepted_raster(root, CITY, "CP00", item, stale_products=["CP00.grids"])
    assert e.value.code == "derived_input_not_authorized_by_gate"
    p = P.plan(root, CITY, "CP00", stale_products=["CP00.grids"])
    assert any(g["id"] == "STALE-CP00.grids" for g in p["gates"])
    path = P.write_plan(root, p)
    with pytest.raises(P.PackageError) as e:  # planlamadaki kısıt, çağıran vermese de yerel yolda kaybolmaz
        P.accepted_product(root, CITY, "CP00", item)
    assert e.value.code == "derived_input_not_authorized_by_gate"
    assert P.accepted_product(root, CITY, "CP00", item, purpose="archive")["gates_unapplied"] == ["STALE-CP00.grids"]
    body = json.loads(path.read_text(encoding="utf-8"))
    body["gates"] = [g for g in body["gates"] if g["id"] != "STALE-CP00.grids"]  # imzasız kısıt silme
    path.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(P.PackageError) as e:
        P.accepted_product(root, CITY, "CP00", item)
    assert e.value.code == "package_plan_integrity_failure"


def _published_then_run_removed(root: Path, data_root: Path, store, tmp_path: Path) -> tuple[dict, dict, dict]:
    """Kısıtsız plan yayımlanır (eşleşen sürüm), sonra yerel yürütme klasörü silinir (bağlı geri dönüş yolu)."""
    import shutil

    s = _cp01(root)
    p = P.plan(root, CITY, "CP01")
    files, records = P.release_inputs(root, p)
    D.publish(store, data_root, dataset_id=p["dataset_id"], version=p["version"], access_class=p["access_class"],
              files=files, records=records, operation_id="p2-op", provider=PROV, bucket=BUCKET, allow_publication=True)
    shutil.rmtree(s["run"])
    kw = dict(data_root=data_root, store=store, cache=ObjectCache(tmp_path / "cache", 50 * 1024 * 1024))
    return s, p, kw


def _both_resolvers_refuse(root: Path, item: str, kw: dict, code: str) -> None:
    for fn in (P.accepted_product, P.accepted_raster):
        with pytest.raises(P.PackageError) as e:
            fn(root, CITY, "CP01", item, **kw)
        assert e.value.code == code, fn.__name__


def test_bound_fallback_enforces_saved_plan_restrictions(store, tmp_path: Path, monkeypatch) -> None:
    root, data_root = tmp_path / "analysis", tmp_path / "data"
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP01.coverage", ("coverage/summary.json",))
    item = "coverage/summary.json"
    # plan bu girdi için kısıtla yazılır (yürütme yerelde iken), yayımlanmış eşleşen sürüm kısıtsızdır
    s = _cp01(root)
    p0 = P.plan(root, CITY, "CP01")
    files, records = P.release_inputs(root, p0)
    D.publish(store, data_root, dataset_id=p0["dataset_id"], version=p0["version"], access_class=p0["access_class"],
              files=files, records=records, operation_id="p2-op", provider=PROV, bucket=BUCKET, allow_publication=True)
    path = P.write_plan(root, P.plan(root, CITY, "CP01", stale_products=["CP01.coverage"]))
    import shutil
    shutil.rmtree(s["run"])
    kw = dict(data_root=data_root, store=store, cache=ObjectCache(tmp_path / "cache", 50 * 1024 * 1024))
    # yerel yürütme yok + eşleşen türetilmiş sürüm: kaydedilmiş plan kısıtı çağıran vermese de geçerli
    _both_resolvers_refuse(root, item, kw, "derived_input_not_authorized_by_gate")
    arch = P.accepted_product(root, CITY, "CP01", item, purpose="archive", **kw)
    assert arch["source"] == "derived" and arch["purpose"] == "archive"
    # arşiv meta verisi uygulanmayan yerel kısıtı açıkça bildirir (yokmuş gibi göstermez)
    assert arch["local_restrictions_unapplied"] == ["STALE-CP01.coverage"] and "STALE-CP01.coverage" in arch["gates_unapplied"]
    # kısıtsız üye etkilenmez
    assert P.accepted_product(root, CITY, "CP01", "evidence/results.json", **kw)["source"] == "derived"
    # imzasız kısıt silme → bütünlük hatası (geri dönüş yolunda da)
    body = json.loads(path.read_text(encoding="utf-8"))
    body["gates"] = [g for g in body["gates"] if g["id"] != "STALE-CP01.coverage"]
    path.write_text(json.dumps(body), encoding="utf-8")
    _both_resolvers_refuse(root, item, kw, "package_plan_integrity_failure")


def test_persisted_stale_flags_restrict_planning_and_both_paths(store, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP01.coverage", ("coverage/summary.json",))
    item = "coverage/summary.json"
    flag = [{"product": "CP01.coverage", "code": "upstream_stale", "detail": {"product": "CP00.grids"}}]
    # yerel yol + planlama
    root = tmp_path / "local"
    s = _cp01(root)
    AcceptedRegistry(root, "HEAT", CITY).flag_stale(s["entry_id"], flag)
    p = P.plan(root, CITY, "CP01")
    assert any(g["id"] == "STALE-CP01.coverage" and g["enforcement"] == "not_authorized_input" for g in p["gates"])
    _both_resolvers_refuse(root, item, {}, "derived_input_not_authorized_by_gate")
    assert P.accepted_product(root, CITY, "CP01", item, purpose="archive")["gates_unapplied"] == ["STALE-CP01.coverage"]
    # bağlı türetilmiş yol: sürüm bayraktan önce yayımlandı, yerel yürütme yok
    root2, data_root = tmp_path / "analysis", tmp_path / "data"
    s2, _, kw = _published_then_run_removed(root2, data_root, store, tmp_path)
    assert P.accepted_product(root2, CITY, "CP01", item, **kw)["source"] == "derived"
    AcceptedRegistry(root2, "HEAT", CITY).flag_stale(s2["entry_id"], flag)
    _both_resolvers_refuse(root2, item, kw, "derived_input_not_authorized_by_gate")
    arch = P.accepted_product(root2, CITY, "CP01", item, purpose="archive", **kw)
    assert arch["source"] == "derived" and arch["local_restrictions_unapplied"] == ["STALE-CP01.coverage"]


def test_saved_plan_restrictions_survive_replanning_and_gate_release_inputs(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "analysis"
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP01.coverage", ("coverage/summary.json",))
    monkeypatch.setitem(P.STALE_PRODUCT_FILES, "CP01.results", ("evidence/results.json",))
    s = _cp01(root)
    old = P.plan(root, CITY, "CP01")  # kısıtsız bellek içi plan
    path = P.write_plan(root, P.plan(root, CITY, "CP01", stale_products=["CP01.coverage"]))
    # sonraki plan çağıran kısıtı olmadan da kaydedilmiş kısıtı korur; yayın girdileri üretilebilir
    new = P.plan(root, CITY, "CP01")
    assert any(g["id"] == "STALE-CP01.coverage" for g in new["gates"])
    assert any(g["id"] == "STALE-CP01.coverage" for g in json.loads(new["_records"]["gates.json"])["gates"])
    assert P.write_plan(root, new) == path  # aynı içerik → idempotent
    P.release_inputs(root, new)
    # eski kısıtsız plan, kaydedilmiş kısıtı atlayan yayın girdisi üretemez
    with pytest.raises(P.PackageError) as e:
        P.release_inputs(root, old)
    assert e.value.code == "package_plan_restrictions_missing"
    # bellek içi plan sonrası kalıcı bayatlık bayrağı kaydedilirse aynı plan reddedilir; yeni plan bayrağı içerir
    AcceptedRegistry(root, "HEAT", CITY).flag_stale(s["entry_id"], [{"product": "CP01.results", "code": "upstream_stale",
                                                                     "detail": None}])
    with pytest.raises(P.PackageError) as e:
        P.release_inputs(root, new)
    assert e.value.code == "package_plan_restrictions_missing"
    cur = P.plan(root, CITY, "CP01")
    assert {"STALE-CP01.coverage", "STALE-CP01.results"} <= {g["id"] for g in cur["gates"]}
    P.release_inputs(root, cur)
    # plan kimliği bozulursa / kısıt yeniden imzalanarak plandan silinirse → ret
    with pytest.raises(P.PackageError) as e:
        P.release_inputs(root, {**cur, "gates": [g for g in cur["gates"] if g["id"] != "STALE-CP01.results"]})
    assert e.value.code == "package_plan_integrity_failure"
    forged = {**cur, "gates": [g for g in cur["gates"] if g["id"] != "STALE-CP01.results"]}
    forged["plan_sha256"] = fingerprint({k: v for k, v in P.public_plan(forged).items() if k != "plan_sha256"})
    with pytest.raises(P.PackageError) as e:
        P.release_inputs(root, forged)
    assert e.value.code == "package_records_mismatch"
    # kaydedilmiş plan bozulursa planlama ve yayın girdileri reddedilir
    good = path.read_bytes()
    body = json.loads(good)
    body["gates"] = [g for g in body["gates"] if g["id"] != "STALE-CP01.coverage"]
    path.write_text(json.dumps(body), encoding="utf-8")
    for call in (lambda: P.plan(root, CITY, "CP01"), lambda: P.release_inputs(root, cur)):
        with pytest.raises(P.PackageError) as e:
            call()
        assert e.value.code == "package_plan_integrity_failure"
    path.write_bytes(good)
    # aynı kimlikli ama farklı içerikli (geçerli imzalı) kaydedilmiş kısıt → çakışma
    clash = {**json.loads(good), "version": "9.0.0",
             "gates": [{"id": "STALE-CP01.coverage", "enforcement": "not_authorized_input",
                        "applies_to": ["scientific/evidence/results.json"], "rule": "x"}]}
    clash.pop("plan_sha256")
    clash["plan_sha256"] = fingerprint(clash)
    (path.parent / "CP01-9.0.0.json").write_text(json.dumps(clash), encoding="utf-8")
    with pytest.raises(P.PackageError) as e:
        P.plan(root, CITY, "CP01")
    assert e.value.code == "package_plan_restriction_conflict"


def test_release_inputs_refuse_plan_of_non_current_entry(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    _cp01(root)
    pa = P.plan(root, CITY, "CP01")
    b = _cp01(root, accept=False, run_id="cp01-20261209T000000Z-bbbbbb")
    _accept(root, b["entry_id"], b["decision_ref"])  # A'nın yerini B alır
    with pytest.raises(P.PackageError) as e:
        P.release_inputs(root, pa)
    assert e.value.code == "package_plan_not_current"


@pytest.mark.parametrize("product, code", [("CP01.unmapped", "release_not_eligible"),
                                           ("CP00.grids", "stale_flag_unmapped"), (None, "stale_flag_unmapped")])
def test_unmappable_persisted_stale_flag_fails_closed(store, tmp_path: Path, product, code) -> None:
    flag = [{"product": product, "code": "upstream_stale", "detail": None}]
    root = tmp_path / "local"
    s = _cp01(root)
    AcceptedRegistry(root, "HEAT", CITY).flag_stale(s["entry_id"], flag)
    with pytest.raises(P.PackageError) as e:
        P.plan(root, CITY, "CP01")
    assert e.value.code == code
    _both_resolvers_refuse(root, "coverage/summary.json", {}, code)
    root2, data_root = tmp_path / "analysis", tmp_path / "data"
    s2, _, kw = _published_then_run_removed(root2, data_root, store, tmp_path)
    AcceptedRegistry(root2, "HEAT", CITY).flag_stale(s2["entry_id"], flag)
    _both_resolvers_refuse(root2, "coverage/summary.json", kw, code)
    with pytest.raises(P.PackageError) as e:  # arşiv amacı da kısıt kümesi kurulamadığı için reddedilir
        P.accepted_product(root2, CITY, "CP01", "coverage/summary.json", purpose="archive", **kw)
    assert e.value.code == code


def test_unsafe_item_paths_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    _cp01(root)
    for bad in ("../x", "/abs", "a\\b", "C:/x", "a//b", "./a"):
        with pytest.raises(P.PackageError) as e:
            P.accepted_product(root, CITY, "CP01", bad)
        assert e.value.code == "unsafe_path"


# ---- kabul kaydı: publications[] ----------------------------------------------------------------------------------
def test_record_publication_is_append_only_and_outside_identity(tmp_path: Path) -> None:
    root = tmp_path / "analysis"
    s = _cp01(root)
    reg = AcceptedRegistry(root, "HEAT", CITY)
    before = reg.entry(s["entry_id"])["identity_sha256"]
    kw = dict(dataset_id="THERMALIS_DERIVED/HEAT_CP01/TESTKENT", version="1.0.0", provider=PROV, bucket=BUCKET,
              published_at="2026-12-12T00:00:00Z", by="owner")
    e = reg.record_publication(s["entry_id"], release_id="a" * 64, **kw)
    assert reg.record_publication(s["entry_id"], release_id="a" * 64, **kw)["publications"] == e["publications"]
    with pytest.raises(RegistryError) as x:
        reg.record_publication(s["entry_id"], release_id="b" * 64, **kw)
    assert x.value.code == "publication_conflict"
    after = reg.entry(s["entry_id"])
    assert after["identity_sha256"] == before and len(after["publications"]) == 1
    assert after["publication_status"] == "NOT_PUBLISHED"  # ayrı alan; bu kayıt değiştirmez
    cand = _cp01(tmp_path / "a2", accept=False)
    with pytest.raises(RegistryError) as x:
        AcceptedRegistry(tmp_path / "a2", "HEAT", CITY).record_publication(cand["entry_id"], release_id="a" * 64, **kw)
    assert x.value.code == "publication_requires_accepted_entry"
