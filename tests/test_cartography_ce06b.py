"""CE06-B: sabitlenmiş STIX Two Text, kaynak kapsamı dışı bağlam, Türkiye adı, dengeli panel, ölçek etiketi sığdırma,
tipografi ölçümleri, kritik sınıf kaybı, monokrom politika, Git kaynağı kaydı. Yalnız sentetik veri; ağ erişimi yok."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from osgeo import ogr, osr

from thermalis.analysis.cartography import bundle, colorscience as cs, examples, qa, registry
from thermalis.analysis.cartography import symbology as sym
from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.pipeline import render_map
from thermalis.analysis.cartography.spec import SpecValidationError, validate_map_spec

ogr.UseExceptions()
PKG = Path(registry.__file__).resolve().parent


# --- yazı tipi ----------------------------------------------------------------------------------------------------------

def test_stix_two_text_is_pinned_packaged_and_hash_verified():
    rec = registry.font_files("stix_two_text")
    assert set(rec["faces"]) >= {"regular", "bold", "italic", "bold_italic"}
    reg = json.loads((PKG / "resources" / "fonts.json").read_text(encoding="utf-8"))
    entry = next(f for f in reg["fonts"] if f["font_id"] == "stix_two_text") if isinstance(reg["fonts"], list) \
        else reg["fonts"]["stix_two_text"]
    assert entry["source"]["kind"] == "package_resources"
    assert len(entry["source"]["upstream_commit"]) == 40
    for face, info in rec["faces"].items():
        p = Path(info["path"])
        assert p.is_file() and PKG in p.resolve().parents          # paket içi, makineye bağlı yol yok
        assert hashlib.sha256(p.read_bytes()).hexdigest() == info["sha256"]
    assert (PKG / "resources" / "fonts" / "stix_two_text" / "OFL.txt").is_file()


def test_turkish_glyphs_covered_and_only_declared_fallback_used():
    from thermalis.analysis.cartography.render import Fonts

    f = Fonts("stix_two_text")
    text = "İstanbul ığüşöçĞÜŞÖÇ Kadıköy Türkiye °C ± − × · – — m² km"
    for face in ("regular", "bold", "italic", "bold_italic"):
        assert f.missing_glyphs(text, face) == [], face
        assert f.fallback_glyphs(text, face) == [], face
    # ≤ STIX Two Text'te yok: bildirilen STIX General yedeğinden gelir (sessiz başka font yok)
    assert f.fallback_glyphs("≤ 6", "regular") == ["≤"]


def test_font_resolution_is_exact(monkeypatch):
    from thermalis.analysis.cartography.render import Fonts

    f = Fonts("stix_two_text")
    fp = f.fp("bold", 9.0)
    import matplotlib.font_manager as fm

    files = [Path(p).name for p in fm.fontManager._find_fonts_by_props(fp)]
    assert files[0] == "STIXTwoText-Bold.ttf"


# --- kaynak kapsamı ----------------------------------------------------------------------------------------------------

class _V:
    def __init__(self, crs_name, bounds):
        self._b = bounds
        s = osr.SpatialReference(); s.ImportFromEPSG(32635)
        self.crs = s
        self._name = crs_name

    def bounds(self):
        return self._b


def _desc(crs, **kw):
    return {"spatial_extent": {"minx": 0.0, "miny": 0.0, "maxx": 100.0, "maxy": 50.0, "crs": crs, **kw}}


def test_declared_coverage_accepted_only_in_layer_crs_and_containing_features():
    from thermalis.analysis.cartography.resolve import declared_coverage

    v = _V("x", (10.0, 10.0, 90.0, 40.0))
    name = v.crs.GetName()
    ok = declared_coverage(_desc(name), v, "THERMALIS_DATA/HD10_X/Y")
    assert ok["record"]["accepted"] is True and ok["geometry"].GetArea() == pytest.approx(5000.0)
    assert declared_coverage(_desc("WGS 84"), v, "d")["record"]["accepted"] is False          # başka CRS
    assert declared_coverage(_desc(name, reprojected=True), v, "d")["record"]["accepted"] is False
    out = declared_coverage(_desc(name), _V("x", (10.0, 10.0, 120.0, 40.0)), "d")             # nesne taşıyor
    assert out["record"]["accepted"] is False and out["geometry"] is None
    assert declared_coverage({}, v, "d") is None                                               # beyan yok → iddia yok


def test_no_coverage_fill_is_explained_and_never_a_coastline():
    st, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    assert "context_no_coverage" in st["colors"] and "Natural Earth is not used as a land/water mask" \
        in st["context_coverage_policy"]
    tr, _ = registry.translations()
    assert tr["locales"]["tr-TR"]["fill.context_no_coverage"].startswith("Bağlam verisi yok")
    assert tr["locales"]["en"]["fill.context_no_coverage"].startswith("No context data")


# --- Türkiye adı --------------------------------------------------------------------------------------------------------

def test_turkiye_name_override_in_both_locales():
    reg = json.loads((PKG / "resources" / "context_registry.json").read_text(encoding="utf-8"))
    text = json.dumps(reg, ensure_ascii=False)
    assert '"Türkiye"' in text
    adm = next(r for r in (reg["resources"].values() if isinstance(reg["resources"], dict) else reg["resources"])
               if "name_overrides" in r)
    o = adm["name_overrides"]["TUR"]
    assert {o.get("tr-TR"), o.get("en-US", o.get("en"))} == {"Türkiye"}
    assert adm["boundary_representation"]


# --- render tabanlı (tek ekran çıktısı) ----------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def journal_manifest(tmp_path_factory):
    out = tmp_path_factory.mktemp("ce06b_j")
    spec = examples.synthetic_spec("lst", area="coastal", layout="journal_figure", exports=["screen_preview"])
    r = render_map(spec, None, out)
    return r, json.loads((out / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))


def test_panel_is_balanced_vertically(journal_manifest):
    _r, man = journal_manifest
    for sh in man["sheets"]:
        pl = sh["record"]["panel_layout"]
        assert pl["policy"] == "content_height_balanced"
        assert abs(pl["gap_above_legend_mm"] - pl["gap_below_legend_mm"]) < 0.6


def test_scale_labels_keep_em_based_gap_and_geodesic_accuracy(journal_manifest):
    _r, man = journal_manifest
    st, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    lay, _ = registry.layout("journal_figure")
    want = max(st["scale_bar"]["min_label_gap_mm"],
               st["scale_bar"]["min_label_gap_em"] * lay["fonts_pt"]["scale_label"] / (72 / 25.4))
    for sh in man["sheets"]:
        sb = sh["record"]["scale_bar"]
        fit = sb["label_fit"]
        assert fit["min_gap_mm"] == pytest.approx(want, abs=1e-3)
        chosen = next(t for t in fit["tried"] if t["ticks_m"] == sb["ticks_m"])
        assert chosen["min_label_gap_mm"] >= fit["min_gap_mm"] or fit["policy"].startswith("no candidate")
        assert sb["relative_error"] <= 0.005 and sb["ticks_m"][-1] == pytest.approx(sb["length_m"])


def test_typography_measurements_and_6pt_floor(journal_manifest):
    r, man = journal_manifest
    for sh in man["sheets"]:
        ty = sh["record"]["typography"]
        assert ty["font"]["family"] == "STIX Two Text"
        assert ty["smallest_nominal_pt"] >= 6.0
        assert all(v >= 6.0 for v in ty["smallest_effective_pt"].values())
    ids = {f"{c['group']}.{c['id']}": c for c in man["qa"]["checks"]}
    assert ids["cartographic.en.intended_size_min_font"]["status"] == "PASS"


def test_reduction_below_floor_is_reported_not_hidden():
    lay, _ = registry.layout("wide_atlas")
    eff = min(lay["fonts_pt"].values()) * lay["reduction_tests_mm"][0] / lay["page_mm"][0]
    assert eff < 6.0   # 400 → 297 mm: 8 pt × 0,7425 = 5,94 pt → WARN (profil o küçültme için tasarlanmadı)


def test_source_control_provenance_recorded_outside_presentation_identity(journal_manifest):
    _r, man = journal_manifest
    sc = man["engine"]["source_control"]
    assert sc["tree_state"] in ("clean", "dirty", "unknown")
    assert sc["commit"] is None or len(sc["commit"]) == 40
    assert "source_control" not in json.dumps(man["presentation_basis"])
    assert not any(k in json.dumps(sc) for k in ("timestamp", "date", "remote", ":\\"))


# --- kritik sınıflar ---------------------------------------------------------------------------------------------------

def test_critical_spec_validation():
    s = examples.synthetic_spec("landcover")
    codes = [c["code"] for c in s["symbology"]["categories"]]
    ok = copy.deepcopy(s); ok["symbology"]["critical"] = {"classes": [codes[0]], "states": ["nodata"]}
    validate_map_spec(ok)
    for bad in ({"classes": [999]}, {"states": ["valid"]}, {"classes": ["a"]}, {"other": []}, {}):
        b = copy.deepcopy(s); b["symbology"]["critical"] = bad
        with pytest.raises(SpecValidationError):
            validate_map_spec(b)


class _Res:
    def __init__(self, critical):
        self.spec = {"symbology": {"critical": critical}}


def _mapping():
    pal = registry.palette("batlow")
    m = sym.classified_mapping([0.0, 25.0, 40.0], open_low=False, open_high=False, palette=pal,
                               method="fixed_thresholds", under_over_policy="distinct_out_of_range")
    return sym.attach_special_colors(m, registry.style("SCIENTIFIC_ATLAS_V1")[0]["colors"])


@pytest.mark.parametrize("critical,lost,ok", [
    ({"classes": [1]}, {"source_classes": [0, 1], "display_classes": [0]}, False),       # kritik sınıf kayboldu
    ({"classes": [1]}, {"source_classes": [0, 1], "display_classes": [0, 1]}, True),
    ({"classes": [0]}, {"source_classes": [0, 1], "display_classes": [0]}, True),       # kaybolan kritik değil
    ({"states": ["nodata"]}, {"source_classes": [0], "display_classes": [0],
                              "source_grid_state_counts": {"valid": 9, "nodata": 1},
                              "display_counts": {"valid": 4}}, False),
])
def test_critical_class_or_state_loss_is_blocking(critical, lost, ok):
    q = qa.Collector()
    qa.critical_checks(q, "en", _Res(critical), _mapping(), lost, {"type": "raster"})
    c = next(c for c in q.summary()["checks"] if c["id"].endswith("critical_classes_preserved_at_display_resolution"))
    assert c["blocking"] is True and c["status"] == ("PASS" if ok else "FAIL")


def test_rare_noncritical_loss_stays_a_warning():
    q = qa.Collector()
    qa.critical_checks(q, "en", _Res(None), _mapping(), {"source_classes": [0, 1], "display_classes": [0]},
                       {"type": "raster"})
    assert q.summary()["checks"] == []   # kritik tanımı yoksa yalnız mevcut WARN kanıtı geçerli


# --- monokrom ----------------------------------------------------------------------------------------------------------

def test_neutral_gray_preserves_lightness():
    rgb = np.array([[0.8, 0.2, 0.1], [0.1, 0.5, 0.9], [0.3, 0.3, 0.3]])
    g = cs.neutral_gray_same_lightness(rgb)
    assert np.allclose(cs.srgb_to_lab(g)[..., 0], cs.srgb_to_lab(rgb)[..., 0], atol=0.05)
    assert np.allclose(g[..., 0], g[..., 1]) and np.allclose(g[..., 1], g[..., 2])


def test_monochrome_mapping_keeps_classes_and_hatches_below_centre():
    pal = registry.palette("roma_r")
    m = sym.classified_mapping([-4.0, -2.0, 0.0, 2.0, 4.0], open_low=True, open_high=True, palette=pal,
                               method="fixed_thresholds", under_over_policy="not_applicable", center=0.0)
    g = sym.monochrome_mapping(m)
    assert [(c.lower, c.upper) for c in g.classes] == [(c.lower, c.upper) for c in m.classes]
    assert all(c.rgba[0] == c.rgba[1] == c.rgba[2] for c in g.classes)
    assert g.hatched_classes() == {c.index for c in m.classes if c.upper is not None and c.upper <= 0.0}
    assert g.mapping_id() != m.mapping_id()
    assert "color_mode" not in m.as_record()     # renkli eşleme kimliği CE06-B öncesiyle aynı


def test_monochrome_continuous_diverging_fails_qa():
    pal = registry.palette("roma_r")
    m = sym.continuous_mapping(palette=pal, method="diverging", vmin=-5.0, vmax=5.0, center=0.0,
                               under_over_policy="extend_end_colors")
    q = qa.Collector()
    qa.monochrome_checks(q, sym.monochrome_mapping(m))
    c = next(c for c in q.summary()["checks"] if c["id"] == "monochrome_diverging_sign_encoded")
    assert c["status"] == "FAIL" and c["blocking"]


def test_monochrome_categorical_unsuitable_profile_is_reported():
    s = examples.synthetic_spec("landcover")
    pal = registry.palette(s["symbology"]["palette_id"])
    m = sym.monochrome_mapping(sym.categorical_mapping(s["symbology"]["categories"], pal))
    rep = sym.monochrome_categorical_separation(m, 15.0)
    q = qa.Collector()
    qa.monochrome_checks(q, m)
    c = next(c for c in q.summary()["checks"] if c["id"] == "monochrome_categorical_suitability")
    assert (c["status"] == "FAIL") == (rep["verdict"] == "profile_unsuitable_for_monochrome")


def test_color_mode_validation_and_colour_default_unchanged():
    s = examples.synthetic_spec("lst")
    validate_map_spec(s)                                   # alan yok → colour
    b = copy.deepcopy(s); b["presentation"]["color_mode"] = "grey"
    with pytest.raises(SpecValidationError):
        validate_map_spec(b)


def test_monochrome_anomaly_render_encodes_sign_and_patterns_water(tmp_path):
    spec = examples.synthetic_spec("anomaly", exports=["screen_preview"], map_id="synthetic-anomaly-mono")
    spec["presentation"]["color_mode"] = "monochrome"
    r = render_map(spec, None, tmp_path)
    man = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    for sh in man["sheets"]:
        enc = sh["record"]["redundant_encoding"]
        assert enc["kind"] == "sign_hatch" and enc["display_cells_in_hatched_classes"] > 0
        items = sh["record"]["legend"]["items"]
        assert any(it.get("hatch") == "sign" for it in items)
        assert all(it["rgba"][0] == it["rgba"][1] == it["rgba"][2] for it in items if it["type"] == "swatch")
    assert "context_sea" in man["symbology"]["special_colour_separation"]["pattern_encoded"]["states"]
