"""SCE görsel regresyon — ADAY (candidate) altın örnekler, yalnız SENTETİK kabul seti.

Her kabul vakası için:
- düzen: tüm pafta öğelerinin mm kutuları (TR ve EN) → tolerans ``visual_regression.layout_box_tolerance_mm``;
- piksel: EN ekran önizlemesinin küçültülmüş kopyası → ortalama mutlak fark ``png_mean_abs_diff_max``.

Altın örnekler sahip onaylı DEĞİLDİR (bkz. tests/goldens/cartography/README.md). Bilinçli bir görsel değişiklikten
sonra yeniden üretmek için: ``THERMALIS_UPDATE_GOLDENS=1 pixi run pytest tests/test_cartography_visual.py``.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from thermalis.analysis.cartography import examples, registry
from thermalis.analysis.cartography.pipeline import render_map

GOLDEN = Path(__file__).resolve().parent / "goldens" / "cartography"
THUMB_W = 240
UPDATE = os.environ.get("THERMALIS_UPDATE_GOLDENS") == "1"
RULES = {k: v["value"] for k, v in registry.qa_rules()[0]["visual_regression"].items()}


def _cases():
    out = []
    for name, kw in examples.ACCEPTANCE_SET:
        kw = {k: v for k, v in kw.items() if k != "exports"}
        spec = examples.synthetic_spec(name, exports=["screen_preview"], **kw)
        out.append(pytest.param(spec, id=spec["identity"]["map_id"]))
    return out


def _thumb(png: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        h = round(im.size[1] * THUMB_W / im.size[0])
        return np.asarray(im.resize((THUMB_W, h), Image.Resampling.BOX), dtype=np.int16)


@pytest.mark.parametrize("spec", _cases())
def test_acceptance_case_matches_candidate_golden(spec, tmp_path):
    r = render_map(spec, None, tmp_path)
    assert r["qa_status"] in ("PASS", "PASS_WITH_WARNINGS"), r["blocking_failures"]
    b = tmp_path / r["bundle"]
    man = json.loads((b / "manifest.json").read_text(encoding="utf-8"))
    boxes = {sh["locale"]: sh["record"]["boxes_mm"] for sh in man["sheets"]}
    thumb = _thumb((b / "en_screen_preview.png").read_bytes())
    mid = spec["identity"]["map_id"]
    gl, gp = GOLDEN / f"{mid}.layout.json", GOLDEN / f"{mid}.en.png"
    if UPDATE:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        gl.write_text(json.dumps(boxes, indent=1, sort_keys=True), encoding="utf-8")
        Image.fromarray(thumb.astype(np.uint8), "RGB").save(gp, format="PNG", optimize=True)
        pytest.skip("candidate golden updated")
    assert gl.is_file() and gp.is_file(), f"missing candidate golden for {mid}"
    want = json.loads(gl.read_text(encoding="utf-8"))
    tol = RULES["layout_box_tolerance_mm"]
    assert sorted(want) == sorted(boxes)
    for loc in want:
        assert sorted(want[loc]) == sorted(boxes[loc]), (loc, "element set changed")
        for el, wb in want[loc].items():
            got = boxes[loc][el]
            dev = max(abs(a - b_) for a, b_ in zip(wb, got))
            assert dev <= tol, (loc, el, round(dev, 3))
    with Image.open(gp) as g:
        ref = np.asarray(g.convert("RGB"), dtype=np.int16)
    assert ref.shape == thumb.shape
    mad = float(np.abs(ref - thumb).mean())
    assert mad <= RULES["png_mean_abs_diff_max"], round(mad, 3)
