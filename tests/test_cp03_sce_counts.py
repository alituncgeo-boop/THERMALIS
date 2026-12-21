import types

import numpy as np
import pytest

from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.render import Composer, _season_key

BAR_H_MM = 45.35
LINE_H_MM = 4.29

SPEC = {
    "identity": {"analysis_id": "HEAT", "analysis_stage": "CP03", "variable_id": "lst_n_complete_seasons"},
    "semantics": {"quantity_kind": "complete_season_count"},
}


def _spec(**changes):
    spec = {"identity": dict(SPEC["identity"]), "semantics": dict(SPEC["semantics"])}
    for key, value in changes.items():
        section = "semantics" if key == "quantity_kind" else "identity"
        spec[section][key] = value
    return spec


def _lut(n=256):
    lut = np.zeros((n, 4), dtype=np.uint8)
    lut[:, 0] = np.arange(n) % 256
    lut[:, 3] = 255
    return lut


class _Page:
    def __init__(self):
        self.images, self.patches, self.lines = [], [], []

    def imshow(self, img, **kw):
        self.images.append((np.asarray(img), kw))

    def add_patch(self, p):
        self.patches.append(p)

    def plot(self, xs, ys, **kw):
        self.lines.append((list(xs), list(ys)))


def _fake(line_h=LINE_H_MM):
    texts = []
    f = types.SimpleNamespace(
        page=_Page(), sheet=types.SimpleNamespace(record={}), C={"secondary_ink": "#333333"},
        line_h=lambda role: line_h, texts=texts)
    f.text = lambda x, y, s, role, **kw: texts.append((x, y, s, role, kw))
    return f


@pytest.mark.parametrize("vmax", [5, 10, 14])
@pytest.mark.parametrize("n", [256, 7])
def test_key_mapping(vmax, n):
    ticks, colors = _season_key(SPEC, _lut(n), 0, vmax)
    assert ticks == list(range(vmax + 1))
    assert colors.dtype == np.uint8 and colors.shape == (vmax + 1, 4)
    for k in range(vmax + 1):
        assert colors[k, 0] == min(n - 1, (k * n) // vmax)
    assert colors[0, 0] == 0 and colors[-1, 0] == n - 1


@pytest.mark.parametrize("changes", [
    {"analysis_id": "OTHER"},
    {"analysis_stage": "CP04"},
    {"variable_id": "lst_mean"},
    {"variable_id": "lst_p95"},
    {"variable_id": "lst_n_valid_scenes"},
    {"quantity_kind": "temperature"},
])
def test_key_any_wrong_field_is_none(changes):
    spec = _spec(**changes)
    assert _season_key(spec, _lut(), 0, 10) is None
    assert _season_key(spec, _lut(), 0, 99) is None  # geçersiz ölçek bile fırlatmaz


def test_key_missing_or_malformed_is_none():
    assert _season_key(None, _lut(), 0, 10) is None
    assert _season_key({}, _lut(), 0, 10) is None
    assert _season_key({"identity": "HEAT", "semantics": ["complete_season_count"]}, _lut(), 0, 10) is None
    assert _season_key({"identity": SPEC["identity"]}, _lut(), 0, 10) is None
    assert _season_key({"semantics": SPEC["semantics"]}, _lut(), 0, 10) is None


def test_key_misleading_tokens_in_descriptive_text_is_none():
    spec = {
        "identity": {"analysis_id": "OTHER", "analysis_stage": "CP04", "variable_id": "lst_mean"},
        "semantics": {"quantity_kind": "temperature"},
        "title": "HEAT CP03 lst_n_complete_seasons complete_season_count",
        "description": "HEAT/CP03: lst_n_complete_seasons (complete_season_count)",
        "notes": ["HEAT", "CP03", "lst_n_complete_seasons", "complete_season_count"],
        "presentation": {"kind": "complete_season_count", "module": "HEAT", "cp": "CP03"},
    }
    assert _season_key(spec, _lut(), 0, 10) is None
    assert _season_key(spec, _lut(), 0, 99) is None


@pytest.mark.parametrize("vmin,vmax", [(1, 10), (0, 0), (0, -3), (0, 32), (0, 5.5), (0, True), (0, float("nan")),
                                       (0, None)])
def test_key_invalid_scale_fails(vmin, vmax):
    with pytest.raises(CartographyError):
        _season_key(SPEC, _lut(), vmin, vmax)


def test_key_invalid_lut_fails():
    with pytest.raises(CartographyError):
        _season_key(SPEC, np.zeros((4, 3), dtype=np.uint8), 0, 5)
    with pytest.raises(CartographyError):
        _season_key(SPEC, np.zeros((4, 4), dtype=float), 0, 5)


@pytest.mark.parametrize("vmax,expected", [
    (5, [0, 1, 2, 3, 4, 5]),
    (10, [0, 2, 4, 6, 8, 10]),
    (14, [0, 2, 4, 6, 8, 10, 12, 14]),
])
def test_bar_actual_height_labels(vmax, expected):
    ticks, colors = _season_key(SPEC, _lut(), 0, vmax)
    f = _fake()
    n = vmax + 1
    y0, ytop = 20.0, 20.0 + BAR_H_MM
    ret = Composer._season_bar(f, 10.0, 5.0, y0, ytop, ticks, colors)
    assert ret < y0
    (img, kw), = f.page.images
    assert kw["origin"] == "upper" and kw["extent"] == (10.0, 15.0, y0, ytop)
    # tüm sınıf kutuları çizilir
    assert img.shape == (n, 1, 4)
    assert np.array_equal(img[:, 0, :], colors[::-1])  # üstte en yüksek sayı
    assert [t[2] for t in f.texts] == [str(k) for k in expected]
    assert all("." not in t[2] and "," not in t[2] for t in f.texts)
    assert len(f.page.lines) == len(expected)
    bin_h = BAR_H_MM / n
    for k, t in zip(expected, f.texts):
        assert t[1] == pytest.approx(y0 + (k + 0.5) * bin_h)
    # etiketli aralık en az satır yüksekliği kadar
    ys = [t[1] for t in f.texts]
    assert all(b - a >= LINE_H_MM - 1e-9 for a, b in zip(ys, ys[1:]))
    rec = f.sheet.record["legend_colorbar"]
    assert rec["labelled_ticks"] == expected
    assert rec["discrete_classes"] == n
    assert rec["box_mm"] == [10.0, y0, 15.0, ytop]


@pytest.mark.parametrize("vmax,height", [(14, 20.0), (10, 20.0), (5, 10.0)])
def test_bar_insufficient_space_fails(vmax, height):
    ticks, colors = _season_key(SPEC, _lut(), 0, vmax)
    f = _fake()
    with pytest.raises(CartographyError):
        Composer._season_bar(f, 0.0, 5.0, 0.0, height, ticks, colors)
    assert not f.page.images and not f.texts and not f.page.lines and "legend_colorbar" not in f.sheet.record


def test_bar_dense_odd_maximum_fails():
    ticks, colors = _season_key(SPEC, _lut(), 0, 13)
    f = _fake()
    with pytest.raises(CartographyError):
        Composer._season_bar(f, 0.0, 5.0, 0.0, BAR_H_MM, ticks, colors)
    assert not f.page.images and not f.texts and "legend_colorbar" not in f.sheet.record


def test_bar_rejects_fractional_or_mismatched_input():
    ticks, colors = _season_key(SPEC, _lut(), 0, 5)
    f = _fake()
    with pytest.raises(CartographyError):
        Composer._season_bar(f, 0.0, 5.0, 0.0, BAR_H_MM, [0, 0.5, 1, 2, 3, 4], colors)
    with pytest.raises(CartographyError):
        Composer._season_bar(f, 0.0, 5.0, 0.0, BAR_H_MM, ticks, colors[:-1])
    assert not f.page.images
