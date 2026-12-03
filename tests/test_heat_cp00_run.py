"""CP00 uçtan uca: sentetik İKİNCİ ŞEHİR ("testville") + sahte DATA kaynağı.

Amaç: paylaşılan CP00 mekanizmalarının şehirden bağımsız olduğunu göstermek (farklı kimlik alanları, birim sayıları, CRS
düzeni, grid yapılandırması, kapsam) ve hata/kurtarma davranışını sınamak. Gerçek veri kullanılmaz.
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest
from osgeo import ogr, osr

from thermalis.analysis.heat.cp00 import CP00Error, CP00Run, load_city
from thermalis.analysis.heat.data_client import DataAccessError, HttpDataSource, pin_from_descriptor, resolve_pinned

X0, Y0 = 4_550_000.0, 3_270_000.0  # EPSG:3035 (ETRS89-LAEA)
LAEA = osr.SpatialReference(); LAEA.ImportFromEPSG(3035)
UTM33 = osr.SpatialReference(); UTM33.ImportFromEPSG(32633)


def _sq(x0, y0, w, h):
    r = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h), (x0, y0)):
        r.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon); p.AddGeometry(r)
    return p


def _layer(ds, name, fields, rows):
    lyr = ds.CreateLayer(name, LAEA, ogr.wkbPolygon)
    for f, t in fields:
        lyr.CreateField(ogr.FieldDefn(f, t))
    for attrs, g in rows:
        feat = ogr.Feature(lyr.GetLayerDefn())
        for k, v in attrs.items():
            if v is not None:
                feat.SetField(k, v)
        feat.SetGeometry(g)
        lyr.CreateFeature(feat)


@pytest.fixture()
def world(tmp_path):
    cache = tmp_path / "cache"; cache.mkdir()
    admin = cache / "admin.gpkg"
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(admin))
    _layer(ds, "units_lvl1", [("CODE", ogr.OFTInteger), ("UUID", ogr.OFTString), ("LABEL", ogr.OFTString)],
           [({"CODE": 101, "UUID": "{A}", "LABEL": "West"}, _sq(X0, Y0, 2000, 2000)),
            ({"CODE": 102, "UUID": "{B}", "LABEL": "East"}, _sq(X0 + 2000, Y0, 2000, 2000))])
    _layer(ds, "units_lvl2", [("NCODE", ogr.OFTInteger), ("UUID", ogr.OFTString), ("LABEL", ogr.OFTString), ("PCODE", ogr.OFTInteger)],
           [({"NCODE": 1, "UUID": "{n1}", "LABEL": "a", "PCODE": 101}, _sq(X0, Y0, 1000, 2000)),
            ({"NCODE": 2, "UUID": "{n2}", "LABEL": "b", "PCODE": 101}, _sq(X0 + 1000, Y0, 1000, 2000)),
            ({"NCODE": 3, "UUID": "{n3}", "LABEL": "c", "PCODE": 102}, _sq(X0 + 2000, Y0, 2000, 1000)),
            ({"NCODE": None, "UUID": "{S1}", "LABEL": "reserve", "PCODE": 102}, _sq(X0 + 2000, Y0 + 1000, 2000, 1000))])
    ds = None
    water = cache / "water.gpkg"
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(water))
    _layer(ds, "sea", [("UUID", ogr.OFTString)], [({"UUID": "{sea}"}, _sq(X0 + 3500, Y0 - 1000, 2500, 4000))])
    _layer(ds, "lakes", [("UUID", ogr.OFTString)], [({"UUID": "{lake}"}, _sq(X0 + 200, Y0 + 200, 200, 200))])
    ds = None
    # raster kafesi: alanı kapsayan, 20 m, ofset 10 m
    ct = osr.CoordinateTransformation(LAEA, UTM33)
    LAEA.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER); UTM33.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(LAEA, UTM33)
    xs, ys = zip(*[ct.TransformPoint(x, y)[:2] for x in (X0 - 500, X0 + 6500) for y in (Y0 - 1500, Y0 + 3500)])
    ox = (min(xs) // 20) * 20 + 10 - 20
    oy = (max(ys) // 20) * 20 + 10 + 20
    gt = [ox, 20.0, 0.0, oy, 0.0, -20.0]
    w, h = int((max(xs) - ox) / 20) + 2, int((oy - min(ys)) / 20) + 2
    return {"tmp": tmp_path, "cache": cache, "admin": admin, "water": water, "gt": gt, "wh": (w, h)}


def _city(world, tmp_path) -> Path:
    cfg = {
        "schema": "thermalis.analysis.heat.city-config/1", "city_id": "testville", "analysis_id": "HEAT",
        "parameter_status_legend": {"PROPOSED": "test"}, "temporal_references": [],
        "policies": {"admin_overlap_min_area_m2": {"value": 1.0, "status": "FIXED_BY_METHODOLOGY"},
                     "repair_max_relative_area_change": {"value": 1e-6, "status": "PROPOSED"},
                     "arc_linearization_step_deg": {"value": 0.25, "status": "PROPOSED"},
                     "coordinate_resolution_m_if_undeclared": {"value": 1e-3, "status": "PROPOSED"}},
        "sources": {"admin_boundaries": {"datasets": ["TV/ADMIN/LVL1", "TV/ADMIN/LVL2"]},
                    "sea_areas": {"datasets": ["TV/WATER/SEA"]}, "inland_water_bodies": {"datasets": ["TV/WATER/LAKES"]},
                    "landsat_l2sp_st": {"datasets": ["TV/RASTER/SCENES"]},
                    "modis_lst_8day": {"datasets": ["TV/ARCHIVE/FILES"]},
                    "roads": {"datasets": [], "candidate": True, "reported_by": "test", "catalog_keywords": ["ROAD"]}},
        "admin": {"districts": {"dataset_id": "TV/ADMIN/LVL1", "unit_type": "ward", "id_field": "CODE", "stable_id_field": "UUID", "name_field": "LABEL"},
                  "neighborhoods": {"dataset_id": "TV/ADMIN/LVL2", "unit_type": "block", "id_field": "NCODE", "stable_id_field": "UUID",
                                    "name_field": "LABEL", "parent_field": "PCODE", "parent_target_field": "CODE",
                                    "special_area_rule": {"when_id_null": True, "unit_type": "special_zone", "identity_field": "UUID"}},
                  "expected": {"districts": 2, "neighborhood_records": 4, "unique_non_null_ids": 3, "null_ids": 1}},
        "domain": {"sea": ["TV/WATER/SEA"], "inland_water": ["TV/WATER/LAKES"], "stable_id_field": "UUID", "domain_basis": "union of wards"},
        "crs": {"landsat_dataset": "TV/RASTER/SCENES", "raster_working_crs": "EPSG:32633",
                "expected_admin_parameters": {"ellipsoid": "GRS 1980", "method": "Lambert Azimuthal Equal Area",
                                              "parameters": {"Latitude of natural origin": 52.0, "Longitude of natural origin": 10.0,
                                                             "False easting": 4321000.0, "False northing": 3210000.0}},
                "expectations": {"admin_equivalent_to_raster_crs": False, "only_ballpark_admin_to_raster": False},
                "reference_meridian_test_latitudes": [52.0]},
        "grids": {"lattice_source": "synthetic", "lattice_band_code": "B_T", "primary": "tv_g20",
                  "nesting_checks": [["tv_g20", "tv_g100", True], ["tv_g20", "tv_g60", True], ["tv_g60", "tv_g100", False]],
                  "proposed": [{"alias": a, "role": r, "crs": "EPSG:32633", "cell": c, "status": "PROPOSED",
                                "support": {"sensor": "synthetic", "distributed_spacing_m": c, "physical_support_m": None, "evidence": "test"}}
                               for a, r, c in (("tv_g20", "work", 20.0), ("tv_g100", "stat", 100.0), ("tv_g60", "cond", 60.0))],
                  "native_references": []},
    }
    p = tmp_path / "testville.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


class FakeData:
    """``/api/data/v1`` sözleşmesinin yeterli kısmı; yetkisiz mod kısıtlı veriyi reddeder."""

    def __init__(self, world, authorized=True, fail=None, extra=False):
        self.w, self.authorized, self.fail = world, authorized, fail or set()
        wkt = LAEA.ExportToWkt()
        self.ds = {
            "TV/ADMIN/LVL1": ("TV/ADMIN", "units_lvl1", world["admin"], "RESTRICTED", wkt),
            "TV/ADMIN/LVL2": ("TV/ADMIN", "units_lvl2", world["admin"], "RESTRICTED", wkt),
            "TV/WATER/SEA": ("TV/WATER", "sea", world["water"], "PUBLIC", wkt),
            "TV/WATER/LAKES": ("TV/WATER", "lakes", world["water"], "PUBLIC", wkt),
            "TV/RASTER/SCENES": ("TV/RASTER", "SCENES", None, "PUBLIC", UTM33.ExportToWkt()),
            "TV/ARCHIVE/FILES": ("TV/ARCHIVE", "FILES", None, "UNKNOWN", None),
        }
        if extra:  # yeni, ilgisiz isteğe bağlı koleksiyonlar (envanter 10 → 13 geçişinin sentetik karşılığı)
            self.ds["TV/STATIONS/OBS"] = ("TV/STATIONS", "OBS", None, "PUBLIC", None)
            self.ds["TV/REANALYSIS/FILES"] = ("TV/REANALYSIS", "FILES", None, "PUBLIC", None)

    def _chk(self, op):
        if op in self.fail:
            raise DataAccessError("data_api_unavailable")

    def inventory(self, analysis_id):
        self._chk("inventory")
        cols = {}
        for did, (col, *_r) in self.ds.items():
            c = cols.setdefault(col, {"collection_id": col, "title": {"tr": col, "en": col}, "current_version": "2.0.0",
                                      "versions": ["1.0.0", "2.0.0"], "package_id": col + "_v2", "temporal": {},
                                      "status": {"publication": {"state": "COMMITTED"}, "integrity": {"status": "PASS"},
                                                 "quality": {"status": "QA_CONDITIONAL"}, "readiness": {"state": "NOT_DECLARED"},
                                                 "accessibility": {"state": "VERIFIED_RETRIEVABLE"},
                                                 "format_support": {"state": "FILE_ARCHIVE" if col == "TV/ARCHIVE" else "STRUCTURED"}},
                                      "components": []})
            c["components"].append({"dataset_id": did, "published": True, "dataset_version": "2.0.0", "content_id": "c" + did.replace("/", "")})
        return {"schema": "thermalis.data.analysis-inventory/1", "collections": list(cols.values()), "note": "inventory",
                "analysis": {"id": "HEAT", "parent_module": "ANALYSIS_LAB", "title": {"tr": "Kentsel Isı Analizi", "en": "Urban Heat Analysis"}}}

    def catalog_collections(self):
        return {"collections": [{"id": c} for c in ("TV/ADMIN", "TV/WATER", "TV/RASTER", "TV/ARCHIVE")]}

    def descriptor(self, did, version=None):
        self._chk("descriptor")
        col, layer, path, cls, wkt = self.ds[did]
        ext = {"minx": X0, "miny": Y0, "maxx": X0 + 4000, "maxy": Y0 + 2000}
        return {"dataset_id": did, "version": version or "2.0.0", "dataset_version": version or "2.0.0",
                "content": {"content_id": "c" + did.replace("/", "")},
                "package": {"package_id": col + "_v2", "package_version": "2.0.0", "fingerprint_sha256": "f" * 64},
                "crs": {"wkt": wkt, "name": "x"} if wkt else {"wkt": None}, "layer": {"name": layer, "published": True},
                "asset": {"format": "gpkg"}, "access": {"classification": cls}, "spatial_extent": ext,
                "temporal": {"entries": []}, "links": {}, "provenance": {}, "quality": {}}

    def access(self, did, version=None):
        cls = self.ds[did][3]
        ok = self.authorized or cls == "PUBLIC"
        return {"reader": {"driver": "GPKG"}, "conditions": {"physical_access": "available" if ok else "local_component_token_required"}}

    def qa(self, did, version=None):
        return {"findings": []}

    def collection(self, did, version=None):
        return {"items": [{"item_id": f"S{i}", "platform": "SYN"} for i in range(2)]}

    def collection_item(self, did, item, version=None):
        w, h = self.w["wh"]
        return {"assets": [{"band_code": "B_T", "sha256": "s" * 64,
                            "raster": {"geotransform": self.w["gt"], "width": w, "height": h, "crs": {"epsg": 32633}}}],
                "crs_wkt": {"x": UTM33.ExportToWkt()}}

    def materialize(self, did, version):
        self._chk("materialize")
        if not self.authorized and self.ds[did][3] != "PUBLIC":
            raise DataAccessError("physical_access_not_authorized", 403)
        return {"path": str(self.ds[did][2])}


def _run(world, tmp_path, **kw):
    city = _city(world, tmp_path)
    r = CP00Run(city_id="testville", city_config=city, source=kw.pop("source", FakeData(world)),
                unauthorized_source=FakeData(world, authorized=False), out_root=tmp_path / "out", log=lambda m: None, **kw)
    return r, r.execute()


def test_second_city_end_to_end(world, tmp_path):
    r, summary = _run(world, tmp_path)
    assert summary["implementation_acceptance"] == "TECHNICAL_PASS", summary
    d = r.final
    for name in ("project_config.json", "spatial_reference.gpkg", "grid_registry.json", "input_registry.json",
                 "data_readiness.csv", "acceptance.json", "manifest.json"):
        assert (d / name).is_file(), name
    acc = json.loads((d / "acceptance.json").read_text(encoding="utf-8"))
    res = {c["test_id"]: c["result"] for c in acc["checks"]}
    for t in ("T00.1", "T00.2", "T00.3", "T00.4", "T00.5", "SEC-01", "ADM-06", "REP-01", "REP-02", "GRD-01", "GRD-02"):
        assert res[t] == "PASS", (t, res)
    assert res["CRS-10"] == "SKIPPED"  # LAEA: merkez meridyen testi uygulanmaz
    assert acc["scientific_owner_approval"] == "PENDING_OWNER_REVIEW" and acc["permanent_cloud_publication"] == "NOT_EXECUTED"
    # şehre özgü kimlikler ve birim türleri yapılandırmadan
    ds = ogr.Open(str(d / "spatial_reference.gpkg"))
    ids = sorted(f.GetField("analytical_id") for f in ds.GetLayerByName("admin_neighborhoods"))
    assert ids == ["testville:block:NCODE:1", "testville:block:NCODE:2", "testville:block:NCODE:3", "testville:special_zone:UUID:{S1}"]
    part = json.loads((d / "evidence" / "domain_partition.json").read_text(encoding="utf-8"))
    assert part["areas_m2"]["sea"] == pytest.approx(500 * 2000, rel=1e-9)
    assert part["areas_m2"]["inland_water"] == pytest.approx(200 * 200, rel=1e-9)
    assert part["areas_m2"]["land_provisional"] == pytest.approx(8e6 - 1e6 - 4e4, rel=1e-9)
    gr = json.loads((d / "grid_registry.json").read_text(encoding="utf-8"))
    assert {g["alias"] for g in gr["grids"]} == {"tv_g20", "tv_g100", "tv_g60"}
    rows = list(csv.DictReader((d / "data_readiness.csv").open(encoding="utf-8")))
    cp04 = [x for x in rows if x["result_family"] == "CP04.modis"]
    assert cp04 and cp04[0]["requirement_readiness"] == "BLOCKED_READER_UNSUPPORTED" and cp04[0]["development_readiness"] == "BLOCKED"
    cp01 = [x for x in rows if x["result_family"] == "CP01.scene_lst" and x["input_ref"] == "source:landsat_l2sp_st"]
    assert cp01[0]["development_readiness"] == "CAN_START_METHOD_DEVELOPMENT"
    inp = json.loads((d / "input_registry.json").read_text(encoding="utf-8"))
    assert inp["source_classification"]["roads"]["classification"] == "MISSING_FROM_AUTHORITATIVE_INVENTORY"
    pins = [c["pin"] for s in inp["sources"] for c in s["components"] if "pin" in c]
    assert all(p["dataset_version"] == "2.0.0" and p["content_id"] for p in pins)
    man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert all(len(f["sha256"]) == 64 for f in man["files"]) and man["publication_id"] is None


def test_new_optional_collections_do_not_invalidate_cp00_results(world, tmp_path):
    """Envanter 10 → 13 geçişi: ilgisiz yeni koleksiyonlar CP00 geometri/grid/CRS/alan hesap kimliklerini değiştirmez."""
    _, base = _run(world, tmp_path)
    city = _city(world, tmp_path)
    cfg = json.loads(city.read_text(encoding="utf-8"))
    cfg["sources"]["met_station_observations"] = {"datasets": ["TV/STATIONS/OBS"]}
    cfg["sources"]["reanalysis_heat_indices"] = {"datasets": ["TV/REANALYSIS/FILES"]}
    city.write_text(json.dumps(cfg), encoding="utf-8")
    r = CP00Run(city_id="testville", city_config=city, source=FakeData(world, extra=True),
                unauthorized_source=FakeData(world, authorized=False), out_root=tmp_path / "out", log=lambda m: None)
    grown = r.execute()
    assert grown["computation_fingerprints"] == base["computation_fingerprints"]
    inp = json.loads((r.final / "input_registry.json").read_text(encoding="utf-8"))
    assert inp["inventory_reconciliation"]["collections"] == 6 and not inp["inventory_reconciliation"]["unmapped"]


def test_unmapped_inventory_component_is_flagged_not_silently_omitted(world, tmp_path):
    r, s = _run(world, tmp_path, source=FakeData(world, extra=True))
    acc = json.loads((r.final / "acceptance.json").read_text(encoding="utf-8"))
    cat03 = next(c for c in acc["checks"] if c["test_id"] == "CAT-03")
    assert cat03["result"] == "FAIL" and s["implementation_acceptance"] == "TECHNICAL_FAIL"
    assert {u["dataset_id"] for u in cat03["actual"]["unmapped"]} == {"TV/STATIONS/OBS", "TV/REANALYSIS/FILES"}


def test_historical_run_preserved_and_restrictions_propagate(world, tmp_path):
    from thermalis.analysis.heat.contracts import sha256_file
    r1, _ = _run(world, tmp_path)
    before = {p.relative_to(r1.final).as_posix(): sha256_file(p) for p in r1.final.rglob("*") if p.is_file()}
    _run(world, tmp_path)
    after = {p.relative_to(r1.final).as_posix(): sha256_file(p) for p in r1.final.rglob("*") if p.is_file()}
    assert before == after  # önceki yürütme değişmedi
    man = json.loads((r1.final / "manifest.json").read_text(encoding="utf-8"))
    assert all(sha256_file(r1.final / f["path"]) == f["sha256"] for f in man["files"])
    recs = {x["identity"]["subtask_id"]: x for x in json.loads((r1.final / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]}
    assert recs["admin_units"]["derived_access"]["classification"] == "RESTRICTED"
    assert recs["admin_units"]["derived_access"]["redistribution"] == "not_permitted"
    assert recs["domain"]["derived_access"]["classification"] == "RESTRICTED"  # PUBLIC su + RESTRICTED sınır → RESTRICTED
    assert all(x["approval_status"] == "PENDING_OWNER_REVIEW" and x["publication_status"] == "NOT_PUBLISHED" for x in recs.values())
    acc = json.loads((r1.final / "acceptance.json").read_text(encoding="utf-8"))
    assert acc["implementation_acceptance"] == "TECHNICAL_PASS" and acc["scientific_owner_approval"] == "PENDING_OWNER_REVIEW"
    chk = {c["test_id"]: c for c in acc["checks"]}
    assert chk["GATE-01"]["result"] == "PASS" and chk["DOM-02"]["result"] == "PASS"  # karar kaydı olmayan şehir: kapılar yine zorlanır
    assert acc["owner_decisions"]["decisions"] == {} and "Q3_configuration" in acc["quality_gates"]
    hand = json.loads((r1.final / "evidence" / "data_handoff.json").read_text(encoding="utf-8"))
    counts = [g["blocked_count"] for g in hand["source_gaps_prioritized"]]
    assert counts == sorted(counts, reverse=True)


def test_derived_access_most_restrictive():
    from thermalis.analysis.heat.cp00 import derived_access
    assert derived_access({"a": "PUBLIC", "b": "PUBLIC"})["redistribution"] == "per_source_license"
    assert derived_access({"a": "PUBLIC", "b": "UNKNOWN"})["classification"] == "UNKNOWN"
    assert derived_access({"a": "UNKNOWN", "b": "RESTRICTED"})["classification"] == "RESTRICTED"
    assert derived_access({})["classification"] == "NO_SOURCE_DATA"


def test_result_identities_carry_source_pins(world, tmp_path):
    r, _ = _run(world, tmp_path)
    recs = {x["identity"]["subtask_id"]: x for x in json.loads((r.final / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]}
    crs_inputs = {p["dataset_id"] for p in recs["crs_registry"]["inputs"]}
    assert {"TV/ADMIN/LVL1", "TV/ADMIN/LVL2", "TV/WATER/SEA", "TV/RASTER/SCENES"} <= crs_inputs
    assert "TV/RASTER/SCENES" in {p["dataset_id"] for p in recs["grids"]["inputs"]}
    assert all(x["scientific_status"] == "PASS_WITH_LIMITATIONS" for x in recs.values())


def test_component_dataset_version_is_pinned_not_package_version(world, tmp_path):
    class NewPackage(FakeData):
        def inventory(self, analysis_id):
            inv = super().inventory(analysis_id)
            for c in inv["collections"]:
                c["current_version"] = "3.0.0"  # yeni paket; bileşenler 2.0.0'da değişmeden kaldı
            return inv
    r, s = _run(world, tmp_path, source=NewPackage(world))
    assert s["implementation_acceptance"] == "TECHNICAL_PASS"
    assert {p.dataset_version for p in r.pins.values()} == {"2.0.0"}


def test_each_read_rematerializes_source(world, tmp_path):
    class Counting(FakeData):
        calls: dict = {}

        def materialize(self, did, version):
            Counting.calls[did] = Counting.calls.get(did, 0) + 1
            return super().materialize(did, version)
    _run(world, tmp_path, source=Counting(world))
    assert Counting.calls["TV/ADMIN/LVL1"] >= 3 and Counting.calls["TV/ADMIN/LVL2"] >= 3  # okuma + iki özet


def test_primary_grid_must_equal_source_lattice_and_failure_propagates_to_records(world, tmp_path):
    city = _city(world, tmp_path)
    cfg = json.loads(city.read_text(encoding="utf-8"))
    for g in cfg["grids"]["proposed"]:
        if g["alias"] == "tv_g20":
            g["cell"] = 40.0  # kafes 20 m; "doğal" iddiası yanlış olur
    cfg["grids"]["nesting_checks"] = []
    city.write_text(json.dumps(cfg), encoding="utf-8")
    r = CP00Run(city_id="testville", city_config=city, source=FakeData(world), unauthorized_source=FakeData(world, authorized=False),
                out_root=tmp_path / "out", log=lambda m: None)
    s = r.execute()
    acc = json.loads((r.final / "acceptance.json").read_text(encoding="utf-8"))
    assert {c["test_id"]: c["result"] for c in acc["checks"]}["GRD-05"] == "FAIL"
    assert s["implementation_acceptance"] == "TECHNICAL_FAIL"
    recs = json.loads((r.final / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]
    assert {x["scientific_status"] for x in recs} == {"FAILED_QA"}


def test_rejected_repair_stops_before_scientific_use(world, tmp_path, monkeypatch):
    from thermalis.analysis.heat import geometry as geo
    real = geo.repair_invalid

    def reject(features, max_rel, *args):
        out = real(features, max_rel, *args)
        return out + [{"fid": 1, "analytical_id": "x", "relative_area_change": 0.5, "accepted": False}]
    monkeypatch.setattr(geo, "repair_invalid", reject)
    with pytest.raises(CP00Error, match="geometry_repair_rejected"):
        _run(world, tmp_path)
    idx = json.loads((tmp_path / "out" / "runs_index.json").read_text(encoding="utf-8"))
    assert idx["runs"][-1]["error"] == "geometry_repair_rejected" and "relative_area_change" in idx["runs"][-1]["detail"]


def test_district_without_identity_rejected_before_outputs(world, tmp_path):
    ds = ogr.Open(str(world["admin"]), 1)
    lyr = ds.GetLayerByName("units_lvl1")
    f = lyr.GetFeature(1); f.SetFieldNull("CODE"); lyr.SetFeature(f)
    ds = None
    with pytest.raises(CP00Error, match="district_without_identity"):
        _run(world, tmp_path)
    assert not [p for p in (tmp_path / "out").iterdir() if p.is_dir()]


def test_repeated_run_is_controlled_and_deterministic(world, tmp_path):
    _, s1 = _run(world, tmp_path)
    r2, s2 = _run(world, tmp_path)
    assert s1["computation_fingerprints"] == s2["computation_fingerprints"]
    idx = json.loads((tmp_path / "out" / "runs_index.json").read_text(encoding="utf-8"))
    assert [x["state"] for x in idx["runs"]] == ["completed", "completed"]
    assert idx["runs"][1]["same_computation_as"] == s1["run_id"]
    assert s1["run_id"] != s2["run_id"]


def test_interrupted_run_leaves_no_accepted_result_and_keeps_cache(world, tmp_path, monkeypatch):
    def boom(self):
        raise RuntimeError("simulated interruption")
    monkeypatch.setattr(CP00Run, "stage_grids", boom)
    with pytest.raises(RuntimeError):
        _run(world, tmp_path)
    out = tmp_path / "out"
    assert not [p for p in out.iterdir() if p.is_dir()]  # ne kabul edilmiş ne de yarım klasör
    idx = json.loads((out / "runs_index.json").read_text(encoding="utf-8"))
    assert idx["runs"][-1]["state"] == "failed"
    assert world["admin"].is_file() and world["water"].is_file()  # önbellekteki kaynak kopyalara dokunulmadı


@pytest.mark.parametrize("op", ["inventory", "materialize", "descriptor"])
def test_unavailable_catalog_or_source_is_controlled_failure(world, tmp_path, op):
    with pytest.raises((DataAccessError, CP00Error)):
        _run(world, tmp_path, source=FakeData(world, fail={op}))
    assert not [p for p in (tmp_path / "out").iterdir() if p.is_dir()]


def test_unknown_coordinate_resolution_is_refused_not_invented(world, tmp_path):
    city = _city(world, tmp_path)
    cfg = json.loads(city.read_text(encoding="utf-8"))
    del cfg["policies"]["coordinate_resolution_m_if_undeclared"]
    city.write_text(json.dumps(cfg), encoding="utf-8")
    r = CP00Run(city_id="testville", city_config=city, source=FakeData(world), out_root=tmp_path / "out", log=lambda m: None)
    with pytest.raises(CP00Error, match="coordinate_resolution_unknown"):
        r.execute()


def test_invalid_city_config_rejected(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"city_id": "bad"}), encoding="utf-8")
    with pytest.raises(CP00Error):
        load_city("bad", bad)
    with pytest.raises(CP00Error):
        load_city("no_such_city")


def test_release_pinning_no_silent_substitution(world):
    src = FakeData(world)
    desc, pin = resolve_pinned(src, "TV/ADMIN/LVL1", "2.0.0")
    assert pin.dataset_version == "2.0.0" and pin.content_id

    class Moved(FakeData):
        def descriptor(self, did, version=None):
            d = super().descriptor(did, None)
            d["version"] = d["dataset_version"] = "3.0.0"  # katalog güncel sürüme ilerledi
            return d
    with pytest.raises(DataAccessError, match="pinned_version_mismatch"):
        resolve_pinned(Moved(world), "TV/ADMIN/LVL1", "2.0.0")
    with pytest.raises(DataAccessError, match="missing_content_fingerprint"):
        pin_from_descriptor({**desc, "content": {}})


def test_http_client_is_local_only_and_token_never_in_errors():
    for bad in ("https://example.org", "http://localhost.attacker.example", "http://127.0.0.1.evil.test:8765",
                "http://user:pw@127.0.0.1:8765", "https://127.0.0.1:8765", "http://127.0.0.1:8765/api?x=1",
                "http://localhost@evil.test", "http://127.0.0.1:notaport"):
        with pytest.raises(DataAccessError, match="non_local_data_api"):
            HttpDataSource(bad, token="secret")
    for ok in ("http://127.0.0.1:8765", "http://localhost:8765/", "http://[::1]:8765"):
        HttpDataSource(ok, token="secret").close()
    src = HttpDataSource("http://127.0.0.1:9", token="secret-token-value", timeout=0.5)
    with pytest.raises(DataAccessError) as ei:
        src.inventory("HEAT")
    assert ei.value.code == "data_api_unavailable" and "secret-token-value" not in repr(ei.value.__dict__)
    src.close()


def test_shared_code_has_no_city_specific_tokens():
    root = Path(__file__).resolve().parents[1] / "src" / "thermalis" / "analysis" / "heat"
    bad = ("HD01", "HD02", "HD04", "HD10", "KIMLIKNO", "GLOBALID", "EPSG:32635", "ITRF", "TM30")
    for p in root.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        hits = [b for b in bad if b in text]
        assert not hits, (p.name, hits)
