"""PKG-01 — türetilmiş yayın durumu (RT-H01…RT-H06, RT-H09).

Yayın durumu kabul kaydındaki ``publications[]`` ile DATA sürüm defterinden OKUMA ANINDA türetilir; sabit bir "yetkisiz"
ya da "yayımlandı" değeri yoktur. Kaynaklar çelişirse veya DATA okunamazsa ``unverified``. Kayıt dosyası okumayla
değişmez.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from thermalis.analysis.accepted import AcceptedRegistry
from thermalis.analysis.publication_state import STATES, derive_publication_state, owner_limitations

SRC = Path(__file__).resolve().parents[1] / "src" / "thermalis" / "analysis"
CITY = "istanbul"
RID = "a" * 64
DS = "THERMALIS_DERIVED/HEAT_CP01/ISTANBUL"


def _entry(state: str = "accepted_with_limitations", pubs: list | None = None, eid: str = "CP01:r1") -> dict:
    return {"entry_id": eid, "checkpoint": "CP01", "state": state, "publication_status": "NOT_PUBLISHED",
            "publications": pubs if pubs is not None else [{"dataset_id": DS, "version": "1.0.0", "release_id": RID,
                                                             "published_at": "2026-12-12T00:00:00Z",
                                                             "destination": {"provider": "r2", "bucket": "secret-bucket"}}]}


def _release(status: str = "authorized_current", rid: str = RID, eid: str = "CP01:r1", **kw) -> dict:
    r = {"dataset_id": DS, "version": "1.0.0", "release_id": rid, "status": status, "committed_at": "2026-12-12T00:00:00Z",
         "access_class": "RESTRICTED", "authorized_input": status == "authorized_current", "analysis_id": "HEAT",
         "checkpoint": "CP01", "city_id": CITY, "acceptance": {"entry_id": eid}, "gates": [{"id": "g1"}]}
    r.update(kw)
    return r


def _d(entry, releases):
    return derive_publication_state(entry, releases, analysis_id="HEAT", checkpoint="CP01", city_id=CITY)


# ---- RT-H01/H02: durum matrisi ------------------------------------------------------------------------------------
@pytest.mark.parametrize(("status", "state"), [("authorized_current", "published_current"),
                                               ("superseded", "published_superseded"),
                                               ("stale", "published_stale"), ("revoked", "revoked")])
def test_rt_h01_release_status_maps_to_publication_state(status: str, state: str) -> None:
    out = _d(_entry(), [_release(status)])
    assert out["state"] == state and out["mismatches"] == []
    assert out["release"]["version"] == "1.0.0" and out["release"]["restriction_gates"] == 1
    assert out["publication_status_at_registration"] == "NOT_PUBLISHED"  # tarihsel alan ayrı gösterilir


def test_rt_h02_acceptance_never_implies_publication() -> None:
    assert _d(_entry(pubs=[]), [])["state"] == "not_published"
    assert _d(_entry(pubs=[]), None)["state"] == "unverified"            # DATA okunamadı → yayımlanmadı da denemez
    assert _d(None, [_release()])["state"] == "no_accepted_result"
    assert _d(_entry(state="candidate"), [_release()])["state"] == "no_accepted_result"


@pytest.mark.parametrize(("releases", "code"), [
    (None, "data_authority_unavailable"),
    ([], "record_without_release"),
    ([_release(eid="CP01:other")], "release_bound_to_other_entry"),
    ([_release(version="2.0.0")], "record_release_identity_mismatch"),
    ([_release(), _release(rid="b" * 64)], "release_without_registry_record"),
    ([_release(), {"location": "x", "problem": "derived_mirror_tampered", "release_ref": f"{DS}@1.0.0"}], "release_unverifiable"),
    ([_release("historical")], "release_status_historical"),
])
def test_rt_h03_conflicting_or_missing_evidence_is_unverified(releases, code: str) -> None:
    out = _d(_entry(), releases)
    assert out["state"] == "unverified" and code in out["mismatches"]


def test_rt_h03_other_checkpoint_releases_are_ignored() -> None:
    other = _release(checkpoint="CP02", rid="c" * 64)
    assert _d(_entry(pubs=[]), [other])["state"] == "not_published"
    other_problem = {"problem": "derived_mirror_tampered", "release_ref": "THERMALIS_DERIVED/HEAT_CP02/ISTANBUL@1.0.0"}
    assert _d(_entry(pubs=[]), [other_problem])["state"] == "not_published"  # başka checkpoint'in sorunu


# ---- Codex PR #31 R1: doğrulanamayan yansı "yayımlanmadı" kanıtı değildir ------------------------------------------
@pytest.mark.parametrize(("problem", "code"), [
    ({"problem": "derived_mirror_tampered", "release_ref": f"{DS}@1.0.0"}, "release_unverifiable"),   # kanonik kimlik
    ({"problem": "derived_release_not_synced", "release_ref": None}, "release_problem_unscoped"),      # işaret okunamadı
    ({"problem": "JSONDecodeError"}, "release_problem_unscoped"),
    ({"location": "HEAT_CP01\\ISTANBUL\\1.0.0", "problem": "x", "release_ref": None}, "release_unverifiable"),
])
def test_unreadable_mirror_without_records_is_unverified_not_unpublished(problem: dict, code: str) -> None:
    out = _d(_entry(pubs=[]), [problem])
    assert out["state"] == "unverified" and code in out["mismatches"]


def test_canonical_dataset_id_matches_published_naming() -> None:
    from thermalis.analysis.publication_state import canonical_dataset_id

    assert canonical_dataset_id("HEAT", "CP01", CITY) == DS


def test_rt_h06_no_storage_identifiers_in_state() -> None:
    out = _d(_entry(), [_release()])
    blob = json.dumps(out)
    assert "secret-bucket" not in blob and "destination" not in blob and "r2" not in blob.replace("RESTRICTED", "")
    assert set(STATES) >= {out["state"]}


# ---- RT-H05: sabit durum metni yok -------------------------------------------------------------------------------
def test_rt_h05_no_static_publication_status_literals() -> None:
    api = (SRC / "api.py").read_text(encoding="utf-8")
    assert "NOT_AUTHORIZED" not in api
    decl = json.loads((SRC / "heat" / "resources" / "checkpoint_implementations.json").read_text(encoding="utf-8"))
    for cp, impl in decl["implementations"].items():
        assert "status" not in (impl.get("publication") or {}), cp
    for lang in ("tr", "en"):
        loc = json.loads((SRC.parents[2] / "frontend" / "src" / "i18n" / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
        assert "publication_not_authorized" not in loc["heat"]


def test_declaration_is_not_part_of_any_computation_identity() -> None:
    decl = json.loads((SRC / "heat" / "resources" / "checkpoint_implementations.json").read_text(encoding="utf-8"))
    for impl in decl["implementations"].values():
        for key in ("computation_modules", "normalization_modules"):
            assert "resources/checkpoint_implementations.json" not in impl.get(key, [])


# ---- RT-H04: sahip sınırlılıkları ve karar kaydı doğrulaması -------------------------------------------------------
def test_rt_h04_owner_limitations_verified_against_decision_record(tmp_path: Path) -> None:
    rec = tmp_path / "HEAT" / CITY / "CP01" / "closure" / "acc.json"
    rec.parent.mkdir(parents=True)
    rec.write_bytes(b'{"decision": "accept_with_limitations"}')
    sha = hashlib.sha256(rec.read_bytes()).hexdigest()
    e = {"owner_decision": {"limitations": ["L1", "L2"], "decision_ref": f"HEAT/{CITY}/CP01/closure/acc.json#sha256={sha}"}}
    assert owner_limitations(e, tmp_path) == {"limitations": ["L1", "L2"], "verification": "verified"}
    e["owner_decision"]["decision_ref"] = f"HEAT/{CITY}/CP01/closure/acc.json#sha256={'0' * 64}"
    assert owner_limitations(e, tmp_path)["verification"] == "sha_mismatch"
    e["owner_decision"]["decision_ref"] = f"HEAT/{CITY}/CP01/closure/missing.json#sha256={sha}"
    assert owner_limitations(e, tmp_path)["verification"] == "record_missing"
    e["owner_decision"]["decision_ref"] = f"../outside.json#sha256={sha}"
    assert owner_limitations(e, tmp_path)["verification"] == "unresolvable_ref"
    e["owner_decision"]["decision_ref"] = "owner message 2026-12-13"
    assert owner_limitations(e, tmp_path) == {"limitations": ["L1", "L2"], "verification": "unresolvable_ref"}
    assert owner_limitations({"owner_decision": None}, tmp_path)["verification"] == "no_decision"


# ---- RT-H09: API uçtan uca + kayıt dosyası değişmez -----------------------------------------------------------------
def _accepted_registry(root: Path) -> tuple[AcceptedRegistry, str]:
    reg = AcceptedRegistry(root, "HEAT", CITY)
    e = reg.register(checkpoint="CP01", run_id="cp01-20260101T000000Z-abcdef", run_dir="x", manifest_sha256="f" * 64,
                     implementation_version="2", method_sha256=None, implementation=None, computation_fingerprints=[],
                     inputs=[], limitations=["candidate note"], basis={}, production_mode="production")
    reg.technically_validate(e["entry_id"], passed=True, evidence={})
    rec = root / "HEAT" / CITY / "CP01" / "closure" / "acc.json"
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_bytes(b"{}")
    ref = f"HEAT/{CITY}/CP01/closure/acc.json#sha256={hashlib.sha256(b'{}').hexdigest()}"
    reg.owner_decide(e["entry_id"], decision="accept_with_limitations", decided_by="owner", channel="test",
                     decision_ref=ref, limitations=["owner limitation"])
    reg.record_publication(e["entry_id"], dataset_id=DS, version="1.0.0", release_id=RID, provider="r2",
                           bucket="secret-bucket", published_at="2026-12-12T00:00:00Z", by="owner")
    return reg, e["entry_id"]


def _client(root: Path, releases) -> TestClient:
    from thermalis.analysis.api import register

    app = FastAPI()

    def err(code: int, msg: str) -> Exception:
        return HTTPException(code, msg)

    register(app, analysis_root=lambda: root, error=err, verification_channel=lambda _r: None,
             derived_releases=releases)
    return TestClient(app, base_url="http://127.0.0.1")


def test_rt_h09_overview_derives_state_and_never_writes_registry(tmp_path: Path) -> None:
    reg, eid = _accepted_registry(tmp_path)
    path = tmp_path / "HEAT" / CITY / "registry" / "accepted_results.json"
    before = path.read_bytes()
    ov = _client(tmp_path, lambda: [_release(eid=eid)]).get(f"/api/analysis/v1/heat/{CITY}/overview").json()
    assert path.read_bytes() == before
    assert ov["publication"] == {"model": "derived_per_checkpoint", "data_authority": "available"}
    cp01 = next(c for c in ov["checkpoints"] if c["checkpoint"] == "CP01")
    assert cp01["publication"]["state"] == "published_current"
    assert cp01["owner_limitations"] == {"limitations": ["owner limitation"], "verification": "verified"}
    view = cp01["entries"][0]
    assert view["publication_status_at_registration"] == "NOT_PUBLISHED" and "publication_status" not in view
    assert view["publications"] == [{"dataset_id": DS, "version": "1.0.0", "release_id": RID,
                                     "published_at": "2026-12-12T00:00:00Z"}]
    assert "secret-bucket" not in json.dumps(ov)
    assert all(c["publication"]["state"] == "no_accepted_result" for c in ov["checkpoints"] if c["checkpoint"] != "CP01")


def test_rt_h09_unavailable_data_authority_is_unverified(tmp_path: Path) -> None:
    _accepted_registry(tmp_path)

    def boom():
        raise OSError("ledger unreadable")

    for provider in (boom, None):
        ov = _client(tmp_path, provider).get(f"/api/analysis/v1/heat/{CITY}/overview").json()
        cp01 = next(c for c in ov["checkpoints"] if c["checkpoint"] == "CP01")
        assert ov["publication"]["data_authority"] == "unavailable"
        assert cp01["publication"]["state"] == "unverified"
        assert cp01["publication"]["mismatches"] == ["data_authority_unavailable"]


def test_registry_view_separates_registration_notes_from_owner_limitations(tmp_path: Path) -> None:
    _accepted_registry(tmp_path)
    full = _client(tmp_path, lambda: []).get(f"/api/analysis/v1/heat/{CITY}/registry").json()
    e = full["entries"][0]
    assert e["registration_notes"] == ["candidate note"] and "limitations" not in e
    assert e["owner_decision"]["limitations"] == ["owner limitation"]
