"""Çıktı bundle'ı: atomik yazım, manifest (üç kimlik katmanı), ``validate_map_artifacts``.

Dizin: ``<out_root>/<sınıf dizini>/<map_id>/<presentation kimliği>/``; sınıf dizinleri ayrıdır
(production / synthetic_fixtures / previews). Bundle önce gizli bir hazırlık dizininde kurulur, sonra ``os.replace``
ile yerine konur (yarım bundle görünmez). Manifest mutlak yol, kullanıcı adı, belirteç veya imzalı URL içermez.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import numpy as np

from ..heat.contracts import fingerprint, sha256_file
from . import ENGINE_ID, ENGINE_VERSION, export, registry
from .errors import CartographyError

MANIFEST = "manifest.json"
SCHEMA = "thermalis.cartography.bundle/1"
CLASS_DIRS = {"production": "production", "synthetic_fixture": "synthetic_fixtures", "local_preview": "previews"}
ABS_PATH = re.compile(r"(?:^|[\s\"'])(?:[A-Za-z]:[\\/]|\\\\|/(?:home|Users|mnt|tmp|var)/)")
SECRET = re.compile(r"(?i)(x-amz-signature|x-amz-credential|sig=|token=|bearer\s|secret|password)")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def inside_git_repository(p: Path) -> bool:
    p = p.resolve()
    for q in (p, *p.parents):
        if (q / ".git").exists():
            return True
    return False


def _jsonable(o: Any) -> Any:
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Path):
        raise CartographyError("path_in_manifest")
    raise TypeError(type(o).__name__)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1, default=_jsonable, allow_nan=False) + "\n"


OLD_PREFIX = ".old-"


def recover_interrupted(map_dir: Path) -> list[str]:
    """Yarıda kalmış değiştirmeyi onarır: ``.old-<bundle>.<rastgele>`` dizini, hedef bundle yoksa (yeni bundle hiç
    yerine konmadıysa) kanonik yola geri taşınır; hedef varsa (yeni bundle tam olarak yerine konmuş) silinir."""
    done: list[str] = []
    if not map_dir.is_dir():
        return done
    for d in sorted(map_dir.iterdir()):
        if not (d.is_dir() and d.name.startswith(OLD_PREFIX)):
            continue
        target = d.name[len(OLD_PREFIX):].rsplit(".", 1)[0]
        if not target or "/" in target or "\\" in target or target.startswith("."):
            continue
        final = map_dir / target
        if not final.exists() and (d / MANIFEST).is_file():
            os.replace(d, final)
            done.append(f"restored:{target}")
        elif final.exists() and (final / MANIFEST).is_file():
            shutil.rmtree(d, ignore_errors=True)
            done.append(f"discarded_superseded:{target}")
    return done


def _confined(bundle_dir: Path, name: Any) -> Path | None:
    """Manifestteki dosya adı bundle'ın KENDİ düz dosyası olmalı: ayırıcı, nokta bileşeni, sürücü yok; çözümlenen
    yol bundle dizininin doğrudan çocuğu olmalı. Aksi hâlde None (doğrulama FAIL; dosya okunmaz)."""
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name \
            or ":" in name or name.startswith("."):
        return None
    p = (bundle_dir / name).resolve()
    return p if p.parent == bundle_dir.resolve() else None


class Stage:
    def __init__(self, out_root: Path, output_class: str, map_id: str, pres_id: str):
        if output_class not in CLASS_DIRS:
            raise CartographyError("invalid_output_class", output_class)
        self.root = Path(out_root)
        self.rel = Path(CLASS_DIRS[output_class]) / map_id / pres_id.replace(":", "_")
        self.final = self.root / self.rel
        self.tmp = self.final.parent / f".stg-{uuid.uuid4().hex[:12]}"
        self.tmp.mkdir(parents=True, exist_ok=False)
        recover_interrupted(self.final.parent)

    def path(self, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise CartographyError("invalid_artifact_name", name)
        p = self.tmp / name
        longest = max(len(str(p)), len(str(self.final / name)))
        if os.name == "nt" and longest >= 250:  # MAX_PATH (260) payı; sessiz G/Ç hatası yerine açık hata
            raise CartographyError("output_path_too_long", longest)
        return p

    def write_text(self, name: str, text: str) -> None:
        with open(self.path(name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def commit(self, manifest: dict[str, Any]) -> Path:
        text = dumps(manifest)
        for pat, code in ((ABS_PATH, "absolute_path_in_manifest"), (SECRET, "secret_like_value_in_manifest")):
            m = pat.search(text)
            if m:
                raise CartographyError(code, m.group(0)[:16])
        self.write_text(MANIFEST, text)
        old = None
        if self.final.exists():
            # ad hedefi taşır: süreç iki adım arasında durursa recover_interrupted eski bundle'ı geri koyar
            old = self.final.parent / f"{OLD_PREFIX}{self.final.name}.{uuid.uuid4().hex[:12]}"
            os.replace(self.final, old)
        try:
            os.replace(self.tmp, self.final)
        except BaseException:
            if old is not None and not self.final.exists():
                os.replace(old, self.final)  # geri al: önceki tam bundle kanonik yolunda kalır
            raise
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
        return self.rel

    def abort(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def source_control() -> dict[str, Any]:
    """Motor kodunun Git kaynağı: commit ve izlenen dosyaların temiz/kirli durumu (yalnız kayıt; sunum kimliğine
    girmez — kimlik zaten motor kodunun içerik parmak izini taşır). Zaman damgası, yol, uzak adres kaydedilmez."""
    import subprocess

    here = Path(__file__).resolve().parent
    rec: dict[str, Any] = {"commit": None, "tree_state": "unknown",
                           "basis": "git rev-parse HEAD; git status --porcelain --untracked-files=no (tracked files)"}
    try:
        def run(*args: str) -> str:
            return subprocess.run(["git", *args], cwd=here, capture_output=True, text=True, encoding="utf-8",
                                  timeout=20, check=True).stdout
        head = run("rev-parse", "HEAD").strip()
        if re.fullmatch(r"[0-9a-f]{40}", head):
            rec["commit"] = head
            rec["tree_state"] = "dirty" if run("status", "--porcelain", "--untracked-files=no").strip() else "clean"
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        rec["note"] = "git not available or engine not inside a git checkout"
    return rec


def manifest(*, spec: dict[str, Any], res: Any, mapping: Any, palette: dict[str, Any], palette_qa: dict[str, Any],
             special_sep: dict[str, Any], sheets: list[Any], artifacts: list[dict[str, Any]],
             captions: dict[str, Any], qa_summary: dict[str, Any], statuses: dict[str, Any], sci_id: str,
             pres_id: str, pres_basis: dict[str, Any], backend: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "engine": {"id": ENGINE_ID, "version": ENGINE_VERSION, "backend": backend, "source_control": source_control()},
        "identity": {
            "scientific": {"id": sci_id, **res.scientific_identity,
                           "note": "independent of style, layout, language and export format"},
            "presentation": {"id": pres_id, "basis_sha256": fingerprint(pres_basis),
                             "note": "changes with style, palette, classification, layout, language set or fonts"},
            "artifacts": [{k: a[k] for k in ("artifact_id", "file", "locale", "profile", "format", "dpi", "bytes",
                                             "sha256")} for a in artifacts],
        },
        "statuses": statuses,
        "map_spec": spec,
        "inputs": res.inputs,
        "coordinate_operations": res.operations,
        "access": res.access,
        "licenses": res.licenses,
        "attribution": res.attribution,
        "limitations": res.limitations,
        "acceptance_gates": res.gates,
        "symbology": {"mapping": mapping.as_record(), "mapping_id": mapping.mapping_id(),
                      "palette": registry.palette_ref(palette), "palette_qa": palette_qa,
                      "special_colour_separation": special_sep},
        "presentation_basis": pres_basis,
        "comparison_group": pres_basis.get("comparison_group"),
        "sheets": [{"locale": s.locale, "record": s.record, "blockers": s.blockers, "findings": s.findings,
                    "texts": [{"element": t.element, "text": t.text, "face": t.face, "size_pt": t.size_pt,
                               "box_mm": [round(v, 3) for v in t.box_mm], "container": t.container} for t in s.texts]}
                   for s in sheets],
        "captions": captions,
        "exports": [{"file": a["file"], "validation": a["validation"]} for a in artifacts],
        "qa": qa_summary,
        "authorizations": {"owner_visual_acceptance": "not granted by the engine",
                           "github_merge": "separate owner authorization", "r2_publication": "separate owner authorization"},
    }


def validate_map_artifacts(bundle_dir: Path, *, retention_root: Path | None = None) -> dict[str, Any]:
    """Bundle'ı bağımsız olarak doğrular: dosya varlığı ve SHA-256, biçim doğrulaması (yeniden), kimlik tutarlılığı,
    statü değişmezleri ve manifestte gizli/mutlak yol olmaması.

    Saklama kaydında (``analysis.retention``) SHA-256'sı manifestle eşleşen bir mezar taşı bulunan eksik eser
    ``RETIRED`` olarak raporlanır (bozulma değildir); kayıtsız eksik dosya veya uyuşmayan mezar taşı FAIL'dir."""
    from .. import retention

    bundle_dir = Path(bundle_dir)
    tombs = retention.retired_in(bundle_dir, retention_root)
    retired: list[str] = []
    mp = bundle_dir / MANIFEST
    if not mp.is_file():
        raise CartographyError("manifest_missing")
    text = mp.read_text(encoding="utf-8")
    man = json.loads(text)
    checks: list[dict[str, Any]] = []

    def add(cid: str, ok: bool, value: Any = None) -> None:
        checks.append({"id": cid, "status": "PASS" if ok else "FAIL", "value": value})

    add("schema", man.get("schema") == SCHEMA, man.get("schema"))
    add("no_absolute_paths", not ABS_PATH.search(text))
    add("no_secret_like_values", not SECRET.search(text))
    spec = man["map_spec"]
    lay, _ = registry.layout(spec["presentation"]["layout_profile"])
    page = tuple(lay["page_mm"])
    listed = set()
    for a in man["identity"]["artifacts"]:
        p = _confined(bundle_dir, a.get("file"))
        if p is None:
            add(f"path_confined.{a.get('file')}", False, "artifact path must be a plain file name inside the bundle")
            continue
        listed.add(a["file"])
        if not p.is_file():
            state = retention.classify(a["file"], a["sha256"], False, None, tombs)
            if state == "retired":
                checks.append({"id": f"exists.{a['file']}", "status": "RETIRED",
                               "value": tombs[a["file"]].get("receipt_id")})
                retired.append(a["file"])
            else:
                add(f"exists.{a['file']}", False, state)
            continue
        add(f"sha256.{a['file']}", sha256_file(p) == a["sha256"])
        prof, _ = registry.export_profile(a["profile"])
        v = export.validate(p, a["format"], a["dpi"], page, text_mode=prof.get("text") if a["format"] == "svg" else None)
        add(f"format.{a['file']}", v["status"] == "PASS", [c["id"] for c in v["checks"] if c["status"] != "PASS"])
        add(f"artifact_id.{a['file']}", a["artifact_id"] == export.artifact_id(
            man["identity"]["presentation"]["id"], a["locale"], a["profile"], a["format"], a["dpi"], page, man["engine"]["backend"]))
    for loc, c in man["captions"].items():
        p = _confined(bundle_dir, c.get("file"))
        if p is None:
            add(f"path_confined.caption.{loc}", False, "caption path must be a plain file name inside the bundle")
            continue
        listed.add(c["file"])
        add(f"caption.{loc}", p.is_file() and sha256_text(p.read_text(encoding="utf-8")) == c["sha256"])
    extra = sorted(x.name for x in bundle_dir.iterdir() if x.name not in listed | {MANIFEST})
    add("no_unlisted_files", not extra, extra)
    sci = {k: v for k, v in man["identity"]["scientific"].items() if k not in ("id", "note")}
    add("scientific_id_consistent", man["identity"]["scientific"]["id"] == "sci:" + fingerprint(sci)[:24])
    add("presentation_id_consistent",
        man["identity"]["presentation"]["id"] == "pres:" + fingerprint(man["presentation_basis"])[:24])
    st = man["statuses"]
    add("owner_approval_not_self_granted", st["owner_visual_approval_status"] == "PENDING_OWNER_VISUAL_REVIEW")
    add("publication_not_authorized", st["publication_authorization_status"] == "NOT_AUTHORIZED")
    add("synthetic_not_eligible", not (spec["governance"]["output_class"] != "production"
                                       and st["publication_eligibility_status"] == "ELIGIBLE"))
    add("preview_overlay_class", not (any(not o["authorized"] for o in man["coordinate_operations"])
                                      and spec["governance"]["output_class"] != "local_preview"))
    status = "PASS" if all(c["status"] in ("PASS", "RETIRED") for c in checks) else "FAIL"
    return {"status": status, "checks": checks, "statuses": st, "qa_status": man["qa"]["status"],
            "retired_artifacts": retired}
