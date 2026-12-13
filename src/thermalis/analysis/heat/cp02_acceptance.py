"""CP02 sahip kabulünün kayda bağlanması: karşılaştırma kısıt kaydı, değişmez kabul kaydı, kabul kaydı girdisi.

Sahip kararı (ör. CP02-FINALIZATION-01) bu modülde ÜRETİLMEZ: çağıran kararın kimliğini, kanalını ve sınırlılıklarını
verir. Modül yalnız (1) kabul edilen yürütmeyi, aylık/yıllık uzantıyı ve sunum kaydını SHA ile doğrular, (2) tüketicinin
kapalı-başarısız uygulayacağı karşılaştırma kısıtlarını (DATA ``thermalis.derived-restrictions/1``) kabul edilmiş
kayıtlardan türetir (yeni kural yok), (3) kabul kaydını yalnız-oluştur yazar ve (4) kayıt girdisini aday → teknik
doğrulama → sahip kararı sırasıyla işler. Yayın yapılmaz.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from ..accepted import AcceptedRegistry
from . import cp02_temporal as T
from .contracts import canonical_json, sha256_file

ACCEPTANCE_SCHEMA = "thermalis.analysis.heat.cp02-acceptance/1"
RESTRICTIONS_SCHEMA = "thermalis.derived-restrictions/1"
GATE_ID = "CP02-C1"
GATE_RULE = ("products spanning processing regimes may be compared only if every regime pair has V4 PASS; trend, "
             "physical-change and causal use are never permitted (fail closed)")


class AcceptanceError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _json(p: Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _verified_member(run: Path, man: dict[str, Any], rel: str) -> Path:
    f = next((x for x in man["files"] if x["path"] == rel), None)
    p = run / rel
    if f is None or not p.is_file() or sha256_file(p) != f["sha256"]:
        raise AcceptanceError("run_member_integrity_failure", rel)
    return p


def _member(regs: Iterable[str], *, kind: str, index: str, domain_wide: bool, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "index": index, "regimes_present": sorted(set(regs)), "trend_permitted": False,
            "physical_change_inference_permitted": False, "domain_wide_estimate_permitted": bool(domain_wide), **extra}


def build_restrictions(run: Path, run_manifest_sha256: str, ext_dir: Path, ext_manifest_sha256: str) -> dict[str, Any]:
    """Paket üye yolu (``scientific/...``) → kısıt kaydı: sahne, dönem, aylık ve yıllık indeks rasterleri. Rejimler ve
    V4 durumları kabul edilmiş yürütmenin kayıtlarından; dönem ürünlerinin kısıtları yürütmenin kendi
    ``downstream_restrictions`` alanından (yeniden hesaplanmaz, birebir taşınır)."""
    run = Path(run)
    if sha256_file(run / "manifest.json") != run_manifest_sha256:
        raise AcceptanceError("run_manifest_integrity_failure", run.name)
    man = _json(run / "manifest.json")
    v4 = _json(_verified_member(run, man, "validation/V4_regime_consistency.json"))
    v4_status = {k: v["status"] for k, v in (v4.get("contrasts") or {}).items()}
    recs = _json(_verified_member(run, man, "evidence/results.json"))["records"]
    scenes = {s["product_id"]: s for s in _json(_verified_member(run, man, "evidence/scene_metrics.json"))["scenes"]}
    members: dict[str, dict[str, Any]] = {}
    for s in scenes.values():
        for o in s["outputs"]:
            if o.get("index"):
                members[f"scientific/{o['path']}"] = _member([s["regime"]], kind="scene", index=o["index"],
                                                             domain_wide=False, product_id=s["product_id"])
    for r in recs:
        if r["identity"]["subtask_id"] != "spectral_period":
            continue
        dr = r.get("downstream_restrictions")
        if not dr or not dr.get("regimes_present") or dr.get("trend_permitted") is not False \
                or dr.get("physical_change_inference_permitted") is not False:
            raise AcceptanceError("period_restrictions_missing", r["result_id"])
        v = next(o for o in r["outputs"] if o.get("item") == "spectral_period")
        members[f"scientific/{v['path']}"] = _member(
            dr["regimes_present"], kind="period", index=r["identity"]["quantity"],
            domain_wide=bool(dr["domain_wide_estimate_permitted"]), period=r["identity"]["parameters"]["period"],
            cross_regime_comparison_permitted=dr.get("cross_regime_comparison_permitted"))
    ext = T.verify_extension(ext_dir, ext_manifest_sha256)
    if ext["source"]["run_manifest_sha256"] != run_manifest_sha256:
        raise AcceptanceError("extension_not_bound_to_run", ext["extension_id"])
    if ext["v4_status"] != v4_status:
        raise AcceptanceError("extension_v4_status_mismatch", ext["extension_id"])
    for p in ext["products"]:
        dr = p["downstream_restrictions"]
        v = next(o for o in p["outputs"] if o["role"] == "value")
        members[f"scientific/temporal/{v['path']}"] = _member(
            dr["regimes_present"], kind=p["kind"], index=p["index"], domain_wide=bool(dr["domain_wide_estimate_permitted"]),
            year=p["year"], **({"month": p["month"]} if "month" in p else {}),
            cross_regime_comparison_permitted=dr.get("cross_regime_comparison_permitted"))
    return {"schema": RESTRICTIONS_SCHEMA, "gate_id": GATE_ID, "rule": GATE_RULE,
            "basis": {"run_id": run.name, "run_manifest_sha256": run_manifest_sha256,
                      "extension_id": ext["extension_id"], "extension_manifest_sha256": ext_manifest_sha256,
                      "v4_source": "validation/V4_regime_consistency.json"},
            "v4_status": v4_status, "forbidden_uses": ["trend", "physical_change", "causal_attribution"],
            "members": dict(sorted(members.items()))}


def _write_create_only(path: Path, body: Any) -> str:
    raw = (json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise AcceptanceError("record_exists_with_different_content", path.name)
        return sha256_file(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return sha256_file(path)


REQUIRED_RUN_MEMBERS = ("run_summary.json", "evidence/results.json", "evidence/scene_metrics.json",
                        "validation/V4_regime_consistency.json")


def record(analysis_root: Path, city_id: str, *, run_id: str, extension_id: str, presentation_id: str,
           expected_run_manifest_sha256: str, decision: dict[str, Any], limitations: list[str],
           recorded_at: str) -> dict[str, Any]:
    """Kısıt dosyasını ve kabul kaydını yazar (yalnız-oluştur; aynı içerik → idempotent), girdiyi kaydeder, teknik
    doğrulamayı işler ve sahip kararını (``decision``) bağlar. ``decision``: ``{"id", "decided_by", "channel",
    "decisions": [...], "fixed_recent_use", ...}`` — çağıranın verdiği sahip kararı; burada üretilmez.

    ``expected_run_manifest_sha256``: sahibin bağımsız olarak incelediği yürütme manifestinin kimliği (çağırandan;
    burada diskten HESAPLANMAZ). Diskteki manifest bu kimlikle eşleşmeli, zorunlu manifest üyeleri doğrulanmalı ve
    sunum kaydının kaynak manifest kimliği aynı olmalıdır; aksi halde kayıt geçişinden ÖNCE ret."""
    import re

    from ..presentation import heat_cp02 as PR

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", recorded_at or "") or not re.fullmatch(r"[a-z0-9_]+", city_id or ""):
        raise AcceptanceError("invalid_record_identity", {"recorded_at": recorded_at, "city_id": city_id})
    if not re.fullmatch(r"cp02-\d{8}T\d{6}Z-[0-9a-f]{6}", run_id or "") \
            or not re.fullmatch(r"temporal-[0-9a-f]{16}", extension_id or "") \
            or not re.fullmatch(r"pres-[0-9a-f]{16}", presentation_id or ""):
        raise AcceptanceError("invalid_record_identity", {"run_id": run_id, "extension_id": extension_id,
                                                          "presentation_id": presentation_id})
    if not isinstance(expected_run_manifest_sha256, str) \
            or not re.fullmatch(r"[0-9a-f]{64}", expected_run_manifest_sha256):
        raise AcceptanceError("expected_run_manifest_sha256_required")
    ar = Path(analysis_root)
    base = ar / "HEAT" / city_id / "CP02"
    run = base / "runs" / run_id
    mp = run / "manifest.json"
    if not mp.is_file() or sha256_file(mp) != expected_run_manifest_sha256:
        # iç tutarlı ama farklı (ikame) manifest → sahibin incelediği kimlik değil
        raise AcceptanceError("run_manifest_not_owner_reviewed", run_id)
    man_sha = expected_run_manifest_sha256
    run_man = _json(mp)
    for rel in REQUIRED_RUN_MEMBERS:
        _verified_member(run, run_man, rel)
    # özet yalnız manifestte kayıtlı SHA ile doğrulandıktan sonra güvenilir (sonradan değiştirilmiş durum → ret)
    summary = _json(_verified_member(run, run_man, "run_summary.json"))
    if summary.get("run_id") != run_id or summary.get("mode") != "production":
        raise AcceptanceError("run_not_production", run_id)
    if summary.get("implementation_acceptance") != "TECHNICAL_PASS":
        raise AcceptanceError("run_not_technical_pass", summary.get("implementation_acceptance"))
    ext_dir = T.default_out_root(ar, city_id) / run_id / extension_id
    ext_man_sha = sha256_file(ext_dir / "manifest.json")
    ext = T.verify_extension(ext_dir, ext_man_sha)
    pres_dir = PR.presentations_root(ar, city_id) / run_id / presentation_id
    try:
        pres_man = PR.verify(pres_dir)
    except PR.PresentationError as exc:
        raise AcceptanceError("presentation_integrity_failure", exc.code) from exc
    # sunum kaydı ancak sunum manifestinin üyesiyse SHA ile doğrulanmış sayılır
    if not any(f.get("path") == "presentation_record.json" for f in pres_man.get("files") or []):
        raise AcceptanceError("presentation_record_not_in_manifest", presentation_id)
    pres_rec = _json(pres_dir / "presentation_record.json")
    if pres_rec.get("run_id") != run_id or not pres_rec.get("maps_valid") or not pres_rec.get("complete"):
        raise AcceptanceError("presentation_not_valid", presentation_id)
    if pres_rec.get("presentation_id") != presentation_id \
            or (pres_rec.get("inputs") or {}).get("run_manifest_sha256") != expected_run_manifest_sha256:
        raise AcceptanceError("presentation_source_mismatch", presentation_id)
    pres_man_sha = sha256_file(pres_dir / "manifest.json")
    if not decision.get("id") or not decision.get("decided_by") or not decision.get("channel"):
        raise AcceptanceError("owner_decision_identity_required")
    lims = [x for x in limitations if isinstance(x, str) and x.strip()]
    if not lims:
        raise AcceptanceError("limitations_required")

    rest = build_restrictions(run, man_sha, ext_dir, ext_man_sha)
    rest_rel = f"HEAT/{city_id}/CP02/closure/cp02-comparison-restrictions-{recorded_at}.json"
    rest_sha = _write_create_only(ar / rest_rel, rest)
    entry_id = f"CP02:{run_id}"
    acc = {"schema": ACCEPTANCE_SCHEMA, "checkpoint": "CP02", "city_id": city_id, "recorded_at": recorded_at,
           "status": "OWNER_ACCEPTED_WITH_LIMITATIONS", "registry_state": "accepted_with_limitations",
           "decided_by": decision["decided_by"], "channel": decision["channel"], "owner_decision": decision,
           "accepted_run": {"entry_id": entry_id, "run_id": run_id, "manifest_sha256": man_sha, "manifest_verified": True,
                            "files": len(run_man["files"]),
                            "code_commit": (summary.get("git") or {}).get("commit"),
                            "method_record_sha256": summary.get("method_record_sha256"),
                            "validation_design_sha256": summary.get("validation_design_sha256"),
                            "implementation_acceptance": summary.get("implementation_acceptance")},
           "temporal_extension": {"extension_id": extension_id, "manifest_sha256": ext_man_sha,
                                  "products": len(ext["products"]),
                                  "accepted_period_products_reproduced": ext["verification"]["accepted_period_products_reproduced"]},
           "presentation": {"presentation_id": presentation_id, "manifest_sha256": pres_man_sha, "verified": True,
                            "principal_compositions": pres_rec["compositions"]["principal_compositions"],
                            "figure_class": pres_rec.get("figure_class")},
           "comparison_gate": {"id": GATE_ID, "rule": GATE_RULE,
                               "restrictions_file": {"path": rest_rel, "sha256": rest_sha,
                                                     "members": len(rest["members"])}},
           "v4_status": rest["v4_status"], "limitations": lims,
           "not_executed": {"r2_publication": "NOT_EXECUTED", "deletion": "NOT_EXECUTED", "merge_of_new_prs": "OWNER_GO_REQUIRED"}}
    acc_rel = f"HEAT/{city_id}/CP02/closure/cp02-acceptance-{recorded_at}.json"
    acc_sha = _write_create_only(ar / acc_rel, acc)

    reg = AcceptedRegistry(ar, "HEAT", city_id)
    recs = _json(_verified_member(run, run_man, "evidence/results.json"))["records"]
    inputs = sorted({canonical_json(i) for r in recs for i in (r.get("inputs") or [])})
    run_lims: list[str] = []
    for r in recs:
        for x in r.get("limitations") or []:
            if x not in run_lims:
                run_lims.append(x)
    basis = {"kind": "cp02_run", "cp00": summary.get("cp00"), "method_record_sha256": summary.get("method_record_sha256"),
             "validation_design_sha256": summary.get("validation_design_sha256"), "grid_id": summary.get("grid_id")}
    e = reg.register(checkpoint="CP02", run_id=run_id, run_dir=run.relative_to(ar).as_posix(), manifest_sha256=man_sha,
                     implementation_version=(summary.get("code") or {}).get("sha256"),
                     method_sha256=summary.get("method_sha256"), implementation=None,
                     computation_fingerprints=summary.get("computation_fingerprints") or [],
                     inputs=[json.loads(x) for x in inputs], limitations=run_lims, basis=basis,
                     production_mode=summary.get("mode"),
                     origin={"kind": "run", "presentation_id": presentation_id, "temporal_extension_id": extension_id},
                     by="system", channel="cp02_acceptance")
    if e["origin"].get("presentation_id") != presentation_id or e["origin"].get("temporal_extension_id") != extension_id:
        raise AcceptanceError("registered_entry_origin_mismatch", entry_id)
    evidence = {"checks": {"run_technical_pass": True, "production_mode": True, "maps_valid": True,
                           "temporal_extension_verified": True, "comparison_restrictions_complete": True},
                "presentation_id": presentation_id, "extension_id": extension_id}
    if e["state"] == "candidate":
        e = reg.technically_validate(entry_id, passed=True, evidence=evidence, by="system", channel="cp02_acceptance")
    if e["state"] == "technically_validated":
        e = reg.owner_decide(entry_id, decision="accept_with_limitations", decided_by=decision["decided_by"],
                             channel=decision["channel"], decision_ref=f"{acc_rel}#sha256={acc_sha}", limitations=lims,
                             note=decision["id"])
    elif e["state"] != "accepted_with_limitations":
        raise AcceptanceError("invalid_registry_state", e["state"])
    return {"entry": e, "acceptance_record": {"path": acc_rel, "sha256": acc_sha},
            "restrictions": {"path": rest_rel, "sha256": rest_sha, "members": len(rest["members"])}}


__all__ = ["AcceptanceError", "build_restrictions", "record", "GATE_ID"]
