"""HEAT final atlas (CP01-CP04, coverage-corrected production): read-only gallery view.

Files are produced once, outside the server, under ``<analysis_root>/_reports/<ATLAS_DIR>/``. The listing reads only
the small receipt and QA records; a sheet image is read only when that one thumbnail or sheet is requested. Acceptance
is not asserted here: it is read from the accepted-result registry and the published release recorded there (``CP01-CP04``).
Once a release is recorded, a full sheet is served only if its SHA-256 equals the released object. Every request needs the
local verification channel; responses carry no local paths.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

__all__ = ["register_heat_atlas"]

ATLAS_DIR = "20261229_CP01_04_COVERAGE/rev4"      # accepted revision; earlier revisions stay beside it
RELEASE_ENTRY = "CP01-CP04"                       # registry key; does not replace the scene-level CP01/CP02/CP03 entries
RELEASE_DATASET = "THERMALIS_DERIVED/HEAT_CP01_04/ISTANBUL"
CP02_PRESENTATION_DATASET = "THERMALIS_DERIVED/HEAT_CP02_PRESENTATION/ISTANBUL"
CP02_PRESENTATION_ROOT = "CP02P"  # short, versioned path avoids Windows MAX_PATH problems
CP02_INDEX_RECORD = "presentation_atlas.json"
CP02_MAPS = {f"heat-istanbul-cp02-{index}-{year}-cov1-palette-v2r1": f"{index}-{year}"
             for year in range(2013, 2027) for index in ("ndvi", "ndmi", "mndwi")}
VERSION = re.compile(r"[1-9][0-9]*\.[0-9]+\.[0-9]+(?:-rc[1-9][0-9]*)?")
CP03_FAMILY = {"jja": "complete_summer", "lst": "descriptive"}      # sheet slug prefix -> product family
CHECKPOINTS = ("CP01", "CP02", "CP03", "CP04")
MAP_ID = re.compile(r"heat-istanbul-cp0[1-4]-[a-z0-9-]{1,60}")
BUNDLE = re.compile(r"(production|previews)/heat-istanbul-cp0[1-4]-[a-z0-9-]{1,60}/pres_[0-9a-f]{24}")
LOCALES = {"tr": "tr-TR", "en": "en"}
THUMB_WIDTH = 520
HEADERS = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
           "Cross-Origin-Resource-Policy": "same-origin"}


class _Fail(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def _folder(root: Path, cp: str, presentation: dict | None = None) -> Path:
    if cp not in CHECKPOINTS:
        raise _Fail(404, "map_not_found")
    if cp == "CP02" and presentation is not None:
        return root / "_reports" / CP02_PRESENTATION_ROOT / presentation["release"]["version"] / "sheets" / "cp02"
    return root / "_reports" / ATLAS_DIR / "sheets" / cp.lower()


def _release(root: Path) -> dict | None:
    """Recorded publication of the atlas: identity and current status (``None``: nothing recorded)."""
    from .accepted import AcceptedRegistry

    entry = AcceptedRegistry(root, "HEAT", "istanbul").current(RELEASE_ENTRY)
    pubs = [p for p in (entry or {}).get("publications") or [] if p.get("dataset_id") == RELEASE_DATASET]
    if not pubs:
        return None
    from ..cloud import derived

    d = derived.describe(root.parent, RELEASE_DATASET, pubs[-1]["version"])
    if d["release_id"] != pubs[-1]["release_id"]:
        raise _Fail(409, "release_stale")
    return {"dataset_id": RELEASE_DATASET, "version": d["version"], "release_id": d["release_id"], "status": d["status"],
            "access_class": d["access_class"], "committed_at": d["committed_at"], "acceptance": d["acceptance"]["state"]}


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _presentation(root: Path, cp: str) -> dict | None:
    """Select CP02's separately authorized presentation successor, never a science replacement.

    No new publication attached to the *current* accepted science entry: use the existing atlas.
    A recorded successor that cannot be verified fails closed; it neither shows old maps as current
    nor changes CP01, CP03 or CP04. Selection is bound to the committed, hashed index and source release.
    """
    if cp != "CP02":
        return None
    from .accepted import AcceptedRegistry
    from ..cloud import derived

    entry = AcceptedRegistry(root, "HEAT", "istanbul").current(RELEASE_ENTRY)
    pubs = [p for p in (entry or {}).get("publications") or [] if p.get("dataset_id") == CP02_PRESENTATION_DATASET]
    if not pubs:
        return None
    pub = pubs[-1]
    version = pub.get("version", "")
    if not VERSION.fullmatch(version):
        raise _Fail(409, "presentation_release_invalid")
    science = _release(root)
    if science is None or science.get("status") != "authorized_current":
        raise _Fail(409, "presentation_science_release_missing")
    d = derived.describe(root.parent, CP02_PRESENTATION_DATASET, version)
    if (d.get("release_id") != pub.get("release_id") or d.get("status") != "authorized_current"
            or d.get("access_class") != "RESTRICTED"
            or d.get("acceptance", {}).get("entry_id") != entry.get("entry_id")):
        raise _Fail(409, "presentation_release_stale")
    folder, loc, commit = derived._mirror_state(root.parent, CP02_PRESENTATION_DATASET, version)
    prefix = loc["release_prefix"]
    index_path = folder / "records" / CP02_INDEX_RECORD
    want = next((o.get("sha256") for o in commit["objects"] if o["key"] == prefix + "records/" + CP02_INDEX_RECORD), None)
    if not want or not index_path.is_file() or _digest(index_path) != want:
        raise _Fail(502, "presentation_index_integrity")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if (index.get("schema") != "thermalis.heat.cp02-presentation-atlas/1"
            or index.get("dataset_id") != CP02_PRESENTATION_DATASET or index.get("version") != version
            or index.get("source_release_id") != science.get("release_id")
            or index.get("source_dataset_id") != RELEASE_DATASET or index.get("source_version") != science.get("version")
            or index.get("source_manifest_sha256") != entry.get("manifest_sha256")
            or index.get("scope") != "presentation_only" or index.get("audit_status") != "PASS"):
        raise _Fail(409, "presentation_source_mismatch")
    maps = index.get("maps") or []
    rows = {m.get("map_id"): m for m in maps}
    if len(maps) != 42 or len(rows) != 42 or set(rows) != set(CP02_MAPS):
        raise _Fail(502, "presentation_map_count_invalid")
    for map_id, row in rows.items():
        if (row.get("slug") != CP02_MAPS[map_id] or not re.fullmatch(r"[0-9a-f]{64}", row.get("receipt_sha256", ""))
                or not re.fullmatch(r"[0-9a-f]{64}", row.get("science_raster_sha256", ""))):
            raise _Fail(502, "presentation_index_integrity")
    release = {"dataset_id": CP02_PRESENTATION_DATASET, "version": version, "release_id": d["release_id"],
               "status": d["status"], "access_class": d["access_class"], "committed_at": d["committed_at"],
               "acceptance": d["acceptance"]["state"], "scope": "presentation_only"}
    return {"release": release, "science_release": science, "rows": rows, "prefix": prefix, "commit": commit,
            "audit_status": index["audit_status"], "style_version": index.get("style_version")}


def _check_released(root: Path, cp: str, slug: str, path: Path, presentation: dict | None = None) -> None:
    rel = presentation["release"] if presentation is not None else _release(root)
    if rel is None:
        return
    from ..cloud import derived

    if presentation is not None:
        commit, prefix = presentation["commit"], presentation["prefix"]
    else:
        _f, loc, commit = derived._mirror_state(root.parent, RELEASE_DATASET, rel["version"])
        prefix = loc["release_prefix"]
    key = f"{prefix}payload/archive_figures/{cp.lower()}/{slug}/{path.name}"
    want = next((o["sha256"] for o in commit["objects"] if o["key"] == key), None)
    if want is None or _digest(path) != want:
        raise _Fail(502, "release_integrity")


def _receipt(folder: Path, map_id: str, presentation: dict | None = None) -> dict:
    if not MAP_ID.fullmatch(map_id):
        raise _Fail(404, "map_not_found")
    if presentation is not None and map_id not in presentation["rows"]:
        raise _Fail(404, "map_not_found")
    p = folder / "receipts" / f"{map_id}.json"
    if not p.is_file():
        raise _Fail(404, "map_not_found")
    if presentation is not None and _digest(p) != presentation["rows"][map_id]["receipt_sha256"]:
        raise _Fail(502, "presentation_receipt_integrity")
    record = json.loads(p.read_text(encoding="utf-8"))
    if presentation is not None and (record.get("map_id") != map_id or record.get("slug") != presentation["rows"][map_id]["slug"]):
        raise _Fail(502, "presentation_receipt_integrity")
    return record


def _sheet_file(folder: Path, map_id: str, locale: str, kind: str, presentation: dict | None = None) -> Path:
    if locale not in LOCALES:
        raise _Fail(404, "map_not_found")
    r = _receipt(folder, map_id, presentation)
    bundle = str(r["render"]["bundle"]).replace("\\", "/")
    if not BUNDLE.fullmatch(bundle) or (presentation is not None and bundle.split("/")[1] != map_id):
        raise _Fail(502, "review_integrity")
    p = folder / "bundles" / bundle / f"{LOCALES[locale]}_{kind}.png"
    if not p.is_file():
        raise _Fail(404, "map_not_found")
    return p


def _thumbnail(folder: Path, map_id: str, locale: str, *, root: Path | None = None, presentation: dict | None = None) -> Path:
    src = _sheet_file(folder, map_id, locale, "screen_preview", presentation)
    if presentation is not None:
        _check_released(root, "CP02", _receipt(folder, map_id, presentation)["slug"], src, presentation)
    pres = src.parent.name[5:13]
    out = folder / "thumbs" / f"{map_id}_{locale}_{pres}.png"
    if not out.is_file():
        from PIL import Image

        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((THUMB_WIDTH, THUMB_WIDTH))
            tmp = out.with_name(f"{out.stem}.{os.getpid()}.{id(im)}.tmp.png")
            im.save(tmp, "PNG", optimize=True)
        try:
            os.replace(tmp, out)
        except PermissionError:          # a concurrent request wrote the same thumbnail first
            tmp.unlink(missing_ok=True)
    return out


def _listing(root: Path, cp: str) -> dict:
    presentation = _presentation(root, cp)
    folder = _folder(root, cp, presentation)
    items = []
    if presentation is not None:
        records = [_receipt(folder, mid, presentation) for mid in sorted(presentation["rows"])]
    else:
        records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder / "receipts").glob("*.json"))]
    for r in records:
        items.append({"id": r["map_id"], "slug": r["slug"],
                      "family": CP03_FAMILY.get(r["slug"].split("-")[0]) if cp == "CP03" else None, "title_tr": r["title_tr"], "title_en": r["title_en"],
                      "qa_status": r["render"].get("qa_status"), "coverage_pct": r.get("coverage_pct"),
                      "acceptance": (r["render"].get("statuses") or {}).get("scientific_acceptance_status")})
    qa = root / "_reports" / ATLAS_DIR / cp.lower() / "qa.json"
    result = {"checkpoint": cp, "items": items, "release": presentation["release"] if presentation else _release(root),
              "qa": json.loads(qa.read_text(encoding="utf-8")) if qa.is_file() else None}
    if presentation:
        result["science_release"] = presentation["science_release"]
        result["presentation"] = {"style_version": presentation["style_version"], "audit_status": presentation["audit_status"],
                                  "scope": "presentation_only", "scientific_products_unchanged": True}
    return result


def register_heat_atlas(app: FastAPI, analysis_root: Callable[[], Path],
                        verification_channel: Callable[[Request], str | None],
                        error: Callable[[int, str], Exception]) -> None:
    base = "/api/analysis/v1/heat/istanbul/atlas/{cp}"

    def run(request: Request, fn: Callable[[], Any]) -> Any:
        try:
            ok = verification_channel(request)
        except Exception:  # noqa: BLE001
            ok = None
        if not ok:
            raise error(403, "verification_required")
        try:
            return fn()
        except _Fail as exc:
            raise error(exc.status, exc.code) from None
        except Exception:  # noqa: BLE001
            raise error(503, "review_unavailable") from None

    @app.get(base)
    def atlas(cp: str, request: Request) -> Response:
        return JSONResponse(run(request, lambda: _listing(Path(analysis_root()), cp)),
                            headers={**HEADERS, "Cache-Control": "private, no-store"})

    @app.get(base + "/{map_id}/thumb")
    def thumb(cp: str, map_id: str, request: Request, locale: str = "tr") -> Response:
        def selected() -> Path:
            root = Path(analysis_root())
            presentation = _presentation(root, cp)
            return _thumbnail(_folder(root, cp, presentation), map_id, locale, root=root, presentation=presentation)

        p = run(request, selected)
        return FileResponse(p, media_type="image/png", headers=HEADERS)

    @app.get(base + "/{map_id}/sheet")
    def sheet(cp: str, map_id: str, request: Request, locale: str = "tr") -> Response:
        def released() -> Path:
            root = Path(analysis_root())
            presentation = _presentation(root, cp)
            folder = _folder(root, cp, presentation)
            p = _sheet_file(folder, map_id, locale, "publication_300_png", presentation)
            _check_released(root, cp, _receipt(folder, map_id, presentation)["slug"], p, presentation)
            return p

        p = run(request, released)
        return FileResponse(p, media_type="image/png", headers=HEADERS)
