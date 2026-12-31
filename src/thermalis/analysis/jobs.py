"""ANALYSIS LAB işleri — DATA iş deseniyle aynı: aynı süreçte ``threading.Thread`` + diske kalıcı iş kaydı.

Ayrı bir işçi uygulaması/servis yoktur. İş kaydı ``<analysis_root>/<ANALİZ>/<şehir>/jobs/<job_id>.json`` (atomik).
Durumlar: ``queued`` → ``running`` → ``completed`` | ``failed`` | ``cancelled`` | ``up_to_date``; süreç yeniden
başladığında ``running``/``queued`` kalmış iş ``interrupted`` olur (kısmi yürütme korunur; ``resume`` ile sürdürülür).
İptal işbirliklidir: ``threading.Event`` aşamalar ve sahneler arasında denetlenir.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import fsutil

SCHEMA = "thermalis.analysis.job/1"
JOB_ID_RE = re.compile(r"job-\d{8}T\d{6}Z-[0-9a-f]{6}")
TERMINAL = ("completed", "failed", "cancelled", "up_to_date", "interrupted")


class JobError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


class JobManager:
    def __init__(self, analysis_root: Path, analysis_id: str = "HEAT"):
        self.root = Path(analysis_root)
        self.analysis_id = analysis_id
        self._threads: dict[str, threading.Thread] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.RLock()
        self._recovered: set[str] = set()

    def _dir(self, city_id: str) -> Path:
        return self.root / self.analysis_id / city_id / "jobs"

    def _path(self, city_id: str, job_id: str) -> Path:
        if not JOB_ID_RE.fullmatch(job_id or ""):
            raise JobError("invalid_job_id", job_id)
        return self._dir(city_id) / f"{job_id}.json"

    def recover(self, city_id: str) -> list[str]:
        """Bu süreçte çalışmayan ``queued``/``running`` işleri ``interrupted`` yapar (bir kez, şehir başına)."""
        out = []
        d = self._dir(city_id)
        if not d.is_dir():
            return out
        for p in sorted(d.glob("job-*.json")):
            j = fsutil.read_json(p) or {}
            jid = j.get("job_id")
            if j.get("state") in ("queued", "running") and jid not in self._threads:
                alive = j.get("pid") and int(j["pid"]) != os.getpid() and fsutil.pid_alive(int(j["pid"]))
                if alive:
                    continue
                j.update({"state": "interrupted", "finished_at": fsutil.now_utc(),
                          "error": {"code": "interrupted", "detail": "process ended before the job finished; partial run kept (resumable)"}})
                j["events"].append({"at": fsutil.now_utc(), "state": "interrupted"})
                fsutil.atomic_write_json(p, j)
                out.append(jid)
        return out

    def list(self, city_id: str) -> list[dict[str, Any]]:
        with self._lock:
            if city_id not in self._recovered:
                self.recover(city_id)
                self._recovered.add(city_id)
        d = self._dir(city_id)
        if not d.is_dir():
            return []
        with self._lock:  # iş iş parçacığının yazımıyla aynı kritik bölge (Windows paylaşım ihlali yarışı yok)
            jobs = [fsutil.read_json(p) for p in d.glob("job-*.json")]
        return sorted((j for j in jobs if j), key=lambda j: j.get("created_at") or "", reverse=True)

    def get(self, city_id: str, job_id: str) -> dict[str, Any]:
        path = self._path(city_id, job_id)
        with self._lock:
            j = fsutil.read_json(path)
        if j is None:
            raise JobError("job_not_found", job_id)
        return j

    def active(self, city_id: str) -> dict[str, Any] | None:
        return next((j for j in self.list(city_id) if j.get("state") in ("queued", "running")), None)

    def _update(self, city_id: str, job_id: str, **kw: Any) -> dict[str, Any]:
        with self._lock:
            p = self._path(city_id, job_id)
            j = fsutil.read_json(p) or {}
            ev = kw.pop("event", None)
            j.update(kw)
            if ev:
                j.setdefault("events", []).append({"at": fsutil.now_utc(), **ev})
            fsutil.atomic_write_json(p, j)
            return j

    def start(self, *, city_id: str, checkpoint: str, kind: str, params: dict[str, Any], requested_by: str,
              fn: Callable[[threading.Event, Callable[[dict[str, Any]], None]], dict[str, Any]]) -> dict[str, Any]:
        """``fn(cancel, progress) -> sonuç``. Aynı şehirde etkin iş varsa ``job_already_running``."""
        with self._lock:   # denetim + kayıt tek kritik bölgede (aynı süreçte iki eşzamanlı başlatma)
            act = self.active(city_id)
            if act is not None:
                raise JobError("job_already_running", act["job_id"])
            jid = f"job-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
            job = {"schema": SCHEMA, "job_id": jid, "analysis_id": self.analysis_id, "city_id": city_id,
                   "checkpoint": checkpoint, "kind": kind, "params": params, "requested_by": requested_by,
                   "state": "queued", "created_at": fsutil.now_utc(), "started_at": None, "finished_at": None,
                   "pid": os.getpid(), "progress": None, "result": None, "error": None,
                   "events": [{"at": fsutil.now_utc(), "state": "queued"}]}
            self._dir(city_id).mkdir(parents=True, exist_ok=True)
            fsutil.atomic_write_json(self._path(city_id, jid), job)
        ev = threading.Event()
        self._cancel[jid] = ev

        def progress(rec: dict[str, Any]) -> None:
            try:
                self._update(city_id, jid, progress={k: rec.get(k) for k in ("run_id", "stage", "done", "total", "detail", "current", "at")})
            except OSError:
                pass

        def body() -> None:
            self._update(city_id, jid, state="running", started_at=fsutil.now_utc(), event={"state": "running"})
            try:
                res = fn(ev, progress)
                st = res.get("status") if isinstance(res, dict) else None
                state = "up_to_date" if st == "up_to_date" else "completed"
                self._update(city_id, jid, state=state, finished_at=fsutil.now_utc(), result=res, event={"state": state})
            except BaseException as exc:  # noqa: BLE001 — iş kaydı her durumda kapanır
                code = getattr(exc, "code", type(exc).__name__)
                state = "cancelled" if (code == "cancelled" or ev.is_set()) else "failed"
                detail = getattr(exc, "detail", None)
                self._update(city_id, jid, state=state, finished_at=fsutil.now_utc(),
                             error={"code": code, "detail": detail if isinstance(detail, (str, int, float, list, dict, type(None))) else str(detail),
                                    "trace_tail": traceback.format_exc().splitlines()[-3:]},
                             event={"state": state, "code": code})
            finally:
                self._threads.pop(jid, None)
                self._cancel.pop(jid, None)

        t = threading.Thread(target=body, name=f"analysis-job-{jid}", daemon=True)
        self._threads[jid] = t
        t.start()
        return job

    def cancel(self, city_id: str, job_id: str, requested_by: str) -> dict[str, Any]:
        j = self.get(city_id, job_id)
        if j.get("state") in TERMINAL:
            raise JobError("job_not_active", j.get("state"))
        ev = self._cancel.get(job_id)
        if ev is None:
            raise JobError("job_not_in_this_process", job_id)
        ev.set()
        return self._update(city_id, job_id, cancel_requested_by=requested_by, event={"state": "cancel_requested"})

    def wait(self, job_id: str, timeout: float | None = None) -> None:
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)
