"""Kabul edilmiş sonuç kaydı (accepted-result registry) — checkpoint başına hangi yürütmenin güncel kullanım için
sahip tarafından kabul edildiğini kaydeder.

Yer: ``<analysis_root>/<ANALİZ>/<şehir>/registry/accepted_results.json`` (şema ``thermalis.analysis.accepted-results/1``).

İlkeler
* Atomik (geçici dosya + ``os.replace``), sürümlü (``registry_version`` her değişiklikte +1), eşzamanlılığa dayanıklı
  (süreçler arası özel kilit + isteğe bağlı ``expected_version`` karşılaştırması).
* Girdiler yalnız eklenir; kimlik alanları (çalıştırma, manifest SHA, yöntem sürümü, girdiler, sınırlılıklar, bağımlılık
  temeli) oluşturulduktan sonra değişmez ve ``identity_sha256`` ile her yüklemede doğrulanır. Değişebilen tek alanlar
  ``state``, ``owner_decision``, ``events`` (yalnız ekleme), ``stale_flags`` (yalnız ekleme) ve ``publications``
  (yalnız ekleme; türetilmiş DATA sürümleri, ``record_publication``).
* Onaylanmamış bir yürütme güncel kabulü ASLA kendiliğinden değiştirmez: ``current`` yalnız sahip kabulüyle değişir.
* Kabul, yayından ayrıdır: ``publication_status`` her zaman ayrı alandır ve bu modül onu değiştirmez.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable

from . import fsutil
from .heat.contracts import fingerprint

SCHEMA = "thermalis.analysis.accepted-results/1"
STATES = ("historical", "candidate", "technically_validated", "owner_accepted", "accepted_with_limitations",
          "rejected", "superseded", "stale")
ACCEPTED_STATES = ("owner_accepted", "accepted_with_limitations")
OWNER_DECISIONS = {"accept": "owner_accepted", "accept_with_limitations": "accepted_with_limitations",
                   "reject": "rejected"}
IDENTITY_FIELDS = ("entry_id", "checkpoint", "run_id", "run_dir", "manifest_sha256", "implementation_version",
                   "method_sha256", "implementation", "computation_fingerprints", "inputs", "limitations", "basis",
                   "production_mode", "created_at", "origin")


class RegistryError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def registry_dir(analysis_root: Path, analysis_id: str, city_id: str) -> Path:
    return Path(analysis_root) / analysis_id / city_id / "registry"


def _empty(analysis_id: str, city_id: str) -> dict[str, Any]:
    return {"schema": SCHEMA, "analysis_id": analysis_id, "city_id": city_id, "registry_version": 0,
            "entries": [], "current": {}}


def identity_sha(entry: dict[str, Any]) -> str:
    return fingerprint({k: entry.get(k) for k in IDENTITY_FIELDS})


class AcceptedRegistry:
    def __init__(self, analysis_root: Path, analysis_id: str, city_id: str):
        self.dir = registry_dir(analysis_root, analysis_id, city_id)
        self.path = self.dir / "accepted_results.json"
        self.lock = self.dir / ".accepted_results.lock"
        self.analysis_id, self.city_id = analysis_id, city_id
        self.analysis_root = Path(analysis_root)

    # ---- okuma ---------------------------------------------------------------------------------------------------
    def load(self) -> dict[str, Any]:
        reg = fsutil.read_json(self.path) or _empty(self.analysis_id, self.city_id)
        if reg.get("schema") != SCHEMA:
            raise RegistryError("unknown_registry_schema", reg.get("schema"))
        for e in reg["entries"]:
            if e.get("identity_sha256") != identity_sha(e):
                raise RegistryError("registry_integrity_failure", e.get("entry_id"))
        return reg

    def entry(self, entry_id: str) -> dict[str, Any]:
        e = next((x for x in self.load()["entries"] if x["entry_id"] == entry_id), None)
        if e is None:
            raise RegistryError("entry_not_found", entry_id)
        return e

    def entries(self, checkpoint: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.load()["entries"] if checkpoint is None or e["checkpoint"] == checkpoint]

    def current(self, checkpoint: str) -> dict[str, Any] | None:
        reg = self.load()
        eid = reg["current"].get(checkpoint)
        return next((e for e in reg["entries"] if e["entry_id"] == eid), None) if eid else None

    # ---- yazım ---------------------------------------------------------------------------------------------------
    def _mutate(self, fn: Any, expected_version: int | None = None) -> dict[str, Any]:
        with fsutil.locked(self.lock, "accepted-results", timeout_s=30.0):
            reg = self.load()
            if expected_version is not None and int(expected_version) != reg["registry_version"]:
                raise RegistryError("registry_version_conflict",
                                    {"expected": expected_version, "actual": reg["registry_version"]})
            out = fn(reg)
            reg["registry_version"] += 1
            fsutil.atomic_write_json(self.path, reg)
            return out if out is not None else reg

    def _event(self, e: dict[str, Any], reg: dict[str, Any], state: str, by: str, channel: str | None,
               note: str | None = None, **extra: Any) -> None:
        e["events"].append({"at": fsutil.now_utc(), "state": state, "by": by, "channel": channel, "note": note,
                            "registry_version": reg["registry_version"] + 1, **extra})

    def register(self, *, checkpoint: str, run_id: str, run_dir: str, manifest_sha256: str,
                 implementation_version: str | None, method_sha256: str | None, implementation: dict[str, Any] | None,
                 computation_fingerprints: list[str], inputs: list[dict[str, Any]], limitations: list[str],
                 basis: dict[str, Any], production_mode: str | None, state: str = "candidate",
                 origin: dict[str, Any] | None = None, by: str = "system", channel: str | None = None,
                 note: str | None = None) -> dict[str, Any]:
        """Yeni aday (veya tarihsel) girdi. Aynı çalıştırma iki kez kaydedilmez (manifest SHA aynıysa idempotent)."""
        if state not in ("candidate", "historical"):
            raise RegistryError("invalid_initial_state", state)
        if len(manifest_sha256 or "") != 64:
            raise RegistryError("manifest_sha256_required", run_id)

        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            eid = f"{checkpoint}:{run_id}"
            old = next((x for x in reg["entries"] if x["entry_id"] == eid), None)
            if old is not None:
                if old["manifest_sha256"] != manifest_sha256:
                    raise RegistryError("run_manifest_changed_since_registration", eid)
                return old
            e = {"entry_id": eid, "checkpoint": checkpoint, "run_id": run_id, "run_dir": run_dir,
                 "manifest_sha256": manifest_sha256, "implementation_version": implementation_version,
                 "method_sha256": method_sha256, "implementation": implementation,
                 "computation_fingerprints": sorted(computation_fingerprints), "inputs": inputs,
                 "limitations": list(limitations), "basis": basis, "production_mode": production_mode,
                 "created_at": fsutil.now_utc(), "origin": origin or {"kind": "run"},
                 "state": state, "owner_decision": None, "publication_status": "NOT_PUBLISHED",
                 "events": [], "stale_flags": []}
            e["identity_sha256"] = identity_sha(e)
            self._event(e, reg, state, by, channel, note)
            reg["entries"].append(e)
            return e
        return self._mutate(fn)

    def import_closure_acceptance(self, entry_id: str, *, closure_path: str, closure_sha256: str, status: str,
                                  decided_by: str, decided_at: str, limitations: list[str]) -> dict[str, Any]:
        """Önceden kayıtlı bir sahip kapanış kaydını (ör. CP00 kapanışı) DEĞİŞTİRMEDEN kayda bağlar: girdi
        ``accepted_with_limitations`` (veya kayıt ``OWNER_APPROVED`` ise ``owner_accepted``) olur. Kapanış dosyası
        yalnız yolu ve SHA-256'sı ile anılır. Aynı checkpoint için zaten güncel kabul varsa dokunulmaz."""
        if len(closure_sha256) != 64:
            raise RegistryError("closure_sha256_required")
        new_state = "owner_accepted" if status == "OWNER_APPROVED" else "accepted_with_limitations"

        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            e = self._find(reg, entry_id)
            if reg["current"].get(e["checkpoint"]):
                return e
            if e["state"] not in ("historical", "candidate"):
                raise RegistryError("invalid_transition", {"from": e["state"], "to": new_state})
            e["state"] = new_state
            e["owner_decision"] = {"decision": "closure_record", "decided_by": decided_by, "channel": "closure_record",
                                   "decision_ref": f"{closure_path}#sha256={closure_sha256}", "status": status,
                                   "limitations": limitations, "decided_at": decided_at, "note": None}
            self._event(e, reg, new_state, decided_by, "closure_record", "imported from closure record (unchanged)",
                        decision_ref=closure_path, closure_sha256=closure_sha256)
            reg["current"][e["checkpoint"]] = entry_id
            return e
        return self._mutate(fn)

    def technically_validate(self, entry_id: str, *, passed: bool, evidence: dict[str, Any], by: str = "system",
                             channel: str | None = None) -> dict[str, Any]:
        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            e = self._find(reg, entry_id)
            if e["state"] not in ("candidate",):
                raise RegistryError("invalid_transition", {"from": e["state"], "to": "technically_validated"})
            if passed:
                e["state"] = "technically_validated"
                self._event(e, reg, "technically_validated", by, channel, evidence=evidence)
            else:
                self._event(e, reg, "candidate", by, channel, "technical validation failed", evidence=evidence)
            return e
        return self._mutate(fn)

    def owner_decide(self, entry_id: str, *, decision: str, decided_by: str, channel: str, decision_ref: str,
                     limitations: Iterable[str] = (), note: str | None = None,
                     expected_version: int | None = None) -> dict[str, Any]:
        """Sahip kararı: kabul / sınırlılıklarla kabul / ret. Kabul yalnız teknik doğrulamadan geçmiş girdiye
        verilir; kabul edilen girdi checkpoint'in güncel kaydı olur, önceki güncel kayıt ``superseded`` olur."""
        if decision not in OWNER_DECISIONS:
            raise RegistryError("invalid_owner_decision", decision)
        if not decided_by or not decision_ref:
            raise RegistryError("owner_decision_identity_required")
        new_state = OWNER_DECISIONS[decision]
        lims = [x for x in limitations if isinstance(x, str) and x.strip()]
        if new_state == "accepted_with_limitations" and not lims:
            raise RegistryError("limitations_required")

        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            e = self._find(reg, entry_id)
            allowed = ("technically_validated",) if new_state in ACCEPTED_STATES else ("candidate", "technically_validated")
            if e["state"] not in allowed:
                raise RegistryError("invalid_transition", {"from": e["state"], "to": new_state})
            e["state"] = new_state
            e["owner_decision"] = {"decision": decision, "decided_by": decided_by, "channel": channel,
                                   "decision_ref": decision_ref, "limitations": lims, "note": note,
                                   "decided_at": fsutil.now_utc()}
            self._event(e, reg, new_state, decided_by, channel, note, decision_ref=decision_ref)
            if new_state in ACCEPTED_STATES:
                prev = reg["current"].get(e["checkpoint"])
                if prev and prev != entry_id:
                    p = self._find(reg, prev)
                    p["state"] = "superseded"
                    self._event(p, reg, "superseded", decided_by, channel, f"superseded by {entry_id}")
                reg["current"][e["checkpoint"]] = entry_id
            return e
        return self._mutate(fn, expected_version)

    def flag_stale(self, entry_id: str, reasons: list[dict[str, Any]], by: str = "system") -> dict[str, Any]:
        """Bayatlık bulgusunu kalıcı olarak işaretler (durumu değiştirmez; kabul ve geçmiş korunur)."""
        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            e = self._find(reg, entry_id)
            key = hashlib.sha256(repr(sorted((r.get("product"), r.get("code"), r.get("detail") and str(r.get("detail")))
                                             for r in reasons)).encode()).hexdigest()
            if not any(f["key"] == key for f in e["stale_flags"]):
                e["stale_flags"].append({"at": fsutil.now_utc(), "by": by, "key": key, "reasons": reasons})
            return e
        return self._mutate(fn)

    def record_publication(self, entry_id: str, *, dataset_id: str, version: str, release_id: str, provider: str,
                           bucket: str, published_at: str, by: str, channel: str | None = None) -> dict[str, Any]:
        """Doğrulanmış (commit'li) bir türetilmiş sürümü girdiye bağlar: ``publications[]`` yalnız-eklemedir ve
        kimlik özetine girmez. Yalnız kabul edilmiş güncel/kabul edilmiş girdiye; aynı sürüm iki kez eklenmez
        (aynı ``release_id`` → idempotent, farklı → çakışma). ``publication_status`` alanı bu modülde değişmez."""
        if len(release_id or "") != 64 or not dataset_id or not version or not by:
            raise RegistryError("publication_identity_required")

        def fn(reg: dict[str, Any]) -> dict[str, Any]:
            e = self._find(reg, entry_id)
            if e["state"] not in ACCEPTED_STATES:
                raise RegistryError("publication_requires_accepted_entry", e["state"])
            pubs = e.setdefault("publications", [])
            old = next((p for p in pubs if (p["dataset_id"], p["version"]) == (dataset_id, version)), None)
            if old is not None:
                if old["release_id"] != release_id:
                    raise RegistryError("publication_conflict", {"dataset_id": dataset_id, "version": version})
                return e
            pubs.append({"dataset_id": dataset_id, "version": version, "release_id": release_id,
                         "destination": {"provider": provider, "bucket": bucket}, "published_at": published_at,
                         "recorded_by": by, "recorded_at": fsutil.now_utc()})
            self._event(e, reg, e["state"], by, channel, "derived release recorded",
                        publication={"dataset_id": dataset_id, "version": version, "release_id": release_id})
            return e
        return self._mutate(fn)

    @staticmethod
    def _find(reg: dict[str, Any], entry_id: str) -> dict[str, Any]:
        e = next((x for x in reg["entries"] if x["entry_id"] == entry_id), None)
        if e is None:
            raise RegistryError("entry_not_found", entry_id)
        return e
