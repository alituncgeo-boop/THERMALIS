"""CP01 sunumu: sentetik ikinci şehir CP01 yürütmesi → MapSpec → ortak SCE ile çizim + bağımsız doğrulama.

Gerçek veri yok. Ayrıca: SCE genel sonuç-çıktısı bağdaştırıcısı (kayıtta bildirilmeyen öğe reddi, manifest SHA),
sunum politikasının HEAT kimliğinden bağımsızlığı ve paylaşılan LST aralığı.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

pytest.importorskip("pyarrow")

from test_heat_cp01 import FakeData, _cp00, _city  # noqa: E402

from thermalis.analysis.cartography import validate_map_spec  # noqa: E402
from thermalis.analysis.cartography.errors import CartographyError  # noqa: E402
from thermalis.analysis.cartography.resolve import ResolveContext, resolve_map_inputs  # noqa: E402
from thermalis.analysis.heat import cp01  # noqa: E402
from thermalis.analysis.heat.contracts import code_fingerprint  # noqa: E402
from thermalis.analysis.presentation import heat_cp01 as P  # noqa: E402


@pytest.fixture(scope="module")
def done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cp01pres")
    ar = tmp / "analysis_lab"
    _cp00(ar)
    city = _city(tmp)
    out = ar / "HEAT" / "testville" / "CP01" / "runs"
    run = cp01.CP01Run(city_id="testville", source=FakeData(tmp / "cache"), out_root=out, analysis_root=ar,
                       city_config=city, min_free_gib=0.0, log=lambda m: None)
    run.execute()
    return {"tmp": tmp, "ar": ar, "run": run.final}


def test_p01_specs_validate_and_share_one_lst_range(done):
    b = P.build_specs(done["run"], city_id="testville")
    lst = [s for s in b["specs"] if s["identity"]["variable_id"] == "lst_scene"]
    assert len(lst) == 3 and len({json.dumps(s["symbology"]["normalization"]) for s in lst}) == 1
    for s in b["specs"]:
        validate_map_spec(s)
        assert s["semantics"]["scientific_acceptance_status"] == "EXPERIMENTAL:PENDING_OWNER_REVIEW"
        assert s["governance"]["output_class"] == "local_preview" and s["governance"]["approval_refs"] == []
        # tarih harita yüzünde değil: başlıkta yok, map_id/başlık dışı alanlarda var
        assert not any(ch.isdigit() for ch in s["presentation"]["title_en"].replace("Q0", "").replace("Q1", "").replace("Q2", ""))
    r = b["lst_range"]
    assert r["vmin"] == np.floor(r["vmin"]) and r["vmax"] == np.ceil(r["vmax"]) and r["vmin"] < r["vmax"]
    assert all(t["below_vmin"] + t["above_vmax"] <= t["valid_cells"] for t in b["clipped_tails"].values())


def test_p02_generic_result_adapter_inherits_status_access_gate(done):
    b = P.build_specs(done["run"], city_id="testville")
    s = validate_map_spec(next(x for x in b["specs"] if x["identity"]["variable_id"] == "lst_scene"))
    res = resolve_map_inputs(s, ResolveContext(analysis_root=done["ar"]))
    assert res.access["classification"] == "RESTRICTED"
    assert res.statuses["scientific_input_status"] == "EXPERIMENTAL"
    assert res.layers["thematic"].prov.ident["item"] == "lst_scene"
    bad = json.loads(json.dumps(s))
    bad["spatial"]["thematic_layers"][0]["ref"]["item"] = "st_qa_copy"
    bad["spatial"]["upstream_result_refs"][0]["item"] = "st_qa_copy"
    with pytest.raises(CartographyError) as e:
        resolve_map_inputs(validate_map_spec(bad), ResolveContext(analysis_root=done["ar"]))
    assert e.value.code == "result_item_mismatch"


def test_p03_render_through_sce_and_validate(done):
    out_root = done["tmp"] / "carto"
    first = P.build_specs(done["run"], city_id="testville")["specs"]
    want = {first[0]["identity"]["map_id"], first[1]["identity"]["map_id"],
            next(s for s in first if s["identity"]["variable_id"] == "valid_observation_fraction")["identity"]["map_id"]}
    idx = P.render_all(done["run"], city_id="testville", analysis_root=done["ar"], out_root=out_root,
                       index_dir=done["tmp"] / "pres", only=want, log=lambda m: None)
    assert {m["map_id"] for m in idx["maps"]} == want
    for m in idx["maps"]:
        assert m["validation"]["status"] in ("PASS", "WARN"), m["validation"]
        bdir = out_root / m["render"]["bundle"]
        assert (bdir / "manifest.json").is_file()
        names = {p.name for p in bdir.iterdir()}
        assert any(n.startswith("tr-TR_") for n in names) and any(n.startswith("en_") for n in names)
    assert (done["tmp"] / "pres" / "presentation_index.json").is_file()


def test_p05_load_run_rejects_partial_and_unmanifested_paths(done, tmp_path):
    import shutil
    part = tmp_path / ".partial-cp01-20261204T000000Z-abcdef"
    shutil.copytree(done["run"], part)
    with pytest.raises(P.MapSpecError) as e:
        P.load_run(part)
    assert e.value.code == "run_not_completed"
    loaded = P.load_run(done["run"])
    with pytest.raises(P.MapSpecError) as e:
        P._verified(done["run"], "../outside.json", loaded["manifest"])
    assert e.value.code == "run_artifact_integrity_failure"


def test_p06_locator_comes_from_policy_per_city(done):
    pol = P.load_policy()
    assert pol["policy_version"] == 7
    assert pol["final_ratio"]["range"] == [0.0, 1.0] and pol["final_ratio"]["palette_id"] == "batlow"
    assert pol["locator"]["by_city"]["istanbul"] == {"country_code": "TUR", "place": "Istanbul"}
    # sentetik şehrin kayıtlı konum haritası yok → locator None (SCE dürüst engelleyici üretir; uydurma yok)
    for s in P.build_specs(done["run"], city_id="testville")["specs"]:
        assert s["presentation"]["locator"] is None
        validate_map_spec(s)


def test_p07_type7_bounds_interpolate_both_order_statistics():
    """İnceleme bulgusu (PR #24): 49×20 °C + 1×80 °C → tip-7 P98 = 21,2 °C → vmax 22 (alt sıra yalnız 21 verirdi)."""
    step, start = 0.001, -10.0
    v = np.array([20.0] * 49 + [80.0])
    nb = int(round(100.0 / step))
    hist, _ = np.histogram(v, bins=nb, range=(start, start + nb * step))
    lo, hi = P.type7_bounds(hist, 0.98, start, step)
    exact = float(np.quantile(v, 0.98))   # numpy varsayılanı tip 7
    assert exact == pytest.approx(21.2) and lo <= exact <= hi and hi - lo <= step + 1e-9
    assert math.ceil(hi) == 22
    rng = np.random.default_rng(7)
    for _ in range(20):
        w = rng.normal(30, 6, size=int(rng.integers(2, 500)))
        h, _ = np.histogram(w, bins=nb, range=(start, start + nb * step))
        for p in (0.02, 0.5, 0.98):
            lo, hi = P.type7_bounds(h, p, start, step)
            assert lo - 1e-9 <= float(np.quantile(w, p)) <= hi + 1e-9


def test_p08_single_scene_pilot_has_no_comparison_group(done, monkeypatch):
    """İnceleme bulgusu (PR #24): SCE karşılaştırma grubu ≥ 2 pafta ister; tek sahnede grup bildirilmez."""
    orig = P._scene_records
    monkeypatch.setattr(P, "_scene_records", lambda loaded: orig(loaded)[:1])
    specs = P.build_specs(done["run"], city_id="testville")["specs"]
    lst = [s for s in specs if s["identity"]["variable_id"] == "lst_scene"]
    assert len(lst) == 1 and lst[0]["identity"]["comparison_group_id"] is None
    assert lst[0]["symbology"]["comparison_color_policy"] == "not_applicable"
    validate_map_spec(lst[0])


def test_p09_review_specs_use_data_coverage_not_grid_rectangle(done):
    """Gate 1 düzeltmesi (politika v3): çalışma alanı = sahnenin acquisition_support poligonu, veri-kapsamı anlamı,
    geniş atlas, kısa başlık; verilen aralık tüm paftalarda aynı; pilot dışı sahne reddedilir."""
    pids = [P._out(r, "lst_scene")["product_id"] for r in P._scene_records(P.load_run(done["run"]))][:2]
    b = P.build_lst_review_specs(done["run"], city_id="testville", product_ids=pids, vmin=10.0, vmax=40.0,
                                 range_basis={"rule": "test"})
    assert len(b["specs"]) == 2
    for s in b["specs"]:
        validate_map_spec(s)
        sa = next(x for x in s["spatial"]["reference_layers"] if x["role"] == "study_area")
        assert sa["ref"]["item"] == "acquisition_support" and s["spatial"]["study_area_geometry_ref"] == sa["layer_id"]
        assert all(x["ref"]["item"] != "grid_window" for x in s["spatial"]["reference_layers"])
        assert s["presentation"]["study_area_semantics"] == "data_coverage"
        assert s["presentation"]["layout_profile"] == "wide_atlas"
        assert s["symbology"]["normalization"] == {"vmin": 10.0, "vmax": 40.0}
        assert s["identity"]["comparison_group_id"] == "cp01-gate1-review-lst"
        res = resolve_map_inputs(s, ResolveContext(analysis_root=done["ar"]))
        assert res.layers[sa["layer_id"]].prov.ident["item"] == "acquisition_support"
    bad = json.loads(json.dumps(b["specs"][0]))
    bad["presentation"]["study_area_semantics"] = "province"
    with pytest.raises(CartographyError):
        validate_map_spec(bad)
    with pytest.raises(P.MapSpecError) as e:
        P.build_lst_review_specs(done["run"], city_id="testville", product_ids=["LC08_NOT_A_PILOT"], vmin=1.0,
                                 vmax=2.0, range_basis={})
    assert e.value.code == "review_scene_not_in_pilot"
    with pytest.raises(P.MapSpecError):
        P.build_lst_review_specs(done["run"], city_id="testville", product_ids=pids, vmin=5.0, vmax=5.0, range_basis={})


def test_p10_review_maps_render_through_sce(done):
    pids = [P._out(r, "lst_scene")["product_id"] for r in P._scene_records(P.load_run(done["run"]))][:2]
    idx = P.render_lst_review(done["run"], city_id="testville", analysis_root=done["ar"], out_root=done["tmp"] / "rv",
                              index_dir=done["tmp"] / "rvi", product_ids=pids, vmin=10.0, vmax=40.0,
                              range_basis={"rule": "test"}, profile="Q1", log=lambda m: None)
    assert len(idx["maps"]) == 2 and idx["profile"] == "Q1"
    spec = json.loads((done["tmp"] / "rvi" / "mapspecs" / f"{idx['maps'][0]['map_id']}.json").read_text("utf-8"))
    assert spec["masks"]["quality_exclusion_mask"] == "profile_exclusion"
    assert "Q1" in spec["presentation"]["subtitle_tr"] and "Q1" in spec["presentation"]["subtitle_en"]
    for m in idx["maps"]:
        assert m["validation"]["status"] in ("PASS", "WARN"), m["validation"]
        man = (done["tmp"] / "rv" / m["render"]["bundle"] / "manifest.json").read_text("utf-8")
        assert "Veri kapsamı sınırı" in man and "Data coverage boundary" in man
        assert "Çalışma alanı sınırı" not in man and "Study area boundary" not in man


ADM = "HEAT:istanbul:CP00:admin_units:0123456789abcdef01234567"
SEA = "THERMALIS_DATA/TEST_SOURCE/TESTVILLE/SEA_AREAS"


def test_p11_final_specs_clip_to_admin_domain_with_marker_only_locator(done):
    """Politika v4: çalışma alanı = CP00 idari birleşimi (administrative_boundary), ilçeler ikincil bağlam, Q0 (profil
    maskesi yok), başlıkta profil/tarih yok, yalnız yer işaretli konum haritası, ek sınırlılıklar korunur."""
    pids = [P._out(r, "lst_scene")["product_id"] for r in P._scene_records(P.load_run(done["run"]))][:2]
    b = P.build_final_lst_specs(done["run"], city_id="istanbul", product_ids=pids, vmin=18.0, vmax=52.0,
                                range_basis={"rule": "test"}, admin_union_result_id=ADM, admin_districts_result_id=ADM,
                                context_sources=[{"role": "sea", "dataset_id": SEA, "version": "1.0.0"}],
                                extra_limitations=["inherited limitation"])
    pol = P.load_policy()["final_lst"]
    assert b["profile"] == "Q0" and len(b["specs"]) == 2
    for s in b["specs"]:
        validate_map_spec(s)
        roles = {x["role"]: x for x in s["spatial"]["reference_layers"] if not x.get("context_fallback")}
        assert roles["study_area"]["ref"]["item"] == "admin_union_domain"
        assert roles["admin_district"]["ref"]["item"] == "admin_districts"
        assert roles["sea"]["ref"] == {"kind": "data_source", "dataset_id": SEA, "version": "1.0.0"}
        assert roles["sea"]["ref"] in s["spatial"]["input_dataset_refs"]
        # v5: deniz adları HD10 ADI alanından; kısa lejant; yedek bağlam yalnız politikadaki kayıt kaynaklarıyla
        assert roles["sea"]["label_field"] == pol["sea_label_field"]
        assert s["presentation"]["annotation_policy"] == "names_from_context"
        assert s["presentation"]["legend_variant"] == "concise"
        # v6: NE 1:10m yedek zemin underlay kipinde; renk çubuğu gerçek normalizasyon uçlarını etiketler
        assert s["presentation"]["context_fallback_mode"] == pol["context_fallback"]["mode"] == "underlay"
        assert s["presentation"]["legend_range_endpoints"] is True
        assert set(pol["context_fallback"]["resources"].values()) == {"natural_earth.ocean_10m", "natural_earth.land_10m"}
        fb ={x["role"]: x["ref"] for x in s["spatial"]["reference_layers"] if x.get("context_fallback")}
        assert {r: ref["resource_id"] for r, ref in fb.items()} == pol["context_fallback"]["resources"]
        assert all(ref["clip_lonlat"] == pol["context_fallback"]["by_city"]["istanbul"]["clip_lonlat"]
                   and ref in s["spatial"]["input_dataset_refs"] for ref in fb.values())
        assert s["presentation"]["study_area_semantics"] == "administrative_boundary"
        assert s["masks"]["quality_exclusion_mask"] == "not_applicable"
        assert (s["presentation"]["title_tr"], s["presentation"]["title_en"]) == (pol["title_tr"], pol["title_en"])
        assert s["presentation"]["subtitle_tr"] is None and s["presentation"]["subtitle_en"] is None
        assert s["presentation"]["locator"] == {"country_code": "TUR", "place": "Istanbul", "frame_outline": "none"}
        assert "inherited limitation" in s["semantics"]["validity_limitations"]
        assert pol["study_area"] in s["semantics"]["validity_limitations"]
        assert s["identity"]["comparison_group_id"] == pol["comparison_group"]
        assert "-lst-q0-" in s["identity"]["map_id"]
    for t in (pol["title_tr"], pol["title_en"]):
        assert not any(ch.isdigit() for ch in t) and "Q0" not in t
    with pytest.raises(P.MapSpecError) as e:
        P.build_final_lst_specs(done["run"], city_id="istanbul", product_ids=pids, vmin=1.0, vmax=2.0, range_basis={},
                                admin_union_result_id="a", admin_districts_result_id="a",
                                context_sources=[{"role": "hillshade", "dataset_id": "D", "version": "1"}])
    assert e.value.code == "invalid_context_role"


def test_p12_od2_operation_comes_only_from_an_accepted_owner_decision():
    from pathlib import Path
    dec = json.loads((Path(cp01.__file__).resolve().parent / "resources" / "owner_decisions" / "istanbul.json")
                     .read_text(encoding="utf-8"))["decisions"]["OD-2"]
    op = P.od2_authorized_operation(dec, "crs:target")
    assert op["source_crs_id"] == dec["authorized_operation"]["source_crs_id"] and op["target_crs_id"] == "crs:target"
    assert op["proj_pipeline"].startswith("+proj=pipeline") and op["decision_status"] == "ACCEPTED_FIT_FOR_PURPOSE"
    assert op["authorized_applications"] == ["city_scale_thermal_mapping"]
    from thermalis.analysis.cartography.resolve import validate_authorized_operation
    validate_authorized_operation(op)
    with pytest.raises(P.MapSpecError) as e:
        P.od2_authorized_operation(dec["supersedes"], "crs:target")   # v1: UNRESOLVED
    assert e.value.code == "od2_not_accepted"


def test_p13_ratio_sheet_only_from_production_support_and_same_composition(done, tmp_path):
    from test_analysis_execution_matrix import _decisions
    with pytest.raises(P.MapSpecError) as e:
        P.build_final_ratio_spec(done["run"], city_id="istanbul", admin_union_result_id=ADM, admin_districts_result_id=ADM)
    assert e.value.code == "ratio_map_requires_production_support"
    from thermalis.analysis.presentation import heat_cp01_production as PP
    with pytest.raises(PP.PresentationError) as e:
        PP.presentation_inputs(done["run"], city_id="testville", analysis_root=done["ar"])
    assert e.value.code == "presentation_requires_production_run"
    src = FakeData(tmp_path / "cache")
    run = cp01.CP01Run(city_id="testville", source=src, out_root=tmp_path / "out", analysis_root=done["ar"],
                       city_config=_city(tmp_path), min_free_gib=0.0, log=lambda m: None, mode="production",
                       cp00_run_id="cp00-test", cp01_decisions=_decisions(tmp_path, src))
    run.execute()
    b = P.build_final_ratio_spec(run.final, city_id="istanbul", admin_union_result_id=ADM, admin_districts_result_id=ADM,
                                 context_sources=[{"role": "sea", "dataset_id": SEA, "version": "1.0.0"}])
    s = b["spec"]
    validate_map_spec(s)
    pol = P.load_policy()
    fr = pol["final_ratio"]
    assert pol["policy_version"] == b["policy"]["version"] == 7
    assert s["symbology"]["palette_id"] == "batlow" and s["symbology"]["normalization"] == {"vmin": 0.0, "vmax": 1.0}
    assert s["symbology"]["under_over_policy"] == "error"     # oran 0..1 dışına çıkamaz; uç renk gizlemesi yok
    assert (s["presentation"]["title_tr"], s["presentation"]["title_en"]) == (fr["title_tr"], fr["title_en"])
    assert s["spatial"]["thematic_layers"][0]["ref"]["item"] == "valid_observation_fraction"
    assert fr["denominator"] in s["semantics"]["validity_limitations"]
    assert s["presentation"]["study_area_semantics"] == "administrative_boundary"
    assert s["presentation"]["context_fallback_mode"] == "underlay" and s["identity"]["comparison_group_id"] is None
    n = len(json.loads((run.final / "evidence/results.json").read_text("utf-8"))["records"][-1]["identity"]["temporal"]["scenes"])
    assert f"-{n}scenes-" in s["identity"]["map_id"]


def test_p04_presentation_is_outside_heat_identity():
    from pathlib import Path
    heat_dir = Path(cp01.__file__).resolve().parent
    # HEAT kod parmak izi yalnız heat/ altındaki .py/.json dosyalarını kapsar; sunum kodu ve politikası orada değildir
    for p in (Path(P.__file__).resolve(), (P.RESOURCES / P.POLICY_FILE).resolve()):
        assert not p.is_relative_to(heat_dir), p
    assert code_fingerprint() == code_fingerprint(heat_dir)
