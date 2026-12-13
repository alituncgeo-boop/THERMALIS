"""CP02 — kabul edilmiş yürütmenin sahne rasterlerinden aylık ve yıllık (tam sezon) indeks ürünleri.

Sahip kararı CP02-FINALIZATION-01 (2026-12-13): çıktı sözleşmesi, ara adım olarak tanımlı aylık medyanları ve tek yıllık
tam sezon medyanlarını piksel başına destek, düşük destek bayrağı, köken ve rejim üst verisiyle KALICI üretir.

* Kaynak yalnız doğrulanmış kabul edilmiş yürütmedir: yürütme manifestinin SHA-256'sı çağıranın verdiği (kayıt
  girdisindeki) değere eşit olmalı; okunan her sahne rasteri ve kayıt dosyası manifestteki SHA ile doğrulanır. Kaynak
  arşiv yeniden okunmaz; yürütme klasörüne yazılmaz (kabul edilmiş dönem ürünleri korunur).
* Yöntem değişmez: aylık medyan ve tam sezon medyanı :mod:`spectral_composite` içindeki AYNI fonksiyonlarla hesaplanır
  (:func:`SC.month_medians`, :func:`SC.seasons`). Her karoda kabul edilmiş dönem rasterleri aynı önbellekten yeniden
  hesaplanır ve bit düzeyinde karşılaştırılır; tek fark → ret (girdi kümesinin kabul edilen küme olduğunun kanıtı).
* Düşük destek: kabul edilmiş dönem ürününün tanımı (``n_low_support_months``: tek geçerli gözlemli ay). Yeni eşik yok.
* Kısmi sezon yalnız destek kanıtıdır (yıllık destek katmanındaki bayrak); kısmi sezon değeri üretilmez.
* Her ürün kaydı makinece okunur, sonuca bağlı kullanım kısıtlarını taşır (kabul edilmiş V4 durumlarından; kapalı
  başarısızlık): eğilim ve fiziksel değişim çıkarımı hiçbir durumda izinli değildir; tekil ay/yıl ürünleri alan geneli
  kestirim değildir.
* Çıktı: ``<kök>/<yürütme>/<temporal-…>/`` (yalnız-oluştur; ``.partial-`` klasöründe hazırlanıp ``os.replace``).
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import numpy as np

from . import cp01 as C1
from . import spectral_composite as SC
from . import spectral_l2 as S
from .contracts import fingerprint, sha256_file

TEMPORAL_SCHEMA = "thermalis.analysis.heat.cp02.temporal-products/1"
MANIFEST_SCHEMA = "thermalis.analysis.heat.cp02.temporal-manifest/1"
MONTH_LAYERS = ("n_obs", "low_support", "n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C", "n_obs_regime_unknown")
ANNUAL_LAYERS = ("complete_season", "partial_season", "n_obs", "n_low_support_months",
                 "n_obs_regime_A", "n_obs_regime_B", "n_obs_regime_C", "n_obs_regime_unknown")
REGIME_IDS = ("A", "B", "C")
TILE_ROWS = 128
U16_NODATA = 65535
PASS = "PASS"
COMPARISON_RULE = ("a comparison with another product is permitted only if every processing-regime pair across both "
                   "products has V4 PASS; otherwise FORBIDDEN (fail closed)")


class TemporalError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def default_out_root(analysis_root: Path, city_id: str) -> Path:
    return Path(analysis_root) / "HEAT" / city_id / "CP02" / "extensions"


def implementation_sha256() -> str:
    """Bu modülün ve paylaşılan toplama modülünün kaynak özeti (ürün kimliğine girer)."""
    h = hashlib.sha256()
    for mod in (Path(__file__), Path(SC.__file__)):
        h.update(mod.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def downstream_restrictions(regimes_present: Iterable[str], v4_status: Mapping[str, str], *,
                            domain_wide_estimate: bool) -> dict[str, Any]:
    """Ürün kullanım kısıtları (CP02 dönem ürünleriyle AYNI kural; kapalı başarısızlık).

    Birden çok rejim içeren ürünün rejimler arası karşılaştırması, ilgili TÜM rejim çiftleri V4 PASS değilse yasaktır;
    bilinmeyen rejim veya değerlendirilmemiş çift = yasak. Tek rejimli üründe ``cross_regime_comparison_permitted``
    uygulanmaz (None); başka ürünle karşılaştırma :func:`comparison_permitted` ile karar verilir."""
    regs = sorted(set(regimes_present))
    pairs = [f"{b}-{a}" for i, a in enumerate(regs) for b in regs[i + 1:]]
    pair_status = {p: v4_status.get(p, "NOT_EVALUATED") for p in pairs}
    ok = "unknown" not in regs and all(s == PASS for s in pair_status.values())
    return {"support_limited": not domain_wide_estimate, "domain_wide_estimate_permitted": bool(domain_wide_estimate),
            "regimes_present": regs, "regime_pair_v4_status": pair_status,
            "cross_regime_comparison_permitted": bool(ok) if len(regs) > 1 else None,
            "comparison_rule": COMPARISON_RULE, "physical_change_inference_permitted": False, "trend_permitted": False,
            "within_period_descriptive_use": "PERMITTED_ON_PUBLISHED_SUPPORT_ONLY",
            "physical_validation": "NOT_ESTABLISHED (no independent reference)"}


def comparison_permitted(a: Mapping[str, Any], b: Mapping[str, Any], v4_status: Mapping[str, str],
                         use: str = "descriptive_comparison") -> dict[str, Any]:
    """İki ürünün (``downstream_restrictions`` kayıtları) birlikte kullanımı: DATA sözleşmesindeki TEK karar kuralına
    (:func:`thermalis.cloud.derived.comparison_decision`) devredilir; kapalı başarısızlık."""
    from ...cloud.derived import comparison_decision

    return comparison_decision(dict(v4_status), dict(a) if isinstance(a, Mapping) else None,
                               dict(b) if isinstance(b, Mapping) else None, use)


@dataclass(frozen=True)
class _Grid:
    width: int
    height: int
    geotransform: tuple
    crs_wkt2: str
    grid_id: str


def _load_json(run: Path, rel: str, files: Mapping[str, Mapping[str, Any]]) -> Any:
    f = files.get(rel)
    if f is None:
        raise TemporalError("run_member_missing", rel)
    p = run / rel
    if not p.is_file() or sha256_file(p) != f["sha256"]:
        raise TemporalError("run_member_integrity_failure", rel)
    return json.loads(p.read_text(encoding="utf-8"))


def _verify(run: Path, rel: str, files: Mapping[str, Mapping[str, Any]]) -> Path:
    f = files.get(rel)
    p = run / rel
    if f is None or not p.is_file() or sha256_file(p) != f["sha256"]:
        raise TemporalError("run_member_integrity_failure", rel)
    return p


def derive(run_dir: Path, run_manifest_sha256: str, out_root: Path, *, tile_rows: int = TILE_ROWS,
           log: Callable[[str], None] = lambda m: None) -> dict[str, Any]:
    """Aylık ve yıllık ürünleri türetir; tamamlanmış uzantının ``temporal_products.json`` içeriğini döndürür.
    Aynı kimlikli uzantı zaten varsa manifesti doğrulanır ve mevcut kayıt döner (idempotent)."""
    gdal = C1._gdal()
    gdal.UseExceptions()
    run = Path(run_dir)
    mp = run / "manifest.json"
    if len(run_manifest_sha256 or "") != 64 or not mp.is_file() or sha256_file(mp) != run_manifest_sha256:
        raise TemporalError("run_manifest_integrity_failure", run.name)
    man = json.loads(mp.read_text(encoding="utf-8"))
    files = {f["path"]: f for f in man["files"]}
    run_id = man["run_id"]
    summary = _load_json(run, "run_summary.json", files)   # manifest SHA'sıyla doğrulanmış özet
    if summary.get("run_id") != run_id or summary.get("mode") != "production":
        raise TemporalError("run_not_production", run_id)
    if summary.get("implementation_acceptance") != "TECHNICAL_PASS":
        raise TemporalError("run_not_technical_pass", summary.get("implementation_acceptance"))
    cfg = _load_json(run, "method_config.json", files)
    scenes = _load_json(run, "evidence/scene_metrics.json", files)["scenes"]
    v4 = _load_json(run, "validation/V4_regime_consistency.json", files)
    v4_status = {k: v["status"] for k, v in (v4.get("contrasts") or {}).items()}
    periods = cfg["parameters"]["periods"]
    obs = [{"product_id": s["product_id"], "year": int(s["year"]), "month": int(s["month"]), "regime": s["regime"]}
           for s in scenes]
    if not obs:
        raise TemporalError("no_scenes", run_id)
    impl = implementation_sha256()
    ext_id = "temporal-" + fingerprint({"schema": TEMPORAL_SCHEMA, "run_manifest_sha256": run_manifest_sha256,
                                        "implementation_sha256": impl})[:16]
    final = Path(out_root) / run_id / ext_id
    if final.exists():
        return _verify_existing(final)
    work = Path(out_root) / run_id / f".partial-{ext_id}"
    if work.exists():
        raise TemporalError("partial_extension_exists", str(work.name))  # silme yok: sahibe bildirilir
    work.mkdir(parents=True)

    months_present = sorted({(o["year"], o["month"]) for o in obs})
    years_present = sorted({o["year"] for o in obs})
    regimes_of = {}
    for o in obs:
        regimes_of.setdefault(("m", o["year"], o["month"]), set()).add(o["regime"])
        if o["month"] in SC.SEASON_MONTHS:
            regimes_of.setdefault(("y", o["year"]), set()).add(o["regime"])
    tpl = gdal.Open(str(_verify(run, f"spectral_period/{next(iter(periods))}_{S.INDEX_IDS[0]}.tif", files)))
    grid = _Grid(tpl.RasterXSize, tpl.RasterYSize, tuple(tpl.GetGeoTransform()), tpl.GetProjection(),
                 tpl.GetMetadata().get("THERMALIS_GRID_ID", ""))
    tpl = None
    from .cp02 import StripWriter  # dairesel içe aktarma yok: cp02 bu modülü içe aktarmaz

    products: list[dict[str, Any]] = []
    period_check: dict[str, int] = {}
    for idx in S.INDEX_IDS:
        scene_paths = []
        for s in scenes:
            rel = next(o["path"] for o in s["outputs"] if o.get("index") == idx)
            scene_paths.append(str(_verify(run, rel, files)))
        per_paths = {pid: str(_verify(run, f"spectral_period/{pid}_{idx}.tif", files)) for pid in periods}
        dss = [gdal.Open(p) for p in scene_paths]
        pds = {pid: gdal.Open(p) for pid, p in per_paths.items()}
        base = {"THERMALIS_GRID_ID": grid.grid_id, "QUANTITY": idx, "UNITS": "1", "SOURCE_RUN_ID": run_id,
                "SOURCE_RUN_MANIFEST_SHA256": run_manifest_sha256, "EXTENSION_ID": ext_id,
                "METHOD": "index per scene -> monthly median (accepted CP02 aggregation)"}
        mw, aw = {}, {}
        for (y, m) in months_present:
            regs = ",".join(sorted(regimes_of[("m", y, m)]))
            tags = {**base, "YEAR": str(y), "MONTH": f"{m:02d}", "REGIMES": regs}
            mw[(y, m)] = (
                StripWriter(work / f"monthly/{y}_{m:02d}_{idx}.tif", grid, dtype=np.float32, bands=1,
                            nodata=float("nan"), tags={**tags, "VALUES": "per-pixel median of valid scene indices in the "
                                                                          "calendar month; NoData where no valid observation"},
                            predictor=3, descriptions=[f"{idx} {y}-{m:02d} monthly median"], with_mask=True),
                StripWriter(work / f"monthly/support/{y}_{m:02d}_{idx}_support.tif", grid, dtype=np.uint16,
                            bands=len(MONTH_LAYERS), nodata=U16_NODATA, tags={**tags, "LAYERS": ",".join(MONTH_LAYERS),
                                                                             "LOW_SUPPORT": "exactly one valid observation"},
                            predictor=2, descriptions=list(MONTH_LAYERS), with_mask=False))
        for y in years_present:
            regs = ",".join(sorted(regimes_of.get(("y", y), set())))
            tags = {**base, "YEAR": str(y), "SEASON_MONTHS": ",".join(str(m) for m in SC.SEASON_MONTHS), "REGIMES": regs}
            aw[y] = (
                StripWriter(work / f"annual/{y}_{idx}.tif", grid, dtype=np.float32, bands=1, nodata=float("nan"),
                            tags={**tags, "VALUES": "complete-season median of the three month medians; NoData unless all "
                                                     "three season months have a valid observation"},
                            predictor=3, descriptions=[f"{idx} {y} complete-season median"], with_mask=True),
                StripWriter(work / f"annual/support/{y}_{idx}_support.tif", grid, dtype=np.uint16,
                            bands=len(ANNUAL_LAYERS), nodata=U16_NODATA, tags={**tags, "LAYERS": ",".join(ANNUAL_LAYERS)},
                            predictor=2, descriptions=list(ANNUAL_LAYERS), with_mask=False))
        mstat = {k: {"valid_cells": 0, "low_support_cells": 0, "n_obs_sum": 0} for k in mw}
        astat = {k: {"valid_cells": 0, "partial_cells": 0, "n_obs_sum": 0} for k in aw}
        mism = {pid: 0 for pid in periods}
        H, W = grid.height, grid.width
        for r0 in range(0, H, int(tile_rows)):
            r1 = min(H, r0 + int(tile_rows))
            h = r1 - r0
            stack = np.stack([ds.GetRasterBand(1).ReadAsArray(0, r0, W, h).reshape(-1) for ds in dss])
            cache: dict[str, Any] = {}
            for pid, p in sorted(periods.items()):
                rr = SC.period_composite(stack, obs, years=tuple(p["years"]), min_complete_seasons=p["min_complete_seasons"],
                                         _cache=cache)
                acc = pds[pid].GetRasterBand(1).ReadAsArray(0, r0, W, h).reshape(-1)
                same = (rr["value"] == acc) | (np.isnan(rr["value"]) & np.isnan(acc))
                mism[pid] += int(np.count_nonzero(~same))
            mm, ss = cache["mm"], cache["ss"]
            for (y, m), (wv, ws) in mw.items():
                d = mm[(y, m)]
                v = d["median"].astype(np.float32)
                cnt = d["count"]
                layers = {"n_obs": cnt, "low_support": (cnt == 1).astype(np.int64)}
                for r in REGIME_IDS:
                    layers[f"n_obs_regime_{r}"] = d["regime_counts"].get(r, np.zeros_like(cnt))
                layers["n_obs_regime_unknown"] = sum((c for k, c in d["regime_counts"].items() if k not in REGIME_IDS),
                                                     np.zeros_like(cnt))
                wv.write(r0, [v.reshape(h, W)], mask=np.isfinite(v).reshape(h, W))
                ws.write(r0, [_u16(layers[k]).reshape(h, W) for k in MONTH_LAYERS])
                st = mstat[(y, m)]
                st["valid_cells"] += int(np.count_nonzero(np.isfinite(v)))
                st["low_support_cells"] += int(np.count_nonzero(cnt == 1))
                st["n_obs_sum"] += int(cnt.sum(dtype=np.int64))
            for y, (wv, ws) in aw.items():
                sy = ss[y]
                v = sy["value"].astype(np.float32)
                zero = np.zeros(stack.shape[1], np.int64)
                layers = {"complete_season": sy["complete"].astype(np.int64), "partial_season": sy["partial"].astype(np.int64),
                          "n_obs": zero.copy(), "n_low_support_months": zero.copy(),
                          **{f"n_obs_regime_{r}": zero.copy() for r in REGIME_IDS}, "n_obs_regime_unknown": zero.copy()}
                for m in SC.SEASON_MONTHS:
                    d = mm[(y, m)]
                    layers["n_obs"] += d["count"]
                    layers["n_low_support_months"] += (d["count"] == 1)
                    for k, c in d["regime_counts"].items():
                        layers[f"n_obs_regime_{k}" if k in REGIME_IDS else "n_obs_regime_unknown"] += c
                wv.write(r0, [v.reshape(h, W)], mask=np.isfinite(v).reshape(h, W))
                ws.write(r0, [_u16(layers[k]).reshape(h, W) for k in ANNUAL_LAYERS])
                st = astat[y]
                st["valid_cells"] += int(np.count_nonzero(np.isfinite(v)))
                st["partial_cells"] += int(np.count_nonzero(sy["partial"]))
                st["n_obs_sum"] += int(layers["n_obs"].sum(dtype=np.int64))
            del stack, cache, mm, ss
        dss.clear(); pds.clear()
        for w in list(mw.values()) + list(aw.values()):
            w[0].close(); w[1].close()
        if any(mism.values()):
            raise TemporalError("accepted_period_products_not_reproduced", {"index": idx, "mismatched_cells": mism})
        period_check.update({f"{pid}_{idx}": 0 for pid in periods})
        cells = grid.width * grid.height
        for (y, m) in months_present:
            regs = sorted(regimes_of[("m", y, m)])
            vrel, srel = f"monthly/{y}_{m:02d}_{idx}.tif", f"monthly/support/{y}_{m:02d}_{idx}_support.tif"
            products.append({"kind": "monthly", "index": idx, "year": y, "month": m, "scenes": sorted(
                o["product_id"] for o in obs if (o["year"], o["month"]) == (y, m)), **mstat[(y, m)],
                "valid_share_of_grid": mstat[(y, m)]["valid_cells"] / cells,
                "downstream_restrictions": downstream_restrictions(regs, v4_status, domain_wide_estimate=False),
                "outputs": [_out(work, vrel, "value", idx), _out(work, srel, "support", None, list(MONTH_LAYERS))]})
        for y in years_present:
            regs = sorted(regimes_of.get(("y", y), set())) or ["unknown"]
            vrel, srel = f"annual/{y}_{idx}.tif", f"annual/support/{y}_{idx}_support.tif"
            products.append({"kind": "annual_complete_season", "index": idx, "year": y, **astat[y],
                             "valid_share_of_grid": astat[y]["valid_cells"] / cells,
                             "downstream_restrictions": downstream_restrictions(regs, v4_status, domain_wide_estimate=False),
                             "outputs": [_out(work, vrel, "value", idx),
                                         _out(work, srel, "support", None, list(ANNUAL_LAYERS))]})
        log(f"[CP02-T] {idx}: {len(months_present)} monthly, {len(years_present)} annual; accepted period products reproduced")

    record = {"schema": TEMPORAL_SCHEMA, "extension_id": ext_id, "source": {
                  "run_id": run_id, "run_manifest_sha256": run_manifest_sha256, "scenes": len(obs),
                  "method_record_sha256": summary.get("method_record_sha256"),
                  "validation_design_sha256": summary.get("validation_design_sha256"),
                  "code_commit": (summary.get("git") or {}).get("commit")},
              "implementation_sha256": impl,
              "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "decision": "CP02-FINALIZATION-01 (owner, 2026-12-13): persist monthly and annual complete-season medians",
              "method": {"aggregation": cfg.get("aggregation"), "season_months": list(SC.SEASON_MONTHS),
                         "low_support": "a month with exactly one valid observation (accepted n_low_support_months definition)",
                         "partial_season": "support evidence only (annual support layer); no partial-season value is produced",
                         "storage": "float32 values; NaN + internal mask NoData; uint16 support, NoData 65535"},
              "verification": {"accepted_period_products_reproduced": True, "mismatched_cells": period_check,
                               "scene_rasters_sha256_verified": len(obs) * len(S.INDEX_IDS)},
              "v4_status": v4_status,
              "restrictions": {"trend_permitted": False, "physical_change_inference_permitted": False,
                               "domain_wide_estimate_permitted": False, "comparison_rule": COMPARISON_RULE,
                               "note": "single-month and single-year products are descriptive on their observed valid "
                                       "support only; no extrapolation to missing support"},
              "derived_access": man.get("derived_access"), "products": products}
    C1.write_json(work / "temporal_products.json", record)
    mf = [{"path": p.relative_to(work).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
          for p in sorted(work.rglob("*")) if p.is_file()]
    C1.write_json(work / "manifest.json", {"schema": MANIFEST_SCHEMA, "extension_id": ext_id, "run_id": run_id,
                                           "run_manifest_sha256": run_manifest_sha256,
                                           "derived_access": man.get("derived_access"), "files": mf})
    os.replace(work, final)
    log(f"[CP02-T] completed {ext_id}: {len(products)} products, {len(mf)} files")
    return record


def _u16(a: np.ndarray) -> np.ndarray:
    if int(np.max(a, initial=0)) >= U16_NODATA:
        raise TemporalError("support_layer_overflow")
    return a.astype(np.uint16)


def _out(work: Path, rel: str, role: str, quantity: str | None, layers: list[str] | None = None) -> dict[str, Any]:
    p = work / rel
    o = {"path": rel, "role": role, "sha256": sha256_file(p), "bytes": p.stat().st_size}
    if quantity:
        o.update({"quantity": quantity, "unit": "1", "nodata": "NaN + internal mask"})
    if layers:
        o.update({"layers": layers, "unit": "count", "nodata": U16_NODATA})
    return o


def _verify_existing(final: Path) -> dict[str, Any]:
    man = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
    for f in man["files"]:
        p = final / f["path"]
        if not p.is_file() or sha256_file(p) != f["sha256"]:
            raise TemporalError("extension_integrity_failure", f["path"])
    return json.loads((final / "temporal_products.json").read_text(encoding="utf-8"))


def verify_extension(ext_dir: Path, manifest_sha256: str | None = None) -> dict[str, Any]:
    """Uzantıyı doğrular (manifest SHA verilirse o da); ``temporal_products.json`` döndürür."""
    mp = Path(ext_dir) / "manifest.json"
    if manifest_sha256 is not None and (not mp.is_file() or sha256_file(mp) != manifest_sha256):
        raise TemporalError("extension_manifest_integrity_failure", Path(ext_dir).name)
    return _verify_existing(Path(ext_dir))


__all__ = ["TemporalError", "derive", "verify_extension", "downstream_restrictions", "comparison_permitted",
           "default_out_root", "TEMPORAL_SCHEMA", "MONTH_LAYERS", "ANNUAL_LAYERS"]
