"""SCE renk bilimi ve semboloji: CIEDE2000 (Sharma et al. 2005 başvuru çiftleri), palet QA, sağdan kapalı sınıflar,
veri bağımlı sunum sınırları, özel renk ayrımı."""

from __future__ import annotations

import numpy as np
import pytest

from thermalis.analysis.cartography import colorscience as cs
from thermalis.analysis.cartography import registry
from thermalis.analysis.cartography import symbology as sym
from thermalis.analysis.cartography.errors import CartographyError

# Sharma, Wu & Dalal (2005), "The CIEDE2000 color-difference formula", Table 1 (seçilmiş çiftler)
SHARMA = [
    ((50.0000, 2.6772, -79.7751), (50.0000, 0.0000, -82.7485), 2.0425),
    ((50.0000, 3.1571, -77.2803), (50.0000, 0.0000, -82.7485), 2.8615),
    ((50.0000, 2.8361, -74.0200), (50.0000, 0.0000, -82.7485), 3.4412),
    ((50.0000, -1.3802, -84.2814), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, 0.0000, 0.0000), (50.0000, -1.0000, 2.0000), 2.3669),
    ((50.0000, 2.5000, 0.0000), (73.0000, 25.0000, -18.0000), 27.1492),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize("lab1,lab2,expected", SHARMA)
def test_ciede2000_reference_pairs(lab1, lab2, expected):
    d = float(cs.delta_e2000(np.asarray(lab1), np.asarray(lab2)))
    assert d == pytest.approx(expected, abs=1e-4)


def test_ciede2000_symmetric():
    a, b = np.asarray(SHARMA[5][0]), np.asarray(SHARMA[5][1])
    assert float(cs.delta_e2000(a, b)) == pytest.approx(float(cs.delta_e2000(b, a)), abs=1e-9)


def test_srgb_white_and_black_lab():
    lab = cs.srgb_to_lab(np.asarray([[1.0, 1.0, 1.0], [0.0, 0.0, 0.0]]))
    assert lab[0] == pytest.approx([100.0, 0.0, 0.0], abs=0.05)
    assert lab[1] == pytest.approx([0.0, 0.0, 0.0], abs=0.05)


def test_cvd_simulation_keeps_grays_gray():
    g = np.asarray([[0.5, 0.5, 0.5]])
    for k in cs.CVD_MATRICES:
        assert cs.simulate_cvd(g, k)[0] == pytest.approx([0.5, 0.5, 0.5], abs=0.01)


# --- palet kaydı ------------------------------------------------------------------------------------------------------

def _ids():
    data, _ = registry.load("palettes.json")
    return sorted(data["palettes"])


@pytest.mark.parametrize("pid", _ids())
def test_registered_palettes_qa_consistent_with_status(pid):
    p = registry.palette(pid)  # tablo SHA-256 kayıtla eşleşmezse hata verir
    rep = sym.palette_qa(p)
    if p["status"].startswith("rejected"):
        assert rep["status"] == "FAIL", "palette marked rejected must actually fail QA"
    else:
        assert rep["status"] == "PASS", rep


def test_rejected_palette_refused_by_spec_validation():
    from thermalis.analysis.cartography import examples, spec as S
    from thermalis.analysis.cartography.errors import SpecValidationError

    s = examples.synthetic_spec("anomaly")
    s["symbology"]["palette_id"] = "vik"
    s["symbology"]["palette_version"] = registry.palette("vik")["version"]
    with pytest.raises(SpecValidationError) as ei:
        S.validate_map_spec(s)
    assert "palette_rejected_by_qa" in [i["code"] for i in ei.value.issues]


@pytest.mark.parametrize("pid", sorted(registry.PROHIBITED_PALETTES))
def test_prohibited_palettes_are_refused(pid):
    with pytest.raises(CartographyError) as ei:
        registry.palette(pid)
    assert ei.value.code == "prohibited_palette"


def test_palette_semantics_mismatch_refused():
    with pytest.raises(CartographyError) as ei:
        sym.check_palette_semantics(registry.palette("batlow"), "signed_difference", "fixed_thresholds")
    assert ei.value.code == "palette_semantics_mismatch"
    with pytest.raises(CartographyError):
        sym.check_palette_semantics(registry.palette("roma_r"), "interval_sequential", "continuous")


def test_style_special_colours_distinct_from_each_other():
    style, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    c = style["colors"]
    sea, water = c["sea"], c["inland_water"]
    d = float(cs.delta_e2000(cs.srgb_to_lab(np.asarray(cs.hex_to_rgb(sea))),
                             cs.srgb_to_lab(np.asarray(cs.hex_to_rgb(water)))))
    assert d >= 8.0


# --- sınıflar ---------------------------------------------------------------------------------------------------------

def _classified(open_low=True, open_high=True, policy="not_applicable"):
    return sym.classified_mapping([20.0, 25.0, 30.0], open_low=open_low, open_high=open_high,
                                  palette=registry.palette("batlow"), method="fixed_thresholds",
                                  under_over_policy=policy)


def test_classes_are_right_closed():
    m = _classified()
    v = np.asarray([19.999, 20.0, 20.001, 25.0, 25.0001, 30.0, 30.0001])
    idx, _ = m.classify(v, np.zeros(v.shape, dtype=np.uint8))
    # (−∞,20] (20,25] (25,30] (30,∞)
    assert idx.tolist() == [0, 0, 1, 1, 2, 2, 3]


def test_lowest_bounded_class_is_closed_on_both_ends():
    m = _classified(open_low=False, open_high=False, policy="distinct_out_of_range")
    v = np.asarray([20.0, 19.99, 30.0, 30.01])
    idx, st = m.classify(v, np.zeros(v.shape, dtype=np.uint8))
    assert idx.tolist() == [0, -1, 1, -1]
    assert st.tolist() == [sym.VALID, sym.UNDER, sym.VALID, sym.OVER]


def test_bounded_classes_require_explicit_policy():
    with pytest.raises(CartographyError) as ei:
        _classified(open_low=False, open_high=True)
    assert ei.value.code == "under_over_policy_required_for_bounded_classes"
    m = _classified(open_low=False, open_high=True, policy="error")
    with pytest.raises(CartographyError) as ei:
        m.classify(np.asarray([10.0]), np.zeros(1, dtype=np.uint8))
    assert ei.value.code == "values_out_of_range"


def test_masked_states_are_never_classified():
    m = _classified()
    v = np.asarray([22.0, 22.0, 22.0, np.nan])
    st = np.asarray([sym.VALID, sym.NODATA, sym.WATER, sym.NODATA], dtype=np.uint8)
    idx, st2 = m.classify(v, st)
    assert idx.tolist() == [1, -1, -1, -1]
    sym.attach_special_colors(m, registry.style("SCIENTIFIC_ATLAS_V1")[0]["colors"])
    out = m.colorize(idx, st2)
    assert tuple(out[1]) == m.special[sym.NODATA]
    assert tuple(out[2]) == m.special[sym.WATER]


def test_diverging_classes_require_center_on_break():
    with pytest.raises(CartographyError) as ei:
        sym.classified_mapping([-2.0, -1.0, 1.0, 2.0], open_low=True, open_high=True,
                               palette=registry.palette("roma_r"), method="fixed_thresholds",
                               under_over_policy="not_applicable", center=0.0)
    assert ei.value.code == "diverging_center_not_on_break"


def test_categorical_rejects_unknown_codes_and_duplicate_colours():
    pal = registry.palette("set2")
    m = sym.categorical_mapping([{"code": 1, "label_key": "class.built", "color_index": 0},
                                 {"code": 2, "label_key": "class.bare", "color_index": 1}], pal)
    with pytest.raises(CartographyError) as ei:
        m.classify(np.asarray([1.0, 3.0]), np.zeros(2, dtype=np.uint8))
    assert ei.value.code == "categorical_code_not_in_legend"
    with pytest.raises(CartographyError):
        sym.categorical_mapping([{"code": 1, "label_key": "a", "color_index": 0},
                                 {"code": 2, "label_key": "b", "color_index": 0}], pal)


def test_log_normalization_domain():
    with pytest.raises(CartographyError):
        sym.continuous_mapping(palette=registry.palette("batlow"), method="logarithmic", vmin=0.0, vmax=10.0,
                               center=None, under_over_policy="extend_end_colors", nonpositive_policy="error")


# --- veri bağımlı sunum sınırları -------------------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["equal_interval", "quantile", "natural_breaks", "standard_deviation"])
def test_presentation_breaks_cover_data_and_are_recorded(method):
    rng = np.random.default_rng(7)
    sample = np.concatenate([rng.normal(25, 3, 4000), [np.nan, np.inf]])
    edges, lo, hi, rec = sym.derive_presentation_breaks(method, sample, 5, sample_note="test")
    assert rec["presentation_only"] is True and rec["raw_edges"] and "rounding_decimals" in rec
    assert all(b > a for a, b in zip(edges, edges[1:]))
    finite = sample[np.isfinite(sample)]
    if not lo:
        assert edges[0] <= finite.min()
    if not hi:
        assert edges[-1] >= finite.max()


def test_presentation_breaks_deterministic():
    s = np.linspace(0, 100, 5001)
    a = sym.derive_presentation_breaks("natural_breaks", s, 6, sample_note="x")
    b = sym.derive_presentation_breaks("natural_breaks", s, 6, sample_note="x")
    assert a == b


@pytest.mark.parametrize("sample,code", [(np.full(50, 3.0), "constant_values_cannot_be_classified"),
                                         (np.asarray([np.nan, np.inf]), "no_valid_values_for_classification")])
def test_presentation_breaks_refuse_degenerate_data(sample, code):
    with pytest.raises(CartographyError) as ei:
        sym.derive_presentation_breaks("quantile", sample, 4, sample_note="x")
    assert ei.value.code == code


def test_special_colour_separation_detects_close_colours():
    style, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    od = style["colors"]["outside_domain"]
    rep = sym.special_color_separation([sym.hex_rgba(od)], {"outside_domain": od})
    assert rep["status"] == "FAIL"
    rep = sym.special_color_separation([(20, 40, 120, 255)], {"outside_domain": od})
    assert rep["status"] == "PASS"
