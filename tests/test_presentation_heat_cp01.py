"""CP01 sunumu: sentetik ikinci şehir CP01 yürütmesi → MapSpec → ortak SCE ile çizim + bağımsız doğrulama.

Gerçek veri yok. Ayrıca: SCE genel sonuç-çıktısı bağdaştırıcısı (kayıtta bildirilmeyen öğe reddi, manifest SHA),
sunum politikasının HEAT kimliğinden bağımsızlığı ve paylaşılan LST aralığı.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

pytest.importorskip("pyarrow")

from test_heat_cp01 import FakeData, _cp00, _city  # noqa: E402

from thermalis.analysis.cartography import validate_map_spec  # noqa: E402
from thermalis.analysis.cartography.errors import CartographyError  # noqa: E402
from thermalis.analysis.cartography.resolve import ResolveContext, resolve_map_inputs  # noqa: E402
from thermalis.analysis.heat import cp01  # noqa: E402
from thermalis.analysis.heat.contracts import code_fingerprint  # noqa: E402
from thermalis.analysis.presentation import heat_cp01 as P  # noqa: E402


@pytest.fixture(scope="module")
def done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cp01pres")
    ar = tmp / "analysis_lab"
    _cp00(ar)
    city = _city(tmp)
    out = ar / "HEAT" / "testville" / "CP01" / "runs"
    run = cp01.CP01Run(city_id="testville", source=FakeData(tmp / "cache"), out_root=out, analysis_root=ar,
                       city_config=city, min_free_gib=0.0, log=lambda m: None)
    run.execute()
    return {"tmp": tmp, "ar": ar, "run": run.final}


def test_p01_specs_validate_and_share_one_lst_range(done):
    b = P.build_specs(done["run"], city_id="testville")
    lst = [s for s in b["specs"] if s["identity"]["variable_id"] == "lst_scene"]
    assert len(lst) == 3 and len({json.dumps(s["symbology"]["normalization"]) for s in lst}) == 1
    for s in b["specs"]:
        validate_map_spec(s)
        assert s["semantics"]["scientific_acceptance_status"] == "EXPERIMENTAL:PENDING_OWNER_REVIEW"
        assert s["governance"]["output_class"] == "local_preview" and s["governance"]["approval_refs"] == []
        # tarih harita yüzünde değil: başlıkta yok, map_id/başlık dışı alanlarda var
        assert not any(ch.isdigit() for ch in s["presentation"]["title_en"].replace("Q0", "").replace("Q1", "").replace("Q2", ""))
    r = b["lst_range"]
    assert r["vmin"] == np.floor(r["vmin"]) and r["vmax"] == np.ceil(r["vmax"]) and r["vmin"] < r["vmax"]
    assert all(t["below_vmin"] + t["above_vmax"] <= t["valid_cells"] for t in b["clipped_tails"].values())


def test_p02_generic_result_adapter_inherits_status_access_gate(done):
    b = P.build_specs(done["run"], city_id="testville")
    s = validate_map_spec(next(x for x in b["specs"] if x["identity"]["variable_id"] == "lst_scene"))
    res = resolve_map_inputs(s, ResolveContext(analysis_root=done["ar"]))
    assert res.access["classification"] == "RESTRICTED"
    assert res.statuses["scientific_input_status"] == "EXPERIMENTAL"
    assert res.layers["thematic"].prov.ident["item"] == "lst_scene"
    bad = json.loads(json.dumps(s))
    bad["spatial"]["thematic_layers"][0]["ref"]["item"] = "st_qa_copy"
    bad["spatial"]["upstream_result_refs"][0]["item"] = "st_qa_copy"
    with pytest.raises(CartographyError) as e:
        resolve_map_inputs(validate_map_spec(bad), ResolveContext(analysis_root=done["ar"]))
    assert e.value.code == "result_item_mismatch"


def test_p03_render_through_sce_and_validate(done):
    out_root = done["tmp"] / "carto"
    first = P.build_specs(done["run"], city_id="testville")["specs"]
    want = {first[0]["identity"]["map_id"], first[1]["identity"]["map_id"],
            next(s for s in first if s["identity"]["variable_id"] == "valid_observation_fraction")["identity"]["map_id"]}
    idx = P.render_all(done["run"], city_id="testville", analysis_root=done["ar"], out_root=out_root,
                       index_dir=done["tmp"] / "pres", only=want, log=lambda m: None)
    assert {m["map_id"] for m in idx["maps"]} == want
    for m in idx["maps"]:
        assert m["validation"]["status"] in ("PASS", "WARN"), m["validation"]
        bdir = out_root / m["render"]["bundle"]
        assert (bdir / "manifest.json").is_file()
        names = {p.name for p in bdir.iterdir()}
        assert any(n.startswith("tr-TR_") for n in names) and any(n.startswith("en_") for n in names)
    assert (done["tmp"] / "pres" / "presentation_index.json").is_file()


def test_p05_load_run_rejects_partial_and_unmanifested_paths(done, tmp_path):
    import shutil
    part = tmp_path / ".partial-cp01-20261204T000000Z-abcdef"
    shutil.copytree(done["run"], part)
    with pytest.raises(P.MapSpecError) as e:
        P.load_run(part)
    assert e.value.code == "run_not_completed"
    loaded = P.load_run(done["run"])
    with pytest.raises(P.MapSpecError) as e:
        P._verified(done["run"], "../outside.json", loaded["manifest"])
    assert e.value.code == "run_artifact_integrity_failure"


def test_p06_locator_comes_from_policy_per_city(done):
    pol = P.load_policy()
    assert pol["policy_version"] == 2
    assert pol["locator"]["by_city"]["istanbul"] == {"country_code": "TUR", "place": "Istanbul"}
    # sentetik şehrin kayıtlı konum haritası yok → locator None (SCE dürüst engelleyici üretir; uydurma yok)
    for s in P.build_specs(done["run"], city_id="testville")["specs"]:
        assert s["presentation"]["locator"] is None
        validate_map_spec(s)


def test_p07_type7_bounds_interpolate_both_order_statistics():
    """İnceleme bulgusu (PR #24): 49×20 °C + 1×80 °C → tip-7 P98 = 21,2 °C → vmax 22 (alt sıra yalnız 21 verirdi)."""
    step, start = 0.001, -10.0
    v = np.array([20.0] * 49 + [80.0])
    nb = int(round(100.0 / step))
    hist, _ = np.histogram(v, bins=nb, range=(start, start + nb * step))
    lo, hi = P.type7_bounds(hist, 0.98, start, step)
    exact = float(np.quantile(v, 0.98))   # numpy varsayılanı tip 7
    assert exact == pytest.approx(21.2) and lo <= exact <= hi and hi - lo <= step + 1e-9
    assert math.ceil(hi) == 22
    rng = np.random.default_rng(7)
    for _ in range(20):
        w = rng.normal(30, 6, size=int(rng.integers(2, 500)))
        h, _ = np.histogram(w, bins=nb, range=(start, start + nb * step))
        for p in (0.02, 0.5, 0.98):
            lo, hi = P.type7_bounds(h, p, start, step)
            assert lo - 1e-9 <= float(np.quantile(w, p)) <= hi + 1e-9


def test_p08_single_scene_pilot_has_no_comparison_group(done, monkeypatch):
    """İnceleme bulgusu (PR #24): SCE karşılaştırma grubu ≥ 2 pafta ister; tek sahnede grup bildirilmez."""
    orig = P._scene_records
    monkeypatch.setattr(P, "_scene_records", lambda loaded: orig(loaded)[:1])
    specs = P.build_specs(done["run"], city_id="testville")["specs"]
    lst = [s for s in specs if s["identity"]["variable_id"] == "lst_scene"]
    assert len(lst) == 1 and lst[0]["identity"]["comparison_group_id"] is None
    assert lst[0]["symbology"]["comparison_color_policy"] == "not_applicable"
    validate_map_spec(lst[0])


def test_p04_presentation_is_outside_heat_identity():
    from pathlib import Path
    heat_dir = Path(cp01.__file__).resolve().parent
    # HEAT kod parmak izi yalnız heat/ altındaki .py/.json dosyalarını kapsar; sunum kodu ve politikası orada değildir
    for p in (Path(P.__file__).resolve(), (P.RESOURCES / P.POLICY_FILE).resolve()):
        assert not p.is_relative_to(heat_dir), p
    assert code_fingerprint() == code_fingerprint(heat_dir)
