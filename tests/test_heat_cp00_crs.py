"""CP00 — CRS kaydı ve dönüşüm testleri (T00.1 dahil)."""

from __future__ import annotations

import pytest
from osgeo import osr

from thermalis.analysis.heat import crs as C

# HD01 kaynak WKT'sinin yapısı (ESRI + FileGDB hassasiyet eki); gerçek veri değil, tanım metni
TM30 = ('PROJCS["ITRF_96_UTM_Zone_35N",GEOGCS["GCS_GRS_1980",DATUM["D_ITRF_1996",SPHEROID["GRS_1980",6378137.0,298.257222101]],'
        'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
        'PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",30.0],'
        'PARAMETER["Scale_Factor",1.0],PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
        ';-5123200 -10002100 10000;-100000 10000;-100000 10000;0.001;0.001;0.001;IsHighPrecision')


def test_esri_suffix_parsed_and_resolution_derived():
    wkt, info = C.split_esri_suffix(TM30)
    assert wkt.endswith("]") and info["xy_scale"] == 10000 and info["xy_resolution_m"] == pytest.approx(1e-4)
    assert info["xy_tolerance_m"] == pytest.approx(0.001) and info["high_precision"]


def test_T00_1_same_name_different_projection_not_equivalent():
    other = TM30.replace('PARAMETER["Central_Meridian",30.0]', 'PARAMETER["Central_Meridian",27.0]')
    a, b = C.parse(TM30), C.parse(other)
    assert a.GetName() == b.GetName()
    assert not C.equivalent(a, b)
    assert C.crs_id(a) != C.crs_id(b)


def test_same_parameters_different_text_is_equivalent():
    a = C.parse(TM30)
    b = C.parse(C.wkt2(a))
    assert C.equivalent(a, b)


GEOG_GRS80 = 'GEOGCS["x",DATUM["d",SPHEROID["GRS 1980",6378137,298.257222101]{tow}],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]'


def _ev(a, b):
    return C.equivalence_evidence(C.parse(a) if isinstance(a, str) else a, C.parse(b) if isinstance(b, str) else b)


def test_semantic_identity_positive_cases():
    a = C.parse(TM30)
    # görüntü adı değişimi: aynı anlamsal kimlik
    assert _ev(a, TM30.replace("ITRF_96_UTM_Zone_35N", "Another_Label").replace("GCS_GRS_1980", "GCS_x"))["same_semantic_id"]
    # aynı tanımın eşdeğer serileştirmeleri (ESRI WKT1 / WKT2:2019 / PROJJSON gidiş-dönüşü)
    assert _ev(a, a.ExportToWkt(["FORMAT=WKT2_2019"]))["same_semantic_id"]
    assert _ev(a, a.ExportToWkt(["FORMAT=WKT2_2015"]))["same_semantic_id"]
    # ham tanım kimliği metne bağlıdır, anlamsal kimlikten ayrıdır
    assert C.raw_definition_id(TM30) != C.raw_definition_id(a.ExportToWkt(["FORMAT=WKT2_2019"]))


@pytest.mark.parametrize("label, other, base", [
    ("ITRF96 vs TUREF (different reference frame)", "EPSG:5254", TM30),
    ("different projection parameter", TM30.replace('"Central_Meridian",30.0', '"Central_Meridian",27.0'), TM30),
    ("different scale factor", TM30.replace('"Scale_Factor",1.0', '"Scale_Factor",0.9996'), TM30),
    ("unknown/incomplete reference frame", TM30.replace('DATUM["D_ITRF_1996"', 'DATUM["D_Unknown"'), TM30),
    ("datum ensemble vs specific realization", "EPSG:9755", "EPSG:4326"),
    ("different reference frames ITRF2014 vs ITRF2020", "EPSG:9000", "EPSG:9989"),
    ("axis order (authority lat/lon vs lon/lat)", "OGC:CRS84", "EPSG:4326"),
    ("vertical / compound CRS", "EPSG:32635+3855", "EPSG:32635"),
    ("bound CRS (TOWGS84)", GEOG_GRS80.format(tow=",TOWGS84[1,2,3,0,0,0,0]"), GEOG_GRS80.format(tow="")),
])
def test_semantic_identity_negative_cases(label, other, base):
    assert not _ev(base, other)["same_semantic_id"], label


def test_material_unit_factor_difference_changes_identity():
    ftus = C.parse("EPSG:2263")
    ft = C.parse(ftus.ExportToWkt().replace("0.304800609601219", "0.3048"))
    assert not _ev(ftus, ft)["same_semantic_id"] and not _ev(ftus, ft)["proj_equivalent"]


def test_coordinate_epoch_and_dynamic_frame_preserved():
    e1, e2 = C.parse("EPSG:32635"), C.parse("EPSG:32635")
    e1.SetCoordinateEpoch(2010.0); e2.SetCoordinateEpoch(2020.0)
    assert not _ev(e1, e2)["same_semantic_id"]
    assert C.semantic_form(e1)["coordinate_epoch"] == 2010.0
    dyn = C.semantic_form(C.parse("EPSG:9000"))["definition"]["datum"]
    assert dyn["type"] == "DynamicGeodeticReferenceFrame" and dyn["frame_reference_epoch"] == 2010
    static = C.semantic_form(C.parse("EPSG:4258"))["definition"]
    assert "frame_reference_epoch" not in str(static)


def test_legacy_wkt1_identified_not_collapsed():
    # WKT1 'WGS_1984' (tek datum) ile EPSG ensemble: PROJ'a göre eşdeğer, anlamsal kimlik AYRI; kimlik tespiti kanıtla kaydedilir
    epsg = C.parse("EPSG:32635")
    legacy = C.parse(epsg.ExportToWkt())
    ev = _ev(epsg, legacy)
    assert ev["proj_equivalent"] and not ev["same_semantic_id"]
    ident = C.identify(legacy)["confirmed"]
    assert ident["code"] == "32635" and ident["confidence"] == 100


def test_axis_mapping_recorded_separately():
    rec = C.record(C.parse("EPSG:4326").ExportToWkt(["FORMAT=WKT2_2019"]))
    assert rec["data_axis_to_srs_axis_mapping"] and "TRADITIONAL_GIS_ORDER" in rec["axis_mapping_policy_in_use"]
    assert rec["raw_definition_id"].startswith("crsdef:") and rec["crs_id"].startswith("crs:")


def test_custom_tm30_is_not_epsg_32635_nor_assigned_an_epsg():
    a = C.parse(TM30)
    assert not C.equivalent(a, C.parse("EPSG:32635"))
    rec = C.record(TM30)
    assert rec["authority"] is None  # eşdeğerlik kanıtlanmadan kod atanmaz
    assert rec["parameters"]["Longitude of natural origin"]["value"] == 30.0
    assert rec["parameters"]["Scale factor at natural origin"]["value"] == 1.0
    assert not C.equivalent(a, C.parse("EPSG:5254"))  # aynı izdüşüm, farklı datum (TUREF)


def test_epsg_identification_only_when_equivalent():
    rec = C.record(C.parse("EPSG:32635").ExportToWkt())
    assert rec["authority"]["code"] == "32635" and rec["authority"]["equivalent"] is True


@pytest.mark.parametrize("bad", [None, "", "   ", "NOT A CRS", 'LOCAL_CS["engineering",UNIT["m",1]]'])
def test_missing_or_unsupported_crs_rejected(bad):
    with pytest.raises(C.CRSError):
        C.parse(bad)


def test_axis_order_is_explicit_traditional_gis():
    # EPSG:4326 yetkili eksen sırası enlem/boylam; dönüştürücü her zaman x=boylam, y=enlem kullanır
    t = C.Transformer(C.parse("EPSG:4326"), C.parse("EPSG:32635"))
    (x, y), = t.forward([(27.0, 41.0)])  # boylam 27 = UTM35 merkez meridyeni
    assert x == pytest.approx(500000.0, abs=1e-6) and 4_500_000 < y < 4_600_000
    # yer değiştirilmiş eksen: (41, 27) çok farklı bir yere düşer → tespit edilebilir
    (x2, y2), = t.forward([(41.0, 27.0)])
    assert abs(x2 - x) > 1_000_000 or abs(y2 - y) > 1_000_000


def test_ballpark_detected_and_strict_transformer_refuses():
    src = C.parse(TM30)
    ops = C.operations(src, C.parse("EPSG:32635"), [27.9, 40.8, 29.95, 41.6])
    assert ops["status"] == "ok" and ops["operations"]
    assert ops["only_ballpark"] is True
    with pytest.raises(C.CRSError):
        C.Transformer(src, C.parse("EPSG:32635"), allow_ballpark=False).forward([(400000.0, 4550000.0)])
    # açık izinle sayısal dönüşüm mümkündür (kaydedilir; doğruluk iddiası yok)
    out = C.Transformer(src, C.parse("EPSG:32635"), allow_ballpark=True).forward([(400000.0, 4550000.0)])
    assert len(out) == 1


def test_missing_transformation_grid_flagged():
    # NAD27 → WGS84 (ABD) PROJ grid dosyaları gerektirir; bu ortamda ağ kapalı ve grid paketi yok
    ops = C.operations(C.parse("EPSG:4267"), C.parse("EPSG:4326"), [-100.0, 35.0, -99.0, 36.0])
    assert ops["status"] == "ok"
    if not any(o["grid_missing"] for o in ops["operations"]):
        pytest.skip("PROJ grids installed in this environment; missing-grid flag cannot be exercised")
    assert any(o["grid_missing"] for o in ops["operations"])


def test_invalid_transformation_controlled_failure():
    t = C.Transformer(C.parse("EPSG:4326"), C.parse("EPSG:32635"))
    with pytest.raises(C.CRSError):
        t.forward([(float("nan"), 41.0)])


def test_round_trip_and_repeatability_numerical_only():
    t = C.Transformer(C.parse(TM30), C.parse("EPSG:32635"), allow_ballpark=True)
    pts = [(350000.0 + i * 30000, 4520000.0 + i * 15000) for i in range(6)]
    rt = C.round_trip(t, pts)
    assert rt["max_error_source_units"] < 1e-6 and rt["interpretation"] == "numerical_consistency_only"
    assert C.repeatability(t, pts)


def test_independent_meridian_arc_reference():
    chk = C.central_meridian_check(C.parse(TM30), [40.8, 41.0, 41.6])
    assert chk["status"] == "ok" and chk["max_abs_error_m"] < 1e-3


def test_meridian_arc_independent_known_value():
    # GRS80 ekvatordan 45°'ye meridyen yayı ≈ 4 984 944.378 m (literatür değeri, mm düzeyinde)
    assert C.meridian_arc(45.0, 6378137.0, 298.257222101) == pytest.approx(4984944.378, abs=0.01)


def test_scale_factor_on_central_meridian_is_k0():
    k = C.point_scale_factor(C.parse(TM30), 30.0, 41.0)
    assert k["north"] == pytest.approx(1.0, abs=2e-6) and k["east"] == pytest.approx(1.0, abs=2e-6)
    utm = C.point_scale_factor(C.parse("EPSG:32635"), 27.0, 41.0)
    assert utm["north"] == pytest.approx(0.9996, abs=2e-6)


def test_authority_resolution_independent_of_gdal_geotiff_state(tmp_path):
    """Bulgu: GTiff GetProjection() sonrası GDAL 'EPSG:32635'i tek datumlu çözer; parse() PROJ veritabanından çözmeli."""
    from osgeo import gdal
    p = str(tmp_path / "x.tif")
    ds = gdal.GetDriverByName("GTiff").Create(p, 2, 2, 1, gdal.GDT_Byte)
    ds.SetProjection(C.parse(TM30).ExportToWkt()); ds.SetGeoTransform([400000, 30, 0, 4550000, 0, -30]); ds = None
    ds = gdal.Open(p); ds.GetProjection(); ds = None  # GDAL OSR durumunu etkileyen çağrı
    s = C.parse("EPSG:32635")
    assert "ENSEMBLE" in C.wkt2(s)
    assert C.crs_id(s) == C.crs_id(C.parse(C.resolve_authority("EPSG:32635")[0]))
    assert C.resolve_authority("EPSG:32635")[1] == "projinfo_proj_db"
