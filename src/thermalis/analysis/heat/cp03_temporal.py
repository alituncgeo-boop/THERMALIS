"""CP03 — termal zaman serisi çekirdeği (saf numpy; G/Ç yok).

Yöntem (ana yöntem metni CP03, K03; görev CP03-METHOD-01 koşullu kararları):

* Gözlem = kabul edilmiş CP01 sahnesi. Aynı gözlem kimliği iki kez gelirse RET. Aynı tarihte alınmış sahnelerin aynı
  pikseldeki geçerli değerleri tek gözlemdir (piksel medyanı) — örtüşme bağımsız gözlem sayılmaz.
* Kalite: Q0 birincil; Q1/Q2 yalnız ayrı kimlikli duyarlılık ürünleri (CP01 dışlama maskeleriyle).
* Aylık M(y,m), tam sezon M(y) ve dönem medyanı CP02 ile AYNI fonksiyonlarla hesaplanır
  (:mod:`spectral_composite`); kısmi sezon değer üretmez, yalnız destek kanıtıdır; yıllar eşit temsil edilir.
* Sabit referans 2022–2026 protokolden gelir, veriden türetilmez (T03.6: sonraki yıllar onu değiştirmez); hareketli
  referans kendi yıllarını taşıyan AYRI üründür.
* Anomali A(y,m) = M(y,m) − aynı takvim ayının referans medyanı (T03.4); referans K03'ü geçmediyse veya rejimler arası
  türdeşlik kanıtlanmadıysa değer ALIKONUR (NaN + neden kodu).
* K03 eşikleri çağırana protokolden gelir; burada hiçbir eşik düşürülmez.
"""

from __future__ import annotations

import warnings
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from . import spectral_composite as SC

SEASON_MONTHS = SC.SEASON_MONTHS

# Dönem nedeni (uint8): 0 yayımlandı, 1 tam yaz sayısı K03'ün altında, 2 dönemde hiç tam yaz yok.
PERIOD_PUBLISHED, PERIOD_INSUFFICIENT, PERIOD_NO_COMPLETE = 0, 1, 2
# Anomali nedeni (uint8): 0 yayımlandı, 1 ay değeri yok, 2 referans K03'ü geçmedi/yok, 3 rejimler arası alıkonuldu.
ANOM_PUBLISHED, ANOM_NO_MONTH, ANOM_NO_REFERENCE, ANOM_CROSS_REGIME_WITHHELD = 0, 1, 2, 3
# Eğilim kapısı nedeni (uint8): 0 uygun, 1 yıl sayısı, 2 uç pencere desteği, 3 türdeşlik kanıtlanmadı.
TREND_ELIGIBLE, TREND_TOO_FEW_YEARS, TREND_ENDPOINT_SUPPORT, TREND_HOMOGENEITY_NOT_DEMONSTRATED = 0, 1, 2, 3


class CP03Error(ValueError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _nanmedian(a: np.ndarray, axis: int) -> np.ndarray:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmedian(a, axis=axis)


# --------------------------------------------------------------------------------------------------------------------
# Gözlemler

def quality_stack(lst: np.ndarray, exclusion: np.ndarray | None) -> np.ndarray:
    """Q0 LST yığınından duyarlılık yığını: dışlanan hücre NaN (Q0'da geçersiz olan zaten NaN). Dışlama yoksa kopya."""
    out = np.array(lst, dtype=np.float64, copy=True)
    if exclusion is not None:
        ex = np.asarray(exclusion, dtype=bool)
        if ex.shape != out.shape:
            raise CP03Error("exclusion_shape_mismatch")
        out[ex] = np.nan
    return out


def collapse_same_date(stack: np.ndarray, obs: Sequence[Mapping[str, Any]]) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Gözlem kimliği tekilliğini doğrular; aynı tarihli sahneleri piksel medyanıyla tek gözleme indirir.

    Döner: (yeni yığın, gözlem kayıtları ``{"date","year","month","regime","members"}``; tarih sırasıyla)."""
    if stack.ndim != 2 or stack.shape[0] != len(obs):
        raise CP03Error("stack_obs_mismatch")
    ids = [str(o.get("observation_id") or "") for o in obs]
    if any(not i for i in ids):
        raise CP03Error("observation_identity_missing")
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            raise CP03Error("duplicate_observation_identity", i)
        seen.add(i)
    groups: dict[str, list[int]] = {}
    for i, o in enumerate(obs):
        d = str(o.get("date") or "")
        if len(d) < 10:
            raise CP03Error("observation_date_missing", ids[i])
        groups.setdefault(d[:10], []).append(i)
    rows, recs = [], []
    for d in sorted(groups):
        idx = groups[d]
        regs = {str(obs[i].get("regime") or "unknown") for i in idx}
        if len(regs) != 1:
            raise CP03Error("same_date_regime_conflict", d)
        y, m = int(d[:4]), int(d[5:7])
        if any(int(obs[i]["year"]) != y or int(obs[i]["month"]) != m for i in idx):
            raise CP03Error("observation_date_inconsistent", d)
        sub = stack[idx].astype(np.float64)
        rows.append(sub[0] if len(idx) == 1 else _nanmedian(sub, 0))
        recs.append({"date": d, "year": y, "month": m, "regime": regs.pop(),
                     "members": sorted(ids[i] for i in idx)})
    return (np.stack(rows) if rows else np.empty((0, stack.shape[1]))), recs


# --------------------------------------------------------------------------------------------------------------------
# Aylık, yıllık, dönem

def monthly(stack: np.ndarray, obs: Sequence[Mapping[str, Any]]) -> dict[tuple[int, int], dict[str, Any]]:
    return SC.month_medians(stack, obs, SEASON_MONTHS)


def annual(mm: Mapping[tuple[int, int], Mapping[str, Any]], years: Iterable[int]) -> dict[int, dict[str, np.ndarray]]:
    return SC.seasons(mm, list(years), SEASON_MONTHS)


def period_definitions(k03: Mapping[str, Any], latest_year: int) -> dict[str, dict[str, Any]]:
    """Protokol dönemleri + hareketli referans. Sabit referans yılları YALNIZ protokolden gelir (T03.6)."""
    out: dict[str, dict[str, Any]] = {}
    for pid, p in sorted(k03["periods"].items()):
        out[pid] = {"years": (int(p["years"][0]), int(p["years"][1])),
                    "min_complete_seasons": int(p["min_complete_seasons"]), "immutable": bool(p.get("immutable", False))}
        sens = p.get("sensitivity")
        if sens:
            out[f"{pid}_sensitivity"] = {"years": out[pid]["years"], "min_complete_seasons": int(sens["min_complete_seasons"]),
                                         "immutable": out[pid]["immutable"], "sensitivity_of": pid}
    r = k03["rolling_reference"]
    b = int(latest_year)
    a = b - int(r["length_years"]) + 1
    out[f"rolling_reference_{a}_{b}"] = {"years": (a, b), "min_complete_seasons": int(r["min_complete_seasons"]),
                                         "immutable": False, "rolling": True}
    return out


def periods(stack: np.ndarray, obs: Sequence[Mapping[str, Any]], defs: Mapping[str, Mapping[str, Any]],
            cache: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Her dönem için CP02 ``period_composite`` + neden kodu ve piksel başına katkı veren rejim sayısı."""
    cache = {} if cache is None else cache
    out: dict[str, dict[str, Any]] = {}
    for pid, p in sorted(defs.items()):
        r = SC.period_composite(stack, obs, years=tuple(p["years"]), min_complete_seasons=int(p["min_complete_seasons"]),
                                _cache=cache)
        n = r["support"]["n_complete_seasons"].astype(np.int64)
        reason = np.where(r["published"], PERIOD_PUBLISHED,
                          np.where(n == 0, PERIOD_NO_COMPLETE, PERIOD_INSUFFICIENT)).astype(np.uint8)
        regimes = [k for k in r["support"] if k.startswith("n_obs_regime_")]
        n_regimes = sum((r["support"][k] > 0).astype(np.uint8) for k in regimes)
        out[pid] = {**r, "reason": reason, "n_regimes": np.asarray(n_regimes, dtype=np.uint8), "definition": dict(p)}
    return out


# --------------------------------------------------------------------------------------------------------------------
# Rejim türdeşliği

def _regime_bits(regime_counts: Mapping[str, np.ndarray], order: Sequence[str], n: int) -> np.ndarray:
    bits = np.zeros(n, dtype=np.uint32)
    for k, c in regime_counts.items():
        key = k if k in order else "unknown"
        bits |= np.where(np.asarray(c) > 0, np.uint32(1 << order.index(key)), np.uint32(0))
    return bits


def regime_set_permitted(bits: np.ndarray, order: Sequence[str], homogeneity: Mapping[str, str]) -> np.ndarray:
    """Değişim çıkarımı (anomali/eğilim) için piksel başına rejim uygunluğu (kapalı başarısızlık):

    * katkı veren rejim yoksa (geçerli gözlem/rejim kanıtı yok) → False;
    * ``unknown`` biti varsa — tek başına da olsa — → False (üst veri kanıtı yok; türdeşlik kaydıyla da açılmaz);
    * ``order`` dışında kalan (tanımsız) bir bit varsa → False;
    * aksi halde tek bilinen rejim → True; birden çok bilinen rejim → yalnız tüm çiftlerin türdeşlik kaydı ``PASS``.

    Betimsel aylık/dönem ürünleri bu kapıya bağlı değildir; rejim etiketlerini ayrıca taşır."""
    raw = np.asarray(bits)
    if raw.dtype.kind not in "ui":                     # bool, kayan nokta, nesne… → desteklenmeyen girdi
        raise CP03Error("regime_bits_dtype_unsupported", str(raw.dtype))
    if "unknown" not in order:
        raise CP03Error("regime_order_missing_unknown")
    if len(order) > 31 or len(set(order)) != len(order):
        raise CP03Error("regime_order_invalid")
    # Doğrulama, kayıplı dönüşümden ÖNCE ve kaynak genişliğinde yapılır (yüksek bitler kesilmez).
    negative = raw < 0 if raw.dtype.kind == "i" else np.zeros(raw.shape, dtype=bool)
    wide = np.where(negative, 0, raw).astype(np.uint64)
    defined = np.uint64((1 << len(order)) - 1)
    ok = (wide != 0) & ~negative
    ok &= (wide & ~defined) == 0                       # tanımsız rejim biti (32, 63 … dahil) → kanıt yok → ret
    bits = (wide & defined).astype(np.uint32)
    ok &= ((bits >> order.index("unknown")) & 1) == 0
    for i, a in enumerate(order):
        for j in range(i + 1, len(order)):
            b = order[j]
            both = ((bits >> i) & 1).astype(bool) & ((bits >> j) & 1).astype(bool)
            if not both.any():
                continue
            key = "-".join(sorted((a, b)))
            passed = "unknown" not in (a, b) and homogeneity.get(key) == "PASS"
            if not passed:
                ok &= ~both
    return ok


# --------------------------------------------------------------------------------------------------------------------
# Referans ve anomali

def reference_months(mm: Mapping[tuple[int, int], Mapping[str, Any]], ref: Mapping[str, Any], *,
                     regime_order: Sequence[str]) -> dict[int, dict[str, np.ndarray]]:
    """Sabit referans döneminin her takvim ayı için medyanı (yalnız referans dönemi K03'ü geçen piksellerde).

    Tahmin büyüklüğü (F03): ay referansı = referans yıllarındaki geçerli M(y',m) değerlerinin medyanı; destek kapısı
    dönemin yıllık K03 tam yaz kapısıdır. Ana yöntem metni ay düzeyi desteği pilotta değerlendirilecek bırakır; ay
    düzeyine özgü bir eşik UYDURULMAZ (sahip kararı OD-C9 bekliyor). Katkı veren yıl sayısı ``n_years`` olarak döner.

    ``ref``: :func:`periods` çıktısındaki sabit referans girdisi."""
    a, b = ref["definition"]["years"]
    published = np.asarray(ref["published"], dtype=bool)
    n = published.shape[0]
    out: dict[int, dict[str, np.ndarray]] = {}
    for m in SEASON_MONTHS:
        vals = [mm[(y, m)]["median"] for y in range(a, b + 1) if (y, m) in mm]
        bits = np.zeros(n, dtype=np.uint32)
        for y in range(a, b + 1):
            if (y, m) in mm:
                bits |= _regime_bits(mm[(y, m)]["regime_counts"], regime_order, n)
        stack = np.stack(vals) if vals else np.full((1, n), np.nan)
        val = _nanmedian(stack, 0)
        n_years = np.isfinite(stack).sum(axis=0).astype(np.uint16)
        out[m] = {"value": np.where(published, val, np.nan), "n_years": n_years, "regime_bits": bits}
    return out


def anomalies(mm: Mapping[tuple[int, int], Mapping[str, Any]], ref_months: Mapping[int, Mapping[str, np.ndarray]], *,
              regime_order: Sequence[str], homogeneity: Mapping[str, str]) -> dict[tuple[int, int], dict[str, np.ndarray]]:
    """A(y,m) = M(y,m) − referans(m). Kanıtlanmamış rejimler arası değerler alıkonur (NaN + neden 3)."""
    out: dict[tuple[int, int], dict[str, np.ndarray]] = {}
    for (y, m), d in sorted(mm.items()):
        if m not in ref_months:
            continue
        r = ref_months[m]
        mv = np.asarray(d["median"], dtype=np.float64)
        rv = np.asarray(r["value"], dtype=np.float64)
        n = mv.shape[0]
        bits = _regime_bits(d["regime_counts"], regime_order, n) | r["regime_bits"]
        permitted = regime_set_permitted(bits, regime_order, homogeneity)
        raw = mv - rv
        reason = np.full(n, ANOM_PUBLISHED, dtype=np.uint8)
        reason[~np.isfinite(mv)] = ANOM_NO_MONTH
        reason[np.isfinite(mv) & ~np.isfinite(rv)] = ANOM_NO_REFERENCE
        withheld = np.isfinite(raw) & ~permitted
        reason[withheld] = ANOM_CROSS_REGIME_WITHHELD
        out[(y, m)] = {"value": np.where(reason == ANOM_PUBLISHED, raw, np.nan), "reason": reason,
                       "withheld_cells": int(np.count_nonzero(withheld))}
    return out


# --------------------------------------------------------------------------------------------------------------------
# P90 ve eğilim kapısı

def temporal_p90(stack: np.ndarray, obs: Sequence[Mapping[str, Any]], *, years: tuple[int, int],
                 min_observations: int) -> dict[str, np.ndarray]:
    """Dönem içindeki yaz aylarına ait geçerli gözlemlerin piksel başına P90'ı (gözlenen dağılım; doğrusal ara
    değerleme). Yalnız en az ``min_observations`` geçerli gözlemli piksellerde; yıllık temporal P90 üretilmez."""
    if int(min_observations) < 1:
        raise CP03Error("min_observations_must_be_positive")
    a, b = int(years[0]), int(years[1])
    idx = [i for i, o in enumerate(obs) if a <= int(o["year"]) <= b and int(o["month"]) in SEASON_MONTHS]
    n = stack.shape[1]
    if not idx:
        return {"value": np.full(n, np.nan, dtype=np.float32), "n_obs": np.zeros(n, dtype=np.uint16),
                "n_years": np.zeros(n, dtype=np.uint16), "max_year_share": np.full(n, np.nan, dtype=np.float32)}
    sub = stack[idx].astype(np.float64)
    fin = np.isfinite(sub)
    cnt = fin.sum(axis=0)
    # yıl desteği (F03): katkı veren farklı yıl sayısı ve en baskın yılın gözlem payı — tahmin büyüklüğü tarih
    # ağırlıklıdır (her açık gün bir gözlem), yıl ağırlıklı DEĞİLDİR; bu tanı onu görünür kılar.
    yrs = np.array([int(obs[i]["year"]) for i in idx])
    per_year = np.stack([fin[yrs == y].sum(axis=0) for y in np.unique(yrs)])
    n_years = (per_year > 0).sum(axis=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        p = np.nanpercentile(sub, 90, axis=0, method="linear")
        share = np.where(cnt > 0, per_year.max(axis=0) / np.maximum(cnt, 1), np.nan)
    ok = cnt >= int(min_observations)
    return {"value": np.where(ok, p, np.nan).astype(np.float32), "n_obs": cnt.astype(np.uint16),
            "n_years": n_years.astype(np.uint16), "max_year_share": share.astype(np.float32),
            "estimand": "observation-date weighted (each valid clear-sky date counts once); not year-balanced"}


def trend_gate(ss: Mapping[int, Mapping[str, np.ndarray]], mm: Mapping[tuple[int, int], Mapping[str, Any]], *,
               span: tuple[int, int], trend: Mapping[str, Any], regime_order: Sequence[str],
               homogeneity: Mapping[str, str]) -> dict[str, np.ndarray]:
    """Eğilim uygunluğu (OD-C2 tutucu: yalnız tam yaz yılları sayılır): en az ``min_distinct_years`` tam yaz yılı,
    her iki uç ``endpoint_window_years`` penceresinde en az ``min_valid_years_per_endpoint_window`` tam yaz yılı VE
    katkı veren rejimlerin türdeşliği kanıtlanmış (OD-C3). Aksi halde neden kodu."""
    a, b = int(span[0]), int(span[1])
    yrs = [y for y in sorted(ss) if a <= y <= b]
    n = next(iter(ss.values()))["complete"].shape[0] if ss else 0
    count = np.zeros(n, dtype=np.int64)
    lo = np.zeros(n, dtype=np.int64)
    hi = np.zeros(n, dtype=np.int64)
    w = int(trend["endpoint_window_years"])
    bits = np.zeros(n, dtype=np.uint32)
    for y in yrs:
        c = np.asarray(ss[y]["complete"], dtype=bool)
        count += c
        if y < a + w:
            lo += c
        if y > b - w:
            hi += c
        for m in SEASON_MONTHS:
            if (y, m) in mm:
                bits |= np.where(c, _regime_bits(mm[(y, m)]["regime_counts"], regime_order, n), np.uint32(0))
    need = int(trend["min_valid_years_per_endpoint_window"])
    homog = regime_set_permitted(bits, regime_order, homogeneity)
    reason = np.full(n, TREND_ELIGIBLE, dtype=np.uint8)
    reason[~homog] = TREND_HOMOGENEITY_NOT_DEMONSTRATED
    reason[(lo < need) | (hi < need)] = TREND_ENDPOINT_SUPPORT
    reason[count < int(trend["min_distinct_years"])] = TREND_TOO_FEW_YEARS
    return {"eligible": reason == TREND_ELIGIBLE, "reason": reason, "n_complete_years": count.astype(np.uint16)}


def interannual_spread(ss: Mapping[int, Mapping[str, np.ndarray]], years: tuple[int, int]) -> np.ndarray:
    """Örnekleme değişkenliği: dönemdeki tam sezon değerlerinin çeyrekler açıklığı (IQR); geri alım belirsizliği
    DEĞİLDİR ve onunla birleştirilmez. İki tam sezondan az pikselde NaN."""
    a, b = int(years[0]), int(years[1])
    vals = [ss[y]["value"] for y in sorted(ss) if a <= y <= b]
    if not vals:
        return np.array([], dtype=np.float32)
    st = np.stack(vals)
    cnt = np.isfinite(st).sum(axis=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        q = np.nanpercentile(st, [25, 75], axis=0)
    return np.where(cnt >= 2, q[1] - q[0], np.nan).astype(np.float32)


__all__ = ["CP03Error", "quality_stack", "collapse_same_date", "monthly", "annual", "period_definitions", "periods",
           "regime_set_permitted", "reference_months", "anomalies", "temporal_p90", "trend_gate", "interannual_spread",
           "SEASON_MONTHS"]
