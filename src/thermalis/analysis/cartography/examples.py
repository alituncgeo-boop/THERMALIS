"""Örnek MapSpec üreticileri (yalnız SENTETİK fikstürler). Testler, pilotlar ve belgeler aynı kaynağı kullanır.

Buradaki eşikler ve sınıflar yalnız motoru sınamak için seçilmiş GÖSTERİM değerleridir; bilimsel eşik değildir.
"""

from __future__ import annotations

import copy
from typing import Any

from .spec import SCHEMA

SYN_LIMITATION = "synthetic test data; not a scientific observation"
SYN_ATTRIBUTION = [{"tr": "Sentetik test verisi (CC0; gerçek gözlem değildir)",
                    "en": "Synthetic test data (CC0; not real observations)"}]

VARIABLES: dict[str, dict[str, Any]] = {
    "lst": {
        "semantics": {"quantity_kind": "land_surface_temperature", "quantity_semantics": "interval_sequential",
                      "unit": "degC"},
        "symbology": {"classification_method": "fixed_thresholds",
                      "class_breaks": [20.0, 22.5, 25.0, 27.5, 30.0, 32.5, 35.0, 37.5],
                      "open_ended": {"low": True, "high": True}, "palette_id": "inferno",
                      "under_over_policy": "not_applicable", "valid_range": [-40.0, 80.0]},
        "title": ("Sentetik Yüzey Sıcaklığı Dağılımı", "Synthetic Land Surface Temperature Distribution"),
    },
    "lst_continuous": {
        "fixture": "lst",
        "semantics": {"quantity_kind": "land_surface_temperature", "quantity_semantics": "interval_sequential",
                      "unit": "degC"},
        "symbology": {"classification_method": "continuous", "normalization": {"vmin": 20.0, "vmax": 38.0},
                      "palette_id": "inferno", "under_over_policy": "extend_end_colors", "valid_range": [-40.0, 80.0]},
        "title": ("Sentetik Yüzey Sıcaklığı (Sürekli Ölçek)", "Synthetic Land Surface Temperature (Continuous Scale)"),
    },
    "lst_quantile": {
        "fixture": "lst",
        "semantics": {"quantity_kind": "land_surface_temperature", "quantity_semantics": "interval_sequential",
                      "unit": "degC"},
        "symbology": {"classification_method": "quantile", "n_classes": 6, "presentation_only": True,
                      "palette_id": "inferno", "under_over_policy": "distinct_out_of_range"},
        "title": ("Sentetik Yüzey Sıcaklığı (Çeyreklik Sunum Sınıfları)", "Synthetic Land Surface Temperature (Quantile Presentation Classes)"),
    },
    "anomaly": {
        "semantics": {"quantity_kind": "lst_anomaly", "quantity_semantics": "signed_difference", "unit": "K"},
        "symbology": {"classification_method": "fixed_thresholds",
                      "class_breaks": [-6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0], "open_ended": {"low": True, "high": True},
                      "center_value": 0.0, "palette_id": "roma_r", "under_over_policy": "not_applicable"},
        "title": ("Sentetik Yüzey Sıcaklığı Anomalisi", "Synthetic Land Surface Temperature Anomaly"),
    },
    "landcover": {
        "semantics": {"quantity_kind": "land_cover_class", "quantity_semantics": "nominal", "unit": "1"},
        "symbology": {"classification_method": "categorical", "palette_id": "set2", "under_over_policy": "not_applicable",
                      "categories": [{"code": 1, "label_key": "class.built", "color_index": 1},
                                     {"code": 2, "label_key": "class.vegetation", "color_index": 0},
                                     {"code": 3, "label_key": "class.bare", "color_index": 6},
                                     {"code": 4, "label_key": "class.water", "color_index": 2}]},
        "kind": "raster_categorical",
        "title": ("Sentetik Arazi Örtüsü Sınıfları", "Synthetic Land Cover Classes"),
    },
    "rank": {
        "semantics": {"quantity_kind": "heat_exposure_rank", "quantity_semantics": "ordinal", "unit": "1"},
        "symbology": {"classification_method": "categorical", "palette_id": "devon_r", "under_over_policy": "not_applicable",
                      "categories": [{"code": i, "label_key": f"class.rank_{i}", "color_index": [30, 80, 130, 180, 230][i - 1]}
                                     for i in range(1, 6)]},
        "kind": "raster_categorical",
        "title": ("Sentetik Sıra Sınıfları", "Synthetic Ordinal Ranks"),
    },
    "flag": {
        "semantics": {"quantity_kind": "binary_flag", "quantity_semantics": "binary", "unit": "1"},
        "symbology": {"classification_method": "categorical", "palette_id": "binary_presence",
                      "under_over_policy": "not_applicable",
                      "categories": [{"code": 0, "label_key": "class.absent", "color_index": 0},
                                     {"code": 1, "label_key": "class.present", "color_index": 1}]},
        "kind": "raster_categorical",
        "title": ("Sentetik Var / Yok Bayrağı", "Synthetic Presence / Absence Flag"),
    },
    "direction": {
        "semantics": {"quantity_kind": "wind_direction", "quantity_semantics": "cyclic", "unit": "deg"},
        "symbology": {"classification_method": "continuous", "normalization": {"vmin": 0.0, "vmax": 360.0},
                      "palette_id": "romaO", "under_over_policy": "error"},
        "title": ("Sentetik Yön Alanı", "Synthetic Direction Field"),
    },
    "stderr": {
        "semantics": {"quantity_kind": "standard_error", "quantity_semantics": "uncertainty", "unit": "K"},
        "symbology": {"classification_method": "fixed_thresholds", "class_breaks": [0.0, 0.5, 1.0, 1.5, 2.0, 2.5],
                      "open_ended": {"low": False, "high": True}, "palette_id": "grayC_r",
                      "under_over_policy": "distinct_out_of_range"},
        "title": ("Sentetik Standart Hata", "Synthetic Standard Error"),
    },
    "dem": {
        "semantics": {"quantity_kind": "surface_elevation_dsm", "quantity_semantics": "ratio_sequential", "unit": "m"},
        "symbology": {"classification_method": "continuous", "normalization": {"vmin": 0.0, "vmax": 500.0},
                      "palette_id": "batlow", "under_over_policy": "extend_end_colors"},
        "title": ("Sentetik Yüzey Yükseltisi", "Synthetic Surface Elevation"),
    },
    "density": {
        "semantics": {"quantity_kind": "population_density", "quantity_semantics": "ratio_sequential",
                      "unit": "persons_per_km2"},
        "symbology": {"classification_method": "fixed_thresholds", "class_breaks": [1500.0, 2000.0, 2500.0, 3000.0, 4000.0, 5500.0],
                      "open_ended": {"low": True, "high": True}, "palette_id": "bilbao_r",
                      "under_over_policy": "not_applicable"},
        "kind": "polygon_choropleth", "fixture": "districts", "value_field": "density", "geometry_type": "polygon",
        "title": ("Sentetik İlçe Nüfus Yoğunluğu", "Synthetic District Population Density"),
    },
}


# Sentetik kabul seti (CLI ``analysis carto fixtures`` + görsel regresyon): her palet türü, her pafta profili,
# iki çalışma alanı (kuzey/batı UTM; güney yarıküre özel TM), sürekli/sınıflı/veri bağımlı/kategorik/vektör.
ACCEPTANCE_SET: list[tuple[str, dict[str, Any]]] = [
    ("lst", {"layout": "wide_atlas", "quality_mask": True,
             "exports": ["screen_preview", "publication_300_png", "hybrid_pdf", "portable_svg", "editable_svg",
                         "publication_300_tiff"]}),
    ("lst", {"area": "elongate", "layout": "wide_atlas", "map_id": "synthetic-elongate-lst-wide"}),
    ("lst_continuous", {"layout": "a3_landscape"}),
    ("lst_quantile", {"layout": "journal_figure"}),
    ("anomaly", {"layout": "a4_landscape"}),
    ("landcover", {"layout": "a4_landscape"}),
    ("rank", {"area": "elongate", "layout": "a4_landscape"}),
    ("flag", {"layout": "a4_landscape"}),
    ("direction", {"layout": "a4_landscape"}),
    ("stderr", {"area": "elongate", "layout": "a4_landscape"}),
    ("dem", {"area": "elongate", "layout": "wide_atlas", "hillshade": True}),
    ("density", {"layout": "a4_landscape"}),
]


def _ref(area: str, name: str) -> dict[str, Any]:
    return {"kind": "fixture", "fixture_id": f"synthetic.{area}.{name}"}


def synthetic_spec(variable: str = "lst", *, area: str = "coastal", locale: str = "both",
                   layout: str = "a4_landscape", exports: list[str] | None = None, map_id: str | None = None,
                   quality_mask: bool = False, hillshade: bool = False, names: bool = True,
                   comparison_group: str | None = None, thematic_fixture: str | None = None,
                   **symbology_overrides: Any) -> dict[str, Any]:
    v = copy.deepcopy(VARIABLES[variable])
    tf = thematic_fixture or v.get("fixture", variable)
    kind = v.get("kind", "raster_continuous")
    th = {"layer_id": "thematic", "role": "thematic", "kind": kind, "ref": _ref(area, tf)}
    if v.get("value_field"):
        th["value_field"] = v["value_field"]
    refs = [
        {"layer_id": "study_area", "role": "study_area", "kind": "polygon", "ref": _ref(area, "study_area")},
        {"layer_id": "districts", "role": "admin_district", "kind": "polygon", "ref": _ref(area, "districts")},
        {"layer_id": "sea", "role": "sea", "kind": "polygon", "ref": _ref(area, "sea")},
        {"layer_id": "lakes", "role": "inland_water", "kind": "polygon", "ref": _ref(area, "lake")},
        {"layer_id": "country", "role": "locator_country", "kind": "polygon", "ref": _ref(area, "country")},
    ]
    if names:
        refs.append({"layer_id": "names", "role": "place_names", "kind": "point", "ref": _ref(area, "names")})
    if quality_mask:
        refs.append({"layer_id": "qmask", "role": "quality_exclusion_mask", "kind": "raster_categorical",
                     "ref": _ref(area, "quality_mask")})
    if hillshade:
        refs.append({"layer_id": "relief", "role": "hillshade", "kind": "raster_continuous", "ref": _ref(area, "dem")})
    used = [th["ref"]] + [r["ref"] for r in refs]
    dedup: list[dict[str, Any]] = []
    for r in used:
        if r not in dedup:
            dedup.append(r)
    sym = {"class_breaks": None, "open_ended": None, "n_classes": None, "presentation_only": False,
           "normalization": None, "center_value": None, "valid_range": None, "nonpositive_policy": None,
           "categories": None, "palette_version": "1",
           "comparison_color_policy": "shared_group" if comparison_group else "not_applicable",
           "comparison_extent_policy": "shared_group" if comparison_group else "not_applicable"}
    sym.update(v["symbology"])
    sym.update(symbology_overrides)
    from . import registry
    sym["palette_version"] = registry.palette(sym["palette_id"])["version"]
    sym = {k: val for k, val in sym.items() if val is not None}
    t_tr, t_en = v["title"]
    return {
        "map_spec_version": SCHEMA,
        "identity": {"map_id": map_id or f"synthetic-{area}-{variable}", "scientific_result_id": None,
                     "analysis_id": None, "analysis_stage": None, "product_id": f"synthetic-{variable}",
                     "product_type": "synthetic_fixture", "variable_id": variable, "study_area_id": f"synthetic-{area}",
                     "comparison_group_id": comparison_group},
        "semantics": {**v["semantics"], "measurement_support": "100 m synthetic grid cell" if kind.startswith("raster") else "polygon",
                      "spatial_resolution": 100 if kind.startswith("raster") else "not_applicable",
                      "temporal_support": "not_applicable", "acquisition_time": "not_applicable",
                      "analysis_period": "not_applicable", "aggregation_method": "not_applicable",
                      "scientific_acceptance_status": "SYNTHETIC_FIXTURE:NOT_APPLICABLE",
                      "uncertainty_policy": "not_applicable", "validity_limitations": [SYN_LIMITATION]},
        "spatial": {"input_dataset_refs": dedup, "upstream_result_refs": [], "study_area_geometry_ref": "study_area",
                    "geographic_context_refs": ["sea", "country"], "source_crs": "from_inputs",
                    "display_crs": {"native_of": "study_area"}, "coordinate_operation_refs": [],
                    "grid_ref": "from_input" if kind.startswith("raster") else "not_applicable",
                    "map_extent": {"mode": "study_area", "margin_fraction": 0.04},
                    "geometry_type": v.get("geometry_type", "raster"), "thematic_layers": [th],
                    "reference_layers": refs, "overlay_policy": "verified_only"},
        "masks": {"valid_data_mask": "not_applicable",
                  "nodata_mask": "from_raster_nodata" if kind.startswith("raster") else "not_applicable",
                  "quality_exclusion_mask": "qmask" if quality_mask else "not_applicable",
                  "physical_surface_mask": "not_applicable",
                  "outside_domain_policy": "show_as_outside_domain" if kind.startswith("raster") else "not_applicable",
                  "unknown_surface_policy": "not_applicable", "water_policy": "values_shown"},
        "symbology": sym,
        "presentation": {"title_tr": t_tr, "title_en": t_en, "subtitle_tr": None, "subtitle_en": None,
                         "locale": locale, "style_profile": "SCIENTIFIC_ATLAS_V1", "layout_profile": layout,
                         "export_profiles": exports or ["screen_preview"], "annotation_policy": "names_from_context" if names else "none",
                         "temporal_display_policy": "undated_not_time_dependent", "district_labels": True},
        "governance": {"output_class": "synthetic_fixture", "source_restrictions": "inherit",
                       "derived_access_class": "inherit", "licenses": [], "required_attribution": SYN_ATTRIBUTION,
                       "software_provenance": "engine_recorded", "input_fingerprints": "engine_recorded",
                       "approval_refs": []},
    }
