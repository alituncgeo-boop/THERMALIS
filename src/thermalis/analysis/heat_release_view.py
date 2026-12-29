"""THERMALIS HEAT: kabul edilmiş ve yayımlanmış CP01/CP02/CP03 türetilmiş sürümlerinin salt-okunur arşiv görünümü.

* Liste (``/release/{cp}``) yalnız yerel, doğrulanmış yansı kaydından (commit nesne listesi) kurulur: hiçbir üye
  okunmaz/indirilmez. Üyeler anlaşılır kategorilere ayrılır (atlas paftası, baskı çıktısı, pafta kayıtları, raster,
  kanıt belgesi, tablo, sürüm kayıtları).
* Figür (``/release/{cp}/figure/{id}``) ve pafta tanımı (``/release/{cp}/figure/{id}/spec``) yalnız kullanıcının
  seçtiği TEK üye için mevcut yetkili okuyucu (``cloud.derived.materialize``, ``purpose="archive"``) ile okunur ve SHA
  ile yeniden doğrulanır. Yazım, yayın, yeniden hesaplama yoktur.
* CP03 bağlamı ``cp03_view._context`` ile kurulur (CP03-C1 kapısı, ``authorized_current``, RESTRICTED); CP03 kuralları
  değişmez. CP01/CP02 için güncel kabul girdisi kabul edilmiş durumda ve tek yayın kaydıyla eşleşmeli; sürüm durumu ve
  STALE bayrakları gizlenmez, yanıtta açıkça bildirilir (geri alınmış sürüm okunmaz).
* Liste, commit'teki ``payload/`` üyeleri ile yerel yansıdaki ``records/`` sürüm kayıtlarının tamamıdır; toplam
  commit nesne sayısıyla eşleşir.
* Öğe (``/release/{cp}/item/{id}``) yalnız seçilen TEK üyenin önizlemesidir (metin/JSON/CSV/Parquet ilk satırlar);
  raster ve diğer ikili üyeler önizleme için İNDİRİLMEZ. ``…/file`` yalnız kullanıcı isteyince üyeyi ek olarak verir.
* Her istekte yerel doğrulama kanalı zorunludur. Yanıtlarda yerel yol veya depo anahtarı yoktur.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import cp03_view as V

__all__ = ["register_release_view", "classify"]

CITY = "istanbul"
CHECKPOINTS = ("CP01", "CP02", "CP03")
ACCEPTED = ("owner_accepted", "accepted_with_limitations")
ID_RE = re.compile(r"[0-9a-f]{32}")
FIG_RE = re.compile(
    r"archive_figures/(pres-[0-9a-f]{16})/maps/previews/(heat-istanbul-cp0[1-3]-[a-z0-9-]{1,120})"
    r"/pres_[0-9a-f]{24}/(en|tr-TR)_screen_preview\.png"
)
MAP_SLUG_RE = re.compile(r"heat-istanbul-cp0[1-3]-([a-z0-9]+)")
TABLE_EXT = (".csv", ".parquet", ".tsv", ".xlsx")
DOC_EXT = (".md", ".txt", ".pdf", ".html")
RASTER_EXT = (".tif", ".tiff", ".nc", ".zarr")
MAX_ITEMS = 5000
TEXT_EXT = (".json", ".geojson", ".txt", ".md", ".csv", ".tsv", ".parquet")
PREVIEW_READ_LIMIT = 8_000_000      # bundan büyük üyeler önizlenmez (yalnız indirilebilir)
PREVIEW_CHARS = 64_000
PREVIEW_ROWS = 50
FILE_LIMIT = 700_000_000


def dataset_id(cp: str) -> str:
    return f"THERMALIS_DERIVED/HEAT_{cp}/ISTANBUL"


def classify(rel: str) -> str:
    """Paket içi göreli yol → görünüm kategorisi (yalnız ad/uzantıya dayanır; içerik okunmaz)."""
    low = rel.lower()
    if FIG_RE.fullmatch(rel):
        return "atlas_sheet"
    if low.startswith("archive_figures/"):
        if low.endswith(".png") or low.endswith(".pdf") or low.endswith(".svg"):
            return "atlas_export"
        return "atlas_record"
    if low.startswith("records/"):
        return "release_record"
    if low.endswith(RASTER_EXT):
        return "raster"
    if low.endswith(TABLE_EXT):
        return "table"
    if low.endswith(".json") or low.endswith(".geojson"):
        return "evidence"
    if low.endswith(DOC_EXT):
        return "document"
    return "other"


def _opaque(cp: str, release_id: str, rel: str) -> str:
    return hashlib.sha256(f"thermalis-heat-release\0{cp}\0{release_id}\0{rel}".encode()).hexdigest()[:32]


def _context(root: Path, cp: str) -> dict:
    if cp not in CHECKPOINTS:
        raise V._Fail(404, "checkpoint_not_found")
    if cp == "CP03":   # CP03 kuralları (kapı, yetki, RESTRICTED) tek kaynaktan
        ctx = V._context(root)
        d = V._derived().describe(ctx["data_root"], V.DATASET, ctx["version"], detail=False)
        return {**ctx, "dataset": dataset_id(cp), "state": V.STATE_OK, "stale": False, "describe": d}
    settings, data_root = V._settings()
    if root.resolve() != (data_root / "analysis_lab").resolve():
        raise V._Fail(503, "release_unavailable")
    cur = V._accepted(root).current(cp)
    if not isinstance(cur, dict) or cur.get("state") not in ACCEPTED:
        raise V._Fail(409, "release_not_accepted")
    ds = dataset_id(cp)
    pubs = [p for p in cur.get("publications") or [] if isinstance(p, dict) and p.get("dataset_id") == ds]
    if len(pubs) != 1:
        raise V._Fail(409, "release_not_recorded")
    rid, version = pubs[0].get("release_id"), pubs[0].get("version")
    if not (isinstance(rid, str) and V.SHA_RE.fullmatch(rid) and isinstance(version, str) and V.TOKEN_RE.fullmatch(version)):
        raise V._Fail(409, "release_not_recorded")
    d = V._derived().describe(data_root, ds, version, detail=False)
    if not isinstance(d, dict):
        raise V._Fail(503, "release_unavailable")
    if d.get("release_id") != rid:
        raise V._Fail(409, "release_stale")
    if d.get("status") == "revoked" or d.get("checkpoint", cp) != cp or d.get("city_id", CITY) != CITY:
        raise V._Fail(403, "release_not_authorized")
    return {"settings": settings, "data_root": data_root, "run_id": cur.get("run_id"), "version": version,
            "release_id": rid, "dataset": ds, "state": cur.get("state"),
            "stale": bool(cur.get("stale_flags")) or bool(d.get("stale_flags")), "describe": d}


def _objects(ctx: dict) -> dict[str, tuple[str, int]]:
    ds = ctx["dataset"]
    _folder, location, commit = V._derived()._mirror_state(ctx["data_root"], ds, ctx["version"])
    if not (isinstance(location, dict) and isinstance(commit, dict)):
        raise V._Fail(502, "release_integrity")
    if location.get("release_id") != ctx["release_id"] or V._derived().release_id(commit) != ctx["release_id"]:
        raise V._Fail(409, "release_stale")
    prefix, raw = location.get("release_prefix"), commit.get("objects")
    if not (isinstance(prefix, str) and prefix and isinstance(raw, list)):
        raise V._Fail(502, "release_integrity")
    prefix += "payload/"
    out: dict[str, tuple[str, int]] = {}
    for o in raw:
        if not isinstance(o, dict):
            continue
        key, sha, size = o.get("key"), o.get("sha256"), V._i(o.get("size"))
        if isinstance(key, str) and key.startswith(prefix) and isinstance(sha, str) and V.SHA_RE.fullmatch(sha) \
                and size is not None:
            out[key[len(prefix):]] = (sha, size)
    return out


def _records(ctx: dict) -> dict[str, tuple[str, int, Path]]:
    """Commit'teki ``records/`` sürüm kayıtları: yerel yansıdadır (``_mirror_state`` SHA'larını doğrular)."""
    folder, location, commit = V._derived()._mirror_state(ctx["data_root"], ctx["dataset"], ctx["version"])
    prefix = location["release_prefix"]
    out: dict[str, tuple[str, int, Path]] = {}
    for o in commit["objects"]:
        rel = o["key"][len(prefix):] if o["key"].startswith(prefix) else ""
        if rel.startswith("records/") and ".." not in rel.split("/"):
            out[rel] = (o["sha256"], o["size"], Path(folder).joinpath(*rel.split("/")))
    return out


def _lease(ctx: dict, objs: dict, rel: str) -> AbstractContextManager:
    """Üye baytları okunup bitene dek önbellekten tahliyeyi engeller (``materialize`` kendi kirasını dönüşte bırakır)."""
    meta = objs.get(rel)
    cache = V._stores(ctx["settings"])[1] if meta else None
    return cache.lease(meta[0]) if cache is not None else nullcontext()


class _LeasedFileResponse(FileResponse):
    """Önbellek kirasını yanıt bitince (hata veya bağlantı kopması dahil) bırakır."""

    def __init__(self, *args: Any, lease: AbstractContextManager, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lease = lease

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._lease.__exit__(None, None, None)


def _materialize(ctx: dict, objs: dict, rel: str, limit: int) -> Path:
    meta = objs.get(rel)
    if not meta:
        raise V._Fail(502, "release_integrity")
    if meta[1] > limit:
        raise V._Fail(413, "member_too_large")
    store, cache = V._stores(ctx["settings"])
    res = V._derived().materialize(ctx["data_root"], store, cache, ctx["dataset"], ctx["version"], rel, purpose="archive")
    if not (isinstance(res, dict) and res.get("release_id") == ctx["release_id"]):
        raise V._Fail(502, "release_integrity")
    if ctx["dataset"] == V.DATASET and res.get("status") != V.AUTH_STATUS:   # CP03 kuralı aynen
        raise V._Fail(502, "release_integrity")
    path = Path(res["path"])
    if path.stat().st_size != meta[1]:
        raise V._Fail(502, "release_integrity")
    return path


def _read(ctx: dict, objs: dict, rel: str, limit: int) -> bytes:
    meta = objs.get(rel)
    if not meta or meta[1] > limit:
        raise V._Fail(502, "release_integrity")
    with _lease(ctx, objs, rel):
        data = _materialize(ctx, objs, rel, limit).read_bytes()
    if len(data) != meta[1] or hashlib.sha256(data).hexdigest() != meta[0]:
        raise V._Fail(502, "release_integrity")
    return data


def _listing(root: Path, cp: str) -> dict:
    ctx = _context(root, cp)
    objs = _objects(ctx)
    records = _records(ctx)
    sizes = {**{r: m[1] for r, m in objs.items()}, **{r: m[1] for r, m in records.items()}}
    figures: dict[str, dict] = {}
    items: list[dict] = []
    counts: dict[str, int] = {}
    for rel in sorted(sizes):
        cat = classify(rel)
        counts[cat] = counts.get(cat, 0) + 1
        m = FIG_RE.fullmatch(rel)
        if m:
            slug = m.group(2)
            fam = MAP_SLUG_RE.match(slug)
            f = figures.setdefault(slug, {"map": slug, "family": fam.group(1) if fam else "other", "locales": {}})
            f["locales"]["tr" if m.group(3) == "tr-TR" else "en"] = _opaque(cp, ctx["release_id"], rel)
            continue
        if len(items) < MAX_ITEMS:
            items.append({"id": _opaque(cp, ctx["release_id"], rel), "category": cat, "path": rel,
                          "name": PurePosixPath(rel).name, "size": sizes[rel]})
    d = ctx.get("describe") or {}
    return {"checkpoint": cp, "city": CITY, "state": ctx["state"], "version": ctx["version"],
            "status": d.get("status", V.AUTH_STATUS if cp == "CP03" else None),
            "access_class": d.get("access_class", V.ACCESS_CLASS if cp == "CP03" else None),
            "stale": ctx["stale"], "objects": len(sizes), "payload_objects": len(objs),
            "record_objects": len(records), "counts": counts,
            "limitations": [x for x in (d.get("limitations") or []) if isinstance(x, str)][:50],
            "gates": [{"id": g.get("id"), "enforcement": g.get("enforcement")}
                      for g in (d.get("gates") or []) if isinstance(g, dict)][:20],
            "figures": list(figures.values()), "items": items,
            "items_truncated": len(sizes) - counts.get("atlas_sheet", 0) > len(items)}


def _figure_rel(root: Path, cp: str, fig_id: str) -> tuple[dict, dict, str, re.Match]:
    if not ID_RE.fullmatch(fig_id):
        raise V._Fail(404, "map_not_found")
    ctx = _context(root, cp)
    objs = _objects(ctx)
    for rel in sorted(objs):
        m = FIG_RE.fullmatch(rel)
        if m and _opaque(cp, ctx["release_id"], rel) == fig_id:
            return ctx, objs, rel, m
    raise V._Fail(404, "map_not_found")


def _figure(root: Path, cp: str, fig_id: str) -> bytes:
    ctx, objs, rel, _m = _figure_rel(root, cp, fig_id)
    data = _read(ctx, objs, rel, 16_000_000)
    if not data.startswith(V.PNG_MAGIC):
        raise V._Fail(502, "release_integrity")
    return data


def _txt(v: Any, n: int = 400) -> str | None:
    return v if isinstance(v, str) and 0 < len(v) <= n else None


def _texts(v: Any, n: int = 600, k: int = 20) -> list[str]:
    v = [v] if isinstance(v, str) else v
    return [x for x in v if isinstance(x, str) and 0 < len(x) <= n][:k] if isinstance(v, list) else []


def spec_summary(spec: dict) -> dict:
    """MapSpec → görünür açıklama (başlık, değişken, birim, dönem, destek, statü, sınırlılıklar). Değer uydurulmaz."""
    ident, sem, pres = V._d(spec.get("identity")), V._d(spec.get("semantics")), V._d(spec.get("presentation"))
    sym = V._d(spec.get("symbology"))
    norm = V._d(sym.get("normalization"))
    gov = V._d(spec.get("governance"))
    return {
        "title": {"tr": _txt(pres.get("title_tr")), "en": _txt(pres.get("title_en"))},
        "subtitle": {"tr": _txt(pres.get("subtitle_tr")), "en": _txt(pres.get("subtitle_en"))},
        "analysis_stage": _txt(ident.get("analysis_stage"), 16), "product_id": _txt(ident.get("product_id"), 120),
        "variable_id": _txt(ident.get("variable_id"), 120),
        "comparison_group_id": _txt(ident.get("comparison_group_id"), 120),
        "unit": _txt(sem.get("unit"), 32), "quantity_kind": _txt(sem.get("quantity_kind"), 80),
        "analysis_period": _txt(sem.get("analysis_period")), "temporal_support": _txt(sem.get("temporal_support")),
        "acquisition_time": _txt(sem.get("acquisition_time"), 64),
        "aggregation_method": _txt(sem.get("aggregation_method")),
        "measurement_support": _txt(sem.get("measurement_support")),
        "acceptance_status": _txt(sem.get("scientific_acceptance_status"), 120),
        "display_range": [V._f(norm.get("vmin")), V._f(norm.get("vmax"))] if norm else None,
        "palette_id": _txt(sym.get("palette_id"), 64),
        "limitations": _texts(sem.get("validity_limitations")),
        "attribution": _texts(gov.get("required_attribution")),
    }


def _spec(root: Path, cp: str, fig_id: str) -> dict:
    ctx, objs, _rel, m = _figure_rel(root, cp, fig_id)
    rel = f"archive_figures/{m.group(1)}/mapspecs/{m.group(2)}.json"
    if rel not in objs:
        raise V._Fail(404, "spec_unavailable")
    try:
        spec = json.loads(_read(ctx, objs, rel, 2_000_000))
    except ValueError:
        raise V._Fail(502, "release_integrity") from None
    if not isinstance(spec, dict) or V._d(spec.get("identity")).get("map_id") != m.group(2):
        raise V._Fail(502, "release_integrity")
    return {"map": m.group(2), **spec_summary(spec)}


def _member(root: Path, cp: str, item_id: str) -> tuple[dict, dict, dict, str]:
    if not ID_RE.fullmatch(item_id):
        raise V._Fail(404, "item_not_found")
    ctx = _context(root, cp)
    objs, records = _objects(ctx), _records(ctx)
    for rel in sorted({*objs, *records}):
        if _opaque(cp, ctx["release_id"], rel) == item_id:
            return ctx, objs, records, rel
    raise V._Fail(404, "item_not_found")


def _record_bytes(meta: tuple[str, int, Path]) -> bytes:
    data = meta[2].read_bytes()
    if len(data) != meta[1] or hashlib.sha256(data).hexdigest() != meta[0]:
        raise V._Fail(502, "release_integrity")
    return data


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return f"<binary {len(v)}>"
    return str(v)[:200]


def _preview_body(name: str, data: bytes) -> dict:
    low = name.lower()
    if low.endswith(".parquet"):
        try:
            import pyarrow.parquet as pq
        except ImportError:
            return {"kind": "binary"}
        pf = pq.ParquetFile(io.BytesIO(data))
        batch = next(pf.iter_batches(batch_size=PREVIEW_ROWS), None)
        cols = [str(c) for c in pf.schema_arrow.names]
        rows = [[_cell(r.get(c)) for c in cols] for r in (batch.to_pylist() if batch is not None else [])]
        return {"kind": "table", "columns": cols, "rows": rows, "total_rows": pf.metadata.num_rows}
    text = data.decode("utf-8-sig", errors="replace")
    if low.endswith((".csv", ".tsv")):
        reader = csv.reader(io.StringIO(text), delimiter="\t" if low.endswith(".tsv") else ",")
        rows = [[_cell(x) for x in row] for row in reader]
        head, body = (rows[0], rows[1:]) if rows else ([], [])
        return {"kind": "table", "columns": head, "rows": body[:PREVIEW_ROWS], "total_rows": len(body)}
    if low.endswith((".json", ".geojson")):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
        except ValueError:
            pass
    return {"kind": "text", "text": text[:PREVIEW_CHARS], "truncated": len(text) > PREVIEW_CHARS}


def _item(root: Path, cp: str, item_id: str) -> dict:
    ctx, objs, records, rel = _member(root, cp, item_id)
    size = records[rel][1] if rel in records else objs[rel][1]
    sha = records[rel][0] if rel in records else objs[rel][0]
    gates = V._d(ctx.get("describe")).get("gates") or []
    applicable = [] if rel in records else V._derived().gates_for(gates, rel)
    out = {"id": item_id, "path": rel, "name": PurePosixPath(rel).name, "size": size, "sha256": sha,
           "category": classify(rel), "gates": [{"id": g.get("id"), "enforcement": g.get("enforcement")}
                                               for g in applicable]}
    low = rel.lower()
    if low.endswith(".png"):
        return {**out, "kind": "image"}
    if not (low.endswith(TEXT_EXT) or low.endswith("presentation_id")) or size > PREVIEW_READ_LIMIT:
        return {**out, "kind": "binary"}      # okunmaz/indirilmez
    data = _record_bytes(records[rel]) if rel in records else _read(ctx, objs, rel, PREVIEW_READ_LIMIT)
    return {**out, **_preview_body(rel, data)}


def _file(root: Path, cp: str, item_id: str) -> tuple[Path, str, str, AbstractContextManager]:
    """Yol, tür, ad ve ALINMIŞ kira: çağıran yanıt bitince kirayı bırakır."""
    ctx, objs, records, rel = _member(root, cp, item_id)
    if rel in records:
        _record_bytes(records[rel])
        path, lease = records[rel][2], nullcontext()
        lease.__enter__()
    else:
        lease = _lease(ctx, objs, rel)
        lease.__enter__()
        try:
            path = _materialize(ctx, objs, rel, FILE_LIMIT)   # materialize blob'u tam SHA ile doğrular
        except BaseException:
            lease.__exit__(None, None, None)
            raise
    media = "image/png" if rel.lower().endswith(".png") else "application/octet-stream"
    return path, media, PurePosixPath(rel).name, lease


def register_release_view(app: FastAPI, analysis_root: Callable[[], Path],
                          verification_channel: Callable[[Request], str | None],
                          error: Callable[[int, str], Exception]) -> None:
    base = "/api/analysis/v1/heat/istanbul/release/{cp}"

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
        except V._Fail as exc:
            raise error(exc.status, exc.code) from None
        except Exception:  # noqa: BLE001
            raise error(503, "release_unavailable") from None

    @app.get(base)
    def heat_release(cp: str, request: Request) -> Response:
        guard(request)
        return JSONResponse(run(lambda: _listing(Path(analysis_root()), cp)), headers=V.HEADERS)

    @app.get(base + "/item/{item_id}")
    def heat_release_item(cp: str, item_id: str, request: Request) -> Response:
        guard(request)
        return JSONResponse(run(lambda: _item(Path(analysis_root()), cp, item_id)), headers=V.HEADERS)

    @app.get(base + "/item/{item_id}/file")
    def heat_release_file(cp: str, item_id: str, request: Request) -> Response:
        guard(request)
        path, media, name, lease = run(lambda: _file(Path(analysis_root()), cp, item_id))
        return _LeasedFileResponse(path, media_type=media, filename=name, headers=V.HEADERS, lease=lease)

    @app.get(base + "/figure/{fig_id}")
    def heat_release_figure(cp: str, fig_id: str, request: Request) -> Response:
        guard(request)
        data = run(lambda: _figure(Path(analysis_root()), cp, fig_id))
        return Response(content=data, media_type="image/png", headers=V.HEADERS)

    @app.get(base + "/figure/{fig_id}/spec")
    def heat_release_spec(cp: str, fig_id: str, request: Request) -> Response:
        guard(request)
        return JSONResponse(run(lambda: _spec(Path(analysis_root()), cp, fig_id)), headers=V.HEADERS)
