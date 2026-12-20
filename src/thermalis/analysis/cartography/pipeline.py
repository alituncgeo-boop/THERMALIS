"""``render_map``: MapSpec → doğrulama → girdi çözümü → renk eşlemesi → TR/EN paftalar → dışa aktarım → QA → bundle.

Yedi bağımsız statü üretilir; motor hiçbir zaman sahip onayı veya yayın yetkisi ÜRETMEZ:
owner_visual_approval_status her zaman PENDING_OWNER_VISUAL_REVIEW, publication_authorization_status her zaman
NOT_AUTHORIZED. Yayın uygunluğu yalnız hesaplanır ve gerekçeleriyle kaydedilir.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from ..heat.contracts import code_fingerprint, fingerprint
from . import ENGINE_ID, ENGINE_VERSION, bundle, export, qa, registry
from . import symbology as sym
from .errors import CartographyError
from .i18n import Translator
from .layers import RasterLayer
from .render import compose_sheet, uses_title_band
from .resolve import ResolveContext, resolve_map_inputs
from .spec import locales_of, validate_comparison_group, validate_map_spec

SAMPLE_MAX_SIDE = 1000


# --- renk eşlemesi ---------------------------------------------------------------------------------------------------

def value_sample(res: Any) -> tuple[np.ndarray, str]:
    """Veri bağımlı (yalnız sunum) sınırlar için deterministik örnek. Raster: en yakın komşu seyreltilmiş okuma
    (en fazla 1000×1000), NoData/NaN/Inf ve aynı kafesteki maskeler hariç."""
    th_lay = res.spec["spatial"]["thematic_layers"][0]
    th = res.layers[th_lay["layer_id"]]
    if isinstance(th, RasterLayer):
        H, W = th.shape
        f = max(1, math.ceil(max(H, W) / SAMPLE_MAX_SIDE))
        bw, bh = max(1, W // f), max(1, H // f)
        a = th.ds.GetRasterBand(th.band).ReadAsArray(buf_xsize=bw, buf_ysize=bh).astype(np.float64)
        ok = np.isfinite(a)
        if th.nodata is not None and math.isfinite(th.nodata):
            ok &= a != th.nodata
        m = res.spec["masks"]
        for role, keep in (("valid_data_mask", True), ("quality_exclusion_mask", False)):
            mid = m.get(role)
            if mid and mid != "not_applicable":
                ml = res.layers[mid]
                if not th.same_grid(ml):  # aynı kafes şartı (seyreltilmiş okuma hücre hücre eşleşmeli)
                    raise CartographyError("mask_grid_mismatch", role)
                mv = ml.ds.GetRasterBand(ml.band).ReadAsArray(buf_xsize=bw, buf_ysize=bh)
                ok &= (mv != 0) if keep else (mv == 0)
        note = f"full thematic raster, nearest-neighbour decimated read {bw}x{bh} (factor {f}); NoData, non-finite and masked cells excluded"
        return a[ok], note
    vf = th_lay.get("value_field")
    vals = [a.get(vf) for g, a in th.features if g is not None]
    arr = np.asarray([np.nan if v is None else float(v) for v in vals], dtype=float)
    return arr[np.isfinite(arr)], "all thematic features with finite values"


def build_mapping(res: Any) -> tuple[sym.ColorMapping, dict[str, Any], dict[str, Any], dict[str, Any]]:
    spec = res.spec
    Y = spec["symbology"]
    style, _ = registry.style(spec["presentation"]["style_profile"])
    pal = registry.palette(Y["palette_id"])
    method = Y["classification_method"]
    sym.check_palette_semantics(pal, spec["semantics"]["quantity_semantics"], method)
    if method in ("fixed_thresholds", "user_breaks"):
        oe = Y.get("open_ended") or {"low": False, "high": False}
        m = sym.classified_mapping(Y["class_breaks"], open_low=oe["low"], open_high=oe["high"], palette=pal,
                                   method=method, under_over_policy=Y["under_over_policy"], center=Y.get("center_value"))
    elif method in sym.DATA_DEPENDENT:
        sample, note = value_sample(res)
        edges, lo, hi, rec = sym.derive_presentation_breaks(method, sample, Y["n_classes"], sample_note=note)
        m = sym.classified_mapping(edges, open_low=lo, open_high=hi, palette=pal, method=method,
                                   under_over_policy=Y["under_over_policy"], center=Y.get("center_value"),
                                   derivation=rec)
    elif method in sym.CONTINUOUS_METHODS:
        nm = Y["normalization"]
        m = sym.continuous_mapping(palette=pal, method=method, vmin=float(nm["vmin"]), vmax=float(nm["vmax"]),
                                   center=Y.get("center_value"), under_over_policy=Y["under_over_policy"],
                                   nonpositive_policy=Y.get("nonpositive_policy"))
    elif method == "categorical":
        m = sym.categorical_mapping(Y["categories"], pal)
    else:
        raise CartographyError("unknown_classification_method", method)
    sym.attach_special_colors(m, style["colors"])
    # kategorik: QA paftada GERÇEKTEN kullanılan renk tablosu üzerinde (color_index seçimleri), ilk n renk değil
    selected = [int(c["color_index"]) for c in Y["categories"]] if m.kind == "categorical" else None
    pqa = sym.palette_qa(pal, selected_indices=selected)
    if pqa["status"] == "FAIL":
        raise CartographyError("palette_failed_qa", {"palette": pal["palette_id"],
                                                     "failed": [c["id"] for c in pqa["checks"] if c["status"] == "FAIL"]})
    if spec["presentation"].get("color_mode", "colour") == "monochrome":
        m = sym.monochrome_mapping(m)
    return m, pal, pqa


def shown_special_colors(sheets: list[Any]) -> dict[str, str]:
    """Paftada GERÇEKTEN görünen ve lejantta açıklanan özel renkler (NoData, kalite dışı, deniz, iç su, çerçeve dışı,
    aralık dışı). Ayrım denetimi yalnız bunlara uygulanır: görünmeyen bir özel renk veri rengiyle karışamaz."""
    out: dict[str, str] = {}
    for s in sheets:
        for it in s.record.get("legend", {}).get("items", []):
            if it.get("state") and it.get("hatch") != "water":
                r, g, b = (int(x) for x in it["rgba"][:3])
                out[it["state"]] = f"#{r:02X}{g:02X}{b:02X}"
    return out


# --- başlık altı (caption) ---------------------------------------------------------------------------------------------

def caption(res: Any, mapping: sym.ColorMapping, locale: str, projection_text: dict[str, Any]) -> dict[str, Any]:
    tr = Translator(locale)
    S = res.spec["semantics"]
    key = "tr" if locale.startswith("tr") else "en"

    def val(v: Any) -> str:
        if v in ("not_applicable", None):
            return tr.t("caption.not_applicable")
        if v == "unknown":
            return tr.t("caption.unknown")
        return str(v)

    unit = tr.t(f"unit.{S['unit']}")
    st = res.statuses
    lines = [
        (tr.t("caption.title"), res.spec["presentation"][f"title_{key}"]),
        (tr.t("caption.quantity"), tr.t(f"quantity.{S['quantity_kind']}") + (f" ({unit})" if unit else "")),
        (tr.t("caption.support"), S["measurement_support"]),
        (tr.t("caption.temporal"), val(S["temporal_support"])),
        (tr.t("caption.acquisition"), val(S["acquisition_time"])),
        (tr.t("caption.period"), val(S["analysis_period"])),
        (tr.t("caption.aggregation"), val(S["aggregation_method"])),
        (tr.t("caption.classification"), tr.t(f"classification.{mapping.method}")),
        (tr.t("caption.acceptance"), tr.t(f"status.{st['scientific_input_status']}") + "; "
         + tr.t(f"approval.{st['scientific_acceptance_status']}")),
        (tr.t("caption.crs"), ", ".join(str(x) for x in (projection_text.get("method"), projection_text.get("datum"),
                                                          projection_text.get("authority_code")) if x)),
        (tr.t("caption.sources"), "; ".join(a[key] for a in res.attribution)),
        (tr.t("caption.access"), tr.t(f"access.{res.access['classification']}")),
    ]
    if res.limitations:
        lines.append((tr.t("caption.limitations"), " | ".join(res.limitations)))
    lang = "as recorded by the source result (not translated)"
    ident = res.spec["identity"]
    if (ident.get("analysis_stage"),ident.get("study_area_id")) == ("CP03","istanbul"):
        count = ident["variable_id"] == "lst_n_complete_seasons"
        if key == "tr":
            terms, _ = registry.load("cp03_tr.json")
            lines[2] = (lines[2][0], "30 m teslim ızgarası (TIRS termal ölçüm desteği yaklaşık 100 m)")
            lines[3] = (lines[3][0], f"{S['analysis_period']} döneminde haziran, temmuz ve ağustos aylarının üçü de temsil edilen yazlar")
            lines[9] = (lines[9][0], lines[9][1].replace("Transverse Mercator","Transversal Merkatör").replace("World Geodetic System 1984","Dünya Jeodezik Sistemi 1984"))
            if res.limitations:
                lines[-1] = (lines[-1][0], " | ".join(terms.get(t,t) for t in res.limitations))
                lang = locale if all(t in terms for t in res.limitations) else "mixed: source restrictions retained"
            if count:
                lines[7] = (lines[7][0], "Tam sayı sınıfları" if key == "tr" else "Discrete integer classes")
                lines[1] = (lines[1][0],"Tam yaz sayısı")
                agg = "Her hücrede üç ayı da geçerli olan yazlar sayılır. Her yıl en çok bir kez sayılır."
            else:
                agg = "Geçerli gözlemler → aynı tarihin medyanı → ay medyanı → tam yaz medyanı → yıllara eşit ağırlık verilen dönem medyanı"
            lines[6] = (lines[6][0],agg)
        else:
            if count:
                lines[7] = (lines[7][0], "Tam sayı sınıfları" if key == "tr" else "Discrete integer classes")
                lines[1] = (lines[1][0],"Complete-summer count")
                lines[3] = (lines[3][0], f"Complete summers (June, July and August) in {S['analysis_period']}")
                lines[6] = (lines[6][0],"Count summers with all three months valid per cell. Each year counts at most once.")
            lines[10] = (lines[10][0],lines[10][1].replace("İstanbul Büyükşehir Belediyesi Coğrafi Bilgi Sistemi Müdürlüğü","Istanbul Metropolitan Municipality, Geographic Information System Directorate"))
    notes = []
    if res.spec["governance"]["output_class"] == "synthetic_fixture":
        notes.append(tr.t("caption.synthetic"))
    if res.spec["presentation"]["temporal_display_policy"] == "undated_caption_required":
        notes.append(tr.t("caption.time_context_required"))
    text = "\n".join(f"{a}: {b}" for a, b in lines) + ("\n\n" + "\n".join(notes) if notes else "") + "\n"
    return {"locale": locale, "text": text, "limitations_language": lang,
            "translation_keys_used": sorted(tr.used)}


# --- statüler ----------------------------------------------------------------------------------------------------------

def statuses(res: Any, sheets: list[Any], qa_summary: dict[str, Any], style: dict[str, Any]) -> dict[str, Any]:
    oc = res.spec["governance"]["output_class"]
    rendering = "RENDERED" if all(not s.blockers for s in sheets) else "RENDERED_WITH_BLOCKERS"
    reasons = []
    if oc != "production":
        reasons.append(f"output_class_{oc}")
    if res.access["classification"] != "PUBLIC":
        reasons.append(f"access_class_{res.access['classification']}")
    if res.statuses["scientific_input_status"] in ("SYNTHETIC_FIXTURE", "INSUFFICIENT_EVIDENCE", "EXPERIMENTAL", "FAIL"):
        reasons.append(f"scientific_input_{res.statuses['scientific_input_status']}")
    if res.statuses["gate_blocks_owner_approval"]:
        reasons.append("acceptance_gate_blocks_owner_approval")
    if res.provisional_overlay:
        reasons.append("provisional_overlay")
    if rendering != "RENDERED":
        reasons.append("render_blockers")
    if qa_summary["status"] == "FAIL":
        reasons.append("cartographic_qa_failed")
    if style.get("status") != "approved":
        reasons.append("style_profile_not_owner_approved")
    reasons.append("owner_visual_approval_pending")
    return {
        "scientific_input_status": res.statuses["scientific_input_status"],
        "scientific_acceptance_status": res.statuses["scientific_acceptance_status"],
        "rendering_status": rendering,
        "cartographic_qa_status": qa_summary["status"],
        "owner_visual_approval_status": "PENDING_OWNER_VISUAL_REVIEW",
        "publication_eligibility_status": "NOT_ELIGIBLE",
        "publication_eligibility_reasons": reasons,
        "publication_authorization_status": "NOT_AUTHORIZED",
    }


# --- ana giriş ---------------------------------------------------------------------------------------------------------

def comparison_group_record(spec: dict[str, Any], group_specs: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """``comparison_group_id`` taşıyan pafta yalnız grubun TÜM üyeleriyle birlikte doğrulanarak üretilir.
    Üyeler ortak sınıf/palet/maske/kapsam/CRS/düzen imzasını paylaşmalı; pafta grubun bir üyesi olmalıdır."""
    gid = spec["identity"].get("comparison_group_id")
    if not gid:
        if group_specs:
            raise CartographyError("comparison_group_specs_without_group_id")
        return None
    if not group_specs:
        raise CartographyError("comparison_group_validation_required", gid)
    members = [validate_map_spec(s) for s in group_specs]
    mine = [m for m in members if m["identity"]["map_id"] == spec["identity"]["map_id"]]
    if len(mine) != 1 or mine[0]["spec_sha256"] != spec["spec_sha256"]:
        raise CartographyError("map_not_member_of_comparison_group", spec["identity"]["map_id"])
    if len({m["identity"]["map_id"] for m in members}) != len(members):
        raise CartographyError("duplicate_map_in_comparison_group")
    return validate_comparison_group(members)


def render_comparison_group(specs: list[dict[str, Any]], ctx: ResolveContext | None, out_root: Path
                            ) -> list[dict[str, Any]]:
    """Karşılaştırma grubunun tüm üyelerini, grup doğrulamasından geçtikten sonra üretir."""
    return [render_map(s, ctx, out_root, comparison_group=specs) for s in specs]


def render_map(spec: dict[str, Any], ctx: ResolveContext | None, out_root: Path, *,
               comparison_group: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Doğrula → çöz → çiz → dışa aktar → QA → atomik bundle. Döner: manifest özeti + bundle göreli yolu.
    ``comparison_group``: ``comparison_group_id`` taşıyan paftalar için grubun tüm MapSpec'leri (zorunlu)."""
    spec = validate_map_spec(spec)
    group = comparison_group_record(spec, comparison_group)
    res = resolve_map_inputs(spec, ctx)
    mapping, pal, pqa = build_mapping(res)
    style, _ = registry.style(spec["presentation"]["style_profile"])
    lay, _ = registry.layout(spec["presentation"]["layout_profile"])
    page = tuple(lay["page_mm"])
    profiles = spec["presentation"]["export_profiles"]
    target_dpi = max(int(registry.export_profile(p)[0]["dpi"]) for p in profiles)
    backend = export.backend_versions()

    sci_id = "sci:" + fingerprint(res.scientific_identity)[:24]
    engine_code = code_fingerprint(Path(__file__).resolve().parent)
    engine_code["scope"] = "thermalis/analysis/cartography"
    pres_basis = {"engine": [ENGINE_ID, ENGINE_VERSION], "engine_code": engine_code, "scientific_id": sci_id, "spec_sha256": spec["spec_sha256"],
                  "mapping_id": mapping.mapping_id(), "palette": registry.palette_ref(pal),
                  "style": registry.style(spec["presentation"]["style_profile"])[1],
                  "layout": registry.layout(spec["presentation"]["layout_profile"])[1],
                  "translations": registry.translations()[1],
                  "font": registry.font_ref(style["typography"]["font_id"]),
                  "operations": [{k: o.get(k) for k in ("layer_id", "kind", "authorized")} for o in res.operations],
                  "locales": locales_of(spec)}
    if res.context:
        pres_basis["context_resources"] = (res.context.get("locator") or {}).get("resources", []) + \
            ([res.context["exonym_resource"]] if res.context.get("exonym_resource") else [])
        if res.context.get("exonyms"):
            pres_basis["exonyms"] = res.context["exonyms"]
    if group is not None:
        pres_basis["comparison_group"] = group
    pres_id = "pres:" + fingerprint(pres_basis)[:24]

    q = qa.Collector()
    stage = bundle.Stage(Path(out_root), spec["governance"]["output_class"], spec["identity"]["map_id"], pres_id)
    sheets, artifacts, captions = [], [], {}
    try:
        composed = {loc: compose_sheet(res, mapping, loc, target_dpi) for loc in locales_of(spec)}
        if any(uses_title_band(s) for s in composed.values()):
            # TR/EN tutarlılığı: bir dil çerçeve dışı başlık bandı gerektirdiyse tüm diller aynı düzeni kullanır
            composed = {loc: s if uses_title_band(s) else compose_sheet(res, mapping, loc, target_dpi,
                                                                        force_title_band=True)
                        for loc, s in composed.items()}
        for loc in locales_of(spec):
            sheet = composed[loc]
            sheets.append(sheet)
            qa.sheet_checks(q, sheet, res, mapping)
            for prof_id in profiles:
                prof, _ = registry.export_profile(prof_id)
                # kısa ad: bundle dizini map_id'yi zaten taşır (Windows MAX_PATH payı)
                name = f"{loc}_{prof_id}.{prof['format'] if prof['format'] != 'tiff' else 'tif'}"
                path = stage.path(name)
                info = export.write(sheet.fig, prof_id, path)
                v = export.validate(path, prof["format"], int(prof["dpi"]), page,
                                    text_mode=prof.get("text") if prof["format"] == "svg" else None)
                qa.export_checks(q, loc, prof_id, v)
                artifacts.append({"artifact_id": export.artifact_id(pres_id, loc, prof_id, prof["format"], int(prof["dpi"]),
                                                                    page, backend),
                                  "file": name, "locale": loc, **info, "bytes": v["bytes"], "sha256": v["sha256"],
                                  "validation": v})
            cap = caption(res, mapping, loc, sheet.record.get("projection_text", {}))
            cap_name = f"{loc}_caption.txt"
            stage.write_text(cap_name, cap["text"])
            captions[loc] = {"file": cap_name, "sha256": bundle.sha256_text(cap["text"]),
                             "limitations_language": cap["limitations_language"]}
        specials = shown_special_colors(sheets)
        sep = sym.special_color_separation(mapping.used_colors(), specials) if specials else \
            {"threshold": None, "rows": [], "status": "PASS", "note": "no special colours shown"}
        sep["scope"] = "special colours shown on the sheet and explained in the legend"
        patterned = sorted({it["state"] for s in sheets for it in s.record.get("legend", {}).get("items", [])
                            if it.get("state") and it.get("hatch") == "water"})
        if patterned:
            # monokrom: su bağlam dolguları açıklığa ek olarak yatay çizgi deseniyle ayrılır (açıklık ayrımı aranmaz)
            sep["pattern_encoded"] = {"states": patterned, "pattern": "horizontal water lines",
                                      "note": "separated from data by pattern, not by lightness"}
        qa.mapping_checks(q, res, mapping, pqa, sep, sheets)
        qa.governance_checks(q, res, bundle.inside_git_repository(Path(out_root)))
        qa_summary = q.summary()
        st = statuses(res, sheets, qa_summary, style)
        manifest = bundle.manifest(spec=spec, res=res, mapping=mapping, palette=pal, palette_qa=pqa,
                                   special_sep=sep, sheets=sheets, artifacts=artifacts, captions=captions,
                                   qa_summary=qa_summary, statuses=st, sci_id=sci_id, pres_id=pres_id,
                                   pres_basis=pres_basis, backend=backend)
        rel = stage.commit(manifest)
    except BaseException:
        stage.abort()
        raise
    return {"bundle": rel.as_posix(), "statuses": st, "scientific_id": sci_id, "presentation_id": pres_id,
            "qa_status": qa_summary["status"], "blocking_failures": qa_summary["blocking_failures"],
            "artifacts": [{"file": a["file"], "artifact_id": a["artifact_id"], "validation": a["validation"]["status"]}
                          for a in artifacts]}
