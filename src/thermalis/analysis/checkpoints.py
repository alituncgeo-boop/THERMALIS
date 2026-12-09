"""Çalıştırılabilir checkpoint kaydı (ANALYSIS LAB, HEAT).

Rakip bir kayıt DEĞİLDİR: checkpoint kimliği, başlığı, hattı, sonuç aileleri ve bilimsel bağımlılıklar
``heat/resources/methodology.json`` (``dependencies.Graph``) kaynağından gelir. ``checkpoint_implementations.json`` yalnız
uygulanmış checkpoint'lerin uygulama bildirimini taşır (çalıştırıcı sınıf, hesap modülleri, G/Ç sözleşmesi, yürütme
kipleri, doğrulama, sonuç keşfi, sunum yetenekleri, sahip kabulü kaynağı, yayın kısıtları, ürün bağımlılıkları).
Bildirimi olmayan checkpoint ``unimplemented`` olarak gösterilir ve çalıştırılamaz.

Uygulama kimliği (``implementation_identity``): bildirilen hesap modüllerinin (CRLF normalize) SHA-256'ları + şehir
yapılandırmasının ilgili bölümleri. Paket çapındaki ``code_fingerprint``'ten farklı olarak ürün düzeyindedir: başka bir
checkpoint'in modülü değişince bu checkpoint'in uygulama kimliği değişmez.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
from pathlib import Path
from typing import Any

from .heat.contracts import fingerprint
from .heat.dependencies import Graph, load_methodology

HEAT_DIR = Path(__file__).resolve().parent / "heat"
RESOURCES = HEAT_DIR / "resources"
IMPL_FILE = RESOURCES / "checkpoint_implementations.json"
REPO_PREFIX = "src/thermalis/analysis/heat/"
EXECUTION_MODES = ("initial", "update", "full", "resume")


class CheckpointError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _norm(b: bytes) -> str:
    return hashlib.sha256(b.replace(b"\r\n", b"\n")).hexdigest()


def _git_blob(commit: str, rel: str) -> bytes | None:
    if not commit or not all(c in "0123456789abcdef" for c in commit.lower()):
        raise CheckpointError("invalid_commit", commit)
    try:
        r = subprocess.run(["git", "show", f"{commit}:{REPO_PREFIX}{rel}"], cwd=HEAT_DIR, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def read_resource(rel: str, commit: str | None = None) -> bytes | None:
    if commit is None:
        p = HEAT_DIR / rel
        return p.read_bytes() if p.is_file() else None
    return _git_blob(commit, rel)


def city_sections_hash(city_id: str, spec: dict[str, Any], commit: str | None = None) -> str | None:
    raw = read_resource(f"resources/cities/{city_id}.json", commit)
    if raw is None:
        return None
    cfg = json.loads(raw.decode("utf-8"))
    if "include" in spec:
        sub = {k: cfg.get(k) for k in spec["include"]}
    else:
        sub = {k: v for k, v in cfg.items() if k not in set(spec.get("exclude", []))}
    return fingerprint(sub)


def decision_hashes(refs: list[str], city_id: str, commit: str | None = None) -> dict[str, str | None]:
    """``{city}/OD-2`` biçimli karar başvuruları → kararın kanonik içerik özeti (yoksa None)."""
    out: dict[str, str | None] = {}
    cache: dict[str, dict[str, Any] | None] = {}
    for ref in refs:
        r = ref.replace("{city}", city_id)
        stem, did = r.split("/", 1)
        if stem not in cache:
            raw = read_resource(f"resources/owner_decisions/{stem}.json", commit)
            cache[stem] = json.loads(raw.decode("utf-8")) if raw is not None else None
        rec = cache[stem]
        d = (rec or {}).get("decisions", {}).get(did)
        out[r] = fingerprint(d) if d is not None else None
    return out


class CheckpointRegistry:
    def __init__(self, analysis_id: str = "HEAT", methodology: dict[str, Any] | None = None,
                 implementations: dict[str, Any] | None = None):
        if analysis_id != "HEAT":
            raise CheckpointError("analysis_not_implemented", analysis_id)
        self.analysis_id = analysis_id
        self.methodology = methodology or load_methodology()
        self.graph = Graph(self.methodology)
        impl = implementations or json.loads(IMPL_FILE.read_text(encoding="utf-8"))
        self.impl: dict[str, dict[str, Any]] = impl["implementations"]
        self.order = [c["id"] for c in self.methodology["checkpoints"]]
        for cp in self.impl:
            if cp not in self.order:
                raise CheckpointError("implementation_for_unknown_checkpoint", cp)

    # ---- kimlik ve yapı -------------------------------------------------------------------------------------------
    def families(self, cp: str) -> list[str]:
        return [n["id"] for n in self.methodology["nodes"] if n["cp"] == cp]

    def prerequisites(self, cp: str) -> list[str]:
        """Zorunlu node bağımlılıklarından türetilen önkoşul checkpoint'ler (yöntem grafiği; elle yazılmaz)."""
        fam = set(self.families(cp))
        pre: set[str] = set()
        for e in self.graph.edges:
            if e.target in fam and e.ref.startswith("node:") and e.kind == "mandatory":
                up = self.graph.nodes[e.ref.split(":", 1)[1]]["cp"]
                if up != cp:
                    pre.add(up)
        return sorted(pre, key=self.order.index)

    def get(self, cp: str) -> dict[str, Any]:
        meta = next((c for c in self.methodology["checkpoints"] if c["id"] == cp), None)
        if meta is None:
            raise CheckpointError("checkpoint_not_found", cp)
        impl = self.impl.get(cp)
        return {"id": cp, "analysis_id": self.analysis_id, "title": meta["title"], "line": meta.get("line"),
                "methodology": {"document": self.methodology["methodology"]["document"],
                                "dated": self.methodology["methodology"]["dated"],
                                "registry_schema": self.methodology["schema"]},
                "families": self.families(cp), "prerequisites": self.prerequisites(cp),
                "implemented": impl is not None,
                "implementation": ({k: v for k, v in impl.items() if k != "products"} if impl else None),
                "products": sorted((impl or {}).get("products", {})),
                "execution_modes": (impl or {}).get("execution_modes", []),
                "status": "implemented" if impl else "unimplemented"}

    def checkpoints(self) -> list[dict[str, Any]]:
        return [self.get(cp) for cp in self.order]

    def require_implemented(self, cp: str) -> dict[str, Any]:
        impl = self.impl.get(cp)
        if impl is None:
            self.get(cp)  # bilinmeyen kimlik → checkpoint_not_found
            raise CheckpointError("checkpoint_not_implemented", cp)
        return impl

    def runner(self, cp: str) -> Any:
        r = self.require_implemented(cp)["runner"]
        if not r["module"].startswith("thermalis.analysis."):
            raise CheckpointError("runner_module_not_allowed", r["module"])
        return getattr(importlib.import_module(r["module"]), r["class"])

    def products(self, cp: str) -> dict[str, dict[str, Any]]:
        return self.require_implemented(cp).get("products", {})

    # ---- uygulama kimliği -----------------------------------------------------------------------------------------
    def implementation_identity(self, cp: str, *, city_id: str, commit: str | None = None,
                                modules_key: str = "computation_modules") -> dict[str, Any]:
        impl = self.require_implemented(cp)
        files: dict[str, str | None] = {}
        for rel in impl.get(modules_key, []):
            raw = read_resource(rel, commit)
            files[rel] = _norm(raw) if raw is not None else None
        if modules_key == "computation_modules":
            files[f"resources/cities/{city_id}.json#sections"] = city_sections_hash(
                city_id, impl.get("city_config_sections", {}), commit)
        return {"modules": modules_key, "files": files, "sha256": fingerprint(files), "commit": commit,
                "complete": all(v is not None for v in files.values())}

    def shared_identity(self, cp: str, commit: str | None = None) -> dict[str, Any]:
        impl = self.require_implemented(cp)
        files = {rel: (_norm(b) if (b := read_resource(rel, commit)) is not None else None)
                 for rel in impl.get("shared_modules", [])}
        return {"files": files, "sha256": fingerprint(files)}
