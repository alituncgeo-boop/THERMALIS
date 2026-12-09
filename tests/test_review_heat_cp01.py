"""Kapı 1 düzeltmesi tanısal geçişi: sentetik ikinci şehirde kanonik CP01 yürütmesiyle birebir tutarlılık.

Gerçek veri yok. Geçiş bilimsel ürün üretmez; kanonik sahne metrikleri ve boşluk adaylarıyla eşleşmezse durmalıdır.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("pyarrow")

from test_heat_cp01 import FakeData, _cp00, _city  # noqa: E402

from thermalis.analysis.heat import cp01  # noqa: E402
from thermalis.analysis.review import heat_cp01_correction as RV  # noqa: E402


@pytest.fixture(scope="module")
def done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cp01review")
    ar = tmp / "analysis_lab"
    _cp00(ar)
    city = _city(tmp)
    out = ar / "HEAT" / "testville" / "CP01" / "runs"
    run = cp01.CP01Run(city_id="testville", source=FakeData(tmp / "cache"), out_root=out, analysis_root=ar,
                       city_config=city, min_free_gib=0.0, log=lambda m: None)
    run.execute()
    rv = RV.run_review(run_dir=run.final, out_dir=tmp / "review", source=FakeData(tmp / "cache"), analysis_root=ar,
                       city_id="testville", city_config=city, log=lambda m: None)
    return {"tmp": tmp, "run": run, "rv": rv, "city": city}


def test_r01_partition_and_counts_consistent_with_canonical(done):
    rv, run = done["rv"], done["run"]
    canon = {m["product_id"]: m for m in json.loads((run.final / "evidence/scene_metrics.json").read_text("utf-8"))["scenes"]}
    assert rv["scenes"] == len(canon)
    for s in rv["per_scene"]:
        c = s["coverage"]
        assert c["partition_ok"] and c["opportunity"] == canon[s["product_id"]]["opportunity_cells"]
        assert c["valid"]["Q2"] <= c["valid"]["Q1"] <= c["valid"]["Q0"] <= c["opportunity"]
        bs = s["by_surface"]
        assert bs["land"]["opportunity"] + bs["water"]["opportunity"] == c["opportunity"]
        assert bs["coastal_land"]["opportunity"] + bs["inland_land"]["opportunity"] == bs["land"]["opportunity"]
    assert rv["persistent_gap_candidates"]["candidate_cells"] == json.loads(
        (run.final / "evidence/gap_diagnostics.json").read_text("utf-8"))["candidate_cells"]


def test_r02_histograms_match_valid_counts_and_outputs_stay_in_out_dir(done):
    rv, tmp = done["rv"], done["tmp"]
    ev = tmp / "review" / "evidence"
    h = np.load(ev / "histograms_0p1C.npz")
    for s in rv["per_scene"]:
        for p in cp01.PROFILE_IDS:
            for surf in ("land", "water"):
                assert int(h[f"{s['product_id']}__{p}__{surf}"].sum()) == s["by_surface"][surf][p]["valid"]
    assert (ev / "review.json").is_file() and (ev / "count_opp.tif").is_file()
    assert not (tmp / "review" / "_reader").exists()      # okuyucu çalışma klasörü kaldırılır
    assert rv["coverage_archive"]["never_observed"]["cells"] + sum(
        int(v) for k, v in rv["coverage_archive"]["opportunity_count_histogram"].items() if k != "0") == \
        done["run"].grid.width * done["run"].grid.height


def test_r03_review_refuses_mismatching_canonical_metrics(done, tmp_path):
    import shutil
    bad = tmp_path / done["run"].final.name
    shutil.copytree(done["run"].final, bad)
    p = bad / "evidence/scene_metrics.json"
    m = json.loads(p.read_text("utf-8"))
    m["scenes"][0]["opportunity_cells"] += 1
    p.write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(cp01.CP01Error) as e:
        RV.run_review(run_dir=bad, out_dir=tmp_path / "rv", source=FakeData(done["tmp"] / "cache"),
                      analysis_root=done["tmp"] / "analysis_lab", city_id="testville",
                      city_config=done["city"], log=lambda m: None)
    assert e.value.code == "review_recompute_differs_from_canonical"


def test_r04_dilate_and_frontier():
    m = np.zeros((7, 7), bool); m[3, 3] = True
    assert RV.dilate(m, 1).sum() == 9 and RV.dilate(m, 2).sum() == 25
    opp = np.zeros((5, 5), bool); opp[1:4, 1:4] = True
    fr = RV.frontier(opp)
    assert fr.sum() == 8 and not fr[2, 2]
