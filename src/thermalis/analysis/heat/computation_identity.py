"""Bağımlılık kapsamlı bilimsel hesap kimliği (CP01 sahne düğümü) ve kanıta dayalı uyumluluk köprüsü.

Sahne LST hesabı yalnız şu kod birimlerine bağlıdır: ``cp01.analyse_scene`` ile sahne okuma/yazma yöntemlerinin AST
kapanışı (aynı modüldeki başvurulan üst düzey adlar, geçişli) ve bu kapanışın başvurduğu yerel modüllerin TAMAMI
(``landsat_l2.py`` vb.). Sahip karar dosyaları, yaşam döngüsü, sunum ve kayıt düzeni bu kimliğe GİRMEZ; sahneye özgü
kararlar (piksel geçersizleştirme) sahne parametresi olarak ayrıca girer.

``scene_spec`` (kimliğin kendisini kuran yöntem) ve ``_member_path`` (SHA-256 doğrulamalı girdi erişimi; girdiler kimlikte
üye SHA'sıyla sabitlenir) kimlik sınırıdır; kapanışa alınmaz.

Köprü: önceki yürütmeler sahne anahtarında TÜM paket parmak izini kullandı. ``establish_bridge`` kayıtlı temiz commit'teki
kapsamlı birimler ile bugünkü birimlerin BAYT eşitliğini git üzerinden kanıtlarsa, bugünkü kapsamlı kimliği o yürütmenin
kayıtlı kod kimliğine eşleyen bir kayıt yazar (``resources/computation_identities.json``). Böylece aynı hesap aynı
anahtarı ve aynı ``result_id``'yi korur. Kanıt yoksa eşleme yoktur ve sahneler yeniden hesaplanır.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable

from .contracts import fingerprint

PACKAGE_DIR = Path(__file__).resolve().parent
REGISTRY = PACKAGE_DIR / "resources" / "computation_identities.json"
SCHEMA = "thermalis.analysis.heat.computation-identities/1"
NODES = {
    "CP01.scene_lst": {"module": "cp01.py",
                       "roots": ("analyse_scene", "CP01Run.read_scene", "CP01Run._write_scene_outputs"),
                       "boundary": ("scene_spec", "_member_path")},
}


class IdentityError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n")


def _local_imports(tree: ast.Module) -> tuple[dict[str, str], dict[str, str]]:
    """Göreli içe aktarımlar: takma ad → modül dosyası; içe aktarılan ad → modül dosyası."""
    aliases, names = {}, {}
    for n in tree.body:
        if isinstance(n, ast.ImportFrom) and n.level == 1:
            for a in n.names:
                if n.module is None:          # from . import landsat_l2 as L2
                    aliases[a.asname or a.name] = f"{a.name}.py"
                else:                         # from .contracts import fingerprint
                    names[a.asname or a.name] = f"{n.module.replace('.', '/')}.py"
    return aliases, names


def _top_level(tree: ast.Module, text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[n.name] = ast.get_source_segment(text, n) or ""
            if isinstance(n, ast.ClassDef):
                for m in n.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out[f"{n.name}.{m.name}"] = ast.get_source_segment(text, m) or ""
        elif isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            seg = ast.get_source_segment(text, n) or ""
            for t in targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        out[x.id] = seg
    return out


def scoped_units(read: Callable[[str], str], node: str) -> dict[str, str]:
    """Düğümün kod birimleri ``{birim: normalize kaynak}``; ``read(rel_path)`` paket içi dosya metnini verir."""
    cfg = NODES[node]
    text = _norm(read(cfg["module"]))
    tree = ast.parse(text)
    top = _top_level(tree, text)
    aliases, names = _local_imports(tree)
    boundary = set(cfg["boundary"])
    units: dict[str, str] = {}
    files: set[str] = set()
    todo = list(cfg["roots"])
    while todo:
        q = todo.pop()
        key = f"{cfg['module']}:{q}"
        if key in units:
            continue
        if q not in top:
            raise IdentityError("scoped_unit_missing", key)
        src = top[q]
        units[key] = src
        cls = q.split(".")[0] if "." in q else None
        for x in ast.walk(ast.parse(src)):
            if isinstance(x, ast.Name):
                if x.id in top and x.id != q:
                    todo.append(x.id)
                elif x.id in aliases:
                    files.add(aliases[x.id])
                elif x.id in names:
                    files.add(names[x.id])
            elif (isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "self" and cls
                  and f"{cls}.{x.attr}" in top and x.attr not in boundary):
                todo.append(f"{cls}.{x.attr}")
    for f in sorted(files):
        units[f] = _norm(read(f))
    return units


def scoped_fingerprint(read: Callable[[str], str], node: str) -> dict[str, Any]:
    u = scoped_units(read, node)
    return {"scope": f"dependency_scoped:{node}", "units": len(u), "sha256": fingerprint(u)}


def read_current(rel: str) -> str:
    return (PACKAGE_DIR / rel).read_text(encoding="utf-8")


def _repo_root() -> Path:
    return PACKAGE_DIR.parents[3]


def read_at_commit(commit: str, repo: Path | None = None) -> Callable[[str], str]:
    root = repo or _repo_root()
    rel_pkg = PACKAGE_DIR.relative_to(root).as_posix()

    def read(rel: str) -> str:
        r = subprocess.run(["git", "show", f"{commit}:{rel_pkg}/{rel}"], cwd=root, capture_output=True, timeout=30)
        if r.returncode != 0:
            raise IdentityError("git_blob_unavailable", f"{commit}:{rel}")
        return r.stdout.decode("utf-8")
    return read


def load_registry() -> dict[str, Any]:
    if not REGISTRY.is_file():
        return {"schema": SCHEMA, "entries": []}
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def code_identity(node: str, read: Callable[[str], str] = read_current) -> dict[str, Any]:
    """Düğümün hesap kimliğindeki ``code`` bileşeni. Kanıtlanmış köprü varsa eşlenen tarihsel kimlik, yoksa kapsamlı
    parmak izi (karar/yaşam döngüsü değişikliği bu kimliği değiştirmez)."""
    cur = scoped_fingerprint(read, node)
    for e in load_registry().get("entries", []):
        if e.get("node") == node and e.get("scoped_sha256") == cur["sha256"]:
            return e["code"]
    return cur


def establish_bridge(run_dir: Path, node: str = "CP01.scene_lst", *, repo: Path | None = None,
                     write: bool = True) -> dict[str, Any]:
    """Önceki bir yürütmeyle eşdeğerlik kanıtı: kayıtlı temiz commit'teki kapsamlı birimler == bugünkü birimler."""
    summ = json.loads((Path(run_dir) / "run_summary.json").read_text(encoding="utf-8"))
    git = summ.get("git") or {}
    commit = git.get("commit")
    if not commit or git.get("analysis_package_dirty") is not False:
        raise IdentityError("bridge_requires_clean_recorded_commit", {"commit": commit, "dirty": git.get("analysis_package_dirty")})
    old = scoped_fingerprint(read_at_commit(commit, repo), node)
    cur = scoped_fingerprint(read_current, node)
    if old["sha256"] != cur["sha256"]:
        raise IdentityError("bridge_not_provable", {"at_commit": old, "current": cur})
    entry = {"node": node, "scoped_sha256": cur["sha256"], "scoped_units": cur["units"], "code": summ["code"],
             "evidence": {"run_id": summ.get("run_id") or Path(run_dir).name, "recorded_commit": commit,
                          "recorded_package_dirty": False, "method": "git blob AST closure byte equality",
                          "statement": "scene computation units at the recorded commit are byte-identical to the current "
                                       "units; the recorded package code identity is therefore used for this node"}}
    if write:
        reg = load_registry()
        reg["entries"] = [e for e in reg.get("entries", []) if not (e.get("node") == node and e.get("scoped_sha256") == cur["sha256"])]
        reg["entries"].append(entry)
        tmp = REGISTRY.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, REGISTRY)
    return entry
