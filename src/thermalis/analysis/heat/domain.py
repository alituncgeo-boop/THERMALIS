"""CP00 idari alanının (``admin_union_domain``) kayıtlı ızgaraya rasterleştirilmesi — yalnız sahip kararındaki yetkili
koordinat işlemiyle (OD-2 ``authorized_operation.proj_pipeline``); işlem burada üretilmez, kararsız işlem reddedilir.

Gösterim normalizasyonu ve destek paydalarının alan içi/dışı ayrımı için kullanılır; LST değerlerini değiştirmez.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import numpy as np

ACCEPTED = ("ACCEPTED", "ACCEPTED_FIT_FOR_PURPOSE")


class DomainError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def authorized_pipeline(od2: Mapping[str, Any]) -> str:
    if od2.get("status") not in ACCEPTED:
        raise DomainError("od2_not_accepted", od2.get("status"))
    pipe = (od2.get("authorized_operation") or {}).get("proj_pipeline")
    if not pipe:
        raise DomainError("od2_pipeline_missing")
    return pipe


def domain_mask(spatial_reference: Path, grid: Any, *, pipeline: str, target_epsg: int,
                layer: str = "admin_union_domain") -> np.ndarray:
    """Hücre merkezi kuralıyla (GDAL varsayılanı) rasterleştirilmiş idari alan maskesi (bool, ızgara boyutunda)."""
    from osgeo import gdal, ogr, osr
    gdal.UseExceptions(); ogr.UseExceptions(); osr.UseExceptions()
    ds = ogr.Open(str(spatial_reference))
    if ds is None:
        raise DomainError("spatial_reference_unreadable", Path(spatial_reference).name)
    lay = ds.GetLayerByName(layer)
    if lay is None:
        raise DomainError("domain_layer_missing", layer)
    dst = osr.SpatialReference(); dst.ImportFromEPSG(int(target_epsg))
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    src = lay.GetSpatialRef().Clone(); src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    opt = osr.CoordinateTransformationOptions(); opt.SetOperation(pipeline)
    ct = osr.CoordinateTransformation(src, dst, opt)
    mem = ogr.GetDriverByName("MEM").CreateDataSource("d")
    ml = mem.CreateLayer("a", dst, ogr.wkbMultiPolygon)
    n = 0
    for f in lay:
        g = f.GetGeometryRef().Clone()
        g.Transform(ct)
        nf = ogr.Feature(ml.GetLayerDefn()); nf.SetGeometry(g); ml.CreateFeature(nf)
        n += 1
    if n == 0:
        raise DomainError("domain_layer_empty", layer)
    W, H = grid.width, grid.height
    gt = (grid.origin_x, grid.cell_width, 0.0, grid.origin_y, 0.0, grid.cell_height)
    r = gdal.GetDriverByName("MEM").Create("", W, H, 1, gdal.GDT_Byte)
    r.SetGeoTransform(gt); r.SetProjection(dst.ExportToWkt())
    gdal.RasterizeLayer(r, [1], ml, burn_values=[1])
    return r.ReadAsArray() == 1
