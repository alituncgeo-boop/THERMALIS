"""CP02 tamamlama: kabul edilmiş yürütmenin sahne rasterlerinden aylık / yıllık ürünler (sentetik yürütme; gerçek veri yok).

Denetlenen: yöntem eşdeğerliği (aynı toplama fonksiyonları, kabul edilmiş dönem ürünlerinin bit düzeyinde yeniden
üretimi), destek katmanları, düşük destek ve kısmi sezon tanımları, kaynak bütünlüğü (manifest ve üye SHA), yalnız-oluştur
ve idempotentlik, makinece okunur kısıtlar ve kapalı başarısız karşılaştırma kararı.
"""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest
from osgeo import gdal

pytest.importorskip("pyarrow")

from test_heat_cp02 import EXCLUDED, SCENES, _run, env  # noqa: E402,F401  (aynı dizindeki test modülü ve fikstürü)

from thermalis.analysis.heat import cp02_temporal as T  # noqa: E402
from thermalis.analysis.heat import spectral_composite as SC  # noqa: E402
from thermalis.analysis.heat import spectral_l2 as S  # noqa: E402
from thermalis.analysis.heat.contracts import sha256_file  # noqa: E402


@pytest.fixture()
def accepted(env):
    run = _run(env)
    run.execute()
    return env, run.final, sha256_file(run.final / "manifest.json")


def _band(p, i=1):
    ds = gdal.Open(str(p)); a = ds.GetRasterBand(i).ReadAsArray(); ds = None
    return a


def _layer(p, names, name):
    return _band(p, names.index(name) + 1)


def _stack(d, idx):
    sm = json.loads((d / "evidence/scene_metrics.json").read_text("utf-8"))["scenes"]
    obs = [{"product_id": s["product_id"], "year": s["year"], "month": s["month"], "regime": s["regime"]} for s in sm]
    st = np.stack([_band(d / f"spectral_scene/{o['product_id']}_{idx}.tif").reshape(-1) for o in obs])
    return st, obs


def test_monthly_and_annual_products_use_accepted_aggregation(accepted):
    env, d, sha = accepted
    out = env["tmp"] / "ext"
    rec = T.derive(d, sha, out, tile_rows=4)
    ext = out / d.name / rec["extension_id"]
    assert rec["verification"]["accepted_period_products_reproduced"] is True
    assert set(rec["verification"]["mismatched_cells"].values()) == {0}
    g = env["grid"]
    for idx in S.INDEX_IDS:
        st, obs = _stack(d, idx)
        mm = SC.month_medians(st, obs)
        ss = SC.seasons(mm, sorted({o["year"] for o in obs}))
        for (y, m) in sorted({(o["year"], o["month"]) for o in obs}):
            got = _band(ext / f"monthly/{y}_{m:02d}_{idx}.tif").reshape(-1)
            assert np.array_equal(got, mm[(y, m)]["median"].astype(np.float32), equal_nan=True)
            sp = ext / f"monthly/support/{y}_{m:02d}_{idx}_support.tif"
            n = _layer(sp, T.MONTH_LAYERS, "n_obs").reshape(-1)
            assert np.array_equal(n, mm[(y, m)]["count"])
            assert np.array_equal(_layer(sp, T.MONTH_LAYERS, "low_support").reshape(-1), (n == 1).astype(np.uint16))
            regs = sum(_layer(sp, T.MONTH_LAYERS, f"n_obs_regime_{r}") for r in ("A", "B", "C"))
            assert np.array_equal(regs.reshape(-1), n)  # her gözlem bir rejime atanır
        for y in sorted({o["year"] for o in obs}):
            got = _band(ext / f"annual/{y}_{idx}.tif").reshape(-1)
            assert np.array_equal(got, ss[y]["value"].astype(np.float32), equal_nan=True)
            sp = ext / f"annual/support/{y}_{idx}_support.tif"
            comp = _layer(sp, T.ANNUAL_LAYERS, "complete_season").reshape(-1).astype(bool)
            part = _layer(sp, T.ANNUAL_LAYERS, "partial_season").reshape(-1).astype(bool)
            assert np.array_equal(comp, ss[y]["complete"]) and np.array_equal(part, ss[y]["partial"])
            assert not (comp & part).any()
            assert np.isnan(got[~comp]).all()  # kısmi sezon değeri üretilmez
    # kaynak yürütme değişmedi
    assert sha256_file(d / "manifest.json") == sha
    man = json.loads((ext / "manifest.json").read_text("utf-8"))
    assert all(sha256_file(ext / f["path"]) == f["sha256"] for f in man["files"])
    assert man["run_manifest_sha256"] == sha and man["derived_access"]["classification"]
    assert g.height and not list(out.glob(f"{d.name}/.partial-*"))


def test_restrictions_and_fail_closed_comparison(accepted):
    env, d, sha = accepted
    rec = T.derive(d, sha, env["tmp"] / "ext", tile_rows=6)
    v4 = rec["v4_status"]
    assert rec["restrictions"]["trend_permitted"] is False
    for p in rec["products"]:
        dr = p["downstream_restrictions"]
        assert dr["trend_permitted"] is False and dr["physical_change_inference_permitted"] is False
        assert dr["domain_wide_estimate_permitted"] is False and dr["support_limited"] is True
        assert dr["regimes_present"] and set(dr["regimes_present"]) <= {"A", "B", "C"}
    by = {(p["kind"], p["index"], p["year"], p.get("month")): p["downstream_restrictions"] for p in rec["products"]}
    regs = {k: v["regimes_present"] for k, v in by.items()}
    a = next(v for k, v in by.items() if regs[k] == ["A"])
    c = next(v for k, v in by.items() if regs[k] == ["C"])
    res = T.comparison_permitted(a, c, v4)
    assert res["permitted"] == (v4.get("C-A") == "PASS")
    # kapalı başarısızlık: değerlendirilmemiş çift, bilinmeyen rejim, eksik kayıt
    assert T.comparison_permitted(a, c, {})["permitted"] is False
    assert T.comparison_permitted(a, {**c, "regimes_present": ["unknown"]}, {"C-A": "PASS"})["permitted"] is False
    assert T.comparison_permitted(a, {}, {"C-A": "PASS"})["permitted"] is False
    assert T.comparison_permitted(a, a, {})["permitted"] is True  # aynı tek rejim: rejim çifti yok


def test_source_integrity_and_create_only(accepted):
    env, d, sha = accepted
    out = env["tmp"] / "ext"
    with pytest.raises(T.TemporalError) as e:
        T.derive(d, "0" * 64, out)
    assert e.value.code == "run_manifest_integrity_failure"
    rec = T.derive(d, sha, out, tile_rows=6)
    again = T.derive(d, sha, out, tile_rows=3)  # aynı kimlik → mevcut uzantı doğrulanıp döner
    assert again["extension_id"] == rec["extension_id"]
    ext = out / d.name / rec["extension_id"]
    victim = next(ext.glob("annual/*.tif"))
    victim.write_bytes(victim.read_bytes() + b"x")
    with pytest.raises(T.TemporalError) as e:
        T.derive(d, sha, out)
    assert e.value.code == "extension_integrity_failure"


def test_tampered_scene_or_period_raster_is_rejected(accepted):
    env, d, sha = accepted
    copy = env["tmp"] / "copy" / d.name
    shutil.copytree(d, copy)
    pid = next(x[0] for x in SCENES if x[0] != EXCLUDED)
    p = copy / f"spectral_scene/{pid}_NDVI.tif"
    p.write_bytes(p.read_bytes()[:-1] + b"\x00")
    with pytest.raises(T.TemporalError) as e:
        T.derive(copy, sha, env["tmp"] / "ext2")
    assert e.value.code == "run_member_integrity_failure"


def test_period_reproduction_mismatch_stops(accepted, monkeypatch):
    env, d, sha = accepted
    real = SC.period_composite

    def skewed(*a, **k):
        r = real(*a, **k)
        r["value"] = np.where(np.isfinite(r["value"]), r["value"] + np.float32(1e-3), r["value"])
        return r
    monkeypatch.setattr(T.SC, "period_composite", skewed)
    with pytest.raises(T.TemporalError) as e:
        T.derive(d, sha, env["tmp"] / "ext3")
    assert e.value.code == "accepted_period_products_not_reproduced"
