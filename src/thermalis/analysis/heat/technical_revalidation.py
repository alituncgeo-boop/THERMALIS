"""Append-only, evidence-bound CP00 technical compatibility attestation.

Never changes accepted entries, result identities, scientific input pins or publications.
A candidate requires an explicit local registration decision. Unregistered, corrupt,
offline or changed dependency records fail closed to the original basis.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from ..stale import evaluate

SCOPE = "CRS_AND_GRID_COMPATIBILITY_ONLY_NO_SCIENTIFIC_ACCEPTANCE"


def _hash_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _json_bytes(v: Any) -> bytes:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _root(analysis_root: Path, city_id: str) -> Path:
    return Path(analysis_root) / "HEAT" / city_id / "registry" / "technical_revalidations"


def _overlay(entry: dict, current: dict, candidate: dict, city_id: str) -> dict | None:
    if (candidate.get("base_entry_id"), candidate.get("base_identity_sha256"), candidate.get("base_manifest_sha256")) != (
        entry.get("entry_id"), entry.get("identity_sha256"), entry.get("manifest_sha256")):
        return None
    if candidate.get("schema") != "heat_cp00_product_revalidation_candidate_v1":
        return None
    basis = entry["basis"]
    deltas = candidate["deltas"]
    from .cp00 import load_city
    allowed_sources = load_city(city_id)["sources"]["landsat_l2sp_st"]["datasets"]
    fields = {(d["product"], d["field"], d["key"]) for d in deltas}
    if len(deltas) != 3 or not any(fields == {
        ("CP00.crs_registry", "decisions", f"{city_id}/OD-2"),
        ("CP00.crs_registry", "sources", source), ("CP00.grids", "sources", source)
    } for source in allowed_sources):
        return None
    out = deepcopy(basis)
    # Require readable current fingerprints, exact old and new values, before making any replacement.
    for d in deltas:
        p, f, k = d["product"], d["field"], d["key"]
        if basis["products"][p][f][k] != d["from_value"] or current["products"][p][f][k] != d["to_value"]:
            return None
        out["products"][p][f][k] = deepcopy(d["to_value"])
    return out


def _verify_evidence(candidate: dict, directory: Path) -> bool:
    required = {"revalidation_evidence.json", "prior_current_geometry_evidence.json",
                "hd02_version_delta_evidence.json", "hd02_lattice_scope.json"}
    evidence = candidate.get("evidence") or {}
    if set(evidence) != required:
        return False
    return all(_hash_bytes((directory / name).read_bytes()) == checksum for name, checksum in evidence.items())


def effective_basis(analysis_root: Path, city_id: str, entry: dict, current: dict) -> tuple[dict, str | None]:
    """Return original basis unless an exact, intact, registered attestation applies."""
    basis = entry.get("basis") or {}
    root = _root(analysis_root, city_id)
    matches = []
    for path in sorted(root.glob("*.json")):
        try:
            packet = json.loads(path.read_bytes())
            candidate = packet["candidate"]
            key = _hash_bytes(_json_bytes(candidate))
            if path.stem != key or packet.get("candidate_sha256") != key or packet.get("scope") != SCOPE:
                continue
            if packet.get("state") != "REGISTERED_TECHNICAL_REVALIDATION":
                continue
            # Evidence is stored with the append-only record and rechecked on every use.
            if not _verify_evidence(candidate, root / key):
                continue
            out = _overlay(entry, current, candidate, city_id)
            if out is not None:
                matches.append((out, key))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return matches[0] if len(matches) == 1 else (basis, None)


def register(analysis_root: Path, city_id: str, entry: dict, current: dict, path: Path, *, scope: str) -> str:
    """Create a separate technical record only after explicit scope confirmation.
    Existing result registry remains byte-for-byte unchanged.
    """
    if scope != SCOPE:
        raise ValueError("technical_scope_confirmation_required")
    candidate = json.loads(path.read_bytes())
    if candidate.get("status") != "TECHNICALLY_VALIDATED_PENDING_REGISTRATION_AND_OWNER_SCOPE_CONFIRMATION":
        raise ValueError("unexpected_candidate_state")
    if not _verify_evidence(candidate, path.parent):
        raise ValueError("evidence_integrity_failure")
    out = _overlay(entry, current, candidate, city_id)
    if out is None:
        raise ValueError("current_dependencies_do_not_match_attestation")
    before = evaluate(entry["basis"], current)
    after = evaluate(out, current)
    if after["stale"] or any(v["unverifiable"] for v in after["products"].values()):
        raise ValueError("additional_changed_or_unverifiable_dependency")
    if {(r["product"], r["code"]) for r in before["reasons"]} != {
        ("CP00.crs_registry", "owner_decision_changed"), ("CP00.crs_registry", "source_version_changed"),
        ("CP00.grids", "source_version_changed")}:
        raise ValueError("unexpected_lifecycle_reasons")
    key = _hash_bytes(_json_bytes(candidate))
    root = _root(analysis_root, city_id)
    root.mkdir(parents=True, exist_ok=True)
    dst = root / key
    dst.mkdir(exist_ok=True)
    # Copy evidence first (exclusive create); record last. Interrupted transfer cannot activate overlay.
    for name, checksum in candidate["evidence"].items():
        data = (path.parent / name).read_bytes()
        try:
            with (dst / name).open("xb") as f:
                f.write(data)
        except FileExistsError:
            if _hash_bytes((dst / name).read_bytes()) != checksum:
                raise ValueError("existing_evidence_conflict")
    packet = {"state": "REGISTERED_TECHNICAL_REVALIDATION", "scope": scope,
              "candidate_sha256": key, "candidate": candidate}
    record = root / (key + ".json")
    try:
        with record.open("xb") as f:
            f.write(_json_bytes(packet))
    except FileExistsError:
        if record.read_bytes() != _json_bytes(packet):
            raise ValueError("existing_attestation_conflict")
    return key


def main() -> None:
    from . import lifecycle, basis
    from .data_client import HttpDataSource
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--analysis-root", type=Path, required=True)
    p.add_argument("--city", required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--data-url", required=True)
    p.add_argument("--confirm-scope", choices=[SCOPE], required=True)
    args = p.parse_args()
    entry = lifecycle.accepted_cp00(args.analysis_root, args.city)
    cur = basis.cp00_current(entry["basis"], city_id=args.city, source=HttpDataSource(args.data_url))
    print(register(args.analysis_root, args.city, entry, cur, args.candidate, scope=args.confirm_scope))


if __name__ == "__main__":
    main()
