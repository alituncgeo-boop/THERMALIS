"""HEAT CP01 üretim sunumu: gösterim normalizasyonu + son atlas paftaları (SCE), ayrı ve değişmez bir sunum kaydı.

Bilimsel CP01 yürütmesinden AYRIDIR: kartografya/politika değişikliği yürütmeyi bayatlatmaz, yalnız yeni bir sunum
kaydı (``HEAT/<city>/CP01/presentations/<run_id>/<presentation_id>/``) üretir. Kayıt kısa adlı ``.p-<hex>`` çalışma
klasöründe kurulur (sahiplik ``PRESENTATION_ID`` işaret dosyasında; SCE yolları Windows MAX_PATH sınırına yakındır),
manifest (SHA-256) yazılır ve ``os.replace`` ile yerine konur.

İçerik (162 ana kompozisyon = 80 sahne × TR/EN LST + arşiv geçerli gözlem oranı × TR/EN):

- ``normalization/display_normalization.json`` + ``domain_q0_hist_per_scene.npz``: CP01-D4 kuralının üretim kodu
  karşılığı; onaylı aralık kendiliğinden DEĞİŞMEZ (fark → ``REQUIRES_OWNER_APPROVAL`` + öneri);
- ``maps/``: SCE paketleri (yalnız ``local_preview``; yayın yok), ``mapspecs/``, ``presentation_index.json``;
- ``presentation_record.json``: sunum kimliği, girdi parmak izleri, harita doğrulama özeti.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..heat import cp01 as H
from ..heat import domain as D
from ..heat import normalization as N
from ..heat.contracts import canonical_json, fingerprint, sha256_file
from . import heat_cp01 as P

SCHEMA = "thermalis.analysis.heat.cp01.presentation-record/1"


class PresentationError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


PARTIAL_MARKER = "PRESENTATION_ID"


def _partial_owner(d: Path) -> str | None:
    try:
        return (d / PARTIAL_MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def presentations_root(analysis_root: Path, city_id: str) -> Path:
    return Path(analysis_root) / H.ANALYSIS_ID / city_id / H.CHECKPOINT / "presentations"


def _owner_od2(city_id: str) -> dict[str, Any]:
    p = Path(H.__file__).resolve().parent / "resources" / "owner_decisions" / f"{city_id}.json"
    return json.loads(p.read_text(encoding="utf-8"))["decisions"]["OD-2"]


def _cp00_spatial_reference(analysis_root: Path, city_id: str, cp00_run_id: str) -> tuple[Path, str]:
    run = Path(analysis_root) / H.ANALYSIS_ID / city_id / "CP00" / "runs" / cp00_run_id
    man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    want = next((f["sha256"] for f in man["files"] if f["path"] == "spatial_reference.gpkg"), None)
    p = run / "spatial_reference.gpkg"
    if want is None or not p.is_file() or sha256_file(p) != want:
        raise PresentationError("cp00_artifact_integrity_failure", f"{cp00_run_id}/spatial_reference.gpkg")
    return p, want


def presentation_inputs(run: Path, *, city_id: str, analysis_root: Path) -> dict[str, Any]:
    """Sunum kimliğinin girdileri (deterministik): yürütme manifesti, politika, SCE, CP01-D4, OD-2, CP00 kaynakları."""
    run = Path(run)
    summ = json.loads((run / "run_summary.json").read_text(encoding="utf-8"))
    if summ.get("production_mode") != "production":
        raise PresentationError("presentation_requires_production_run", summ.get("production_mode"))
    from .identity import presentation_identity
    d4 = (H.load_cp01_decisions(city_id).get("decisions") or {}).get("CP01-D4")
    if d4 is None:
        raise PresentationError("cp01_d4_missing", city_id)
    if d4.get("status") != "ACCEPTED":
        raise PresentationError("cp01_d4_not_accepted", d4.get("status"))
    od2 = _owner_od2(city_id)
    cp00 = summ["cp00"]
    sref, sref_sha = _cp00_spatial_reference(analysis_root, city_id, cp00["cp00_run_id"])
    from ..checkpoints import CheckpointRegistry
    norm_impl = CheckpointRegistry().implementation_identity("CP01", city_id=city_id, modules_key="normalization_modules")
    return {"run_id": run.name, "run_manifest_sha256": sha256_file(run / "manifest.json"),
            "presentation": presentation_identity(), "normalization_implementation": norm_impl,"cp01_d4_sha256": fingerprint(d4), "od2_sha256": fingerprint(od2),
            "cp00_run_id": cp00["cp00_run_id"], "cp00_spatial_reference_sha256": sref_sha,
            "admin_units_result_id": cp00["cp00_results"]["CP00.admin_units"],
            "_paths": {"spatial_reference": sref}, "_d4": d4, "_od2": od2, "_summary": summ}


def presentation_id(inputs: dict[str, Any]) -> str:
    pub = {k: v for k, v in inputs.items() if not k.startswith("_")}
    return "pres-" + hashlib.sha256(canonical_json(pub).encode("utf-8")).hexdigest()[:16]


def compute_normalization(run: Path, inputs: dict[str, Any], *, city_id: str, analysis_root: Path,
                          check: Callable[[], None] = lambda: None) -> dict[str, Any]:
    summ = inputs["_summary"]
    cfg = json.loads((Path(H.__file__).resolve().parent / "resources" / "cities" / f"{city_id}.json")
                     .read_text(encoding="utf-8"))["cp01"]
    g = H.load_cp00_grid(analysis_root, city_id, cfg["grid_alias"], run_id=inputs["cp00_run_id"])
    if g["grid"].grid_id != summ["grid_id"]:
        raise PresentationError("grid_identity_mismatch", {"run": summ["grid_id"], "cp00": g["grid"].grid_id})
    pipe = D.authorized_pipeline(inputs["_od2"])
    epsg = int(cfg["native_crs_epsg"])
    mask = D.domain_mask(inputs["_paths"]["spatial_reference"], g["grid"], pipeline=pipe, target_epsg=epsg)
    loaded = P.load_run(run)
    recs = {P._out(r, "lst_scene")["product_id"]: r for r in P._scene_records(loaded)}
    pids = sorted(recs)

    def lst_path(pid: str) -> Path:
        check()
        return P._verified(loaded["run"], P._out(recs[pid], "lst_scene")["path"], loaded["manifest"])

    ev = N.evaluate(N.scene_values_from_run(run, pids, mask, lst_path), inputs["_d4"])
    ev["record"]["domain"] = {"layer": "admin_union_domain", "cells": int(mask.sum()), "grid_id": g["grid"].grid_id,
                              "operation": "OD-2 authorized_operation.proj_pipeline", "od2_sha256": inputs["od2_sha256"]}
    return ev


# ---- Kartografik eser yeniden kullanımı (başvuru ile; kopya ve yeniden etiketleme YOK) -----------------------------
#
# Üç kimlik ayrıdır: bilimsel hesap (``scientific_result_id``), kartografik çizim (MapSpec SHA-256 + SCE kodu + çizim
# ortamı) ve koleksiyon kökeni (bu sunumun dizini/manifesti, karşılaştırma grubu üyeliği). Önceki bir sunumdaki paket,
# yeni koleksiyona YALNIZ şu kanıtlarla başvuru olarak girer: (1) MapSpec SHA-256 eşit (bilimsel sonuç kimliği, aralık,
# sınırlılıklar dahil); (2) paket manifestindeki çizim commit'i temiz ve SCE kodu o commit'ten beri değişmemiş;
# (3) aynı yapımda bir referans pafta yeniden çizilir ve eserleri önceki paketle bayt eşittir (grup üyeliği ve ortam
# çizime etki etmiyor); (4) önceki dosyalar SHA-256 ile doğrulanır. Başvurulan paket özgün commit'i ve özgün sunum
# kimliğiyle kaydedilir; yeni çizilmiş gibi gösterilmez. Kanıt yoksa paket yeniden çizilir.

ENGINE_DIR = "src/thermalis/analysis/cartography"
_COLLECTION_KEYS = ("comparison_group",)


def _git(*args: str) -> tuple[int, str]:
    import subprocess
    from ..heat.computation_identity import _repo_root
    try:
        r = subprocess.run(["git", *args], cwd=_repo_root(), capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout.decode("utf-8", "replace")


def engine_unchanged_since(commit: str) -> bool:
    """SCE kaynakları ``commit``'ten bugüne (çalışma ağacı dahil) değişmedi mi? Git yoksa False (kanıt yok)."""
    if not commit or len(commit) != 40:
        return False
    rc, _ = _git("diff", "--quiet", commit, "--", ENGINE_DIR)
    if rc != 0:
        return False
    rc, out = _git("status", "--porcelain", "--", ENGINE_DIR)
    return rc == 0 and not out.strip()


_PINNED_IDENT = ("result_id", "computation_fingerprint", "artifact_sha256")


def _bundle_signature(man: dict[str, Any]) -> dict[str, Any]:
    """Çizimi belirleyen manifest içeriği: koleksiyon kökeni (grup üyeliği), sunum kimliği, eser kimlikleri ve çizim
    commit'i hariç her şey (eser SHA-256'ları dahil)."""
    m = json.loads(json.dumps(man))
    m["engine"].pop("source_control", None)
    m["identity"].pop("presentation", None)
    for a in m["identity"].get("artifacts", []):
        a.pop("artifact_id", None)
    for k in _COLLECTION_KEYS:
        m.pop(k, None)
        m.get("presentation_basis", {}).pop(k, None)
    m.pop("exports", None)       # eser kimliği içerir; doğrulama sonucu ``render`` kaydında
    # Barındıran yürütme (``ident.run_id``) koleksiyon kökenidir: içerik result_id + computation_fingerprint +
    # artifact_sha256 ile sabitlenmişse çıkarılır. ``scientific.id`` / ``scientific_id`` bu alanların türev özetidir.
    def strip(x: Any) -> None:
        if isinstance(x, dict):
            ident = x.get("ident")
            if isinstance(ident, dict) and all(ident.get(k) for k in _PINNED_IDENT):
                ident.pop("run_id", None)
            for v in x.values():
                strip(v)
        elif isinstance(x, list):
            for v in x:
                strip(v)
    strip(m)
    (m["identity"].get("scientific") or {}).pop("id", None)
    m.get("presentation_basis", {}).pop("scientific_id", None)
    return m


def _prior_collections(analysis_root: Path, city_id: str, exclude: Path) -> list[Path]:
    root = presentations_root(analysis_root, city_id)
    if not root.is_dir():
        return []
    out = [p for r in root.iterdir() if r.is_dir() for p in r.iterdir()
           if p.is_dir() and not p.name.startswith(".") and p != exclude and (p / "presentation_index.json").is_file()]
    return sorted(out, key=lambda p: p.stat().st_mtime, reverse=True)


def reuse_candidates(analysis_root: Path, city_id: str, specs: list[dict[str, Any]], exclude: Path,
                     log: Callable[[str], None] = print) -> dict[str, dict[str, Any]]:
    """map_id → önceki doğrulanmış paket (MapSpec SHA eşit, çizim commit'i temiz, SCE değişmemiş, dosyalar sağlam)."""
    want = {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest() for s in specs}
    proot = presentations_root(analysis_root, city_id)
    found: dict[str, dict[str, Any]] = {}
    engine_ok: dict[str, bool] = {}
    for prior in _prior_collections(analysis_root, city_id, exclude):
        idx = json.loads((prior / "presentation_index.json").read_text(encoding="utf-8"))
        hits = [m for m in idx.get("maps", []) if m["map_id"] in want and m["map_id"] not in found
                and "reference" not in m and m.get("validation_status") == "PASS"
                and (idx.get("spec_sha256") or {}).get(m["map_id"]) == want[m["map_id"]]]
        if not hits:
            continue
        try:
            files = {f["path"]: f for f in verify(prior)["files"]}
        except PresentationError as e:
            log(f"[CP01 presentation] prior {prior.name} not reusable: {e.code}")
            continue
        for m in hits:
            brel = f"maps/{m['render']['bundle']}"
            bfiles = [f for p, f in files.items() if p.startswith(brel + "/")]
            mp = prior / brel / "manifest.json"
            if not bfiles or f"{brel}/manifest.json" not in files:
                continue
            man = json.loads(mp.read_text(encoding="utf-8"))
            sc = man["engine"].get("source_control") or {}
            commit = sc.get("commit") or ""
            if commit not in engine_ok:
                engine_ok[commit] = sc.get("tree_state") == "clean" and engine_unchanged_since(commit)
            if not engine_ok[commit]:
                continue
            found[m["map_id"]] = {
                "entry": m, "manifest": man, "dir": prior,
                "reference": {"collection": prior.relative_to(proot).as_posix(), "bundle": brel,
                              "bundle_manifest_sha256": files[f"{brel}/manifest.json"]["sha256"],
                              "original_render_commit": commit, "original_render_tree_state": sc.get("tree_state"),
                              "original_presentation_id": idx.get("presentation_id"),
                              "original_run_id": idx.get("run_id"), "spec_sha256": want[m["map_id"]]},
                "files": [{"path": f"{prior.relative_to(proot).as_posix()}/{f['path']}", "bytes": f["bytes"],
                           "sha256": f["sha256"]} for f in bfiles]}
    return found


def asset(pres_dir: Path, map_entry: dict[str, Any], name: str) -> tuple[Path, str | None]:
    """Paket dosyasının yolu ve beklenen SHA-256'sı (kendi dosyası: sunum manifesti; başvuru: referenced_files)."""
    pres_dir = Path(pres_dir)
    man = json.loads((pres_dir / "manifest.json").read_text(encoding="utf-8"))
    ref = map_entry.get("reference")
    if ref is None:
        rel = f"maps/{map_entry['render']['bundle']}/{name}"
        want = {f["path"]: f["sha256"] for f in man["files"]}.get(rel)
        p = (pres_dir / rel).resolve()
        return (p if p.is_relative_to(pres_dir.resolve()) else pres_dir / "__invalid__"), want
    proot = pres_dir.parent.parent
    rel = f"{ref['collection']}/{ref['bundle']}/{name}"
    want = {f["path"]: f["sha256"] for f in man.get("referenced_files", [])}.get(rel)
    p = (proot / rel).resolve()
    return (p if p.is_relative_to(proot.resolve()) else pres_dir / "__invalid__"), want


def build(run: Path, *, city_id: str, analysis_root: Path, data_source: Any, log: Callable[[str], None] = print,
          check: Callable[[], None] = lambda: None, progress: Callable[[dict[str, Any]], None] = lambda _: None,
          product_ids: list[str] | None = None, reuse: bool = True) -> dict[str, Any]:
    """Sunum kaydını üretir (varsa doğrulanmış mevcut kaydı yeniden kullanır). ``check`` iptal için çağrılır."""
    from ..cartography import render_map, validate_map_artifacts
    from ..cartography.resolve import ResolveContext, load_layer
    from ..cartography.spec import locales_of
    from ..heat import crs as hcrs

    run = Path(run)
    inputs = presentation_inputs(run, city_id=city_id, analysis_root=analysis_root)
    pres_id = presentation_id(inputs)
    root = presentations_root(analysis_root, city_id) / run.name
    final = root / pres_id
    if final.is_dir():
        verify(final)
        log(f"[CP01 presentation] reuse verified {pres_id}")
        return json.loads((final / "presentation_record.json").read_text(encoding="utf-8"))
    # Süreç çökmesinden kalan aynı kimlikli yarım sunum klasörleri (istisnada zaten silinir; çökmede kalır).
    # Çağıran yaşam döngüsü kilidini tuttuğundan eşzamanlı bir yapıcı yoktur. Bilimsel yürütmeye dokunulmaz.
    if root.is_dir():
        for stale in list(root.glob(f".partial-{pres_id}-*")) + list(root.glob(".p-*")):
            if stale.is_dir() and (stale.name.startswith(".partial-") or _partial_owner(stale) == pres_id):
                log(f"[CP01 presentation] removing interrupted partial {stale.name}")
                shutil.rmtree(stale)
    # Kısa çalışma klasörü adı: SCE paket yolları Windows MAX_PATH sınırına (250) yakındır; ``.partial-<pres_id>-<hex>``
    # (37 karakter) gerçek veri kökünde sınırı aştı (output_path_too_long:251). Sahiplik içerideki işaret dosyasındadır.
    work = root / f".p-{uuid.uuid4().hex[:6]}"
    work.mkdir(parents=True)
    (work / PARTIAL_MARKER).write_text(pres_id, encoding="utf-8")
    try:
        progress({"stage": "normalization", "done": 0, "total": 1})
        ev = compute_normalization(run, inputs, city_id=city_id, analysis_root=analysis_root, check=check)
        nrec = ev["record"]
        (work / "normalization").mkdir()
        tmp = work / "normalization" / ".h.tmp.npz"
        np.savez(tmp, pids=np.array(ev["pids"]), hist=ev["hist"], start=ev["start"], step=ev["step"])
        os.replace(tmp, work / "normalization" / "domain_q0_hist_per_scene.npz")
        P._atomic_json(work / "normalization" / "display_normalization.json", nrec)
        vmin, vmax = (float(x) for x in nrec["approved_range_degC"])
        pids = product_ids if product_ids is not None else ev["pids"]
        policy = P.load_policy()
        ctx_src = ((policy["final_lst"].get("context_sources") or {}).get("by_city") or {}).get(P._slug(city_id)) or []
        admin = inputs["admin_units_result_id"]
        aroot = Path(analysis_root)
        base = ResolveContext(analysis_root=aroot, context_root=aroot / "cartography" / "context", data_source=data_source)
        first = P.build_final_lst_specs(run, city_id=city_id, product_ids=pids[:1], vmin=vmin, vmax=vmax, range_basis={},
                                        admin_union_result_id=admin, admin_districts_result_id=admin)
        th = load_layer(base, first["specs"][0]["spatial"]["thematic_layers"][0])
        op = P.od2_authorized_operation(inputs["_od2"], hcrs.crs_id(th.crs))
        ctx = ResolveContext(analysis_root=aroot, context_root=aroot / "cartography" / "context",
                             data_source=data_source, authorized_operations=(op,))
        basis = {"decision": "CP01-D4", "normalization_status": nrec["status"],
                 "normalization_sha256": sha256_file(work / "normalization" / "display_normalization.json")}
        kw0 = dict(city_id=city_id, product_ids=pids, vmin=vmin, vmax=vmax, range_basis=basis,
                   admin_union_result_id=admin, admin_districts_result_id=admin, context_sources=ctx_src)
        extra: list[str] = []
        for s in P.build_final_lst_specs(run, **kw0)["specs"][:1]:
            extra = P.inherited_limitations(ctx, s)
        built = P.build_final_lst_specs(run, extra_limitations=extra, **kw0)
        ratio = P.build_final_ratio_spec(run, city_id=city_id, admin_union_result_id=admin,
                                         admin_districts_result_id=admin, context_sources=ctx_src)
        ratio = P.build_final_ratio_spec(run, city_id=city_id, admin_union_result_id=admin, admin_districts_result_id=admin,
                                         context_sources=ctx_src, extra_limitations=P.inherited_limitations(ctx, ratio["spec"]))
        specs = built["specs"] + [ratio["spec"]]
        group = [s for s in built["specs"] if s["identity"]["comparison_group_id"]]
        out_root = work / "maps"
        cands = reuse_candidates(analysis_root, city_id, specs, final, log) if reuse else {}
        order = sorted(range(len(specs)), key=lambda i: specs[i]["identity"]["map_id"] not in cands)
        equivalence: dict[str, Any] = {"status": "not_attempted" if not cands else "pending"}
        slot: dict[int, dict[str, Any]] = {}
        referenced: list[dict[str, Any]] = []
        for n, i in enumerate(order):
            check()
            s = specs[i]
            mid = s["identity"]["map_id"]
            P._atomic_json(work / "mapspecs" / f"{mid}.json", s)
            progress({"stage": "maps", "done": n, "total": len(specs), "current": mid})
            c = cands.get(mid)
            if c is not None and equivalence["status"] == "proven":
                log(f"[CP01 presentation] {n + 1}/{len(specs)} {mid} reference {c['reference']['collection']}")
                slot[i] = {**c["entry"], "reference": {**c["reference"], "equivalence": equivalence["record_id"]}}
                referenced.extend(c["files"])
                continue
            log(f"[CP01 presentation] {n + 1}/{len(specs)} {mid}")
            kw = {"comparison_group": group} if s["identity"]["comparison_group_id"] else {}
            out = render_map(s, ctx, out_root, **kw)
            rep = validate_map_artifacts(out_root / out["bundle"])
            slot[i] = {"map_id": mid, "item": s["spatial"]["thematic_layers"][0]["ref"]["item"],
                       "scientific_result_id": s["identity"]["scientific_result_id"], "render": out,
                       "validation_status": rep.get("status"), "locales": locales_of(s)}
            if c is not None and equivalence["status"] == "pending":
                # referans: aynı yapımda yeniden çizilen paket, önceki paketle çizim imzasında bayt eşit mi?
                new_man = json.loads((out_root / out["bundle"] / "manifest.json").read_text(encoding="utf-8"))
                a, b = _bundle_signature(c["manifest"]), _bundle_signature(new_man)
                diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
                eq = not diff and rep.get("status") == "PASS"
                equivalence = {"status": "proven" if eq else "not_proven", "record_id": f"equivalence:{mid}",
                               "reference_map_id": mid, "reference_prior": c["reference"],
                               "reference_new_bundle": f"maps/{out['bundle']}",
                               "artifact_sha256_equal": a["identity"].get("artifacts") == b["identity"].get("artifacts"),
                               "differing_fields": diff,
                               "method": "fresh render in this build vs prior bundle: manifest content excluding "
                                         "collection provenance (comparison_group membership, hosting run id of "
                                         "inputs pinned by result id, computation fingerprint and artifact SHA-256), "
                                         "presentation id, derived scientific id, artifact ids and render commit; "
                                         "artifact SHA-256 values included"}
                log(f"[CP01 presentation] render equivalence {equivalence['status']} {diff[:5]}")
        maps = [slot[i] for i in range(len(specs))]
        progress({"stage": "maps", "done": len(specs), "total": len(specs)})
        reuse_rec = {"rendered": sum(1 for m in maps if "reference" not in m),
                     "referenced": sum(1 for m in maps if "reference" in m),
                     "candidates": len(cands), "equivalence": equivalence,
                     "statement": "referenced bundles keep their original render commit and presentation identity; "
                                  "they are not re-labelled as rendered by this collection"}
        index = {"schema": "thermalis.analysis.presentation.heat-cp01-production-index/1", "run_id": run.name,
                 "presentation_id": pres_id, "policy": built["policy"], "profile": "Q0",
                 "lst_range": built["lst_range"], "clipped_tails": built["clipped_tails"],
                 "spec_sha256": {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest()
                                 for s in specs}, "asset_reuse": reuse_rec, "maps": maps}
        P._atomic_json(work / "presentation_index.json", index)
        lst_maps = [m for m in maps if m["item"] == "lst_scene"]
        ratio_maps = [m for m in maps if m["item"] == "valid_observation_fraction"]
        record = {"schema": SCHEMA, "presentation_id": pres_id, "run_id": run.name, "city_id": city_id,
                  "inputs": {k: v for k, v in inputs.items() if not k.startswith("_")},
                  "normalization": {"status": nrec["status"], "approved_range_degC": nrec["approved_range_degC"],
                                    "rule_range_degC": nrec["rule_range_degC"], "scenes": nrec["scenes"],
                                    "proposal": nrec["proposal"]},
                  "compositions": {"lst_scenes": len(lst_maps), "ratio": len(ratio_maps),
                                   "principal_compositions": sum(len(m["locales"]) for m in maps)},
                  "maps_valid": all(m["validation_status"] == "PASS" for m in maps),
                  "assets": {k: reuse_rec[k] for k in ("rendered", "referenced")},
                  "output_class": "local_preview", "publication": "NOT_AUTHORIZED", "created_at": H._now()}
        P._atomic_json(work / "presentation_record.json", record)
        files = sorted((p for p in work.rglob("*") if p.is_file()), key=lambda p: p.relative_to(work).as_posix())
        P._atomic_json(work / "manifest.json", {"schema": "thermalis.analysis.heat.cp01.presentation-manifest/1",
                                                "presentation_id": pres_id,
                                                "files": [{"path": p.relative_to(work).as_posix(), "bytes": p.stat().st_size,
                                                           "sha256": sha256_file(p)} for p in files],
                                                "referenced_files": sorted(referenced, key=lambda f: f["path"])})
        check()
        os.replace(work, final)
        return record
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def verify(pres_dir: Path) -> dict[str, Any]:
    """Sunum kaydını manifestine karşı doğrular (eksik/değişmiş dosya → hata)."""
    pres_dir = Path(pres_dir)
    man_p = pres_dir / "manifest.json"
    if not man_p.is_file():
        raise PresentationError("presentation_manifest_missing", pres_dir.name)
    man = json.loads(man_p.read_text(encoding="utf-8"))
    bad = [f["path"] for f in man["files"] if not (pres_dir / f["path"]).is_file()
           or sha256_file(pres_dir / f["path"]) != f["sha256"]]
    proot = pres_dir.parent.parent   # başvurulan paketler: presentations kökü altında, SHA-256 ile
    bad += [f["path"] for f in man.get("referenced_files", []) if not (proot / f["path"]).is_file()
            or sha256_file(proot / f["path"]) != f["sha256"]]
    if bad:
        raise PresentationError("presentation_integrity_failure", bad[:10])
    return man


def latest(analysis_root: Path, city_id: str, run_id: str) -> Path | None:
    root = presentations_root(analysis_root, city_id) / run_id
    if not root.is_dir():
        return None
    done = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")
                   and (p / "presentation_record.json").is_file()), key=lambda p: p.stat().st_mtime)
    return done[-1] if done else None
