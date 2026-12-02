"""CP00 — grid kaydı testleri (T00.4 dahil)."""

from __future__ import annotations

import pytest

from thermalis.analysis.heat.grids import (GridDef, GridError, GridRegistry, cell_overlap_areas, grid_from_extent,
                                           lattice_aligned, native_support_note, snap_extent)

KW = dict(city_id="testville", crs_ref="crs:x", crs_wkt2="WKT")


def _g(alias="g30", cell=30.0, ax=15.0, ay=15.0, extent=(1000.0, 2000.0, 4000.0, 5000.0), **kw):
    return grid_from_extent(alias=alias, role="r", extent=extent, cell=cell, anchor_x=ax, anchor_y=ay, **KW, **kw)


def test_snap_extent_outward_and_deterministic():
    assert snap_extent(1001, 2001, 3999, 4999, 30, 15, 15) == (975.0, 1995.0, 4005.0, 5025.0)
    assert snap_extent(1001, 2001, 3999, 4999, 30, 15, 15) == snap_extent(1001, 2001, 3999, 4999, 30, 15, 15)
    # tam kafes üzerindeki kenar taşmaz
    assert snap_extent(975, 1995, 4005, 5025, 30, 15, 15) == (975.0, 1995.0, 4005.0, 5025.0)
    with pytest.raises(GridError):
        snap_extent(5, 5, 5, 6, 30)


def test_grid_identity_from_spatial_definition_not_name():
    a, b = _g("name_a"), _g("name_b")
    assert a.grid_id == b.grid_id  # ad kimliğe girmez
    assert _g(ax=0.0).grid_id != a.grid_id


def test_T00_4_same_alias_conflicting_affine_rejected():
    reg = GridRegistry()
    reg.register(_g())
    with pytest.raises(GridError, match="grid_alias_conflict"):
        reg.register(_g(ax=0.0))
    reg.register(_g())  # birebir aynı tanım: idempotent


def test_independently_reconstructed_identical_grid():
    a = GridDef(alias="x", role="r", origin_x=975.0, origin_y=5025.0, cell_width=30.0, cell_height=-30.0, width=101, height=101, **KW)
    b = _g("y")
    assert a.geotransform == b.geotransform and (a.width, a.height) == (b.width, b.height) and a.grid_id == b.grid_id


def test_incorrect_definition_rejected():
    with pytest.raises(GridError):
        GridDef(alias="x", role="r", origin_x=0, origin_y=0, cell_width=-30, cell_height=-30, width=1, height=1, **KW)
    with pytest.raises(GridError):
        GridDef(alias="x", role="r", origin_x=0, origin_y=0, cell_width=30, cell_height=-30, width=0, height=1, **KW)
    with pytest.raises(GridError):
        GridDef(alias="x", role="r", origin_x=float("nan"), origin_y=0, cell_width=30, cell_height=-30, width=1, height=1, **KW)


def test_nested_and_non_nested_grids():
    g30, g300, g120 = _g(), _g("g300", 300.0), _g("g120", 120.0)
    assert lattice_aligned(g30, g300)["nested"] and lattice_aligned(g30, g120)["nested"]
    assert not lattice_aligned(g120, g300)["nested"]  # 120/300 iç içe değil
    assert lattice_aligned(_g(ax=0.0), g300)["nested"] is False  # farklı orijin kafesi
    assert lattice_aligned(g30, GridDef(alias="o", role="r", origin_x=0, origin_y=0, cell_width=300, cell_height=-300,
                                        width=1, height=1, city_id="t", crs_ref="crs:other", crs_wkt2="W"))["reason"] == "different_crs"


def test_120_300_overlap_uses_real_area():
    g120, g300 = _g("g120", 120.0), _g("g300", 300.0)
    total = 0.0
    for col in range(5):
        for row in range(5):
            parts = cell_overlap_areas(g120, g300, col, row)
            s = sum(a for *_, a in parts)
            assert s == pytest.approx(120 * 120)  # alan korunur
            total += s
            if any(a < 120 * 120 for *_, a in parts):
                assert len(parts) > 1  # sınırda bölünen hücre
    assert total == pytest.approx(25 * 14400)


def test_rotated_grid_cell_geometry_refused():
    g = GridDef(alias="rot", role="r", origin_x=0, origin_y=0, cell_width=30, cell_height=-30, width=2, height=2,
                rotation_x=0.5, **KW)
    with pytest.raises(GridError):
        g.cell_polygon(0, 0)
    assert lattice_aligned(g, _g())["aligned"] is False


def test_nodata_and_support_metadata_present():
    s = native_support_note(distributed_spacing_m=30, physical_support_m=100, sensor="TIRS", evidence="test")
    g = _g(spatial_support=s)
    rec = g.as_record()
    assert "missing != 0" in rec["nodata_convention"]
    assert rec["spatial_support"]["physical_support_m"] == 100 and rec["spatial_support"]["distributed_spacing_m"] == 30
    assert "NOT independent" in rec["spatial_support"]["independent_sample_rule"]
    assert rec["approval_status"] == "PROPOSED"
