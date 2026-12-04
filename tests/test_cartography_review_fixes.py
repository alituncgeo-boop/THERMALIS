"""PR #23 inceleme bulgularının regresyon testleri (bilimsel kimlik, vektör geçerli aralık, yeniden izdüşümde
maske ve sınıf korunumu, yetkili koordinat işleminin birebir uygulanması, karşılaştırma grubu, bundle güvenliği)."""

from __future__ import annotations

import json
import os

import numpy as np
import pytest
from osgeo import gdal, ogr, osr

from thermalis.analysis.cartography import bundle as B
from thermalis.analysis.cartography import examples, registry
from thermalis.analysis.cartography import layers as L
from thermalis.analysis.cartography import resolve as R
from thermalis.analysis.cartography import spec as S
from thermalis.analysis.cartography import symbology as sym
from thermalis.analysis.cartography.colorscience import min_pairwise_de
from thermalis.analysis.cartography.errors import CartographyError, SpecValidationError
from thermalis.analysis.cartography.layers import Provenance, RasterLayer, VectorLayer
from thermalis.analysis.cartography.pipeline import build_mapping, render_map
from thermalis.analysis.heat import crs as hcrs

gdal.UseExceptions(); ogr.UseExceptions(); osr.UseExceptions()


def _codes(spec):
    with pytest.raises(SpecValidationError) as ei:
        S.validate_map_spec(spec)
    return {i["code"] for i in ei.value.issues}


def _srs(code):
    s = osr.SpatialReference(); s.SetFromUserInput(code); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _prov():
    return Provenance(kind="fixture", ident={"fixture_id": "test"}, access="SYNTHETIC", license="CC0",
                      content_sha256="0" * 64, synthetic=True)


def _raster(arr, gt, crs, nodata=None, dtype=gdal.GDT_Float32, role="thematic", lid="thematic"):
    ds = gdal.GetDriverByName("MEM").Create("", arr.shape[1], arr.shape[0], 1, dtype)
    ds.SetGeoTransform(gt); ds.SetProjection(crs.ExportToWkt())
    b = ds.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(nodata)
    b.WriteArray(arr)
    return RasterLayer(lid, role, "raster_continuous", ds, 1, crs, _prov())


# --- bilimsel kimlik ---------------------------------------------------------------------------------------------------

def test_scientific_identity_includes_selected_field_and_variable():
    base = S.validate_map_spec(examples.synthetic_spec("density", locale="en"))
    sci = R.resolve_map_inputs(base).scientific_identity
    assert sci["thematic_selection"]["value_field"] == "density"
    assert sci["variable"]["quantity_kind"] == "population_density"
    other = examples.synthetic_spec("density", locale="en")
    other["spatial"]["thematic_layers"][0]["value_field"] = "district_id"
    assert R.resolve_map_inputs(S.validate_map_spec(other)).scientific_identity != sci
    # yalnız sunum ayarı (palet) bilimsel kimliği değiştirmez
    pres = examples.synthetic_spec("density", locale="en", palette_id="batlow")
    assert R.resolve_map_inputs(S.validate_map_spec(pres)).scientific_identity == sci


def test_scientific_identity_records_raster_band():
    sci = R.resolve_map_inputs(S.validate_map_spec(examples.synthetic_spec("lst", locale="en"))).scientific_identity
    assert sci["thematic_selection"]["band"] == 1 and sci["thematic_selection"]["layer_kind"] == "raster_continuous"


# --- vektör geçerli aralık -----------------------------------------------------------------------------------------------

def test_vector_valid_range_is_enforced(tmp_path):
    s = examples.synthetic_spec("density", locale="en", valid_range=[0.0, 2500.0])
    r = render_map(s, None, tmp_path)
    assert r["qa_status"] == "FAIL"
    assert any(f.endswith("values_within_valid_range") for f in r["blocking_failures"])
    ok = render_map(examples.synthetic_spec("density", locale="en", valid_range=[0.0, 100000.0]), None, tmp_path)
    assert not any(f.endswith("values_within_valid_range") for f in ok["blocking_failures"])


# --- yeniden izdüşüm: maskeler ve sınıflar -------------------------------------------------------------------------------

SRC = "EPSG:32635"
DST = "EPSG:32634"   # aynı datum (WGS 84), farklı izdüşüm → conversion_only


def _frame_and_ops():
    src, dst = _srs(SRC), _srs(DST)
    op = R.coordinate_operation(src, dst, None)
    assert op["kind"] == "conversion_only" and op["authorized"]
    return src, dst, op


def test_masks_are_reprojected_onto_thematic_output_grid():
    src, dst, op = _frame_and_ops()
    gt = (600000.0, 100.0, 0.0, 4550000.0, 0.0, -100.0)
    vals = np.full((60, 60), 25.0, dtype=np.float32)
    mask = np.zeros((60, 60), dtype=np.uint8); mask[:, :30] = 1          # batı yarısı kalite dışı
    th = _raster(vals, gt, src, nodata=-9999.0)
    qm = _raster(mask, gt, src, dtype=gdal.GDT_Byte, role="quality_exclusion_mask", lid="qmask")
    ct = osr.CoordinateTransformation(src, dst)
    x0, y0, _ = ct.TransformPoint(600500.0, 4544500.0); x1, y1, _ = ct.TransformPoint(605500.0, 4549500.0)
    frame = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    pal = registry.palette("batlow")
    m = sym.continuous_mapping(palette=pal, method="continuous", vmin=20.0, vmax=30.0, center=None,
                               under_over_policy="extend_end_colors")
    sym.attach_special_colors(m, registry.style("SCIENTIFIC_ATLAS_V1")[0]["colors"])
    warped = L.warp_to_frame(th, dst, frame, 100, "average", operation=op)
    wm = L.warp_mask_to_grid(qm, warped, op)
    assert warped.same_grid(wm)
    dr = L.display_raster(warped, frame, 100, m, masks={"quality_exclusion_mask": wm}, vector_masks={})
    counts = dr.stats["display_counts"]
    assert counts.get("quality_excluded", 0) > 0 and counts.get("valid", 0) > 0


def test_classified_reprojection_classifies_at_source_and_uses_mode():
    """Her 100 m bloğun %70'i sınıf 0, %30'u sınıf 1; blok merkezi sınıf 1. Ham değerlerin en yakın komşu taşınması
    sınıf 1 seçer; kaynakta sınıflama + çoğunluk sınıf 0 vermelidir."""
    src, dst, op = _frame_and_ops()
    gt = (600000.0, 10.0, 0.0, 4550000.0, 0.0, -10.0)
    block = np.full((10, 10), 20.0); block[3:7, 2:9] = 30.0; block[:1, :2] = 30.0     # 30 hücre sınıf 1, merkez dahil
    assert (block == 30.0).sum() == 30
    vals = np.tile(block, (40, 40)).astype(np.float32)
    th = _raster(vals, gt, src, nodata=-9999.0)
    pal = registry.palette("batlow")
    m = sym.classified_mapping([0.0, 25.0, 40.0], open_low=False, open_high=False, palette=pal,
                               method="fixed_thresholds", under_over_policy="distinct_out_of_range")
    sym.attach_special_colors(m, registry.style("SCIENTIFIC_ATLAS_V1")[0]["colors"])
    codes, pre = L.classify_to_codes(th, m, {})
    assert pre["source_classes"] == [0, 1] and pre["source_min"] == 20.0 and pre["source_max"] == 30.0
    ct = osr.CoordinateTransformation(src, dst)
    x0, y0, _ = ct.TransformPoint(600500.0, 4546500.0); x1, y1, _ = ct.TransformPoint(603500.0, 4549500.0)
    frame = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    w = 30   # ≈ 100 m görüntü hücresi
    warped = L.warp_codes_to_frame(codes, dst, frame, w, op)
    dr = L.display_raster(warped, frame, w, m, masks={}, vector_masks={}, precoded=pre)
    assert dr.stats["display_classes"] == [0]
    assert "mode" in dr.stats["resampling"]
    near = L.warp_to_frame(th, dst, frame, w, "near", operation=op)
    raw = near.ds.GetRasterBand(1).ReadAsArray()
    # karşı örnek: ham değerin en yakın komşu taşınması, çoğunluğu sınıf 0 olan hücrelerin önemli bir kısmını
    # azınlık sınıfı 1'e boyardı (yön değişen kafeste örnek konumları bloklara göre kayar)
    assert (raw == 30.0).mean() > 0.1


def test_precoded_raster_rejects_additional_raster_masks():
    src, _, _ = _frame_and_ops()
    th = _raster(np.zeros((4, 4), dtype=np.float32), (0, 1, 0, 4, 0, -1), src)
    m = sym.categorical_mapping([{"code": 0, "label_key": "class.absent", "color_index": 0}],
                                registry.palette("binary_presence"))
    with pytest.raises(CartographyError) as ei:
        L.display_raster(th, (0, 0, 4, 4), 4, m, masks={"valid_data_mask": th}, vector_masks={}, precoded={})
    assert ei.value.code == "precoded_raster_masks_already_applied"


# --- koordinat işlemi: kaydedilen işlem uygulanır --------------------------------------------------------------------------

needs_projinfo = pytest.mark.skipif(hcrs._projinfo() is None, reason="projinfo not available")


@needs_projinfo
def test_authorized_transformation_is_bound_to_recorded_pipeline():
    src, dst = _srs("EPSG:23035"), _srs("EPSG:32635")   # ED50 → WGS 84 (farklı datum)
    op = R.coordinate_operation(src, dst, [28.5, 40.8, 29.5, 41.3])
    assert op["kind"] == "transformation" and op["authorized"] is True
    sel = op["selected"]
    assert sel["proj_pipeline"].startswith("+proj=pipeline") and sel["accuracy_m"] is not None
    assert op["candidates"][op["candidate_index"]]["name"] == sel["name"]
    p = ogr.Geometry(ogr.wkbPoint); p.AddPoint_2D(670000.0, 4540000.0)
    v = VectorLayer("ctx", "context_boundary", "point", [(p, {})], src, _prov())
    out = R.transform_vector(v, dst, {**op, "layer_id": "ctx"}).features[0][0]
    o = osr.CoordinateTransformationOptions(); o.SetOperation(sel["proj_pipeline"])
    want = osr.CoordinateTransformation(src, dst, o).TransformPoint(670000.0, 4540000.0)
    assert abs(out.GetX() - want[0]) < 1e-6 and abs(out.GetY() - want[1]) < 1e-6
    w = L.operation_warp_options(op)
    assert w["coordinateOperation"] == sel["proj_pipeline"] and "ALLOW_BALLPARK=NO" in w["transformerOptions"]


def test_unbound_authorized_transformation_is_refused():
    op = {"kind": "transformation", "authorized": True, "selected": {"name": "x"}, "layer_id": "t"}
    with pytest.raises(CartographyError) as ei:
        L.operation_warp_options(op)
    assert ei.value.code == "authorized_operation_not_bound"
    p = ogr.Geometry(ogr.wkbPoint); p.AddPoint_2D(0.0, 0.0)
    v = VectorLayer("t", "context_boundary", "point", [(p, {})], _srs("EPSG:23035"), _prov())
    with pytest.raises(CartographyError):
        R.transform_vector(v, _srs("EPSG:32635"), op)


def test_unauthorized_operation_allows_ballpark_only_for_preview():
    assert L.operation_warp_options({"kind": "transformation", "authorized": False}) == \
        {"transformerOptions": ["ALLOW_BALLPARK=YES"]}
    assert L.operation_warp_options({"kind": "conversion_only", "authorized": True}) == \
        {"transformerOptions": ["ALLOW_BALLPARK=NO"]}


# --- MapSpec doğrulaması -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [5, "x", {"kind": "fixture"}])
def test_non_list_reference_fields_are_validation_errors(bad):
    for f in ("input_dataset_refs", "upstream_result_refs"):
        s = examples.synthetic_spec("lst", locale="en")
        s["spatial"][f] = bad
        assert "invalid_ref_list" in _codes(s)


@pytest.mark.parametrize("variable,wrong", [("lst", "polygon"), ("density", "raster"), ("landcover", "mixed")])
def test_geometry_type_must_match_thematic_kind(variable, wrong):
    s = examples.synthetic_spec(variable, locale="en")
    s["spatial"]["geometry_type"] = wrong
    assert "geometry_type_thematic_kind_mismatch" in _codes(s)


# --- kategorik palet QA ----------------------------------------------------------------------------------------------------

def test_categorical_palette_qa_uses_selected_colours():
    pal = registry.palette("set2")
    rep = sym.palette_qa(pal, selected_indices=[0, 6, 7])
    assert rep["selected_indices"] == [0, 6, 7]
    d = next(c for c in rep["checks"] if c["id"] == "categorical_min_delta_e2000")["value"]
    assert d == round(min_pairwise_de(np.asarray(pal["table"], dtype=float)[[0, 6, 7]]), 2)


def test_pipeline_passes_category_colour_indices_to_palette_qa():
    res = R.resolve_map_inputs(S.validate_map_spec(examples.synthetic_spec("landcover", locale="en")))
    _m, _p, pqa = build_mapping(res)
    assert pqa["selected_indices"] == [1, 0, 6, 2]


def test_ordinal_categories_from_sequential_palette_checked_for_separation():
    res = R.resolve_map_inputs(S.validate_map_spec(examples.synthetic_spec("rank", locale="en")))
    _m, _p, pqa = build_mapping(res)
    assert any(c["id"] == "selected_categorical_min_delta_e2000" for c in pqa["checks"])


# --- DATA sınırlılıkları -----------------------------------------------------------------------------------------------------

def test_all_source_limitations_are_inherited():
    lims = [f"limitation {i}" for i in range(15)] + [{"code": "x", "text": "structured"}]
    out = R.source_limitations(lims)
    assert len(out) == 16 and out[:15] == lims[:15] and json.loads(out[15]) == lims[15]
    assert R.source_limitations(None) == [] and R.source_limitations("one") == ["one"]
    with pytest.raises(CartographyError) as ei:
        R.source_limitations({"a": 1})
    assert ei.value.code == "unrepresentable_source_limitations"


# --- karşılaştırma grubu -------------------------------------------------------------------------------------------------------

def _group():
    a = examples.synthetic_spec("lst", locale="en", comparison_group="synthetic-group-a", map_id="synthetic-a")
    b = examples.synthetic_spec("lst", locale="en", comparison_group="synthetic-group-a", map_id="synthetic-b",
                                thematic_fixture="lst_b")
    return a, b


def test_comparison_group_member_requires_group_validation(tmp_path):
    a, b = _group()
    with pytest.raises(CartographyError) as ei:
        render_map(a, None, tmp_path)
    assert ei.value.code == "comparison_group_validation_required"
    b2 = json.loads(json.dumps(b)); b2["symbology"]["class_breaks"] = [20.0, 25.0, 30.0, 35.0]
    with pytest.raises(CartographyError) as ei:
        render_map(a, None, tmp_path, comparison_group=[a, b2])
    assert ei.value.code == "comparison_group_inconsistent"
    with pytest.raises(CartographyError) as ei:
        render_map(a, None, tmp_path, comparison_group=[b, examples.synthetic_spec(
            "lst", locale="en", comparison_group="synthetic-group-a", map_id="synthetic-c")])
    assert ei.value.code == "map_not_member_of_comparison_group"
    assert not any(tmp_path.rglob("manifest.json"))


def test_comparison_group_signature_recorded(tmp_path):
    a, b = _group()
    r = render_map(a, None, tmp_path, comparison_group=[a, b])
    m = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    g = m["comparison_group"]
    assert g["group_id"] == "synthetic-group-a" and g["maps"] == ["synthetic-a", "synthetic-b"]
    assert m["presentation_basis"]["comparison_group"] == g
    assert B.validate_map_artifacts(tmp_path / r["bundle"])["status"] == "PASS"


# --- bundle güvenliği ------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def small_bundle(tmp_path_factory):
    root = tmp_path_factory.mktemp("rf")
    r = render_map(examples.synthetic_spec("flag", locale="en"), None, root)
    return root, root / r["bundle"]


@pytest.mark.parametrize("name", ["../outside.png", "..\\outside.png", "sub/x.png", "C:x.png", "..", ".hidden"])
def test_manifest_paths_confined_to_bundle(small_bundle, tmp_path, name):
    import shutil
    _, src = small_bundle
    b = tmp_path / "pres_x"; shutil.copytree(src, b)
    outside = tmp_path / "outside.png"; outside.write_bytes(b"not an artifact")
    m = json.loads((b / "manifest.json").read_text(encoding="utf-8"))
    m["identity"]["artifacts"][0]["file"] = name
    (b / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    rep = B.validate_map_artifacts(b)
    assert rep["status"] == "FAIL"
    assert any(c["id"].startswith("path_confined.") and c["status"] == "FAIL" for c in rep["checks"])


def _stage_with_old(root, pres="pres:" + "a" * 24):
    st = B.Stage(root, "synthetic_fixture", "synthetic-x", pres)
    st.write_text("a.txt", "new")
    st.final.mkdir(parents=True, exist_ok=True)
    (st.final / B.MANIFEST).write_text("{}", encoding="utf-8")
    (st.final / "a.txt").write_text("old", encoding="utf-8")
    return st


def test_failed_replacement_restores_previous_bundle(tmp_path, monkeypatch):
    st = _stage_with_old(tmp_path)
    real = os.replace
    calls = []

    def flaky(a, b):
        calls.append((a, b))
        if len(calls) == 2:
            raise OSError("simulated failure installing new bundle")
        return real(a, b)

    monkeypatch.setattr(B.os, "replace", flaky)
    with pytest.raises(OSError):
        st.commit({"x": 1})
    monkeypatch.setattr(B.os, "replace", real)
    assert (st.final / "a.txt").read_text(encoding="utf-8") == "old"
    assert not [d for d in st.final.parent.iterdir() if d.name.startswith(B.OLD_PREFIX)]


def test_interrupted_replacement_recovered_on_next_stage(tmp_path):
    map_dir = tmp_path / "synthetic_fixtures" / "synthetic-x"
    old = map_dir / f"{B.OLD_PREFIX}pres_{'b' * 24}.0123456789ab"
    old.mkdir(parents=True)
    (old / B.MANIFEST).write_text("{}", encoding="utf-8")
    # süreç iki os.replace arasında durdu: kanonik yol yok, eski bundle geçici adda
    st = B.Stage(tmp_path, "synthetic_fixture", "synthetic-x", "pres:" + "c" * 24)
    st.abort()
    assert (map_dir / f"pres_{'b' * 24}" / B.MANIFEST).is_file() and not old.exists()


def test_superseded_old_bundle_is_discarded(tmp_path):
    map_dir = tmp_path / "synthetic_fixtures" / "synthetic-x"
    final = map_dir / f"pres_{'d' * 24}"; final.mkdir(parents=True)
    (final / B.MANIFEST).write_text("{}", encoding="utf-8")
    old = map_dir / f"{B.OLD_PREFIX}pres_{'d' * 24}.0123456789ab"; old.mkdir()
    (old / B.MANIFEST).write_text("{}", encoding="utf-8")
    assert B.recover_interrupted(map_dir) == [f"discarded_superseded:pres_{'d' * 24}"]
    assert final.is_dir() and not old.exists()
