"""Merkezi, sürümlü kartografik kayıtlar: stil profilleri, paletler, çeviriler, pafta ve dışa aktarım profilleri, yazı
tipleri ve QA kuralları. Her kayıt ``resources/`` altında JSON'dur; içerik özeti (satır sonu normalize SHA-256) sunum
kimliğine girer. Kayıtlar analiz modüllerine sabit yazılmaz; modüller yalnız kimlik (``style_id``, ``palette_id`` …) verir.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from ..heat.contracts import fingerprint
from .errors import CartographyError

RESOURCES = Path(__file__).resolve().parent / "resources"

# Gökkuşağı/jet türü paletler bilimsel varsayılan olarak YASAKTIR (Crameri et al. 2020; Borland & Taylor 2007).
PROHIBITED_PALETTES = frozenset({"jet", "rainbow", "gist_rainbow", "hsv", "nipy_spectral", "turbo", "gist_ncar",
                                 "spectral", "jet_r", "rainbow_r", "turbo_r"})


def _sha(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


@lru_cache(maxsize=None)
def load(rel: str) -> tuple[dict[str, Any], str]:
    p = RESOURCES / rel
    if not p.is_file():
        raise CartographyError("registry_resource_missing", rel)
    raw = p.read_bytes()
    return json.loads(raw.decode("utf-8")), _sha(raw)


def ref(rel: str, data: dict[str, Any], sha: str) -> dict[str, Any]:
    """Sunum kimliğine giren kayıt başvurusu."""
    return {"resource": rel, "id": data.get("id") or data.get("registry_id"), "version": data.get("version"),
            "status": data.get("status"), "sha256": sha}


# --- stil ---------------------------------------------------------------------------------------------------------

def style(style_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    idx, _ = load("styles/index.json")
    rel = idx["styles"].get(style_id)
    if rel is None:
        raise CartographyError("unknown_style_profile", style_id)
    data, sha = load(rel)
    return data, ref(rel, data, sha)


# --- pafta / dışa aktarım ------------------------------------------------------------------------------------------

def layout(profile_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    data, sha = load("layouts.json")
    prof = data["profiles"].get(profile_id)
    if prof is None:
        raise CartographyError("unknown_layout_profile", profile_id)
    return prof, {"resource": "layouts.json", "id": profile_id, "version": data["version"], "sha256": sha}


def export_profile(profile_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    data, sha = load("exports.json")
    prof = data["profiles"].get(profile_id)
    if prof is None:
        raise CartographyError("unknown_export_profile", profile_id)
    return prof, {"resource": "exports.json", "id": profile_id, "version": data["version"], "sha256": sha}


def qa_rules() -> tuple[dict[str, Any], dict[str, Any]]:
    data, sha = load("qa_rules.json")
    return data, {"resource": "qa_rules.json", "version": data["version"], "sha256": sha}


# --- çeviriler ------------------------------------------------------------------------------------------------------

LOCALES = ("tr-TR", "en")


def translations() -> tuple[dict[str, Any], dict[str, Any]]:
    data, sha = load("translations.json")
    return data, {"resource": "translations.json", "version": data["version"], "sha256": sha}


# --- yazı tipleri ---------------------------------------------------------------------------------------------------

def _font_roots(source: dict[str, Any]) -> list[Path]:
    """Yalnız sabitlenmiş kökler: paket kaynakları (resources/fonts/...) veya matplotlib-base veri dizini."""
    if source.get("kind") == "package_resources":
        rel = Path(source["path_in_package"])
        if rel.is_absolute() or ".." in rel.parts:
            raise CartographyError("font_path_outside_package", str(rel))
        return [Path(__file__).resolve().parent / rel]
    import matplotlib

    return [Path(matplotlib.get_data_path()) / "fonts" / "ttf"]


@lru_cache(maxsize=None)
def font_files(font_id: str) -> dict[str, Any]:
    """Kayıtlı yazı tipi dosyalarını yalnız denetlenen köklerde arar ve SHA-256 doğrular. Sistem yazı tiplerine veya
    sessiz yedeğe başvurulmaz; eksik/uyumsuz dosya engelleyici hatadır. ``symbol_fallback``: yalnız ana yazı tipinde
    olmayan glifler için açıkça bildirilmiş TEK yedek yazı tipi (o da sabitlenmiş ve SHA'lı)."""
    data, sha = load("fonts.json")
    spec = data["fonts"].get(font_id)
    if spec is None:
        raise CartographyError("unknown_font", font_id)
    out: dict[str, Any] = {"font_id": font_id, "family": spec["family"], "license": spec["license"],
                           "source": spec["source"], "registry_sha256": sha, "faces": {},
                           "symbol_fallback": spec.get("symbol_fallback")}
    roots = _font_roots(spec["source"])
    for face, f in spec["faces"].items():
        path = next((r / f["file"] for r in roots if (r / f["file"]).is_file()), None)
        if path is None:
            raise CartographyError("font_file_missing", f"{font_id}:{face}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != f["sha256"]:
            raise CartographyError("font_hash_mismatch", f"{font_id}:{face}")
        out["faces"][face] = {"path": str(path), "file": f["file"], "sha256": digest}
    return out


def font_ref(font_id: str) -> dict[str, Any]:
    ff = font_files(font_id)
    out = {"font_id": font_id, "family": ff["family"], "registry_sha256": ff["registry_sha256"],
           "faces": {k: {"file": v["file"], "sha256": v["sha256"]} for k, v in sorted(ff["faces"].items())}}
    if ff.get("symbol_fallback"):
        fb = font_files(ff["symbol_fallback"])
        out["symbol_fallback"] = {"font_id": fb["font_id"], "family": fb["family"],
                                  "faces": {k: {"file": v["file"], "sha256": v["sha256"]}
                                            for k, v in sorted(fb["faces"].items())}}
    return out


# --- paletler -------------------------------------------------------------------------------------------------------

def _cmcrameri_table(name: str) -> np.ndarray:
    import cmcrameri

    p = Path(cmcrameri.__file__).resolve().parent / "cmaps" / f"{name}.txt"
    if not p.is_file():
        raise CartographyError("palette_source_missing", name)
    return np.loadtxt(p, dtype=float, ndmin=2)[:, :3]


def _matplotlib_table(name: str) -> np.ndarray:
    import matplotlib

    cm = matplotlib.colormaps[name]
    colors = getattr(cm, "colors", None)
    if colors is None:
        # Doğrusal parçalı tanımlı palet (ör. ColorBrewer BrBG): paketin kendi 256 girişli örneklemesi. Tablo özeti
        # kayıtla eşleşmek zorundadır (paket tanımı değişirse palet durur).
        if getattr(cm, "N", None) != 256:
            raise CartographyError("palette_not_listed", name)
        return np.asarray(cm(np.linspace(0.0, 1.0, 256)), dtype=float)[:, :3]
    return np.asarray(colors, dtype=float)[:, :3]


def table_sha(table: np.ndarray) -> str:
    return fingerprint([[round(float(v), 6) for v in row] for row in table])


def source_table(src: dict[str, Any]) -> np.ndarray:
    prov = src["provider"]
    if prov == "cmcrameri":
        return _cmcrameri_table(src["name"])
    if prov == "matplotlib":
        return _matplotlib_table(src["name"])
    if prov == "thermalis":
        from .colorscience import hex_to_rgb

        return np.asarray([hex_to_rgb(h) for h in src["colors"]], dtype=float)
    raise CartographyError("unknown_palette_provider", prov)


@lru_cache(maxsize=None)
def palette(palette_id: str) -> dict[str, Any]:
    """Palet kaydı + doğrulanmış renk tablosu. Tablo özeti kayıtla eşleşmezse (paket güncellemesi vb.) durur."""
    if palette_id.lower() in PROHIBITED_PALETTES:
        raise CartographyError("prohibited_palette", palette_id)
    data, sha = load("palettes.json")
    entry = data["palettes"].get(palette_id)
    if entry is None:
        raise CartographyError("unknown_palette", palette_id)
    table = source_table(entry["source"])
    if entry.get("reverse"):
        table = table[::-1]
    digest = table_sha(table)
    if digest != entry["table_sha256"]:
        raise CartographyError("palette_table_mismatch", palette_id)
    out = dict(entry)
    out.update({"palette_id": palette_id, "registry_version": data["version"], "registry_sha256": sha,
                "table": table})
    return out


def default_palette(quantity_kind: str, style_id: str = "SCIENTIFIC_ATLAS_V1") -> str | None:
    """Stilin sahip onaylı varsayılan paleti (``palette_defaults``); tanımsızsa None — üretici paleti açıkça seçer."""
    data, _ = style(style_id)
    pid = data.get("palette_defaults", {}).get(quantity_kind)
    return pid if isinstance(pid, str) else None


def palette_ref(p: dict[str, Any]) -> dict[str, Any]:
    return {"palette_id": p["palette_id"], "version": p["version"], "semantic_type": p["semantic_type"],
            "direction": p["direction"], "table_sha256": p["table_sha256"], "status": p["status"],
            "registry_version": p["registry_version"]}
