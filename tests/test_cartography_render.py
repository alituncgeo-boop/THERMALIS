"""SCE uçtan uca: render → dışa aktarım → QA → atomik bundle → bağımsız doğrulama.

Belirlenimcilik, kimlik katmanları, statü değişmezleri, kurcalama tespiti, hata kipleri, HEAT yalıtımı ve CLI.
Yalnız SENTETİK fikstürler; çıktılar pytest geçici dizinine yazılır (repoya asla).
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from thermalis.analysis.cartography import bundle, examples, export
from thermalis.analysis.cartography import resolve as R
from thermalis.analysis.cartography import spec as S
from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.pipeline import render_map, statuses

ALL_EXPORTS = ["screen_preview", "publication_300_png", "hybrid_pdf", "portable_svg", "editable_svg",
               "publication_300_tiff"]


def _spec(**kw):
    kw.setdefault("layout", "wide_atlas")
    return examples.synthetic_spec("lst", quality_mask=True, exports=ALL_EXPORTS, **kw)


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    out = tmp_path_factory.mktemp("carto_a")
    r = render_map(_spec(), None, out)
    return out, r


def _bundle(out: Path, r: dict) -> Path:
    return out / r["bundle"]


def _manifest(out: Path, r: dict) -> dict:
    return json.loads((_bundle(out, r) / "manifest.json").read_text(encoding="utf-8"))


def test_full_render_passes_qa_and_validation(full):
    out, r = full
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    rep = bundle.validate_map_artifacts(_bundle(out, r))
    assert rep["status"] == "PASS", [c for c in rep["checks"] if c["status"] != "PASS"]
    assert r["bundle"].startswith("synthetic_fixtures/synthetic-coastal-lst/pres_")


def test_separate_tr_and_en_sheets(full):
    out, r = full
    files = sorted(a["file"] for a in r["artifacts"])
    assert len(files) == 2 * len(ALL_EXPORTS)
    assert {f.split("_", 1)[0] for f in files} == {"tr-TR", "en"}
    ids = {a["artifact_id"] for a in r["artifacts"]}
    assert len(ids) == len(files)  # dil kimliğe dahildir
    m = _manifest(out, r)
    assert set(m["captions"]) == {"tr-TR", "en"}
    tr_caption = (_bundle(out, r) / "tr-TR_caption.txt").read_text(encoding="utf-8")
    en_caption = (_bundle(out, r) / "en_caption.txt").read_text(encoding="utf-8")
    assert tr_caption != en_caption
    assert "Sentetik" in tr_caption and "Synthetic" in en_caption


def test_status_invariants(full):
    _, r = full
    st = r["statuses"]
    assert st["owner_visual_approval_status"] == "PENDING_OWNER_VISUAL_REVIEW"
    assert st["publication_authorization_status"] == "NOT_AUTHORIZED"
    assert st["publication_eligibility_status"] == "NOT_ELIGIBLE"
    assert "output_class_synthetic_fixture" in st["publication_eligibility_reasons"]
    assert "owner_visual_approval_pending" in st["publication_eligibility_reasons"]
    assert st["scientific_input_status"] == "SYNTHETIC_FIXTURE"


def test_manifest_has_three_identity_layers_and_no_local_paths(full):
    out, r = full
    m = _manifest(out, r)
    assert m["identity"]["scientific"]["id"] == r["scientific_id"]
    assert m["identity"]["presentation"]["id"] == r["presentation_id"]
    assert len(m["identity"]["artifacts"]) == 2 * len(ALL_EXPORTS)
    text = (_bundle(out, r) / "manifest.json").read_text(encoding="utf-8")
    assert str(out) not in text and str(out).replace("\\", "/") not in text
    assert not bundle.ABS_PATH.search(text)


def test_sheet_record_geodesy_within_tolerance(full):
    out, r = full
    for sh in _manifest(out, r)["sheets"]:
        rec = sh["record"]
        assert rec["scale_bar"]["relative_error"] <= 0.005
        assert rec["north_arrow"]["angle_error_deg"] <= 0.5


def test_rendering_is_byte_deterministic(full, tmp_path):
    out, r = full
    r2 = render_map(_spec(), None, tmp_path)
    assert r2["presentation_id"] == r["presentation_id"]
    assert r2["scientific_id"] == r["scientific_id"]
    b1, b2 = _bundle(out, r), _bundle(tmp_path, r2)
    for a in r["artifacts"]:
        assert (b1 / a["file"]).read_bytes() == (b2 / a["file"]).read_bytes(), a["file"]
    assert (b1 / "manifest.json").read_bytes() == (b2 / "manifest.json").read_bytes()


def test_scientific_identity_independent_of_presentation(full, tmp_path):
    _, r = full
    r2 = render_map(examples.synthetic_spec("lst", quality_mask=True, layout="a4_landscape", locale="en"),
                    None, tmp_path)
    assert r2["scientific_id"] == r["scientific_id"]
    assert r2["presentation_id"] != r["presentation_id"]


def test_rerender_replaces_bundle_atomically(full, tmp_path):
    a = render_map(examples.synthetic_spec("lst", locale="en"), None, tmp_path)
    b = render_map(examples.synthetic_spec("lst", locale="en"), None, tmp_path)
    assert a["bundle"] == b["bundle"]
    leftovers = [p.name for p in (tmp_path / a["bundle"]).parent.iterdir() if p.name.startswith(".")]
    assert leftovers == []


def test_failed_render_leaves_no_partial_bundle(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full (simulated)")

    monkeypatch.setattr(export, "write", boom)
    with pytest.raises(RuntimeError):
        render_map(examples.synthetic_spec("lst", locale="en"), None, tmp_path)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


# --- kurcalama tespiti ------------------------------------------------------------------------------------------------

@pytest.fixture()
def copy_bundle(full, tmp_path):
    out, r = full
    dst = tmp_path / "b"
    shutil.copytree(_bundle(out, r), dst)
    return dst


def _failed(rep):
    return {c["id"] for c in rep["checks"] if c["status"] != "PASS"}


def test_tampered_artifact_detected(copy_bundle):
    p = copy_bundle / "en_screen_preview.png"
    data = bytearray(p.read_bytes()); data[-20] ^= 0xFF
    p.write_bytes(bytes(data))
    rep = bundle.validate_map_artifacts(copy_bundle)
    assert rep["status"] == "FAIL" and "sha256.en_screen_preview.png" in _failed(rep)


def test_unlisted_file_detected(copy_bundle):
    (copy_bundle / "notes.txt").write_text("x", encoding="utf-8")
    rep = bundle.validate_map_artifacts(copy_bundle)
    assert "no_unlisted_files" in _failed(rep)


def test_self_granted_authorization_detected(copy_bundle):
    mp = copy_bundle / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["statuses"]["publication_authorization_status"] = "AUTHORIZED"
    m["statuses"]["owner_visual_approval_status"] = "APPROVED"
    mp.write_text(json.dumps(m), encoding="utf-8")
    rep = bundle.validate_map_artifacts(copy_bundle)
    assert {"publication_not_authorized", "owner_approval_not_self_granted"} <= _failed(rep)


def test_presentation_basis_edit_detected(copy_bundle):
    mp = copy_bundle / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["presentation_basis"]["locales"] = ["en"]
    mp.write_text(json.dumps(m), encoding="utf-8")
    assert "presentation_id_consistent" in _failed(bundle.validate_map_artifacts(copy_bundle))


# --- hata kipleri -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kw,code", [
    (dict(thematic_fixture="rotated"), "unsupported_raster_orientation"),
    (dict(thematic_fixture="no_crs"), "missing_crs"),
    (dict(variable="lst_quantile", thematic_fixture="constant"), "constant_values_cannot_be_classified"),
    (dict(variable="lst_continuous", thematic_fixture="outlier", under_over_policy="error"), "values_out_of_range"),
    (dict(thematic_fixture="negative", open_ended={"low": False, "high": True}, under_over_policy="error"),
     "values_out_of_range"),
])
def test_failure_modes_block_rendering(tmp_path, kw, code):
    kw = dict(kw); var = kw.pop("variable", "lst")
    with pytest.raises(CartographyError) as ei:
        render_map(examples.synthetic_spec(var, locale="en", **kw), None, tmp_path)
    assert ei.value.code == code
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def _render_en(tmp_path, **kw):
    r = render_map(examples.synthetic_spec("lst", locale="en", **kw), None, tmp_path)
    m = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    return r, m


def test_all_nodata_raster_fails_qa(tmp_path):
    r, _ = _render_en(tmp_path, thematic_fixture="all_nodata")
    assert r["qa_status"] == "FAIL"
    assert "scientific_representation.en.thematic_has_valid_cells" in r["blocking_failures"]


def test_outlier_outside_valid_range_fails_qa(tmp_path):
    r, _ = _render_en(tmp_path, thematic_fixture="outlier")
    assert "scientific_representation.en.values_within_valid_range" in r["blocking_failures"]


def test_nan_and_inf_never_drawn_as_values(tmp_path):
    r, m = _render_en(tmp_path, thematic_fixture="nan_inf")
    disp = m["sheets"][0]["record"]["thematic"]["display"]
    assert disp["non_finite_source_cells"] > 0
    sc = disp["source_counts"]
    w = disp["window"]
    assert sum(sc.values()) == w["cols"] * w["rows"]
    # NaN/Inf hücreleri yalnız NoData veya alan dışı olabilir; hiçbiri geçerli veri sayılmaz
    assert sc.get("nodata", 0) + sc.get("outside_domain", 0) >= disp["non_finite_source_cells"]
    states = {it.get("state") for it in m["sheets"][0]["record"]["legend"]["items"]}
    assert "nodata" in states
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS")


def test_constant_field_with_fixed_thresholds_renders(tmp_path):
    r, _ = _render_en(tmp_path, thematic_fixture="constant")
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS")


def test_reprojection_with_exact_conversion_is_authorized(tmp_path):
    s = examples.synthetic_spec("landcover", locale="en", thematic_fixture="lst_utm25")
    r = render_map(s, None, tmp_path)
    m = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    op = next(o for o in m["coordinate_operations"] if o["layer_id"] == "thematic")
    assert op["kind"] == "conversion_only" and op["authorized"] is True
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS")


def _custom_datum_spec():
    s = examples.synthetic_spec("lst", area="elongate", locale="en")
    s["spatial"]["display_crs"] = {"definition": "EPSG:32732"}  # WGS 84 / UTM 32S; kaynak: sentetik datum
    return S.validate_map_spec(s)


def test_unverified_coordinate_operation_is_blocked(tmp_path):
    with pytest.raises(CartographyError) as ei:
        render_map(_custom_datum_spec(), None, tmp_path)
    assert ei.value.code == "unverified_coordinate_operation"


def test_provisional_overlay_only_marks_preview_and_is_never_eligible():
    s = copy.deepcopy(_custom_datum_spec())
    s["spatial"]["overlay_policy"] = "local_provisional_preview"
    s["governance"]["output_class"] = "local_preview"  # çözümleme düzeyi (fikstürler pafta olarak önizlemeye giremez)
    res = R.resolve_map_inputs(s)
    assert res.provisional_overlay is True
    assert any("provisional overlay" in x for x in res.limitations)
    assert any(not o["authorized"] for o in res.operations)
    st = statuses(res, [], {"status": "PASS"}, {"status": "candidate"})
    assert st["publication_eligibility_status"] == "NOT_ELIGIBLE"
    assert "provisional_overlay" in st["publication_eligibility_reasons"]


def test_declared_access_class_must_match_inputs(tmp_path):
    s = examples.synthetic_spec("lst", locale="en")
    s["governance"]["derived_access_class"] = "RESTRICTED"
    with pytest.raises(CartographyError) as ei:
        render_map(s, None, tmp_path)
    assert ei.value.code == "declared_access_class_mismatch"


def test_inherited_limitation_cannot_be_dropped(tmp_path):
    s = examples.synthetic_spec("lst", locale="en")
    s["semantics"]["validity_limitations"] = ["something else"]
    with pytest.raises(CartographyError) as ei:
        render_map(s, None, tmp_path)
    assert ei.value.code == "inherited_limitation_missing"


def test_declared_acceptance_status_must_match(tmp_path):
    s = examples.synthetic_spec("lst", locale="en")
    s["semantics"]["scientific_acceptance_status"] = "PASS:OWNER_ACCEPTED"
    with pytest.raises(CartographyError) as ei:
        render_map(s, None, tmp_path)
    assert ei.value.code == "declared_acceptance_status_mismatch"


@pytest.mark.parametrize("field,text,check", [
    ("title_en", "Synthetic Surface Temperature DRAFT", "no_forbidden_sheet_content"),
    ("subtitle_en", "Scene of 2026-07-14", "no_dates_on_sheet"),
])
def test_forbidden_sheet_content_and_dates_fail_qa(tmp_path, field, text, check):
    s = examples.synthetic_spec("lst", locale="en")
    s["presentation"][field] = text
    r = render_map(s, None, tmp_path)
    assert f"cartographic.en.{check}" in r["blocking_failures"]


def test_missing_translation_is_an_error_not_a_fallback():
    from thermalis.analysis.cartography.i18n import Translator

    t = Translator("en")
    with pytest.raises(CartographyError) as ei:
        t.t("legend.no_such_key")
    assert ei.value.code == "missing_translation"
    with pytest.raises(CartographyError):
        Translator("de")


def test_restricted_output_inside_repository_is_blocking():
    from types import SimpleNamespace

    from thermalis.analysis.cartography import qa

    res = SimpleNamespace(access={"classification": "RESTRICTED", "synthetic_only": False},
                          spec={"governance": {"output_class": "production"}}, provisional_overlay=False,
                          inputs=[{"content_sha256": "x"}])
    q = qa.Collector()
    qa.governance_checks(q, res, out_root_inside_repo=True)
    assert "reproducibility_governance.restricted_output_outside_repository" in q.summary()["blocking_failures"]
    q = qa.Collector()
    qa.governance_checks(q, res, out_root_inside_repo=False)
    assert q.summary()["status"] == "PASS"


def test_default_output_root_is_outside_repository(tmp_path, monkeypatch):
    from thermalis.analysis.cartography.cli import default_out_root

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "cfg"))
    repo = Path(__file__).resolve().parents[1]
    assert not default_out_root().resolve().is_relative_to(repo)
    assert not bundle.inside_git_repository(tmp_path)


# --- HEAT yalıtımı ve CLI ---------------------------------------------------------------------------------------------

def test_heat_package_does_not_depend_on_cartography():
    heat = Path(__file__).resolve().parents[1] / "src" / "thermalis" / "analysis" / "heat"
    offenders = [p.name for p in heat.rglob("*.py") if "cartography" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_cli_render_and_validate(tmp_path, monkeypatch, capsys):
    from thermalis.cli import main

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "cfg"))
    sp = tmp_path / "spec.json"
    sp.write_text(json.dumps(examples.synthetic_spec("flag", locale="en"), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["analysis", "carto", "render", "--spec", str(sp), "--out", str(out)]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["status"] == "rendered"
    assert main(["analysis", "carto", "validate", str(out / res["bundle"])]) == 0


def test_cli_reports_invalid_spec(tmp_path, monkeypatch, capsys):
    from thermalis.cli import main

    monkeypatch.setenv("THERMALIS_CONFIG_DIR", str(tmp_path / "cfg"))
    s = examples.synthetic_spec("lst", locale="en"); s["symbology"]["palette_id"] = "jet"
    sp = tmp_path / "spec.json"
    sp.write_text(json.dumps(s), encoding="utf-8")
    assert main(["analysis", "carto", "render", "--spec", str(sp), "--out", str(tmp_path / "o")]) == 2
    rep = json.loads(capsys.readouterr().out)
    assert "prohibited_palette" in [i["code"] for i in rep["issues"]]
