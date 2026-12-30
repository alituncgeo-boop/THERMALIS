"""HEAT yürütme yaşam döngüsü: Initial / Update / Full Re-run / Resume + önkoşul, STALE, kilit ve aday kaydı.

Kurallar
* Tek yazıcı: şehir+checkpoint başına süreçler arası özel kilit (``<runs>/.lifecycle.lock``; bayat kilit kurtarılır).
  Kilit alınamazsa ``locked`` (ikinci bir yürütme ASLA paralel başlamaz).
* Önkoşul: CP01 üretimi yalnız kabul kaydındaki GÜNCEL CP00 kabulüne bağlanır; yoksa ``cp00_not_accepted``. CP01'in
  kullandığı CP00 ürünlerinden biri bayatsa ``prerequisite_stale`` (gerekçelerle).
* Çalışma ortamı: üretim modülleri (``RUNTIME_MODULES``) eksikse plan ``runtime_dependency_missing`` döner.
* Kipler:
  - ``initial``: üretim adayı/kabulü yokken ilk üretim;
  - ``update``: bayatlık varsa yeniden üretir ve değişmemiş sahneleri DOĞRULANMIŞ yeniden kullanımla alır
    (SHA + QA bit maskesinden yeniden türetme); bayatlık yoksa ``up_to_date`` döner, yürütme yapılmaz;
  - ``full``: yeniden kullanım olmadan baştan;
  - ``resume``: kesilmiş ``.partial-<run>`` klasörünü doğrulanmış durumdan sürdürür.
* Sonuç: yürütme → ayrı sunum kaydı → kabul kaydına ``candidate`` → teknik doğrulama. Güncel kabul ASLA kendiliğinden
  değişmez (sahip kararı gerekir); yayın yapılmaz.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .. import fsutil
from ..accepted import ACCEPTED_STATES, AcceptedRegistry
from ..checkpoints import CheckpointRegistry
from ..stale import evaluate
from . import basis as B
from . import cp01 as C1

EXECUTION_MODES = ("initial", "update", "full", "resume")
CP01_CP00_DEPENDENCIES = ("CP00.grids", "CP00.domain", "CP00.admin_units")
# Üretimin tüm aşamalarının (S5 tabloları: pyarrow; sunum: matplotlib) ihtiyaç duyduğu modüller. Eksikse yürütme
# başlamadan reddedilir — aksi hâlde eksiklik ancak uzun akış aşamasından sonra ortaya çıkar.
RUNTIME_MODULES = ("numpy", "osgeo.gdal", "pyarrow", "pyarrow.parquet", "matplotlib")


class LifecycleError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def runtime_check(modules: tuple[str, ...] = RUNTIME_MODULES) -> None:
    """Çalışan ortamda üretim modülleri yoksa ``runtime_dependency_missing`` (eksik modül adlarıyla)."""
    import importlib.util

    missing = []
    for m in modules:
        try:
            found = importlib.util.find_spec(m) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(m)
    if missing:
        raise LifecycleError("runtime_dependency_missing", missing)


def runs_root(analysis_root: Path, city_id: str, cp: str) -> Path:
    return Path(analysis_root) / "HEAT" / city_id / cp / "runs"


def registry(analysis_root: Path, city_id: str) -> AcceptedRegistry:
    return AcceptedRegistry(analysis_root, "HEAT", city_id)


def accepted_cp00(analysis_root: Path, city_id: str) -> dict[str, Any]:
    e = registry(analysis_root, city_id).current("CP00")
    if e is None or e["state"] not in ACCEPTED_STATES:
        raise LifecycleError("cp00_not_accepted", "no current owner-accepted CP00 entry in the accepted-result registry")
    return e


def _cp00_results(entry: dict[str, Any]) -> dict[str, str]:
    return {k: v.get("result_id") for k, v in ((entry.get("basis") or {}).get("products") or {}).items()}


def stale_of_entry(analysis_root: Path, city_id: str, entry: dict[str, Any], *, source: Any | None,
                   cp00_eval: dict[str, Any] | None = None) -> dict[str, Any]:
    """Bir kayıt girdisinin güncel bayatlık değerlendirmesi (salt okuma; kaydı değiştirmez)."""
    b = entry.get("basis") or {}
    if entry["checkpoint"] == "CP00":
        from .technical_revalidation import effective_basis
        cur = B.cp00_current(b, city_id=city_id, source=source)
        effective, attestation = effective_basis(analysis_root, city_id, entry, cur)
        result = evaluate(effective, cur)
        if attestation:
            result["technical_revalidation"] = {"record_sha256": attestation, "scope": "crs_grid_compatibility_only"}
        return result
    if entry["checkpoint"] == "CP01":
        cp00 = accepted_cp00(analysis_root, city_id)
        if cp00_eval is None:
            cp00_eval = stale_of_entry(analysis_root, city_id, cp00, source=source)
        ext = {k: v["reasons"] for k, v in cp00_eval["products"].items() if v["reasons"]}
        cur = B.cp01_current(b, city_id=city_id, source=source, cp00_current_results=_cp00_results(cp00),
                             grid_id=(b.get("products") or {}).get("CP01.scene_lst", {}).get("grid"))
        return evaluate(b, cur, upstream_stale=ext)
    raise LifecycleError("checkpoint_not_implemented", entry["checkpoint"])


def stale_report(analysis_root: Path, city_id: str, *, source: Any | None) -> dict[str, Any]:
    reg = registry(analysis_root, city_id)
    out: dict[str, Any] = {"checkpoints": {}}
    cp00 = reg.current("CP00")
    cp00_eval = None
    if cp00 is not None:
        cp00_eval = stale_of_entry(analysis_root, city_id, cp00, source=source)
        out["checkpoints"]["CP00"] = {"entry_id": cp00["entry_id"], **cp00_eval}
    for e in reg.entries("CP01"):
        if e["state"] in ("historical", "rejected", "superseded"):
            continue
        try:
            ev = stale_of_entry(analysis_root, city_id, e, source=source, cp00_eval=cp00_eval)
        except LifecycleError as exc:
            ev = {"stale": None, "error": exc.code, "products": {}, "reasons": []}
        out["checkpoints"].setdefault("CP01", []).append({"entry_id": e["entry_id"], "state": e["state"], **ev})
    return out


def prerequisite_check(analysis_root: Path, city_id: str, *, source: Any | None) -> dict[str, Any]:
    cp00 = accepted_cp00(analysis_root, city_id)
    ev = stale_of_entry(analysis_root, city_id, cp00, source=source)
    bad = {k: ev["products"][k]["reasons"] for k in CP01_CP00_DEPENDENCIES
           if k in ev["products"] and ev["products"][k]["stale"]}
    if bad:
        raise LifecycleError("prerequisite_stale", bad)
    return {"cp00_entry": cp00["entry_id"], "cp00_run_id": cp00["run_id"], "cp00_stale_products":
            {k: v["reasons"] for k, v in ev["products"].items() if v["stale"]}}


def _production_entries(analysis_root: Path, city_id: str) -> list[dict[str, Any]]:
    return [e for e in registry(analysis_root, city_id).entries("CP01")
            if e.get("production_mode") == "production" and e["state"] not in ("rejected",)]


def reuse_base(analysis_root: Path, city_id: str) -> Path | None:
    """Update kipinin yeniden kullanım tabanı: güncel kabul; yoksa en son üretim adayı."""
    reg = registry(analysis_root, city_id)
    e = reg.current("CP01") or next(iter(reversed(_production_entries(analysis_root, city_id))), None)
    if e is None:
        return None
    p = runs_root(analysis_root, city_id, "CP01") / e["run_id"]
    return p if p.is_dir() else None


def _unregistered_production_runs(analysis_root: Path, city_id: str) -> list[str]:
    """Bilimsel aşaması tamamlanmış (manifestli) ama kabul kaydında girdisi olmayan ÜRETİM yürütmeleri: sunum veya
    kayıt adımı yarım kalmıştır. Pilot/tarihsel yürütmeler (production_mode ≠ production) dahil edilmez."""
    root = runs_root(analysis_root, city_id, "CP01")
    if not root.is_dir():
        return []
    known = {e["run_id"] for e in registry(analysis_root, city_id).entries("CP01")}
    out = []
    for p in root.iterdir():
        if not (p.is_dir() and C1.RUN_ID_RE.fullmatch(p.name) and p.name not in known and (p / "manifest.json").is_file()):
            continue
        try:
            mode = json.loads((p / "run_summary.json").read_text(encoding="utf-8")).get("production_mode")
        except (OSError, ValueError):
            continue
        if mode == "production":
            out.append(p.name)
    return sorted(out)


def resumable_runs(analysis_root: Path, city_id: str) -> list[str]:
    """Sürdürülebilir yürütmeler: ``.partial-<run_id>`` klasörleri + sunumu/kaydı yarım kalmış tamamlanmış üretim
    yürütmeleri; ada göre sıralı."""
    root = runs_root(analysis_root, city_id, "CP01")
    if not root.is_dir():
        return []
    parts = [p.name[len(".partial-"):] for p in root.iterdir()
             if p.is_dir() and p.name.startswith(".partial-") and C1.RUN_ID_RE.fullmatch(p.name[len(".partial-"):])]
    return sorted(set(parts) | set(_unregistered_production_runs(analysis_root, city_id)))


def plan(analysis_root: Path, city_id: str, execution_mode: str, *, source: Any | None,
         resume_run_id: str | None = None) -> dict[str, Any]:
    """Başlatmadan önce ne yapılacağı (salt okuma). Hata kodları kullanıcıya gösterilir."""
    if execution_mode not in EXECUTION_MODES:
        raise LifecycleError("invalid_execution_mode", execution_mode)
    CheckpointRegistry().require_implemented("CP01")
    runtime_check()
    pre = prerequisite_check(analysis_root, city_id, source=source)
    prior = _production_entries(analysis_root, city_id)
    p: dict[str, Any] = {"execution_mode": execution_mode, "prerequisites": pre, "reuse_runs": [], "resume_run_id": None}
    if execution_mode == "initial" and prior:
        raise LifecycleError("initial_already_done", [e["entry_id"] for e in prior])
    if execution_mode == "initial" and _unregistered_production_runs(analysis_root, city_id):
        # Tamamlanmış ama kaydı yarım üretim yürütmesi varken ikinci bir tam arşiv üretilmez: Sürdür kullanılır.
        raise LifecycleError("initial_already_done", _unregistered_production_runs(analysis_root, city_id))
    if execution_mode == "update":
        base = reuse_base(analysis_root, city_id)
        if base is None:
            raise LifecycleError("nothing_to_update", "no production run yet; use initial")
        e = registry(analysis_root, city_id).entry(f"CP01:{base.name}")
        ev = stale_of_entry(analysis_root, city_id, e, source=source)
        p["stale"] = {k: v["reasons"] for k, v in ev["products"].items() if v["reasons"]}
        p["unverifiable"] = {k: v["unverifiable"] for k, v in ev["products"].items() if v["unverifiable"]}
        if not ev["stale"]:
            p["up_to_date"] = True
        p["reuse_runs"] = [str(base)]
    if execution_mode == "resume":
        if not resume_run_id:
            # Arayüz kimlik göndermez: tek sürdürülebilir kısmi yürütme varsa o; birden çoksa açık seçim gerekir.
            parts = resumable_runs(analysis_root, city_id)
            if not parts:
                raise LifecycleError("resume_partial_missing", None)
            if len(parts) > 1:
                raise LifecycleError("resume_run_ambiguous", parts)
            resume_run_id = parts[0]
        if not C1.RUN_ID_RE.fullmatch(resume_run_id):
            raise LifecycleError("invalid_run_id", resume_run_id)
        if (runs_root(analysis_root, city_id, "CP01") / f".partial-{resume_run_id}").is_dir():
            p["resume_stage"] = "scientific"
        elif resume_run_id in _unregistered_production_runs(analysis_root, city_id):
            # Bilim tamam; yalnız sunum kaydı + aday kaydı yapılır (bilimsel çıktılara dokunulmaz).
            p["resume_stage"] = "presentation"
        else:
            raise LifecycleError("resume_partial_missing", resume_run_id)
        p["resume_run_id"] = resume_run_id
    return p


def normalization_confirmed(normalization: dict[str, Any] | None, decisions: dict[str, Any] | None) -> bool:
    """CP01-D7: kural aralığı onaylı aralığa eşitse (``APPROVED_RANGE_CONFIRMED``) veya kayıt ``REQUIRES_OWNER_APPROVAL``
    olup kabul edilmiş CP01-D7 sabit aralığı kaydın onaylı aralığına birebir eşitse doğrulanmıştır. Başka her durum
    (D7 yok/kabul edilmemiş, aralık farklı, bilinmeyen durum) doğrulanmamıştır."""
    n = normalization or {}
    if n.get("status") == "APPROVED_RANGE_CONFIRMED":
        return True
    if n.get("status") != "REQUIRES_OWNER_APPROVAL":
        return False
    d7 = ((decisions or {}).get("decisions") or {}).get("CP01-D7") or {}
    try:
        fixed = [float(x) for x in d7.get("range_degC") or []]
        approved = [float(x) for x in n.get("approved_range_degC") or []]
    except (TypeError, ValueError):
        return False
    return d7.get("status") == "ACCEPTED" and len(fixed) == 2 and fixed == approved


def technical_validation(summary: dict[str, Any], record: dict[str, Any],
                         decisions: dict[str, Any] | None = None) -> dict[str, Any]:
    checks = {"run_technical_pass": summary.get("implementation_acceptance") == "TECHNICAL_PASS",
              "production_mode": summary.get("production_mode") == "production",
              "maps_valid": bool(record.get("maps_valid")),
              "normalization_confirmed": normalization_confirmed(record.get("normalization"), decisions)}
    return {"passed": all(checks.values()), "checks": checks,
            "presentation_id": record.get("presentation_id"),
            "review_required": [r["test_id"] for r in summary.get("review_required") or []]}


def register_candidate(analysis_root: Path, city_id: str, run: Path, record: dict[str, Any],
                       *, by: str = "system", channel: str | None = None) -> dict[str, Any]:
    run = Path(run)
    summary = json.loads((run / "run_summary.json").read_text(encoding="utf-8"))
    cp00 = (summary.get("cp00") or {}).get("cp00_results") or {}
    basis = B.cp01_basis(run, city_id=city_id, cp00_results=cp00, presentation_record=record)
    recs = json.loads((run / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]
    lims: list[str] = []
    for r in recs:
        for x in r.get("limitations") or []:
            if x not in lims:
                lims.append(x)
    inputs = sorted({json.dumps(i, sort_keys=True) for r in recs for i in (r.get("inputs") or [])})
    reg = registry(analysis_root, city_id)
    e = reg.register(checkpoint="CP01", run_id=run.name, run_dir=run.relative_to(analysis_root).as_posix(),
                     manifest_sha256=B.manifest_sha(run), implementation_version=(summary.get("code") or {}).get("sha256"),
                     method_sha256=summary.get("method_sha256"), implementation=summary.get("implementation"),
                     computation_fingerprints=summary.get("computation_fingerprints") or [],
                     inputs=[json.loads(x) for x in inputs], limitations=lims, basis=basis,
                     production_mode=summary.get("production_mode"),
                     origin={"kind": "run", "presentation_id": record.get("presentation_id"),
                             "execution_mode": summary.get("execution_mode")}, by=by, channel=channel)
    tv = technical_validation(summary, record, C1.load_cp01_decisions(city_id))
    if e["state"] == "candidate":
        e = reg.technically_validate(e["entry_id"], passed=tv["passed"], evidence=tv, by="system")
    return {"entry": e, "technical_validation": tv}


def execute(analysis_root: Path, city_id: str, execution_mode: str, *, source: Any, data_source_for_maps: Any = None,
            resume_run_id: str | None = None, log: Callable[[str], None] = print, cancel: Any = None,
            progress: Callable[[dict[str, Any]], None] | None = None, requested_by: str = "system",
            channel: str | None = None) -> dict[str, Any]:
    """Tek bir CP01 üretim yürütmesi (kilit altında). Döner: plan, özet, sunum kaydı, kayıt girdisi."""
    from ..presentation import heat_cp01_production as PP

    analysis_root = Path(analysis_root)
    root = runs_root(analysis_root, city_id, "CP01")
    root.mkdir(parents=True, exist_ok=True)
    try:
        lock = fsutil.acquire(root / ".lifecycle.lock", f"HEAT/{city_id}/CP01:{execution_mode}")
    except fsutil.LockError as exc:
        raise LifecycleError("locked", exc.detail) from None
    try:
        pl = plan(analysis_root, city_id, execution_mode, source=source, resume_run_id=resume_run_id)
        if pl.get("up_to_date"):
            return {"status": "up_to_date", "plan": pl}
        pg = progress or (lambda _r: None)
        if pl.get("resume_stage") == "presentation":
            # Bilimsel yürütme önceden tamamlandı (manifestli, değişmez); yalnız sunum + aday kaydı.
            run_id = pl["resume_run_id"]
            run_dir = root / run_id
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
        else:
            run = C1.CP01Run(city_id=city_id, source=source, out_root=root, analysis_root=analysis_root, log=log,
                             mode="production", cp00_run_id=pl["prerequisites"]["cp00_run_id"], cancel=cancel,
                             progress=pg, reuse_runs=[Path(x) for x in pl["reuse_runs"]],
                             resume_run_id=pl["resume_run_id"], execution_mode=execution_mode)
            summary = run.execute()
            run_id, run_dir = run.run_id, run.final

        def check() -> None:
            if cancel is not None and cancel.is_set():
                raise LifecycleError("cancelled", "presentation cancelled; the completed run is kept")

        rec = PP.build(run_dir, city_id=city_id, analysis_root=analysis_root,
                       data_source=data_source_for_maps or source, log=log, check=check,
                       progress=lambda r: pg({"run_id": run_id, **r, "stage": "P_" + r["stage"]}))
        reg = register_candidate(analysis_root, city_id, run_dir, rec, by=requested_by, channel=channel)
        return {"status": "completed", "plan": pl, "run_id": run_id, "summary_state": summary.get("implementation_acceptance"),
                "presentation_id": rec["presentation_id"], "entry": reg["entry"]["entry_id"],
                "entry_state": reg["entry"]["state"], "technical_validation": reg["technical_validation"]}
    finally:
        fsutil.release(root / ".lifecycle.lock", lock)


def finish_presentation(analysis_root: Path, city_id: str, run_id: str, *, data_source: Any,
                        log: Callable[[str], None] = print) -> dict[str, Any]:
    """Tamamlanmış ama sunumu/kaydı yarım kalmış bir üretim yürütmesini tamamlar (kurtarma)."""
    from ..presentation import heat_cp01_production as PP
    if not C1.RUN_ID_RE.fullmatch(run_id):
        raise LifecycleError("invalid_run_id", run_id)
    run = runs_root(analysis_root, city_id, "CP01") / run_id
    if not (run / "manifest.json").is_file():
        raise LifecycleError("run_not_completed", run_id)
    root = runs_root(analysis_root, city_id, "CP01")
    try:
        lock = fsutil.acquire(root / ".lifecycle.lock", f"HEAT/{city_id}/CP01:finish")
    except fsutil.LockError as exc:
        raise LifecycleError("locked", exc.detail) from None
    try:
        rec = PP.build(run, city_id=city_id, analysis_root=analysis_root, data_source=data_source, log=log)
        reg = register_candidate(analysis_root, city_id, run, rec)
        return {"status": "completed", "run_id": run_id, "presentation_id": rec["presentation_id"],
                "entry": reg["entry"]["entry_id"], "entry_state": reg["entry"]["state"]}
    finally:
        fsutil.release(root / ".lifecycle.lock", lock)


def import_cp00_closure(analysis_root: Path, city_id: str, *, run_id: str, closure_path: Path, commit: str,
                        decided_by: str, decided_at: str, status: str, limitations: list[str] | None) -> dict[str, Any]:
    """CP00 kapanış kaydını kabul kaydına bağlar (kapanış dosyası DEĞİŞMEZ; yalnız yolu + SHA-256 anılır).
    ``limitations`` None ise yürütmenin kendi sonuç kayıtlarındaki sınırlılıklar alınır (metin üretilmez)."""
    from .contracts import sha256_file
    run = runs_root(analysis_root, city_id, "CP00") / run_id
    if not (run / "manifest.json").is_file():
        raise LifecycleError("run_not_completed", run_id)
    basis = B.cp00_basis(run, city_id=city_id, commit=commit)
    summ = json.loads((run / "run_summary.json").read_text(encoding="utf-8")) if (run / "run_summary.json").is_file() else {}
    recs = json.loads((run / "evidence" / "results.json").read_text(encoding="utf-8"))["records"]
    if limitations is None:
        limitations = []
        for r in recs:
            for x in r.get("limitations") or []:
                if x not in limitations:
                    limitations.append(x)
    reg = registry(analysis_root, city_id)
    e = reg.register(checkpoint="CP00", run_id=run_id, run_dir=run.relative_to(analysis_root).as_posix(),
                     manifest_sha256=B.manifest_sha(run), implementation_version=commit,
                     method_sha256=summ.get("method_sha256"),
                     implementation=reg_impl(commit, city_id),
                     computation_fingerprints=sorted(r.get("computation_fingerprint") for r in recs
                                                     if r.get("computation_fingerprint")),
                     inputs=[], limitations=list(limitations), basis=basis, production_mode="production",
                     state="historical", origin={"kind": "closure_import", "closure": closure_path.name})
    rel = closure_path.relative_to(analysis_root).as_posix() if closure_path.is_relative_to(analysis_root) else closure_path.name
    return reg.import_closure_acceptance(e["entry_id"], closure_path=rel, closure_sha256=sha256_file(closure_path),
                                         status=status, decided_by=decided_by, decided_at=decided_at,
                                         limitations=list(limitations))


def reg_impl(commit: str, city_id: str) -> dict[str, Any]:
    return CheckpointRegistry().implementation_identity("CP00", city_id=city_id, commit=commit)


def register_historical(analysis_root: Path, city_id: str, cp: str, run_id: str, note: str) -> dict[str, Any]:
    """Önceki (pilot/inceleme) yürütmeleri tarihsel kayda geçirir; kabul anlamı taşımaz."""
    run = runs_root(analysis_root, city_id, cp) / run_id
    if not (run / "manifest.json").is_file():
        raise LifecycleError("run_not_completed", run_id)
    summ = json.loads((run / "run_summary.json").read_text(encoding="utf-8"))
    basis = B.cp01_basis(run, city_id=city_id) if cp == "CP01" else B.cp00_basis(run, city_id=city_id, commit=None)
    return registry(analysis_root, city_id).register(
        checkpoint=cp, run_id=run_id, run_dir=run.relative_to(analysis_root).as_posix(), manifest_sha256=B.manifest_sha(run),
        implementation_version=(summ.get("code") or {}).get("sha256"), method_sha256=summ.get("method_sha256"),
        implementation=summ.get("implementation"), computation_fingerprints=summ.get("computation_fingerprints") or [],
        inputs=[], limitations=[], basis=basis, production_mode=summ.get("production_mode", "pilot"),
        state="historical", origin={"kind": "historical_import"}, note=note)
