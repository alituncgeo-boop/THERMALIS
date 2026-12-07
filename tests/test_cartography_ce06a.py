"""CE06-A: coğrafi bağlam kaydı, ülke konum haritası, yuvarlak ölçek, içerik yüksekliğinde panel, lejant çizgi
örneği, markasız pafta, kategori kaybı uyarısı. Ağ erişimi YOK: bağlam kaynakları testte sentetik olarak üretilir
(gerçek Natural Earth arşivleri repoya girmez; yalnız sürüm/özet kaydı repodadır)."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
from osgeo import ogr, osr

from thermalis.analysis.cartography import context as gctx
from thermalis.analysis.cartography import examples, geo, qa
from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.pipeline import render_map
from thermalis.analysis.cartography.resolve import ResolveContext, resolve_map_inputs
from thermalis.analysis.cartography.spec import validate_map_spec

ogr.UseExceptions()


# --- yuvarlak ölçek ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("length,want", [
    (30000, [0, 5000, 10000, 20000, 30000]),
    (20000, [0, 5000, 10000, 15000, 20000]),
    (3000, [0, 500, 1000, 2000, 3000]),
    (500, [0, 100, 200, 300, 400, 500]),
    (10, [0, 2, 4, 6, 8, 10]),
])
def test_scale_ticks_are_round(length, want):
    assert geo.scale_ticks(length, 5) == pytest.approx(want)


@pytest.mark.parametrize("length", [1, 2, 3, 5, 10, 20, 30, 50, 100, 200, 300, 500, 1000, 2000, 3000, 5000, 10000,
                                    20000, 30000, 50000, 100000, 200000, 300000, 500000, 1000000])
def test_every_registered_length_has_round_intervals(length):
    t = geo.scale_ticks(length, 5)
    steps = np.diff(t)
    assert t[0] == 0 and t[-1] == pytest.approx(length) and len(t) >= 3
    assert all(geo._is_round(s) for s in steps), t  # ör. 6,25 / 18,75 yok


# --- sentetik bağlam kaynağı (ikinci ülke) ------------------------------------------------------------------------------

def _shp_zip(stem: str, geom_type: int, fields: list[tuple[str, int]], rows: list[tuple[ogr.Geometry, dict]],
             tmp: Path, version: str) -> bytes:
    d = tmp / stem; d.mkdir()
    s = osr.SpatialReference(); s.ImportFromEPSG(4326)
    ds = ogr.GetDriverByName("ESRI Shapefile").CreateDataSource(str(d / f"{stem}.shp"))
    lyr = ds.CreateLayer(stem, srs=s, geom_type=geom_type, options=["ENCODING=UTF-8"])
    for n, t in fields:
        lyr.CreateField(ogr.FieldDefn(n, t))
    for g, a in rows:
        f = ogr.Feature(lyr.GetLayerDefn()); f.SetGeometry(g)
        for k, v in a.items():
            f.SetField(k, v)
        lyr.CreateFeature(f)
    ds = None
    (d / f"{stem}.VERSION.txt").write_text(version, encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in sorted(d.iterdir()):
            z.write(p, p.name)
    return buf.getvalue()


def _box(x0, y0, x1, y1):
    return ogr.CreateGeometryFromWkt(f"POLYGON(({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))")


def _pt(x, y):
    return ogr.CreateGeometryFromWkt(f"POINT({x} {y})")


@pytest.fixture
def synthetic_context(tmp_path, monkeypatch):
    """İki sentetik ülke (SYA odak, SYB komşu), okyanus, göl, yer noktası — kıyı fikstürünün çevresinde."""
    from thermalis.analysis.cartography import fixtures as fx

    lon, lat = fx.AREAS["coastal"]["origin_lonlat"]
    work = tmp_path / "src"; work.mkdir()
    S, I, R = ogr.OFTString, ogr.OFTInteger, ogr.OFTReal
    specs = {
        "natural_earth.admin0_countries_50m": ("adm", ogr.wkbPolygon, [("ADM0_A3", S), ("NAME", S), ("NAME_EN", S),
                                                                       ("NAME_TR", S), ("TYPE", S)],
                                               [(_box(lon - 3, lat - 2, lon + 3, lat + 2),
                                                 {"ADM0_A3": "SYA", "NAME": "Syntheca", "NAME_EN": "Syntheca",
                                                  "NAME_TR": "Sentetika", "TYPE": "x"}),
                                                (_box(lon + 3, lat - 2, lon + 6, lat + 2),
                                                 {"ADM0_A3": "SYB", "NAME": "Other", "NAME_EN": "Other",
                                                  "NAME_TR": "Diğer", "TYPE": "x"})]),
        "natural_earth.ocean_50m": ("ocn", ogr.wkbPolygon, [("featurecla", S)],
                                    [(_box(lon - 9, lat - 9, lon + 9, lat - 2), {"featurecla": "Ocean"})]),
        "natural_earth.lakes_50m": ("lak", ogr.wkbPolygon, [("name", S), ("name_en", S), ("name_tr", S),
                                                            ("featurecla", S)],
                                    [(_box(lon + 1, lat + 1, lon + 1.5, lat + 1.4),
                                      {"name": "L", "name_en": "L", "name_tr": "L", "featurecla": "Lake"})]),
        "natural_earth.populated_places_50m": ("ppl", ogr.wkbPoint, [("name", S), ("nameascii", S), ("adm0_a3", S),
                                                                      ("featurecla", S), ("latitude", R),
                                                                      ("longitude", R), ("scalerank", I)],
                                               [(_pt(lon + 0.2, lat + 0.15),
                                                 {"name": "Synthville", "nameascii": "Synthville", "adm0_a3": "SYA",
                                                  "featurecla": "x", "latitude": lat, "longitude": lon,
                                                  "scalerank": 1})]),
        "natural_earth.marine_polys_10m": ("mar", ogr.wkbPolygon, [("name", S), ("name_en", S), ("name_tr", S),
                                                                   ("featurecla", S)],
                                           [(_box(lon - 9, lat - 9, lon + 9, lat - 2),
                                             {"name": "Synthetic Sea", "name_en": "Synthetic Sea",
                                              "name_tr": "Sentetik Deniz", "featurecla": "sea"})]),
    }
    real = gctx.registry()
    reg = {"schema": real["schema"], "policy": real["policy"], "resources": {}}
    blobs = {}
    for rid, (stem, gt, fields, rows) in specs.items():
        r = copy.deepcopy(real["resources"][rid])
        data = _shp_zip(stem, gt, fields, rows, work, r["version"])
        url = f"https://example.invalid/{stem}.zip"
        blobs[url] = data
        r.update({"url": url, "archive_sha256": hashlib.sha256(data).hexdigest(), "archive_bytes": len(data),
                  "layer_file": f"{stem}.shp",
                  "members": [f"{stem}.{e}" for e in ("shp", "shx", "dbf", "prj", "cpg", "VERSION.txt")
                              if (work / stem / f"{stem}.{e}").exists()]})
        reg["resources"][rid] = r
    monkeypatch.setattr(gctx, "registry", lambda: reg)
    root = tmp_path / "context"
    gctx.prepare(root, fetch=lambda url: blobs[url])
    return root, blobs


def test_real_registry_records_full_provenance():
    for rid, r in gctx.registry()["resources"].items():
        for k in ("provider", "dataset", "version", "url", "archive_sha256", "members", "layer_file", "nominal_scale",
                  "crs", "coverage", "license", "license_url", "attribution", "boundary_policy", "intended_use",
                  "scientific_use"):
            assert r.get(k), (rid, k)
        assert r["url"].startswith("https://") and len(r["archive_sha256"]) == 64
        assert "none" in r["scientific_use"].lower()


def test_prepare_rejects_hash_mismatch(synthetic_context, tmp_path):
    _root, blobs = synthetic_context
    with pytest.raises(CartographyError) as e:
        gctx.prepare(tmp_path / "other", ["natural_earth.ocean_50m"], fetch=lambda url: b"tampered")
    assert e.value.code == "context_archive_hash_mismatch"


def test_verify_detects_tampering_and_rendering_is_offline(synthetic_context):
    root, _ = synthetic_context
    rid = "natural_earth.ocean_50m"
    p = gctx.resource_dir(root, rid) / gctx.resource(rid)["layer_file"]
    p.write_bytes(p.read_bytes() + b"x")
    with pytest.raises(CartographyError) as e:
        gctx.verify(root, rid)
    assert e.value.code == "context_file_integrity_failure"


def test_missing_context_is_a_blocker_not_a_download(tmp_path, monkeypatch):
    monkeypatch.setattr(gctx, "_download", lambda url: (_ for _ in ()).throw(AssertionError("network used")))
    spec = examples.synthetic_spec("lst", area="coastal", exports=["screen_preview"])
    spec["presentation"]["locator"] = {"country_code": "SYA", "place": "Synthville"}
    res = resolve_map_inputs(validate_map_spec(spec), ResolveContext(context_root=tmp_path / "empty"))
    assert res.context is None
    assert any(b["code"] == "locator_context_missing" for b in res.blockers)


def _locator_render(root, tmp_path, area="coastal"):
    spec = examples.synthetic_spec("lst", area=area, exports=["screen_preview"])
    spec["presentation"]["locator"] = {"country_code": "SYA", "place": "Synthville"}
    r = render_map(spec, ResolveContext(context_root=root), tmp_path / "out")
    man = json.loads((tmp_path / "out" / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    return spec, r, man


def test_country_locator_second_country_same_datum(synthetic_context, tmp_path):
    root, _ = synthetic_context
    spec, r, man = _locator_render(root, tmp_path)
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    for sh in man["sheets"]:
        loc = sh["record"]["locator"]
        assert loc["mode"] == "country_context" and loc["country_code"] == "SYA"
        assert loc["consistency_check"]["status"] == "PASS"
        assert loc["main_frame_outline"].startswith("drawn")  # WGS 84 UTM: yalnız dönüşüm (conversion)
        assert loc["restricted_geometry_transformed"] is False
        assert "no neighbour or disputed boundary lines" in loc["neighbour_land"]
        b, mb = loc["box_mm"], loc["marker"]["box_mm"]
        assert b[0] <= mb[0] and mb[2] <= b[2] and b[1] <= mb[1] and mb[3] <= b[3]
        assert {x["resource"] for x in loc["resources"]} >= {"natural_earth.admin0_countries_50m",
                                                              "natural_earth.populated_places_50m"}
    labels = {sh["locale"]: sh["record"]["locator"]["country_label"]["text"] for sh in man["sheets"]}
    assert labels == {"tr-TR": "SENTETİKA", "en": "SYNTHECA"}
    assert "Natural Earth" in {a["en"] for a in man["attribution"]}


def test_locator_does_not_change_scientific_identity(synthetic_context):
    root, _ = synthetic_context
    spec = validate_map_spec(examples.synthetic_spec("lst", area="coastal", exports=["screen_preview"]))
    a = resolve_map_inputs(spec, ResolveContext(context_root=root)).scientific_identity
    spec2 = copy.deepcopy(spec); spec2["presentation"]["locator"] = {"country_code": "SYA", "place": "Synthville"}
    b = resolve_map_inputs(validate_map_spec(spec2), ResolveContext(context_root=root))
    assert b.scientific_identity == a          # bağlam bilimsel kimliğe girmez
    assert all(i["role"] != "context" for i in b.inputs)  # maske/girdi olarak kullanılmaz


def test_locator_on_other_datum_draws_marker_only(synthetic_context, tmp_path):
    """Görüntü datumu WGS 84 değilse (ör. ITRF96/OD-2 veya International 1924) ana çerçeve konum haritasına
    TAŞINMAZ; yer noktası çizilir ve tutarlılık denetimi dönüşümsüz yapılır."""
    root, _ = synthetic_context
    spec, r, man = _locator_render(root, tmp_path, area="elongate")
    for sh in man["sheets"]:
        loc = sh["record"]["locator"]
        assert loc["main_frame_outline"].startswith("not drawn")
        assert loc["restricted_geometry_transformed"] is False
        # sentetik ülke kıyı alanında: yer noktası elongate çerçevesinde değil → engelleyici (sessiz geçmez)
        assert loc["consistency_check"]["status"] == "FAIL"
    assert any(b["code"] == "locator_marker_outside_map_extent" for sh in man["sheets"] for b in sh["blockers"])
    assert r["qa_status"] == "FAIL"


def test_marker_only_locator_omits_frame_even_on_same_datum(synthetic_context, tmp_path):
    """``frame_outline: none``: aynı datumda bile ana çerçeve konum haritasına çizilmez; yer işareti ve tutarlılık
    denetimi aynen kalır (genel SCE uzantısı; HEAT CP01 İstanbul paftası bunu kullanır)."""
    root, _ = synthetic_context
    spec = examples.synthetic_spec("lst", area="coastal", exports=["screen_preview"])
    spec["presentation"]["locator"] = {"country_code": "SYA", "place": "Synthville", "frame_outline": "none"}
    r = render_map(spec, ResolveContext(context_root=root), tmp_path / "out")
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    man = json.loads((tmp_path / "out" / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    for sh in man["sheets"]:
        loc = sh["record"]["locator"]
        assert loc["main_frame_outline"].startswith("not drawn: marker-only")
        assert loc["consistency_check"]["status"] == "PASS"


def test_locator_spec_validation():
    s = examples.synthetic_spec("lst")
    for bad in ({"country_code": "tr", "place": "X"}, {"country_code": "TUR"}, {"country_code": "TUR", "place": ""},
                {"country_code": "TUR", "place": "X", "geometry": "x"}):
        s2 = copy.deepcopy(s); s2["presentation"]["locator"] = bad
        with pytest.raises(Exception):
            validate_map_spec(s2)


# --- panel, lejant, marka ---------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def coastal_manifest(tmp_path_factory):
    out = tmp_path_factory.mktemp("ce06a")
    spec = examples.synthetic_spec("lst", area="coastal", exports=["screen_preview"])
    r = render_map(spec, None, out)
    return spec, r, json.loads((out / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))


def test_panel_heights_follow_content(coastal_manifest):
    _s, _r, man = coastal_manifest
    for sh in man["sheets"]:
        b = sh["record"]["boxes_mm"]
        assert sh["record"]["panel_layout"]["policy"] == "content_height_balanced"
        assert sh["record"]["panel_layout"]["free_mm"] >= 0
        assert b["legend"][1] >= b["info"][3]          # lejant bilgi bloğunun üstünde, çakışma yok
        if "locator" in b:
            assert b["legend"][3] <= b["locator"][1]   # konum haritası en üstte
        items = sh["record"]["legend"]["items"]
        lowest = min(it["swatch_box_mm"][1] for it in items if "swatch_box_mm" in it)
        assert b["legend"][1] <= lowest and lowest - b["legend"][1] < 12.0  # alt kenar içeriğe yakın


def test_legend_line_symbols_match_map(coastal_manifest):
    spec, _r, man = coastal_manifest
    from thermalis.analysis.cartography import registry

    st, _ = registry.style(spec["presentation"]["style_profile"])
    for sh in man["sheets"]:
        for it in sh["record"]["legend"]["items"]:
            if it["type"] != "line":
                continue
            ls = it["line_style"]
            role = {"district": "district", "neighborhood": "neighborhood", "study_area": "study_area"}[it["role"]]
            assert ls["color"].upper() == st["colors"][f"{role}_line"].upper()
            assert ls["width_mm"] == pytest.approx(st["lines_mm"][role], abs=1e-3)
            if it["role"] in ("district", "neighborhood"):
                # örnek, gri kutu değil, haritadaki tematik yüzeyin temsilî rengi üstünde
                assert it["backing_rgba"] and it["backing_basis"]


def test_scale_bar_on_sheet_uses_round_intervals(coastal_manifest):
    _s, _r, man = coastal_manifest
    for sh in man["sheets"]:
        sb = sh["record"]["scale_bar"]
        assert all(geo._is_round(d) for d in np.diff(sb["ticks_m"]))
        assert sb["relative_error"] <= 0.005


def test_no_branding_or_dates_and_tr_en_equivalent(coastal_manifest):
    _s, _r, man = coastal_manifest
    tr, en = (sh for sh in man["sheets"])
    assert sorted(tr["record"]["boxes_mm"]) == sorted(en["record"]["boxes_mm"])
    assert len(tr["record"]["legend"]["items"]) == len(en["record"]["legend"]["items"])
    assert all(a["en"] and a["tr"] and "THERMALIS" not in a["en"] + a["tr"] for a in man["attribution"])
    assert qa.FORBIDDEN_SHEET_TERMS.search("THERMALIS ANALYSIS LAB")


def test_projection_text_is_concise_without_unverified_code(coastal_manifest):
    _s, _r, man = coastal_manifest
    for sh in man["sheets"]:
        pt = sh["record"]["projection_text"]
        assert pt["on_sheet"] and len(pt["on_sheet"]) < 90
        if not pt["authority_code"]:
            assert "EPSG" not in pt["on_sheet"]


# --- kategorik yeniden örnekleme uç durumları -----------------------------------------------------------------------------

def _rx():
    from osgeo import gdal

    from thermalis.analysis.cartography import layers as L, registry, symbology as sym
    from thermalis.analysis.cartography.layers import Provenance, RasterLayer
    from thermalis.analysis.cartography.resolve import coordinate_operation

    def srs(c):
        s = osr.SpatialReference(); s.SetFromUserInput(c); s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return s
    src, dst = srs("EPSG:32635"), srs("EPSG:32634")
    op = coordinate_operation(src, dst, None)
    assert op["kind"] == "conversion_only"

    def raster(arr, cell=10.0):
        ds = gdal.GetDriverByName("MEM").Create("", arr.shape[1], arr.shape[0], 1, gdal.GDT_Float32)
        ds.SetGeoTransform((600000.0, cell, 0.0, 4550000.0, 0.0, -cell)); ds.SetProjection(src.ExportToWkt())
        b = ds.GetRasterBand(1); b.SetNoDataValue(-9999.0); b.WriteArray(arr.astype(np.float32))
        prov = Provenance(kind="fixture", ident={"fixture_id": "t"}, access="SYNTHETIC", license="CC0",
                          content_sha256="0" * 64, synthetic=True)
        return RasterLayer("thematic", "thematic", "raster_continuous", ds, 1, src, prov)

    pal = registry.palette("batlow")
    m = sym.classified_mapping([0.0, 25.0, 40.0], open_low=False, open_high=False, palette=pal,
                               method="fixed_thresholds", under_over_policy="distinct_out_of_range")
    sym.attach_special_colors(m, registry.style("SCIENTIFIC_ATLAS_V1")[0]["colors"])

    def display(arr, px, cell=10.0):
        th = raster(arr, cell)
        before = th.ds.GetRasterBand(1).ReadAsArray().copy()
        codes, pre = L.classify_to_codes(th, m, {})
        ct = osr.CoordinateTransformation(src, dst)
        x1 = 600000.0 + arr.shape[1] * cell; y1 = 4550000.0 - arr.shape[0] * cell
        pts = [ct.TransformPoint(x, y) for x in (600000.0, x1) for y in (4550000.0, y1)]
        fx0, fy0 = min(p[0] for p in pts), min(p[1] for p in pts)
        fx1, fy1 = max(p[0] for p in pts), max(p[1] for p in pts)
        dx, dy = (fx1 - fx0) * 0.06, (fy1 - fy0) * 0.06   # yalnız kaynağın içi (döndürülmüş köşeler dışarıda)
        frame = (fx0 + dx, fy0 + dy, fx1 - dx, fy1 - dy)
        w = L.warp_codes_to_frame(codes, dst, frame, px, op)
        dr = L.display_raster(w, frame, px, m, masks={}, vector_masks={}, precoded=pre)
        assert np.array_equal(before, th.ds.GetRasterBand(1).ReadAsArray(), equal_nan=True)  # kaynak değişmez
        return dr.stats
    return display


def test_rare_single_cell_class_is_reported_when_lost_on_downsampling():
    display = _rx()
    a = np.full((300, 300), 20.0); a[150, 150] = 30.0
    st = display(a, 40)
    lost, _ = qa.lost_categories(st)
    assert 1 in st["source_classes"] and lost == [1]   # sessizce kaybolmaz: kanıtta görünür


def test_narrow_feature_survives_upsampling():
    display = _rx()
    a = np.full((40, 40), 20.0); a[:, 20] = 30.0        # tek hücre genişliğinde şerit
    st = display(a, 400)
    assert st["display_classes"] == [0, 1] and qa.lost_categories(st) == ([], [])


def test_mode_tie_is_deterministic_and_never_nodata():
    display = _rx()
    a = np.tile(np.array([[20.0, 30.0], [30.0, 20.0]]), (100, 100))
    s1, s2 = display(a, 30), display(a, 30)
    assert s1["class_counts"] == s2["class_counts"]
    assert set(s1["display_classes"]) <= {0, 1} and "nodata" not in s1["display_counts"]


def test_small_nodata_patch_loss_is_reported_large_kept():
    display = _rx()
    a = np.full((300, 300), 20.0); a[150, 150] = -9999.0
    _, lost_states = qa.lost_categories(display(a, 40))
    assert lost_states == ["nodata"]
    b = np.full((300, 300), 20.0); b[:, :150] = -9999.0
    st = display(b, 40)
    assert st["display_counts"].get("nodata", 0) > 0 and qa.lost_categories(st)[1] == []


def test_unverified_provider_is_stated_not_branded():
    from thermalis.analysis.cartography.resolve import source_attribution

    a = source_attribution({"dataset_id": "THERMALIS_DATA/HD10_X/Y", "provenance": {"owner": "UNVERIFIED (x)"}})
    assert a["en"] == "HD10: provider unverified" and "THERMALIS" not in a["tr"]
    b = source_attribution({"dataset_id": "THERMALIS_DATA/HD08_X/Y", "provenance": {"owner": "ESA"}})
    assert b == {"tr": "ESA", "en": "ESA"}
