"""CP01 — Landsat 8–9 Collection 2 Level-2 Surface Temperature: ürün sözleşmesi, sıcaklık dönüşümü, QA çözümleme,
çok-nedenli kalite bit maskesi ve Q0/Q1/Q2 kalite profilleri (saf numpy; G/Ç yok, şehirden bağımsız).

Bilimsel dayanak (sürümler ve parmak izleri ``resources/cp01_references.json``):
- USGS LSDS-1619 *Landsat 8-9 Collection 2 Level 2 Science Product Guide* v6.0 (Mayıs 2024): Tablo 6-1 (bant
  özellikleri), Tablo 6-2 (QA_PIXEL), Tablo 6-4 (Landsat 8–9 QA_RADSAT).
- USGS SSS "How do I use a scale factor with Landsat Level-2 science products?" — ST geçerli aralığını 293–65535
  verir; LSDS-1619 v6 Tablo 6-1 293–61440 verir. Fark sessizce uzlaştırılmaz: karar kaydı ``ST-RANGE-01``.

Sözleşme ilkeleri:
- USGS ST algoritması yeniden çalıştırılmaz; yalnız kaynak DN → °C ölçeklemesi (tek kez) uygulanır.
- Dolgu değerleri fiziksel gözlem değildir. Fiziksel olarak "makul" sıcaklık kırpması yoktur.
- QA bitleri işaretsiz tamsayı işlemleriyle çözülür; "clear" biti tek başına geçerlilik koşulu değildir; su biti (7)
  bilgilendiricidir, temizlenmiş su biti doğrulanmış kara kanıtı değildir.
- Q1/Q2 eşikleri tamsayı DN karşılaştırmasıdır (ölçekleme öncesi). Q1/Q2 USGS standardı DEĞİL, duyarlılık adaylarıdır.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

# ---------------------------------------------------------------------------------------------------------------------
# Ürün sözleşmesi (LSDS-1619 v6.0 Tablo 6-1). ``verification``: referans belgeden makine ile doğrulanan alanlar ile
# belge metninden çıkarılamayan (sahip yönergesiyle verilen) alanlar ayrı işaretlenir (cp01_references.json).

PRODUCT_CONTRACT_ID = "thermalis.analysis.heat.cp01.l2sp-st-contract/1"

BANDS: dict[str, dict[str, Any]] = {
    "ST_B10": {"dtype": "uint16", "fill": 0, "valid_dn": (293, 61440), "scale": 0.00341802, "offset": 149.0,
               "unit": "K", "verification": "LSDS-1619_v6_table_6-1_machine_extracted"},
    "ST_QA": {"dtype": "int16", "fill": -9999, "valid_dn": (0, 32767), "scale": 0.01, "offset": 0.0, "unit": "K",
              "verification": "LSDS-1619_v6_table_6-1_machine_extracted"},
    "ST_CDIST": {"dtype": "int16", "fill": -9999, "valid_dn": (0, 24000), "scale": 0.01, "offset": 0.0, "unit": "km",
                 "verification": "owner_directive_values; LSDS-1619_v6_table_6-1_row_not_machine_extractable"},
    "ST_EMIS": {"dtype": "int16", "fill": -9999, "valid_dn": (0, 10000), "scale": 0.0001, "offset": 0.0, "unit": "1",
                "verification": "owner_directive_values; LSDS-1619_v6_table_6-1_row_not_machine_extractable"},
    "ST_EMSD": {"dtype": "int16", "fill": -9999, "valid_dn": (0, 10000), "scale": 0.0001, "offset": 0.0, "unit": "1",
                "verification": "owner_directive_values; LSDS-1619_v6_table_6-1_row_not_machine_extractable"},
    "QA_PIXEL": {"dtype": "uint16", "fill_bit": 0, "verification": "LSDS-1619_v6_table_6-2_machine_extracted"},
    "QA_RADSAT": {"dtype": "uint16", "verification": "LSDS-1619_v6_table_6-4_machine_extracted"},
}
CORE_BANDS = ("ST_B10", "QA_PIXEL", "QA_RADSAT", "ST_QA", "ST_CDIST")
DIAGNOSTIC_BANDS = ("ST_EMIS", "ST_EMSD")

# ST-RANGE-01: kılavuz (sensöre özgü, birincil) üst sınırı 61440; SSS üst sınırı 65535. Aradaki DN'ler "tartışmalı".
ST_GUIDE_MAX = 61440
ST_FAQ_MAX = 65535
ST_DISPUTED = (ST_GUIDE_MAX + 1, ST_FAQ_MAX)
KELVIN_TO_CELSIUS = 273.15


def st_dn_to_kelvin(dn: np.ndarray | int) -> np.ndarray:
    """ST_K = DN·0.00341802 + 149 (float64 ara hassasiyet). Geçerlilik burada DEĞERLENDİRİLMEZ (bkz. quality_reasons)."""
    b = BANDS["ST_B10"]
    return np.asarray(dn, dtype=np.float64) * b["scale"] + b["offset"]


def st_dn_to_celsius(dn: np.ndarray | int) -> np.ndarray:
    """ST_C = ST_K − 273.15, float64; çağıran bilimsel raster için float32'ye dönüştürür (yuvarlama yok)."""
    return st_dn_to_kelvin(dn) - KELVIN_TO_CELSIUS


def lst_celsius_float32(dn: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Geçerli piksellerde °C (float32), geçersizde NaN. Ölçek yalnız burada, bir kez uygulanır."""
    out = np.full(dn.shape, np.nan, dtype=np.float32)
    out[valid] = st_dn_to_celsius(dn[valid]).astype(np.float32)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# QA_PIXEL (Tablo 6-2) ve QA_RADSAT (Tablo 6-4) — işaretsiz tamsayı çözümleme

QA_PIXEL_BITS = {"fill": 0, "dilated_cloud": 1, "cirrus": 2, "cloud": 3, "cloud_shadow": 4, "snow": 5, "clear": 6,
                 "water": 7}
QA_PIXEL_CONF = {"cloud_conf": 8, "cloud_shadow_conf": 10, "snow_ice_conf": 12, "cirrus_conf": 14}
# 2-bitlik güven değerleri: bulut 00 yok / 01 düşük / 10 orta / 11 yüksek; gölge/kar/cirrus için 10 = AYRILMIŞ.
CONF_RESERVED_10 = ("cloud_shadow_conf", "snow_ice_conf", "cirrus_conf")
# Kılavuz: bit 2/4/5 ilgili güven alanının "yüksek" (11) değeriyle eşleşir; bit 3 yüksek güvenli buluttur (8-9 = 11).
CONF_MATCH = {"cirrus": "cirrus_conf", "cloud_shadow": "cloud_shadow_conf", "snow": "snow_ice_conf", "cloud": "cloud_conf"}

RADSAT_OPTICAL_BITS = (0, 1, 2, 3, 4, 5, 6, 8)   # bant 1–7 ve 9 doygunluğu (Tablo 6-4)
RADSAT_TERRAIN_OCCLUSION_BIT = 11
RADSAT_UNUSED_BITS = (7, 9, 10, 12, 13, 14, 15)  # Tablo 6-4: kullanılmıyor; set ise beklenmeyen durum bayrağı
# Tablo 6-4'te termal (Band 10) doygunluk biti YOKTUR; uydurulmaz.


def bit(a: np.ndarray, i: int) -> np.ndarray:
    return ((a.astype(np.uint16, copy=False) >> np.uint16(i)) & np.uint16(1)).astype(bool)


def field2(a: np.ndarray, lsb: int) -> np.ndarray:
    return ((a.astype(np.uint16, copy=False) >> np.uint16(lsb)) & np.uint16(3)).astype(np.uint8)


def decode_qa_pixel(qa: np.ndarray) -> dict[str, np.ndarray]:
    if qa.dtype != np.uint16:
        raise TypeError("qa_pixel_must_be_uint16")
    out: dict[str, np.ndarray] = {k: bit(qa, i) for k, i in QA_PIXEL_BITS.items()}
    out.update({k: field2(qa, lsb) for k, lsb in QA_PIXEL_CONF.items()})
    return out


def confidence_diagnostics(d: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Güven alanı tutarsızlıkları (ayrılmış değer; bayrak ↔ yüksek güven uyumsuzluğu). Bilgilendirici; maskeye girmez."""
    reserved = np.zeros(d["fill"].shape, dtype=bool)
    for k in CONF_RESERVED_10:
        reserved |= d[k] == 2
    inconsistent = np.zeros(d["fill"].shape, dtype=bool)
    for flag, conf in CONF_MATCH.items():
        inconsistent |= d[flag] != (d[conf] == 3)
    return {"reserved": reserved, "inconsistent": inconsistent}


def decode_radsat(rs: np.ndarray) -> dict[str, np.ndarray]:
    if rs.dtype != np.uint16:
        raise TypeError("qa_radsat_must_be_uint16")
    opt = np.zeros(rs.shape, dtype=bool)
    for i in RADSAT_OPTICAL_BITS:
        opt |= bit(rs, i)
    unused = np.zeros(rs.shape, dtype=bool)
    for i in RADSAT_UNUSED_BITS:
        unused |= bit(rs, i)
    return {"optical_saturation": opt, "terrain_occlusion": bit(rs, RADSAT_TERRAIN_OCCLUSION_BIT), "unused_bit_set": unused}


# ---------------------------------------------------------------------------------------------------------------------
# Çok-nedenli kalite bit maskesi (UInt32, sürümlü)

QA_SCHEMA_ID = "thermalis.analysis.heat.cp01.quality-reasons/1"
QA_NODATA = np.uint32(0xFFFFFFFF)   # bit 31 yalnız NoData gözcüsüdür; hiçbir neden bit 31'i kullanmaz
QA_DTYPE = np.uint32


@dataclass(frozen=True)
class Reason:
    bit: int
    code: str
    role: str          # invalidating_q0 | invalidating_q1 | invalidating_q2 | invalidating_q1_q2 | informational
    meaning: str


REASONS: tuple[Reason, ...] = (
    Reason(0, "OUTSIDE_FOOTPRINT", "invalidating_q0",
           "cell outside the verified acquisition footprint (QA_PIXEL fill bit 0 set, or no source pixel)"),
    Reason(1, "ST_FILL", "invalidating_q0", "ST_B10 DN == 0 (source fill) inside the acquisition footprint"),
    Reason(2, "ST_BELOW_VALID_RANGE", "invalidating_q0", "ST_B10 DN in [1, 292] (below guide valid range 293)"),
    Reason(3, "ST_DISPUTED_RANGE", "invalidating_q0",
           "ST_B10 DN in [61441, 65535]: valid per USGS scale-factor FAQ, invalid per LSDS-1619 v6 Table 6-1 (ST-RANGE-01)"),
    Reason(4, "DILATED_CLOUD", "invalidating_q0", "QA_PIXEL bit 1"),
    Reason(5, "CIRRUS", "invalidating_q0", "QA_PIXEL bit 2 (high-confidence cirrus)"),
    Reason(6, "CLOUD", "invalidating_q0", "QA_PIXEL bit 3 (high-confidence cloud)"),
    Reason(7, "CLOUD_SHADOW", "invalidating_q0", "QA_PIXEL bit 4 (high-confidence cloud shadow)"),
    Reason(8, "SNOW_ICE", "invalidating_q0", "QA_PIXEL bit 5 (high-confidence snow/ice)"),
    Reason(9, "TERRAIN_OCCLUSION", "invalidating_q0", "QA_RADSAT bit 11 (Landsat 8-9 Table 6-4)"),
    Reason(10, "WATER_FLAG", "informational", "QA_PIXEL bit 7 water; not an invalidation; a cleared bit is not proof of land"),
    Reason(11, "ST_QA_MISSING", "invalidating_q1_q2", "ST_QA fill (-9999), outside [0, 32767], or band unavailable"),
    Reason(12, "ST_CDIST_MISSING", "invalidating_q1_q2", "ST_CDIST fill (-9999), outside [0, 24000], or band unavailable"),
    Reason(13, "Q1_UNCERTAINTY_EXCEEDED", "invalidating_q1", "valid ST_QA DN > 500 (> 5.00 K)"),
    Reason(14, "Q1_CDIST_NOT_MET", "invalidating_q1", "valid ST_CDIST DN < 50 (< 0.50 km)"),
    Reason(15, "Q2_UNCERTAINTY_EXCEEDED", "invalidating_q2", "valid ST_QA DN > 200 (> 2.00 K)"),
    Reason(16, "Q2_CDIST_NOT_MET", "invalidating_q2", "valid ST_CDIST DN < 100 (< 1.00 km)"),
    Reason(17, "OPTICAL_SATURATION", "informational", "any QA_RADSAT optical band saturation bit (bands 1-7, 9)"),
    Reason(18, "RADSAT_UNUSED_BIT_SET", "informational", "a QA_RADSAT bit documented as unused is set (7, 9, 10, 12-15)"),
    Reason(19, "QA_CONFIDENCE_INCONSISTENT", "informational",
           "QA_PIXEL flag bit (2/3/4/5) disagrees with its high-confidence field value (bits 8-15)"),
    Reason(20, "QA_CONFIDENCE_RESERVED", "informational", "reserved confidence value 10 in shadow/snow/cirrus fields"),
    Reason(21, "EMIS_MISSING", "informational", "ST_EMIS fill (-9999) / outside [0, 10000] / unavailable"),
    Reason(22, "EMSD_MISSING", "informational", "ST_EMSD fill (-9999) / outside [0, 10000] / unavailable"),
)
RESERVED_BITS = tuple(range(23, 31))
BIT = {r.code: np.uint32(1 << r.bit) for r in REASONS}


def _mask(*codes: str) -> np.uint32:
    m = 0
    for c in codes:
        m |= int(BIT[c])
    return np.uint32(m)


Q0_INVALID = _mask(*(r.code for r in REASONS if r.role == "invalidating_q0"))
Q1_EXTRA = _mask("ST_QA_MISSING", "ST_CDIST_MISSING", "Q1_UNCERTAINTY_EXCEEDED", "Q1_CDIST_NOT_MET")
Q2_EXTRA = _mask("ST_QA_MISSING", "ST_CDIST_MISSING", "Q2_UNCERTAINTY_EXCEEDED", "Q2_CDIST_NOT_MET")


def qa_schema() -> dict[str, Any]:
    return {"schema": QA_SCHEMA_ID, "dtype": "UInt32", "nodata": int(QA_NODATA),
            "nodata_rule": "0xFFFFFFFF only (bit 31 is a sentinel and is never a reason); 0 = no reason applies (valid, unflagged)",
            "reasons": [r.__dict__ for r in REASONS], "reserved_bits": list(RESERVED_BITS), "sentinel_bit": 31,
            "multiple_reasons": "all applicable reasons are set simultaneously; no precedence in the authoritative bitmask",
            "profiles": {k: {"invalidating_mask": int(v)} for k, v in PROFILE_MASKS.items()}}


# ---------------------------------------------------------------------------------------------------------------------
# Kalite profilleri (aday; USGS standardı değil). Tamsayı DN eşikleri.

@dataclass(frozen=True)
class Profile:
    profile_id: str
    st_qa_max_dn: int | None
    cdist_min_dn: int | None
    requires_ancillary: bool
    note: str


PROFILES: dict[str, Profile] = {
    "Q0": Profile("Q0", None, None, False, "product validity + baseline QA (bits 0-5 QA_PIXEL, RADSAT terrain occlusion, ST validity)"),
    "Q1": Profile("Q1", 500, 50, True, "Q0 + valid ST_QA DN <= 500 (5 K) + valid ST_CDIST DN >= 50 (0.5 km)"),
    "Q2": Profile("Q2", 200, 100, True, "Q0 + valid ST_QA DN <= 200 (2 K) + valid ST_CDIST DN >= 100 (1 km)"),
}
PROFILE_MASKS = {"Q0": Q0_INVALID, "Q1": np.uint32(Q0_INVALID | Q1_EXTRA), "Q2": np.uint32(Q0_INVALID | Q2_EXTRA)}


def profile_valid(reasons: np.ndarray, profile_id: str) -> np.ndarray:
    if reasons.dtype != QA_DTYPE:
        raise TypeError("reasons_must_be_uint32")
    m = PROFILE_MASKS[profile_id]
    return (reasons != QA_NODATA) & ((reasons & m) == 0)


def _in_range(a: np.ndarray, lo: int, hi: int) -> np.ndarray:
    return (a >= lo) & (a <= hi)


def quality_reasons(*, st_b10: np.ndarray, qa_pixel: np.ndarray, qa_radsat: np.ndarray,
                    st_qa: np.ndarray | None, st_cdist: np.ndarray | None,
                    st_emis: np.ndarray | None = None, st_emsd: np.ndarray | None = None,
                    footprint: np.ndarray | None = None) -> np.ndarray:
    """Tüm uygulanabilir nedenleri aynı anda içeren UInt32 bit maskesi. ``None`` bant = kullanılamıyor (eksik bayrağı).

    ``footprint``: ek geometrik destek (ör. kaynak raster kapsamı); verilmezse QA_PIXEL dolgu biti esas alınır.
    """
    if st_b10.dtype != np.uint16:
        raise TypeError("st_b10_must_be_uint16")
    shape = st_b10.shape
    for a in (qa_pixel, qa_radsat, st_qa, st_cdist, st_emis, st_emsd, footprint):
        if a is not None and a.shape != shape:
            raise ValueError("band_shape_mismatch")
    q = decode_qa_pixel(qa_pixel)
    r = np.zeros(shape, dtype=QA_DTYPE)

    def setb(code: str, cond: np.ndarray) -> None:
        np.bitwise_or(r, BIT[code], out=r, where=cond)

    outside = q["fill"] if footprint is None else (q["fill"] | ~footprint)
    setb("OUTSIDE_FOOTPRINT", outside)
    dn = st_b10
    setb("ST_FILL", ~outside & (dn == 0))
    setb("ST_BELOW_VALID_RANGE", (dn >= 1) & (dn < BANDS["ST_B10"]["valid_dn"][0]))
    setb("ST_DISPUTED_RANGE", (dn >= ST_DISPUTED[0]))   # uint16 üst sınırı 65535
    setb("DILATED_CLOUD", q["dilated_cloud"]); setb("CIRRUS", q["cirrus"]); setb("CLOUD", q["cloud"])
    setb("CLOUD_SHADOW", q["cloud_shadow"]); setb("SNOW_ICE", q["snow"]); setb("WATER_FLAG", q["water"])
    rs = decode_radsat(qa_radsat)
    setb("TERRAIN_OCCLUSION", rs["terrain_occlusion"]); setb("OPTICAL_SATURATION", rs["optical_saturation"])
    setb("RADSAT_UNUSED_BIT_SET", rs["unused_bit_set"])
    cd = confidence_diagnostics(q)
    setb("QA_CONFIDENCE_INCONSISTENT", cd["inconsistent"]); setb("QA_CONFIDENCE_RESERVED", cd["reserved"])

    def anc(arr: np.ndarray | None, band: str, missing_code: str) -> np.ndarray | None:
        if arr is None:
            setb(missing_code, np.ones(shape, dtype=bool))
            return None
        if arr.dtype != np.int16:
            raise TypeError(f"{band}_must_be_int16")
        lo, hi = BANDS[band]["valid_dn"]
        ok = _in_range(arr, lo, hi)
        setb(missing_code, ~ok)
        return ok

    qa_ok = anc(st_qa, "ST_QA", "ST_QA_MISSING")
    cd_ok = anc(st_cdist, "ST_CDIST", "ST_CDIST_MISSING")
    if qa_ok is not None:
        setb("Q1_UNCERTAINTY_EXCEEDED", qa_ok & (st_qa > PROFILES["Q1"].st_qa_max_dn))
        setb("Q2_UNCERTAINTY_EXCEEDED", qa_ok & (st_qa > PROFILES["Q2"].st_qa_max_dn))
    if cd_ok is not None:
        setb("Q1_CDIST_NOT_MET", cd_ok & (st_cdist < PROFILES["Q1"].cdist_min_dn))
        setb("Q2_CDIST_NOT_MET", cd_ok & (st_cdist < PROFILES["Q2"].cdist_min_dn))
    anc(st_emis, "ST_EMIS", "EMIS_MISSING")
    anc(st_emsd, "ST_EMSD", "EMSD_MISSING")
    return r


def reason_counts(reasons: np.ndarray, within: np.ndarray | None = None) -> dict[str, int]:
    """Çakışan (birbirini dışlamayan) neden sayıları. ``within``: sayımın yapıldığı alt küme (ör. gözlem fırsatı)."""
    sel = reasons if within is None else reasons[within]
    sel = sel[sel != QA_NODATA]
    return {r.code: int(np.count_nonzero(sel & BIT[r.code])) for r in REASONS}


def exclusive_invalidation_counts(reasons: np.ndarray, within: np.ndarray) -> dict[str, int]:
    """Q0'da tek başına geçersizleştiren neden sayıları (o pikselde başka Q0 nedeni yok) — açık öncelik gerektirmeyen
    dışlayıcı sayım. Toplamı + çok-nedenli piksel sayısı = Q0 geçersiz sayısı (uzlaştırma testi)."""
    sel = reasons[within]
    inv = sel & Q0_INVALID
    out = {}
    for r in REASONS:
        if r.role == "invalidating_q0":
            out[r.code] = int(np.count_nonzero(inv == BIT[r.code]))
    out["_multiple_q0_reasons"] = int(np.count_nonzero((inv != 0) & ((inv & (inv - np.uint32(1))) != 0)))
    return out


# Kategorik QA SUNUMU (yalnız görüntü; yetkili bit maskesi tüm nedenleri korur). Bir pikselde birden çok Q0 nedeni
# varsa belgelenmiş öncelikle TEK sınıf gösterilir: bulut ailesi > bulut gölgesi > kar/buz + arazi örtme > ST değer
# sorunu. Geçerli pikseller en katı geçtiği profile göre sınıflanır. Edinim izi dışı → 255 (NoData).
DISPLAY_SCHEMA_ID = "thermalis.analysis.heat.cp01.qa-display/1"
DISPLAY_NODATA = 255
DISPLAY_CLASSES = {1: "q2_valid", 2: "q1_valid_not_q2", 3: "q0_valid_not_q1", 4: "cloud_family", 5: "cloud_shadow",
                   6: "st_value_invalid", 7: "snow_ice_or_terrain"}
DISPLAY_PRECEDENCE = (
    (4, ("DILATED_CLOUD", "CIRRUS", "CLOUD")), (5, ("CLOUD_SHADOW",)), (7, ("SNOW_ICE", "TERRAIN_OCCLUSION")),
    (6, ("ST_FILL", "ST_BELOW_VALID_RANGE", "ST_DISPUTED_RANGE")),
)


def display_class(reasons: np.ndarray) -> np.ndarray:
    """Sunum sınıfı (UInt8, 1..7; NoData 255). Bilimsel sınıflama DEĞİLDİR; yalnız harita için deterministik eşleme."""
    out = np.full(reasons.shape, DISPLAY_NODATA, dtype=np.uint8)
    outside = (reasons == QA_NODATA) | ((reasons & BIT["OUTSIDE_FOOTPRINT"]) != 0)
    done = outside.copy()
    for cls, codes in DISPLAY_PRECEDENCE:
        hit = ~done & ((reasons & _mask(*codes)) != 0)
        out[hit] = cls
        done |= hit
    v0, v1, v2 = (profile_valid(reasons, p) for p in ("Q0", "Q1", "Q2"))
    out[~done & v2] = 1
    out[~done & v1 & ~v2] = 2
    out[~done & v0 & ~v1] = 3
    return out
