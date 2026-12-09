"""SCE genel uzantıları (HEAT CP01 son İstanbul kartografisi için, ama motor düzeyinde ve sentetik):

- sahip kararıyla yetkilendirilmiş koordinat işlemi kaydı (``ResolveContext.authorized_operations``): yalnız tam
  (kaynak CRS kimliği, hedef CRS kimliği) eşleşmesinde ve yalnız kayıttaki PROJ boru hattıyla uygulanır; eşleşme yoksa
  doğrulanmamış işlem engeli aynen kalır; belirsizlik ve geçersiz kayıt hatadır;
- yalnız yer işaretli konum haritası (``locator.frame_outline: none``);
- ``study_area_semantics: administrative_boundary`` lejant metinleri.
Yalnız SENTETİK fikstürler; ağ erişimi yok."""

from __future__ import annotations

import copy
import json

import pytest

from thermalis.analysis.cartography import examples
from thermalis.analysis.cartography import resolve as R
from thermalis.analysis.cartography import spec as S
from thermalis.analysis.cartography.errors import CartographyError
from thermalis.analysis.cartography.pipeline import render_map
from thermalis.analysis.heat import crs as hcrs


def _custom_datum_spec():
    s = examples.synthetic_spec("lst", area="elongate", locale="en", exports=["screen_preview"])
    s["spatial"]["display_crs"] = {"definition": "EPSG:32732"}  # WGS 84 / UTM 32S; kaynak: sentetik datum
    # konum haritası bu testin konusu değil: fikstür ülke katmanı sentetik datumda (aynı-datum şartı ayrı test edilir)
    s["presentation"].pop("locator", None)
    drop = {lay["layer_id"] for lay in s["spatial"]["reference_layers"] if lay["role"] == "locator_country"}
    s["spatial"]["reference_layers"] = [x for x in s["spatial"]["reference_layers"] if x["layer_id"] not in drop]
    s["spatial"]["geographic_context_refs"] = [c for c in s["spatial"].get("geographic_context_refs") or []
                                               if c not in drop]
    keep = {json.dumps(x["ref"], sort_keys=True) for x in s["spatial"]["thematic_layers"] + s["spatial"]["reference_layers"]}
    s["spatial"]["input_dataset_refs"] = [r for r in s["spatial"]["input_dataset_refs"]
                                          if json.dumps(r, sort_keys=True) in keep]
    return S.validate_map_spec(s)


def _op(spec, **over):
    lays = spec["spatial"]["thematic_layers"] + spec["spatial"]["reference_layers"]
    src = {hcrs.crs_id(R.load_layer(R.ResolveContext(), lay).crs) for lay in lays}
    assert len(src) == 1
    lay = R.load_layer(R.ResolveContext(), spec["spatial"]["thematic_layers"][0])
    proj = " ".join(t for t in lay.crs.ExportToProj4().split()
                    if not t.startswith(("+towgs84", "+datum", "+no_defs", "+type")))
    dst = hcrs.parse("EPSG:32732")
    op = {"operation_id": "TEST-OP-1", "source_crs_id": src.pop(), "target_crs_id": hcrs.crs_id(dst),
          "proj_pipeline": f"+proj=pipeline +step +inv {proj} +step +proj=utm +zone=32 +south +ellps=WGS84",
          "decision_ref": "TEST decision v1", "decision_status": "ACCEPTED_FIT_FOR_PURPOSE",
          "authorized_applications": ["synthetic_test"], "accuracy_statement": "synthetic; no accuracy claim"}
    op.update(over)
    return op


def test_without_registry_the_operation_stays_blocked():
    with pytest.raises(CartographyError) as ei:
        R.resolve_map_inputs(_custom_datum_spec(), R.ResolveContext())
    assert ei.value.code == "unverified_coordinate_operation"


def test_owner_authorized_operation_is_applied_and_recorded(tmp_path):
    spec = _custom_datum_spec()
    op = _op(spec)
    r = render_map(spec, R.ResolveContext(authorized_operations=(op,)), tmp_path)
    # sentetik fikstürde konum haritası bağlamı yok (layout bunu engelleyici sayar); başka engelleyici olmamalı
    assert all("locator" in b for b in r["blocking_failures"]), r["blocking_failures"]
    man = json.loads((tmp_path / r["bundle"] / "manifest.json").read_text(encoding="utf-8"))
    ops = [o for o in man["coordinate_operations"] if o["kind"] != "identity"]
    assert ops and all(o["authorization"] == "owner_decision" and o["authorized"] for o in ops)
    sel = ops[0]["selected"]
    assert sel["proj_pipeline"] == op["proj_pipeline"] and sel["ballpark"] is False and sel["accuracy_m"] is None
    assert sel["decision_ref"] == "TEST decision v1"
    assert any("authorized by TEST decision v1" in x and "not a proven positional accuracy" in x
               for x in man["limitations"])


def test_registry_does_not_match_other_crs_pairs():
    spec = _custom_datum_spec()
    op = _op(spec, target_crs_id="crs:00000000000000000000")
    with pytest.raises(CartographyError) as ei:
        R.resolve_map_inputs(spec, R.ResolveContext(authorized_operations=(op,)))
    assert ei.value.code == "unverified_coordinate_operation"


def test_ambiguous_registry_is_an_error():
    spec = _custom_datum_spec()
    a = _op(spec)
    b = _op(spec, operation_id="TEST-OP-2")
    with pytest.raises(CartographyError) as ei:
        R.resolve_map_inputs(spec, R.ResolveContext(authorized_operations=(a, b)))
    assert ei.value.code == "ambiguous_authorized_operation"


@pytest.mark.parametrize("over,code", [
    ({"proj_pipeline": "+proj=utm +zone=32"}, "invalid_authorized_operation_pipeline"),
    ({"proj_pipeline": "+proj=pipeline +step +proj=ballpark"}, "invalid_authorized_operation_pipeline"),
    ({"source_crs_id": "EPSG:1"}, "invalid_authorized_operation_crs"),
    ({"authorized_applications": []}, "invalid_authorized_operation_applications"),
])
def test_invalid_registry_entries_are_rejected(over, code):
    spec = _custom_datum_spec()
    with pytest.raises(CartographyError) as ei:
        R.resolve_map_inputs(spec, R.ResolveContext(authorized_operations=(_op(spec, **over),)))
    assert ei.value.code == code


def test_missing_registry_key_is_rejected():
    spec = _custom_datum_spec()
    op = _op(spec)
    del op["accuracy_statement"]
    with pytest.raises(CartographyError) as ei:
        R.resolve_map_inputs(spec, R.ResolveContext(authorized_operations=(op,)))
    assert ei.value.code == "invalid_authorized_operation"


def test_locator_frame_outline_validation():
    s = examples.synthetic_spec("lst")
    for ok in ({"country_code": "TUR", "place": "X", "frame_outline": "none"},
               {"country_code": "TUR", "place": "X", "frame_outline": "auto"}):
        s2 = copy.deepcopy(s); s2["presentation"]["locator"] = ok
        S.validate_map_spec(s2)
    s2 = copy.deepcopy(s); s2["presentation"]["locator"] = {"country_code": "TUR", "place": "X", "frame_outline": "box"}
    with pytest.raises(Exception):
        S.validate_map_spec(s2)


def test_study_area_semantics_accepts_administrative_boundary():
    s = examples.synthetic_spec("lst")
    s["presentation"]["study_area_semantics"] = "administrative_boundary"
    S.validate_map_spec(s)
    s["presentation"]["study_area_semantics"] = "province"
    with pytest.raises(Exception):
        S.validate_map_spec(s)
