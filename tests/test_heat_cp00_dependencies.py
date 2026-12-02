"""CP00 — bildirimsel bağımlılık modeli testleri (T00.5 ve yöntem belgesindeki yalıtım durumları)."""

from __future__ import annotations

import copy

import pytest

from thermalis.analysis.heat.dependencies import DependencyError, Graph, load_methodology, stale_results

METH = load_methodology()
G = Graph(METH)
ALL = {s: True for s in METH["sources"]}


def _state(**missing):
    avail = dict(ALL)
    for s in missing:
        avail[s] = False
    return G.evaluate(avail)


def _blocked(state, node):
    return state[node]["development"] == "BLOCKED"


def test_checkpoint_catalog_is_exact():
    ids = [c["id"] for c in METH["checkpoints"]]
    assert ids == [f"CP{i:02d}" for i in range(24)]
    titles = {c["id"]: c["title"] for c in METH["checkpoints"]}
    assert titles["CP00"] == "Scientific Foundation" and titles["CP23"] == "Human Thermal Stress / UTCI"
    assert {n["cp"] for n in METH["nodes"]} == set(ids)


def test_graph_is_acyclic_and_cycle_detected():
    assert len(G.order) == len(G.nodes)
    bad = copy.deepcopy(METH)
    node = next(n for n in bad["nodes"] if n["id"] == "CP01.scene_lst")
    node["inputs"].append(["node", "CP03.A_monthly", "mandatory"])
    with pytest.raises(DependencyError, match="cycle_detected"):
        Graph(bad)


def test_unknown_references_rejected():
    bad = copy.deepcopy(METH)
    bad["nodes"][0]["inputs"].append(["source", "does_not_exist", "mandatory"])
    with pytest.raises(DependencyError):
        Graph(bad)


def test_all_available_nothing_blocked():
    st = _state()
    assert not [n for n, s in st.items() if s["development"] == "BLOCKED"]


def test_T00_5_missing_sensor_blocks_only_dependants():
    st = _state(modis_lst_8day=True)
    assert _blocked(st, "CP04.modis") and _blocked(st, "CP04.unit")
    for n in ("CP01.scene_lst", "CP03.B_annual_period", "CP10.D_persistence", "CP17.B_score", "CP05.s3_modern"):
        assert not _blocked(st, n), n
    # MODIS veya S3'ten biri yeterli (alternatif grup)
    assert not _blocked(st, "CP20.A_matches") and not _blocked(st, "CP09.B_coarse")


def test_methodology_isolation_cases():
    assert not _blocked(_state(met_reanalysis_hourly=True), "CP01.scene_lst")               # CP03-D ← CP06, CP01 değil
    assert _blocked(_state(met_reanalysis_hourly=True), "CP03.D_representativeness")
    assert not _blocked(_state(met_reanalysis_hourly=True), "CP03.B_annual_period")
    s = _state(s2_l2a_2026=True)
    assert _blocked(s, "CP02.s2_spectral") and not _blocked(s, "CP02.landsat_spectral")    # S2 yok → Landsat sürer
    s = _state(s3_slstr_lst_historical=True)
    assert _blocked(s, "CP05.s3_historical") and not _blocked(s, "CP05.s3_modern") and not _blocked(s, "CP05.unit")
    s = _state(roads=True)
    assert _blocked(s, "CP12.B_roads") and not _blocked(s, "CP12.A_buildings") and not _blocked(s, "CP12.C_facilities")
    assert not _blocked(s, "CP08.A_buildings") and _blocked(s, "CP08.A_roads")
    s = _state(landcover_glc_fcs30d=True, landcover_esri_io=True)
    assert _blocked(s, "CP07.A_transitions") and _blocked(s, "CP09.A_masks")
    # birincil 2021 yerleşim maskesi yok → CP11-A gerçek çıktısı engelli; doğrulanmamış bina alternatifi grubu karşılamaz
    assert _blocked(s, "CP11.A_population") and s["CP11.A_population"]["method_development"] == "SYNTHETIC_FIXTURES_ONLY"
    assert s["CP11.A_population"]["upstream_result_readiness"] == "BLOCKED_UPSTREAM"
    assert _blocked(s, "CP11.B_exposure") and _blocked(s, "CP17.B_score")
    assert not _blocked(s, "CP03.B_annual_period") and not _blocked(s, "CP12.A_buildings")
    s = _state(met_station_observations=True)
    assert _blocked(s, "CP22.nsat") and not _blocked(s, "CP01.scene_lst") and not _blocked(s, "CP19.A_registry")


def test_station_data_does_not_remove_independent_validation_blocker():
    s = _state(independent_met_stations=True)  # istasyon gözlemleri var, bağımsız doğrulama kanıtı yok
    assert s["CP22.nsat"]["development"] == "CAN_START_METHOD_DEVELOPMENT"
    assert s["CP22.nsat"]["output_status"] == "BLOCKED_VALIDATION"
    assert s["CP22.nsat"]["independent_validation_readiness"] == "BLOCKED_VALIDATION"


def test_unsupported_reader_is_not_missing_data():
    st = {k: "available" for k in METH["sources"]}
    st["modis_lst_8day"] = "unreadable"
    s = G.evaluate(st)
    assert s["CP04.modis"]["mandatory_input_readiness"] == "BLOCKED_READER_UNSUPPORTED"
    assert s["CP04.modis"]["output_status"] == "NOT_RUN" and s["CP04.modis"]["blocking_reasons"] == ["UNSUPPORTED_READER"]
    assert s["CP04.unit"]["blocking_reasons"] == ["UPSTREAM:UNSUPPORTED_READER"]
    st["modis_lst_8day"] = "missing"
    s2 = G.evaluate(st)
    assert s2["CP04.modis"]["mandatory_input_readiness"] == "BLOCKED_MISSING_DATA" and s2["CP04.modis"]["output_status"] == "BLOCKED_MISSING_DATA"


def test_regional_reanalysis_utci_branch_is_separate_from_local_thermal_stress():
    st = {k: "available" for k in METH["sources"]}
    st["tmrt_radiation"] = "missing"
    st["independent_met_stations"] = "missing"
    s = G.evaluate(st)
    assert _blocked(s, "CP23.utci")                                  # yerel fiziksel model: yerel radyant ortam yok
    assert not _blocked(s, "CP23.regional_reanalysis_utci")          # bölgesel ürün ayrı dal
    assert s["CP23.regional_reanalysis_utci"]["output_status"] == "BLOCKED_VALIDATION"
    st["reanalysis_heat_indices"] = "unreadable"
    assert G.evaluate(st)["CP23.regional_reanalysis_utci"]["mandatory_input_readiness"] == "BLOCKED_READER_UNSUPPORTED"


def test_cross_crs_flags_only_on_overlay_families():
    assert G.nodes["CP03.unit"]["cross_crs"] and G.nodes["CP10.ABC_hotspots"]["cross_crs"]
    assert not G.nodes["CP01.scene_lst"]["cross_crs"] and not G.nodes["CP03.B_annual_period"]["cross_crs"]
    assert not G.nodes["CP00.admin_units"]["cross_crs"] and not G.nodes["CP00.domain"]["cross_crs"]


def test_cp16_cp15_not_shpi_inputs_and_research_optional_for_delivery():
    shpi_inputs = {e.ref for e in G.inputs_of("CP17.A_components")}
    assert not any("CP16" in r or "CP15" in r for r in shpi_inputs)
    s = _state(air_quality=True, validated_park_identity=True, independent_met_stations=True, tmrt_radiation=True,
               independent_fine_thermal=True, modis_lst_8day=True, s3_slstr_lst_modern=True)
    assert not _blocked(s, "CP17.B_score") and not _blocked(s, "CP19.A_registry") and not _blocked(s, "CP19.B_profiles")
    assert _blocked(s, "CP16.A_air_daily") and _blocked(s, "CP23.utci")


def test_validation_requirement_blocks_acceptance_not_development():
    s = _state(validated_park_identity=True)
    assert s["CP15.A_park_cooling"]["development"] == "CAN_START_METHOD_DEVELOPMENT"
    assert s["CP15.A_park_cooling"]["output_status"] == "BLOCKED_VALIDATION"


def test_optional_missing_degrades_only():
    s = _state(dsm=True)
    assert not _blocked(s, "CP08.A_context") and "source:dsm" in s["CP08.A_context"]["missing_optional_or_alternative"]


def _aff(kind):
    a = G.affected_by_change_kind(kind)
    return a["definite"], a["potential"]


def test_change_impact_matches_annex_b():
    d, p = _aff("landsat_st_new_scene")
    assert {"CP01.scene_lst", "CP03.B_annual_period", "CP09.B_suhi", "CP10.D_persistence", "CP17.B_score", "CP19.A_registry"} <= d
    assert not {"CP08.A_buildings", "CP11.A_population", "CP13.demo", "CP14.A_green", "CP14.B_local_fraction"} & (d | p)
    d, p = _aff("meteorology")
    assert {"CP06.events", "CP03.D_representativeness", "CP16.B_joint_events"} <= d
    assert "CP01.scene_lst" not in d | p and "CP11.A_population" not in d | p and "CP17.B_score" not in d | p
    d, p = _aff("population")
    assert {"CP11.A_population", "CP13.demo", "CP14.C_adaptive_capacity", "CP15.B_reach_population", "CP17.B_score"} <= d
    assert not {"CP03.B_annual_period", "CP10.D_persistence", "CP15.A_park_cooling", "CP14.B_local_fraction"} & (d | p)
    d, p = _aff("modis_or_s3")
    assert "CP17.B_score" not in d | p and "CP01.scene_lst" not in d | p     # Landsat SHPI değişmez


def test_unrelated_change_isolated_and_potential_vs_definite():
    d, p = _aff("air_quality")
    assert {"CP16.A_air_daily", "CP16.B_joint_events"} <= d and "CP17.B_score" not in d | p
    d, p = _aff("buildings_roads_facilities")
    assert "CP12.C_facilities" in d and "CP17.B_score" in p and "CP17.B_score" not in d  # yalnız etkin yerleşim yolu ise


def test_boundary_only_and_grid_updates():
    d, _ = _aff("admin_boundary_attributes")
    assert {"CP00.admin_units", "CP03.unit", "CP11.A_population", "CP13.demo", "CP17.B_score"} <= d
    assert not {"CP00.domain", "CP01.scene_lst", "CP03.B_annual_period", "CP10.ABC_hotspots"} & d  # raster korunur
    d, _ = _aff("admin_boundary_geometry")
    assert {"CP00.domain", "CP09.A_masks", "CP10.ABC_hotspots"} <= d and "CP01.scene_lst" not in d
    d, _ = _aff("grid_definition")
    assert {"CP00.grids", "CP01.scene_lst", "CP02.landsat_spectral"} <= d and "CP06.events" not in d


def test_result_records_source_change_transitive_and_history_preserved():
    recs = [{"result_id": "A", "inputs": [{"dataset_id": "LANDSAT", "content_id": "c1"}], "upstream_result_ids": []},
            {"result_id": "B", "inputs": [], "upstream_result_ids": ["A"]},
            {"result_id": "C", "inputs": [], "upstream_result_ids": ["B"]},
            {"result_id": "M", "inputs": [{"dataset_id": "MET", "content_id": "m1"}], "upstream_result_ids": []}]
    out = stale_results(recs, ["LANDSAT"])
    assert out["stale_for_current_use"] == ["A", "B", "C"] and out["historical_records_modified"] == 0
    assert stale_results(recs, ["MET"])["stale_for_current_use"] == ["M"]
    assert stale_results(recs, ["B"])["stale_for_current_use"] == ["B", "C"]
    assert recs[0]["inputs"][0]["content_id"] == "c1"  # kayıtlar değişmedi
