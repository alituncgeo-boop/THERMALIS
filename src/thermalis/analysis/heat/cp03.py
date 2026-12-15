"""CP03 — kabul edilmiş CP01 girdilerinin doğrulanması ve SALT OKUMA pilot tanısı (CP03-METHOD-01).

Bu modül üretim çıktısı YAZMAZ ve kayda dokunmaz. Pilot, :mod:`cp03_temporal` çekirdeğini gerçek kabul edilmiş CP01
yürütmesi üzerinde karo karo çalıştırır ve yalnız toplu sayımlar döndürür (piksel destek dağılımları, Q0/Q1/Q2
duyarlılığı, ortak mekânsal destek, işleme rejimi bileşimi, anomali alıkoyma ve eğilim kapısı nedenleri). Tam
bilimsel üretim, yayın ve kabul ayrı sahip kapıları ister.

Girdi kapıları (kapalı başarısızlık):
* G-IN-1: kayıt ``current.CP01`` kabul durumunda; yürütme manifesti SHA-256'sı kayıt girdisine eşit.
* G-IN-2: okunan her CP01 dosyası kabul edilmiş çözücüyle (manifest SHA) doğrulanır.
* G-IN-3: CP01-G1 hücreleri kabul edilmiş raster okuyucusunun ``exclude_cells`` kapısıyla dışlanır; sayısı raporlanır.
* G-IN-4: her uygun sahneye ST rejimi atanır; bilinmeyen rejim kaydedilir, varsayılan atanmaz.
* Alan: CP00 ``admin_union_domain`` (OD-2 yetkili işlem, hücre merkezi) — CP02 ile aynı kural.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import cp03_temporal as T
from . import st_regime as R
from .contracts import sha256_file

ANALYSIS_ID = "HEAT"
QUALITY_LEVELS = ("Q0", "Q1", "Q2")
REGIME_ORDER = ("A", "B", "C", "unknown")
TILE_ROWS = 128
DIFF_BINS = np.round(np.arange(0.0, 5.0001, 0.05), 2)


class CP03InputError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _entry(analysis_root: Path, city_id: str, checkpoint: str) -> dict[str, Any]:
    from ..accepted import ACCEPTED_STATES, AcceptedRegistry
    e = AcceptedRegistry(analysis_root, ANALYSIS_ID, city_id).current(checkpoint)
    if e is None or e.get("state") not in ACCEPTED_STATES:
        raise CP03InputError("upstream_not_accepted", checkpoint)
    run = Path(analysis_root) / e["run_dir"]
    mp = run / "manifest.json"
    if not mp.is_file() or sha256_file(mp) != e["manifest_sha256"]:
        raise CP03InputError("upstream_manifest_mismatch", checkpoint)
    return {"entry": e, "run": run, "manifest": json.loads(mp.read_text(encoding="utf-8"))}


def _member(run: Path, manifest: dict[str, Any], rel: str) -> Path:
    f = next((x for x in manifest["files"] if x["path"] == rel), None)
    p = run / rel
    if f is None or not p.is_file() or sha256_file(p) != f["sha256"]:
        raise CP03InputError("upstream_member_integrity_failure", rel)
    return p


def listed_gate_cells(analysis_root: Path, entry: dict[str, Any], manifest: dict[str, Any],
                      products: list[str]) -> dict[str, np.ndarray]:
    """Kabul kaydındaki SHA bağlı ``exclude_cells`` kapı kayıtlarından ürün başına LİSTELENEN (satır, sütun) hücreleri.

    Kapı etkisi maskeden türetilemez (maske yerel geçersizliği de içerir); bu yüzden doğrudan kayıtlardan okunur —
    kabul edilmiş raster okuyucusunun uyguladığı aynı kayıtlar ve aynı kapsam kuralı."""
    import csv
    import io

    from ...cloud import derived as DD
    from .. import derived_package as DP

    gates, records, _ = DP.gates_for_entry(Path(analysis_root), entry,
                                           manifest_paths={f["path"] for f in manifest["files"]})
    out: dict[str, list[tuple[int, int]]] = {p: [] for p in products}
    for p in products:
        for g in DD.gates_for(gates, f"scientific/lst_scene/{p}.tif"):
            if g["enforcement"] != "exclude_cells":
                continue
            raw = records.get(g["cells"]["path"][len("records/"):])
            if raw is None:
                raise CP03InputError("gate_record_missing", g.get("id"))
            out[p] += [(int(r["row"]), int(r["col"])) for r in csv.DictReader(io.StringIO(raw.decode("utf-8")))
                       if r["product_id"] == p]
    return {p: np.array(sorted(set(v)), dtype=np.int64).reshape(-1, 2) for p, v in out.items()}


def scene_preflight(accepted: np.ma.MaskedArray, path: Path, listed: np.ndarray, tile_rows: int) -> dict[str, Any]:
    """Kabul edilmiş okuyucu çıktısını yerel geçerlilik + listelenen kapı hücreleriyle uzlaştırır (kapalı başarısızlık).

    Kabul edilmiş geçerlilik TAM OLARAK ``yerel geçerli ∧ ¬listelenen`` olmalıdır; aksi → ret. Kapı muhasebesi ayrı:
    listelenen hücre, yerel olarak zaten geçersiz listelenen hücre, kapının yeni dışladığı (yerel geçerli) hücre."""
    data = np.asarray(accepted.data)
    H, W = data.shape
    amask = np.ma.getmaskarray(accepted)
    raw, own_valid = read_valid_window(path, 0, H, W)
    own_valid = own_valid.reshape(H, W)
    if not np.array_equal(raw.reshape(H, W), data, equal_nan=np.issubdtype(data.dtype, np.floating)):
        raise CP03InputError("accepted_reader_values_differ", Path(path).name)
    lm = np.zeros((H, W), dtype=bool)
    if len(listed):
        if (listed[:, 0] < 0).any() or (listed[:, 0] >= H).any() or (listed[:, 1] < 0).any() or (listed[:, 1] >= W).any():
            raise CP03InputError("gate_cells_out_of_bounds", Path(path).name)
        lm[listed[:, 0], listed[:, 1]] = True
    if not np.array_equal(~amask, own_valid & ~lm):
        raise CP03InputError("accepted_mask_not_native_plus_listed_gate", Path(path).name)
    digests = [tile_digest(data[r0:min(H, r0 + int(tile_rows))].reshape(-1), ~amask[r0:min(H, r0 + int(tile_rows))].reshape(-1))
               for r0 in range(0, H, int(tile_rows))]
    return {"digests": digests, "accepted_valid": int((~amask).sum()),
            "gate": {"listed": int(lm.sum()), "listed_on_native_invalid": int((lm & ~own_valid).sum()),
                     "newly_excluded_valid": int((lm & own_valid).sum()), "native_valid": int(own_valid.sum())}}


def resolve_inputs(analysis_root: Path, city_id: str, *, tile_rows: int = TILE_ROWS,
                   log: Callable[[str], None] = lambda m: None) -> dict[str, Any]:
    """G-IN-1…4 ve alan maskesi. Döner: gözlemler, sahne yolları, kapı hücreleri, alan maskesi, ızgara, kimlikler."""
    from .. import derived_package as DP
    from . import cp01 as C1
    from . import domain as D
    from .acceptance import load_owner_decisions
    from .cp00 import load_city

    root = Path(analysis_root)
    cp01 = _entry(root, city_id, "CP01")
    cp00 = _entry(root, city_id, "CP00")
    inv = json.loads(_member(cp01["run"], cp01["manifest"], "evidence/source_inventory.json").read_text(encoding="utf-8"))
    eligible = sorted((r for r in inv["scenes"] if r.get("eligible")), key=lambda r: (r["acquisition_date"], r["product_id"]))
    if not eligible:
        raise CP03InputError("no_eligible_scenes")
    spec = R.protocol()["st_regimes"]
    obs, regimes, unknown = [], {}, []
    for r in eligible:
        lab = R.label(r, spec)
        if lab["regime"] == R.UNKNOWN:
            unknown.append(r["product_id"])
        obs.append({"product_id": r["product_id"], "observation_id": r["observation_id"], "date": r["acquisition_date"],
                    "year": int(r["year"]), "month": int(r["month"]), "regime": lab["regime"],
                    "spacecraft": r.get("spacecraft"), "aux_period_by_date": r.get("aux_period_by_date"),
                    "fields": lab["fields"], "issues": list(r.get("issues") or [])})
        regimes.setdefault(lab["regime"], 0)
        regimes[lab["regime"]] += 1
    listed = listed_gate_cells(root, cp01["entry"], cp01["manifest"], [o["product_id"] for o in obs])
    lst, q1, q2, gate_cells, digests, valid_counts, gate_acct = {}, {}, {}, {}, {}, {}, {}
    for o in obs:
        pid = o["product_id"]
        arr, meta = DP.accepted_raster(root, city_id, "CP01", f"lst_scene/{pid}.tif", analysis_id=ANALYSIS_ID)
        if meta.get("source") != "local":
            raise CP03InputError("upstream_not_local", pid)
        lst[pid] = _member(cp01["run"], cp01["manifest"], f"lst_scene/{pid}.tif")
        applied = sum(int(g.get("cells", 0)) for g in meta.get("gates_applied") or [])
        if applied != len(listed[pid]):
            raise CP03InputError("gate_record_count_mismatch", {"product": pid, "reader": applied, "records": len(listed[pid])})
        pre = scene_preflight(arr, lst[pid], listed[pid], tile_rows)
        gate_cells[pid], digests[pid] = listed[pid], pre["digests"]
        valid_counts[pid], gate_acct[pid] = pre["accepted_valid"], pre["gate"]
        q1[pid] = _member(cp01["run"], cp01["manifest"], f"qa_scene/{pid}_q1_exclusion.tif")
        q2[pid] = _member(cp01["run"], cp01["manifest"], f"qa_scene/{pid}_q2_exclusion.tif")
        del arr
    log(f"[CP03] inputs verified: {len(obs)} scenes")
    cfg = load_city(city_id)["cp01"]
    g = C1.load_cp00_grid(root, city_id, cfg["grid_alias"], run_id=cp00["entry"]["run_id"])
    od2 = (load_owner_decisions(city_id).get("decisions") or {}).get("OD-2") or {}
    sref = _member(cp00["run"], cp00["manifest"], "spatial_reference.gpkg")
    domain = D.domain_mask(sref, g["grid"], pipeline=D.authorized_pipeline(od2), target_epsg=int(cfg["native_crs_epsg"]))
    return {"obs": obs, "lst": lst, "q1": q1, "q2": q2, "gate_cells": gate_cells, "domain": domain, "grid": g["grid"],
            "digests": digests, "valid_counts": valid_counts, "gate_accounting": gate_acct, "tile_rows": int(tile_rows),
            "regime_counts": regimes, "unknown_regime_products": unknown,
            "identities": {"CP01": {"entry_id": cp01["entry"]["entry_id"], "manifest_sha256": cp01["entry"]["manifest_sha256"],
                                    "state": cp01["entry"]["state"]},
                           "CP00": {"entry_id": cp00["entry"]["entry_id"], "manifest_sha256": cp00["entry"]["manifest_sha256"],
                                    "state": cp00["entry"]["state"]}}}


# --------------------------------------------------------------------------------------------------------------------

class _Acc:
    """Pilot toplayıcı (yalnız sayımlar ve özetler)."""

    def __init__(self, defs: dict[str, Any], years: list[int], months: list[tuple[int, int]]):
        self.defs, self.years, self.months = defs, years, months
        self.domain_cells = 0
        self.q: dict[str, Any] = {}
        for q in QUALITY_LEVELS:
            self.q[q] = {
                "periods": {pid: {"published": 0, "reason": np.zeros(3, np.int64), "n_complete_hist": np.zeros(32, np.int64),
                                  "n_regimes_published_hist": np.zeros(5, np.int64),
                                  "regime_obs_published": {r: 0 for r in REGIME_ORDER}} for pid in defs},
                "monthly": {f"{y}-{m:02d}": {"valid": 0, "low_support": 0} for y, m in months},
                "annual": {str(y): {"complete": 0, "partial": 0} for y in years},
            }
        self.common = {"all_three_periods_Q0": 0, "fixed_reference_Q0_Q1_Q2": 0}
        self.sens = {f"{q}_vs_Q0": {pid: {"both": 0, "only_Q0": 0, "sum_abs": 0.0, "max_abs": 0.0,
                                          "hist": np.zeros(len(DIFF_BINS), np.int64)} for pid in defs}
                     for q in ("Q1", "Q2")}
        self.anom = {f"{y}-{m:02d}": np.zeros(4, np.int64) for y, m in months}
        self.trend = np.zeros(4, np.int64)
        self.p90 = {"eligible": 0, "n_obs_hist": np.zeros(81, np.int64),
                    "n_years_eligible_hist": np.zeros(15, np.int64),
                    "max_year_share_eligible_hist": np.zeros(20, np.int64)}
        self.ref_support = {m: np.zeros(6, np.int64) for m in T.SEASON_MONTHS}

    def as_json(self) -> dict[str, Any]:
        def conv(x: Any) -> Any:
            if isinstance(x, np.ndarray):
                return x.tolist()
            if isinstance(x, dict):
                return {k: conv(v) for k, v in x.items()}
            if isinstance(x, (np.integer,)):
                return int(x)
            if isinstance(x, (np.floating,)):
                return float(x)
            return x
        return conv({"domain_cells": self.domain_cells, "quality": self.q, "common_support": self.common,
                     "qa_sensitivity": self.sens, "anomaly_reason_counts_Q0": self.anom,
                     "trend_gate_reason_counts_Q0": self.trend, "temporal_p90_historical_Q0": self.p90,
                     "reference_month_n_years_on_published_fixed_reference_Q0": {str(m): v for m, v in self.ref_support.items()},
                     "diff_bins_c": DIFF_BINS})


def read_valid_window(path: Path, r0: int, h: int, W: int) -> tuple[np.ndarray, np.ndarray]:
    """Tek bant pencere: (ham değerler, geçerlilik). Geçerlilik kabul edilmiş okuyucuyla AYNI anlamdadır
    (:func:`derived_package.accepted_raster`): maske bandı (GMF_ALL_VALID değilse) 0 → geçersiz; bant NoData değeri →
    geçersiz; kayan noktada NaN → geçersiz."""
    from osgeo import gdal
    gdal.UseExceptions()
    ds = gdal.Open(str(path))
    try:
        if ds.RasterCount != 1:
            raise CP03InputError("unexpected_band_count", Path(path).name)
        b = ds.GetRasterBand(1)
        a = b.ReadAsArray(0, r0, W, h)
        nodata = b.GetNoDataValue()
        valid = np.ones(a.shape, dtype=bool)
        if not b.GetMaskFlags() & gdal.GMF_ALL_VALID:
            valid &= b.GetMaskBand().ReadAsArray(0, r0, W, h) != 0
    finally:
        ds = None
    if nodata is not None and not (isinstance(nodata, float) and np.isnan(nodata)):
        valid &= a != nodata
    if np.issubdtype(a.dtype, np.floating):
        valid &= ~np.isnan(a)
    return a.reshape(-1), valid.reshape(-1)


def tile_digest(values: np.ndarray, valid: np.ndarray) -> str:
    """Bir karo için geçerlilik deseni + geçerli değer baytlarının SHA-256'sı (kaynak veri türünde)."""
    import hashlib
    v = np.ascontiguousarray(values)
    m = np.ascontiguousarray(valid, dtype=bool)
    h = hashlib.sha256()
    h.update(str(v.dtype).encode())
    h.update(np.packbits(m).tobytes())
    h.update(v[m].tobytes())
    return h.hexdigest()


def _lst_window(path: Path, r0: int, h: int, W: int, gate: list[tuple[int, int]]) -> tuple[np.ndarray, str, np.ndarray]:
    """Döner: (kapı uygulanmış değerler, NaN = geçersiz; karo özeti; kapı öncesi kendi geçerliliği)."""
    raw, own_valid = read_valid_window(path, r0, h, W)
    valid = own_valid.copy()
    for (rr, cc) in gate:
        valid[(rr - r0) * W + cc] = False
    out = np.where(valid, raw.astype(np.float64), np.nan)
    return out, tile_digest(raw, valid), own_valid


def _exclusion_window(path: Path, r0: int, h: int, W: int, q0_valid: np.ndarray) -> np.ndarray:
    """Q1/Q2 dışlama penceresi: 1 = Q0-geçerli hücre dışlandı. Q0-geçerli hücrede NoData/beklenmeyen değer → ret."""
    raw, valid = read_valid_window(path, r0, h, W)
    bad = q0_valid & (~valid | ~np.isin(raw, (0, 1)))
    if bad.any():
        raise CP03InputError("exclusion_raster_invalid_on_q0_valid_cell", {"file": Path(path).name, "cells": int(bad.sum())})
    return valid & (raw == 1)


def pilot(analysis_root: Path, city_id: str, *, tile_rows: int = TILE_ROWS, homogeneity: dict[str, str] | None = None,
          log: Callable[[str], None] = lambda m: None, max_tiles: int | None = None) -> dict[str, Any]:
    """Salt okuma pilot: sayımlar ve dağılımlar (dosya yazmaz).

    Gerçek girdi sınırında türdeşlik kanıtı YOKTUR: yetkili, sürüme bağlı bir türdeşlik kanıt kaydı tanımlanana kadar
    çağıranın verdiği her pozitif geçersiz kılma (``homogeneity``) reddedilir — girdiler okunmadan önce. Pozitif
    kontroller yalnız saf sentetik hesaplarda (:mod:`cp03_temporal`) kullanılır."""
    if homogeneity:
        raise CP03InputError("homogeneity_override_not_authorized", sorted(homogeneity))
    inp = resolve_inputs(analysis_root, city_id, tile_rows=tile_rows, log=log)
    return run_pilot(inp, tile_rows=tile_rows, log=log, max_tiles=max_tiles)


def run_pilot(inp: dict[str, Any], *, tile_rows: int = TILE_ROWS, log: Callable[[str], None] = lambda m: None,
              max_tiles: int | None = None, tile_sink: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Doğrulanmış girdilerle pilot hesap. Türdeşlik kanıtı daima boştur (rejimler arası değişim alıkonur).

    ``tile_sink`` (üretim yürütücüsü): her karo için, toplayıcıyı besleyen AYNI ara sonuçlarla çağrılır
    (``r0``, ``h``, alan içi sütunlar ``cols``; alan dışı karoda ``periods`` None). Hesap yolu değişmez; üretim
    çıktıları ve pilot sayımları tek geçişte aynı dizilerden gelir."""
    homogeneity: dict[str, str] = {}
    obs, grid, domain = inp["obs"], inp["grid"], inp["domain"]
    k03 = R.protocol()["k03"]
    latest = max(o["year"] for o in obs)
    defs = T.period_definitions(k03, latest)
    order = list(REGIME_ORDER)
    W, H = grid.width, grid.height
    pids = [o["product_id"] for o in obs]
    gate_by_row: dict[int, list[tuple[int, int, int]]] = {}
    for i, pid in enumerate(pids):
        for r, c in inp["gate_cells"][pid]:
            gate_by_row.setdefault(int(r), []).append((i, int(r), int(c)))
    # aynı tarih çökertmesi tüm karolarda aynı gözlem kaydını verir
    _, cobs = T.collapse_same_date(np.zeros((len(obs), 1)), obs)
    years = sorted({o["year"] for o in cobs})
    months = [(y, m) for y in years for m in T.SEASON_MONTHS]
    acc = _Acc(defs, years, months)
    if int(tile_rows) != inp["tile_rows"]:
        raise CP03InputError("tile_rows_mismatch")
    tiles = list(range(0, H, int(tile_rows)))[: max_tiles or None]
    scene_counts = {p: {"Q0_raw": 0, "Q0_after_gate": 0, "Q1": 0, "Q2": 0} for p in pids}
    digest_checks = 0
    for ti, r0 in enumerate(tiles):
        r1 = min(H, r0 + int(tile_rows))
        h = r1 - r0
        tk = r0 // int(tile_rows)
        full = np.empty((len(pids), h * W), dtype=np.float64)
        ex1f = np.zeros((len(pids), h * W), dtype=bool)
        ex2f = np.zeros((len(pids), h * W), dtype=bool)
        tile_gate = [x for r in range(r0, r1) for x in gate_by_row.get(r, [])]
        for i, p in enumerate(pids):
            gate = [(rr, cc) for (j, rr, cc) in tile_gate if j == i]
            vals, dg, raw_valid = _lst_window(inp["lst"][p], r0, h, W, gate)
            if dg != inp["digests"][p][tk]:
                raise CP03InputError("window_reader_disagrees_with_accepted_reader", {"product": p, "tile": tk})
            digest_checks += 1
            ex1f[i] = _exclusion_window(inp["q1"][p], r0, h, W, raw_valid)
            ex2f[i] = _exclusion_window(inp["q2"][p], r0, h, W, raw_valid)
            full[i] = vals
            sc = scene_counts[p]
            sc["Q0_raw"] += int(raw_valid.sum())
            sc["Q0_after_gate"] += int(np.isfinite(vals).sum())
            sc["Q1"] += int((raw_valid & ~ex1f[i]).sum())
            sc["Q2"] += int((raw_valid & ~ex2f[i]).sum())
        dm = domain[r0:r1].reshape(-1)
        cols = np.flatnonzero(dm)
        if cols.size == 0:
            if tile_sink is not None:
                tile_sink({"r0": r0, "h": h, "cols": cols, "periods": None, "caches": None, "p90": None})
            continue
        acc.domain_cells += int(cols.size)
        q0 = full[:, cols]
        ex1, ex2 = ex1f[:, cols], ex2f[:, cols]
        del full, ex1f, ex2f
        stacks = {"Q0": q0, "Q1": T.quality_stack(q0, ex1), "Q2": T.quality_stack(q0, ex2)}
        per_q: dict[str, Any] = {}
        caches: dict[str, Any] = {}
        p90 = None
        for q, st in stacks.items():
            cst, cob = T.collapse_same_date(st, obs)
            cache: dict[str, Any] = {}
            per = T.periods(cst, cob, defs, cache)
            mm, ss = cache["mm"], cache["ss"]
            per_q[q] = per
            caches[q] = cache
            a = acc.q[q]
            for pid, r in per.items():
                e = a["periods"][pid]
                pub = r["published"]
                e["published"] += int(pub.sum())
                e["reason"] += np.bincount(r["reason"], minlength=3)[:3]
                e["n_complete_hist"] += np.bincount(np.minimum(r["support"]["n_complete_seasons"], 31), minlength=32)
                e["n_regimes_published_hist"] += np.bincount(r["n_regimes"][pub], minlength=5)[:5]
                for reg in REGIME_ORDER:
                    e["regime_obs_published"][reg] += int(r["support"][f"n_obs_regime_{reg}"][pub].sum(dtype=np.int64))
            for (y, m), d in mm.items():
                k = f"{y}-{m:02d}"
                if k in a["monthly"]:
                    a["monthly"][k]["valid"] += int(np.isfinite(d["median"]).sum())
                    a["monthly"][k]["low_support"] += int((d["count"] == 1).sum())
            for y, d in ss.items():
                a["annual"][str(y)]["complete"] += int(d["complete"].sum())
                a["annual"][str(y)]["partial"] += int(d["partial"].sum())
            if q == "Q0":
                ref = T.reference_months(mm, per["fixed_reference"], regime_order=order)
                pubref = per["fixed_reference"]["published"]
                for m, d in ref.items():
                    acc.ref_support[m] += np.bincount(d["n_years"][pubref], minlength=6)[:6]
                an = T.anomalies(mm, ref, regime_order=order, homogeneity=homogeneity)
                for (y, m), d in an.items():
                    acc.anom[f"{y}-{m:02d}"] += np.bincount(d["reason"], minlength=4)[:4]
                hist = defs["historical"]["years"]
                tg = T.trend_gate(ss, mm, span=hist, trend=k03["trend"], regime_order=order, homogeneity=homogeneity)
                acc.trend += np.bincount(tg["reason"], minlength=4)[:4]
                p90 = T.temporal_p90(cst, cob, years=hist, min_observations=k03["temporal_p90_min_observations"])
                el = np.isfinite(p90["value"])
                acc.p90["eligible"] += int(el.sum())
                acc.p90["n_obs_hist"] += np.bincount(np.minimum(p90["n_obs"], 80), minlength=81)
                acc.p90["n_years_eligible_hist"] += np.bincount(p90["n_years"][el], minlength=15)[:15]
                sh = p90["max_year_share"][el]
                acc.p90["max_year_share_eligible_hist"] += np.bincount(
                    np.minimum(np.floor(sh * 20).astype(np.int64), 19), minlength=20)
        p0 = per_q["Q0"]
        acc.common["all_three_periods_Q0"] += int((p0["fixed_reference"]["published"] & p0["historical"]["published"]
                                                   & p0["protect_baseline"]["published"]).sum())
        acc.common["fixed_reference_Q0_Q1_Q2"] += int((p0["fixed_reference"]["published"]
                                                       & per_q["Q1"]["fixed_reference"]["published"]
                                                       & per_q["Q2"]["fixed_reference"]["published"]).sum())
        for q in ("Q1", "Q2"):
            for pid in defs:
                a0, ak = p0[pid], per_q[q][pid]
                both = a0["published"] & ak["published"]
                s = acc.sens[f"{q}_vs_Q0"][pid]
                s["both"] += int(both.sum())
                s["only_Q0"] += int((a0["published"] & ~ak["published"]).sum())
                if both.any():
                    d = np.abs(a0["value"][both].astype(np.float64) - ak["value"][both].astype(np.float64))
                    s["sum_abs"] += float(d.sum())
                    s["max_abs"] = max(s["max_abs"], float(d.max()))
                    idx = np.minimum(np.floor(d / 0.05).astype(np.int64), len(DIFF_BINS) - 1)
                    s["hist"] += np.bincount(idx, minlength=len(DIFF_BINS))
        if tile_sink is not None:
            tile_sink({"r0": r0, "h": h, "cols": cols, "periods": per_q, "caches": caches, "p90": p90})
        log(f"[CP03] pilot tile {ti + 1}/{len(tiles)}")
        del q0, ex1, ex2, stacks, per_q, caches
    ga = inp["gate_accounting"]
    g1 = {"listed_cells": sum(v["listed"] for v in ga.values()),
          "scenes_with_listed_cells": sum(1 for v in ga.values() if v["listed"]),
          "listed_on_native_invalid": sum(v["listed_on_native_invalid"] for v in ga.values()),
          "newly_excluded_valid_cells": sum(v["newly_excluded_valid"] for v in ga.values()),
          "scenes_with_newly_excluded": sum(1 for v in ga.values() if v["newly_excluded_valid"]),
          "source": "SHA-bound gate records of the accepted CP01 entry (not inferred from masks)"}
    return {"schema": "thermalis.analysis.heat.cp03.pilot/1", "identities": inp["identities"],
            "scenes": len(obs), "observations_after_same_date": len(cobs),
            "regime_scene_counts": inp["regime_counts"], "unknown_regime_products": inp["unknown_regime_products"],
            "regime_by_year": {str(y): sorted({o["regime"] for o in obs if o["year"] == y}) for y in years},
            "spacecraft_counts": {s: sum(1 for o in obs if o["spacecraft"] == s) for s in sorted({o["spacecraft"] for o in obs})},
            "aux_period_consistency": {"scenes_with_issues": sum(1 for o in obs if o["issues"]),
                                       "by_regime_aux": sorted({(o["regime"], o["aux_period_by_date"]) for o in obs})},
            "cp01_g1": g1, "gate_accounting_by_scene": ga,
            "periods": {pid: {"years": list(d["years"]), "min_complete_seasons": d["min_complete_seasons"]} for pid, d in defs.items()},
            "homogeneity_evidence": homogeneity, "grid": {"width": W, "height": H, "grid_id": grid.grid_id},
            "cell_area_m2": abs(float(grid.cell_width) * float(grid.cell_height)),
            "domain_area_m2": acc.domain_cells * abs(float(grid.cell_width) * float(grid.cell_height)),
            "reader_verification": {"tile_digest_matches": digest_checks,
                                    "rule": "every window equals the accepted raster reader (validity pattern + valid values)"},
            "scene_valid_counts_full_grid": scene_counts,
            "accepted_reader_valid_counts": inp["valid_counts"],
            "status_vocabulary": {"period_published": "K03_ELIGIBLE_DESCRIPTIVE (support met; not publication authorization)",
                                  "publication": "NOT_AUTHORIZED"},
            "tiles_processed": len(tiles), "accumulators": acc.as_json()}


__all__ = ["CP03InputError", "resolve_inputs", "pilot", "QUALITY_LEVELS", "REGIME_ORDER"]
