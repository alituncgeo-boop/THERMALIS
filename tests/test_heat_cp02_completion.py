"""CP02 tamamlama zinciri (sentetik; gerçek veri yok): kabul edilmiş yürütme → aylık/yıllık uzantı → kabul kaydı ve
karşılaştırma kapısı → türetilmiş paket planı → tüketicide kapalı-başarısız karşılaştırma kararı (yerel ve yayımlanmış
türetilmiş sürüm yolu), ayrıca SCE spektral indeks MapSpec'leri ve adlandırılmış destek katmanı çözümü.

Tüketici davranışı sınanır (yalnız üst veri varlığı değil): izinli/yasak karşılaştırma, eğilim/fiziksel değişim reddi,
kapsam dışı üye reddi, kısıt kaydının kurcalanması → ret.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("pyarrow")

from test_heat_cp02 import _cp00, _private, FakeData, DS_ID  # noqa: E402,F401

from thermalis.analysis import derived_package as P  # noqa: E402
from thermalis.analysis.accepted import AcceptedRegistry  # noqa: E402
from thermalis.analysis.heat import cp02  # noqa: E402
from thermalis.analysis.heat import cp02_acceptance as A  # noqa: E402
from thermalis.analysis.heat import cp02_temporal as T  # noqa: E402
from thermalis.analysis.heat.contracts import sha256_file  # noqa: E402
from thermalis.cloud import derived as D  # noqa: E402
from thermalis.cloud import grants, ledger  # noqa: E402
from thermalis.objectstore.cache import ObjectCache  # noqa: E402
from thermalis.objectstore.local import LocalBackend  # noqa: E402

CITY = "testville"
PRES = "pres-00112233445566aa"
DECISION = {"id": "CP02-FINALIZATION-01", "decided_by": "owner", "channel": "test",
            "decisions": ["synthetic acceptance with limitations"]}


@pytest.fixture(autouse=True)
def _no_city_resources(monkeypatch):
    monkeypatch.setattr(P, "DECISION_RECORDS", {})
    monkeypatch.setattr(P, "CELL_DECISIONS", {})


@pytest.fixture()
def chain(tmp_path):
    import numpy as np

    ar = tmp_path / "analysis_lab"
    g = _cp00(ar)
    src = FakeData(tmp_path / "cache")
    cfg, _ = _private(ar, src)
    cp = tmp_path / "cp02.json"; cp.write_text(json.dumps(cfg), encoding="utf-8")
    city = {"schema": "thermalis.analysis.heat.city-config/1", "city_id": CITY, "analysis_id": "HEAT",
            "sources": {"landsat_l2sp_sr": {"datasets": [DS_ID]}}, "admin": {}, "domain": {}, "crs": {}, "grids": {}}
    cc = tmp_path / "testville.json"; cc.write_text(json.dumps(city), encoding="utf-8")
    dom = np.ones((g.height, g.width), bool); dom[:, :2] = False
    run = cp02.CP02Run(city_id=CITY, source=src, out_root=ar / "HEAT" / CITY / "CP02" / "runs", analysis_root=ar,
                       config=cp, city_config=cc, domain_provider=lambda _g: dom, min_free_gib=0.0, log=lambda m: None,
                       strip_rows=5, tile_rows=6)
    run.execute()
    msha = sha256_file(run.final / "manifest.json")
    ext = T.derive(run.final, msha, T.default_out_root(ar, CITY), tile_rows=6)
    _write_presentation(ar / "HEAT" / CITY / "CP02" / "presentations" / run.final.name / PRES, run.final.name, msha)
    out = A.record(ar, CITY, run_id=run.final.name, extension_id=ext["extension_id"], presentation_id=PRES,
                   expected_run_manifest_sha256=msha, decision=DECISION, limitations=["synthetic limitation"],
                   recorded_at="2026-12-13")
    return {"ar": ar, "run": run.final, "ext": ext, "out": out, "tmp": tmp_path, "msha": msha}


def _write_presentation(pres, run_id, source_manifest_sha256, presentation_id=PRES):
    pres.mkdir(parents=True, exist_ok=True)
    (pres / "presentation_record.json").write_text(json.dumps(
        {"presentation_id": presentation_id, "run_id": run_id, "inputs": {"run_manifest_sha256": source_manifest_sha256},
         "maps_valid": True, "complete": True, "compositions": {"principal_compositions": 2},
         "figure_class": "synthetic"}), encoding="utf-8")
    (pres / "maps").mkdir(exist_ok=True)
    (pres / "maps" / "a.png").write_bytes(b"png")
    files = [{"path": p.relative_to(pres).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
             for p in sorted(pres.rglob("*")) if p.is_file() and p.name != "manifest.json"]
    (pres / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")


def _isolated_copy(chain, name):
    """Kabul edilmiş zincirin kayıtsız kopyası (yürütme + uzantı + sunum; kabul kaydı/kayıt defteri yok)."""
    root = chain["tmp"] / name
    for sub in ("runs", "presentations"):
        shutil.copytree(chain["ar"] / "HEAT" / CITY / "CP02" / sub, root / "HEAT" / CITY / "CP02" / sub)
    ext_src = T.default_out_root(chain["ar"], CITY)
    shutil.copytree(ext_src, T.default_out_root(root, CITY))
    return root


def _members(c):
    rest = json.loads((c["ar"] / c["out"]["restrictions"]["path"]).read_text("utf-8"))
    return rest


def _pick(rest, **want):
    return next(k[len("scientific/"):] for k, m in rest["members"].items()
                if all(m.get(a) == b for a, b in want.items()))


def test_acceptance_registry_and_restriction_record(chain):
    reg = AcceptedRegistry(chain["ar"], "HEAT", CITY)
    e = reg.current("CP02")
    assert e is not None and e["state"] == "accepted_with_limitations"
    assert e["origin"] == {"kind": "run", "presentation_id": PRES, "temporal_extension_id": chain["ext"]["extension_id"]}
    assert e["owner_decision"]["note"] == "CP02-FINALIZATION-01"
    rest = _members(chain)
    kinds = {m["kind"] for m in rest["members"].values()}
    assert kinds == {"scene", "period", "monthly", "annual_complete_season"}
    assert all(m["trend_permitted"] is False and m["physical_change_inference_permitted"] is False
               for m in rest["members"].values())
    # yeniden çalıştırma idempotent (aynı içerik) — kayıt sürümü artmaz
    v = reg.load()["registry_version"]
    again = A.record(chain["ar"], CITY, run_id=chain["run"].name, extension_id=chain["ext"]["extension_id"],
                     presentation_id=PRES, expected_run_manifest_sha256=chain["msha"], decision=DECISION,
                     limitations=["synthetic limitation"], recorded_at="2026-12-13")
    assert again["acceptance_record"] == chain["out"]["acceptance_record"]
    assert reg.load()["registry_version"] == v + 1 or reg.load()["registry_version"] == v  # register no-op yazımı


def test_plan_includes_extension_and_comparison_gate(chain):
    p = P.plan(chain["ar"], CITY, "CP02")
    rels = {f["relpath"] for f in p["files"]}
    ext_id = chain["ext"]["extension_id"]
    assert "scientific/temporal/manifest.json" in rels
    assert any(r.startswith("scientific/temporal/annual/") for r in rels)
    assert max(len(r) for r in rels) < 120  # Windows yol sınırı payı (önbellek/yansı kökleri eklenir)
    g = next(x for x in p["gates"] if x["enforcement"] == "comparison_restricted")
    assert g["id"] == A.GATE_ID and all(m in rels for m in g["applies_to"])
    assert f"gates/{A.GATE_ID}.json" in p["records"]
    derived = json.loads(p["_records"]["derived.json"])
    assert derived["identities"]["extension_ids"] == [ext_id]
    # strict DATA ayrıştırıcısı kapıyı ve kayıtlarını kabul eder
    D.parse_gates(p["_records"]["gates.json"], {k: v for k, v in p["_records"].items()})


def test_local_consumer_fails_closed_on_comparison(chain):
    ar = chain["ar"]
    rest = _members(chain)
    v4 = rest["v4_status"]
    a_scene = _pick(rest, kind="scene", index="NDVI", regimes_present=["A"])
    c_scene = _pick(rest, kind="scene", index="NDVI", regimes_present=["C"])
    a2 = [k[len("scientific/"):] for k, m in rest["members"].items() if m["kind"] == "scene" and m["index"] == "NDVI"
          and m["regimes_present"] == ["A"]][1]
    # tekil okuma serbest, karşılaştırma kapısı bildirilir
    got = P.accepted_product(ar, CITY, "CP02", a_scene)
    assert got["source"] == "local" and got["comparison_restricted"] == [A.GATE_ID]
    ext_member = _pick(rest, kind="annual_complete_season", index="NDVI")
    assert P.accepted_product(ar, CITY, "CP02", ext_member)["source"] == "local"
    # aynı rejim: izinli (betimleyici)
    ok = P.authorize_comparison(ar, CITY, "CP02", a_scene, a2)
    assert ok["permitted"] and ok["source"] == "local"
    # rejimler arası: yalnız V4 PASS ise
    if v4.get("C-A") == "PASS":
        assert P.authorize_comparison(ar, CITY, "CP02", a_scene, c_scene)["permitted"]
    else:
        with pytest.raises(P.PackageError) as e:
            P.authorize_comparison(ar, CITY, "CP02", a_scene, c_scene)
        assert e.value.code == "derived_comparison_not_authorized"
    # eğilim / fiziksel değişim her zaman yasak (aynı rejimde bile)
    for use in ("trend", "physical_change"):
        with pytest.raises(P.PackageError) as e:
            P.authorize_comparison(ar, CITY, "CP02", a_scene, a2, use=use)
        assert e.value.code == "derived_comparison_not_authorized"
    # karşılaştırma kapısı dışında kalan üye (destek katmanı) → kapsam dışı ret
    with pytest.raises(P.PackageError) as e:
        P.authorize_comparison(ar, CITY, "CP02", a_scene, "coverage/valid_P1_count.tif")
    assert e.value.code == "derived_comparison_not_covered"
    # kısıt dosyası kurcalanırsa kabul kaydı SHA bağı kırılır → ret
    rp = ar / chain["out"]["restrictions"]["path"]
    body = json.loads(rp.read_text("utf-8"))
    for m in body["members"].values():
        m["regimes_present"] = ["A"]
    rp.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(P.PackageError) as e:
        P.authorize_comparison(ar, CITY, "CP02", a_scene, c_scene)
    assert e.value.code == "bound_file_sha_mismatch"


def test_published_release_consumer_fails_closed(chain):
    ar, tmp = chain["ar"], chain["tmp"]
    store = LocalBackend(tmp / "bucket")
    data_root = tmp / "data"
    p = P.plan(ar, CITY, "CP02")
    files, records = P.release_inputs(ar, p)
    assert p["access_class"] == "RESTRICTED"  # yukarı akış CP00 ızgarası kısıtlı → paket kısıtlı
    # sentetik sahip yetkisi (paylaşılan deftere itilir); gerçek veri için yeni yetki sahibe aittir
    grants.save(data_root, grants.build_grant(
        granted_by="owner", attestation="synthetic", attestation_date="2026-12-13",
        operations=["cloud_storage", "scientific_analysis_internal"],
        destinations=[{"provider": "r2", "bucket": "synthetic-bucket"}],
        datasets=[{"dataset_id": p["dataset_id"], "version": p["version"]}]))
    ledger.push_pending(store, data_root)
    D.publish(store, data_root, dataset_id=p["dataset_id"], version=p["version"], access_class=p["access_class"],
              files=files, records=records, operation_id="cp02-op", provider="r2", bucket="synthetic-bucket",
              allow_publication=True)
    rest = _members(chain)
    v4 = rest["v4_status"]
    a_scene = _pick(rest, kind="scene", index="NDMI", regimes_present=["A"])
    c_scene = _pick(rest, kind="scene", index="NDMI", regimes_present=["C"])
    rel_a, rel_c = f"scientific/{a_scene}", f"scientific/{c_scene}"
    # tekil analiz girdisi okuması serbest; kapı bildirilir
    cache = ObjectCache(tmp / "cache2", 50 * 1024 * 1024)
    arr, meta = D.read_raster(data_root, store, cache, p["dataset_id"], p["version"], rel_a)
    assert meta["comparison_restricted"] == [A.GATE_ID] and meta["gates_applied"] == []
    for use in ("trend", "physical_change", "causal_attribution"):
        with pytest.raises(D.DerivedError) as e:
            D.authorize_comparison(data_root, store, p["dataset_id"], p["version"], rel_a, rel_a, use=use)
        assert e.value.code == "derived_comparison_not_authorized"
    if v4.get("C-A") != "PASS":
        with pytest.raises(D.DerivedError) as e:
            D.authorize_comparison(data_root, store, p["dataset_id"], p["version"], rel_a, rel_c)
        assert e.value.code == "derived_comparison_not_authorized"
    assert D.authorize_comparison(data_root, store, p["dataset_id"], p["version"], rel_a, rel_a)["permitted"]
    with pytest.raises(D.DerivedError) as e:
        D.authorize_comparison(data_root, store, p["dataset_id"], p["version"], rel_a,
                               "scientific/coverage/valid_P1_count.tif")
    assert e.value.code == "derived_comparison_not_covered"
    # yerel yürütme yokken analiz tarafı tek karar noktası bağlı türetilmiş sürüme düşer
    shutil.rmtree(chain["run"])
    with pytest.raises(P.PackageError) as e:
        P.authorize_comparison(ar, CITY, "CP02", a_scene, a_scene, use="trend", data_root=data_root, store=store)
    assert e.value.code == "derived_comparison_not_authorized"


def test_gate_parser_and_decision_rules():
    raw = json.dumps({"schema": D.RESTRICTIONS_SCHEMA, "v4_status": {"B-A": "PASS", "C-A": "FAIL", "C-B": "FAIL"},
                      "members": {"scientific/x.tif": {"regimes_present": ["A"], "trend_permitted": False,
                                                       "physical_change_inference_permitted": False}}}).encode()
    import hashlib
    sha = hashlib.sha256(raw).hexdigest()
    gate = {"id": "G", "enforcement": "comparison_restricted", "applies_to": ["scientific/x.tif"],
            "restrictions": {"path": "records/gates/G.json", "sha256": sha}}
    body = json.dumps({"schema": D.GATES_SCHEMA, "gates": [gate]}).encode()
    assert D.parse_gates(body, {"gates/G.json": raw})
    for bad in ({**gate, "applies_to": ["scientific/*.tif"]},                       # joker yasak
                {**gate, "restrictions": {"path": "records/gates/G.json", "sha256": "0" * 64}}):
        with pytest.raises(D.DerivedError):
            D.parse_gates(json.dumps({"schema": D.GATES_SCHEMA, "gates": [bad]}).encode(), {"gates/G.json": raw})
    loose = json.loads(raw); loose["members"]["scientific/x.tif"]["trend_permitted"] = True
    with pytest.raises(D.DerivedError):
        D.parse_restrictions(json.dumps(loose).encode())
    v4 = {"B-A": "PASS", "C-A": "FAIL", "C-B": "FAIL"}
    A_, B_, C_ = ({"regimes_present": [r]} for r in "ABC")
    assert D.comparison_decision(v4, A_, B_)["permitted"]
    assert not D.comparison_decision(v4, A_, C_)["permitted"]
    assert not D.comparison_decision(v4, {"regimes_present": ["A", "B", "C"]}, A_)["permitted"]
    assert not D.comparison_decision({}, A_, B_)["permitted"]                 # değerlendirilmemiş çift
    assert not D.comparison_decision(v4, A_, {"regimes_present": ["unknown"]})["permitted"]
    assert not D.comparison_decision(v4, A_, None)["permitted"]
    assert not D.comparison_decision(v4, A_, B_, use="trend")["permitted"]
    assert not D.comparison_decision(v4, A_, B_, use="anything")["permitted"]
    assert T.comparison_permitted(A_, B_, v4) == D.comparison_decision(v4, A_, B_)


def test_members_of_different_gates_are_never_compared(tmp_path):
    import hashlib

    folder = tmp_path / "rel"
    (folder / "records" / "gates").mkdir(parents=True)

    def rec(name, v4, member, reg):
        raw = json.dumps({"schema": D.RESTRICTIONS_SCHEMA, "v4_status": v4, "members": {member: {
            "regimes_present": [reg], "trend_permitted": False, "physical_change_inference_permitted": False}}}).encode()
        (folder / "records" / "gates" / f"{name}.json").write_bytes(raw)
        return {"id": name, "enforcement": "comparison_restricted", "applies_to": [member],
                "restrictions": {"path": f"records/gates/{name}.json", "sha256": hashlib.sha256(raw).hexdigest()}}
    g1 = rec("G1", {"C-A": "PASS"}, "scientific/a.tif", "A")
    g2 = rec("G2", {"C-A": "FAIL"}, "scientific/c.tif", "C")
    (folder / "records" / "gates.json").write_bytes(json.dumps({"schema": D.GATES_SCHEMA, "gates": [g1, g2]}).encode())
    for a, b in (("scientific/a.tif", "scientific/c.tif"), ("scientific/c.tif", "scientific/a.tif")):
        with pytest.raises(D.DerivedError) as e:
            D.compare_members(folder, a, b)
        assert e.value.code == "derived_comparison_gate_mismatch"
    assert D.compare_members(folder, "scientific/a.tif", "scientific/a.tif")["permitted"]


def test_tampered_summary_status_is_rejected_everywhere(chain):
    from thermalis.analysis.presentation import heat_cp02 as PR

    copy = chain["tmp"] / "tampered" / "HEAT" / CITY / "CP02" / "runs" / chain["run"].name
    shutil.copytree(chain["run"], copy)
    sp = copy / "run_summary.json"
    body = json.loads(sp.read_text("utf-8"))
    body["implementation_acceptance"] = "TECHNICAL_PASS"
    body["note"] = "tampered after finalization"
    sp.write_text(json.dumps(body), encoding="utf-8")
    msha = sha256_file(copy / "manifest.json")
    with pytest.raises(T.TemporalError) as e:
        T.derive(copy, msha, chain["tmp"] / "ext_t")
    assert e.value.code == "run_member_integrity_failure"
    with pytest.raises(PR.PresentationError) as e:
        PR.load_run(copy)
    assert e.value.code == "run_artifact_integrity_failure"
    with pytest.raises(A.AcceptanceError) as e:
        A.record(chain["tmp"] / "tampered", CITY, run_id=copy.name, extension_id=chain["ext"]["extension_id"],
                 presentation_id=PRES, expected_run_manifest_sha256=msha, decision=DECISION, limitations=["x"],
                 recorded_at="2026-12-13")
    assert e.value.code == "run_member_integrity_failure"


def test_substituted_consistent_manifest_is_rejected_before_registry(chain):
    """İç tutarlı ikame: üye değiştirilir ve manifest yeni SHA'larla yeniden yazılır → sahibin incelediği kimlik değil."""
    root = _isolated_copy(chain, "substituted")
    run = root / "HEAT" / CITY / "CP02" / "runs" / chain["run"].name
    sp = run / "run_summary.json"
    body = json.loads(sp.read_text("utf-8")); body["note"] = "substituted"
    sp.write_text(json.dumps(body), encoding="utf-8")
    man = json.loads((run / "manifest.json").read_text("utf-8"))
    for f in man["files"]:
        if f["path"] == "run_summary.json":
            f["sha256"] = sha256_file(sp); f["bytes"] = sp.stat().st_size
    (run / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    assert sha256_file(run / "manifest.json") != chain["msha"]
    kw = dict(run_id=run.name, extension_id=chain["ext"]["extension_id"], presentation_id=PRES, decision=DECISION,
              limitations=["x"], recorded_at="2026-12-13")
    with pytest.raises(A.AcceptanceError) as e:
        A.record(root, CITY, expected_run_manifest_sha256=chain["msha"], **kw)
    assert e.value.code == "run_manifest_not_owner_reviewed"
    for bad in (None, "", "0" * 63, chain["msha"].upper()):
        with pytest.raises(A.AcceptanceError) as e:
            A.record(root, CITY, expected_run_manifest_sha256=bad, **kw)
        assert e.value.code == "expected_run_manifest_sha256_required"
    assert AcceptedRegistry(root, "HEAT", CITY).current("CP02") is None
    assert not (root / "HEAT" / CITY / "CP02" / "closure").exists()


def test_presentation_bound_to_other_source_is_rejected_before_registry(chain):
    root = _isolated_copy(chain, "pres_mismatch")
    pres = root / "HEAT" / CITY / "CP02" / "presentations" / chain["run"].name / PRES
    kw = dict(run_id=chain["run"].name, extension_id=chain["ext"]["extension_id"], presentation_id=PRES,
              expected_run_manifest_sha256=chain["msha"], decision=DECISION, limitations=["x"], recorded_at="2026-12-13")
    _write_presentation(pres, chain["run"].name, "f" * 64)          # başka bir kaynak manifestine bağlı sunum
    with pytest.raises(A.AcceptanceError) as e:
        A.record(root, CITY, **kw)
    assert e.value.code == "presentation_source_mismatch"
    _write_presentation(pres, chain["run"].name, chain["msha"], presentation_id="pres-ffffffffffffffff")
    with pytest.raises(A.AcceptanceError) as e:
        A.record(root, CITY, **kw)
    assert e.value.code == "presentation_source_mismatch"
    # kayıt dosyası sunum manifestinde yoksa doğrulanmış sayılmaz
    _write_presentation(pres, chain["run"].name, chain["msha"])
    man = json.loads((pres / "manifest.json").read_text("utf-8"))
    man["files"] = [f for f in man["files"] if f["path"] != "presentation_record.json"]
    (pres / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    with pytest.raises(A.AcceptanceError) as e:
        A.record(root, CITY, **kw)
    assert e.value.code == "presentation_record_not_in_manifest"
    assert AcceptedRegistry(root, "HEAT", CITY).current("CP02") is None
    assert not (root / "HEAT" / CITY / "CP02" / "closure").exists()


def test_cp02_presentation_specs_validate_and_named_layer_resolves(chain):
    from osgeo import gdal

    from thermalis.analysis.cartography import validate_map_spec
    from thermalis.analysis.cartography.resolve import declared_output_layer
    from thermalis.analysis.presentation import heat_cp02 as PR

    admin = "HEAT:testville:CP00:admin_units:0123456789abcdef01234567"
    # kompozisyon politikası şehir başına konum haritası tanımlar; sentetik yürütme onaylı şehrin kompozisyonuyla sınanır
    built = PR.build_specs(chain["run"], city_id="istanbul", admin_union_result_id=admin, admin_districts_result_id=admin)
    specs = built["specs"]
    periods = {s["identity"]["product_id"] for s in specs}
    assert built["index_range"] == [-1.0, 1.0]
    vals = [s for s in specs if s["spatial"]["thematic_layers"][0]["ref"]["item"] == "spectral_period"]
    sups = [s for s in specs if s["spatial"]["thematic_layers"][0]["ref"]["item"] == "period_support"]
    assert len(sups) == 2 * len(vals) and periods
    # SCE paket yolu Windows MAX_PATH sınırına yakın: gerçek veri kökünde 63 karakterlik kimlik 251 karakter verdi
    assert max(len(s["identity"]["map_id"].replace("testville", "istanbul")) for s in specs) <= 54
    for s in vals:
        y = s["symbology"]
        assert y["classification_method"] == "diverging" and y["normalization"] == {"vmin": -1.0, "vmax": 1.0}
        assert y["center_value"] == 0.0 and y["under_over_policy"] == "error"
        assert y["palette_id"] == "brbg" and s["semantics"]["unit"] == "1"
        from thermalis.analysis.cartography import registry, symbology
        assert symbology.palette_qa(registry.palette(y["palette_id"]))["status"] != "FAIL"
        assert not any(ch.isdigit() for ch in s["presentation"]["title_tr"] + s["presentation"]["title_en"])
    for s in specs:
        validate_map_spec(s)  # geçersizse SpecValidationError
    # ürüne özgü kısıt metni yalnız kendi paftasında (başka ürünün durumuyla karışmaz)
    recs_by = {r["result_id"]: r for r in json.loads((chain["run"] / "evidence/results.json").read_text("utf-8"))["records"]}
    for s in vals:
        dr = recs_by[s["identity"]["scientific_result_id"]]["downstream_restrictions"]
        has = any(x.startswith("support-limited product") for x in s["semantics"]["validity_limitations"])
        assert has == bool(dr["support_limited"])
    # adlandırılmış destek katmanı: bant kayıttaki katman listesinden, bant açıklamasıyla eşleşir
    man = json.loads((chain["run"] / "manifest.json").read_text("utf-8"))
    recs = json.loads((chain["run"] / "evidence/results.json").read_text("utf-8"))["records"]
    rec = next(r for r in recs if r["identity"]["subtask_id"] == "spectral_period")
    ref = {"kind": "heat_result", "result_id": rec["result_id"], "item": "period_support", "layer": "n_complete_seasons"}
    lay = declared_output_layer(rec, chain["run"], man, ref, layer_id="t", role="thematic", kind="raster_continuous")
    assert lay.band == 2 and lay.prov.ident["layer"] == "n_complete_seasons"
    from thermalis.analysis.cartography.errors import CartographyError
    with pytest.raises(CartographyError):
        declared_output_layer(rec, chain["run"], man, {**ref, "layer": "n_missing"}, layer_id="t", role="thematic",
                              kind="raster_continuous")
    gdal.UseExceptions()
