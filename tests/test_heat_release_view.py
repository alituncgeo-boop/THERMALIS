"""HEAT CP01/CP02 yayın arşivi görünümü: kategori listesi (üye okunmaz), yalnız seçilen tek figür, kapalı-başarısız."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from thermalis.analysis import cp03_view as V
from thermalis.analysis import heat_release_view as R

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"
PREFIX = "synthetic/prefix/"
REL = "c" * 64
PRES = "pres-" + "d4" * 8
SLUG = "heat-istanbul-cp02-ndvi-p2013-2017-v1"
MAPDIR = f"archive_figures/{PRES}/maps/previews/{SLUG}/pres_{'e5' * 12}/"
BASE = "/api/analysis/v1/heat/istanbul/release"
AUTH = {"x-auth": "1"}


def h(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def files():
    spec = {"identity": {"map_id": SLUG, "variable_id": "ndvi_period_median", "analysis_stage": "CP02"},
            "semantics": {"unit": "1", "analysis_period": "2013-2017"},
            "presentation": {"title_tr": "NDVI dönem medyanı", "title_en": "NDVI period median"}}
    return {
        MAPDIR + "tr-TR_screen_preview.png": PNG, MAPDIR + "en_screen_preview.png": PNG + b"en",
        MAPDIR + "tr-TR_publication_300_png.png": PNG,
        f"archive_figures/{PRES}/mapspecs/{SLUG}.json": json.dumps(spec).encode(),
        "scientific/period/NDVI.tif": b"tif", "scientific/evidence/results.json": b"{}",
        "scientific/tables/scenes.csv": b"a,b", "records/acceptance.json": b"{}",
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    root = data / "analysis_lab"
    root.mkdir(parents=True)
    e = SimpleNamespace(root=root, files=files(), calls=[], state="accepted_with_limitations", flags=[],
                        status="authorized_current", pubs=None,
                        records={"records/lineage.json": b'{"a":1}'})

    class Reg:
        def current(self, cp):
            pubs = e.pubs if e.pubs is not None else [{"dataset_id": R.dataset_id(cp), "release_id": REL, "version": "1.0.0"}]
            return {"state": e.state, "run_id": "cp02-x", "stale_flags": e.flags, "publications": pubs}

    class D:
        @staticmethod
        def describe(data_root, dataset, version, detail=False):
            return {"release_id": REL, "status": e.status, "checkpoint": dataset.split("_")[-1].split("/")[0],
                    "city_id": "istanbul", "access_class": "RESTRICTED", "limitations": ["no trend"],
                    "gates": [{"id": "CP02-C1", "enforcement": "comparison_restricted"}]}

        @staticmethod
        def _mirror_state(data_root, dataset, version):
            objs = [{"key": PREFIX + "payload/" + r, "sha256": h(b), "size": len(b)} for r, b in e.files.items()]
            objs += [{"key": PREFIX + r, "sha256": h(b), "size": len(b)} for r, b in e.records.items()]
            folder = tmp_path / "mirror"
            for r, b in e.records.items():
                (folder / r).parent.mkdir(parents=True, exist_ok=True)
                (folder / r).write_bytes(b)
            return folder, {"release_prefix": PREFIX, "release_id": REL}, {"objects": objs}

        @staticmethod
        def release_id(commit):
            return REL

        @staticmethod
        def gates_for(gates, rel):
            return [g for g in gates if rel.startswith("scientific/")]

        @staticmethod
        def materialize(data_root, store, cache, dataset, version, relpath, purpose):
            assert purpose == "archive"
            e.calls.append(relpath)
            p = tmp_path / h(relpath.encode())
            p.write_bytes(e.files[relpath])
            return {"path": str(p), "release_id": REL, "status": e.status}

    monkeypatch.setattr(V, "_accepted", lambda root: Reg())
    monkeypatch.setattr(V, "_settings", lambda: (SimpleNamespace(), data))
    monkeypatch.setattr(V, "_derived", lambda: D)
    monkeypatch.setattr(V, "_stores", lambda s: (None, None))
    return e


def client(e):
    app = FastAPI()
    R.register_release_view(app, lambda: e.root, lambda r: "k" if r.headers.get("x-auth") else None,
                            lambda s, c: HTTPException(s, c))
    return TestClient(app, raise_server_exceptions=False)


def test_classify_categories():
    assert R.classify(MAPDIR + "en_screen_preview.png") == "atlas_sheet"
    assert R.classify(MAPDIR + "en_publication_300_png.png") == "atlas_export"
    assert R.classify(f"archive_figures/{PRES}/mapspecs/x.json") == "atlas_record"
    assert R.classify("scientific/a/b.tif") == "raster"
    assert R.classify("scientific/a/b.csv") == "table"
    assert R.classify("scientific/evidence/x.json") == "evidence"
    assert R.classify("records/gates.json") == "release_record"


def test_listing_reads_no_member_and_groups(env):
    c = client(env)
    assert c.get(BASE + "/CP02").status_code == 403
    r = c.get(BASE + "/CP02", headers=AUTH)
    assert r.status_code == 200 and env.calls == []   # yalnız yerel commit listesi
    b = r.json()
    assert b["state"] == "accepted_with_limitations" and b["version"] == "1.0.0"
    assert b["objects"] == 9 and b["payload_objects"] == 8 and b["record_objects"] == 1
    assert b["counts"]["release_record"] == 2 and sum(b["counts"].values()) == b["objects"]
    assert b["counts"]["atlas_sheet"] == 2 and b["counts"]["raster"] == 1 and b["counts"]["table"] == 1
    assert len(b["figures"]) == 1 and b["figures"][0]["family"] == "ndvi" and set(b["figures"][0]["locales"]) == {"tr", "en"}
    assert {i["category"] for i in b["items"]} >= {"atlas_export", "atlas_record", "raster", "evidence", "table", "release_record"}
    assert PREFIX not in r.text and str(env.root) not in r.text


def test_only_selected_figure_and_spec_read(env):
    c = client(env)
    fid = c.get(BASE + "/CP02", headers=AUTH).json()["figures"][0]["locales"]["en"]
    r = c.get(f"{BASE}/CP02/figure/{fid}", headers=AUTH)
    assert r.status_code == 200 and r.content == PNG + b"en" and r.headers["content-type"] == "image/png"
    assert env.calls == [MAPDIR + "en_screen_preview.png"]
    s = c.get(f"{BASE}/CP02/figure/{fid}/spec", headers=AUTH).json()
    assert s["title"]["en"] == "NDVI period median" and s["variable_id"] == "ndvi_period_median"
    assert c.get(f"{BASE}/CP02/figure/{'0' * 32}", headers=AUTH).status_code == 404


@pytest.mark.parametrize("cp", ["CP00", "CP04", "cp02", "CP99"])
def test_only_cp01_to_cp03(env, cp):
    assert client(env).get(f"{BASE}/{cp}", headers=AUTH).status_code == 404


def test_not_accepted_or_unrecorded_or_revoked_fail_closed(env):
    c = client(env)
    env.state = "candidate"
    assert c.get(BASE + "/CP01", headers=AUTH).json()["detail"] == "release_not_accepted"
    env.state, env.pubs = "owner_accepted", []
    assert c.get(BASE + "/CP01", headers=AUTH).json()["detail"] == "release_not_recorded"
    env.pubs, env.status = None, "revoked"
    assert c.get(BASE + "/CP01", headers=AUTH).status_code == 403
    assert env.calls == []


def test_item_preview_reads_only_selected_and_never_rasters(env):
    c = client(env)
    ids = {i["path"]: i["id"] for i in c.get(BASE + "/CP02", headers=AUTH).json()["items"]}
    url = BASE + "/CP02/item/"
    assert c.get(url + ids["scientific/tables/scenes.csv"]).status_code == 403
    t = c.get(url + ids["scientific/tables/scenes.csv"], headers=AUTH).json()
    assert t["kind"] == "table" and t["columns"] == ["a", "b"] and t["gates"][0]["id"] == "CP02-C1"
    assert env.calls == ["scientific/tables/scenes.csv"]
    env.calls.clear()
    assert c.get(url + ids["scientific/period/NDVI.tif"], headers=AUTH).json()["kind"] == "binary"
    r = c.get(url + ids["records/lineage.json"], headers=AUTH).json()
    assert r["kind"] == "text" and '"a": 1' in r["text"] and r["gates"] == []
    assert env.calls == []
    f = c.get(url + ids["scientific/period/NDVI.tif"] + "/file", headers=AUTH)
    assert f.content == b"tif" and "attachment" in f.headers["content-disposition"]
    assert f.headers["content-type"] == "application/octet-stream" and env.calls == ["scientific/period/NDVI.tif"]
    assert c.get(url + "0" * 32, headers=AUTH).status_code == 404


def test_download_keeps_cache_lease_until_response_ends(env, tmp_path, monkeypatch):
    from thermalis.objectstore.cache import ObjectCache

    cache = ObjectCache(tmp_path / "cache", 1 << 20)
    monkeypatch.setattr(V, "_stores", lambda s: (None, cache))
    seen = []
    orig = R.FileResponse.__call__

    async def spy(self, scope, receive, send):
        seen.append(set(cache._leased()))
        await orig(self, scope, receive, send)
    monkeypatch.setattr(R.FileResponse, "__call__", spy)
    c = client(env)
    ids = {i["path"]: i["id"] for i in c.get(BASE + "/CP02", headers=AUTH).json()["items"]}
    rel = "scientific/period/NDVI.tif"
    assert c.get(f"{BASE}/CP02/item/{ids[rel]}/file", headers=AUTH).content == b"tif"
    assert seen == [{h(b"tif")}]                       # gönderim sırasında kira duruyor
    assert cache._leased() == set()                    # yanıt bitince bırakıldı

    def fail(*a, **k):
        raise OSError("synthetic")
    monkeypatch.setattr(V._derived(), "materialize", staticmethod(fail))
    assert c.get(f"{BASE}/CP02/item/{ids[rel]}/file", headers=AUTH).status_code == 503
    assert cache._leased() == set()                    # hata yolunda da sızmaz


def test_stale_flag_is_reported_not_hidden(env):
    env.flags = [{"key": "x"}]
    assert client(env).get(BASE + "/CP02", headers=AUTH).json()["stale"] is True


def test_tampered_figure_rejected(env):
    c = client(env)
    fid = c.get(BASE + "/CP02", headers=AUTH).json()["figures"][0]["locales"]["tr"]
    real = env.files[MAPDIR + "tr-TR_screen_preview.png"]
    D = V._derived()
    orig = D.materialize

    def tamper(*a, **k):
        res = orig(*a, **k)
        open(res["path"], "wb").write(real + b"x")
        return res
    D.materialize = staticmethod(tamper)
    try:
        assert c.get(f"{BASE}/CP02/figure/{fid}", headers=AUTH).status_code == 502
    finally:
        D.materialize = staticmethod(orig)
