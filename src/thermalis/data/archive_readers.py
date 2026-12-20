"""Arşiv kaynak üyeleri için okuyucu hazırlığı (PKG-10 / DR-12).

``directory_source`` sürümleri (HD04 MODIS/Sentinel-3, HD06 ERA5-HEAT, HD06 ERA5 radyasyon) baytları manifestle korur
fakat platform bu üyeleri **çözemiyordu**. Bu modül iki şey yapar:

1. Her üyeyi biçimine göre sınıflar ve gereken çözücüyü (``geotiff`` / ``netcdf``) adlandırır; çözücünün bu ortamda
   bulunup bulunmadığını gerçek yoklamayla (GDAL sürücüsü / Python paketi) bildirir. Hiçbir şey varsayılmaz.
2. Çözücüsü mevcut olan biçim için (AppEEARS MODIS GeoTIFF) salt okunur bir okuyucu sağlar: değerler **kaynak DN**
   olarak döner, ölçek/ofset uygulanmaz (paketin kendi beyanı ayrıca raporlanır, kod tarafından uydurulmaz).

Üye baytları ``thermalis.cloud.access.materialize_member`` ile (SHA-256 doğrulamalı) getirilir; bu modül ağ erişimi
yapmaz ve kaynak dosyaları değiştirmez.
"""

from __future__ import annotations

import importlib.util
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

# AppEEARS GeoTIFF adı: <ürün>.<koleksiyon>_<katman>_<YYYYMMDD>T<HHMMSS>_aid<NNNN>.tif
# Yalnız MODIS ürün kimlikleri (Terra MOD / Aqua MYD / birleşik MCD + iki haneli ürün numarası); VIIRS (VNP…) vb. AppEEARS
# çıktıları MODIS olarak etiketlenmez, genel ``geotiff`` ailesinde kalır.
_APPEEARS = re.compile(r"^(?P<product>M(?:OD|YD|CD)\d{2}[A-Z0-9]*)\.(?P<collection>\d{3})_(?P<layer>.+)_(?P<date>\d{8})T(?P<time>\d{6})_aid(?P<aid>\d{4})\.tif$")
# Sentinel-3 SLSTR L2 LST paketi (SAFE/SEN3): S3A_SL_2_LST____<başlangıç>_<bitiş>_<oluşturma>_..._.SEN3(.zip)
_SEN3 = re.compile(r"^(?P<platform>S3[AB])_SL_2_LST____(?P<start>\d{8}T\d{6})_(?P<stop>\d{8}T\d{6})_(?P<created>\d{8}T\d{6})_.*\.SEN3(\.zip)?$")

DECODERS = ("geotiff", "netcdf")


def decoder_capabilities() -> dict[str, dict[str, Any]]:
    """Bu ortamda hangi çözücülerin GERÇEKTEN bulunduğu (yoklama; varsayım yok)."""
    out: dict[str, dict[str, Any]] = {}
    try:
        from osgeo import gdal

        gtiff, netcdf, hdf5 = (gdal.GetDriverByName(n) is not None for n in ("GTiff", "netCDF", "HDF5"))
        gdal_version = gdal.__version__
    except ImportError:  # pragma: no cover - GDAL zorunlu bağımlılık
        gtiff = netcdf = hdf5 = False
        gdal_version = None
    py = {m: importlib.util.find_spec(m) is not None for m in ("netCDF4", "h5netcdf", "h5py")}
    out["geotiff"] = {"available": gtiff, "via": "gdal:GTiff" if gtiff else None, "gdal": gdal_version}
    nc_via = "gdal:netCDF" if netcdf else ("gdal:HDF5" if hdf5 else next((f"python:{m}" for m, ok in py.items() if ok), None))
    out["netcdf"] = {"available": nc_via is not None, "via": nc_via, "gdal": gdal_version,
                     "probed": {"gdal:netCDF": netcdf, "gdal:HDF5": hdf5, **{f"python:{m}": ok for m, ok in py.items()}}}
    return out


def classify_member(relpath: str) -> dict[str, Any]:
    """Bir manifest üyesini biçim/ürün düzeyinde sınıflar. Bilinmeyen biçim ``unknown`` kalır."""
    p = PurePosixPath(relpath)
    name, suffix = p.name, p.suffix.lower()
    m = _APPEEARS.match(name)
    if m:
        d = m.group("date")
        return {"path": relpath, "format": "geotiff", "decoder": "geotiff", "family": "modis_appeears",
                "product": m.group("product"), "collection": m.group("collection"), "layer": m.group("layer"),
                "date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "request_id": m.group("aid")}
    m = _SEN3.match(name)
    if m:
        s = m.group("start")
        return {"path": relpath, "format": "sen3_zip" if suffix == ".zip" else "sen3", "decoder": "netcdf",
                "family": "sentinel3_slstr_lst", "platform": m.group("platform"),
                "sensing_start": f"{s[:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:{s[13:15]}Z", "container": "zip" if suffix == ".zip" else None}
    if suffix == ".nc":
        return {"path": relpath, "format": "netcdf", "decoder": "netcdf", "family": "netcdf_member"}
    if suffix in (".tif", ".tiff"):
        return {"path": relpath, "format": "geotiff", "decoder": "geotiff", "family": "geotiff"}
    if suffix == ".zip":
        # İçerik manifestte görünmez; ZIP içindeki biçim ancak paket belgesiyle (ör. SPATIAL_PARTS.json) bilinir.
        return {"path": relpath, "format": "zip", "decoder": None, "family": "archive_container"}
    kind = "documentation" if suffix in (".md", ".json", ".jsonl", ".csv", ".txt", ".xml") else "unknown"
    return {"path": relpath, "format": kind, "decoder": None, "family": kind}


def readiness(paths: Iterable[str], *, capabilities: dict[str, dict[str, Any]] | None = None,
              container_members: dict[str, str] | None = None) -> dict[str, Any]:
    """Manifest yollarından okunabilirlik envanteri.

    ``container_members``: ZIP yolu → içerdiği üyenin biçimi (yalnız paketin kendi belgesinden, ör. ERA5 radyasyonu
    SPATIAL_PARTS.json ``member: *.nc``). Verilmeyen ZIP'ler ``container_unknown`` kalır.
    """
    caps = capabilities if capabilities is not None else decoder_capabilities()
    containers = container_members or {}
    by_family: dict[str, Counter] = {}
    for rel in paths:
        c = classify_member(rel)
        decoder = c["decoder"]
        if c["format"] == "zip" and rel in containers:
            decoder = "netcdf" if containers[rel] == "netcdf" else containers[rel]
        if c["family"] == "documentation":
            state = "documentation"
        elif decoder is None:
            state = "container_unknown" if c["format"] == "zip" else "unknown_format"
        elif caps.get(decoder, {}).get("available"):
            state = "readable"
        else:
            state = f"requires_decoder:{decoder}"
        fam = c["family"] if c["format"] != "zip" or rel not in containers else f"zip[{containers[rel]}]"
        by_family.setdefault(fam, Counter())[state] += 1
    families = {f: dict(sorted(cnt.items())) for f, cnt in sorted(by_family.items())}
    blocked = sorted({s.split(":", 1)[1] for cnt in by_family.values() for s in cnt if s.startswith("requires_decoder:")})
    return {"families": families, "missing_decoders": blocked,
            "capabilities": {k: {"available": v["available"], "via": v["via"]} for k, v in caps.items()}}


class ArchiveReadError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


def read_modis_appeears(path: Path, *, relpath: str | None = None) -> dict[str, Any]:
    """AppEEARS MODIS GeoTIFF'ini okur (doğrulanmış yerel kopya). Değerler kaynak DN; ölçek uygulanmaz."""
    info = classify_member(relpath or Path(path).name)
    if info["family"] != "modis_appeears":
        raise ArchiveReadError("not_modis_appeears", info["path"])
    from osgeo import gdal

    try:  # GDAL istisna kipi süreç genelinde açık olabilir (başka modüller UseExceptions çağırır)
        ds = gdal.Open(str(path), gdal.GA_ReadOnly)
    except RuntimeError:
        ds = None
    if ds is None:
        raise ArchiveReadError("unreadable_geotiff", info["path"])
    try:
        band = ds.GetRasterBand(1)
        nodata = band.GetNoDataValue()
        try:  # başlık açılıp piksel blokları bozuk/kesik olabilir: istisna kipine göre None ya da RuntimeError
            values = band.ReadAsArray()
        except RuntimeError as exc:
            raise ArchiveReadError("unreadable_geotiff_pixels", f"{info['path']}: {exc}") from exc
        if values is None:
            raise ArchiveReadError("unreadable_geotiff_pixels", info["path"])
        return {**info, "values": values, "values_semantics": "source_dn_unconverted",
                "nodata": nodata, "dtype": gdal.GetDataTypeName(band.DataType),
                "scale_in_file": band.GetScale(), "offset_in_file": band.GetOffset(),
                "geotransform": list(ds.GetGeoTransform()), "crs_wkt": ds.GetProjection() or None,
                "shape": [ds.RasterYSize, ds.RasterXSize]}
    finally:
        ds = None
