"""CP00-D — bilimsel grid kaydı.

- Grid kimliği okunabilir addan değil **mekânsal tanımdan** türetilir (CRS kimliği, orijin, hücre boyutu, boyutlar,
  affine, piksel yorumu). Aynı ad farklı affine ile yeniden kaydedilemez (T00.4).
- Boş raster üretilmez; grid yalnız tanımdır.
- Dağıtım pikseli (ör. Landsat 30 m) ile fiziksel ölçüm desteği (TIRS ~100 m) ayrı alanlardır; yeniden örneklenmiş hücre
  bağımsız gözlem sayılmaz. Etkin örnek sayısı formülü CP00'da TANIMLANMAZ.
- 120 m ve 300 m gridleri iç içe varsayılmaz; kesişim gerçek örtüşme alanıyla hesaplanır.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from .contracts import fingerprint

GRID_SCHEMA = "thermalis.analysis.heat.grid/1"
APPROVAL = ("PROPOSED", "CONDITIONAL", "OWNER_APPROVED", "REJECTED")


class GridError(ValueError):
    pass


def snap_extent(minx: float, miny: float, maxx: float, maxy: float, cell: float,
                anchor_x: float = 0.0, anchor_y: float = 0.0) -> tuple[float, float, float, float]:
    """Kapsamı ``anchor + k·cell`` kafesine DIŞA doğru yaslar (deterministik; tampon eklemez)."""
    if cell <= 0:
        raise GridError("non_positive_cell")
    if not (minx < maxx and miny < maxy):
        raise GridError("empty_extent")

    def lo(v: float, a: float) -> float:
        return a + math.floor(round((v - a) / cell, 9)) * cell

    def hi(v: float, a: float) -> float:
        return a + math.ceil(round((v - a) / cell, 9)) * cell

    return lo(minx, anchor_x), lo(miny, anchor_y), hi(maxx, anchor_x), hi(maxy, anchor_y)


@dataclass(frozen=True)
class GridDef:
    alias: str
    city_id: str
    role: str
    crs_ref: str
    crs_wkt2: str
    origin_x: float  # sol üst köşe (piksel kenarı)
    origin_y: float
    cell_width: float
    cell_height: float  # negatif: kuzey yukarı
    width: int
    height: int
    rotation_x: float = 0.0
    rotation_y: float = 0.0
    pixel_interpretation: str = "area"
    alignment_rule: str = ""
    spatial_support: dict[str, Any] = field(default_factory=dict)
    nodata_convention: str = "explicit_nodata_and_separate_validity_mask; missing != 0"
    definition_version: int = 1
    approval_status: str = "PROPOSED"
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise GridError("non_positive_dimensions")
        if self.cell_width <= 0 or self.cell_height == 0:
            raise GridError("invalid_cell_size")
        if self.approval_status not in APPROVAL:
            raise GridError("unknown_approval_status")
        for v in (self.origin_x, self.origin_y, self.cell_width, self.cell_height):
            if not math.isfinite(v):
                raise GridError("non_finite_definition")

    @property
    def geotransform(self) -> tuple[float, float, float, float, float, float]:
        return (self.origin_x, self.cell_width, self.rotation_x, self.origin_y, self.rotation_y, self.cell_height)

    @property
    def extent(self) -> tuple[float, float, float, float]:
        xs = (self.origin_x, self.origin_x + self.width * self.cell_width)
        ys = (self.origin_y, self.origin_y + self.height * self.cell_height)
        return min(xs), min(ys), max(xs), max(ys)

    def spatial_definition(self) -> dict[str, Any]:
        """Kimliği belirleyen alanlar (ad, rol, onay ve notlar HARİÇ)."""
        return {"schema": GRID_SCHEMA, "crs_ref": self.crs_ref, "geotransform": list(self.geotransform),
                "width": self.width, "height": self.height, "pixel_interpretation": self.pixel_interpretation}

    @property
    def grid_id(self) -> str:
        return "grid:" + fingerprint(self.spatial_definition())[:20]

    def cell_polygon(self, col: int, row: int) -> list[tuple[float, float]]:
        if self.rotation_x or self.rotation_y:
            raise GridError("rotated_grid_cell_polygon_unsupported")
        x0 = self.origin_x + col * self.cell_width
        y0 = self.origin_y + row * self.cell_height
        x1, y1 = x0 + self.cell_width, y0 + self.cell_height
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    def as_record(self) -> dict[str, Any]:
        d = asdict(self)
        d.update({"grid_id": self.grid_id, "geotransform": list(self.geotransform), "extent": list(self.extent),
                  "axis_orientation": "x=east, y=north (negative cell_height: row index increases southward)"})
        d["notes"] = list(self.notes)
        return d


def grid_from_extent(*, alias: str, city_id: str, role: str, crs_ref: str, crs_wkt2: str, extent: Iterable[float],
                     cell: float, anchor_x: float, anchor_y: float, **kw: Any) -> GridDef:
    minx, miny, maxx, maxy = snap_extent(*extent, cell=cell, anchor_x=anchor_x, anchor_y=anchor_y)
    width = int(round((maxx - minx) / cell))
    height = int(round((maxy - miny) / cell))
    rule = kw.pop("alignment_rule", None) or f"outward snap to lattice x={anchor_x:g}+k*{cell:g}, y={anchor_y:g}+k*{cell:g} (cell edges)"
    return GridDef(alias=alias, city_id=city_id, role=role, crs_ref=crs_ref, crs_wkt2=crs_wkt2, origin_x=minx,
                   origin_y=maxy, cell_width=cell, cell_height=-cell, width=width, height=height,
                   alignment_rule=rule, **kw)


class GridRegistry:
    """Takma ad ↔ mekânsal tanım. Aynı takma ad farklı tanımla kaydedilirse reddedilir."""

    def __init__(self) -> None:
        self._by_alias: dict[str, GridDef] = {}

    def register(self, g: GridDef) -> str:
        old = self._by_alias.get(g.alias)
        if old is not None and old.grid_id != g.grid_id:
            raise GridError(f"grid_alias_conflict:{g.alias}:{old.grid_id}!={g.grid_id}")
        self._by_alias[g.alias] = g
        return g.grid_id

    def get(self, alias: str) -> GridDef:
        return self._by_alias[alias]

    def records(self) -> list[dict[str, Any]]:
        return [self._by_alias[k].as_record() for k in sorted(self._by_alias)]


def lattice_aligned(a: GridDef, b: GridDef, tol: float = 1e-9) -> dict[str, Any]:
    """Aynı CRS'te kafes uyumu: b'nin kenarları a'nın kenar kafesine düşüyor mu (a ince, b kaba)."""
    if a.crs_ref != b.crs_ref:
        return {"aligned": False, "reason": "different_crs"}
    if a.rotation_x or a.rotation_y or b.rotation_x or b.rotation_y:
        return {"aligned": False, "reason": "rotated"}
    ratio_x = b.cell_width / a.cell_width
    ratio_y = abs(b.cell_height) / abs(a.cell_height)
    integer = abs(ratio_x - round(ratio_x)) < tol and abs(ratio_y - round(ratio_y)) < tol

    def on(v: float, o: float, c: float) -> bool:
        k = (v - o) / c
        return abs(k - round(k)) < 1e-6

    origin_on = on(b.origin_x, a.origin_x, a.cell_width) and on(b.origin_y, a.origin_y, abs(a.cell_height))
    return {"aligned": bool(integer and origin_on), "integer_ratio": integer, "origin_on_lattice": origin_on,
            "ratio": [ratio_x, ratio_y], "nested": bool(integer and origin_on)}


def cell_overlap_areas(fine: GridDef, coarse: GridDef, col: int, row: int) -> list[tuple[int, int, float]]:
    """``fine`` hücresinin ``coarse`` hücreleriyle gerçek kesişim alanları (aynı CRS, döndürülmemiş)."""
    if fine.crs_ref != coarse.crs_ref:
        raise GridError("different_crs")
    x0 = fine.origin_x + col * fine.cell_width
    x1 = x0 + fine.cell_width
    y_top = fine.origin_y + row * fine.cell_height
    y_bot = y_top + fine.cell_height
    ylo, yhi = min(y_top, y_bot), max(y_top, y_bot)
    cw, ch = coarse.cell_width, abs(coarse.cell_height)
    c0 = math.floor((x0 - coarse.origin_x) / cw)
    c1 = math.ceil((x1 - coarse.origin_x) / cw)
    r0 = math.floor((coarse.origin_y - yhi) / ch)
    r1 = math.ceil((coarse.origin_y - ylo) / ch)
    out = []
    for cc in range(c0, c1):
        for rr in range(r0, r1):
            cx0 = coarse.origin_x + cc * cw
            cy1 = coarse.origin_y - rr * ch
            w = min(x1, cx0 + cw) - max(x0, cx0)
            h = min(yhi, cy1) - max(ylo, cy1 - ch)
            if w > 0 and h > 0:
                out.append((cc, rr, w * h))
    return out


def native_support_note(*, distributed_spacing_m: float, physical_support_m: float | None, sensor: str,
                        evidence: str) -> dict[str, Any]:
    """Dağıtım aralığı ≠ fiziksel destek. Yaklaşık destek eşdeğeri yalnız bilgi amaçlıdır; bağımsız örnek sayısı değildir."""
    eq = None if physical_support_m is None else (physical_support_m / distributed_spacing_m) ** 2
    return {"sensor": sensor, "distributed_spacing_m": distributed_spacing_m, "physical_support_m": physical_support_m,
            "approx_distributed_cells_per_support_footprint": eq,
            "independent_sample_rule": "distributed cells are NOT independent observations; effective sample size is "
                                       "method-specific and defined in the consuming checkpoint",
            "evidence": evidence}
