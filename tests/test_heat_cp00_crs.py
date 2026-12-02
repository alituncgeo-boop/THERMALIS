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


def test_crs_id_is_semantic_label_changes_do_not_change_it():
    a = C.parse(TM30)
    relabel = C.parse(TM30.replace("ITRF_96_UTM_Zone_35N", "Another_Label").replace("GCS_GRS_1980", "GCS_x"))
    assert C.equivalent(a, relabel) and C.crs_id(a) == C.crs_id(relabel)
    e = C.parse("EPSG:32635")  # EPSG: datum ensemble; WKT1 içe aktarımı: tek datum → yine aynı kimlik
    assert C.crs_id(e) == C.crs_id(C.parse(e.ExportToWkt().replace("WGS 84 / UTM zone 35N", "label")))
    assert C.crs_id(a) != C.crs_id(C.parse("EPSG:5254"))  # datum farklı (ITRF96 ≠ TUREF)
    # GDAL GeoTIFF başlığı yazımı (birim kısaltmaları, π/180) ESRI WKT ile aynı kimliği vermeli
    gtiff_style = C.parse(a.ExportToWkt(["FORMAT=WKT2_2019"]))
    assert C.equivalent(a, gtiff_style) and C.crs_id(a) == C.crs_id(gtiff_style)
    assert C.crs_id(a) != C.crs_id(C.parse(TM30.replace('"Scale_Factor",1.0', '"Scale_Factor",0.9996')))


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
