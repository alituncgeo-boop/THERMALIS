"""Bilimsel semboloji: palet uygunluğu, sınıflandırma/normalizasyon ve TEK kanonik renk eşleme nesnesi.

Harita ve lejant aynı ``ColorMapping`` nesnesinden üretilir. Sınıf aralıkları sağdan kapalıdır: ``(a, b]``; alt ucu
açık olmayan ilk sınıf ``[e0, e1]``. Renderer bilimsel eşik üretmez: eşikler MapSpec'ten gelir; veri bağımlı yöntemler
(eşit aralık, çeyreklik, doğal kırılma, standart sapma) yalnız ``presentation_only: true`` ile ve izlenebilir türetme
kaydıyla çalışır. Durum kodları maskeleri değerlerden bağımsız taşır (NoData ≠ su ≠ alan dışı ≠ bilinmeyen).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from ..heat.contracts import fingerprint
from . import colorscience as cs
from . import registry
from .errors import CartographyError

# Hücre durum kodları (değerden bağımsız maske semantiği)
VALID, NODATA, QUALITY_EXCLUDED, OUTSIDE_DOMAIN, WATER, UNKNOWN_SURFACE, UNDER, OVER = range(8)
STATE_NAMES = {VALID: "valid", NODATA: "nodata", QUALITY_EXCLUDED: "quality_excluded", OUTSIDE_DOMAIN: "outside_domain",
               WATER: "water", UNKNOWN_SURFACE: "unknown_surface", UNDER: "out_of_range_low", OVER: "out_of_range_high"}
STATE_TOKENS = {NODATA: "nodata", QUALITY_EXCLUDED: "quality_excluded", OUTSIDE_DOMAIN: "outside_domain",
                WATER: "inland_water", UNKNOWN_SURFACE: "unknown_surface", UNDER: "out_of_range_low",
                OVER: "out_of_range_high"}
STATE_LEGEND_KEYS = {NODATA: "legend.nodata", QUALITY_EXCLUDED: "legend.quality_excluded",
                     OUTSIDE_DOMAIN: "legend.outside_domain", WATER: "legend.water",
                     UNKNOWN_SURFACE: "legend.unknown_surface"}

CLASSIFIED_METHODS = ("fixed_thresholds", "user_breaks", "equal_interval", "quantile", "natural_breaks",
                      "standard_deviation")
DATA_DEPENDENT = ("equal_interval", "quantile", "natural_breaks", "standard_deviation")
CONTINUOUS_METHODS = ("continuous", "diverging", "logarithmic")
METHODS = CLASSIFIED_METHODS + CONTINUOUS_METHODS + ("categorical",)

# Nicelik türü → izin verilen palet anlamı (yanlış veri türüne palet uygulanmasını engeller)
QUANTITY_SEMANTICS = {
    "ratio_sequential": ("sequential",),
    "interval_sequential": ("sequential",),
    "signed_difference": ("diverging",),
    "nominal": ("categorical", "binary"),
    "ordinal": ("ordinal", "sequential"),
    "binary": ("binary", "categorical"),
    "cyclic": ("cyclic",),
    "uncertainty": ("uncertainty",),
}
METHOD_SEMANTICS = {
    "categorical": ("categorical", "binary", "ordinal"),
    "diverging": ("diverging",),
}


def hex_rgba(h: str) -> tuple[int, int, int, int]:
    r, g, b = cs.hex_to_rgb(h)
    return (round(r * 255), round(g * 255), round(b * 255), 255)


def _rgba(row: Sequence[float]) -> tuple[int, int, int, int]:
    return (int(round(row[0] * 255)), int(round(row[1] * 255)), int(round(row[2] * 255)), 255)


@dataclass(frozen=True)
class ClassDef:
    index: int
    lower: float | None   # None = −∞
    upper: float | None   # None = +∞
    lower_closed: bool
    rgba: tuple[int, int, int, int]
    label_key: str | None = None  # kategorik sınıflar için çeviri anahtarı
    code: int | None = None       # kategorik kod


@dataclass
class ColorMapping:
    """Kanonik renk eşleme. ``apply`` ve ``legend_items`` aynı tablo/sınırları kullanır."""

    kind: str                      # classified | continuous | categorical
    method: str
    palette: dict[str, Any]
    classes: list[ClassDef] = field(default_factory=list)
    lut: np.ndarray | None = None  # sürekli: (N, 4) uint8
    norm: dict[str, Any] = field(default_factory=dict)
    special: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    under_over_policy: str = "not_applicable"
    derivation: dict[str, Any] | None = None
    color_mode: str = "colour"     # colour | monochrome (açıkça seçilen sunum politikası)
    redundant_encoding: dict[str, Any] | None = None  # monokrom: işaret taraması gibi rengin yerine geçen kodlama

    # --- değer → sınıf/renk --------------------------------------------------------------------------------------
    def classify(self, values: np.ndarray, state: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Döner: (sınıf indeksi (−1 = geçersiz/özel), güncellenmiş durum). Değerler değiştirilmez."""
        state = state.copy()
        idx = np.full(values.shape, -1, dtype=np.int32)
        valid = state == VALID
        v = values
        if self.kind == "categorical":
            for c in self.classes:
                idx[valid & (v == c.code)] = c.index
            unknown = valid & (idx < 0)
            if unknown.any():
                raise CartographyError("categorical_code_not_in_legend",
                                       sorted({float(x) for x in np.unique(v[unknown])})[:10])
            return idx, state
        if self.kind == "classified":
            edges = [c.upper for c in self.classes[:-1]]
            first, last = self.classes[0], self.classes[-1]
            with np.errstate(invalid="ignore"):
                k = np.searchsorted(np.asarray(edges, dtype=float), v, side="left")  # (a, b] sağdan kapalı
            idx[valid] = k[valid]
            if first.lower is not None:
                below = valid & (v < first.lower)
                self._out_of_range(below, idx, state, UNDER)
            if last.upper is not None:
                above = valid & (v > last.upper)
                self._out_of_range(above, idx, state, OVER)
            return idx, state
        # sürekli
        t = self._normalize(v, valid, state)
        n = len(self.lut)
        with np.errstate(invalid="ignore"):
            k = np.floor(t * n).astype(np.int64, copy=False)
        k = np.clip(k, 0, n - 1)
        ok = state == VALID
        idx[ok] = k[ok]
        if self.under_over_policy == "extend_end_colors":  # uç renkle gösterilir; durum UNDER/OVER olarak kalır
            idx[state == UNDER] = 0
            idx[state == OVER] = n - 1
        return idx, state

    def _out_of_range(self, mask: np.ndarray, idx: np.ndarray, state: np.ndarray, code: int) -> None:
        if not mask.any():
            return
        pol = self.under_over_policy
        if pol == "extend_end_colors":
            idx[mask] = 0 if code == UNDER else len(self.classes) - 1 if self.kind == "classified" else len(self.lut) - 1
            state[mask] = code  # durum kaydedilir; renk uç sınıfın rengi
            # uç renkle gösterilen değer geçerli sayılmaz: lejant ◄/► ile belirtir
        elif pol == "distinct_out_of_range":
            idx[mask] = -1
            state[mask] = code
        else:
            raise CartographyError("values_out_of_range", {"policy": pol, "count": int(mask.sum())})

    def _normalize(self, v: np.ndarray, valid: np.ndarray, state: np.ndarray) -> np.ndarray:
        n = self.norm
        vmin, vmax = n["vmin"], n["vmax"]
        t = np.full(v.shape, np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            if n["type"] == "log":
                nonpos = valid & (v <= 0)
                if nonpos.any():
                    if n.get("nonpositive_policy") == "mask_as_nodata":
                        state[nonpos] = NODATA
                    else:
                        raise CartographyError("log_scale_nonpositive_values", int(nonpos.sum()))
                ok = state == VALID
                t[ok] = (np.log10(v[ok]) - math.log10(vmin)) / (math.log10(vmax) - math.log10(vmin))
            elif n["type"] == "diverging":
                c = n["center"]
                ok = state == VALID
                lo = ok & (v <= c)
                hi = ok & (v > c)
                t[lo] = 0.5 * (v[lo] - vmin) / (c - vmin)
                t[hi] = 0.5 + 0.5 * (v[hi] - c) / (vmax - c)
            else:
                ok = state == VALID
                t[ok] = (v[ok] - vmin) / (vmax - vmin)
        ok = state == VALID
        below = ok & (t < 0)
        above = ok & (t > 1)
        if below.any() or above.any():
            pol = self.under_over_policy
            if pol == "extend_end_colors":
                state[below] = UNDER; state[above] = OVER
                t[below] = 0.0; t[above] = 1.0
            elif pol == "distinct_out_of_range":
                state[below] = UNDER; state[above] = OVER
            else:
                raise CartographyError("values_out_of_range", {"policy": pol, "count": int(below.sum() + above.sum())})
        return t

    def colorize(self, idx: np.ndarray, state: np.ndarray) -> np.ndarray:
        """Sınıf indeksi + durum → RGBA uint8 (H, W, 4). Ara renk üretilmez (yalnız tablo renkleri)."""
        table = self.table_rgba()
        out = np.zeros(idx.shape + (4,), dtype=np.uint8)
        has = idx >= 0
        out[has] = table[idx[has]]
        for code, rgba in self.special.items():
            m = (state == code) & ~has
            out[m] = rgba
        return out

    def table_rgba(self) -> np.ndarray:
        if self.kind == "continuous":
            return self.lut
        return np.asarray([c.rgba for c in self.classes], dtype=np.uint8)

    def used_colors(self) -> list[tuple[int, int, int, int]]:
        return [tuple(int(x) for x in r) for r in self.table_rgba()]

    # --- kimlik ---------------------------------------------------------------------------------------------------
    def as_record(self) -> dict[str, Any]:
        return {
            "schema": "thermalis.cartography.color-mapping/1",
            "kind": self.kind, "method": self.method,
            "palette": registry.palette_ref(self.palette),
            "interval_semantics": "right_closed (a, b]; lowest bounded class [e0, e1]",
            "classes": [{"index": c.index, "lower": c.lower, "upper": c.upper, "lower_closed": c.lower_closed,
                         "rgba": list(c.rgba), "label_key": c.label_key, "code": c.code} for c in self.classes],
            "lut_sha256": fingerprint(self.lut.tolist()) if self.lut is not None else None,
            "lut_size": int(len(self.lut)) if self.lut is not None else None,
            "norm": self.norm,
            "special": {STATE_NAMES[k]: list(v) for k, v in sorted(self.special.items())},
            "under_over_policy": self.under_over_policy,
            "derivation": self.derivation,
            # renkli eşleme kaydı (ve kimliği) CE06-B öncesiyle aynı kalır; yalnız monokromda alan eklenir
            **({"color_mode": self.color_mode, "redundant_encoding": self.redundant_encoding}
               if self.color_mode != "colour" else {}),
        }

    def hatched_classes(self) -> set[int]:
        enc = self.redundant_encoding or {}
        return {int(i) for i in enc.get("class_indices", [])}

    def mapping_id(self) -> str:
        return fingerprint(self.as_record())


# --- yapılandırma ---------------------------------------------------------------------------------------------------

def check_palette_semantics(palette: dict[str, Any], quantity_semantics: str, method: str) -> None:
    allowed = QUANTITY_SEMANTICS.get(quantity_semantics)
    if allowed is None:
        raise CartographyError("unknown_quantity_semantics", quantity_semantics)
    st = palette["semantic_type"]
    if st not in allowed:
        raise CartographyError("palette_semantics_mismatch", {"palette": palette["palette_id"], "palette_type": st,
                                                             "quantity_semantics": quantity_semantics})
    if method in METHOD_SEMANTICS and st not in METHOD_SEMANTICS[method]:
        raise CartographyError("palette_method_mismatch", {"palette_type": st, "method": method})


def _sample(table: np.ndarray, t: float) -> tuple[int, int, int, int]:
    i = int(round(min(max(t, 0.0), 1.0) * (len(table) - 1)))
    return _rgba(table[i])


def _validate_breaks(edges: Sequence[float]) -> list[float]:
    e = [float(x) for x in edges]
    if not e:
        raise CartographyError("empty_class_breaks")
    if any(not math.isfinite(x) for x in e):
        raise CartographyError("non_finite_class_break")
    if any(b <= a for a, b in zip(e, e[1:])):
        raise CartographyError("class_breaks_not_strictly_increasing", e)
    return e


def classified_mapping(edges: Sequence[float], *, open_low: bool, open_high: bool, palette: dict[str, Any],
                       method: str, under_over_policy: str, center: float | None = None,
                       derivation: dict[str, Any] | None = None) -> ColorMapping:
    e = _validate_breaks(edges)
    bounds: list[tuple[float | None, float | None, bool]] = []
    if open_low:
        bounds.append((None, e[0], False))
    for i, (a, b) in enumerate(zip(e, e[1:])):
        bounds.append((a, b, (i == 0 and not open_low)))
    if open_high:
        bounds.append((e[-1], None, False))
    n = len(bounds)
    if n < 2:
        raise CartographyError("too_few_classes", n)
    table = palette["table"]
    if palette["semantic_type"] == "diverging":
        if center is None or not any(abs(x - center) < 1e-12 for x in e):
            raise CartographyError("diverging_center_not_on_break", center)
        lows = [i for i, (_, b, _) in enumerate(bounds) if b is not None and b <= center]
        highs = [i for i in range(n) if i not in lows]
        colors = {}
        for j, i in enumerate(lows):
            colors[i] = _sample(table, 0.5 * (j + 0.5) / len(lows))
        for j, i in enumerate(highs):
            colors[i] = _sample(table, 0.5 + 0.5 * (j + 0.5) / len(highs))
    else:
        colors = {i: _sample(table, (i + 0.5) / n) for i in range(n)}
    classes = [ClassDef(i, lo, hi, lc, colors[i]) for i, (lo, hi, lc) in enumerate(bounds)]
    pol = under_over_policy
    if open_low and open_high:
        pol = "not_applicable"
    elif pol == "not_applicable":
        raise CartographyError("under_over_policy_required_for_bounded_classes")
    return ColorMapping("classified", method, palette, classes=classes, under_over_policy=pol,
                        norm={"type": "classes", "center": center}, derivation=derivation)


def continuous_mapping(*, palette: dict[str, Any], method: str, vmin: float, vmax: float, center: float | None,
                       under_over_policy: str, nonpositive_policy: str | None = None) -> ColorMapping:
    if not (math.isfinite(vmin) and math.isfinite(vmax)) or vmax <= vmin:
        raise CartographyError("invalid_normalization_range", [vmin, vmax])
    if under_over_policy not in ("extend_end_colors", "distinct_out_of_range", "error"):
        raise CartographyError("invalid_under_over_policy", under_over_policy)
    norm: dict[str, Any] = {"type": "linear", "vmin": vmin, "vmax": vmax}
    if method == "diverging":
        if center is None or not (vmin < center < vmax):
            raise CartographyError("diverging_center_outside_range", center)
        norm.update({"type": "diverging", "center": center})
    elif method == "logarithmic":
        if vmin <= 0:
            raise CartographyError("log_scale_invalid_domain", vmin)
        if nonpositive_policy not in ("mask_as_nodata", "error"):
            raise CartographyError("log_scale_nonpositive_policy_required")
        norm.update({"type": "log", "nonpositive_policy": nonpositive_policy})
    lut = np.asarray([_rgba(r) for r in palette["table"]], dtype=np.uint8)
    return ColorMapping("continuous", method, palette, lut=lut, norm=norm, under_over_policy=under_over_policy)


def categorical_mapping(categories: Sequence[dict[str, Any]], palette: dict[str, Any]) -> ColorMapping:
    table = palette["table"]
    seen_codes, seen_colors, classes = set(), set(), []
    if palette.get("max_classes") and len(categories) > palette["max_classes"]:
        raise CartographyError("too_many_categories_for_palette", len(categories))
    for i, c in enumerate(categories):
        code, ci = c.get("code"), c.get("color_index")
        if not isinstance(code, int) or code in seen_codes:
            raise CartographyError("invalid_or_duplicate_category_code", code)
        if not isinstance(ci, int) or not (0 <= ci < len(table)):
            raise CartographyError("invalid_category_color_index", ci)
        if ci in seen_colors:
            raise CartographyError("duplicate_category_color", ci)
        if not c.get("label_key"):
            raise CartographyError("category_label_key_required", code)
        seen_codes.add(code); seen_colors.add(ci)
        classes.append(ClassDef(i, None, None, False, _rgba(table[ci]), label_key=c["label_key"], code=code))
    if len(classes) < 1:
        raise CartographyError("no_categories")
    return ColorMapping("categorical", "categorical", palette, classes=classes, norm={"type": "categorical"})


def attach_special_colors(m: ColorMapping, colors: dict[str, str]) -> ColorMapping:
    for code, token in STATE_TOKENS.items():
        m.special[code] = hex_rgba(colors[token])
    return m


def gray_rgba(rgba: Sequence[int]) -> tuple[int, int, int, int]:
    """sRGB rengi aynı CIE L*'li nötr griye çevirir (monokrom sunum; açıklık sırası korunur)."""
    g = cs.neutral_gray_same_lightness(np.asarray(rgba[:3], dtype=float) / 255.0)
    v = int(round(float(g[0]) * 255))
    return (v, v, v, int(rgba[3]) if len(rgba) > 3 else 255)


def gray_hex(h: str) -> str:
    r, g, b, _ = gray_rgba(hex_rgba(h))
    return f"#{r:02X}{g:02X}{b:02X}"


def monochrome_mapping(m: ColorMapping) -> ColorMapping:
    """Açıkça seçilen monokrom sunum: aynı sınıflar/sınırlar/normalizasyon, renkler aynı L*'li griler.

    Simetrik ıraksak işaret yalnız açıklıktan okunamaz (iki kol aynı L* aralığını paylaşır). Sınıflı ıraksak
    haritada merkezin altındaki sınıflara ek (yedek) bir tarama kodlaması verilir; sürekli ıraksak harita monokromda
    temsil edilemez (QA engelleyici). Değerler, sınıflar ve alanlar değiştirilmez."""
    from dataclasses import replace

    classes = [replace(c, rgba=gray_rgba(c.rgba)) for c in m.classes]
    lut = None if m.lut is None else np.asarray([gray_rgba(r) for r in m.lut], dtype=np.uint8)
    special = {k: gray_rgba(v) for k, v in m.special.items()}
    enc: dict[str, Any] | None = None
    if m.kind == "classified" and m.palette.get("semantic_type") == "diverging":
        c = m.norm.get("center")
        idx = [k.index for k in m.classes if k.upper is not None and c is not None and k.upper <= c]
        enc = {"kind": "sign_hatch", "side": "below_center", "center": c, "class_indices": idx,
               "pattern": "-45° lines (display only)",
               "note": "classes at or below the diverging centre carry a hatch; sign is not encoded by lightness alone"}
    elif m.kind == "continuous" and m.norm.get("type") == "diverging":
        enc = {"kind": "none", "unsupported": "continuous_diverging_sign_not_encodable_in_monochrome"}
    return replace(m, classes=classes, lut=lut, special=special, color_mode="monochrome", redundant_encoding=enc)


def monochrome_categorical_separation(m: ColorMapping, min_delta_l: float) -> dict[str, Any]:
    """Monokrom kategorik uygunluk: görüntülenen kategoriler arasındaki en küçük L* farkı."""
    labs = [float(cs.srgb_to_lab(np.asarray(c.rgba[:3], dtype=float) / 255.0)[0]) for c in m.classes]
    rows = []
    for i in range(len(labs)):
        for j in range(i + 1, len(labs)):
            rows.append({"a": m.classes[i].code, "b": m.classes[j].code, "delta_l": round(abs(labs[i] - labs[j]), 2)})
    worst = min(rows, key=lambda r: r["delta_l"], default=None)
    ok = worst is None or worst["delta_l"] >= min_delta_l
    return {"threshold": min_delta_l, "min_pair": worst, "lightness": [round(x, 2) for x in labs],
            "status": "PASS" if ok else "FAIL",
            "verdict": "suitable" if ok else "profile_unsuitable_for_monochrome"}


# --- veri bağımlı (yalnız sunum) sınıf sınırları ---------------------------------------------------------------------

def _fisher_jenks(sorted_vals: np.ndarray, k: int) -> list[float]:
    """Fisher (1958) optimal 1B bölümleme (Jenks doğal kırılmaları), vektörleştirilmiş DP. Girdi sıralı örnek."""
    x = sorted_vals.astype(float)
    n = len(x)
    if n < k:
        raise CartographyError("too_few_values_for_classes", n)
    c1 = np.concatenate([[0.0], np.cumsum(x)])
    c2 = np.concatenate([[0.0], np.cumsum(x * x)])

    def ssd(i0: np.ndarray, i1: int) -> np.ndarray:  # [i0, i1) aralığı
        cnt = i1 - i0
        s = c1[i1] - c1[i0]
        return (c2[i1] - c2[i0]) - s * s / cnt

    inf = np.inf
    cost = np.full((k + 1, n + 1), inf)
    back = np.zeros((k + 1, n + 1), dtype=np.int64)
    cost[0, 0] = 0.0
    for c in range(1, k + 1):
        for i in range(c, n + 1):
            j = np.arange(c - 1, i)
            cand = cost[c - 1, j] + ssd(j, i)
            b = int(np.argmin(cand))
            cost[c, i] = cand[b]
            back[c, i] = j[b]
    cuts, i = [], n
    for c in range(k, 0, -1):
        j = back[c, i]
        cuts.append(j)
        i = j
    cuts = sorted(cuts)[1:]  # ilk kesim 0
    return [float(x[j - 1]) for j in cuts]  # sınıf üst sınırları (sağdan kapalı)


def derive_presentation_breaks(method: str, sample: np.ndarray, n_classes: int, *, sample_note: str
                               ) -> tuple[list[float], bool, bool, dict[str, Any]]:
    """Veri bağımlı sunum sınırları. Döner: (kenarlar, alt açık, üst açık, türetme kaydı). Bilimsel sınıf DEĞİLDİR."""
    v = np.asarray(sample, dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        raise CartographyError("no_valid_values_for_classification")
    if not (2 <= n_classes <= 12):
        raise CartographyError("invalid_class_count", n_classes)
    vmin, vmax = float(v.min()), float(v.max())
    if vmax == vmin:
        raise CartographyError("constant_values_cannot_be_classified", vmin)
    if method == "equal_interval":
        edges = list(np.linspace(vmin, vmax, n_classes + 1)); lo, hi = False, False
    elif method == "quantile":
        edges = list(np.quantile(v, np.linspace(0, 1, n_classes + 1), method="linear")); lo, hi = False, False
    elif method == "natural_breaks":
        s = np.sort(v)
        if s.size > 1000:  # 1000 eşit aralıklı sıra istatistiği (deterministik yaklaşım; kayda yazılır)
            s = s[np.linspace(0, s.size - 1, 1000).round().astype(int)]
        uppers = _fisher_jenks(s, n_classes)
        edges = [vmin] + uppers + [vmax]; lo, hi = False, False
    elif method == "standard_deviation":
        m, sd = float(v.mean()), float(v.std())
        if sd == 0:
            raise CartographyError("constant_values_cannot_be_classified", m)
        k = n_classes - 1
        edges = [m + sd * (i - (k - 1) / 2) for i in range(k)]; lo, hi = True, True
    else:
        raise CartographyError("not_a_data_dependent_method", method)
    raw = [float(x) for x in edges]
    if any(b <= a for a, b in zip(raw, raw[1:])):
        raise CartographyError("duplicate_class_breaks_from_data", method)
    # okunur sunum sınırları: en küçük aralığın büyüklük basamağına yuvarlanır; uç sınırlar veriyi dışarıda
    # bırakmayacak yönde (alt: aşağı, üst: yukarı). Yuvarlanmış kenarlar sınıflamanın KENDİSİDİR; ham kenarlar kayıtta.
    mg = float(min(b - a for a, b in zip(raw, raw[1:])))
    d = min(6, max(0, -math.floor(math.log10(mg))))
    while True:
        k10 = 10.0 ** d
        e = [round(x, d) for x in raw]
        if not lo:
            e[0] = math.floor(raw[0] * k10) / k10
        if not hi:
            e[-1] = math.ceil(raw[-1] * k10) / k10
        if all(b > a for a, b in zip(e, e[1:])) or d >= 6:
            break
        d += 1
    edges = [float(x) for x in e]
    if any(b <= a for a, b in zip(edges, edges[1:])):
        raise CartographyError("duplicate_class_breaks_from_data", method)
    rec = {"presentation_only": True, "method": method, "n_classes": n_classes, "sample_size": int(v.size),
           "raw_edges": raw, "rounding_decimals": d,
           "sample_sha256": fingerprint([round(float(x), 9) for x in np.sort(v)[:: max(1, v.size // 5000)]]),
           "sample_note": sample_note, "data_min": vmin, "data_max": vmax, "edges": edges,
           "note": "presentation classification only; not a scientific or risk classification"}
    return edges, lo, hi, rec


# --- palet QA ---------------------------------------------------------------------------------------------------------

def palette_qa(p: dict[str, Any], selected_indices: Sequence[int] | None = None) -> dict[str, Any]:
    """Palet QA. ``selected_indices``: kategorik eşlemede paftada gerçekten kullanılan tablo indeksleri
    (``color_index``); verilirse ayrım/CVD/gri ton denetimleri yalnız ve tam olarak bu renklere uygulanır."""
    rules, _ = registry.qa_rules()
    R = {k: v["value"] for k, v in rules["palette"].items() if isinstance(v, dict)}
    table = np.asarray(p["table"], dtype=float)
    lab = cs.srgb_to_lab(table)
    L = lab[:, 0]
    st = p["semantic_type"]
    checks: list[dict[str, Any]] = []

    def add(cid: str, ok: bool, value: Any, threshold: Any, blocking: bool = True) -> None:
        checks.append({"id": cid, "status": "PASS" if ok else ("FAIL" if blocking else "WARN"), "value": value,
                       "threshold": threshold, "blocking": blocking})

    if st in ("sequential", "uncertainty", "ordinal"):
        sign = 1.0 if L[-1] >= L[0] else -1.0  # açıktan koyuya veya koyudan açığa; yön tek ve tutarlı olmalı
        rev = float(max(0.0, -np.min(sign * np.diff(L))))
        add("sequential_lightness_monotonic", rev <= R["sequential_max_lightness_reversal"], round(rev, 3),
            R["sequential_max_lightness_reversal"])
        rng = float(abs(L[-1] - L[0]))
        add("sequential_lightness_range", rng >= R["sequential_min_lightness_range"], round(rng, 2),
            R["sequential_min_lightness_range"])
        add("grayscale_order_preserved", rev <= R["sequential_max_lightness_reversal"], round(rev, 3),
            "grayscale = CIE L*; same as lightness monotonicity")
        for kind in cs.CVD_MATRICES:
            Lc = cs.srgb_to_lab(cs.simulate_cvd(table, kind))[:, 0]
            r = float(max(0.0, -np.min(sign * np.diff(Lc))))
            add(f"cvd_{kind}_lightness_monotonic", r <= 2.0, round(r, 3), 2.0, blocking=False)
    elif st == "diverging":
        n = len(L)
        imin, imax = int(np.argmin(L)), int(np.argmax(L))
        mid = (n - 1) / 2
        extreme = imax if abs(imax - mid) < abs(imin - mid) else imin
        off = abs(extreme - mid) / n
        add("diverging_midpoint_extremum", off <= R["diverging_center_tolerance"], round(off, 4),
            R["diverging_center_tolerance"])
        asym = float(np.max(np.abs(L - L[::-1])))
        add("diverging_lightness_symmetry", asym <= R["diverging_max_lightness_asymmetry"], round(asym, 2),
            R["diverging_max_lightness_asymmetry"])
        h = n // 2
        a, b = np.diff(L[:h]), np.diff(L[h:])
        mono = (np.all(a >= -0.5) or np.all(a <= 0.5)) and (np.all(b >= -0.5) or np.all(b <= 0.5))
        add("diverging_halves_monotonic", bool(mono), None, "each half monotonic in L*")
        ends = float(cs.delta_e2000(lab[0], lab[-1]))
        add("diverging_ends_distinct", ends >= 20, round(ends, 2), 20.0)
        for kind in cs.CVD_MATRICES:
            sim = cs.srgb_to_lab(cs.simulate_cvd(table[[0, -1]], kind))
            d = float(cs.delta_e2000(sim[0], sim[1]))
            add(f"cvd_{kind}_ends_distinct", d >= 10, round(d, 2), 10.0, blocking=False)
    elif st in ("categorical", "binary"):
        _distinct_checks(add, table if selected_indices is None else table[list(selected_indices)], R)
    elif st == "cyclic":
        d = float(cs.delta_e2000(lab[0], lab[-1]))
        add("cyclic_endpoint_continuity", d <= R["cyclic_max_endpoint_delta_e2000"], round(d, 3),
            R["cyclic_max_endpoint_delta_e2000"])
    else:
        add("known_semantic_type", False, st, "sequential|diverging|categorical|binary|ordinal|cyclic|uncertainty")
    if selected_indices is not None and st not in ("categorical", "binary"):
        # sıralı/ıraksak paletten seçilen kategori renkleri de birbirinden ayırt edilebilir olmalı
        _distinct_checks(add, table[list(selected_indices)], R, prefix="selected_")
    status = "FAIL" if any(c["status"] == "FAIL" for c in checks) else "PASS"
    rep = {"palette_id": p["palette_id"], "semantic_type": st, "status": status, "checks": checks}
    if selected_indices is not None:
        rep["selected_indices"] = [int(i) for i in selected_indices]
    return rep


def _distinct_checks(add: Any, sub: np.ndarray, R: dict[str, Any], prefix: str = "") -> None:
    k = len(sub)
    d = cs.min_pairwise_de(sub) if k > 1 else None
    add(f"{prefix}categorical_min_delta_e2000", d is None or d >= R["categorical_min_delta_e2000"],
        None if d is None else round(d, 2), R["categorical_min_delta_e2000"])
    for kind in cs.CVD_MATRICES:
        dc = cs.min_pairwise_de(cs.simulate_cvd(sub, kind)) if k > 1 else None
        add(f"{prefix}cvd_{kind}_min_delta_e2000", dc is None or dc >= R["categorical_min_delta_e2000_cvd"],
            None if dc is None else round(dc, 2), R["categorical_min_delta_e2000_cvd"], blocking=False)
    gl = np.sort(cs.grayscale(sub))
    step = float(np.min(np.diff(gl))) if k > 1 else None
    add(f"{prefix}grayscale_min_lightness_step", step is None or step >= 3, None if step is None else round(step, 2),
        3.0, blocking=False)


def special_color_separation(used: Sequence[tuple[int, ...]], specials: dict[str, str]) -> dict[str, Any]:
    rules, _ = registry.qa_rules()
    thr = rules["palette"]["special_color_min_delta_e2000"]["value"]
    data = np.asarray([[c[0] / 255, c[1] / 255, c[2] / 255] for c in used], dtype=float)
    lab = cs.srgb_to_lab(data)
    rows = []
    for name, h in sorted(specials.items()):
        s = cs.srgb_to_lab(np.asarray(cs.hex_to_rgb(h)))
        d = cs.delta_e2000(lab, np.broadcast_to(s, lab.shape))
        rows.append({"special": name, "min_delta_e2000": round(float(np.min(d)), 2), "pass": bool(np.min(d) >= thr)})
    return {"threshold": thr, "rows": rows, "status": "PASS" if all(r["pass"] for r in rows) else "FAIL"}
