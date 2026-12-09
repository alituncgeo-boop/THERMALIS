"""HEAT CP01 — Landsat LST: ürün sözleşmesi, QA, profiller, metrikler, pilot seçimi ve uçtan uca yürütme.

Gerçek veri kullanılmaz. Uçtan uca testler sentetik İKİNCİ ŞEHİR ("testville", EPSG:32633) + sahte DATA kaynağı ile
çalışır; böylece CP01'in şehirden bağımsız olduğu da sınanır. ``_ref_reasons`` yönergedeki bit tanımlarından
YENİDEN yazılmış, piksel piksel saf-Python bağımsız referans uygulamasıdır (üretim kodunu çağırmaz).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal, osr

from thermalis.analysis.heat import cp01
from thermalis.analysis.heat import crs as hcrs
from thermalis.analysis.heat import landsat_l2 as L2
from thermalis.analysis.heat.contracts import sha256_file
from thermalis.analysis.heat.grids import GridDef

gdal.UseExceptions()


# ======================================================================================================================
# Bağımsız referans uygulaması (piksel başına, saf Python)

def _b(v: int, i: int) -> bool:
    return (int(v) >> i) & 1 == 1


def _ref_reasons(st, qa, rs, sq, cd, em, es, inside=True) -> int:
    r = 0
    outside = _b(qa, 0) or not inside
    if outside:
        r |= 1 << 0
    st = int(st)
    if st == 0 and not outside:
        r |= 1 << 1
    if 1 <= st <= 292:
        r |= 1 << 2
    if 61441 <= st <= 65535:
        r |= 1 << 3
    for bit_qa, bit_r in ((1, 4), (2, 5), (3, 6), (4, 7), (5, 8)):
        if _b(qa, bit_qa):
            r |= 1 << bit_r
    if _b(rs, 11):
        r |= 1 << 9
    if _b(qa, 7):
        r |= 1 << 10
    if any(_b(rs, i) for i in (0, 1, 2, 3, 4, 5, 6, 8)):
        r |= 1 << 17
    if any(_b(rs, i) for i in (7, 9, 10, 12, 13, 14, 15)):
        r |= 1 << 18
    conf = {name: (int(qa) >> lsb) & 3 for name, lsb in (("cloud", 8), ("shadow", 10), ("snow", 12), ("cirrus", 14))}
    if any(conf[k] == 2 for k in ("shadow", "snow", "cirrus")):
        r |= 1 << 20
    if (_b(qa, 2) != (conf["cirrus"] == 3) or _b(qa, 3) != (conf["cloud"] == 3) or _b(qa, 4) != (conf["shadow"] == 3)
            or _b(qa, 5) != (conf["snow"] == 3)):
        r |= 1 << 19
    sq_ok = sq is not None and 0 <= int(sq) <= 32767
    cd_ok = cd is not None and 0 <= int(cd) <= 24000
    if not sq_ok:
        r |= 1 << 11
    if not cd_ok:
        r |= 1 << 12
    if sq_ok and int(sq) > 500:
        r |= 1 << 13
    if cd_ok and int(cd) < 50:
        r |= 1 << 14
    if sq_ok and int(sq) > 200:
        r |= 1 << 15
    if cd_ok and int(cd) < 100:
        r |= 1 << 16
    if em is None or not (0 <= int(em) <= 10000):
        r |= 1 << 21
    if es is None or not (0 <= int(es) <= 10000):
        r |= 1 << 22
    return r


def _ref_valid(r: int, profile: str) -> bool:
    q0 = all(not (r >> b) & 1 for b in range(0, 10))
    if profile == "Q0":
        return q0
    bits = (11, 12, 13, 14) if profile == "Q1" else (11, 12, 15, 16)
    return q0 and all(not (r >> b) & 1 for b in bits)


EDGE_ST = [0, 1, 292, 293, 45000, 61440, 61441, 65535]
EDGE_ANC = [-9999, -1, 0, 49, 50, 99, 100, 199, 200, 201, 499, 500, 501, 24000, 24001, 32767]
EDGE_QA = [1, 21824, 21888, 22280, 23888, 0b0000_0010_0100_0000, 0b10_00_00_00_0100_0000, 0b0000_1000_0100_0000,
           0b11_00_00_00_0100_0100, 0b00_00_11_00_0101_0000, 21952, 55052, 0xFFFF]
EDGE_RS = [0, 1, 1 << 8, 1 << 11, (1 << 11) | 1, 1 << 7, 1 << 15, 0xFFFF]


def _random_bands(seed: int, shape=(37, 41)):
    rng = np.random.default_rng(seed)

    def pick(vals, dtype, extra_lo, extra_hi):
        a = rng.integers(extra_lo, extra_hi, size=shape)
        m = rng.random(shape) < 0.5
        a[m] = rng.choice(vals, size=int(m.sum()))
        return a.astype(dtype)

    return {"ST_B10": pick(EDGE_ST, np.uint16, 0, 65536), "QA_PIXEL": pick(EDGE_QA, np.uint16, 0, 65536),
            "QA_RADSAT": pick(EDGE_RS, np.uint16, 0, 65536), "ST_QA": pick(EDGE_ANC, np.int16, -10000, 32768),
            "ST_CDIST": pick(EDGE_ANC, np.int16, -10000, 32768), "ST_EMIS": pick([-9999, 0, 9800, 10000, 10001], np.int16, -10000, 12000),
            "ST_EMSD": pick([-9999, 0, 50, 10000, 10001], np.int16, -10000, 12000)}


# ======================================================================================================================
# F01 — sıcaklık dönüşümü (T01.1)

def test_f01_t01_1_reference_conversion_and_fill():
    dn = np.array([45000, 0], dtype=np.uint16)
    valid = np.array([True, False])
    out = L2.lst_celsius_float32(dn, valid)
    assert out.dtype == np.float32
    assert round(float(out[0]), 4) == 29.6609
    assert math.isnan(float(out[1]))  # fill 0 → NoData
    assert float(L2.st_dn_to_celsius(45000)) == pytest.approx(45000 * 0.00341802 + 149 - 273.15, abs=1e-12)


def test_f02_no_rounding_no_double_scaling_no_clipping():
    dn = np.array([293, 12345, 61440], dtype=np.uint16)
    out = L2.lst_celsius_float32(dn, np.ones(3, bool))
    expect = (dn.astype(np.float64) * 0.00341802 + 149.0 - 273.15).astype(np.float32)
    assert np.array_equal(out.view(np.uint32), expect.view(np.uint32))   # bit-exact float32 of the float64 result
    # dönüşüm tek kez: zaten ölçeklenmiş değeri tekrar ölçeklemek farklı sonuç verir
    assert not np.allclose(L2.st_dn_to_celsius(out.astype(np.float64)), out)
    assert float(out[0]) < -120  # fiziksel "makullük" kırpması yok (DN 293 ≈ −123 °C kalır)


# F03 — QA_PIXEL (T01.2)

def test_f03_t01_2_cloud_bit_invalid_water_bit_informational():
    shape = (1, 3)
    st = np.full(shape, 45000, np.uint16)
    qa = np.array([[21824, 21824 | (1 << 3) | (3 << 8), 21888]], np.uint16)   # clear, high-conf cloud, water
    r = L2.quality_reasons(st_b10=st, qa_pixel=qa, qa_radsat=np.zeros(shape, np.uint16),
                           st_qa=np.full(shape, 100, np.int16), st_cdist=np.full(shape, 300, np.int16))
    v = L2.profile_valid(r, "Q0")
    assert v.tolist() == [[True, False, True]]
    assert int(r[0, 2]) & int(L2.BIT["WATER_FLAG"]) and not int(r[0, 2]) & int(L2.BIT["CLOUD"])


def test_f04_clear_bit_alone_is_not_sufficient():
    # clear biti set ama dilated cloud (bit 1) de set → geçersiz
    qa = np.array([[(1 << 6) | (1 << 1) | (1 << 8) | (1 << 10) | (1 << 12) | (1 << 14)]], np.uint16)
    r = L2.quality_reasons(st_b10=np.array([[45000]], np.uint16), qa_pixel=qa, qa_radsat=np.zeros((1, 1), np.uint16),
                           st_qa=None, st_cdist=None)
    assert not L2.profile_valid(r, "Q0")[0, 0]


def test_f05_confidence_reserved_and_inconsistent_are_informational():
    reserved = (1 << 6) | (1 << 8) | (2 << 10) | (1 << 12) | (1 << 14)     # shadow conf 10 = reserved
    inconsistent = (1 << 6) | (1 << 8) | (1 << 10) | (1 << 12) | (3 << 14)  # cirrus conf high, bit 2 clear
    qa = np.array([[reserved, inconsistent]], np.uint16)
    r = L2.quality_reasons(st_b10=np.full((1, 2), 45000, np.uint16), qa_pixel=qa, qa_radsat=np.zeros((1, 2), np.uint16),
                           st_qa=np.full((1, 2), 10, np.int16), st_cdist=np.full((1, 2), 500, np.int16))
    assert int(r[0, 0]) & int(L2.BIT["QA_CONFIDENCE_RESERVED"])
    assert int(r[0, 1]) & int(L2.BIT["QA_CONFIDENCE_INCONSISTENT"])
    assert L2.profile_valid(r, "Q2").all()   # bilgilendirici; geçersizleştirmez


# F06 — QA_RADSAT

def test_f06_radsat_only_terrain_occlusion_invalidates():
    rs = np.array([[1 << 11, 1, 1 << 8, 1 << 7, 1 << 15, 0]], np.uint16)
    shape = rs.shape
    r = L2.quality_reasons(st_b10=np.full(shape, 45000, np.uint16), qa_pixel=np.full(shape, 21824, np.uint16),
                           qa_radsat=rs, st_qa=np.full(shape, 10, np.int16), st_cdist=np.full(shape, 500, np.int16))
    assert L2.profile_valid(r, "Q0").tolist() == [[False, True, True, True, True, True]]
    assert int(r[0, 1]) & int(L2.BIT["OPTICAL_SATURATION"]) and int(r[0, 2]) & int(L2.BIT["OPTICAL_SATURATION"])
    assert int(r[0, 3]) & int(L2.BIT["RADSAT_UNUSED_BIT_SET"]) and int(r[0, 4]) & int(L2.BIT["RADSAT_UNUSED_BIT_SET"])
    # uydurulmuş Band 10 (termal) doygunluk nedeni yok; RADSAT bit 9-10 'kullanılmıyor' olarak işaretlenir
    sat = [x["code"] for x in L2.qa_schema()["reasons"] if "SATURATION" in x["code"]]
    assert sat == ["OPTICAL_SATURATION"] and 10 not in L2.RADSAT_OPTICAL_BITS and 9 in L2.RADSAT_UNUSED_BITS


# F07 — bit maskesi şeması

def test_f07_bitmask_schema_multi_reason_nodata_distinct_from_zero():
    s = L2.qa_schema()
    bits = [x["bit"] for x in s["reasons"]]
    assert len(bits) == len(set(bits)) and max(bits) < 31 and 31 not in s["reserved_bits"]
    assert s["nodata"] == 0xFFFFFFFF and s["nodata"] != 0
    roles = {x["code"]: x["role"] for x in s["reasons"]}
    assert roles["WATER_FLAG"] == roles["OPTICAL_SATURATION"] == "informational"
    # çok-nedenli: bulut + gölge + arazi örtme aynı anda
    qa = np.array([[(1 << 3) | (1 << 4) | (3 << 8) | (3 << 10)]], np.uint16)
    r = L2.quality_reasons(st_b10=np.array([[45000]], np.uint16), qa_pixel=qa, qa_radsat=np.array([[1 << 11]], np.uint16),
                           st_qa=None, st_cdist=None)
    v = int(r[0, 0])
    assert all(v & int(L2.BIT[c]) for c in ("CLOUD", "CLOUD_SHADOW", "TERRAIN_OCCLUSION"))
    assert L2.exclusive_invalidation_counts(r, np.ones((1, 1), bool))["_multiple_q0_reasons"] == 1
    # NoData asla geçerli sayılmaz
    assert not L2.profile_valid(np.array([[L2.QA_NODATA]], np.uint32), "Q0")[0, 0]


# F08 — profil eşikleri (T01.3)

def test_f08_t01_3_threshold_boundaries_integer_dn():
    sq = np.array([[500, 501, 200, 201, 500, 100, -9999, 100]], np.int16)
    cd = np.array([[50, 50, 100, 100, 49, 99, 300, -9999]], np.int16)
    shape = sq.shape
    r = L2.quality_reasons(st_b10=np.full(shape, 45000, np.uint16), qa_pixel=np.full(shape, 21824, np.uint16),
                           qa_radsat=np.zeros(shape, np.uint16), st_qa=sq, st_cdist=cd)
    assert L2.profile_valid(r, "Q1").tolist() == [[True, False, True, True, False, True, False, False]]
    assert L2.profile_valid(r, "Q2").tolist() == [[False, False, True, False, False, False, False, False]]
    assert L2.profile_valid(r, "Q0").all()   # eksik yardımcı bant Q0'da yalnız bilgilendirici
    assert 500 * L2.BANDS["ST_QA"]["scale"] == 5.0 and 50 * L2.BANDS["ST_CDIST"]["scale"] == 0.5


def test_f09_missing_ancillary_band_invalidates_q1_q2_only():
    shape = (2, 2)
    r = L2.quality_reasons(st_b10=np.full(shape, 45000, np.uint16), qa_pixel=np.full(shape, 21824, np.uint16),
                           qa_radsat=np.zeros(shape, np.uint16), st_qa=None, st_cdist=np.full(shape, 500, np.int16))
    assert L2.profile_valid(r, "Q0").all() and not L2.profile_valid(r, "Q1").any() and not L2.profile_valid(r, "Q2").any()


# F10 — tartışmalı aralık (ST-RANGE-01)

def test_f10_disputed_range_flagged_distinctly_not_clipped():
    st = np.array([[61440, 61441, 65535, 292, 293]], np.uint16)
    shape = st.shape
    r = L2.quality_reasons(st_b10=st, qa_pixel=np.full(shape, 21824, np.uint16), qa_radsat=np.zeros(shape, np.uint16),
                           st_qa=np.full(shape, 10, np.int16), st_cdist=np.full(shape, 500, np.int16))
    disp = (r & L2.BIT["ST_DISPUTED_RANGE"]) != 0
    below = (r & L2.BIT["ST_BELOW_VALID_RANGE"]) != 0
    assert disp.tolist() == [[False, True, True, False, False]] and below.tolist() == [[False, False, False, True, False]]
    m, _ = cp01.analyse_scene({"ST_B10": st, "QA_PIXEL": np.full(shape, 21824, np.uint16), "QA_RADSAT": np.zeros(shape, np.uint16),
                               "ST_QA": np.full(shape, 10, np.int16), "ST_CDIST": np.full(shape, 500, np.int16),
                               "ST_EMIS": None, "ST_EMSD": None}, np.ones(shape, bool), cell_area_m2=900.0)
    d = m["disputed_range"]
    assert d["cells_otherwise_q0_eligible"] == 2
    assert d["lst_equivalent_degC_otherwise_eligible"]["max"] == pytest.approx(65535 * 0.00341802 + 149 - 273.15)


# F11 — bağımsız referans uygulamasıyla çapraz kontrol

@pytest.mark.parametrize("seed", [1, 2, 3])
def test_f11_cross_check_against_independent_reference(seed):
    b = _random_bands(seed)
    inside = np.random.default_rng(seed + 100).random(b["ST_B10"].shape) > 0.1
    r = L2.quality_reasons(st_b10=b["ST_B10"], qa_pixel=b["QA_PIXEL"], qa_radsat=b["QA_RADSAT"], st_qa=b["ST_QA"],
                           st_cdist=b["ST_CDIST"], st_emis=b["ST_EMIS"], st_emsd=b["ST_EMSD"], footprint=inside)
    H, W = r.shape
    for i in range(H):
        for j in range(W):
            ref = _ref_reasons(b["ST_B10"][i, j], b["QA_PIXEL"][i, j], b["QA_RADSAT"][i, j], b["ST_QA"][i, j],
                               b["ST_CDIST"][i, j], b["ST_EMIS"][i, j], b["ST_EMSD"][i, j], bool(inside[i, j]))
            assert int(r[i, j]) == ref, (i, j)
            for p in ("Q0", "Q1", "Q2"):
                assert bool(L2.profile_valid(r, p)[i, j]) == _ref_valid(ref, p)


def test_f11b_presentation_classes_are_consistent_with_profiles():
    b = _random_bands(21)
    fp = np.random.default_rng(3).random(b["ST_B10"].shape) > 0.1
    r = L2.quality_reasons(st_b10=b["ST_B10"], qa_pixel=b["QA_PIXEL"], qa_radsat=b["QA_RADSAT"], st_qa=b["ST_QA"],
                           st_cdist=b["ST_CDIST"], footprint=fp)
    c = L2.display_class(r)
    outside = (r & L2.BIT["OUTSIDE_FOOTPRINT"]) != 0
    assert (c[outside] == 255).all() and set(np.unique(c[~outside])) <= set(range(1, 8))
    v0, v1, v2 = (L2.profile_valid(r, p) for p in ("Q0", "Q1", "Q2"))
    assert ((c == 1) == v2).all() and ((c == 2) == (v1 & ~v2)).all() and ((c == 3) == (v0 & ~v1)).all()
    assert (c[~outside & ~v0] >= 4).all()   # geçersizler asla geçerli sınıfta gösterilmez
    assert len(L2.DISPLAY_CLASSES) <= 8      # kayıtlı kategorik paletin sınıf sınırı


# F12 — iç içelik ve ortak destek değişmezliği

@pytest.mark.parametrize("seed", [4, 5, 6, 7])
def test_f12_nesting_and_common_support_invariance(seed):
    b = _random_bands(seed)
    m, d = cp01.analyse_scene(b, np.ones(b["ST_B10"].shape, bool), cell_area_m2=900.0)
    inv = m["nesting_and_invariance"]
    assert inv["q1_not_in_q0"] == 0 and inv["q2_not_in_q1"] == 0
    assert inv["bitwise_identical_on_common_support"]
    assert inv["max_abs_diff_q0_q2_on_q2"] == (0.0 if m["profiles"]["Q2"]["valid_cells"] else None)
    assert all(m["reconciliation"].values())
    assert m["profiles"]["Q0"]["valid_cells"] >= m["profiles"]["Q1"]["valid_cells"] >= m["profiles"]["Q2"]["valid_cells"]
    # LST yalnız Q0 desteğinde tanımlı; geçersizde NaN
    assert np.isnan(d["lst"][~d["valid_Q0"]]).all() and np.isfinite(d["lst"][d["valid_Q0"]]).all()


def test_f12b_empty_support_invariance_is_null_not_zero():
    """İnceleme bulgusu: boş destekte fark 0 değil null (protokol: empty_support → null)."""
    b = _random_bands(4)
    b["QA_PIXEL"][:] = np.uint16((1 << 3) | (3 << 8))   # her hücre yüksek güvenli bulut
    m, _ = cp01.analyse_scene(b, np.ones(b["ST_B10"].shape, bool), cell_area_m2=900.0)
    inv = m["nesting_and_invariance"]
    assert m["profiles"]["Q0"]["valid_cells"] == 0
    assert inv["max_abs_diff_q0_q1_on_q1"] is None and inv["max_abs_diff_q0_q2_on_q2"] is None
    assert m["support_loss"]["q1_to_q2_fraction_of_q0"] is None and m["profiles"]["Q0"]["lst"]["mean"] is None


# F13 — istatistik sözleşmeleri

def test_f13_statistics_conventions_and_empty_support():
    e = cp01.describe(np.array([], dtype=np.float32))
    assert e["n"] == 0 and all(e[k] is None for k in cp01.STAT_KEYS if k != "n")
    x = np.array([1.0, 2.0, 3.0, 4.0, 10.0], dtype=np.float32)
    s = cp01.describe(x)
    srt = sorted(float(v) for v in x)

    def q7(p):  # Hyndman-Fan tip 7, elle
        h = (len(srt) - 1) * p
        lo = math.floor(h)
        return srt[lo] + (h - lo) * (srt[min(lo + 1, len(srt) - 1)] - srt[lo])

    assert s["p05"] == pytest.approx(q7(0.05)) and s["p95"] == pytest.approx(q7(0.95)) and s["median"] == 3.0
    mean = sum(srt) / 5
    assert s["std"] == pytest.approx(math.sqrt(sum((v - mean) ** 2 for v in srt) / 5))   # ddof = 0


def test_f14_reason_reconciliation_and_projected_area():
    b = _random_bands(9)
    m, _ = cp01.analyse_scene(b, np.ones(b["ST_B10"].shape, bool), cell_area_m2=900.0)
    p = m["profiles"]["Q0"]
    assert p["valid_area_m2"] == p["valid_cells"] * 900.0 and "not geodesic" in m["area_note"]
    assert sum(m["exclusive_q0_invalidation_in_opportunity"].values()) == p["invalid_cells"]


# F15 — ızgara penceresi (T01.4: yeniden örnekleme yok)

def _grid(ox=400150.0, oy=4999850.0, w=20, h=16, cell=30.0):
    s = hcrs.parse("EPSG:32633")
    return GridDef(alias="tv_g30", city_id="testville", role="work", crs_ref=hcrs.crs_id(s), crs_wkt2=hcrs.wkt2(s),
                   origin_x=ox, origin_y=oy, cell_width=cell, cell_height=-cell, width=w, height=h)


def test_f15_t01_4_grid_window_exact_or_rejected():
    g = _grid()
    ok = cp01.grid_window([400000.0, 30.0, 0.0, 5000000.0, 0.0, -30.0], 40, 30, g)
    assert ok["aligned"] and (ok["col_off"], ok["row_off"]) == (5, 5) and ok["fully_inside"]
    assert not cp01.grid_window([400015.0, 30.0, 0.0, 5000000.0, 0.0, -30.0], 40, 30, g)["aligned"]
    assert cp01.grid_window([400000.0, 15.0, 0.0, 5000000.0, 0.0, -15.0], 40, 30, g)["reason"] == "cell_size_mismatch"
    assert cp01.grid_window([400000.0, 30.0, 1.0, 5000000.0, 0.0, -30.0], 40, 30, g)["reason"] == "rotated"
    part = cp01.grid_window([400300.0, 30.0, 0.0, 5000000.0, 0.0, -30.0], 40, 30, g)
    assert part["aligned"] and not part["fully_inside"] and part["col_off"] == -5 and part["intersection_source"] == [0, 5, 15, 16]


# F16 — tekilleştirme (T01.5)

def _rec(pid, obs, sha, sc="LANDSAT_8"):
    return {"item_id": pid, "product_id": pid, "observation_id": obs, "archive": {"sha256": sha}, "eligible": True,
            "exclusion_reasons": [], "spacecraft": sc}


def test_f16_t01_5_duplicate_scene_not_counted_twice():
    recs = [_rec("A_r1", "o1", "s1"), _rec("A_r2", "o1", "s2"), _rec("B", "o2", "s3"), _rec("C", "o3", "s3")]
    ev = cp01.deduplicate(recs)
    assert ev["observations"] == 3 and ev["revision_conflicts"][0]["products"] == ["A_r1", "A_r2"]
    elig = [r["product_id"] for r in recs if r["eligible"]]
    assert elig == ["B"]   # revizyonlar sessizce seçilmez; aynı arşiv ikinci kez sayılmaz
    assert any("duplicate_archive_of:B" in x for x in recs[3]["exclusion_reasons"])
    rc = cp01.reconcile(recs, {"scenes": 1, "by_spacecraft": {"LANDSAT_8": 1}})
    assert rc["matches_expected"] and len(rc["excluded"]) == 3


# F17 — pilot seçimi

def _rows(n=40):
    out = []
    for i in range(n):
        y = 2013 + i % 14
        out.append({"product_id": f"P{i:03d}", "year": y, "month": 6 + i % 3, "spacecraft": "LANDSAT_9" if y >= 2022 and i % 2 else "LANDSAT_8",
                    "cloud_cover": float((i * 37) % 100), "aux_period": cp01.aux_period(f"{y}-07-01"),
                    "q0_valid_fraction": ((i * 53) % 100) / 100})
    return out


def test_f17_pilot_selection_deterministic_order_independent_and_bounded():
    proto = cp01.load_protocol()
    rows = _rows()
    a = cp01.select_pilot(rows, proto)
    b = cp01.select_pilot(list(reversed(rows)), proto)
    assert a["selected"] == b["selected"] and 12 <= len(a["selected"]) <= 18
    assert set(a["covered_levels"]) == set(a["achievable_levels"])
    assert a["seed"] == "THERMALIS-HEAT-CP01-K01-v1"
    assert "spacecraft:LANDSAT_9" in a["covered_levels"] and "aux:GEOS_IT" in a["covered_levels"]


def test_f18_pilot_selection_rejects_temperature_inputs():
    rows = _rows()
    rows[0]["lst_median"] = 30.0
    with pytest.raises(cp01.CP01Error) as e:
        cp01.select_pilot(rows, cp01.load_protocol())
    assert e.value.code == "temperature_field_in_selection_input"


def test_f19_missing_strata_recorded_not_invented():
    rows = [r for r in _rows() if r["spacecraft"] == "LANDSAT_8"]
    s = cp01.select_pilot(rows, cp01.load_protocol())
    assert "spacecraft:LANDSAT_9" in s["not_achievable_levels"]


# F20 — toplayıcılar ve kalıcı boşluk adayı

def test_f20_gap_candidate_definition_and_overflow_guard():
    shape = (2, 2)
    acc = cp01.new_accumulators(shape)
    for _ in range(6):
        d = {"opportunity": np.ones(shape, bool), "clear_opportunity": np.ones(shape, bool),
             "st_fill": np.array([[True, False], [True, False]]), "emis_missing": np.array([[True, False], [False, False]]),
             "valid_Q0": np.array([[False, True], [False, True]]), "valid_Q1": np.zeros(shape, bool), "valid_Q2": np.zeros(shape, bool)}
        cp01.accumulate(acc, d)
    g = cp01.gap_diagnostics(acc, cp01.load_protocol(), 900.0)
    assert g["candidate_cells"] == 2 and g["candidate_cells_with_emis_missing_in_all_clear_opportunities"] == 1
    assert "ASTER" in g["definition"]   # nedensellik ayrı kanıt ister
    acc["opportunity"][:] = 65534
    with pytest.raises(cp01.CP01Error):
        cp01.accumulate(acc, d)


# F21 — tablo yazımı

def test_f21_tables_parquet_canonical_csv_deterministic(tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    schema = [("k", "string", False, ""), ("v", "float64", True, "degC"), ("n", "int64", False, ""), ("b", "bool", False, "")]
    rows = [{"k": "b", "v": None, "n": 2, "b": True}, {"k": "a", "v": 0.1, "n": 1, "b": False}]
    out = []
    for i in range(2):
        d = tmp_path / str(i)
        w = cp01.write_table(d / "t", rows, schema, ("k",))
        w["csv_tmp"].replace(d / "t.csv")
        out.append((d / "t.csv").read_bytes())
        t = pq.read_table(d / "t.parquet")
        assert t.column("k").to_pylist() == ["a", "b"] and t.column("v").to_pylist() == [0.1, None]
        assert json.loads(t.schema.metadata[b"thermalis.key"]) == ["k"]
    assert out[0] == out[1] and out[0].decode("utf-8").splitlines()[1] == "a,0.1,1,false"
    with pytest.raises(cp01.CP01Error):
        cp01.write_table(tmp_path / "x", rows + [rows[0]], schema, ("k",))


# ======================================================================================================================
# Uçtan uca: sentetik ikinci şehir + sahte DATA

S32633 = hcrs.parse("EPSG:32633")
WKT1 = S32633.ExportToWkt()
WKT_SHA = hashlib.sha256(WKT1.encode("utf-8")).hexdigest()
DTYPES = {"ST_B10": (gdal.GDT_UInt16, np.uint16, 0.0), "QA_PIXEL": (gdal.GDT_UInt16, np.uint16, None),
          "QA_RADSAT": (gdal.GDT_UInt16, np.uint16, None), "ST_QA": (gdal.GDT_Int16, np.int16, -9999.0),
          "ST_CDIST": (gdal.GDT_Int16, np.int16, -9999.0), "ST_EMIS": (gdal.GDT_Int16, np.int16, -9999.0),
          "ST_EMSD": (gdal.GDT_Int16, np.int16, -9999.0)}
DS_ID = "TV/RASTER/SCENES"
SRC_W, SRC_H = 40, 30


def _scene_arrays(seed: int):
    rng = np.random.default_rng(seed)
    shp = (SRC_H, SRC_W)
    st = rng.integers(42000, 48000, size=shp).astype(np.uint16)
    qa = np.full(shp, 21824, np.uint16)
    qa[:, :2] = 1; st[:, :2] = 0                             # edinim izi dışı (dolgu)
    qa[10:14, 10:16] = 22280                                  # yüksek güvenli bulut
    st[20, 20:24] = 0                                         # izi içinde ST dolgusu
    qa[5:7, 30:35] = 21888                                    # su bayrağı
    rs = np.zeros(shp, np.uint16); rs[25, 5:9] = 1 << 11
    sq = rng.integers(50, 700, size=shp).astype(np.int16); sq[st == 0] = -9999
    cd = rng.integers(0, 300, size=shp).astype(np.int16); cd[st == 0] = -9999
    em = np.full(shp, 9800, np.int16); em[st == 0] = -9999
    es = np.full(shp, 80, np.int16); es[st == 0] = -9999
    return {"ST_B10": st, "QA_PIXEL": qa, "QA_RADSAT": rs, "ST_QA": sq, "ST_CDIST": cd, "ST_EMIS": em, "ST_EMSD": es}


SCENES = [  # product_id, spacecraft, date, time, gt origin x, seed
    ("LC08_L2SP_190025_20150610_20200908_02_T1", "LANDSAT_8", "2015-06-10", "09:10:00.0000000Z", 400000.0, 11),
    ("LC09_L2SP_190025_20230712_20230713_02_T1", "LANDSAT_9", "2023-07-12", "09:11:00.0000000Z", 400300.0, 12),
    ("LC08_L2SP_190025_20240801_20240805_02_T1", "LANDSAT_8", "2024-08-01", "09:12:00.0000000Z", 400000.0, 13),
    ("LC08_L2SP_190025_20160701_20200906_02_T1", "LANDSAT_8", "2016-07-01", "09:13:00.0000000Z", 400015.0, 14),  # hizasız
    ("LC09_L2SP_190025_20220805_20220806_02_T1", "LANDSAT_9", "2022-08-05", "09:14:00.0000000Z", 400000.0, 15),  # revizyon 1
    ("LC09_L2SP_190025_20220805_20230301_02_T1", "LANDSAT_9", "2022-08-05", "09:14:00.0000000Z", 400000.0, 16),  # revizyon 2
]


class FakeData:
    def __init__(self, root: Path, *, corrupt: str | None = None, fail_after: int | None = None):
        self.root, self.items, self.paths = root, {}, {}
        self.calls = 0
        self.fail_after = fail_after
        for pid, sc, dt, tm, x0, seed in SCENES:
            arrs = _scene_arrays(seed)
            gt = [x0, 30.0, 0.0, 5000000.0, 0.0, -30.0]
            assets = []
            for band, (gtype, _, nd) in DTYPES.items():
                p = root / pid / f"{pid}_{band}.TIF"
                p.parent.mkdir(parents=True, exist_ok=True)
                ds = gdal.GetDriverByName("GTiff").Create(str(p), SRC_W, SRC_H, 1, gtype, options=["TILED=YES", "COMPRESS=DEFLATE"])
                ds.SetGeoTransform(gt); ds.SetProjection(WKT1)
                if nd is not None:
                    ds.GetRasterBand(1).SetNoDataValue(nd)
                ds.GetRasterBand(1).WriteArray(arrs[band]); ds = None
                self.paths[(pid, band)] = p
                assets.append({"band_code": band, "member": p.name, "sha256": sha256_file(p), "bytes": p.stat().st_size,
                               "offset": 0, "scale": 0.00341802 if band == "ST_B10" else None,
                               "add_offset": 149.0 if band == "ST_B10" else None,
                               "raster": {"bands": [{"dtype": "UInt16" if gtype == gdal.GDT_UInt16 else "Int16", "nodata": nd,
                                                     "overviews": 0}], "geotransform": gt, "width": SRC_W, "height": SRC_H,
                                          "crs": {"epsg": 32633, "wkt_sha256": WKT_SHA}, "layout": "GTiff", "compression": "DEFLATE"}})
            mtl = {"LANDSAT_METADATA_FILE": {
                "PRODUCT_CONTENTS": {"LANDSAT_PRODUCT_ID": pid, "COLLECTION_NUMBER": "02", "COLLECTION_CATEGORY": "T1",
                                     "PROCESSING_LEVEL": "L2SP"},
                "IMAGE_ATTRIBUTES": {"SPACECRAFT_ID": sc, "SENSOR_ID": "OLI_TIRS", "WRS_PATH": 190, "WRS_ROW": 25,
                                     "DATE_ACQUIRED": dt, "SCENE_CENTER_TIME": tm, "CLOUD_COVER": float(seed)},
                "LEVEL2_PROCESSING_RECORD": {"DATE_PRODUCT_GENERATED": "2024-01-01T00:00:00Z",
                                             "DATA_SOURCE_REANALYSIS": "GEOS-5 IT" if dt >= "2024" else "GEOS-5 FP-IT"},
                "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS": {"TEMPERATURE_MULT_BAND_ST_B10": 0.00341802,
                                                          "TEMPERATURE_ADD_BAND_ST_B10": 149.0}}}
            mp = root / pid / f"{pid}_MTL.json"
            mp.write_text(json.dumps(mtl), encoding="utf-8")
            self.paths[(pid, "MTL.json")] = mp
            assets.append({"band_code": "MTL.json", "member": mp.name, "sha256": sha256_file(mp), "bytes": mp.stat().st_size,
                           "offset": 0, "raster": None})
            self.items[pid] = {
                "item": {"item_id": pid, "product_id": pid, "scene_id": pid[:10], "archive": {"path": f"{pid}.tar", "sha256": "a" + pid, "bytes": 1}},
                "properties": {"platform": sc, "sensor": "OLI_TIRS", "acquisition_date": dt, "datetime": f"{dt}T{tm[:8]}Z",
                               "scene_center_time": tm, "date_product_generated": "2024-01-01T00:00:00Z", "collection_number": "02",
                               "collection_category": "T1", "processing_level": "L2SP", "wrs_path": "190", "wrs_row": "25",
                               "cloud_cover": float(seed), "cloud_cover_land": float(seed)},
                "assets": assets, "crs_wkt": {WKT_SHA: WKT1}, "footprint_wgs84": None, "footprint_source": "test",
                "access": {"classification": "PUBLIC"}}
        if corrupt:
            self.paths[(SCENES[0][0], corrupt)].write_bytes(b"tampered")

    def descriptor(self, dataset_id, version=None):
        return {"dataset_id": dataset_id, "version": "1.0.0", "dataset_version": "1.0.0",
                "content": {"content_id": "c" * 64}, "package": {"package_id": "TV_SCENES_v1", "package_version": "1.0.0"}}

    def collection(self, dataset_id, version=None):
        return {"items": [{"item_id": k} for k in self.items]}

    def collection_item(self, dataset_id, item, version=None):
        return json.loads(json.dumps(self.items[item]))

    def materialize_member(self, dataset_id, version, item, asset):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            from thermalis.analysis.heat.data_client import DataAccessError
            raise DataAccessError("data_api_unavailable")
        return {"path": str(self.paths[(item, asset)]), "verification": "member_sha256_against_collection_record"}


def _city(tmp_path: Path) -> Path:
    cfg = {"schema": "thermalis.analysis.heat.city-config/1", "city_id": "testville", "analysis_id": "HEAT",
           "sources": {"landsat_l2sp_st": {"datasets": [DS_ID]}}, "admin": {}, "domain": {}, "crs": {}, "grids": {},
           "cp01": {"source_role": "landsat_l2sp_st", "dataset_version": "1.0.0", "grid_alias": "tv_g30",
                    "expected_inventory": {"scenes": 3, "by_spacecraft": {"LANDSAT_8": 2, "LANDSAT_9": 1}},
                    "acquisition_filter": {"spacecraft": ["LANDSAT_8", "LANDSAT_9"], "collection_number": "02",
                                           "processing_level": "L2SP", "collection_category": "T1", "wrs_path": "190",
                                           "wrs_row": "25", "months": [6, 7, 8], "years": [2013, 2026]},
                    "native_crs_epsg": 32633}}
    p = tmp_path / "testville.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _cp00(analysis_root: Path, access="RESTRICTED", status="PASS_WITH_LIMITATIONS",
          approval="OWNER_ACCEPTED_WITH_CONDITIONS") -> GridDef:
    g = _grid()
    run = analysis_root / "HEAT" / "testville" / "CP00" / "runs" / "cp00-test"
    (run / "evidence").mkdir(parents=True)
    (run / "grid_registry.json").write_text(json.dumps({"grids": [g.as_record()], "lattice_evidence": {"test": True}}), encoding="utf-8")
    (run / "evidence" / "results.json").write_text(json.dumps({"records": [{
        "identity": {"subtask_id": "grids"}, "result_id": "HEAT:testville:CP00:grids:0123456789abcdef01234567",
        "scientific_status": status, "approval_status": approval,
        "derived_access": {"classification": access}}]}), encoding="utf-8")
    files = [{"path": r, "sha256": sha256_file(run / r)} for r in ("grid_registry.json", "evidence/results.json")]
    (run / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    (run.parent / "runs_index.json").write_text(json.dumps({"runs": [{"run_id": "cp00-test", "state": "completed"}]}), encoding="utf-8")
    return g


@pytest.fixture()
def env(tmp_path):
    ar = tmp_path / "analysis_lab"
    g = _cp00(ar)
    return {"tmp": tmp_path, "analysis_root": ar, "grid": g, "city": _city(tmp_path), "out": tmp_path / "out"}


def _run(env, src, **kw):
    return cp01.CP01Run(city_id="testville", source=src, out_root=env["out"], analysis_root=env["analysis_root"],
                        city_config=env["city"], min_free_gib=0.0, log=lambda m: None, **kw)


def test_f22_end_to_end_outputs_contract(env):
    pytest.importorskip("pyarrow")
    src = FakeData(env["tmp"] / "cache")
    run = _run(env, src)
    s = run.execute()
    d = run.final
    assert s["implementation_acceptance"] == "TECHNICAL_PASS", json.loads((d / "evidence/checks.json").read_text("utf-8"))
    assert s["scientific_status"] == "EXPERIMENTAL" and s["approval_status"] == "PENDING_OWNER_REVIEW"
    assert s["publication_id"] is None
    inv = s["inventory"]
    assert inv["matches_expected"] and inv["listed_items"] == 6 and inv["distinct_observations"] == 5
    reasons = {e["product_id"]: e["reasons"] for e in inv["excluded"]}
    assert any(x.startswith("grid_misaligned") for x in reasons[SCENES[3][0]])
    assert "unresolved_processing_revision" in reasons[SCENES[4][0]] and "unresolved_processing_revision" in reasons[SCENES[5][0]]
    for rel in ("manifest.json", "method_config.json", "source_inventory.parquet", "uncertainty/source_refs.parquet",
                "coverage/valid_observation_count.tif", "coverage/observation_opportunity_count.tif",
                "coverage/valid_observation_fraction.tif", "tables/scene_quality.parquet", "tables/scene_quality.csv",
                "tables/temporal_inventory.parquet", "evidence/results.json", "evidence/pilot_selection.json"):
        assert (d / rel).is_file(), rel
    assert not (d / "coverage/persistent_gap_mask.tif").exists()
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    for f in man["files"]:
        assert sha256_file(d / f["path"]) == f["sha256"]
    assert not any(f["path"].startswith("state/") for f in man["files"])
    idx = json.loads((env["out"] / "runs_index.json").read_text("utf-8"))
    assert idx["runs"][-1]["state"] == "completed" and not list(env["out"].glob(".partial-*"))


def test_f23_lst_and_qa_rasters_match_independent_reference(env):
    pytest.importorskip("pyarrow")
    src = FakeData(env["tmp"] / "cache")
    run = _run(env, src)
    run.execute()
    g = env["grid"]
    pid, _, _, _, x0, seed = SCENES[1]   # kısmi kapsama (sol 5 sütun kaynağın dışında)
    arr = _scene_arrays(seed)
    col_off = int(round((g.origin_x - x0) / 30.0)); row_off = int(round((5000000.0 - g.origin_y) / 30.0))
    lds = gdal.Open(str(run.final / f"lst_scene/{pid}.tif"))
    qds = gdal.Open(str(run.final / f"qa_scene/{pid}_qa.tif"))
    assert lds.GetGeoTransform() == g.geotransform and lds.RasterXSize == g.width and lds.RasterYSize == g.height
    assert lds.GetRasterBand(1).DataType == gdal.GDT_Float32 and qds.GetRasterBand(1).DataType == gdal.GDT_UInt32
    assert lds.GetRasterBand(1).GetOverviewCount() == 0 and qds.GetRasterBand(1).GetOverviewCount() == 0
    assert lds.GetMetadataItem("THERMALIS_GRID_ID") == g.grid_id
    assert int(qds.GetRasterBand(1).GetNoDataValue()) == 0xFFFFFFFF
    lst = lds.GetRasterBand(1).ReadAsArray(); qa = qds.GetRasterBand(1).ReadAsArray()
    for i in range(g.height):
        for j in range(g.width):
            si, sj = row_off + i, col_off + j
            inside = 0 <= si < SRC_H and 0 <= sj < SRC_W
            if inside:
                ref = _ref_reasons(*(arr[b][si, sj] for b in ("ST_B10", "QA_PIXEL", "QA_RADSAT", "ST_QA", "ST_CDIST", "ST_EMIS", "ST_EMSD")))
            else:
                ref = _ref_reasons(0, 1, 0, -9999, -9999, -9999, -9999, inside=False)
            assert int(qa[i, j]) == ref, (i, j)
            if _ref_valid(ref, "Q0"):
                exp = np.float32(float(arr["ST_B10"][si, sj]) * 0.00341802 + 149.0 - 273.15)
                assert lst[i, j] == exp
            else:
                assert math.isnan(float(lst[i, j]))   # T01.4: maskeli değer geçerli hâle gelmez
    mask = lds.GetRasterBand(1).GetMaskBand().ReadAsArray()
    assert ((mask == 255) == np.isfinite(lst)).all()


def test_f24_support_products_invariants_and_nodata(env):
    pytest.importorskip("pyarrow")
    run = _run(env, FakeData(env["tmp"] / "cache"))
    run.execute()
    d = run.final / "coverage"
    opp = gdal.Open(str(d / "observation_opportunity_count.tif")).ReadAsArray()
    val = gdal.Open(str(d / "valid_observation_count.tif")).ReadAsArray()
    fr = gdal.Open(str(d / "valid_observation_fraction.tif")).ReadAsArray()
    assert opp.dtype == np.uint16 and val.dtype == np.uint16 and fr.dtype == np.float32
    has = opp > 0
    assert (val[has] <= opp[has]).all() and (val[~has] == 65535).all() and np.isnan(fr[~has]).all()
    assert np.allclose(fr[has], val[has] / opp[has])
    assert opp.max() == 3   # 3 uygun pilot sahne


def test_f25_result_records_gate_access_and_identity(env, tmp_path):
    pytest.importorskip("pyarrow")
    dec = tmp_path / "dec.json"
    dec.write_text(json.dumps({"city_id": "testville", "decisions": {"OD-3": {
        "gate": "grid_consumers", "status": "ACCEPTED_WITH_CONDITIONS", "limitations": ["grid extent provisional"]}}}), encoding="utf-8")
    run = _run(env, FakeData(env["tmp"] / "cache"), owner_decisions=dec)
    run.execute()
    allrecs = json.loads((run.final / "evidence/results.json").read_text("utf-8"))["records"]
    recs = [r for r in allrecs if r["identity"]["subtask_id"] == "scene_lst"]
    sup = [r for r in allrecs if r["identity"]["subtask_id"] == "observation_support"]
    assert len(recs) == 3 and len(sup) == 1
    assert sorted(sup[0]["identity"]["upstream_result_ids"]) == sorted([r["result_id"] for r in recs] + [
        "HEAT:testville:CP00:grids:0123456789abcdef01234567"])
    assert {o["item"] for o in sup[0]["outputs"]} == {"observation_opportunity_count", "valid_observation_count",
                                                     "valid_observation_fraction", "grid_window", "observation_support"}
    for r in allrecs:
        assert r["scientific_status"] == "EXPERIMENTAL" and r["approval_status"] == "PENDING_OWNER_REVIEW"
    for r in recs:
        assert {o["item"] for o in r["outputs"]} == {"lst_scene", "qa_scene", "qa_display", "acquisition_support",
                                                     "q1_exclusion", "q2_exclusion"}
        assert r["acceptance_gate"]["ceiling"] == "PASS_WITH_LIMITATIONS"
        assert "OD-3: grid extent provisional" in r["limitations"]
        assert r["derived_access"]["classification"] == "RESTRICTED"     # CP00 ızgara sonucundan miras
        assert r["identity"]["upstream_result_ids"] == ["HEAT:testville:CP00:grids:0123456789abcdef01234567"]
        assert all(p["member_sha256"] for p in r["inputs"]) and "run_id" not in json.dumps(r["identity"])
        assert r["identity"]["temporal"]["observation_id"] and not any("/" in json.dumps(p.get("member")) for p in r["inputs"])


def test_f39_acquisition_support_polygon_is_exact_cell_coverage(env, tmp_path):
    """Gate 1 düzeltmesi: harita veri-kapsamı katmanı = sahnenin gözlem fırsatı hücreleri (genelleştirme yok)."""
    from osgeo import ogr
    pytest.importorskip("pyarrow")
    run = _run(env, FakeData(env["tmp"] / "cache"))
    run.execute()
    recs = json.loads((run.final / "evidence/results.json").read_text("utf-8"))["records"]
    for r in (x for x in recs if x["identity"]["subtask_id"] == "scene_lst"):
        o = next(x for x in r["outputs"] if x["item"] == "acquisition_support")
        pid = o["product_id"]
        ds = ogr.Open(str(run.final / o["path"]))
        lyr = ds.GetLayerByName("acquisition_support")
        area = sum(f.GetGeometryRef().GetArea() for f in lyr)
        m = json.loads((run.final / "evidence/scene_metrics.json").read_text("utf-8"))
        n_opp = next(s for s in m["scenes"] if s["product_id"] == pid)["opportunity_cells"]
        assert o["cells"] == n_opp and area == pytest.approx(n_opp * run.cell_area)
        assert lyr.GetSpatialRef().IsSame(run.grid_crs)   # ızgara CRS'i; dönüşüm yok
        # profil dışlama maskeleri = bit maskesinden birebir: Q0-geçerli ∧ ¬profil-geçerli
        qa = gdal.Open(str(run.final / next(x for x in r["outputs"] if x["item"] == "qa_scene")["path"])).ReadAsArray()
        for prof in ("Q1", "Q2"):
            ex = gdal.Open(str(run.final / next(x for x in r["outputs"] if x["item"] == f"{prof.lower()}_exclusion")["path"])).ReadAsArray()
            want = L2.profile_valid(qa, "Q0") & ~L2.profile_valid(qa, prof)
            assert ex.dtype == np.uint8 and np.array_equal(ex.astype(bool), want)
    # boş maske: poligon yok, alan 0; alan uyuşmazlığı denetimi çalışır
    g = run.grid
    z = np.zeros((g.height, g.width), dtype=bool)
    assert cp01.write_support_polygon(tmp_path / "z.gpkg", z, g, layer="x", semantics="t")["polygons"] == 0
    z[2:5, 3:9] = True; z[10, 10] = True
    res = cp01.write_support_polygon(tmp_path / "z2.gpkg", z, g, layer="x", semantics="t")
    assert res["cells"] == 19 and res["area_m2"] == pytest.approx(19 * run.cell_area) and res["polygons"] == 2


def test_f26_repeat_run_same_scientific_identity_and_tables(env):
    pytest.importorskip("pyarrow")
    a = _run(env, FakeData(env["tmp"] / "c1")); sa = a.execute()
    b = _run(env, FakeData(env["tmp"] / "c2")); sb = b.execute()
    assert sa["computation_fingerprints"] == sb["computation_fingerprints"] and a.run_id != b.run_id
    assert (a.final / "tables/scene_quality.csv").read_bytes() == (b.final / "tables/scene_quality.csv").read_bytes()
    pid = SCENES[0][0]
    la = gdal.Open(str(a.final / f"lst_scene/{pid}.tif")).ReadAsArray(); lb = gdal.Open(str(b.final / f"lst_scene/{pid}.tif")).ReadAsArray()
    assert np.array_equal(la.view(np.uint32), lb.view(np.uint32))
    idx = json.loads((env["out"] / "runs_index.json").read_text("utf-8"))
    assert idx["runs"][-1]["same_computation_as"] == a.run_id


def test_f27_member_integrity_failure_preserved_not_completed(env):
    src = FakeData(env["tmp"] / "cache", corrupt="ST_B10")
    run = _run(env, src)
    with pytest.raises(cp01.CP01Error) as e:
        run.execute()
    assert e.value.code == "member_sha256_mismatch"
    assert not run.final.exists() and run.work.is_dir()
    assert json.loads((run.work / "state/failure.json").read_text("utf-8"))["error"] == "member_sha256_mismatch"
    idx = json.loads((env["out"] / "runs_index.json").read_text("utf-8"))
    assert idx["runs"][-1]["state"] == "failed" and idx["runs"][-1]["resumable"]


def test_f28_verified_resume_reuses_scene_states(env):
    pytest.importorskip("pyarrow")
    # MTL çağrıları 6 + ilk sahne 7 bant = 13; ikinci sahnede kesilir
    src = FakeData(env["tmp"] / "cache", fail_after=15)
    run = _run(env, src)
    with pytest.raises(Exception):
        run.execute()
    with np.load(run.work / "state/accumulators.npz", allow_pickle=False) as z:
        done = json.loads(str(z["included_json"]))
    assert [x["product_id"] for x in done] == [SCENES[0][0]]
    src.fail_after = None
    src.calls = 0
    res = _run(env, src, resume_run_id=run.run_id)
    s = res.execute()
    assert s["implementation_acceptance"] == "TECHNICAL_PASS" and res.final.is_dir()
    fresh = _run(env, FakeData(env["tmp"] / "c2"))
    sf = fresh.execute()
    assert sf["computation_fingerprints"] == s["computation_fingerprints"]
    assert (fresh.final / "tables/scene_quality.csv").read_bytes() == (res.final / "tables/scene_quality.csv").read_bytes()
    # tamamlanmış çalıştırmada manifest dışı sürdürme durumu kalmaz
    assert not (res.final / "state").exists() and not (fresh.final / "state").exists()


def _gap_bytes(run_dir: Path) -> bytes:
    return (run_dir / "evidence/gap_diagnostics.json").read_bytes()


def test_f33_resume_with_inconsistent_accumulators_recomputes_not_double_counts(env):
    """İnceleme bulgusu: birikim ile dahil listesi arasında kopukluk sahneyi iki kez saydırmamalı."""
    pytest.importorskip("pyarrow")
    src = FakeData(env["tmp"] / "cache", fail_after=15)
    run = _run(env, src)
    with pytest.raises(Exception):
        run.execute()
    acc_p = run.work / "state/accumulators.npz"
    with np.load(acc_p, allow_pickle=False) as z:
        d = {k: z[k].copy() for k in z.files}
    # öldürülmüş yazımı taklit et: birikim ikinci kez eklenmiş, liste aynı
    for k in cp01.ACCUM_KEYS:
        d[k] = d[k] * 2
    np.savez(acc_p, **d)
    src.fail_after = None
    res = _run(env, src, resume_run_id=run.run_id)
    msgs: list[str] = []
    res.log = msgs.append
    s = res.execute()
    assert any("recomputing all scenes" in m for m in msgs)
    fresh = _run(env, FakeData(env["tmp"] / "c2"))
    sf = fresh.execute()
    assert s["computation_fingerprints"] == sf["computation_fingerprints"]
    assert _gap_bytes(res.final) == _gap_bytes(fresh.final)


def test_f34_resume_run_id_is_validated(env):
    """İnceleme bulgusu: kullanıcıdan gelen çalıştırma kimliği çıktı kökünden kaçamaz."""
    for bad in ("a/../../x", "..", "cp01-20261204T000000Z-zzzzzz", "cp01-x", "", "cp01-20261204T000000Z-abcdef/.."):
        with pytest.raises(cp01.CP01Error) as e:
            _run(env, FakeData(env["tmp"] / "cache"), resume_run_id=bad)
        assert e.value.code == "invalid_run_id"
    assert cp01.RUN_ID_RE.fullmatch("cp01-20261204T134106Z-550e9c")


def test_f35_mtl_integrity_failure_stops_inventory(env):
    """İnceleme bulgusu: MTL SHA uyuşmazlığı sahne dışlamasına dönüşmez; çalıştırma durur."""
    run = _run(env, FakeData(env["tmp"] / "cache", corrupt="MTL.json"))
    with pytest.raises(cp01.CP01Error) as e:
        run.execute()
    assert e.value.code == "member_sha256_mismatch" and not run.final.exists()


def test_f36_disputed_range_is_review_required_not_skipped(env):
    pytest.importorskip("pyarrow")
    run = _run(env, FakeData(env["tmp"] / "cache"))
    s = run.execute()
    chk = {c["test_id"]: c for c in json.loads((run.final / "evidence/checks.json").read_text("utf-8"))["checks"]}
    d = chk["DSP-01"]
    assert d["result"] == ("REVIEW_REQUIRED" if d["actual"] else "PASS")
    assert [x["test_id"] for x in s["review_required"]] == (["DSP-01"] if d["actual"] else [])
    assert all(c["result"] != "SKIPPED" for k, c in chk.items() if k != "INV-01")
    # protokol birincil metriği: Q1→Q2 kaybı Q0 desteğinin oranı olarak da raporlanır
    rows = {(r["product_id"], r["profile"]): r for r in csv.DictReader((run.final / "tables/scene_quality.csv").open(encoding="utf-8"))}
    for (pid, p), r in rows.items():
        if p == "Q2" and int(rows[(pid, "Q0")]["valid_cells"]):
            q0, q1, q2 = (int(rows[(pid, x)]["valid_cells"]) for x in ("Q0", "Q1", "Q2"))
            assert float(r["support_loss_fraction_of_q0"]) == pytest.approx((q1 - q2) / q0)


@pytest.mark.parametrize("status,approval", [("FAILED_QA", "PENDING_OWNER_REVIEW"),
                                             ("PASS_WITH_LIMITATIONS", "OWNER_REJECTED"),
                                             ("BLOCKED_VALIDATION", "PENDING_OWNER_REVIEW")])
def test_f37_unusable_cp00_grid_result_is_rejected(tmp_path, status, approval):
    """İnceleme bulgusu (PR #24): tamamlanmış ama QA'dan geçmemiş/reddedilmiş CP00 temeli kullanılmaz."""
    ar = tmp_path / "analysis_lab"
    _cp00(ar, status=status, approval=approval)
    with pytest.raises(cp01.CP01Error) as e:
        cp01.load_cp00_grid(ar, "testville", "tv_g30")
    assert e.value.code == "cp00_grid_result_not_usable"


def test_f38_repeated_finalization_keeps_a_consistent_manifest(env):
    """İnceleme bulgusu (PR #24): sonlandırma tekrarlanırsa (kesilmiş çalıştırmanın sürdürülmesi) manifest kendini
    ve eski özeti listelemez; run_summary bir kez ve güncel özetiyle yer alır."""
    pytest.importorskip("pyarrow")
    run = _run(env, FakeData(env["tmp"] / "cache"))
    run.execute()
    run.work = run.final
    run.stage_finalize(cp01._now())
    man = json.loads((run.final / "manifest.json").read_text("utf-8"))
    paths = [f["path"] for f in man["files"]]
    assert "manifest.json" not in paths and paths.count("run_summary.json") == 1
    for f in man["files"]:
        assert sha256_file(run.final / f["path"]) == f["sha256"], f["path"]


def test_f29_disk_reserve_stops_safely(env):
    run = cp01.CP01Run(city_id="testville", source=FakeData(env["tmp"] / "cache"), out_root=env["out"],
                       analysis_root=env["analysis_root"], city_config=env["city"], min_free_gib=1e9, log=lambda m: None)
    with pytest.raises(cp01.CP01Error) as e:
        run.execute()
    assert e.value.code == "insufficient_disk_reserve" and not run.final.exists()


def test_f30_cp00_integrity_and_identity_are_verified(env):
    reg = env["analysis_root"] / "HEAT" / "testville" / "CP00" / "runs" / "cp00-test" / "grid_registry.json"
    data = json.loads(reg.read_text("utf-8"))
    data["grids"][0]["width"] += 1
    reg.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(cp01.CP01Error) as e:
        cp01.load_cp00_grid(env["analysis_root"], "testville", "tv_g30")
    assert e.value.code == "cp00_artifact_integrity_failure"


def test_f31_scene_quality_csv_schema_and_null_conventions(env):
    pytest.importorskip("pyarrow")
    run = _run(env, FakeData(env["tmp"] / "cache"))
    run.execute()
    rows = list(csv.DictReader((run.final / "tables/scene_quality.csv").open(encoding="utf-8")))
    assert [r for r in rows if r["profile"] == "Q0"][0]["support_loss_from_previous_cells"] == ""   # null, not 0
    assert {r["profile"] for r in rows} == {"Q0", "Q1", "Q2"} and len(rows) == 9
    assert all(r["common_support_bitwise_identical"] == "true" for r in rows)
    assert list(rows[0].keys()) == [n for n, *_ in cp01.SCENE_QUALITY_SCHEMA]


def test_f32_city_independence_no_istanbul_constants_in_shared_code():
    src = (Path(cp01.__file__)).read_text(encoding="utf-8") + Path(L2.__file__).read_text(encoding="utf-8")
    for token in ("istanbul", "180031", "32635", "HD02"):
        assert token.lower() not in src.lower(), token
