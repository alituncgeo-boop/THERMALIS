"""SCE yedek bağlam (``context_fallback``) ve kısa lejant (``legend_variant: concise``) — motor düzeyinde, sentetik.

- yedek katman yalnız birincil bağlam kaynaklarının bildirdiği kapsamın dışında kalan görünür boşluğa çizilir;
  boşluğun yedekle de dolmayan kısmı "bağlam verisi yok" taramasıyla kalır (deniz rengi yayılmaz, kıyı uydurulmaz);
- kaynak geçişi (dikiş) kaydedilir; yedek bildirilmemişse varsayılan davranış değişmez;
- ``context_resource`` başvurusu yalnız yedek katmanda ve kaydın o rol için izin verdiği kaynakla kullanılabilir;
- kısa lejant: kısa deniz/iç su terimleri, iç sınır çizgisi örneği tematik renk üstünde değil nötr zeminde.
Yalnız SENTETİK fikstürler; ağ ve gerçek bağlam verisi yok."""

from __future__ import annotations

import copy
import json

import pytest
from osgeo import ogr

from thermalis.analysis.cartography import examples, registry
from thermalis.analysis.cartography import resolve as R
from thermalis.analysis.cartography import spec as S
from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.pipeline import render_map


def _spec(fallback: bool, **pres):
    s = examples.synthetic_spec("lst", area="coastal", locale="en", exports=["screen_preview"])
    sea = next(x for x in s["spatial"]["reference_layers"] if x["role"] == "sea")
    if fallback:
        s["spatial"]["reference_layers"].append({**copy.deepcopy(sea), "layer_id": "sea_fallback",
                                                 "context_fallback": True})
    s["presentation"].update(pres)
    return S.validate_map_spec(s)


@pytest.fixture
def half_coverage(monkeypatch):
    """Birincil deniz katmanı kapsamını sentetik olarak alt yarıya indirir (gerçek veri kaynaklarının bildirdiği
    sınırlayıcı kutu kapsamını taklit eder); yedek katman aynı fikstür geometrisini taşır."""
    orig = R.load_layer

    def wrapped(ctx, lay, *a, **k):
        out = orig(ctx, lay, *a, **k)
        if lay["layer_id"] == "sea":
            env = None
            for g, _ in out.features:
                e = g.GetEnvelope()
                env = e if env is None else (min(env[0], e[0]), max(env[1], e[1]), min(env[2], e[2]), max(env[3], e[3]))
            x0, x1, y0, y1 = env
            ym = y0 + 0.5 * (y1 - y0)
            box = ogr.CreateGeometryFromWkt(f"POLYGON(({x0 - 1e6} {y0 - 1e6},{x1 + 1e6} {y0 - 1e6},{x1 + 1e6} {ym},"
                                            f"{x0 - 1e6} {ym},{x0 - 1e6} {y0 - 1e6}))")
            out.coverage = {"geometry": box, "record": {"source": "synthetic half coverage", "accepted": True}}
        return out

    monkeypatch.setattr(R, "load_layer", wrapped)


def _manifest(tmp_path, r):
    return json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))


def test_fallback_fills_only_the_primary_coverage_gap(tmp_path, half_coverage):
    r = render_map(_spec(True), R.ResolveContext(), tmp_path)
    man = _manifest(tmp_path, r)
    cc = man["sheets"][0]["record"]["context_coverage"]
    fb = cc["fallback"]
    assert cc["uncovered_by_primary_visible_mm2"] > 0.5
    assert fb["fallback_covered_mm2"] > 0.0
    # yedek yalnız boşlukta: kalan kapsam dışı alan birincil boşluktan küçüktür ama yedeğin kapsamadığı kara kalır
    assert cc["uncovered_visible_mm2"] < cc["uncovered_by_primary_visible_mm2"]
    assert fb["drawn_only_in"] == "frame − primary context coverage − study area"
    assert fb["seam_closure_mm"] == 0.5
    lay = fb["layers"][0]
    assert lay["layer_id"] == "sea_fallback" and lay["role"] == "sea" and lay["drawn_parts"] >= 1
    assert fb["transition_qa"]["status"] in ("computed", "no_seam")
    # birincil katmanın kapsam kaydı yedeği içermez
    assert [x["layer_id"] for x in cc["layers"]] == ["sea"]
    # deniz lejantta bir kez
    labels = [i["label"] for i in man["sheets"][0]["record"]["legend"]["items"]]
    assert sum(1 for x in labels if x.startswith("Sea")) == 1


def test_without_fallback_default_behaviour_is_unchanged(tmp_path, half_coverage):
    r = render_map(_spec(False), R.ResolveContext(), tmp_path)
    cc = _manifest(tmp_path, r)["sheets"][0]["record"]["context_coverage"]
    assert "fallback" not in cc
    assert cc["uncovered_visible_mm2"] == cc["uncovered_by_primary_visible_mm2"] > 0.5
    assert cc["representation"] == "context_no_coverage fill + 45° hatch"


def test_concise_legend_terms_and_neutral_line_backing(tmp_path):
    s = examples.synthetic_spec("lst", area="coastal", locale="en", exports=["screen_preview"])
    if not any(x["role"] == "admin_district" for x in s["spatial"]["reference_layers"]):
        pytest.skip("synthetic spec has no district layer")
    s["presentation"]["legend_variant"] = "concise"
    r = render_map(S.validate_map_spec(s), R.ResolveContext(), tmp_path)
    items = _manifest(tmp_path, r)["sheets"][0]["record"]["legend"]["items"]
    sea = [i for i in items if i.get("state") == "context_sea"]
    assert sea and sea[0]["label"] == "Sea"
    st, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    from thermalis.analysis.cartography import symbology as sym
    ink = [int(v) for v in sym.hex_rgba(st["colors"]["secondary_ink"])]
    for it in items:
        if it["type"] == "line" and it["role"] in ("district", "neighborhood"):
            assert it["backing_rgba"] == ink and "not a data colour" in it["backing_basis"]


def test_concise_translations_exist_in_both_locales():
    tr, _ = registry.translations()
    assert tr["locales"]["tr-TR"]["fill.sea"] == "Deniz" and tr["locales"]["en"]["fill.sea"] == "Sea"
    assert tr["locales"]["tr-TR"]["fill.inland_water"] == "İç su"
    assert tr["locales"]["en"]["fill.inland_water"] == "Inland water"


def _ctx_layer(**over):
    lay = {"layer_id": "sea_fallback", "role": "sea", "kind": "polygon", "context_fallback": True,
           "ref": {"kind": "context_resource", "resource_id": "natural_earth.ocean_50m", "clip_lonlat": [26, 40, 31, 42]}}
    lay.update(over)
    return lay


def _with_layer(lay):
    s = examples.synthetic_spec("lst")
    s["spatial"]["reference_layers"].append(lay)
    s["spatial"]["input_dataset_refs"].append(lay["ref"])
    return s


def _codes(s):
    with pytest.raises(Exception) as ei:
        S.validate_map_spec(s)
    return str(ei.value)


def test_context_resource_validation():
    # sentetik çıktı sınıfı yalnız fikstür kabul eder (yönetişim kuralı); katman/başvuru kuralları ayrıca denetlenir
    assert _codes(_with_layer(_ctx_layer())).endswith("['synthetic_output_must_use_only_fixtures']")
    assert "context_resource_requires_fallback_layer" in _codes(_with_layer(_ctx_layer(context_fallback=False)))
    assert "invalid_context_fallback" in _codes(_with_layer(_ctx_layer(role="inland_water")))
    bad = _ctx_layer(); bad["ref"] = {**bad["ref"], "clip_lonlat": [31, 40, 26, 42]}
    assert "invalid_clip_lonlat" in _codes(_with_layer(bad))
    bad = _ctx_layer(); bad["ref"] = {**bad["ref"], "resource_id": "../etc"}
    assert "invalid_context_resource_id" in _codes(_with_layer(bad))


def test_legend_variant_validation():
    s = examples.synthetic_spec("lst")
    s["presentation"]["legend_variant"] = "concise"
    S.validate_map_spec(s)
    s["presentation"]["legend_variant"] = "tiny"
    assert "invalid_legend_variant" in _codes(s)


def test_upstream_attribution_names_the_verified_institution(monkeypatch):
    """Başvuru sonuç katmanı kaynak satırı, kaydın DATA girdilerinin tanımlayıcısından gelir; doğrulanmamış sağlayıcı
    açıkça yazılır (uydurma kurum yok). Sentetik tanımlayıcılar."""
    from thermalis.analysis.heat import data_client
    descs = {"THERMALIS_DATA/HD01_TEST/TESTVILLE/DISTRICTS": {
                 "dataset_id": "THERMALIS_DATA/HD01_TEST/TESTVILLE/DISTRICTS",
                 "provenance": {"owner": "Testville Municipality", "source_institution": "Testville GIS Office"}},
             "THERMALIS_DATA/HD07_TEST/TESTVILLE/OTHER": {
                 "dataset_id": "THERMALIS_DATA/HD07_TEST/TESTVILLE/OTHER", "provenance": {"owner": "UNVERIFIED"}}}
    monkeypatch.setattr(data_client, "resolve_pinned", lambda ds, did, ver: (descs[did], None))
    ctx = R.ResolveContext(data_source=object())
    rec = {"inputs": [{"dataset_id": d, "dataset_version": "1.0.0"} for d in descs]}
    out = R._upstream_attribution(ctx, rec)
    assert out["en"] == "HD01: Testville GIS Office; HD07: provider unverified"
    assert out["tr"] == "HD01: Testville GIS Office; HD07: sağlayıcı doğrulanmamış"
    assert R._upstream_attribution(R.ResolveContext(), rec) is None


def test_partial_edge_block_padding_does_not_become_nodata():
    """Son kısmi blokta kaynak penceresi dışındaki dolgu hücreleri çoğunluğa katılmaz (sahte NoData kenar çizgisi yok);
    gerçek NoData hücreleri sayılmaya devam eder."""
    import numpy as np
    from thermalis.analysis.cartography import layers as L
    from thermalis.analysis.cartography import symbology as sym
    k, nc = 3, 2
    state = np.full((k, nc * k), sym.NODATA, dtype=np.uint8)
    inside = np.zeros((k, nc * k), dtype=bool)
    # blok 0: tamamen kaynak içi, 5 NODATA + 4 OUTSIDE_DOMAIN → NODATA (gerçek NoData korunur)
    inside[:, 0:3] = True
    state[:, 0:3] = sym.NODATA
    state[0, 0:3] = sym.OUTSIDE_DOMAIN; state[1, 0] = sym.OUTSIDE_DOMAIN
    # blok 1: yalnız ilk sütun kaynak içi (3 hücre OUTSIDE_DOMAIN), 6 dolgu hücresi → OUTSIDE_DOMAIN
    inside[:, 3] = True
    state[:, 3] = sym.OUTSIDE_DOMAIN
    blk = state.reshape(k, nc, k).transpose(1, 0, 2).reshape(nc, k * k)
    mode = L._block_state_mode(blk, inside, k, nc, 8)
    assert mode.tolist() == [sym.NODATA, sym.OUTSIDE_DOMAIN]


def test_registry_authorizes_fallback_roles_explicitly():
    with pytest.raises(CartographyError) as ei:
        R.context_resource_layer(R.ResolveContext(), {"kind": "context_resource", "resource_id": "natural_earth.lakes_50m",
                                                      "clip_lonlat": [26, 40, 31, 42]},
                                 layer_id="sea_fallback", role="sea", kind="polygon")
    assert ei.value.code == "context_resource_not_authorized_for_role"
    with pytest.raises(CartographyError) as ei:
        R.context_resource_layer(R.ResolveContext(), {"kind": "context_resource", "resource_id": "natural_earth.ocean_50m",
                                                      "clip_lonlat": [26, 40, 31, 42]},
                                 layer_id="land_fallback", role="context_land", kind="polygon")
    assert ei.value.code == "context_resource_not_authorized_for_role"
    reg = json.loads((registry.PKG / "resources" / "context_registry.json").read_text(encoding="utf-8")) \
        if hasattr(registry, "PKG") else None
    if reg is not None:
        roles = {k: v.get("main_map_fallback_role") for k, v in reg["resources"].items()}
        assert roles["natural_earth.ocean_10m"] == "sea"
        assert roles["natural_earth.land_10m"] == "context_land"
        # 1:50m katmanlar yalnız konum haritası içindir; ana harita yedeği olarak yetkili değildir
        assert roles["natural_earth.ocean_50m"] is None and roles["natural_earth.admin0_countries_50m"] is None
        for rid in ("natural_earth.ocean_10m", "natural_earth.land_10m"):
            r = reg["resources"][rid]
            assert len(r["sha256"]) == 64 and r["version"] and r["license"] and r["url"].startswith("https://")
    with pytest.raises(CartographyError) as ei:
        R.context_resource_layer(R.ResolveContext(), {"kind": "context_resource", "resource_id": "natural_earth.ocean_50m",
                                                      "clip_lonlat": [26, 40, 31, 42]},
                                 layer_id="sea_fallback", role="sea", kind="polygon")
    assert ei.value.code == "context_resource_not_authorized_for_role"


def test_underlay_mode_draws_one_continuous_background(tmp_path, half_coverage):
    """underlay: yedek, çerçeve − çalışma alanı bölgesinde tek sürekli zemin; birincil bağlam üstte; birincil kara
    üstünde yedek suyu kaydedilir. Kapsam dışı taranmış alan kalmaz (fikstür yedeği çerçeveyi örttüğünde)."""
    r = render_map(_spec(True, context_fallback_mode="underlay"), R.ResolveContext(), tmp_path)
    cc = _manifest(tmp_path, r)["sheets"][0]["record"]["context_coverage"]
    fb = cc["fallback"]
    assert fb["mode"] == "underlay"
    assert "area_mm2" in fb["fallback_water_over_primary_land"]
    g = _manifest(tmp_path / "g", render_map(_spec(True), R.ResolveContext(), tmp_path / "g"))
    assert g["sheets"][0]["record"]["context_coverage"]["fallback"]["mode"] == "gap_only"
    assert fb["fallback_covered_mm2"] >= g["sheets"][0]["record"]["context_coverage"]["fallback"]["fallback_covered_mm2"]


def test_context_fallback_mode_and_endpoint_validation():
    s = examples.synthetic_spec("lst")
    s["presentation"]["context_fallback_mode"] = "underlay"
    s["presentation"]["legend_range_endpoints"] = True
    S.validate_map_spec(s)
    s["presentation"]["context_fallback_mode"] = "everywhere"
    assert "invalid_context_fallback_mode" in _codes(s)
    s = examples.synthetic_spec("lst")
    s["presentation"]["legend_range_endpoints"] = "yes"
    assert "invalid_legend_range_endpoints" in _codes(s)


def test_legend_range_endpoints_label_actual_vmin_vmax(tmp_path):
    from thermalis.analysis.cartography.render import Composer as SheetRenderer
    assert SheetRenderer._with_endpoints([20.0, 30.0, 40.0, 50.0], 15.0, 55.0) == [15.0, 20.0, 30.0, 40.0, 50.0, 55.0]
    # uca 0,3 adımdan yakın düzenli işaret düşer (çakışan etiket yok)
    assert SheetRenderer._with_endpoints([20.0, 30.0, 40.0, 50.0], 18.0, 52.0) == [18.0, 30.0, 40.0, 52.0]
    s = examples.synthetic_spec("lst", exports=["screen_preview"])
    for k in [k for k in s["symbology"] if k in ("breaks", "class_breaks", "n_classes", "classes")]:
        s["symbology"].pop(k)
    s["symbology"].update({"classification_method": "continuous", "normalization": {"vmin": 15.0, "vmax": 55.0},
                           "palette_id": "inferno", "under_over_policy": "extend_end_colors"})
    s["presentation"]["legend_range_endpoints"] = True
    r = render_map(S.validate_map_spec(s), R.ResolveContext(), tmp_path)
    labels = [t["text"] for t in _manifest(tmp_path, r)["sheets"][0]["texts"] if t.get("element") == "legend_label"]
    assert labels[:6] == ["15", "20", "30", "40", "50", "55"]
