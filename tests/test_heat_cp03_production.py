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


def _inputs(tmp: Path, tile_rows: int = 2, blank_from: dict | None = None) -> dict:
    """``blank_from``: {(satır, sütun): yıl} — o yıldan itibaren hücre geçersiz (ör. yalnız A rejimi yılları kalır)."""
    obs, lst, q1, q2, dig, vc, acct, gc = [], {}, {}, {}, {}, {}, {}, {}
    for y in range(2013, 2027):
        for mth in (6, 7, 8):
            pid = f"P{y}{mth:02d}"
            reg = "A" if y <= 2022 else ("B" if y == 2023 else "C")
            a = np.array([[_value(y, mth, r, c) for c in range(W)] for r in range(H)], dtype=np.float32)
            if y in (2015, 2016) and mth == 7:
                a[1, 2] = np.nan                    # eksik ay → o yıllar bu hücrede kısmi yaz
            for (br, bc), by in (blank_from or {}).items():
                if y >= by:
                    a[br, bc] = np.nan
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


def _identity_run(**over) -> P.CP03ProductionRun:
    """Yalnız kimlik malzemesi için hafif yürütme nesnesi (girdi dosyası okunmaz)."""
    import copy
    dom = np.zeros((H, W), bool)
    dom[:2, :] = True
    inp = {"domain": dom, "grid": _grid(),
           "gate_cells": {"P201406": np.array([[0, 3]], np.int64), "P201407": np.empty((0, 2), np.int64)},
           "identities": {"CP01": {"entry_id": "CP01:test", "manifest_sha256": "1" * 64, "state": "accepted"},
                          "CP00": {"entry_id": "CP00:test", "manifest_sha256": "2" * 64, "state": "accepted"}}}
    inp = copy.deepcopy({**inp, **{k: v for k, v in over.items() if k in inp}})
    run = P.CP03ProductionRun(city_id="istanbul", analysis_root=Path("unused"), log=lambda m: None,
                              inputs_provider=lambda: inp, allow_dirty_tree=True)
    run.inp, run.grid = inp, inp["grid"]
    run.cp01_scene_results = {"ids": list(over.get("scene_ids", ["s:1", "s:2"])), "access": "RESTRICTED"}
    run.cp00_results = dict(over.get("cp00_results", {"CP00.grid": "cp00:grid:1", "CP00.domain": "cp00:domain:1"}))
    run.code, run.env = {"sha256": "c" * 64}, {"sha256": "e" * 64}
    return run


def _rid(run: P.CP03ProductionRun) -> str:
    return run._spec("period_composite", "lst_q0_complete_summer_period_median",
                     {"product": "A1", "quality": "Q0", "period": "historical", "min_complete_seasons": 8},
                     {"years": [2013, 2026], "season_months": [6, 7, 8]}).result_id()


def test_result_identity_binds_cp00_domain_and_cp01_g1_inputs():
    """D2 P1: sahne kimlikleri, ızgara, kod, ortam ve parametreler sabitken her bağımsız girdi değişikliği kimliği değiştirir."""
    base = _rid(_identity_run())
    assert _rid(_identity_run()) == base                          # aynı girdiler → aynı kimlik
    dom = np.zeros((H, W), bool); dom[:2, :] = True; dom[1, 5] = False
    g1 = {"P201406": np.array([[0, 3], [1, 1]], np.int64), "P201407": np.empty((0, 2), np.int64)}
    ids0 = {"CP01": {"entry_id": "CP01:test", "manifest_sha256": "1" * 64, "state": "accepted"}}
    variants = {
        "cp00_domain": _identity_run(domain=dom),
        "cp00_manifest": _identity_run(identities={**ids0, "CP00": {"entry_id": "CP00:test", "manifest_sha256": "3" * 64,
                                                                    "state": "accepted"}}),
        "cp00_entry": _identity_run(identities={**ids0, "CP00": {"entry_id": "CP00:other", "manifest_sha256": "2" * 64,
                                                                 "state": "accepted"}}),
        "cp00_result": _identity_run(cp00_results={"CP00.grid": "cp00:grid:1", "CP00.domain": "cp00:domain:2"}),
        "cp01_g1_gate": _identity_run(gate_cells=g1),
        "cp01_manifest": _identity_run(identities={"CP00": {"entry_id": "CP00:test", "manifest_sha256": "2" * 64,
                                                            "state": "accepted"},
                                                   "CP01": {"entry_id": "CP01:test", "manifest_sha256": "4" * 64,
                                                            "state": "accepted"}}),
        "scene_ids": _identity_run(scene_ids=["s:1", "s:3"]),
    }
    got = {k: _rid(r) for k, r in variants.items()}
    assert all(v != base for v in got.values()), got
    assert len(set(got.values())) == len(got)
    # registry state label alone is not part of the computation
    st = _identity_run(identities={"CP00": {"entry_id": "CP00:test", "manifest_sha256": "2" * 64, "state": "accepted_with_limitations"},
                                   "CP01": {"entry_id": "CP01:test", "manifest_sha256": "1" * 64, "state": "accepted"}})
    assert _rid(st) == base


def test_produced_records_carry_accepted_input_binding(produced):
    recs = json.loads((produced["dir"] / "evidence/results.json").read_text("utf-8"))["records"]
    for r in recs:
        b = r["identity"]["method"]["accepted_inputs"]
        assert set(b) == {"accepted_entries", "cp00_result_ids", "domain_mask_sha256", "cp01_g1_listed_cells_sha256"}
        assert b["accepted_entries"]["CP00"]["entry_id"] == "CP00:test"


def test_verify_run_rejects_empty_and_incomplete_inventories(produced, tmp_path):
    import shutil
    # empty inventory: only manifest.json with no files
    e = tmp_path / "empty"; e.mkdir()
    (e / "manifest.json").write_text(json.dumps({"files": []}), encoding="utf-8")
    r = P.verify_run(e)
    assert not r["ok"] and "manifest_files_empty" in r["problems"] and "run_summary_missing_or_invalid" in r["problems"]
    # unreadable manifest
    u = tmp_path / "unreadable"; u.mkdir()
    (u / "manifest.json").write_text("{", encoding="utf-8")
    assert not P.verify_run(u)["ok"]
    # incomplete inventory: an expected output removed from both disk and manifest (integrity alone would pass)
    d = tmp_path / "inc" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    assert P.verify_run(d)["ok"]                                  # valid synthetic control
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    for rel in ("period/Q0/historical_support.tif", "unit_weights/admin_districts.parquet"):
        (d / rel).unlink()
        man["files"] = [f for f in man["files"] if f["path"] != rel]
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    r = P.verify_run(d)
    assert not r["ok"] and not r["integrity_failures"] and not r["unlisted_files"]
    assert r["missing_expected"] == ["period/Q0/historical_support.tif", "unit_weights/admin_districts.parquet"]
    # summary removed from the inventory
    d2 = tmp_path / "nosum" / produced["dir"].name
    shutil.copytree(produced["dir"], d2)
    man = json.loads((d2 / "manifest.json").read_text("utf-8"))
    man["files"] = [f for f in man["files"] if f["path"] != "run_summary.json"]
    (d2 / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    (d2 / "run_summary.json").unlink()
    r = P.verify_run(d2)
    assert not r["ok"] and "run_summary_missing_or_invalid" in r["problems"]
    # path escaping the run directory
    d3 = tmp_path / "esc" / produced["dir"].name
    shutil.copytree(produced["dir"], d3)
    man = json.loads((d3 / "manifest.json").read_text("utf-8"))
    man["files"].append({"path": "../outside.txt", "sha256": "0" * 64, "bytes": 0})
    (d3 / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    assert not P.verify_run(d3)["ok"]


@pytest.fixture()
def readback_copy(produced, tmp_path, monkeypatch):
    import shutil
    d = tmp_path / "rb"
    shutil.copytree(produced["dir"], d)
    run = produced["run"]
    monkeypatch.setattr(run, "work", d)
    base = {c["test_id"]: c["result"] for c in run.readback_checks()}
    assert base == {"R01": "PASS", "R02": "PASS", "R03": "PASS"}
    return run, d


def _checks(run) -> dict:
    return {c["test_id"]: c for c in run.readback_checks()}


def _recog(path: Path, mutate) -> None:
    """Dosyayı bellekte değiştirip yeniden kayıpsız COG (genel bakışsız) olarak yazar: yalnız istenen kusur eklenir."""
    import os
    from osgeo import gdal
    gdal.UseExceptions()
    mem = gdal.Translate("", str(path), format="MEM")
    mutate(mem)
    tmp = path.with_name(path.stem + ".rewrite.tif")
    gdal.Translate(str(tmp), mem, format="COG", creationOptions=["COMPRESS=DEFLATE", "OVERVIEWS=NONE"])
    mem = None
    os.replace(tmp, path)


def test_r01_rejects_wrong_declared_nodata(readback_copy):
    run, d = readback_copy

    def wrong(value):
        def f(ds):
            for b in range(1, ds.RasterCount + 1):
                ds.GetRasterBand(b).SetNoDataValue(value)
        return f
    _recog(d / "monthly/Q0/monthly_obs_count.tif", wrong(0.0))
    _recog(d / "period/Q0/historical.tif", wrong(-9999.0))
    c = _checks(run)
    assert c["R01"]["result"] == "FAIL" and c["R02"]["result"] == "PASS"
    assert any(x.startswith("monthly/Q0/monthly_obs_count.tif:nodata") for x in c["R01"]["actual"])
    assert any(x.startswith("period/Q0/historical.tif:nodata") for x in c["R01"]["actual"])


def test_r02_rejects_unexpected_overviews(readback_copy):
    from osgeo import gdal
    run, d = readback_copy
    rel = "annual/Q0/summer_status.tif"
    ds = gdal.OpenEx(str(d / rel), gdal.OF_UPDATE, open_options=["IGNORE_COG_LAYOUT_BREAK=YES"])
    ds.BuildOverviews("NEAREST", [2])
    ds = None
    c = _checks(run)
    assert c["R02"]["result"] == "FAIL" and rel in c["R02"]["actual"]


def test_r03_rejects_out_of_domain_monthly_count_of_one(readback_copy):
    run, d = readback_copy

    def f(ds):
        b = ds.GetRasterBand(1)
        a = b.ReadAsArray()
        assert a[2, 0] == P.U16_NODATA                            # son satır alan dışı
        a[2, 0] = 1
        b.WriteArray(a)
    _recog(d / "monthly/Q0/monthly_obs_count.tif", f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and any(x.startswith("monthly:") for x in c["R03"]["actual"])


def _comp(v10: dict, quality: str = "Q0") -> tuple[int, int]:
    c = [x for k, x in v10["composition_diagnostic"].items() if k.startswith(f"{quality}:")]
    return sum(x["single_regime"] for x in c), sum(x["multi_regime"] for x in c)


@pytest.fixture(scope="module")
def mixed_pilot(tmp_path_factory):
    """Hücre (0,0) 2023'ten itibaren gözlemsiz: tarihsel (10 tam A yazı ≥ 8) ve PROTECT (8 tam A yazı ≥ 6) K03'ü
    YALNIZ A rejimiyle karşılar; diğer hücreler çok rejimli. Codex bulgusu 4937462528'in senaryosu."""
    inp = _inputs(tmp_path_factory.mktemp("mixed"), blank_from={(0, 0): 2023})
    return C3.run_pilot(inp, tile_rows=2)


@pytest.fixture(scope="module")
def single_pilot(tmp_path_factory):
    inp = _inputs(tmp_path_factory.mktemp("single"))
    for o in inp["obs"]:
        o["regime"] = "A"
    inp["regime_counts"] = {"A": len(inp["obs"])}
    return C3.run_pilot(inp, tile_rows=2)


def test_v10_accepts_multi_regime_descriptive_values(produced):
    v = P.regime_consistency(produced["run"].pilot)
    assert v["ok"], v["problems"]
    assert _comp(v)[1] > 0
    assert v["composition_diagnostic"]["Q0:fixed_reference"]["source_regimes"] == ["A", "B", "C"]


def test_v10_accepts_k03_eligible_single_regime_values_among_multi_regime(mixed_pilot, produced):
    """Sahip kararı 2026-12-16: V10 zorunlu kalır ama çok rejimlilik istemez; K03'ü tek rejimle karşılayan betimsel
    değer yalnız tek rejimli olduğu için reddedilmez. K03 eşikleri ve türdeşlik/anomali/eğilim kısıtları değişmez."""
    v = P.regime_consistency(mixed_pilot)
    assert v["ok"], v["problems"]
    comp = v["composition_diagnostic"]
    for pid in ("historical", "protect_baseline"):
        assert comp[f"Q0:{pid}"]["single_regime"] == 1 and comp[f"Q0:{pid}"]["multi_regime"] > 0
    assert comp["Q0:fixed_reference"]["single_regime"] == 0      # 2022 tek yaz < 4 → K03 sağlanmaz, yayımlanmaz
    assert mixed_pilot["periods"]["historical"]["min_complete_seasons"] == 8
    assert mixed_pilot["periods"]["protect_baseline"]["min_complete_seasons"] == 6
    assert mixed_pilot["homogeneity_evidence"] == {}
    recs = json.loads((produced["dir"] / "evidence/results.json").read_text("utf-8"))["records"]
    for r in recs:
        dr = r["downstream_restrictions"]
        assert dr["anomaly_permitted"] is False and dr["trend_permitted"] is False
        assert dr["physical_change_inference_permitted"] is False and dr["homogeneity_evidence"] == {}


def test_v10_accepts_single_regime_only_descriptive_values(single_pilot):
    v = P.regime_consistency(single_pilot)
    assert v["ok"], v["problems"]
    single, multi = _comp(v)
    assert single > 0 and multi == 0
    assert all(x["published"] == x["single_regime"] for x in v["composition_diagnostic"].values())


@pytest.mark.parametrize("mutate, problem", [
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"].__setitem__(0, 1)
     or p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"].__setitem__(
         3, p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"][3] - 1),
     "Q0:historical:published_without_regime"),
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"].__setitem__(1, 5),
     "Q0:historical:regime_histogram_sum_differs_from_published"),
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["regime_obs_published"].__setitem__("unknown", 2),
     "Q0:historical:unknown_regime_observations_on_published"),
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["protect_baseline"]["regime_obs_published"].__setitem__("C", 4),
     "single:Q0:protect_baseline:observations_from_regime_absent_in_period_source:['C']"),
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["protect_baseline"]["n_regimes_published_hist"].__setitem__(2, 1)
     or p["accumulators"]["quality"]["Q0"]["periods"]["protect_baseline"]["n_regimes_published_hist"].__setitem__(
         1, p["accumulators"]["quality"]["Q0"]["periods"]["protect_baseline"]["n_regimes_published_hist"][1] - 1),
     "single:Q0:protect_baseline:more_regimes_than_period_source"),
    (lambda p: p["accumulators"]["quality"]["Q0"]["periods"]["historical"]["regime_obs_published"].update(
        {"A": 0, "B": 0, "C": 0}), "Q0:historical:published_values_without_observations"),
    (lambda p: p["regime_by_year"].__setitem__("2014", ["A", "Z"]), "source:undefined_or_unknown_regime:['Z']"),
    (lambda p: p.__setitem__("unknown_regime_products", ["P201306"]), "source:undefined_or_unknown_regime:[]"),
    (lambda p: p.__setitem__("homogeneity_evidence", {"A|B": "accepted"}),
     "restriction:homogeneity_evidence_present (cross-regime anomaly/trend would not stay withheld)"),
])
def test_v10_rejects_invalid_regime_information(produced, single_pilot, mutate, problem):
    import copy
    base = produced["run"].pilot
    if problem.startswith("single:"):
        base, problem = single_pilot, problem[len("single:"):]
    pil = copy.deepcopy(base)
    assert P.regime_consistency(pil)["ok"]
    mutate(pil)
    v = P.regime_consistency(pil)
    assert not v["ok"] and problem in v["problems"], v["problems"]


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


def _refresh_manifest(d: Path, rels) -> None:
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    for f in man["files"]:
        if f["path"] in rels:
            f["sha256"] = sha256_file(d / f["path"])
            f["bytes"] = (d / f["path"]).stat().st_size
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")


def test_input_identity_drift_is_rejected(monkeypatch):
    run = _identity_run()
    good = {"entry": {"entry_id": "CP01:test", "manifest_sha256": "1" * 64}}
    monkeypatch.setattr(C3, "_entry", lambda *a, **k: good)
    assert run._pinned_entry("CP01") is good
    for bad in ({"entry": {"entry_id": "CP01:other", "manifest_sha256": "1" * 64}},
                {"entry": {"entry_id": "CP01:test", "manifest_sha256": "9" * 64}}, {"entry": None}):
        monkeypatch.setattr(C3, "_entry", lambda *a, _b=bad, **k: _b)
        with pytest.raises(P.CP03ProductionError) as e:
            run._pinned_entry("CP01")
        assert e.value.code == "input_identity_drift"


def test_r03_rejects_out_of_domain_count_in_any_support_band(readback_copy):
    run, d = readback_copy
    idx = P.SUPPORT_LAYERS.index("n_obs") + 1

    def f(ds):
        b = ds.GetRasterBand(idx)
        a = b.ReadAsArray()
        assert a[2, 0] == P.U16_NODATA
        a[2, 0] = 1
        b.WriteArray(a)
    _recog(d / "period/Q0/historical_support.tif", f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:support:n_obs" in c["R03"]["actual"]


def test_p08_rejects_undefined_closure_of_empty_unit(readback_copy, monkeypatch):
    import copy
    run, d = readback_copy
    monkeypatch.setattr(run, "checks", run.checks)
    monkeypatch.setattr(run, "value_ranges", run.value_ranges)
    ev = copy.deepcopy(run.weights_ev)
    ev["layers"]["admin_districts"]["units"].append(
        {"unit_id": "EMPTY", "polygon_area_m2": 0.0, "weight_sum_m2": 0.0, "outside_grid_m2": 0.0, "n_cells": 0,
         "n_interior_cells": 0, "closure_rel_error": None, "max_cell_weight_m2": None})
    monkeypatch.setattr(run, "weights_ev", ev)
    run.stage_validation()
    p08 = next(c for c in run.checks if c["test_id"] == "P08")
    assert p08["result"] == "FAIL" and p08["actual"]["undefined_closure_units"]["admin_districts"] == ["EMPTY"]


def test_verify_run_rejects_joint_removal_of_a4(produced, tmp_path):
    import shutil
    d = tmp_path / "a4" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    res = json.loads((d / "evidence/results.json").read_text("utf-8"))
    a4 = [r for r in res["records"] if r["identity"]["parameters"].get("product") == "A4"]
    assert len(a4) == 1
    res["records"] = [r for r in res["records"] if r not in a4]
    s["products"] = [p for p in s["products"] if p["product"] != "A4"]
    s["result_ids"] = [i for i in s["result_ids"] if i != a4[0]["result_id"]]
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    (d / "evidence/results.json").write_text(json.dumps(res), encoding="utf-8")
    gone = ("period/Q0/historical.tif", "period/Q0/historical_support.tif")
    for rel in gone:
        (d / rel).unlink()
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    man["files"] = [f for f in man["files"] if f["path"] not in gone]
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    _refresh_manifest(d, {"run_summary.json", "evidence/results.json"})
    r = P.verify_run(d)
    assert not r["ok"] and not r["integrity_failures"] and "required_products_mismatch" in r["problems"]
    assert set(gone) <= set(r["missing_expected"])


def test_verify_run_malformed_products_do_not_raise(produced, tmp_path):
    import shutil
    d = tmp_path / "null-products" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["products"] = [None]
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {"run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "products_malformed" in r["problems"]




def test_v10_rejects_histogram_regimes_exceeding_observed_regimes(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"]["2014"] = ["A", "B"]          # dönem kaynağında A ve B var; yayımlanan gözlemler yalnız A
    assert P.regime_consistency(pil)["ok"]
    h = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"]
    assert h[1] > 0 and len(h) > 2
    h[1] -= 1
    h[2] += 1                                            # gözlem toplamları değişmez
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_histogram_exceeds_observed_regimes" in v["problems"], v["problems"]


def test_r03_rejects_unknown_regime_observation_in_support_band(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
    r0, c0 = (int(x) for x in np.argwhere(reason == 0)[0])
    idx = P.SUPPORT_LAYERS.index("n_obs_regime_unknown") + 1

    def f(ds):
        b = ds.GetRasterBand(idx)
        a = b.ReadAsArray()
        a[r0, c0] = 1
        b.WriteArray(a)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:regime_unknown_observations" in c["R03"]["actual"]


def test_verify_run_rejects_unauthorized_declared_output(produced, tmp_path):
    import shutil
    d = tmp_path / "trend" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    assert P.verify_run(d)["ok"]
    rel = "period/Q0/trend.tif"
    shutil.copyfile(d / "period/Q0/historical.tif", d / rel)
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    man["files"].append({"path": rel, "sha256": sha256_file(d / rel), "bytes": (d / rel).stat().st_size})
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    res = json.loads((d / "evidence/results.json").read_text("utf-8"))
    rec = next(r for r in res["records"] if r["identity"]["subtask_id"] == "period_composite")
    rec["outputs"].append({"item": "trend", "path": rel, "kind": "raster", "sha256": sha256_file(d / rel),
                           "bytes": (d / rel).stat().st_size, "nodata": "NaN", "band": 1})
    (d / "evidence/results.json").write_text(json.dumps(res), encoding="utf-8")
    _refresh_manifest(d, {"evidence/results.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and f"result_output_unauthorized:{rel}" in r["problems"]




def test_v10_rejects_histogram_regimes_not_supported_per_cell(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"]["2014"] = ["A", "B"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 2
    e["regime_obs_published"] = {"A": 48, "B": 1, "C": 0, "unknown": 0}
    e["n_regimes_published_hist"] = [0, 1, 1]
    assert P.regime_consistency(pil)["ok"], P.regime_consistency(pil)["problems"]
    e["n_regimes_published_hist"] = [0, 0, 2]            # toplamlar aynı; tek B gözlemi iki hücreyi destekleyemez
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_histogram_exceeds_observed_regimes" in v["problems"], v["problems"]


def test_r03_rejects_zero_n_regimes_on_published_cell(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
    r0, c0 = (int(x) for x in np.argwhere(reason == 0)[0])
    idx = P.SUPPORT_LAYERS.index("n_regimes") + 1

    def f(ds):
        b = ds.GetRasterBand(idx)
        a = b.ReadAsArray()
        a[r0, c0] = 0
        b.WriteArray(a)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:n_regimes" in c["R03"]["actual"]


def test_verify_run_rejects_manifest_only_extra_artifact(produced, tmp_path):
    import shutil
    d = tmp_path / "extra" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    assert P.verify_run(d)["ok"]
    rel = "period/Q0/trend.tif"
    shutil.copyfile(d / "period/Q0/historical.tif", d / rel)
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    man["files"].append({"path": rel, "sha256": sha256_file(d / rel), "bytes": (d / rel).stat().st_size})
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    r = P.verify_run(d)
    assert r["ok"] is False and rel in r["unexpected_files"]


def test_verify_run_rejects_output_item_path_mismatch(produced, tmp_path):
    import shutil
    d = tmp_path / "item" / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    rel = "period/Q0/fixed_reference.tif"
    res = json.loads((d / "evidence/results.json").read_text("utf-8"))
    rec = next(r for r in res["records"] if r["identity"]["parameters"].get("period") == "historical"
               and r["identity"]["parameters"].get("quality") == "Q0")
    rec["outputs"].append({"item": "anomaly", "path": rel, "kind": "raster", "sha256": sha256_file(d / rel),
                           "bytes": (d / rel).stat().st_size, "nodata": "NaN", "band": 1})
    (d / "evidence/results.json").write_text(json.dumps(res), encoding="utf-8")
    _refresh_manifest(d, {"evidence/results.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_output_item_mismatch" in r["problems"]


def _vcopy(produced, tmp_path, *parts):
    import shutil
    d = tmp_path.joinpath(*parts) / produced["dir"].name
    shutil.copytree(produced["dir"], d)
    return d


def _drop_v_evidence(d):
    rel = "evidence/verification_v01_v10.json"
    (d / rel).unlink()
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    man["files"] = [f for f in man["files"] if f["path"] != rel]
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return rel


def _falsify_p03(d, city=None):
    ck = json.loads((d / "evidence/checks.json").read_text("utf-8"))
    p03 = next(c for c in ck["checks"] if c["test_id"] == "P03")
    p03["result"], p03["actual"] = "NOT_APPLICABLE", "test inputs"
    (d / "evidence/checks.json").write_text(json.dumps(ck), encoding="utf-8")
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["cp00"]["cp00_results"] = {}
    if city is not None:
        s["city_id"] = city
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {"evidence/checks.json", "run_summary.json"})


def test_v10_rejects_mixed_two_and_three_regime_cells_without_enough_support(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"]["2014"] = ["A", "B", "C"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 3
    e["n_regimes_published_hist"] = [0, 1, 1, 1]
    e["regime_obs_published"] = {"A": 72, "B": 2, "C": 2, "unknown": 0}
    v = P.regime_consistency(pil)
    assert "Q0:historical:regime_histogram_exceeds_observed_regimes" not in v["problems"], v["problems"]
    e["regime_obs_published"] = {"A": 72, "B": 1, "C": 1, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_histogram_exceeds_observed_regimes" in v["problems"], v["problems"]


@pytest.mark.parametrize("raw", ['{"A": "x"}', '{"A": 1e309}', '{"A": null}', '[1]', '{"A": -1}', '{"A": -0.5}', '{"A": true}'])
def test_v10_rejects_malformed_nested_regime_values_safely(single_pilot, raw):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]["regime_obs_published"] = json.loads(raw)
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_info_malformed" in v["problems"]


@pytest.mark.parametrize("raw", ['[0, 1e309]', '[0, "x"]', '7', '[0, -1]', '{"0": 99, "1": 99}', '[0, -0.5]'])
def test_v10_rejects_malformed_histogram_safely(single_pilot, raw):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]["n_regimes_published_hist"] = json.loads(raw)
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_info_malformed" in v["problems"]


def test_v10_rejects_fractional_negative_unknown_count(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    assert P.regime_consistency(pil)["ok"]
    e["regime_obs_published"]["unknown"] = -0.5
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_info_malformed" in v["problems"]


def test_synthetic_run_executes_v01_v10_with_labelled_comparison(produced):
    d = produced["dir"]
    assert produced["summary"]["implementation_acceptance"] == "TECHNICAL_PASS"
    ck = json.loads((d / "evidence/checks.json").read_text("utf-8"))["checks"]
    p03 = [c for c in ck if c["test_id"] == "P03"]
    assert len(p03) == 1 and p03[0]["result"] == "PASS"
    assert p03[0]["actual"] == {f"V{i:02d}": "PASS" for i in range(1, 11)}
    ev = json.loads((d / "evidence/verification_v01_v10.json").read_text("utf-8"))
    assert ev["all_pass"] is True and "SYNTHETIC" in ev["comparison_source"] and "not CP01" in ev["comparison_source"]
    assert P.verify_run(d)["ok"]


def test_synthetic_p03_fails_closed_without_reference_and_on_mismatch(readback_copy, produced, tmp_path, monkeypatch):
    run, d = readback_copy
    monkeypatch.setattr(run, "checks", run.checks)
    monkeypatch.setattr(run, "value_ranges", run.value_ranges)
    monkeypatch.setattr(run, "reference_pilot", None)
    run.stage_validation()
    p03 = next(c for c in run.checks if c["test_id"] == "P03")
    assert p03["result"] == "FAIL"                                   # never NOT_APPLICABLE / fabricated PASS
    ref = json.loads(produced["ref"].read_text("utf-8"))
    first = sorted(ref["scene_valid_counts_full_grid"])[0]
    ref["scene_valid_counts_full_grid"][first]["Q0_raw"] += 1
    bad = tmp_path / "ref_bad.json"
    bad.write_text(json.dumps(ref), encoding="utf-8")
    monkeypatch.setattr(run, "reference_pilot", bad)
    run.stage_validation()
    p03 = next(c for c in run.checks if c["test_id"] == "P03")
    assert p03["result"] == "FAIL" and p03["actual"]["V01"] == "FAIL"


@pytest.mark.parametrize("where", ["same", "relocated"])
def test_verify_run_rejects_manifest_refreshed_removal_of_v_evidence(produced, tmp_path, where):
    parts = ("v10ev",) if where == "same" else ("empty_root", "HEAT", "x", "CP03", "runs")
    d = _vcopy(produced, tmp_path, *parts)
    assert P.verify_run(d)["ok"]
    rel = _drop_v_evidence(d)
    r = P.verify_run(d)
    assert r["ok"] is False and rel in r["missing_expected"] and "v01_v10_evidence_missing" in r["problems"]


@pytest.mark.parametrize("where", ["same", "relocated"])
@pytest.mark.parametrize("city", [None, "../../outside", "no_such_city"])
def test_verify_run_rejects_falsified_p03_with_empty_cp00_bindings(produced, tmp_path, where, city):
    parts = ("p03fal",) if where == "same" else ("empty_root", "HEAT", "y", "CP03", "runs")
    d = _vcopy(produced, tmp_path, *parts)
    assert P.verify_run(d)["ok"]
    _falsify_p03(d, city)
    rel = _drop_v_evidence(d)
    _refresh_manifest(d, {"evidence/checks.json", "run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "p03_check_not_passing" in r["problems"] and rel in r["missing_expected"]


def test_verify_run_never_consults_registry_even_if_cp00_errors(produced, tmp_path, monkeypatch):
    calls = []

    def fake(*a, **k):
        cp = a[2] if len(a) > 2 else k.get("cp")
        calls.append(cp)
        if cp == "CP00":
            raise OSError("registry unavailable")
        return {"entry": {"entry_id": "CP01:x", "manifest_sha256": "0" * 64}}

    good = _vcopy(produced, tmp_path, "reg_ok")
    bad = _vcopy(produced, tmp_path, "reg_bad")
    _falsify_p03(bad)
    _drop_v_evidence(bad)
    with monkeypatch.context() as mp:
        mp.setattr(C3, "_entry", fake)
        assert P.verify_run(good)["ok"]
        r = P.verify_run(bad)
    assert r["ok"] is False and "p03_check_not_passing" in r["problems"]
    assert calls == []


def test_verify_run_rejects_permissive_downstream_restrictions(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "perm")
    assert P.verify_run(d)["ok"]
    res = json.loads((d / "evidence/results.json").read_text("utf-8"))
    rec = next(r for r in res["records"] if r["identity"]["subtask_id"] == "period_composite")
    rec["downstream_restrictions"]["anomaly_permitted"] = True
    rec["downstream_restrictions"]["trend_permitted"] = True
    (d / "evidence/results.json").write_text(json.dumps(res), encoding="utf-8")
    _refresh_manifest(d, {"evidence/results.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "downstream_restrictions_invalid" in r["problems"]


@pytest.mark.parametrize("pass_first", [False, True])
def test_verify_run_rejects_duplicate_p03_entries(produced, tmp_path, pass_first):
    d = _vcopy(produced, tmp_path, f"p03dup{int(pass_first)}")
    ck = json.loads((d / "evidence/checks.json").read_text("utf-8"))
    idx = next(i for i, c in enumerate(ck["checks"]) if c["test_id"] == "P03")
    dup = {**ck["checks"][idx], "result": "NOT_APPLICABLE", "actual": "test inputs"}
    ck["checks"].insert(idx if pass_first else idx + 1, dup)
    (d / "evidence/checks.json").write_text(json.dumps(ck), encoding="utf-8")
    _refresh_manifest(d, {"evidence/checks.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "p03_check_duplicate" in r["problems"]


@pytest.mark.parametrize("mut", [
    lambda ev: ev.__setitem__("all_pass", False),
    lambda ev: ev["checks"][3].__setitem__("status", "FAIL"),
    lambda ev: ev["checks"].pop(),
    lambda ev: ev["checks"][9].__setitem__("id", "V01"),
])
def test_verify_run_rejects_invalid_v_evidence(produced, tmp_path, mut):
    d = _vcopy(produced, tmp_path, "evbad")
    rel = "evidence/verification_v01_v10.json"
    ev = json.loads((d / rel).read_text("utf-8"))
    mut(ev)
    (d / rel).write_text(json.dumps(ev), encoding="utf-8")
    _refresh_manifest(d, {rel})
    r = P.verify_run(d)
    assert r["ok"] is False and "v01_v10_evidence_invalid" in r["problems"]


def test_verify_run_recomputes_v10_from_aggregate_counts(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "v10agg")
    assert P.verify_run(d)["ok"]
    agg = json.loads((d / "evidence/aggregate_counts.json").read_text("utf-8"))
    agg["accumulators"]["quality"]["Q0"]["periods"]["historical"]["regime_obs_published"]["unknown"] = 3
    (d / "evidence/aggregate_counts.json").write_text(json.dumps(agg), encoding="utf-8")
    _refresh_manifest(d, {"evidence/aggregate_counts.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "v10_regime_consistency_failed" in r["problems"]


def test_verify_run_rejects_unknown_acceptance_state(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "accstate")
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["implementation_acceptance"] = "SYNTHETIC_EXEMPT"
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {"run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "implementation_acceptance_invalid" in r["problems"]


def _bad_ref_file(kind, produced, tmp_path):
    p = tmp_path / f"ref_{kind}.json"
    if kind == "missing":
        return p
    if kind == "invalid_json":
        p.write_text("{", encoding="utf-8")
    elif kind == "non_dict":
        p.write_text("[1, 2]", encoding="utf-8")
    elif kind == "bad_counts_type":
        ref = json.loads(produced["ref"].read_text("utf-8"))
        ref["scene_valid_counts_full_grid"] = []
        p.write_text(json.dumps(ref), encoding="utf-8")
    elif kind == "bad_count_value":
        ref = json.loads(produced["ref"].read_text("utf-8"))
        first = sorted(ref["scene_valid_counts_full_grid"])[0]
        ref["scene_valid_counts_full_grid"][first]["Q0_raw"] = "x"
        p.write_text(json.dumps(ref), encoding="utf-8")
    elif kind == "missing_key":
        ref = json.loads(produced["ref"].read_text("utf-8"))
        del ref["scene_valid_counts_full_grid"]
        p.write_text(json.dumps(ref), encoding="utf-8")
    return p


@pytest.mark.parametrize("kind", ["missing", "invalid_json", "non_dict", "bad_counts_type", "bad_count_value", "missing_key"])
def test_unusable_synthetic_reference_persists_failed_p03(readback_copy, produced, tmp_path, monkeypatch, kind):
    run, d = readback_copy
    for rel in ("evidence/verification_v01_v10.json", "evidence/reference_pilot_comparison.json"):
        if (d / rel).exists():
            (d / rel).unlink()
    monkeypatch.setattr(run, "checks", run.checks)
    monkeypatch.setattr(run, "value_ranges", run.value_ranges)
    monkeypatch.setattr(run, "reference_pilot", _bad_ref_file(kind, produced, tmp_path))
    run.stage_validation()                                           # must not raise
    by_id = {c["test_id"]: c for c in run.checks}
    assert by_id["P03"]["result"] == "FAIL"
    assert not (d / "evidence/verification_v01_v10.json").exists()   # no fabricated evidence
    if kind in ("missing", "invalid_json", "non_dict"):
        assert by_id["P04"]["result"] == "FAIL"
        assert not (d / "evidence/reference_pilot_comparison.json").exists()
    saved = {c["test_id"]: c for c in json.loads((d / "evidence/checks.json").read_text("utf-8"))["checks"]}
    assert saved["P03"]["result"] == "FAIL"
    if kind in ("missing", "invalid_json", "non_dict"):
        assert saved["P04"]["result"] == "FAIL"


def test_reference_read_once_and_hash_of_parsed_bytes(readback_copy, produced, monkeypatch):
    import hashlib

    class _OnceRef:
        def __init__(self, p):
            self.p, self.reads = p, 0

        def read_bytes(self):
            self.reads += 1
            return self.p.read_bytes()

        def read_text(self, *a, **k):
            raise AssertionError("reference re-read as text")

    run, d = readback_copy
    stub = _OnceRef(produced["ref"])
    monkeypatch.setattr(run, "checks", run.checks)
    monkeypatch.setattr(run, "value_ranges", run.value_ranges)
    monkeypatch.setattr(run, "reference_pilot", stub)
    run.stage_validation()
    assert stub.reads == 1
    by_id = {c["test_id"]: c for c in run.checks}
    assert by_id["P03"]["result"] == "PASS" and by_id["P04"]["result"] == "PASS"
    cmp = json.loads((d / "evidence/reference_pilot_comparison.json").read_text("utf-8"))
    assert cmp["reference_sha256"] == hashlib.sha256(produced["ref"].read_bytes()).hexdigest()


# ---- R6 remaining findings (regression) ----------------------------------------------------------------------------

@pytest.mark.parametrize("variant", ["all_empty", "one_profile_missing_period", "extra_period"])
def test_r6_period_coverage_derived_from_protocol(produced, tmp_path, variant):
    d = _vcopy(produced, tmp_path, "r6cov", variant)
    assert P.verify_run(d)["ok"]
    k = "evidence/aggregate_counts.json"
    obj = json.loads((d / k).read_bytes())
    qual = obj["accumulators"]["quality"]
    if variant == "all_empty":
        for prof in qual.values():
            prof["periods"] = {}
    elif variant == "one_profile_missing_period":
        qual["Q2"]["periods"].pop(sorted(qual["Q2"]["periods"])[0])
    else:
        for prof in qual.values():
            prof["periods"]["extra_period"] = dict(next(iter(prof["periods"].values())))
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    res = P.verify_run(d)
    assert not res["ok"]
    assert any(p.startswith("period_coverage:") for p in res["problems"])


def test_r6_period_coverage_accepts_zero_published():
    """Zero eligible cells is a present period, not a missing one."""
    k03 = P.R.protocol()["k03"]
    roll = int(k03["rolling_reference"]["length_years"])
    defs = T.period_definitions(k03, 2000 + roll)
    agg = {"periods": {k: {"years": list(v["years"]), "min_complete_seasons": v["min_complete_seasons"]} for k, v in defs.items()},
           "accumulators": {"quality": {q: {"periods": {k: {"published": 0} for k in defs}} for q in C3.QUALITY_LEVELS}}}
    assert P.period_coverage(agg)["ok"]
    agg["accumulators"]["quality"]["Q0"]["periods"] = {}
    assert not P.period_coverage(agg)["ok"]


@pytest.mark.parametrize("mode", ["omit", "null", "true"])
def test_r6_cross_regime_restriction_follows_writer_rule(produced, tmp_path, mode):
    d = _vcopy(produced, tmp_path, "r6xr", mode)
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_bytes())
    key = "cross_regime_comparison_permitted"
    dr = next(r["downstream_restrictions"] for r in obj["records"] if r["downstream_restrictions"].get(key) is False)
    if mode == "omit":
        del dr[key]
    elif mode == "null":
        dr[key] = None
    else:
        dr[key] = True
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    assert not P.verify_run(d)["ok"]


def test_r6_single_regime_restriction_key_must_be_present(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r6xr1")
    k = "evidence/results.json"
    obj = json.loads((d / k).read_bytes())
    key = "cross_regime_comparison_permitted"
    dr = obj["records"][0]["downstream_restrictions"]
    dr["regimes_present"] = dr["regimes_present"][:1]
    dr[key] = None
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    assert "downstream_restrictions_invalid" not in P.verify_run(d)["problems"]
    del dr[key]
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    assert "downstream_restrictions_invalid" in P.verify_run(d)["problems"]


def test_r6_reference_overflow_fails_closed(readback_copy, produced, tmp_path, monkeypatch):
    run, _ = readback_copy
    ref = json.loads(produced["ref"].read_bytes())
    del ref["scene_valid_counts_full_grid"]
    ref["domain_area_m2"] = 10 ** 400
    f = tmp_path / "bad.json"
    f.write_text(json.dumps(ref), encoding="utf-8")
    monkeypatch.setattr(run, "reference_pilot", f)
    run.stage_validation()
    assert {c["test_id"] for c in run.checks if c["result"] == "FAIL"} >= {"P03", "P04"}
    written = json.loads((run.work / "evidence" / "checks.json").read_bytes())["checks"]
    assert {c["test_id"] for c in written if c["result"] == "FAIL"} >= {"P03", "P04"}


@pytest.mark.parametrize("a,b", [(10 ** 400, 1.0), (float("nan"), float("nan")), (float("inf"), float("inf")),
                                 (True, 1.0), ("1.0", 1.0), (None, 0.0)])
def test_r6_finite_close_rejects_unconvertible(a, b):
    assert P._finite_close(a, b) is False
    assert not P.compare_with_reference({"domain_area_m2": a}, {"domain_area_m2": b})["identical"]


def test_r7_unit_source_alone_selects_test_mode(tmp_path):
    run = P.CP03ProductionRun(city_id="istanbul", analysis_root=tmp_path, log=lambda m: None, unit_source=lambda: {})
    assert run.mode == "test"
    run.mode = "production"
    run.production = P.load_production()
    with pytest.raises(P.CP03ProductionError) as e:
        run.stage_unit_weights()
    assert e.value.code == "unit_source_requires_test_mode"


def test_r7_cp01_scene_results_require_unique_product_coverage(monkeypatch):
    run = _identity_run()
    run.inputs_provider = None
    run.inp = {**run.inp, "obs": [{"product_id": "P1"}, {"product_id": "P2"}]}
    recs = [{"identity": {"subtask_id": "scene_lst"}, "result_id": f"r{i}",
             "outputs": [{"item": "lst_scene", "product_id": "P1"}], "derived_access": {"classification": "RESTRICTED"}}
            for i in range(2)]
    monkeypatch.setattr(run, "_pinned_entry", lambda cp: {"run": None, "manifest": None})
    monkeypatch.setattr(C3, "_member", lambda *a, **k: SimpleNamespace(read_text=lambda **kw: json.dumps({"records": recs})))
    with pytest.raises(P.CP03ProductionError) as e:
        run._cp01_scene_results()
    assert e.value.code == "cp01_scene_results_incomplete"


@pytest.fixture(scope="module")
def k03_swap_run(tmp_path_factory):
    """Historical K03 = 8: cell (0,0) has 8 complete summers (eligible), cell (0,1) has 7 (not eligible)."""
    tmp = tmp_path_factory.mktemp("k03swap")
    src = tmp / "src"
    src.mkdir()
    inp = _inputs(src, blank_from={(0, 0): 2021, (0, 1): 2020})
    ref = C3.run_pilot(inp, tile_rows=2)
    (tmp / "ref.json").write_text(json.dumps(ref), encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(P, "git_provenance", lambda: {"commit": "f" * 40, "analysis_package_dirty": False, "dirty_entries": 0})
        run = P.CP03ProductionRun(city_id="istanbul", analysis_root=tmp / "root", reference_pilot=tmp / "ref.json",
                                  log=lambda m: None, tile_rows=2, inputs_provider=lambda: inp,
                                  unit_source=lambda: _units(src))
        run.mode = "production"
        run.execute()
    return run


def test_r7_r03_rejects_histogram_preserving_k03_swap(k03_swap_run, tmp_path, monkeypatch):
    import shutil
    run = k03_swap_run
    d = tmp_path / "swap"
    shutil.copytree(run.final, d)
    monkeypatch.setattr(run, "work", d)
    assert _checks(run)["R03"]["result"] == "PASS"
    rel = "period/Q0/historical_support.tif"
    idx = P.SUPPORT_LAYERS.index("n_complete_seasons") + 1
    dom = np.asarray(run.inp["domain"], bool)
    before = _read(d / rel, idx)
    assert int(before[0, 0]) == 8 and int(before[0, 1]) == 7

    def f(ds):
        b = ds.GetRasterBand(idx)
        a = b.ReadAsArray()
        a[0, 0], a[0, 1] = int(a[0, 1]), int(a[0, 0])
        b.WriteArray(a)
    _recog(d / rel, f)
    after = _read(d / rel, idx)
    assert int(after[0, 0]) == 7 and int(after[0, 1]) == 8
    assert np.array_equal(np.bincount(before[dom].astype(np.int64)), np.bincount(after[dom].astype(np.int64)))
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL"
    assert "Q0:historical:k03_threshold" in c["R03"]["actual"]
    assert "Q0:historical:support" not in c["R03"]["actual"]


def test_r7_verify_run_rejects_result_digest_conflict(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r7dig")
    assert P.verify_run(d)["ok"]
    rel = "period/Q0/historical.tif"

    def f(ds):
        b = ds.GetRasterBand(1)
        a = b.ReadAsArray()
        r0, c0 = (int(x) for x in np.argwhere(np.isfinite(a))[0])
        a[r0, c0] += 1.0
        b.WriteArray(a)
    _recog(d / rel, f)
    _refresh_manifest(d, {rel})
    r = P.verify_run(d)
    assert r["ok"] is False and f"result_output_digest_mismatch:{rel}" in r["problems"]


R7_MANDATORY = [f"P{i:02d}" for i in range(1, 10)] + ["R01", "R02", "R03"]
R7_CHECK_PROBLEMS = {"checks_inventory_incomplete", "mandatory_check_not_passing", "technical_pass_with_failed_check",
                     "p03_check_not_passing", "p03_check_duplicate", "p03_check_missing"}


def _r7_edit_checks(d, fn):
    ck = json.loads((d / "evidence/checks.json").read_text("utf-8"))
    fn(ck["checks"])
    (d / "evidence/checks.json").write_text(json.dumps(ck), encoding="utf-8")
    _refresh_manifest(d, {"evidence/checks.json"})


def test_r7_verify_run_rejects_incomplete_check_inventory(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r7inv")
    _r7_edit_checks(d, lambda cl: cl.__setitem__(slice(None), [c for c in cl if c["test_id"] == "P03"]))
    r = P.verify_run(d)
    assert r["ok"] is False and "checks_inventory_incomplete" in r["problems"]


@pytest.mark.parametrize("tid", R7_MANDATORY)
@pytest.mark.parametrize("kind", ["missing", "duplicate", "failed", "not_applicable"])
def test_r7_verify_run_enforces_mandatory_check_contract(produced, tmp_path, tid, kind):
    d = _vcopy(produced, tmp_path, "r7mand", tid, kind)
    assert P.verify_run(d)["ok"]

    def f(cl):
        i = next(k for k, c in enumerate(cl) if c["test_id"] == tid)
        if kind == "missing":
            cl.pop(i)
        elif kind == "duplicate":
            cl.insert(i, dict(cl[i]))
        elif kind == "failed":
            cl[i]["result"] = "FAIL"
        else:
            cl[i]["result"] = "NOT_APPLICABLE"
    _r7_edit_checks(d, f)
    r = P.verify_run(d)
    assert r["ok"] is False and R7_CHECK_PROBLEMS & set(r["problems"])


def test_r7_valid_no_reference_run_keeps_working(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r7noref")
    rel = "evidence/reference_pilot_comparison.json"
    (d / rel).unlink()
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    man["files"] = [x for x in man["files"] if x["path"] != rel]
    (d / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    assert P.verify_run(d)["ok"] is False                      # P04 PASS without comparison evidence

    def f(cl):
        next(c for c in cl if c["test_id"] == "P04")["result"] = "NOT_APPLICABLE"
    _r7_edit_checks(d, f)
    assert P.verify_run(d)["ok"]


def test_r7_valid_test_mode_allows_p07_not_applicable_only_in_test(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r7test")

    def f(cl):
        next(c for c in cl if c["test_id"] == "P07")["result"] = "NOT_APPLICABLE"
    _r7_edit_checks(d, f)
    assert P.verify_run(d)["ok"] is False                      # production summary: P07 must PASS
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["mode"] = "test"
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {"run_summary.json"})
    assert P.verify_run(d)["ok"]


def test_r8_v10_requires_every_observed_regime_to_occupy_a_slot(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"]["2014"] = ["A", "B"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 1, 0, 0]
    e["regime_obs_published"] = {"A": 24, "B": 0, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert "Q0:historical:regime_histogram_exceeds_observed_regimes" not in v["problems"], v["problems"]
    e["regime_obs_published"] = {"A": 24, "B": 1, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_histogram_exceeds_observed_regimes" in v["problems"], v["problems"]


def test_r8_r03_rejects_regime_observation_total_conflict(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
    ia = P.SUPPORT_LAYERS.index("n_obs_regime_A") + 1
    a_obs = _read(d / rel, ia)
    r0, c0 = (int(x) for x in np.argwhere((reason == 0) & (a_obs > 0) & (a_obs != P.U16_NODATA))[0])

    def f(ds):
        b = ds.GetRasterBand(ia)
        a = b.ReadAsArray()
        a[r0, c0] += 1
        b.WriteArray(a)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:regime_observations" in c["R03"]["actual"]


@pytest.mark.parametrize("regs", [["unknown"], ["A"]])
def test_r8_verify_run_rejects_regimes_contradicting_source_evidence(produced, tmp_path, regs):
    d = _vcopy(produced, tmp_path, "r8reg", regs[0])
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_text("utf-8"))
    rec = next(r for r in obj["records"] if r["identity"]["subtask_id"] == "period_composite")
    rec["downstream_restrictions"]["regimes_present"] = regs
    rec["downstream_restrictions"]["cross_regime_comparison_permitted"] = None
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_regime_source_mismatch" in r["problems"]
    assert "downstream_restrictions_invalid" not in r["problems"]


@pytest.mark.parametrize("kind", ["threshold", "cp01_manifest", "method_field"])
def test_r8_verify_run_rejects_stale_result_identity(produced, tmp_path, kind):
    d = _vcopy(produced, tmp_path, "r8id", kind)
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_text("utf-8"))
    rec = next(r for r in obj["records"] if r["identity"]["subtask_id"] == "period_composite"
               and r["identity"]["parameters"].get("period") == "historical"
               and r["identity"]["parameters"].get("quality") == "Q0")
    if kind == "threshold":
        rec["identity"]["parameters"]["min_complete_seasons"] = 1
        want = "result_identity_parameters_mismatch"
    elif kind == "cp01_manifest":
        rec["identity"]["method"]["accepted_inputs"]["accepted_entries"]["CP01"]["manifest_sha256"] = "9" * 64
        want = "result_identity_inputs_mismatch"
    else:
        rec["identity"]["method"]["protocol_sha256"] = "8" * 64
        want = "result_id_identity_mismatch"
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    _refresh_manifest(d, {k})
    r = P.verify_run(d)
    assert r["ok"] is False and want in r["problems"]
    assert "result_id_identity_mismatch" in r["problems"]


def test_r9_v10_rejects_single_regime_value_from_single_year_regime(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"] = {str(y): (["B"] if y == 2023 else ["A"]) for y in range(2013, 2027)}
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 1, 0, 0]
    e["regime_obs_published"] = {"A": 24, "B": 0, "C": 0, "unknown": 0}
    key = "Q0:historical:regime_histogram_exceeds_observed_regimes"
    assert key not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 0, "B": 24, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and key in v["problems"], v["problems"]


def test_r9_r03_rejects_compensating_per_cell_regime_counts(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
    ia = P.SUPPORT_LAYERS.index("n_obs_regime_A") + 1
    ib = P.SUPPORT_LAYERS.index("n_obs_regime_B") + 1
    a_obs, b_obs = _read(d / rel, ia), _read(d / rel, ib)
    cells = [tuple(int(x) for x in c) for c in np.argwhere((reason == 0) & (a_obs == 30) & (b_obs == 3))]
    assert len(cells) >= 2
    (r1, c1), (r2, c2) = cells[0], cells[1]

    def f(ds):
        ba, bb = ds.GetRasterBand(ia), ds.GetRasterBand(ib)
        a, b = ba.ReadAsArray(), bb.ReadAsArray()
        a[r1, c1], b[r1, c1] = 29, 4
        a[r2, c2], b[r2, c2] = 31, 2
        ba.WriteArray(a)
        bb.WriteArray(b)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:regime_observations" in c["R03"]["actual"]


@pytest.mark.parametrize("metric", ["lst_q0_trend", "lst_q0_anomaly"])
def test_r9_verify_run_rejects_unauthorized_metric_with_fresh_identity(produced, tmp_path, metric):
    d = _vcopy(produced, tmp_path, "r9metric", metric)
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_text("utf-8"))
    rec = next(r for r in obj["records"] if r["identity"]["subtask_id"] == "period_composite"
               and r["identity"]["parameters"].get("period") == "historical"
               and r["identity"]["parameters"].get("quality") == "Q0")
    old = rec["result_id"]
    ident = rec["identity"]
    ident["metric_id"] = metric
    fp = P.fingerprint(ident)
    rec["computation_fingerprint"] = fp
    rec["result_id"] = ":".join(str(ident[x]) for x in ("analysis_id", "city_id", "checkpoint_id", "subtask_id")) + f":{fp[:24]}"
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["result_ids"] = [rec["result_id"] if i == old else i for i in s["result_ids"]]
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {k, "run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_metric_unauthorized" in r["problems"]
    assert "result_id_identity_mismatch" not in r["problems"]


@pytest.mark.parametrize("field", ["min_complete_seasons", "years"])
def test_r9_period_coverage_checks_summary_threshold_and_years(produced, tmp_path, field):
    d = _vcopy(produced, tmp_path, "r9sum", field)
    assert P.verify_run(d)["ok"]
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    a4 = next(p for p in s["products"] if p["product"] == "A4")
    if field == "min_complete_seasons":
        a4[field] = 1
        want = "period_coverage:summary_min_complete_seasons_differs:A4"
    else:
        a4[field] = [a4[field][0] + 1, a4[field][1]]
        want = "period_coverage:summary_years_differ:A4"
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {"run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and want in r["problems"]


def test_r10_v10_every_observed_regime_needs_feasible_slot_when_all_single(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"]["2023"] = ["A", "B"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 2
    e["n_regimes_published_hist"] = [0, 2, 0, 0]
    e["regime_obs_published"] = {"A": 48, "B": 0, "C": 0, "unknown": 0}
    key = "Q0:historical:regime_histogram_exceeds_observed_regimes"
    assert key not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 47, "B": 1, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and key in v["problems"], v["problems"]


def test_r10_verify_run_rejects_all_single_histogram_with_weak_observed_regimes(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r10single")
    assert P.verify_run(d)["ok"]
    k = "evidence/aggregate_counts.json"
    agg = json.loads((d / k).read_text("utf-8"))
    e = agg["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    assert e["published"] > 0 and e["regime_obs_published"]["B"] > 0
    e["n_regimes_published_hist"] = [0, e["published"]] + [0] * (len(e["n_regimes_published_hist"]) - 2)
    (d / k).write_text(json.dumps(agg), encoding="utf-8")
    _refresh_manifest(d, {k})
    r = P.verify_run(d)
    assert r["ok"] is False and "v10_regime_consistency_failed" in r["problems"]


def test_r10_v10_subset_union_feasibility_mixed_histograms(produced):
    import copy
    pil = copy.deepcopy(produced["run"].pilot)
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    key = "Q0:historical:regime_histogram_exceeds_observed_regimes"
    e["published"] = 2
    e["n_regimes_published_hist"] = [0, 1, 1, 0]
    e["regime_obs_published"] = {"A": 48, "B": 3, "C": 0, "unknown": 0}
    assert key not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 48, "B": 3, "C": 3, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and key in v["problems"], v["problems"]
    e["n_regimes_published_hist"] = [0, 1, 0, 1]
    assert key not in P.regime_consistency(pil)["problems"]


@pytest.mark.parametrize("source_has_invalid", [False, True])
def test_r10_v10_subset_enumeration_bounded_by_trusted_regimes(single_pilot, source_has_invalid):
    import copy
    import itertools
    real = itertools.combinations
    seen: list[list] = []

    def spy(iterable, r):
        items = list(iterable)
        seen.append(items)
        return real(items, r)

    pil = copy.deepcopy(single_pilot)
    if source_has_invalid:
        pil["regime_by_year"]["2014"] = ["A", "invalid"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["regime_obs_published"]["invalid"] = 1
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(itertools, "combinations", spy)
        v = P.regime_consistency(pil)
    trusted = {"A", "B", "C"}
    assert seen, "subset enumeration was not exercised"
    assert all(set(items) <= trusted for items in seen), seen
    assert not v["ok"]
    assert any("Q0:historical:undeclared_regime_observations" in p for p in v["problems"]), v["problems"]




def test_r11_v10_rejects_observation_total_below_complete_summer_minimum(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 1, 0, 0]
    e["regime_obs_published"] = {"A": 24, "B": 0, "C": 0, "unknown": 0}
    assert "Q0:historical:regime_histogram_exceeds_observed_regimes" not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 1, "B": 0, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and "Q0:historical:regime_histogram_exceeds_observed_regimes" in v["problems"], v["problems"]


def test_r11_r03_rejects_contradicting_complete_years_bitmask(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    reason = _read(d / rel, P.SUPPORT_LAYERS.index("reason") + 1)
    r0, c0 = (int(x) for x in np.argwhere(reason == 0)[0])
    idx = P.SUPPORT_LAYERS.index("complete_years_bitmask") + 1

    def f(ds):
        b = ds.GetRasterBand(idx)
        a = b.ReadAsArray()
        a[r0, c0] = 0
        b.WriteArray(a)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:bitmask" in c["R03"]["actual"]


@pytest.mark.parametrize("val", [1.0, float("inf"), float("-inf")])
def test_r11_r03_rejects_out_of_domain_p90_diagnostic_band(readback_copy, val):
    run, d = readback_copy

    def f(ds):
        b = ds.GetRasterBand(2)
        a = b.ReadAsArray()
        a[2, 0] = val
        b.WriteArray(a)
    _recog(d / "diagnostics/temporal_p90_historical_Q0.tif", f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "diagnostic:temporal_p90_masking" in c["R03"]["actual"]


def test_r11_verify_run_rejects_identity_years_conflicting_with_protocol(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r11years")
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_text("utf-8"))
    rec = next(r for r in obj["records"] if r["identity"]["subtask_id"] == "period_composite"
               and r["identity"]["parameters"].get("period") == "historical"
               and r["identity"]["parameters"].get("quality") == "Q0")
    old = rec["result_id"]
    ident = rec["identity"]
    ident["temporal"]["years"] = [2022, 2026]
    fp = P.fingerprint(ident)
    rec["computation_fingerprint"] = fp
    rec["result_id"] = ":".join(str(ident[x]) for x in ("analysis_id", "city_id", "checkpoint_id", "subtask_id")) + f":{fp[:24]}"
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["result_ids"] = [rec["result_id"] if i == old else i for i in s["result_ids"]]
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {k, "run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_identity_years_mismatch" in r["problems"]
    assert "result_id_identity_mismatch" not in r["problems"]


def test_r11_verify_run_malformed_aggregate_years_do_not_raise(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r11badyears")
    assert P.verify_run(d)["ok"]
    k = "evidence/aggregate_counts.json"
    agg = json.loads((d / k).read_text("utf-8"))
    agg["periods"]["historical"]["years"] = 2022
    (d / k).write_text(json.dumps(agg), encoding="utf-8")
    _refresh_manifest(d, {k})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_identity_years_mismatch" in r["problems"]


def test_r11_unit_weights_reject_unset_analytical_id(tmp_path):
    from osgeo import ogr, osr
    prev_exc = ogr.GetUseExceptions()
    try:
        ogr.UseExceptions()
        p = tmp_path / "null_units.gpkg"
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(p))
        s = osr.SpatialReference(); s.ImportFromEPSG(32635)
        lay = ds.CreateLayer("admin_districts", s, ogr.wkbPolygon)
        lay.CreateField(ogr.FieldDefn("analytical_id", ogr.OFTString))
        f = ogr.Feature(lay.GetLayerDefn())
        f.SetGeometry(ogr.CreateGeometryFromWkt(
            f"POLYGON(({X0} {Y0},{X0 + W * CELL} {Y0},{X0 + W * CELL} {Y0 - 60},{X0} {Y0 - 60},{X0} {Y0}))"))
        lay.CreateFeature(f)
        f = None
        lay = None
        ds = None
        with pytest.raises(P.CP03ProductionError) as e:
            P.unit_weights(p, _grid(), pipeline="+proj=noop", target_epsg=32635, layer="admin_districts",
                           key="analytical_id")
        assert e.value.code == "unit_key_missing_or_duplicate"
    finally:
        if prev_exc:
            ogr.UseExceptions()
        else:
            ogr.DontUseExceptions()
    assert bool(ogr.GetUseExceptions()) == bool(prev_exc)




# ---- R12 regression ------------------------------------------------------------------------------------------------

_R12_KEY = "Q0:historical:regime_histogram_exceeds_observed_regimes"


def test_r12_v10_k03_feasibility_applies_to_integral_float_threshold(produced, tmp_path):
    import copy
    pil = copy.deepcopy(produced["run"].pilot)
    pe = pil["periods"]["historical"]
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    assert _R12_KEY not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": e["published"], "B": e["published"], "C": e["published"], "unknown": 0}
    pe["min_complete_seasons"] = 8
    assert _R12_KEY in P.regime_consistency(pil)["problems"]
    pe["min_complete_seasons"] = 8.0
    assert _R12_KEY in P.regime_consistency(pil)["problems"]
    pe["min_complete_seasons"] = 8.5
    assert "Q0:historical:min_complete_seasons_malformed" in P.regime_consistency(pil)["problems"]
    d = _vcopy(produced, tmp_path, "r12float")
    assert P.verify_run(d)["ok"]
    k = "evidence/aggregate_counts.json"
    agg = json.loads((d / k).read_text("utf-8"))
    agg["periods"]["historical"]["min_complete_seasons"] = 8.0
    ae = agg["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    ae["regime_obs_published"] = {"A": ae["published"], "B": ae["published"], "C": ae["published"], "unknown": 0}
    (d / k).write_text(json.dumps(agg), encoding="utf-8")
    _refresh_manifest(d, {k})
    r = P.verify_run(d)
    assert r["ok"] is False and "v10_regime_consistency_failed" in r["problems"]


def test_r12_v10_subset_needs_enough_outside_observations_for_k03_summers(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"] = {str(y): (["B"] if y == 2023 else ["A"]) for y in range(2013, 2027)}
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 0, 1, 0]
    e["regime_obs_published"] = {"A": 21, "B": 3, "C": 0, "unknown": 0}
    assert _R12_KEY not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 1, "B": 23, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and _R12_KEY in v["problems"], v["problems"]


def test_r12_r03_rejects_compensating_n_obs_transfer_between_cells(readback_copy):
    run, d = readback_copy
    rel = "period/Q0/historical_support.tif"
    ids = [P.SUPPORT_LAYERS.index(n) + 1 for n in ("n_obs", "n_obs_regime_A")]

    def f(ds):
        for i in ids:
            b = ds.GetRasterBand(i)
            a = b.ReadAsArray()
            x, y = int(a[0, 0]), int(a[1, 2])
            a[0, 0], a[1, 2] = y, x
            b.WriteArray(a)
    _recog(d / rel, f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL" and "Q0:historical:observations_below_complete_summers" in c["R03"]["actual"]


def test_r12_r03_rejects_infinite_value_outside_domain(readback_copy):
    run, d = readback_copy

    def f(ds):
        b = ds.GetRasterBand(1)
        a = b.ReadAsArray()
        a[2, 0] = np.inf
        b.WriteArray(a)
    _recog(d / "period/Q0/historical.tif", f)
    c = _checks(run)
    assert c["R01"]["result"] == c["R02"]["result"] == "PASS"
    assert c["R03"]["result"] == "FAIL"


def test_r12_verify_run_rejects_identity_season_months_conflict(produced, tmp_path):
    d = _vcopy(produced, tmp_path, "r12season")
    assert P.verify_run(d)["ok"]
    k = "evidence/results.json"
    obj = json.loads((d / k).read_text("utf-8"))
    rec = next(r for r in obj["records"] if r["identity"]["subtask_id"] == "period_composite"
               and r["identity"]["parameters"].get("period") == "historical"
               and r["identity"]["parameters"].get("quality") == "Q0")
    old = rec["result_id"]
    ident = rec["identity"]
    ident["temporal"]["season_months"] = [12, 1, 2]
    fp = P.fingerprint(ident)
    rec["computation_fingerprint"] = fp
    rec["result_id"] = ":".join(str(ident[x]) for x in ("analysis_id", "city_id", "checkpoint_id", "subtask_id")) + f":{fp[:24]}"
    (d / k).write_text(json.dumps(obj), encoding="utf-8")
    s = json.loads((d / "run_summary.json").read_text("utf-8"))
    s["result_ids"] = [rec["result_id"] if i == old else i for i in s["result_ids"]]
    (d / "run_summary.json").write_text(json.dumps(s), encoding="utf-8")
    _refresh_manifest(d, {k, "run_summary.json"})
    r = P.verify_run(d)
    assert r["ok"] is False and "result_identity_season_months_mismatch" in r["problems"]
    assert "result_id_identity_mismatch" not in r["problems"]


def test_r13_v10_disjoint_year_regimes_cannot_complete_k03_summers(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"] = {str(y): (["B"] if y == 2023 else ["A"]) for y in range(2013, 2027)}
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 0, 1, 0]
    e["regime_obs_published"] = {"A": 21, "B": 3, "C": 0, "unknown": 0}
    assert _R12_KEY not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 22, "B": 2, "C": 0, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and _R12_KEY in v["problems"], v["problems"]


def test_r14_v10_isolated_regime_cap_holds_when_other_regimes_share_years(single_pilot):
    import copy
    pil = copy.deepcopy(single_pilot)
    pil["regime_by_year"] = {str(y): (["B", "C"] if y in (2022, 2023) else ["A"]) for y in range(2013, 2027)}
    e = pil["accumulators"]["quality"]["Q0"]["periods"]["historical"]
    e["published"] = 1
    e["n_regimes_published_hist"] = [0, 0, 0, 1]
    e["regime_obs_published"] = {"A": 21, "B": 2, "C": 1, "unknown": 0}
    assert _R12_KEY not in P.regime_consistency(pil)["problems"]
    e["regime_obs_published"] = {"A": 22, "B": 1, "C": 1, "unknown": 0}
    v = P.regime_consistency(pil)
    assert not v["ok"] and _R12_KEY in v["problems"], v["problems"]
