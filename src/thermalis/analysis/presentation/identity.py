"""Sunum kimliği (HEAT paketinin DIŞINDA): sunum politikası + SCE stil kilidi kaynakları + SCE motor sürümü.

Yalnız harita ürünlerinin bayatlık bileşenidir; LST rasterlerine veya bilimsel sonuç kimliklerine girmez.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..heat.contracts import fingerprint

PRESENTATION_POLICY = Path(__file__).resolve().parent / "resources" / "heat_cp01_presentation.json"


def presentation_identity() -> str:
    from ..cartography import ENGINE_VERSION
    sce_res = Path(__file__).resolve().parents[1] / "cartography" / "resources"
    files = {p.relative_to(sce_res).as_posix(): hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             for p in sorted(sce_res.rglob("*.json"))} if sce_res.is_dir() else {}
    policy = (hashlib.sha256(PRESENTATION_POLICY.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
              if PRESENTATION_POLICY.is_file() else None)
    return fingerprint({"policy": policy, "sce_engine_version": ENGINE_VERSION, "sce_resources": files})
