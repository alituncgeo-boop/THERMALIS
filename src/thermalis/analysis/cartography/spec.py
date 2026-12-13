"""Map Specification Contract ``thermalis.cartography.map-spec/1``: şema doğrulaması ve normalizasyon.

Her alanın tipi, zorunluluğu ve kuralı ``FIELDS`` tablosundadır (belge: docs/analysis-lab/cartography/MAP-SPEC.md;
test belge ile tablonun eşleştiğini denetler). Doğrulama İLK hatada durmaz; tüm bulgular ``SpecValidationError.issues``
içinde döner. Bilinmeyen alan, keyfi dosya yolu, URL veya yetkisiz başvuru türü sessizce kabul edilmez.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Callable

from ..heat.contracts import fingerprint
from . import registry
from .errors import CartographyError, SpecValidationError

SCHEMA = "thermalis.cartography.map-spec/1"

SLUG = re.compile(r"^[a-z0-9][a-z0-9_.\-]{2,95}$")
RESULT_ID = re.compile(r"^[A-Z][A-Z0-9_]*:[a-z0-9_\-]+:CP\d{2}:[a-z0-9_]+:[0-9a-f]{24}$")
FIXTURE_ID = re.compile(r"^synthetic\.[a-z0-9_]+\.[a-z0-9_]+$")
DATASET_ID = re.compile(r"^THERMALIS_DATA/[A-Z0-9_]+(/[A-Z0-9_]+)+$")
VERSION = re.compile(r"^[0-9][0-9A-Za-z.\-+]{0,40}$")
FORBIDDEN_KEYS = {"path", "file", "filename", "url", "uri", "href", "dir", "directory", "src", "location", "gdal_path"}
FORBIDDEN_VALUE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.\-]*://|/|\\\\|[a-zA-Z]:[\\/]|\.\.[\\/]|~[\\/])|/vsi")

PRODUCT_TYPES = ("scientific_result", "source_reference", "synthetic_fixture")
OUTPUT_CLASSES = ("production", "synthetic_fixture", "local_preview")
GEOMETRY_TYPES = ("raster", "polygon", "point", "mixed")
OVERLAY_POLICIES = ("verified_only", "local_provisional_preview")
UNCERTAINTY_POLICIES = ("not_represented_documented", "separate_map", "represented_in_map", "not_applicable")
TEMPORAL_POLICIES = ("undated_caption_required", "undated_not_time_dependent")
ANNOTATION_POLICIES = ("none", "names_from_context")
LOCALES = ("tr-TR", "en", "both")
UNDER_OVER = ("not_applicable", "extend_end_colors", "distinct_out_of_range", "error")
COMPARISON_POLICIES = ("not_applicable", "shared_group")
WATER_POLICIES = ("values_shown", "masked_as_water", "not_applicable")
SURFACE_STATUS = ("provisional", "verified")
COLOR_MODES = ("colour", "monochrome")
STUDY_AREA_SEMANTICS = ("study_area", "data_coverage", "administrative_boundary")
LOCATOR_FRAME_OUTLINE = ("auto", "none")
LEGEND_VARIANTS = ("standard", "concise")
CONTEXT_FALLBACK_MODES = ("gap_only", "underlay")
CONTEXT_RESOURCE_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
FALLBACK_ROLES = ("sea", "context_land")
CRITICAL_STATES = ("nodata", "quality_excluded", "unknown_surface", "water", "out_of_range_low", "out_of_range_high")
UNITS = ("degC", "K", "m", "km", "deg", "percent", "persons_per_km2", "1")

THEMATIC_KINDS = ("raster_continuous", "raster_categorical", "polygon_categorical", "polygon_choropleth", "point")
GEOMETRY_OF_KIND = {"raster_continuous": "raster", "raster_categorical": "raster", "polygon_categorical": "polygon",
                    "polygon_choropleth": "polygon", "point": "point"}
REFERENCE_ROLES = ("study_area", "admin_district", "admin_neighborhood", "context_boundary", "context_land", "sea",
                   "inland_water", "hillshade", "locator_country", "place_names")
MASK_ROLES = ("valid_data_mask", "quality_exclusion_mask", "physical_surface_mask")


# --- alan tablosu (belge ve doğrulama için tek kaynak) -----------------------------------------------------------------
# (grup, alan, tip, zorunlu, kural)
FIELDS: list[tuple[str, str, str, bool, str]] = [
    ("", "map_spec_version", "string", True, f"must equal '{SCHEMA}'"),
    ("identity", "map_id", "slug", True, "lowercase slug, 3-96 chars"),
    ("identity", "scientific_result_id", "result_id|null", False, "required when product_type=scientific_result; must match a heat_result ref"),
    ("identity", "analysis_id", "string|null", False, "required when product_type=scientific_result"),
    ("identity", "analysis_stage", "string|null", False, "checkpoint id (e.g. CP00) for scientific results"),
    ("identity", "product_id", "slug", True, "stable product identifier"),
    ("identity", "product_type", "enum", True, "|".join(PRODUCT_TYPES)),
    ("identity", "variable_id", "slug", True, "variable identifier"),
    ("identity", "study_area_id", "slug", True, "study area identifier (no city logic in the engine)"),
    ("identity", "comparison_group_id", "slug|null", False, "when set, comparison policies must be shared_group"),
    ("semantics", "quantity_kind", "translation key", True, "quantity.<kind> must exist in every locale"),
    ("semantics", "quantity_semantics", "enum", True, "ratio_sequential|interval_sequential|signed_difference|nominal|ordinal|binary|cyclic|uncertainty"),
    ("semantics", "unit", "enum", True, "|".join(UNITS)),
    ("semantics", "measurement_support", "string", True, "e.g. 30 m pixel, polygon, point"),
    ("semantics", "spatial_resolution", "number|'not_applicable'|'unknown'", True, "metres"),
    ("semantics", "temporal_support", "string|'not_applicable'|'unknown'", True, "e.g. instantaneous scene"),
    ("semantics", "acquisition_time", "string|'not_applicable'|'unknown'", True, "ISO 8601 or explicit state"),
    ("semantics", "analysis_period", "string|'not_applicable'|'unknown'", True, "ISO 8601 interval or explicit state"),
    ("semantics", "aggregation_method", "string|'not_applicable'", True, "aggregation semantics"),
    ("semantics", "scientific_acceptance_status", "string", True, "must equal the status derived from inputs (never upgraded)"),
    ("semantics", "uncertainty_policy", "enum", True, "|".join(UNCERTAINTY_POLICIES)),
    ("semantics", "validity_limitations", "list[string]", True, "must include every limitation inherited from inputs"),
    ("spatial", "input_dataset_refs", "list[ref]", True,
     "data_source/fixture/context_resource refs used by layers; context_resource = {'resource_id': geographic context "
     "registry id, 'clip_lonlat': [minlon, minlat, maxlon, maxlat]}, allowed only on a reference layer declared "
     "'context_fallback': true (roles " + "|".join(FALLBACK_ROLES) + "), drawn only outside the declared coverage of "
     "the other context layers"),
    ("spatial", "upstream_result_refs", "list[ref]", True, "heat_result refs used by layers"),
    ("spatial", "study_area_geometry_ref", "layer_id", True, "id of the study_area reference layer"),
    ("spatial", "geographic_context_refs", "list[layer_id]", True, "ids of context layers (may be empty)"),
    ("spatial", "source_crs", "'from_inputs'|crs id", True, "declared source CRS; checked against inputs"),
    ("spatial", "display_crs", "object", True, "{'native_of': layer_id} or {'definition': 'AUTH:CODE'}"),
    ("spatial", "coordinate_operation_refs", "list", True, "recorded by the engine; declared entries must match"),
    ("spatial", "grid_ref", "string|'not_applicable'", True, "analytical grid identity for rasters"),
    ("spatial", "map_extent", "object", True, "{'mode':'study_area','margin_fraction':0..0.5} or {'mode':'explicit','bounds':[4]}"),
    ("spatial", "geometry_type", "enum", True, "|".join(GEOMETRY_TYPES) + "; must match the thematic layer kind (raster_*→raster, polygon_*→polygon, point→point)"),
    ("spatial", "thematic_layers", "list[layer]", True, "exactly one thematic layer in V1"),
    ("spatial", "reference_layers", "list[layer]", True, "roles: " + "|".join(REFERENCE_ROLES)),
    ("spatial", "overlay_policy", "enum", True, "|".join(OVERLAY_POLICIES) + "; preview only with output_class=local_preview"),
    ("masks", "valid_data_mask", "layer_id|'not_applicable'", True, "same grid as thematic raster"),
    ("masks", "nodata_mask", "'from_raster_nodata'|'not_applicable'", True, "NoData semantics"),
    ("masks", "quality_exclusion_mask", "layer_id|'not_applicable'", True, "same grid as thematic raster"),
    ("masks", "physical_surface_mask", "object|'not_applicable'", True, "{'layer_id','status':'provisional|verified'}; provisional can never be shown as verified"),
    ("masks", "outside_domain_policy", "enum", True, "show_as_outside_domain|not_applicable"),
    ("masks", "unknown_surface_policy", "enum", True, "show_as_unknown|not_applicable"),
    ("masks", "water_policy", "enum", True, "|".join(WATER_POLICIES) + "; valid water values are never NoData by default"),
    ("symbology", "classification_method", "enum", True, "fixed_thresholds|user_breaks|equal_interval|quantile|natural_breaks|standard_deviation|continuous|diverging|logarithmic|categorical"),
    ("symbology", "class_breaks", "list[number]|null", False, "strictly increasing; required for fixed_thresholds/user_breaks"),
    ("symbology", "open_ended", "object", False, "{'low':bool,'high':bool} for classified maps"),
    ("symbology", "n_classes", "int|null", False, "data-dependent methods only (2..12)"),
    ("symbology", "presentation_only", "bool", False, "must be true for data-dependent methods"),
    ("symbology", "normalization", "object|null", False, "{'vmin','vmax'} for continuous/diverging/logarithmic"),
    ("symbology", "palette_id", "palette id", True, "registered, QA-passing, semantically compatible palette"),
    ("symbology", "palette_version", "string", True, "must equal the registry version (stale pins rejected)"),
    ("symbology", "center_value", "number|null", False, "required for diverging"),
    ("symbology", "valid_range", "[min,max]|null", False, "physical plausibility range; values outside are a blocking QA finding"),
    ("symbology", "under_over_policy", "enum", True, "|".join(UNDER_OVER)),
    ("symbology", "nonpositive_policy", "enum|null", False, "logarithmic only: mask_as_nodata|error"),
    ("symbology", "categories", "list|null", False, "categorical: [{'code','label_key','color_index'}]"),
    ("symbology", "comparison_color_policy", "enum", True, "|".join(COMPARISON_POLICIES)),
    ("symbology", "comparison_extent_policy", "enum", True, "|".join(COMPARISON_POLICIES)),
    ("symbology", "critical", "object|null", False,
     "{'classes': [category codes (categorical) or class indices (classified)], 'states': [" + "|".join(CRITICAL_STATES)
     + "]} — classes/quality states that must stay visible at display resolution; their loss is a blocking QA finding"),
    ("presentation", "title_tr", "string", True, "1-160 chars; never auto title-cased"),
    ("presentation", "title_en", "string", True, "1-160 chars; title case applied by the author, documented"),
    ("presentation", "subtitle_tr", "string|null", False, "optional"),
    ("presentation", "subtitle_en", "string|null", False, "optional"),
    ("presentation", "locale", "enum", True, "|".join(LOCALES) + " (both = two independent sheets)"),
    ("presentation", "style_profile", "style id", True, "registered style profile"),
    ("presentation", "layout_profile", "layout id", True, "wide_atlas|a3_landscape|a4_landscape|journal_figure"),
    ("presentation", "export_profiles", "list[export id]", True, "registered export profiles"),
    ("presentation", "annotation_policy", "enum", True, "|".join(ANNOTATION_POLICIES)),
    ("presentation", "temporal_display_policy", "enum", True, "|".join(TEMPORAL_POLICIES)),
    ("presentation", "district_labels", "bool", False, "label district polygons (collision-aware)"),
    ("presentation", "color_mode", "enum", False,
     "|".join(COLOR_MODES) + " (default colour); monochrome = explicitly selected grayscale presentation with redundant "
     "sign encoding for classified diverging maps; continuous diverging and categorical maps below the lightness "
     "separation rule fail QA"),
    ("presentation", "locator", "object|null", False,
     "{'country_code': ISO3 (Natural Earth ADM0_A3), 'place': Natural Earth place name, optional 'frame_outline': "
     + "|".join(LOCATOR_FRAME_OUTLINE) + " (default auto = main-frame outline only when the display datum equals the "
     "context datum; none = marker only)} — country locator from the Geographic Context Registry (cartographic context "
     "only, WGS 84; restricted geometries are never transformed)"),
    ("presentation", "study_area_semantics", "enum", False,
     "|".join(STUDY_AREA_SEMANTICS) + " (default study_area); data_coverage = the study_area layer is the declared data "
     "coverage of the thematic result (not an administrative or analysis-area boundary); administrative_boundary = the "
     "study_area layer is an administrative unit boundary used for presentation clipping (not a physical land mask); "
     "only the legend wording of its outline and of the outside fill changes"),
    ("presentation", "legend_variant", "enum", False,
     "|".join(LEGEND_VARIANTS) + " (default standard); concise = short context terms (sea, inland water without "
     "the 'outside study area' qualifier) and internal-boundary line samples on a neutral contrast backing instead of "
     "a representative thematic colour; style colours, widths and symbols unchanged"),
    ("presentation", "context_fallback_mode", "enum", False,
     "|".join(CONTEXT_FALLBACK_MODES) + " (default gap_only); gap_only = fallback context drawn only where the primary "
     "context sources declare no coverage; underlay = fallback context is one continuous background under the whole "
     "frame outside the study area and the primary context is drawn on top (no straight coverage-edge cut; where the "
     "fallback shows water over primary land it is recorded)"),
    ("presentation", "legend_range_endpoints", "bool", False,
     "default false; true = the continuous colour bar also labels the actual normalization endpoints (vmin, vmax); "
     "regular interior ticks closer than 0.3 tick steps to an endpoint are dropped; values and colours unchanged"),
    ("governance", "output_class", "enum", True, "|".join(OUTPUT_CLASSES)),
    ("governance", "source_restrictions", "'inherit'", True, "restrictions are always inherited from inputs"),
    ("governance", "derived_access_class", "'inherit'|PUBLIC|RESTRICTED|UNKNOWN", True, "explicit value must equal the inherited class"),
    ("governance", "licenses", "list[string]", True, "declared licences; inherited licences are added"),
    ("governance", "required_attribution", "list[{tr,en}]", True, "source lines shown on the sheet"),
    ("governance", "software_provenance", "'engine_recorded'", True, "always recorded by the engine"),
    ("governance", "input_fingerprints", "'engine_recorded'", True, "always recorded by the engine"),
    ("governance", "approval_refs", "list", True, "owner approval references; the engine never creates approval"),
]

GROUPS = ("identity", "semantics", "spatial", "masks", "symbology", "presentation", "governance")


class _V:
    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []

    def err(self, code: str, where: str, detail: Any = None) -> None:
        self.issues.append({"code": code, "field": where, "detail": detail})


def _scan_forbidden(v: _V, node: Any, where: str) -> None:
    if isinstance(node, dict):
        for k, val in node.items():
            if str(k).lower() in FORBIDDEN_KEYS:
                v.err("forbidden_reference_key", f"{where}.{k}")
            _scan_forbidden(v, val, f"{where}.{k}")
    elif isinstance(node, list):
        for i, val in enumerate(node):
            _scan_forbidden(v, val, f"{where}[{i}]")
    elif isinstance(node, str) and FORBIDDEN_VALUE.search(node.strip()):
        v.err("forbidden_path_or_url_value", where)


def validate_ref(v: _V, ref: Any, where: str) -> None:
    if not isinstance(ref, dict):
        v.err("invalid_ref", where); return
    kind = ref.get("kind")
    # heat_result ``layer``: çok bantlı bildirilmiş çıktının KAYITTA adı bildirilen katmanı (bant kayıttan çözülür)
    allowed = {"fixture": {"kind", "fixture_id"}, "heat_result": {"kind", "result_id", "item", "layer"},
               "data_source": {"kind", "dataset_id", "version", "sublayer"},
               "context_resource": {"kind", "resource_id", "clip_lonlat"}}
    if kind not in allowed:
        v.err("unauthorized_ref_kind", where, kind); return
    extra = set(ref) - allowed[kind]
    if extra:
        v.err("unknown_ref_field", where, sorted(extra))
    if kind == "fixture" and not FIXTURE_ID.match(str(ref.get("fixture_id", ""))):
        v.err("invalid_fixture_id", where)
    if kind == "heat_result":
        if not RESULT_ID.match(str(ref.get("result_id", ""))):
            v.err("invalid_result_id", where)
        if not SLUG.match(str(ref.get("item", ""))) and not re.match(r"^[a-z_]{3,40}$", str(ref.get("item", ""))):
            v.err("invalid_result_item", where)
        if "layer" in ref and not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,63}$", str(ref.get("layer"))):
            v.err("invalid_result_layer", where)
    if kind == "data_source":
        if not DATASET_ID.match(str(ref.get("dataset_id", ""))):
            v.err("invalid_dataset_id", where)
        if not VERSION.match(str(ref.get("version", ""))):
            v.err("pinned_version_required", where)
    if kind == "context_resource":
        if not CONTEXT_RESOURCE_ID.match(str(ref.get("resource_id", ""))):
            v.err("invalid_context_resource_id", where)
        b = ref.get("clip_lonlat")
        if not (isinstance(b, list) and len(b) == 4 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                            for x in b)
                and -180 <= b[0] < b[2] <= 180 and -90 <= b[1] < b[3] <= 90):
            v.err("invalid_clip_lonlat", where)


def _layer(v: _V, layer: Any, where: str, thematic: bool) -> str | None:
    if not isinstance(layer, dict):
        v.err("invalid_layer", where); return None
    lid = layer.get("layer_id")
    if not isinstance(lid, str) or not SLUG.match(lid):
        v.err("invalid_layer_id", where)
    allowed = {"layer_id", "role", "kind", "ref", "band", "value_field", "label_field", "name_fields", "context_fallback"}
    extra = set(layer) - allowed
    if extra:
        v.err("unknown_layer_field", where, sorted(extra))
    validate_ref(v, layer.get("ref"), f"{where}.ref")
    fb = layer.get("context_fallback", False)
    if not isinstance(fb, bool) or (fb and (thematic or layer.get("role") not in FALLBACK_ROLES)):
        v.err("invalid_context_fallback", where)
    # kartografik bağlam kaydı yalnız açıkça yedek bağlam olarak bildirilen deniz/kara katmanında kullanılabilir
    if isinstance(layer.get("ref"), dict) and layer["ref"].get("kind") == "context_resource" and not fb:
        v.err("context_resource_requires_fallback_layer", where)
    if thematic:
        if layer.get("role") != "thematic":
            v.err("thematic_role_required", where)
        if layer.get("kind") not in THEMATIC_KINDS:
            v.err("invalid_thematic_kind", where, layer.get("kind"))
    else:
        if layer.get("role") not in REFERENCE_ROLES + MASK_ROLES:
            v.err("invalid_reference_role", where, layer.get("role"))
    band = layer.get("band", 1)
    if not isinstance(band, int) or band < 1:
        v.err("invalid_band", where)
    return lid if isinstance(lid, str) else None


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _state(x: Any, *extra: str) -> bool:
    return isinstance(x, str) and bool(x.strip())


def validate_map_spec(spec: Any) -> dict[str, Any]:
    """MapSpec'i doğrular; normalize kopya döner (``spec_sha256`` eklenir). Hata varsa ``SpecValidationError``."""
    v = _V()
    if not isinstance(spec, dict):
        raise SpecValidationError([{"code": "map_spec_not_object", "field": "", "detail": None}])
    s = copy.deepcopy(spec)
    s.pop("spec_sha256", None)  # türetilmiş alan: yeniden doğrulamada her zaman yeniden hesaplanır
    _scan_forbidden(v, s, "")
    if s.get("map_spec_version") != SCHEMA:
        v.err("unsupported_map_spec_version", "map_spec_version", s.get("map_spec_version"))
    unknown_top = set(s) - set(GROUPS) - {"map_spec_version"}
    if unknown_top:
        v.err("unknown_top_level_field", "", sorted(unknown_top))
    known = {g: {f for gg, f, *_ in FIELDS if gg == g} for g in GROUPS}
    for g in GROUPS:
        node = s.get(g)
        if not isinstance(node, dict):
            v.err("missing_group", g); s[g] = {}; continue
        extra = set(node) - known[g]
        if extra:
            v.err("unknown_field", g, sorted(extra))
        for gg, f, _t, req, _rule in FIELDS:
            if gg == g and req and f not in node:
                v.err("missing_required_field", f"{g}.{f}")

    I, S_, P, M, Y, PR, G = (s.get(k, {}) for k in GROUPS)
    # identity
    for f in ("map_id", "product_id", "variable_id", "study_area_id"):
        if f in I and not (isinstance(I[f], str) and SLUG.match(I[f])):
            v.err("invalid_slug", f"identity.{f}")
    pt = I.get("product_type")
    if pt not in PRODUCT_TYPES:
        v.err("invalid_product_type", "identity.product_type", pt)
    if pt == "scientific_result":
        if not RESULT_ID.match(str(I.get("scientific_result_id") or "")):
            v.err("scientific_result_id_required", "identity.scientific_result_id")
        if not I.get("analysis_id"):
            v.err("analysis_id_required", "identity.analysis_id")
    if I.get("comparison_group_id") is not None and not SLUG.match(str(I.get("comparison_group_id"))):
        v.err("invalid_slug", "identity.comparison_group_id")

    # semantics
    tr_data, _ = registry.translations()
    if "quantity_kind" in S_:
        for loc, table in tr_data["locales"].items():
            if f"quantity.{S_['quantity_kind']}" not in table:
                v.err("unknown_quantity_kind", "semantics.quantity_kind", f"{loc}:{S_['quantity_kind']}")
    from .symbology import QUANTITY_SEMANTICS
    if "quantity_semantics" in S_ and S_["quantity_semantics"] not in QUANTITY_SEMANTICS:
        v.err("unknown_quantity_semantics", "semantics.quantity_semantics", S_["quantity_semantics"])
    if "unit" in S_ and S_["unit"] not in UNITS:
        v.err("unknown_unit", "semantics.unit", S_["unit"])
    sr = S_.get("spatial_resolution")
    if "spatial_resolution" in S_ and not (_num(sr) and sr > 0 or sr in ("not_applicable", "unknown")):
        v.err("invalid_spatial_resolution", "semantics.spatial_resolution")
    for f in ("measurement_support", "temporal_support", "acquisition_time", "analysis_period", "aggregation_method",
              "scientific_acceptance_status"):
        if f in S_ and not _state(S_[f]):
            v.err("empty_required_string", f"semantics.{f}")
    if "uncertainty_policy" in S_ and S_["uncertainty_policy"] not in UNCERTAINTY_POLICIES:
        v.err("invalid_uncertainty_policy", "semantics.uncertainty_policy")
    if "validity_limitations" in S_ and not (isinstance(S_["validity_limitations"], list)
                                             and all(isinstance(x, str) for x in S_["validity_limitations"])):
        v.err("invalid_limitations", "semantics.validity_limitations")

    # spatial
    layer_ids: dict[str, dict[str, Any]] = {}
    th = P.get("thematic_layers")
    if not isinstance(th, list) or len(th) != 1:
        v.err("exactly_one_thematic_layer_required", "spatial.thematic_layers")
        th = th if isinstance(th, list) else []
    for i, layer in enumerate(th):
        lid = _layer(v, layer, f"spatial.thematic_layers[{i}]", True)
        if lid:
            layer_ids[lid] = layer
    refs = P.get("reference_layers", [])
    if not isinstance(refs, list):
        v.err("invalid_reference_layers", "spatial.reference_layers"); refs = []
    for i, layer in enumerate(refs):
        lid = _layer(v, layer, f"spatial.reference_layers[{i}]", False)
        if lid:
            if lid in layer_ids:
                v.err("duplicate_layer_id", f"spatial.reference_layers[{i}]", lid)
            layer_ids[lid] = layer
    sa = P.get("study_area_geometry_ref")
    if sa not in layer_ids or layer_ids.get(sa, {}).get("role") != "study_area":
        v.err("study_area_layer_required", "spatial.study_area_geometry_ref")
    for c in P.get("geographic_context_refs", []) or []:
        if c not in layer_ids:
            v.err("unknown_context_layer", "spatial.geographic_context_refs", c)
    ref_lists: dict[str, list[Any]] = {}
    for f in ("input_dataset_refs", "upstream_result_refs"):
        val = P.get(f, [])
        if val is None:
            val = []
        if not isinstance(val, list):  # tür önce: skaler/nesne yinelenmez, birleşik doğrulama hatası olur
            v.err("invalid_ref_list", f"spatial.{f}", type(val).__name__)
            val = []
        ref_lists[f] = val
        for i, r in enumerate(val):
            validate_ref(v, r, f"spatial.{f}[{i}]")
    used = [lay.get("ref") for lay in layer_ids.values() if isinstance(lay.get("ref"), dict)]
    declared = ref_lists["input_dataset_refs"] + ref_lists["upstream_result_refs"]
    for r in used:
        if r not in declared:
            v.err("layer_ref_not_declared", "spatial.input_dataset_refs|upstream_result_refs", r.get("kind"))
    dc = P.get("display_crs")
    if not (isinstance(dc, dict) and (("native_of" in dc and dc["native_of"] in layer_ids)
                                      or (isinstance(dc.get("definition"), str) and re.fullmatch(r"[A-Z]+:[0-9]+", dc["definition"])))):
        v.err("invalid_display_crs", "spatial.display_crs")
    ext = P.get("map_extent")
    if not isinstance(ext, dict) or ext.get("mode") not in ("study_area", "explicit"):
        v.err("invalid_map_extent", "spatial.map_extent")
    elif ext["mode"] == "study_area":
        mf = ext.get("margin_fraction", 0.04)
        if not (_num(mf) and 0 <= mf <= 0.5):
            v.err("invalid_margin_fraction", "spatial.map_extent.margin_fraction")
    else:
        b = ext.get("bounds")
        if not (isinstance(b, list) and len(b) == 4 and all(_num(x) for x in b) and b[2] > b[0] and b[3] > b[1]):
            v.err("invalid_explicit_bounds", "spatial.map_extent.bounds")
    if P.get("geometry_type") not in GEOMETRY_TYPES:
        v.err("invalid_geometry_type", "spatial.geometry_type")
    elif len(th) == 1 and isinstance(th[0], dict) and th[0].get("kind") in THEMATIC_KINDS:
        # V1: tek tematik katman → geometri türü onun türünden türetilir ("mixed" V1'de tutarlı olamaz)
        want = GEOMETRY_OF_KIND[th[0]["kind"]]
        if P["geometry_type"] != want:
            v.err("geometry_type_thematic_kind_mismatch", "spatial.geometry_type",
                  {"declared": P["geometry_type"], "thematic_kind": th[0]["kind"], "expected": want})
    if P.get("overlay_policy") not in OVERLAY_POLICIES:
        v.err("invalid_overlay_policy", "spatial.overlay_policy")
    if P.get("overlay_policy") == "local_provisional_preview" and G.get("output_class") != "local_preview":
        v.err("provisional_overlay_requires_local_preview", "spatial.overlay_policy")
    if not isinstance(P.get("coordinate_operation_refs", []), list):
        v.err("invalid_coordinate_operation_refs", "spatial.coordinate_operation_refs")

    # masks
    for f in ("valid_data_mask", "quality_exclusion_mask"):
        val = M.get(f)
        if f in M and val != "not_applicable" and (val not in layer_ids or layer_ids[val].get("role") != f):
            v.err("invalid_mask_layer", f"masks.{f}")
    if "nodata_mask" in M and M["nodata_mask"] not in ("from_raster_nodata", "not_applicable"):
        v.err("invalid_nodata_mask", "masks.nodata_mask")
    psm = M.get("physical_surface_mask")
    if "physical_surface_mask" in M and psm != "not_applicable":
        if not (isinstance(psm, dict) and psm.get("layer_id") in layer_ids and psm.get("status") in SURFACE_STATUS):
            v.err("invalid_physical_surface_mask", "masks.physical_surface_mask")
    if "outside_domain_policy" in M and M["outside_domain_policy"] not in ("show_as_outside_domain", "not_applicable"):
        v.err("invalid_outside_domain_policy", "masks.outside_domain_policy")
    if "unknown_surface_policy" in M and M["unknown_surface_policy"] not in ("show_as_unknown", "not_applicable"):
        v.err("invalid_unknown_surface_policy", "masks.unknown_surface_policy")
    if "water_policy" in M and M["water_policy"] not in WATER_POLICIES:
        v.err("invalid_water_policy", "masks.water_policy")

    # symbology
    from .symbology import CLASSIFIED_METHODS, DATA_DEPENDENT, METHODS
    meth = Y.get("classification_method")
    if meth not in METHODS:
        v.err("invalid_classification_method", "symbology.classification_method", meth)
    pid = Y.get("palette_id")
    try:
        pal = registry.palette(pid) if isinstance(pid, str) else None
        if pal is None:
            v.err("missing_palette", "symbology.palette_id")
        elif str(pal.get("status", "")).startswith("rejected"):
            v.err("palette_rejected_by_qa", "symbology.palette_id", pid)
        elif Y.get("palette_version") != pal["version"]:
            v.err("palette_version_mismatch", "symbology.palette_version", {"registry": pal["version"]})
    except CartographyError as exc:
        v.err(exc.code, "symbology.palette_id", pid)
    if Y.get("under_over_policy") not in UNDER_OVER:
        v.err("invalid_under_over_policy", "symbology.under_over_policy")
    if meth in ("fixed_thresholds", "user_breaks"):
        cb = Y.get("class_breaks")
        if not (isinstance(cb, list) and cb and all(_num(x) for x in cb)):
            v.err("class_breaks_required", "symbology.class_breaks")
        elif any(b <= a for a, b in zip(cb, cb[1:])):
            v.err("class_breaks_not_strictly_increasing", "symbology.class_breaks")
        if Y.get("presentation_only"):
            v.err("presentation_only_not_allowed_for_fixed_breaks", "symbology.presentation_only")
    if meth in DATA_DEPENDENT:
        if Y.get("presentation_only") is not True:
            v.err("data_dependent_classification_must_be_presentation_only", "symbology.presentation_only")
        if not (isinstance(Y.get("n_classes"), int) and 2 <= Y["n_classes"] <= 12):
            v.err("n_classes_required", "symbology.n_classes")
        if I.get("comparison_group_id"):
            v.err("data_dependent_breaks_forbidden_in_comparison_group", "symbology.classification_method")
    if meth in CLASSIFIED_METHODS:
        oe = Y.get("open_ended", {"low": False, "high": False})
        if not (isinstance(oe, dict) and isinstance(oe.get("low"), bool) and isinstance(oe.get("high"), bool)):
            v.err("invalid_open_ended", "symbology.open_ended")
    if meth in ("continuous", "diverging", "logarithmic"):
        nm = Y.get("normalization")
        if not (isinstance(nm, dict) and _num(nm.get("vmin")) and _num(nm.get("vmax")) and nm["vmax"] > nm["vmin"]):
            v.err("invalid_normalization", "symbology.normalization")
        if Y.get("under_over_policy") in ("not_applicable",):
            v.err("under_over_policy_required", "symbology.under_over_policy")
    if meth == "diverging" and not _num(Y.get("center_value")):
        v.err("center_value_required", "symbology.center_value")
    if meth == "logarithmic":
        nm = Y.get("normalization") or {}
        if _num(nm.get("vmin")) and nm["vmin"] <= 0:
            v.err("log_scale_invalid_domain", "symbology.normalization.vmin")
        if Y.get("nonpositive_policy") not in ("mask_as_nodata", "error"):
            v.err("nonpositive_policy_required", "symbology.nonpositive_policy")
    if meth == "categorical":
        cats = Y.get("categories")
        if not (isinstance(cats, list) and cats):
            v.err("categories_required", "symbology.categories")
        else:
            for c in cats:
                for loc, table in tr_data["locales"].items():
                    if not isinstance(c, dict) or c.get("label_key") not in table:
                        v.err("missing_translation", "symbology.categories", f"{loc}:{(c or {}).get('label_key')}")
    vr = Y.get("valid_range")
    if vr is not None and not (isinstance(vr, list) and len(vr) == 2 and all(_num(x) for x in vr) and vr[1] > vr[0]):
        v.err("invalid_valid_range", "symbology.valid_range")
    crit = Y.get("critical")
    if crit is not None:
        ok = (isinstance(crit, dict) and set(crit) <= {"classes", "states"} and crit
              and all(isinstance(crit.get(k, []), list) for k in ("classes", "states"))
              and all(isinstance(x, int) and not isinstance(x, bool) for x in crit.get("classes", []))
              and all(s in CRITICAL_STATES for s in crit.get("states", [])))
        if not ok:
            v.err("invalid_critical", "symbology.critical", crit)
        elif crit.get("classes"):
            if meth == "categorical":
                codes = {c.get("code") for c in (Y.get("categories") or []) if isinstance(c, dict)}
                bad = [x for x in crit["classes"] if x not in codes]
            elif meth in CLASSIFIED_METHODS:
                bad = [x for x in crit["classes"] if x < 0]
            else:
                bad = list(crit["classes"])  # sürekli haritada sınıf yok
            if bad:
                v.err("critical_class_not_in_mapping", "symbology.critical.classes", bad)
    for f in ("comparison_color_policy", "comparison_extent_policy"):
        if Y.get(f) not in COMPARISON_POLICIES:
            v.err("invalid_comparison_policy", f"symbology.{f}")
        if I.get("comparison_group_id") and Y.get(f) != "shared_group":
            v.err("comparison_group_requires_shared_policy", f"symbology.{f}")

    # presentation
    for f in ("title_tr", "title_en"):
        t = PR.get(f)
        if f in PR and not (isinstance(t, str) and 1 <= len(t.strip()) <= 160):
            v.err("invalid_title", f"presentation.{f}")
    if PR.get("locale") not in LOCALES:
        v.err("invalid_locale", "presentation.locale", PR.get("locale"))
    for f, fn in (("style_profile", registry.style), ("layout_profile", registry.layout)):
        if f in PR:
            try:
                fn(PR[f])
            except CartographyError as exc:
                v.err(exc.code, f"presentation.{f}", PR[f])
    eps = PR.get("export_profiles")
    if not (isinstance(eps, list) and eps):
        v.err("export_profiles_required", "presentation.export_profiles")
    else:
        for e in eps:
            try:
                registry.export_profile(e)
            except CartographyError as exc:
                v.err(exc.code, "presentation.export_profiles", e)
    if PR.get("annotation_policy") not in ANNOTATION_POLICIES:
        v.err("invalid_annotation_policy", "presentation.annotation_policy")
    if PR.get("color_mode", "colour") not in COLOR_MODES:
        v.err("invalid_color_mode", "presentation.color_mode", PR.get("color_mode"))
    if PR.get("study_area_semantics", "study_area") not in STUDY_AREA_SEMANTICS:
        v.err("invalid_study_area_semantics", "presentation.study_area_semantics", PR.get("study_area_semantics"))
    if PR.get("legend_variant", "standard") not in LEGEND_VARIANTS:
        v.err("invalid_legend_variant", "presentation.legend_variant", PR.get("legend_variant"))
    if PR.get("context_fallback_mode", "gap_only") not in CONTEXT_FALLBACK_MODES:
        v.err("invalid_context_fallback_mode", "presentation.context_fallback_mode", PR.get("context_fallback_mode"))
    if not isinstance(PR.get("legend_range_endpoints", False), bool):
        v.err("invalid_legend_range_endpoints", "presentation.legend_range_endpoints", PR.get("legend_range_endpoints"))
    loc = PR.get("locator")
    if loc is not None:
        if not (isinstance(loc, dict) and {"country_code", "place"} <= set(loc) <= {"country_code", "place", "frame_outline"}
                and loc.get("frame_outline", "auto") in LOCATOR_FRAME_OUTLINE
                and isinstance(loc.get("country_code"), str) and re.fullmatch(r"[A-Z]{3}", loc["country_code"])
                and isinstance(loc.get("place"), str) and 0 < len(loc["place"]) <= 80):
            v.err("invalid_locator", "presentation.locator", loc)
    tp = PR.get("temporal_display_policy")
    if tp not in TEMPORAL_POLICIES:
        v.err("invalid_temporal_display_policy", "presentation.temporal_display_policy")

    # governance
    oc = G.get("output_class")
    if oc not in OUTPUT_CLASSES:
        v.err("invalid_output_class", "governance.output_class")
    if pt == "synthetic_fixture" and oc != "synthetic_fixture":
        v.err("synthetic_product_requires_synthetic_output_class", "governance.output_class")
    kinds = {r.get("kind") for r in used}
    if oc == "synthetic_fixture" and kinds - {"fixture"}:
        v.err("synthetic_output_must_use_only_fixtures", "governance.output_class")
    if oc in ("production", "local_preview") and "fixture" in kinds:
        v.err("fixture_input_in_non_synthetic_output", "governance.output_class")
    if pt != "synthetic_fixture" and oc == "synthetic_fixture":
        v.err("synthetic_output_class_requires_synthetic_product", "identity.product_type")
    if G.get("source_restrictions") != "inherit":
        v.err("source_restrictions_must_inherit", "governance.source_restrictions")
    if G.get("derived_access_class") not in ("inherit", "PUBLIC", "RESTRICTED", "UNKNOWN"):
        v.err("invalid_derived_access_class", "governance.derived_access_class")
    for f in ("software_provenance", "input_fingerprints"):
        if G.get(f) != "engine_recorded":
            v.err("must_be_engine_recorded", f"governance.{f}")
    ra = G.get("required_attribution")
    if not (isinstance(ra, list) and all(isinstance(a, dict) and a.get("tr") and a.get("en") for a in ra)):
        v.err("invalid_required_attribution", "governance.required_attribution")
    if not isinstance(G.get("licenses"), list):
        v.err("invalid_licenses", "governance.licenses")
    if not isinstance(G.get("approval_refs"), list):
        v.err("invalid_approval_refs", "governance.approval_refs")

    if v.issues:
        raise SpecValidationError(v.issues)
    s["spec_sha256"] = fingerprint({k: s[k] for k in ("map_spec_version",) + GROUPS})
    return s


def locales_of(spec: dict[str, Any]) -> list[str]:
    loc = spec["presentation"]["locale"]
    return ["tr-TR", "en"] if loc == "both" else [loc]


def layers(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for lay in spec["spatial"]["thematic_layers"] + spec["spatial"]["reference_layers"]:
        out[lay["layer_id"]] = lay
    return out


def field_table() -> list[dict[str, Any]]:
    return [{"group": g or "(root)", "field": f, "type": t, "required": r, "rule": rule} for g, f, t, r, rule in FIELDS]


def comparison_signature(spec: dict[str, Any]) -> dict[str, Any]:
    """Karşılaştırma grubunda birebir aynı olması gereken alanlar."""
    y = spec["symbology"]
    return {"quantity_kind": spec["semantics"]["quantity_kind"], "unit": spec["semantics"]["unit"],
            "classification_method": y["classification_method"], "class_breaks": y.get("class_breaks"),
            "open_ended": y.get("open_ended"), "normalization": y.get("normalization"),
            "center_value": y.get("center_value"), "palette_id": y["palette_id"],
            "palette_version": y["palette_version"], "under_over_policy": y["under_over_policy"],
            "masks": spec["masks"], "map_extent": spec["spatial"]["map_extent"],
            "display_crs": spec["spatial"]["display_crs"], "layout_profile": spec["presentation"]["layout_profile"]}


def validate_comparison_group(specs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aynı ``comparison_group_id`` taşıyan MapSpec'ler ortak sınıf, normalizasyon, palet, maske, kapsam, CRS ve
    çerçeve boyutu kullanmalıdır. Her rastere ayrı min-max germe YASAKTIR."""
    if len(specs) < 2:
        raise CartographyError("comparison_group_needs_two_maps")
    gids = {s["identity"].get("comparison_group_id") for s in specs}
    if len(gids) != 1 or None in gids:
        raise CartographyError("comparison_group_id_mismatch", sorted(map(str, gids)))
    base = comparison_signature(specs[0])
    diffs = []
    for s in specs[1:]:
        sig = comparison_signature(s)
        for k in base:
            if sig[k] != base[k]:
                diffs.append({"map_id": s["identity"]["map_id"], "field": k})
    if diffs:
        raise CartographyError("comparison_group_inconsistent", diffs)
    return {"group_id": gids.pop(), "maps": [s["identity"]["map_id"] for s in specs],
            "signature_sha256": fingerprint(base)}
