"""HEAT CP01 pilot haritaları için MapSpec üreticisi + SCE ile çizim/doğrulama sürücüsü.

Çizim YALNIZ ortak Bilimsel Kartografya Motoru (SCE: ``render_map`` + ``validate_map_artifacts``) ile yapılır; burada
çizim kodu yoktur. MapSpec'ler tamamlanmış CP01 yürütmesinin manifest-doğrulamalı sonuç kayıtlarından ve önceden
kaydedilmiş sunum politikasından (``resources/heat_cp01_presentation.json``) üretilir. Bu modül HEAT paketinin
DIŞINDADIR: sunum değişikliği HEAT kod parmak izini, LST değerlerini, sonuç kimliklerini veya kabul statüsünü değiştirmez.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

import numpy as np

from ..cartography.spec import SCHEMA as MAP_SPEC_VERSION
from ..heat.contracts import canonical_json, sha256_file

RESOURCES = Path(__file__).resolve().parent / "resources"
POLICY_FILE = "heat_cp01_presentation.json"
HIST_STEP = 0.001          # °C; havuzlanmış histogram kutusu
HIST_RANGE = (-150.0, 150.0)
ATTRIBUTION = [{"tr": "USGS Landsat 8-9 Collection 2 Level-2 Yüzey Sıcaklığı (ST_B10, QA_PIXEL, QA_RADSAT, ST_QA, ST_CDIST)",
                "en": "USGS Landsat 8-9 Collection 2 Level-2 Surface Temperature (ST_B10, QA_PIXEL, QA_RADSAT, ST_QA, ST_CDIST)"}]
QA_CATEGORIES = [  # (kod, çeviri anahtarı, set2 renk dizini)
    (1, "class.lstq_q2_valid", 0), (2, "class.lstq_q1_not_q2", 4), (3, "class.lstq_q0_not_q1", 5),
    # bulut: set2 indeks 6 (bej). İndeks 7 (gri) SCE "veri yok" grisiyle ayırt edilemiyordu (görsel inceleme bulgusu)
    (4, "class.lstq_cloud", 6), (5, "class.lstq_cloud_shadow", 2), (6, "class.lstq_st_value", 1),
    (7, "class.lstq_snow_terrain", 3)]


class MapSpecError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def load_policy() -> dict[str, Any]:
    return json.loads((RESOURCES / POLICY_FILE).read_text(encoding="utf-8"))


def _verified(run: Path, rel: str, manifest: dict[str, Any]) -> Path:
    e = next((f for f in manifest["files"] if f["path"] == rel), None)
    p = (run / rel).resolve()
    if e is None or not p.is_relative_to(run.resolve()) or not p.is_file() or sha256_file(p) != e["sha256"]:
        raise MapSpecError("run_artifact_integrity_failure", rel)
    return p


def load_run(run: Path) -> dict[str, Any]:
    run = Path(run)
    # yalnız tamamlanmış (yerine konmuş) çalıştırma: kısmi klasör veya manifest/özetsiz klasör reddedilir
    if run.name.startswith(".partial-") or not (run / "manifest.json").is_file() or not (run / "run_summary.json").is_file():
        raise MapSpecError("run_not_completed", str(run.name))
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("run_id") != run.name:
        raise MapSpecError("run_id_mismatch", run.name)
    recs = json.loads(_verified(run, "evidence/results.json", manifest).read_text(encoding="utf-8"))["records"]
    inv = json.loads(_verified(run, "evidence/source_inventory.json", manifest).read_text(encoding="utf-8"))
    return {"run": run, "manifest": manifest, "records": recs,
            "scenes": {s["product_id"]: s for s in inv["scenes"]}}


def _read(path: Path) -> np.ndarray:
    from osgeo import gdal
    gdal.UseExceptions()
    ds = gdal.Open(str(path), gdal.GA_ReadOnly)
    return ds.GetRasterBand(1).ReadAsArray()


def type7_bounds(hist: np.ndarray, p: float, start: float, step: float) -> tuple[float, float]:
    """Histogramdan Hyndman-Fan tip-7 yüzdeliğinin kesin alt/üst sınırı.

    h = (n-1)p, Q = x_k + (h-k)(x_{k+1} - x_k) (0 tabanlı sıralar k = floor(h) ve k+1). Her sıra istatistiği kendi
    kutusunun [alt, üst) aralığındadır; iki komşu sıranın kutu kenarları aynı ağırlıkla ara değerlenir."""
    cum = np.cumsum(hist)
    n = int(cum[-1])
    h = (n - 1) * p
    k = int(math.floor(h))
    frac = h - k
    i0 = int(np.searchsorted(cum, k + 1))
    i1 = int(np.searchsorted(cum, min(k + 1, n - 1) + 1))
    lo0, lo1 = start + i0 * step, start + i1 * step
    return lo0 + frac * (lo1 - lo0), lo0 + step + frac * (lo1 - lo0)


def pooled_range(loaded: dict[str, Any]) -> dict[str, Any]:
    """Politika: tüm pilot sahnelerin Q0-geçerli LST hücrelerinin havuzlanmış tip-7 P02/P98'i, tam °C'ye
    aşağı/yukarı yuvarlanır. Kesin değer yerine 0.001 °C histogram kutusu kullanılır (tam dereceye yuvarlama öncesi)."""
    nb = int(round((HIST_RANGE[1] - HIST_RANGE[0]) / HIST_STEP))
    hist = np.zeros(nb, dtype=np.int64)
    out_of_hist = 0
    for r in _scene_records(loaded):
        a = _read(_verified(loaded["run"], _out(r, "lst_scene")["path"], loaded["manifest"]))
        v = a[np.isfinite(a)].astype(np.float64)
        out_of_hist += int(np.count_nonzero((v < HIST_RANGE[0]) | (v >= HIST_RANGE[1])))
        h, _ = np.histogram(v, bins=nb, range=HIST_RANGE)
        hist += h
    if out_of_hist:
        raise MapSpecError("lst_outside_histogram_range", out_of_hist)
    n = int(hist.sum())
    if n == 0:
        raise MapSpecError("no_valid_lst_in_pilot")
    lo_bin = type7_bounds(hist, 0.02, HIST_RANGE[0], HIST_STEP)[0]
    hi_bin = type7_bounds(hist, 0.98, HIST_RANGE[0], HIST_STEP)[1]
    return {"n_cells": n, "p02_bin_lower": lo_bin, "p98_bin_upper": hi_bin,
            "vmin": float(math.floor(lo_bin)), "vmax": float(math.ceil(hi_bin))}


def clipped_tails(loaded: dict[str, Any], r: dict[str, Any], vmin: float, vmax: float) -> dict[str, Any]:
    a = _read(_verified(loaded["run"], _out(r, "lst_scene")["path"], loaded["manifest"]))
    v = a[np.isfinite(a)]
    n = int(v.size)
    lo, hi = int(np.count_nonzero(v < vmin)), int(np.count_nonzero(v > vmax))
    return {"valid_cells": n, "below_vmin": lo, "above_vmax": hi,
            "below_fraction": (lo / n) if n else None, "above_fraction": (hi / n) if n else None}


def _out(rec: dict[str, Any], item: str) -> dict[str, Any]:
    o = next((x for x in rec["outputs"] if x["item"] == item), None)
    if o is None:
        raise MapSpecError("result_output_missing", item)
    return o


def _scene_records(loaded: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted((r for r in loaded["records"] if r["identity"]["subtask_id"] == "scene_lst"),
                  key=lambda r: r["identity"]["temporal"]["acquisition_datetime_utc"] or "")


def _support_record(loaded: dict[str, Any]) -> dict[str, Any]:
    s = [r for r in loaded["records"] if r["identity"]["subtask_id"] == "observation_support"]
    if len(s) != 1:
        raise MapSpecError("observation_support_record_missing")
    return s[0]


def _limitations(*recs: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for r in recs:
        for x in r.get("limitations") or []:
            if x not in out:
                out.append(x)
    return out


def _slug(s: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in s.lower()).strip("-")


def base_spec(*, map_id: str, result: dict[str, Any], support: dict[str, Any], item: str, kind: str, variable_id: str,
              city_id: str, semantics: dict[str, Any], symbology: dict[str, Any], titles: tuple[str, str],
              comparison_group: str | None, policy: dict[str, Any], palette_version: str) -> dict[str, Any]:
    th_ref = {"kind": "heat_result", "result_id": result["result_id"], "item": item}
    sa_ref = {"kind": "heat_result", "result_id": support["result_id"], "item": "grid_window"}
    refs = [th_ref] if th_ref == sa_ref else [th_ref, sa_ref]
    sym = {"palette_version": palette_version,
           "comparison_color_policy": "shared_group" if comparison_group else "not_applicable",
           "comparison_extent_policy": "shared_group" if comparison_group else "not_applicable", **symbology}
    return {
        "map_spec_version": MAP_SPEC_VERSION,
        "identity": {"map_id": map_id, "scientific_result_id": result["result_id"], "analysis_id": "HEAT",
                     "analysis_stage": "CP01", "product_id": f"cp01-{_slug(variable_id)}", "product_type": "scientific_result",
                     "variable_id": variable_id, "study_area_id": _slug(city_id), "comparison_group_id": comparison_group},
        "semantics": {**semantics, "scientific_acceptance_status": f"{result['scientific_status']}:{result['approval_status']}",
                      "validity_limitations": _limitations(result, support)},
        "spatial": {"input_dataset_refs": [], "upstream_result_refs": refs, "study_area_geometry_ref": "grid_window",
                    "geographic_context_refs": [], "source_crs": "from_inputs", "display_crs": {"native_of": "thematic"},
                    "coordinate_operation_refs": [], "grid_ref": "from_input",
                    "map_extent": {"mode": "study_area", "margin_fraction": 0.02}, "geometry_type": "raster",
                    "thematic_layers": [{"layer_id": "thematic", "role": "thematic", "kind": kind, "ref": th_ref}],
                    "reference_layers": [{"layer_id": "grid_window", "role": "study_area", "kind": "polygon", "ref": sa_ref}],
                    "overlay_policy": "verified_only"},
        "masks": {"valid_data_mask": "not_applicable", "nodata_mask": "from_raster_nodata",
                  "quality_exclusion_mask": "not_applicable", "physical_surface_mask": "not_applicable",
                  "outside_domain_policy": "show_as_outside_domain", "unknown_surface_policy": "not_applicable",
                  "water_policy": "values_shown"},
        "symbology": sym,
        "presentation": {"title_tr": titles[0], "title_en": titles[1], "subtitle_tr": None, "subtitle_en": None,
                         "locale": "both", "style_profile": "SCIENTIFIC_ATLAS_V1", "layout_profile": policy["layout"],
                         "export_profiles": list(policy["exports"]), "annotation_policy": "none",
                         "temporal_display_policy": "undated_caption_required", "district_labels": False,
                         "locator": policy.get("locator", {}).get("by_city", {}).get(_slug(city_id))},
        "governance": {"output_class": policy["output_class"], "source_restrictions": "inherit",
                       "derived_access_class": "inherit", "licenses": [], "required_attribution": ATTRIBUTION,
                       "software_provenance": "engine_recorded", "input_fingerprints": "engine_recorded", "approval_refs": []},
    }


def _scene_semantics(scene: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"measurement_support": "30 m delivered grid cell (nominal TIRS thermal support approximately 100 m)",
            "spatial_resolution": 30, "temporal_support": "instantaneous single-scene acquisition",
            "acquisition_time": scene["acquisition_datetime_utc"], "analysis_period": "not_applicable",
            "aggregation_method": "none (single scene, no compositing)", **kw}


def build_specs(run: Path, *, city_id: str, palette_versions: dict[str, str] | None = None) -> dict[str, Any]:
    """Tüm pilot MapSpec'leri + sunum kanıtı (paylaşılan aralık, kırpılan kuyruklar)."""
    if palette_versions is None:
        from ..cartography import registry
        palette_versions = {p: registry.palette(p)["version"] for p in ("inferno", "set2", "batlow")}
    policy = load_policy()
    loaded = load_run(run)
    support = _support_record(loaded)
    rng = pooled_range(loaded)
    specs: list[dict[str, Any]] = []
    tails = {}
    # SCE karşılaştırma grubu en az iki pafta ister; tek sahnelik pilotta grup bildirilmez
    lst_group = policy["absolute_lst"]["comparison_group"] if len(_scene_records(loaded)) >= 2 else None
    for r in _scene_records(loaded):
        pid = _out(r, "lst_scene")["product_id"]
        scene = loaded["scenes"][pid]
        stamp = scene["acquisition_datetime_utc"][:10].replace("-", "")
        sc = scene["spacecraft"].lower().replace("landsat_", "l")
        tails[pid] = clipped_tails(loaded, r, rng["vmin"], rng["vmax"])
        specs.append(base_spec(
            map_id=f"heat-{_slug(city_id)}-cp01-lst-{stamp}-{sc}", result=r, support=support, item="lst_scene",
            kind="raster_continuous", variable_id="lst_scene", city_id=city_id,
            semantics=_scene_semantics(scene, quantity_kind="land_surface_temperature",
                                       quantity_semantics="interval_sequential", unit="degC",
                                       uncertainty_policy="separate_map"),
            symbology={"classification_method": "continuous", "normalization": {"vmin": rng["vmin"], "vmax": rng["vmax"]},
                       "palette_id": "inferno", "under_over_policy": "extend_end_colors"},
            titles=("Yer Yüzeyi Sıcaklığı — tek Landsat sahnesi, Q0 desteği",
                    "Land Surface Temperature — Single Landsat Scene, Q0 Support"),
            comparison_group=lst_group, policy=policy,
            palette_version=palette_versions["inferno"]))
        specs.append(base_spec(
            map_id=f"heat-{_slug(city_id)}-cp01-qa-{stamp}-{sc}", result=r, support=support, item="qa_display",
            kind="raster_categorical", variable_id="lst_quality_class", city_id=city_id,
            semantics=_scene_semantics(scene, quantity_kind="lst_quality_class", quantity_semantics="nominal", unit="1",
                                       uncertainty_policy="not_represented_documented"),
            symbology={"classification_method": "categorical", "palette_id": "set2", "under_over_policy": "not_applicable",
                       "categories": [{"code": c, "label_key": k, "color_index": i} for c, k, i in QA_CATEGORIES]},
            titles=("YST kalite sınıfları — tek Landsat sahnesi (Q0/Q1/Q2 ve dışlama nedenleri)",
                    "LST Quality Classes — Single Landsat Scene (Q0/Q1/Q2 and Exclusion Reasons)"),
            comparison_group=None, policy=policy, palette_version=palette_versions["set2"]))
    n_pilot = len(_scene_records(loaded))
    pilot_months = sorted({loaded["scenes"][_out(r, "lst_scene")["product_id"]]["month"] for r in _scene_records(loaded)})
    sup_sem = {"measurement_support": "registered 30 m grid cell", "spatial_resolution": 30,
               "temporal_support": f"pilot subset of {n_pilot} scenes (months: "
                                   f"{','.join(str(m) for m in pilot_months)})",
               "acquisition_time": "not_applicable",
               "analysis_period": "pilot subset; see caption and manifest", "aggregation_method": "count over pilot scenes",
               "uncertainty_policy": "not_applicable"}
    for item, qk, sem, norm, titles in (
            ("valid_observation_fraction", "valid_observation_fraction", "ratio_sequential", (0.0, 1.0),
             ("Geçerli gözlem oranı (Q0) — pilot sahne alt kümesi", "Valid Observation Fraction (Q0) — Pilot Scene Subset")),
            ("observation_opportunity_count", "observation_count", "ratio_sequential", (0.0, float(n_pilot)),
             ("Gözlem fırsatı sayısı — pilot sahne alt kümesi", "Observation Opportunity Count — Pilot Scene Subset")),
            ("valid_observation_count", "observation_count", "ratio_sequential", (0.0, float(n_pilot)),
             ("Geçerli gözlem sayısı (Q0) — pilot sahne alt kümesi", "Valid Observation Count (Q0) — Pilot Scene Subset"))):
        specs.append(base_spec(
            map_id=f"heat-{_slug(city_id)}-cp01-{item.replace('_', '-')}-pilot", result=support, support=support,
            item=item, kind="raster_continuous", variable_id=item, city_id=city_id,
            semantics={**sup_sem, "quantity_kind": qk, "quantity_semantics": sem, "unit": "1"},
            symbology={"classification_method": "continuous", "normalization": {"vmin": norm[0], "vmax": norm[1]},
                       "palette_id": "batlow", "under_over_policy": "error"},
            titles=titles, comparison_group=None, policy=policy, palette_version=palette_versions["batlow"]))
    return {"policy": {"id": policy["policy_id"], "version": policy["policy_version"], "status": policy["status"],
                       "sha256": sha256_file(RESOURCES / POLICY_FILE)},
            "lst_range": rng, "clipped_tails": tails, "specs": specs}


def build_lst_review_specs(run: Path, *, city_id: str, product_ids: list[str], vmin: float, vmax: float,
                           range_basis: dict[str, Any], profile: str = "Q0",
                           palette_version: str | None = None) -> dict[str, Any]:
    """Kapı 1 düzeltmesi (politika v3): seçilen pilot sahnelerinin LST MapSpec'leri.

    - çalışma alanı katmanı = sahnenin bildirilmiş ``acquisition_support`` poligonu (gerçek edinim kapsamı;
      ``study_area_semantics: data_coverage``) — kayıtlı ızgara dikdörtgeni il sınırı gibi gösterilmez;
      kapsam dışı saydam (bağlam zemini), kapsam içindeki eksik gözlem SCE "veri yok" sembolüyle;
    - ortak aralık çağıranın verdiği ``vmin``/``vmax`` (arşiv tabanlı belgelenmiş yöntem; değerler değişmez);
    - geniş atlas düzeni, kısa başlık, gerçek coğrafi kapsamı söyleyen alt başlık."""
    policy = load_policy()
    rv = policy["lst_review"]
    if palette_version is None:
        from ..cartography import registry
        palette_version = registry.palette("inferno")["version"]
    if not (math.isfinite(vmin) and math.isfinite(vmax) and vmin < vmax):
        raise MapSpecError("invalid_lst_range", [vmin, vmax])
    if profile not in ("Q0", "Q1", "Q2"):
        raise MapSpecError("invalid_profile", profile)
    loaded = load_run(run)
    by_pid = {_out(r, "lst_scene")["product_id"]: r for r in _scene_records(loaded)}
    missing = [p for p in product_ids if p not in by_pid]
    if missing:
        raise MapSpecError("review_scene_not_in_pilot", missing)
    group = rv["comparison_group"] if len(product_ids) >= 2 else None
    specs, tails = [], {}
    for pid in product_ids:
        r = by_pid[pid]
        _out(r, "acquisition_support")   # bildirilmemişse hata (eski yürütmeler)
        scene = loaded["scenes"][pid]
        stamp = scene["acquisition_datetime_utc"][:10].replace("-", "")
        sc = scene["spacecraft"].lower().replace("landsat_", "l")
        tails[pid] = clipped_tails(loaded, r, vmin, vmax)
        s = base_spec(
            map_id=f"heat-{_slug(city_id)}-cp01-lst-{stamp}-{sc}-v{policy['policy_version']}", result=r, support=r,
            item="lst_scene", kind="raster_continuous", variable_id="lst_scene", city_id=city_id,
            semantics=_scene_semantics(scene, quantity_kind="land_surface_temperature",
                                       quantity_semantics="interval_sequential", unit="degC",
                                       uncertainty_policy="separate_map"),
            symbology={"classification_method": "continuous", "normalization": {"vmin": vmin, "vmax": vmax},
                       "palette_id": "inferno", "under_over_policy": "extend_end_colors"},
            titles=(rv["title_tr"], rv["title_en"]), comparison_group=group, policy=policy,
            palette_version=palette_version)
        sa_ref = {"kind": "heat_result", "result_id": r["result_id"], "item": "acquisition_support"}
        s["spatial"]["upstream_result_refs"] = [s["spatial"]["thematic_layers"][0]["ref"], sa_ref]
        s["spatial"]["reference_layers"] = [{"layer_id": "data_coverage", "role": "study_area", "kind": "polygon",
                                             "ref": sa_ref}]
        if profile != "Q0":
            # profil görünümü: Q0-geçerli ama profil dışı hücreler SCE "kalite nedeniyle dışlandı" sembolüyle
            ex_ref = {"kind": "heat_result", "result_id": r["result_id"], "item": f"{profile.lower()}_exclusion"}
            _out(r, ex_ref["item"])
            s["spatial"]["upstream_result_refs"].append(ex_ref)
            s["spatial"]["reference_layers"].append({"layer_id": "profile_exclusion", "role": "quality_exclusion_mask",
                                                     "kind": "raster_categorical", "ref": ex_ref})
            s["masks"]["quality_exclusion_mask"] = "profile_exclusion"
        s["spatial"]["study_area_geometry_ref"] = "data_coverage"
        s["spatial"]["map_extent"] = {"mode": "study_area", "margin_fraction": rv["margin_fraction"]}
        s["presentation"].update({"layout_profile": rv["layout"],
                                  "subtitle_tr": rv["subtitle_tr"].format(profile=profile),
                                  "subtitle_en": rv["subtitle_en"].format(profile=profile),
                                  "study_area_semantics": "data_coverage"})
        specs.append(s)
    return {"policy": {"id": policy["policy_id"], "version": policy["policy_version"], "status": policy["status"],
                       "sha256": sha256_file(RESOURCES / POLICY_FILE)},
            "profile": profile, "lst_range": {"vmin": vmin, "vmax": vmax, "basis": range_basis},
            "clipped_tails": tails, "specs": specs}


def od2_authorized_operation(decision: dict[str, Any], target_crs_id: str) -> dict[str, Any]:
    """OD-2 sahip kararından (``ACCEPTED_FIT_FOR_PURPOSE``) SCE yetkili koordinat işlemi kaydı. Karar kabul
    edilmemişse veya işlem tanımı eksikse hata: yetki yalnız sahip kararından gelir, burada üretilmez."""
    if decision.get("status") not in ("ACCEPTED", "ACCEPTED_FIT_FOR_PURPOSE"):
        raise MapSpecError("od2_not_accepted", decision.get("status"))
    op = decision.get("authorized_operation") or {}
    try:
        return {"operation_id": op["operation_id"], "source_crs_id": op["source_crs_id"], "target_crs_id": target_crs_id,
                "proj_pipeline": op["proj_pipeline"],
                "decision_ref": f"HEAT OD-2 v{decision['version']}", "decision_status": decision["status"],
                "authorized_applications": list(op["authorized_applications"]),
                "accuracy_statement": op["accuracy_statement"]}
    except KeyError as exc:
        raise MapSpecError("od2_authorized_operation_incomplete", str(exc)) from None


def build_final_lst_specs(run: Path, *, city_id: str, product_ids: list[str], vmin: float, vmax: float,
                          range_basis: dict[str, Any], admin_union_result_id: str, admin_districts_result_id: str,
                          context_sources: list[dict[str, Any]] | None = None,
                          extra_limitations: list[str] | None = None,
                          palette_version: str | None = None) -> dict[str, Any]:
    """Son İstanbul atlas paftası (politika v4): kanonik Q0 LST, sunum için CP00 idari birleşimine kırpılır.

    - çalışma alanı = CP00 ``admin_union_domain`` (``study_area_semantics: administrative_boundary``); fiziksel kara
      maskesi DEĞİLDİR (alan içindeki Q0-geçerli su bayraklı hücreler değerleriyle kalır; kaynak raster değişmez);
    - ilçe sınırları ikincil bağlam (etiketsiz); isteğe bağlı DATA deniz/iç su katmanları (bildirilmiş kapsamlarıyla);
    - vektörler Landsat CRS'ine yalnız çağıranın ``ResolveContext.authorized_operations`` ile verdiği OD-2 işlemiyle
      taşınır (bu fonksiyon yetki üretmez);
    - başlıkta profil, kimlik veya tarih yok; kimlik/zaman dosya adı, altyazı ve manifesttedir."""
    policy = load_policy()
    fl = policy["final_lst"]
    if palette_version is None:
        from ..cartography import registry
        palette_version = registry.palette("inferno")["version"]
    if not (math.isfinite(vmin) and math.isfinite(vmax) and vmin < vmax):
        raise MapSpecError("invalid_lst_range", [vmin, vmax])
    loaded = load_run(run)
    by_pid = {_out(r, "lst_scene")["product_id"]: r for r in _scene_records(loaded)}
    missing = [p for p in product_ids if p not in by_pid]
    if missing:
        raise MapSpecError("final_scene_not_in_run_outputs", missing)
    group = fl["comparison_group"] if len(product_ids) >= 2 else None
    sa_ref = {"kind": "heat_result", "result_id": admin_union_result_id, "item": "admin_union_domain"}
    di_ref = {"kind": "heat_result", "result_id": admin_districts_result_id, "item": "admin_districts"}
    ctx_layers, ds_refs = [], []
    for c in context_sources or []:
        if c.get("role") not in ("sea", "inland_water"):
            raise MapSpecError("invalid_context_role", c.get("role"))
        ref = {"kind": "data_source", "dataset_id": c["dataset_id"], "version": c["version"]}
        ds_refs.append(ref)
        lay = {"layer_id": c["role"], "role": c["role"], "kind": "polygon", "ref": ref}
        if c["role"] == "sea" and fl.get("sea_label_field"):
            lay["label_field"] = fl["sea_label_field"]
        ctx_layers.append(lay)
    fb = fl.get("context_fallback") or {}
    fb_city = (fb.get("by_city") or {}).get(_slug(city_id))
    if fb_city and ctx_layers:
        # yalnız birincil bağlam varken: yedek, birincilin kapsamadığı boşluğu doldurur (kendi başına bağlam değildir)
        for role, rid in sorted((fb.get("resources") or {}).items()):
            ref = {"kind": "context_resource", "resource_id": rid, "clip_lonlat": list(fb_city["clip_lonlat"])}
            ds_refs.append(ref)
            ctx_layers.append({"layer_id": f"{role}_fallback", "role": role, "kind": "polygon", "ref": ref,
                               "context_fallback": True})
    specs, tails = [], {}
    for pid in product_ids:
        r = by_pid[pid]
        scene = loaded["scenes"][pid]
        stamp = scene["acquisition_datetime_utc"][:10].replace("-", "")
        sc = scene["spacecraft"].lower().replace("landsat_", "l")
        tails[pid] = clipped_tails(loaded, r, vmin, vmax)
        s = base_spec(
            map_id=f"heat-{_slug(city_id)}-cp01-lst-q0-{stamp}-{sc}-v{policy['policy_version']}", result=r, support=r,
            item="lst_scene", kind="raster_continuous", variable_id="lst_scene", city_id=city_id,
            semantics=_scene_semantics(scene, quantity_kind="land_surface_temperature",
                                       quantity_semantics="interval_sequential", unit="degC",
                                       uncertainty_policy="separate_map"),
            symbology={"classification_method": "continuous", "normalization": {"vmin": vmin, "vmax": vmax},
                       "palette_id": "inferno", "under_over_policy": "extend_end_colors"},
            titles=(fl["title_tr"], fl["title_en"]), comparison_group=group, policy=policy,
            palette_version=palette_version)
        _compose_final(s, fl, sa_ref, di_ref, ds_refs, ctx_layers, fb, fb_city, extra_limitations)
        specs.append(s)
    return {"policy": {"id": policy["policy_id"], "version": policy["policy_version"], "status": policy["status"],
                       "sha256": sha256_file(RESOURCES / POLICY_FILE)},
            "profile": "Q0", "lst_range": {"vmin": vmin, "vmax": vmax, "basis": range_basis},
            "clipped_tails": tails, "specs": specs}


def _context(fl: dict[str, Any], city_id: str, context_sources: list[dict[str, Any]] | None
             ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
    ctx_layers, ds_refs = [], []
    for c in context_sources or []:
        if c.get("role") not in ("sea", "inland_water"):
            raise MapSpecError("invalid_context_role", c.get("role"))
        ref = {"kind": "data_source", "dataset_id": c["dataset_id"], "version": c["version"]}
        ds_refs.append(ref)
        lay = {"layer_id": c["role"], "role": c["role"], "kind": "polygon", "ref": ref}
        if c["role"] == "sea" and fl.get("sea_label_field"):
            lay["label_field"] = fl["sea_label_field"]
        ctx_layers.append(lay)
    fb = fl.get("context_fallback") or {}
    fb_city = (fb.get("by_city") or {}).get(_slug(city_id))
    if fb_city and ctx_layers:
        for role, rid in sorted((fb.get("resources") or {}).items()):
            ref = {"kind": "context_resource", "resource_id": rid, "clip_lonlat": list(fb_city["clip_lonlat"])}
            ds_refs.append(ref)
            ctx_layers.append({"layer_id": f"{role}_fallback", "role": role, "kind": "polygon", "ref": ref,
                               "context_fallback": True})
    return ctx_layers, ds_refs, fb, fb_city


def _compose_final(s: dict[str, Any], fl: dict[str, Any], sa_ref: dict[str, Any], di_ref: dict[str, Any],
                   ds_refs: list[dict[str, Any]], ctx_layers: list[dict[str, Any]], fb: dict[str, Any],
                   fb_city: dict[str, Any] | None, extra_limitations: list[str] | None,
                   layout: str | None = None, margin: float | None = None) -> None:
    """Onaylı v6 kompozisyonu (idari alan, ilçeler, bağlam + NE 10m alt katman, konum haritası, uç değer lejantı)."""
    th_ref = s["spatial"]["thematic_layers"][0]["ref"]
    s["spatial"]["upstream_result_refs"] = [th_ref, sa_ref, di_ref]
    s["spatial"]["input_dataset_refs"] = list(ds_refs)
    s["spatial"]["reference_layers"] = [
        {"layer_id": "admin_domain", "role": "study_area", "kind": "polygon", "ref": sa_ref},
        {"layer_id": "districts", "role": "admin_district", "kind": "polygon_outline", "ref": di_ref},
        *ctx_layers]
    s["spatial"]["study_area_geometry_ref"] = "admin_domain"
    s["spatial"]["map_extent"] = {"mode": "study_area", "margin_fraction": margin if margin is not None else fl["margin_fraction"]}
    lims = s["semantics"]["validity_limitations"]
    for x in [fl["study_area"]] + list(extra_limitations or []):
        if x not in lims:
            lims.append(x)
    s["presentation"].update({"layout_profile": layout or fl["layout"], "subtitle_tr": None, "subtitle_en": None,
                              "study_area_semantics": "administrative_boundary", "district_labels": False,
                              "annotation_policy": fl.get("annotation_policy", "none")})
    if fl.get("legend_variant"):
        s["presentation"]["legend_variant"] = fl["legend_variant"]
    if fl.get("legend_range_endpoints"):
        s["presentation"]["legend_range_endpoints"] = True
    if fb_city and ctx_layers and fb.get("mode"):
        s["presentation"]["context_fallback_mode"] = fb["mode"]
    s["presentation"]["locator"] = {**(s["presentation"]["locator"] or {}),
                                    "frame_outline": fl["locator_frame_outline"]}


def build_final_ratio_spec(run: Path, *, city_id: str, admin_union_result_id: str, admin_districts_result_id: str,
                           context_sources: list[dict[str, Any]] | None = None,
                           extra_limitations: list[str] | None = None,
                           palette_version: str | None = None) -> dict[str, Any]:
    """Arşiv çapında Q0 geçerli gözlem oranı paftası (politika v7 ``final_ratio``), LST paftasıyla aynı kompozisyon.
    Yalnız üretim kipindeki destek kaydından (``scope = all_production_scenes``) üretilir."""
    policy = load_policy()
    fl, fr = policy["final_lst"], policy["final_ratio"]
    if palette_version is None:
        from ..cartography import registry
        palette_version = registry.palette(fr["palette_id"])["version"]
    loaded = load_run(run)
    sup = _support_record(loaded)
    o = _out(sup, "valid_observation_fraction")
    if o.get("scope") != "all_production_scenes":
        raise MapSpecError("ratio_map_requires_production_support", o.get("scope"))
    n = len(sup["identity"]["temporal"]["scenes"])
    sa_ref = {"kind": "heat_result", "result_id": admin_union_result_id, "item": "admin_union_domain"}
    di_ref = {"kind": "heat_result", "result_id": admin_districts_result_id, "item": "admin_districts"}
    ctx_layers, ds_refs, fb, fb_city = _context(fl, city_id, context_sources)
    sem = {"measurement_support": "registered 30 m grid cell", "spatial_resolution": 30,
           "temporal_support": f"{n} production scenes (archive-wide)", "acquisition_time": "not_applicable",
           "analysis_period": "all production scenes; see caption and manifest",
           "aggregation_method": "count ratio over production scenes (valid Q0 / opportunity)",
           "uncertainty_policy": "not_applicable", "quantity_kind": "valid_observation_fraction",
           "quantity_semantics": "ratio_sequential", "unit": "1"}
    s = base_spec(map_id=f"heat-{_slug(city_id)}-cp01-valid-ratio-q0-{n}scenes-v{policy['policy_version']}",
                  result=sup, support=sup, item="valid_observation_fraction", kind="raster_continuous",
                  variable_id="valid_observation_fraction", city_id=city_id, semantics=sem,
                  symbology={"classification_method": "continuous",
                             "normalization": {"vmin": float(fr["range"][0]), "vmax": float(fr["range"][1])},
                             "palette_id": fr["palette_id"], "under_over_policy": "error"},
                  titles=(fr["title_tr"], fr["title_en"]), comparison_group=None, policy=policy,
                  palette_version=palette_version)
    _compose_final(s, fl, sa_ref, di_ref, ds_refs, ctx_layers, fb, fb_city,
                   list(extra_limitations or []) + [fr["denominator"]], layout=fr["layout"], margin=fr["margin_fraction"])
    return {"policy": {"id": policy["policy_id"], "version": policy["policy_version"],
                       "sha256": sha256_file(RESOURCES / POLICY_FILE)}, "spec": s}


def inherited_limitations(ctx: Any, spec: dict[str, Any]) -> list[str]:
    """MapSpec katmanlarının kaynaklarından devralınan sınırlılıklar (kaynak kayıt + kabul kapısı zorunlu metinleri),
    SCE çözümleyicisinin denetlediği kümeyle aynı kural. Metin üretilmez; yalnız kaynaklardan toplanır."""
    from ..cartography.resolve import load_layer
    out: list[str] = []
    for lay in spec["spatial"]["thematic_layers"] + spec["spatial"]["reference_layers"]:
        p = load_layer(ctx, lay).prov
        for x in list(p.limitations) + list((p.gate or {}).get("required_limitations") or []):
            if x not in out:
                out.append(x)
    return out


def render_final_lst(run: Path, *, city_id: str, ctx: Any, out_root: Path, index_dir: Path, product_ids: list[str],
                     vmin: float, vmax: float, range_basis: dict[str, Any], admin_union_result_id: str,
                     admin_districts_result_id: str, context_sources: list[dict[str, Any]] | None = None,
                     log: Any = print) -> dict[str, Any]:
    """Son atlas paftalarını SCE ile çizer ve doğrular (yerel önizleme; yayın yok). ``ctx`` OD-2 yetkili işlemini
    ve (bağlam katmanları için) DATA kaynağını taşır."""
    from ..cartography import render_map, validate_map_artifacts

    kw0 = dict(city_id=city_id, product_ids=product_ids, vmin=vmin, vmax=vmax, range_basis=range_basis,
               admin_union_result_id=admin_union_result_id, admin_districts_result_id=admin_districts_result_id,
               context_sources=context_sources)
    first = build_final_lst_specs(run, **kw0)
    extra: list[str] = []
    for s in first["specs"]:
        for x in inherited_limitations(ctx, s):
            if x not in extra:
                extra.append(x)
    built = build_final_lst_specs(run, extra_limitations=extra, **kw0)
    group = [s for s in built["specs"] if s["identity"]["comparison_group_id"]]
    maps = []
    for s in built["specs"]:
        mid = s["identity"]["map_id"]
        _atomic_json(index_dir / "mapspecs" / f"{mid}.json", s)
        log(f"[CP01 final maps] {mid}")
        kw = {"comparison_group": group} if s["identity"]["comparison_group_id"] else {}
        out = render_map(s, ctx, out_root, **kw)
        rep = validate_map_artifacts(out_root / out["bundle"])
        maps.append({"map_id": mid, "scientific_result_id": s["identity"]["scientific_result_id"],
                     "render": out, "validation": rep})
    index = {"schema": "thermalis.analysis.presentation.heat-cp01-final-index/1", "run_id": run.name,
             "policy": built["policy"], "profile": built["profile"], "lst_range": built["lst_range"],
             "clipped_tails": built["clipped_tails"],
             "spec_sha256": {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest()
                             for s in built["specs"]},
             "maps": maps}
    _atomic_json(index_dir / "presentation_index.json", index)
    return index


def render_lst_review(run: Path, *, city_id: str, analysis_root: Path, out_root: Path, index_dir: Path,
                      product_ids: list[str], vmin: float, vmax: float, range_basis: dict[str, Any],
                      profile: str = "Q0", log: Any = print) -> dict[str, Any]:
    """Sınırlı görsel inceleme: ``build_lst_review_specs`` paftalarını SCE ile çizer ve doğrular (yayın yok)."""
    from ..cartography import render_map, validate_map_artifacts
    from ..cartography.resolve import ResolveContext

    built = build_lst_review_specs(run, city_id=city_id, product_ids=product_ids, vmin=vmin, vmax=vmax,
                                   range_basis=range_basis, profile=profile)
    ctx = ResolveContext(analysis_root=analysis_root, context_root=analysis_root / "cartography" / "context")
    group = [s for s in built["specs"] if s["identity"]["comparison_group_id"]]
    maps = []
    for s in built["specs"]:
        mid = s["identity"]["map_id"]
        _atomic_json(index_dir / "mapspecs" / f"{mid}.json", s)
        log(f"[CP01 review maps] {mid}")
        kw = {"comparison_group": group} if s["identity"]["comparison_group_id"] else {}
        out = render_map(s, ctx, out_root, **kw)
        rep = validate_map_artifacts(out_root / out["bundle"])
        maps.append({"map_id": mid, "scientific_result_id": s["identity"]["scientific_result_id"],
                     "render": out, "validation": rep})
    index = {"schema": "thermalis.analysis.presentation.heat-cp01-review-index/1", "run_id": run.name,
             "policy": built["policy"], "profile": built["profile"], "lst_range": built["lst_range"], "clipped_tails": built["clipped_tails"],
             "spec_sha256": {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest()
                             for s in built["specs"]},
             "maps": maps}
    _atomic_json(index_dir / "presentation_index.json", index)
    return index


def _atomic_json(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def render_all(run: Path, *, city_id: str, analysis_root: Path, out_root: Path, index_dir: Path,
               only: set[str] | None = None, log: Any = print) -> dict[str, Any]:
    """MapSpec'leri üretir, SCE ile çizer (karşılaştırma grubu birlikte), her bundle'ı bağımsız doğrular ve sunum
    dizinini (``index_dir/presentation_index.json``) atomik yazar. Hiçbir şey yayınlanmaz veya onaylanmaz."""
    from ..cartography import render_map, validate_map_artifacts
    from ..cartography.resolve import ResolveContext

    built = build_specs(run, city_id=city_id)
    # konum haritası bağlamı: SCE coğrafi bağlam kaydı (çevrimdışı hazırlanmış yerel kopya; yalnız kartografik)
    ctx = ResolveContext(analysis_root=analysis_root, context_root=analysis_root / "cartography" / "context")
    group = [s for s in built["specs"] if s["identity"]["comparison_group_id"]]
    maps = []
    for s in built["specs"]:
        mid = s["identity"]["map_id"]
        _atomic_json(index_dir / "mapspecs" / f"{mid}.json", s)
        if only is not None and mid not in only:
            continue
        log(f"[CP01 maps] {mid}")
        kw = {"comparison_group": group} if s["identity"]["comparison_group_id"] else {}
        out = render_map(s, ctx, out_root, **kw)
        rep = validate_map_artifacts(out_root / out["bundle"])
        maps.append({"map_id": mid, "scientific_result_id": s["identity"]["scientific_result_id"],
                     "item": s["spatial"]["thematic_layers"][0]["ref"]["item"], "render": out, "validation": rep})
    index = {"schema": "thermalis.analysis.presentation.heat-cp01-index/1", "run_id": run.name,
             "policy": built["policy"], "lst_range": built["lst_range"], "clipped_tails": built["clipped_tails"],
             "spec_sha256": {s["identity"]["map_id"]: hashlib.sha256(canonical_json(s).encode("utf-8")).hexdigest()
                             for s in built["specs"]},
             "maps": maps}
    _atomic_json(index_dir / "presentation_index.json", index)
    return index
