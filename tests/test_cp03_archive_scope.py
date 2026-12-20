import copy
import hashlib

import pytest

from thermalis.analysis import derived_package as dp

RUN_ID = "run-test-001"
MAN_SHA = "a" * 64
PRES_SHA = "b" * 64
PRES_ID = "pres-0123456789abcdef"
EXCLUDED = [
    "diagnostics/temporal_p90_historical_Q0.tif",
    "evidence/aggregate_counts.json",
]
ALLOWED = sorted(dp._CP03_ALLOWED_PATHS)
RASTERS = list(dp._CP03_RASTER_PATHS)


def _row(path):
    return {
        "path": path,
        **({"class": "PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION"} if path == EXCLUDED[0] else {}),
        "sha256": hashlib.sha256(path.encode()).hexdigest(),
        "bytes": len(path) + 1,
    }


def make():
    man = {
        "run_id": RUN_ID,
        "derived_access": {
            "classification": "RESTRICTED",
            "redistribution": "not_permitted",
        },
        "files": [_row(p) for p in ALLOWED + EXCLUDED],
    }
    entry = {
        "state": "accepted_with_limitations",
        "run_id": RUN_ID,
        "manifest_sha256": MAN_SHA,
        "origin": {"presentation_id": PRES_ID},
    }
    acc = {
        "status": "ACCEPTED_WITH_LIMITATIONS",
        "run_id": RUN_ID,
        "archive_scope": {
            "decision_id": "D03",
            "run_manifest_sha256": MAN_SHA,
            "presentation_id": PRES_ID,
            "presentation_manifest_sha256": PRES_SHA,
            "access_class": "RESTRICTED",
            "redistribution": "not_permitted",
            "approved": True,
            "paths": list(ALLOWED),
        },
        "presentation": {"manifest_sha256": PRES_SHA, "presentation_id": PRES_ID},
    }
    gates = [
        {"id": "CP03-C1", "enforcement": "comparison_restricted", "applies_to": ["scientific/" + p for p in RASTERS]}
    ]
    return man, acc, entry, gates


def run(man, acc, entry, gates):
    return dp._cp03_scope(man, acc, entry, gates)


def test_counts():
    assert len(RASTERS) == 20
    assert len(ALLOWED) == 30


def test_positive_returns_exact_rows_without_local_only():
    man, acc, entry, gates = make()
    before = copy.deepcopy(man)
    rows = run(man, acc, entry, gates)
    assert [r["path"] for r in rows] == ALLOWED
    assert rows == [r for r in before["files"] if r["path"] in dp._CP03_ALLOWED_PATHS]
    assert not {r["path"] for r in rows} & set(EXCLUDED)
    assert man == before


def test_gate_scope_order_independent():
    man, acc, entry, gates = make()
    gates[0]["applies_to"].reverse()
    assert len(run(man, acc, entry, gates)) == 30


def _m_man(f):
    return lambda m, a, e, g: f(m)


def _m_acc(f):
    return lambda m, a, e, g: f(a)


def _m_scope(f):
    return lambda m, a, e, g: f(a["archive_scope"])


def _m_entry(f):
    return lambda m, a, e, g: f(e)


def _m_gate(f):
    return lambda m, a, e, g: f(g)


def _set(d, k, v):
    d[k] = v


def _drop_row(m, path):
    m["files"] = [r for r in m["files"] if r["path"] != path]


def _swap_path(m, old, new):
    for r in m["files"]:
        if r["path"] == old:
            r["path"] = new


CASES = {
    "man_class": _m_man(lambda m: _set(m["derived_access"], "classification", "PUBLIC")),
    "man_redistribution": _m_man(lambda m: _set(m["derived_access"], "redistribution", "permitted")),
    "man_run_empty": _m_man(lambda m: _set(m, "run_id", "")),
    "entry_state": _m_entry(lambda e: _set(e, "state", "accepted")),
    "entry_run": _m_entry(lambda e: _set(e, "run_id", "other")),
    "entry_sha_empty": _m_entry(lambda e: _set(e, "manifest_sha256", "")),
    "entry_sha_upper": _m_entry(lambda e: _set(e, "manifest_sha256", "A" * 64)),
    "entry_sha_short": _m_entry(lambda e: _set(e, "manifest_sha256", "a" * 63)),
    "entry_pres_upper": _m_entry(lambda e: _set(e["origin"], "presentation_id", PRES_ID.upper().replace("0", "A"))),
    "entry_pres_short": _m_entry(lambda e: _set(e["origin"], "presentation_id", PRES_ID[:15])),
    "acc_status": _m_acc(lambda a: _set(a, "status", "ACCEPTED")),
    "acc_run": _m_acc(lambda a: _set(a, "run_id", "other")),
    "scope_missing": _m_acc(lambda a: a.pop("archive_scope")),
    "scope_decision": _m_scope(lambda s: _set(s, "decision_id", "D04")),
    "scope_approved_truthy": _m_scope(lambda s: _set(s, "approved", "yes")),
    "scope_not_approved": _m_scope(lambda s: _set(s, "approved", False)),
    "scope_class": _m_scope(lambda s: _set(s, "access_class", "PUBLIC")),
    "scope_redistribution": _m_scope(lambda s: _set(s, "redistribution", "permitted")),
    "scope_run_sha": _m_scope(lambda s: _set(s, "run_manifest_sha256", "c" * 64)),
    "scope_pres_id": _m_scope(lambda s: _set(s, "presentation_id", "fedcba9876543210")),
    "scope_pres_sha_empty": _m_scope(lambda s: _set(s, "presentation_manifest_sha256", "")),
    "scope_pres_sha_mismatch": _m_scope(lambda s: _set(s, "presentation_manifest_sha256", "d" * 64)),
    "pres_missing": _m_acc(lambda a: a.pop("presentation")),
    "pres_id_mismatch": _m_acc(lambda a: _set(a["presentation"], "presentation_id", "fedcba9876543210")),
    "pres_sha_mismatch": _m_acc(lambda a: _set(a["presentation"], "manifest_sha256", "d" * 64)),
    "paths_not_list": _m_scope(lambda s: _set(s, "paths", tuple(s["paths"]))),
    "paths_missing": _m_scope(lambda s: s["paths"].pop()),
    "paths_extra": _m_scope(lambda s: s["paths"].append("extra.json")),
    "paths_duplicate": _m_scope(lambda s: s["paths"].append(s["paths"][0])),
    "paths_dup_replacing": _m_scope(lambda s: s["paths"].__setitem__(0, s["paths"][1])),
    "paths_include_excluded": _m_scope(lambda s: s["paths"].append(EXCLUDED[0])),
    "paths_include_aggregate": _m_scope(lambda s: s["paths"].append(EXCLUDED[1])),
    "manifest_missing_allowed": _m_man(lambda m: _drop_row(m, "run_summary.json")),
    "manifest_missing_local_only": _m_man(lambda m: _drop_row(m, EXCLUDED[0])),
    "manifest_missing_aggregate": _m_man(lambda m: _drop_row(m, EXCLUDED[1])),
    "manifest_unexpected": _m_man(lambda m: m["files"].append(_row("extra/unknown.tif"))),
    "manifest_duplicate": _m_man(lambda m: m["files"].append(copy.deepcopy(m["files"][0]))),
    "manifest_duplicate_excluded": _m_man(lambda m: m["files"].append(copy.deepcopy(m["files"][-1]))),
    "manifest_traversal": _m_man(lambda m: _swap_path(m, "run_summary.json", "../run_summary.json")),
    "row_extra_key": _m_man(lambda m: m["files"][0].update(extra=1)),
    "row_missing_key": _m_man(lambda m: m["files"][0].pop("bytes")),
    "row_bad_sha": _m_man(lambda m: m["files"][0].update(sha256="xyz")),
    "row_upper_sha": _m_man(lambda m: m["files"][0].update(sha256="A" * 64)),
    "row_bool_bytes": _m_man(lambda m: m["files"][0].update(bytes=True)),
    "row_negative_bytes": _m_man(lambda m: m["files"][0].update(bytes=-1)),
    "row_not_dict": _m_man(lambda m: m["files"].append("x")),
    "files_not_list": _m_man(lambda m: _set(m, "files", {})),
    "gate_absent": _m_gate(lambda g: g.clear()),
    "gate_duplicate": _m_gate(lambda g: g.append(copy.deepcopy(g[0]))),
    "gate_missing_raster": _m_gate(lambda g: g[0]["applies_to"].remove("scientific/" + RASTERS[0])),
    "gate_missing_prefix": _m_gate(lambda g: g[0]["applies_to"].__setitem__(0, RASTERS[0])),
    "gate_extra": _m_gate(lambda g: g[0]["applies_to"].append("evidence/checks.json")),
    "gate_extra_excluded": _m_gate(lambda g: g[0]["applies_to"].append(EXCLUDED[0])),
    "gate_duplicate_entry": _m_gate(lambda g: g[0]["applies_to"].append("scientific/" + RASTERS[0])),
    "gate_duplicate_replacing": _m_gate(lambda g: g[0]["applies_to"].__setitem__(1, RASTERS[1] if g[0]["applies_to"][1] != RASTERS[1] else RASTERS[2])),
    "gate_applies_not_list": _m_gate(lambda g: g[0].update(applies_to="scientific/")),
    "gate_not_list": lambda m, a, e, g: None,
}


@pytest.mark.parametrize("name", [n for n in CASES if n != "gate_not_list"])
def test_negative_cases(name):
    man, acc, entry, gates = make()
    CASES[name](man, acc, entry, gates)
    with pytest.raises(dp.PackageError) as ei:
        run(man, acc, entry, gates)
    text = str(ei.value)
    assert "release_not_eligible" in text or "cp03_" in text
    assert "cp03_" in text


def test_gates_must_be_list():
    man, acc, entry, gates = make()
    with pytest.raises(dp.PackageError):
        run(man, acc, entry, tuple(gates))


@pytest.mark.parametrize("bad", [None, [], "x"])
def test_non_dict_inputs(bad):
    man, acc, entry, gates = make()
    with pytest.raises(dp.PackageError):
        run(bad, acc, entry, gates)
    with pytest.raises(dp.PackageError):
        run(man, bad, entry, gates)
    with pytest.raises(dp.PackageError):
        run(man, acc, bad, gates)


def test_other_gate_not_counted():
    man, acc, entry, gates = make()
    gates.append({"id": "other_gate", "applies_to": ["x"]})
    assert len(run(man, acc, entry, gates)) == 30

@pytest.mark.parametrize("label", [None, "PUBLIC", ""])
def test_p90_class_required(label):
    m, a, e, g = make()
    row = next(x for x in m["files"] if x["path"] == EXCLUDED[0])
    if label is None:
        row.pop("class")
    else:
        row["class"] = label
    with pytest.raises(dp.PackageError):
        run(m, a, e, g)
