"""CP00 — Scientific Foundation yürütücüsü.

Çıktılar (yerel, kalıcı yayın YOK): ``<çıktı kökü>/<run_id>/`` altında
``project_config.json, spatial_reference.gpkg, grid_registry.json, input_registry.json, data_readiness.csv,
acceptance.json`` + ``evidence/*.json`` + ``manifest.json``. Yürütme ``.partial-<run_id>`` klasöründe yapılır; yalnız
başarıyla bittiğinde ``os.replace`` ile yerine konur. Başarısız yürütme kabul edilmiş sonuç bırakmaz.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from osgeo import gdal, ogr, osr

from . import ANALYSIS_ID
from . import crs as crsmod
from . import geometry as geo
from .contracts import (InputPin, ResultSpec, code_fingerprint, environment_fingerprint, fingerprint, git_provenance,
                        result_record, sha256_file)
from . import acceptance as gatemod
from .data_client import DataAccessError, DataSource, resolve_pinned
from .dependencies import Graph, load_methodology
from .grids import GridError, GridRegistry, cell_overlap_areas, grid_from_extent, lattice_aligned, native_support_note
from .numerics import AreaErrorBudget

gdal.UseExceptions()
RESOURCES = Path(__file__).resolve().parent / "resources"
RUN_SCHEMA = "thermalis.analysis.heat.cp00-run/1"


class CP00Error(RuntimeError):
    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code, self.detail = code, detail


ACCESS_RANK = {"PUBLIC": 0, None: 1, "UNKNOWN": 2, "RESTRICTED": 3}


def derived_access(inputs: dict[str, str | None]) -> dict[str, Any]:
    """Türetilmiş çıktının erişim sınıfı = girdilerin en kısıtlayıcısı (UNKNOWN, PUBLIC gibi ele alınmaz).
    Girdisi olmayan sonuç (ör. yalnız tanım) PUBLIC değil 'NO_SOURCE_DATA' olarak işaretlenir."""
    if not inputs:
        return {"classification": "NO_SOURCE_DATA", "redistribution": "per_owner_decision", "inputs": {}}
    worst = max(inputs.values(), key=lambda c: ACCESS_RANK.get(c, 1))
    return {"classification": worst or "UNKNOWN",
            "redistribution": "per_source_license" if worst == "PUBLIC" else "not_permitted",
            "inputs": dict(sorted(inputs.items()))}


def load_city(city_id: str, path: Path | None = None) -> dict[str, Any]:
    p = path or RESOURCES / "cities" / f"{city_id}.json"
    if not p.is_file():
        raise CP00Error("unknown_city", city_id)
    cfg = json.loads(p.read_text(encoding="utf-8"))
    for key in ("city_id", "sources", "admin", "domain", "crs", "grids"):
        if key not in cfg:
            raise CP00Error("invalid_city_config", key)
    if cfg["city_id"] != city_id:
        raise CP00Error("invalid_city_config", "city_id_mismatch")
    return cfg


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


class Check:
    """Gerçek veri kabul kontrolleri: beklenen, gerçekleşen, PASS/FAIL/SKIPPED ve kanıt referansı."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    KINDS = ("implementation", "data_reconciliation")

    def add(self, test_id: str, description: str, expected: str, actual: Any, passed: bool | None,
            evidence: str, limitation: str | None = None, kind: str = "implementation") -> bool | None:
        """``kind='data_reconciliation'``: kaynak verinin beklenen/kayıtlı değerlerle uzlaşması. FAIL gizlenmez; teknik
        uygulama kabulünü değil girdi kalitesini (Q1) etkiler ve sahip incelemesine listelenir."""
        if kind not in self.KINDS:
            raise ValueError(kind)
        self.rows.append({"test_id": test_id, "kind": kind, "description": description, "expected": expected,
                          "actual": actual, "result": "SKIPPED" if passed is None else ("PASS" if passed else "FAIL"),
                          "evidence": evidence, "limitation": limitation})
        return passed


# ======================================================================================================================

class CP00Run:
    def __init__(self, *, city_id: str, source: DataSource, out_root: Path, unauthorized_source: DataSource | None = None,
                 city_config: Path | None = None, verify_raster_crs: bool = True, log: Callable[[str], None] = print):
        self.city = load_city(city_id, city_config)
        self.meth = load_methodology()
        self.graph = Graph(self.meth)
        self.src = source
        self.unauth = unauthorized_source
        self.out_root = Path(out_root)
        self.verify_raster_crs = verify_raster_crs
        self.log = log
        self.run_id = f"cp00-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
        self.work = self.out_root / f".partial-{self.run_id}"
        self.final = self.out_root / self.run_id
        self.checks = Check()
        self.ev: dict[str, Any] = {}
        self.code = code_fingerprint()
        self.env = environment_fingerprint()
        self.timings: dict[str, float] = {}

    # ------------------------------------------------------------------------------------------------------------
    def execute(self) -> dict[str, Any]:
        self.out_root.mkdir(parents=True, exist_ok=True)
        if self.work.exists() or self.final.exists():
            raise CP00Error("run_dir_exists", self.run_id)
        self.work.mkdir()
        started = _now()
        try:
            for name, fn in (("A_inventory", self.stage_inventory), ("B_inputs", self.stage_inputs),
                             ("C_crs", self.stage_crs), ("D_admin", self.stage_admin), ("D_domain", self.stage_domain),
                             ("D_grids", self.stage_grids), ("E_readiness", self.stage_readiness),
                             ("F_results", self.stage_results)):
                t0 = time.perf_counter()
                self.log(f"[CP00] {name} …")
                fn()
                self.timings[name] = round(time.perf_counter() - t0, 3)
            summary = self.stage_acceptance(started)
            self._manifest()
            os.replace(self.work, self.final)
            self._index("completed", summary)
            return summary
        except BaseException as exc:
            shutil.rmtree(self.work, ignore_errors=True)  # yalnız bu yürütmenin sahip olduğu klasör
            code = getattr(exc, "code", type(exc).__name__)
            self._index("failed", {"error": code, "detail": getattr(exc, "detail", None), "stage_timings_s": self.timings})
            raise

    def _index(self, state: str, info: dict[str, Any]) -> None:
        idx_path = self.out_root / "runs_index.json"
        idx = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {"schema": "thermalis.analysis.heat.runs-index/1", "runs": []}
        prior_same = None
        fps = info.get("computation_fingerprints") if isinstance(info, dict) else None
        if state == "completed" and fps:
            for r in idx["runs"]:
                if r.get("state") == "completed" and r.get("computation_fingerprints") == fps:
                    prior_same = r["run_id"]
                    break
        idx["runs"].append({"run_id": self.run_id, "state": state, "at": _now(),
                            "computation_fingerprints": fps, "same_computation_as": prior_same,
                            "error": info.get("error") if isinstance(info, dict) else None,
                            "detail": info.get("detail") if isinstance(info, dict) else None})
        _write_json(idx_path, idx)

    # ------------------------------------------------------------------------------------------------------------
    # A — envanter
    def stage_inventory(self) -> None:
        inv = self.src.inventory(ANALYSIS_ID)
        if inv.get("schema") != "thermalis.data.analysis-inventory/1":
            raise CP00Error("unexpected_inventory_schema", str(inv.get("schema")))
        self.inventory = inv
        self.inv_by_dataset: dict[str, tuple[dict, dict]] = {}
        for col in inv["collections"]:
            for comp in col.get("components", []):
                self.inv_by_dataset[comp["dataset_id"]] = (col, comp)
        cat = self.src.catalog_collections()
        self.catalog = cat
        a = inv["analysis"]
        self.checks.add("CAT-01", "HEAT analysis identity in DATA", "id=HEAT; parent ANALYSIS_LAB; TR 'Kentsel Isı Analizi'; EN 'Urban Heat Analysis'",
                        {"id": a.get("id"), "parent": a.get("parent_module"), "title": a.get("title")},
                        a.get("id") == "HEAT" and a.get("parent_module") == "ANALYSIS_LAB"
                        and (a.get("title") or {}).get("en") == "Urban Heat Analysis" and (a.get("title") or {}).get("tr") == "Kentsel Isı Analizi",
                        "evidence/catalog_reconciliation.json")
        self.ev["catalog_snapshot"] = {
            "inventory_schema": inv["schema"], "analysis": a, "note": inv.get("note"),
            "collections": [{"collection_id": c["collection_id"], "current_version": c.get("current_version"),
                             "versions": c.get("versions"), "package_id": c.get("package_id"), "status": c.get("status"),
                             "temporal": c.get("temporal"), "components": len(c.get("components", [])),
                             "published_components": sum(1 for x in c.get("components", []) if x.get("published"))}
                            for c in inv["collections"]],
            "catalog_collection_count": len(cat.get("collections", [])),
        }

    # ------------------------------------------------------------------------------------------------------------
    # B — girdi kaydı ve sabitleme
    def _dataset_ids_for(self, sid: str) -> list[str]:
        s = self.city["sources"][sid]
        if s.get("collection"):
            return sorted(d for d, (col, _) in self.inv_by_dataset.items() if col["collection_id"] == s["collection"])
        return list(s.get("datasets", []))

    def stage_inputs(self) -> None:
        self.pins: dict[str, InputPin] = {}
        self.desc: dict[str, dict] = {}
        records, classes = [], {}
        all_cat = json.dumps([{k: c.get(k) for k in ("id", "title", "components")} for c in self.catalog.get("collections", [])],
                             ensure_ascii=False).upper()
        for sid in self.meth["sources"]:
            cfg = self.city["sources"].get(sid)
            if cfg is None:
                classes[sid] = {"classification": "NOT_CONFIGURED_FOR_CITY", "available_for_development": False}
                continue
            ds_ids = self._dataset_ids_for(sid)
            if not ds_ids:
                cls = cfg.get("classification") or "MISSING_FROM_AUTHORITATIVE_INVENTORY"
                hits = [k for k in cfg.get("catalog_keywords", []) if k.upper() in all_cat]
                classes[sid] = {"classification": cls, "available_for_development": False,
                                "previously_reported": cfg.get("reported_by"), "evidence": cfg.get("evidence"),
                                "catalog_keyword_hits": hits,
                                "external_inventory": "original source tree (E:\\THERMALIS_HEAT) not accessible on this machine at run time"
                                if cfg.get("candidate") else None}
                continue
            comp_rows, states = [], set()
            for did in ds_ids:
                if did not in self.inv_by_dataset:
                    states.add("MISSING_FROM_AUTHORITATIVE_INVENTORY")
                    comp_rows.append({"dataset_id": did, "state": "not_in_heat_inventory"})
                    continue
                col, comp = self.inv_by_dataset[did]
                # Bileşenin kendi mantıksal sürümü sabitlenir (paket sürümü değişip bileşen değişmemiş olabilir)
                version = comp.get("dataset_version") or col["current_version"]
                if did not in self.desc:
                    try:
                        d, pin = resolve_pinned(self.src, did, version)
                    except DataAccessError as exc:
                        states.add("PRESENT_INACCESSIBLE")
                        comp_rows.append({"dataset_id": did, "state": "descriptor_error", "error": exc.code})
                        continue
                    self.desc[did], self.pins[did] = d, pin
                d, pin = self.desc[did], self.pins[did]
                acc = self.src.access(did, version)
                st = col.get("status", {})
                fmt = (st.get("format_support") or {}).get("state")
                phys = (acc.get("conditions") or {}).get("physical_access")
                if fmt == "FILE_ARCHIVE":
                    states.add("PRESENT_UNSUPPORTED_READER")
                elif phys != "available":
                    states.add("PRESENT_INACCESSIBLE")
                else:
                    states.add("CONFIRMED_PUBLISHED")
                comp_rows.append(self._component_record(sid, d, acc, col, comp, pin))
            if "PRESENT_INACCESSIBLE" in states:
                cls = "PRESENT_INACCESSIBLE"
            elif "MISSING_FROM_AUTHORITATIVE_INVENTORY" in states:
                cls = "PARTIALLY_MISSING"
            elif "PRESENT_UNSUPPORTED_READER" in states:
                cls = "PRESENT_UNSUPPORTED_READER"
            else:
                cls = cfg.get("classification") or "CONFIRMED_PUBLISHED"
            classes[sid] = {"classification": cls, "available_for_development": cls == "CONFIRMED_PUBLISHED",
                            "limitations": cfg.get("limitations", []), "note": cfg.get("note")}
            records.append({"source_id": sid, "role": self.meth["sources"][sid]["role"], "components": comp_rows})
        # semantik doğrulaması eksik kaynaklar: veri var, anlam doğrulanmadı → doğrulama gerekliliği
        state_of = {"CONFIRMED_PUBLISHED": "available", "PRESENT_UNSUPPORTED_READER": "unreadable",
                    "PRESENT_INACCESSIBLE": "inaccessible", "PRESENT_SEMANTICS_UNVERIFIED": "semantics_unverified"}
        for sid, c in classes.items():
            if c["classification"] == "PRESENT_SEMANTICS_UNVERIFIED":
                c["available_for_development"] = False
            c["state"] = state_of.get(c["classification"], "missing")
            c["source_published"] = c["classification"] in state_of
            c["source_readable"] = c["classification"] in ("CONFIRMED_PUBLISHED", "PRESENT_SEMANTICS_UNVERIFIED")
            c["metadata_verified"] = c["classification"] == "CONFIRMED_PUBLISHED"
        self.source_classes = classes
        # Envanter uzlaştırması: her envanter bileşeni ya yapılandırılmış, ya gerekçeyle hariç, ya da UNMAPPED (görünür)
        configured = {d for sid in self.city["sources"] for d in self._dataset_ids_for(sid)}
        excluded = self.city.get("excluded_components", {})
        recon = []
        for did, (col, comp) in sorted(self.inv_by_dataset.items()):
            status = "configured" if did in configured else ("excluded" if did in excluded else "UNMAPPED")
            recon.append({"dataset_id": did, "collection_id": col["collection_id"], "published": comp.get("published"),
                          "dataset_version": comp.get("dataset_version"), "content_id": comp.get("content_id"),
                          "status": status, "reason": excluded.get(did)})
        self.inventory_reconciliation = {
            "collections": len(self.inventory["collections"]), "components": len(recon),
            "published_components": sum(1 for r in recon if r["published"]),
            "configured_pinned": sum(1 for r in recon if r["status"] == "configured"),
            "excluded": [r for r in recon if r["status"] == "excluded"],
            "unmapped": [r for r in recon if r["status"] == "UNMAPPED"], "rows": recon}
        self.checks.add("CAT-03", "Every inventory component is configured, excluded with a reason, or flagged (none silently omitted)",
                        "0 unmapped components", {k: v for k, v in self.inventory_reconciliation.items() if k != "rows"},
                        not self.inventory_reconciliation["unmapped"], "input_registry.json")
        self.input_registry = {"schema": "thermalis.analysis.heat.input-registry/1", "city_id": self.city["city_id"],
                               "analysis_id": ANALYSIS_ID, "pinning_policy":
                                   "each component pinned to its own advertised dataset_version from the inventory at run time "
                                   "(explicit version request; "
                                   "no silent substitution if the catalog changes later); content_id from DATA, never re-derived",
                               "metadata_state_legend": {"confirmed": "present in authoritative DATA record",
                                                         "missing": "absent in authoritative record",
                                                         "inferred": "derived from labels/names, not authoritative",
                                                         "conflicting": "label and authoritative values disagree"},
                               "sources": records, "source_classification": classes,
                               "inventory_reconciliation": self.inventory_reconciliation}
        # yetkisiz erişim reddi (kısıtlı veri)
        restricted = next((d for d in self.desc if ((self.desc[d].get("access") or {}).get("classification") == "RESTRICTED")), None)
        if self.unauth is not None and restricted:
            acc_u = self.unauth.access(restricted, self.desc[restricted]["version"])
            phys = (acc_u.get("conditions") or {}).get("physical_access")
            try:
                self.unauth.materialize(restricted, self.desc[restricted]["version"])
                mat = "allowed"
            except DataAccessError as exc:
                mat = f"{exc.status}:{exc.code}"
            self.checks.add("SEC-01", "Restricted component without component token", "access: token required; materialize: 403",
                            {"dataset_id": restricted, "physical_access": phys, "materialize": mat},
                            phys != "available" and mat.startswith("403"), "input_registry.json")
        else:
            self.checks.add("SEC-01", "Restricted component without component token", "403", "not executed", None,
                            "input_registry.json", "no unauthorized client supplied")
        # CP00'ın kendi zorunlu girdileri (idari sınırlar + alan kaynakları) sabitlenmeden devam edilmez (kontrollü hata)
        required = (list(self.city["sources"]["admin_boundaries"]["datasets"]) + list(self.city["domain"]["sea"])
                    + list(self.city["domain"]["inland_water"]))
        missing_req = [d for d in required if d not in self.pins]
        if missing_req:
            raise CP00Error("required_cp00_input_unavailable", ",".join(missing_req))
        n_pinned = len(self.pins)
        self.checks.add("CAT-02", "All configured published components resolve to pinned DATA identities",
                        "every configured dataset has dataset_version + content_id", f"{n_pinned} pinned",
                        all(p.content_id for p in self.pins.values()) and n_pinned > 0, "input_registry.json")

    def _component_record(self, sid: str, d: dict, acc: dict, col: dict, comp: dict, pin: InputPin) -> dict[str, Any]:
        crs = d.get("crs") or {}
        lay = d.get("layer") or {}
        name = (lay.get("name") or "").upper()
        crs_state = "confirmed" if crs.get("wkt") else "missing"
        crs_note = None
        if not crs.get("wkt") and ("UTM" in name or "WGS" in name):
            crs_state, crs_note = "conflicting", "layer name suggests a CRS but authoritative CRS is missing; name not used"
        st = col.get("status", {})
        return {
            "dataset_id": d["dataset_id"], "collection_id": col["collection_id"], "pin": pin.as_dict(),
            "title": col.get("title"), "layer": lay.get("name"), "catalog_role": lay.get("catalog_role"),
            "published": lay.get("published"), "geometry_type": lay.get("geometry_type"),
            "feature_count": lay.get("feature_count"), "expected_feature_count": lay.get("expected_feature_count"),
            "format": (d.get("asset") or {}).get("format"), "reader": acc.get("reader"),
            "status": {"publication": st.get("publication"), "integrity": st.get("integrity"), "quality": st.get("quality"),
                       "readiness": st.get("readiness"), "accessibility": st.get("accessibility"),
                       "format_support": st.get("format_support"), "access_classification": (d.get("access") or {}).get("classification")},
            "physical_access_with_token": (acc.get("conditions") or {}).get("physical_access"),
            "redistribution": (acc.get("conditions") or {}).get("redistribution"),
            "authorization": (d.get("access") or {}).get("authorization"),
            "source_organization": (d.get("provenance") or {}).get("source_institution") or (d.get("provenance") or {}).get("owner"),
            "spatial_extent": d.get("spatial_extent"),
            "crs": {"state": crs_state, "name": crs.get("name"), "epsg": crs.get("epsg"), "epsg_assumed": crs.get("epsg_assumed"),
                    "wkt_sha256": fingerprint(crs["wkt"]) if crs.get("wkt") else None, "note": crs_note},
            "temporal": {"state": "confirmed" if (d.get("temporal") or {}).get("entries") else "missing",
                         "summary": col.get("temporal")},
            "semantics_link": (d.get("links") or {}).get("semantics"),
            "qa_link": (d.get("links") or {}).get("qa"),
            "quality_summary": (d.get("quality") or {}).get("summary"),
            "limitations_configured": self.city["sources"][sid].get("limitations", []),
        }

    # ------------------------------------------------------------------------------------------------------------
    # C — CRS
    def stage_crs(self) -> None:
        wkts: dict[str, dict[str, Any]] = {}
        for did, d in self.desc.items():
            w = (d.get("crs") or {}).get("wkt")
            if w:
                wkts.setdefault(w, {"used_by": set(), "label": (d.get("crs") or {}).get("name")})["used_by"].add(did)
        admin_wkt_pre = (self.desc[self.city["admin"]["neighborhoods"]["dataset_id"]].get("crs") or {}).get("wkt")
        # Raster kafes kaynağı: sahne CRS'i (öğe kayıtlarından)
        lds = self.city["crs"]["landsat_dataset"]
        self.landsat_items = []
        if lds in self.desc:
            col = self.src.collection(lds, self.desc[lds]["version"])
            for it in col.get("items", []):
                full = self.src.collection_item(lds, it["item_id"], self.desc[lds]["version"])
                st = [a for a in full.get("assets", []) if a.get("band_code") == self.city["grids"].get("lattice_band_code", "ST_B10")]
                r = (st[0].get("raster") or {}) if st else {}
                self.landsat_items.append({"item_id": it["item_id"], "platform": it.get("platform"),
                                           "geotransform": r.get("geotransform"), "width": r.get("width"),
                                           "height": r.get("height"), "crs_wkt_sha256": (r.get("crs") or {}).get("wkt_sha256"),
                                           "epsg": (r.get("crs") or {}).get("epsg"), "rotated": r.get("rotated"),
                                           "geometric_rmse_m": (full.get("properties") or {}).get("geometric_rmse"),
                                           "st_b10_sha256": st[0].get("sha256") if st else None})
                cw = full.get("crs_wkt")
                for w in (cw.values() if isinstance(cw, dict) else [cw] if cw else []):
                    wkts.setdefault(w, {"used_by": set(), "label": None})["used_by"].add(lds)
        # Raster bileşenlerde tanımlayıcıda CRS yoksa GeoTIFF başlığından doğrula (yalnız salt okunur, materialize ile)
        raster_checks = []
        if self.verify_raster_crs:
            for did in self.city["sources"].get("dsm", {}).get("datasets", []):
                if did not in self.desc or (self.desc[did].get("crs") or {}).get("wkt"):
                    continue
                try:
                    path = self._materialize(did)
                    if os.path.getsize(path) > 2 * 1024 ** 3:
                        raise CP00Error("raster_too_large_for_header_check")
                    ds = gdal.Open(path, gdal.GA_ReadOnly)
                    w = ds.GetProjection()
                    gt = list(ds.GetGeoTransform())
                    size = [ds.RasterXSize, ds.RasterYSize]
                    ds = None
                    entry = {"dataset_id": did, "descriptor_crs": "missing", "header_crs_present": bool(w),
                             "geotransform": gt, "size": size, "layer_name": self.desc[did]["layer"]["name"]}
                    if w:
                        wkts.setdefault(w, {"used_by": set(), "label": None})["used_by"].add(did)
                        s = crsmod.parse(w)
                        entry.update({"header_crs_name": s.GetName(), "equivalent_admin_crs": crsmod.equivalent(s, crsmod.parse(admin_wkt_pre)),
                                      "equivalent_raster_working_crs": crsmod.equivalent(s, crsmod.parse(self.city["crs"]["raster_working_crs"]))})
                except (DataAccessError, CP00Error, RuntimeError) as exc:
                    entry = {"dataset_id": did, "error": getattr(exc, "code", str(exc)[:120])}
                raster_checks.append(entry)
        self.ev["raster_crs_checks"] = raster_checks
        recs = []
        self.srs: dict[str, osr.SpatialReference] = {}
        for w, info in wkts.items():
            r = crsmod.record(w, used_by=info["used_by"], label_in_source=info["label"])
            recs.append(r)
            self.srs[r["crs_id"]] = crsmod.parse(w)
        # anlamsal eşdeğerlik matrisi
        ids = [r["crs_id"] for r in recs]
        eq = {f"{a}|{b}": crsmod.equivalent(self.srs[a], self.srs[b]) for i, a in enumerate(ids) for b in ids[i + 1:]}
        admin_ds = self.city["admin"]["neighborhoods"]["dataset_id"]
        admin_wkt = (self.desc[admin_ds].get("crs") or {}).get("wkt")
        self.admin_srs = crsmod.parse(admin_wkt)
        self.admin_crs_id = crsmod.crs_id(self.admin_srs)
        self.admin_xy_resolution = (crsmod.split_esri_suffix(admin_wkt)[1] or {}).get("xy_resolution_m")
        self.admin_xy_tolerance = (crsmod.split_esri_suffix(admin_wkt)[1] or {}).get("xy_tolerance_m")
        # Koordinat çözünürlüğü kaynaktan; kaynak beyan etmiyorsa YALNIZ şehir yapılandırmasındaki açık varsayım (kaydedilir)
        assumed = (self.city["policies"].get("coordinate_resolution_m_if_undeclared") or {}).get("value")
        self.coordinate_resolution = {"value": self.admin_xy_resolution or assumed,
                                      "source": "source_metadata" if self.admin_xy_resolution else ("city_config_assumption" if assumed else None)}
        if self.coordinate_resolution["value"] is None:
            raise CP00Error("coordinate_resolution_unknown", "source declares none and no explicit city assumption")
        exp = self.city["crs"]["expected_admin_parameters"]
        arec = next(r for r in recs if r["crs_id"] == self.admin_crs_id)
        p = {k: v["value"] for k, v in arec["parameters"].items()}
        param_ok = (arec["ellipsoid"]["name"] == exp["ellipsoid"]
                    and (exp.get("method") is None or arec["projection_method"] == exp["method"])
                    and all(k in p and abs(p[k] - v) <= 1e-9 * max(1.0, abs(v)) for k, v in exp["parameters"].items()))
        self.checks.add("CRS-01", "Admin CRS parameters match the expected definition (from actual WKT, not label)",
                        json.dumps({"ellipsoid": exp["ellipsoid"], "method": exp.get("method"), **exp["parameters"]}, ensure_ascii=False),
                        {"ellipsoid": arec["ellipsoid"], "method": arec["projection_method"], "parameters": p}, param_ok,
                        "evidence/crs_registry.json", kind="data_reconciliation")
        expect = self.city["crs"].get("expectations", {})
        raster_code = self.city["crs"]["raster_working_crs"]
        raster_srs = crsmod.parse(raster_code)  # ad korunur: kentin raster çalışma CRS'i
        same_r = crsmod.equivalent(self.admin_srs, raster_srs)
        near = {}
        for cand in arec["authority_candidates"] + [{"authority": "EPSG", "code": c} for c in self.city["crs"].get("compare_epsg", [])]:
            code = f"{cand['authority']}:{cand['code']}"
            near[code] = crsmod.equivalent(self.admin_srs, crsmod.parse(code))
        exp_eq = expect.get("admin_equivalent_to_raster_crs")
        self.checks.add("CRS-02", f"Admin CRS vs raster working CRS {raster_code} decided semantically (label not used)",
                        f"equivalent={exp_eq}" if exp_eq is not None else "recorded",
                        {"label": arec["name_in_source"], f"equivalent_{raster_code}": same_r, "note": expect.get("admin_label_note")},
                        (same_r == exp_eq) if exp_eq is not None else True, "evidence/crs_registry.json")
        self.checks.add("CRS-03", "No EPSG identifier assigned without established equivalence",
                        "authority=None unless 100% equivalent match", {"authority": arec["authority"], "compared": near},
                        arec["authority"] is None or arec["authority"].get("equivalent") is True, "evidence/crs_registry.json",
                        self.city["crs"].get("compare_note"))
        same_5254 = near
        # T00.1 gerçek admin CRS üzerinde: aynı ad, bir parametre farklı → eşit sayılmamalı
        twin = self.admin_srs.Clone()
        pname = next((n for n in (osr.SRS_PP_CENTRAL_MERIDIAN, osr.SRS_PP_LONGITUDE_OF_CENTER, osr.SRS_PP_FALSE_EASTING)
                      if self.admin_srs.IsProjected() and self.admin_srs.GetProjParm(n, math.nan) == self.admin_srs.GetProjParm(n, math.nan)), None)
        if pname:
            twin.SetProjParm(pname, self.admin_srs.GetProjParm(pname) + 3.0)
        t001 = {"name_a": self.admin_srs.GetName(), "name_b": twin.GetName(), "changed_parameter": pname,
                "equivalent": crsmod.equivalent(self.admin_srs, twin)}
        self.checks.add("T00.1", "CRS semantic identity: same name, different projection parameter (actual admin CRS)",
                        "not equivalent", t001, (t001["name_a"] == t001["name_b"] and not t001["equivalent"]) if pname else None,
                        "evidence/crs_registry.json")
        admin_ids = set(self.city["sources"]["admin_boundaries"]["datasets"])
        admin_group = [r for r in recs if admin_ids & set(r["used_by"])
                       or crsmod.equivalent(crsmod.parse(r["original_wkt"]), self.admin_srs)]
        self.checks.add("CRS-04", "Source WKT strings equivalent to the admin CRS are semantically identical (byte differences allowed)",
                        "pairwise EQUIVALENT despite byte-level WKT differences",
                        {"distinct_wkt_strings": len(admin_group)},
                        all(crsmod.equivalent(crsmod.parse(r["original_wkt"]), self.admin_srs) for r in admin_group),
                        "evidence/crs_registry.json")
        # Landsat CRS
        epsgs = {i["epsg"] for i in self.landsat_items}
        want = int(raster_code.split(":")[1]) if raster_code.upper().startswith("EPSG:") else None
        self.checks.add("CRS-05", "Raster lattice source CRS across all scenes", f"{raster_code} for every scene",
                        {"scenes": len(self.landsat_items), "epsg_values": sorted(e for e in epsgs if e is not None)},
                        epsgs == {want} if self.landsat_items else None, "evidence/crs_registry.json")
        # koordinat işlemleri (şehir bbox)
        bbox = self._admin_bbox_wgs84()
        pts = self._admin_sample_points()
        ops_r = crsmod.operations(self.admin_srs, raster_srs, bbox)
        ops4326 = crsmod.operations(self.admin_srs, crsmod.parse("EPSG:4326"), bbox)
        exp_bp = expect.get("only_ballpark_admin_to_raster")
        self.checks.add("CRS-06", f"Ballpark transformation detection (admin CRS → {raster_code})",
                        f"only_ballpark={exp_bp}" if exp_bp is not None else "flags recorded",
                        {"n_ops": len(ops_r["operations"]), "only_ballpark": ops_r["only_ballpark"]},
                        (ops_r["only_ballpark"] == exp_bp) if (exp_bp is not None and ops_r["status"] == "ok") else None,
                        "evidence/crs_operations.json",
                        "datum transformation accuracy is UNKNOWN; no independent control points available" if ops_r["only_ballpark"] else None)
        strict_error = None
        try:
            crsmod.Transformer(self.admin_srs, raster_srs, allow_ballpark=False).forward(pts[:1])
        except crsmod.CRSError as exc:
            strict_error = str(exc)[:160]
        self.checks.add("CRS-07", "Strict transformer refuses ballpark-only operation", "CRSError iff only ballpark is available",
                        strict_error or "transformation succeeded",
                        (strict_error is not None) == bool(ops_r["only_ballpark"]) if ops_r["status"] == "ok" else None,
                        "evidence/crs_operations.json")
        # sayısal gidiş-dönüş (ballpark AÇIKÇA izinli; jeodezik doğruluk iddiası yok)
        t = crsmod.Transformer(self.admin_srs, raster_srs, allow_ballpark=True)
        rt = crsmod.round_trip(t, pts)
        rep = crsmod.repeatability(t, pts)
        self.checks.add("CRS-08", f"Forward/inverse numerical consistency admin CRS ↔ {raster_code} (operation explicitly allowed)",
                        "max round-trip error ≤ 1e-6 m (numerical only)", rt, rt["max_error_source_units"] <= 1e-6,
                        "evidence/crs_operations.json", "numerical consistency is not geodetic accuracy")
        self.checks.add("CRS-09", "Repeated transformation reproducibility", "bit-identical", rep, rep, "evidence/crs_operations.json")
        cm = crsmod.central_meridian_check(self.admin_srs, self.city["crs"]["reference_meridian_test_latitudes"])
        self.checks.add("CRS-10", "Independent reference: Transverse Mercator on its central meridian vs ellipsoidal meridian arc (Simpson)",
                        "|error| ≤ 1 mm", {"max_abs_error_m": cm.get("max_abs_error_m")},
                        (cm["max_abs_error_m"] <= 1e-3) if cm.get("status") == "ok" else None, "evidence/crs_registry.json",
                        "validates projection math only; not the datum transformation")
        self.checks.add("CRS-11", "Independent geodetic control points for datum transformation", "control points with documented coordinates",
                        "none available in DATA catalog", None, "evidence/crs_operations.json",
                        "datum transformation accuracy cannot be validated; recorded as owner decision")
        # bozulma
        lonlats = self._domain_lonlats(pts)
        dist = {"admin_crs": crsmod.scale_distortion_over(self.admin_srs, lonlats),
                raster_code: crsmod.scale_distortion_over(raster_srs, lonlats)}
        self.crs_registry = {"schema": "thermalis.analysis.heat.crs-registry/1", "crs": recs, "equivalence": eq,
                             "admin_crs_id": self.admin_crs_id, "admin_vs_reference_crs": same_5254,
                             "raster_working_crs": raster_code, "admin_equivalent_to_raster_crs": same_r,
                             "central_meridian_check": cm,
                             "projection_distortion_over_domain_sample": dist,
                             "software": {k: self.env["components"][k] for k in ("gdal", "proj", "geos")},
                             "proj_network_enabled": ops_r.get("proj_network")}
        self.crs_registry["raster_header_checks"] = raster_checks
        for rc in raster_checks:
            self.checks.add("CRS-12", f"Raster CRS from GeoTIFF header where DATA descriptor has none ({rc['dataset_id'].rsplit('/', 1)[1]})",
                            "header CRS present and identified semantically (layer name not used)",
                            {k: v for k, v in rc.items() if k != "geotransform"}, bool(rc.get("header_crs_present")),
                            "evidence/crs_registry.json", "descriptor CRS missing in DATA (reported to DATA)")
        # Aday işlem çalışmaları (şehir yapılandırmasından) ve epok duyarlılığı — kanıt; varsayım değildir
        studies = []
        for st_ in self.city["crs"].get("operation_studies", []):
            o = crsmod.operations(crsmod.parse(st_["source"]), crsmod.parse(st_["target"]), bbox)
            studies.append({**st_, "operations": o["operations"], "only_ballpark": o["only_ballpark"], "status": o["status"]})
        sens = None
        es = self.city["crs"].get("epoch_sensitivity")
        if es:
            sens = {"source": es["source"], "target": es["target"], "lonlat": es["lonlat"],
                    "rows": crsmod.epoch_sensitivity(es["source"], es["target"], es["lonlat"], es["epochs"]),
                    "interpretation": "frame-to-frame (Helmert) component only; motion of the physical points between the "
                                      "undocumented source coordinate epoch and acquisition epochs is NOT modelled"}
        rmse = sorted(i["geometric_rmse_m"] for i in self.landsat_items if i.get("geometric_rmse_m") is not None)
        self.cross_crs_unresolved = (not same_r) and bool(ops_r.get("only_ballpark"))
        lattice_vs_grid = None
        lat_wkts = [r for r in recs if lds in r["used_by"]]
        if lat_wkts:
            lattice_vs_grid = {**crsmod.equivalence_evidence(crsmod.parse(lat_wkts[0]["original_wkt"]), raster_srs),
                               "lattice_source_identified_as": (lat_wkts[0]["authority"] or {}).get("code")}
        self.ev["crs_operations"] = {"bbox_wgs84": bbox, "to_raster_working_crs": ops_r, "to_EPSG_4326": ops4326,
                                     "strict_transform_error": strict_error, "round_trip": rt, "repeatable": rep,
                                     "sample_points_source_crs": len(pts), "candidate_studies": studies,
                                     "epoch_sensitivity": sens,
                                     "landsat_geometric_rmse_m": {"n": len(rmse), "min": rmse[0], "median": rmse[len(rmse) // 2],
                                                                  "max": rmse[-1]} if rmse else None,
                                     "lattice_source_vs_grid_crs": lattice_vs_grid,
                                     "transformation_accuracy": "UNKNOWN" if self.cross_crs_unresolved else "SEE_OPERATIONS",
                                     "required_geodetic_evidence": self.city["crs"].get("required_geodetic_evidence", []),
                                     "provisional_use_policy": "ballpark operation allowed ONLY for explicitly provisional purposes "
                                                               "(grid extent snapping, station/point location context); results "
                                                               "flagged cross_crs remain unaccepted until geodetic evidence or owner acceptance"}
        self.checks.add("CRS-13", "Defensible non-ballpark admin→raster operation available", "documented operation with known accuracy",
                        {"cross_crs_unresolved": self.cross_crs_unresolved,
                         "candidate_chain_requires_epoch": any(o.get("time_dependent") for s in studies for o in s["operations"])},
                        None if self.cross_crs_unresolved else True, "evidence/crs_operations.json",
                        "UNRESOLVED: source realization/coordinate epoch undocumented; accuracy unknown" if self.cross_crs_unresolved else None)
        self.raster_srs = raster_srs

    def _admin_bbox_wgs84(self) -> list[float]:
        ext = self.desc[self.city["admin"]["districts"]["dataset_id"]]["spatial_extent"]
        geog = self.admin_srs.CloneGeogCS()
        t = crsmod.Transformer(self.admin_srs, geog)
        corners = t.forward([(ext["minx"], ext["miny"]), (ext["maxx"], ext["maxy"]), (ext["minx"], ext["maxy"]), (ext["maxx"], ext["miny"])])
        return [min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners)]

    def _admin_sample_points(self) -> list[tuple[float, float]]:
        ext = self.desc[self.city["admin"]["districts"]["dataset_id"]]["spatial_extent"]
        pts = []
        for i in range(5):
            for j in range(5):
                pts.append((ext["minx"] + (ext["maxx"] - ext["minx"]) * i / 4, ext["miny"] + (ext["maxy"] - ext["miny"]) * j / 4))
        return pts

    def _domain_lonlats(self, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return crsmod.Transformer(self.admin_srs, self.admin_srs.CloneGeogCS()).forward(pts)

    # ------------------------------------------------------------------------------------------------------------
    # D — idari geometri
    def _materialize(self, did: str) -> str:
        pin = self.pins[did]
        r = self.src.materialize(did, pin.dataset_version)
        return r["path"]

    def stage_admin(self) -> None:
        cfg = self.city["admin"]
        dcfg, ncfg = cfg["districts"], cfg["neighborhoods"]
        lay_d = self.desc[dcfg["dataset_id"]]["layer"]["name"]
        lay_n = self.desc[ncfg["dataset_id"]]["layer"]["name"]
        self.admin_read_warnings: list[str] = []
        step = self.city["policies"]["arc_linearization_step_deg"]["value"]
        # Önbellek kopyası tahliye edilebilir: her okuma/özet işleminden HEMEN önce yeniden malzemeleştirilir
        districts, _ = geo.read_features(self._materialize(dcfg["dataset_id"]), lay_d,
                                         [dcfg["id_field"], dcfg["stable_id_field"], dcfg["name_field"]],
                                         warnings=self.admin_read_warnings, arc_step_deg=step,
                                         source_area_field=dcfg.get("source_area_field"))
        neigh, _ = geo.read_features(self._materialize(ncfg["dataset_id"]), lay_n,
                                     [ncfg["id_field"], ncfg["stable_id_field"], ncfg["name_field"], ncfg["parent_field"]],
                                     warnings=self.admin_read_warnings, arc_step_deg=step,
                                     source_area_field=ncfg.get("source_area_field"))
        self.src_hash_before = self._admin_digest(dcfg["dataset_id"], lay_d, ncfg["dataset_id"], lay_n)
        city = self.city["city_id"]
        self.boundary_version = {did: f"{did}@{self.pins[did].dataset_version}#{self.pins[did].content_id[:16]}"
                                 for did in (dcfg["dataset_id"], ncfg["dataset_id"])}
        for f in districts:
            f.unit_type = dcfg["unit_type"]
            v = f.attrs[dcfg["id_field"]]
            f.analytical_id = f"{city}:{dcfg['unit_type']}:{dcfg['id_field']}:{v}" if v is not None else None
        no_id = [f.fid for f in districts if not f.analytical_id]
        if no_id:  # kimliksiz üst birim kararlı biçimde referanslanamaz → mekânsal çıktı üretilmeden ret
            raise CP00Error("district_without_identity", ",".join(map(str, no_id)))
        rule = ncfg["special_area_rule"]
        for f in neigh:
            v = f.attrs[ncfg["id_field"]]
            if v is None and rule.get("when_id_null"):
                f.unit_type = rule["unit_type"]
                sid = f.attrs[rule["identity_field"]]
                f.analytical_id = f"{city}:{rule['unit_type']}:{rule['identity_field']}:{sid}" if sid else None
            else:
                f.unit_type = ncfg["unit_type"]
                f.analytical_id = f"{city}:{ncfg['unit_type']}:{ncfg['id_field']}:{v}"
        qa_d = geo.layer_qa(districts, id_field=dcfg["id_field"], stable_id_field=dcfg["stable_id_field"])
        qa_n = geo.layer_qa(neigh, id_field=ncfg["id_field"], stable_id_field=ncfg["stable_id_field"])
        repairs = geo.repair_invalid(districts + neigh, self.city["policies"]["repair_max_relative_area_change"]["value"], self.coordinate_resolution["value"])
        rejected = [r for r in repairs if not r["accepted"]]
        if rejected:  # reddedilen onarımlı geometri bilimsel hesaba GİRMEZ: kontrollü durma (kanıt hata detayında)
            raise CP00Error("geometry_repair_rejected",
                            json.dumps([{k: r[k] for k in ("fid", "analytical_id", "relative_area_change")} for r in rejected],
                                       ensure_ascii=False, default=str))
        min_a = self.city["policies"]["admin_overlap_min_area_m2"]["value"]
        ov_n = geo.pairwise_overlaps(neigh, min_a)
        ov_d = geo.pairwise_overlaps(districts, min_a)
        parents = {f.attrs[ncfg["parent_target_field"]]: f for f in districts}
        par = geo.outside_parent(neigh, parents, ncfg["parent_field"], min_a)
        same_d = [o for o in ov_n if self._parent(neigh, o["fid_a"], ncfg) == self._parent(neigh, o["fid_b"], ncfg)]
        d_union = geo.union_all(f.geom for f in districts)
        n_union = geo.union_all(f.geom for f in neigh)
        gap_d_minus_n = d_union.Difference(n_union).GetArea()
        gap_n_minus_d = n_union.Difference(d_union).GetArea()
        specials = [f for f in neigh if f.unit_type == rule["unit_type"]]
        aids = [f.analytical_id for f in neigh]
        exp = cfg.get("expected")
        self.admin = {"districts": districts, "neighborhoods": neigh, "d_union": d_union, "n_union": n_union,
                      "overlaps_n": ov_n, "overlaps_d": ov_d, "parent": par}
        # QA kaydı ile uzlaştırma (mahalle + ilçe kayıtları; exception_id ile tekilleştirilir)
        register = {}
        for did in (ncfg["dataset_id"], dcfg["dataset_id"]):
            for r in self._qa_register(did):
                register.setdefault(r.get("exception_id") or f"{did}#{r.get('seq')}", r)
        register = list(register.values())
        recon = self._reconcile_overlaps(register, ov_n, ov_d, par, neigh, districts)
        summary = {
            "boundary_versions": self.boundary_version, "calculation_crs": self.admin_crs_id,
            "coordinate_resolution": self.coordinate_resolution, "reader_warnings": self.admin_read_warnings,
            "counting_convention": f"pair counted when planar intersection area in source CRS > {min_a} m2",
            "districts": {k: v for k, v in qa_d.items() if k != "per_feature"},
            "neighborhoods": {k: v for k, v in qa_n.items() if k != "per_feature"},
            "special_areas": [{"fid": f.fid, "analytical_id": f.analytical_id, "name": f.attrs[ncfg["name_field"]],
                               "parent": f.attrs[ncfg["parent_field"]]} for f in specials],
            "repairs": repairs,
            "neighborhood_overlaps": {"count": len(ov_n), "same_parent": len(same_d), "cross_parent": len(ov_n) - len(same_d),
                                      "area_m2_sum": math.fsum(o["area_m2"] for o in ov_n),
                                      "pairs": [{k: v for k, v in o.items() if k != "_geom"} for o in ov_n]},
            "district_overlaps": {"count": len(ov_d), "area_m2_sum": math.fsum(o["area_m2"] for o in ov_d),
                                  "pairs": [{k: v for k, v in o.items() if k != "_geom"} for o in ov_d]},
            "outside_parent": [{k: v for k, v in o.items() if k != "_geom"} for o in par["outside_parent"]],
            "unresolved_parent": par["unresolved_parent"],
            "areas_m2": {"district_sum": qa_d["area_sum_m2"], "district_union": d_union.GetArea(),
                         "neighborhood_sum": qa_n["area_sum_m2"], "neighborhood_union": n_union.GetArea(),
                         "district_union_minus_neighborhood_union": gap_d_minus_n,
                         "neighborhood_union_minus_district_union": gap_n_minus_d},
            "union_semantics": "citywide totals use the union (no double counting); unit totals keep source identity; "
                               "overlap areas are ambiguous allocation and are not reassigned",
            "reconciliation_with_DATA_QA_register": recon,
        }
        self.ev["admin_geometry_qa"] = summary
        c = self.checks
        c.add("T00.2", "Administrative identity and parent relationship",
              "unique non-null ids; parent of every unit resolvable; special areas (null id) distinct with stable identity",
              {"neighborhood_records": qa_n["feature_count"], "unique_non_null_ids": qa_n["unique_non_null_ids"],
               "null_ids": qa_n["null_ids"], "duplicate_ids": qa_n["duplicate_ids"],
               "duplicate_analytical_ids": len(aids) - len(set(aids)), "special_areas": len(specials),
               "special_areas_without_stable_id": sum(1 for f in specials if not f.analytical_id),
               "unresolved_parent": len(par["unresolved_parent"]), "district_duplicate_ids": qa_d["duplicate_ids"]},
              not qa_n["duplicate_ids"] and not qa_d["duplicate_ids"] and len(aids) == len(set(aids))
              and all(f.analytical_id for f in neigh) and not par["unresolved_parent"],
              "evidence/admin_geometry_qa.json")
        got = {"districts": qa_d["feature_count"], "records": qa_n["feature_count"], "unique_ids": qa_n["unique_non_null_ids"], "null_ids": qa_n["null_ids"]}
        if exp:
            c.add("ADM-01", "Expected admin counts (city config / methodology) vs recomputed",
                  f"{exp['districts']} districts; {exp['neighborhood_records']} records; {exp['unique_non_null_ids']} unique ids; {exp['null_ids']} null",
                  got, (got["districts"], got["records"], got["unique_ids"], got["null_ids"])
                  == (exp["districts"], exp["neighborhood_records"], exp["unique_non_null_ids"], exp["null_ids"]),
                  "evidence/admin_geometry_qa.json", kind="data_reconciliation")
        else:
            c.add("ADM-01", "Expected admin counts", "no expectation configured", got, None, "evidence/admin_geometry_qa.json")
        c.add("ADM-02", "Null/empty geometries", "0", {"null": qa_n["null_geometries"] + qa_d["null_geometries"],
                                                     "empty": qa_n["empty_geometries"] + qa_d["empty_geometries"]},
              qa_n["null_geometries"] + qa_d["null_geometries"] + qa_n["empty_geometries"] + qa_d["empty_geometries"] == 0,
              "evidence/admin_geometry_qa.json")
        c.add("ADM-03", "Invalid geometries (GEOS IsValid) and repair outcome", "invalid geometries listed; repairs only on working copy within threshold",
              {"invalid_districts": qa_d["invalid_geometries"], "invalid_neighborhoods": qa_n["invalid_geometries"],
               "repairs_accepted": sum(1 for r in repairs if r["accepted"]), "repairs_rejected": sum(1 for r in repairs if not r["accepted"])},
              all(r["accepted"] for r in repairs), "evidence/admin_geometry_qa.json")
        c.add("ADM-04", "Overlap and outside-parent reconciliation with DATA QA register",
              "every register finding reproduced; every additional/different finding explained by a pre-defined physical rule "
              "(sliver below source XY tolerance, or within curve-linearization error)",
              recon["summary"], recon["summary"]["all_match"], "evidence/admin_geometry_qa.json",
              "counting convention: planar area > 1 m2 in source CRS (GEOS, exact floating overlay; register: ArcGIS with XY tolerance and true curves)",
              kind="data_reconciliation")
        # ADM-06: union işleminin bağımsız değişmezi — üçlü örtüşme yoksa A(∪) = ΣA − Σ ikili örtüşme
        inv = {}
        for key, feats, ov, u in (("districts", districts, ov_d, d_union), ("neighborhoods", neigh, ov_n, n_union)):
            ssum = math.fsum(geo.area(f.geom) for f in feats)
            ovs = math.fsum(o["area_m2"] for o in ov)
            small = geo.pairwise_overlaps(feats, 0.0)  # tüm pozitif örtüşmeler (eşik yok) — değişmez için
            ovs_all = math.fsum(o["area_m2"] for o in small)
            bud = AreaErrorBudget(coordinate_resolution_m=self.coordinate_resolution["value"],
                                  perimeter_total_m=math.fsum(f.geom.Boundary().Length() for f in feats),
                                  area_total_m2=ssum)
            inv[key] = {"sum_m2": ssum, "union_m2": geo.area(u), "pairwise_overlap_all_m2": ovs_all,
                        "pairwise_overlap_above_threshold_m2": ovs,
                        "invariant_residual_m2": ssum - ovs_all - geo.area(u), "tolerance_m2": bud.tolerance_m2,
                        "note": "residual > 0 beyond tolerance would indicate triple overlaps or a union error"}
        summary["union_invariant"] = inv
        c.add("ADM-06", "Union correctness: A(union) = ΣA − Σ pairwise overlaps (no feature silently dropped)",
              "|residual| ≤ budget for districts and neighborhoods",
              {k: {"union_m2": v["union_m2"], "sum_m2": v["sum_m2"], "residual_m2": v["invariant_residual_m2"],
                   "tolerance_m2": v["tolerance_m2"]} for k, v in inv.items()},
              all(abs(v["invariant_residual_m2"]) <= v["tolerance_m2"] for v in inv.values()), "evidence/admin_geometry_qa.json")
        # ADM-07: eğri doğrusallaştırma ve kaynak Shape_Area ile bağımsız alan karşılaştırması
        lin = [f for f in districts + neigh if f.linearization]
        # Tolerans sonuç görülmeden hata modelinden: koordinat nicemleme P·δ + 2·doğrusallaştırma tahmini
        # (kiriş hatası adım² ile ölçeklenir → gerçek hata ≈ 4/3·|A(s)−A(s/2)|; 2× güvenlik payıyla)
        cmp_rows = []
        delta = self.coordinate_resolution["value"]
        for f, fld in [(f, dcfg.get("source_area_field")) for f in districts] + [(f, ncfg.get("source_area_field")) for f in neigh]:
            src_a = f.attrs.get(fld) if fld else None
            if src_a is None:
                continue
            tol = f.geom.Boundary().Length() * delta + 2.0 * (f.linearization or {}).get("error_estimate_m2", 0.0)
            d_abs = abs(geo.area(f.geom) - src_a)
            cmp_rows.append({"fid": f.fid, "curved": bool(f.linearization), "abs_diff_m2": d_abs, "tolerance_m2": tol,
                             "within": d_abs <= tol})
        worst = max(cmp_rows, key=lambda r: r["abs_diff_m2"] - r["tolerance_m2"]) if cmp_rows else None
        summary["linearization"] = {"step_deg": step, "curved_features": len(lin),
                                    "error_estimate_m2_sum": math.fsum(f.linearization["error_estimate_m2"] for f in lin),
                                    "per_feature": [{"fid": f.fid, "analytical_id": f.analytical_id, **f.linearization} for f in lin],
                                    "source_area_comparison": {"features": len(cmp_rows),
                                                               "outside_tolerance": [r for r in cmp_rows if not r["within"]],
                                                               "worst": worst,
                                                               "tolerance_rule": "perimeter*xy_resolution + 2*linearization_error_estimate"}}
        c.add("ADM-07", "Curve geometries linearized explicitly; areas agree with source Shape_Area (true-curve, independent)",
              "every feature: |A − Shape_Area| ≤ P·δ + 2·linearization estimate",
              {"curved_features": len(lin), "compared": len(cmp_rows),
               "outside_tolerance": sum(1 for r in cmp_rows if not r["within"]), "worst": worst},
              all(r["within"] for r in cmp_rows) if cmp_rows else None, "evidence/admin_geometry_qa.json")
        # ADM-04 incelemesi ve tolerans gerekçesi (sonuçlar kısıtlı yerel kanıtta; kaynak kayıtları değiştirilmez)
        inv04 = self._adm04_investigation(neigh, districts, par, recon, ncfg, d_union)
        summary["adm04_investigation"] = inv04
        summary["tolerance_justification"] = self._tolerance_justification(districts + neigh, step)
        arc = summary["tolerance_justification"]["arc_linearization"]
        dev = arc["max_chord_deviation_m_by_step_configured"]
        c.add("ADM-09", "Arc linearization step keeps max chord deviation within source XY tolerance",
              f"max chord deviation ≤ {self.admin_xy_tolerance} m at configured step",
              {"step_deg": step, "max_arc_radius_m": arc["max_arc_radius_m"], "max_chord_deviation_m": dev},
              (dev <= self.admin_xy_tolerance) if (dev is not None and self.admin_xy_tolerance) else None,
              "evidence/admin_geometry_qa.json")
        unclassified = [r for r in inv04["findings"] if r["classification"] == "unclassified"]
        c.add("ADM-08", "Every recomputed outside-parent finding classified with evidence (width, convergence, location)",
              "0 unclassified", {"findings": len(inv04["findings"]), "by_classification": inv04["by_classification"]},
              not unclassified, "evidence/admin_geometry_qa.json")
        after = self._admin_digest(dcfg["dataset_id"], lay_d, ncfg["dataset_id"], lay_n)
        c.add("ADM-05", "Original source immutability (feature-level digest before/after processing)", "identical",
              {"before": fingerprint(self.src_hash_before)[:16], "after": fingerprint(after)[:16]},
              after == self.src_hash_before, "evidence/admin_geometry_qa.json")

    @staticmethod
    def _parent(neigh: list, fid: int, ncfg: dict) -> Any:
        return next(f.attrs[ncfg["parent_field"]] for f in neigh if f.fid == fid)

    def _admin_digest(self, did_a: str, lay_a: str, did_b: str, lay_b: str) -> str:
        return self._layer_digest(self._materialize(did_a), lay_a) + self._layer_digest(self._materialize(did_b), lay_b)

    @staticmethod
    def _layer_digest(path: str, layer: str) -> str:
        ds, lyr = geo.open_layer(path, layer)
        h = []
        for f in lyr:
            g = f.GetGeometryRef()
            h.append(f"{f.GetFID()}:{fingerprint(bytes(g.ExportToIsoWkb()).hex()) if g else 'null'}")
        ds = None
        return fingerprint(h)

    def _qa_register(self, did: str) -> list[dict[str, Any]]:
        try:
            return self.src.qa(did, self.pins[did].dataset_version).get("findings", [])
        except DataAccessError:
            return []

    def _reconcile_overlaps(self, register: list, ov_n: list, ov_d: list, par: dict, neigh: list, districts: list) -> dict[str, Any]:
        cats_n = {"NEIGHBORHOOD_OVERLAP_SAME_DISTRICT", "NEIGHBORHOOD_OVERLAP_CROSS_DISTRICT"}
        reg_n = {tuple(sorted((r.get("oid_a"), r.get("oid_b")))): r.get("area_m2") for r in register if r.get("category") in cats_n and r.get("oid_a") is not None}
        reg_d = {tuple(sorted((r.get("oid_a"), r.get("oid_b")))): r.get("area_m2") for r in register if r.get("category") == "DISTRICT_OVERLAP" and r.get("oid_a") is not None}
        reg_out = [r for r in register if r.get("category") == "NEIGHBORHOOD_OUTSIDE_PARENT"]
        got_n = {(o["fid_a"], o["fid_b"]): o["area_m2"] for o in ov_n}
        got_d = {(o["fid_a"], o["fid_b"]): o["area_m2"] for o in ov_d}

        def cmp(reg: dict, got: dict) -> dict[str, Any]:
            common = sorted(set(reg) & set(got), key=str)
            diffs = [abs(got[k] - reg[k]) for k in common if reg[k] is not None]
            return {"register_pairs": len(reg), "recomputed_pairs": len(got), "common": len(common),
                    "only_in_register": [list(k) for k in sorted(set(reg) - set(got), key=str)],
                    "only_recomputed": [list(k) for k in sorted(set(got) - set(reg), key=str)],
                    "max_abs_area_difference_m2": max(diffs) if diffs else None}

        n, d = cmp(reg_n, got_n), cmp(reg_d, got_d)
        # Farklar AÇIKLANMALI (sonuç görülmeden tanımlı iki fiziksel neden), aksi halde "unexplained":
        #  (a) ortalama şerit genişliği 2A/P < kaynak XY toleransı (ArcGIS overlay'i bu kenarları çakışık sayar; GEOS saymaz)
        #  (b) alan farkı ≤ 2·(katılımcıların yay doğrusallaştırma hata tahmini) — kayıt gerçek yaylarla hesaplandı
        xy_tol = self.admin_xy_tolerance or 0.0
        lin_err = {("n", f.fid): (f.linearization or {}).get("error_estimate_m2", 0.0) for f in neigh}
        lin_err.update({("d", f.fid): (f.linearization or {}).get("error_estimate_m2", 0.0) for f in districts})

        def explain(kind: str, fids: tuple, geom: ogr.Geometry | None, area_or_diff: float) -> str:
            if geom is not None and not geom.IsEmpty():
                perim = geom.Boundary().Length()
                width = 2.0 * geo.area(geom) / perim if perim else 0.0
                if width < xy_tol:
                    return f"below_source_xy_tolerance(mean_width={width:.2e} m < {xy_tol} m)"
            bound = 2.0 * sum(lin_err.get((kind, f), 0.0) for f in fids)
            if bound > 0 and area_or_diff <= bound:
                return f"within_curve_linearization_error({area_or_diff:.3f} <= {bound:.3f} m2)"
            return "unexplained"

        geoms_n = {(o["fid_a"], o["fid_b"]): o["_geom"] for o in ov_n}
        geoms_d = {(o["fid_a"], o["fid_b"]): o["_geom"] for o in ov_d}
        expl = []
        for kind, reg, got, gm, block in (("n", reg_n, got_n, geoms_n, n), ("d", reg_d, got_d, geoms_d, d)):
            for k in sorted(set(got) - set(reg), key=str):
                expl.append({"layer": kind, "pair": list(k), "area_m2": got[k], "reason": explain(kind, k, gm[k], got[k])})
            for k in sorted(set(got) & set(reg), key=str):
                diff = abs(got[k] - reg[k]) if reg[k] is not None else 0.0
                if diff > self._linear_area_tol(kind, k, neigh, districts):
                    expl.append({"layer": kind, "pair": list(k), "register_area_m2": reg[k], "area_m2": got[k],
                                 "difference_m2": diff, "reason": explain(kind, k, None, diff)})
        reg_out_fids = set()
        for r in reg_out:
            for f in neigh:
                if f.fid == r.get("oid_a") or (r.get("feature_a") and f.attrs.get("AD") == r.get("feature_a")):
                    reg_out_fids.add(f.fid)
        for o in par["outside_parent"]:
            if o["fid"] in reg_out_fids:
                continue
            parent = next((p for p in districts if p.attrs.get(self.city["admin"]["neighborhoods"]["parent_target_field"]) == o["parent_key"]), None)
            fids = (o["fid"],) if parent is None else (o["fid"],)
            reason = explain("n", fids, o["_geom"], o["outside_area_m2"])
            if reason == "unexplained" and parent is not None:
                bound = 2.0 * (lin_err.get(("n", o["fid"]), 0.0) + lin_err.get(("d", parent.fid), 0.0))
                if bound > 0 and o["outside_area_m2"] <= bound:
                    reason = f"within_curve_linearization_error({o['outside_area_m2']:.3f} <= {bound:.3f} m2)"
            expl.append({"layer": "outside_parent", "fid": o["fid"], "analytical_id": o["analytical_id"],
                         "area_m2": o["outside_area_m2"], "reason": reason})
        out_area = [o["outside_area_m2"] for o in par["outside_parent"]]
        missing_register = n["only_in_register"] + d["only_in_register"] + ([] if reg_out_fids or not reg_out else ["outside_parent_register_unmatched"])
        unexplained = [e for e in expl if e["reason"] == "unexplained"]
        return {"neighborhoods": n, "districts": d,
                "outside_parent": {"register_records": len(reg_out), "recomputed": len(par["outside_parent"]),
                                   "register_reproduced_fids": sorted(reg_out_fids), "recomputed_areas_m2": out_area,
                                   "register_ids": [r.get("exception_id") for r in reg_out]},
                "differences": expl, "source_xy_tolerance_m": xy_tol,
                "explanation_rules": ["(a) sliver mean width 2A/P below source XY tolerance",
                                      "(b) area/difference within 2x curve-linearization error estimate of participants"],
                "summary": {"neighborhood_pairs": [n["register_pairs"], n["recomputed_pairs"]],
                            "district_pairs": [d["register_pairs"], d["recomputed_pairs"]],
                            "outside_parent": [len(reg_out), len(par["outside_parent"])],
                            "register_findings_missing": missing_register,
                            "additional_or_different_findings": len(expl), "unexplained": len(unexplained),
                            "all_register_findings_reproduced": not missing_register,
                            "all_differences_explained": not unexplained,
                            "all_match": bool(not missing_register and not unexplained)}}

    def _adm04_investigation(self, neigh: list, districts: list, par: dict, recon: dict, ncfg: dict,
                             d_union: ogr.Geometry) -> dict[str, Any]:
        """Ebeveyn dışı her bulgunun sınıflandırılması. Kurallar sonuç görülmeden tanımlıdır:
        (1) ortalama genişlik 2A/P < kaynak XY toleransı → below_source_xy_tolerance
        (2) daha ince yay adımlarında (s/2, s/4) alan değişimi > %5 → linearization_sensitive
        (3) alanın ≥ %90'ı komşu ilçe içinde → source_boundary_discrepancy_into_neighbor_district
        (4) alanın ≥ %90'ı şehir birleşimi dışında → source_boundary_beyond_city_boundary
        (5) aksi halde → source_boundary_discrepancy_mixed
        Kayıtta bulunan bulgu (register) ayrıca işaretlenir."""
        xy_tol = self.admin_xy_tolerance or 0.0
        step = self.city["policies"]["arc_linearization_step_deg"]["value"]
        parents = {f.attrs[ncfg["parent_target_field"]]: f for f in districts}
        reg_fids = set(recon["outside_parent"]["register_reproduced_fids"])
        byfid = {f.fid: f for f in neigh}
        rows = []
        for o in par["outside_parent"]:
            child, parent = byfid[o["fid"]], parents.get(o["parent_key"])
            g = o["_geom"]
            area, perim = geo.area(g), g.Boundary().Length()
            width = 2 * area / perim if perim else 0.0
            conv = [area]
            for k in (2, 4):
                cg = child.curve_geom.GetLinearGeometry(step / k) if child.curve_geom is not None else child.geom
                pg = (parent.curve_geom.GetLinearGeometry(step / k) if parent is not None and parent.curve_geom is not None
                      else (parent.geom if parent is not None else None))
                conv.append(geo.area(cg.Difference(pg)) if pg is not None else area)
            rel = max(abs(x - area) for x in conv) / area if area else 0.0
            into = sorted(((geo.area(g.Intersection(d.geom)), d) for d in districts if d is not parent and d.geom.Intersects(g)),
                          key=lambda t: -t[0])
            into_area = into[0][0] if into else 0.0
            beyond = geo.area(g.Difference(d_union))
            if width < xy_tol:
                cls = "below_source_xy_tolerance"
            elif rel > 0.05:
                cls = "linearization_sensitive"
            elif area and into_area / area >= 0.9:
                cls = "source_boundary_discrepancy_into_neighbor_district"
            elif area and beyond / area >= 0.9:
                cls = "source_boundary_beyond_city_boundary"
            elif area:
                cls = "source_boundary_discrepancy_mixed"
            else:
                cls = "unclassified"
            rows.append({"fid": o["fid"], "analytical_id": o["analytical_id"], "parent_key": o["parent_key"],
                         "outside_area_m2": area, "mean_width_m": width, "in_dqa_register": o["fid"] in reg_fids,
                         "convergence_areas_m2_step_s_s2_s4": conv, "max_relative_change": rel,
                         "curved_participant": child.curve_geom is not None or (parent is not None and parent.curve_geom is not None),
                         "largest_neighbor_district": into[0][1].analytical_id if into else None, "area_in_neighbor_m2": into_area,
                         "area_beyond_city_m2": beyond, "classification": cls})
        by = {}
        for r in rows:
            by[r["classification"]] = by.get(r["classification"], 0) + 1
        not_reg = [r for r in rows if not r["in_dqa_register"]]
        return {"findings": rows, "by_classification": by,
                "not_in_register": {"count": len(not_reg), "area_m2_sum": math.fsum(r["outside_area_m2"] for r in not_reg),
                                    "area_m2_min": min((r["outside_area_m2"] for r in not_reg), default=None),
                                    "area_m2_max": max((r["outside_area_m2"] for r in not_reg), default=None)},
                "source_xy_tolerance_m": xy_tol, "arc_step_deg": step,
                "rules": "see method docstring; thresholds fixed before evaluation (5% convergence, 90% location share)",
                "reproducibility": "deterministic geometry operations; identical across repeated runs (verified by repeated official runs)"}

    def _tolerance_justification(self, feats: list, step: float) -> dict[str, Any]:
        """1e-6 onarım toleransı ve yay adımı için sayısal gerekçe (kaynak koordinat nicemlemesi ve yakınsama)."""
        delta = self.coordinate_resolution["value"]
        q = sorted(f.geom.Boundary().Length() * delta / geo.area(f.geom) for f in feats if f.geom is not None and geo.area(f.geom) > 0)
        curved = [f for f in feats if f.curve_geom is not None]
        radii = [r for f in curved for r in geo.arc_radii(f.curve_geom)]
        steps = [1.0, 0.5, 0.25, 0.125, 0.0625]
        conv = []
        for f in curved:
            areas = [geo.area(f.curve_geom.GetLinearGeometry(s)) for s in steps]
            src = (f.linearization or {}).get("source_area_m2")
            conv.append({"fid": f.fid, "areas_m2": areas, "source_area_m2": src,
                         "abs_error_vs_source_m2_at_step": [abs(a - src) if src else None for a in areas],
                         "max_arc_radius_m": max(geo.arc_radii(f.curve_geom), default=None)})
        agg = {s: math.fsum(abs(c["areas_m2"][i] - c["source_area_m2"]) for c in conv if c["source_area_m2"]) for i, s in enumerate(steps)}
        return {
            "repair_tolerance": {"value": self.city["policies"]["repair_max_relative_area_change"]["value"],
                                 "coordinate_quantization_relative_bound_P_delta_over_A": {
                                     "min": q[0] if q else None, "median": q[len(q) // 2] if q else None, "max": q[-1] if q else None},
                                 "repairs_needed": 0 if not any(f.repaired for f in feats) else sum(f.repaired for f in feats),
                                 "interpretation": "a valid repair should not change area beyond coordinate quantization; the "
                                                   "threshold is compared with the per-feature quantization bound distribution"},
            "arc_linearization": {"step_deg": step, "arcs": len(radii),
                                  "max_arc_radius_m": max(radii) if radii else None,
                                  "max_chord_deviation_m_by_step_configured": geo.chord_deviation_m(max(radii), step) if radii else None,
                                  "max_chord_deviation_m_by_step": {s: geo.chord_deviation_m(max(radii), s) if radii else None for s in steps},
                                  "aggregate_abs_area_error_vs_source_m2_by_step": agg,
                                  "per_feature": conv}}

    def _linear_area_tol(self, kind: str, k: tuple, neigh: list, districts: list) -> float:
        """Ortak çiftte kabul edilen sayısal fark: katılımcı çevreleri × koordinat çözünürlüğü (doğrusal kısım)."""
        pool = {f.fid: f for f in (neigh if kind == "n" else districts)}
        return sum(pool[f].geom.Boundary().Length() for f in k if f in pool) * self.coordinate_resolution["value"]

    # ------------------------------------------------------------------------------------------------------------
    # D — alan ve kara/su
    def stage_domain(self) -> None:
        dom_cfg = self.city["domain"]
        sea_geoms, water_geoms, src_meta, water_feats = [], [], {}, []
        lin_err = math.fsum(f.linearization["error_estimate_m2"] for f in self.admin["districts"] if f.linearization)
        for key, ids, bucket in (("sea", dom_cfg["sea"], sea_geoms), ("inland_water", dom_cfg["inland_water"], water_geoms)):
            for did in ids:
                if did not in self.pins:
                    raise CP00Error("domain_source_unavailable", did)
                path = self._materialize(did)
                lay = self.desc[did]["layer"]["name"]
                warns: list[str] = []
                flds = [f for f in (dom_cfg.get("stable_id_field"), dom_cfg.get("name_field")) if f]
                feats, wkt = geo.read_features(path, lay, flds or None, warnings=warns,
                                               arc_step_deg=self.city["policies"]["arc_linearization_step_deg"]["value"])
                if key == "inland_water":
                    water_feats.extend(feats)
                lin_err += math.fsum(f.linearization["error_estimate_m2"] for f in feats if f.linearization)
                if not crsmod.equivalent(crsmod.parse(wkt), self.admin_srs):
                    raise CP00Error("domain_crs_mismatch", did)
                invalid = [f.fid for f in feats if f.geom is not None and not f.geom.IsValid()]
                rep = geo.repair_invalid(feats, self.city["policies"]["repair_max_relative_area_change"]["value"], self.coordinate_resolution["value"])
                if any(not r["accepted"] for r in rep):  # sessizce dışarıda bırakma yok: kontrollü durma
                    raise CP00Error("geometry_repair_rejected", f"{did}: " + ",".join(str(r["fid"]) for r in rep if not r["accepted"]))
                bucket.extend(f.geom for f in feats if f.geom is not None and not f.geom.IsEmpty())
                src_meta[did] = {"features": len(feats), "invalid": invalid, "repairs": rep, "reader_warnings": warns,
                                 "xy_resolution_m": self._layer_resolution(path, lay),
                                 "reference_date": (self.desc[did].get("temporal") or {}).get("currency_year")}
        domain = self.admin["d_union"]
        sea_u = geo.union_all(sea_geoms)
        wat_u = geo.union_all(water_geoms)
        res = [r for r in [self.coordinate_resolution["value"]] + [m["xy_resolution_m"] for m in src_meta.values()] if r]
        resolution = max(res)
        perim = (domain.Boundary().Length() + geo.poly(sea_u.Intersection(domain)).Boundary().Length()
                 + geo.poly(wat_u.Intersection(domain)).Boundary().Length())
        budget = AreaErrorBudget(coordinate_resolution_m=resolution, perimeter_total_m=perim, area_total_m2=geo.area(domain),
                                 linearization_error_m2=lin_err)
        part = geo.partition_domain(domain, sea_geoms, water_geoms, budget)
        self.partition = part
        sea_total = sea_u.GetArea()
        sea_in_domain = part["areas_m2"]["sea"] + part["areas_m2"]["unresolved"]
        water_total = wat_u.GetArea()
        water_outside = wat_u.Difference(domain).GetArea()
        self.ev["domain_partition"] = {
            "domain_basis": dom_cfg["domain_basis"], "calculation_crs": self.admin_crs_id,
            "sources": src_meta, **{k: v for k, v in part.items() if k != "_geoms"},
            "sea_source_total_area_m2": sea_total, "sea_source_area_inside_admin_domain_m2": sea_in_domain,
            "inland_water_source_total_area_m2": water_total, "inland_water_outside_domain_m2": water_outside,
            "sea_fraction_inside_admin_domain": (sea_in_domain / sea_total) if sea_total else None,
            "inland_water_fraction_outside_admin_domain": (water_outside / water_total) if water_total else None,
            "interpretation": [f"administrative domain: {dom_cfg['domain_basis']}",
                               (f"{100 * sea_in_domain / sea_total:.4f}% of mapped sea area lies inside the administrative domain "
                                "(administrative polygons essentially exclude the sea)") if sea_total else "no sea source",
                               (f"{100 * water_outside / water_total:.2f}% of mapped inland water lies OUTSIDE the administrative "
                                "domain: these water bodies are excluded from the administrative polygons and appear as "
                                "'outside_domain' (never as land) in cell fractions; whether the analysis domain should include "
                                "enclosed water is an owner decision") if water_total else "no inland water source",
                               "land_provisional is NOT verified land: inland-water inventory completeness is unverified "
                               "(rivers/streams and small water bodies may be absent)",
                               "a complete partition is not proof of thematic accuracy"],
            "inland_water_relationship": self._water_relationship(domain, water_feats, dom_cfg.get("name_field")),
            "domain_separation": {
                "administrative_domain": "official district union (reporting denominator); original geometries unchanged",
                "physical_surface_classification": "land_provisional | sea_mapped | inland_water_mapped | unresolved | "
                                                   "outside_domain_unclassified (outside_domain is NOT water, NOT land)",
                "method_specific_analysis_domain": "defined by each consuming checkpoint (e.g. SUHI reference, park rings); "
                                                   "not fixed in CP00; no buffer",
                "sensor_observation_support": "per sensor/scene valid-observation footprint (CP01+); not a CP00 output"},
            "denominator_contract": {
                "administrative_area_m2": "area of the administrative unit (district/neighborhood polygon) — reporting",
                "land_provisional_area_m2": "administrative area minus mapped sea/inland water/unresolved — provisional",
                "valid_observation_area_m2": "per-result valid-observation overlap (method-specific; never imputed)",
                "unknown_coverage_area_m2": "area with no valid observation or unresolved class — reported, never counted as 0 or land"},
            "independent_surface_evidence": "no water-body mask or independent land/water classification is published in DATA "
                                            "(HD08 WBM not a component) — DATA request recorded",
            "coastal_mixed_cells": "fractional land/sea/inland-water/outside-domain support implemented (geometry.cell_fractions); "
                                   "city-wide fractional rasters are produced by consuming checkpoints, not CP00; "
                                   "land fraction never removes physical thermal mixing",
        }
        self.checks.add("T00.3", "Spatial domain conservation (actual Istanbul)",
                        "|A(domain) − Σ categories| ≤ tolerance and pairwise category overlap ≤ tolerance; unresolved visible",
                        {"domain_m2": part["domain_area_m2"], "areas_m2": part["areas_m2"], "residual_m2": part["residual_m2"],
                         "max_pairwise_overlap_m2": part["max_pairwise_overlap_m2"], "tolerance_m2": budget.tolerance_m2},
                        part["conserved"], "evidence/domain_partition.json",
                        "land category is provisional (not verified); partition completeness ≠ thematic accuracy")
        wr = self.ev["domain_partition"]["inland_water_relationship"]
        uq, dup = wr["unique_union_totals_m2"], wr["duplicate_overlap_m2"]
        dom_water = part["areas_m2"]["inland_water"] + part["areas_m2"]["unresolved"]
        d_checks = {"unique_categories_residual_m2": uq["residual"],
                    "unique_area_minus_domain_water_source_m2": uq["area"] - water_total,
                    "unique_inside_minus_partition_water_m2": uq["inside_domain"] - dom_water,
                    "gross_minus_unique_minus_pairwise_overlap_m2": dup["area"] - wr["pairwise_overlap_sum_m2"]}
        self.checks.add("DOM-02", "Inland-water area decomposition (gross vs unique union)",
                        "unique categories partition the union; union = partition water source; inside-domain unique water = "
                        "partition inland_water + unresolved; gross − unique = Σ pairwise duplicate overlap (all within tolerance)",
                        {"gross_m2": wr["gross_polygon_totals_m2"], "unique_m2": uq, "duplicate_m2": dup,
                         "differences_m2": d_checks, "tolerance_m2": budget.tolerance_m2},
                        all(abs(v) <= budget.tolerance_m2 for v in d_checks.values()), "evidence/domain_partition.json",
                        "gross per-polygon totals double-count duplicated source polygons; use unique totals as denominators")
        self.checks.add("DOM-01", "Verified land area", "reported only with positive land evidence",
                        {"verified_land_area_m2": None, "land_provisional_m2": part["areas_m2"]["land_provisional"]},
                        True, "evidence/domain_partition.json", "no independent positive land/water evidence available through DATA")
        self._write_spatial_reference(part)

    @staticmethod
    def _water_relationship(domain: ogr.Geometry, feats: list, name_field: str | None) -> dict[str, Any]:
        """Her iç su poligonunun idari alanla ilişkisi: alan içi, birleşimin DELİKLERİ içinde (idari dışlama), dış sınırın
        ötesinde. Gerçek idari dışlama ile kapsam/işleme hatasını ayırmak için."""
        dom = ogr.ForceToMultiPolygon(domain.Clone())
        hull_parts, holes = [], []
        for i in range(dom.GetGeometryCount()):
            p = dom.GetGeometryRef(i)
            hull_parts.append(geo.polygon([(p.GetGeometryRef(0).GetX(k), p.GetGeometryRef(0).GetY(k))
                                           for k in range(p.GetGeometryRef(0).GetPointCount())]))
            for j in range(1, p.GetGeometryCount()):
                r = p.GetGeometryRef(j)
                holes.append(geo.polygon([(r.GetX(k), r.GetY(k)) for k in range(r.GetPointCount())]))
        hull = geo.union_all(hull_parts)
        hole_u = geo.union_all(holes) if holes else geo.empty()
        rows = []
        for f in feats:
            if f.geom is None or f.geom.IsEmpty():
                continue
            a = geo.area(f.geom)
            inside = geo.area(f.geom.Intersection(domain))
            in_holes = geo.area(f.geom.Intersection(hole_u)) if not hole_u.IsEmpty() else 0.0
            beyond = geo.area(f.geom.Difference(hull))
            rows.append({"fid": f.fid, "name": f.attrs.get(name_field) if name_field else None, "area_m2": a,
                         "inside_domain_m2": inside, "in_union_holes_m2": in_holes, "beyond_outer_boundary_m2": beyond,
                         "residual_m2": a - inside - in_holes - beyond})
        tot = math.fsum(r["area_m2"] for r in rows)
        for f in feats:
            f.analytical_id = f"water:{f.fid}"
        ov = geo.pairwise_overlaps([f for f in feats if f.geom is not None], 1.0)
        names = {f.fid: (f.attrs.get(name_field) if name_field else None) for f in feats}
        # Tekil (birleşim) ayrışımı: yinelenen poligon alanı bir kez sayılır. Kategoriler birleşimin bölüntüsüdür.
        wat_u = geo.union_all([f.geom for f in feats if f.geom is not None and not f.geom.IsEmpty()])
        u_area = geo.area(wat_u)
        u_inside = geo.area(wat_u.Intersection(domain))
        u_holes = geo.area(wat_u.Intersection(hole_u)) if not hole_u.IsEmpty() else 0.0
        u_beyond = geo.area(wat_u.Difference(hull))
        gross = {"area": tot, "inside_domain": math.fsum(r["inside_domain_m2"] for r in rows),
                 "in_union_holes": math.fsum(r["in_union_holes_m2"] for r in rows),
                 "beyond_outer_boundary": math.fsum(r["beyond_outer_boundary_m2"] for r in rows)}
        unique = {"area": u_area, "inside_domain": u_inside, "in_union_holes": u_holes, "beyond_outer_boundary": u_beyond,
                  "residual": u_area - u_inside - u_holes - u_beyond}
        dup = {k: gross[k] - unique[k] for k in ("area", "inside_domain", "in_union_holes", "beyond_outer_boundary")}
        return {"water_bodies": sorted(rows, key=lambda r: -r["area_m2"]),
                "overlapping_water_polygons": [{"fid_a": o["fid_a"], "fid_b": o["fid_b"], "name_a": names.get(o["fid_a"]),
                                                "name_b": names.get(o["fid_b"]), "overlap_m2": o["area_m2"]} for o in ov],
                "gross_polygon_totals_m2": gross,
                "unique_union_totals_m2": unique,
                "duplicate_overlap_m2": dup,
                "pairwise_overlap_sum_m2": math.fsum(o["area_m2"] for o in ov),
                "decomposition_note": ("gross = Σ per-polygon areas (duplicated polygons counted more than once); "
                                       "unique = union of all water polygons (each m² once); duplicate = gross − unique "
                                       "per category. Only the unique categories partition the mapped water area: "
                                       "unique.area = inside_domain + in_union_holes + beyond_outer_boundary (+ residual ~0). "
                                       "The domain partition uses the unique union."),
                "union_holes": len(holes), "union_hole_area_m2": geo.area(hole_u) if holes else 0.0,
                "union_hole_area_not_mapped_as_water_m2": (geo.area(hole_u) - u_holes) if holes else 0.0,
                "rule": "per polygon: area = inside_domain + in_union_holes + beyond_outer_boundary (+ residual ~0): holes "
                        "are administrative exclusions; beyond_outer_boundary means the official boundary follows the shore"}

    @staticmethod
    def _layer_resolution(path: str, layer: str) -> float | None:
        ds, lyr = geo.open_layer(path, layer)
        try:
            gfd = lyr.GetLayerDefn().GetGeomFieldDefn(0)
            prec = gfd.GetCoordinatePrecision() if hasattr(gfd, "GetCoordinatePrecision") else None
            r = prec.GetXYResolution() if prec is not None else None
            return r if r and r > 0 else None
        finally:
            ds = None

    def _write_spatial_reference(self, part: dict[str, Any]) -> None:
        srs = self.admin_srs.Clone()
        ncfg = self.city["admin"]["neighborhoods"]
        dcfg = self.city["admin"]["districts"]
        n_rows = [{"analytical_id": f.analytical_id, "unit_type": f.unit_type, "source_fid": f.fid,
                   "source_id": None if f.attrs[ncfg["id_field"]] is None else str(f.attrs[ncfg["id_field"]]),
                   "stable_source_id": f.attrs[ncfg["stable_id_field"]], "name": f.attrs[ncfg["name_field"]],
                   "parent_source_id": None if f.attrs[ncfg["parent_field"]] is None else str(f.attrs[ncfg["parent_field"]]),
                   "boundary_version": self.boundary_version[ncfg["dataset_id"]], "repaired": f.repaired,
                   "geometry": f.geom} for f in self.admin["neighborhoods"]]
        d_rows = [{"analytical_id": f.analytical_id, "unit_type": f.unit_type, "source_fid": f.fid,
                   "source_id": str(f.attrs[dcfg["id_field"]]), "stable_source_id": f.attrs[dcfg["stable_id_field"]],
                   "name": f.attrs[dcfg["name_field"]], "boundary_version": self.boundary_version[dcfg["dataset_id"]],
                   "repaired": f.repaired, "geometry": f.geom} for f in self.admin["districts"]]
        ov = [{"kind": "neighborhood_overlap", "id_a": o["id_a"], "id_b": o["id_b"], "area_m2": o["area_m2"], "geometry": o["_geom"]}
              for o in self.admin["overlaps_n"]] + \
             [{"kind": "district_overlap", "id_a": o["id_a"], "id_b": o["id_b"], "area_m2": o["area_m2"], "geometry": o["_geom"]}
              for o in self.admin["overlaps_d"]]
        outp = [{"analytical_id": o["analytical_id"], "outside_area_m2": o["outside_area_m2"], "geometry": o["_geom"]}
                for o in self.admin["parent"]["outside_parent"]]
        g = part["_geoms"]
        layers = {
            "admin_districts": (d_rows, srs), "admin_neighborhoods": (n_rows, srs),
            "admin_union_domain": ([{"category": "administrative_domain", "geometry": self.admin["d_union"]}], srs),
            "admin_overlaps": (ov, srs), "admin_outside_parent": (outp, srs),
            **{f"domain_{k}": ([{"category": k, "verified": False if k == "land_provisional" else None,
                                 "area_m2": geom.GetArea(), "geometry": geom}], srs) for k, geom in g.items()},
        }
        geo.write_gpkg(self.work / "spatial_reference.gpkg", layers)

    # ------------------------------------------------------------------------------------------------------------
    # D — gridler
    def stage_grids(self) -> None:
        gts = [i["geotransform"] for i in self.landsat_items if i.get("geotransform")]
        if not gts:
            raise CP00Error("landsat_lattice_unavailable")
        offs = {((gt[0] % gt[1]), (gt[3] % abs(gt[5])), gt[1], gt[5], gt[2], gt[4]) for gt in gts}
        lattice_ok = len(offs) == 1
        ax, ay, cw, ch, r1, r2 = next(iter(offs))
        self.checks.add("GRD-01", "Common Landsat ST_B10 pixel lattice across all scenes", "single (offset, cell, rotation) tuple",
                        {"distinct": [list(o) for o in sorted(offs)], "scenes": len(gts)}, lattice_ok and r1 == 0 and r2 == 0,
                        "grid_registry.json")
        # alan sınırını grid CRS'ine (ballpark AÇIKÇA izinli, kaydedilir) yoğunlaştırarak taşı
        dom = ogr.ForceToMultiPolygon(self.admin["d_union"].Clone())  # tek parça şehir: Polygon → MultiPolygon
        dom.Segmentize(500.0)
        ring_pts = []
        for i in range(dom.GetGeometryCount()):
            poly = dom.GetGeometryRef(i)
            ext = poly.GetGeometryRef(0)
            ring_pts.extend((ext.GetX(k), ext.GetY(k)) for k in range(ext.GetPointCount()))
        reg = GridRegistry()
        self.grids = {}
        extents: dict[str, tuple] = {}
        for gcfg in self.city["grids"]["proposed"]:
            try:
                gsrs = crsmod.parse(gcfg["crs"])
            except crsmod.CRSError as exc:
                raise CP00Error("unsupported_grid_crs", gcfg["crs"]) from exc
            if gcfg["crs"] not in extents:
                xy = crsmod.Transformer(self.admin_srs, gsrs, allow_ballpark=True).forward(ring_pts)
                extents[gcfg["crs"]] = (min(p[0] for p in xy), min(p[1] for p in xy), max(p[0] for p in xy), max(p[1] for p in xy))
            extent = extents[gcfg["crs"]]
            w2, cid = crsmod.wkt2(gsrs), crsmod.crs_id(gsrs)
            sup = gcfg["support"]
            g = grid_from_extent(alias=gcfg["alias"], city_id=self.city["city_id"], role=gcfg["role"], crs_ref=cid, crs_wkt2=w2,
                                 extent=extent, cell=gcfg["cell"], anchor_x=ax, anchor_y=ay,
                                 spatial_support=native_support_note(distributed_spacing_m=sup["distributed_spacing_m"],
                                                                     physical_support_m=sup["physical_support_m"],
                                                                     sensor=sup["sensor"], evidence=sup["evidence"]),
                                 approval_status=gcfg["status"],
                                 notes=("extent = outward-snapped bbox of administrative domain transformed with an explicitly "
                                        "allowed BALLPARK operation (datum shift unknown, assumed sub-pixel; owner decision)",
                                        "no buffer added; reference domains belong to consuming checkpoints"))
            reg.register(g)
            self.grids[gcfg["alias"]] = g
        alignment = {}
        for fine_a, coarse_a, want_nested in self.city["grids"].get("nesting_checks", []):
            fine, coarse = self.grids[fine_a], self.grids[coarse_a]
            al = lattice_aligned(fine, coarse)
            row = {"expected_nested": want_nested, **al}
            if not al["nested"] and fine.crs_ref == coarse.crs_ref:
                ov = cell_overlap_areas(fine, coarse, 2, 2)
                row["overlaps_of_fine_cell_(2,2)"] = ov
                row["overlap_area_sum_m2"] = sum(a for *_, a in ov)
                row["overlap_conserves_cell_area"] = abs(row["overlap_area_sum_m2"] - fine.cell_width * abs(fine.cell_height)) < 1e-6
            alignment[f"{fine_a}|{coarse_a}"] = row
        self.checks.add("GRD-02", "Grid nesting / non-nesting as configured; non-nested overlaps use real area",
                        "nested where expected; non-nested overlaps sum to the fine-cell area",
                        alignment, all(r["nested"] == r["expected_nested"] and r.get("overlap_conserves_cell_area", True)
                                       for r in alignment.values()) if alignment else None, "grid_registry.json")
        g30 = self.grids[self.city["grids"]["primary"]]
        # GRD-05: birincil grid gözlenen kaynak kafesinin kendisi olmalı (hücre boyutu, CRS ve ofset), aksi halde "doğal"
        # değil yeniden örnekleme gerektiren bir griddir
        lat_epsg = {i.get("epsg") for i in self.landsat_items}
        lat_crs_ok = len(lat_epsg) == 1 and None not in lat_epsg and crsmod.equivalent(
            crsmod.parse(f"EPSG:{next(iter(lat_epsg))}"), crsmod.parse(next(c["crs"] for c in self.city["grids"]["proposed"] if c["alias"] == g30.alias)))
        on_lat = (abs(((g30.origin_x - ax) / cw) - round((g30.origin_x - ax) / cw)) < 1e-9
                  and abs(((g30.origin_y - ay) / abs(ch)) - round((g30.origin_y - ay) / abs(ch))) < 1e-9)
        prim = {"primary": g30.alias, "cell": [g30.cell_width, g30.cell_height], "lattice_cell": [cw, ch],
                "lattice_epsg": sorted(e for e in lat_epsg if e is not None), "crs_matches_lattice": lat_crs_ok,
                "origin_on_lattice": on_lat}
        self.checks.add("GRD-05", "Primary working grid equals the observed source lattice (cell size, CRS, offset)",
                        "cell == lattice cell; CRS equivalent; origin on lattice", prim,
                        g30.cell_width == cw and g30.cell_height == ch and lat_crs_ok and on_lat, "grid_registry.json")
        extent = extents[next(c["crs"] for c in self.city["grids"]["proposed"] if c["alias"] == g30.alias)]
        cid, w2 = g30.crs_ref, g30.crs_wkt2
        # T00.4 gerçek kayıt üzerinde: aynı ad, kaydırılmış orijin (farklı affine)
        bad = grid_from_extent(alias=g30.alias, city_id=g30.city_id, role=g30.role, crs_ref=cid, crs_wkt2=w2,
                               extent=extent, cell=g30.cell_width, anchor_x=ax + g30.cell_width / 2, anchor_y=ay,
                               approval_status="PROPOSED")
        try:
            reg.register(bad)
            rejected = False
        except GridError:
            rejected = True
        self.checks.add("T00.4", "Grid identity: same alias with a different affine transform is rejected",
                        "GridError(grid_alias_conflict)", {"rejected": rejected, "original": g30.grid_id, "conflicting": bad.grid_id},
                        rejected, "grid_registry.json")
        rebuilt = grid_from_extent(alias=g30.alias, city_id=g30.city_id, role=g30.role, crs_ref=cid, crs_wkt2=w2, extent=extent,
                                   cell=g30.cell_width, anchor_x=ax, anchor_y=ay, approval_status="PROPOSED")
        self.checks.add("GRD-04", "Independently reconstructed identical grid has identical id", "same grid_id",
                        {"a": g30.grid_id, "b": rebuilt.grid_id}, g30.grid_id == rebuilt.grid_id, "grid_registry.json")
        scene_ext = [(gt[0], gt[3] + h * gt[5], gt[0] + w * gt[1], gt[3]) for gt, w, h in
                     ((i["geotransform"], i["width"], i["height"]) for i in self.landsat_items if i.get("geotransform"))]
        inside = [e[0] <= extent[0] and e[1] <= extent[1] and e[2] >= extent[2] and e[3] >= extent[3] for e in scene_ext]
        self.grid_registry = {
            "schema": "thermalis.analysis.heat.grid-registry/1", "city_id": self.city["city_id"],
            "lattice_evidence": {"source": self.city["grids"]["lattice_source"], "scenes": len(gts),
                                 "anchor_x": ax, "anchor_y": ay, "cell": cw, "unique": lattice_ok},
            "domain_extent_by_crs": {k: list(v) for k, v in extents.items()},
            "domain_extent_transformation": "explicitly allowed operation incl. ballpark; see evidence/crs_operations.json",
            "domain_inside_scene_extent": {"scenes": len(inside), "fully_inside": sum(inside)},
            "grids": reg.records(),
            "alignment": alignment,
            "lattice_source_vs_grid_crs": self.ev["crs_operations"].get("lattice_source_vs_grid_crs"),
            "geolocation_context": {"landsat_geometric_rmse_m": self.ev["crs_operations"].get("landsat_geometric_rmse_m"),
                                    "admin_to_grid_operation_accuracy": self.ev["crs_operations"]["transformation_accuracy"]},
            "extent_status": "PROVISIONAL (derived via ballpark operation; lattice itself is native)" if self.cross_crs_unresolved
                             else "derived via documented operation",
            "cross_crs_affected_result_families": sorted(n for n, d in self.graph.nodes.items() if d.get("cross_crs")),
            "native_lattice_result_families": sorted(n for n, d in self.graph.nodes.items()
                                                     if not d.get("cross_crs") and n.split(".")[0] in ("CP01", "CP02", "CP03")),
            "method_specific_suitability": "300 m and 120 m roles are candidates; suitability is decided by the consuming "
                                           "checkpoint calibration (not frozen in CP00)",
            "native_references": self.city["grids"]["native_references"],
            "policies": {
                "resampling_aggregation": {
                    "categorical": "nearest neighbour or exact area fraction",
                    "continuous_aggregation": "valid-area-weighted mean where scientifically appropriate (no universal interpolator)",
                    "population_counts": "mass-conserving redistribution",
                    "area_length": "real geometric intersection",
                    "nodata": "excluded or separately represented per method; never 0",
                    "quality_masks": "validity semantics preserved (masked values never become valid through resampling)",
                    "uncertainty": "propagated according to the statistical meaning of the source variable; not averaged as a plain scalar"},
                "independence": "distributed cells are not independent observations; effective sample size defined in consuming checkpoints",
                "freeze": "grid origin frozen after owner acceptance (methodology CP00)"},
        }

    # ------------------------------------------------------------------------------------------------------------
    # E — hazırlık ve bağımlılık
    def stage_readiness(self) -> None:
        avail = {sid: c.get("available_for_development", False) for sid, c in self.source_classes.items()}
        state = self.graph.evaluate({sid: c["state"] for sid, c in self.source_classes.items()})
        self.node_state = state
        # Sahip kararlarından türetilen kabul kapıları (result_record tarafından ZORLANIR)
        self.owner_decisions = gatemod.load_owner_decisions(self.city["city_id"])
        self.gates = gatemod.gates(self.graph, self.owner_decisions, cross_crs_unresolved=self.cross_crs_unresolved)
        cp00_approval = self.owner_decisions.get("cp00_acceptance", {}).get("approval_status", "PENDING_OWNER_REVIEW")
        rows = []
        for nid in self.graph.order:
            node = self.graph.nodes[nid]
            st = state[nid]
            inputs = self.graph.inputs_of(nid) or [None]
            for e in inputs:
                if e is None:
                    ref, kind, alt, req_state = "", "", "", ""
                else:
                    ref, kind, alt = e.ref, e.kind, e.alt_group or ""
                    typ, rid = ref.split(":", 1)
                    if typ == "source":
                        c = self.source_classes.get(rid, {})
                        req_state = c.get("classification", "NOT_CONFIGURED_FOR_CITY")
                    else:
                        req_state = "UPSTREAM_" + ("BLOCKED" if state[rid]["development"] == "BLOCKED" else "NOT_RUN")
                readiness = self._requirement_readiness(nid, e, req_state)
                rows.append({
                    "city_id": self.city["city_id"], "analysis_id": ANALYSIS_ID, "checkpoint_id": node["cp"],
                    "result_family": nid, "title": node["title"], "input_ref": ref, "requirement": kind,
                    "alternative_group": alt, "input_state": req_state, "requirement_readiness": readiness,
                    "resolved_datasets": ";".join(self._dataset_ids_for(ref.split(":", 1)[1])) if ref.startswith("source:") and self.city["sources"].get(ref.split(":", 1)[1]) else "",
                    "pinned_versions": ";".join(sorted({f"{p.dataset_version}" for d, p in self.pins.items()
                                                        if ref.startswith("source:") and d in self._dataset_ids_for(ref.split(':', 1)[1])}))
                    if ref.startswith("source:") and self.city["sources"].get(ref.split(":", 1)[1]) else "",
                    "limitations": " | ".join(self.source_classes.get(ref.split(":", 1)[1], {}).get("limitations", []))
                    if ref.startswith("source:") else "",
                    "source_published": self._src_flag(ref, "source_published"),
                    "source_readable": self._src_flag(ref, "source_readable"),
                    "metadata_verified": self._src_flag(ref, "metadata_verified"),
                    "method_development": st["method_development"],
                    "mandatory_input_readiness": st["mandatory_input_readiness"],
                    "upstream_result_readiness": st["upstream_result_readiness"],
                    "independent_validation_readiness": st["independent_validation_readiness"],
                    "cross_crs_operation": ("UNRESOLVED_BALLPARK_ONLY" if self.cross_crs_unresolved else "DEFENSIBLE")
                    if st["cross_crs"] else "NOT_REQUIRED",
                    "blocking_reasons": ";".join(st["blocking_reasons"]),
                    "development_readiness": st["development"],
                    "scientific_output_acceptance": cp00_approval if node["cp"] == "CP00" else st["output_status"],
                    "acceptance_ceiling": self.gates[nid]["ceiling"],
                    "owner_approval_allowed": str(self.gates[nid]["approval_allowed"]).lower(),
                    "acceptance_constraints": ";".join(f"{c['decision']}:{c['gate']}" for c in self.gates[nid]["constraints"]),
                    "output_status": "PASS_WITH_LIMITATIONS" if node["cp"] == "CP00" and st["development"] != "BLOCKED" else st["output_status"],
                    "node_blockers": ";".join(st["blockers"]), "missing_optional": ";".join(st["missing_optional_or_alternative"]),
                    "missing_validation": ";".join(st["missing_validation"]),
                    "required_action": self._action(req_state, kind, readiness),
                })
        self.readiness_rows = rows
        # T00.5 — gerçek kaynak durumuyla bağımlılık yalıtımı (evaluate'ten bağımsız kapanış ile)
        missing = [f"source:{s}" for s, ok in avail.items() if not ok]
        closure = self.graph.affected(missing)
        reach = closure["definite"] | closure["potential"]
        blocked = {n for n, s in state.items() if s["development"] == "BLOCKED"}
        outside_blocked = sorted(blocked - reach)
        unblocked_without_missing = all(state[n]["development"] != "BLOCKED" for n in set(self.graph.nodes) - reach)
        self.checks.add("T00.5", "Dependency isolation with actual source availability",
                        "every BLOCKED node lies downstream of an unavailable source; nodes outside that closure are not blocked",
                        {"unavailable_sources": sorted(s.split(":", 1)[1] for s in missing), "blocked_nodes": sorted(blocked),
                         "blocked_outside_closure": outside_blocked,
                         "not_blocked_examples": {n: state[n]["development"] for n in ("CP01.scene_lst", "CP02.landsat_spectral",
                                                                                         "CP12.A_buildings", "CP17.B_score") if n in state}},
                        not outside_blocked and unblocked_without_missing, "data_readiness.csv")
        self.dependency_evidence = {
            "schema": "thermalis.analysis.heat.dependency-graph/1", "nodes": len(self.graph.nodes), "edges": len(self.graph.edges),
            "acyclic": True, "topological_order": self.graph.order, "node_state": state,
            "change_impact": {k: {kk: sorted(vv) for kk, vv in self.graph.affected_by_change_kind(k).items()}
                              for k in self.meth["change_kinds"]},
        }

    def _src_flag(self, ref: str, key: str) -> str:
        if not ref.startswith("source:"):
            return ""
        return str(bool(self.source_classes.get(ref.split(":", 1)[1], {}).get(key, False))).lower()

    @staticmethod
    def _requirement_readiness(nid: str, e: Any, state: str) -> str:
        if e is None:
            return "READY_FOR_METHOD_DEVELOPMENT"
        if e.kind == "conditional" and e.alt_group:
            return "CONDITION_UNVERIFIED"  # koşullu alternatif: koşul doğrulanmadan grubu karşılamaz
        if state == "CONFIRMED_PUBLISHED":
            return "REQUIRES_QA"  # erişilebilir; yönteme özgü Q1 hâlâ gerekli (veri ≠ uygunluk)
        if state == "PRESENT_UNSUPPORTED_READER":
            return "BLOCKED_READER_UNSUPPORTED"
        if state == "PRESENT_SEMANTICS_UNVERIFIED":
            return "REQUIRES_VALIDATION"
        if state.startswith("UPSTREAM_"):
            return "REQUIRES_DERIVATION" if state.endswith("NOT_RUN") else "BLOCKED_UPSTREAM"
        if state in ("MISSING_FROM_AUTHORITATIVE_INVENTORY", "PARTIALLY_MISSING", "NOT_CONFIGURED_FOR_CITY"):
            return "BLOCKED_MISSING_DATA" if e.kind in ("mandatory",) and not e.alt_group else "MISSING_NON_BLOCKING"
        if state == "PRESENT_INACCESSIBLE":
            return "BLOCKED_ACCESS"
        return "UNKNOWN"

    @staticmethod
    def _action(state: str, kind: str, readiness: str) -> str:
        return {
            "REQUIRES_QA": "method-specific Q1 input QA in the consuming checkpoint",
            "BLOCKED_READER_UNSUPPORTED": "DATA: structured reader for this source product family (or a method-side reader in its checkpoint)",
            "REQUIRES_VALIDATION": "obtain semantic/field validation evidence (owner/data provider)",
            "REQUIRES_DERIVATION": "produce and accept upstream checkpoint result",
            "BLOCKED_UPSTREAM": "resolve upstream blocker",
            "BLOCKED_MISSING_DATA": "DATA ingestion/publication decision by owner (no automatic ingestion)",
            "MISSING_NON_BLOCKING": "optional/alternative input; result proceeds with documented reduced content",
            "CONDITION_UNVERIFIED": "alternative usable only after its condition (use/date) is validated",
            "BLOCKED_ACCESS": "authorization/access resolution",
        }.get(readiness, "")

    # ------------------------------------------------------------------------------------------------------------
    # F — CP00 sonuç kimlikleri
    def stage_results(self) -> None:
        admin_pins = tuple(self.pins[d] for d in self.city["sources"]["admin_boundaries"]["datasets"])
        water_pins = tuple(self.pins[d] for d in self.city["domain"]["sea"] + self.city["domain"]["inland_water"])
        common = dict(analysis_id=ANALYSIS_ID, checkpoint_id="CP00", city_id=self.city["city_id"], code=self.code, environment=self.env)
        pol = self.city["policies"]
        crs_sources = sorted({u for r in self.crs_registry["crs"] for u in r["used_by"] if u in self.pins})
        lattice_ds = self.city["crs"]["landsat_dataset"]
        grid_sources = sorted({lattice_ds} & set(self.pins)) + [d for d in self.city["sources"]["admin_boundaries"]["datasets"]]
        crs_spec = ResultSpec(subtask_id="crs_registry", metric_id="crs_registry", quantity="coordinate reference definitions",
                              unit=None, spatial_support="not_applicable", evidence_kind="derived",
                              inputs=tuple(self.pins[d] for d in crs_sources),
                              method={"name": "crs_registry", "version": 1, "equivalence": "PROJ CRITERION=EQUIVALENT"},
                              parameters={"crs_wkt_sha256": sorted(r["original_wkt_sha256"] for r in self.crs_registry["crs"])},
                              crs_ref=self.admin_crs_id, **common)
        grid_spec = ResultSpec(subtask_id="grids", metric_id="grid_registry", quantity="grid definitions", unit="m",
                               spatial_support="grid_definition", evidence_kind="derived",
                               inputs=tuple(self.pins[d] for d in dict.fromkeys(grid_sources)),
                               upstream_result_ids=(crs_spec.result_id(),),
                               method={"name": "lattice_snap", "version": 1},
                               parameters={"grids": [g.spatial_definition() for g in self.grids.values()]},
                               grid_ref=",".join(sorted(g.grid_id for g in self.grids.values())), crs_ref=self.grids[self.city["grids"]["primary"]].crs_ref, **common)
        admin_spec = ResultSpec(subtask_id="admin_units", metric_id="admin_units", quantity="administrative analytical units",
                                unit="m2", spatial_support="polygon", evidence_kind="observation", inputs=admin_pins,
                                method={"name": "admin_identity_qa", "version": 1, "repair": "GEOS MakeValid on working copy only"},
                                parameters={"overlap_min_area_m2": pol["admin_overlap_min_area_m2"]["value"],
                                            "repair_max_relative_area_change": pol["repair_max_relative_area_change"]["value"],
                                            "id_config": self.city["admin"]},
                                crs_ref=self.admin_crs_id, boundary_version=",".join(sorted(self.boundary_version.values())), **common)
        dom_spec = ResultSpec(subtask_id="domain", metric_id="domain_partition", quantity="land/sea/inland-water partition",
                              unit="m2", spatial_support="polygon", evidence_kind="derived", inputs=admin_pins + water_pins,
                              method={"name": "union_partition", "version": 1, "land_semantics": "provisional"},
                              parameters={"domain": self.city["domain"]}, crs_ref=self.admin_crs_id,
                              boundary_version=",".join(sorted(self.boundary_version.values())), **common)
        self.specs = {"CP00.crs_registry": crs_spec, "CP00.grids": grid_spec, "CP00.admin_units": admin_spec, "CP00.domain": dom_spec}
        generic = {"CP00.crs_registry": ["no independent geodetic control points"],
                   "CP00.grids": ["all grids PROPOSED/CONDITIONAL; origin not frozen until owner acceptance"],
                   "CP00.admin_units": ["current boundaries are not historical boundaries"],
                   "CP00.domain": ["land category is provisional (not verified land)", "inland water inventory completeness unverified"]}
        city_lim = self.city.get("result_limitations", {})
        lim = {k: v + list(city_lim.get(k, [])) for k, v in generic.items()}
        if self.crs_registry.get("admin_equivalent_to_raster_crs") is False and self.ev["crs_operations"]["to_raster_working_crs"].get("only_ballpark"):
            lim["CP00.crs_registry"].append(f"admin CRS → {self.city['crs']['raster_working_crs']}: only a ballpark operation (unknown accuracy)")
            lim["CP00.grids"].append("grid extents derived through a ballpark datum operation")
        self.result_limitations = lim  # kayıtlar kontroller değerlendirildikten SONRA üretilir (stage_acceptance)

    def _result_records(self, implementation_failed: bool) -> list[dict[str, Any]]:
        status = "FAILED_QA" if implementation_failed else "PASS_WITH_LIMITATIONS"
        approval = ("PENDING_OWNER_REVIEW" if implementation_failed else
                    self.owner_decisions.get("cp00_acceptance", {}).get("approval_status", "PENDING_OWNER_REVIEW"))
        out = []
        for k, spec in self.specs.items():
            rec = result_record(spec, run_id=self.run_id, status=status, approval=approval,
                                limitations=self.result_limitations[k],
                                license_note="source access classes apply; RESTRICTED sources: redistribution not permitted",
                                authorization="local component token; outputs local only", gate=self.gates[k])
            rec["derived_access"] = derived_access({p.dataset_id: (self.desc.get(p.dataset_id, {}).get("access") or {}).get("classification")
                                                    for p in spec.inputs})
            out.append(rec)
        return out

    # ------------------------------------------------------------------------------------------------------------
    def stage_acceptance(self, started: str) -> dict[str, Any]:
        w = self.work
        ev = w / "evidence"
        _write_json(ev / "catalog_reconciliation.json", {**self.ev["catalog_snapshot"], "source_classification": self.source_classes})
        _write_json(ev / "crs_registry.json", self.crs_registry)
        _write_json(ev / "crs_operations.json", self.ev["crs_operations"])
        _write_json(ev / "admin_geometry_qa.json", self.ev["admin_geometry_qa"])
        _write_json(ev / "domain_partition.json", self.ev["domain_partition"])
        _write_json(ev / "dependency_graph.json", self.dependency_evidence)
        _write_json(w / "input_registry.json", self.input_registry)
        _write_json(w / "grid_registry.json", self.grid_registry)
        buf = io.StringIO()
        wr = csv.DictWriter(buf, fieldnames=list(self.readiness_rows[0]), lineterminator="\n")
        wr.writeheader()
        wr.writerows(self.readiness_rows)
        (w / "data_readiness.csv").write_text(buf.getvalue(), encoding="utf-8", newline="")
        _write_json(w / "project_config.json", {
            "schema": "thermalis.analysis.heat.project-config/1", "analysis": self.inventory["analysis"],
            "city": {"city_id": self.city["city_id"]}, "methodology": self.meth["methodology"],
            "temporal_references": self.city["temporal_references"], "policies": self.city["policies"],
            "parameter_status_legend": self.city["parameter_status_legend"],
            "working_crs_recommendation": {
                "status": "PROPOSED (owner decision)",
                "vector_area_length": {"crs_ref": self.admin_crs_id,
                                       "rationale": "native CRS of the administrative and co-registered vector sources "
                                                    "(no datum transformation needed); distortion: evidence/crs_registry.json"},
                "raster_working_grid": {"crs": self.city["crs"]["raster_working_crs"],
                                        "rationale": "native lattice of the primary thermal source; avoids resampling observations",
                                        "vector_to_raster_operation_only_ballpark": self.ev["crs_operations"]["to_raster_working_crs"].get("only_ballpark")},
                "single_storage_crs": False},
            "outputs_language_independent": True, "presentation_languages": ["tr", "en"],
            "cloud_publication": "NOT_EXECUTED (requires explicit owner approval)",
            "local_working_area": "data root / analysis_lab / HEAT / <city> / CP00 / runs",
        })
        # TR/EN kimlik bağımsızlığı (gerçek spesifikasyon üzerinde)
        spec = self.specs["CP00.admin_units"]
        try:
            ResultSpec(**{**spec.__dict__, "method": {**spec.method, "language": "tr"}})
            lang_rejected = False
        except ValueError:
            lang_rejected = True
        self.checks.add("REP-01", "Display language cannot enter computation identity", "ValueError(volatile_field_in_identity)",
                        lang_rejected, lang_rejected, "evidence/results.json")
        fps = {k: s.computation_fingerprint() for k, s in self.specs.items()}
        fps2 = {k: ResultSpec(**s.__dict__).computation_fingerprint() for k, s in self.specs.items()}
        self.checks.add("REP-02", "Deterministic computation identity (re-derived)", "identical", fps == fps2, fps == fps2, "evidence/results.json")
        self._gate_enforcement_check()
        rows = self.checks.rows
        failed = [r for r in rows if r["result"] == "FAIL" and r["kind"] == "implementation"]
        data_findings = [r for r in rows if r["result"] == "FAIL" and r["kind"] == "data_reconciliation"]
        _write_json(ev / "data_handoff.json", self._data_handoff())
        # Sonuç kayıtlarının bilimsel statüsü kontrol sonuçlarından türetilir (uygulama hatası → FAILED_QA)
        self.result_records = self._result_records(implementation_failed=bool(failed))
        _write_json(ev / "results.json", {"schema": "thermalis.analysis.heat.result-records/1", "records": self.result_records})
        acceptance = {
            "schema": "thermalis.analysis.heat.acceptance/1", "checkpoint": "CP00", "city_id": self.city["city_id"],
            "run_id": self.run_id, "started_at": started, "finished_at": _now(),
            "computation_fingerprints": fps, "result_ids": {k: s.result_id() for k, s in self.specs.items()},
            "code": self.code, "environment": self.env, "git": git_provenance(),
            "stage_timings_s": self.timings,
            "checks": rows,
            "summary": {"total": len(rows), "pass": sum(r["result"] == "PASS" for r in rows),
                        "fail": sum(r["result"] == "FAIL" for r in rows), "skipped": sum(r["result"] == "SKIPPED" for r in rows),
                        "implementation_fail": len(failed), "data_reconciliation_fail": len(data_findings)},
            "data_findings_requiring_owner_review": [{"test_id": r["test_id"], "description": r["description"],
                                                      "actual": r["actual"]} for r in data_findings],
            "quality_gates": {
                "Q1_input": "PASS_WITH_LIMITATIONS" if not failed else "FAILED_QA",
                "Q2_algorithm": "see synthetic test suite (tests/test_heat_cp00_*.py) + REP/GRD checks",
                "Q3_configuration": ("INSUFFICIENT_EVIDENCE: datum transformation accuracy unknown (geodetic evidence) and "
                                     "physical land classification provisional; enforced via acceptance_gates"),
                "Q4_actual_data": "PASS_WITH_LIMITATIONS" if not failed else "FAILED_QA"},
            "implementation_acceptance": "TECHNICAL_PASS" if not failed else "TECHNICAL_FAIL",
            "scientific_owner_approval": (self.owner_decisions.get("cp00_acceptance", {}).get("approval_status", "PENDING_OWNER_REVIEW")
                                          if not failed else "PENDING_OWNER_REVIEW"),
            "owner_decisions": self._owner_decision_summary(),
            "acceptance_gates": self._gate_summary(),
            "permanent_cloud_publication": "NOT_EXECUTED",
            "pending_owner_decisions": list(self.city.get("pending_owner_decisions", [])) + [
                f"data finding {r['test_id']}: {r['description']}" for r in data_findings] + [
                "missing sources: " + ", ".join(sorted(s for s, c in self.source_classes.items()
                                                       if not c.get("available_for_development"))),
                "result identity / dependency contract (thermalis.analysis.heat.result/1)"],
        }
        _write_json(w / "acceptance.json", acceptance)
        return {"run_id": self.run_id, "computation_fingerprints": fps, "summary": acceptance["summary"],
                "implementation_acceptance": acceptance["implementation_acceptance"]}

    def _owner_decision_summary(self) -> dict[str, Any]:
        od = self.owner_decisions
        return {"schema": od.get("schema"), "decided_at": od.get("decided_at"), "basis": od.get("basis"),
                "record_sha256": fingerprint(od), "scope_note": od.get("scope_note"),
                "decisions": {k: v.get("status") for k, v in sorted(od.get("decisions", {}).items())},
                "cp00_acceptance": od.get("cp00_acceptance", {})}

    def _gate_summary(self) -> dict[str, Any]:
        by: dict[str, list[str]] = {}
        for n, g in self.gates.items():
            by.setdefault(g["ceiling"], []).append(n)
        return {"schema": gatemod.SCHEMA, "enforced_by": "contracts.result_record (gate required for CP01-CP23)",
                "families_by_ceiling": {k: sorted(v) for k, v in sorted(by.items())},
                "owner_approval_blocked": sorted(n for n, g in self.gates.items() if not g["approval_allowed"])}

    def _gate_enforcement_check(self) -> None:
        """GATE-01: kapı gerçekten zorlanıyor mu (gösterim değil). Engelli bir aile için PASS kaydı reddedilmeli."""
        blocked = sorted(n for n, g in self.gates.items() if g["ceiling"] == "INSUFFICIENT_EVIDENCE")
        limited = sorted(n for n, g in self.gates.items() if g["ceiling"] == "PASS_WITH_LIMITATIONS" and g["constraints"])
        probe = blocked[:1] + limited[:1]
        outcomes = {}
        for n in probe:
            spec = ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id=self.graph.nodes[n]["cp"], subtask_id=n.split(".", 1)[1],
                              metric_id="gate_probe", city_id=self.city["city_id"], quantity="probe", unit=None,
                              spatial_support="not_applicable", evidence_kind="derived")
            try:
                result_record(spec, run_id=self.run_id, status="PASS", gate=self.gates[n])
                outcomes[n] = "ACCEPTED"
            except gatemod.AcceptanceGateError as exc:
                outcomes[n] = str(exc).split(":", 1)[0]
        try:
            spec = ResultSpec(analysis_id=ANALYSIS_ID, checkpoint_id="CP01", subtask_id="probe", metric_id="gate_probe",
                              city_id=self.city["city_id"], quantity="probe", unit=None, spatial_support="not_applicable",
                              evidence_kind="derived")
            result_record(spec, run_id=self.run_id, status="PASS")
            outcomes["<no gate>"] = "ACCEPTED"
        except gatemod.AcceptanceGateError as exc:
            outcomes["<no gate>"] = str(exc).split(":", 1)[0]
        ok = all(v != "ACCEPTED" for v in outcomes.values())
        self.checks.add("GATE-01", "Owner-decision acceptance gates are enforced",
                        "PASS refused for gated families and for records without a gate",
                        {"probes": outcomes, "families_ceiling_insufficient_evidence": len(blocked),
                         "families_ceiling_pass_with_limitations": len(limited)},
                        ok, "acceptance.json#acceptance_gates")

    def _data_handoff(self) -> dict[str, Any]:
        """DATA iş akışına makine-okur devir (KISITLI yerel kanıt; DATA kayıtları değiştirilmez)."""
        state = self.node_state
        gaps = []
        for sid, c in self.source_classes.items():
            if c.get("state") == "available":
                continue
            aff = self.graph.affected([f"source:{sid}"])
            blocked = sorted(n for n in aff["definite"] | aff["potential"] if state[n]["development"] == "BLOCKED")
            gaps.append({"source_id": sid, "state": c.get("state"), "classification": c.get("classification"),
                         "request": {"missing": "acquire/publish source (owner decision; no automatic ingestion)",
                                     "unreadable": "structured reader for the published product family (data present)",
                                     "semantics_unverified": "semantic/field validation evidence",
                                     "inaccessible": "authorization"}.get(c.get("state"), ""),
                         "blocked_result_families": blocked, "blocked_count": len(blocked)})
        gaps.sort(key=lambda g: (-g["blocked_count"], g["source_id"]))
        crs_missing = [rc for rc in self.crs_registry.get("raster_header_checks", []) if rc.get("descriptor_crs") == "missing"]
        adm = self.ev["admin_geometry_qa"].get("adm04_investigation", {})
        return {"schema": "thermalis.analysis.heat.data-handoff/1", "run_id": self.run_id, "access": "RESTRICTED (contains source feature identities)",
                "source_gaps_prioritized": gaps,
                "descriptor_findings": [{"dataset_id": rc["dataset_id"], "finding": "descriptor CRS missing; GeoTIFF header CRS present",
                                         "header_crs": rc.get("header_crs_name")} for rc in crs_missing],
                "admin_outside_parent_not_in_register": [r for r in adm.get("findings", []) if not r["in_dqa_register"]],
                "inland_water_overlapping_polygons": (self.ev["domain_partition"].get("inland_water_relationship") or {}).get("overlapping_water_polygons", []),
                "geodetic_evidence_required": self.city["crs"].get("required_geodetic_evidence", []),
                "independent_surface_classification": "request a published water-body / land mask (e.g. Copernicus DEM WBM) as a DATA component",
                "note": "confirmed metadata discrepancies found outside the CP00 run (e.g. temporal continuity) are listed in "
                        "docs/analysis-lab/HEAT-CP00-DATA-HANDOFF.md"}

    def _manifest(self) -> None:
        files = []
        for p in sorted(self.work.rglob("*")):
            if p.is_file():
                files.append({"path": p.relative_to(self.work).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)})
        _write_json(self.work / "manifest.json", {"schema": "thermalis.analysis.heat.manifest/1", "run_id": self.run_id,
                                                   "files": files, "publication_id": None})


def default_out_root(city_id: str) -> Path:
    from ...settings import effective_data_root, load_settings

    return effective_data_root(load_settings()) / "analysis_lab" / "HEAT" / city_id / "CP00" / "runs"
