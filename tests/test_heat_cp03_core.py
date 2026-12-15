"""CP03 çekirdeği: ana yöntem testleri T03.1–T03.6 ve CP03-METHOD-01 sentetik doğrulamaları (gerçek veri yok)."""

from __future__ import annotations

import itertools
import json
import math
import re
from pathlib import Path

import numpy as np
import pytest

from thermalis.analysis.heat import cp03_temporal as T
from thermalis.analysis.heat import cp03_trend as TR
from thermalis.analysis.heat import cp03_unit as U
from thermalis.analysis.heat import spectral_composite as SC
from thermalis.analysis.heat import st_regime as R

PROTO = R.protocol()
K03 = PROTO["k03"]
ORDER = ["A", "B", "C", "unknown"]


def _obs(entries):
    """entries: [(tarih, rejim), ...] → gözlem kayıtları."""
    return [{"observation_id": f"L8_{d}_{i}", "date": d, "year": int(d[:4]), "month": int(d[5:7]), "regime": r}
            for i, (d, r) in enumerate(entries)]


def _series(values_by_year_month, n=1, regime="A"):
    """{(y, m): [değerler...]} → (yığın, gözlemler); her değer ayrı tarihli tek gözlem."""
    rows, entries = [], []
    for (y, m), vals in sorted(values_by_year_month.items()):
        for k, v in enumerate(vals):
            rows.append(np.full(n, v, dtype=np.float64))
            entries.append((f"{y}-{m:02d}-{k + 1:02d}", regime))
    return np.stack(rows), _obs(entries)


# --- T03.1 – T03.6 (ana yöntem metni, harfiyen) ---------------------------------------------------------------------

def test_t03_1_three_month_median_and_missing_month_not_full_jja():
    st, ob = _series({(2020, 6): [30], (2020, 7): [32], (2020, 8): [40], (2021, 6): [30], (2021, 7): [32]})
    ss = T.annual(T.monthly(st, ob), [2020, 2021])
    assert ss[2020]["value"][0] == 32 and bool(ss[2020]["complete"][0])
    assert np.isnan(ss[2021]["value"][0]) and not ss[2021]["complete"][0] and bool(ss[2021]["partial"][0])


def test_t03_2_four_year_median_equal_years():
    vals = {2022: 30, 2023: 32, 2024: 34, 2025: 36}
    st, ob = _series({(y, m): [v] for y, v in vals.items() for m in (6, 7, 8)})
    defs = {"p": {"years": (2022, 2025), "min_complete_seasons": 4}}
    assert T.periods(st, ob, defs)["p"]["value"][0] == 33


def test_t03_2_year_with_many_scenes_is_not_overweighted():
    # 2022'de 6 sahne/ay (35), diğer yıllarda 1 sahne/ay: yıllar eşit temsil edilir.
    data = {(2022, m): [35] * 6 for m in (6, 7, 8)}
    data.update({(y, m): [v] for y, v in {2023: 30, 2024: 31}.items() for m in (6, 7, 8)})
    st, ob = _series(data)
    r = T.periods(st, ob, {"p": {"years": (2022, 2024), "min_complete_seasons": 3}})["p"]
    assert r["value"][0] == 31


def test_t03_3_slope_per_decade():
    yrs = list(range(2010, 2022))
    series = {m: (yrs, [20 + 0.2 * (y - 2010) + 0.1 * m for y in yrs]) for m in (6, 7, 8)}
    assert TR.seasonal_sen_slope(series, scale=K03["trend"]["scale_factor"])["slope"] == pytest.approx(2.0)


def test_t03_4_anomaly_uses_same_calendar_month_reference():
    data = {(y, m): [20 + m] for y in range(2022, 2027) for m in (6, 7, 8)}
    data[(2027, 7)] = [30]
    st, ob = _series(data)
    defs = T.period_definitions(K03, latest_year=2027)
    per = T.periods(st, ob, defs)
    mm = T.monthly(st, ob)
    ref = T.reference_months(mm, per["fixed_reference"], regime_order=ORDER)
    an = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={})
    assert an[(2027, 7)]["value"][0] == pytest.approx(30 - 27)   # Temmuz referansı (27), Haziran/Ağustos değil
    assert an[(2024, 6)]["value"][0] == pytest.approx(0.0)


def test_t03_5_nodata_never_counts_as_zero():
    st, ob = _series({(2020, 6): [30, np.nan, 34], (2020, 7): [32], (2020, 8): [36]})
    mm = T.monthly(st, ob)
    assert mm[(2020, 6)]["median"][0] == 32 and mm[(2020, 6)]["count"][0] == 2
    u = U.unit_statistics([30.0, np.nan, 40.0, 50.0], [1, 1, 1, 1], min_coverage=0.5)
    assert u["mean"] == pytest.approx(40.0) and u["coverage"] == pytest.approx(0.75)
    assert u["n_valid_cells"] == 3


def test_t03_6_later_year_does_not_change_fixed_reference():
    base = {(y, m): [25 + (y - 2022) * 0.5] for y in range(2022, 2027) for m in (6, 7, 8)}
    st1, ob1 = _series(base)
    st2, ob2 = _series({**base, **{(2027, m): [99] for m in (6, 7, 8)}})
    d1, d2 = T.period_definitions(K03, 2026), T.period_definitions(K03, 2027)
    assert d1["fixed_reference"]["years"] == d2["fixed_reference"]["years"] == (2022, 2026)
    r1 = T.periods(st1, ob1, d1)["fixed_reference"]["value"]
    r2 = T.periods(st2, ob2, d2)["fixed_reference"]["value"]
    assert np.array_equal(r1, r2)
    assert "rolling_reference_2023_2027" in d2 and "rolling_reference_2022_2026" in d1   # hareketli referans ayrı


# --- K03 korunur, düşürülmez ---------------------------------------------------------------------------------------

def test_k03_values_equal_master_methodology_and_never_lowered():
    p = K03["periods"]
    assert (p["fixed_reference"]["years"], p["fixed_reference"]["min_complete_seasons"]) == ([2022, 2026], 4)
    assert p["fixed_reference"]["sensitivity"]["min_complete_seasons"] == 5
    assert (p["historical"]["years"], p["historical"]["min_complete_seasons"]) == ([2013, 2026], 8)
    assert (p["protect_baseline"]["years"], p["protect_baseline"]["min_complete_seasons"]) == ([2015, 2024], 6)
    assert K03["trend"]["min_distinct_years"] == 10 and K03["trend"]["endpoint_window_years"] == 3
    assert K03["trend"]["min_valid_years_per_endpoint_window"] == 1
    assert K03["temporal_p90_min_observations"] == 30 and K03["unit_min_coverage"] == 0.8
    assert K03["automatic_threshold_lowering"] is False


def test_no_code_path_lowers_thresholds():
    src = "".join((Path(T.__file__).parent / f).read_text(encoding="utf-8")
                  for f in ("cp03_temporal.py", "cp03_trend.py", "cp03_unit.py"))
    for pat in (r"min_complete_seasons\"?\]?\s*-\s*\d", r"min_complete_seasons\s*=\s*\d", r"min_coverage\s*\*",
                r"min_observations\s*-\s*\d", r"min_distinct_years\"?\]?\s*\)?\s*-"):
        assert not re.search(pat, src), pat


def test_period_count_gate_exact_at_threshold():
    def run(n_complete):
        data = {(2013 + k, m): [30.0] for k in range(n_complete) for m in (6, 7, 8)}
        st, ob = _series(data)
        return T.periods(st, ob, {"historical": {"years": (2013, 2026), "min_complete_seasons": 8}})["historical"]
    assert run(8)["reason"][0] == T.PERIOD_PUBLISHED
    r7 = run(7)
    assert r7["reason"][0] == T.PERIOD_INSUFFICIENT and np.isnan(r7["value"][0])
    assert r7["support"]["n_complete_seasons"][0] == 7


def test_missing_months_reduce_complete_seasons_and_partial_is_support_only():
    data = {(y, m): [30.0] for y in range(2022, 2027) for m in (6, 7, 8)}
    for y in (2023, 2025):
        data.pop((y, 6))
    st, ob = _series(data)
    r = T.periods(st, ob, {"fixed_reference": {"years": (2022, 2026), "min_complete_seasons": 4}})["fixed_reference"]
    assert r["support"]["n_complete_seasons"][0] == 3 and r["support"]["n_partial_seasons"][0] == 2
    assert r["reason"][0] == T.PERIOD_INSUFFICIENT and np.isnan(r["value"][0])


# --- Gözlem tekilliği, aynı tarih, kalite ayrımı -------------------------------------------------------------------

def test_duplicate_observation_identity_refused():
    ob = _obs([("2020-06-01", "A"), ("2020-06-09", "A")])
    ob[1]["observation_id"] = ob[0]["observation_id"]
    with pytest.raises(T.CP03Error) as e:
        T.collapse_same_date(np.zeros((2, 3)), ob)
    assert e.value.code == "duplicate_observation_identity"


def test_same_date_overlap_is_one_observation():
    ob = _obs([("2020-06-01", "A"), ("2020-06-01", "A"), ("2020-06-17", "A")])
    st = np.array([[30.0, np.nan], [32.0, 40.0], [50.0, 50.0]])
    st2, ob2 = T.collapse_same_date(st, ob)
    assert len(ob2) == 2 and ob2[0]["members"] == sorted([ob[0]["observation_id"], ob[1]["observation_id"]])
    assert st2[0].tolist() == [31.0, 40.0]
    assert T.monthly(st2, ob2)[(2020, 6)]["count"].tolist() == [2, 2]


def test_same_date_regime_conflict_refused():
    with pytest.raises(T.CP03Error):
        T.collapse_same_date(np.zeros((2, 1)), _obs([("2020-06-01", "A"), ("2020-06-01", "B")]))


def test_quality_levels_are_separate_products():
    lst = np.array([[30.0, 31.0, np.nan], [32.0, 33.0, 34.0]])
    q1 = T.quality_stack(lst, np.array([[False, True, False], [False, False, True]]))
    assert np.isnan(q1[0, 1]) and np.isnan(q1[1, 2]) and lst[0, 1] == 31.0   # Q0 değişmez
    assert np.isnan(q1[0, 2])                                                 # Q0 NoData korunur
    with pytest.raises(T.CP03Error):
        T.quality_stack(lst, np.zeros((1, 3), dtype=bool))


# --- Rejim etiketi ve rejimler arası alıkoyma ---------------------------------------------------------------------

def test_st_regime_alias_exact_and_unknown():
    assert R.label({"algorithm_surface_temperature": "st_1.3.0", "mtl_data_source_reanalysis": "GEOS-5FP-IT"})["regime"] == "A"
    assert R.label({"algorithm_surface_temperature": " st_1.5.0 ", "mtl_data_source_reanalysis": "GEOS-5 IT"})["regime"] == "C"
    assert R.label({"algorithm_surface_temperature": "st_1.5.0", "mtl_data_source_reanalysis": "GEOS5 IT"})["regime"] == "unknown"
    assert R.label({"algorithm_surface_temperature": "st_1.5.0"})["reason"] == "field_missing"
    assert R.label({"algorithm_surface_temperature": "ST_1.5.0", "mtl_data_source_reanalysis": "GEOS-5 IT"})["regime"] == "unknown"


def test_cross_regime_anomaly_withheld_unless_homogeneity_pass():
    data, regs = {}, {}
    rows, entries = [], []
    for y in range(2022, 2028):
        for m in (6, 7, 8):
            rg = "B" if y == 2023 else ("C" if y >= 2024 else "A")
            rows.append(np.full(1, 25.0 + y - 2022))
            entries.append((f"{y}-{m:02d}-05", rg))
    st, ob = np.stack(rows), _obs(entries)
    per = T.periods(st, ob, T.period_definitions(K03, 2027))
    mm = T.monthly(st, ob)
    ref = T.reference_months(mm, per["fixed_reference"], regime_order=ORDER)
    an = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={})
    assert an[(2027, 7)]["reason"][0] == T.ANOM_CROSS_REGIME_WITHHELD and np.isnan(an[(2027, 7)]["value"][0])
    ok = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={"A-B": "PASS", "A-C": "PASS", "B-C": "PASS"})
    assert ok[(2027, 7)]["reason"][0] == T.ANOM_PUBLISHED
    part = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={"A-B": "PASS", "B-C": "PASS"})
    assert part[(2027, 7)]["reason"][0] == T.ANOM_CROSS_REGIME_WITHHELD


def test_unknown_regime_never_permitted_in_mix():
    bits = np.array([0b1001, 0b0001], dtype=np.uint32)   # A+unknown, A
    ok = T.regime_set_permitted(bits, ORDER, {"A-unknown": "PASS"})
    assert ok.tolist() == [False, True]


def test_anomaly_without_reference_support():
    data = {(y, m): [30.0] for y in (2022, 2023, 2027) for m in (6, 7, 8)}
    st, ob = _series(data)
    per = T.periods(st, ob, T.period_definitions(K03, 2027))
    mm = T.monthly(st, ob)
    ref = T.reference_months(mm, per["fixed_reference"], regime_order=ORDER)
    an = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={})
    assert an[(2027, 6)]["reason"][0] == T.ANOM_NO_REFERENCE


# --- Eğilim kapısı ------------------------------------------------------------------------------------------------

def _trend_inputs(years, regime="A", n=1):
    st, ob = _series({(y, m): [30.0 + 0.1 * (y - 2013)] for y in years for m in (6, 7, 8)}, n=n, regime=regime)
    mm = T.monthly(st, ob)
    return mm, T.annual(mm, sorted({y for y in years}))


def test_trend_gate_requires_ten_complete_years_and_endpoint_support():
    span = (2013, 2026)
    mm, ss = _trend_inputs([2013, 2014, 2015, 2016, 2017, 2018, 2019, 2024, 2025, 2026])
    g = T.trend_gate(ss, mm, span=span, trend=K03["trend"], regime_order=ORDER, homogeneity={})
    assert bool(g["eligible"][0]) and g["n_complete_years"][0] == 10
    mm, ss = _trend_inputs([2013, 2014, 2015, 2016, 2017, 2018, 2019, 2020, 2021])
    assert T.trend_gate(ss, mm, span=span, trend=K03["trend"], regime_order=ORDER, homogeneity={})["reason"][0] == T.TREND_TOO_FEW_YEARS
    mm, ss = _trend_inputs(list(range(2013, 2024)))   # son 3 yıl (2024–26) boş
    assert T.trend_gate(ss, mm, span=span, trend=K03["trend"], regime_order=ORDER, homogeneity={})["reason"][0] == T.TREND_ENDPOINT_SUPPORT


def test_trend_gate_homogeneity_required_across_regimes():
    rows, entries = [], []
    for y in list(range(2013, 2020)) + [2024, 2025, 2026]:
        for m in (6, 7, 8):
            rows.append(np.full(1, 30.0))
            entries.append((f"{y}-{m:02d}-05", "A" if y < 2023 else "C"))
    st, ob = np.stack(rows), _obs(entries)
    mm = T.monthly(st, ob)
    ss = T.annual(mm, sorted({o["year"] for o in ob}))
    g = T.trend_gate(ss, mm, span=(2013, 2026), trend=K03["trend"], regime_order=ORDER, homogeneity={})
    assert g["reason"][0] == T.TREND_HOMOGENEITY_NOT_DEMONSTRATED
    g2 = T.trend_gate(ss, mm, span=(2013, 2026), trend=K03["trend"], regime_order=ORDER, homogeneity={"A-C": "PASS"})
    assert bool(g2["eligible"][0])


# --- Mevsimsel Sen / MK ---------------------------------------------------------------------------------------------

def _brute_s(x):
    return sum(int(np.sign(x[j] - x[i])) for i in range(len(x)) for j in range(i + 1, len(x)))


def test_mk_with_ties_matches_independent_computation():
    x = [3.0, 1.0, 3.0, 2.0, 5.0, 5.0, 5.0, 4.0]
    s, var, n = TR.mk_season(x)
    assert s == _brute_s(x)
    # bağlar: {3:2, 5:3}
    expect = (8 * 7 * 21 - (2 * 1 * 9 + 3 * 2 * 11)) / 18
    assert var == pytest.approx(expect)


def test_seasonal_mk_exact_permutation_p_value_close():
    # Bağımsız referans: tam permütasyon dağılımı (küçük n) ile normal yaklaşım arasındaki fark sınırlı.
    x = [1.0, 3.0, 2.0, 5.0, 4.0, 6.0, 7.0]
    s_obs = _brute_s(x)
    perms = [_brute_s(p) for p in itertools.permutations(x)]
    p_exact = sum(abs(s) >= abs(s_obs) for s in perms) / len(perms)
    r = TR.seasonal_mann_kendall({6: (list(range(7)), x)})
    assert r["S"] == s_obs
    assert abs(r["p_independent"] - p_exact) < 0.02


def test_seasonal_mk_dependence_correction_for_identical_seasons():
    yrs = list(range(2010, 2022))
    rng = np.random.default_rng(7)
    x = (np.arange(12) * 0.1 + rng.normal(0, 0.5, 12)).tolist()
    r = TR.seasonal_mann_kendall({6: (yrs, x), 7: (yrs, x)})
    _, v, _ = TR.mk_season(x)
    assert r["var_independent"] == pytest.approx(2 * v)
    assert r["var_dependence_corrected"] == pytest.approx(4 * v)     # tam bağımlı: Var(2S) = 4Var(S)
    assert r["p_dependence_corrected"] >= r["p_independent"]


def test_seasonal_mk_missing_values_and_duplicate_year_refused():
    r = TR.seasonal_mann_kendall({6: ([2010, 2011, 2012, 2013], [1, np.nan, 3, 4]), 7: ([2010, 2012, 2013], [2, 1, 5])})
    assert r["n"] == 6 and math.isfinite(r["var_dependence_corrected"])
    with pytest.raises(ValueError):
        TR.seasonal_sen_slope({6: ([2010, 2010], [1.0, 2.0])})


def test_sen_slope_robust_to_outlier_and_ties():
    yrs = list(range(2010, 2020))
    v = [20 + 0.3 * (y - 2010) for y in yrs]
    v[4] = 99.0
    assert TR.seasonal_sen_slope({7: (yrs, v)})["slope"] == pytest.approx(0.3)
    assert TR.seasonal_sen_slope({7: (yrs, [5.0] * 10)})["slope"] == 0.0


def test_bh_qvalues_monotone_and_reference():
    p = [0.01, 0.04, 0.03, 0.2, np.nan]
    q = TR.bh_qvalues(p)
    assert np.isnan(q[4])
    assert q[:4].tolist() == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.2], rel=1e-4)
    order = np.argsort(p[:4])
    assert np.all(np.diff(q[:4][order]) >= -1e-12)


# --- P90, birim, örnekleme değişkenliği ----------------------------------------------------------------------------

def test_temporal_p90_requires_thirty_observations():
    data = {(2013 + k // 3, 6 + k % 3): [20.0 + k] for k in range(29)}
    st, ob = _series(data)
    r = T.temporal_p90(st, ob, years=(2013, 2026), min_observations=K03["temporal_p90_min_observations"])
    assert np.isnan(r["value"][0]) and r["n_obs"][0] == 29
    data[(2026, 8)] = [50.0]
    st, ob = _series(data)
    r = T.temporal_p90(st, ob, years=(2013, 2026), min_observations=30)
    vals = [20.0 + k for k in range(29)] + [50.0]
    assert r["value"][0] == pytest.approx(np.percentile(vals, 90), rel=1e-6)


def test_unit_coverage_gate_and_weighted_p90():
    u = U.unit_statistics([1.0, 2.0, np.nan], [10.0, 10.0, 10.0], min_coverage=0.8)
    assert u["status"] == U.INSUFFICIENT_EVIDENCE and u["mean"] is None
    u = U.unit_statistics([1.0, 2.0, 3.0, np.nan], [10.0, 10.0, 70.0, 10.0], min_coverage=0.8)
    assert u["status"] == U.COMPUTED and u["coverage"] == pytest.approx(0.9)
    assert u["spatial_p90"] == 3.0 and u["median"] == 3.0
    assert u["mean"] == pytest.approx((10 + 20 + 210) / 90)
    assert U.unit_statistics([1.0], [0.0], min_coverage=0.8)["status"] == U.NO_OVERLAP


def test_interannual_spread_is_sampling_variability():
    st, ob = _series({(y, m): [v] for y, v in {2022: 30, 2023: 32, 2024: 34, 2025: 36}.items() for m in (6, 7, 8)})
    ss = T.annual(T.monthly(st, ob), [2022, 2023, 2024, 2025])
    assert T.interannual_spread(ss, (2022, 2025))[0] == pytest.approx(np.percentile([30, 32, 34, 36], 75)
                                                                      - np.percentile([30, 32, 34, 36], 25))


# --- CP02 yeniden kullanımı bit düzeyinde aynı; belirlenimcilik ---------------------------------------------------

def test_reuse_is_bit_identical_with_cp02_aggregation_and_deterministic():
    rng = np.random.default_rng(3)
    entries = [(f"{y}-{m:02d}-{d:02d}", "ABC"[(y - 2013) // 5 % 3]) for y in range(2013, 2027) for m in (6, 7, 8)
               for d in (3, 19) if rng.random() > 0.3]
    ob = _obs(entries)
    st = rng.normal(35, 4, size=(len(ob), 50))
    st[rng.random(st.shape) < 0.2] = np.nan
    defs = T.period_definitions(K03, 2026)
    a = T.periods(st, ob, defs)
    for pid, p in defs.items():
        ref = SC.period_composite(st, ob, years=p["years"], min_complete_seasons=p["min_complete_seasons"])
        assert np.array_equal(a[pid]["value"], ref["value"], equal_nan=True)
    perm = rng.permutation(len(ob))
    b = T.periods(st[perm], [ob[i] for i in perm], defs)
    for pid in defs:
        assert np.array_equal(a[pid]["value"], b[pid]["value"], equal_nan=True)


def test_cp03d_stays_open_pending_cp06():
    assert PROTO["decisions"]["OD-C7"]["status"] == "DECIDED_CONDITIONAL"
    assert "CP06" in PROTO["decisions"]["OD-C7"]["value"]
    meth = json.loads((Path(T.__file__).parent / "resources" / "methodology.json").read_text(encoding="utf-8"))
    node = next(n for n in meth["nodes"] if n["id"] == "CP03.D_representativeness")
    assert ["node", "CP06.events", "mandatory"] in node["inputs"]


# --- Girdi kapıları (kapalı başarısızlık) ve isteğe bağlı gerçek veri pilotu --------------------------------------

def test_inputs_refused_without_accepted_cp01(tmp_path):
    from thermalis.analysis.heat import cp03
    with pytest.raises(cp03.CP03InputError) as e:
        cp03.resolve_inputs(tmp_path, "istanbul")
    assert e.value.code == "upstream_not_accepted"


@pytest.mark.skipif(not __import__("os").environ.get("THERMALIS_CP03_PILOT_ROOT"),
                    reason="opt-in local pilot (needs the private analysis root); never in CI")
def test_opt_in_pilot_two_tiles_reads_only():
    import os
    from thermalis.analysis.heat import cp03
    root = Path(os.environ["THERMALIS_CP03_PILOT_ROOT"])
    before = sorted(p.as_posix() for p in (root / "HEAT").rglob("*") if p.is_file())
    out = cp03.pilot(root, "istanbul", max_tiles=2)
    assert out["scenes"] > 0 and out["tiles_processed"] == 2
    assert sorted(p.as_posix() for p in (root / "HEAT").rglob("*") if p.is_file()) == before

# --- R1 düzeltmeleri: F01 bilinmeyen rejim, F02 pencere okuyucu, F03 tahmin büyüklüğü tanıları -------------------

def _bit(*regs):
    return np.uint32(sum(1 << ORDER.index(r) for r in regs))


def test_f01_unknown_only_unknown_plus_known_and_no_regime_are_rejected():
    bits = np.array([_bit("unknown"), _bit("A", "unknown"), 0, _bit("A"), _bit("A", "C")], dtype=np.uint32)
    full_pass = {"A-B": "PASS", "A-C": "PASS", "B-C": "PASS", "A-unknown": "PASS", "unknown": "PASS"}
    assert T.regime_set_permitted(bits, ORDER, {}).tolist() == [False, False, False, True, False]
    assert T.regime_set_permitted(bits, ORDER, full_pass).tolist() == [False, False, False, True, True]


def test_f01_unknown_only_series_withholds_anomaly_and_trend():
    st, ob = _series({(y, m): [30.0 + 0.1 * y] for y in range(2013, 2028) for m in (6, 7, 8)}, regime="unknown")
    mm = T.monthly(st, ob)
    per = T.periods(st, ob, T.period_definitions(K03, 2027))
    assert per["fixed_reference"]["reason"][0] == T.PERIOD_PUBLISHED   # betimsel dönem değeri ayrı kalır
    ref = T.reference_months(mm, per["fixed_reference"], regime_order=ORDER)
    an = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={"unknown": "PASS"})
    assert an[(2027, 7)]["reason"][0] == T.ANOM_CROSS_REGIME_WITHHELD and np.isnan(an[(2027, 7)]["value"][0])
    ss = T.annual(mm, range(2013, 2028))
    g = T.trend_gate(ss, mm, span=(2013, 2026), trend=K03["trend"], regime_order=ORDER, homogeneity={})
    assert g["reason"][0] == T.TREND_HOMOGENEITY_NOT_DEMONSTRATED and not g["eligible"][0]


def test_f01_regime_order_must_contain_unknown():
    with pytest.raises(T.CP03Error):
        T.regime_set_permitted(np.array([1], dtype=np.uint32), ["A", "B"], {})


def _tif(path, arr, *, nodata=None, mask=None):
    from osgeo import gdal
    gdal.UseExceptions()
    dt = {np.dtype("float32"): gdal.GDT_Float32, np.dtype("uint8"): gdal.GDT_Byte}[arr.dtype]
    ds = gdal.GetDriverByName("GTiff").Create(str(path), arr.shape[1], arr.shape[0], 1, dt)
    ds.SetGeoTransform((0, 30, 0, 0, 0, -30))
    b = ds.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(float(nodata))
    b.WriteArray(arr)
    if mask is not None:
        gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
        ds.CreateMaskBand(gdal.GMF_PER_DATASET)
        b.GetMaskBand().WriteArray(np.where(mask, 255, 0).astype(np.uint8))
    ds.FlushCache()
    ds = None


def _accepted_semantics(path):
    """Kabul edilmiş okuyucunun geçerlilik kuralının bağımsız kopyası (tam raster)."""
    from osgeo import gdal
    gdal.UseExceptions()
    ds = gdal.Open(str(path))
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray()
    inv = np.zeros(a.shape, bool)
    if not b.GetMaskFlags() & gdal.GMF_ALL_VALID:
        inv |= b.GetMaskBand().ReadAsArray() == 0
    nd = b.GetNoDataValue()
    if nd is not None:
        inv |= a == nd
    if np.issubdtype(a.dtype, np.floating):
        inv |= np.isnan(a)
    return a, ~inv


def test_f02_window_reader_matches_accepted_semantics_on_real_geotiffs(tmp_path):
    from thermalis.analysis.heat import cp03
    a = np.arange(48, dtype=np.float32).reshape(6, 8) + 20
    a[0, 1] = np.nan
    a[3, 3] = -9999.0
    m = np.ones(a.shape, bool)
    m[2, 5] = False   # sonlu ama maskeli değer
    m[5, 0] = False
    cases = {"masked_nan": dict(nodata=float("nan"), mask=m), "nodata_value": dict(nodata=-9999.0, mask=None),
             "mask_and_nodata": dict(nodata=-9999.0, mask=m), "plain": dict(nodata=None, mask=None)}
    for name, kw in cases.items():
        p = tmp_path / f"{name}.tif"
        _tif(p, a, **kw)
        ref_vals, ref_valid = _accepted_semantics(p)
        for r0, h in ((0, 4), (4, 2)):
            vals, valid = cp03.read_valid_window(p, r0, h, 8)
            assert np.array_equal(valid, ref_valid[r0:r0 + h].reshape(-1)), name
            assert np.array_equal(vals[valid], ref_vals[r0:r0 + h].reshape(-1)[valid]), name
            assert cp03.tile_digest(vals, valid) == cp03.tile_digest(ref_vals[r0:r0 + h].reshape(-1),
                                                                      ref_valid[r0:r0 + h].reshape(-1))
    _, valid = cp03.read_valid_window(tmp_path / "masked_nan.tif", 0, 6, 8)
    assert not valid[2 * 8 + 5] and np.isfinite(a[2, 5])          # maskeli sonlu değer geçersiz
    _, valid = cp03.read_valid_window(tmp_path / "plain.tif", 0, 6, 8)
    assert valid[3 * 8 + 3] and not valid[1]                       # NoData tanımsızsa -9999 geçerli; NaN geçersiz


def test_f02_lst_window_applies_gate_and_digest_detects_disagreement(tmp_path):
    from thermalis.analysis.heat import cp03
    a = np.full((4, 5), 30.0, dtype=np.float32)
    m = np.ones(a.shape, bool)
    m[1, 1] = False
    p = tmp_path / "lst.tif"
    _tif(p, a, nodata=float("nan"), mask=m)
    vals, dg, own = cp03._lst_window(p, 0, 4, 5, [(2, 3)])
    assert np.isnan(vals[1 * 5 + 1]) and np.isnan(vals[2 * 5 + 3]) and own[2 * 5 + 3] and not own[1 * 5 + 1]
    acc_valid = m.copy(); acc_valid[2, 3] = False
    assert dg == cp03.tile_digest(a.reshape(-1), acc_valid.reshape(-1))
    acc_valid[0, 0] = False                                          # okuyucular ayrışırsa özet farklı → ret
    assert dg != cp03.tile_digest(a.reshape(-1), acc_valid.reshape(-1))
    raw_unmasked = a.reshape(-1)                                     # ham ReadAsArray maskeyi görmez
    assert cp03.tile_digest(raw_unmasked, np.isfinite(raw_unmasked)) != dg


def test_f02_exclusion_window_fails_closed_on_nodata_for_q0_valid_cell(tmp_path):
    from thermalis.analysis.heat import cp03
    e = np.array([[0, 1, 255], [1, 0, 0]], dtype=np.uint8)
    p = tmp_path / "q1.tif"
    _tif(p, e, nodata=255)
    ok = cp03._exclusion_window(p, 0, 2, 3, np.array([True, True, False, True, True, False]))
    assert ok.tolist() == [False, True, False, True, False, False]
    with pytest.raises(cp03.CP03InputError):
        cp03._exclusion_window(p, 0, 2, 3, np.array([True, True, True, True, True, True]))


def test_f03_p90_reports_year_support_and_date_weighting():
    data = {(2013, 6): [20.0] * 1, (2014, 7): [21.0] * 1}
    data[(2022, 6)] = [40.0 + k for k in range(28)]
    st, ob = _series(data)
    r = T.temporal_p90(st, ob, years=(2013, 2026), min_observations=30)
    assert r["n_obs"][0] == 30 and r["n_years"][0] == 3
    assert r["max_year_share"][0] == pytest.approx(28 / 30)
    assert "not year-balanced" in r["estimand"]


def test_f03_reference_month_reports_contributing_years_and_no_month_threshold():
    data = {(y, m): [30.0] for y in range(2022, 2027) for m in (6, 7, 8)}
    data.pop((2023, 7))
    st, ob = _series(data)
    per = T.periods(st, ob, T.period_definitions(K03, 2026))
    ref = T.reference_months(T.monthly(st, ob), per["fixed_reference"], regime_order=ORDER)
    assert ref[7]["n_years"][0] == 4 and ref[6]["n_years"][0] == 5 and np.isfinite(ref[7]["value"][0])
    assert all(PROTO["decisions"][k]["final_authorization"] is None for k in ("OD-C9", "OD-C10"))

# --- R1 ek bulgular: G1 muhasebesi kayıtlardan; gerçek girdi sınırında türdeşlik geçersiz kılma yok --------------

def _accepted_like(path, listed):
    """Kabul edilmiş okuyucunun çıktısının bağımsız kopyası: yerel geçersizlik ∪ listelenen kapı hücreleri."""
    a, valid = _accepted_semantics(path)
    m = ~valid
    for r, c in listed:
        m[r, c] = True
    return np.ma.MaskedArray(a, mask=m)


def test_g1_counts_come_from_listed_records_not_masks(tmp_path):
    from thermalis.analysis.heat import cp03
    acct = []
    for k in range(15):
        a = np.array([[30.0, -9999.0, 31.0, 32.0]], dtype=np.float32)   # sonlu NoData + ayrı sonlu maskeli değer
        m = np.array([[True, True, False, True]])
        p = tmp_path / f"s{k}.tif"
        _tif(p, a, nodata=-9999.0, mask=m)
        listed = np.array([[0, 3]]) if k == 7 else np.zeros((0, 2), dtype=np.int64)
        pre = cp03.scene_preflight(_accepted_like(p, listed), p, listed, 128)
        acct.append(pre["gate"])
    assert sum(g["listed"] for g in acct) == 1 and sum(1 for g in acct if g["listed"]) == 1
    assert sum(g["newly_excluded_valid"] for g in acct) == 1 and sum(g["listed_on_native_invalid"] for g in acct) == 0


def test_g1_listed_cell_overlapping_native_invalidity_is_distinct(tmp_path):
    from thermalis.analysis.heat import cp03
    a = np.array([[30.0, np.nan, 31.0, -9999.0, 33.0]], dtype=np.float32)
    m = np.array([[True, True, False, True, True]])
    p = tmp_path / "s.tif"
    _tif(p, a, nodata=-9999.0, mask=m)
    listed = np.array([[0, 1], [0, 2], [0, 3], [0, 4]])          # NaN, maskeli, NoData, geçerli
    g = cp03.scene_preflight(_accepted_like(p, listed), p, listed, 128)["gate"]
    assert g == {"listed": 4, "listed_on_native_invalid": 3, "newly_excluded_valid": 1, "native_valid": 2}


def test_g1_unexplained_accepted_mask_fails_closed(tmp_path):
    from thermalis.analysis.heat import cp03
    a = np.array([[30.0, 31.0, 32.0]], dtype=np.float32)
    p = tmp_path / "s.tif"
    _tif(p, a, nodata=float("nan"))
    acc = np.ma.MaskedArray(a, mask=np.array([[False, True, False]]))   # kayıtta olmayan dışlama
    with pytest.raises(cp03.CP03InputError) as e:
        cp03.scene_preflight(acc, p, np.zeros((0, 2), dtype=np.int64), 128)
    assert e.value.code == "accepted_mask_not_native_plus_listed_gate"
    with pytest.raises(cp03.CP03InputError):
        cp03.scene_preflight(np.ma.MaskedArray(a, mask=np.zeros(a.shape, bool)), p, np.array([[0, 9]]), 128)


def test_pilot_entry_point_refuses_homogeneity_override_before_reading(tmp_path):
    from thermalis.analysis.heat import cp03
    with pytest.raises(cp03.CP03InputError) as e:
        cp03.pilot(tmp_path, "istanbul", homogeneity={"A-B": "PASS", "A-C": "PASS", "B-C": "PASS"})
    assert e.value.code == "homogeneity_override_not_authorized"


def _synthetic_inputs(tmp_path, gate=None):
    """14 tam JJA yılı (2013–2026), rejim A ≤2022, B 2023, C ≥2024; 1×4 ızgara; isteğe bağlı kapı hücreleri."""
    from types import SimpleNamespace
    from thermalis.analysis.heat import cp03
    gate = gate or {}
    obs, lst, q1, q2, dig, vc, acct, gc = [], {}, {}, {}, {}, {}, {}, {}
    for y in range(2013, 2027):
        for mth in (6, 7, 8):
            pid = f"P{y}{mth:02d}"
            reg = "A" if y <= 2022 else ("B" if y == 2023 else "C")
            a = np.array([[30.0 + 0.3 * (y - 2013), 31.0, 32.0 + 0.1 * mth, 33.0]], dtype=np.float32)
            p = tmp_path / f"{pid}.tif"
            _tif(p, a, nodata=float("nan"))
            e = tmp_path / f"{pid}_x.tif"
            _tif(e, np.zeros((1, 4), dtype=np.uint8), nodata=255)
            listed = np.array(gate.get(pid, []), dtype=np.int64).reshape(-1, 2)
            pre = cp03.scene_preflight(_accepted_like(p, listed), p, listed, 128)
            obs.append({"product_id": pid, "observation_id": f"L8|{pid}", "date": f"{y}-{mth:02d}-10", "year": y,
                        "month": mth, "regime": reg, "spacecraft": "LANDSAT_8", "aux_period_by_date": "X",
                        "fields": {}, "issues": []})
            lst[pid], q1[pid], q2[pid] = p, e, e
            dig[pid], vc[pid], acct[pid], gc[pid] = pre["digests"], pre["accepted_valid"], pre["gate"], listed
    grid = SimpleNamespace(width=4, height=1, grid_id="grid:test", cell_width=30.0, cell_height=-30.0)
    return {"obs": obs, "lst": lst, "q1": q1, "q2": q2, "gate_cells": gc, "domain": np.ones((1, 4), bool), "grid": grid,
            "digests": dig, "valid_counts": vc, "gate_accounting": acct, "tile_rows": 128,
            "regime_counts": {"A": 30, "B": 3, "C": 9}, "unknown_regime_products": [], "identities": {}}


def test_run_pilot_withholds_cross_regime_anomaly_and_trend_without_verified_evidence(tmp_path):
    from thermalis.analysis.heat import cp03
    out = cp03.run_pilot(_synthetic_inputs(tmp_path))
    a = out["accumulators"]
    anom = np.array(list(a["anomaly_reason_counts_Q0"].values())).sum(axis=0)
    assert anom[T.ANOM_PUBLISHED] == 0 and anom[T.ANOM_CROSS_REGIME_WITHHELD] > 0
    tr = a["trend_gate_reason_counts_Q0"]
    assert tr[T.TREND_ELIGIBLE] == 0 and tr[T.TREND_HOMOGENEITY_NOT_DEMONSTRATED] == 4
    assert out["homogeneity_evidence"] == {}
    # pozitif kontrol yalnız saf sentetik hesapta: aynı veride çift PASS uygunluğu açar (sınırın işe yaradığının kanıtı)
    import inspect
    assert "homogeneity" not in inspect.signature(cp03.run_pilot).parameters


def test_run_pilot_g1_accounting_with_native_overlap(tmp_path):
    from thermalis.analysis.heat import cp03
    gate = {"P201306": [[0, 1]], "P201507": [[0, 2]], "P202608": [[0, 3]]}
    inp = _synthetic_inputs(tmp_path, gate)
    # bir kapı hücresini yerel olarak geçersiz yap (NaN) ve ön uçuşu yeniden kur
    p = inp["lst"]["P201507"]
    a = np.array([[30.6, 31.0, np.nan, 33.0]], dtype=np.float32)
    _tif(p, a, nodata=float("nan"))
    listed = np.array([[0, 2]])
    pre = cp03.scene_preflight(_accepted_like(p, listed), p, listed, 128)
    inp["digests"]["P201507"], inp["gate_accounting"]["P201507"] = pre["digests"], pre["gate"]
    inp["valid_counts"]["P201507"] = pre["accepted_valid"]
    out = cp03.run_pilot(inp)
    g = out["cp01_g1"]
    assert (g["listed_cells"], g["scenes_with_listed_cells"]) == (3, 3)
    assert (g["listed_on_native_invalid"], g["newly_excluded_valid_cells"]) == (1, 2)
    assert out["reader_verification"]["tile_digest_matches"] == 42

# --- R2 kararı: tanımsız rejim bitleri; OD-C9/OD-C10 kayıtlı sahip kararı yok (yetki çıkarılmaz) ------------------

def test_undefined_regime_bits_rejected_even_with_pass_records():
    full_pass = {"A-B": "PASS", "A-C": "PASS", "B-C": "PASS"}
    undefined = np.uint32(1 << len(ORDER))                       # order dışında bit
    bits = np.array([_bit("A") | undefined, undefined, np.uint32(1 << 31), _bit("A")], dtype=np.uint32)
    assert T.regime_set_permitted(bits, ORDER, full_pass).tolist() == [False, False, False, True]
    with pytest.raises(T.CP03Error):
        T.regime_set_permitted(bits, ["A", "A", "unknown"], {})


def test_od_c9_c10_conditional_method_response_is_not_final_authorization():
    for k, blocked in (("OD-C9", "anomaly publication"), ("OD-C10", "temporal P90 publication")):
        d = PROTO["decisions"][k]
        # durum 1: kayıtlı koşullu yöntem yanıtı var
        assert d["status"] == "CONDITIONAL_PENDING_FINAL_REVIEW"
        r = d["conditional_method_response"]
        assert r["state"] == "CONDITIONAL_OWNER_AGREEMENT" and r["source"].startswith("Owner response, CP03 OD-C9/C10, 2026-12-14")
        assert "7714270909" in r["source"] and "not a final" in r["condition"] and "independent final review" in r["condition"]
        assert "F03" not in r["source"]
        # durum 2: nihai yetki yok, yayın engeli korunur
        assert d["final_authorization"] is None and blocked in d["blocks"]
    assert PROTO["decisions"]["OD-C7"]["status"] == "DECIDED_CONDITIONAL" and "CP06" in PROTO["decisions"]["OD-C7"]["value"]


def test_wide_integer_regime_bits_validated_before_narrowing():
    a, ab = _bit("A"), _bit("A", "B")
    ctl = {"A-B": "PASS"}
    cases = np.array([(1 << 32) | int(a), (1 << 63) | int(a), 0, int(_bit("unknown")), int(a), int(ab)], dtype=np.uint64)
    assert T.regime_set_permitted(cases, ORDER, ctl).tolist() == [False, False, False, False, True, True]
    signed = np.array([-1, int(a), (1 << 40) | int(a)], dtype=np.int64)
    assert T.regime_set_permitted(signed, ORDER, {}).tolist() == [False, True, False]
    for bad in (np.array([1.0]), np.array([True]), np.array([1], dtype=object)):
        with pytest.raises(T.CP03Error):
            T.regime_set_permitted(bad, ORDER, {})


def test_malformed_reference_bits_never_yield_eligible_anomaly():
    mm = {(2022, 6): {"median": np.array([30.0, 30.0]), "regime_counts": {"A": np.array([1, 1])}}}
    ref = {6: {"value": np.array([25.0, 25.0]),
               "regime_bits": np.array([(1 << 32) | 1, (1 << 63) | 1], dtype=np.uint64)}}
    row = T.anomalies(mm, ref, regime_order=ORDER, homogeneity={"A-B": "PASS", "A-C": "PASS", "B-C": "PASS"})[(2022, 6)]
    assert not np.isfinite(row["value"]).any() and (row["reason"] == T.ANOM_CROSS_REGIME_WITHHELD).all()
    ok = {6: {"value": np.array([25.0, 25.0]), "regime_bits": np.array([1, 1], dtype=np.uint64)}}
    good = T.anomalies(mm, ok, regime_order=ORDER, homogeneity={})[(2022, 6)]
    assert good["value"].tolist() == [5.0, 5.0]