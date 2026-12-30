from __future__ import annotations

import hashlib
import inspect
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from thermalis.analysis import cp03_view as V

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-image"
RUN = "cp03-20260101T000000Z-abcdef"
OTHER_RUN = "cp03-20250101T000000Z-fedcba"
SLUG = "heat-istanbul-cp03-lst-q0-fixref-v1"
PRES_A = "a1" * 8
PRES_B = "b2" * 12
MAPDIR = f"archive_figures/pres-{PRES_A}/maps/previews/{SLUG}/pres_{PRES_B}/"
PREFIX = "synthetic/release/prefix/"
REL_A = "a" * 64
REL_B = "b" * 64
BASE = "/api/analysis/v1/heat/istanbul/cp03"
AUTH = {"x-auth": "1"}


def h(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def record(run, path, raster, period=None, temporal=None, par_extra=None, cov=True, quality="Q0"):
    par = {"product": "p", "quality": quality}
    if period:
        par["period"] = period
    par.update(par_extra or {})
    ident = {"metric_id": "lst_mean", "unit": "degC", "parameters": par}
    if temporal is not None:
        ident["temporal"] = temporal
    outs = [] if path is None else [
        {"path": path, "kind": "raster", "sha256": h(raster), "item": "lst", "unit": "degC", "nodata": -9999}]
    rec = {"run_id": run, "identity": ident, "outputs": outs}
    if cov:
        rec["coverage"] = {"domain_cells": 100, "published_domain_cells": 80, "published_share_of_domain": 0.8,
                           "status_label": "limited"}
    return rec


def verification(statuses=None):
    return {"all_pass": True, "checks": [{"id": i, "status": "PASS"} for i in V.EXPECTED_CHECKS]
            if statuses is None else statuses}


RA, RM, RY = b"raster-a", b"raster-m", b"raster-y"


def base_records():
    return [
        record(RUN, "period/Q0/a.tif", RA, period="summer", par_extra={"min_complete_seasons": 3},
               temporal={"years": [2015, 2024], "season_months": [6, 7, 8]}),
        record(RUN, "monthly/Q0/m.tif", RM, temporal={"months": ["2020-01", "2020-02", "2021-12"]}, cov=False),
        record(RUN, "annual/Q0/y.tif", RY, temporal={"years": [2013, 2026]}, cov=False),
    ]


def build():
    return {
        V.RESULTS_REL: json.dumps({"records": base_records()}).encode(),
        V.VERIFY_REL: json.dumps(verification()).encode(),
        "scientific/period/Q0/a.tif": RA, "scientific/monthly/Q0/m.tif": RM, "scientific/annual/Q0/y.tif": RY,
        "scientific/secret.txt": b"hidden",
        MAPDIR + "tr-TR_screen_preview.png": PNG, MAPDIR + "en_screen_preview.png": PNG + b"en",
        "archive_figures/pres-hex/maps/previews/other/pres_hex/en_screen_preview.png": PNG,
        f"archive_figures/pres-{PRES_A.upper()}/maps/previews/{SLUG}/pres_{PRES_B}/en_screen_preview.png": PNG,
        f"archive_figures/pres-{PRES_A[:-1]}/maps/previews/{SLUG}/pres_{PRES_B}/en_screen_preview.png": PNG,
        f"archive_figures/pres-{PRES_A}/maps/previews/{SLUG}/pres_{PRES_B[:-1]}/en_screen_preview.png": PNG,
    }


def set_results(e, records):
    e.files[V.RESULTS_REL] = json.dumps({"records": records}).encode()


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    root = data / "analysis_lab"
    root.mkdir(parents=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    e = SimpleNamespace(root=root, files=build(), tamper={}, calls=[], touched=[], release=REL_A, state=V.STATE_OK,
                        desc_over={}, scratch=scratch, boom=None, mat_status="authorized_current",
                        loc_release=None, commit_objects=None)

    class Reg:
        def current(self, cp):
            assert cp == "CP03"
            return {"stale_flags": getattr(e, "flags", []), "state": e.state, "entry_id": "CP03:" + RUN, "run_id": RUN, "publications": [
                {"dataset_id": V.DATASET, "release_id": e.release, "version": "v1"},
                {"dataset_id": "other", "release_id": "x", "version": "v9"}]}

    class D:
        @staticmethod
        def describe(data_root, dataset, version, detail=False):
            assert dataset == V.DATASET and detail
            d = {"release_id": e.release, "status": "authorized_current", "checkpoint": "CP03",
                 "city_id": "istanbul", "access_class": "RESTRICTED",
                 "gates": [{"id": "CP03-C1", "enforcement": "comparison_restricted"}]}
            d.update(e.desc_over)
            return d

        @staticmethod
        def _mirror_state(data_root, dataset, version):
            objs = e.commit_objects if e.commit_objects is not None else [
                {"key": PREFIX + "payload/" + r, "sha256": h(b), "size": len(b)} for r, b in e.files.items()]
            loc = {"release_prefix": PREFIX, "release_id": e.loc_release or e.release}
            return None, loc, {"objects": objs}

        @staticmethod
        def release_id(commit):
            assert "release_id" not in commit
            return e.release

        @staticmethod
        def materialize(data_root, store, cache, dataset, version, relpath, purpose):
            if e.boom:
                raise RuntimeError(e.boom)
            assert purpose == "archive"
            e.calls.append(relpath)
            p = e.scratch / h(relpath.encode())
            p.write_bytes(e.tamper.get(relpath, e.files[relpath]))
            return {"path": str(p), "release_id": e.release, "status": e.mat_status}

    def settings():
        e.touched.append(1)
        return SimpleNamespace(), data

    monkeypatch.setattr(V, "_accepted", lambda root: Reg())
    monkeypatch.setattr(V, "_settings", settings)
    monkeypatch.setattr(V, "_derived", lambda: D)
    monkeypatch.setattr(V, "_stores", lambda s: (None, None))
    return e


def client(e, root=None):
    app = FastAPI()
    V.register_view(app, lambda: root or e.root, lambda r: "k" if r.headers.get("x-auth") else None,
                    lambda s, c: HTTPException(s, c))
    return TestClient(app, raise_server_exceptions=False)


def maps_by_locale(c):
    return {m["locale"]: m["id"] for m in c.get(BASE + "/results", headers=AUTH).json()["maps"]}


def test_accepted_registry_import_path():
    src = inspect.getsource(V)
    assert "from .accepted import AcceptedRegistry" in src and ".registry" not in src


def test_verification_required_before_any_access(env):
    c = client(env)
    assert c.get(BASE + "/results").status_code == 403
    assert c.get(BASE + "/maps/" + "0" * 32).status_code == 403
    assert env.touched == [] and env.calls == []


def test_results_safe_summary(env):
    r = client(env).get(BASE + "/results", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store" and r.headers["x-content-type-options"] == "nosniff"
    body = r.json()
    assert body["state"] == V.STATE_OK and len(body["records"]) == 3
    a, m, y = body["records"]
    assert a["quality"] == "Q0" and a["period"] == "summer" and a["min_complete_seasons"] == 3
    assert a["years"] == [2015, 2024] and a["season_months"] == [6, 7, 8] and a["rasters"][0]["name"] == "a.tif"
    assert a["coverage"]["domain_cells"] == 100
    assert body["verification"]["all_pass"] is True and len(body["verification"]["checks"]) == 10
    assert {x["locale"] for x in body["maps"]} == {"tr", "en"} and len(body["maps"]) == 2
    assert body["limitations"] == list(V.LIMITATIONS)
    for leak in (str(env.root), "sha256", PREFIX, env.release, "scientific/", "secret", "archive_figures"):
        assert leak not in r.text
    assert set(env.calls) == {V.RESULTS_REL, V.VERIFY_REL}


def test_optional_period_and_derived_years(env):
    body = client(env).get(BASE + "/results", headers=AUTH).json()
    _a, m, y = body["records"]
    assert m["period"] is None and m["years"] == [2020, 2021] and m["season_months"] is None
    assert m["min_complete_seasons"] is None
    assert y["period"] is None and y["years"] == [2013, 2026] and len(y["years"]) == 2
    for rec in (m, y):
        assert rec["coverage"] == {"domain_cells": None, "published_domain_cells": None,
                                   "published_share_of_domain": None, "status_label": None}
        assert rec["rasters"]


@pytest.mark.parametrize("temporal", [{"months": ["2020-13"]}, {"months": []}, {"months": ["2020-1"]},
                                      {"years": [2013]}, {"years": [2026, 2013]}, {"years": [2013, 2020, 2026]}])
def test_malformed_temporal_rejected(env, temporal):
    recs = base_records()
    recs[1] = record(RUN, "monthly/Q0/m.tif", RM, temporal=temporal, cov=False)
    set_results(env, recs)
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 502


def test_map_pattern_only_exact_hex_lengths(env):
    body = client(env).get(BASE + "/results", headers=AUTH).json()
    assert len(body["maps"]) == 2 and {m["map"] for m in body["maps"]} == {SLUG}


def test_png_served_privately(env):
    c = client(env)
    ids = maps_by_locale(c)
    r = c.get(f"{BASE}/maps/{ids['tr']}", headers=AUTH)
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, no-store" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert c.get(f"{BASE}/maps/{ids['en']}", headers=AUTH).content == PNG + b"en"


def test_png_materialize_status_must_be_authorized_current(env):
    c = client(env)
    ids = maps_by_locale(c)
    env.mat_status = "ok"
    assert c.get(f"{BASE}/maps/{ids['tr']}", headers=AUTH).status_code == 502
    assert c.get(BASE + "/results", headers=AUTH).status_code == 502


@pytest.mark.parametrize("mid", ["0" * 32, "g" * 32, "abc", "..%2f..%2fx", "A" * 32])
def test_unknown_or_malformed_map_ids(env, mid):
    assert client(env).get(f"{BASE}/maps/{mid}", headers=AUTH).status_code in (404, 422)


def test_anti_stale_map_id(env):
    c = client(env)
    old = maps_by_locale(c)
    env.release = REL_B
    assert c.get(f"{BASE}/maps/{old['tr']}", headers=AUTH).status_code == 404
    assert maps_by_locale(c)["tr"] != old["tr"]


def test_release_mismatch_fails_closed(env):
    env.desc_over = {"release_id": "c" * 64}
    r = client(env).get(BASE + "/results", headers=AUTH)
    assert r.status_code == 409 and r.json()["detail"] == "cp03_stale"


def test_location_release_mismatch_fails_closed(env):
    env.loc_release = REL_B
    r = client(env).get(BASE + "/results", headers=AUTH)
    assert r.status_code == 409 and r.json()["detail"] == "cp03_stale"


def test_non_sha_release_id_rejected(env):
    env.release = "rel-1"
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 409


def test_stale_flags_rejected(env):
    env.desc_over = {"stale_flags": ["source_changed"]}
    c = client(env)
    r = c.get(BASE + "/results", headers=AUTH)
    assert r.status_code == 409 and r.json()["detail"] == "cp03_stale"
    assert env.calls == []


def test_empty_stale_flags_allowed(env):
    env.desc_over = {"stale_flags": []}
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 200


def test_state_not_accepted(env):
    env.state = "candidate"
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 409


@pytest.mark.parametrize("over", [
    {"access_class": "PUBLIC"}, {"access_class": "restricted"}, {"status": "published"}, {"status": "revoked"},
    {"status": "Authorized_Current"}, {"checkpoint": "CP02"}, {"city_id": "ankara"}, {"gates": []},
    {"gates": ["CP03-C1"]}, {"gates": [{"id": "CP03-C1", "enforcement": "open"}]},
    {"gates": [{"id": "CP03-C2", "enforcement": "comparison_restricted"}]}, {"gates": {"CP03-C1": {}}},
])
def test_describe_requirements(env, over):
    env.desc_over = over
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 403
    assert env.calls == []


def test_map_never_read_before_authorization(env):
    c = client(env)
    ids = maps_by_locale(c)
    env.calls.clear()
    env.desc_over = {"status": "revoked"}
    r = c.get(f"{BASE}/maps/{ids['tr']}", headers=AUTH)
    assert r.status_code == 403 and r.content != PNG and env.calls == []
    env.desc_over = {"access_class": "PUBLIC"}
    assert c.get(f"{BASE}/maps/{ids['tr']}", headers=AUTH).status_code == 403 and env.calls == []


def test_commit_objects_must_be_list_of_dicts(env):
    env.commit_objects = {PREFIX + "payload/" + V.RESULTS_REL: {"sha256": "0" * 64, "size": 1}}
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 502


def test_raster_sha_binding(env):
    env.files["scientific/period/Q0/a.tif"] = b"changed"
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 502


def test_mismatched_record_run_id_rejected_not_filtered(env):
    recs = base_records() + [record(OTHER_RUN, "period/Q0/a.tif", RA, period="summer", quality="Qother")]
    set_results(env, recs)
    r = client(env).get(BASE + "/results", headers=AUTH)
    assert r.status_code == 502 and "Qother" not in r.text


def test_empty_rasters_rejected(env):
    recs = base_records()
    recs[0] = record(RUN, None, b"", period="summer", temporal={"years": [2015, 2024]})
    set_results(env, recs)
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 502


def test_no_records_rejected(env):
    set_results(env, [])
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 502


def test_tampered_or_non_png_rejected(env):
    c = client(env)
    ids = maps_by_locale(c)
    env.tamper[MAPDIR + "tr-TR_screen_preview.png"] = PNG + b"x"
    assert c.get(f"{BASE}/maps/{ids['tr']}", headers=AUTH).status_code == 502
    env.files[MAPDIR + "en_screen_preview.png"] = b"not a png"
    assert c.get(f"{BASE}/maps/{maps_by_locale(c)['en']}", headers=AUTH).status_code == 502


def test_errors_sanitized(env):
    env.boom = f"{env.root} secret"
    r = client(env).get(BASE + "/results", headers=AUTH)
    assert r.status_code == 503 and r.json() == {"detail": "cp03_unavailable"}
    assert "secret" not in r.text and str(env.root) not in r.text


def test_analysis_root_binding(env, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert client(env, other).get(BASE + "/results", headers=AUTH).status_code == 503


def _all_pass(env, payload):
    env.files[V.VERIFY_REL] = json.dumps(payload).encode()
    return client(env).get(BASE + "/results", headers=AUTH).json()["verification"]["all_pass"]


def test_verification_all_pass_is_derived(env):
    checks = [{"id": i, "status": "PASS"} for i in V.EXPECTED_CHECKS]
    assert _all_pass(env, {"all_pass": True, "checks": checks}) is True
    failed = [dict(c) for c in checks]
    failed[1]["status"] = "FAIL"
    assert _all_pass(env, {"all_pass": True, "checks": failed}) is False
    assert _all_pass(env, {"all_pass": False, "checks": checks}) is False
    assert _all_pass(env, {"checks": checks}) is False


def test_verification_requires_v01_to_v10_exactly_once(env):
    checks = [{"id": i, "status": "PASS"} for i in V.EXPECTED_CHECKS]
    assert _all_pass(env, {"all_pass": True, "checks": checks[:-1]}) is False
    assert _all_pass(env, {"all_pass": True, "checks": checks + [{"id": "V01", "status": "PASS"}]}) is False
    assert _all_pass(env, {"all_pass": True, "checks": checks[:-1] + [{"id": "V01", "status": "PASS"}]}) is False
    assert _all_pass(env, {"all_pass": True, "checks": checks + [{"id": "V11", "status": "PASS"}]}) is False
    assert _all_pass(env, {"all_pass": True, "checks": []}) is False

def test_map_spec_explains_selected_sheet_only(env):
    spec = {"identity": {"map_id": SLUG, "variable_id": "lst_period_median", "product_id": "cp03-lst-q0-x",
                         "analysis_stage": "CP03"},
            "semantics": {"unit": "degC", "analysis_period": "2013-2017 JJA", "measurement_support": "30 m grid"},
            "presentation": {"title_tr": "Tam yaz dönemi medyanı", "title_en": "Complete summer period median"}}
    env.files[f"archive_figures/pres-{PRES_A}/mapspecs/{SLUG}.json"] = json.dumps(spec).encode()
    c = client(env)
    ids = maps_by_locale(c)
    env.calls.clear()
    assert c.get(f"{BASE}/maps/{ids['tr']}/spec").status_code == 403 and env.calls == []
    r = c.get(f"{BASE}/maps/{ids['tr']}/spec", headers=AUTH)
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    b = r.json()
    assert b["title"]["en"] == "Complete summer period median" and b["variable_id"] == "lst_period_median"
    assert b["unit"] == "degC" and b["analysis_period"] == "2013-2017 JJA"
    assert env.calls == [f"archive_figures/pres-{PRES_A}/mapspecs/{SLUG}.json"]   # PNG okunmadı
    spec["identity"]["map_id"] = "other"
    env.files[f"archive_figures/pres-{PRES_A}/mapspecs/{SLUG}.json"] = json.dumps(spec).encode()
    assert c.get(f"{BASE}/maps/{maps_by_locale(c)['tr']}/spec", headers=AUTH).status_code == 502


def test_registry_stale_blocks_view(env):
    env.flags = ["changed"]
    assert client(env).get(BASE + "/results", headers=AUTH).status_code == 409
    assert env.calls == []
