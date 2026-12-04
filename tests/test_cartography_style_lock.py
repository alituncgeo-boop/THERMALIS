"""SCIENTIFIC_ATLAS_V1 sürüm kilidi ve onaylı golden kimlikleri (sahip kararı 2026-12-04, ACCEPTED_WITH_LIMITATIONS).

Stil dosyası veya onaylı golden dosyaları değişirse bu test düşer: değişiklik yeni bir stil sürümü ve yeni bir sahip
kararı gerektirir (docs/analysis-lab/cartography/APPROVAL.md). Golden'ları yeniden üretmek onayı taşımaz.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from thermalis.analysis.cartography import examples, registry
from thermalis.analysis.cartography.pipeline import statuses

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "goldens" / "cartography"
APPROVED = json.loads((GOLDEN / "APPROVED.json").read_text(encoding="utf-8"))
STYLE = ROOT / "src" / "thermalis" / "analysis" / "cartography" / "resources" / "styles" / "scientific_atlas_v1.json"


def _sha(p: Path) -> str:
    raw = p.read_bytes()
    if p.suffix == ".json":
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def test_style_is_version_locked():
    data, ref = registry.style("SCIENTIFIC_ATLAS_V1")
    lock = APPROVED["style"]
    assert data["status"] == "approved" and data["version"] == lock["version"] == "1.0.0"
    assert _sha(STYLE) == lock["sha256"] == ref["sha256"]
    assert data["approval"]["owner_visual_acceptance"] == "ACCEPTED_WITH_LIMITATIONS"
    assert data["approval"]["approved_at"] == "2026-12-04"


def test_owner_palette_and_font_selection():
    assert registry.default_palette("land_surface_temperature") == "inferno"
    assert registry.default_palette("surface_elevation_dsm") == "batlow"
    assert registry.default_palette("lst_anomaly") == "roma_r"
    assert registry.default_palette("population_density") is None  # değişkene özgü seçim
    data, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    assert data["font_identity"] == {"primary": "stix_two_text", "symbol_fallback": "stix_general",
                                     "registry": "fonts.json"}


def test_examples_follow_owner_palette_defaults():
    for name, kw in examples.ACCEPTANCE_SET:
        kw = {k: v for k, v in kw.items() if k != "exports"}
        spec = examples.synthetic_spec(name, exports=["screen_preview"], **kw)
        default = registry.default_palette(spec["semantics"]["quantity_kind"])
        if default is not None:
            assert spec["symbology"]["palette_id"] == default, spec["identity"]["map_id"]


def test_approved_goldens_match_recorded_hashes():
    ids = []
    for name, kw in examples.ACCEPTANCE_SET:
        kw = {k: v for k, v in kw.items() if k != "exports"}
        ids.append(examples.synthetic_spec(name, exports=["screen_preview"], **kw)["identity"]["map_id"])
    assert [g["map_id"] for g in APPROVED["goldens"]] == ids
    for g in APPROVED["goldens"]:
        for fname, digest in g["files"].items():
            assert _sha(GOLDEN / fname) == digest, fname


def test_style_approval_does_not_approve_maps_or_publication():
    class Res:
        spec = {"governance": {"output_class": "production"}}
        access = {"classification": "PUBLIC"}
        statuses = {"scientific_input_status": "PASS", "scientific_acceptance_status": "ACCEPTED",
                    "gate_blocks_owner_approval": False}
        provisional_overlay = False

    data, _ = registry.style("SCIENTIFIC_ATLAS_V1")
    st = statuses(Res(), [], {"status": "PASS"}, data)
    assert "style_profile_not_owner_approved" not in st["publication_eligibility_reasons"]
    assert st["owner_visual_approval_status"] == "PENDING_OWNER_VISUAL_REVIEW"
    assert st["publication_eligibility_status"] == "NOT_ELIGIBLE"
    assert st["publication_authorization_status"] == "NOT_AUTHORIZED"
