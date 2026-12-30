import hashlib
import json
from copy import deepcopy

import pytest

from thermalis.analysis.heat.technical_revalidation import (
    SCOPE, effective_basis, register,
)
from thermalis.analysis.stale import evaluate
from thermalis.analysis.heat.cp00 import load_city

DATASET = load_city("istanbul")["sources"]["landsat_l2sp_st"]["datasets"][0]


@pytest.fixture
def case(tmp_path):
    old, new = {"version": "1", "content_id": "old"}, {"version": "2", "content_id": "new"}
    products = {
        "CP00.crs_registry": {"result_id": "crs0", "decisions": {"istanbul/OD-2": "old"}, "sources": {DATASET: old}},
        "CP00.grids": {"result_id": "grid0", "sources": {DATASET: old}},
    }
    entry = {"entry_id": "base", "identity_sha256": "identity", "manifest_sha256": "manifest", "basis": {"products": products}}
    current = deepcopy(entry["basis"])
    current["products"]["CP00.crs_registry"]["decisions"]["istanbul/OD-2"] = "new"
    for p in products:
        current["products"][p]["sources"][DATASET] = new
    evidence = {}
    for name in ("revalidation_evidence.json", "prior_current_geometry_evidence.json", "hd02_version_delta_evidence.json", "hd02_lattice_scope.json"):
        b = name.encode()
        (tmp_path / name).write_bytes(b)
        evidence[name] = hashlib.sha256(b).hexdigest()
    candidate = dict(schema="heat_cp00_product_revalidation_candidate_v1",
                     status="TECHNICALLY_VALIDATED_PENDING_REGISTRATION_AND_OWNER_SCOPE_CONFIRMATION",
                     base_entry_id="base", base_identity_sha256="identity", base_manifest_sha256="manifest", evidence=evidence,
                     deltas=[dict(product="CP00.crs_registry",field="decisions",key="istanbul/OD-2",from_value="old",to_value="new")] +
                     [dict(product=p,field="sources",key=DATASET,from_value=old,to_value=new) for p in products])
    path=tmp_path/"candidate.json";path.write_text(json.dumps(candidate))
    return tmp_path/"analysis", entry,current,path


def test_registration_is_separate_and_idempotent(case):
    root,e,cur,p=case
    before=deepcopy(e)
    assert evaluate(effective_basis(root,"istanbul",e,cur)[0],cur)["stale"]
    with pytest.raises(ValueError,match="technical_scope_confirmation_required"):
        register(root,"istanbul",e,cur,p,scope="wrong")
    k=register(root,"istanbul",e,cur,p,scope=SCOPE)
    assert register(root,"istanbul",e,cur,p,scope=SCOPE)==k
    b,key=effective_basis(root,"istanbul",e,cur)
    assert key==k and not evaluate(b,cur)["stale"]
    assert before==e


def test_failure_closed_on_new_source_decision_and_evidence(case):
    root,e,cur,p=case
    k=register(root,"istanbul",e,cur,p,scope=SCOPE)
    for changed in ("source","decision","offline"):
        new=deepcopy(cur)
        if changed=="source":
            new["products"]["CP00.grids"]["sources"][DATASET]["content_id"]="future"
        elif changed=="decision":
            new["products"]["CP00.crs_registry"]["decisions"]["istanbul/OD-2"]="future"
        else:
            new["products"]["CP00.grids"]["sources"]=None
        assert effective_basis(root,"istanbul",e,new)[1] is None
    wrong=deepcopy(e);wrong["identity_sha256"]="different"
    assert effective_basis(root,"istanbul",wrong,cur)[1] is None
    (root/"HEAT/istanbul/registry/technical_revalidations"/k/"hd02_lattice_scope.json").write_bytes(b"tampered")
    assert effective_basis(root,"istanbul",e,cur)[1] is None


def test_unrelated_future_implementation_change_not_cleared(case):
    root,e,cur,p=case
    for prod in e["basis"]["products"].values():
        prod["implementation"]={"sha256":"same"}
    for prod in cur["products"].values():
        prod["implementation"]={"sha256":"same"}
    register(root,"istanbul",e,cur,p,scope=SCOPE)
    cur["products"]["CP00.grids"]["implementation"]["sha256"]="future"
    b,_=effective_basis(root,"istanbul",e,cur)
    assert evaluate(b,cur)["stale"]

def test_out_of_role_source_cannot_be_registered(case):
    root, entry, current, path = case
    candidate = json.loads(path.read_text())
    for d in candidate["deltas"]:
        if d["field"] == "sources":
            d["key"] = "unrelated-source"
    path.write_text(json.dumps(candidate))
    with pytest.raises(ValueError, match="current_dependencies_do_not_match_attestation"):
        register(root, "istanbul", entry, current, path, scope=SCOPE)
