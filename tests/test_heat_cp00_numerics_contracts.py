"""CP00 — sayısal sözleşme ve sonuç kimliği testleri (elle hesaplanmış beklenen değerler)."""

from __future__ import annotations

import math

import pytest

from thermalis.analysis.heat import numerics as nm
from thermalis.analysis.heat.contracts import (CanonicalError, InputPin, ResultSpec, canonical_json, code_fingerprint,
                                               environment_fingerprint, fingerprint, result_record)


# --- sayısal ---------------------------------------------------------------------------------------------------------

def test_area_weighted_mean_known_value():
    # (30·40 + 40·60) / 100 = 36  (yöntem T12.1 ile aynı aritmetik)
    r = nm.area_weighted_mean([30.0, 40.0], [40.0, 60.0])
    assert r.value == pytest.approx(36.0, abs=1e-12) and r.valid_denominator == 100.0 and r.n_valid == 2


def test_area_weighted_mean_missing_values_excluded_and_zero_denominator_undefined():
    r = nm.area_weighted_mean([10.0, None, 30.0], [1.0, 5.0, 1.0])
    assert r.value == pytest.approx(20.0) and r.valid_denominator == 2.0  # eksik değer paydaya girmez
    z = nm.area_weighted_mean([None, 5.0], [3.0, 0.0])
    assert z.value is None and z.status == "undefined_zero_denominator"  # 0 DEĞİL


def test_invalid_inputs_rejected():
    with pytest.raises(ValueError):
        nm.area_weighted_mean([math.nan], [1.0])
    with pytest.raises(ValueError):
        nm.area_weighted_mean([1.0], [-1.0])


def test_weighted_quantile_first_reach_rule():
    # değerler 10,20,30,40; ağırlık 1,1,1,1 → q=0.5 hedef 2 → kümülatif 2'ye ilk ulaşan 20 (enterpolasyon yok)
    assert nm.area_weighted_quantile([40, 10, 30, 20], [1, 1, 1, 1], 0.5).value == 20
    # ağırlıklar 1,1,1,7 → q=0.9 hedef 9 → kümülatif 1,2,3,10 → 40
    assert nm.area_weighted_quantile([10, 20, 30, 40], [1, 1, 1, 7], 0.9).value == 40
    # q=0.3, ağırlık 7,1,1,1 → ilk değer
    assert nm.area_weighted_quantile([10, 20, 30, 40], [7, 1, 1, 1], 0.3).value == 10
    assert nm.area_weighted_quantile([None], [1], 0.5).value is None


def test_temporal_type7_and_even_median():
    assert nm.median([30, 32, 34, 36]) == 33  # yöntem T03.2
    assert nm.median([30, 32, 40]) == 32      # yöntem T03.1
    # tip 7: x=[1,2,3,4], q=0.9 → h=2.7 → 3 + 0.7·1 = 3.7
    assert nm.temporal_quantile_type7([4, 1, 3, 2], 0.9) == pytest.approx(3.7)
    assert nm.temporal_quantile_type7([None, None], 0.5) is None


def test_tolerances_quantity_specific():
    assert nm.close_double(1.0, 1.0 + 9e-7) and not nm.close_double(1.0, 1.0 + 2e-6)
    assert nm.close_double(0.0, 9e-9) and not nm.close_double(0.0, 2e-8)
    assert nm.close_float32_temperature(29.66090, 29.66095) and not nm.close_float32_temperature(29.66, 29.6602)
    assert nm.population_tolerance(15_840_886) == pytest.approx(0.015840886)
    assert nm.population_conserved(1000.0 + 5e-7, 1000.0) and not nm.population_conserved(1000.001, 1000.0)


def test_area_error_budget_is_defined_from_inputs():
    b = nm.AreaErrorBudget(coordinate_resolution_m=1e-4, perimeter_total_m=1_000_000.0, area_total_m2=5e9)
    assert b.tolerance_m2 == pytest.approx(100.0 + 5.0)


# --- kanonik serileştirme ve kimlik --------------------------------------------------------------------------------

def test_canonical_json_deterministic_and_unicode_normalized():
    a = {"b": 1, "a": [1.5, "İ"], "c": -0.0}
    b = {"c": 0.0, "a": [1.5, "I\u0307"], "b": 1}  # NFD 'İ' → NFC
    assert canonical_json(a) == canonical_json(b)
    assert canonical_json({"x": 1}) != canonical_json({"x": 1.0})  # tip korunur
    for bad in (math.nan, math.inf, {1: 2}, {"s": {1, 2}}):
        with pytest.raises(CanonicalError):
            canonical_json(bad if isinstance(bad, dict) else {"v": bad})


PIN = InputPin(dataset_id="D/A", package_version="1.0.0", dataset_version="1.0.0", content_id="c" * 64)


def _spec(**kw):
    base = dict(analysis_id="HEAT", checkpoint_id="CP00", subtask_id="t", metric_id="m", city_id="testville",
                quantity="q", unit="m2", spatial_support="polygon", evidence_kind="derived", inputs=(PIN,),
                method={"name": "x", "version": 1}, parameters={"p": 1}, grid_ref="grid:a", crs_ref="crs:a",
                code={"sha256": "code"}, environment={"sha256": "env"})
    base.update(kw)
    return ResultSpec(**base)


def test_identical_inputs_identical_identity_and_changes_propagate():
    a = _spec()
    assert a.computation_fingerprint() == _spec().computation_fingerprint()
    assert a.result_id() == _spec().result_id()
    for change in (dict(parameters={"p": 2}), dict(upstream_result_ids=("HEAT:x",)), dict(grid_ref="grid:b"),
                   dict(inputs=(InputPin("D/A", "1.0.1", "1.0.1", "d" * 64),)), dict(code={"sha256": "code2"}),
                   dict(boundary_version="b2")):
        assert _spec(**change).computation_fingerprint() != a.computation_fingerprint(), change


def test_input_order_does_not_change_identity():
    p2 = InputPin("D/B", "1", "1", "e" * 64)
    assert _spec(inputs=(PIN, p2)).computation_fingerprint() == _spec(inputs=(p2, PIN)).computation_fingerprint()


def test_volatile_fields_and_language_rejected_from_identity():
    for k in ("language", "run_id", "started_at", "work_dir", "labels"):
        with pytest.raises(ValueError):
            _spec(parameters={k: "x"})


def test_timestamps_paths_language_do_not_change_identity():
    a = _spec()
    r1 = result_record(a, run_id="run-2026-01-01T00:00:00Z-/tmp/aaa", status="PASS_WITH_LIMITATIONS")
    r2 = result_record(a, run_id="run-2026-12-31T23:59:59Z-C:/tmp/bbb", status="PASS_WITH_LIMITATIONS")
    assert r1["computation_fingerprint"] == r2["computation_fingerprint"] and r1["run_id"] != r2["run_id"]
    assert r1["publication_id"] is None and r1["approval_status"] == "PENDING_OWNER_REVIEW"


def test_missing_content_fingerprint_rejected():
    with pytest.raises(ValueError):
        _spec(inputs=(InputPin("D/A", "1", "1", None),)).computation_fingerprint()


def test_output_content_identity_separate_from_computation_identity(tmp_path):
    from thermalis.analysis.heat.contracts import sha256_file
    a = _spec()
    f1 = tmp_path / "o1.json"; f1.write_text("{\"v\": 1}", encoding="utf-8")
    f2 = tmp_path / "o2.json"; f2.write_text("{\"v\": 2}", encoding="utf-8")
    r1 = result_record(a, run_id="r1", status="PASS", outputs=[{"path": "o1.json", "sha256": sha256_file(f1)}])
    r2 = result_record(a, run_id="r2", status="PASS", outputs=[{"path": "o2.json", "sha256": sha256_file(f2)}])
    assert r1["computation_fingerprint"] == r2["computation_fingerprint"]
    assert r1["outputs"][0]["sha256"] != r2["outputs"][0]["sha256"]


def test_status_dimensions_are_separate():
    with pytest.raises(ValueError):
        result_record(_spec(), run_id="r", status="OWNER_APPROVED")
    rec = result_record(_spec(), run_id="r", status="BLOCKED_MISSING_DATA")
    assert {rec["scientific_status"], rec["approval_status"], rec["publication_status"]} == {
        "BLOCKED_MISSING_DATA", "PENDING_OWNER_REVIEW", "NOT_PUBLISHED"}


def test_acceptance_gate_is_enforced_not_displayed():
    from thermalis.analysis.heat.acceptance import AcceptanceGateError, gates, load_owner_decisions
    from thermalis.analysis.heat.dependencies import Graph, load_methodology
    g = Graph(load_methodology())
    dec = load_owner_decisions("istanbul")
    od2 = dec["decisions"]["OD-2"]
    # OD-2 v2 amaca uygun kabul; v1 (CP00 kapanışı) kayıtta korunur; hiçbir aile kendiliğinden serbest değildir
    assert od2["status"] == "ACCEPTED_FIT_FOR_PURPOSE" and od2["version"] == 2 and od2["released_families"] == []
    assert od2["supersedes"]["status"] == "UNRESOLVED" and od2["supersedes"]["version"] == 1
    assert dec["cp00_acceptance"]["dimensions"]["geodetic_evidence"] == "UNRESOLVED"  # tarihsel kapanış değişmedi
    gt = gates(g, dec, cross_crs_unresolved=True)
    cross = next(n for n, d in g.nodes.items() if d.get("cross_crs") and d["cp"] != "CP00")
    assert gt[cross]["ceiling"] == "INSUFFICIENT_EVIDENCE" and not gt[cross]["approval_allowed"]
    spec = _spec(checkpoint_id=g.nodes[cross]["cp"])
    for status in ("PASS", "PASS_WITH_LIMITATIONS"):
        with pytest.raises(AcceptanceGateError):
            result_record(spec, run_id="r", status=status, gate=gt[cross])
    with pytest.raises(AcceptanceGateError):  # engelli ailenin sahip onayı reddedilir
        result_record(spec, run_id="r", status="INSUFFICIENT_EVIDENCE", approval="OWNER_APPROVED", gate=gt[cross])
    rec = result_record(spec, run_id="r", status="INSUFFICIENT_EVIDENCE", gate=gt[cross])
    assert any(x.startswith("OD-2:") for x in rec["limitations"]) and rec["acceptance_gate"]["ceiling"] == "INSUFFICIENT_EVIDENCE"
    with pytest.raises(AcceptanceGateError):  # CP01+ için kapı zorunlu
        result_record(_spec(checkpoint_id="CP01"), run_id="r", status="PASS")
    # yerel Landsat CP01 sahne LST: çapraz-CRS engeli yok; grid kapsamı (OD-3) sınırlaması → en fazla PASS_WITH_LIMITATIONS
    lst = gt["CP01.scene_lst"]
    assert lst["ceiling"] == "PASS_WITH_LIMITATIONS" and lst["approval_allowed"]
    assert [c["decision"] for c in lst["constraints"]] == ["OD-3"]
    assert [c["decision"] for c in gt["CP03.A_monthly"]["constraints"]] == ["OD-3"]  # geçişli miras
    with pytest.raises(AcceptanceGateError):
        result_record(_spec(checkpoint_id="CP01"), run_id="r", status="PASS", gate=lst)
    # arazi sınıflamasını (CP00.domain) tüketen her aile OD-4 taşır
    land = g.affected(["node:CP00.domain"])
    assert all(any(c["decision"] == "OD-4" for c in gt[n]["constraints"]) for n in (land["definite"] | land["potential"]) - {"CP00.domain"})
    # geodezik kanıt sağlanınca (çözülmüş) çapraz-CRS tavanı kalkar
    assert gates(g, dec, cross_crs_unresolved=False)[cross]["ceiling"] != "INSUFFICIENT_EVIDENCE"
    assert any("city-scale Landsat thermal mapping" in x for x in gt[cross]["required_limitations"])
    assert gt[cross]["constraints"][0]["decision_status"] == "ACCEPTED_FIT_FOR_PURPOSE"


def test_od2_fit_for_purpose_releases_only_listed_families():
    """Amaca uygun OD-2: yalnız açıkça listelenen aile (ve yalnız ondan türeyenler) PASS_WITH_LIMITATIONS; listelenmeyen
    çapraz-CRS aileden türeyen her aile engelli kalır; bilinmeyen aile adı reddedilir; v1 (UNRESOLVED) davranışı aynı."""
    import copy
    from thermalis.analysis.heat.acceptance import AcceptanceGateError, gates, load_owner_decisions
    from thermalis.analysis.heat.dependencies import Graph, load_methodology
    g = Graph(load_methodology())
    dec = load_owner_decisions("istanbul")
    seeds = sorted(n for n, d in g.nodes.items() if d.get("cross_crs") and d["cp"] != "CP00")
    base = gates(g, dec, cross_crs_unresolved=True)
    assert all(base[s]["ceiling"] == "INSUFFICIENT_EVIDENCE" for s in seeds)
    v1 = copy.deepcopy(dec); v1["decisions"]["OD-2"] = dec["decisions"]["OD-2"]["supersedes"]
    g1 = gates(g, v1, cross_crs_unresolved=True)
    assert {n: x["ceiling"] for n, x in g1.items()} == {n: x["ceiling"] for n, x in base.items()}
    # bir aileyi serbest bırak: yalnız o ve yalnız-ondan-türeyenler yükselir
    def downstream(nodes):
        a = g.affected([f"node:{n}" for n in nodes])
        return a["definite"] | a["potential"]
    pick = next(s for s in seeds if s not in downstream([x for x in seeds if x != s]))
    rel = copy.deepcopy(dec); rel["decisions"]["OD-2"]["released_families"] = [pick]
    gr = gates(g, rel, cross_crs_unresolved=True)
    assert gr[pick]["ceiling"] == "PASS_WITH_LIMITATIONS" and gr[pick]["approval_allowed"]
    assert all(gr[s]["ceiling"] == "INSUFFICIENT_EVIDENCE" for s in seeds if s != pick)
    bad = copy.deepcopy(dec); bad["decisions"]["OD-2"]["released_families"] = ["CP99.nothing"]
    with pytest.raises(AcceptanceGateError):
        gates(g, bad, cross_crs_unresolved=True)


def test_owner_decision_record_is_city_scoped(tmp_path):
    from thermalis.analysis.heat.acceptance import AcceptanceGateError, load_owner_decisions
    assert load_owner_decisions("nowhere")["decisions"] == {}
    p = tmp_path / "x.json"
    p.write_text('{"city_id": "other", "decisions": {}}', encoding="utf-8")
    with pytest.raises(AcceptanceGateError):
        load_owner_decisions("istanbul", p)


def test_code_and_environment_fingerprints_are_stable_and_path_free():
    c1, c2 = code_fingerprint(), code_fingerprint()
    assert c1 == c2 and c1["files"] > 5
    env = environment_fingerprint()
    assert set(env["components"]) == {"python", "os_family", "gdal", "proj", "geos", "numpy"}
    assert ":\\" not in canonical_json(env) and fingerprint(env["components"]) == env["sha256"]
