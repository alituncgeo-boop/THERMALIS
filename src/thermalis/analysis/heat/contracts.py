"""HEAT sonuç ve yeniden üretilebilirlik sözleşmesi (CP00-F).

Dört kimlik birbirinden ayrıdır ve birbirinin yerine kullanılmaz:

1. **computation identity** (``computation_fingerprint``): bilimsel hesap kimliği; kanonik girdi parmak izleri, üst sonuç
   kimlikleri, yöntem/parametre, mekânsal ve zamansal tanımlar, kod ve ortam parmak izinden türetilir. Zaman damgası,
   geçici yol, makineye özgü mutlak yol ve sunum dili GİRMEZ.
2. **run identity** (``run_id``): tek bir yürütme; zaman damgası içerir, hesap kimliğini değiştirmez.
3. **output content identity**: üretilen dosyaların SHA-256'sı (manifest).
4. **publication identity**: kalıcı yayın kimliği. CP00'da yayın YOKTUR (``None``).

Kanonik serileştirme: UTF-8, Unicode NFC, sıralı anahtarlar, boşluksuz ayırıcılar; sonlu olmayan sayılar reddedilir;
``-0.0`` → ``0.0``; float değerleri Python ``repr`` (en kısa gidiş-dönüş) biçimindedir; ``1`` (int) ve ``1.0`` (float)
farklı değerlerdir (tip bilgisi korunur).
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

CONTRACT = "thermalis.analysis.heat.result/1"
CANONICAL_SCHEMA = "thermalis.analysis.canonical-json/1"

# Yöntem belgesindeki statü sözlüğü (bölüm C). Kalite boyutları ayrı alanlarda tutulur; tek statüye sıkıştırılmaz.
STATUSES = ("NOT_RUN", "PASS", "PASS_WITH_LIMITATIONS", "EXPERIMENTAL", "INSUFFICIENT_EVIDENCE",
            "BLOCKED_MISSING_DATA", "BLOCKED_VALIDATION", "FAILED_QA", "NOT_APPLICABLE", "STALE")
EVIDENCE_KINDS = ("observation", "derived", "model_estimate", "scenario", "experimental", "unsupported")
APPROVAL_STATES = ("PENDING_OWNER_REVIEW", "OWNER_ACCEPTED_WITH_CONDITIONS", "OWNER_APPROVED", "OWNER_REJECTED")
PUBLICATION_STATES = ("NOT_PUBLISHED", "PUBLISHED")
# Belirsizlik temsili (AGENTS.md): not_applicable ≠ missing ≠ 0.
UNCERTAINTY_MARKERS = ("unknown", "unverified", "not_applicable", "missing", "pending_validation")


class CanonicalError(ValueError):
    """Kanonik serileştirmeye uygun olmayan değer (NaN, ±Inf, desteklenmeyen tip)."""


def _normalize(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalError("non_finite_number")
        return 0.0 if value == 0.0 else value  # -0.0 → 0.0
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise CanonicalError("non_string_key")
            nk = unicodedata.normalize("NFC", k)
            if nk in out:
                raise CanonicalError("duplicate_key_after_normalization")
            out[nk] = _normalize(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_normalize(v) for v in value]
    raise CanonicalError(f"unsupported_type:{type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Deterministik JSON metni (bkz. modül açıklaması)."""
    return json.dumps(_normalize(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# --- kod ve ortam parmak izleri -----------------------------------------------------------------------------------

PACKAGE_DIR = Path(__file__).resolve().parent


def code_fingerprint(root: Path = PACKAGE_DIR) -> dict[str, Any]:
    """Muhafazakâr kod parmak izi: HEAT analiz paketindeki tüm ``.py`` ve ``.json`` dosyalarının içerik özeti.

    Belge veya arayüz değişikliği kimliği değiştirmez; paket içi her değişiklik değiştirir (anlamsal izolasyon henüz
    savunulabilir değil). Dosya yolları paket köküne göre göreli ve ``/`` ayırıcılıdır (makineden bağımsız).
    Satır sonları normalize edilir (Windows/Ubuntu checkout farkı kimliği değiştirmez).
    """
    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in (".py", ".json") and "__pycache__" not in p.parts:
            data = p.read_bytes().replace(b"\r\n", b"\n")
            files[p.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
    return {"scope": "thermalis/analysis/heat", "files": len(files), "sha256": fingerprint(files)}


def environment_fingerprint() -> dict[str, Any]:
    """Hesap sonucunu etkileyebilecek kütüphane sürümleri ve işletim sistemi ailesi (makine adı, kullanıcı, yol YOK)."""
    from osgeo import gdal, ogr, osr

    import numpy

    env = {
        "python": platform.python_version(),
        "os_family": platform.system(),
        "gdal": gdal.__version__,
        "proj": ".".join(str(f()) for f in (osr.GetPROJVersionMajor, osr.GetPROJVersionMinor, osr.GetPROJVersionMicro)),
        "geos": ".".join(str(f()) for f in (ogr.GetGEOSVersionMajor, ogr.GetGEOSVersionMinor, ogr.GetGEOSVersionMicro)),
        "numpy": numpy.__version__,
    }
    return {"components": env, "sha256": fingerprint(env)}


def git_provenance(repo: Path | None = None) -> dict[str, Any]:
    """Tam git commit'i ve kirli çalışma ağacı bayrağı. Hesap kimliğine GİRMEZ; yalnız iz kaydıdır."""
    pkg = (repo or PACKAGE_DIR).parent  # thermalis/analysis
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=pkg, capture_output=True, text=True, timeout=20,
                                check=True).stdout.strip()
        # pathspec "." = cwd (analysis paketi); izlenmeyen (??) dosyalar da kirli sayılır
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", "."], cwd=pkg,
                                capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        return {"commit": commit, "analysis_package_dirty": status != "",
                "dirty_entries": len(status.splitlines()) if status else 0}
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "analysis_package_dirty": None, "note": "git_unavailable"}


# --- sonuç özellikleri ---------------------------------------------------------------------------------------------

VOLATILE_FIELDS = frozenset({"run_id", "started_at", "finished_at", "language", "labels", "output_paths", "work_dir",
                             "operator", "host"})


@dataclass(frozen=True)
class InputPin:
    """DATA kataloğundan çözülmüş, sabitlenmiş tek girdi. Kimlikler DATA'nın kendi kimlikleridir; yeni kimlik üretilmez."""

    dataset_id: str
    package_version: str
    dataset_version: str
    content_id: str | None
    package_id: str | None = None
    package_fingerprint_sha256: str | None = None
    item_id: str | None = None
    member: str | None = None
    member_sha256: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}

    def fingerprint_material(self) -> dict[str, Any]:
        if not self.content_id and not self.member_sha256:
            raise ValueError(f"missing_content_fingerprint:{self.dataset_id}")
        return self.as_dict()


@dataclass(frozen=True)
class ResultSpec:
    """Kanonik bilimsel sonuç tanımı. ``computation_fingerprint`` yalnız bilimsel olarak ilgili alanlardan türetilir."""

    analysis_id: str
    checkpoint_id: str
    subtask_id: str
    metric_id: str
    city_id: str
    quantity: str
    unit: str | None
    spatial_support: str
    evidence_kind: str
    inputs: tuple[InputPin, ...] = ()
    upstream_result_ids: tuple[str, ...] = ()
    method: dict[str, Any] = field(default_factory=dict)
    parameters: dict[str, Any] = field(default_factory=dict)
    grid_ref: str | None = None
    crs_ref: str | None = None
    boundary_version: str | None = None
    temporal: dict[str, Any] = field(default_factory=dict)
    model_id: str | None = None
    code: dict[str, Any] = field(default_factory=dict)
    environment: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.evidence_kind not in EVIDENCE_KINDS:
            raise ValueError(f"unknown_evidence_kind:{self.evidence_kind}")
        for k in (self.method, self.parameters, self.temporal):
            bad = VOLATILE_FIELDS.intersection(k)
            if bad:
                raise ValueError(f"volatile_field_in_identity:{sorted(bad)}")

    def identity_material(self) -> dict[str, Any]:
        return {
            "contract": CONTRACT,
            "analysis_id": self.analysis_id, "checkpoint_id": self.checkpoint_id, "subtask_id": self.subtask_id,
            "metric_id": self.metric_id, "model_id": self.model_id, "city_id": self.city_id,
            "quantity": self.quantity, "unit": self.unit, "spatial_support": self.spatial_support,
            "evidence_kind": self.evidence_kind,
            "inputs": sorted((p.fingerprint_material() for p in self.inputs), key=canonical_json),
            "upstream_result_ids": sorted(self.upstream_result_ids),
            "method": self.method, "parameters": self.parameters,
            "grid_ref": self.grid_ref, "crs_ref": self.crs_ref, "boundary_version": self.boundary_version,
            "temporal": self.temporal,
            "code_sha256": self.code.get("sha256"), "environment_sha256": self.environment.get("sha256"),
        }

    def computation_fingerprint(self) -> str:
        return fingerprint(self.identity_material())

    def result_id(self) -> str:
        """Okunabilir önek + hesap parmak izi. Aynı hesap her zaman aynı ``result_id``'yi verir."""
        return f"{self.analysis_id}:{self.city_id}:{self.checkpoint_id}:{self.subtask_id}:{self.computation_fingerprint()[:24]}"


def result_record(spec: ResultSpec, *, run_id: str, status: str, approval: str = "PENDING_OWNER_REVIEW",
                  publication: str = "NOT_PUBLISHED", outputs: Iterable[dict[str, Any]] = (),
                  coverage: dict[str, Any] | None = None, limitations: Iterable[str] = (),
                  validation: dict[str, Any] | None = None, license_note: str | None = None,
                  authorization: str | None = None, gate: dict[str, Any] | None = None) -> dict[str, Any]:
    """Kayıt: bilimsel statü, onay ve yayın ayrı alanlardır (tek statüye sıkıştırılmaz).

    ``gate``: ``acceptance.gates`` çıktısı. CP00 dışındaki her checkpoint için ZORUNLUDUR; tavanı aşan statü veya engelli
    sonucun sahip onayı reddedilir, zorunlu sınırlamalar kayda eklenir.
    """
    from .acceptance import AcceptanceGateError, enforce

    if status not in STATUSES:
        raise ValueError(f"unknown_status:{status}")
    if approval not in APPROVAL_STATES or publication not in PUBLICATION_STATES:
        raise ValueError("unknown_approval_or_publication_state")
    if gate is None and spec.checkpoint_id != "CP00":
        raise AcceptanceGateError(f"acceptance_gate_required:{spec.checkpoint_id}")
    limitations = enforce(gate, status, approval, list(limitations)) if gate is not None else list(limitations)
    return {
        "contract": CONTRACT,
        "result_id": spec.result_id(),
        "computation_fingerprint": spec.computation_fingerprint(),
        "run_id": run_id,
        "publication_id": None,
        "identity": spec.identity_material(),
        "inputs": [p.as_dict() for p in spec.inputs],
        "scientific_status": status,
        "approval_status": approval,
        "publication_status": publication,
        "coverage": coverage or {},
        "limitations": limitations,
        "acceptance_gate": ({"ceiling": gate["ceiling"], "approval_allowed": gate["approval_allowed"],
                             "constraints": gate["constraints"]} if gate is not None else None),
        "validation": validation or {"independent_validation": "not_available"},
        "license": license_note,
        "authorization": authorization,
        "outputs": list(outputs),
    }
