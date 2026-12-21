"""HEAT CP03 termal dönem sunumu: dönem medyanı ve tam yaz destek paftaları için MapSpec + SCE çizim/doğrulama +
değişmez sunum kaydı (``HEAT/<city>/CP03/presentations/<run_id>/<presentation_id>/``).

Sahip kararı CP03-PROD-AUTH-01 D4: çizim YALNIZ kabul edilmiş SCE ile; tüm CP03 dönem paftalarında sabit 15–55 °C
gösterim aralığı (inferno); aralık dışı hücreler uç renklerle çizilir (``extend_end_colors``) ve sunum kaydında sayılır;
bilimsel raster DEĞİŞTİRİLMEZ veya kırpılmaz. Anomali haritası (D5) ve temporal P90 haritası (D6) üretilmez. Durum metni
kaynak kayıttan türetilir (SCE asla yükseltmez). Bu modül HEAT paketinin dışındadır.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..heat.contracts import canonical_json, fingerprint, sha256_file
from . import heat_cp01 as P

RESOURCES = Path(__file__).resolve().parent / "resources"
POLICY_FILE = "heat_cp03_presentation.json"
SCHEMA = "thermalis.analysis.heat.cp03.presentation-record/1"
PERIOD_SUBTASK = "period_composite"
PARTIAL_MARKER = "PRESENTATION_ID"


class PresentationError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def load_policy() -> dict[str, Any]:
    return json.loads((RESOURCES / POLICY_FILE).read_text(encoding="utf-8"))


def presentations_root(analysis_root: Path, city_id: str) -> Path:
    return Path(analysis_root) / "HEAT" / city_id / "CP03" / "presentations"


def load_run(run: Path) -> dict[str, Any]:
    run = Path(run)
    if run.name.startswith(".partial-") or not (run / "manifest.json").is_file() or not (run / "run_summary.json").is_file():
        raise PresentationError("run_not_completed", run.name)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_id") != run.name:
        raise PresentationError("run_id_mismatch", run.name)
    try:
        summary = json.loads(P._verified(run, "run_summary.json", manifest).read_text(encoding="utf-8"))
        recs = json.loads(P._verified(run, "evidence/results.json", manifest).read_text(encoding="utf-8"))["records"]
        ranges = json.loads(P._verified(run, "evidence/value_ranges.json", manifest).read_text(encoding="utf-8"))
    except P.MapSpecError as exc:
        raise PresentationError(exc.code, exc.detail) from None
    if summary.get("mode") != "production":
        raise PresentationError("presentation_requires_production_run", summary.get("mode"))
    if summary.get("implementation_acceptance") != "TECHNICAL_PASS":
        raise PresentationError("run_not_technical_pass", summary.get("implementation_acceptance"))
    periods = [r for r in recs if r["identity"]["subtask_id"] == PERIOD_SUBTASK]
    if not periods:
        raise PresentationError("period_records_missing", run.name)
    return {"run": run, "manifest": manifest, "summary": summary, "periods": periods, "ranges": ranges}


def _period_key(pid: str) -> str:
    return "rolling_reference" if pid.startswith("rolling_reference_") else pid


def _semantics(rec: dict[str, Any], **kw: Any) -> dict[str, Any]:
    y0, y1 = rec["identity"]["temporal"]["years"]
    months = ",".join(str(m) for m in rec["identity"]["temporal"]["season_months"])
    return {"measurement_support": "30 m delivered grid cell (nominal TIRS thermal support approximately 100 m)",
            "spatial_resolution": 30,
            "temporal_support": f"complete summers (months {months}) in {y0}-{y1}; one value per year, equal-year median",
            "acquisition_time": "not_applicable", "analysis_period": f"{y0}-{y1}",
            "aggregation_method": "valid observations -> same-date median -> monthly median -> complete-summer median "
                                  "-> equal-year period median", **kw}


def _restriction_text(rec: dict[str, Any], pol: dict[str, Any]) -> list[str]:
    q = rec["identity"]["parameters"]["quality"]
    out = [pol["restriction_note"],
           "NoData where complete-summer support is below the K03 count (reason layer in the support raster)"]
    if q != "Q0":
        out.append(f"{q} sensitivity product; Q0 is the primary scientific profile")
    return out


def build_specs(run: Path, *, city_id: str, admin_union_result_id: str, admin_districts_result_id: str,
                context_sources: list[dict[str, Any]] | None = None, extra_limitations: list[str] | None = None,
                palette_versions: dict[str, str] | None = None) -> dict[str, Any]:
    """Her dönem ürünü için LST paftası (ortak sabit aralık) + Q0 dönemleri için tam yaz sayısı paftası."""
    pol = load_policy()
    cp01 = P.load_policy()
    fl = cp01["final_lst"]
    if palette_versions is None:
        from ..cartography import registry
        palette_versions = {p: registry.palette(p)["version"] for p in (pol["palette_id"], pol["support"]["palette_id"])}
    loaded = load_run(run)
    lo, hi = (float(x) for x in pol["display_range_degC"])
    sa_ref = {"kind": "heat_result", "result_id": admin_union_result_id, "item": "admin_union_domain"}
    di_ref = {"kind": "heat_result", "result_id": admin_districts_result_id, "item": "admin_districts"}
    ctx_layers, ds_refs, fb, fb_city = P._context(fl, city_id, context_sources)
    recs = sorted(loaded["periods"], key=lambda r: (r["identity"]["parameters"]["quality"],
                                                     r["identity"]["parameters"]["period"]))
    group = pol["comparison_group"] if len(recs) >= 2 else None
    sup = pol["support"]
    specs: list[dict[str, Any]] = []
    for r in recs:
        prm = r["identity"]["parameters"]
        q, pid = prm["quality"], prm["period"]
        lab = pol["period_labels"].get(_period_key(pid))
        if lab is None:
            raise PresentationError("period_not_in_policy", pid)
        qs = pol["quality_suffix"][q]
        slug = f"{q.lower()}-{lab['slug']}"
        s = P.base_spec(
            map_id=f"heat-{P._slug(city_id)}-cp03-lst-{slug}-v{pol['policy_version']}", result=r, support=r,
            item="period_value", kind="raster_continuous", variable_id="lst_period_median", city_id=city_id,
            semantics=_semantics(r, quantity_kind="land_surface_temperature", quantity_semantics="interval_sequential",
                                 unit="degC", uncertainty_policy="not_represented_documented"),
            symbology={"classification_method": "continuous", "normalization": {"vmin": lo, "vmax": hi},
                       "palette_id": pol["palette_id"], "under_over_policy": pol["under_over_policy"]},
            titles=(f"{pol['title']['tr']} ({lab['tr']}{qs['tr']})", f"{pol['title']['en']} ({lab['en']}{qs['en']})"),
            comparison_group=group, policy=cp01, palette_version=palette_versions[pol["palette_id"]])
        _identity(s, f"cp03-lst-{slug}")
        P._compose_final(s, fl, sa_ref, di_ref, ds_refs, ctx_layers, fb, fb_city,
                         _restriction_text(r, pol) + _gate_limitations(r) + list(extra_limitations or []))
        specs.append(s)
        if q != sup["quality"]:
            continue
        y0, y1 = r["identity"]["temporal"]["years"]
        s2 = P.base_spec(
            map_id=f"heat-{P._slug(city_id)}-cp03-seasons-{slug}-v{pol['policy_version']}", result=r, support=r,
            item="period_support", kind="raster_continuous", variable_id=f"lst_{sup['layer']}", city_id=city_id,
            semantics=_semantics(r, quantity_kind="complete_season_count", quantity_semantics="ratio_sequential",
                                 unit="1", uncertainty_policy="not_applicable"),
            symbology={"classification_method": "continuous", "normalization": {"vmin": 0.0, "vmax": float(y1 - y0 + 1)},
                       "palette_id": sup["palette_id"], "under_over_policy": "error"},
            titles=(f"{pol['title']['tr'].split(' — ')[0]} — {sup['title_tr']} ({lab['tr']})",
                    f"{pol['title']['en'].split(' — ')[0]} — {sup['title_en']} ({lab['en']})"),
            comparison_group=None, policy=cp01, palette_version=palette_versions[sup["palette_id"]])
        th_ref = {**s2["spatial"]["thematic_layers"][0]["ref"], "layer": sup["layer"]}
        s2["spatial"]["thematic_layers"][0]["ref"] = th_ref
        s2["spatial"]["upstream_result_refs"] = [th_ref]
        _identity(s2, f"cp03-seasons-{slug}")
        P._compose_final(s2, fl, sa_ref, di_ref, ds_refs, ctx_layers, fb, fb_city,
                         [f"support layer {sup['layer']}: complete summers in the period window; NoData (65535) is shown "
                          "separately from a valid count of zero"] + _gate_limitations(r) + list(extra_limitations or []))
        specs.append(s2)
    for s in specs:
        s["presentation"]["layout_profile"] = "wide_atlas_cp03"
        s["governance"]["required_attribution"] = P.ATTRIBUTION
    out_of_range = {k: {x: v[x] for x in ("valid_cells", "below_display_min", "above_display_max", "min", "max")}
                    for k, v in (loaded["ranges"].get("products") or {}).items()}
    return {"policy": {"id": pol["policy_id"], "version": pol["policy_version"], "status": pol["status"],
                       "sha256": sha256_file(RESOURCES / POLICY_FILE),
                       "composition_policy_sha256": sha256_file(RESOURCES / P.POLICY_FILE)},
            "display_range_degC": [lo, hi], "out_of_display_range": out_of_range, "specs": specs}


def _gate_limitations(rec: dict[str, Any]) -> list[str]:
    return list((rec.get("acceptance_gate") or {}).get("required_limitations") or [])


def _identity(s: dict[str, Any], product_id: str) -> None:
    s["identity"]["analysis_stage"] = "CP03"
    s["identity"]["product_id"] = product_id


def reference_limitations(ctx: Any, spec: dict[str, Any]) -> list[str]:
    from ..cartography.resolve import load_layer

    out: list[str] = []
    for lay in spec["spatial"]["reference_layers"]:
        p = load_layer(ctx, lay).prov
        for x in list(p.limitations) + list((p.gate or {}).get("required_limitations") or []):
            if x not in out:
                out.append(x)
    return out


def presentation_inputs(run: Path, *, city_id: str, analysis_root: Path) -> dict[str, Any]:
    from . import heat_cp01_production as PP
    from .identity import presentation_identity

    loaded = load_run(run)
    cp00 = loaded["summary"].get("cp00") or {}
    admin = (cp00.get("cp00_results") or {}).get("CP00.admin_units")
    if not admin:
        raise PresentationError("cp00_admin_units_missing", run.name)
    od2 = PP._owner_od2(city_id)
    return {"run_id": Path(run).name, "run_manifest_sha256": sha256_file(Path(run) / "manifest.json"),
            "presentation": presentation_identity(), "policy_sha256": sha256_file(RESOURCES / POLICY_FILE),
            "composition_policy_sha256": sha256_file(RESOURCES / P.POLICY_FILE), "od2_sha256": fingerprint(od2),
            "cp00_entry_id": cp00.get("entry_id"), "admin_units_result_id": admin, "_od2": od2}


def presentation_id(inputs: dict[str, Any]) -> str:
    pub = {k: v for k, v in inputs.items() if not k.startswith("_")}
    return "pres-" + hashlib.sha256(canonical_json(pub).encode("utf-8")).hexdigest()[:16]


def build(run: Path, *, city_id: str, analysis_root: Path, data_source: Any, log: Callable[[str], None] = print,
          only: set[str] | None = None) -> dict[str, Any]:
    """Sunum kaydını üretir (aynı kimlikli doğrulanmış kayıt varsa onu döndürür). Yayın yok; onay üretilmez."""
    from ..cartography import render_map, validate_map_artifacts
    from ..cartography.resolve import ResolveContext, load_layer
    from ..cartography.spec import locales_of
    from ..heat import crs as hcrs

    run = Path(run)
    inputs = presentation_inputs(run, city_id=city_id, analysis_root=analysis_root)
    pres_id = presentation_id(inputs)
    root = presentations_root(analysis_root, city_id) / run.name
    final = root / pres_id
    if final.is_dir():
        verify(final)
        log(f"[CP03 presentation] reuse verified {pres_id}")
        return json.loads((final / "presentation_record.json").read_text(encoding="utf-8"))
    work = root / f".p-{uuid.uuid4().hex[:6]}"   # kısa ad: SCE paket yolları Windows MAX_PATH sınırına yakın
    work.mkdir(parents=True)
    (work / PARTIAL_MARKER).write_text(pres_id, encoding="utf-8")
    try:
        cp01 = P.load_policy()
        ctx_src = ((cp01["final_lst"].get("context_sources") or {}).get("by_city") or {}).get(P._slug(city_id)) or []
        admin = inputs["admin_units_result_id"]
        aroot = Path(analysis_root)
        base = ResolveContext(analysis_root=aroot, context_root=aroot / "cartography" / "context", data_source=data_source)
        kw0 = dict(city_id=city_id, admin_union_result_id=admin, admin_districts_result_id=admin, context_sources=ctx_src)
        first = build_specs(run, **kw0)
        th = load_layer(base, first["specs"][0]["spatial"]["thematic_layers"][0])
        op = P.od2_authorized_operation(inputs["_od2"], hcrs.crs_id(th.crs))
        ctx = ResolveContext(analysis_root=aroot, context_root=aroot / "cartography" / "context",
                             data_source=data_source, authorized_operations=(op,))
        extra = reference_limitations(ctx, first["specs"][0])
        built = build_specs(run, extra_limitations=extra, **kw0)
        specs = built["specs"]
        groups: dict[str, list[dict[str, Any]]] = {}
        for s in specs:
            if s["identity"]["comparison_group_id"]:
                groups.setdefault(s["identity"]["comparison_group_id"], []).append(s)
        maps = []
        for n, s in enumerate(specs):
            mid = s["identity"]["map_id"]
            P._atomic_json(work / "mapspecs" / f"{mid}.json", s)
            if only is not None and mid not in only:
                continue
            log(f"[CP03 presentation] {n + 1}/{len(specs)} {mid}")
            g = s["identity"]["comparison_group_id"]
            out = render_map(s, ctx, work / "maps", **({"comparison_group": groups[g]} if g else {}))
            rep = validate_map_artifacts(work / "maps" / out["bundle"])
            maps.append({"map_id": mid, "item": s["spatial"]["thematic_layers"][0]["ref"]["item"],
                         "layer": s["spatial"]["thematic_layers"][0]["ref"].get("layer"),
                         "scientific_result_id": s["identity"]["scientific_result_id"], "render": out,
                         "validation_status": rep.get("status"), "locales": locales_of(s)})
        index = {"schema": "thermalis.analysis.presentation.heat-cp03-index/1", "run_id": run.name,
                 "presentation_id": pres_id, "policy": built["policy"], "display_range_degC": built["display_range_degC"],
                 "out_of_display_range": built["out_of_display_range"],
                 "spec_sha256": {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest()
                                 for s in specs}, "maps": maps}
        P._atomic_json(work / "presentation_index.json", index)
        record = {"schema": SCHEMA, "presentation_id": pres_id, "run_id": run.name, "city_id": city_id,
                  "inputs": {k: v for k, v in inputs.items() if not k.startswith("_")},
                  "compositions": {"lst_maps": sum(1 for m in maps if m["item"] == "period_value"),
                                   "support_maps": sum(1 for m in maps if m["item"] == "period_support"),
                                   "principal_compositions": sum(len(m["locales"]) for m in maps)},
                  "display_policy": {"range_degC": built["display_range_degC"], "out_of_range": "extend_end_colors",
                                     "raw_values": "unclipped and unaltered",
                                     "cells_outside_range": built["out_of_display_range"]},
                  "complete": only is None, "maps_valid": bool(maps) and all(m["validation_status"] == "PASS" for m in maps),
                  "figure_class": "scientific observation archive figures (status text derived from the source records; "
                                  "never relabelled)",
                  "output_class": cp01["output_class"], "publication": "NOT_AUTHORIZED",
                  "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        P._atomic_json(work / "presentation_record.json", record)
        files = sorted((p for p in work.rglob("*") if p.is_file()), key=lambda p: p.relative_to(work).as_posix())
        P._atomic_json(work / "manifest.json", {"schema": "thermalis.analysis.heat.cp03.presentation-manifest/1",
                                                "presentation_id": pres_id,
                                                "files": [{"path": p.relative_to(work).as_posix(), "bytes": p.stat().st_size,
                                                           "sha256": sha256_file(p)} for p in files]})
        if only is not None:
            return record
        os.replace(work, final)
        return record
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)  # yalnız bu yapımın kendi kısa çalışma klasörü
        raise


def verify(pres_dir: Path) -> dict[str, Any]:
    pres_dir = Path(pres_dir)
    mp = pres_dir / "manifest.json"
    if not mp.is_file():
        raise PresentationError("presentation_manifest_missing", pres_dir.name)
    man = json.loads(mp.read_text(encoding="utf-8"))
    bad = [f["path"] for f in man["files"] if not (pres_dir / f["path"]).is_file()
           or sha256_file(pres_dir / f["path"]) != f["sha256"]]
    if bad:
        raise PresentationError("presentation_integrity_failure", bad[:10])
    return man


__all__ = ["PresentationError", "build_specs", "build", "verify", "presentation_inputs", "presentation_id",
           "load_policy", "load_run"]
