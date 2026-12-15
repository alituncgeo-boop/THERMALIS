"""CP03 üretim yürütücüsü (CP03-PROD-AUTH-01): sentetik kabul edilmiş girdilerle uçtan uca üretim, ağırlıklar,
COG/ızgara bütünlüğü, eşik/engel kapıları, beyan ve SCE paftaları. Gerçek veri okunmaz."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("osgeo")

from thermalis.analysis.heat import cp03 as C3  # noqa: E402
from thermalis.analysis.heat import cp03_production as P  # noqa: E402
from thermalis.analysis.heat import cp03_temporal as T  # noqa: E402
from thermalis.analysis.heat.contracts import sha256_file  # noqa: E402

X0, Y0, CELL = 500000.0, 4500000.0, 30.0
W, H = 6, 3


def _wkt() -> str:
    from osgeo import osr
    s = osr.SpatialReference(); s.ImportFromEPSG(32635)
    return s.ExportToWkt(["FORMAT=WKT2_2019"])


def _grid():
    return SimpleNamespace(width=W, height=H, grid_id="grid:test", crs_ref="crs:test", crs_wkt2=_wkt(),
                           origin_x=X0, origin_y=Y0, cell_width=CELL, cell_height=-CELL,
                           geotransform=(X0, CELL, 0.0, Y0, 0.0, -CELL))


def _tif(path: Path, arr: np.ndarray, nodata: float) -> None:
    from osgeo import gdal
    gdal.UseExceptions()
    dt = {np.dtype("float32"): gdal.GDT_Float32, np.dtype("uint8"): gdal.GDT_Byte}[arr.dtype]
    ds = gdal.GetDriverByName("GTiff").Create(str(path), arr.shape[1], arr.shape[0], 1, dt)
    ds.SetGeoTransform((X0, CELL, 0, Y0, 0, -CELL))
    ds.GetRasterBand(1).SetNoDataValue(float(nodata))
    ds.GetRasterBand(1).WriteArray(arr)
    ds = None


def _accepted(path: Path, listed: np.ndarray) -> np.ma.MaskedArray:
    from osgeo import gdal
    ds = gdal.Open(str(path))
    a = ds.GetRasterBand(1).ReadAsArray()
    ds = None
    m = np.isnan(a)
    for r, c in listed:
        m[r, c] = True
    return np.ma.MaskedArray(a, mask=m)


def _value(y: int, m: int, r: int, c: int) -> float:
    if (r, c) == (0, 5):
        return 60.0 + 0.1 * (y - 2013)            # görüntüleme aralığının üstünde (kırpılmamalı)
    if (r, c) == (1, 0):
        return 10.0                                # görüntüleme aralığının altında
    return 30.0 + 0.3 * (y - 2013) + 0.5 * c + 0.1 * m + r


def _inputs(tmp: Path, tile_rows: int = 2) -> dict:
    obs, lst, q1, q2, dig, vc, acct, gc = [], {}, {}, {}, {}, {}, {}, {}
    for y in range(2013, 2027):
        for mth in (6, 7, 8):
            pid = f"P{y}{mth:02d}"
            reg = "A" if y <= 2022 else ("B" if y == 2023 else "C")
            a = np.array([[_value(y, mth, r, c) for c in range(W)] for r in range(H)], dtype=np.float32)
            if y in (2015, 2016) and mth == 7:
                a[1, 2] = np.nan                    # eksik ay → o yıllar bu hücrede kısmi yaz
            p = tmp / f"{pid}.tif"
            _tif(p, a, float("nan"))
            ex1 = np.zeros((H, W), np.uint8)
            if y <= 2016:
                ex1[0, 1] = 1                       # Q1 dışlaması → Q1 duyarlılığı Q0'dan ayrışır
            e1, e2 = tmp / f"{pid}_q1.tif", tmp / f"{pid}_q2.tif"
            _tif(e1, ex1, 255)
            _tif(e2, np.zeros((H, W), np.uint8), 255)
            listed = np.array([[0, 3]] if pid == "P201406" else [], dtype=np.int64).reshape(-1, 2)
            pre = C3.scene_preflight(_accepted(p, listed), p, listed, tile_rows)
            obs.append({"product_id": pid, "observation_id": f"L8|{pid}", "date": f"{y}-{mth:02d}-10", "year": y,
                        "month": mth, "regime": reg, "spacecraft": "LANDSAT_8", "aux_period_by_date": "X",
                        "fields": {}, "issues": []})
            lst[pid], q1[pid], q2[pid] = p, e1, e2
            dig[pid], vc[pid], acct[pid], gc[pid] = pre["digests"], pre["accepted_valid"], pre["gate"], listed
    dom = np.zeros((H, W), bool)
    dom[:2, :] = True                               # son satır alan dışı → boş karo yolu
    return {"obs": obs, "lst": lst, "q1": q1, "q2": q2, "gate_cells": gc, "domain": dom, "grid": _grid(),
            "digests": dig, "valid_counts": vc, "gate_accounting": acct, "tile_rows": tile_rows,
            "regime_counts": {"A": 30, "B": 3, "C": 9}, "unknown_regime_products": [],
            "identities": {"CP01": {"entry_id": "CP01:test", "manifest_sha256": "0" * 64, "state": "accepted"},
                           "CP00": {"entry_id": "CP00:test", "manifest_sha256": "0" * 64, "state": "accepted"}}}


def _units(tmp: Path) -> dict:
    from osgeo import ogr, osr
    ogr.UseExceptions()
    p = tmp / "units.gpkg"
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(p))
    s = osr.SpatialReference(); s.ImportFromEPSG(32635)
    mid = X0 + 75.0                                 # hücre ortasından bölünür → sınır hücreleri kesin kesişim
    polys = {"admin_neighborhoods": [("N1", (X0, mid)), ("N2", (mid, X0 + W * CELL))],
             "admin_districts": [("D1", (X0, X0 + W * CELL))]}
    for layer, items in polys.items():
        lay = ds.CreateLayer(layer, s, ogr.wkbPolygon)
        lay.CreateField(ogr.FieldDefn("analytical_id", ogr.OFTString))
        for uid, (a, b) in items:
            f = ogr.Feature(lay.GetLayerDefn())
            f.SetField("analytical_id", uid)
            f.SetGeometry(ogr.CreateGeometryFromWkt(f"POLYGON(({a} {Y0},{b} {Y0},{b} {Y0 - 60},{a} {Y0 - 60},{a} {Y0}))"))
            lay.CreateFeature(f)
    ds = None
    return {"path": p, "pipeline": "+proj=noop", "epsg": 32635, "od2_sha256": "test"}


@pytest.fixture(scope="module")
def produced(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cp03prod")
    src = tmp / "src"; src.mkdir()
    inp = _inputs(src)
    ref = C3.run_pilot(inp, tile_rows=2)
    (tmp / "ref.json").write_text(json.dumps(ref), encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(P, "git_provenance", lambda: {"commit": "f" * 40, "analysis_package_dirty": False, "dirty_entries": 0})
        run = P.CP03ProductionRun(city_id="istanbul", analysis_root=tmp / "root", reference_pilot=tmp / "ref.json",
                                  log=lambda m: None, tile_rows=2, inputs_provider=lambda: inp,
                                  unit_source=lambda: _units(src))
        run.mode = "production"                     # sentetik girdi; git kapısı sahte temiz ağaçla sınanır
        summary = run.execute()
    return {"run": run, "summary": summary, "dir": run.final, "inp": inp, "ref": tmp / "ref.json"}


def _read(path: Path, band: int = 1) -> np.ndarray:
    from osgeo import gdal
    ds = gdal.Open(str(path))
    try:
        return ds.GetRasterBand(band).ReadAsArray()
    finally:
        ds = None


def test_end_to_end_technical_pass_and_identical_to_reference(produced):
    s = produced["summary"]
    assert s["implementation_acceptance"] == "TECHNICAL_PASS", s["failed_checks"]
    checks = {c["test_id"]: c["result"] for c in json.loads((produced["dir"] / "evidence/checks.json").read_text("utf-8"))["checks"]}
    assert checks["P04"] == "PASS" and checks["R01"] == checks["R02"] == checks["R03"] == "PASS"
    assert checks["P05"] == checks["P06"] == checks["P07"] == checks["P08"] == "PASS"
    assert s["publication"] == "NOT_AUTHORIZED" and s["registry"] == "NOT_REGISTERED"
    assert {p["product"] for p in s["products"]} == {"A1", "A2", "A3", "A4", "A5", "A8"}
    assert P.verify_run(produced["dir"])["ok"]
    idx = json.loads((produced["dir"].parent / "runs_index.json").read_text("utf-8"))
    assert idx["runs"][-1]["state"] == "completed"


def test_raw_values_are_not_clipped_and_out_of_range_is_counted(produced):
    d = produced["dir"]
    v = _read(d / "period/Q0/historical.tif")
    hot = np.median([np.median([_value(y, m, 0, 5) for m in (6, 7, 8)]) for y in range(2013, 2027)])
    assert v[0, 5] == pytest.approx(hot, abs=1e-4) and v[0, 5] > 55
    assert v[1, 0] == pytest.approx(10.0) and v[1, 0] < 15
    rng = json.loads((d / "evidence/value_ranges.json").read_text("utf-8"))["products"]["Q0:historical"]
    assert rng["above_display_max"] == 1 and rng["below_display_min"] == 1 and rng["max"] > 55


def test_support_layers_partition_domain_and_nodata_outside(produced):
    d = produced["dir"]
    for rel in ("period/Q0/fixed_reference_support.tif", "period/Q1/historical_support.tif"):
        reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
        assert (reason[2] == P.U16_NODATA).all() and (reason[:2] != P.U16_NODATA).all()
        assert set(np.unique(reason[:2])) <= {0, 1, 2}
    bits = _read(d / "period/Q0/historical_support.tif", P.SUPPORT_LAYERS.index("complete_years_bitmask") + 1)
    ncs = _read(d / "period/Q0/historical_support.tif", P.SUPPORT_LAYERS.index("n_complete_seasons") + 1)
    pop = np.vectorize(lambda x: bin(int(x)).count("1"))(bits[:2])
    assert np.array_equal(pop, ncs[:2])
    # (1,2): 2015 ve 2016 Temmuz eksik → kısmi yaz, tam yaz değil
    assert ncs[1, 2] == 12 and not (bits[1, 2] >> (2015 - 2013)) & 1
    st = _read(d / "annual/Q0/summer_status.tif", 2015 - 2013 + 1)
    av = _read(d / "annual/Q0/complete_summer_median.tif", 2015 - 2013 + 1)
    assert st[1, 2] == P.SUMMER_STATUS["partial"] and math.isnan(av[1, 2])


def test_q1_sensitivity_has_distinct_identity_and_differs(produced):
    d = produced["dir"]
    recs = json.loads((d / "evidence/results.json").read_text("utf-8"))["records"]
    ids = {(r["identity"]["parameters"].get("quality"), r["identity"]["parameters"].get("period")): r["result_id"] for r in recs}
    assert ids[("Q0", "historical")] != ids[("Q1", "historical")]
    q0, q1 = _read(d / "period/Q0/historical.tif"), _read(d / "period/Q1/historical.tif")
    assert q0[0, 1] != q1[0, 1] and q0[0, 0] == q1[0, 0]


def test_blocked_products_absent_and_p90_private(produced):
    d = produced["dir"]
    recs = json.loads((d / "evidence/results.json").read_text("utf-8"))["records"]
    assert {r["identity"]["subtask_id"] for r in recs} <= set(P.ALLOWED_RESULT_SUBTASKS)
    assert not any(o["path"].startswith("diagnostics/") for r in recs for o in r["outputs"])
    assert not list(d.rglob("*anomal*")) and not list(d.rglob("*trend*")) and not (d / "period/Q2").exists()
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    diag = [f for f in man["files"] if f["path"].startswith("diagnostics/")]
    assert diag and all(f["class"] == "PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION" for f in diag)
    for r in recs:
        dr = r["downstream_restrictions"]
        assert dr["anomaly_permitted"] is False and dr["trend_permitted"] is False and dr["publication"] == "NOT_AUTHORIZED"


def test_outputs_are_cogs_on_the_registered_grid(produced):
    from osgeo import gdal
    d = produced["dir"]
    for p in d.rglob("*.tif"):
        assert P.cog_layout(p) == "COG"
        ds = gdal.Open(str(p))
        assert (ds.RasterXSize, ds.RasterYSize) == (W, H) and ds.GetRasterBand(1).GetOverviewCount() == 0
        assert list(ds.GetGeoTransform()) == [X0, CELL, 0.0, Y0, 0.0, -CELL]
    assert not list(d.rglob("*.stage.tif")) and not list(d.rglob("*.tmp*"))


def test_unit_weights_exact_and_closed(produced):
    import pyarrow.parquet as pq
    d = produced["dir"]
    t = pq.read_table(d / "unit_weights/admin_neighborhoods.parquet").to_pylist()
    assert {str(r["unit_id"]) for r in t} == {"N1", "N2"}
    # bölünmüş sütun (col 2): 15 m + 15 m = 450 m² + 450 m²
    assert sorted(round(r["overlap_m2"], 6) for r in t if r["col"] == 2) == [450.0, 450.0, 450.0, 450.0]
    tot = {u: sum(r["overlap_m2"] for r in t if r["unit_id"] == u) for u in ("N1", "N2")}
    assert tot["N1"] == pytest.approx(75 * 60) and tot["N2"] == pytest.approx((W * CELL - 75) * 60)
    ev = json.loads((d / "evidence/unit_weights.json").read_text("utf-8"))
    q = ev["layers"]["admin_districts"]["qa"]
    assert q["max_closure_rel_error"] < 1e-9 and q["domain_cells_without_weight"] == 0 and q["cells_total_above_cell_area"] == 0


def test_cell_overlaps_irregular_polygon_closure():
    from osgeo import ogr
    g = ogr.CreateGeometryFromWkt(f"POLYGON(({X0 + 7} {Y0 - 3},{X0 + 170} {Y0 - 11},{X0 + 101} {Y0 - 88},{X0 + 7} {Y0 - 3}))")
    r = P.cell_overlaps(g, _grid())
    assert r["area"].sum() + r["outside_grid_m2"] == pytest.approx(g.GetArea(), rel=1e-9)
    assert (r["area"] > 0).all() and (r["area"] <= CELL * CELL + 1e-6).all()


def test_production_refuses_dirty_tree_before_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "git_provenance", lambda: {"commit": "a" * 40, "analysis_package_dirty": True})
    run = P.CP03ProductionRun(city_id="istanbul", analysis_root=tmp_path, log=lambda m: None)
    with pytest.raises(P.CP03ProductionError) as e:
        run.execute()
    assert e.value.code == "production_requires_clean_git_tree" and not (tmp_path / "HEAT").exists()


def test_unknown_regime_refused(tmp_path, monkeypatch):
    inp = _inputs(tmp_path)
    inp["unknown_regime_products"] = ["P201306"]
    run = P.CP03ProductionRun(city_id="istanbul", analysis_root=tmp_path / "r", log=lambda m: None, tile_rows=2,
                              inputs_provider=lambda: inp, allow_dirty_tree=True)
    with pytest.raises(P.CP03ProductionError) as e:
        run.execute()
    assert e.value.code == "unknown_regime_in_production_inputs"


def test_reference_comparison_detects_difference(produced):
    ref = json.loads(produced["ref"].read_text("utf-8"))
    prod = json.loads((produced["dir"] / "evidence/aggregate_counts.json").read_text("utf-8"))
    assert P.compare_with_reference(prod, ref)["identical"]
    ref["accumulators"]["quality"]["Q0"]["periods"]["historical"]["published"] += 1
    c = P.compare_with_reference(prod, ref)
    assert not c["identical"] and any("historical/published" in x for x in c["differences"])


def test_tampered_output_fails_manifest_verification(produced, tmp_path):
    import shutil
    d = tmp_path / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    assert P.verify_run(d)["ok"]
    p = d / "period/Q0/fixed_reference.tif"
    p.write_bytes(p.read_bytes() + b"\0")
    (d / "unlisted.txt").write_text("x", encoding="utf-8")
    r = P.verify_run(d)
    assert not r["ok"] and r["integrity_failures"] == ["period/Q0/fixed_reference.tif"] and r["unlisted_files"] == ["unlisted.txt"]


def test_thresholds_come_from_protocol_only():
    prod = P.load_production()
    k03 = C3.R.protocol()["k03"]
    defs = T.period_definitions(k03, 2026)
    assert defs["fixed_reference"]["min_complete_seasons"] == 4 and defs["fixed_reference_sensitivity"]["min_complete_seasons"] == 5
    assert defs["historical"]["min_complete_seasons"] == 8 and defs["protect_baseline"]["min_complete_seasons"] == 6
    assert defs["rolling_reference_2022_2026"]["min_complete_seasons"] == 4
    assert set(prod["blocked"]) == {f"B{i}" for i in range(1, 9)}
    src = Path(P.__file__).read_text(encoding="utf-8")
    assert "min_complete_seasons=" not in src and "homogeneity=" not in src


def test_declaration_registers_cp03_runner_and_identity():
    from thermalis.analysis.checkpoints import CheckpointRegistry
    r = CheckpointRegistry()
    assert r.get("CP03")["status"] == "implemented"
    assert r.runner("CP03") is P.CP03ProductionRun
    ident = r.implementation_identity("CP03", city_id="istanbul")
    assert ident["complete"] and "cp03_production.py" in ident["files"]
    assert r.require_implemented("CP03")["publication"]["status"] == "NOT_AUTHORIZED"


def test_presentation_specs_fixed_display_range_and_validate(produced, tmp_path):
    from thermalis.analysis.cartography import validate_map_spec
    from thermalis.analysis.presentation import heat_cp03 as PR
    admin = "HEAT:istanbul:CP00:admin_units:0123456789abcdef01234567"
    built = PR.build_specs(produced["dir"], city_id="istanbul", admin_union_result_id=admin, admin_districts_result_id=admin)
    specs = built["specs"]
    lst = [s for s in specs if s["spatial"]["thematic_layers"][0]["ref"]["item"] == "period_value"]
    sup = [s for s in specs if s["spatial"]["thematic_layers"][0]["ref"]["item"] == "period_support"]
    assert len(lst) == 8 and len(sup) == 5 and built["display_range_degC"] == [15.0, 55.0]
    for s in lst:
        y = s["symbology"]
        assert y["normalization"] == {"vmin": 15.0, "vmax": 55.0} and y["palette_id"] == "inferno"
        assert y["under_over_policy"] == "extend_end_colors" and s["identity"]["comparison_group_id"] == "cp03-lst-periods"
    assert max(len(s["identity"]["map_id"]) for s in specs) <= 54
    assert built["out_of_display_range"]["Q0:historical"]["above_display_max"] == 1
    for s in specs:
        validate_map_spec(s)
