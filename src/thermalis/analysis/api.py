"""ANALYSIS LAB okuma/iş API'si (``/api/analysis/v1/...``) — en küçük yüzey.

* Okumalar: checkpoint listesi (uygulanmış/uygulanmamış + önkoşullar), şehir özeti, kabul kaydı, STALE gerekçeleri,
  yürütmeler (özet, kontroller/QA, ilerleme, hata), sunum kaydı ve önizleme PNG'leri (yalnız doğrulanmış kimlikler ve
  manifestte kayıtlı dosyalar), işler.
* Durum değiştirenler (iş başlatma, iptal, sahip kararı) yalnız yerel doğrulama kanalıyla (bileşen anahtarı veya UI
  oturumu). Kalıcı üretim yürütmesi ayrıca açık ``confirm_production`` ister. Yayın uç noktası YOKTUR.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

CITY_RE = re.compile(r"[a-z][a-z0-9_]{1,40}")
CP_RE = re.compile(r"CP\d{2}")
PRES_RE = re.compile(r"pres-[0-9a-f]{16}")
MAP_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,120}")
ENTRY_RE = re.compile(r"CP\d{2}:(cp\d{2}-\d{8}T\d{6}Z-[0-9a-f]{6})")
LOCALES = {"tr": "tr-TR", "en": "en"}
# İş API'si yalnız bu checkpoint'lerin üretim yürütmesini başlatır (lifecycle.execute CP01'e özgüdür). Tek yer.
JOB_CHECKPOINTS = ("CP01",)


class JobRequest(BaseModel):
    checkpoint: str = Field(pattern=r"^CP01$")  # = JOB_CHECKPOINTS (test eşitliği doğrular)
    execution: str = Field(pattern=r"^(initial|update|full|resume)$")
    resume_run_id: str | None = Field(default=None, max_length=64)
    confirm_production: bool = False


class OwnerDecision(BaseModel):
    decision: str = Field(pattern=r"^(accept|accept_with_limitations|reject)$")
    decided_by: str = Field(min_length=1, max_length=120)
    decision_ref: str = Field(min_length=1, max_length=400)
    limitations: list[str] = Field(default_factory=list, max_length=100)
    note: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = None


def register(app: FastAPI, *, analysis_root: Callable[[], Path], error: Callable[[int, str], Exception],
             verification_channel: Callable[[Request], str | None],
             derived_releases: Callable[[], list[dict[str, Any]]] | None = None) -> None:
    """``derived_releases``: DATA türetilmiş sürüm otoritesi (kabuk enjekte eder). Verilmezse veya hata verirse yayın
    durumu ``unverified`` gösterilir — kabulden yayın çıkarılmaz, sabit bir durum yazılmaz."""
    from .jobs import JobError, JobManager

    def authority() -> list[dict[str, Any]] | None:
        if derived_releases is None:
            return None
        try:
            return list(derived_releases())
        except Exception:  # noqa: BLE001 — DATA otoritesi okunamadı: doğrulanamaz
            return None

    managers: dict[str, JobManager] = {}

    def jobs() -> JobManager:
        root = str(analysis_root())
        if root not in managers:
            managers[root] = JobManager(Path(root))
        return managers[root]

    def city_ok(city: str) -> str:
        from .heat.cp00 import load_city
        if not CITY_RE.fullmatch(city or ""):
            raise error(400, "invalid_city")
        try:
            cfg = load_city(city)
        except Exception:  # noqa: BLE001
            raise error(404, "city_not_configured") from None
        if "cp01" not in cfg:
            raise error(404, "city_not_configured")
        return city

    def run_id_ok(cp: str, run_id: str) -> None:
        if not CP_RE.fullmatch(cp or "") or not re.fullmatch(rf"{cp.lower()}-\d{{8}}T\d{{6}}Z-[0-9a-f]{{6}}", run_id or ""):
            raise error(400, "invalid_run_id")

    def code_of(exc: Exception) -> str:
        return str(getattr(exc, "code", None) or type(exc).__name__)

    def reg(city: str):
        from .heat.lifecycle import registry
        return registry(analysis_root(), city)

    def source(request: Request):
        from .heat.data_client import HttpDataSource
        return HttpDataSource(str(request.base_url).rstrip("/"))

    def declared(cp: str) -> dict[str, Any]:
        """Checkpoint uygulama bildirimi (veri güdümlü; bildirimi olmayan → 404)."""
        from .checkpoints import CheckpointError, CheckpointRegistry
        if not CP_RE.fullmatch(cp or ""):
            raise error(400, "invalid_checkpoint")
        try:
            return CheckpointRegistry().require_implemented(cp)
        except CheckpointError:
            raise error(404, "checkpoint_not_implemented") from None

    def city_rel(template: str, city: str) -> Path:
        """Bildirimdeki ``HEAT/{city}/...`` şablonunu analiz kökü altında güvenli göreli yola çevirir."""
        rel = template.replace("{city}", city)
        parts = rel.split("/")
        if not rel.startswith("HEAT/") or any(p in ("", ".", "..") for p in parts):
            raise error(500, "invalid_declaration")
        return analysis_root().joinpath(*parts)

    def presentation_dir(city: str, cp: str, run_id: str, pres_id: str) -> Path:
        return analysis_root() / "HEAT" / city / cp / "presentations" / run_id / pres_id

    # ---- okuma -------------------------------------------------------------------------------------------------
    @app.get("/api/analysis/v1/heat/checkpoints")
    def heat_checkpoints() -> dict:
        from .checkpoints import CheckpointRegistry
        return {"analysis_id": "HEAT", "checkpoints": CheckpointRegistry().checkpoints()}

    @app.get("/api/analysis/v1/heat/{city}/overview")
    def heat_overview(city: str) -> dict:
        city_ok(city)
        from .accepted import RegistryError
        from .checkpoints import CheckpointRegistry
        cr = CheckpointRegistry()
        try:
            rg = reg(city).load()
        except RegistryError as exc:
            raise error(409, exc.code) from None
        from .publication_state import derive_publication_state, owner_limitations
        releases = authority()
        cps = []
        for c in cr.checkpoints():
            cp = c["id"]
            ents = [e for e in rg["entries"] if e["checkpoint"] == cp]
            cur_id = rg["current"].get(cp)
            cur = next((e for e in ents if e["entry_id"] == cur_id), None)
            impl = c["implementation"] or {}
            caps = {"runs": bool(impl.get("result_discovery")),
                    "presentation": bool((impl.get("presentation") or {}).get("policy")),
                    "jobs": cp in JOB_CHECKPOINTS and bool(c["execution_modes"]),
                    "stale_evaluation": bool(c["products"])}
            cps.append({"checkpoint": cp, "status": c["status"], "title": c["title"], "line": c.get("line"),
                        "prerequisites": c["prerequisites"], "execution_modes": c["execution_modes"],
                        "capabilities": caps,
                        "current_entry": cur_id, "entries": [_entry_view(e) for e in ents],
                        "publication": derive_publication_state(cur, releases, analysis_id="HEAT", checkpoint=cp,
                                                                city_id=city),
                        "owner_limitations": owner_limitations(cur, analysis_root()) if cur else None})
        return {"city_id": city, "registry_version": rg["registry_version"], "checkpoints": cps,
                "active_job": jobs().active(city),
                "publication": {"model": "derived_per_checkpoint",
                                "data_authority": "available" if releases is not None else "unavailable"}}

    @app.get("/api/analysis/v1/heat/{city}/registry")
    def heat_registry(city: str) -> dict:
        city_ok(city)
        from .accepted import RegistryError
        try:
            rg = reg(city).load()
        except RegistryError as exc:
            raise error(409, exc.code) from None
        return {**rg, "entries": [_entry_view(e, full=True) for e in rg["entries"]]}

    @app.get("/api/analysis/v1/heat/{city}/stale")
    def heat_stale(city: str, request: Request, offline: bool = False) -> dict:
        city_ok(city)
        from .heat.lifecycle import LifecycleError, stale_report
        src = None if offline else source(request)
        try:
            return {"offline": offline, **stale_report(analysis_root(), city, source=src)}
        except LifecycleError as exc:
            raise error(409, exc.code) from None
        finally:
            if src is not None:
                src.close()

    @app.get("/api/analysis/v1/heat/{city}/plan")
    def heat_plan(city: str, request: Request, execution: str, resume_run_id: str | None = None) -> dict:
        city_ok(city)
        from .heat.lifecycle import LifecycleError, plan
        src = source(request)
        try:
            return {"status": "ready", **plan(analysis_root(), city, execution, source=src, resume_run_id=resume_run_id)}
        except LifecycleError as exc:
            return {"status": "blocked", "error": exc.code, "detail": _jsonable(exc.detail)}
        finally:
            src.close()

    @app.get("/api/analysis/v1/heat/{city}/runs/{cp}")
    def heat_runs(city: str, cp: str) -> dict:
        city_ok(city)
        disc = declared(cp).get("result_discovery")
        if not disc:
            raise error(404, "checkpoint_has_no_result_discovery")
        root = city_rel(disc["runs_root"], city)
        idx = _read(root / disc.get("index", "runs_index.json")) or {"runs": []}
        partial = sorted(p.name.removeprefix(".partial-") for p in root.glob(".partial-*") if p.is_dir()) if root.is_dir() else []
        return {"checkpoint": cp, "runs": idx.get("runs", [])[-200:], "resumable": partial}

    @app.get("/api/analysis/v1/heat/{city}/runs/{cp}/{run_id}")
    def heat_run(city: str, cp: str, run_id: str) -> dict:
        city_ok(city)
        run_id_ok(cp, run_id)
        root = analysis_root() / "HEAT" / city / cp / "runs"
        final, part = root / run_id, root / f".partial-{run_id}"
        if final.is_dir():
            s = _read(final / "run_summary.json") or {}
            checks = (_read(final / "evidence" / "checks.json") or {}).get("checks", [])
            keep = ("run_id", "checkpoint", "production_mode", "execution_mode", "implementation_acceptance",
                    "review_required", "scientific_status", "approval_status", "inventory", "owner_exclusions", "reuse",
                    "production_scenes", "grid_id", "started_at", "finished_at", "stage_timings_s", "cp00")
            return {"state": "completed", "summary": {k: s.get(k) for k in keep},
                    "checks": [{k: c.get(k) for k in ("test_id", "description", "expected", "actual", "result")} for c in checks],
                    "failed_checks": [c.get("test_id") for c in checks if c.get("result") not in ("PASS", "SKIPPED")]}
        if part.is_dir():
            return {"state": "partial", "progress": _read(part / "state" / "progress.json"),
                    "failure": _read(part / "state" / "failure.json"), "resumable": True}
        raise error(404, "run_not_found")

    @app.get("/api/analysis/v1/heat/{city}/runs/CP01/{run_id}/presentation")
    def heat_presentation(city: str, run_id: str) -> dict:
        city_ok(city)
        run_id_ok("CP01", run_id)
        from .presentation.heat_cp01_production import latest
        d = latest(analysis_root(), city, run_id)
        if d is None:
            return {"state": "none"}
        rec = _read(d / "presentation_record.json") or {}
        idx = _read(d / "presentation_index.json") or {}
        maps = [{"map_id": m["map_id"], "item": m.get("item"), "validation_status": m.get("validation_status"),
                 "qa_status": (m.get("render") or {}).get("qa_status"), "locales": m.get("locales")}
                for m in idx.get("maps", [])]
        return {"state": "present", "presentation_id": d.name, "record": rec, "maps": maps,
                "normalization": _read(d / "normalization" / "display_normalization.json")}

    @app.get("/api/analysis/v1/heat/{city}/checkpoints/{cp}/presentation")
    def heat_checkpoint_presentation(city: str, cp: str) -> dict:
        """Checkpoint'in GÜNCEL kabul girdisine bağlı sunum kaydı (``origin.presentation_id``; mtime ile seçim yok)."""
        city_ok(city)
        impl = declared(cp)
        if not (impl.get("presentation") or {}).get("policy"):
            return {"state": "not_supported", "checkpoint": cp}
        from .accepted import RegistryError
        try:
            rg = reg(city).load()
        except RegistryError as exc:
            raise error(409, exc.code) from None
        cur_id = rg["current"].get(cp)
        cur = next((e for e in rg["entries"] if e["entry_id"] == cur_id), None)
        if cur is None:
            return {"state": "no_accepted_result", "checkpoint": cp}
        pres_id = (cur.get("origin") or {}).get("presentation_id")
        run_id = cur.get("run_id") or ""
        base = {"checkpoint": cp, "entry_id": cur_id, "run_id": run_id, "presentation_id": pres_id}
        if not pres_id or not PRES_RE.fullmatch(pres_id):
            return {"state": "none", **base}
        run_id_ok(cp, run_id)
        d = presentation_dir(city, cp, run_id, pres_id)
        idx = _read(d / "presentation_index.json")
        if idx is None:
            return {"state": "missing", **base}
        maps = []
        for m in idx.get("maps", []):
            r = m.get("render") or {}
            st = r.get("statuses") or {}
            maps.append({"map_id": m["map_id"], "item": m.get("item"), "locales": m.get("locales"),
                         "validation_status": m.get("validation_status"),
                         "qa_status": r.get("qa_status") or st.get("cartographic_qa_status"),
                         "scientific_acceptance_status": st.get("scientific_acceptance_status"),
                         "publication_eligibility_status": st.get("publication_eligibility_status")})
        return {"state": "present", **base, "record": _read(d / "presentation_record.json") or {}, "maps": maps,
                "normalization": _read(d / "normalization" / "display_normalization.json")}

    @app.get("/api/analysis/v1/heat/{city}/presentations/{cp}/{run_id}/{pres_id}/preview/{map_id}")
    def heat_checkpoint_preview(city: str, cp: str, run_id: str, pres_id: str, map_id: str,
                                locale: str = "tr") -> FileResponse:
        city_ok(city)
        declared(cp)
        run_id_ok(cp, run_id)
        return _preview(presentation_dir(city, cp, run_id, pres_id), pres_id, map_id, locale)

    def _preview(base: Path, pres_id: str, map_id: str, locale: str) -> FileResponse:
        if not PRES_RE.fullmatch(pres_id) or not MAP_RE.fullmatch(map_id) or locale not in LOCALES:
            raise error(400, "invalid_identifier")
        from .heat.contracts import sha256_file
        from .presentation.heat_cp01_production import asset
        idx = _read(base / "presentation_index.json") or {}
        m = next((x for x in idx.get("maps", []) if x.get("map_id") == map_id), None)
        if m is None:
            raise error(404, "map_not_found")
        try:   # kendi paketi veya SHA-256 ile bağlı başvurulan önceki paket
            p, want = asset(base, m, f"{LOCALES[locale]}_screen_preview.png")
        except (OSError, KeyError, ValueError):
            raise error(404, "preview_unavailable")
        if want is None or not p.is_file() or sha256_file(p) != want:
            raise error(404, "preview_unavailable")
        # PKG-05: URL (çalıştırma, sunum, harita, dil) SHA-256'ya bağlı değişmez içeriktir → tarayıcı önbelleği yeniden
        # istemez (dil geri değiştirildiğinde yeniden indirme yok). Yalnız yerel tarayıcı (private).
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=86400, immutable",
                                                                "ETag": f'"{want}"'})

    @app.get("/api/analysis/v1/heat/{city}/presentations/{run_id}/{pres_id}/preview/{map_id}")
    def heat_preview(city: str, run_id: str, pres_id: str, map_id: str, locale: str = "tr") -> FileResponse:
        city_ok(city)
        run_id_ok("CP01", run_id)  # geriye uyumlu CP01 yolu
        return _preview(presentation_dir(city, "CP01", run_id, pres_id), pres_id, map_id, locale)

    @app.get("/api/analysis/v1/heat/{city}/jobs")
    def heat_jobs(city: str) -> dict:
        city_ok(city)
        return {"jobs": jobs().list(city)[:50]}

    @app.get("/api/analysis/v1/heat/{city}/jobs/{job_id}")
    def heat_job(city: str, job_id: str) -> dict:
        city_ok(city)
        try:
            return jobs().get(city, job_id)
        except JobError as exc:
            raise error(404 if exc.code == "job_not_found" else 400, exc.code) from None

    # ---- durum değiştirenler -----------------------------------------------------------------------------------
    @app.post("/api/analysis/v1/heat/{city}/jobs", status_code=202)
    def heat_start_job(city: str, payload: JobRequest, request: Request) -> dict:
        city_ok(city)
        channel = verification_channel(request)
        if channel is None:
            raise error(403, "verification_not_authorized")
        if not payload.confirm_production:
            raise error(400, "production_confirmation_required")
        from .heat.lifecycle import LifecycleError, execute, plan
        base = str(request.base_url).rstrip("/")
        src = source(request)
        try:
            pl = plan(analysis_root(), city, payload.execution, source=src, resume_run_id=payload.resume_run_id)
        except LifecycleError as exc:
            raise error(409, exc.code) from None
        finally:
            src.close()
        root = analysis_root()
        # Sürdürmede plan tarafından çözülen yürütme kimliği iş kaydına sabitlenir (iş ne sürdürdüğünü açıkça gösterir).
        resume_run_id = pl.get("resume_run_id") or payload.resume_run_id
        params = {**payload.model_dump(), "resume_run_id": resume_run_id}

        def fn(cancel, progress):
            from .heat.data_client import HttpDataSource
            s = HttpDataSource(base)
            try:
                return execute(root, city, payload.execution, source=s, resume_run_id=resume_run_id,
                               cancel=cancel, progress=progress, requested_by=channel, channel=channel, log=lambda _m: None)
            finally:
                s.close()
        try:
            return jobs().start(city_id=city, checkpoint=payload.checkpoint, kind=f"production:{payload.execution}",
                                params=params, requested_by=channel, fn=fn)
        except JobError as exc:
            raise error(409, exc.code) from None

    @app.post("/api/analysis/v1/heat/{city}/jobs/{job_id}/cancel")
    def heat_cancel_job(city: str, job_id: str, request: Request) -> dict:
        city_ok(city)
        channel = verification_channel(request)
        if channel is None:
            raise error(403, "verification_not_authorized")
        try:
            return jobs().cancel(city, job_id, channel)
        except JobError as exc:
            raise error(404 if exc.code == "job_not_found" else 409, exc.code) from None

    @app.post("/api/analysis/v1/heat/{city}/registry/{entry_id}/decision")
    def heat_owner_decision(city: str, entry_id: str, payload: OwnerDecision, request: Request) -> dict:
        city_ok(city)
        channel = verification_channel(request)
        if channel is None:
            raise error(403, "verification_not_authorized")
        if not ENTRY_RE.fullmatch(entry_id):
            raise error(400, "invalid_entry_id")
        from .accepted import RegistryError
        try:
            e = reg(city).owner_decide(entry_id, decision=payload.decision, decided_by=payload.decided_by,
                                       channel=channel, decision_ref=payload.decision_ref,
                                       limitations=payload.limitations, note=payload.note,
                                       expected_version=payload.expected_version)
        except RegistryError as exc:
            raise error(404 if exc.code == "entry_not_found" else 409, exc.code) from None
        return _entry_view(e, full=True)


def _read(p: Path) -> Any:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _jsonable(x: Any) -> Any:
    try:
        json.dumps(x)
        return x
    except TypeError:
        return str(x)


def _entry_view(e: dict[str, Any], full: bool = False) -> dict[str, Any]:
    """Kayıt girdisinin API görünümü. Kayıttaki ``publication_status`` kayıt anında dondurulmuş tarihsel değerdir
    (OD-H1): ``publication_status_at_registration`` adıyla verilir; güncel yayın durumu overview ``publication``
    nesnesindedir. Yayın kayıtları depolama hedefi (sağlayıcı/kova) OLMADAN verilir. Kayıt dosyası değiştirilmez."""
    keys = ["entry_id", "checkpoint", "run_id", "state", "production_mode", "created_at", "owner_decision",
            "stale_flags", "origin", "manifest_sha256"]
    if full:
        keys += ["events", "limitations", "implementation_version", "method_sha256", "computation_fingerprints"]
    out = {k: e.get(k) for k in keys}
    out["publication_status_at_registration"] = e.get("publication_status")
    out["publications"] = [{k: p.get(k) for k in ("dataset_id", "version", "release_id", "published_at")}
                           for p in (e.get("publications") or []) if isinstance(p, dict)]
    if full:  # ham kayıt notları (aday aşaması dahil) — sahip sınırlılıkları owner_decision.limitations'tadır
        out["registration_notes"] = out.pop("limitations")
    return out
