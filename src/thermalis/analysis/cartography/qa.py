"""Kartografik QA: altı grup, engelleyici / engelleyici olmayan bulgular.

Gruplar: spatial, scientific_representation, cartographic, localization, export, reproducibility_governance.
Eşikler ``resources/qa_rules.json`` içindedir (THERMALIS V1 toleransları; uluslararası standart değildir).
QA bir pafta "yayınlanabilir" demez; yalnız yayın uygunluğu hesabına girdi verir.
"""

from __future__ import annotations

import re
from typing import Any

from . import registry
from . import symbology as sym

GROUPS = ("spatial", "scientific_representation", "cartographic", "localization", "export",
          "reproducibility_governance")
REQUIRED_ELEMENTS = ("outer_frame", "map_frame", "title", "legend", "north_scale", "info", "locator")
DATE_PATTERN = re.compile(r"\b(19|20)\d{2}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}[./](19|20)\d{2}\b")
FORBIDDEN_SHEET_TERMS = re.compile(r"(?i)\b(logo|watermark|filigran|draft|taslak|beta|slogan|©|thermalis)\b")


class Collector:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def add(self, group: str, cid: str, ok: bool | None, *, value: Any = None, threshold: Any = None,
            blocking: bool = True, note: str | None = None) -> None:
        status = "NOT_APPLICABLE" if ok is None else ("PASS" if ok else ("FAIL" if blocking else "WARN"))
        c = {"group": group, "id": cid, "status": status, "blocking": blocking, "value": value, "threshold": threshold}
        if note:
            c["note"] = note
        self.checks.append(c)

    def summary(self) -> dict[str, Any]:
        groups = {}
        for g in GROUPS:
            cs = [c for c in self.checks if c["group"] == g]
            st = "FAIL" if any(c["status"] == "FAIL" for c in cs) else \
                ("PASS_WITH_WARNINGS" if any(c["status"] == "WARN" for c in cs) else "PASS")
            groups[g] = {"status": st, "n_checks": len(cs)}
        blocking = [c for c in self.checks if c["status"] == "FAIL"]
        overall = "FAIL" if blocking else ("PASS_WITH_WARNINGS" if any(c["status"] == "WARN" for c in self.checks)
                                           else "PASS")
        return {"status": overall, "groups": groups, "blocking_failures": [f"{c['group']}.{c['id']}" for c in blocking],
                "checks": self.checks}


def _overlap(a: list[float], b: list[float], tol: float) -> bool:
    return not (a[2] - tol <= b[0] or b[2] - tol <= a[0] or a[3] - tol <= b[1] or b[3] - tol <= a[1])


def sheet_checks(q: Collector, sheet: Any, res: Any, mapping: sym.ColorMapping) -> None:
    rules, _ = registry.qa_rules()
    G = {k: v["value"] for k, v in rules["geodesy"].items() if isinstance(v, dict)}
    Lr = {k: v["value"] for k, v in rules["layout"].items() if isinstance(v, dict)}
    rec = sheet.record
    loc = sheet.locale
    oc = res.spec["governance"]["output_class"]
    lay, _ = registry.layout(res.spec["presentation"]["layout_profile"])

    # --- spatial -----------------------------------------------------------------------------------------------------
    m = rec.get("map", {})
    q.add("spatial", f"{loc}.no_geometry_stretch", m.get("aspect_mismatch", 1.0) < 1e-6, value=m.get("aspect_mismatch"),
          threshold=1e-6)
    sb = rec.get("scale_bar")
    q.add("spatial", f"{loc}.scale_bar_relative_error", None if sb is None else sb["relative_error"] <= G["scale_bar_max_relative_error"],
          value=None if sb is None else sb["relative_error"], threshold=G["scale_bar_max_relative_error"])
    na = rec.get("north_arrow")
    q.add("spatial", f"{loc}.north_arrow_true_north", na is not None and na["north_type"] == "true_north",
          value=None if na is None else na["angle_deg_clockwise_from_grid_north"])
    q.add("spatial", f"{loc}.north_arrow_angle_error", None if na is None else
          na["angle_error_deg"] <= G["true_north_max_angle_error_deg"],
          value=None if na is None else na["angle_error_deg"], threshold=G["true_north_max_angle_error_deg"])
    gr = rec.get("graticule")
    if gr:
        axes = {lab["axis"] for lab in gr["labels"] if lab["placed"]}
        q.add("spatial", f"{loc}.graticule_labels_both_axes", axes >= {"lon", "lat"}, value=sorted(axes))
    else:
        q.add("spatial", f"{loc}.graticule_present", False)
    for lid, g in sorted(rec.get("geometry_display_qa", {}).items()):
        q.add("spatial", f"{loc}.display_geometry_topology.{lid}",
              g["parts_in"] == g["parts_out"] and g["holes_in"] == g["holes_out"],
              value={k: g[k] for k in ("parts_in", "parts_out", "holes_in", "holes_out")})
    q.add("spatial", f"{loc}.coordinate_operations_authorized",
          all(o["authorized"] for o in res.operations) or oc == "local_preview",
          value=[{"layer_id": o["layer_id"], "kind": o["kind"], "authorized": o["authorized"]} for o in res.operations])

    # --- scientific representation ----------------------------------------------------------------------------------
    leg = rec.get("legend", {})
    q.add("scientific_representation", f"{loc}.legend_uses_map_mapping", leg.get("mapping_id") == mapping.mapping_id(),
          value=leg.get("mapping_id"))
    th = rec.get("thematic", {})
    disp = th.get("display", {}) if th.get("type") == "raster" else {}
    legend_classes = {it.get("class_index") for it in leg.get("items", []) if "class_index" in it}
    if mapping.kind in ("classified", "categorical"):
        shown = set(disp.get("display_classes", th.get("display_classes", [])))
        q.add("scientific_representation", f"{loc}.displayed_classes_in_legend", shown <= legend_classes,
              value=sorted(shown - legend_classes))
        # mod/çoğunluk yeniden örneklemesi kategori korunumunu GARANTİ ETMEZ: kaynakta olup görüntüde kaybolan
        # sınıf veya durum sessizce geçmez (uyarı + kanıt; kaynak raster değiştirilmez)
        lost_cls, lost_states = lost_categories(disp)
        if disp.get("source_classes") is not None:
            q.add("scientific_representation", f"{loc}.source_classes_visible_at_display_resolution", not lost_cls,
                  value=lost_cls, blocking=False,
                  note="classes present in the source but absent after mode reprojection / k×k majority "
                       "(too small or narrow at this scale); category preservation is not claimed")
        if lost_states:
            q.add("scientific_representation", f"{loc}.source_states_visible_at_display_resolution", False,
                  value=lost_states, blocking=False,
                  note="NoData / quality-excluded / unknown cells present in the source vanish at display resolution")
    legend_states = {it.get("state") for it in leg.get("items", []) if it.get("state")}
    # outside_domain saydam çizilir (bağlam katmanları görünür); lejantta bağlam dolgusu olarak açıklanır
    shown_states = set(disp.get("display_counts", {})) - {"valid", "outside_domain"}
    if mapping.under_over_policy == "extend_end_colors":
        # uzatılmış uç renkler: renk çubuğu üçgenleri / uç sınıflar açıklar (ayrı durum rengi yok)
        shown_states -= {sym.STATE_NAMES[sym.UNDER], sym.STATE_NAMES[sym.OVER]}
    q.add("scientific_representation", f"{loc}.displayed_states_in_legend", shown_states <= legend_states,
          value=sorted(shown_states - legend_states))
    vr = res.spec["symbology"].get("valid_range")
    # raster: görüntü kaydındaki kaynak min/maks; vektör: tüm tematik nesnelerin sonlu değerleri
    vals_rec = disp if disp else (th if th.get("type") == "vector" else {})
    if vr and vals_rec:
        lo, hi = vals_rec.get("source_min"), vals_rec.get("source_max")
        ok = lo is None or (vr[0] <= lo and hi <= vr[1])
        q.add("scientific_representation", f"{loc}.values_within_valid_range", ok, value=[lo, hi], threshold=vr)
    if disp:
        # tümü NoData/maske olan tematik raster boş bir harita üretir: geçerli bir bilimsel pafta değildir
        n_valid = int(disp.get("source_counts", {}).get("valid", 0))
        q.add("scientific_representation", f"{loc}.thematic_has_valid_cells", n_valid > 0, value=n_valid, threshold=1,
              note="a thematic raster without any valid cell in the map frame cannot be presented as a map")
        q.add("scientific_representation", f"{loc}.non_finite_cells_not_rendered_as_data", True,
              value=disp.get("non_finite_source_cells"), blocking=False,
              note="NaN/Inf cells are shown with the NoData colour, never as values")

    # --- cartographic -----------------------------------------------------------------------------------------------
    for el in REQUIRED_ELEMENTS:
        q.add("cartographic", f"{loc}.element.{el}", el in sheet.boxes)
    q.add("cartographic", f"{loc}.element.graticule", bool(gr))
    q.add("cartographic", f"{loc}.annotation_layer_above_map", rec.get("page_layer_on_top") is True,
          note="title, north arrow, scale bar, labels and frames must not be occluded by map/locator axes")
    q.add("cartographic", f"{loc}.element.scale_bar", sb is not None)
    for b in sheet.blockers:
        q.add("cartographic", f"{loc}.render_blocker.{b['code']}", False, value=b)
    minpt = lay["min_font_pt"]
    small = sorted({(t.element, t.size_pt) for t in sheet.texts if t.size_pt < minpt - 1e-9})
    q.add("cartographic", f"{loc}.min_font_size", not small, value=small, threshold=minpt)
    # küçültme sınaması: pafta daha dar bir sayfaya ölçeklenirse en küçük etkin punto (bilgi; engelleyici değil).
    # Ölçüt: A4 profilinin en küçük puntosu (aynı sayfa ailesinde okunurluk tabanı; thermalis_v1 tercihi).
    floor = registry.layout("a4_landscape")[0]["min_font_pt"]
    smallest = min((t.size_pt for t in sheet.texts), default=None)
    for wmm in lay.get("reduction_tests_mm", []):
        eff = None if smallest is None else round(smallest * wmm / lay["page_mm"][0], 2)
        q.add("cartographic", f"{loc}.reduction_to_{int(wmm)}mm_min_font", eff is not None and eff >= floor,
              value=eff, threshold=floor, blocking=False,
              note="effective smallest point size when the sheet is printed reduced to this width")
    outer = sheet.boxes["outer_frame"]
    outside = [t.text for t in sheet.texts if t.box_mm[0] < outer[0] - 0.05 or t.box_mm[2] > outer[2] + 0.05
               or t.box_mm[1] < outer[1] - 0.05 or t.box_mm[3] > outer[3] + 0.05]
    q.add("cartographic", f"{loc}.text_inside_outer_frame", not outside, value=outside[:5])
    tol = Lr["text_collision_tolerance_mm"]
    texts = sheet.texts
    clashes = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if _overlap(texts[i].box_mm, texts[j].box_mm, tol):
                clashes.append([texts[i].text, texts[j].text])
    q.add("cartographic", f"{loc}.no_text_collisions", not clashes, value=clashes[:5], threshold=tol)
    tp = rec.get("title_placement", {})
    q.add("cartographic", f"{loc}.title_not_over_data", tp.get("choice") == "outside_top_band"
          or tp.get("data_overlap_mm2") == 0.0, value=tp.get("choice"))
    loc_rec = rec.get("locator")
    if loc_rec and loc_rec.get("mode") == "country_context":
        cc = loc_rec["consistency_check"]
        q.add("cartographic", f"{loc}.locator_marker_within_map_extent", cc["status"] == "PASS",
              value=loc_rec["marker"]["lonlat_wgs84"], threshold=cc["tolerance_deg"], note=cc["method"])
        q.add("cartographic", f"{loc}.locator_no_restricted_geometry_transformed",
              loc_rec["restricted_geometry_transformed"] is False)
        q.add("cartographic", f"{loc}.locator_marker_inside_frame",
              all(a >= b - 0.01 for a, b in zip(loc_rec["marker"]["box_mm"][:2], loc_rec["box_mm"][:2]))
              and all(a <= b + 0.01 for a, b in zip(loc_rec["marker"]["box_mm"][2:], loc_rec["box_mm"][2:])))
    elif loc_rec:
        q.add("cartographic", f"{loc}.locator_study_area_inside_country", loc_rec["study_area_inside_country"],
              blocking=False)
    unplaced = rec.get("labels", {}).get("unplaced", [])
    q.add("cartographic", f"{loc}.labels_unplaced", not unplaced, value=len(unplaced), blocking=False)
    all_text = " ".join(t.text for t in texts)
    q.add("cartographic", f"{loc}.no_forbidden_sheet_content", not FORBIDDEN_SHEET_TERMS.search(all_text),
          value=(FORBIDDEN_SHEET_TERMS.search(all_text) or [None])[0])
    q.add("cartographic", f"{loc}.no_dates_on_sheet", not DATE_PATTERN.search(all_text),
          value=(DATE_PATTERN.search(all_text) or [None])[0])
    marker_present = any(t.element == "marker" for t in texts)
    if oc == "production":
        q.add("cartographic", f"{loc}.no_preview_or_synthetic_marker", not marker_present)
    else:
        q.add("cartographic", f"{loc}.class_marker_present", marker_present, value=oc)

    # --- localization -------------------------------------------------------------------------------------------------
    miss = [b for b in sheet.blockers if b["code"] == "missing_glyph"]
    q.add("localization", f"{loc}.all_glyphs_in_font", not miss, value=miss[:3])
    tr, _ = registry.translations()
    other = [x for x in registry.LOCALES if x != loc]
    keys_missing = [k for k in rec.get("translation_keys_used", []) for o in other if k not in tr["locales"][o]]
    q.add("localization", f"{loc}.translation_keys_in_all_locales", not keys_missing, value=keys_missing[:5])
    dec = "," if loc.startswith("tr") else "."
    wrong = "." if dec == "," else ","
    num_texts = [t.text for t in texts if t.element in ("graticule_label", "scale_label", "legend_label")
                 and re.search(r"\d" + re.escape(wrong) + r"\d", t.text)]
    q.add("localization", f"{loc}.decimal_separator", not num_texts, value=num_texts[:5], threshold=dec)


def lost_categories(disp: dict[str, Any]) -> tuple[list[int], list[str]]:
    """Kaynakta bulunup görüntü çözünürlüğünde kaybolan sınıflar ve durumlar (mod/çoğunluk yeniden örneklemesi
    kategori korunumunu garanti etmez; kayıp sessizce geçmez)."""
    shown = {int(c) for c in disp.get("display_classes", [])}
    src = disp.get("source_classes")
    lost_cls = sorted({int(c) for c in src} - shown) if src is not None else []
    ignore = {"valid", "outside_domain"}
    # yeniden izdüşümlü yolda kaynak KAFES sayımları kullanılır (mod taşımada kaybolan durum da yakalanır)
    src_states = disp.get("source_grid_state_counts") or disp.get("source_counts", {})
    lost_states = sorted((set(src_states) - ignore) - (set(disp.get("display_counts", {})) - ignore))
    return lost_cls, lost_states


def mapping_checks(q: Collector, res: Any, mapping: sym.ColorMapping, palette_report: dict[str, Any],
                   special_report: dict[str, Any]) -> None:
    """Dilden bağımsız (pafta başına değil, harita başına bir kez) temsil denetimleri."""
    if mapping.derivation:
        q.add("scientific_representation", "data_dependent_breaks_presentation_only",
              mapping.derivation.get("presentation_only") is True, value=mapping.derivation.get("method"))
    q.add("scientific_representation", "palette_qa", palette_report["status"] != "FAIL",
          value=palette_report["status"], note=palette_report.get("palette_id"))
    worst = min(special_report["rows"], key=lambda r: r["min_delta_e2000"], default=None)
    q.add("scientific_representation", "special_colour_separation", special_report["status"] != "FAIL",
          value=worst, threshold=special_report["threshold"])
    q.add("scientific_representation", "limitations_inherited", True, value=len(res.limitations))


def export_checks(q: Collector, loc: str, profile: str, v: dict[str, Any]) -> None:
    for c in v["checks"]:
        q.add("export", f"{loc}.{profile}.{c['id']}", c["status"] == "PASS", value=c["value"])


def governance_checks(q: Collector, res: Any, out_root_inside_repo: bool) -> None:
    acc = res.access["classification"]
    oc = res.spec["governance"]["output_class"]
    q.add("reproducibility_governance", "restricted_output_outside_repository",
          not (acc != "PUBLIC" and out_root_inside_repo), value={"access": acc, "inside_repo": out_root_inside_repo})
    q.add("reproducibility_governance", "synthetic_output_class_consistent",
          (oc == "synthetic_fixture") == res.access["synthetic_only"] or oc == "local_preview",
          value={"output_class": oc, "synthetic_only": res.access["synthetic_only"]})
    q.add("reproducibility_governance", "preview_overlay_not_production",
          not (res.provisional_overlay and oc != "local_preview"), value=res.provisional_overlay)
    q.add("reproducibility_governance", "input_fingerprints_recorded",
          all(i.get("content_sha256") for i in res.inputs), value=len(res.inputs))
