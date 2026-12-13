"""HEAT CP02 — Spectral Environment (Landsat): ürün sözleşmesi, QA/aerosol, indeks geçerliliği, destek farkında
toplama, önceden kayıtlı tutarlılık tanıları ve uçtan uca yürütme.

Gerçek veri ve gerçek proje parametresi kullanılmaz: uçtan uca test sentetik ikinci şehir ("testville", EPSG:32633),
sahte DATA kaynağı ve geçici dizindeki SENTETİK özel yöntem kaydı/doğrulama tasarımı ile çalışır.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal

from thermalis.analysis.heat import cp02
from thermalis.analysis.heat import crs as hcrs
from thermalis.analysis.heat import spectral_composite as SC
from thermalis.analysis.heat import spectral_l2 as S
from thermalis.analysis.heat import spectral_validation as SV
from thermalis.analysis.heat.contracts import sha256_file
from thermalis.analysis.heat.grids import GridDef

gdal.UseExceptions()
Q = S.SR_SCALE
INTERVAL = (0.0, 1.0)


def _dn(refl: float) -> int:
    return int(round((refl - S.SR_OFFSET) / Q))


# ======================================================================================================================
# Yöntem testleri T02.1–T02.3 (T02.4/T02.5 Sentinel-2: dal BLOKE, NOT_APPLICABLE)

def test_t02_1_ndvi():
    v, why, _ = S.index_values(np.array([0.6]), np.array([0.2]), q=Q, interval=INTERVAL)
    assert v[0] == pytest.approx(0.5, abs=1e-12) and not any(w[0] for w in why.values())


def test_t02_2_ndmi_and_ndbi_on_demand():
    v, _, _ = S.index_values(np.array([0.6]), np.array([0.2]), q=Q, interval=INTERVAL)
    assert v[0] == pytest.approx(0.5) and S.ndbi_from_ndmi(v)[0] == pytest.approx(-0.5)
    assert "NDBI" not in S.INDICES                       # ayrı NDBI arşivi yok


def test_t02_3_zero_denominator_nodata():
    v, why, _ = S.index_values(np.array([0.0]), np.array([0.0]), q=Q, interval=INTERVAL)
    assert np.isnan(v[0]) and why["nonpositive"][0] and why["span"][0]


# ======================================================================================================================
# Bölüm-nitelikli MTL radyometrisi (L1 TOA anahtar çakışması)

def _mtl(l2: bool = True, l1: bool = True, regime=("LaSRC_1.5.0", "MODIS", "MODIS")) -> dict:
    root = {"PRODUCT_CONTENTS": {}, "IMAGE_ATTRIBUTES": {}}
    if l2:
        root["LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"] = {
            **{f"REFLECTANCE_MULT_BAND_{n}": "2.75e-05" for n in (3, 4, 5, 6)},
            **{f"REFLECTANCE_ADD_BAND_{n}": "-0.200000" for n in (3, 4, 5, 6)},
            **{f"QUANTIZE_CAL_MIN_BAND_{n}": "1" for n in (3, 4, 5, 6)},
            **{f"QUANTIZE_CAL_MAX_BAND_{n}": "65535" for n in (3, 4, 5, 6)},
            **{f"REFLECTANCE_MINIMUM_BAND_{n}": "-0.199972" for n in (3, 4, 5, 6)}}
    if l1:
        root["LEVEL1_RADIOMETRIC_RESCALING"] = {**{f"REFLECTANCE_MULT_BAND_{n}": "2.0000E-05" for n in range(1, 10)},
                                                **{f"REFLECTANCE_ADD_BAND_{n}": "-0.100000" for n in range(1, 10)}}
    if regime is not None:
        root["LEVEL2_PROCESSING_RECORD"] = dict(zip(S.REGIME_FIELDS, regime))
    return {"LANDSAT_METADATA_FILE": root}


def test_mtl_section_qualified_never_uses_l1_keys():
    r = S.mtl_reflectance(_mtl())
    assert not r["issues"] and r["l1_toa_keys_with_identical_names_present"]
    assert all(v["mult"] == pytest.approx(2.75e-5) and v["add"] == pytest.approx(-0.2) for v in r["bands"].values())
    only_l1 = S.mtl_reflectance(_mtl(l2=False))
    assert only_l1["issues"] == ["mtl_sr_section_missing"] and not only_l1["bands"]   # L1 değerine düşülmez
    bad = _mtl(); bad["LANDSAT_METADATA_FILE"]["LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"]["REFLECTANCE_MULT_BAND_4"] = "2.0e-05"
    assert "mtl_sr_scale_mismatch:SR_B4" in S.mtl_reflectance(bad)["issues"]
    miss = _mtl(); del miss["LANDSAT_METADATA_FILE"]["LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"]["REFLECTANCE_ADD_BAND_6"]
    assert "mtl_sr_scale_missing:SR_B6" in S.mtl_reflectance(miss)["issues"]


REGIMES = {"A": {"ALGORITHM_SOURCE_SURFACE_REFLECTANCE": "LaSRC_1.5.0", "DATA_SOURCE_OZONE": "MODIS", "DATA_SOURCE_WATER_VAPOR": "MODIS"},
           "B": {"ALGORITHM_SOURCE_SURFACE_REFLECTANCE": "LaSRC_1.6.0", "DATA_SOURCE_OZONE": "MODIS", "DATA_SOURCE_WATER_VAPOR": "MODIS"},
           "C": {"ALGORITHM_SOURCE_SURFACE_REFLECTANCE": "LaSRC_1.6.0", "DATA_SOURCE_OZONE": "VIIRS", "DATA_SOURCE_WATER_VAPOR": "VIIRS"}}


def test_regime_tagging_missing_field_is_unknown_never_default():
    assert S.processing_regime(_mtl(), REGIMES)["regime"] == "A"
    assert S.processing_regime(_mtl(regime=("LaSRC_1.6.0", "VIIRS", "VIIRS")), REGIMES)["regime"] == "C"
    assert S.processing_regime(_mtl(regime=None), REGIMES)["regime"] == "unknown"
    m = _mtl(); del m["LANDSAT_METADATA_FILE"]["LEVEL2_PROCESSING_RECORD"]["DATA_SOURCE_WATER_VAPOR"]
    r = S.processing_regime(m, REGIMES)
    assert r["regime"] == "unknown" and r["reason"] == "field_missing"
    assert S.processing_regime(_mtl(regime=("LaSRC_1.7.0", "MODIS", "MODIS")), REGIMES)["regime"] == "unknown"
    assert S.processing_regime(_mtl(regime=("LaSRC_1.6.0", "VIIRS", "MODIS")), REGIMES)["regime"] == "unknown"


# ======================================================================================================================
# SR_QA_AEROSOL çözümleme (üçüncü durum dahil)

def test_aerosol_decoding_including_third_state():
    a = np.array([1, 66, 224, 194, 64, 0, 2 | (2 << 6) | (1 << 2)], dtype=np.uint8)
    d = S.decode_aerosol(a)
    assert d["fill"].tolist() == [True, False, False, False, False, False, False]
    assert d["retrieval_valid"].tolist() == [False, True, False, True, False, False, True]
    assert d["interpolated"].tolist() == [False, False, True, False, False, False, False]
    assert d["level"].tolist() == [0, 1, 3, 3, 1, 0, 2]
    assert d["third_state"].tolist() == [False, False, False, False, True, True, False]
    assert d["water"].tolist()[-1]
    with pytest.raises(TypeError):
        S.decode_aerosol(a.astype(np.uint16))


# ======================================================================================================================
# Ortak girdi QA, politikalar, indekse özgü geçerlilik, DN sınıfı

def _bands(n=8):
    sr = {"SR_B3": np.full(n, _dn(0.06), np.uint16), "SR_B4": np.full(n, _dn(0.05), np.uint16),
          "SR_B5": np.full(n, _dn(0.30), np.uint16), "SR_B6": np.full(n, _dn(0.20), np.uint16)}
    return sr, np.full(n, 21824, np.uint16), np.zeros(n, np.uint16), np.full(n, 66, np.uint8)


RAD = {b: {"mult": Q, "add": S.SR_OFFSET} for b in S.SR_BANDS}
# SENTETİK test politikaları (mekanizma testi; projenin özel yöntem kaydındaki seçimleri temsil etmez)
POL = {"P0": {"exclude_if_all": [], "exclude_if_any": []},
       "P1": {"exclude_if_all": ["aerosol_level_high", "aerosol_interpolated"], "exclude_if_any": []},
       "P3": {"exclude_if_all": [], "exclude_if_any": ["aerosol_level_high"]}}


def _reasons(sr, qa, rs, ae, dom=None):
    n = qa.size
    return S.spectral_reasons(sr=sr, qa_pixel=qa, qa_radsat=rs, aerosol=ae, footprint=np.ones(n, bool),
                              domain=dom, radiometry=RAD, interval=INTERVAL)


def test_dn_class_encoded_vs_physical_no_clipping():
    assert S.physical_dn_bounds(Q, S.SR_OFFSET, INTERVAL) == (7273, 43636)
    sr, qa, rs, ae = _bands()
    sr["SR_B4"][0] = 5000          # SR < 0 (kodlanmış olarak geçerli, fiziksel olarak yorumlanamaz)
    sr["SR_B6"][1] = 50000         # SR > 1
    raw = {b: a.copy() for b, a in sr.items()}
    r, vals, _ = _reasons(sr, qa, rs, ae)
    assert all(np.array_equal(raw[b], sr[b]) for b in sr)          # ham DN değişmez
    assert r[0] & S.BIT["NDVI_INPUT_OUTSIDE_PHYSICAL"] and not r[0] & S.BIT["NDMI_INPUT_OUTSIDE_PHYSICAL"]
    assert np.isnan(vals["NDVI"][0]) and np.isfinite(vals["NDMI"][0])
    assert r[1] & S.BIT["NDMI_INPUT_OUTSIDE_PHYSICAL"] and r[1] & S.BIT["MNDWI_INPUT_OUTSIDE_PHYSICAL"]
    assert np.isfinite(vals["NDVI"][1])
    fin = np.concatenate([v[np.isfinite(v)] for v in vals.values()])
    assert np.all(np.abs(fin) <= 1.0)                                # kırpma yok, fiziksel aralık zaten sınırlar


def test_denominator_nonpositive_and_quantization_span_reason_codes():
    v, why, bound = S.index_values(np.array([0.0, 1e-5, 0.3]), np.array([0.0, 1e-5, 0.1]), q=Q, interval=INTERVAL)
    assert why["nonpositive"].tolist() == [True, False, False]
    assert why["span"].tolist() == [True, True, False]                # |den| = 2e-5 <= q
    assert np.isnan(v[:2]).all() and v[2] == pytest.approx(0.5)
    assert bound[2] == pytest.approx(2 * Q * 0.4 / 0.16)              # kodlama çözünürlüğü (fiziksel belirsizlik değil)


def test_common_input_bits_and_policy_nesting():
    sr, qa, rs, ae = _bands(9)
    qa[0] = 22280                 # yüksek güvenli bulut
    rs[1] = 1 << 3                # bant 4 doygunluğu
    rs[2] = 1 << 0                # bant 1 doygunluğu: CP02 bantları dışında → geçersizleştirmez
    sr["SR_B5"][3] = 0            # SR dolgusu (tüm-bant ortak destek)
    ae[4] = 1                     # aerosol dolgusu
    ae[5] = 224                   # yüksek + geçerli değil + enterpole → test P1 ve P3 dışlar
    ae[6] = 194                   # yüksek + geçerli erişim (enterpole değil) → test P1 tutar, P3 dışlar
    ae[7] = 64                    # üçüncü durum → tüm politikalar tutar (öznitelik)
    r, vals, _ = _reasons(sr, qa, rs, ae)
    v = {p: S.policy_valid(r, POL[p]) for p in POL}
    assert v["P0"].tolist() == [False, False, True, False, False, True, True, True, True]
    assert v["P1"].tolist() == [False, False, True, False, False, False, True, True, True]
    assert v["P3"].tolist() == [False, False, True, False, False, False, False, True, True]
    assert not (v["P1"] & ~v["P0"]).any() and not (v["P3"] & ~v["P1"]).any()
    assert r[7] & S.BIT["AEROSOL_THIRD_STATE"] and not r[6] & S.BIT["AEROSOL_THIRD_STATE"]
    assert r[2] & S.COMMON_INVALID == 0
    with pytest.raises(S.SpectralError):
        S.policy_valid(r, {"exclude_if_any": ["not_a_flag"]})


def test_common_support_identity_across_indices(tmp_path):
    rng = np.random.default_rng(1)
    H, W = 12, 10
    bands = {"SR_B3": rng.integers(7000, 15000, (H, W)).astype(np.uint16),
             "SR_B4": rng.integers(7000, 15000, (H, W)).astype(np.uint16),
             "SR_B5": rng.integers(9000, 25000, (H, W)).astype(np.uint16),
             "SR_B6": rng.integers(9000, 20000, (H, W)).astype(np.uint16),
             "QA_PIXEL": np.full((H, W), 21824, np.uint16), "QA_RADSAT": np.zeros((H, W), np.uint16),
             "SR_QA_AEROSOL": rng.choice(np.array([66, 224, 194, 64], np.uint8), (H, W))}
    bands["QA_PIXEL"][:3, :3] = 22280
    dom = np.ones((H, W), bool); dom[:, 0] = False
    params = {"policies": POL, "canonical_policy": "P1", "interval": INTERVAL, "domain_restricted_indices": ["MNDWI"]}
    m, d = cp02.analyse_scene(bands, np.ones((H, W), bool), dom, radiometry=RAD, params=params, strip_rows=5)
    canon = d["valid_P1"]
    for idx in S.INDEX_IDS:
        fin = np.isfinite(d["canonical"][idx])
        assert not (fin & ~canon).any()                                       # yalnız kanonik destek
        assert np.array_equal(fin, canon & S.index_valid(d["reasons"], idx) & (dom if idx == "MNDWI" else True))
    assert not np.isfinite(d["canonical"]["MNDWI"][:, 0]).any() and np.isfinite(d["canonical"]["NDVI"][:, 0]).any()
    assert m["nesting"]["P1_not_in_P0"] == 0 and m["nesting"]["P3_not_in_P1"] == 0
    # şerit boyutu sonucu değiştirmez; örneklem değerleri = P0 ∩ indeks geçerli değerler
    samp = np.array([0, 7, 33, 64, 99, 119], dtype=np.int64)
    _, d2 = cp02.analyse_scene(bands, np.ones((H, W), bool), dom, radiometry=RAD, params=params, strip_rows=H,
                               sample_index=samp)
    _, d3 = cp02.analyse_scene(bands, np.ones((H, W), bool), dom, radiometry=RAD, params=params, strip_rows=4,
                               sample_index=samp)
    assert np.array_equal(d["reasons"], d2["reasons"])
    assert all(np.array_equal(d["canonical"][i], d2["canonical"][i], equal_nan=True) for i in S.INDEX_IDS)
    for i in S.INDEX_IDS:
        assert np.array_equal(d2["sample"][i], d3["sample"][i], equal_nan=True)
        on_canon = canon.ravel()[samp]
        assert np.array_equal(d2["sample"][i][on_canon], d["canonical"][i].ravel()[samp][on_canon], equal_nan=True)
        p0_ok = d["valid_P0"].ravel()[samp] & S.index_valid(d["reasons"], i).ravel()[samp]
        assert np.array_equal(np.isfinite(d2["sample"][i]), p0_ok & (dom.ravel()[samp] if i == "MNDWI" else True))


# ======================================================================================================================
# Destek farkında toplama

def _obs(spec):
    return [{"year": y, "month": m, "regime": r} for y, m, r in spec]


def test_complete_season_requires_all_three_months_and_median_of_month_medians():
    obs = _obs([(2020, 6, "A"), (2020, 7, "A"), (2020, 7, "A"), (2020, 8, "A"), (2021, 6, "A"), (2021, 7, "A")])
    st = np.array([[30.0], [31.0], [33.0], [40.0], [10.0], [11.0]])
    mm = SC.month_medians(st, obs)
    assert mm[(2020, 7)]["median"][0] == pytest.approx(32.0) and mm[(2020, 7)]["count"][0] == 2
    ss = SC.seasons(mm, [2020, 2021])
    assert ss[2020]["complete"][0] and ss[2020]["value"][0] == pytest.approx(32.0)   # T03.1: 30, 32, 40 → 32
    assert not ss[2021]["complete"][0] and ss[2021]["partial"][0] and np.isnan(ss[2021]["value"][0])


def test_index_first_not_band_median():
    # iki gözlem: indeks medyanı ≠ bant medyanlarından indeks (ayrı ürün kimliği; burada üretilmez)
    nir, red = np.array([0.6, 0.3]), np.array([0.2, 0.25])
    idx = (nir - red) / (nir + red)
    band_med_idx = (np.median(nir) - np.median(red)) / (np.median(nir) + np.median(red))
    mm = SC.month_medians(idx.reshape(2, 1), _obs([(2020, 6, "A"), (2020, 6, "A")]))
    assert mm[(2020, 6)]["median"][0] == pytest.approx(np.median(idx)) != pytest.approx(band_med_idx)


def test_equal_year_period_median_support_and_criterion():
    spec, vals = [], []
    for y, v in ((2020, 30.0), (2021, 32.0), (2022, 34.0), (2023, 36.0)):
        for m in (6, 7, 8):
            spec.append((y, m, "A" if y < 2022 else "C")); vals.append(v)
    spec.append((2023, 7, "C")); vals.append(36.0)                    # 2023 Temmuz: 2 gözlem
    st = np.array(vals).reshape(-1, 1)
    obs = _obs(spec)
    r = SC.period_composite(st, obs, years=(2020, 2023), min_complete_seasons=4)
    assert r["value"][0] == pytest.approx(33.0) and r["published"][0]                 # T03.2
    s = r["support"]
    assert s["n_complete_seasons"][0] == 4 and s["n_obs"][0] == 13 and s["n_low_support_months"][0] == 11
    assert s["n_obs_regime_A"][0] == 6 and s["n_obs_regime_C"][0] == 7 and s["n_obs_regime_B"][0] == 0
    strict = SC.period_composite(st, obs, years=(2020, 2023), min_complete_seasons=5)
    assert np.isnan(strict["value"][0]) and not strict["published"][0]                # ölçüt gevşetilmez
    assert strict["support"]["n_complete_seasons"][0] == 4                              # sayımlar korunur
    with pytest.raises(ValueError):
        SC.period_composite(st, obs, years=(2020, 2023), min_complete_seasons=0)


def test_partial_season_never_enters_complete_product():
    obs = _obs([(2020, 6, "A"), (2020, 7, "A"), (2021, 6, "A"), (2021, 7, "A"), (2021, 8, "A")])
    st = np.array([[100.0], [100.0], [1.0], [2.0], [3.0]])
    r = SC.period_composite(st, obs, years=(2020, 2021), min_complete_seasons=1)
    assert r["value"][0] == pytest.approx(2.0) and r["support"]["n_partial_seasons"][0] == 1
    assert r["support"]["n_obs"][0] == 3


# ======================================================================================================================
# Önceden kayıtlı tutarlılık tanıları

def test_select_targets_baseline_only_criteria():
    H, W = 6, 8
    dom = np.ones((H, W), bool); dom[:, 0] = False
    n = int(dom.sum())
    opp = np.full(n, 10); val = np.full(n, 9); wat = np.zeros(n, int)
    val[0] = 5                                                   # geçerlilik payı < 0.7
    rng = np.random.default_rng(3)
    yearly = {"NDVI": rng.normal(0.4, 0.05, (4, n)).astype(np.float32), "SR_B6": rng.normal(0.2, 0.02, (4, n)).astype(np.float32)}
    yearly["NDVI"][:, 5] = 0.4; yearly["SR_B6"][:, 5] = 0.2       # değişmez hücre
    sel = SV.select_targets(domain=dom, opportunity=opp, valid=val, water_flag=wat, yearly=yearly, min_valid_share=0.7,
                            decile=0.5, water_buffer_cells=1, min_years=3)
    flat = sel["flat_index"]
    dflat = np.flatnonzero(dom.ravel())
    assert dflat[0] not in flat and dflat[5] in flat
    assert all((f % W) >= 2 for f in flat)                         # alan dışından 1 hücre tampon
    assert sel["sha256"] == hashlib.sha256(flat.tobytes()).hexdigest()
    few = {k: v[:2] for k, v in yearly.items()}
    assert SV.select_targets(domain=dom, opportunity=opp, valid=val, water_flag=wat, yearly=few, min_valid_share=0.7,
                             decile=0.5, water_buffer_cells=1, min_years=3)["count"] == 0


def test_regime_contrast_month_matched_and_bootstrap():
    obs = [{"regime": "A", "month": 6}, {"regime": "A", "month": 7}, {"regime": "B", "month": 6}, {"regime": "B", "month": 8}]
    v = np.array([[0.10, 0.20], [0.50, 0.50], [0.11, 0.25], [0.90, 0.90]])
    c = SV.regime_contrast(v, obs, later="B", earlier="A")
    assert c == pytest.approx([0.01, 0.05])                        # yalnız Haziran eşleşir
    blocks = np.array([0, 1])
    e = SV.evaluate(c, blocks, tolerance=0.025, min_targets=2, min_blocks=2, replicates=200, seed=1)
    assert e["status"] == "FAIL" and e["median"] == pytest.approx(0.03)
    assert SV.evaluate(c, blocks, tolerance=0.025, min_targets=3, min_blocks=1, replicates=10, seed=1)["status"] == SV.INSUFFICIENT
    a = SV.block_bootstrap_median(np.arange(100.0), np.arange(100) // 10, replicates=100, seed=5)
    assert a == SV.block_bootstrap_median(np.arange(100.0), np.arange(100) // 10, replicates=100, seed=5)
    assert SV.combine(["PASS", "PASS"]) == "PASS" and SV.combine(["PASS", SV.INSUFFICIENT]) == SV.INSUFFICIENT
    assert SV.combine([SV.INSUFFICIENT, "FAIL"]) == "FAIL"


def test_near_date_pairs():
    recs = [{"product_id": "a", "spacecraft": "LANDSAT_8", "acquisition_date": "2024-07-28"},
            {"product_id": "b", "spacecraft": "LANDSAT_9", "acquisition_date": "2024-08-05"},
            {"product_id": "c", "spacecraft": "LANDSAT_9", "acquisition_date": "2024-08-06"}]
    assert SV.near_date_pairs(recs, 8) == [{"l8": "a", "l9": "b", "days_apart": 8}]
    assert SV.near_date_pairs(recs, 7) == []


# ======================================================================================================================
# Özel kayıt bağlama; parametreler kodda değil

def test_no_project_parameters_or_products_hard_coded():
    src = "".join(Path(m.__file__).read_text(encoding="utf-8") for m in (cp02, S, SC, SV))
    for forbidden in ("LC08_L2SP_180031", "LC09_L2SP_180031", "2023-06-16", "2013-06-28", "fixed_recent", "protect_baseline"):
        assert forbidden not in src


def test_private_record_binding(tmp_path):
    ar = tmp_path / "analysis_lab"
    p = ar / "HEAT" / "x" / "rec.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"schema": "s", "city_id": "c", "checkpoint": "CP02"}), encoding="utf-8")
    ref = {"path": "HEAT/x/rec.json", "sha256": sha256_file(p)}
    assert cp02.load_bound_record(ar, ref, schema="s", city_id="c")[1] == ref["sha256"]
    with pytest.raises(cp02.CP02Error, match="sha256_mismatch"):
        cp02.load_bound_record(ar, {**ref, "sha256": "0" * 64}, schema="s", city_id="c")
    for bad in ("../x.json", "/abs.json", "C:/x.json", "HEAT\\x\\rec.json"):
        with pytest.raises(cp02.CP02Error, match="path_invalid"):
            cp02.load_bound_record(ar, {"path": bad, "sha256": ref["sha256"]}, schema="s", city_id="c")


# ======================================================================================================================
# Uçtan uca: sentetik şehir + sahte DATA + sentetik özel kayıtlar

S32633 = hcrs.parse("EPSG:32633")
WKT1 = S32633.ExportToWkt()
WKT_SHA = hashlib.sha256(WKT1.encode("utf-8")).hexdigest()
DS_ID = "TV/RASTER/SCENES"
SRC_W, SRC_H = 40, 30
GTYPES = {"SR_B3": gdal.GDT_UInt16, "SR_B4": gdal.GDT_UInt16, "SR_B5": gdal.GDT_UInt16, "SR_B6": gdal.GDT_UInt16,
          "QA_PIXEL": gdal.GDT_UInt16, "QA_RADSAT": gdal.GDT_UInt16, "SR_QA_AEROSOL": gdal.GDT_Byte, "ST_B10": gdal.GDT_UInt16}
SCENES = [  # product_id, spacecraft, date, regime, seed
    ("LC08_L2SP_190025_20220610_20220620_02_T1", "LANDSAT_8", "2022-06-10", "A", 1),
    ("LC08_L2SP_190025_20220712_20220720_02_T1", "LANDSAT_8", "2022-07-12", "A", 2),
    ("LC09_L2SP_190025_20220805_20220810_02_T1", "LANDSAT_9", "2022-08-05", "A", 3),
    ("LC08_L2SP_190025_20230615_20230620_02_T1", "LANDSAT_8", "2023-06-15", "B", 4),
    ("LC09_L2SP_190025_20230717_20230720_02_T1", "LANDSAT_9", "2023-07-17", "B", 5),
    ("LC08_L2SP_190025_20230802_20230810_02_T1", "LANDSAT_8", "2023-08-02", "B", 6),
    ("LC09_L2SP_190025_20230620_20230625_02_T1", "LANDSAT_9", "2023-06-20", "B", 7),    # özel kayıtla dışlanır
    ("LC08_L2SP_190025_20240611_20240620_02_T1", "LANDSAT_8", "2024-06-11", "C", 8),
    ("LC08_L2SP_190025_20240709_20240720_02_T1", "LANDSAT_8", "2024-07-09", "C", 9),
    ("LC09_L2SP_190025_20240705_20240710_02_T1", "LANDSAT_9", "2024-07-05", "C", 10),
    ("LC08_L2SP_190025_20240806_20240810_02_T1", "LANDSAT_8", "2024-08-06", "C", 11),
]
EXCLUDED = SCENES[6][0]
REGIME_VALUES = {"A": ("LaSRC_1.5.0", "MODIS", "MODIS"), "B": ("LaSRC_1.6.0", "MODIS", "MODIS"), "C": ("LaSRC_1.6.0", "VIIRS", "VIIRS")}


def _arrays(seed: int) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    shp = (SRC_H, SRC_W)
    a = {"SR_B3": rng.integers(_dn(0.04), _dn(0.08), shp).astype(np.uint16),
         "SR_B4": rng.integers(_dn(0.03), _dn(0.07), shp).astype(np.uint16),
         "SR_B5": rng.integers(_dn(0.25), _dn(0.35), shp).astype(np.uint16),
         "SR_B6": rng.integers(_dn(0.15), _dn(0.22), shp).astype(np.uint16),
         "QA_PIXEL": np.full(shp, 21824, np.uint16), "QA_RADSAT": np.zeros(shp, np.uint16),
         "SR_QA_AEROSOL": np.full(shp, 66, np.uint8), "ST_B10": np.full(shp, 45000, np.uint16)}
    a["QA_PIXEL"][:, :2] = 1
    for b in S.SR_BANDS:
        a[b][:, :2] = 0
    a["SR_QA_AEROSOL"][:, :2] = 1
    a["QA_PIXEL"][8:10, 10:14] = 22280                    # bulut
    a["SR_QA_AEROSOL"][12, 8:12] = 224                    # yüksek + geçerli değil
    a["SR_QA_AEROSOL"][13, 8:12] = 194                    # yüksek + geçerli erişim (P1 tutar)
    a["SR_B4"][15, 15] = 5000                             # negatif kırmızı → NDVI geçersiz, NDMI geçerli
    return a


class FakeData:
    def __init__(self, root: Path):
        self.root, self.items, self.paths = root, {}, {}
        gt = [400000.0, 30.0, 0.0, 5000000.0, 0.0, -30.0]
        for pid, sc, dt, reg, seed in SCENES:
            arrs = _arrays(seed)
            assets = []
            for band, gtype in GTYPES.items():
                p = root / pid / f"{pid}_{band}.TIF"
                p.parent.mkdir(parents=True, exist_ok=True)
                ds = gdal.GetDriverByName("GTiff").Create(str(p), SRC_W, SRC_H, 1, gtype, options=["TILED=YES", "COMPRESS=DEFLATE"])
                ds.SetGeoTransform(gt); ds.SetProjection(WKT1)
                if band.startswith("SR_B"):
                    ds.GetRasterBand(1).SetNoDataValue(0.0)
                ds.GetRasterBand(1).WriteArray(arrs[band]); ds = None
                self.paths[(pid, band)] = p
                sr = band.startswith("SR_B")
                assets.append({"band_code": band, "member": p.name, "sha256": sha256_file(p), "bytes": p.stat().st_size,
                               "scale": Q if sr else None, "add_offset": S.SR_OFFSET if sr else None,
                               "raster": {"bands": [{"dtype": "Byte" if gtype == gdal.GDT_Byte else "UInt16",
                                                     "nodata": 0.0 if sr else None}],
                                          "geotransform": gt, "width": SRC_W, "height": SRC_H,
                                          "crs": {"epsg": 32633, "wkt_sha256": WKT_SHA}}})
            mtl = _mtl(regime=REGIME_VALUES[reg])
            mtl["LANDSAT_METADATA_FILE"]["PRODUCT_CONTENTS"] = {"LANDSAT_PRODUCT_ID": pid}
            mtl["LANDSAT_METADATA_FILE"]["IMAGE_ATTRIBUTES"] = {"SPACECRAFT_ID": sc, "WRS_PATH": 190, "WRS_ROW": 25, "DATE_ACQUIRED": dt}
            mp = root / pid / f"{pid}_MTL.json"
            mp.write_text(json.dumps(mtl), encoding="utf-8")
            self.paths[(pid, "MTL.json")] = mp
            assets.append({"band_code": "MTL.json", "member": mp.name, "sha256": sha256_file(mp), "bytes": mp.stat().st_size, "raster": None})
            self.items[pid] = {
                "item": {"item_id": pid, "product_id": pid, "scene_id": pid[:10], "archive": {"sha256": "a" + pid}},
                "properties": {"platform": sc, "sensor": "OLI_TIRS", "acquisition_date": dt, "datetime": f"{dt}T09:10:00Z",
                               "scene_center_time": f"09:10:{seed:02d}.0000000Z", "collection_number": "02",
                               "collection_category": "T1", "processing_level": "L2SP", "wrs_path": "190", "wrs_row": "25",
                               "cloud_cover": 5.0, "cloud_cover_land": 5.0},
                "assets": assets, "crs_wkt": {WKT_SHA: WKT1}, "access": {"classification": "PUBLIC"}}

    def descriptor(self, dataset_id, version=None):
        return {"dataset_id": dataset_id, "version": "1.0.0", "dataset_version": "1.0.0",
                "content": {"content_id": "c" * 64}, "package": {"package_id": "TV_SCENES_v1", "package_version": "1.0.0"}}

    def collection(self, dataset_id, version=None):
        return {"items": [{"item_id": k} for k in self.items]}

    def collection_item(self, dataset_id, item, version=None):
        return json.loads(json.dumps(self.items[item]))

    def materialize_member(self, dataset_id, version, item, asset):
        return {"path": str(self.paths[(item, asset)]), "verification": "member_sha256_against_collection_record"}


def _grid() -> GridDef:
    return GridDef(alias="tv_g30", city_id="testville", role="work", crs_ref=hcrs.crs_id(S32633), crs_wkt2=hcrs.wkt2(S32633),
                   origin_x=400150.0, origin_y=4999850.0, cell_width=30.0, cell_height=-30.0, width=20, height=16)


def _cp00(ar: Path) -> GridDef:
    g = _grid()
    run = ar / "HEAT" / "testville" / "CP00" / "runs" / "cp00-test"
    (run / "evidence").mkdir(parents=True)
    (run / "grid_registry.json").write_text(json.dumps({"grids": [g.as_record()]}), encoding="utf-8")
    (run / "evidence" / "results.json").write_text(json.dumps({"records": [{
        "identity": {"subtask_id": "grids"}, "result_id": "HEAT:testville:CP00:grids:0123456789abcdef01234567",
        "scientific_status": "PASS_WITH_LIMITATIONS", "approval_status": "OWNER_ACCEPTED_WITH_CONDITIONS",
        "derived_access": {"classification": "RESTRICTED"}}]}), encoding="utf-8")
    files = [{"path": r, "sha256": sha256_file(run / r)} for r in ("grid_registry.json", "evidence/results.json")]
    (run / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    (run.parent / "runs_index.json").write_text(json.dumps({"runs": [{"run_id": "cp00-test", "state": "completed"}]}), encoding="utf-8")
    return g


def _private(ar: Path, src: FakeData) -> tuple[dict, dict]:
    d = ar / "HEAT" / "testville" / "CP02" / "decisions"
    d.mkdir(parents=True)
    ex = src.items[EXCLUDED]
    member = {b: next(a["sha256"] for a in ex["assets"] if a["band_code"] == b) for b in ("ST_B10", "QA_PIXEL")}
    rec = {"schema": cp02.RECORD_SCHEMA, "record_id": "TV-METHOD", "city_id": "testville", "checkpoint": "CP02",
           "status": "OWNER_APPROVED", "upstream": {"cp00_run_id": "cp00-test"}, "basis": {}, "limitations": ["synthetic"],
           "decisions": {
               "D1": {"canonical_policy": "P1", "policies": POL},
               "D2": {"excluded_products": [{"product_id": EXCLUDED, "member_sha256": member,
                                             "observation_id": f"LANDSAT_9|WRS2:190025|2023-06-20T09:10:07.0000000Z"}]},
               "D3": {"physical_reflectance_interval": [0.0, 1.0]},
               "D5": {"domain_restricted_indices": ["MNDWI"]},
               "D7_D9": {"periods": {"p_all": {"years": [2022, 2024], "min_complete_seasons": 2},
                                     "p_last": {"years": [2024, 2024], "min_complete_seasons": 1}},
                         "coverage_candidate": 0.5},
               "processing_regimes": {"regimes": REGIMES}}}
    des = {"schema": cp02.DESIGN_SCHEMA, "design_id": "TV-VALID", "city_id": "testville", "checkpoint": "CP02",
           "status": "FROZEN", "method_record": "TV-METHOD",
           "levels": {"V3_intersensor_near_date": {"interpretation": "consistency only"},
                      "V4_regime_consistency": {"interpretation_limits": ["consistency only"]}},
           "machine_parameters": {"baseline_regime": "A", "min_valid_share": 0.7, "variability_decile": 0.5,
                                  "water_buffer_cells": 1, "min_years": 1, "block_cells": 4, "bootstrap_replicates": 50,
                                  "bootstrap_seed": 7, "near_date_max_days": 5, "tolerance_reflectance": 0.015,
                                  "tolerance_index": 0.025, "min_targets": 5, "min_blocks": 2}}
    for name, body in (("rec.json", rec), ("design.json", des)):
        (d / name).write_text(json.dumps(body), encoding="utf-8")
    cfg = {"schema": "thermalis.analysis.heat.cp02.city-config/1", "city_id": "testville", "checkpoint": "CP02",
           "source_role": "landsat_l2sp_sr", "dataset_version": "1.0.0", "grid_alias": "tv_g30",
           "expected_inventory": {"scenes": 11, "by_spacecraft": {"LANDSAT_8": 7, "LANDSAT_9": 4}},
           "acquisition_filter": {"spacecraft": ["LANDSAT_8", "LANDSAT_9"], "collection_number": "02", "processing_level": "L2SP",
                                  "collection_category": "T1", "wrs_path": "190", "wrs_row": "25", "months": [6, 7, 8],
                                  "years": [2013, 2026]},
           "native_crs_epsg": 32633,
           "method_record": {"path": "HEAT/testville/CP02/decisions/rec.json", "sha256": sha256_file(d / "rec.json")},
           "validation_design": {"path": "HEAT/testville/CP02/decisions/design.json", "sha256": sha256_file(d / "design.json")}}
    return cfg, rec


@pytest.fixture()
def env(tmp_path):
    pytest.importorskip("pyarrow")
    ar = tmp_path / "analysis_lab"
    g = _cp00(ar)
    src = FakeData(tmp_path / "cache")
    cfg, rec = _private(ar, src)
    cp = tmp_path / "cp02.json"; cp.write_text(json.dumps(cfg), encoding="utf-8")
    city = {"schema": "thermalis.analysis.heat.city-config/1", "city_id": "testville", "analysis_id": "HEAT",
            "sources": {"landsat_l2sp_sr": {"datasets": [DS_ID]}}, "admin": {}, "domain": {}, "crs": {}, "grids": {}}
    cc = tmp_path / "testville.json"; cc.write_text(json.dumps(city), encoding="utf-8")
    dom = np.ones((g.height, g.width), bool); dom[:, :2] = False
    return {"tmp": tmp_path, "ar": ar, "grid": g, "src": src, "cfg": cp, "city": cc, "dom": dom, "cfg_body": cfg}


def _run(env, **kw):
    return cp02.CP02Run(city_id="testville", source=env["src"], out_root=env["tmp"] / "out", analysis_root=env["ar"],
                        config=env["cfg"], city_config=env["city"], domain_provider=lambda g: env["dom"],
                        min_free_gib=0.0, log=lambda m: None, strip_rows=5, tile_rows=6, **kw)


def _read(p: Path) -> np.ndarray:
    ds = gdal.Open(str(p)); a = ds.GetRasterBand(1).ReadAsArray(); ds = None
    return a


def test_end_to_end_candidate_production(env):
    run = _run(env)
    s = run.execute()
    d = run.final
    checks = json.loads((d / "evidence/checks.json").read_text("utf-8"))["checks"]
    assert s["implementation_acceptance"] == "TECHNICAL_PASS", [c for c in checks if c["result"] not in ("PASS", "NOT_APPLICABLE")]
    assert s["scientific_status"] == "EXPERIMENTAL" and s["approval_status"] == "PENDING_OWNER_REVIEW" and s["publication_id"] is None
    inv = s["inventory"]
    assert inv["matches_expected"] and inv["eligible"] == 10
    assert [h["product_id"] for h in inv["owner_held_out"]] == [EXCLUDED]
    assert s["regimes"] == {"A": 3, "B": 3, "C": 4}
    elig = [x[0] for x in SCENES if x[0] != EXCLUDED]
    for pid in elig:
        for idx in S.INDEX_IDS:
            assert (d / f"spectral_scene/{pid}_{idx}.tif").is_file()
        assert (d / f"qa_scene/{pid}_spectral_qa.tif").is_file()
    assert not (d / f"spectral_scene/{EXCLUDED}_NDVI.tif").exists()
    for per in ("p_all", "p_last"):
        for idx in S.INDEX_IDS:
            assert (d / f"spectral_period/{per}_{idx}.tif").is_file()
            assert (d / f"spectral_period/support/{per}_{idx}_support.tif").is_file()
    for rel in ("tables/spectral_quality.parquet", "tables/spectral_quality.csv", "source_inventory.parquet",
                "validation/V4_target_freeze.json", "validation/V4_regime_consistency.json",
                "validation/V3_intersensor_near_date.json", "validation/V6_policy_sensitivity.json",
                "coverage/valid_P1_count.tif", "method_config.json", "evidence/results.json"):
        assert (d / rel).is_file(), rel
    man = json.loads((d / "manifest.json").read_text("utf-8"))
    assert all(sha256_file(d / f["path"]) == f["sha256"] for f in man["files"])
    assert not any(f["path"].startswith("state/") for f in man["files"]) and not (d / "state").exists()
    # sahne NDVI'si bağımsız referansla
    g = env["grid"]
    pid, seed = SCENES[0][0], SCENES[0][4]
    a = _arrays(seed)
    win = (slice(5, 5 + g.height), slice(5, 5 + g.width))
    nir = a["SR_B5"][win] * Q + S.SR_OFFSET
    red = a["SR_B4"][win] * Q + S.SR_OFFSET
    clear = (a["QA_PIXEL"][win] == 21824) & (a["SR_QA_AEROSOL"][win] != 224) & (red >= 0)
    ref = np.where(clear, (nir - red) / (nir + red), np.nan)
    got = _read(d / f"spectral_scene/{pid}_NDVI.tif")
    assert np.allclose(got, ref.astype(np.float32), equal_nan=True, atol=1e-7)
    assert np.isnan(_read(d / f"spectral_scene/{pid}_MNDWI.tif")[:, :2]).all()
    assert np.isfinite(_read(d / f"spectral_scene/{pid}_NDVI.tif")[:, :2]).any()
    # dönem bileşkesi: tam sezon → medyan; p_all için 3 tam yıl
    sup = gdal.Open(str(d / "spectral_period/support/p_all_NDVI_support.tif"))
    nc = sup.GetRasterBand(SC.SUPPORT_LAYERS.index("n_complete_seasons") + 1).ReadAsArray()
    sup = None
    assert nc.max() == 3
    v4 = json.loads((d / "validation/V4_regime_consistency.json").read_text("utf-8"))
    assert set(v4["contrasts"]) == {"B-A", "C-B", "C-A"}
    assert json.loads((d / "validation/V4_target_freeze.json").read_text("utf-8"))["count"] > 0
    v3 = json.loads((d / "validation/V3_intersensor_near_date.json").read_text("utf-8"))
    assert {(p["l8"], p["l9"]) for p in v3["pairs"]} == {(SCENES[8][0], SCENES[9][0])}
    recs = json.loads((d / "evidence/results.json").read_text("utf-8"))["records"]
    assert len(recs) == 10 + 2 * 3 and all(r["scientific_status"] == "EXPERIMENTAL" for r in recs)
    # makinece okunur kısıtlar (kapalı başarısızlık) ve zamansal çıktı sözleşmesi
    v4s = {k: v["status"] for k, v in v4["contrasts"].items()}
    for p in s["period_products"]:
        dr = p["downstream_restrictions"]
        assert dr["domain_wide_estimate_permitted"] == (p["product_status"] == "FULL") == (not dr["support_limited"])
        assert dr["physical_change_inference_permitted"] is False and dr["trend_permitted"] is False
        if p["period"] == "p_all":
            assert dr["regimes_present"] == ["A", "B", "C"]
            assert dr["regime_pair_v4_status"] == {"B-A": v4s["B-A"], "C-A": v4s["C-A"], "C-B": v4s["C-B"]}
            assert dr["cross_regime_comparison_permitted"] == all(x == "PASS" for x in v4s.values())
        else:
            assert dr["regimes_present"] == ["C"] and dr["cross_regime_comparison_permitted"] is None
    assert all("downstream_restrictions" in r for r in recs if r["identity"]["subtask_id"] == "spectral_period")
    toc = s["temporal_output_contract"]
    assert toc["partial_season_products"] == "NOT_PRODUCED" and "monthly median per pixel" in toc["intermediate_not_persisted"]
    assert s["delivery_status"]["final_delivery"] is False
    assert {c["test_id"]: c["result"] for c in checks}["CP02-RESTRICT"] == "PASS"


def test_validation_reflectance_excludes_physically_invalid_values(env):
    run = _run(env)
    run.execute()
    d = run.final
    # sentetik sahnelerde kırmızı bant (15, 15) kaynak hücresi negatif yansıtım → ızgara (10, 10)
    v4 = json.loads((d / "validation/V4_regime_consistency.json").read_text("utf-8"))
    assert v4["reflectance_support"]["physical_reflectance_interval"] == [0.0, 1.0]
    assert v4["reflectance_support"]["outside_interval_excluded_domain_all_scenes"]["SR_B4"] == 10
    frz = json.loads((d / "validation/V4_target_freeze.json").read_text("utf-8"))
    assert frz["reflectance_outside_physical_interval_excluded_domain"]["SR_B4"] == 3
    rec = next(r for r in run.records if r["product_id"] == SCENES[0][0])
    counts: dict[str, int] = {}
    _, q, _ = run._analyse_for_validation(rec, counts)
    assert np.isnan(q["SR_B4"][10, 10]) and counts["SR_B4"] == 1
    for b in S.SR_BANDS:
        v = q[b][np.isfinite(q[b])]
        assert v.size and (v >= 0.0).all() and (v <= 1.0).all()


def test_cp02_rad_failed_predicate_is_recorded_as_fail(env):
    run = _run(env)
    run.execute()
    checks = {c["test_id"]: c for c in cp02.acceptance_checks(run)}
    assert checks["CP02-RAD"]["result"] == "PASS" and checks["CP02-RAD"]["actual"] is True
    rec = next(r for r in run.records if r["eligible"])
    rec["radiometry"] = {**rec["radiometry"], "SR_B5": {**rec["radiometry"]["SR_B5"], "mult": S.SR_SCALE * 2}}
    checks = {c["test_id"]: c for c in cp02.acceptance_checks(run)}
    assert checks["CP02-RAD"]["result"] == "FAIL" and checks["CP02-RAD"]["actual"] is False


def test_resume_with_changed_scene_selection_is_rejected(env, monkeypatch):
    def boom(self):
        raise cp02.CP02Error("interrupted")
    with monkeypatch.context() as m:
        m.setattr(cp02.CP02Run, "stage_composites", boom)
        first = _run(env, scene_limit=3)
        with pytest.raises(cp02.CP02Error, match="interrupted"):
            first.execute()
    rid = first.run_id
    assert len(list((first.work / "qa_scene").glob("*.tif"))) == 3
    with pytest.raises(cp02.CP02Error) as ei:
        _run(env, scene_limit=2, resume_run_id=rid).execute()
    assert ei.value.code == "resume_scene_selection_changed"
    assert len(list((first.work / "qa_scene").glob("*.tif"))) == 3  # hiçbir şey silinmez
    run = _run(env, scene_limit=3, resume_run_id=rid)
    run.execute()
    man = json.loads((run.final / "manifest.json").read_text("utf-8"))
    assert sum(f["path"].startswith("qa_scene/") for f in man["files"]) == 3


def test_resume_allows_interrupted_write_temporary_of_selected_scene(env, monkeypatch):
    def boom(self):
        raise cp02.CP02Error("interrupted")
    with monkeypatch.context() as m:
        m.setattr(cp02.CP02Run, "stage_composites", boom)
        first = _run(env, scene_limit=3)
        with pytest.raises(cp02.CP02Error, match="interrupted"):
            first.execute()
    rid = first.run_id
    qas = sorted((first.work / "qa_scene").glob("*.tif"))
    assert len(qas) == 3
    # kesintiye uğramış atomik yazımın geçici dosyası (son sahne)
    last = qas[-1]
    tmp = last.with_name(last.name + ".tmp.tif")
    tmp.write_bytes(last.read_bytes())
    # dışlanmış sahnenin geçici dosyası yine reddedilir; hiçbir şey silinmez
    with pytest.raises(cp02.CP02Error) as ei:
        _run(env, scene_limit=2, resume_run_id=rid).execute()
    assert ei.value.code == "resume_scene_selection_changed"
    assert tmp.exists()
    # aynı seçimle devam: geçici dosyalı sahne yeniden üretilir, çalışma tamamlanır
    run = _run(env, scene_limit=3, resume_run_id=rid)
    run.execute()
    assert not tmp.exists()
    man = json.loads((run.final / "manifest.json").read_text("utf-8"))
    assert not any(f["path"].endswith(".tmp.tif") for f in man["files"])
    assert sum(f["path"].startswith("qa_scene/") for f in man["files"]) == 3


def test_resume_regenerates_scene_with_truncated_cache(env, monkeypatch):
    def boom(self):
        raise cp02.CP02Error("interrupted")
    with monkeypatch.context() as m:
        m.setattr(cp02.CP02Run, "stage_composites", boom)
        first = _run(env, scene_limit=3)
        with pytest.raises(cp02.CP02Error, match="interrupted"):
            first.execute()
    rid = first.run_id
    sdir = first.work / "state" / "scenes"
    accs = sorted(sdir.glob("*_acc.npz"))
    assert len(accs) == 3 and not list(sdir.glob("*.tmp"))  # atomik yazım geçici bırakmaz
    # kesintiye uğramış yerinde yazım: metrik JSON duruyor, arşiv yarım
    accs[-1].write_bytes(accs[-1].read_bytes()[:64])
    smp = sorted(sdir.glob("*_sample.npz"))[0]
    smp.write_bytes(smp.read_bytes()[:-16])
    logs: list[str] = []
    run = _run(env, scene_limit=3, resume_run_id=rid)
    run.log = logs.append
    run.execute()
    assert sum("cache unreadable; regenerating" in s for s in logs) == 2
    man = json.loads((run.final / "manifest.json").read_text("utf-8"))
    assert sum(f["path"].startswith("qa_scene/") for f in man["files"]) == 3


def test_record_sha_change_stops_run(env):
    body = dict(env["cfg_body"]); body["method_record"] = {**body["method_record"], "sha256": "f" * 64}
    env["cfg"].write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(cp02.CP02Error, match="sha256_mismatch"):
        _run(env).execute()


def test_exclusion_identity_conflict_fails(env):
    rec_p = env["ar"] / "HEAT/testville/CP02/decisions/rec.json"
    rec = json.loads(rec_p.read_text("utf-8"))
    rec["decisions"]["D2"]["excluded_products"][0]["member_sha256"]["QA_PIXEL"] = "0" * 64
    rec_p.write_text(json.dumps(rec), encoding="utf-8")
    body = dict(env["cfg_body"]); body["method_record"] = {**body["method_record"], "sha256": sha256_file(rec_p)}
    env["cfg"].write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(Exception) as ei:
        _run(env).execute()
    assert getattr(ei.value, "code", "") == "exclusion_identity_conflict"
