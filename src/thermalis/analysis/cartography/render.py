"""Pafta kompozisyonu (matplotlib nesne API'si; pyplot/küresel durum yok).

Tüm pafta ölçüleri fiziksel (mm, pt). Sayfa eksenleri mm koordinatındadır; harita ekseni görüntü CRS'i
koordinatındadır ve kapsamı çerçeve oranına genişletilmiştir (geometri esnetilmez). Her öğenin kutusu mm cinsinden
kaydedilir (QA, görsel regresyon). Bilimsel olarak üretilemeyen öğe çizilmez; ``blockers`` listesine yazılır.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import Circle, PathPatch, Polygon as MplPolygon, Rectangle
from matplotlib.path import Path as MplPath
from matplotlib import patheffects
from osgeo import gdal, ogr, osr

from ..heat import crs as hcrs
from . import geo, registry
from . import placement as pl
from . import symbology as sym
from .errors import CartographyError
from .i18n import Translator, decimals_for, upper
from .layers import (DisplayRaster, RasterLayer, VectorLayer, _mem_layer, classify_to_codes, display_raster,
                     warp_codes_to_frame, warp_mask_to_grid, warp_to_frame)

MM = 1 / 25.4
PT_PER_MM = 72 / 25.4
MEASURE_DPI = 300
PAGE_ZORDER = 10


def lw(mm: float) -> float:
    return mm * PT_PER_MM


# --- geometri → matplotlib yolu ------------------------------------------------------------------------------------

def _ring_coords(r: ogr.Geometry) -> np.ndarray:
    return np.asarray([(r.GetX(i), r.GetY(i)) for i in range(r.GetPointCount())], dtype=float)


def _signed_area(c: np.ndarray) -> float:
    x, y = c[:, 0], c[:, 1]
    return 0.5 * float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))


def polygons_of(g: ogr.Geometry) -> list[ogr.Geometry]:
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbPolygon:
        return [g]
    if t in (ogr.wkbMultiPolygon, ogr.wkbGeometryCollection):
        out = []
        for i in range(g.GetGeometryCount()):
            out += polygons_of(g.GetGeometryRef(i))
        return out
    if t in (ogr.wkbCurvePolygon, ogr.wkbMultiSurface):
        return polygons_of(g.GetLinearGeometry())
    return []


def geom_path(g: ogr.Geometry) -> MplPath:
    """Dış halka CCW, delikler CW: matplotlib sıfır-dışı sarım kuralıyla delikler korunur."""
    verts, codes = [], []
    for p in polygons_of(g):
        for i in range(p.GetGeometryCount()):
            c = _ring_coords(p.GetGeometryRef(i))
            if len(c) < 4:
                continue
            a = _signed_area(c)
            if (i == 0 and a < 0) or (i > 0 and a > 0):
                c = c[::-1]
            verts += list(c)
            codes += [MplPath.MOVETO] + [MplPath.LINETO] * (len(c) - 2) + [MplPath.CLOSEPOLY]
    if not verts:
        return MplPath(np.zeros((0, 2)))
    return MplPath(np.asarray(verts), codes)


def _valid(g: ogr.Geometry) -> ogr.Geometry:
    """Geçersiz geometri için GEOS onarımı (yalnız görüntü hesabı; kaynak geometri değişmez)."""
    return g if g.IsValid() else g.MakeValid()


def display_simplify(g: ogr.Geometry, tol: float) -> tuple[ogr.Geometry, dict[str, int]]:
    """Yalnız çizim için basitleştirme; kaynak geometri değişmez. Kaybolan parça/delik olursa özgün parça korunur."""
    parts_in = polygons_of(g)
    holes_in = sum(max(0, p.GetGeometryCount() - 1) for p in parts_in)
    out = ogr.Geometry(ogr.wkbMultiPolygon)
    kept_original = 0
    for p in parts_in:
        s = p.SimplifyPreserveTopology(tol) if tol > 0 else p.Clone()
        sp = polygons_of(s) if s is not None and not s.IsEmpty() else []
        if len(sp) != 1 or sp[0].GetGeometryCount() != p.GetGeometryCount():
            out.AddGeometry(p.Clone()); kept_original += 1
        else:
            out.AddGeometry(sp[0])
    parts_out = polygons_of(out)
    return out, {"parts_in": len(parts_in), "parts_out": len(parts_out), "holes_in": holes_in,
                 "holes_out": sum(max(0, p.GetGeometryCount() - 1) for p in parts_out),
                 "parts_kept_unsimplified": kept_original}


# --- yazı ölçümü --------------------------------------------------------------------------------------------------

def _norm_path(p: Any) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _register_pinned_families(infos: list[dict[str, Any]]) -> None:
    """Sabitlenmiş yazı tipi dosyalarını matplotlib yazı tipi yöneticisine aile adıyla kaydeder ve aynı aile adını
    taşıyan BAŞKA dosyaları (ör. sistemde kurulu farklı sürüm) bu süreçteki listeden çıkarır. Böylece glif bazlı yedek
    (aile listesi) yalnız sabitlenmiş dosyalara çözülür; doğrulama ``Fonts.fp`` içinde her yüz için yapılır."""
    from matplotlib import font_manager as fm

    fams = {i["family"] for i in infos}
    pinned = {_norm_path(f["path"]) for i in infos for f in i["faces"].values()}
    mgr = fm.fontManager
    mgr.ttflist = [e for e in mgr.ttflist if e.name not in fams or _norm_path(e.fname) in pinned]
    have = {_norm_path(e.fname) for e in mgr.ttflist}
    for i in infos:
        for f in i["faces"].values():
            if _norm_path(f["path"]) not in have:
                mgr.addfont(f["path"])
    mgr._findfont_cached.cache_clear()


class Fonts:
    """Ölçüm ve çizim için yazı tipi özellikleri. Yedeksiz yazı tipi: dosya yolu (``fname``) ile. ``symbol_fallback``
    bildiren yazı tipi: aile listesi [ana, yedek] ile; matplotlib glif bazlı yedeği yalnız ana yazı tipinde OLMAYAN
    glifler için kullanır. Her yüzün çözümlemesi tam olarak sabitlenmiş dosyalara eşit olmalıdır, değilse hata."""

    def __init__(self, font_id: str):
        self.info = registry.font_files(font_id)
        fb = self.info.get("symbol_fallback")
        self.fallback = registry.font_files(fb) if fb else None
        self.cmaps: dict[tuple[str, str], set[int]] = {}
        self._verified: set[str] = set()
        if self.fallback is not None:
            _register_pinned_families([self.info, self.fallback])

    def _fb_face(self, face: str) -> str:
        faces = self.fallback["faces"] if self.fallback else {}
        return face if face in faces else ("bold" if "bold" in face and "bold" in faces else "regular")

    def fp(self, face: str, size: float) -> FontProperties:
        faces = self.info["faces"]
        if face not in faces:
            raise CartographyError("font_face_missing", face)
        weight = "bold" if "bold" in face else "normal"
        style = "italic" if "italic" in face else "normal"
        fam = self.info.get("family") or "STIXGeneral"
        if self.fallback is None:
            # fname: ölçüm/çizim kayıtlı dosyadan (SHA doğrulanmış). family: düzenlenebilir SVG'de doğru aile adı
            return FontProperties(fname=faces[face]["path"], size=size, family=[fam], weight=weight, style=style)
        p = FontProperties(family=[fam, self.fallback["family"]], size=size, weight=weight, style=style)
        if face not in self._verified:
            from matplotlib import font_manager as fm
            got = [_norm_path(x) for x in fm.fontManager._find_fonts_by_props(p)]
            want = [_norm_path(faces[face]["path"]), _norm_path(self.fallback["faces"][self._fb_face(face)]["path"])]
            if got != want:
                raise CartographyError("font_resolution_mismatch", {"face": face, "resolved": got, "pinned": want})
            self._verified.add(face)
        return p

    def _cmap(self, info: dict[str, Any], face: str) -> set[int]:
        k = (info["font_id"], face)
        if k not in self.cmaps:
            from fontTools.ttLib import TTFont
            self.cmaps[k] = set(TTFont(info["faces"][face]["path"]).getBestCmap())
        return self.cmaps[k]

    def missing_glyphs(self, text: str, face: str) -> list[str]:
        prim = self._cmap(self.info, face)
        fb = self._cmap(self.fallback, self._fb_face(face)) if self.fallback else set()
        return sorted({ch for ch in text if not ch.isspace() and ord(ch) not in prim and ord(ch) not in fb})

    def fallback_glyphs(self, text: str, face: str) -> list[str]:
        """Ana yazı tipinde olmayıp bildirilmiş yedekten çizilen glifler (manifest kanıtı)."""
        if not self.fallback:
            return []
        prim = self._cmap(self.info, face)
        fb = self._cmap(self.fallback, self._fb_face(face))
        return sorted({ch for ch in text if not ch.isspace() and ord(ch) not in prim and ord(ch) in fb})


@dataclass
class TextItem:
    element: str
    text: str
    face: str
    size_pt: float
    box_mm: list[float]
    container: str


@dataclass
class Sheet:
    fig: Figure
    locale: str
    record: dict[str, Any]
    texts: list[TextItem] = field(default_factory=list)
    boxes: dict[str, list[float]] = field(default_factory=dict)
    blockers: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)


class RelayoutForTitle(Exception):
    """Başlık için veri üstünde olmayan iç konum yok: harita çerçevesi üstte başlık bandı bırakılarak yeniden kurulur."""

    def __init__(self, band_mm: float):
        super().__init__(band_mm)
        self.band_mm = band_mm


def compose_sheet(res: Any, mapping: sym.ColorMapping, locale: str, target_dpi: int,
                  force_title_band: bool = False) -> Sheet:
    """``force_title_band``: başka bir dil paftası başlık bandına ihtiyaç duyduysa bu dil de aynı düzeni kullanır
    (TR/EN paftalar arasında tutarlı kompozisyon)."""
    try:
        return Composer(res, mapping, locale, target_dpi, force_title_band=force_title_band).compose()
    except RelayoutForTitle as r:
        sheet = Composer(res, mapping, locale, target_dpi, title_band_mm=r.band_mm).compose()
        sheet.record["title_placement"]["band_reason"] = "locale_consistency" if force_title_band else \
            "no_clean_in_frame_position"
        return sheet


def uses_title_band(sheet: Sheet) -> bool:
    return (sheet.record.get("title_placement") or {}).get("choice") == "outside_top_band"


def _box_overlap(a: Sequence[float], b: Sequence[float], pad: float = 0.0) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _season_key(spec, lut, vmin, vmax):
    """HEAT CP03 lst_n_complete_seasons için ayrık (ticks, colors); diğer her şey için None."""
    if not isinstance(spec, dict):
        return None
    identity = spec.get("identity")
    semantics = spec.get("semantics")
    identity = identity if isinstance(identity, dict) else {}
    semantics = semantics if isinstance(semantics, dict) else {}
    if not (identity.get("analysis_id") == "HEAT"
            and identity.get("analysis_stage") == "CP03"
            and identity.get("variable_id") == "lst_n_complete_seasons"
            and semantics.get("quantity_kind") == "complete_season_count"):
        return None
    if isinstance(vmin, bool) or isinstance(vmax, bool):
        raise CartographyError("season_count_scale_invalid: bool")
    try:
        fmin, fmax = float(vmin), float(vmax)
    except (TypeError, ValueError):
        raise CartographyError("season_count_scale_invalid: non-numeric")
    if not (math.isfinite(fmin) and math.isfinite(fmax)) or fmin != 0 or fmax != int(fmax) or not (1 <= fmax <= 31):
        raise CartographyError(f"season_count_scale_invalid: vmin={vmin!r} vmax={vmax!r}")
    vmax_i = int(fmax)
    arr = np.asarray(lut)
    if arr.ndim != 2 or arr.shape[1] != 4 or arr.dtype != np.uint8 or arr.shape[0] < 1:
        raise CartographyError("season_count_lut_invalid: expected uint8 Nx4")
    n = arr.shape[0]
    # floor(t*N), t=k/vmax; tamsayı aritmetiği ile kayan nokta hatası olmadan, N-1'e kırpılır
    idx = [min(n - 1, (k * n) // vmax_i) for k in range(vmax_i + 1)]
    return list(range(vmax_i + 1)), np.ascontiguousarray(arr[idx], dtype=np.uint8)


class Composer:
    def __init__(self, res: Any, mapping: sym.ColorMapping, locale: str, target_dpi: int, title_band_mm: float = 0.0,
                 force_title_band: bool = False):
        self.title_band_mm = title_band_mm
        self.force_title_band = force_title_band
        self.res = res
        self.spec = res.spec
        self.mapping = mapping
        self.tr = Translator(locale)
        self.locale = locale
        self.style, self.style_ref = registry.style(self.spec["presentation"]["style_profile"])
        self.lay, self.lay_ref = registry.layout(self.spec["presentation"]["layout_profile"])
        self.C = self.style["colors"]
        if mapping.color_mode == "monochrome":
            # açıkça seçilen monokrom sunum: tüm sayfa renkleri aynı L*'li nötr griler (stil kaydı değiştirilmez)
            self.C = {k: sym.gray_hex(v) for k, v in self.C.items()}
        self.L = self.style["lines_mm"]
        self.SP = self.style["spacing_mm"]
        self.F = self.lay["fonts_pt"]
        self.fonts = Fonts(self.style["typography"]["font_id"])
        self.faces = self.style["typography"]["faces"]
        self.target_dpi = target_dpi
        W, H = self.lay["page_mm"]
        self.W, self.H = W, H
        self.fig = Figure(figsize=(W * MM, H * MM), dpi=MEASURE_DPI, facecolor=self.C["page_background"])
        FigureCanvasAgg(self.fig)
        self.renderer = self.fig.canvas.get_renderer()
        self.sheet = Sheet(self.fig, locale, {})
        self.page = self.fig.add_axes((0, 0, 1, 1))
        self.page.set_xlim(0, W); self.page.set_ylim(0, H); self.page.set_axis_off()
        # sayfa ekseni (mm) tüm harita/konum eksenlerinin ÜSTÜNDE: başlık, kuzey oku, ölçek, etiket, çerçeveler
        # haritanın altında kalamaz. Arka plan saydam; sayfa rengi figür yüzeyinden gelir.
        self.page.set_zorder(PAGE_ZORDER)
        self.page.patch.set_alpha(0)

    # --- metin ------------------------------------------------------------------------------------------------------
    def measure(self, text: str, element: str, size: float | None = None) -> tuple[float, float, float]:
        face = self.faces[element]
        fp = self.fonts.fp(face, size or self.F[element])
        w, h, d = self.renderer.get_text_width_height_descent(text, fp, ismath=False)
        k = 25.4 / self.fig.dpi
        return w * k, h * k, d * k

    def text(self, x: float, y: float, s: str, element: str, *, ha: str = "left", va: str = "baseline",
             color: str | None = None, container: str = "page", rotation: float = 0.0, size: float | None = None,
             halo: bool = False, ax: Any = None, zorder: float = 10, halo_color: str | None = None,
             halo_width_mm: float | None = None) -> TextItem:
        face = self.faces[element]
        size = size or self.F[element]
        miss = self.fonts.missing_glyphs(s, face)
        if miss:
            self.sheet.blockers.append({"code": "missing_glyph", "element": element, "chars": miss})
        fbg = self.fonts.fallback_glyphs(s, face)
        if fbg:
            used = self.sheet.record.setdefault("font_symbol_fallback_glyphs", {})
            used[element] = sorted(set(used.get(element, [])) | {f"U+{ord(c):04X}" for c in fbg})
        target = ax or self.page
        kw: dict[str, Any] = dict(ha=ha, va=va, color=color or self.C["primary_ink"], rotation=rotation,
                                  fontproperties=self.fonts.fp(face, size), parse_math=False, zorder=zorder,
                                  rotation_mode="anchor")
        if ax is not None:
            kw["clip_on"] = False
        t = target.text(x, y, s, **kw)
        if halo:
            t.set_path_effects([patheffects.withStroke(linewidth=lw(halo_width_mm or self.L["label_halo"]),
                                                       foreground=halo_color or self.C["label_halo"])])
        bb = t.get_window_extent(self.renderer)
        k = 25.4 / self.fig.dpi
        box = [bb.x0 * k, bb.y0 * k, bb.x1 * k, bb.y1 * k]
        item = TextItem(element, s, face, size, box, container)
        self.sheet.texts.append(item)
        return item

    def wrap(self, s: str, element: str, width_mm: float) -> list[str]:
        words, lines, cur = s.split(), [], ""
        for w in words:
            cand = (cur + " " + w).strip()
            if self.measure(cand, element)[0] <= width_mm or not cur:
                cur = cand
            else:
                lines.append(cur); cur = w
        if cur:
            lines.append(cur)
        return lines

    def line_h(self, element: str) -> float:
        return self.F[element] / PT_PER_MM * 1.28

    # --- ana akış ---------------------------------------------------------------------------------------------------
    def compose(self) -> Sheet:
        self.sheet.blockers.extend(dict(b) for b in getattr(self.res, "blockers", []) or [])
        self._frames()
        self._map()
        self._background()      # görsel arka plan sınıfları ızgarası (başlık / araç yerleşimi için)
        self._place_title()     # tek tip temiz zeminde iç konum yoksa RelayoutForTitle (çerçeve dışı başlık bandı)
        self._plan_tools()      # çerçeve içinde veri örtmeyen yer yoksa lejant alanında yer ayrılır
        self._panel()
        self._draw_tools()
        self._labels()
        self._graticule_labels()
        self.sheet.record.update({"page_mm": [self.W, self.H], "style": self.style_ref, "layout": self.lay_ref,
                                  "locale": self.locale, "translations": self.tr.ref,
                                  "font": registry.font_ref(self.style["typography"]["font_id"]),
                                  "translation_keys_used": sorted(self.tr.used)})
        self.sheet.record["boxes_mm"] = {k: [round(v, 3) for v in b] for k, b in sorted(self.sheet.boxes.items())}
        self.sheet.record["typography"] = self._typography_measurements()
        others = [a.get_zorder() for a in self.fig.axes if a is not self.page]
        self.sheet.record["page_layer_on_top"] = all(self.page.get_zorder() > z for z in others)
        return self.sheet

    def _typography_measurements(self) -> dict[str, Any]:
        """Paftada GERÇEKTEN kullanılan punto boyutları (öğe başına en küçük) ve fiziksel küçültmelerde etkin
        değerleri: tasarlanan baskı genişliği + düzenin küçültme sınamaları."""
        W = self.W
        widths = sorted({float(self.lay.get("intended_print_width_mm", W)),
                         *(float(x) for x in self.lay.get("reduction_tests_mm", []))}, reverse=True)
        by_el: dict[str, float] = {}
        for t in self.sheet.texts:
            by_el[t.element] = min(by_el.get(t.element, t.size_pt), t.size_pt)
        rows = {el: {"nominal_pt": pt, **{f"at_{w:g}mm": round(pt * w / W, 2) for w in widths}}
                for el, pt in sorted(by_el.items())}
        smallest = min(by_el.values()) if by_el else None
        return {"page_width_mm": W, "print_widths_mm": widths, "elements": rows,
                "smallest_nominal_pt": smallest,
                "smallest_effective_pt": {f"{w:g}mm": round(smallest * w / W, 2) for w in widths} if smallest else {},
                "font": self.info_font()}

    def info_font(self) -> dict[str, Any]:
        ref = registry.font_ref(self.style["typography"]["font_id"])
        return {"family": ref["family"], "symbol_fallback": (ref.get("symbol_fallback") or {}).get("family")}

    # --- çerçeveler ---------------------------------------------------------------------------------------------------
    def _frames(self) -> None:
        m, g = self.lay["margin_mm"], self.lay["gutter_mm"]
        W, H = self.W, self.H
        self.outer = [m, m, W - m, H - m]
        self.page.add_patch(Rectangle((m, m), W - 2 * m, H - 2 * m, fill=False, ec=self.C["frame"],
                                      lw=lw(self.L["outer_frame"]), zorder=20, joinstyle="miter"))
        self.sheet.boxes["outer_frame"] = list(self.outer)
        cx0, cy0, cx1, cy1 = m + g, m + g, W - m - g, H - m - g
        pw = (cx1 - cx0) * self.lay["panel_fraction"]
        gap = self.lay["panel_gap_mm"]
        self.content_top = cy1
        # başlık bandı (iç konumda temiz zemin yoksa) yalnız harita çerçevesini aşağı alır; panel tam yüksekliğini
        # korur (lejant alanı küçülmez), konum haritasının üst kenarı başlık bandının üst kenarıyla hizalıdır
        self.map_box = [cx0, cy0, cx1 - pw - gap, cy1 - self.title_band_mm]
        self.panel_box = [cx1 - pw, cy0, cx1, cy1]
        self.sheet.boxes["map_frame"] = list(self.map_box)
        self.sheet.boxes["panel"] = list(self.panel_box)

    # --- harita ------------------------------------------------------------------------------------------------------
    def _extent(self) -> list[float]:
        sp = self.spec["spatial"]
        sa = self.res.layers[sp["study_area_geometry_ref"]]
        self.study_union = sa.union()
        ext = sp["map_extent"]
        mw, mh = self.map_box[2] - self.map_box[0], self.map_box[3] - self.map_box[1]
        if ext["mode"] == "study_area":
            x0, x1, y0, y1 = self.study_union.GetEnvelope()
            f = ext.get("margin_fraction", 0.04)
            dx, dy = (x1 - x0) * f, (y1 - y0) * f
            b = [x0 - dx, y0 - dy, x1 + dx, y1 + dy]
        else:
            b = list(ext["bounds"])
        return geo.expand_to_aspect(b, mw / mh)

    def _map(self) -> None:
        self.frame = self._extent()
        self.gf = geo.GeoFrame(self.res.display_crs)
        mb = self.map_box
        W, H = self.W, self.H
        ax = self.fig.add_axes(((mb[0]) / W, mb[1] / H, (mb[2] - mb[0]) / W, (mb[3] - mb[1]) / H))
        ax.set_xlim(self.frame[0], self.frame[2]); ax.set_ylim(self.frame[1], self.frame[3])
        ax.set_aspect("auto")
        ax.set_axis_off()
        ax.add_patch(Rectangle((self.frame[0], self.frame[1]), self.frame[2] - self.frame[0],
                               self.frame[3] - self.frame[1], fc=self.C["context_outside"], ec="none", zorder=0))
        ax.set_zorder(1)
        self.ax = ax
        self.mm_per_unit = (mb[2] - mb[0]) / (self.frame[2] - self.frame[0])
        stretch = abs((self.frame[2] - self.frame[0]) / (mb[2] - mb[0]) - (self.frame[3] - self.frame[1]) / (mb[3] - mb[1]))
        self.sheet.record["map"] = {"frame_display": [float(v) for v in self.frame],
                                    "frame_mm": [round(v, 4) for v in mb],
                                    "units_per_mm_x": (self.frame[2] - self.frame[0]) / (mb[2] - mb[0]),
                                    "units_per_mm_y": (self.frame[3] - self.frame[1]) / (mb[3] - mb[1]),
                                    "aspect_mismatch": stretch,
                                    "scale_denominator": geo.scale_denominator(self.gf, self.frame, mb[2] - mb[0]),
                                    "geoframe": self.gf.record()}
        tol = 0.1 / self.mm_per_unit  # 0,1 mm basılı tolerans → görüntü birimi
        self.simplify_tol = tol
        self.geom_qa: dict[str, Any] = {}
        sp = self.spec["spatial"]
        refs = {lay["layer_id"]: lay for lay in sp["reference_layers"]}
        by_role: dict[str, list[str]] = {}
        for lid, lay in refs.items():
            by_role.setdefault(lay["role"], []).append(lid)
        self.by_role = by_role
        # 0) bağlam kapsamı: dolgu katmanlarının BİLDİRDİĞİ kapsam dışı "bağlam verisi yok" (veri sınırı kıyı değildir)
        self._coverage()
        # 1) bağlam dolguları
        for lid in by_role.get("sea", []):
            if not self._vec(lid).context_fallback:
                self._fill(lid, self.C["sea"], z=1, water=True)
        for lid in by_role.get("context_land", []):
            if not self._vec(lid).context_fallback:
                self._fill(lid, self.C["reference_land"], z=1)
        # 2) rölyef (yalnız bağlam; tematik renge çarpılmaz)
        for lid in by_role.get("hillshade", []):
            self._hillshade(lid)
        # 3) tematik
        self._thematic()
        # 4) iç su dolgusu (yalnız çalışma alanı DIŞINDA; alan içindeki su değerleri water_policy'ye göre gösterilir)
        self.inland_water_outside_drawn = False
        frame_poly = self._rect_display(self.map_box)
        for lid in by_role.get("inland_water", []):
            for g, _ in self._vec(lid).features:
                if g is None or g.IsEmpty():
                    continue
                outside = g.Difference(self.study_union)
                if outside is not None and not outside.IsEmpty():
                    vis = outside.Intersection(frame_poly)
                    if vis is not None and not vis.IsEmpty() and vis.GetArea() * self.mm_per_unit ** 2 > 0.05:
                        self.inland_water_outside_drawn = True
                    s, _q = display_simplify(outside, self.simplify_tol)
                    wp = geom_path(s)
                    self.ax.add_patch(PathPatch(wp, fc=self.C["inland_water"], ec="none", zorder=4))
                    self._water_pattern(self.ax, wp, units_per_mm=1.0 / self.mm_per_unit, z=4.05)
        self.context_visible = self._context_outside_visible()
        # 5) sınırlar
        for lid in by_role.get("inland_water", []):
            self._outline(lid, self.C["water_outline"], self.L["water_outline"], z=6)
        for lid in by_role.get("context_boundary", []):
            self._outline(lid, self.C["context_line"], self.L["context"], z=6)
        for lid in by_role.get("admin_neighborhood", []):
            self._outline(lid, self.C["neighborhood_line"], self.L["neighborhood"], z=7,
                          alpha=self.style["line_alpha"]["neighborhood"])
        for lid in by_role.get("admin_district", []):
            self._outline(lid, self.C["district_line"], self.L["district"], z=8,
                          alpha=self.style["line_alpha"]["district"])
        self._outline(sp["study_area_geometry_ref"], self.C["study_area_line"], self.L["study_area"], z=9)
        # 5) graticule
        G = self.style["graticule"]
        try:
            self.grat = geo.graticule(self.gf, self.frame, steps=G["candidate_steps_deg"], target=G["target_lines"],
                                      densify=G["densify_points"])
        except CartographyError as exc:
            self.grat = None
            self.sheet.blockers.append({"code": exc.code, "element": "graticule"})
        if self.grat:
            for kind in ("meridians", "parallels"):
                for line in self.grat[kind]:
                    for seg in line["segments"]:
                        a = np.asarray(seg)
                        ax.plot(a[:, 0], a[:, 1], color=self.C["graticule_line"], lw=lw(self.L["graticule"]),
                                alpha=self.style["line_alpha"]["graticule"], zorder=11, solid_capstyle="butt")
        # harita çerçevesi
        self.page.add_patch(Rectangle((mb[0], mb[1]), mb[2] - mb[0], mb[3] - mb[1], fill=False, ec=self.C["frame"],
                                      lw=lw(self.L["map_frame"]), zorder=21))
        self.sheet.record["geometry_display_qa"] = self.geom_qa

    def _coverage(self) -> None:
        """Bağlam dolgu katmanlarının (deniz, iç su, bağlam karası) kaynağın bildirdiği kapsamı. Kapsam dışı, çalışma
        alanı dışı görünür alan "bağlam verisi yok" olarak (açık nötr + ince 45° tarama) çizilir: kaynak kapsamının
        düz kenarı kıyı çizgisi gibi okunmaz. Hiçbir kıyı/deniz/yükseklik uydurulmaz, dönüşüm uygulanmaz."""
        self.uncovered = None
        self.fallback_sea_drawn: list[Any] = []
        recs, geoms, fallback = [], [], []
        for role in ("sea", "context_land", "inland_water"):
            for lid in self.by_role.get(role, []):
                v = self._vec(lid)
                if v.context_fallback:
                    fallback.append((lid, role))
                    continue
                cov = v.coverage
                if cov is None:
                    continue
                r = {**cov["record"], "layer_id": lid, "role": role}
                r.setdefault("coordinate_operation", "identity")
                recs.append(r)
                if cov.get("geometry") is not None:
                    geoms.append(_valid(cov["geometry"]))
        if not recs and not fallback:
            return
        out: dict[str, Any] = {"policy": self.style.get("context_coverage_policy"), "layers": recs,
                               "uncovered_visible_mm2": 0.0}
        if geoms or fallback:
            u = None
            if geoms:
                u = geoms[0].Clone()
                for g in geoms[1:]:
                    u = u.Union(g)
            frame_ring = _valid(self._frame_ring_display())
            unc = frame_ring.Difference(u) if u is not None else frame_ring.Clone()
            try:
                unc = unc.Difference(_valid(self.study_union))
            except RuntimeError:
                pass
            area = 0.0 if unc is None or unc.IsEmpty() else unc.GetArea() * self.mm_per_unit ** 2
            out["uncovered_by_primary_visible_mm2"] = round(area, 3)
            underlay = self.spec["presentation"].get("context_fallback_mode", "gap_only") == "underlay"
            if fallback and (area > 0.5 or underlay):
                unc = self._draw_fallback(fallback, unc, u, out, underlay=underlay)
                area = 0.0 if unc is None or unc.IsEmpty() else unc.GetArea() * self.mm_per_unit ** 2
            out["uncovered_visible_mm2"] = round(area, 3)
            if area > 0.5:
                self.uncovered = unc
                path = geom_path(unc)
                self.ax.add_patch(PathPatch(path, fc=self.C["context_no_coverage"], ec="none", zorder=0.5))
                self._hatch(self.ax, path, units_per_mm=1.0 / self.mm_per_unit, z=0.6)
                out["representation"] = "context_no_coverage fill + 45° hatch"
        self.sheet.record["context_coverage"] = out

    SEAM_CLOSURE_MM = 0.5

    def _draw_fallback(self, fallback: list[tuple[str, str]], gap: Any, primary: Any, out: dict[str, Any], *,
                       underlay: bool = False) -> Any:
        """Opt-in yedek bağlam (``context_fallback``): yalnız birincil bağlam kaynaklarının kapsamadığı, çalışma alanı
        dışı görünür boşlukta çizilir. Birincil geometri değiştirilmez/uzatılmaz; deniz rengi boşluğa yayılmaz, yalnız
        yedek kaynağın KENDİ geometrisi çizilir. Yedek kara, harita zemini ("idari alan dışı") renginde çizilir:
        karayı suyun yokluğundan çıkarmaz, kapsamı kanıtlar. Döner: iki kaynağın da kapsamadığı artık boşluk."""
        upm = 1.0 / self.mm_per_unit
        try:
            # dikiş kapatma bandı: birincil kaynağın bildirdiği kapsam (ör. sınırlayıcı kutu) çoğu kez kendi geometrisinin
            # kesim kenarından biraz geniştir; aradaki şerit hiçbir kaynakla dolmaz ve kıl çizgisi olarak görünür. Yedek,
            # boşluğun SEAM_CLOSURE_MM içine kadar birincil dolguların ALTINA çizilir (birincil geometri örtülmez).
            if underlay:
                # tek kaynaklı sürekli arka plan: çerçevenin çalışma alanı dışındaki tamamı; birincil bağlam üstte
                draw_clip = _valid(self._frame_ring_display()).Difference(_valid(self.study_union))
            else:
                draw_clip = _valid(gap.Buffer(self.SEAM_CLOSURE_MM * upm)).Intersection(
                    _valid(self._frame_ring_display()))
                draw_clip = draw_clip.Difference(_valid(self.study_union))
        except RuntimeError:
            draw_clip = gap
        covered = None
        fb_sea = None
        recs = []
        for lid, role in fallback:
            v = self._vec(lid)
            n_drawn = 0
            for g, _ in v.features:
                if g is None or g.IsEmpty():
                    continue
                try:
                    gv = _valid(g)
                    exact = gv.Intersection(gap)
                    vis = gv.Intersection(draw_clip)
                except RuntimeError:
                    continue
                if exact is not None and not exact.IsEmpty():
                    covered = exact.Clone() if covered is None else covered.Union(exact)
                    if role == "sea":
                        fb_sea = exact.Clone() if fb_sea is None else fb_sea.Union(exact)
                if vis is None or vis.IsEmpty():
                    continue
                s, _q = display_simplify(vis, self.simplify_tol)
                p = geom_path(s)
                if role == "sea":
                    self.ax.add_patch(PathPatch(p, fc=self.C["sea"], ec="none", zorder=0.9))
                    self._water_pattern(self.ax, p, units_per_mm=upm, z=0.95)
                    self.fallback_sea_drawn.append(vis)
                else:
                    self.ax.add_patch(PathPatch(p, fc=self.C["context_outside"], ec="none", zorder=0.9))
                n_drawn += 1
            cov = v.coverage or {}
            recs.append({**(cov.get("record") or {}), "layer_id": lid, "role": role, "drawn_parts": n_drawn,
                         "rendering": ("sea fill + water pattern" if role == "sea"
                                       else "map background colour (context_outside); no boundaries"),
                         "limitations": list(v.prov.limitations or [])})
        residual = gap if covered is None else gap.Difference(covered)
        if underlay:
            fb = {"layers": recs, "mode": "underlay",
                  "drawn_only_in": "frame − study area (one continuous background; primary context drawn on top)",
                  "overlap_with_primary": "primary context geometry is drawn above the fallback and never altered; "
                                          "no coverage-edge cut exists",
                  "fallback_covered_mm2": round((covered.GetArea() if covered is not None else 0.0)
                                                * self.mm_per_unit ** 2, 3)}
            fb["fallback_water_over_primary_land"] = self._underlay_over_primary_land(primary)
        else:
            fb = {"layers": recs, "mode": "gap_only", "drawn_only_in": "frame − primary context coverage − study area",
                  "overlap_with_primary": f"none visible: clipped to the primary coverage gap plus a "
                                          f"{self.SEAM_CLOSURE_MM} mm seam-closure band drawn beneath the primary fills "
                                          f"(closes the strip between a declared coverage edge and the primary "
                                          f"geometry's cut edge; primary geometry is never covered)",
                  "seam_closure_mm": self.SEAM_CLOSURE_MM,
                  "fallback_covered_mm2": round((covered.GetArea() if covered is not None else 0.0)
                                                * self.mm_per_unit ** 2, 3)}
        fb["transition_qa"] = self._transition_qa(gap, primary, fb_sea)
        out["fallback"] = fb
        return residual

    def _underlay_over_primary_land(self, primary: Any) -> dict[str, Any]:
        """Alt katman kipinde yedek denizin, birincil kaynağın kapsamı içinde ve birincil su dışında kalan (birincil
        kaynağa göre kara olan) görünür alanı: iki kıyı çizgisinin uyuşmazlığının ölçüsü. Kaydedilir, düzeltilmez."""
        if primary is None or not self.fallback_sea_drawn:
            return {"status": "not_applicable"}
        try:
            fs = None
            for g in self.fallback_sea_drawn:
                fs = _valid(g).Clone() if fs is None else fs.Union(_valid(g))
            over = fs.Intersection(_valid(primary))
            for role in ("sea", "inland_water"):
                for lid in self.by_role.get(role, []):
                    v = self._vec(lid)
                    if v.context_fallback:
                        continue
                    for g, _ in v.features:
                        if g is not None and not g.IsEmpty() and over is not None and not over.IsEmpty():
                            over = over.Difference(_valid(g))
        except RuntimeError as exc:
            return {"status": "not_computed", "reason": str(exc)}
        a = 0.0 if over is None or over.IsEmpty() else over.GetArea()
        parts = polygons_of(over) if a > 0 else []
        wmax = 0.0
        for p in parts:  # en geniş parçanın kabaca genişliği: 2·alan/çevre (ince şerit için yarı genişlik ×2)
            per = p.Boundary().Length()
            if per > 0:
                wmax = max(wmax, 2 * p.GetArea() / per)
        return {"status": "computed", "area_mm2": round(a * self.mm_per_unit ** 2, 3), "parts": len(parts),
                "max_strip_width_mm_approx": round(wmax * self.mm_per_unit, 3),
                "note": "fallback water visible inside the primary coverage where the primary source has no water "
                        "(coastline disagreement between sources); recorded, not corrected"}

    def _transition_qa(self, gap: Any, primary: Any, fb_sea: Any) -> dict[str, Any]:
        """Kaynak geçişi: birincil kapsam sınırının boşluğa değen kesiminde (dikiş) iki kaynağın deniz/kara
        sınıflaması karşılaştırılır. Uyuşmazlık uzunluğu kıyı çizgisi tutarsızlığının ölçüsüdür (düzeltilmez, kaydedilir)."""
        if primary is None:
            return {"status": "no_primary_coverage"}
        upm = 1.0 / self.mm_per_unit
        try:
            seam = _valid(primary).GetBoundary().Intersection(_valid(gap).Buffer(0.01 * upm))
        except RuntimeError as exc:
            return {"status": "not_computed", "reason": str(exc)}
        if seam is None or seam.IsEmpty():
            return {"status": "no_seam"}
        # karşılaştırma toleransı 0,25 mm (basılı çözünürlük): kapsam sınırı ve kıyı ayrı dönüştürüldüğünden tam çakışma
        # beklenmez; tolerans altındaki fark harita ölçeğinde görünmez
        tol = 0.25 * upm
        band = seam.Buffer(2 * tol)
        prim_sea = None
        for lid in self.by_role.get("sea", []):
            v = self._vec(lid)
            if v.context_fallback:
                continue
            for g, _ in v.features:
                if g is None or g.IsEmpty():
                    continue
                try:
                    c = _valid(g).Intersection(band)
                except RuntimeError:
                    continue
                if c is not None and not c.IsEmpty():
                    prim_sea = c if prim_sea is None else prim_sea.Union(c)

        def _len(a: Any) -> float:
            return 0.0 if a is None or a.IsEmpty() else a.Length()

        try:
            s_prim = seam.Intersection(prim_sea.Buffer(tol)) if prim_sea is not None else None
            s_fb = seam.Intersection(fb_sea.Intersection(band).Buffer(tol)) if fb_sea is not None else None
            if s_prim is not None and s_fb is not None:
                dis = _len(s_prim.SymDifference(s_fb))
            else:
                dis = _len(s_prim) + _len(s_fb)
        except RuntimeError as exc:
            return {"status": "not_computed", "reason": str(exc)}
        L = _len(seam)
        return {"status": "computed", "seam_length_display_units": round(L, 1),
                "seam_sea_primary_display_units": round(_len(s_prim), 1),
                "seam_sea_fallback_display_units": round(_len(s_fb), 1),
                "seam_sea_disagreement_display_units": round(dis, 1),
                "seam_sea_disagreement_mm": round(dis * self.mm_per_unit, 2),
                "disagreement_fraction_of_seam": round(dis / L, 4) if L > 0 else None,
                "comparison_tolerance_mm": 0.25,
                "note": "length along the primary-coverage edge where one source classifies sea and the other does "
                        "not; recorded, not corrected (no coastline is moved or fabricated)"}

    def _hatch(self, ax: Any, clip: MplPath | Rectangle, *, units_per_mm: float, z: float,
               bounds: Sequence[float] | None = None, color: str | None = None, width_mm: float | None = None,
               spacing_mm: float | None = None, direction: int = 1) -> None:
        """İnce ±45° tarama (fiziksel aralık mm cinsinden; küresel ızgaraya sabitlenmiş → deterministik).
        ``direction`` +1: kapsam dışı taraması (/), −1: monokrom işaret taraması (\\)."""
        from matplotlib.collections import LineCollection

        sp = (spacing_mm or self.SP["coverage_hatch_spacing"]) * units_per_mm * math.sqrt(2.0)
        if bounds is None:
            ext = clip.get_extents()
            bounds = (ext.x0, ext.y0, ext.x1, ext.y1)
        x0, y0, x1, y1 = bounds
        if direction == 0:  # yatay su çizgileri (monokrom su deseni); aralık = spacing_mm
            sp = sp / math.sqrt(2.0)
            k0, k1 = math.floor(y0 / sp), math.ceil(y1 / sp)
            segs = [[(x0, k * sp), (x1, k * sp)] for k in range(k0, k1 + 1)]
        elif direction > 0:  # y = x + k·sp
            k0, k1 = math.floor((y0 - x1) / sp) - 1, math.ceil((y1 - x0) / sp) + 1
            segs = [[(x0, x0 + k * sp), (x1, x1 + k * sp)] for k in range(k0, k1 + 1)]
        else:               # y = −x + k·sp
            k0, k1 = math.floor((y0 + x0) / sp) - 1, math.ceil((y1 + x1) / sp) + 1
            segs = [[(x0, -x0 + k * sp), (x1, -x1 + k * sp)] for k in range(k0, k1 + 1)]
        lc = LineCollection(segs, colors=color or self.C["coverage_hatch"],
                            linewidths=lw(width_mm or self.L["coverage_hatch"]), zorder=z, capstyle="butt")
        ax.add_collection(lc)
        if isinstance(clip, MplPath):
            cp = PathPatch(clip, fc="none", ec="none", transform=ax.transData)
        else:
            cp = clip
        lc.set_clip_path(cp)

    # --- monokrom yedek kodlama (işaret taraması) ---------------------------------------------------------------------
    SIGN_HATCH_SPACING_MM = 1.6
    SIGN_HATCH_WIDTH_MM = 0.18

    def _sign_hatch_style(self, rgba: Sequence[int]) -> dict[str, Any]:
        """Tarama rengi zeminin açıklığına göre (koyu zeminde açık, açık zeminde koyu çizgi) seçilir."""
        L = float(sym.cs.srgb_to_lab(np.asarray(rgba[:3], dtype=float) / 255.0)[0])
        return {"color": "#FFFFFF" if L < 50 else self.C["primary_ink"], "width_mm": self.SIGN_HATCH_WIDTH_MM,
                "spacing_mm": self.SIGN_HATCH_SPACING_MM, "direction": -1}

    def _raster_sign_hatch(self, rgba: np.ndarray, dr: Any) -> dict[str, Any] | None:
        """Monokrom sınıflı ıraksak haritada merkez altı sınıflara −45° çizgi deseni (yalnız görüntü pikselleri;
        sınıf, değer ve alan değişmez). Desen sayfa mm ızgarasına sabitlenir."""
        hatched = self.mapping.hatched_classes()
        if not hatched:
            return None
        h, w = rgba.shape[:2]
        mm_per_px = (self.map_box[2] - self.map_box[0]) / w
        period = max(3, int(round(self.SIGN_HATCH_SPACING_MM * math.sqrt(2.0) / mm_per_px)))
        width = max(1, int(round(self.SIGN_HATCH_WIDTH_MM * math.sqrt(2.0) / mm_per_px)))
        r, c = np.indices((h, w))
        stripe = ((r - c) % period) < width        # sağa giderken aşağı (satır artar) → sayfada "\" (vektörle aynı)
        n = 0
        for k in sorted(hatched):
            cls = next(x for x in self.mapping.classes if x.index == k)
            col = sym.hex_rgba(self._sign_hatch_style(cls.rgba)["color"])
            m = (dr.idx == k) & stripe & (rgba[..., 3] > 0)
            rgba[m] = col
            n += int((dr.idx == k).sum())
        return {**self.mapping.redundant_encoding, "display_cells_in_hatched_classes": n,
                "stripe_period_px": period, "stripe_width_px": width,
                "note": "pattern overlays display pixels only; class assignment, values and areas are unchanged"}

    def _sign_hatch_swatch(self, it: dict[str, Any], bounds: Sequence[float], rect: Rectangle) -> None:
        self._hatch(self.page, rect, units_per_mm=1.0, z=22.5, bounds=bounds, **self._sign_hatch_style(it["rgba"]))

    def _context_outside_visible(self) -> bool:
        """Çerçevede çalışma alanı, deniz, bağlam karası veya iç su ile örtülmeyen alan var mı (lejant dürüstlüğü)."""
        # rasterleştirilmiş sayım (0,25 mm hücre): neredeyse çakışan kıyı çizgilerinde GEOS topoloji hatalarına dayanıklı
        mb = self.map_box
        res_mm = 0.25
        nx = max(1, int(round((mb[2] - mb[0]) / res_mm))); ny = max(1, int(round((mb[3] - mb[1]) / res_mm)))
        ds = gdal.GetDriverByName("MEM").Create("", nx, ny, 1, gdal.GDT_Byte)
        fx0, fy0, fx1, fy1 = self.frame
        ds.SetGeoTransform((fx0, (fx1 - fx0) / nx, 0, fy1, 0, -(fy1 - fy0) / ny))
        ds.SetProjection(self.res.display_crs.ExportToWkt())
        # yedek kara harita zemini renginde çizilir → "idari alan dışı" olarak sayılır; yalnız çizilen yedek deniz örter
        geoms = [self.study_union] + [g for role in ("sea", "context_land", "inland_water")
                                      for lid in self.by_role.get(role, []) if not self._vec(lid).context_fallback
                                      for g, _ in self._vec(lid).features
                                      if g is not None and not g.IsEmpty()]
        geoms += list(getattr(self, "fallback_sea_drawn", []))
        if self.uncovered is not None:
            geoms.append(self.uncovered)  # kapsam dışı alan "çalışma alanı dışı" değil, "bağlam verisi yok"tur
        _ds, lyr = _mem_layer(geoms, self.res.display_crs)
        gdal.RasterizeLayer(ds, [1], lyr, burn_values=[1])
        uncovered = int((ds.ReadAsArray() == 0).sum())
        area_mm2 = uncovered * res_mm * res_mm * ((mb[2] - mb[0]) / (nx * res_mm)) * ((mb[3] - mb[1]) / (ny * res_mm))
        self.sheet.record["context_outside_visible_mm2"] = round(area_mm2, 3)
        self.sheet.record["context_outside_visible_method"] = f"rasterized coverage count at {res_mm} mm"
        return area_mm2 > 0.5

    def _vec(self, lid: str) -> VectorLayer:
        v = self.res.layers[lid]
        if not isinstance(v, VectorLayer):
            raise CartographyError("vector_layer_expected", lid)
        return v

    def _simplified_paths(self, lid: str) -> list[MplPath]:
        v = self._vec(lid)
        paths, agg = [], {"parts_in": 0, "parts_out": 0, "holes_in": 0, "holes_out": 0, "parts_kept_unsimplified": 0}
        for g, _ in v.features:
            if g is None or g.IsEmpty():
                continue
            s, q = display_simplify(g, self.simplify_tol)
            for k in agg:
                agg[k] += q[k]
            paths.append(geom_path(s))
        agg["tolerance_display_units"] = self.simplify_tol
        agg["tolerance_mm"] = 0.1
        self.geom_qa[lid] = agg
        return paths

    def _fill(self, lid: str, color: str, z: float, water: bool = False) -> None:
        for p in self._simplified_paths(lid):
            self.ax.add_patch(PathPatch(p, fc=color, ec="none", zorder=z))
            if water:
                self._water_pattern(self.ax, p, units_per_mm=1.0 / self.mm_per_unit, z=z + 0.05)

    WATER_PATTERN_SPACING_MM = 1.1
    WATER_PATTERN_WIDTH_MM = 0.12

    @property
    def mono_water(self) -> bool:
        return self.mapping.color_mode == "monochrome"

    def _water_pattern(self, ax: Any, clip: Any, *, units_per_mm: float, z: float,
                       bounds: Sequence[float] | None = None) -> None:
        """Monokrom: deniz/iç su bağlam dolgusu açıklık yanında yatay çizgi deseniyle de ayrılır (gri tematik
        rampayla açıklık çakışması suyu veriden ayırt edilemez kılmasın). Yalnız görüntü; geometri değişmez."""
        if not self.mono_water:
            return
        self._hatch(ax, clip, units_per_mm=units_per_mm, z=z, bounds=bounds, color=self.C["water_outline"],
                    width_mm=self.WATER_PATTERN_WIDTH_MM, spacing_mm=self.WATER_PATTERN_SPACING_MM, direction=0)

    def _outline(self, lid: str, color: str, width_mm: float, z: float, alpha: float = 1.0) -> None:
        for p in self._simplified_paths(lid):
            self.ax.add_patch(PathPatch(p, fc="none", ec=color, lw=lw(width_mm), zorder=z, alpha=alpha,
                                        joinstyle="round", capstyle="round"))

    def _hillshade(self, lid: str) -> None:
        dem = self.res.layers[lid]
        if not isinstance(dem, RasterLayer):
            raise CartographyError("hillshade_requires_raster", lid)
        R = self.style["relief"]
        op = next((o for o in self.res.operations if o["layer_id"] == lid), None)
        tmp = warp_to_frame(dem, self.res.display_crs, tuple(self.frame), 900, "average", operation=op) \
            if not hcrs.equivalent(dem.crs, self.res.display_crs) else dem
        hs = gdal.DEMProcessing("", tmp.ds, "hillshade", format="MEM", azimuth=R["azimuth_deg"],
                                altitude=R["altitude_deg"], zFactor=R["z_factor"], computeEdges=True)
        a = hs.ReadAsArray().astype(float)
        x0, dx, _, y0, _, dy = hs.GetGeoTransform()
        ext = (x0, x0 + dx * hs.RasterXSize, y0 + dy * hs.RasterYSize, y0)
        rgba = np.zeros(a.shape + (4,), dtype=np.uint8)
        v = np.clip(a, 0, 255).astype(np.uint8)
        rgba[..., 0] = rgba[..., 1] = rgba[..., 2] = v
        # rölyef yalnız çalışma alanı içinde (deniz/alan dışı gölgelenmez)
        mds = gdal.GetDriverByName("MEM").Create("", hs.RasterXSize, hs.RasterYSize, 1, gdal.GDT_Byte)
        mds.SetGeoTransform(hs.GetGeoTransform())
        mds.SetProjection(self.res.display_crs.ExportToWkt())
        _ds, lyr = _mem_layer([self.study_union], self.res.display_crs)
        gdal.RasterizeLayer(mds, [1], lyr, burn_values=[1])
        inside = mds.ReadAsArray().astype(bool)
        rgba[..., 3] = np.where((a > 0) & inside, int(255 * R["hillshade_alpha"]), 0)
        self.ax.imshow(rgba, extent=ext, interpolation="none", zorder=2, origin="upper")
        self.sheet.record["hillshade"] = {"layer_id": lid, "source_sha256": dem.prov.content_sha256,
                                          "policy": R["policy"], "clip": "study_area",
                                          "surface_model_note":"DSM includes buildings and vegetation (not terrain)"}

    def _thematic(self) -> None:
        th_lay = self.spec["spatial"]["thematic_layers"][0]
        th = self.res.layers[th_lay["layer_id"]]
        masks_spec = self.spec["masks"]
        if isinstance(th, RasterLayer):
            px = int(round((self.map_box[2] - self.map_box[0]) * MM * self.target_dpi))
            op = next((o for o in self.res.operations if o["layer_id"] == th.layer_id), None)
            masks = {}
            for role in ("valid_data_mask", "quality_exclusion_mask"):
                mid = masks_spec.get(role)
                if mid and mid != "not_applicable":
                    masks[role] = self.res.layers[mid]
            precoded = None
            if op and op["kind"] != "identity":
                if self.mapping.kind in ("classified", "categorical"):
                    # sınıflar kaynak kafeste belirlenir (maskeler kaynakta), sınıf kodları çoğunlukla taşınır
                    codes, precoded = classify_to_codes(th, self.mapping, masks)
                    th = warp_codes_to_frame(codes, self.res.display_crs, tuple(self.frame), px, op)
                    masks = {}
                    resample = "mode (source-grid class codes)"
                else:
                    for role, m in masks.items():  # maske sözleşmesi: tematik kaynakla aynı kafes
                        if not th.same_grid(m):
                            raise CartographyError("mask_grid_mismatch", role)
                    resample = "average"
                    th = warp_to_frame(th, self.res.display_crs, tuple(self.frame), px, resample, operation=op)
                    # maskeler tematik çıktı kafesine birebir (en yakın komşu) taşınır
                    masks = {role: warp_mask_to_grid(m, th, next((o for o in self.res.operations
                                                                  if o["layer_id"] == m.layer_id), op))
                             for role, m in masks.items()}
                self.sheet.record["thematic_reprojection"] = {
                    "resampling": resample, "operation": op["kind"],
                    "selected_operation": (op.get("selected") or {}).get("name"),
                    "mask_resampling": "near (to thematic output grid)" if precoded is None else "applied at source grid"}
            vmask: dict[str, Any] = {"outside_domain": None, "water": None, "surface": None}
            if masks_spec["outside_domain_policy"] == "show_as_outside_domain":
                vmask["outside_domain"] = self.study_union
            if masks_spec["water_policy"] == "masked_as_water":
                wl = self.by_role.get("inland_water", [])
                if not wl:
                    raise CartographyError("water_mask_layer_required")
                vmask["water"] = self._vec(wl[0]).union()
            psm = masks_spec["physical_surface_mask"]
            if isinstance(psm, dict) and masks_spec["unknown_surface_policy"] == "show_as_unknown":
                vmask["surface"] = self._vec(psm["layer_id"]).union()
            dr = display_raster(th, tuple(self.frame), px, self.mapping, masks=masks, vector_masks=vmask,
                                precoded=precoded)
            # analiz alanı dışı: saydam; altında bağlam katmanları (deniz, kara, çerçeve dışı dolgu) görünür.
            # Böylece alan dışı hücreler denizi/karayı örtmez; lejant görünen bağlam dolgusunu açıklar.
            rgba = dr.rgba.copy()
            rgba[dr.state == sym.OUTSIDE_DOMAIN, 3] = 0
            hatch_rec = self._raster_sign_hatch(rgba, dr)
            if hatch_rec:
                self.sheet.record["redundant_encoding"] = hatch_rec
            self.ax.imshow(rgba, extent=dr.extent, interpolation="none", zorder=3, origin="upper",
                           resample=False)
            self.display = dr
            stats = {k: v for k, v in dr.stats.items() if k != "sample"}
            self.sheet.record["thematic"] = {"layer_id": th.layer_id, "type": "raster", "grid": th.grid_record(),
                                             "display": stats, "target_dpi": self.target_dpi,
                                             "outside_domain_display": "transparent over context layers"}
            self.present_states = set(dr.stats["display_counts"]) - {"outside_domain"}
        else:
            vf = th_lay.get("value_field")
            if not vf:
                raise CartographyError("value_field_required_for_vector_thematic")
            vals, geoms = [], []
            for g, a in th.features:
                if g is None:
                    continue
                v = a.get(vf)
                vals.append(np.nan if v is None else float(v)); geoms.append(g)
            arr = np.asarray(vals, dtype=float)
            state = np.where(np.isfinite(arr), sym.VALID, sym.NODATA).astype(np.uint8)
            idx, state = self.mapping.classify(arr, state)
            rgba = self.mapping.colorize(idx, state)
            self.class_area: dict[str, float] = {}
            for g, i in zip(geoms, idx):
                if int(i) >= 0 and ogr.GT_Flatten(g.GetGeometryType()) != ogr.wkbPoint:
                    self.class_area[str(int(i))] = self.class_area.get(str(int(i)), 0.0) + g.GetArea()
            hatched = self.mapping.hatched_classes()
            n_hatched = n_points_unencoded = 0
            for g, c, i in zip(geoms, rgba, idx):
                s, _ = display_simplify(g, self.simplify_tol)
                if th_lay["kind"] == "point":
                    pts = [(g.GetX(), g.GetY())]
                    self.ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=(2.2 * PT_PER_MM) ** 2,
                                    c=[c / 255.0], edgecolors=self.C["primary_ink"], linewidths=0.3, zorder=4)
                    n_points_unencoded += int(int(i) in hatched)
                else:
                    path = geom_path(s)
                    self.ax.add_patch(PathPatch(path, fc=c / 255.0, ec="none", zorder=3))
                    if int(i) in hatched:
                        self._hatch(self.ax, path, units_per_mm=1.0 / self.mm_per_unit, z=3.2,
                                    **self._sign_hatch_style(c))
                        n_hatched += 1
            if hatched:
                self.sheet.record["redundant_encoding"] = {**self.mapping.redundant_encoding,
                                                           "features_marked": n_hatched,
                                                           "points_without_redundant_encoding": n_points_unencoded}
            self.display = None
            # yerleşim ızgarası için tematik geometri (nokta: işaret yarıçapı kadar tamponlu)
            r_pt = 1.1 / self.mm_per_unit
            self.thematic_geoms = [g.Buffer(r_pt) if ogr.GT_Flatten(g.GetGeometryType()) == ogr.wkbPoint else g
                                   for g in geoms]
            self.present_states = {sym.STATE_NAMES[int(s)] for s in np.unique(state)}
            fin = arr[np.isfinite(arr)]
            self.sheet.record["thematic"] = {"layer_id": th.layer_id, "type": "vector", "features": len(geoms),
                                             "value_field": vf,
                                             "source_min": float(fin.min()) if fin.size else None,
                                             "source_max": float(fin.max()) if fin.size else None,
                                             "source_counts": {"valid": int(fin.size),
                                                               "nodata": int(arr.size - fin.size)},
                                             "display_classes": sorted(int(x) for x in np.unique(idx[idx >= 0]))}

    # --- panel: konum haritası, lejant, bilgi ---------------------------------------------------------------------------
    def _panel(self) -> None:
        """Sağ panel: üstte konum haritası, altında lejant, en altta kısa kaynak/izdüşüm. Kutu yükseklikleri
        içerikten gelir (boş çerçeve yok); artan yer lejant ile bilgi bloğu arasında çerçevesiz kalır."""
        px0, py0, px1, py1 = self.panel_box
        pad = self.SP["panel_padding"]
        y = py1
        plan = self._locator_plan(px1 - px0)
        if plan is not None:
            loc_box = [px0, y - plan["height"], px1, y]
            self._country_locator(loc_box, plan)
            self.sheet.boxes["locator"] = loc_box
            y = loc_box[1] - self.SP["block_gap"]
        else:
            loc_h = (px1 - px0) * self.lay.get("locator_height_fraction", 0.62)
            loc_box = [px0, y - loc_h, px1, y]
            if self._locator(loc_box):  # yoksa yer bırakılmaz; engelleyici kaydedilir (sahte öğe çizilmez)
                self.sheet.boxes["locator"] = loc_box
                y = loc_box[1] - self.SP["block_gap"]
        # bilgi bloğu (alttan): çerçevesiz, ince ayırıcı çizgiyle; yükseklik içerikten
        info_lines = self._info_lines(px1 - px0)
        info_h = sum(self.line_h(e) for _, e in info_lines) + 1.2
        info_box = [px0, py0, px1, py0 + info_h]
        self.sheet.boxes["info"] = info_box
        self.page.plot([px0, px1], [info_box[3] + 0.6] * 2, color=self.C["frame"], lw=lw(self.L["panel_rule"]),
                       zorder=20, solid_capstyle="butt")
        ty = info_box[3]
        for s, el in info_lines:
            ty -= self.line_h(el)
            self.text(px0, ty + 0.25 * self.line_h(el), s, el, container="info",
                      color=self.C["primary_ink"] if el == "panel_heading" else self.C["secondary_ink"])
        # lejant: içerik yüksekliğinde. Önce ölçülür (deneme çizimi geri alınır), sonra konum haritası ile bilgi
        # bloğu arasındaki boşluk lejantın üstüne ve altına EŞİT bölünür (tek büyük boşluk yerine dengeli panel).
        limit = info_box[3] + self.SP["block_gap"]
        pt = self._rollback_point()
        bottom = self._legend([px0, limit, px1, y])
        leg_h = y - bottom
        self._rollback(pt)
        free = max(0.0, (y - limit) - leg_h)
        top = y - free / 2.0
        bottom = self._legend([px0, limit, px1, top])
        leg_box = [px0, bottom, px1, top]
        self.sheet.boxes["legend"] = leg_box
        self.page.add_patch(Rectangle((leg_box[0], leg_box[1]), px1 - px0, leg_box[3] - leg_box[1], fill=False,
                                      ec=self.C["frame"], lw=lw(self.L["panel_frame"]), zorder=20))
        self.sheet.record["panel_layout"] = {"policy": "content_height_balanced",
                                             "free_mm": round(free, 3), "gap_above_legend_mm": round(free / 2 + self.SP["block_gap"], 3),
                                             "gap_below_legend_mm": round(bottom - limit + self.SP["block_gap"], 3)}

    def _rollback_point(self) -> dict[str, Any]:
        p = self.page
        return {"patches": len(p.patches), "lines": len(p.lines), "texts": len(p.texts),
                "collections": len(p.collections), "images": len(p.images), "sheet_texts": len(self.sheet.texts),
                "blockers": len(self.sheet.blockers), "findings": len(self.sheet.findings),
                "record": {k: self.sheet.record.get(k) for k in ("legend", "legend_colorbar")},
                "tp_panel_box": self.tp.get("panel_box")}

    def _rollback(self, pt: dict[str, Any]) -> None:
        """Ölçüm amaçlı deneme çiziminin tüm izlerini kaldırır (sanatçılar, metin kutuları, kayıtlar)."""
        p = self.page
        for coll, n in ((p.patches, pt["patches"]), (p.lines, pt["lines"]), (p.texts, pt["texts"]),
                        (p.collections, pt["collections"]), (p.images, pt["images"])):
            for a in list(coll)[n:]:
                a.remove()
        del self.sheet.texts[pt["sheet_texts"]:]
        del self.sheet.blockers[pt["blockers"]:]
        del self.sheet.findings[pt["findings"]:]
        for k, v in pt["record"].items():
            if v is None:
                self.sheet.record.pop(k, None)
            else:
                self.sheet.record[k] = v
        self.tp["panel_box"] = pt["tp_panel_box"]

    def _info_lines(self, width: float) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        rec = hcrs.record(self.res.display_crs.ExportToWkt(["FORMAT=WKT2_2019"]))
        method = rec.get("projection_method") or ("Geographic 2D" if self.res.display_crs.IsGeographic() else None)
        mname = self.tr.t(f"projection.{method}")
        datum = rec["datum"]["name"] or ""
        parts = [mname]
        cm = (rec.get("parameters") or {}).get("Longitude of natural origin") or \
             (rec.get("parameters") or {}).get("Longitude of origin")
        if cm is not None:
            parts.append(self.tr.t("panel.central_meridian", v=self.tr.degree(float(cm["value"]), "lon", 1 if float(cm["value"]) % 1 else 0)))
        auth = rec.get("authority")
        code = f"{auth['authority']}:{auth['code']}" if auth else None
        self.sheet.record["projection_text"] = {"method": method, "datum": datum, "authority_code": code,
                                                "central_meridian": cm}
        key = "tr" if self.locale.startswith("tr") else "en"
        # paftada kısa metin: izdüşüm + datum (+ yalnız doğrulanmış yetkili kod); ayrıntı manifest ve altyazıdadır.
        # graticule koordinatları görüntü CRS'inin KENDİ coğrafi tabanındadır (datum dönüşümü yok).
        dshort = self.tr.t(f"datum.{datum}") if datum and self.tr.has(f"datum.{datum}") else datum
        proj = ", ".join(parts) + (f" · {dshort}" if dshort else "") + (f" · {code}" if code else "")
        self.sheet.record["projection_text"]["on_sheet"] = proj
        self.sheet.record["projection_text"]["authority_code_policy"] = \
            "shown only when the display CRS carries a verified authority code; otherwise omitted on the sheet"
        src = "; ".join(self._sheet_sources(key))
        if self.lay.get("info_style") == "compact":
            for ln in self.wrap(self.tr.t("panel.projection") + ": " + proj, "panel_text", width):
                out.append((ln, "panel_text"))
            for ln in self.wrap(self.tr.t("panel.source") + ": " + src, "panel_text", width):
                out.append((ln, "panel_text"))
            return out
        out.append((self.tr.t("panel.projection"), "panel_heading"))
        for ln in self.wrap(proj, "panel_text", width):
            out.append((ln, "panel_text"))
        out.append((self.tr.t("panel.source"), "panel_heading"))
        for ln in self.wrap(src, "panel_text", width):
            out.append((ln, "panel_text"))
        return out

    def _sheet_sources(self, key: str) -> list[str]:
        """Paftadaki kaynak satırları. Otomatik "<kod>: sağlayıcı doğrulanmamış" satırı, aynı kodu VE doğrulanmamış
        durumu zaten açıkça yazan bir kaynak satırı varsa paftada tekrarlanmaz (bilgi kaybı yok: kod ve durum
        paftada kalır). Manifest ve altyazı tam listeyi korur."""
        from .resolve import UNVERIFIED_PROVIDER, UNVERIFIED_STEM
        ents = [a[key] for a in self.res.attribution]
        ident = getattr(self.res, "spec", {}).get("identity", {})
        if key == "en" and (ident.get("analysis_stage"), ident.get("study_area_id")) == ("CP03", "istanbul"):
            ents = [e.replace("İstanbul Büyükşehir Belediyesi Coğrafi Bilgi Sistemi Müdürlüğü","Istanbul Metropolitan Municipality, Geographic Information System Directorate") for e in ents]
        suffix, stem = f": {UNVERIFIED_PROVIDER[key]}", UNVERIFIED_STEM[key]
        out, omitted = [], []
        for i, e in enumerate(ents):
            if e.endswith(suffix):
                code = e[: -len(suffix)]
                pat = re.compile(rf"(?<![\w]){re.escape(code)}(?![\w])")
                if code and any(j != i and pat.search(o) and stem in o for j, o in enumerate(ents)):
                    omitted.append(e)
                    continue
            out.append(e)
        self.sheet.record["source_text"] = {
            "policy": "automatic unverified-provider lines are not repeated when another source line already names "
                      "the same dataset code and states that it is unverified; manifest and caption keep all entries",
            "shown": out, "omitted_as_redundant": omitted}
        return out

    # --- lejant ---------------------------------------------------------------------------------------------------------
    def _fmt(self, v: float, d: int) -> str:
        return self.tr.number(v, d)

    def legend_items(self) -> list[dict[str, Any]]:
        m = self.mapping
        items: list[dict[str, Any]] = []
        if m.kind == "classified":
            edges = [c.upper for c in m.classes if c.upper is not None] + [c.lower for c in m.classes if c.lower is not None]
            d = decimals_for(sorted(set(edges)))
            for c in m.classes:
                if c.lower is None:
                    lab = self.tr.t("legend.interval_first", b=self._fmt(c.upper, d))
                elif c.upper is None:
                    lab = self.tr.t("legend.interval_last", a=self._fmt(c.lower, d))
                elif c.lower_closed:
                    lab = self._closed_label(c.lower, c.upper, d)
                else:
                    lab = self.tr.t("legend.interval_mid", a=self._fmt(c.lower, d), b=self._fmt(c.upper, d))
                items.append({"type": "swatch", "rgba": list(c.rgba), "label": lab, "class_index": c.index,
                              **({"hatch": "sign"} if c.index in m.hatched_classes() else {})})
        elif m.kind == "categorical":
            for c in m.classes:
                items.append({"type": "swatch", "rgba": list(c.rgba), "label": self.tr.t(c.label_key),
                              "class_index": c.index})
        else:
            items.append({"type": "colorbar"})
        for code in (sym.UNDER, sym.OVER):
            if sym.STATE_NAMES[code] in self.present_states and m.under_over_policy == "distinct_out_of_range":
                lim = m.norm.get("vmin") if code == sym.UNDER else m.norm.get("vmax")
                d = decimals_for([lim]) if lim is not None else 1
                key = "legend.out_of_range_low" if code == sym.UNDER else "legend.out_of_range_high"
                items.append({"type": "swatch", "rgba": list(m.special[code]), "label": self.tr.t(key, v=self._fmt(lim, d)),
                              "state": sym.STATE_NAMES[code]})
        for code, key in sym.STATE_LEGEND_KEYS.items():
            if sym.STATE_NAMES[code] in self.present_states:
                items.append({"type": "swatch", "rgba": list(m.special[code]), "label": self.tr.t(key),
                              "state": sym.STATE_NAMES[code]})
        concise = self.spec["presentation"].get("legend_variant", "standard") == "concise"
        if self.by_role.get("sea"):
            items.append({"type": "swatch", "rgba": list(sym.hex_rgba(self.C["sea"])),
                          "label": self.tr.t("fill.sea" if concise else "fill.sea_context"), "state": "context_sea",
                          **({"hatch": "water"} if self.mono_water else {})})
        if self.by_role.get("inland_water") and getattr(self, "inland_water_outside_drawn", True):
            items.append({"type": "swatch", "rgba": list(sym.hex_rgba(self.C["inland_water"])),
                          "label": self.tr.t("fill.inland_water" if concise else "fill.inland_water_context"),
                          "state": "context_inland_water",
                          **({"hatch": "water"} if self.mono_water else {})})
        if self.context_visible:
            items.append({"type": "swatch", "rgba": list(sym.hex_rgba(self.C["context_outside"])),
                          "label": self.tr.t(self._study_area_keys()[1]), "state": "context_outside"})
        if getattr(self, "uncovered", None) is not None:
            items.append({"type": "swatch", "rgba": list(sym.hex_rgba(self.C["context_no_coverage"])),
                          "label": self.tr.t("fill.context_no_coverage"), "state": "context_no_coverage",
                          "hatch": "coverage"})
        items.append({"type": "line", "role": "study_area",
                      "label": self.tr.t(self._study_area_keys()[0])})
        if concise:
            # açık iç sınır çizgisi tematik renk örneği üstünde gösterilmez (renk sınıfı gibi okunur): nötr koyu zemin
            backing = [int(v) for v in sym.hex_rgba(self.C["secondary_ink"])]
            basis = "neutral contrast backing (style secondary_ink); not a data colour"
        else:
            backing, basis = self._representative_rgba()
        if self.by_role.get("admin_district"):
            items.append({"type": "line", "role": "district", "label": self.tr.t("line.district"),
                          "backing_rgba": backing, "backing_basis": basis})
        if self.by_role.get("admin_neighborhood"):
            items.append({"type": "line", "role": "neighborhood", "label": self.tr.t("line.neighborhood"),
                          "backing_rgba": backing, "backing_basis": basis})
        return items

    def _data_coverage(self) -> bool:
        """MapSpec beyanı: çalışma alanı katmanı tematik sonucun veri kapsamıdır (idari/analiz sınırı değil)."""
        return self.spec["presentation"].get("study_area_semantics", "study_area") == "data_coverage"

    def _study_area_keys(self) -> tuple[str, str]:
        """Çalışma alanı çizgisi ve dış dolgu lejant anahtarları, MapSpec'in beyan ettiği anlama göre."""
        sem = self.spec["presentation"].get("study_area_semantics", "study_area")
        return {"data_coverage": ("line.data_coverage", "fill.context_outside_data_coverage"),
                "administrative_boundary": ("line.administrative_boundary", "fill.context_outside_administrative"),
                }.get(sem, ("line.study_area", "fill.context_outside"))

    def _representative_rgba(self) -> tuple[list[int], str]:
        """İç sınır çizgilerinin haritada üstüne çizildiği tematik yüzeyin temsilî rengi: görüntüde en çok hücre
        kaplayan sınıf (yoksa orta sınıf / renk ölçeğinin ortası). Çizgi örneği bu zemin üstünde gösterilir."""
        m = self.mapping
        counts = ((getattr(self, "display", None) and self.display.stats.get("class_counts"))
                  or getattr(self, "class_area", None) or {})
        if m.kind in ("classified", "categorical") and m.classes:
            if counts:
                k = max(sorted(counts), key=lambda c: counts[c])
                c = next((c for c in m.classes if str(c.index) == str(k)), None)
                if c is not None:
                    return [int(v) for v in c.rgba], f"dominant displayed class by area (index {c.index})"
            c = m.classes[len(m.classes) // 2]
            return [int(v) for v in c.rgba], f"middle class (index {c.index})"
        row = m.lut[len(m.lut) // 2]
        return [int(v) for v in row], "colour-scale midpoint"

    def _closed_label(self, a: float, b: float, d: int) -> str:
        # alt sınırı kapalı ilk sınıf: [a, b] → "≥ a ve ≤ b" / "≥ a and ≤ b"
        mid = self.tr.t("legend.interval_mid", a=self._fmt(a, d), b=self._fmt(b, d))
        return "≥" + mid[1:]

    def _line_style(self, role: str) -> dict[str, Any]:
        st = {"study_area": (self.C["study_area_line"], self.L["study_area"], 1.0),
              "district": (self.C["district_line"], self.L["district"], self.style["line_alpha"]["district"]),
              "neighborhood": (self.C["neighborhood_line"], self.L["neighborhood"], self.style["line_alpha"]["neighborhood"]),
              "inland_water": (self.C["water_outline"], self.L["water_outline"], 1.0)}[role]
        return {"color": st[0], "lw": lw(st[1]), "alpha": st[2]}

    def _legend(self, box: list[float]) -> float:
        """Lejant içeriğini ``box`` üst kenarından çizer; ``box[1]`` alt sınırdır. Döner: içeriğin alt kenarı."""
        pad = self.SP["panel_padding"]
        x0, y0, x1, y1 = box
        q = self.spec["semantics"]
        unit = self.tr.t(f"unit.{q['unit']}")
        title = self.tr.t(f"quantity.{q['quantity_kind']}") + (f" ({unit})" if unit else "")
        y = y1 - pad
        tl = self.wrap(title, "legend_title", x1 - x0 - 2 * pad)
        for ln in tl:
            y -= self.line_h("legend_title")
            self.text(x0 + pad, y + 0.25 * self.line_h("legend_title"), ln, "legend_title", container="legend")
        y -= 1.2
        items = self.legend_items()
        sw, sh, gap = self.SP["legend_swatch_w"], self.SP["legend_swatch_h"], self.SP["legend_row_gap"]
        row = sh + gap
        avail = y - (y0 + pad)
        full_w = x1 - x0 - 2 * pad
        reserve_tools = self.tp["choice"] is None and self.tp["block_w"] <= full_w
        if reserve_tools:
            # kuzey oku + ölçek için lejant çerçevesinin altında yer ayrılır (çerçevede veri örtmeyen yer yok)
            avail -= self.tp["block_h"] + 2.0
        has_cbar = any(it["type"] == "colorbar" for it in items)
        n_rows = sum(1 for it in items if it["type"] != "colorbar")
        # sürekli renk çubuğu: yer varsa daha uzun ve geniş (belirginlik); yoksa önceki asgari boyut
        cbar_rows = float(self.SP.get("colorbar_rows", 6.5))
        if has_cbar and cbar_rows * row + n_rows * row > avail:
            cbar_rows = 6.5
        cbar_h = row * cbar_rows if has_cbar else 0.0
        cbar_w = sw * float(self.SP.get("colorbar_width_factor", 1.0))
        needed = cbar_h + n_rows * row
        lab_w = max((self.measure(it["label"], "legend_label")[0] for it in items if it["type"] != "colorbar"),
                    default=0.0)
        fit_two = (not has_cbar) and sw + self.SP["legend_label_gap"] + lab_w <= full_w / 2 - 1.0
        cols, mode = 1, "single_column"
        if needed > avail:
            if fit_two and math.ceil(n_rows / 2) * row <= avail:
                cols, mode = 2, "two_columns"
            else:
                # sıkıştırma: satır yüksekliği yazı yüksekliğinin altına inmez (okunurluk), sığmazsa engelleyici
                row_min = self.F["legend_label"] / PT_PER_MM * 1.15  # %115 satır aralığı (okunurluk alt sınırı)
                new_row = (avail - cbar_h) / max(1, n_rows)
                if new_row >= row_min:
                    sh = sh * new_row / row
                    gap = new_row - sh
                    row, mode = new_row, "compacted_rows"
                else:
                    self.sheet.blockers.append({"code": "legend_overflow", "element": "legend",
                                                "needed_mm": round(needed, 1), "available_mm": round(avail, 1)})
        col_w = full_w / cols
        per_col = math.ceil(len(items) / cols)
        self.sheet.record["legend"] = {"items": items, "columns": cols, "layout_mode": mode,
                                       "row_height_mm": round(row, 3), "mapping_id": self.mapping.mapping_id()}
        start_y = y
        lowest = y
        for n, it in enumerate(items):
            c = n // per_col if cols == 2 else 0
            if cols == 2 and n % per_col == 0:
                y = start_y
            xs = x0 + pad + c * col_w
            if it["type"] == "colorbar":
                y = self._colorbar(xs, y, cbar_w, cbar_h - gap)
                lowest = min(lowest, y)
                continue
            y -= row
            if it["type"] == "swatch":
                rgba = np.asarray(it["rgba"]) / 255.0
                rect = Rectangle((xs, y + gap / 2), sw, sh, fc=rgba, ec=self.C["secondary_ink"], lw=lw(0.08), zorder=22)
                self.page.add_patch(rect)
                if it.get("hatch") == "coverage":
                    self._hatch(self.page, rect, units_per_mm=1.0, z=22.5,
                                bounds=(xs, y + gap / 2, xs + sw, y + gap / 2 + sh))
                elif it.get("hatch") == "sign":
                    self._sign_hatch_swatch(it, (xs, y + gap / 2, xs + sw, y + gap / 2 + sh), rect)
                elif it.get("hatch") == "water":
                    self._water_pattern(self.page, rect, units_per_mm=1.0, z=22.5,
                                        bounds=(xs, y + gap / 2, xs + sw, y + gap / 2 + sh))
            else:
                ls = self._line_style(it["role"])
                if it.get("backing_rgba") is not None:
                    # haritadaki çizgi tematik yüzey üstünde çizilir: örnek aynı çizgiyi temsilî tematik renk üstünde
                    # gösterir (kalınlık, renk, saydamlık haritayla birebir)
                    self.page.add_patch(Rectangle((xs, y + gap / 2), sw, sh, fc=np.asarray(it["backing_rgba"]) / 255.0,
                                                  ec="none", zorder=22))
                self.page.plot([xs, xs + sw], [y + gap / 2 + sh / 2] * 2, color=ls["color"], lw=ls["lw"],
                               alpha=ls["alpha"], zorder=23, solid_capstyle="butt")
                it["line_style"] = {"color": ls["color"], "width_mm": round(ls["lw"] / PT_PER_MM, 4),
                                    "alpha": ls["alpha"]}
            self.text(xs + sw + self.SP["legend_label_gap"], y + gap / 2 + sh / 2, it["label"], "legend_label",
                      va="center_baseline", container="legend")
            it["swatch_box_mm"] = [round(xs, 3), round(y + gap / 2, 3), round(xs + sw, 3), round(y + gap / 2 + sh, 3)]
            lowest = min(lowest, y)
        y = lowest
        if reserve_tools:
            ty = y - 2.0 - self.tp["block_h"]
            self.tp["panel_box"] = [x0 + pad, ty, x0 + pad + self.tp["block_w"], ty + self.tp["block_h"]]
            y = ty
        return y - pad

    def _season_bar(self, x: float, w: float, y0: float, ytop: float, ticks, colors) -> float:
        """Ayrık sezon sayısı lejantı: eşit yükseklikli kutular; sığmazsa her ikinci tamsayı etiketlenir."""
        cols = np.asarray(colors)
        n = len(ticks)
        if n < 2 or cols.ndim != 2 or cols.shape != (n, 4) or cols.dtype != np.uint8:
            raise CartographyError("season_bar_invalid_input: ticks/colors mismatch")
        if list(ticks) != list(range(n)) or any(int(v) != v for v in ticks):
            raise CartographyError("season_bar_invalid_ticks: expected integers 0..vmax")
        h = ytop - y0
        bin_h = h / n
        need = self.line_h("legend_label")
        if h <= 0:
            raise CartographyError(f"season_bar_insufficient_space: non-positive height {h:.2f} mm")
        if bin_h + 1e-9 >= need:
            step = 1
        elif (n - 1) % 2 == 0 and 2 * bin_h + 1e-9 >= need:
            # her ikinci tamsayı, iki uç nokta dahil (vmax çift)
            step = 2
        else:
            raise CartographyError(
                f"season_bar_insufficient_space: {n} classes need {need * n:.2f} mm "
                f"(every second label needs {need * (n - 1) / 2:.2f} mm for even maximum), available {h:.2f} mm")
        labelled = list(range(0, n, step))
        # origin='upper': ilk satır üstte; yüksek sayı üstte olsun diye satırlar ters çevrilir
        img = cols[::-1][:, None, :]
        self.page.imshow(img, extent=(x, x + w, y0, ytop), origin="upper", interpolation="none", zorder=22,
                         aspect="auto")
        self.page.add_patch(Rectangle((x, y0), w, h, fill=False, ec=self.C["secondary_ink"], lw=lw(0.1), zorder=23))
        for k in labelled:
            yy = y0 + (k + 0.5) * bin_h
            self.page.plot([x + w, x + w + 1.0], [yy, yy], color=self.C["secondary_ink"], lw=lw(0.12), zorder=23)
            self.text(x + w + 1.8, yy, str(int(k)), "legend_label", va="center_baseline", container="legend")
        self.sheet.record.setdefault("legend_colorbar", {"ticks": labelled, "labelled_ticks": labelled, "box_mm": [x, y0, x + w, ytop],
                                                         "discrete_classes": n})
        return y0 - 1.0

    def _colorbar(self, x: float, ytop: float, w: float, h: float) -> float:
        m = self.mapping
        lut = m.lut[::-1][:, None, :]  # üstte yüksek değer
        # üst uç üçgeni ve üst etiketin yarısı ayrılan yuvanın içinde kalır (lejant başlığına değmez)
        tri_h = 2.2 if m.under_over_policy == "extend_end_colors" else 0.0
        pad_top = max(tri_h + 0.8, self.line_h("legend_label") / 2 + 0.3)
        ytop -= pad_top
        h -= pad_top
        y0 = ytop - h
        key = _season_key(self.spec, m.lut, m.norm["vmin"], m.norm["vmax"])
        if key is not None:
            return self._season_bar(x, w, y0, ytop, *key)
        self.page.imshow(np.repeat(lut, 2, axis=1), extent=(x, x + w, y0, ytop), interpolation="none", zorder=22,
                         aspect="auto")
        self.page.add_patch(Rectangle((x, y0), w, h, fill=False, ec=self.C["secondary_ink"], lw=lw(0.1), zorder=23))
        n = m.norm
        vmin, vmax = n["vmin"], n["vmax"]
        ticks = self._ticks(vmin, vmax, n)
        if self.spec["presentation"].get("legend_range_endpoints") and n["type"] != "log":
            ticks = self._with_endpoints(ticks, vmin, vmax)
        d = decimals_for(ticks)
        for v in ticks:
            if n["type"] == "log":
                t = (math.log10(v) - math.log10(vmin)) / (math.log10(vmax) - math.log10(vmin))
            elif n["type"] == "diverging":
                c = n["center"]
                t = 0.5 * (v - vmin) / (c - vmin) if v <= c else 0.5 + 0.5 * (v - c) / (vmax - c)
            else:
                t = (v - vmin) / (vmax - vmin)
            yy = y0 + t * h
            self.page.plot([x + w, x + w + 1.0], [yy, yy], color=self.C["secondary_ink"], lw=lw(0.12), zorder=23)
            self.text(x + w + 1.8, yy, self._fmt(v, d), "legend_label", va="center_baseline", container="legend")
        if m.under_over_policy == "extend_end_colors":
            for top, row in ((True, m.lut[-1]), (False, m.lut[0])):
                yy = ytop if top else y0
                tri = [(x, yy), (x + w, yy), (x + w / 2, yy + (2.2 if top else -2.2))]
                self.page.add_patch(MplPolygon(tri, closed=True, fc=row / 255.0, ec=self.C["secondary_ink"],
                                               lw=lw(0.1), zorder=22))
        self.sheet.record.setdefault("legend_colorbar", {"ticks": ticks, "box_mm": [x, y0, x + w, ytop]})
        return y0 - (3.0 if m.under_over_policy == "extend_end_colors" else 1.0)

    @staticmethod
    def _with_endpoints(ticks: list[float], vmin: float, vmax: float) -> list[float]:
        """Gerçek normalizasyon uçları (vmin, vmax) etiketlenir; uca 0.3 adımdan yakın düzenli ara işaretler düşer."""
        step = (ticks[1] - ticks[0]) if len(ticks) > 1 else (vmax - vmin)
        keep = [t for t in ticks if abs(t - vmin) >= 0.3 * step and abs(t - vmax) >= 0.3 * step]
        return sorted(set([float(vmin), *keep, float(vmax)]))

    @staticmethod
    def _ticks(vmin: float, vmax: float, n: dict[str, Any]) -> list[float]:
        if n["type"] == "log":
            lo, hi = math.ceil(math.log10(vmin) - 1e-12), math.floor(math.log10(vmax) + 1e-12)
            return [10.0 ** e for e in range(lo, hi + 1)]
        span = vmax - vmin
        raw = span / 5
        mag = 10 ** math.floor(math.log10(raw))
        step = min((s * mag for s in (1, 2, 2.5, 5, 10)), key=lambda s: abs(span / s - 5))
        first = math.ceil(vmin / step - 1e-9) * step
        ticks = [round(first + i * step, 10) for i in range(int((vmax - first) / step + 1e-9) + 1)]
        if n["type"] == "diverging" and n["center"] not in ticks:
            ticks = sorted(ticks + [n["center"]])
        return ticks

    # --- konum haritası -------------------------------------------------------------------------------------------------
    def _locator_plan(self, width: float) -> dict[str, Any] | None:
        """Bağlam kaydından ülke konum haritası (WGS 84 → ülke merkezli LAEA, yalnız dönüşümsüz izdüşüm).
        Kısıtlı geometriler (çalışma alanı, ilçe) bu haritaya hiç taşınmaz; şehir konumu kaynağı belli bir yer
        noktasıdır (sınır değildir). Görüntü datumu bağlam datumuyla aynıysa ana harita çerçevesi de çizilir."""
        L = (self.res.context or {}).get("locator")
        if not L:
            return None
        wgs = L["crs"].Clone(); wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        c = L["country"].Centroid()
        lcrs = osr.SpatialReference(); lcrs.CopyGeogCSFrom(wgs)
        lcrs.SetLAEA(round(c.GetY(), 1), round(c.GetX(), 1), 0, 0)
        lcrs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ct = osr.CoordinateTransformation(wgs, lcrs)

        def tf(g: ogr.Geometry) -> ogr.Geometry:
            g = g.Clone(); g.Transform(ct)
            return g
        country = tf(L["country"])
        x0, x1, y0, y1 = country.GetEnvelope()
        pad = 0.07 * max(x1 - x0, y1 - y0)
        b = [x0 - pad, y0 - pad, x1 + pad, y1 + pad]
        aspect = (b[2] - b[0]) / (b[3] - b[1])
        hmax = width * float(self.lay.get("locator_height_fraction", 0.62))
        h = min(max(width / aspect, width * 0.3), hmax)
        ext = geo.expand_to_aspect(b, width / h)
        pt = ogr.Geometry(ogr.wkbPoint); pt.AddPoint_2D(L["place"]["lon"], L["place"]["lat"]); pt.Transform(ct)
        # ana çerçeve çizimi yalnız aynı datumda (yalnız dönüşüm/izdüşüm, datum dönüşümü YOK)
        dgeog = osr.SpatialReference(); dgeog.CopyGeogCSFrom(self.res.display_crs)
        cgeog = osr.SpatialReference(); cgeog.CopyGeogCSFrom(wgs)
        same = bool(hcrs.equivalent(dgeog, cgeog))
        marker_only = (self.spec["presentation"].get("locator") or {}).get("frame_outline", "auto") == "none"
        frame_geom = None
        if same and not marker_only:
            d2 = self.res.display_crs.Clone(); d2.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            ct2 = osr.CoordinateTransformation(d2, lcrs)
            frame_geom = self._frame_ring_display(); frame_geom.Transform(ct2)
        return {"L": L, "lcrs": lcrs, "country": country, "others": [tf(g) for g in L["land_others"]],
                "ocean": [tf(g) for g in L["ocean"]], "lakes": [tf(g) for g in L["lakes"]], "place": pt,
                "ext": ext, "height": h, "same_datum": same, "frame": frame_geom, "marker_only": marker_only,
                "lon0": round(c.GetX(), 1), "lat0": round(c.GetY(), 1)}

    def _frame_ring_display(self) -> ogr.Geometry:
        fx0, fy0, fx1, fy1 = self.frame
        ring = ogr.Geometry(ogr.wkbLinearRing)
        pts = [(fx0 + (fx1 - fx0) * t, fy0) for t in np.linspace(0, 1, 20)] + \
              [(fx1, fy0 + (fy1 - fy0) * t) for t in np.linspace(0, 1, 20)] + \
              [(fx1 - (fx1 - fx0) * t, fy1) for t in np.linspace(0, 1, 20)] + \
              [(fx0, fy1 - (fy1 - fy0) * t) for t in np.linspace(0, 1, 21)]
        for x, y in pts:
            ring.AddPoint_2D(x, y)
        p = ogr.Geometry(ogr.wkbPolygon); p.AddGeometry(ring)
        return p

    def _frame_geographic_bounds(self) -> list[float]:
        """Ana harita çerçevesinin, görüntü CRS'inin KENDİ coğrafi tabanındaki sınırları (datum dönüşümü yok)."""
        r = self._frame_ring_display().GetGeometryRef(0)
        ll = self.gf.to_geo([(r.GetX(i), r.GetY(i)) for i in range(r.GetPointCount())])
        return [min(p[0] for p in ll), min(p[1] for p in ll), max(p[0] for p in ll), max(p[1] for p in ll)]

    def _country_locator(self, box: list[float], P: dict[str, Any]) -> None:
        C = self.C
        ext = P["ext"]
        bw, bh = box[2] - box[0], box[3] - box[1]
        ax = self.fig.add_axes((box[0] / self.W, box[1] / self.H, bw / self.W, bh / self.H))
        ax.set_xlim(ext[0], ext[2]); ax.set_ylim(ext[1], ext[3]); ax.set_axis_off(); ax.set_zorder(2)
        ax.add_patch(Rectangle((ext[0], ext[1]), ext[2] - ext[0], ext[3] - ext[1], fc=C["locator_background"],
                               ec="none", zorder=0))
        for g in P["ocean"]:
            ax.add_patch(PathPatch(geom_path(g), fc=C["locator_water"], ec="none", zorder=1))
        for g in P["others"]:  # komşu kara: nötr, sınır çizgisi YOK (sınır görüş açısı kararı açık)
            ax.add_patch(PathPatch(geom_path(g), fc=C["locator_neighbour_land"], ec=C["locator_neighbour_land"],
                                   lw=lw(0.05), zorder=2))
        ax.add_patch(PathPatch(geom_path(P["country"]), fc=C["locator_land"], ec=C["locator_line"],
                               lw=lw(self.L["locator_country"]), zorder=3, joinstyle="round"))
        for g in P["lakes"]:
            ax.add_patch(PathPatch(geom_path(g), fc=C["locator_water"], ec="none", zorder=4))
        if P["frame"] is not None:
            ax.add_patch(PathPatch(geom_path(P["frame"]), fc="none", ec=C["locator_highlight"],
                                   lw=lw(self.L["locator_highlight"]), zorder=5))
        self.page.add_patch(Rectangle((box[0], box[1]), bw, bh, fill=False, ec=self.C["frame"],
                                      lw=lw(self.L["panel_frame"]), zorder=20))

        def mm(x: float, y: float) -> tuple[float, float]:
            return (box[0] + (x - ext[0]) / (ext[2] - ext[0]) * bw, box[1] + (y - ext[1]) / (ext[3] - ext[1]) * bh)
        mx, my = mm(P["place"].GetX(), P["place"].GetY())
        r = self.SP.get("locator_marker_radius", 0.9)
        self.page.add_patch(Circle((mx, my), r + 0.35, fc=C["page_background"], ec="none", zorder=24))
        self.page.add_patch(Circle((mx, my), r, fc=C["locator_highlight"], ec="none", zorder=25))
        mbox = [mx - r - 0.35, my - r - 0.35, mx + r + 0.35, my + r + 0.35]
        key = "tr" if self.locale.startswith("tr") else "en"
        names = P["L"]["country_names"]
        name = names.get(key)
        label = None
        if name:
            pc = P["country"].PointOnSurface()
            lx, ly = mm(pc.GetX(), pc.GetY())
            # adın kendi dilinin büyük harf kuralı (ör. Türkiye → TÜRKİYE her iki paftada)
            s = upper(name, names.get("case_locale") or self.locale)
            w, h, _ = self.measure(s, "locator_label")
            for dy in (0.0, -2.5, 2.5, -4.5):
                lb = [lx - w / 2, ly + dy - h / 2, lx + w / 2, ly + dy + h / 2]
                if not _box_overlap(lb, mbox, 1.0) and lb[0] > box[0] + 1 and lb[2] < box[2] - 1:
                    self.text(lx, ly + dy, s, "locator_label", ha="center", va="center", container="locator",
                              color=C["secondary_ink"])
                    label = {"text": s, "offset_mm": dy, "name_source": names.get("source"),
                             "name_basis": names.get("basis")}
                    break
        # tutarlılık QA: yer noktası ana harita çerçevesinin coğrafi sınırları içinde mi? (dönüşüm uygulanmaz;
        # görüntü datumu ≠ WGS 84 ise fark metre mertebesinde, 1:50M bağlam genelleştirmesinin (km) çok altında)
        gb = self._frame_geographic_bounds()
        tol = float(self.style.get("locator_consistency_tolerance_deg", 0.1))
        lon, lat = P["L"]["place"]["lon"], P["L"]["place"]["lat"]
        inside = gb[0] - tol <= lon <= gb[2] + tol and gb[1] - tol <= lat <= gb[3] + tol
        if not inside:
            self.sheet.blockers.append({"code": "locator_marker_outside_map_extent", "element": "locator",
                                        "detail": {"place": P["L"]["place"]["name"], "lonlat": [lon, lat],
                                                   "frame_geographic_bounds": gb}})
        self.sheet.record["locator"] = {
            "mode": "country_context", "country_code": P["L"]["country_code"],
            "resources": P["L"]["resources"],
            "projection": {"method": "Lambert Azimuthal Equal Area", "lat0": P["lat0"], "lon0": P["lon0"],
                           "datum": "WGS 84 (context source datum; conversion only)"},
            "window_lonlat": P["L"]["window_lonlat"],
            "neighbour_land": "neutral fill, no neighbour or disputed boundary lines drawn",
            "boundary_representation": P["L"].get("boundary_representation"),
            "marker": {"source": "natural_earth.populated_places_50m", "name": P["L"]["place"]["name"],
                       "featurecla": P["L"]["place"]["featurecla"], "lonlat_wgs84": [lon, lat],
                       "positional_semantics": P["L"]["place"]["semantics"],
                       "meaning": "representative city location; not a boundary or the study area",
                       "box_mm": [round(v, 3) for v in mbox]},
            "main_frame_outline": ("not drawn: marker-only locator declared in the MapSpec" if P.get("marker_only")
                                   else "drawn: display datum equals context datum (conversion only)" if P["same_datum"]
                                   else "not drawn: display datum differs from WGS 84 and no verified datum "
                                        "transformation is authorized (OD-2); restricted geometries are not transformed"),
            "restricted_geometry_transformed": False,
            "consistency_check": {"method": "marker lon/lat compared with main-frame bounds in the display CRS's own "
                                            "geographic base, without datum transformation",
                                  "frame_geographic_bounds": [round(v, 6) for v in gb], "tolerance_deg": tol,
                                  "status": "PASS" if inside else "FAIL"},
            "country_label": label, "box_mm": [round(v, 3) for v in box]}

    def _locator(self, box: list[float]) -> bool:
        lids = self.by_role.get("locator_country", [])
        if not lids:
            self.sheet.blockers.append({"code": "locator_context_missing", "element": "locator",
                                        "detail": "no authorized country geometry (locator_country) in MapSpec"})
            return False
        country = self._vec(lids[0])
        cu = country.union()
        cgeo = osr.SpatialReference(); cgeo.CopyGeogCSFrom(country.crs); cgeo.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        src = country.crs.Clone(); src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        c = cu.Centroid(); c.AssignSpatialReference(src)
        c.TransformTo(cgeo)
        lcrs = osr.SpatialReference(); lcrs.CopyGeogCSFrom(country.crs)
        lcrs.SetLAEA(round(c.GetY(), 1), round(c.GetX(), 1), 0, 0)
        lcrs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        # çalışma alanı → konum CRS: aynı datum şartı (doğrulanmamış datum dönüşümü kullanılmaz)
        sa_geog = osr.SpatialReference(); sa_geog.CopyGeogCSFrom(self.res.display_crs)
        cg = osr.SpatialReference(); cg.CopyGeogCSFrom(country.crs)
        if not hcrs.equivalent(sa_geog, cg):
            self.sheet.blockers.append({"code": "locator_datum_mismatch", "element": "locator",
                                        "detail": "study area and country geometry use different datums"})
            return False
        ct = osr.CoordinateTransformation(src, lcrs)
        g2 = cu.Clone(); g2.Transform(ct)
        d2 = self.res.display_crs.Clone(); d2.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ct2 = osr.CoordinateTransformation(d2, lcrs)
        fx0, fy0, fx1, fy1 = self.frame
        ring = ogr.Geometry(ogr.wkbLinearRing)
        pts =[(fx0 + (fx1 - fx0) * t, fy0) for t in np.linspace(0, 1, 20)] + \
              [(fx1, fy0 + (fy1 - fy0) * t) for t in np.linspace(0, 1, 20)] + \
              [(fx1 - (fx1 - fx0) * t, fy1) for t in np.linspace(0, 1, 20)] + \
              [(fx0, fy1 - (fy1 - fy0) * t) for t in np.linspace(0, 1, 21)]
        for x, y in pts:
            ring.AddPoint_2D(x, y)
        fr = ogr.Geometry(ogr.wkbPolygon); fr.AddGeometry(ring); fr.Transform(ct2)
        sa = self.study_union.Clone(); sa.Transform(ct2)
        x0, x1, y0, y1 = g2.GetEnvelope()
        bw, bh = box[2] - box[0], box[3] - box[1]
        ext = geo.expand_to_aspect([x0, y0, x1, y1], bw / bh)
        padx, pady = (ext[2] - ext[0]) * 0.06, (ext[3] - ext[1]) * 0.06
        ext = [ext[0] - padx, ext[1] - pady, ext[2] + padx, ext[3] + pady]
        ax = self.fig.add_axes((box[0] / self.W, box[1] / self.H, bw / self.W, bh / self.H))
        ax.set_xlim(ext[0], ext[2]); ax.set_ylim(ext[1], ext[3]); ax.set_axis_off(); ax.set_zorder(2)
        ax.add_patch(Rectangle((ext[0], ext[1]), ext[2] - ext[0], ext[3] - ext[1], fc=self.C["sea"] if self.by_role.get("sea") else self.C["context_outside"], ec="none"))
        ax.add_patch(PathPatch(geom_path(g2), fc=self.C["locator_land"], ec=self.C["locator_line"],
                               lw=lw(self.L["locator_country"]), zorder=2))
        ax.add_patch(PathPatch(geom_path(sa), fc=self.C["locator_highlight"], ec="none", zorder=3, alpha=0.85))
        ax.add_patch(PathPatch(geom_path(fr), fc="none", ec=self.C["locator_highlight"],
                               lw=lw(self.L["locator_highlight"]), zorder=4))
        self.page.add_patch(Rectangle((box[0], box[1]), bw, bh, fill=False, ec=self.C["frame"],
                                      lw=lw(self.L["panel_frame"]), zorder=20))
        key = "name_tr" if self.locale.startswith("tr") else "name_en"
        name = country.features[0][1].get(key)
        if name:
            pc = g2.PointOnSurface()
            mx = box[0] + (pc.GetX() - ext[0]) / (ext[2] - ext[0]) * bw
            my = box[1] + (pc.GetY() - ext[1]) / (ext[3] - ext[1]) * bh
            self.text(mx, my, upper(name, self.locale), "locator_label", ha="center", va="center", container="locator",
                      color=self.C["primary_ink"])
        frame_area = fr.GetArea()
        self.sheet.record["locator"] = {
            "country_layer": lids[0], "country_sha256": country.prov.content_sha256,
            "projection": {"method": "Lambert Azimuthal Equal Area", "lat0": round(c.GetY(), 1), "lon0": round(c.GetX(), 1),
                           "datum": "same as country layer (conversion only)"},
            "study_area_inside_country": bool(g2.Buffer(1.0).Contains(sa)),
            "frame_highlight_area_locator_units2": frame_area,
            "highlight": "study area polygon + main map frame outline (both transformed from display CRS)"}
        return True

    # --- başlık, kuzey oku, ölçek: çakışma farkında yerleşim -------------------------------------------------------------
    def _rect_display(self, b: Sequence[float]) -> ogr.Geometry:
        mb = self.map_box
        k = 1 / self.mm_per_unit
        x0 = self.frame[0] + (b[0] - mb[0]) * k; x1 = self.frame[0] + (b[2] - mb[0]) * k
        y0 = self.frame[1] + (b[1] - mb[1]) * k; y1 = self.frame[1] + (b[3] - mb[1]) * k
        r = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
            r.AddPoint_2D(x, y)
        p = ogr.Geometry(ogr.wkbPolygon); p.AddGeometry(r)
        return p

    def _overlap_area(self, b: Sequence[float]) -> float:
        inter = self._rect_display(b).Intersection(self.study_union)
        return 0.0 if inter is None or inter.IsEmpty() else inter.GetArea() * self.mm_per_unit ** 2

    # --- görsel arka plan ızgarası -------------------------------------------------------------------------------------
    BG_CELL_MM = 0.25

    def _background(self) -> None:
        """Harita çerçevesinin görsel arka plan sınıfları (0,25 mm hücre; çizim sırasıyla aynı geometriler).
        Yasak sınıflar (kapsam dışı tarama, tematik veri/çalışma alanı) en son ve ``ALL_TOUCHED`` ile yakılır:
        kenar hücreleri korumacı biçimde yasak sayılır."""
        mb = self.map_box
        cell = self.BG_CELL_MM
        nx = int(math.ceil((mb[2] - mb[0]) / cell)); ny = int(math.ceil((mb[3] - mb[1]) / cell))
        ds = gdal.GetDriverByName("MEM").Create("", nx, ny, 1, gdal.GDT_Byte)
        u = cell / self.mm_per_unit
        ds.SetGeoTransform((self.frame[0], u, 0, self.frame[3], 0, -u))
        ds.SetProjection(self.res.display_crs.ExportToWkt())

        def burn(geoms: list[ogr.Geometry], value: int, touched: bool) -> None:
            geoms = [g for g in geoms if g is not None and not g.IsEmpty()]
            if not geoms:
                return
            _ds, lyr = _mem_layer(geoms, self.res.display_crs)
            gdal.RasterizeLayer(ds, [1], lyr, burn_values=[value],
                                options=["ALL_TOUCHED=TRUE"] if touched else [])

        feats = lambda role: [g for lid in self.by_role.get(role, []) for g, _ in self._vec(lid).features]  # noqa: E731
        burn(feats("sea"), pl.BG_SEA, False)
        burn(feats("context_land"), pl.BG_LAND, False)
        burn(feats("inland_water"), pl.BG_INLAND, False)
        if getattr(self, "uncovered", None) is not None:
            burn([self.uncovered], pl.BG_NO_COVERAGE, True)
        burn([self.study_union] + list(getattr(self, "thematic_geoms", [])), pl.BG_DATA, True)
        arr = ds.ReadAsArray().astype(np.uint8)
        self.bg = pl.BackgroundGrid(arr, cell, (mb[0], mb[3] - ny * cell, mb[0] + nx * cell, mb[3]))
        self.bg_allowed = pl.allowed_classes(self.mapping.color_mode == "monochrome")
        vals, n = np.unique(arr, return_counts=True)
        self.sheet.record["background_grid"] = {
            "cell_mm": cell, "method": "rasterized from the drawn context, coverage, study-area and thematic geometries "
                                        "(forbidden classes burned last with ALL_TOUCHED)",
            "allowed_for_title_and_tools": [pl.BG_NAMES[c] for c in self.bg_allowed],
            "class_cells": {pl.BG_NAMES[int(v)]: int(k) for v, k in zip(vals, n)}}

    def _bg_colour(self, code: int | None) -> str | None:
        return {pl.BG_OUTSIDE: self.C["context_outside"], pl.BG_SEA: self.C["sea"],
                pl.BG_LAND: self.C["reference_land"], pl.BG_INLAND: self.C["inland_water"]}.get(code)  # type: ignore[arg-type]

    def _box_verification(self, box: Sequence[float]) -> dict[str, Any]:
        """Izgaradan BAĞIMSIZ vektör denetimi: kutunun çalışma alanı, tematik geometri ve kapsam dışı taramayla
        kesişim alanı (mm²) + ızgara sınıf sayımları."""
        mb = self.map_box
        inside = not (box[2] <= mb[0] or box[0] >= mb[2] or box[3] <= mb[1] or box[1] >= mb[3])
        out: dict[str, Any] = {"intersects_map_frame": inside}
        if not inside:
            out.update({"data_overlap_mm2": 0.0, "no_coverage_overlap_mm2": 0.0, "background_counts": {},
                        "background_uniform": True, "background": "page (outside map frame)"})
            return out
        r = self._rect_display(box)

        def area(g: ogr.Geometry | None) -> float:
            if g is None or g.IsEmpty():
                return 0.0
            try:
                i = r.Intersection(_valid(g))
            except RuntimeError:
                return float("inf")
            return 0.0 if i is None or i.IsEmpty() else i.GetArea() * self.mm_per_unit ** 2
        data = area(self.study_union) + sum(area(g) for g in getattr(self, "thematic_geoms", []))
        counts = self.bg.counts(box)
        u = pl.uniform_class(self.bg, box, self.bg_allowed)
        out.update({"data_overlap_mm2": round(data, 4), "no_coverage_overlap_mm2": round(area(getattr(self, "uncovered", None)), 4),
                    "background_counts": counts, "background_uniform": u is not None,
                    "background": pl.BG_NAMES[u] if u is not None else None})
        return out

    def _title_block(self) -> tuple[list[tuple[str, str]], float, float]:
        pr = self.spec["presentation"]
        key = "tr" if self.locale.startswith("tr") else "en"
        title = pr[f"title_{key}"]
        rows: list[tuple[str, str]] = [(title, "title")]
        maxw = (self.map_box[2] - self.map_box[0]) - 2 * self.SP["title_inset"]
        words = title.split()
        if self.measure(title, "title")[0] > maxw and len(words) > 1:
            # dengeli iki satır: en geniş satırı en küçük yapan sözcük sınırı (metin değişmez, yalnız satır kırılır)
            best = min(range(1, len(words)), key=lambda k: max(self.measure(" ".join(words[:k]), "title")[0],
                                                               self.measure(" ".join(words[k:]), "title")[0]))
            rows = [(" ".join(words[:best]), "title"), (" ".join(words[best:]), "title")]
        sub = pr.get(f"subtitle_{key}")
        if sub:
            rows.append((sub, "subtitle"))
        oc = self.spec["governance"]["output_class"]
        if oc == "synthetic_fixture":
            rows.append((self.tr.t("marker.synthetic"), "marker"))
        elif oc == "local_preview":
            key = "marker.local_preview" if self.res.provisional_overlay else "marker.local_preview_verified"
            rows.append((self.tr.t(key), "marker"))
        w = max(self.measure(s, el)[0] for s, el in rows)
        h = sum(self.line_h(el) for _, el in rows) + 2.5
        return rows, w, h

    TITLE_ZONE_FRACTION = 0.4   # iç başlık yalnız çerçevenin üst %40'ında (atlas hiyerarşisi)
    TITLE_DX_WEIGHT = 0.35      # yatay merkezden uzaklık maliyeti (mm başına), üstten uzaklığa göre

    def _title_band_height(self, th: float) -> float:
        """Çerçeve dışı başlık bandı: üst graticule etiket satırı + boşluk payı + başlık bloğu."""
        return self.SP["graticule_label_gap"] + self.line_h("graticule_label") + 1.0 + self.SP["title_clearance"] + th

    def _place_title(self) -> None:
        """Uyarlanır başlık yerleşimi. Başlık + alt çizgi + alt başlık/işaret satırlarının TAM kutusu, fiziksel boşluk
        payıyla genişletilerek değerlendirilir; kutu tek tip, desensiz bir zeminde (çalışma alanı, tematik veri,
        kapsam dışı tarama ve zemin geçişi olmadan) olmalıdır. Uygun iç konum yoksa harita ve panel aşağı alınır,
        başlık çerçeve dışındaki ayrılmış banda yazılır. Opak başlık kutusu kullanılmaz; harfler yalnız kendi
        zemin renginde ince bir kesme halesi taşır (altından geçen ince graticule çizgilerini harf içinde keser)."""
        rows, tw, th = self._title_block()
        mb = self.map_box
        inset = self.SP["title_inset"]
        clr = self.SP["title_clearance"]
        maxw = (mb[2] - mb[0]) - 2 * inset
        if tw > maxw:
            self.sheet.blockers.append({"code": "title_too_long", "element": "title", "width_mm": round(tw, 1),
                                        "available_mm": round(maxw, 1)})
        bw, bh = tw + 4.0, th
        cxf = (mb[0] + mb[2]) / 2
        search: dict[str, Any] = {"allowed_backgrounds": [pl.BG_NAMES[c] for c in self.bg_allowed],
                                  "zone": f"upper {self.TITLE_ZONE_FRACTION:.0%} of the map frame",
                                  "cost": f"distance below top inset + {self.TITLE_DX_WEIGHT} x horizontal offset"}
        bg_code = None
        if self.title_band_mm == 0 and self.force_title_band:
            raise RelayoutForTitle(self._title_band_height(th))
        if self.title_band_mm == 0:
            top_lim = mb[3] - inset
            zone = self.TITLE_ZONE_FRACTION * (mb[3] - mb[1])

            def cost(x0: np.ndarray, y0: np.ndarray, x1: np.ndarray, y1: np.ndarray) -> np.ndarray:
                tx0, ty0, tx1, ty1 = x0 + clr, y0 + clr, x1 - clr, y1 - clr
                fits = (tx0 >= mb[0] + inset - 1e-9) & (tx1 <= mb[2] - inset + 1e-9) & (ty1 <= top_lim + 1e-9)
                dt = top_lim - ty1
                return np.where(fits & (dt <= zone), dt + self.TITLE_DX_WEIGHT * np.abs((tx0 + tx1) / 2 - cxf), np.inf)
            hit = pl.best_box(self.bg, bw + 2 * clr, bh + 2 * clr, self.bg_allowed, cost)
            if hit is None:
                raise RelayoutForTitle(self._title_band_height(th))
            fb = hit["box_mm"]
            b = [fb[0] + clr, fb[1] + clr, fb[2] - clr, fb[3] - clr]
            choice, bg_code = "in_frame_clean_background", hit["background_code"]
            search.update({k: hit[k] for k in ("background_class", "cost", "clear_positions")})
        else:
            choice = "outside_top_band"
            b = [cxf - bw / 2, self.content_top - bh, cxf + bw / 2, self.content_top]
            search["result"] = "no clean in-frame position; dedicated title band above the map frame"
        cb = [b[0] - clr, b[1] - clr, b[2] + clr, b[3] + clr]
        self.sheet.boxes["title"] = b
        self.title_clear_box = cb
        cx = (b[0] + b[2]) / 2
        halo = self._bg_colour(bg_code)
        y = b[3] - 0.5
        for i, (s, el) in enumerate(rows):
            y -= self.line_h(el)
            col = self.C["secondary_ink"] if el in ("subtitle", "marker") else self.C["primary_ink"]
            self.text(cx, y + 0.28 * self.line_h(el), s, el, ha="center", color=col, container="title",
                      halo=halo is not None, halo_color=halo, halo_width_mm=self.L["title_knockout"])
            if el == "title" and (i + 1 == len(rows) or rows[i + 1][1] != "title"):
                y -= 1.6
                rule_w = min(tw, bw - 4)
                self.page.plot([cx - rule_w / 2, cx + rule_w / 2], [y + 0.9, y + 0.9], color=self.C["primary_ink"],
                               lw=lw(self.L["title_rule"]), zorder=23)
        ver = self._box_verification(cb)
        self.sheet.record["title_placement"] = {
            "choice": choice, "policy": "adaptive: whole title block + clearance on one uniform, unpatterned background "
                                        "inside the frame, else a dedicated band outside the map frame",
            "box_mm": [round(v, 3) for v in b], "clearance_mm": clr,
            "clearance_box_mm": [round(v, 3) for v in cb], "search": search,
            "knockout_halo": halo, "opaque_box": False,
            "title_lines": sum(1 for _, el in rows if el == "title"),
            "data_overlap_mm2": ver["data_overlap_mm2"], "verification": ver}

    def _plan_tools(self) -> None:
        mb = self.map_box
        inset = self.SP["element_inset"]
        NA = self.style["north_arrow"]
        k_na = float(self.lay.get("north_arrow_scale", 1.0))
        nw, nh = NA["width_mm"] * k_na, NA["height_mm"] * k_na
        # ölçek çubuğu boyutu (yaklaşık: çerçeve merkezinde) → yerleşim kutusu
        ref_c = ((self.frame[0] + self.frame[2]) / 2, (self.frame[1] + self.frame[3]) / 2)
        try:
            sb0 = self._fit_scale_bar(ref_c)
        except CartographyError as exc:
            sb0 = None
            self.sheet.blockers.append({"code": exc.code, "element": "scale_bar"})
        bar_mm = sb0["display_length_mm"] if sb0 else 0.0
        lab_h = self.line_h("scale_label")
        tail = 0.0
        if sb0:
            labels, unit, _d = self._scale_texts(sb0)
            tail = self.measure(labels[-1], "scale_label")[0] / 2 + 1.2 + self.measure(unit, "scale_label")[0] + 0.5
            tail = max(tail, self.measure(labels[0], "scale_label")[0] / 2)
        block_w = nw + 3.0 + bar_mm + tail
        block_h = max(nh + self.line_h("north_label"), 3.2 + 2 * lab_h + 1)
        # aday sırası: köşeler, sonra alt/üst kenar boyunca kaydırma (deterministik); veri ile örtüşme 0 olmalı
        cands: dict[str, list[float]] = {
            "in_frame_bottom_left": [mb[0] + inset, mb[1] + inset, mb[0] + inset + block_w, mb[1] + inset + block_h],
            "in_frame_bottom_right": [mb[2] - inset - block_w, mb[1] + inset, mb[2] - inset, mb[1] + inset + block_h],
            "in_frame_top_left": [mb[0] + inset, mb[3] - inset - block_h, mb[0] + inset + block_w, mb[3] - inset],
            "in_frame_top_right": [mb[2] - inset - block_w, mb[3] - inset - block_h, mb[2] - inset, mb[3] - inset],
        }
        span = (mb[2] - mb[0]) - 2 * inset - block_w
        for edge, yb in (("bottom", mb[1] + inset), ("top", mb[3] - inset - block_h)):
            for i in range(1, 12):
                x = mb[0] + inset + span * i / 12
                cands[f"in_frame_{edge}_slide_{i:02d}"] = [x, yb, x + block_w, yb + block_h]
        # sıra: (1) köşe/kenar adayları tek tip temiz zeminde; (2) alt/üst %35 bölgede ızgara araması (tek tip
        # zemin); (3) lejant panelinde ayrılmış alan (_legend); (4) son çare: veri örtmeyen ama zemini tek tip olmayan
        # kenar adayı (uyarı bulgusu). Başlık kutusu boşluk payıyla birlikte dolu sayılır.
        clr = self.SP["tools_clearance"]
        grid = pl.BackgroundGrid(self.bg.classes.copy(), self.bg.cell_mm, self.bg.frame_mm)
        grid.mark(self.title_clear_box)
        choice, scores, fallback, bg = None, {}, None, None
        for name, b in cands.items():
            if _box_overlap(b, self.title_clear_box, 0.0):
                scores[name] = "title_collision"; continue
            a = self._overlap_area(b)
            u = pl.uniform_class(grid, [b[0] - clr, b[1] - clr, b[2] + clr, b[3] + clr], self.bg_allowed)
            scores[name] = {"data_overlap_mm2": round(a, 3), "uniform_background": pl.BG_NAMES[u] if u is not None else None}
            if a == 0.0 and fallback is None:
                fallback = name
            if a == 0.0 and u is not None:
                choice, bg = name, u
                break
        if choice is None:
            zone = 0.35 * (mb[3] - mb[1])
            x_lo, x_hi = mb[0] + inset, mb[2] - inset

            def cost(x0: np.ndarray, y0: np.ndarray, x1: np.ndarray, y1: np.ndarray) -> np.ndarray:
                bx0, by0, bx1, by1 = x0 + clr, y0 + clr, x1 - clr, y1 - clr
                fits = (bx0 >= x_lo - 1e-9) & (bx1 <= x_hi + 1e-9) & (by0 >= mb[1] + inset - 1e-9) \
                    & (by1 <= mb[3] - inset + 1e-9)
                side = np.minimum(bx0 - x_lo, x_hi - bx1)
                db, dt = by0 - (mb[1] + inset), (mb[3] - inset) - by1
                c = np.where(db <= zone, db + 0.5 * side, np.where(dt <= zone, 200.0 + dt + 0.5 * side, np.inf))
                return np.where(fits, c, np.inf)
            hit = pl.best_box(grid, block_w + 2 * clr, block_h + 2 * clr, self.bg_allowed, cost)
            if hit is not None:
                fb = hit["box_mm"]
                cands["in_frame_clean_background_search"] = [fb[0] + clr, fb[1] + clr, fb[0] + clr + block_w,
                                                             fb[1] + clr + block_h]
                choice, bg = "in_frame_clean_background_search", hit["background_code"]
                scores[choice] = {"data_overlap_mm2": round(self._overlap_area(cands[choice]), 3),
                                  "uniform_background": hit["background_class"], "cost": hit["cost"]}
        self.tp = {"choice": choice, "box": cands[choice] if choice else None, "scores": scores,
                   "block_w": block_w, "block_h": block_h, "sb0": sb0, "bar_mm": bar_mm, "lab_h": lab_h,
                   "ref_c": ref_c, "panel_box": None, "nw": nw, "nh": nh, "background": bg,
                   "fallback": fallback, "fallback_box": cands[fallback] if fallback else None}

    def _draw_tools(self) -> None:
        mb = self.map_box
        tp = self.tp
        nw, nh = tp["nw"], tp["nh"]
        S = self.style["scale_bar"]
        sb0, bar_mm, lab_h, ref_c, scores = tp["sb0"], tp["bar_mm"], tp["lab_h"], tp["ref_c"], tp["scores"]
        choice = tp["choice"]
        if choice is None:
            if tp["panel_box"] is not None:
                # çerçevede veri örtmeyen yer yok: lejant çerçevesinde AYRILMIŞ alan; referans konum = çerçeve merkezi
                choice, b = "panel", tp["panel_box"]
                self.sheet.findings.append({"code": "tools_placed_in_reserved_legend_space", "blocking": False})
            elif tp.get("fallback"):
                choice, b = tp["fallback"], tp["fallback_box"]
                self.sheet.findings.append({"code": "tools_on_non_uniform_background", "blocking": False,
                                            "detail": "no clean in-frame position and no panel space; data-free edge "
                                                      "position used"})
            else:
                choice = "blocked"
                b = [mb[0] + self.SP["element_inset"], mb[1] + self.SP["element_inset"],
                     mb[0] + self.SP["element_inset"] + tp["block_w"], mb[1] + self.SP["element_inset"] + tp["block_h"]]
                self.sheet.blockers.append({"code": "no_space_for_north_arrow_and_scale_bar", "element": "north_scale",
                                            "detail": "every in-frame candidate overlaps data and the panel cannot reserve space"})
        else:
            b = tp["box"]
        self.sheet.boxes["north_scale"] = b
        # kuzey oku: gerçek kuzey; referans konumu = okun harita üzerindeki yeri (panelde ise çerçeve merkezi)
        ncx, ncy = b[0] + nw / 2, b[1] + nh / 2
        if choice == "panel":
            ref_n = ref_c
        else:
            ref_n = (self.frame[0] + (ncx - mb[0]) / self.mm_per_unit, self.frame[1] + (ncy - mb[1]) / self.mm_per_unit)
        ang = geo.north_angle_deg(self.gf, ref_n)
        self._north_arrow(ncx, ncy, nw, nh, ang)
        chk = geo.north_angle_verification_deg(self.gf, ref_n)
        self.sheet.record["north_arrow"] = {"north_type": "true_north", "reference_location_display": list(ref_n),
                                            "verification_angle_deg": chk,
                                            "angle_error_deg": abs((ang - chk + 180.0) % 360.0 - 180.0),
                                            "verification_method": "ellipsoidal azimuth of a grid-north offset (inverse projection)",
                                            "reference_location_geographic": list(self.gf.to_geo([ref_n])[0]),
                                            "angle_deg_clockwise_from_grid_north": ang, "map_rotation_deg": 0.0,
                                            "placement": choice, "box_mm": [ncx - nw / 2, ncy - nh / 2, ncx + nw / 2, ncy + nh / 2 + self.line_h("north_label")]}
        if sb0:
            sx = b[0] + nw + 3.0
            sy = b[1] + lab_h + 0.8
            if choice != "panel":
                ref_s = (self.frame[0] + (sx + bar_mm / 2 - mb[0]) / self.mm_per_unit,
                         self.frame[1] + (sy - mb[1]) / self.mm_per_unit)
            else:
                ref_s = ref_c
            sb = self._fit_scale_bar(ref_s)
            self._scale_bar(sx, sy, sb)
            sb["placement"] = choice
            self.sheet.record["scale_bar"] = sb
        clr = self.SP["tools_clearance"]
        ver = self._box_verification([b[0] - clr, b[1] - clr, b[2] + clr, b[3] + clr]) if choice != "panel" else \
            {"background_uniform": True, "background": "legend panel (reserved space)", "data_overlap_mm2": 0.0}
        self.sheet.record["tools_placement"] = {"choice": choice, "candidate_scores": scores, "clearance_mm": clr,
                                                "verification": ver}

    def _to_mm(self, x: float, y: float) -> tuple[float, float]:
        mb = self.map_box
        return mb[0] + (x - self.frame[0]) * self.mm_per_unit, mb[1] + (y - self.frame[1]) * self.mm_per_unit

    def _labels(self) -> None:
        """Deterministik, çakışma farkında etiketleme: öncelik (alan, ad), sabit aday sırası, hale; yerleşmeyen
        etiketler QA kanıtına yazılır (coğrafi kapsam kaybı olmaz, yalnız etiket atlanır)."""
        pr = self.spec["presentation"]
        mb = self.map_box
        obstacles = [self.title_clear_box]   # başlık + fiziksel boşluk payı
        if self.sheet.record.get("tools_placement", {}).get("choice") != "panel":
            obstacles.append(self.sheet.boxes["north_scale"])
        placed: list[list[float]] = []
        rec: dict[str, Any] = {"placed": [], "unplaced": []}
        offsets = [(0.0, 0.0), (0.0, 3.0), (0.0, -3.0), (4.0, 0.0), (-4.0, 0.0)]

        def try_place(name: str, x: float, y: float, element: str, color: str, min_area_mm2: float | None,
                      area_mm2: float | None, fid: str) -> None:
            w, h, _ = self.measure(name, element)
            if min_area_mm2 is not None and area_mm2 is not None and area_mm2 < w * h * 1.5:
                rec["unplaced"].append({"feature": fid, "reason": "feature_too_small_at_scale"}); return
            mx, my = self._to_mm(x, y)
            for dx, dy in offsets:
                box = [mx + dx - w / 2, my + dy - h / 2, mx + dx + w / 2, my + dy + h / 2]
                if box[0] < mb[0] + 1 or box[2] > mb[2] - 1 or box[1] < mb[1] + 1 or box[3] > mb[3] - 1:
                    continue
                if any(_box_overlap(box, o, 0.6) for o in obstacles + placed):
                    continue
                self.text(mx + dx, my + dy, name, element, ha="center", va="center", color=color,
                          container="map_frame", halo=True)
                placed.append(box)
                rec["placed"].append({"feature": fid, "offset_mm": [dx, dy]})
                return
            rec["unplaced"].append({"feature": fid, "reason": "collision_or_frame"})

        if pr.get("district_labels"):
            for lid in self.by_role.get("admin_district", []):
                feats = []
                for g, a in self._vec(lid).features:
                    if g is None or g.IsEmpty():
                        continue
                    feats.append((-g.GetArea(), str(a.get("name") or ""), g))
                for neg_area, name, g in sorted(feats, key=lambda t: (t[0], t[1])):
                    if not name:
                        continue
                    p = g.PointOnSurface()
                    try_place(name, p.GetX(), p.GetY(), "place_label", self.C["primary_ink"], 0.0,
                              -neg_area * self.mm_per_unit ** 2, f"{lid}:{name}")
        if pr.get("annotation_policy") == "names_from_context":
            key = "name_tr" if self.locale.startswith("tr") else "name_en"
            for lid in self.by_role.get("place_names", []):
                for g, a in self._vec(lid).features:
                    name = a.get(key)
                    if g is None or not name:
                        continue
                    p = g if ogr.GT_Flatten(g.GetGeometryType()) == ogr.wkbPoint else g.PointOnSurface()
                    try_place(name, p.GetX(), p.GetY(), "place_label", self.C["secondary_ink"], None, None,
                              f"{lid}:{name}")
        self._water_labels(rec, obstacles, placed)
        self.sheet.record["labels"] = rec

    def _water_labels(self, rec: dict[str, Any], obstacles: list[list[float]], placed: list[list[float]]) -> None:
        """Deniz/su adları: yalnız ``label_field`` taşıyan bağlam katmanlarından; etiket kutusu tamamen görünür su
        alanında (çalışma alanı dışında) olmalı, veri/başlık/araçlarla çakışmamalı. Kaynak ad özgün dilde (TR) kalır;
        diğer dilde yalnız doğrulanmış tekil karşılık varsa yazılır, yoksa etiket atlanır (çeviri uydurulmaz)."""
        lays = [lay for lay in self.spec["spatial"]["reference_layers"]
                if lay.get("label_field") and lay["role"] in ("sea", "inland_water")]
        if not lays or self.spec["presentation"].get("annotation_policy") == "none":
            return
        ex = (self.res.context or {}).get("exonyms", {})
        mb = self.map_box
        fr = self._rect_display(mb)
        tr_loc = self.locale.startswith("tr")
        cands = []
        for lay in lays:
            for g, a in self._vec(lay["layer_id"]).features:
                n = a.get(lay["label_field"])
                if g is None or not n:
                    continue
                vis = _valid(g).Intersection(fr)
                if vis is None or vis.IsEmpty():
                    continue
                try:
                    vis = vis.Difference(_valid(self.study_union))
                except RuntimeError:  # kıyı topolojisi çakışması: kutu-veri örtüşme denetimi yine uygulanır
                    pass
                if vis is None or vis.IsEmpty():
                    continue
                parts = polygons_of(vis)
                if not parts:
                    continue
                part = max(parts, key=lambda p: p.GetArea())
                cands.append((-part.GetArea(), str(n), part, lay["layer_id"]))
        step = (self.frame[2] - self.frame[0]) / 24
        for neg, n, part, lid in sorted(cands, key=lambda t: (t[0], t[1])):
            fid = f"{lid}:{n}"
            name = n if tr_loc else (ex.get(n) or {}).get("en")
            if not name:
                rec["unplaced"].append({"feature": fid, "reason": "no_verified_exonym"}); continue
            plain = upper(name, self.locale)
            s = self._tracked(plain)
            w, h, _ = self.measure(s, "water_label")
            ident = self.spec["identity"]
            if (ident.get("analysis_stage"), ident.get("study_area_id")) == ("CP03", "istanbul") and n in ("BOĞAZ", "HALİÇ"):
                north = n == "BOĞAZ"
                x, y = (679000, 4575500) if north else (659000, 4531600)
                mx, my = self._to_mm(x, y)
                box = [mx-w/2-.8, my-h/2-.6, mx+w/2+.8, my+h/2+.6]
                field = next(z["label_field"] for z in lays if z["layer_id"] == lid)
                water = {a[field]: _valid(g) for g, a in self._vec(lid).features}
                dest = "KARADENİZ" if north else "MARMARA DENİZİ"
                path = [(679000,4565000)] if north else [(666300,4542800),(667800,4542800),(668000,4540000)]
                path.append((x,y+(-1 if north else 1)*(h/2+.7)/self.mm_per_unit))
                line = ogr.Geometry(ogr.wkbLineString)
                for u,v in path:
                    line.AddPoint_2D(u,v)
                anchor = ogr.Geometry(ogr.wkbPoint)
                anchor.AddPoint_2D(*path[0])
                rest = line
                for key in dict.fromkeys((n,"BOĞAZ",dest)):
                    rest = rest.Difference(water[key])
                if (not anchor.Within(water[n]) or not rest.IsEmpty() or line.Intersects(_valid(self.study_union))
                        or not self._rect_display(box).Within(water[dest]) or self._overlap_area(box)>0
                        or any(_box_overlap(box,o,.8) for o in obstacles + placed)):
                    raise ValueError(f"CP03 water leader conflict {n} {box} {rest.Length()}")
                xs, ys = zip(*(self._to_mm(*p) for p in path))
                self.page.plot(xs,ys,color=self.C["water_label"],lw=lw(.16),zorder=21,
                               marker="o",markersize=lw(.52),markeredgewidth=0,markevery=[0])
                self.text(mx,my,s,"water_label",ha="center",va="center",color=self.C["water_label"],container="map_frame")
                placed.append(box)
                rec["placed"].append(dict(feature=fid,text=plain,tracking=self.style["typography"].get("water_label_tracking","none"),
                    rule="water-only leader to interior anchor, label outside study area",leader_utm35n=path,box_mm=box))
                continue
            if -neg * self.mm_per_unit ** 2 < w * h * 2.0:
                rec["unplaced"].append({"feature": fid, "reason": "feature_too_small_at_scale"}); continue
            c = part.Centroid()
            x0, x1, y0, y1 = part.GetEnvelope()
            pts = [(x0 + step * (i + 0.5), y0 + step * (j + 0.5))
                   for i in range(int((x1 - x0) / step) + 1) for j in range(int((y1 - y0) / step) + 1)]
            pts.sort(key=lambda p: ((p[0] - c.GetX()) ** 2 + (p[1] - c.GetY()) ** 2, p))
            ok = False
            for x, y in pts:
                mx, my = self._to_mm(x, y)
                box = [mx - w / 2 - 0.8, my - h / 2 - 0.6, mx + w / 2 + 0.8, my + h / 2 + 0.6]
                if box[0] < mb[0] + 1 or box[2] > mb[2] - 1 or box[1] < mb[1] + 1 or box[3] > mb[3] - 1:
                    continue
                if any(_box_overlap(box, o, 0.8) for o in obstacles + placed):
                    continue
                if not self._rect_display(box).Within(part) or self._overlap_area(box) > 0.0:
                    continue
                self.text(mx, my, s, "water_label", ha="center", va="center", color=self.C["water_label"],
                          container="map_frame")
                placed.append(box)
                rec["placed"].append({"feature": fid, "text": plain, "tracking": self.style["typography"].get(
                    "water_label_tracking", "none"), "rule": "label box entirely on visible water outside the study area"})
                ok = True
                break
            if not ok:
                rec["unplaced"].append({"feature": fid, "reason": "no_position_entirely_on_water"})

    def _tracked(self, s: str) -> str:
        """Harf aralığı (atlas deniz adları): matplotlib izleme desteklemez; harfler arasına kıl boşluk (U+200A)
        eklenir. Yalnız görünüm; kayıtlarda özgün ad tutulur."""
        mode = self.style["typography"].get("water_label_tracking")
        sp = {"hair_space": "\u200a", "thin_space": "\u2009"}.get(mode)
        if sp is None:
            return s
        # harfler arası izleme; sözcükler arasında em boşluğu (atlas deniz adı düzeni)
        return "\u2003".join(sp.join(w) for w in s.split(" "))

    def _north_arrow(self, cx: float, cy: float, w: float, h: float, ang: float) -> None:
        a = math.radians(-ang)
        def rot(x: float, y: float) -> tuple[float, float]:
            return (cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a))
        tip, base_l, base_r, notch = rot(0, h / 2), rot(-w / 2, -h / 2), rot(w / 2, -h / 2), rot(0, -h / 4)
        self.page.add_patch(MplPolygon([tip, base_l, notch], closed=True, fc=self.C["primary_ink"],
                                       ec=self.C["primary_ink"], lw=lw(0.12), zorder=24))
        self.page.add_patch(MplPolygon([tip, notch, base_r], closed=True, fc=self.C["page_background"],
                                       ec=self.C["primary_ink"], lw=lw(0.12), zorder=24))
        lx, ly = rot(0, h / 2 + 1.0)
        self.text(lx, ly, self.tr.t("north.label"), "north_label", ha="center", va="bottom", container="map_frame",
                  rotation=-ang)

    def _scale_bar(self, x: float, y: float, sb: dict[str, Any]) -> None:
        L = sb["display_length_mm"]
        ticks = sb["ticks_m"]
        h = 1.1
        fr = [t / sb["length_m"] for t in ticks]
        for i in range(len(ticks) - 1):
            fc = self.C["scale_fill_dark"] if i % 2 == 0 else self.C["scale_fill_light"]
            self.page.add_patch(Rectangle((x + L * fr[i], y), L * (fr[i + 1] - fr[i]), h, fc=fc, ec=self.C["primary_ink"],
                                          lw=lw(self.L["scale_bar_outline"]), zorder=24, joinstyle="miter"))
        labels, unit, _ = self._scale_texts(sb)
        for f, s in zip(fr, labels):
            self.text(x + L * f, y + h + 0.9, s, "scale_label", ha="center", va="bottom", container="map_frame")
        last_w = self.measure(labels[-1], "scale_label")[0]
        self.text(x + L + last_w / 2 + 1.2, y + h + 0.9, unit, "scale_label", va="bottom", container="map_frame")
        sb["bar_box_mm"] = [x, y, x + L, y + h]
        sb["labels"] = labels

    def _fit_scale_bar(self, ref: tuple[float, float]) -> dict[str, Any]:
        """Jeodezik ölçek çubuğu; bölüm sayısı etiketlerin sığmasına göre DİNAMİK seçilir: en çok bölümden başlanır,
        komşu etiketler arasında en az ``min_gap`` boşluk yoksa önce ilk bölümün ikiye bölünmesinden, sonra bölüm
        sayısından vazgeçilir. Uzunluk ve jeodezik doğruluk değişmez (yalnız ara işaretler)."""
        S = self.style["scale_bar"]
        mb = self.map_box
        # en küçük boşluk: sabit alt sınır ile etiket puntosunun em'inin büyüğü (küçük puntoda da okunur ayrım)
        min_gap = round(max(float(S.get("min_label_gap_mm", 1.2)),
                            float(S.get("min_label_gap_em", 0.0)) * self.F["scale_label"] / PT_PER_MM), 3)
        tried = []
        last = None
        for n in range(int(S["segments"]), 1, -1):
            for split in (True, False):
                sb = geo.scale_bar(self.gf, self.frame, mb[2] - mb[0], ref, nice_lengths=S["nice_lengths_m"],
                                   target_fraction=S["target_fraction_of_frame"], segments=n, split_first=split)
                labels, _u, _v = self._scale_texts(sb)
                L = sb["display_length_mm"]
                xs = [L * t / sb["length_m"] for t in sb["ticks_m"]]
                ws = [self.measure(s, "scale_label")[0] for s in labels]
                gaps = [(xs[i + 1] - xs[i]) - (ws[i] + ws[i + 1]) / 2 for i in range(len(xs) - 1)]
                g = min(gaps) if gaps else float("inf")
                tried.append({"max_segments": n, "split_first": split, "ticks_m": sb["ticks_m"],
                              "min_label_gap_mm": round(g, 3)})
                last = sb
                if g >= min_gap:
                    sb["label_fit"] = {"policy": "largest segment count whose labels keep the minimum gap",
                                       "min_gap_mm": min_gap, "tried": tried}
                    return sb
        assert last is not None
        last["label_fit"] = {"policy": "no candidate kept the minimum gap; fewest segments used", "min_gap_mm": min_gap,
                             "tried": tried}
        return last

    def _scale_texts(self, sb: dict[str, Any]) -> tuple[list[str], str, list[float]]:
        """Ölçek etiketleri: yuvarlak bölüm sınırları (ör. 0, 5, 10, 20, 30), her değer kendi gereken ondalığıyla;
        birim ayrı."""
        unit_km = sb["label_unit"] == "km"
        vals = [t / (1000 if unit_km else 1) for t in sb["ticks_m"]]
        labels = [self.tr.number(v, decimals_for([v])) for v in vals]
        return labels, self.tr.t("unit.km" if unit_km else "unit.m"), vals

    # --- graticule etiketleri ------------------------------------------------------------------------------------------
    def _graticule_labels(self) -> None:
        if not self.grat:
            return
        mb = self.map_box
        step = self.grat["step_deg"]
        d = decimals_for([step, step * 2, step * 3])
        gap = self.SP["graticule_label_gap"]
        placed: list[list[float]] = [self.title_clear_box]
        out = []
        for lab in self.grat["labels"]:
            xm = mb[0] + (lab["x"] - self.frame[0]) * self.mm_per_unit
            ym = mb[1] + (lab["y"] - self.frame[1]) * self.mm_per_unit
            s = self.tr.degree(lab["value"], lab["axis"], d)
            e = lab["edge"]
            if e == "right":  # sağ kenarda panel var: etiket harita kenarından kopuk kalırdı → yazılmaz
                out.append({**lab, "text": s, "placed": False, "reason": "right_edge_occupied_by_panel"})
                continue
            if e == "bottom":
                args = (xm, mb[1] - gap, s, "graticule_label"); kw = dict(ha="center", va="top")
            elif e == "top":
                args = (xm, mb[3] + gap, s, "graticule_label"); kw = dict(ha="center", va="bottom")
            elif e == "left":
                args = (mb[0] - gap, ym, s, "graticule_label"); kw = dict(ha="center", va="bottom", rotation=90)
            else:
                args = (self.panel_box[2] + gap, ym, s, "graticule_label"); kw = dict(ha="center", va="top", rotation=90)
            w, hh, _ = self.measure(s, "graticule_label")
            if e in ("bottom", "top"):
                box = [xm - w / 2, args[1] - (hh if e == "bottom" else 0), xm + w / 2, args[1] + (hh if e == "top" else 0)]
            else:
                bx = args[0]
                box = [bx - hh, ym - w / 2, bx + hh, ym + w / 2]
            if any(_box_overlap(box, p, 1.0) for p in placed) or box[0] < self.outer[0] or box[2] > self.outer[2] \
                    or box[1] < self.outer[1] or box[3] > self.outer[3]:
                out.append({**lab, "text": s, "placed": False, "reason": "collision_or_outside"})
                continue
            if e == "right" and not (self.panel_box[1] <= ym <= self.panel_box[3]):
                out.append({**lab, "text": s, "placed": False, "reason": "outside_panel_span"}); continue
            item = self.text(*args, container="gutter", color=self.C["secondary_ink"], **kw)
            placed.append(box)
            out.append({**lab, "text": s, "placed": True, "x_mm": xm, "y_mm": ym, "text_box_mm": item.box_mm})
            # kenar çentiği
            if e in ("bottom", "top"):
                yy = mb[1] if e == "bottom" else mb[3]
                self.page.plot([xm, xm], [yy, yy + (-1.0 if e == "bottom" else 1.0)], color=self.C["frame"],
                               lw=lw(self.L["graticule_tick"]), zorder=22)
            elif e == "left":
                self.page.plot([mb[0], mb[0] - 1.0], [ym, ym], color=self.C["frame"], lw=lw(self.L["graticule_tick"]), zorder=22)
        self.sheet.record["graticule"] = {"step_deg": step, "geographic_bounds": self.grat["geographic_bounds"],
                                          "meridians": [m["value"] for m in self.grat["meridians"]],
                                          "parallels": [p["value"] for p in self.grat["parallels"]],
                                          "labels": out}
