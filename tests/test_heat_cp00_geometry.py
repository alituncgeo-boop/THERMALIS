"""CP00 — idari geometri QA ve kara/su bölümlemesi testleri (elle hesaplanabilir kareler)."""

from __future__ import annotations

import math

import pytest
from osgeo import ogr, osr

from thermalis.analysis.heat import geometry as G
from thermalis.analysis.heat.contracts import sha256_file
from thermalis.analysis.heat.numerics import AreaErrorBudget


def sq(x0, y0, s):
    return G.polygon([(x0, y0), (x0 + s, y0), (x0 + s, y0 + s), (x0, y0 + s)])


def F(fid, geom, **attrs):
    f = G.Feature(fid=fid, attrs=attrs, geom=geom)
    f.analytical_id = f"t:unit:ID:{attrs.get('ID')}" if attrs.get("ID") is not None else None
    return f


BUDGET = AreaErrorBudget(coordinate_resolution_m=1e-4, perimeter_total_m=1000.0, area_total_m2=1e6)


def test_null_empty_invalid_multipart_holes_duplicates():
    bowtie = ogr.CreateGeometryFromWkt("POLYGON((0 0,10 10,10 0,0 10,0 0))")
    multi = ogr.CreateGeometryFromWkt("MULTIPOLYGON(((0 0,1 0,1 1,0 1,0 0)),((5 5,6 5,6 6,5 6,5 5)))")
    holed = G.polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(2, 2), (4, 2), (4, 4), (2, 4)]])
    feats = [F(1, None, ID=1, GID="a"), F(2, ogr.Geometry(ogr.wkbPolygon), ID=2, GID="b"), F(3, bowtie, ID=3, GID="c"),
             F(4, multi, ID=4, GID="d"), F(5, holed, ID=4, GID="e"), F(6, sq(20, 20, 5), ID=None, GID="f"),
             F(7, sq(20, 20, 5), ID=7, GID="f")]
    qa = G.layer_qa(feats, id_field="ID", stable_id_field="GID")
    assert qa["null_geometries"] == 1 and qa["empty_geometries"] == 1
    assert qa["invalid_geometries"] == [3]
    assert qa["multipart_features"] == 1 and qa["features_with_holes"] == 1 and qa["total_holes"] == 1
    assert qa["duplicate_ids"] == [4] and qa["null_ids"] == 1 and qa["duplicate_stable_ids"] == ["f"]
    assert qa["duplicate_geometries"] == [[6, 7]]
    per = {r["fid"]: r for r in qa["per_feature"]}
    assert per[5]["area_m2"] == pytest.approx(100 - 4)


def test_repair_only_on_working_copy_and_area_checked():
    # sıfır genişlikli "diken" içeren halka: geçersiz ama alanı tanımlı (100 m²); MakeValid alanı korur
    spike = ogr.CreateGeometryFromWkt("POLYGON((0 0,10 0,10 10,5 10,5 5,5 10,0 10,0 0))")
    assert not spike.IsValid() and spike.GetArea() == pytest.approx(100.0)
    f = F(1, spike, ID=1)
    original_wkt = spike.ExportToWkt()
    log = G.repair_invalid([f], max_rel_area_change=1e-6)
    assert log[0]["accepted"] and log[0]["valid_after"] and f.geom.IsValid() and f.repaired
    assert f.geom.GetArea() == pytest.approx(100.0) and log[0]["relative_area_change"] <= 1e-6
    assert spike.ExportToWkt() == original_wkt  # kaynak nesne değişmedi (çalışma kopyası)


def test_repair_with_undefined_area_change_is_rejected():
    # "kelebek": OGR işaretli alanı 0 (iki lob birbirini götürür) → göreli alan değişimi tanımsız → onarım REDDEDİLİR,
    # geometri geçersiz olarak işaretli kalır, kayıt silinmez
    g = F(2, ogr.CreateGeometryFromWkt("POLYGON((0 0,10 10,10 0,0 10,0 0))"), ID=2)
    log = G.repair_invalid([g], max_rel_area_change=1.0)
    assert log[0]["accepted"] is False and not g.repaired and "repair_rejected" in g.notes
    assert log[0]["area_before_m2"] == 0.0 and log[0]["relative_area_change"] == float("inf")


def test_closed_linestring_intersection_has_zero_area():
    # GEOS kesişimi kapalı LINESTRING dönebilir; OGR GetArea() bunun için çevrelenen alanı verir (tuzak)
    land = G.polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[[(10, 10), (40, 10), (40, 30), (10, 30)]])
    lake = G.polygon([(10, 10), (40, 10), (40, 30), (10, 30)])
    inter = land.Intersection(lake)
    assert inter.GetGeometryName() == "LINESTRING" and inter.GetArea() > 0  # OGR davranışı
    assert G.area(inter) == 0.0
    ov = G.pairwise_overlaps([F(1, land, ID=1), F(2, lake, ID=2)], 1.0)
    assert ov == []  # yalnız sınırda değme örtüşme sayılmaz


def test_overlaps_counting_convention_strictly_greater():
    a, b = F(1, sq(0, 0, 10), ID=1), F(2, sq(9, 0, 10), ID=2)        # 1×10 = 10 m² örtüşme
    c = F(3, sq(0, 9.9, 10), ID=3)                                   # a ile 10×0.1 = 1 m² (sayılmaz: > 1 değil)
    d = F(4, sq(100, 100, 5), ID=4)
    ov = G.pairwise_overlaps([a, b, c, d], 1.0)
    pairs = {(o["fid_a"], o["fid_b"]): o["area_m2"] for o in ov}
    assert pairs[(1, 2)] == pytest.approx(10.0)
    assert (1, 3) not in pairs           # tam 1 m²: "> 1 m²" kuralına göre sayılmaz
    assert (2, 3) not in pairs           # 1 × 0.1 = 0.1 m²
    assert (1, 4) not in pairs and len(pairs) == 1


def test_outside_parent_and_unresolved_parent():
    parent = F(10, sq(0, 0, 100), ID=10)
    inside = F(1, sq(10, 10, 10), ID=1, P=10)
    outside = F(2, sq(95, 0, 10), ID=2, P=10)      # 5×10 = 50 m² dışarıda
    orphan = F(3, sq(10, 10, 5), ID=3, P=99)
    r = G.outside_parent([inside, outside, orphan], {10: parent}, "P", 1.0)
    assert [o["fid"] for o in r["outside_parent"]] == [2]
    assert r["outside_parent"][0]["outside_area_m2"] == pytest.approx(50.0)
    assert r["unresolved_parent"][0]["parent_key"] == 99  # sessizce atanmadı


def test_union_without_double_counting():
    u = G.union_all([sq(0, 0, 10), sq(5, 0, 10)])
    assert u.GetArea() == pytest.approx(150.0)  # toplam 200 değil


def _partition(domain, sea, water):
    return G.partition_domain(domain, sea, water, BUDGET)


def test_partition_fully_land_and_fully_water():
    d = sq(0, 0, 100)
    land = _partition(d, [], [])
    assert land["areas_m2"]["land_provisional"] == pytest.approx(10000) and land["conserved"]
    assert land["verified_land_area_m2"] is None
    water = _partition(d, [sq(-10, -10, 200)], [])
    assert water["areas_m2"]["sea"] == pytest.approx(10000) and water["areas_m2"]["land_provisional"] == pytest.approx(0)
    assert water["conserved"]


def test_partition_land_sea_inland_and_overlapping_water_sources():
    d = sq(0, 0, 100)
    sea = [sq(80, 0, 40)]                      # domain ∩ = 20×40 = 800
    water = [sq(10, 10, 20), sq(20, 10, 20),   # birbiriyle örtüşen iki göl: union 30×20 = 600 (çift sayılmaz)
             sq(90, 30, 5)]                    # denizle çakışan su: 5×5 = 25 → unresolved
    p = _partition(d, sea, water)
    a = p["areas_m2"]
    assert a["unresolved"] == pytest.approx(25)
    assert a["sea"] == pytest.approx(800 - 25)
    assert a["inland_water"] == pytest.approx(600)
    assert a["land_provisional"] == pytest.approx(10000 - 800 - 600)
    assert p["conserved"] and abs(p["residual_m2"]) < 1e-6 and p["max_pairwise_overlap_m2"] < 1e-6


def test_incomplete_water_inventory_leaves_land_provisional_not_verified():
    p = _partition(sq(0, 0, 100), [], [sq(10, 10, 10)])
    assert p["verified_land_area_m2"] is None and "NOT verified" in p["land_semantics"]


def test_zero_area_intersection_and_conservation_detects_violation():
    d = sq(0, 0, 100)
    p = _partition(d, [sq(100, 0, 50)], [])     # yalnız kenarda temas: sıfır alan
    assert p["areas_m2"]["sea"] == pytest.approx(0) and p["conserved"]
    tiny = AreaErrorBudget(coordinate_resolution_m=0.0, perimeter_total_m=0.0, area_total_m2=0.0, rel_float=0.0)
    p2 = G.partition_domain(d, [sq(50, 0, 10)], [], tiny)
    assert p2["tolerance"]["tolerance_m2"] == 0.0 and set(p2["areas_m2"]) == set(G.CATEGORIES)
    assert abs(p2["residual_m2"]) <= 1e-6 and p2["areas_m2"]["sea"] == pytest.approx(100.0)
    # korunum ihlali gizlenmez: kategorilerden biri bozulursa bildirilir
    broken = dict(p2["areas_m2"]); broken["land_provisional"] += 5.0
    assert abs(p2["domain_area_m2"] - sum(broken.values())) > tiny.tolerance_m2


def test_coastal_mixed_cell_fractions():
    d = sq(0, 0, 100)
    p = _partition(d, [sq(50, -50, 200)], [])
    cell = sq(40, 0, 30)                         # 10 m kara + 20 m deniz (domain içinde)
    fr = G.cell_fractions(cell, d, p["_geoms"])
    assert fr["land_provisional"] == pytest.approx(1 / 3) and fr["sea"] == pytest.approx(2 / 3)
    assert fr["outside_domain"] == pytest.approx(0)
    edge = sq(90, 0, 30)                         # 10 m domain içi deniz + 20 m domain dışı
    fr2 = G.cell_fractions(edge, d, p["_geoms"])
    assert fr2["sea"] == pytest.approx(1 / 3) and fr2["outside_domain"] == pytest.approx(2 / 3)
    assert sum(fr2.values()) == pytest.approx(1.0)


def test_source_file_immutable_through_read_and_qa(tmp_path):
    path = tmp_path / "src.gpkg"
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    srs = osr.SpatialReference(); srs.ImportFromEPSG(32635)
    lyr = ds.CreateLayer("units", srs, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn("ID", ogr.OFTInteger))
    for i, g in enumerate([sq(0, 0, 10), ogr.CreateGeometryFromWkt("POLYGON((0 0,10 10,10 0,0 10,0 0))")]):
        f = ogr.Feature(lyr.GetLayerDefn()); f.SetField("ID", i); f.SetGeometry(g); lyr.CreateFeature(f)
    ds = None
    before = sha256_file(path)
    feats, wkt = G.read_features(path, "units", ["ID"])
    G.layer_qa(feats, id_field="ID", stable_id_field=None)
    G.repair_invalid(feats, 1.0)
    assert sha256_file(path) == before
    assert ("32635" in wkt) or ("UTM zone 35N" in wkt)
    with pytest.raises(G.GeometryError):
        G.read_features(path, "units", ["MISSING_FIELD"])


def test_write_gpkg_skips_empty_layers_and_refuses_overwrite(tmp_path):
    srs = osr.SpatialReference(); srs.ImportFromEPSG(32635)
    out = tmp_path / "o.gpkg"
    G.write_gpkg(out, {"a": ([{"id": "x", "geometry": sq(0, 0, 1)}], srs), "empty": ([], srs)})
    ds = ogr.Open(str(out))
    assert ds.GetLayerCount() == 1 and ds.GetLayerByName("empty") is None
    ds = None
    with pytest.raises(G.GeometryError):
        G.write_gpkg(out, {"a": ([{"id": "x", "geometry": sq(0, 0, 1)}], srs)})


def test_arc_radius_and_chord_deviation_known_circle():
    arc = ogr.CreateGeometryFromWkt("CURVEPOLYGON(CIRCULARSTRING(100 0,0 100,-100 0,0 -100,100 0))")
    radii = G.arc_radii(arc)
    assert radii and all(r == pytest.approx(100.0, rel=1e-12) for r in radii)
    # sagitta R(1-cos(θ/2)); 0.25° → 100·(1−cos(0.125°)) ≈ 2.38e-4 m
    assert G.chord_deviation_m(100.0, 0.25) == pytest.approx(100 * (1 - math.cos(math.radians(0.125))))
    assert G.chord_deviation_m(100.0, 0.125) < G.chord_deviation_m(100.0, 0.25)


def test_water_relationship_holes_and_beyond_boundary():
    from thermalis.analysis.heat.cp00 import CP00Run
    domain = G.polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[[(10, 10), (30, 10), (30, 30), (10, 30)]])
    lake_hole = F(1, sq(10, 10, 20), ADI="hole_lake")          # idari delik: 400 m²
    lake_out = F(2, sq(90, 50, 20), ADI="edge_lake")           # 10×20 içeride, 10×20 dış sınırın ötesinde
    rel = CP00Run._water_relationship(domain, [lake_hole, lake_out], "ADI")
    rows = {r["name"]: r for r in rel["water_bodies"]}
    assert rows["hole_lake"]["in_union_holes_m2"] == pytest.approx(400) and rows["hole_lake"]["inside_domain_m2"] == pytest.approx(0)
    assert rows["edge_lake"]["inside_domain_m2"] == pytest.approx(200) and rows["edge_lake"]["beyond_outer_boundary_m2"] == pytest.approx(200)
    assert all(abs(r["residual_m2"]) < 1e-6 for r in rel["water_bodies"]) and rel["union_holes"] == 1


def test_water_relationship_separates_gross_duplicate_and_unique_area():
    from thermalis.analysis.heat.cp00 import CP00Run
    domain = G.polygon([(0, 0), (100, 0), (100, 100), (0, 100)], holes=[[(10, 10), (30, 10), (30, 30), (10, 30)]])
    hole = F(1, sq(10, 10, 20), ADI="hole_lake")                # 400 m² delikte
    edge = F(2, sq(90, 50, 20), ADI="edge_lake")                # 200 içeride + 200 sınır ötesinde
    edge_dup = F(3, sq(90, 50, 20), ADI="edge_lake")            # birebir yinelenen poligon
    rel = CP00Run._water_relationship(domain, [hole, edge, edge_dup], "ADI")
    g, u, d = rel["gross_polygon_totals_m2"], rel["unique_union_totals_m2"], rel["duplicate_overlap_m2"]
    assert g["area"] == pytest.approx(1200) and u["area"] == pytest.approx(800) and d["area"] == pytest.approx(400)
    assert (u["inside_domain"], u["in_union_holes"], u["beyond_outer_boundary"]) == pytest.approx((200, 400, 200))
    assert (d["inside_domain"], d["in_union_holes"], d["beyond_outer_boundary"]) == pytest.approx((200, 0, 200))
    # yalnız tekil kategoriler eşleme alanını bölüntüler; brüt kategoriler birleşimi aşar
    assert u["inside_domain"] + u["in_union_holes"] + u["beyond_outer_boundary"] == pytest.approx(u["area"])
    assert g["inside_domain"] + g["in_union_holes"] + g["beyond_outer_boundary"] > u["area"]
    assert rel["pairwise_overlap_sum_m2"] == pytest.approx(d["area"])


def test_repair_threshold_is_per_feature_quantization_bound():
    spike = ogr.CreateGeometryFromWkt("POLYGON((0 0,10 0,10 10,5 10,5 5,5 10,0 10,0 0))")
    f = F(1, spike, ID=1)
    log = G.repair_invalid([f], max_rel_area_change=1e-6, coordinate_resolution_m=1e-4)
    expected = spike.Boundary().Length() * 1e-4 / 100.0  # P·δ/A > 1e-6 için eşik nicemleme sınırıdır
    assert log[0]["threshold_relative_area_change"] == pytest.approx(max(1e-6, expected)) and log[0]["accepted"]
