"""SCE MapSpec sözleşmesi: doğrulama hata kipleri, yönetişim kuralları, karşılaştırma grupları.

Yalnız SENTETİK fikstür başvuruları kullanılır; gerçek veri veya kısıtlı kimlik yoktur.
"""

from __future__ import annotations

import copy

import pytest

from thermalis.analysis.cartography import examples
from thermalis.analysis.cartography import spec as S
from thermalis.analysis.cartography.errors import CartographyError, SpecValidationError


def codes(spec: dict) -> list[str]:
    with pytest.raises(SpecValidationError) as ei:
        S.validate_map_spec(spec)
    return [i["code"] for i in ei.value.issues]


@pytest.mark.parametrize("variable", sorted(examples.VARIABLES))
def test_every_example_spec_is_valid(variable):
    v = S.validate_map_spec(examples.synthetic_spec(variable))
    assert len(v["spec_sha256"]) == 64


def test_spec_hash_is_stable_and_content_sensitive():
    a = S.validate_map_spec(examples.synthetic_spec("lst"))["spec_sha256"]
    b = S.validate_map_spec(examples.synthetic_spec("lst"))["spec_sha256"]
    c = S.validate_map_spec(examples.synthetic_spec("lst", layout="a3_landscape"))["spec_sha256"]
    assert a == b != c


def test_validation_reports_all_issues_not_only_the_first():
    s = examples.synthetic_spec("lst")
    s["presentation"]["locale"] = "de"
    s["governance"]["source_restrictions"] = "override"
    s["symbology"]["class_breaks"] = [3.0, 2.0, 1.0]
    got = codes(s)
    assert {"invalid_locale", "source_restrictions_must_inherit", "class_breaks_not_strictly_increasing"} <= set(got)


def test_unknown_fields_rejected():
    s = examples.synthetic_spec("lst"); s["extra"] = 1
    assert "unknown_top_level_field" in codes(s)
    s = examples.synthetic_spec("lst"); s["symbology"]["gamma"] = 2
    assert "unknown_field" in codes(s)


def test_unsupported_schema_version():
    s = examples.synthetic_spec("lst"); s["map_spec_version"] = "thermalis.cartography.map-spec/999"
    assert "unsupported_map_spec_version" in codes(s)


@pytest.mark.parametrize("value", ["C:\\Users\\x\\data.tif", "/home/x/data.tif", "https://example.org/x.tif",
                                   "s3://bucket/key", "\\\\server\\share\\x"])
def test_paths_and_urls_are_never_accepted_as_values(value):
    s = examples.synthetic_spec("lst"); s["presentation"]["title_en"] = value
    assert "forbidden_path_or_url_value" in codes(s)


def test_raw_file_reference_kind_rejected():
    s = examples.synthetic_spec("lst")
    s["spatial"]["thematic_layers"][0]["ref"] = {"kind": "file", "path": "x.tif"}
    got = codes(s)
    assert "unauthorized_ref_kind" in got or "forbidden_reference_key" in got


def test_data_source_requires_pinned_version():
    s = examples.synthetic_spec("lst")
    s["spatial"]["thematic_layers"][0]["ref"] = {"kind": "data_source", "dataset_id": "THERMALIS_DATA/X/Y/Z",
                                                 "version": "latest"}
    assert "pinned_version_required" in codes(s)


@pytest.mark.parametrize("palette", ["jet", "rainbow", "turbo", "hsv", "nipy_spectral"])
def test_rainbow_palettes_prohibited(palette):
    s = examples.synthetic_spec("lst"); s["symbology"]["palette_id"] = palette
    assert "prohibited_palette" in codes(s)


def test_palette_version_must_match_registry():
    s = examples.synthetic_spec("lst"); s["symbology"]["palette_version"] = "0.0.0-other"
    assert "palette_version_mismatch" in codes(s)


def test_data_dependent_classes_must_be_presentation_only():
    s = examples.synthetic_spec("lst_quantile"); s["symbology"]["presentation_only"] = False
    assert "data_dependent_classification_must_be_presentation_only" in codes(s)


def test_fixed_thresholds_cannot_be_flagged_presentation_only():
    s = examples.synthetic_spec("lst"); s["symbology"]["presentation_only"] = True
    assert "presentation_only_not_allowed_for_fixed_breaks" in codes(s)


def test_continuous_requires_under_over_policy():
    s = examples.synthetic_spec("lst_continuous"); s["symbology"]["under_over_policy"] = "not_applicable"
    assert "under_over_policy_required" in codes(s)


def test_categorical_labels_need_both_translations():
    s = examples.synthetic_spec("landcover")
    s["symbology"]["categories"][0]["label_key"] = "class.not_a_key"
    assert "missing_translation" in codes(s)


def test_synthetic_fixtures_cannot_masquerade_as_production():
    s = examples.synthetic_spec("lst"); s["governance"]["output_class"] = "production"
    got = codes(s)
    assert "synthetic_product_requires_synthetic_output_class" in got
    assert "fixture_input_in_non_synthetic_output" in got


def test_fixture_inputs_never_allowed_in_local_preview():
    s = examples.synthetic_spec("lst"); s["governance"]["output_class"] = "local_preview"
    assert "fixture_input_in_non_synthetic_output" in codes(s)


def test_provisional_overlay_only_in_local_preview():
    s = examples.synthetic_spec("lst"); s["spatial"]["overlay_policy"] = "local_provisional_preview"
    assert "provisional_overlay_requires_local_preview" in codes(s)


def test_engine_recorded_provenance_cannot_be_declared():
    s = examples.synthetic_spec("lst"); s["governance"]["software_provenance"] = "matplotlib 3"
    assert "must_be_engine_recorded" in codes(s)


def test_access_class_values_are_restricted_to_known_classes():
    s = examples.synthetic_spec("lst"); s["governance"]["derived_access_class"] = "OPEN"
    assert "invalid_derived_access_class" in codes(s)


def test_unknown_layout_style_and_export_profiles():
    s = examples.synthetic_spec("lst")
    s["presentation"]["layout_profile"] = "poster_a0"
    s["presentation"]["style_profile"] = "NEON"
    s["presentation"]["export_profiles"] = ["jpeg_low"]
    assert len(codes(s)) >= 3


def test_sheet_translations_have_identical_keys_in_tr_and_en():
    from thermalis.analysis.cartography import registry

    tr, _ = registry.translations()
    locs = tr["locales"]
    assert set(locs) == {"tr-TR", "en"}
    assert set(locs["tr-TR"]) == set(locs["en"])
    empty = [k for loc in locs for k, v in locs[loc].items() if not isinstance(v, str) or (not v and k != "unit.1")]
    assert empty == []


def test_field_table_covers_all_groups():
    groups = {r["group"] for r in S.field_table()}
    assert set(S.GROUPS) <= groups


# --- karşılaştırma grupları -------------------------------------------------------------------------------------------

def _group(**kw):
    a = examples.synthetic_spec("lst", comparison_group="synthetic-group-a", map_id="synthetic-a", **kw)
    b = examples.synthetic_spec("lst", comparison_group="synthetic-group-a", map_id="synthetic-b", thematic_fixture="lst_b", **kw)
    return a, b


def test_comparison_group_consistent():
    a, b = _group()
    rep = S.validate_comparison_group([S.validate_map_spec(a), S.validate_map_spec(b)])
    assert rep["maps"] == ["synthetic-a", "synthetic-b"]


def test_comparison_group_rejects_different_breaks_or_palette():
    a, b = _group()
    b2 = copy.deepcopy(b); b2["symbology"]["class_breaks"] = [21.0, 23.0, 25.0, 27.0, 29.0, 31.0, 33.0, 35.0]
    with pytest.raises(CartographyError) as ei:
        S.validate_comparison_group([a, b2])
    assert ei.value.code == "comparison_group_inconsistent"
    b3 = copy.deepcopy(b); b3["presentation"]["layout_profile"] = "a3_landscape"
    with pytest.raises(CartographyError):
        S.validate_comparison_group([a, b3])


def test_comparison_group_requires_shared_policies_and_fixed_breaks():
    a, _ = _group()
    a["symbology"]["comparison_color_policy"] = "not_applicable"
    assert "comparison_group_requires_shared_policy" in codes(a)
    q = examples.synthetic_spec("lst_quantile", comparison_group="synthetic-group-a")
    assert "data_dependent_breaks_forbidden_in_comparison_group" in codes(q)


def test_comparison_group_needs_two_maps_and_one_id():
    a, b = _group()
    with pytest.raises(CartographyError):
        S.validate_comparison_group([a])
    b["identity"]["comparison_group_id"] = "synthetic-group-b"
    with pytest.raises(CartographyError) as ei:
        S.validate_comparison_group([a, b])
    assert ei.value.code == "comparison_group_id_mismatch"
