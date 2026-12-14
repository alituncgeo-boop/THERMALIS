"""Yürütme mimarisi + CP01 üretim hazırlığı doğrulama matrisi (V01–V25).

Yalnız sentetik veri (``test_heat_cp01`` sahte DATA kaynağı ve ikinci şehir); gerçek İstanbul verisi kullanılmaz.
Gerçek kanıtla tek karşılaştırma (V21) yerel veri kökü yoksa atlanır ve hiçbir veriyi repoya taşımaz.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from thermalis.analysis import fsutil, retention
from thermalis.analysis.accepted import AcceptedRegistry, RegistryError
from thermalis.analysis.checkpoints import CheckpointError, CheckpointRegistry
from thermalis.analysis.heat import cp01
from thermalis.analysis.heat import normalization as N
from thermalis.analysis.heat.contracts import sha256_file
from thermalis.analysis.jobs import JobError, JobManager
from thermalis.analysis.stale import evaluate

from test_heat_cp01 import SCENES, FakeData, _cp00, _city  # noqa: E402  (aynı dizindeki test modülü)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---- ortak kurulum --------------------------------------------------------------------------------------------------

def _decisions(tmp: Path, src: FakeData, *, exclude: int | None = 2, tamper: bool = False) -> Path:
    excl = []
    if exclude is not None:
        pid = SCENES[exclude][0]
        it = src.items[pid]
        sha = {a["band_code"]: a["sha256"] for a in it["assets"] if a["band_code"] in ("ST_B10", "QA_PIXEL")}
        if tamper:
            sha["ST_B10"] = "0" * 64
        excl.append({"product_id": pid, "observation_id": cp01.observation_identity(it), "member_sha256": sha,
                     "reason_code": "test_exclusion"})
    rec = {"schema": "thermalis.analysis.heat.owner-decisions/1", "analysis_id": "HEAT", "city_id": "testville",
           "checkpoint": "CP01", "decisions": {
               "CP01-D1": {"status": "ACCEPTED", "canonical_profile": "Q0", "limitations": []},
               "CP01-D2": {"status": "ACCEPTED", "excluded_products": excl, "limitations": []},
               "CP01-D3": {"status": "ACCEPTED", "limitations": ["ST-RANGE-01: disputed DN cells stay flagged"]},
               "CP01-D4": {"status": "ACCEPTED", "range_degC": [15, 55], "rule": "test",
                           "rule_parameters": {"tail_fraction_max": 0.05, "histogram_bin_degC": 0.1,
                                               "histogram_start_degC": -40.0}, "limitations": []}}}
    p = tmp / "testville_cp01.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    return p


@pytest.fixture()
def prod(tmp_path):
    pytest.importorskip("pyarrow")
    ar = tmp_path / "analysis_lab"
    _cp00(ar)
    src = FakeData(tmp_path / "cache")
    return {"tmp": tmp_path, "ar": ar, "city": _city(tmp_path), "out": tmp_path / "out", "src": src,
            "dec": _decisions(tmp_path, src)}


def _prun(p, src=None, **kw):
    return cp01.CP01Run(city_id="testville", source=src or p["src"], out_root=p["out"], analysis_root=p["ar"],
                        city_config=p["city"], min_free_gib=0.0, log=lambda m: None, mode="production",
                        cp00_run_id=kw.pop("cp00_run_id", "cp00-test"), cp01_decisions=kw.pop("dec", p["dec"]), **kw)


def _checks(run_dir: Path) -> dict[str, str]:
    return {c["test_id"]: c["result"] for c in json.loads((run_dir / "evidence/checks.json").read_text("utf-8"))["checks"]}


# ---- V01–V09: CP01 üretim kipi ---------------------------------------------------------------------------------------

def test_v01_production_requires_the_accepted_cp00_run(prod):
    with pytest.raises(cp01.CP01Error) as e:
        _prun(prod, cp00_run_id=None).execute()
    assert e.value.code == "cp00_not_accepted"
    with pytest.raises(cp01.CP01Error) as e:
        _prun(prod, cp00_run_id="cp00-missing").execute()
    assert e.value.code == "cp00_accepted_run_not_found"


def test_v02_production_rejects_pilot_controls(prod):
    with pytest.raises(cp01.CP01Error) as e:
        _prun(prod, scene_limit=2)
    assert e.value.code == "scene_limit_not_allowed_in_production"
    with pytest.raises(cp01.CP01Error) as e:
        cp01.CP01Run(city_id="testville", source=prod["src"], out_root=prod["out"], analysis_root=prod["ar"],
                     city_config=prod["city"], mode="final")
    assert e.value.code == "invalid_production_mode"


def test_v03_production_end_to_end_all_scenes_archive_support(prod):
    run = _prun(prod)
    s = run.execute()
    assert s["production_mode"] == "production" and s["pilot"] is None
    assert s["implementation_acceptance"] == "TECHNICAL_PASS", _checks(run.final)
    ch = _checks(run.final)
    assert ch["OUT-01"] == "PASS" and ch["SUP-02"] == "PASS" and ch["EXC-01"] == "PASS"
    recs = json.loads((run.final / "evidence/results.json").read_text("utf-8"))["records"]
    sup = next(r for r in recs if r["identity"]["subtask_id"] == "observation_support")
    assert {o["scope"] for o in sup["outputs"] if "scope" in o} == {"all_production_scenes"}
    assert sup["identity"]["metric_id"] == "archive_observation_support"
    elig = sorted(r["product_id"] for r in run.records if r["eligible"])
    assert sorted(sup["identity"]["temporal"]["scenes"]) == elig and len(elig) == s["production_scenes"]
    # Q1/Q2 atlası yok; QA görsel sınıf rasteri üretimde yazılmaz (CP01-D1)
    assert not list((run.final).rglob("*qa_display*"))
    assert all(r["scientific_status"] == "EXPERIMENTAL" and r["approval_status"] == "PENDING_OWNER_REVIEW" for r in recs)
    assert s["publication_id"] is None


def test_v04_owner_exclusion_exact_identity_not_in_numerator_or_denominator(prod):
    run = _prun(prod)
    s = run.execute()
    ex = SCENES[2][0]
    assert ex in {e["product_id"] for e in s["owner_exclusions"]["excluded"]}
    assert not (run.final / f"lst_scene/{ex}.tif").exists()
    den = json.loads((run.final / "evidence/observation_support.json").read_text("utf-8"))["denominators"]
    m = {x["product_id"]: x for x in json.loads((run.final / "evidence/scene_metrics.json").read_text("utf-8"))["scenes"]}
    assert ex not in m and den["total_opportunities"] == sum(v["opportunity_cells"] for v in m.values())


def test_v04b_presentation_inputs_on_a_production_run(prod, monkeypatch):
    """Regresyon (CP01 üretimi 2026-12-08): sunum girdileri CP01-D4'ü karar kaydının kökünde arıyordu (KeyError);
    gerçek üretim 80 sahneden sonra sunum aşamasında düştü. Kararlar ``decisions`` altındadır."""
    from thermalis.analysis.heat.contracts import fingerprint
    from thermalis.analysis.presentation import heat_cp01_production as PP
    # Gerçek CP00 gibi: idari birimler sonucu ve manifestli spatial_reference.gpkg
    cp00 = prod["ar"] / "HEAT/testville/CP00/runs/cp00-test"
    res = json.loads((cp00 / "evidence/results.json").read_text("utf-8"))
    res["records"].append({"identity": {"subtask_id": "admin_units"},
                           "result_id": "HEAT:testville:CP00:admin_units:0123456789abcdef01234567",
                           "scientific_status": "PASS_WITH_LIMITATIONS", "approval_status": "OWNER_ACCEPTED_WITH_CONDITIONS",
                           "derived_access": {"classification": "RESTRICTED"}})
    (cp00 / "evidence/results.json").write_text(json.dumps(res), encoding="utf-8")
    (cp00 / "spatial_reference.gpkg").write_bytes(b"test spatial reference")
    man = {"files": [{"path": r, "sha256": sha256_file(cp00 / r)}
                     for r in ("grid_registry.json", "evidence/results.json", "spatial_reference.gpkg")]}
    (cp00 / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    run = _prun(prod)
    run.execute()
    dec = json.loads(prod["dec"].read_text("utf-8"))
    monkeypatch.setattr(cp01, "load_cp01_decisions", lambda city_id, path=None: dec)
    monkeypatch.setattr(PP, "_owner_od2", lambda city_id: {"status": "TEST", "operation": "test"})
    try:
        inp = PP.presentation_inputs(run.final, city_id="testville", analysis_root=prod["ar"])
    except KeyError as exc:  # yalnız D4 sonrasındaki alanlar kabul edilebilir eksiklik değildir
        raise AssertionError(f"presentation_inputs KeyError: {exc}") from None
    assert inp["cp01_d4_sha256"] == fingerprint(dec["decisions"]["CP01-D4"])
    assert PP.presentation_id(inp).startswith("pres-")
    # D4 yoksa açık hata (sessiz varsayılan aralık yok)
    monkeypatch.setattr(cp01, "load_cp01_decisions", lambda city_id, path=None: {"decisions": {}})
    with pytest.raises(PP.PresentationError) as e:
        PP.presentation_inputs(run.final, city_id="testville", analysis_root=prod["ar"])
    assert e.value.code == "cp01_d4_missing"


def test_v04c_presentation_build_removes_partials_left_by_a_crash(tmp_path, monkeypatch):
    """Regresyon (CP01 üretimi 2026-12-08): sunucu süreci pafta çizimi sırasında çöktü; aynı sunum kimliğinin
    ``.partial-pres-…`` klasörü kaldı (istisna yolunda silinir, çökmede kalır). Yeni yapım önce bunları temizler;
    başka kimlikli sunum klasörlerine ve bilimsel yürütmeye dokunulmaz."""
    from thermalis.analysis.presentation import heat_cp01_production as PP
    run = tmp_path / "HEAT/testville/CP01/runs/cp01-20260101T000000Z-aaaaaa"
    run.mkdir(parents=True)
    (run / "keep.txt").write_text("science", encoding="utf-8")
    monkeypatch.setattr(PP, "presentation_inputs", lambda run, **k: {"run_id": Path(run).name})
    monkeypatch.setattr(PP, "presentation_id", lambda inputs: "pres-0123456789abcdef")
    root = PP.presentations_root(tmp_path, "testville") / run.name
    (root / ".partial-pres-0123456789abcdef-dead01" / "maps").mkdir(parents=True)   # eski adlandırma
    (root / ".partial-pres-ffffffffffffffff-other1").mkdir(parents=True)
    (root / ".p-dead02").mkdir(parents=True)
    (root / ".p-dead02" / PP.PARTIAL_MARKER).write_text("pres-0123456789abcdef", encoding="utf-8")
    (root / ".p-other2").mkdir(parents=True)
    (root / ".p-other2" / PP.PARTIAL_MARKER).write_text("pres-ffffffffffffffff", encoding="utf-8")
    seen = {}

    def boom(*a, **k):
        seen["work"] = sorted(p.name for p in root.iterdir())
        raise RuntimeError("stop after cleanup")

    monkeypatch.setattr(PP, "compute_normalization", boom)
    with pytest.raises(RuntimeError):
        PP.build(run, city_id="testville", analysis_root=tmp_path, data_source=None, log=lambda m: None)
    # Yeni çalışma klasörü kısa adlıdır (.p-<6hex>) ve işaret dosyası taşır
    new = [n for n in seen["work"] if n.startswith(".p-") and n not in (".p-other2",)]
    assert len(new) == 1 and len(new[0]) == 9
    left = sorted(p.name for p in root.iterdir())
    assert left == [".p-other2", ".partial-pres-ffffffffffffffff-other1"]
    assert (run / "keep.txt").read_text(encoding="utf-8") == "science"
    assert PP.latest(tmp_path, "testville", run.name) is None   # yarım klasörler sunum sayılmaz


def test_v05_exclusion_identity_conflict_fails_the_run(prod):
    dec = _decisions(prod["tmp"], prod["src"], tamper=True)
    with pytest.raises(cp01.CP01Error) as e:
        _prun(prod, dec=dec).execute()
    assert e.value.code == "exclusion_identity_conflict"


def test_v06_reprocessed_product_is_pending_owner_evaluation_not_excluded():
    recs = [{"product_id": "A_v2", "observation_id": "OBS1", "members": {"ST_B10": {"sha256": "x"}}, "eligible": True,
             "exclusion_reasons": []},
            {"product_id": "B", "observation_id": "OBS2", "members": {}, "eligible": True, "exclusion_reasons": []}]
    dec = {"decisions": {"CP01-D2": {"status": "ACCEPTED", "excluded_products": [
        {"product_id": "A_v1", "observation_id": "OBS1", "member_sha256": {"ST_B10": "y"}}]}}}
    out = cp01.apply_owner_exclusions(recs, dec)
    assert out["excluded"] == [] and out["pending_owner_evaluation"][0]["product_id"] == "A_v2"
    assert recs[0]["eligible"] is False and recs[0]["exclusion_reasons"] == ["pending_owner_evaluation:CP01-D2"]
    assert recs[1]["eligible"] is True   # genel kural yok: başka ürün etkilenmez


def test_v07_update_reuses_verified_scenes_bit_identically(prod):
    a = _prun(prod)
    a.execute()
    b = _prun(prod, src=FakeData(prod["tmp"] / "cache2"), reuse_runs=[a.final], execution_mode="update")
    sb = b.execute()
    assert len(sb["reuse"]["reused"]) == sb["production_scenes"] and not sb["reuse"]["computed"]
    assert {x["from_run"] for x in sb["reuse"]["reused"]} == {a.run_id}
    for pid in (x["product_id"] for x in sb["reuse"]["reused"]):
        assert sha256_file(a.final / f"lst_scene/{pid}.tif") == sha256_file(b.final / f"lst_scene/{pid}.tif")
    assert sb["implementation_acceptance"] == "TECHNICAL_PASS"
    assert (a.final / "evidence/observation_support.json").read_bytes() != b""  # önceki yürütme değişmez
    assert json.loads((a.final / "manifest.json").read_text("utf-8"))["run_id"] == a.run_id


def test_v08_tampered_reuse_source_is_recomputed_not_trusted(prod):
    a = _prun(prod)
    a.execute()
    pid = next(p for p in (r["product_id"] for r in a.records if r["eligible"]))
    tif = a.final / f"lst_scene/{pid}.tif"
    os.chmod(tif, 0o644)
    tif.write_bytes(tif.read_bytes()[:-8] + b"\x00" * 8)
    b = _prun(prod, src=FakeData(prod["tmp"] / "cache2"), reuse_runs=[a.final], execution_mode="update")
    sb = b.execute()
    assert pid in sb["reuse"]["computed"] and pid not in {x["product_id"] for x in sb["reuse"]["reused"]}
    assert any(x.get("product_id") == pid for x in sb["reuse"]["rejected"])


def test_v09_cancel_keeps_partial_and_resume_completes(prod):
    ev = threading.Event()
    seen = []

    def progress(rec):
        seen.append(rec["stage"])
        if rec["stage"] == "S2_stream" and rec.get("done") == 1:
            ev.set()
    run = _prun(prod, cancel=ev, progress=progress)
    with pytest.raises(cp01.CP01Error) as e:
        run.execute()
    assert e.value.code == "cancelled" and run.work.is_dir() and not run.final.exists()
    assert json.loads((run.work / "state/progress.json").read_text("utf-8"))["run_id"] == run.run_id
    r2 = _prun(prod, resume_run_id=run.run_id)
    s2 = r2.execute()
    assert s2["implementation_acceptance"] == "TECHNICAL_PASS" and s2["execution_mode"] == "resume"


# ---- V10: kilit + yaşam döngüsü planı --------------------------------------------------------------------------------

def test_v10_lock_is_exclusive_across_threads_and_recovers_dead_owner(tmp_path):
    p = tmp_path / ".lifecycle.lock"
    rec = fsutil.acquire(p, "a")
    err = []
    t = threading.Thread(target=lambda: err.append(pytest.raises(fsutil.LockError, fsutil.acquire, p, "a").value.code))
    t.start(); t.join()
    assert err == ["locked"]
    fsutil.release(p, rec)
    p.write_text(json.dumps({"pid": 999999, "label": "dead", "token": "t"}), encoding="utf-8")
    r2 = fsutil.acquire(p, "b")
    assert r2.get("recovered_stale_lock", {}).get("label") == "dead"
    fsutil.release(p, r2)
    assert not p.exists()


def test_v11_lifecycle_plan_modes(tmp_path, monkeypatch):
    from thermalis.analysis.heat import lifecycle as LC
    monkeypatch.setattr(LC, "prerequisite_check", lambda *a, **k: {"cp00_run_id": "cp00-test", "cp00_entry": "x",
                                                                   "cp00_stale_products": {}})
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "sideways", source=None)
    assert e.value.code == "invalid_execution_mode"
    assert LC.plan(tmp_path, "testville", "initial", source=None)["reuse_runs"] == []
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "update", source=None)
    assert e.value.code == "nothing_to_update"
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "resume", source=None, resume_run_id="../x")
    assert e.value.code == "invalid_run_id"
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "resume", source=None, resume_run_id="cp01-20260101T000000Z-abcdef")
    assert e.value.code == "resume_partial_missing"
    reg = LC.registry(tmp_path, "testville")
    reg.register(checkpoint="CP01", run_id="cp01-20260101T000000Z-abcdef", run_dir="x", manifest_sha256="a" * 64,
                 implementation_version=None, method_sha256=None, implementation=None, computation_fingerprints=[],
                 inputs=[], limitations=[], basis={}, production_mode="production")
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "initial", source=None)
    assert e.value.code == "initial_already_done"


def test_v11b_resume_without_run_id_resolves_the_single_partial(tmp_path, monkeypatch):
    """Regresyon (CP01 üretimi 2026-12-08): arayüzün "Sürdür" kipi yürütme kimliği göndermiyordu → ``invalid_run_id``.
    Kimliksiz sürdürme tek kısmi yürütmeyi çözer; hiç yoksa / birden çoksa açık hata."""
    from thermalis.analysis.heat import lifecycle as LC
    monkeypatch.setattr(LC, "prerequisite_check", lambda *a, **k: {"cp00_run_id": "cp00-test", "cp00_entry": "x",
                                                                   "cp00_stale_products": {}})
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "resume", source=None)
    assert e.value.code == "resume_partial_missing"
    root = LC.runs_root(tmp_path, "testville", "CP01")
    (root / ".partial-cp01-20260101T000000Z-aaaaaa").mkdir(parents=True)
    (root / ".partial-not-a-run").mkdir()
    (root / ".partial-pres-0123456789abcdef").mkdir()
    assert LC.plan(tmp_path, "testville", "resume", source=None)["resume_run_id"] == "cp01-20260101T000000Z-aaaaaa"
    (root / ".partial-cp01-20260102T000000Z-bbbbbb").mkdir()
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "resume", source=None)
    assert e.value.code == "resume_run_ambiguous"
    assert e.value.detail == ["cp01-20260101T000000Z-aaaaaa", "cp01-20260102T000000Z-bbbbbb"]
    # Açık kimlik belirsizliği çözer.
    pl = LC.plan(tmp_path, "testville", "resume", source=None, resume_run_id="cp01-20260102T000000Z-bbbbbb")
    assert pl["resume_run_id"] == "cp01-20260102T000000Z-bbbbbb" and pl["resume_stage"] == "scientific"


def test_v11c_completed_unregistered_production_run_resumes_presentation_only(tmp_path, monkeypatch):
    """Regresyon (CP01 üretimi 2026-12-08): bilim tamamlandıktan sonra sunum adımı düştüğünde yürütme ``runs/<id>``
    altında manifestli kaldı, kayıt girdisi oluşmadı; uygulamadan kurtarma yolu yoktu ve ``initial`` ikinci bir tam
    arşiv başlatabilirdi. Sürdür artık yalnız sunum + aday kaydını yapar; ``initial`` reddedilir; pilot dahil edilmez."""
    from thermalis.analysis.heat import lifecycle as LC
    monkeypatch.setattr(LC, "prerequisite_check", lambda *a, **k: {"cp00_run_id": "cp00-test", "cp00_entry": "x",
                                                                   "cp00_stale_products": {}})
    root = LC.runs_root(tmp_path, "testville", "CP01")

    def done(rid, mode):
        d = root / rid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text("{}", encoding="utf-8")
        (d / "run_summary.json").write_text(json.dumps({"production_mode": mode}), encoding="utf-8")

    done("cp01-20260101T000000Z-aaaaaa", None)          # pilot/tarihsel: sürdürülemez
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "resume", source=None)
    assert e.value.code == "resume_partial_missing"
    done("cp01-20260102T000000Z-bbbbbb", "production")
    pl = LC.plan(tmp_path, "testville", "resume", source=None)
    assert pl["resume_run_id"] == "cp01-20260102T000000Z-bbbbbb" and pl["resume_stage"] == "presentation"
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "initial", source=None)
    assert e.value.code == "initial_already_done"
    # Kayda girdikten sonra artık sürdürülebilir değildir.
    LC.registry(tmp_path, "testville").register(
        checkpoint="CP01", run_id="cp01-20260102T000000Z-bbbbbb", run_dir="x", manifest_sha256="a" * 64,
        implementation_version=None, method_sha256=None, implementation=None, computation_fingerprints=[],
        inputs=[], limitations=[], basis={}, production_mode="production")
    assert LC.resumable_runs(tmp_path, "testville") == []
    # execute(): sunum aşamasında bilimsel yürütme yeniden çalışmaz; yalnız sunum + kayıt çağrılır
    done("cp01-20260103T000000Z-cccccc", "production")
    calls = []
    from thermalis.analysis.presentation import heat_cp01_production as PP
    monkeypatch.setattr(LC.C1, "CP01Run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("science re-run")))
    monkeypatch.setattr(PP, "build", lambda run, **k: calls.append(("build", Path(run).name)) or
                        {"presentation_id": "pres-x"})
    monkeypatch.setattr(LC, "register_candidate", lambda ar, c, run, rec, **k: calls.append(("register", Path(run).name))
                        or {"entry": {"entry_id": "CP01:" + Path(run).name, "state": "candidate"},
                            "technical_validation": {}})
    out = LC.execute(tmp_path, "testville", "resume", source=None)
    assert out["run_id"] == "cp01-20260103T000000Z-cccccc"
    assert calls == [("build", "cp01-20260103T000000Z-cccccc"), ("register", "cp01-20260103T000000Z-cccccc")]


def test_v12_lifecycle_requires_accepted_cp00(tmp_path):
    from thermalis.analysis.heat import lifecycle as LC
    with pytest.raises(LC.LifecycleError) as e:
        LC.accepted_cp00(tmp_path, "testville")
    assert e.value.code == "cp00_not_accepted"


def test_v12b_plan_rejects_environment_without_production_modules(tmp_path, monkeypatch):
    """Regresyon (CP01 üretimi 2026-12-08): pyarrow'suz ortamda yürütme S5'te, 80 sahnelik akıştan SONRA düştü.
    Plan artık eksik üretim modülünü yürütme başlamadan reddeder (önkoşul/kayıt denetiminden de önce)."""
    import importlib.util

    from thermalis.analysis.heat import lifecycle as LC
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name.startswith("pyarrow") else real(name, *a, **k))
    with pytest.raises(LC.LifecycleError) as e:
        LC.plan(tmp_path, "testville", "initial", source=None)
    assert e.value.code == "runtime_dependency_missing"
    assert e.value.detail == ["pyarrow", "pyarrow.parquet"]
    monkeypatch.setattr(importlib.util, "find_spec", real)
    LC.runtime_check()  # gerçek proje ortamında tüm üretim modülleri mevcut


# ---- V13–V16: kabul kaydı -------------------------------------------------------------------------------------------

def _reg(tmp_path) -> AcceptedRegistry:
    return AcceptedRegistry(tmp_path, "HEAT", "testville")


def _add(reg, run_id, sha="a" * 64, cp="CP01"):
    return reg.register(checkpoint=cp, run_id=run_id, run_dir=f"HEAT/testville/{cp}/runs/{run_id}", manifest_sha256=sha,
                        implementation_version="v", method_sha256="m", implementation=None,
                        computation_fingerprints=["f"], inputs=[], limitations=["L"], basis={}, production_mode="production")


def test_v13_registry_register_idempotent_and_manifest_bound(tmp_path):
    reg = _reg(tmp_path)
    e1 = _add(reg, "r1"); e2 = _add(reg, "r1")
    assert e1["entry_id"] == e2["entry_id"] and len(reg.entries()) == 1
    with pytest.raises(RegistryError) as e:
        _add(reg, "r1", sha="b" * 64)
    assert e.value.code == "run_manifest_changed_since_registration"
    with pytest.raises(RegistryError):
        reg.register(checkpoint="CP01", run_id="r2", run_dir="x", manifest_sha256="short", implementation_version=None,
                     method_sha256=None, implementation=None, computation_fingerprints=[], inputs=[], limitations=[],
                     basis={}, production_mode="production")


def test_v14_owner_acceptance_requires_technical_validation_and_supersedes(tmp_path):
    reg = _reg(tmp_path)
    _add(reg, "r1"); _add(reg, "r2")
    with pytest.raises(RegistryError) as e:
        reg.owner_decide("CP01:r1", decision="accept", decided_by="owner", channel="ui_session", decision_ref="d1")
    assert e.value.code == "invalid_transition"
    reg.technically_validate("CP01:r1", passed=True, evidence={})
    reg.owner_decide("CP01:r1", decision="accept", decided_by="owner", channel="ui_session", decision_ref="d1")
    assert reg.current("CP01")["entry_id"] == "CP01:r1"
    reg.technically_validate("CP01:r2", passed=True, evidence={})
    with pytest.raises(RegistryError) as e:
        reg.owner_decide("CP01:r2", decision="accept_with_limitations", decided_by="owner", channel="c", decision_ref="d2")
    assert e.value.code == "limitations_required"
    reg.owner_decide("CP01:r2", decision="accept_with_limitations", decided_by="owner", channel="c", decision_ref="d2",
                     limitations=["x"])
    assert reg.current("CP01")["entry_id"] == "CP01:r2" and reg.entry("CP01:r1")["state"] == "superseded"
    assert reg.entry("CP01:r2")["publication_status"] == "NOT_PUBLISHED"


def test_v15_registry_integrity_and_version_conflict(tmp_path):
    reg = _reg(tmp_path)
    _add(reg, "r1")
    v = reg.load()["registry_version"]
    with pytest.raises(RegistryError) as e:
        reg.owner_decide("CP01:r1", decision="reject", decided_by="o", channel="c", decision_ref="d", expected_version=v + 5)
    assert e.value.code == "registry_version_conflict"
    data = json.loads(reg.path.read_text("utf-8"))
    data["entries"][0]["limitations"] = []   # kimlik alanı sessizce değiştirilemez
    reg.path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RegistryError) as e:
        reg.load()
    assert e.value.code == "registry_integrity_failure"


def test_v16_closure_import_leaves_closure_file_unchanged(tmp_path):
    reg = _reg(tmp_path)
    _add(reg, "c0", cp="CP00")
    closure = tmp_path / "closure.json"
    closure.write_text('{"status": "OWNER_ACCEPTED_WITH_CONDITIONS"}', encoding="utf-8")
    before = sha256_file(closure)
    e = reg.import_closure_acceptance("CP00:c0", closure_path="closure.json", closure_sha256=before,
                                      status="OWNER_ACCEPTED_WITH_CONDITIONS", decided_by="owner",
                                      decided_at="2026-12-03", limitations=["L"])
    assert e["state"] == "accepted_with_limitations" and reg.current("CP00")["entry_id"] == "CP00:c0"
    assert sha256_file(closure) == before and closure.read_text("utf-8") == '{"status": "OWNER_ACCEPTED_WITH_CONDITIONS"}'


# ---- V17–V19: ürün düzeyinde STALE -----------------------------------------------------------------------------------

def _prod(**kw):
    base = {"implementation": {"sha256": "i"}, "decisions": {"d": "1"}, "sources": {"S": {"version": "1", "content_id": "c"}},
            "upstream": {}, "items": {"A": "a", "B": "b"}, "held_out": [], "parameters": "p", "grid": "g"}
    base.update(kw)
    return base


def test_v17_owner_decision_change_flags_only_dependent_products():
    basis = {"products": {"CP00.crs_registry": _prod(decisions={"istanbul/OD-2": "v1"}),
                          "CP00.grids": _prod(decisions={"istanbul/OD-3": "x"})}}
    cur = {"products": {"CP00.crs_registry": _prod(decisions={"istanbul/OD-2": "v2"}),
                        "CP00.grids": _prod(decisions={"istanbul/OD-3": "x"})}}
    ev = evaluate(basis, cur)
    assert ev["products"]["CP00.crs_registry"]["stale"] and not ev["products"]["CP00.grids"]["stale"]
    assert [r["code"] for r in ev["products"]["CP00.crs_registry"]["reasons"]] == ["owner_decision_changed"]


def test_v18_scene_and_member_changes_and_transitive_upstream():
    basis = {"products": {"CP01.scene_lst": _prod(upstream={"CP00.grids": "G1"}),
                          "CP01.maps": {"decisions": {}, "upstream": {"CP01.scene_lst": "run"}, "presentation": "p1"}}}
    cur = {"products": {"CP01.scene_lst": _prod(upstream={"CP00.grids": "G1"}, items={"A": "a2", "C": "c"}),
                        "CP01.maps": {"decisions": {}, "upstream": {"CP01.scene_lst": "run"}, "presentation": "p1"}}}
    ev = evaluate(basis, cur)
    codes = {r["code"] for r in ev["products"]["CP01.scene_lst"]["reasons"]}
    assert {"scene_added", "scene_removed", "member_content_changed"} <= codes
    assert [r["code"] for r in ev["products"]["CP01.maps"]["reasons"]] == ["upstream_stale"]
    ext = evaluate({"products": {"CP01.scene_lst": _prod(upstream={"CP00.grids": "G1"})}},
                   {"products": {"CP01.scene_lst": _prod(upstream={"CP00.grids": "G1"})}},
                   upstream_stale={"CP00.grids": [{"code": "owner_decision_changed"}]})
    assert ext["products"]["CP01.scene_lst"]["reasons"][0]["code"] == "upstream_stale"


def test_v19_unreachable_source_is_unverifiable_not_stale():
    basis = {"products": {"CP01.scene_lst": _prod()}}
    cur = {"products": {"CP01.scene_lst": _prod(sources={}, items=None, held_out=None)}}
    ev = evaluate(basis, cur)
    p = ev["products"]["CP01.scene_lst"]
    assert not p["stale"] and p["unverifiable"]


# ---- V20–V21: gösterim normalizasyonu -------------------------------------------------------------------------------

def test_v20_normalization_rule_never_changes_the_approved_range():
    rng = np.random.default_rng(3)
    scenes = [(f"s{i}", rng.normal(30 + i, 6, 20000)) for i in range(4)]
    dec = {"range_degC": [15, 55], "rule": "t", "status": "ACCEPTED",
           "rule_parameters": {"tail_fraction_max": 0.05, "histogram_bin_degC": 0.1, "histogram_start_degC": -40.0}}
    out = N.evaluate(scenes, dec)["record"]
    lo, hi = out["rule_range_degC"]
    assert out["approved_range_degC"] == [15.0, 55.0]
    assert (out["status"] == "APPROVED_RANGE_CONFIRMED") == ((lo, hi) == (15, 55))
    if out["status"] != "APPROVED_RANGE_CONFIRMED":
        assert out["proposal"]["range_degC"] == [lo, hi]
    # bağımsız başvuru: her sahnenin %5 alt/üst kuyruğu aralığın dışında kalmaz
    for _, v in scenes:
        assert np.mean(v < lo) <= 0.05 + 1e-9 and np.mean(v > hi) <= 0.05 + 1e-9
    tight = N.evaluate(scenes, {**dec, "range_degC": [lo, hi]})["record"]
    assert tight["status"] == "APPROVED_RANGE_CONFIRMED" and tight["proposal"] is None


def test_v21_rule_reproduces_owner_evidence_when_local_data_root_present():
    from thermalis.analysis.heat.cp01 import default_analysis_root, load_cp01_decisions
    try:
        root = default_analysis_root()
    except Exception:  # noqa: BLE001
        pytest.skip("no local data root")
    d4 = load_cp01_decisions("istanbul")["decisions"]["CP01-D4"]
    ev = next(e for e in d4["evidence"] if e["path"].endswith(".npz"))
    p = root / ev["path"]
    if not p.is_file() or sha256_file(p) != ev["sha256"]:
        pytest.skip("owner evidence not available on this machine")
    z = np.load(p)
    excl = load_cp01_decisions("istanbul")["decisions"]["CP01-D2"]["excluded_products"][0]["product_id"]
    keep = [i for i, pid in enumerate(z["pids"]) if str(pid) != excl]
    P = d4["rule_parameters"]
    assert len(keep) == 80
    assert N.rule_range(z["hist"][keep], start=float(z["start"]), step=float(z["step"]),
                        tail=P["tail_fraction_max"]) == tuple(d4["range_degC"])


# ---- V22: saklama (tombstone) ---------------------------------------------------------------------------------------

def test_v22_tombstones_are_append_only_and_conflicts_rejected(tmp_path):
    rel = "HEAT/x/maps/a.png"
    e = {"path": rel, "kind": "file", "sha256": "a" * 64, "bytes": 3, "reason": "derived preview",
         "decision_ref": "test", "tier": "B"}
    retention.append(tmp_path, [e], receipt_id="rcpt-1")
    retention.append(tmp_path, [e], receipt_id="rcpt-1")       # idempotent
    reg = retention.load(tmp_path)
    assert len(reg["entries"]) == 1 and retention.lookup(tmp_path)[rel]["sha256"] == "a" * 64
    with pytest.raises(retention.RetentionError) as ex:
        retention.append(tmp_path, [{**e, "sha256": "b" * 64}], receipt_id="rcpt-2")
    assert ex.value.code == "conflicting_tombstone"
    with pytest.raises(retention.RetentionError) as ex:
        retention.append(tmp_path, [{**e, "path": "../outside.png"}], receipt_id="rcpt-3")


# ---- V23: işler -----------------------------------------------------------------------------------------------------

def _wait(jm, city, jid, states=("completed", "failed", "cancelled", "up_to_date")):
    for _ in range(400):
        j = jm.get(city, jid)
        if j["state"] in states:
            return j
        time.sleep(0.01)
    raise AssertionError(jm.get(city, jid))


def test_v23_jobs_lifecycle_single_active_cancel_and_recovery(tmp_path):
    jm = JobManager(tmp_path)
    gate = threading.Event()

    def slow(cancel, progress):
        progress({"stage": "S2_stream", "done": 1, "total": 2})
        while not cancel.is_set() and not gate.is_set():
            time.sleep(0.005)
        if cancel.is_set():
            raise cp01.CP01Error("cancelled")
        return {"status": "completed"}
    j = jm.start(city_id="tv", checkpoint="CP01", kind="k", params={}, requested_by="test", fn=slow)
    with pytest.raises(JobError) as e:
        jm.start(city_id="tv", checkpoint="CP01", kind="k", params={}, requested_by="test", fn=slow)
    assert e.value.code == "job_already_running"
    jm.cancel("tv", j["job_id"], "test")
    assert _wait(jm, "tv", j["job_id"])["state"] == "cancelled"
    j2 = jm.start(city_id="tv", checkpoint="CP01", kind="k", params={}, requested_by="t",
                  fn=lambda c, p: (_ for _ in ()).throw(cp01.CP01Error("member_sha256_mismatch")))
    assert _wait(jm, "tv", j2["job_id"])["error"]["code"] == "member_sha256_mismatch"
    # süreç sonlandı: diskte "running" kalmış iş yeniden başlatmada "interrupted" olur
    p = tmp_path / "HEAT" / "tv" / "jobs" / "job-20260101T000000Z-abcdef.json"
    fsutil.atomic_write_json(p, {"job_id": "job-20260101T000000Z-abcdef", "state": "running", "pid": 999999,
                                 "created_at": "2026", "events": []})
    jm2 = JobManager(tmp_path)
    assert jm2.get("tv", "job-20260101T000000Z-abcdef")["state"] == "running"
    jm2.list("tv")
    assert jm2.get("tv", "job-20260101T000000Z-abcdef")["state"] == "interrupted"
    with pytest.raises(JobError):
        jm2.get("tv", "../../etc")


# ---- V24: API --------------------------------------------------------------------------------------------------------

def test_v24_api_write_requires_local_channel_and_ids_are_validated(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import thermalis.app as A
    monkeypatch.setenv("THERMALIS_DISABLE_WATCHER", "1")
    monkeypatch.setattr(A, "effective_data_root", lambda s: tmp_path)
    c = TestClient(A.create_app(watch=False), base_url="http://127.0.0.1")
    r = c.get("/api/analysis/v1/heat/checkpoints")
    cps = {x["id"]: x["status"] for x in r.json()["checkpoints"]}
    # PKG-02: CP02 okuma tarafında bildirildi (kabul edilmiş sonucu görünür); CP03 ve sonrası uygulanmamış
    assert cps["CP00"] == cps["CP01"] == cps["CP02"] == "implemented" and cps["CP03"] == "unimplemented"
    assert c.post("/api/analysis/v1/heat/istanbul/jobs", json={"checkpoint": "CP01", "execution": "initial",
                                                               "confirm_production": True}).status_code == 403
    assert c.post("/api/analysis/v1/heat/istanbul/registry/CP01:cp01-20260101T000000Z-abcdef/decision",
                  json={"decision": "accept", "decided_by": "x", "decision_ref": "y"}).status_code == 403
    assert c.get("/api/analysis/v1/heat/istanbul/runs/CP01/not-a-run").status_code == 400
    assert c.get("/api/analysis/v1/heat/Ist..anbul/overview").status_code == 400
    assert c.get("/api/analysis/v1/heat/istanbul/presentations/cp01-20260101T000000Z-abcdef/pres-zz/preview/m").status_code == 400
    assert c.get("/api/analysis/v1/heat/istanbul/runs/CP02").status_code == 200  # veri güdümlü keşif
    assert c.get("/api/analysis/v1/heat/istanbul/runs/CP03").status_code == 404
    assert c.get("/api/analysis/v1/heat/istanbul/runs/XX99").status_code == 400
    # CP02 LAB'dan çalıştırılamaz (iş API'si yalnız CP01)
    assert c.post("/api/analysis/v1/heat/istanbul/jobs", json={"checkpoint": "CP02", "execution": "initial",
                                                               "confirm_production": True}).status_code in (403, 422)
    ov = c.get("/api/analysis/v1/heat/istanbul/overview").json()
    # PKG-01: yayın durumu sabit değil, kabul kaydı + DATA defterinden türetilir; kabulsüz checkpoint'te yayın yok
    assert ov["publication"] == {"model": "derived_per_checkpoint", "data_authority": "available"}
    assert ov["active_job"] is None
    assert all(c["publication"]["state"] == "no_accepted_result" for c in ov["checkpoints"])
    caps = {x["checkpoint"]: x["capabilities"] for x in ov["checkpoints"]}
    assert caps["CP01"] == {"runs": True, "presentation": True, "jobs": True, "stale_evaluation": True}
    assert caps["CP02"] == {"runs": True, "presentation": True, "jobs": False, "stale_evaluation": False}
    assert caps["CP03"] == {"runs": False, "presentation": False, "jobs": False, "stale_evaluation": False}
    assert c.get("/api/analysis/v1/heat/istanbul/checkpoints/CP02/presentation").json()["state"] == "no_accepted_result"


# ---- V25: checkpoint kaydı ------------------------------------------------------------------------------------------

def test_v25_checkpoint_registry_declares_only_implemented_runners():
    r = CheckpointRegistry()
    cps = r.checkpoints()
    assert len(cps) == 24 and {c["id"] for c in cps if c["status"] == "implemented"} == {"CP00", "CP01", "CP02"}
    assert r.prerequisites("CP01") == ["CP00"]
    with pytest.raises(CheckpointError) as e:
        r.require_implemented("CP03")
    assert e.value.code == "checkpoint_not_implemented"
    assert set(r.products("CP01")) == {"CP01.scene_lst", "CP01.observation_support", "CP01.display_normalization",
                                       "CP01.maps"}
    ident = r.implementation_identity("CP01", city_id="istanbul")
    assert ident["sha256"] and "cp01.py" in ident["files"]
    # CP01 kodu CP00 kimliğine girmez (yanlış CP00 bayatlığı yok)
    assert "cp01.py" not in r.implementation_identity("CP00", city_id="istanbul")["files"]
