"""CE06-B kompozisyon düzeltmesi: uyarlanır başlık yerleşimi (kutu kesişimleri, zemin geçişleri, tarama/desen
kaçınma), TR/EN tutarlılığı, kaynak metni tekrarı, PDF akış ayrıştırma. Gerçek veri kullanılmaz (sentetik)."""
from __future__ import annotations

import json
import types
import zlib

import numpy as np
import pytest

from thermalis.analysis.cartography import examples, qa
from thermalis.analysis.cartography import placement as pl
from thermalis.analysis.cartography.export import _pdf_streams
from thermalis.analysis.cartography.pipeline import render_map
from thermalis.analysis.cartography.render import Composer


# --- yerleşim motoru (kurgusal ızgaralar) ----------------------------------------------------------------------------

def _grid(rows: list[tuple[int, int]], nx: int = 400, cell: float = 0.25) -> pl.BackgroundGrid:
    """Yukarıdan aşağı (sınıf, satır sayısı) şeritleri; çerçeve sol-alt köşesi (0, 0) mm."""
    arr = np.concatenate([np.full((n, nx), c, np.uint8) for c, n in rows])
    ny = arr.shape[0]
    return pl.BackgroundGrid(arr, cell, (0.0, 0.0, nx * cell, ny * cell))


def _top_first(g: pl.BackgroundGrid):
    top = g.frame_mm[3]
    return lambda x0, y0, x1, y1: (top - y1) + 0.35 * np.abs((x0 + x1) / 2 - g.frame_mm[2] / 2)


def test_title_box_avoids_hatch_band_and_stays_on_one_background():
    # üstte 10 mm kapsam dışı tarama, altında deniz, en altta veri
    g = _grid([(pl.BG_NO_COVERAGE, 40), (pl.BG_SEA, 120), (pl.BG_DATA, 80)])
    hit = pl.best_box(g, 40.0, 8.0, pl.allowed_classes(False), _top_first(g))
    assert hit is not None and hit["background_class"] == "sea"
    b = hit["box_mm"]
    assert b[3] <= g.frame_mm[3] - 10.0 + 1e-9                       # tarama şeridinin tamamen altında
    assert g.counts(b) == {"sea": int(round((b[2] - b[0]) / 0.25 * (b[3] - b[1]) / 0.25))}
    assert pl.uniform_class(g, b, pl.allowed_classes(False)) == pl.BG_SEA


def test_title_box_never_straddles_a_background_transition():
    # sol yarı "çalışma alanı dışı", sağ yarı deniz: kutu iki zemini birden örtmez
    arr = np.zeros((120, 400), np.uint8)
    arr[:, 200:] = pl.BG_SEA
    g = pl.BackgroundGrid(arr, 0.25, (0.0, 0.0, 100.0, 30.0))
    hit = pl.best_box(g, 30.0, 6.0, pl.allowed_classes(False), _top_first(g))
    assert hit is not None
    b = hit["box_mm"]
    assert b[2] <= 50.0 + 1e-9 or b[0] >= 50.0 - 1e-9
    assert len(g.counts(b)) == 1


def test_no_clean_position_returns_none_so_title_moves_outside():
    g = _grid([(pl.BG_NO_COVERAGE, 30), (pl.BG_DATA, 100), (pl.BG_SEA, 20)])
    assert pl.best_box(g, 60.0, 8.0, pl.allowed_classes(False), _top_first(g)) is None


def test_monochrome_water_pattern_is_not_a_title_background():
    g = _grid([(pl.BG_SEA, 200)])
    assert pl.BG_SEA not in pl.allowed_classes(True) and pl.BG_INLAND not in pl.allowed_classes(True)
    assert pl.best_box(g, 30.0, 6.0, pl.allowed_classes(True), _top_first(g)) is None
    assert pl.best_box(g, 30.0, 6.0, pl.allowed_classes(False), _top_first(g)) is not None


def test_placed_elements_are_obstacles():
    g = _grid([(pl.BG_SEA, 120)])
    g.mark([0.0, 0.0, 100.0, 30.0])                       # tüm çerçeve dolu
    assert pl.best_box(g, 10.0, 4.0, pl.allowed_classes(False), _top_first(g)) is None
    assert pl.NEVER_ALLOWED == (pl.BG_NO_COVERAGE, pl.BG_DATA, pl.BG_OCCUPIED)


# --- QA: başlık kesişimleri engelleyicidir ---------------------------------------------------------------------------

def _fake_sheet(ver: dict, texts=(), boxes=None):
    rec = {"title_placement": {"choice": "in_frame_clean_background", "clearance_box_mm": [10, 10, 60, 20],
                               "verification": ver},
           "tools_placement": {"choice": "in_frame_bottom_left",
                               "verification": {"background_uniform": True, "data_overlap_mm2": 0.0}}}
    return types.SimpleNamespace(record=rec, texts=list(texts), boxes=boxes or {})


def _status(q, suffix):
    return next(c for c in q.checks if c["id"].endswith(suffix))


CLEAN = {"data_overlap_mm2": 0.0, "no_coverage_overlap_mm2": 0.0, "background_uniform": True, "background": "sea"}


def test_title_qa_passes_for_clean_placement():
    q = qa.Collector()
    qa.title_checks(q, "en", _fake_sheet(CLEAN))
    assert all(c["status"] == "PASS" for c in q.checks), q.checks


@pytest.mark.parametrize("bad, check", [
    ({"data_overlap_mm2": 3.2}, "title_not_over_data"),
    ({"no_coverage_overlap_mm2": 1.0}, "title_clear_of_no_coverage_hatch"),
    ({"background_uniform": False}, "title_on_uniform_background"),
])
def test_title_over_data_hatch_or_transition_is_blocking(bad, check):
    q = qa.Collector()
    qa.title_checks(q, "en", _fake_sheet({**CLEAN, **bad}))
    c = _status(q, check)
    assert c["status"] == "FAIL" and c["blocking"] is True


def test_title_intersecting_labels_or_elements_is_blocking():
    lab = types.SimpleNamespace(text="KARADENİZ", container="map_frame", box_mm=[55, 12, 70, 16])
    grat = types.SimpleNamespace(text="41.6° N", container="gutter", box_mm=[8, 14, 11, 18])
    q = qa.Collector()
    qa.title_checks(q, "en", _fake_sheet(CLEAN, texts=[lab, grat], boxes={"north_scale": [50, 5, 70, 12]}))
    assert _status(q, "title_clear_of_text")["status"] == "FAIL"
    assert set(_status(q, "title_clear_of_text")["value"]) == {"KARADENİZ", "41.6° N"}
    assert _status(q, "title_clear_of_elements")["value"] == ["north_scale"]


# --- gerçek paftalar (sentetik) ---------------------------------------------------------------------------------------

def _render(tmp_path, kind, **kw):
    spec = examples.synthetic_spec(kind, exports=["screen_preview"], **kw)
    r = render_map(spec, None, tmp_path)
    return r, json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))


def _qa(man, suffix):
    return [c for c in man["qa"]["checks"] if c["id"].endswith(suffix)]


def test_rendered_title_clear_of_everything(tmp_path):
    r, man = _render(tmp_path, "landcover")
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    for suffix in ("title_not_over_data", "title_clear_of_no_coverage_hatch", "title_on_uniform_background",
                   "title_clear_of_text", "title_clear_of_elements"):
        cs = _qa(man, suffix)
        assert len(cs) == 2 and all(c["status"] == "PASS" for c in cs), (suffix, cs)
    for sh in man["sheets"]:
        tp = sh["record"]["title_placement"]
        assert tp["opaque_box"] is False and tp["clearance_mm"] >= 2.0
        cb, b = tp["clearance_box_mm"], tp["box_mm"]
        assert cb[0] < b[0] and cb[3] > b[3]
        if tp["choice"] == "in_frame_clean_background":
            assert tp["verification"]["background_uniform"] and len(tp["verification"]["background_counts"]) == 1


def test_monochrome_title_and_tools_leave_the_water_pattern(tmp_path):
    spec_kw = {"map_id": "synthetic-anomaly-mono-title"}
    spec = examples.synthetic_spec("anomaly", exports=["screen_preview"], **spec_kw)
    spec["presentation"]["color_mode"] = "monochrome"
    r = render_map(spec, None, tmp_path)
    man = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    for sh in man["sheets"]:
        rec = sh["record"]
        assert "sea" not in rec["background_grid"]["allowed_for_title_and_tools"]
        tp = rec["title_placement"]
        if tp["choice"] == "in_frame_clean_background":
            assert tp["verification"]["background"] not in ("sea", "inland_water")
        else:
            assert tp["choice"] == "outside_top_band"
            mf = rec["boxes_mm"]["map_frame"]
            assert tp["clearance_box_mm"][1] >= mf[3]              # başlık + pay çerçevenin tamamen üstünde
        tv = rec["tools_placement"]["verification"]
        assert tv["background_uniform"] is True
        assert tv["background"] not in ("sea", "inland_water")


def test_title_layout_mode_is_consistent_across_locales(tmp_path):
    _r, man = _render(tmp_path, "anomaly")
    modes = {sh["record"]["title_placement"]["choice"] for sh in man["sheets"]}
    assert len(modes) == 1, modes


# --- kaynak metni, deniz adı izleme, PDF akışları ---------------------------------------------------------------------

def test_redundant_unverified_provider_line_is_not_repeated_on_sheet():
    att = [{"tr": "HEAT CP00; HD10 deniz alanları (sağlayıcılar DATA'da doğrulanmamış)",
            "en": "HEAT CP00; HD10 sea areas (providers unverified in DATA)"},
           {"tr": "HD10: sağlayıcı doğrulanmamış", "en": "HD10: provider unverified"},
           {"tr": "HD12: sağlayıcı doğrulanmamış", "en": "HD12: provider unverified"},
           {"tr": "Natural Earth", "en": "Natural Earth"}]
    fake = types.SimpleNamespace(res=types.SimpleNamespace(attribution=att),
                                 sheet=types.SimpleNamespace(record={}))
    for key in ("tr", "en"):
        shown = Composer._sheet_sources(fake, key)
        assert len(shown) == 3 and att[1][key] not in shown
        assert att[2][key] in shown                       # başka satırda geçmeyen kod korunur
        assert fake.sheet.record["source_text"]["omitted_as_redundant"] == [att[1][key]]


def test_sea_name_tracking_uses_thin_and_em_spaces():
    fake = types.SimpleNamespace(style={"typography": {"water_label_tracking": "thin_space"}})
    assert Composer._tracked(fake, "SEA OF") == "S E A O F"
    fake.style["typography"]["water_label_tracking"] = "none"
    assert Composer._tracked(fake, "SEA OF") == "SEA OF"


def test_pdf_stream_with_trailing_cr_and_indirect_length_is_decoded():
    body = b"0 0 m 10 10 l S\n" * 40
    for _ in range(4000):          # sıkıştırılmış verinin 0x0D ile bittiği bir yük bul
        comp = zlib.compress(body)
        if comp.endswith(b"\r"):
            break
        body += b"1 1 m S\n"
    assert comp.endswith(b"\r")
    pdf = (b"%PDF-1.4\n1 0 obj\n<< /Length 2 0 R /Filter /FlateDecode >>\nstream\n" + comp +
           b"\nendstream\nendobj\n2 0 obj\n" + str(len(comp)).encode() + b"\nendobj\n%%EOF\n")
    streams = _pdf_streams(pdf)
    assert streams == [body]
