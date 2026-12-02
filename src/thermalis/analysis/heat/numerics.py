"""Ortak sayısal sözleşme (yöntem belgesi bölüm A).

- Alan ağırlıklı ortalama: ``Σ(v_i·A_valid,i)/ΣA_valid,i``; geçerli payda kaydedilir; payda 0 → tanımsız (``None``), 0 DEĞİL.
- Mekânsal ağırlıklı quantile: sıralanmış değerlerin kümülatif geçerli alan ağırlığının ``q·ΣA`` değerine **ilk ulaştığı**
  değer (enterpolasyon yok).
- Zamansal quantile: doğrusal enterpolasyon, Hyndman–Fan tip 7; çift n'de medyan orta iki değerin ortalaması.
- Toleranslar hesap/mühendislik toleransıdır, fiziksel ölçüm doğruluğu değildir.

``None`` eksik değeri temsil eder; eksik değer hiçbir zaman sıfır sayılmaz ve paydaya girmez.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

DOUBLE_ABS = 1e-8
DOUBLE_REL = 1e-6
FLOAT32_TEMPERATURE_C = 1e-4


def _valid_pairs(values: Sequence[float | None], weights: Sequence[float | None]) -> list[tuple[float, float]]:
    if len(values) != len(weights):
        raise ValueError("length_mismatch")
    out = []
    for v, w in zip(values, weights):
        if v is None or w is None:
            continue
        if not (math.isfinite(v) and math.isfinite(w)):
            raise ValueError("non_finite_input")
        if w < 0:
            raise ValueError("negative_weight")
        if w > 0:
            out.append((float(v), float(w)))
    return out


@dataclass(frozen=True)
class WeightedResult:
    value: float | None
    valid_denominator: float
    n_valid: int
    status: str  # "defined" | "undefined_zero_denominator"


def area_weighted_mean(values: Sequence[float | None], valid_areas: Sequence[float | None]) -> WeightedResult:
    pairs = _valid_pairs(values, valid_areas)
    den = math.fsum(w for _, w in pairs)
    if den == 0:
        return WeightedResult(None, 0.0, 0, "undefined_zero_denominator")
    num = math.fsum(v * w for v, w in pairs)
    return WeightedResult(num / den, den, len(pairs), "defined")


def area_weighted_quantile(values: Sequence[float | None], valid_areas: Sequence[float | None], q: float) -> WeightedResult:
    """İlk ulaşma kuralı: sıralı değerlerde kümülatif ağırlık ≥ q·W olan ilk değer. ``0 < q ≤ 1``."""
    if not 0 < q <= 1:
        raise ValueError("q_out_of_range")
    pairs = sorted(_valid_pairs(values, valid_areas), key=lambda p: p[0])
    den = math.fsum(w for _, w in pairs)
    if den == 0:
        return WeightedResult(None, 0.0, 0, "undefined_zero_denominator")
    target = q * den
    cum = 0.0
    for v, w in pairs:
        cum += w
        if cum >= target:
            return WeightedResult(v, den, len(pairs), "defined")
    return WeightedResult(pairs[-1][0], den, len(pairs), "defined")  # yuvarlama koruması: q=1


def temporal_quantile_type7(values: Iterable[float | None], q: float) -> float | None:
    """Hyndman–Fan tip 7: h=(n−1)q, Q = x[⌊h⌋] + (h−⌊h⌋)(x[⌊h⌋+1]−x[⌊h⌋]). Eksik değerler çıkarılır; boşsa None."""
    if not 0 <= q <= 1:
        raise ValueError("q_out_of_range")
    xs = sorted(float(v) for v in values if v is not None)
    if any(not math.isfinite(x) for x in xs):
        raise ValueError("non_finite_input")
    n = len(xs)
    if n == 0:
        return None
    h = (n - 1) * q
    lo = math.floor(h)
    hi = min(lo + 1, n - 1)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def median(values: Iterable[float | None]) -> float | None:
    return temporal_quantile_type7(values, 0.5)


# --- toleranslar -------------------------------------------------------------------------------------------------

def close_double(a: float, b: float) -> bool:
    """|a−b| ≤ max(1e-8, 1e-6·|b|) (yöntem bölüm A)."""
    return abs(a - b) <= max(DOUBLE_ABS, DOUBLE_REL * abs(b))


def close_float32_temperature(a: float, b: float, tol_c: float = FLOAT32_TEMPERATURE_C) -> bool:
    return abs(a - b) <= tol_c


def population_tolerance(reference_population: float) -> float:
    """max(1e-6 kişi, 1e-9·P)."""
    return max(1e-6, 1e-9 * abs(reference_population))


def population_conserved(total: float, reference: float) -> bool:
    return abs(total - reference) <= population_tolerance(reference)


@dataclass(frozen=True)
class AreaErrorBudget:
    """Alan korunumu için önceden belirlenmiş sayısal hata bütçesi (sonuç görülmeden hesaplanır).

    Kaynak koordinat çözünürlüğü δ (m) ile her köşe en fazla δ kayabilir; bir poligonun alan değişimi ≤ P·δ
    (P çevre uzunluğu). Overlay/kayan nokta payı: ``rel_float``·ΣA. Toplam tolerans bu ikisinin toplamıdır.
    """

    coordinate_resolution_m: float
    perimeter_total_m: float
    area_total_m2: float
    rel_float: float = 1e-9
    linearization_error_m2: float = 0.0  # eğri (yay) doğrusallaştırma hatası tahmini, kaynak verisinden önceden hesaplanır

    @property
    def tolerance_m2(self) -> float:
        return (self.perimeter_total_m * self.coordinate_resolution_m + self.rel_float * self.area_total_m2
                + self.linearization_error_m2)

    def as_dict(self) -> dict:
        return {"coordinate_resolution_m": self.coordinate_resolution_m, "perimeter_total_m": self.perimeter_total_m,
                "area_total_m2": self.area_total_m2, "rel_float": self.rel_float,
                "linearization_error_m2": self.linearization_error_m2, "tolerance_m2": self.tolerance_m2,
                "rule": "tolerance = perimeter_total * coordinate_resolution + rel_float * area_total + linearization_error"}
