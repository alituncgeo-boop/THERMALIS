"""HEAT final atlas (CP01-CP04, coverage-corrected production) and CP06 working package: read-only gallery view.

Files are produced once, outside the server, under ``<analysis_root>/_reports/<ATLAS_DIR>/``. The listing reads only
the small receipt and QA records; a sheet image is read only when that one thumbnail or sheet is requested. Acceptance
is not asserted here: it is read from the accepted-result registry and the published release recorded there (``CP01-CP04``).
Once a release is recorded, a full sheet is served only if its SHA-256 equals the released object. Every request needs the
local verification channel; responses carry no local paths.

CP06 has no accepted-registry entry: its private package is awaiting owner acceptance, so its recorded state is read from the
package itself and can never appear as an accepted, current release.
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
CP03_FAMILY = {"jja": "complete_summer", "lst": "descriptive"}      # sheet slug prefix -> product family
CP06_DIR = "20261231_CP06"                        # working package folder; sheets directly under ``sheets/``
CP06_DATASET, CP06_VERSION = "THERMALIS_DERIVED/HEAT_CP06/ISTANBUL", "0.1.0-rc1"
CP06_FAMILIES = ("period", "annual", "land", "chart")
CHECKPOINTS = ("CP01", "CP02", "CP03", "CP04", "CP06")
MAP_ID = re.compile(r"heat-istanbul-cp0[1-46]-[a-z0-9-]{1,60}")
BUNDLE = re.compile(r"(production|previews)/heat-istanbul-cp0[1-46]-[a-z0-9-]{1,60}/pres_[0-9a-f]{24}")
LOCALES = {"tr": "tr-TR", "en": "en"}
THUMB_WIDTH = 520
HEADERS = {"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
           "Cross-Origin-Resource-Policy": "same-origin"}


class _Fail(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def _folder(root: Path, cp: str) -> Path:
    if cp not in CHECKPOINTS:
        raise _Fail(404, "map_not_found")
    if cp == "CP06":
        return root / "_reports" / CP06_DIR / "sheets"
    return root / "_reports" / ATLAS_DIR / "sheets" / cp.lower()


def _described(root: Path, dataset: str, version: str) -> dict:
    from ..cloud import derived

    d = derived.describe(root.parent, dataset, version)
    return {"dataset_id": dataset, "version": d["version"], "release_id": d["release_id"], "status": d["status"],
            "access_class": d["access_class"], "committed_at": d["committed_at"], "acceptance": d["acceptance"]["state"]}


def _working_release(root: Path) -> dict | None:
    """CP06 private working package (``None``: not published here yet)."""
    from ..cloud.derived import DerivedError

    try:
        return _described(root, CP06_DATASET, CP06_VERSION)
    except DerivedError as exc:
        if exc.code == "derived_release_not_synced":
            return None
        raise


def _release(root: Path) -> dict | None:
    """Recorded publication of the CP01-CP04 atlas: identity and current status (``None``: nothing recorded)."""
    from .accepted import AcceptedRegistry

    entry = AcceptedRegistry(root, "HEAT", "istanbul").current(RELEASE_ENTRY)
    pubs = [p for p in (entry or {}).get("publications") or [] if p.get("dataset_id") == RELEASE_DATASET]
    if not pubs:
        return None
    d = _described(root, RELEASE_DATASET, pubs[-1]["version"])
    if d["release_id"] != pubs[-1]["release_id"]:
        raise _Fail(409, "release_stale")
    return d


def _check_released(root: Path, cp: str, slug: str, path: Path) -> None:
    working = cp == "CP06"
    rel = _working_release(root) if working else _release(root)
    if rel is None:
        return
    from ..cloud import derived

    _f, loc, commit = derived._mirror_state(root.parent, CP06_DATASET if working else RELEASE_DATASET, rel["version"])
    folder = slug if working else f"{cp.lower()}/{slug}"
    key = f"{loc['release_prefix']}payload/archive_figures/{folder}/{path.name}"
    want = next((o["sha256"] for o in commit["objects"] if o["key"] == key), None)
    with path.open("rb") as f:
        if want is None or hashlib.file_digest(f, "sha256").hexdigest() != want:
            raise _Fail(502, "release_integrity")


def _receipt(folder: Path, map_id: str) -> dict:
    if not MAP_ID.fullmatch(map_id):
        raise _Fail(404, "map_not_found")
    p = folder / "receipts" / f"{map_id}.json"
    if not p.is_file():
        raise _Fail(404, "map_not_found")
    return json.loads(p.read_text(encoding="utf-8"))


def _sheet_file(folder: Path, map_id: str, locale: str, kind: str) -> Path:
    if locale not in LOCALES:
        raise _Fail(404, "map_not_found")
    r = _receipt(folder, map_id)
    bundle = str(r["render"]["bundle"]).replace("\\", "/")
    if not BUNDLE.fullmatch(bundle):
        raise _Fail(502, "review_integrity")
    p = folder / "bundles" / bundle / f"{LOCALES[locale]}_{kind}.png"
    if not p.is_file():
        raise _Fail(404, "map_not_found")
    return p


def _thumbnail(folder: Path, map_id: str, locale: str) -> Path:
    src = _sheet_file(folder, map_id, locale, "screen_preview")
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


def _family(cp: str, receipt: dict) -> str | None:
    if cp == "CP03":
        return CP03_FAMILY.get(receipt["slug"].split("-")[0])
    return receipt.get("family") if cp == "CP06" and receipt.get("family") in CP06_FAMILIES else None


def _listing(root: Path, cp: str) -> dict:
    folder = _folder(root, cp)
    items = []
    for p in sorted((folder / "receipts").glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        items.append({"id": r["map_id"], "slug": r["slug"],
                      "family": _family(cp, r), "title_tr": r["title_tr"], "title_en": r["title_en"],
                      "qa_status": r["render"].get("qa_status"), "coverage_pct": r.get("coverage_pct"),
                      "acceptance": (r["render"].get("statuses") or {}).get("scientific_acceptance_status")})
    working = cp == "CP06"
    if working:          # viewer order follows the displayed groups
        items.sort(key=lambda i: (CP06_FAMILIES.index(i["family"]) if i["family"] else len(CP06_FAMILIES), i["id"]))
    qa = folder / "qa.json" if working else root / "_reports" / ATLAS_DIR / cp.lower() / "qa.json"
    return {"checkpoint": cp, "items": items, "release": _working_release(root) if working else _release(root),
            "qa": json.loads(qa.read_text(encoding="utf-8")) if qa.is_file() else None}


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
        p = run(request, lambda: _thumbnail(_folder(Path(analysis_root()), cp), map_id, locale))
        return FileResponse(p, media_type="image/png", headers=HEADERS)

    @app.get(base + "/{map_id}/sheet")
    def sheet(cp: str, map_id: str, request: Request, locale: str = "tr") -> Response:
        def released() -> Path:
            root = Path(analysis_root())
            p = _sheet_file(_folder(root, cp), map_id, locale, "publication_300_png")
            _check_released(root, cp, _receipt(_folder(root, cp), map_id)["slug"], p)
            return p

        p = run(request, released)
        return FileResponse(p, media_type="image/png", headers=HEADERS)
