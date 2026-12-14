"""PKG-10 (DR-12): arşiv üyesi sınıflama, okunabilirlik envanteri ve MODIS AppEEARS okuyucu — yalnız sentetik."""

from __future__ import annotations

import numpy as np
import pytest
from osgeo import gdal, osr

from thermalis.data import archive_readers as ar

MODIS = "SOURCE/MODIS_LST/A/MOD11A2.061_LST_Day_1km_20130525T000000_aid0001.tif"
S3 = "SOURCE/S3/S3B_SL_2_LST____20260831T190908_20260831T191208_20260902T052212_0180_124_099_0720_ESA_O_NT_005.SEN3.zip"
HIST = "SOURCE/S3/H/2016/2016-06-30_080224/LST_in.nc"
ERA5_HEAT = "SOURCE_ORIGINAL/ERA5_HEAT_X_HOURLY.nc"
ERA5_RAD = "SOURCE_ORIGINAL/ERA5_RAD_WEST_HOURLY.zip"

NO_NC = {"geotiff": {"available": True, "via": "gdal:GTiff"}, "netcdf": {"available": False, "via": None}}
WITH_NC = {"geotiff": {"available": True, "via": "gdal:GTiff"}, "netcdf": {"available": True, "via": "python:h5netcdf"}}


def test_classify_appeears_name():
    c = ar.classify_member(MODIS)
    assert c["family"] == "modis_appeears" and c["decoder"] == "geotiff"
    assert (c["product"], c["collection"], c["layer"], c["date"], c["request_id"]) == ("MOD11A2", "061", "LST_Day_1km", "2013-05-25", "0001")
    assert ar.classify_member("SOURCE/x/MYD11A2.061_QC_Night_20260829T000000_aid0001.tif")["layer"] == "QC_Night"


def test_classify_sentinel3_and_netcdf():
    c = ar.classify_member(S3)
    assert c["family"] == "sentinel3_slstr_lst" and c["platform"] == "S3B" and c["decoder"] == "netcdf"
    assert c["sensing_start"] == "2026-08-31T19:09:08Z" and c["container"] == "zip"
    assert ar.classify_member(HIST)["decoder"] == "netcdf"
    assert ar.classify_member(ERA5_HEAT)["format"] == "netcdf"
    z = ar.classify_member(ERA5_RAD)
    assert z["format"] == "zip" and z["decoder"] is None  # içerik manifestten bilinmez — varsayılmaz
    assert ar.classify_member("README.md")["family"] == "documentation"
    assert ar.classify_member("weird.bin")["format"] == "unknown"


def test_readiness_names_missing_decoder_without_guessing():
    paths = [MODIS, S3, HIST, ERA5_HEAT, ERA5_RAD, "README.md"]
    r = ar.readiness(paths, capabilities=NO_NC)
    assert r["families"]["modis_appeears"] == {"readable": 1}
    assert r["families"]["sentinel3_slstr_lst"] == {"requires_decoder:netcdf": 1}
    assert r["families"]["netcdf_member"] == {"requires_decoder:netcdf": 2}
    assert r["families"]["archive_container"] == {"container_unknown": 1}
    assert r["families"]["documentation"] == {"documentation": 1}
    assert r["missing_decoders"] == ["netcdf"]
    # Paketin kendi belgesi ZIP içeriğini bildirirse (SPATIAL_PARTS.json member *.nc) çözücü adlandırılır
    r2 = ar.readiness([ERA5_RAD], capabilities=NO_NC, container_members={ERA5_RAD: "netcdf"})
    assert r2["families"] == {"zip[netcdf]": {"requires_decoder:netcdf": 1}}
    r3 = ar.readiness(paths, capabilities=WITH_NC)
    assert r3["missing_decoders"] == [] and r3["families"]["netcdf_member"] == {"readable": 2}


def test_decoder_capabilities_are_probed():
    caps = ar.decoder_capabilities()
    assert set(caps) == set(ar.DECODERS)
    assert caps["geotiff"]["available"] is True  # GDAL GTiff platformun zorunlu parçası
    assert isinstance(caps["netcdf"]["available"], bool) and "gdal:netCDF" in caps["netcdf"]["probed"]
    assert caps["netcdf"]["available"] == any(caps["netcdf"]["probed"].values())


def _tif(path, dn):
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(str(path), dn.shape[1], dn.shape[0], 1, gdal.GDT_UInt16)
    ds.SetGeoTransform([2337875.9675851497, 926.62543305, 0.0, 4624787.53635255, 0.0, -926.62543305])
    srs = osr.SpatialReference()
    srs.SetProjCS("sinusoidal")
    srs.SetGeogCS("unknown", "unknown", "unknown", 6371007.181, 0.0)
    srs.SetSinusoidal(0.0, 0.0, 0.0)
    ds.SetProjection(srs.ExportToWkt())
    b = ds.GetRasterBand(1)
    b.WriteArray(dn)
    b.SetNoDataValue(0)
    ds = None


def test_read_modis_returns_source_dn_unconverted(tmp_path):
    dn = np.array([[0, 14500], [15000, 16000]], dtype=np.uint16)
    f = tmp_path / "MOD11A2.061_LST_Day_1km_20130525T000000_aid0001.tif"
    _tif(f, dn)
    r = ar.read_modis_appeears(f)
    assert r["values_semantics"] == "source_dn_unconverted"
    assert np.array_equal(r["values"], dn)  # ölçek/ofset uygulanmadı
    assert r["nodata"] == 0 and r["dtype"] == "UInt16" and r["shape"] == [2, 2]
    assert r["geotransform"][1] == pytest.approx(926.62543305) and "Sinusoidal" in r["crs_wkt"]
    assert r["date"] == "2013-05-25" and r["layer"] == "LST_Day_1km"


def test_read_modis_rejects_other_files(tmp_path):
    f = tmp_path / "other.tif"
    _tif(f, np.zeros((1, 1), dtype=np.uint16))
    with pytest.raises(ar.ArchiveReadError) as exc:
        ar.read_modis_appeears(f)
    assert exc.value.code == "not_modis_appeears"
    bad = tmp_path / "MOD11A2.061_LST_Day_1km_20130525T000000_aid0001.tif"
    bad.write_bytes(b"not a tiff")
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    try:
        with pytest.raises(ar.ArchiveReadError) as exc:
            ar.read_modis_appeears(bad)
    finally:
        gdal.PopErrorHandler()
    assert exc.value.code == "unreadable_geotiff"


def test_non_modis_appeears_product_is_not_labelled_modis(tmp_path):
    """Codex PKG-10 R1: VIIRS vb. AppEEARS adları MODIS ailesine girmez ve MODIS okuyucusu onları reddeder."""
    name = "VNP21A2.001_LST_1KM_20130525T000000_aid0001.tif"
    assert ar.classify_member(f"SOURCE/x/{name}")["family"] == "geotiff"
    for prod in ("MOD11A2.061", "MYD11A1.061", "MCD43A3.061"):
        assert ar.classify_member(f"{prod}_L_20130525T000000_aid0001.tif")["family"] == "modis_appeears"
    f = tmp_path / name
    f.write_bytes(b"not read")
    with pytest.raises(ar.ArchiveReadError) as e:
        ar.read_modis_appeears(f)
    assert e.value.code == "not_modis_appeears"


@pytest.mark.parametrize("mode", ["none", "raise"])
def test_failed_pixel_read_is_an_archive_read_error(tmp_path, monkeypatch, mode):
    """Codex PKG-10 R1: başlık açılıp piksel okuması başarısızsa başarı biçimli sonuç dönmez."""
    from osgeo import gdal

    f = tmp_path / "MOD11A2.061_LST_Day_1km_20130525T000000_aid0001.tif"
    ds = gdal.GetDriverByName("GTiff").Create(str(f), 4, 3, 1, gdal.GDT_UInt16)
    ds.SetGeoTransform([0, 1, 0, 0, 0, -1])
    ds = None
    real = gdal.Band.ReadAsArray

    def broken(self, *a, **k):
        if mode == "raise":
            raise RuntimeError("TIFFReadEncodedStrip() failed (synthetic)")
        return None

    monkeypatch.setattr(gdal.Band, "ReadAsArray", broken)
    with pytest.raises(ar.ArchiveReadError) as e:
        ar.read_modis_appeears(f)
    assert e.value.code == "unreadable_geotiff_pixels"
    monkeypatch.setattr(gdal.Band, "ReadAsArray", real)
