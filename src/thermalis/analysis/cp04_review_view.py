"""THERMALIS HEAT CP04 MODIS: özel inceleme paketinin salt-okunur görünümü (REVIEW_PENDING).

Kabul edilmiş sonuç DEĞİLDİR: kabul defterine, DATA kataloğuna veya nesne deposuna hiçbir şey yazmaz ve okumaz.
Paket, analiz kökündeki ``_reports/<klasör>/`` altında SHA-256 ile tanınır (``PAKET_ZIP_SHA`` / ``EVIDENCE_SHA``);
içerik değişmişse görünüm kapalı-başarısız olur. Liste hiçbir raster/görsel okumaz; yalnız seçilen tek pafta veya
dosya okunur ve SHA ile doğrulanır. Her istekte yerel doğrulama kanalı zorunludur; yanıtlarda yerel yol yoktur.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

__all__ = ["register_cp04_review"]

ZIP_NAME = "CP04_SCE_REVIEW_1.zip"
ZIP_SHA = "2b4377f52b65b17a8b7c3d2b3628ee58f1e37cea94eaed41e10f20467a8fd08f"
EVIDENCE_NAME = "CP04-review-evidence.json"
EVIDENCE_SHA = "7089487db5769f99874163369a4305e092a9a21b3f6afd96076a8994bb75fdbf"
PRODUCTS_DIR = "modis-v1.0.0-review"
STATUS = "REVIEW_PENDING"
ID_RE = re.compile(r"[0-9a-f]{32}")
SHEET_RE = re.compile(
    r"(absolute|contrast|support)/heat-istanbul-cp04-(aqua|terra)-(day|night|dayminusnight|support)-v1-[a-z]+"
    r"/(en|tr-TR)_screen_preview\.png"
)
ADMIN_RE = re.compile(r"admin-context/(Aqua|Terra)-(TR|EN)\.png")
PRODUCT_RE = re.compile(r"(Terra|Aqua)_(Day|Night|DayMinusNight)_K04_([A-Za-z0-9_]+)")
FILE_EXT = (".tif", ".parquet", ".json")
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Cross-Origin-Resource-Policy": "same-origin"}


class _Fail(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _opaque(rel: str) -> str:
    return hashlib.sha256(f"thermalis-cp04-review\0{rel}".encode()).hexdigest()[:32]


def _package(root: Path) -> dict:
    """SHA'sı sabitlenmiş paketi bulur ve kanıt kaydını doğrular."""
    for z in sorted((root / "_reports").glob(f"*/{ZIP_NAME}")):
        folder = z.parent
        ev = folder / EVIDENCE_NAME
        if not ev.is_file() or _sha_file(z) != ZIP_SHA:
            continue
        raw = ev.read_bytes()
        if hashlib.sha256(raw).hexdigest() != EVIDENCE_SHA:
            raise _Fail(502, "review_integrity")
        files = json.loads(raw)["files"]
        prefix = PRODUCTS_DIR + "\\"
        members = {k[len(prefix):]: v for k, v in files.items() if k.startswith(prefix)}
        return {"folder": folder, "zip": z, "files": members}
    raise _Fail(404, "review_not_available")


def _member_bytes(pkg: dict, name: str) -> bytes:
    sha = pkg["files"].get(name)
    path = pkg["folder"] / PRODUCTS_DIR / name
    if not sha or not path.is_file():
        raise _Fail(502, "review_integrity")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise _Fail(502, "review_integrity")
    return data


def _sheets(names: list[str]) -> list[dict]:
    out = []
    for n in names:
        m, a = SHEET_RE.fullmatch(n), ADMIN_RE.fullmatch(n)
        if m:
            out.append({"id": _opaque(n), "kind": m.group(1), "platform": m.group(2).capitalize(),
                        "phase": m.group(3), "locale": "tr" if m.group(4) == "tr-TR" else "en"})
        elif a:
            out.append({"id": _opaque(n), "kind": "admin", "platform": a.group(1), "phase": "support",
                        "locale": a.group(2).lower()})
    return out


def _listing(root: Path) -> dict:
    pkg = _package(root)
    manifest = json.loads(_member_bytes(pkg, "manifest.json"))
    if manifest.get("status") != STATUS or manifest.get("science_accepted") is not False:
        raise _Fail(409, "review_status_changed")
    with zipfile.ZipFile(pkg["zip"]) as z:
        sheets = _sheets(z.namelist())
    products = []
    for p in manifest["products"]:
        m = PRODUCT_RE.fullmatch(p["product"])
        if not m:
            raise _Fail(502, "review_integrity")
        products.append({"id": _opaque(p["product"] + ".tif"), "platform": m.group(1), "phase": m.group(2).lower(),
                         "profile": m.group(3), "supported_cells": p["valid_cells"], "p10_p50_p90": p["quantiles"],
                         "unit": p["unit"]})
    coverage = [{k: c[k] for k in ("product", "layer", "units", "absent", "less_than_half")}
                for c in json.loads(_member_bytes(pkg, "coverage.json")) if c["product"].endswith("_00_primary")]
    files = [{"id": _opaque(n), "name": n, "size": (pkg["folder"] / PRODUCTS_DIR / n).stat().st_size}
             for n in sorted(pkg["files"]) if n.endswith(FILE_EXT)]
    return {"checkpoint": "CP04", "status": STATUS, "science_accepted": False, "package_sha256": ZIP_SHA,
            "sheets": sheets, "products": products, "coverage": coverage, "files": files}


def _sheet(root: Path, sheet_id: str) -> tuple[bytes, str | None]:
    if not ID_RE.fullmatch(sheet_id):
        raise _Fail(404, "map_not_found")
    pkg = _package(root)
    with zipfile.ZipFile(pkg["zip"]) as z:      # zip bütünlüğü _package'da SHA ile doğrulandı
        names = z.namelist()
        name = next((n for n in names if (SHEET_RE.fullmatch(n) or ADMIN_RE.fullmatch(n)) and _opaque(n) == sheet_id), None)
        if name is None:
            raise _Fail(404, "map_not_found")
        cap = name.replace("_screen_preview.png", "_caption.txt")
        caption = z.read(cap).decode("utf-8") if cap != name and cap in names else None
        return z.read(name), caption


def _file(root: Path, file_id: str) -> tuple[Path, str]:
    if not ID_RE.fullmatch(file_id):
        raise _Fail(404, "item_not_found")
    pkg = _package(root)
    name = next((n for n in pkg["files"] if n.endswith(FILE_EXT) and _opaque(n) == file_id), None)
    if name is None:
        raise _Fail(404, "item_not_found")
    _member_bytes(pkg, name)
    return pkg["folder"] / PRODUCTS_DIR / name, name


def register_cp04_review(app: FastAPI, analysis_root: Callable[[], Path],
                         verification_channel: Callable[[Request], str | None],
                         error: Callable[[int, str], Exception]) -> None:
    base = "/api/analysis/v1/heat/istanbul/cp04-review"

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
            raise error(503, "review_unavailable") from None

    @app.get(base)
    def cp04_review(request: Request) -> Response:
        guard(request)
        return JSONResponse(run(lambda: _listing(Path(analysis_root()))), headers=HEADERS)

    @app.get(base + "/sheet/{sheet_id}")
    def cp04_sheet(sheet_id: str, request: Request) -> Response:
        guard(request)
        data, _cap = run(lambda: _sheet(Path(analysis_root()), sheet_id))
        return Response(content=data, media_type="image/png", headers=HEADERS)

    @app.get(base + "/sheet/{sheet_id}/caption")
    def cp04_caption(sheet_id: str, request: Request) -> Response:
        guard(request)
        _data, caption = run(lambda: _sheet(Path(analysis_root()), sheet_id))
        return JSONResponse({"caption": caption}, headers=HEADERS)

    @app.get(base + "/file/{file_id}")
    def cp04_file(file_id: str, request: Request) -> Response:
        guard(request)
        path, name = run(lambda: _file(Path(analysis_root()), file_id))
        return FileResponse(path, media_type="application/octet-stream", filename=name, headers=HEADERS)
