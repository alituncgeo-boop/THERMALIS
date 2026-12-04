"""Dışa aktarım (PNG, TIFF, PDF, SVG) ve dosya düzeyi doğrulama.

Belirlenimcilik: PDF/SVG zaman damgası ve üretici alanları yazılmaz, SVG kimlik tuzu sabittir, görüntüler ayrı
katman olarak gömülür (``image.composite_image=False``), tüm sayfa rasterlaştırılmaz. PNG/TIFF kayıpsızdır ve sRGB ICC
profili gömülür. Sayfa TIFF'i analitik GeoTIFF DEĞİLDİR: jeoreferans etiketi taşımaz (doğrulanır).
"""

from __future__ import annotations

import io
import re
from functools import lru_cache
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg

from ..heat.contracts import fingerprint, sha256_file
from . import registry
from .errors import CartographyError

SVG_SALT = "thermalis-cartography-v1"
GEOTIFF_TAGS = (33550, 33922, 34264, 34735, 34736, 34737)


def rc_for(profile: dict[str, Any]) -> dict[str, Any]:
    return {"pdf.fonttype": 42, "ps.fonttype": 42, "svg.hashsalt": SVG_SALT, "image.composite_image": False,
            "svg.fonttype": "path" if profile.get("text", "paths") == "paths" else "none",
            "svg.image_inline": True, "pdf.compression": 6, "path.simplify": True,
            "axes.unicode_minus": True}


ICC_FIXED_DATE = (2026, 1, 1, 0, 0, 0)


@lru_cache(maxsize=1)
def _srgb_icc() -> bytes:
    """LittleCMS sRGB profili. Başlıktaki oluşturma zamanı (bayt 24–35) sabitlenir ve profil kimliği (MD5, ICC.1
    §7.2.18: bayrak, işleme niyeti ve kimlik alanları sıfırlanarak) yeniden hesaplanır → bayt düzeyinde belirlenimci."""
    import hashlib
    import struct

    from PIL import ImageCms

    b = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    b[24:36] = struct.pack(">6H", *ICC_FIXED_DATE)
    tmp = bytearray(b)
    tmp[44:48] = bytes(4); tmp[64:68] = bytes(4); tmp[84:100] = bytes(16)
    b[84:100] = hashlib.md5(bytes(tmp)).digest()  # noqa: S324 — ICC standardının tanımladığı profil kimliği
    return bytes(b)


def write(fig: Any, profile_id: str, path: Path) -> dict[str, Any]:
    prof, pref = registry.export_profile(profile_id)
    fmt, dpi = prof["format"], int(prof["dpi"])
    with rc_context(rc_for(prof)):
        if fmt in ("png", "tiff"):
            from PIL import Image

            fig.set_dpi(dpi)
            canvas = FigureCanvasAgg(fig)
            canvas.draw()
            buf = np.asarray(canvas.buffer_rgba())
            img = Image.fromarray(np.ascontiguousarray(buf[..., :3]), "RGB")
            icc = _srgb_icc()
            if fmt == "png":
                img.save(path, format="PNG", dpi=(dpi, dpi), icc_profile=icc, compress_level=6, optimize=False)
            else:
                img.save(path, format="TIFF", compression="tiff_lzw", dpi=(dpi, dpi), icc_profile=icc)
            fig.set_dpi(300)
        elif fmt == "pdf":
            fig.savefig(path, format="pdf", dpi=dpi, facecolor=fig.get_facecolor(),
                        metadata={"Creator": None, "Producer": None, "CreationDate": None, "ModDate": None})
        elif fmt == "svg":
            fig.savefig(path, format="svg", dpi=dpi, facecolor=fig.get_facecolor(),
                        metadata={"Date": None, "Creator": None, "Format": None, "Type": None})
        else:
            raise CartographyError("unsupported_export_format", fmt)
    return {"profile": profile_id, "profile_ref": pref, "format": fmt, "dpi": dpi}


# --- doğrulama -------------------------------------------------------------------------------------------------------

def _pdf_streams(data: bytes) -> list[bytes]:
    """PDF içerik akışları (FlateDecode açılır; açılamayan akış ham bırakılır).

    Akış uzunluğu sözlükteki doğrudan ``/Length`` değerinden alınır: sıkıştırılmış veri 0x0D baytıyla bitebilir ve
    ``\\r?\\nendstream`` ayracına göre kesmek o baytı yutar (akış açılamaz). ``/Length`` dolaylı başvuruysa ayraç
    araması yedek olarak kullanılır."""
    import zlib

    out = []
    kw = re.compile(rb">>\s*stream\r?\n")
    pos = 0
    while True:
        m = kw.search(data, pos)
        if m is None:
            break
        start = m.end()
        head = data[max(0, m.start() - 4096):m.start()]
        head = head[head.rfind(b" obj") + 1:] if b" obj" in head else head   # yalnız bu nesnenin sözlüğü
        ln = re.search(rb"/Length\s+(\d+)\b(?!\s+\d+\s+R)", head)
        n = int(ln.group(1)) if ln else -1
        if ln is None:  # dolaylı uzunluk: "/Length 12 0 R" → "12 0 obj <n> endobj"
            ref = re.search(rb"/Length\s+(\d+)\s+(\d+)\s+R", head)
            if ref is not None:
                ob = re.search(rb"(?:^|\s)" + ref.group(1) + rb"\s+" + ref.group(2) + rb"\s+obj\s+(\d+)\s+endobj", data)
                n = int(ob.group(1)) if ob else -1
        if n >= 0 and data[start + n:start + n + 12].lstrip(b"\r\n").startswith(b"endstream"):
            raw = data[start:start + n]
        else:
            e = re.compile(rb"\r?\nendstream").search(data, start)
            if e is None:
                break
            raw = data[start:e.start()]
        pos = start + len(raw)
        try:
            out.append(zlib.decompress(raw))
        except zlib.error:
            out.append(raw)
    return out


def validate(path: Path, fmt: str, dpi: int, page_mm: tuple[float, float], *, text_mode: str | None = None,
             expected_font: str = "STIX") -> dict[str, Any]:
    data = path.read_bytes()
    checks: list[dict[str, Any]] = []

    def add(cid: str, ok: bool, value: Any = None) -> None:
        checks.append({"id": cid, "status": "PASS" if ok else "FAIL", "value": value})

    W, H = page_mm
    if fmt in ("png", "tiff"):
        from PIL import Image

        try:
            im = Image.open(io.BytesIO(data))
            im.load()
        except (OSError, SyntaxError, ValueError) as exc:  # bozuk/kurcalanmış dosya: çökme değil, FAIL
            add("decodable", False, type(exc).__name__)
            im = None
        if im is not None:
            add("decodable", True)
            add("real_format", im.format == ("PNG" if fmt == "png" else "TIFF"), im.format)
            exp = (round(W / 25.4 * dpi), round(H / 25.4 * dpi))
            add("pixel_dimensions", abs(im.size[0] - exp[0]) <= 1 and abs(im.size[1] - exp[1]) <= 1,
                {"actual": list(im.size), "expected": list(exp)})
            d = im.info.get("dpi")
            add("dpi_metadata", d is not None and abs(float(d[0]) - dpi) < 0.6, [float(x) for x in d] if d else None)
            add("color_profile_srgb", bool(im.info.get("icc_profile")), "sRGB ICC" if im.info.get("icc_profile") else None)
            add("physical_size_mm", abs(im.size[0] / dpi * 25.4 - W) < 0.3 and abs(im.size[1] / dpi * 25.4 - H) < 0.3,
                [round(im.size[0] / dpi * 25.4, 2), round(im.size[1] / dpi * 25.4, 2)])
            add("mode_rgb", im.mode == "RGB", im.mode)
            if fmt == "tiff":
                tags = set(getattr(im, "tag_v2", {}).keys())
                add("no_georeferencing_tags", not (tags & set(GEOTIFF_TAGS)), sorted(tags & set(GEOTIFF_TAGS)))
                add("lossless_compression", im.info.get("compression") in ("tiff_lzw", "tiff_adobe_deflate", "raw"),
                    im.info.get("compression"))
            px = np.asarray(im)
            add("not_blank", float(px.std()) > 1.0, round(float(px.std()), 2))
            im.close()
    elif fmt == "pdf":
        add("real_format", data.startswith(b"%PDF-"), data[:8].decode("latin-1"))
        m = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", data)
        wpt, hpt = (float(m.group(1)), float(m.group(2))) if m else (None, None)
        add("page_bounds", m is not None and abs(wpt - W * 72 / 25.4) < 0.05 and abs(hpt - H * 72 / 25.4) < 0.05,
            [wpt, hpt])
        fonts = re.findall(rb"/BaseFont\s*/([A-Za-z0-9+\-_]+)", data)
        names = sorted({f.decode() for f in fonts})
        add("font_embedding", b"/FontFile2" in data and bool(names), names)
        add("expected_font_only", all(expected_font.lower() in n.lower() for n in names), names)
        add("no_type3_fonts", b"/Subtype /Type3" not in data)
        imgs = re.findall(rb"/Subtype\s*/Image.*?/Width\s+(\d+).*?/Height\s+(\d+)", data, flags=re.S)
        full = [(int(w), int(h)) for w, h in imgs
                if int(w) >= 0.9 * W / 25.4 * dpi and int(h) >= 0.9 * H / 25.4 * dpi]
        add("no_full_page_rasterization", not full, {"images": len(imgs), "full_page": full})
        content = b"".join(_pdf_streams(data))
        n_ops = len(re.findall(rb"(?:^|\s)(?:re|l|c|m)\s", content))
        add("vector_content", n_ops > 50, n_ops)
        add("no_creation_date", b"/CreationDate" not in data)
    elif fmt == "svg":
        txt = data.decode("utf-8")
        try:
            root = ET.fromstring(data)
            add("real_format", root.tag.endswith("svg"), root.tag)
        except ET.ParseError as exc:
            add("real_format", False, str(exc)[:80]); root = None
        if root is not None:
            wpt = float(re.sub(r"[a-z]+$", "", root.get("width", "0")))
            hpt = float(re.sub(r"[a-z]+$", "", root.get("height", "0")))
            add("page_bounds", abs(wpt - W * 72 / 25.4) < 0.05 and abs(hpt - H * 72 / 25.4) < 0.05, [wpt, hpt])
        add("no_script", "<script" not in txt.lower())
        ext = re.findall(r'(?:xlink:)?href="(?!#|data:)([^"]+)"', txt)
        add("no_external_references", not ext, ext[:5])
        add("no_network_calls", not re.search(r"(?:https?:)?//[a-z0-9.\-]+\.[a-z]{2,}/(?!2000/svg|1999/xlink)", txt.replace("http://www.w3.org", "")), None)
        n_text = len(re.findall(r"<text\b", txt))
        if text_mode == "paths":
            add("portable_text_as_paths", n_text == 0, n_text)
        elif text_mode == "text_elements":
            add("editable_text_elements", n_text > 0, n_text)
            add("documented_font_dependency", "STIX" in txt, "font-family STIXGeneral required")
        add("no_metadata_date", "<dc:date>" not in txt)
    status = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    return {"status": status, "checks": checks, "bytes": len(data), "sha256": sha256_file(path)}


def artifact_id(presentation_id: str, locale: str, profile_id: str, fmt: str, dpi: int,
                page_mm: tuple[float, float], backend: dict[str, Any]) -> str:
    return "art:" + fingerprint({"presentation_id": presentation_id, "locale": locale, "profile": profile_id,
                                 "format": fmt, "dpi": dpi, "page_mm": list(page_mm), "backend": backend})[:24]


def backend_versions() -> dict[str, Any]:
    import matplotlib
    import PIL
    from matplotlib import ft2font

    import cmcrameri  # noqa: F401
    from importlib.metadata import version

    return {"renderer": "matplotlib", "matplotlib": matplotlib.__version__, "freetype": ft2font.__freetype_version__,
            "pillow": PIL.__version__, "cmcrameri": version("cmcrameri")}
