"""CP02 — Landsat 8–9 Collection 2 Level-2 Surface Reflectance: ürün sözleşmesi, bölüm-nitelikli MTL radyometrisi,
SR_QA_AEROSOL çözümleme, ortak girdi QA neden bit maskesi, aerosol politikaları ve indekse özgü geçerlilik (saf numpy;
G/Ç yok, şehirden bağımsız).

Bilimsel dayanak: USGS LSDS-1619 (Landsat 8-9 C2 L2 Science Product Guide) QA_PIXEL / QA_RADSAT tabloları (CP01 ile aynı
çözümleyiciler, ``landsat_l2``) ve USGS C2 yüzey yansıtımı ölçek katsayıları. Şehre/projeye özgü seçimler (kanonik
aerosol politikası, dönemler, destek eşikleri) kodda DEĞİL, sahip onaylı özel yöntem kaydındadır ve çalıştırmaya
SHA-256 ile bağlanır.

Sözleşme ilkeleri:
- DN → yansıtım ölçeklemesi bir kez, float64 ara hassasiyetle; katsayılar yalnız ``LEVEL2_SURFACE_REFLECTANCE_PARAMETERS``
  bölümünden okunur. Aynı adlı ``LEVEL1_RADIOMETRIC_RESCALING`` (TOA) anahtarları ASLA kullanılmaz.
- Kodlanmış DN aralığı ile fiziksel yorumlanabilir yansıtım aralığı ayrıdır; hiçbir değer kırpılmaz veya değiştirilmez.
  Reddedilen hücreler neden koduyla bit maskesinde kalır; ham DN doğrulanmış kaynak üyesinde korunur.
- Ortak girdi QA desteği (tüm-bant ortak destek) ile indekse özgü nihai geçerlilik ayrı bit gruplarıdır.
- Aerosol geçerli-erişim / enterpolasyon bayrakları kestirim kipini anlatır, yansıtım kusuru değildir; üçüncü durum
  (ne geçerli ne enterpole) ayrı kalite sınıfıdır.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from . import landsat_l2 as L2

PRODUCT_CONTRACT_ID = "thermalis.analysis.heat.cp02.l2sp-sr-contract/1"
SR_BANDS = ("SR_B3", "SR_B4", "SR_B5", "SR_B6")
QA_BANDS = ("QA_PIXEL", "QA_RADSAT", "SR_QA_AEROSOL")
RASTER_BANDS = SR_BANDS + QA_BANDS
BAND_NUMBER = {"SR_B3": 3, "SR_B4": 4, "SR_B5": 5, "SR_B6": 6}
BAND_ROLE = {"SR_B3": "GREEN", "SR_B4": "RED", "SR_B5": "NIR", "SR_B6": "SWIR1"}
EXPECTED_DTYPES = {"SR_B3": "UInt16", "SR_B4": "UInt16", "SR_B5": "UInt16", "SR_B6": "UInt16",
                   "QA_PIXEL": "UInt16", "QA_RADSAT": "UInt16", "SR_QA_AEROSOL": "Byte"}
NP_DTYPES = {"UInt16": np.uint16, "Byte": np.uint8}
SR_FILL_DN = 0
# USGS C2 L2 yüzey yansıtımı ölçek katsayıları (ürün sözleşmesi; her sahnede bölüm-nitelikli MTL ve DATA varlık kaydıyla
# karşılaştırılır, uyuşmazlık sahneyi dışlar).
SR_SCALE = 2.75e-05
SR_OFFSET = -0.2
SR_QUANTIZE = (1, 65535)

# İndeks tanımları (yöntem CP02): (pay bandı a, çıkarılan bant b) → (a − b) / (a + b). NDBI = −NDMI yalnız talep anında.
INDICES: dict[str, tuple[str, str]] = {"NDVI": ("SR_B5", "SR_B4"), "NDMI": ("SR_B5", "SR_B6"), "MNDWI": ("SR_B3", "SR_B6")}
INDEX_IDS = tuple(INDICES)

MTL_ROOT = "LANDSAT_METADATA_FILE"
MTL_SR_SECTION = "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"
MTL_L1_SECTION = "LEVEL1_RADIOMETRIC_RESCALING"
MTL_PROCESSING_SECTION = "LEVEL2_PROCESSING_RECORD"
REGIME_FIELDS = ("ALGORITHM_SOURCE_SURFACE_REFLECTANCE", "DATA_SOURCE_OZONE", "DATA_SOURCE_WATER_VAPOR")
UNKNOWN = "unknown"


class SpectralError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


# ---------------------------------------------------------------------------------------------------------------------
# MTL: bölüm-nitelikli radyometri ve işleme rejimi

def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def mtl_reflectance(mtl: Mapping[str, Any] | None) -> dict[str, Any]:
    """``LEVEL2_SURFACE_REFLECTANCE_PARAMETERS`` bölümünden bant başına katsayılar. Düz (bölümsüz) arama YAPILMAZ: aynı
    adlı L1 TOA anahtarları sessizce dönmesin. Eksik/uyumsuz değer ``issues`` içine yazılır (varsayılan YOK)."""
    root = (mtl or {}).get(MTL_ROOT) or {}
    sec = root.get(MTL_SR_SECTION)
    out: dict[str, Any] = {"bands": {}, "issues": []}
    if not isinstance(sec, Mapping):
        out["issues"].append("mtl_sr_section_missing")
        return out
    for b, n in BAND_NUMBER.items():
        rec = {"mult": _num(sec.get(f"REFLECTANCE_MULT_BAND_{n}")), "add": _num(sec.get(f"REFLECTANCE_ADD_BAND_{n}")),
               "qmin": _num(sec.get(f"QUANTIZE_CAL_MIN_BAND_{n}")), "qmax": _num(sec.get(f"QUANTIZE_CAL_MAX_BAND_{n}")),
               "rmin": _num(sec.get(f"REFLECTANCE_MINIMUM_BAND_{n}")), "rmax": _num(sec.get(f"REFLECTANCE_MAXIMUM_BAND_{n}"))}
        out["bands"][b] = rec
        if rec["mult"] is None or rec["add"] is None:
            out["issues"].append(f"mtl_sr_scale_missing:{b}")
            continue
        if abs(rec["mult"] - SR_SCALE) > 1e-15 or abs(rec["add"] - SR_OFFSET) > 1e-12:
            out["issues"].append(f"mtl_sr_scale_mismatch:{b}")
        if rec["qmin"] is not None and rec["qmax"] is not None and (int(rec["qmin"]), int(rec["qmax"])) != SR_QUANTIZE:
            out["issues"].append(f"mtl_sr_quantize_range_mismatch:{b}")
        if rec["rmin"] is not None and rec["qmin"] is not None and \
                abs(rec["rmin"] - (rec["qmin"] * rec["mult"] + rec["add"])) > 1e-5:
            out["issues"].append(f"mtl_sr_reflectance_range_inconsistent:{b}")
    l1 = root.get(MTL_L1_SECTION) or {}
    out["l1_toa_keys_with_identical_names_present"] = isinstance(l1, Mapping) and any(
        f"REFLECTANCE_MULT_BAND_{n}" in l1 for n in BAND_NUMBER.values())
    return out


def processing_regime(mtl: Mapping[str, Any] | None, regimes: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """MTL ``LEVEL2_PROCESSING_RECORD`` alanlarından rejim etiketi. Alanlardan biri eksikse veya hiçbir tanım tam
    eşleşmezse ``unknown`` (asla varsayılan rejim atanmaz)."""
    sec = ((mtl or {}).get(MTL_ROOT) or {}).get(MTL_PROCESSING_SECTION) or {}
    fields = {k: (str(sec[k]).strip() if sec.get(k) not in (None, "") else None) for k in REGIME_FIELDS}
    if any(v is None for v in fields.values()):
        return {"regime": UNKNOWN, "fields": fields, "reason": "field_missing"}
    hits = [rid for rid, spec in sorted(regimes.items()) if all(fields.get(k) == v for k, v in spec.items())
            and set(spec) == set(REGIME_FIELDS)]
    if len(hits) != 1:
        return {"regime": UNKNOWN, "fields": fields, "reason": "no_unique_match"}
    return {"regime": hits[0], "fields": fields, "reason": None}


# ---------------------------------------------------------------------------------------------------------------------
# SR_QA_AEROSOL (C2 L2 SR aerosol QA): bit 0 dolgu, 1 geçerli aerosol erişimi, 2 su, 3–4 kullanılmıyor,
# 5 enterpole, 6–7 aerosol düzeyi (0 iklimsel, 1 düşük, 2 orta, 3 yüksek).

AEROSOL_LEVELS = {0: "climatology", 1: "low", 2: "medium", 3: "high"}


def decode_aerosol(a: np.ndarray) -> dict[str, np.ndarray]:
    if a.dtype != np.uint8:
        raise TypeError("sr_qa_aerosol_must_be_uint8")
    fill = (a & 1).astype(bool)
    valid = ((a >> 1) & 1).astype(bool)
    interp = ((a >> 5) & 1).astype(bool)
    level = ((a >> 6) & 3).astype(np.uint8)
    return {"fill": fill, "retrieval_valid": valid, "water": ((a >> 2) & 1).astype(bool), "interpolated": interp,
            "level": level, "third_state": ~fill & ~valid & ~interp, "unused_bit_set": ((a >> 3) & 3).astype(bool)}


# ---------------------------------------------------------------------------------------------------------------------
# Neden bit maskesi (UInt32, sürümlü). Bit 31 yalnız NoData gözcüsüdür.

QA_SCHEMA_ID = "thermalis.analysis.heat.cp02.spectral-reasons/1"
QA_NODATA = np.uint32(0xFFFFFFFF)
QA_DTYPE = np.uint32


@dataclass(frozen=True)
class Reason:
    bit: int
    code: str
    group: str        # common_input | aerosol_attribute | informational | index:<ID>
    meaning: str


_COMMON = (
    Reason(0, "OUTSIDE_FOOTPRINT", "common_input", "cell outside the source raster"),
    Reason(1, "QA_PIXEL_FILL", "common_input", "QA_PIXEL bit 0 (fill)"),
    Reason(2, "SR_FILL", "common_input", "SR DN 0 (fill) in any of SR_B3..SR_B6 (all-band common support)"),
    Reason(3, "AEROSOL_FILL", "common_input", "SR_QA_AEROSOL bit 0 (fill)"),
    Reason(4, "DILATED_CLOUD", "common_input", "QA_PIXEL bit 1"),
    Reason(5, "CIRRUS", "common_input", "QA_PIXEL bit 2 (high-confidence cirrus)"),
    Reason(6, "CLOUD", "common_input", "QA_PIXEL bit 3 (high-confidence cloud)"),
    Reason(7, "CLOUD_SHADOW", "common_input", "QA_PIXEL bit 4 (high-confidence cloud shadow)"),
    Reason(8, "SNOW_ICE", "common_input", "QA_PIXEL bit 5 (high-confidence snow/ice)"),
    Reason(9, "SATURATION_B3_B6", "common_input", "QA_RADSAT saturation bit of band 3, 4, 5 or 6"),
    Reason(10, "TERRAIN_OCCLUSION", "common_input", "QA_RADSAT bit 11"),
)
_ATTR = (
    Reason(11, "AEROSOL_LEVEL_HIGH", "aerosol_attribute", "SR_QA_AEROSOL level bits 6-7 == 3 (high)"),
    Reason(12, "AEROSOL_RETRIEVAL_NOT_VALID", "aerosol_attribute", "SR_QA_AEROSOL bit 1 clear (no valid direct retrieval)"),
    Reason(13, "AEROSOL_INTERPOLATED", "aerosol_attribute", "SR_QA_AEROSOL bit 5 (interpolated aerosol)"),
    Reason(14, "AEROSOL_THIRD_STATE", "aerosol_attribute", "neither valid retrieval nor interpolated (and not fill)"),
    Reason(15, "WATER_FLAG", "informational", "QA_PIXEL bit 7 water; not an invalidation; a cleared bit is not proof of land"),
    Reason(16, "AEROSOL_WATER", "informational", "SR_QA_AEROSOL bit 2 (water)"),
    Reason(17, "OUTSIDE_DOMAIN", "informational", "cell outside the CP00 analysis domain (cell-centre rule)"),
)


def _index_reasons() -> tuple[Reason, ...]:
    out = []
    for i, idx in enumerate(INDEX_IDS):
        b0 = 18 + 3 * i
        a, b = INDICES[idx]
        out += [Reason(b0, f"{idx}_INPUT_OUTSIDE_PHYSICAL", f"index:{idx}",
                       f"{a} or {b} reflectance outside the physically interpretable interval (no clipping)"),
                Reason(b0 + 1, f"{idx}_DENOMINATOR_NONPOSITIVE", f"index:{idx}", f"{a} + {b} reflectance <= 0"),
                Reason(b0 + 2, f"{idx}_DENOMINATOR_QUANTIZATION_SPAN", f"index:{idx}",
                       f"|{a} + {b}| <= q: the denominator's quantization interval spans zero")]
    return tuple(out)


REASONS: tuple[Reason, ...] = _COMMON + _ATTR + _index_reasons()
RESERVED_BITS = tuple(range(27, 31))
BIT = {r.code: np.uint32(1 << r.bit) for r in REASONS}
if len(BIT) != len(REASONS) or max(r.bit for r in REASONS) >= 27:
    raise AssertionError("cp02_reason_schema_invalid")


def _mask(*codes: str) -> np.uint32:
    m = 0
    for c in codes:
        m |= int(BIT[c])
    return np.uint32(m)


COMMON_INVALID = _mask(*(r.code for r in _COMMON))
INDEX_INVALID = {idx: _mask(f"{idx}_INPUT_OUTSIDE_PHYSICAL", f"{idx}_DENOMINATOR_NONPOSITIVE",
                            f"{idx}_DENOMINATOR_QUANTIZATION_SPAN") for idx in INDEX_IDS}
POLICY_ATTRIBUTES = {"aerosol_level_high": "AEROSOL_LEVEL_HIGH", "aerosol_retrieval_not_valid": "AEROSOL_RETRIEVAL_NOT_VALID",
                     "aerosol_interpolated": "AEROSOL_INTERPOLATED", "aerosol_third_state": "AEROSOL_THIRD_STATE"}


def qa_schema() -> dict[str, Any]:
    return {"schema": QA_SCHEMA_ID, "dtype": "UInt32", "nodata": int(QA_NODATA),
            "nodata_rule": "0xFFFFFFFF only (bit 31 is a sentinel and never a reason); 0 = no reason applies",
            "reasons": [r.__dict__ for r in REASONS], "reserved_bits": list(RESERVED_BITS), "sentinel_bit": 31,
            "multiple_reasons": "all applicable reasons are set simultaneously; no precedence",
            "index_bits_scope": "index-specific bits are evaluated only inside the footprint where no SR band is fill",
            "common_input_invalidating_mask": int(COMMON_INVALID),
            "index_invalidating_masks": {k: int(v) for k, v in INDEX_INVALID.items()}}


# ---------------------------------------------------------------------------------------------------------------------
# Radyometri ve indeksler

def reflectance(dn: np.ndarray, mult: float, add: float) -> np.ndarray:
    """SR = DN·mult + add (float64). Geçerlilik burada değerlendirilmez; değer değiştirilmez."""
    return np.asarray(dn, dtype=np.float64) * float(mult) + float(add)


def physical_dn_bounds(mult: float, add: float, interval: tuple[float, float]) -> tuple[int, int]:
    """Fiziksel aralığa (kapalı) düşen en küçük/en büyük DN (raporlama için; sınıflama reflectance üzerinden yapılır)."""
    lo, hi = interval
    dmin = math.ceil((lo - add) / mult - 1e-9)
    dmax = math.floor((hi - add) / mult + 1e-9)
    while dmin * mult + add < lo:
        dmin += 1
    while dmax * mult + add > hi:
        dmax -= 1
    return int(dmin), int(dmax)


def index_values(ra: np.ndarray, rb: np.ndarray, *, q: float, interval: tuple[float, float]
                 ) -> tuple[np.ndarray, dict[str, np.ndarray], np.ndarray]:
    """(a − b)/(a + b), float64. Döner: değer (geçersizde NaN), neden maskeleri ve birinci derece kuantalama sınırı.

    Nedenler: girdi fiziksel aralık dışı; payda <= 0 (tam sıfır dahil); |payda| <= q (kuantalama aralığı sıfırı kapsar).
    Kırpma yok; değer yalnız geçerli hücrelerde hesaplanır."""
    lo, hi = interval
    outside = (ra < lo) | (ra > hi) | (rb < lo) | (rb > hi)
    den = ra + rb
    nonpos = den <= 0
    span = np.abs(den) <= q
    ok = ~(outside | nonpos | span)
    val = np.full(ra.shape, np.nan, dtype=np.float64)
    np.divide(ra - rb, den, out=val, where=ok)
    bound = np.full(ra.shape, np.nan, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        np.divide(2.0 * q * (np.abs(ra) + np.abs(rb)), den * den, out=bound, where=den != 0)
    return val, {"outside": outside, "nonpositive": nonpos, "span": span}, bound


def ndbi_from_ndmi(ndmi: np.ndarray) -> np.ndarray:
    """NDBI = −NDMI (yöntem CP02): yalnız talep anında türetilir; ayrı NDBI arşivi üretilmez."""
    return -np.asarray(ndmi)


# ---------------------------------------------------------------------------------------------------------------------
# Neden maskesi ve politika geçerliliği

def spectral_reasons(*, sr: Mapping[str, np.ndarray], qa_pixel: np.ndarray, qa_radsat: np.ndarray, aerosol: np.ndarray,
                     footprint: np.ndarray, domain: np.ndarray | None, radiometry: Mapping[str, Mapping[str, float]],
                     interval: tuple[float, float]) -> tuple[np.ndarray, dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Tüm uygulanabilir nedenler (UInt32) + indeks değerleri (float64, indekse özgü geçerlilikte) + kuantalama sınırları.

    ``radiometry``: bant → {"mult", "add"} (bölüm-nitelikli MTL'den, doğrulanmış). ``q`` her indekste bant katsayısıdır."""
    shape = qa_pixel.shape
    for b in SR_BANDS:
        if sr[b].dtype != np.uint16:
            raise TypeError(f"{b}_must_be_uint16")
        if sr[b].shape != shape:
            raise ValueError("band_shape_mismatch")
    for a in (qa_radsat, aerosol, footprint) + ((domain,) if domain is not None else ()):
        if a.shape != shape:
            raise ValueError("band_shape_mismatch")
    r = np.zeros(shape, dtype=QA_DTYPE)

    def setb(code: str, cond: np.ndarray) -> None:
        np.bitwise_or(r, BIT[code], out=r, where=cond)

    q = L2.decode_qa_pixel(qa_pixel)
    outside = ~footprint
    setb("OUTSIDE_FOOTPRINT", outside)
    setb("QA_PIXEL_FILL", q["fill"])
    sr_fill = np.zeros(shape, dtype=bool)
    for b in SR_BANDS:
        sr_fill |= sr[b] == SR_FILL_DN
    setb("SR_FILL", sr_fill & footprint)
    ae = decode_aerosol(aerosol)
    setb("AEROSOL_FILL", ae["fill"])
    setb("DILATED_CLOUD", q["dilated_cloud"]); setb("CIRRUS", q["cirrus"]); setb("CLOUD", q["cloud"])
    setb("CLOUD_SHADOW", q["cloud_shadow"]); setb("SNOW_ICE", q["snow"]); setb("WATER_FLAG", q["water"])
    sat = np.zeros(shape, dtype=bool)
    for b in SR_BANDS:                       # QA_RADSAT: bant n doygunluğu bit (n − 1)
        sat |= L2.bit(qa_radsat, BAND_NUMBER[b] - 1)
    setb("SATURATION_B3_B6", sat)
    setb("TERRAIN_OCCLUSION", L2.bit(qa_radsat, L2.RADSAT_TERRAIN_OCCLUSION_BIT))
    setb("AEROSOL_LEVEL_HIGH", ~ae["fill"] & (ae["level"] == 3))
    setb("AEROSOL_RETRIEVAL_NOT_VALID", ~ae["fill"] & ~ae["retrieval_valid"])
    setb("AEROSOL_INTERPOLATED", ~ae["fill"] & ae["interpolated"])
    setb("AEROSOL_THIRD_STATE", ae["third_state"])
    setb("AEROSOL_WATER", ~ae["fill"] & ae["water"])
    if domain is not None:
        setb("OUTSIDE_DOMAIN", ~domain)
    readable = footprint & ~sr_fill
    refl = {b: reflectance(sr[b], radiometry[b]["mult"], radiometry[b]["add"]) for b in SR_BANDS}
    values: dict[str, np.ndarray] = {}
    bounds: dict[str, np.ndarray] = {}
    for idx, (a, b) in INDICES.items():
        qa_q = max(float(radiometry[a]["mult"]), float(radiometry[b]["mult"]))
        val, why, bound = index_values(refl[a], refl[b], q=qa_q, interval=interval)
        setb(f"{idx}_INPUT_OUTSIDE_PHYSICAL", why["outside"] & readable)
        setb(f"{idx}_DENOMINATOR_NONPOSITIVE", why["nonpositive"] & readable)
        setb(f"{idx}_DENOMINATOR_QUANTIZATION_SPAN", why["span"] & readable)
        val[~readable] = np.nan
        bound[~readable] = np.nan
        values[idx], bounds[idx] = val, bound
    return r, values, bounds


def validate_policy(policy: Mapping[str, Any]) -> None:
    for k in ("exclude_if_all", "exclude_if_any"):
        for name in policy.get(k) or []:
            if name not in POLICY_ATTRIBUTES:
                raise SpectralError("unknown_policy_attribute", name)


def policy_valid(reasons: np.ndarray, policy: Mapping[str, Any]) -> np.ndarray:
    """Ortak girdi QA desteği − politika dışlamaları. ``exclude_if_all``: listelenen tüm öznitelikler birlikte set ise
    dışla; ``exclude_if_any``: herhangi biri set ise dışla (boş liste → dışlama yok)."""
    if reasons.dtype != QA_DTYPE:
        raise TypeError("reasons_must_be_uint32")
    validate_policy(policy)
    ok = (reasons != QA_NODATA) & ((reasons & COMMON_INVALID) == 0)
    allc = [POLICY_ATTRIBUTES[n] for n in policy.get("exclude_if_all") or []]
    anyc = [POLICY_ATTRIBUTES[n] for n in policy.get("exclude_if_any") or []]
    if allc:
        m = _mask(*allc)
        ok &= (reasons & m) != m
    if anyc:
        ok &= (reasons & _mask(*anyc)) == 0
    return ok


def index_valid(reasons: np.ndarray, idx: str) -> np.ndarray:
    return (reasons != QA_NODATA) & ((reasons & INDEX_INVALID[idx]) == 0)


def reason_counts(reasons: np.ndarray, within: np.ndarray | None = None) -> dict[str, int]:
    sel = reasons if within is None else reasons[within]
    sel = sel[sel != QA_NODATA]
    return {r.code: int(np.count_nonzero(sel & BIT[r.code])) for r in REASONS}
