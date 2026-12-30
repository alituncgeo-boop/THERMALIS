"""THERMALIS D04 CP03: HeatWorkspace içinde salt-okunur, kısıtlı (RESTRICTED) sonuç görünümü.

Her erişimden (PNG dahil) önce ``verification_channel(request)`` zorunludur. Her istekte kabul kaydı, yayın
tanımı, mirror durumu ve SHA yeniden doğrulanır (önbellek yok). Yanıtlar depo kimliği, yol veya ham dosya içermez.
Hata ayrıntıları dışarı sızdırılmaz (fail closed). Yetkilendirme tamamlanmadan hiçbir kısıtlı içerik okunmaz.

Not: ``_accepted``, ``_settings``, ``_derived`` ve ``_stores`` dış bağımlılık sınırlarıdır. ``..settings`` gibi
içe aktarma yolları ``api.py`` bağlanırken ayarlanabilir; testler bunları monkeypatch eder.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

__all__ = ["register_view"]

DATASET = "THERMALIS_DERIVED/HEAT_CP03/ISTANBUL"
CITY = "istanbul"
CP = "CP03"
GATE = "CP03-C1"
GATE_ENFORCEMENT = "comparison_restricted"
ACCESS_CLASS = "RESTRICTED"
AUTH_STATUS = "authorized_current"
STATE_OK = "accepted_with_limitations"
LIMITATIONS = (
    "descriptive_support_only",
    "grid_30m_not_measurement",
    "no_trend_anomaly_p90_q2_cross_regime_admin_stats",
    "cp03d_waits_cp06",
)
EXPECTED_CHECKS = [f"V{n:02d}" for n in range(1, 11)]
RUN_RE = re.compile(r"cp03-\d{8}T\d{6}Z-[0-9a-f]{6}")
ENTRY_RE = re.compile(r"CP03:(cp03-\d{8}T\d{6}Z-[0-9a-f]{6})")
TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
ID_RE = re.compile(r"[0-9a-f]{32}")
VID_RE = re.compile(r"V\d{2}")
MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")
PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}(/[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}){0,6}")
MAP_RE = re.compile(
    r"archive_figures/pres-[0-9a-f]{16}/maps/previews/(heat-istanbul-cp03-[a-z0-9-]{1,100})"
    r"/pres_[0-9a-f]{24}/(en|tr-TR)_screen_preview\.png"
)
RESULTS_REL = "scientific/evidence/results.json"
VERIFY_REL = "scientific/evidence/verification_v01_v10.json"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class _Fail(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


# ---- dış bağımlılık sınırları -----------------------------------------------------------------------------------
def _accepted(root: Path):
    from .accepted import AcceptedRegistry
    return AcceptedRegistry(root, "HEAT", CITY)


def _settings() -> tuple[Any, Path]:
    from ..settings import effective_data_root, load_settings
    settings = load_settings()
    return settings, Path(effective_data_root(settings))


def _derived():
    from ..cloud import derived
    return derived


def _stores(settings: Any):
    from ..objectstore.factory import cloud_store, object_cache
    from ..objectstore.prefixed import namespaced
    return namespaced(cloud_store(settings, "publisher"), settings.cloud.namespace), object_cache(settings)


# ---- yardımcılar -------------------------------------------------------------------------------------------------
def _d(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _s(v: Any, n: int = 120) -> str | None:
    return v if isinstance(v, str) and 0 < len(v) <= n and v.isprintable() else None


def _i(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _ints(v: Any, n: int, lo: int, hi: int) -> list[int] | None:
    if isinstance(v, list) and 0 < len(v) <= n and all(_i(x) is not None and lo <= x <= hi for x in v):
        return list(v)
    return None


def _gate_ok(gates: Any) -> bool:
    return isinstance(gates, list) and any(
        isinstance(g, dict) and g.get("id") == GATE and g.get("enforcement") == GATE_ENFORCEMENT for g in gates
    )


def _opaque(release_id: str, rel: str) -> str:
    return hashlib.sha256(f"thermalis-cp03-map\0{release_id}\0{rel}".encode()).hexdigest()[:32]


def _context(root: Path) -> dict:
    settings, data_root = _settings()
    if root.resolve() != (data_root / "analysis_lab").resolve():
        raise _Fail(503, "cp03_unavailable")
    cur = _accepted(root).current(CP)
    if not isinstance(cur, dict) or cur.get("state") != STATE_OK:
        raise _Fail(409, "cp03_not_accepted")
    if cur.get("stale_flags"):
        raise _Fail(409, "cp03_stale")
    run_id, entry = cur.get("run_id"), cur.get("entry_id")
    m = ENTRY_RE.fullmatch(entry) if isinstance(entry, str) else None
    if not (isinstance(run_id, str) and RUN_RE.fullmatch(run_id) and m and m.group(1) == run_id):
        raise _Fail(409, "cp03_not_accepted")
    pubs = [p for p in cur.get("publications") or [] if isinstance(p, dict) and p.get("dataset_id") == DATASET]
    if len(pubs) != 1:
        raise _Fail(409, "cp03_not_accepted")
    rid, version = pubs[0].get("release_id"), pubs[0].get("version")
    if not (isinstance(rid, str) and SHA_RE.fullmatch(rid) and isinstance(version, str) and TOKEN_RE.fullmatch(version)):
        raise _Fail(409, "cp03_not_accepted")
    d = _derived().describe(data_root, DATASET, version, detail=True)
    if not isinstance(d, dict):
        raise _Fail(503, "cp03_unavailable")
    if d.get("release_id") != rid:
        raise _Fail(409, "cp03_stale")
    if d.get("stale_flags"):
        raise _Fail(409, "cp03_stale")
    if not (
        d.get("status") == AUTH_STATUS
        and d.get("access_class") == ACCESS_CLASS
        and d.get("checkpoint", CP) == CP
        and d.get("city_id", CITY) == CITY
        and _gate_ok(d.get("gates"))
    ):
        raise _Fail(403, "cp03_not_authorized")
    return {"settings": settings, "data_root": data_root, "run_id": run_id, "version": version, "release_id": rid}


def _objects(ctx: dict) -> dict[str, tuple[str, int]]:
    _folder, location, commit = _derived()._mirror_state(ctx["data_root"], DATASET, ctx["version"])
    if not (isinstance(location, dict) and isinstance(commit, dict)):
        raise _Fail(502, "cp03_integrity")
    if location.get("release_id") != ctx["release_id"] or _derived().release_id(commit) != ctx["release_id"]:
        raise _Fail(409, "cp03_stale")
    prefix = location.get("release_prefix")
    raw = commit.get("objects")
    if not (isinstance(prefix, str) and prefix and isinstance(raw, list)):
        raise _Fail(502, "cp03_integrity")
    prefix += "payload/"
    out: dict[str, tuple[str, int]] = {}
    for o in raw:
        if not isinstance(o, dict):
            continue
        key, sha, size = o.get("key"), o.get("sha256"), _i(o.get("size"))
        if isinstance(key, str) and key.startswith(prefix) and isinstance(sha, str) and SHA_RE.fullmatch(sha) \
                and size is not None:
            out[key[len(prefix):]] = (sha, size)
    return out


def _read(ctx: dict, objs: dict, rel: str, limit: int) -> bytes:
    meta = objs.get(rel)
    if not meta or meta[1] > limit:
        raise _Fail(502, "cp03_integrity")
    store, cache = _stores(ctx["settings"])
    res = _derived().materialize(ctx["data_root"], store, cache, DATASET, ctx["version"], rel, purpose="archive")
    if not (isinstance(res, dict) and res.get("status") == AUTH_STATUS and res.get("release_id") == ctx["release_id"]):
        raise _Fail(502, "cp03_integrity")
    p = Path(res["path"])
    if p.stat().st_size != meta[1]:
        raise _Fail(502, "cp03_integrity")
    data = p.read_bytes()
    if len(data) != meta[1] or hashlib.sha256(data).hexdigest() != meta[0]:
        raise _Fail(502, "cp03_integrity")
    return data


def _json(ctx: dict, objs: dict, rel: str, limit: int) -> dict:
    try:
        obj = json.loads(_read(ctx, objs, rel, limit))
    except ValueError:
        raise _Fail(502, "cp03_integrity") from None
    if not isinstance(obj, dict):
        raise _Fail(502, "cp03_integrity")
    return obj


def _years(tmp: dict) -> list[int] | None:
    """Yıl aralığı: ``years`` (tam 2 eleman) veya aylık kayıtlarda ``months`` (YYYY-AA) listesinden türetilir."""
    if "years" in tmp:
        y = _ints(tmp.get("years"), 2, 1800, 3000)
        if y is None or len(y) != 2 or y[0] > y[1]:
            raise _Fail(502, "cp03_integrity")
        return y
    if "months" in tmp:
        months = tmp.get("months")
        if not (isinstance(months, list) and 0 < len(months) <= 1200):
            raise _Fail(502, "cp03_integrity")
        ys = []
        for mo in months:
            mm = MONTH_RE.fullmatch(mo) if isinstance(mo, str) else None
            if not mm or not 1800 <= int(mm.group(1)) <= 3000:
                raise _Fail(502, "cp03_integrity")
            ys.append(int(mm.group(1)))
        return [min(ys), max(ys)]
    return None


def _record(rec: dict, objs: dict) -> dict:
    ident, par = _d(rec.get("identity")), _d(_d(rec.get("identity")).get("parameters"))
    tmp, cov = _d(ident.get("temporal")), _d(rec.get("coverage"))
    metric, quality = _s(ident.get("metric_id")), _s(par.get("quality"), 16)
    period = _s(par.get("period"), 32)  # aylık ve yıllık kayıtlarda yoktur
    outputs = rec.get("outputs")
    if not (metric and quality and isinstance(outputs, list)):
        raise _Fail(502, "cp03_integrity")
    rasters = []
    for o in map(_d, outputs):
        if o.get("kind") != "raster":
            continue
        path, sha = o.get("path"), o.get("sha256")
        if not (isinstance(path, str) and PATH_RE.fullmatch(path) and isinstance(sha, str) and SHA_RE.fullmatch(sha)):
            raise _Fail(502, "cp03_integrity")
        meta = objs.get("scientific/" + path)
        if not meta or meta[0] != sha:
            raise _Fail(502, "cp03_integrity")
        nodata = _f(o.get("nodata"))
        rasters.append({
            "name": PurePosixPath(path).name, "item": _s(o.get("item")), "unit": _s(o.get("unit"), 32),
            "nodata": nodata if nodata is not None else _s(o.get("nodata"), 16),
        })
    if not rasters:
        raise _Fail(502, "cp03_integrity")
    return {
        "metric_id": metric, "unit": _s(ident.get("unit"), 32), "product": _s(par.get("product"), 64),
        "quality": quality, "period": period, "min_complete_seasons": _i(par.get("min_complete_seasons")),
        "years": _years(tmp), "season_months": _ints(tmp.get("season_months"), 12, 1, 12),
        "coverage": {
            "domain_cells": _i(cov.get("domain_cells")),
            "published_domain_cells": _i(cov.get("published_domain_cells")),
            "published_share_of_domain": _f(cov.get("published_share_of_domain")),
            "status_label": _s(cov.get("status_label"), 64),
        },
        "rasters": rasters,
    }


def _verification(raw: dict) -> dict:
    checks = []
    for c in raw.get("checks") if isinstance(raw.get("checks"), list) else []:
        cid, st = _s(_d(c).get("id"), 8), _s(_d(c).get("status"), 16)
        if not (cid and VID_RE.fullmatch(cid) and st):
            raise _Fail(502, "cp03_integrity")
        checks.append({"id": cid, "status": st})
    complete = sorted(c["id"] for c in checks) == EXPECTED_CHECKS  # V01..V10 tam birer kez
    return {"all_pass": raw.get("all_pass") is True and complete and all(c["status"] == "PASS" for c in checks),
            "checks": checks}


def _results(root: Path) -> dict:
    ctx = _context(root)
    objs = _objects(ctx)
    res = _json(ctx, objs, RESULTS_REL, 4_000_000)
    ver = _json(ctx, objs, VERIFY_REL, 1_000_000)
    recs = res.get("records")
    if not (isinstance(recs, list) and recs):
        raise _Fail(502, "cp03_integrity")
    for r in recs:  # süzme yok: her kayıt kabul edilen koşuya ait olmalı
        if not (isinstance(r, dict) and r.get("run_id") == ctx["run_id"]):
            raise _Fail(502, "cp03_integrity")
    mine = [_record(r, objs) for r in recs]
    maps = []
    for rel in sorted(objs):
        m = MAP_RE.fullmatch(rel)
        if m:
            maps.append({"id": _opaque(ctx["release_id"], rel), "map": m.group(1),
                         "locale": "tr" if m.group(2) == "tr-TR" else "en"})
    return {"checkpoint": CP, "city": CITY, "state": STATE_OK, "version": ctx["version"], "records": mine,
            "verification": _verification(ver), "maps": maps, "limitations": list(LIMITATIONS)}


def _map(root: Path, map_id: str) -> bytes:
    if not ID_RE.fullmatch(map_id):
        raise _Fail(404, "map_not_found")
    ctx = _context(root)
    objs = _objects(ctx)
    rel = next((r for r in sorted(objs) if MAP_RE.fullmatch(r) and _opaque(ctx["release_id"], r) == map_id), None)
    if rel is None:
        raise _Fail(404, "map_not_found")
    data = _read(ctx, objs, rel, 16_000_000)
    if not data.startswith(PNG_MAGIC):
        raise _Fail(502, "cp03_integrity")
    return data


def _map_spec(root: Path, map_id: str) -> dict:
    """Seçilen TEK paftanın yayındaki MapSpec özeti (başlığın metrik/dönem/birim/ürün anlamı). Yalnız okuma."""
    if not ID_RE.fullmatch(map_id):
        raise _Fail(404, "map_not_found")
    ctx = _context(root)
    objs = _objects(ctx)
    rel = next((r for r in sorted(objs) if MAP_RE.fullmatch(r) and _opaque(ctx["release_id"], r) == map_id), None)
    if rel is None:
        raise _Fail(404, "map_not_found")
    slug = MAP_RE.fullmatch(rel).group(1)
    spec_rel = f"archive_figures/{rel.split('/')[1]}/mapspecs/{slug}.json"
    if spec_rel not in objs:
        raise _Fail(404, "spec_unavailable")
    spec = _json(ctx, objs, spec_rel, 2_000_000)
    if _d(spec.get("identity")).get("map_id") != slug:
        raise _Fail(502, "cp03_integrity")
    from .heat_release_view import spec_summary
    return {"map": slug, **spec_summary(spec)}


def register_view(app: FastAPI, analysis_root: Callable[[], Path],
                  verification_channel: Callable[[Request], str | None],
                  error: Callable[[int, str], Exception]) -> None:
    base = "/api/analysis/v1/heat/istanbul/cp03"

    def guard(request: Request) -> None:
        try:
            ok = verification_channel(request)
        except Exception:  # noqa: BLE001
            ok = None
        if not ok:
            raise error(403, "verification_required")

    def run(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except _Fail as exc:
            raise error(exc.status, exc.code) from None
        except Exception:  # noqa: BLE001
            raise error(503, "cp03_unavailable") from None

    @app.get(base + "/results")
    def cp03_results(request: Request) -> Response:
        guard(request)
        payload = run(lambda: _results(Path(analysis_root())))
        return JSONResponse(payload, headers=HEADERS)

    @app.get(base + "/maps/{map_id}")
    def cp03_map(map_id: str, request: Request) -> Response:
        guard(request)
        data = run(lambda: _map(Path(analysis_root()), map_id))
        return Response(content=data, media_type="image/png", headers=HEADERS)

    @app.get(base + "/maps/{map_id}/spec")
    def cp03_map_spec(map_id: str, request: Request) -> Response:
        guard(request)
        return JSONResponse(run(lambda: _map_spec(Path(analysis_root()), map_id)), headers=HEADERS)
