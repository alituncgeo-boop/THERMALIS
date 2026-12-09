"""CP01 kimlik mimarisi: bağımlılık kapsamlı sahne kimliği + köprü, sahip hücre geçersizleştirmesi (CP01-D5),
kartografik paket başvurusu (yeniden çizim yok, yeniden etiketleme yok). Sentetik; gerçek veri kullanılmaz."""
from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest

from thermalis.analysis.heat import computation_identity as CI
from thermalis.analysis.heat import cp01
from thermalis.analysis.heat import landsat_l2 as L2
from thermalis.analysis.heat import pixel_quality as PQ
from thermalis.analysis.presentation import heat_cp01_production as PP

# ---- bağımlılık kapsamlı kimlik -------------------------------------------------------------------------------------

MOD = '''from . import landsat_l2 as L2
from .contracts import fingerprint
K = 3
def helper(x):
    return x + K
def unrelated():
    return 1
def analyse_scene(b):
    return helper(L2.f(b))
class CP01Run:
    def read_scene(self):
        return self._decode()
    def _decode(self):
        return fingerprint(1)
    def _write_scene_outputs(self):
        return self.scene_spec()
    def scene_spec(self):
        return unrelated()
    def lifecycle(self):
        return 0
'''


def _reader(**over):
    files = {"cp01.py": MOD, "landsat_l2.py": "def f(b):\n    return b\n", "contracts.py": "def fingerprint(x):\n    return x\n"}
    files.update(over)
    return lambda rel: files[rel]


def _fp(read):
    return CI.scoped_fingerprint(read, "CP01.scene_lst")["sha256"]


def test_scoped_identity_closure_and_boundary():
    u = CI.scoped_units(_reader(), "CP01.scene_lst")
    assert {"cp01.py:analyse_scene", "cp01.py:helper", "cp01.py:K", "cp01.py:CP01Run.read_scene",
            "cp01.py:CP01Run._decode", "cp01.py:CP01Run._write_scene_outputs", "landsat_l2.py", "contracts.py"} <= set(u)
    assert "cp01.py:CP01Run.scene_spec" not in u and "cp01.py:unrelated" not in u and "cp01.py:CP01Run.lifecycle" not in u


def test_scoped_identity_sensitivity():
    base = _fp(_reader())
    # kapsam dışı değişiklik (yaşam döngüsü, kimlik sınırı, ilgisiz fonksiyon) kimliği değiştirmez
    assert _fp(_reader(**{"cp01.py": MOD.replace("return 0", "return 9")})) == base
    assert _fp(_reader(**{"cp01.py": MOD.replace("return 1\n", "return 2\n")})) == base
    # bilimsel bağımlılıklar değiştirir: yardımcı, sabit, geçişli yöntem, yerel modül
    assert _fp(_reader(**{"cp01.py": MOD.replace("x + K", "x - K")})) != base
    assert _fp(_reader(**{"cp01.py": MOD.replace("K = 3", "K = 4")})) != base
    assert _fp(_reader(**{"cp01.py": MOD.replace("fingerprint(1)", "fingerprint(2)")})) != base
    assert _fp(_reader(**{"landsat_l2.py": "def f(b):\n    return -b\n"})) != base
    assert _fp(_reader(**{"cp01.py": MOD.replace("\n", "\r\n")})) == base     # satır sonu bağımsız


def test_bridge_maps_only_exact_scoped_identity(monkeypatch):
    legacy = {"scope": "thermalis/analysis/heat", "files": 24, "sha256": "ab" * 32}
    sha = _fp(_reader())
    monkeypatch.setattr(CI, "load_registry", lambda: {"entries": [{"node": "CP01.scene_lst", "scoped_sha256": sha,
                                                                    "code": legacy}]})
    assert CI.code_identity("CP01.scene_lst", _reader()) == legacy
    changed = CI.code_identity("CP01.scene_lst", _reader(**{"landsat_l2.py": "def f(b):\n    return 0\n"}))
    assert changed != legacy and changed["scope"] == "dependency_scoped:CP01.scene_lst"


def test_repository_bridge_entries_are_well_formed():
    reg = CI.load_registry()
    assert reg["schema"] == CI.SCHEMA
    for e in reg["entries"]:
        assert e["node"] in CI.NODES and len(e["scoped_sha256"]) == 64
        assert e["evidence"]["recorded_package_dirty"] is False and len(e["evidence"]["recorded_commit"]) == 40


# ---- CP01-D5 hücre geçersizleştirmesi -------------------------------------------------------------------------------

def _bands(seed=11, shape=(29, 31)):
    rng = np.random.default_rng(seed)
    b = {"ST_B10": rng.integers(40000, 50000, shape).astype(np.uint16),
         "QA_PIXEL": np.full(shape, 21824, np.uint16), "QA_RADSAT": np.zeros(shape, np.uint16),
         "ST_QA": rng.integers(100, 400, shape).astype(np.int16), "ST_CDIST": rng.integers(50, 500, shape).astype(np.int16),
         "ST_EMIS": np.full(shape, 9800, np.int16), "ST_EMSD": np.full(shape, 50, np.int16)}
    b["QA_PIXEL"][:3, :] = np.uint16((1 << 3) | (3 << 8))    # bazı bulutlu hücreler
    return b


def _decision(rows, cols):
    return {"decision": PQ.DECISION_ID, "rows": np.asarray(rows), "cols": np.asarray(cols), "cells": len(rows),
            "cells_sha256": "cd" * 32, "reason_code": "test", "member_sha256": {}}


def test_owner_invalidation_invariants():
    b = _bands()
    fp = np.ones(b["ST_B10"].shape, bool)
    m0, d0 = cp01.analyse_scene(b, fp, cell_area_m2=900.0)
    rows, cols = [10, 11, 20, 28], [5, 6, 30, 0]
    m1, d1 = PQ.analyse(cp01.analyse_scene, b, fp, _decision(rows, cols), cell_area_m2=900.0)
    mask = np.zeros(fp.shape, bool)
    mask[rows, cols] = True
    assert m0["profiles"]["Q0"]["valid_cells"] - m1["profiles"]["Q0"]["valid_cells"] == 4
    for p in ("Q0", "Q1", "Q2"):
        assert not PQ.profile_valid(d1["reasons"], p)[mask].any()
    assert ((d1["reasons"][mask] & PQ.OWNER_INVALIDATED) != 0).all()
    assert ((d1["reasons"][~mask] & PQ.OWNER_INVALIDATED) == 0).all()
    assert (d1["reasons"][mask] & ~PQ.OWNER_INVALIDATED == d0["reasons"][mask]).all()   # özgün nedenler korunur
    assert np.isnan(d1["lst"][mask]).all()
    assert np.array_equal(d1["lst"][~mask].view(np.uint32), d0["lst"][~mask].view(np.uint32))
    assert not d1["st_fill"][mask].any()                       # kaynak dolgu olarak sayılmaz
    assert m1["exclusive_q0_invalidation_in_opportunity"]["OWNER_INVALIDATED"] == 4
    assert all(m1["reconciliation"].values())
    oi = m1["owner_invalidation"]
    assert oi["cells"] == 4 and oi["bit"] == PQ.OWNER_INVALIDATED_BIT
    assert oi["original_lst_degC"]["min"] == pytest.approx(float(np.nanmin(d0["lst"][mask])))


def test_owner_invalidation_requires_q0_valid_cells():
    b = _bands()
    with pytest.raises(PQ.PixelDecisionError) as e:
        PQ.analyse(cp01.analyse_scene, b, np.ones(b["ST_B10"].shape, bool), _decision([0], [0]), cell_area_m2=900.0)
    assert e.value.code == "pixel_decision_cells_not_q0_valid"


def test_owner_bit_does_not_collide_with_source_reasons():
    assert all(int(v) != int(PQ.OWNER_INVALIDATED) for v in L2.BIT.values())


def _decisions_file(tmp_path, *, cells_sha=None, grid="g1", n=2):
    rec = {"product_id": "P1", "grid_id": grid, "rows": [1, 2], "cols": [3, 4]}
    f = tmp_path / "HEAT" / "cells.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(rec), encoding="utf-8")
    sha = cells_sha or hashlib.sha256(f.read_bytes()).hexdigest()
    return {"decisions": {"CP01-D5": {"status": "ACCEPTED", "products": [
        {"product_id": "P1", "member_sha256": {"ST_B10": "a"}, "cells": n, "reason_code": "x",
         "cells_file": {"path": "HEAT/cells.json", "sha256": sha}}]}}}


def test_decision_load_binds_file_grid_count_and_member(tmp_path):
    got = PQ.load(_decisions_file(tmp_path), tmp_path, "g1")
    assert got["P1"]["cells"] == 2 and list(got["P1"]["rows"]) == [1, 2]
    for kw, code in (({"cells_sha": "0" * 64}, "pixel_decision_cells_integrity"),
                     ({"grid": "other"}, "pixel_decision_grid_or_product_mismatch"),
                     ({"n": 3}, "pixel_decision_cell_count_mismatch")):
        with pytest.raises(PQ.PixelDecisionError) as e:
            PQ.load(_decisions_file(tmp_path, **kw), tmp_path, "g1")
        assert e.value.code == code
    recs = [{"product_id": "P1", "eligible": True, "members": {"ST_B10": {"sha256": "b"}}}]
    with pytest.raises(PQ.PixelDecisionError) as e:
        PQ.check_identity(recs, got)
    assert e.value.code == "pixel_decision_identity_conflict"
    recs[0]["members"]["ST_B10"]["sha256"] = "a"
    PQ.check_identity(recs, got)
    recs[0]["eligible"] = False
    with pytest.raises(PQ.PixelDecisionError):
        PQ.check_identity(recs, got)
    assert PQ.load({"decisions": {}}, tmp_path, "g1") == {}


# ---- kartografik paket başvurusu ------------------------------------------------------------------------------------

def _manifest(group, art_id, sha, commit):
    return {"engine": {"id": "e", "backend": {"m": "1"}, "source_control": {"commit": commit, "tree_state": "clean"}},
            "identity": {"scientific": {"id": "s"}, "presentation": {"id": art_id},
                         "artifacts": [{"artifact_id": art_id, "file": "en.png", "sha256": sha}]},
            "presentation_basis": {"comparison_group": group, "font": "f"}, "comparison_group": group,
            "exports": [{"file": "en.png", "validation": {"id": art_id}}], "captions": {"en": "c"}}


def test_bundle_signature_separates_collection_provenance_from_render():
    a = _manifest({"maps": ["x", "y", "z"]}, "art:1", "aa", "c1")
    b = _manifest({"maps": ["x", "y"]}, "art:2", "aa", "c2")
    assert PP._bundle_signature(a) == PP._bundle_signature(b)
    c = _manifest({"maps": ["x", "y"]}, "art:2", "bb", "c2")
    assert PP._bundle_signature(a) != PP._bundle_signature(c)     # eser baytı farklı → eşdeğer değil
    d = _manifest({"maps": ["x"]}, "art:1", "aa", "c1")
    d["captions"]["en"] = "other"
    assert PP._bundle_signature(a) != PP._bundle_signature(d)


def test_bundle_signature_hosting_run_is_provenance_only_when_content_pinned():
    def man(run, sha="s1", fp="f1"):
        m = _manifest({"maps": ["x"]}, "art:1", "aa", "c1")
        ti = {"ident": {"run_id": run, "result_id": "HEAT:r1", "computation_fingerprint": fp, "artifact_sha256": sha}}
        m["identity"]["scientific"] = {"id": f"sci:{run}", "thematic_input": ti}
        m["inputs"] = [json.loads(json.dumps(ti))]
        m.setdefault("presentation_basis", {})["scientific_id"] = f"sci:{run}"
        return m
    assert PP._bundle_signature(man("run-a")) == PP._bundle_signature(man("run-b"))
    assert PP._bundle_signature(man("run-a")) != PP._bundle_signature(man("run-b", sha="s2"))   # içerik farklı
    assert PP._bundle_signature(man("run-a")) != PP._bundle_signature(man("run-b", fp="f2"))    # hesap farklı
    unpinned = man("run-a")
    unpinned["inputs"][0]["ident"].pop("artifact_sha256")
    other = man("run-b")
    other["inputs"][0]["ident"].pop("artifact_sha256")
    assert PP._bundle_signature(unpinned) != PP._bundle_signature(other)   # sabitlenmemişse run_id korunur


def _write(p, data: bytes):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_referenced_asset_resolution_and_verification(tmp_path):
    proot = tmp_path / "presentations"
    old = proot / "run-a" / "pres-old"
    f = _write(old / "maps" / "previews" / "m1" / "pres_1" / "en_screen_preview.png", b"png-bytes")
    new = proot / "run-b" / "pres-new"
    new.mkdir(parents=True)
    ref_path = "run-a/pres-old/maps/previews/m1/pres_1/en_screen_preview.png"
    (new / "manifest.json").write_text(json.dumps({"files": [], "referenced_files": [{"path": ref_path, **f}]}),
                                       encoding="utf-8")
    entry = {"map_id": "m1", "render": {"bundle": "previews/m1/pres_1"},
             "reference": {"collection": "run-a/pres-old", "bundle": "maps/previews/m1/pres_1"}}
    p, want = PP.asset(new, entry, "en_screen_preview.png")
    assert p.read_bytes() == b"png-bytes" and want == f["sha256"]
    PP.verify(new)
    (old / "maps" / "previews" / "m1" / "pres_1" / "en_screen_preview.png").write_bytes(b"tampered")
    with pytest.raises(PP.PresentationError) as e:
        PP.verify(new)
    assert e.value.code == "presentation_integrity_failure"
    bad = {**entry, "reference": {"collection": "../../..", "bundle": "x"}}
    p, _ = PP.asset(new, bad, "en_screen_preview.png")
    assert not p.is_file()


def test_engine_check_rejects_unknown_commit():
    assert PP.engine_unchanged_since("") is False
    assert PP.engine_unchanged_since("0" * 40) is False
