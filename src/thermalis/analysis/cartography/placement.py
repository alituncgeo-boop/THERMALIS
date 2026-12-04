"""Uyarlanır yerleşim: harita çerçevesindeki görsel arka plan sınıfları ve temiz kutu araması.

Başlık ve kuzey oku/ölçek bloğu yalnız TEK TİP, sakin bir zemine yerleştirilir: kutu (fiziksel boşluk payı dahil)
tek bir izinli arka plan sınıfının içinde kalmalıdır. Böylece öğe tarama desenine, ani zemin geçişlerine (ör. kapsam
kenarı ↔ deniz), tematik veriye veya çalışma alanına değmez. Uygun iç konum yoksa çağıran taraf öğeyi harita
çerçevesi dışına (ayrılmış alan) taşır; çalışma alanı kırpılmaz, veri örtülmez, bağlam uydurulmaz.

Izgara görüntü pikseli değildir: çizim sırasıyla aynı geometrilerden, ``ALL_TOUCHED`` ile (korumacı) üretilir.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

import numpy as np

BG_OUTSIDE = 0       # çalışma alanı dışı, bağlam dolgusu yok (düz nötr)
BG_SEA = 1           # deniz bağlam dolgusu
BG_LAND = 2          # bağlam karası
BG_INLAND = 3        # iç su (çalışma alanı dışı)
BG_NO_COVERAGE = 4   # kaynak kapsamı dışı (taralı)
BG_DATA = 5          # tematik veri / çalışma alanı geometrisi
BG_OCCUPIED = 6      # daha önce yerleşmiş öğe (+ boşluk payı)

BG_NAMES = {BG_OUTSIDE: "context_outside", BG_SEA: "sea", BG_LAND: "context_land", BG_INLAND: "inland_water",
            BG_NO_COVERAGE: "context_no_coverage_hatch", BG_DATA: "thematic_data_or_study_area",
            BG_OCCUPIED: "placed_element"}
PATTERNED_IN_MONOCHROME = (BG_SEA, BG_INLAND)
NEVER_ALLOWED = (BG_NO_COVERAGE, BG_DATA, BG_OCCUPIED)


def allowed_classes(monochrome: bool) -> tuple[int, ...]:
    """Düz (desensiz) zeminler. Monokromda su yatay çizgi deseni taşır → başlık/araç zemini olamaz."""
    base = (BG_OUTSIDE, BG_SEA, BG_LAND, BG_INLAND)
    return tuple(c for c in base if not (monochrome and c in PATTERNED_IN_MONOCHROME))


@dataclass
class BackgroundGrid:
    """Harita çerçevesi arka plan sınıfları. Satır 0 çerçevenin ÜST kenarıdır; hücre ``cell_mm`` kare."""
    classes: np.ndarray
    cell_mm: float
    frame_mm: tuple[float, float, float, float]

    @property
    def shape(self) -> tuple[int, int]:
        return self.classes.shape  # type: ignore[return-value]

    def cells(self, box_mm: Sequence[float]) -> tuple[int, int, int, int]:
        """Kutuyu örten hücre aralığı (korumacı: kısmen değen hücreler dahil); çerçeveye kırpılır."""
        x0, y0, x1, y1 = self.frame_mm
        c = self.cell_mm
        ny, nx = self.shape
        c0 = max(0, int(math.floor((box_mm[0] - x0) / c + 1e-9)))
        c1 = min(nx, int(math.ceil((box_mm[2] - x0) / c - 1e-9)))
        r0 = max(0, int(math.floor((y1 - box_mm[3]) / c + 1e-9)))
        r1 = min(ny, int(math.ceil((y1 - box_mm[1]) / c - 1e-9)))
        return r0, r1, c0, c1

    def counts(self, box_mm: Sequence[float]) -> dict[str, int]:
        r0, r1, c0, c1 = self.cells(box_mm)
        if r1 <= r0 or c1 <= c0:
            return {}
        vals, n = np.unique(self.classes[r0:r1, c0:c1], return_counts=True)
        return {BG_NAMES[int(v)]: int(k) for v, k in zip(vals, n)}

    def mark(self, box_mm: Sequence[float], value: int = BG_OCCUPIED) -> None:
        r0, r1, c0, c1 = self.cells(box_mm)
        if r1 > r0 and c1 > c0:
            self.classes[r0:r1, c0:c1] = value


def uniform_class(grid: BackgroundGrid, box_mm: Sequence[float], allowed: Iterable[int]) -> int | None:
    """Kutu tamamen çerçeve içinde ve tek bir izinli sınıftaysa o sınıf, değilse None."""
    fx0, fy0, fx1, fy1 = grid.frame_mm
    if box_mm[0] < fx0 - 1e-9 or box_mm[2] > fx1 + 1e-9 or box_mm[1] < fy0 - 1e-9 or box_mm[3] > fy1 + 1e-9:
        return None
    r0, r1, c0, c1 = grid.cells(box_mm)
    win = grid.classes[r0:r1, c0:c1]
    if win.size == 0:
        return None
    v = int(win.flat[0])
    if v not in set(allowed) or not bool((win == v).all()):
        return None
    return v


def clear_positions(grid: BackgroundGrid, w_mm: float, h_mm: float, allowed: Iterable[int]
                    ) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Her sol-üst hücre için w×h kutusunun tek izinli sınıfta olup olmadığı (toplam alan tabloları, O(1)/aday).
    Döner: (uygun maske, o konumdaki sınıf, kutu hücre genişliği, yüksekliği)."""
    c = grid.cell_mm
    wc, hc = int(math.ceil(w_mm / c - 1e-9)), int(math.ceil(h_mm / c - 1e-9))
    ny, nx = grid.shape
    if wc > nx or hc > ny or wc <= 0 or hc <= 0:
        return np.zeros((0, 0), bool), np.zeros((0, 0), np.int16), wc, hc
    ok = np.zeros((ny - hc + 1, nx - wc + 1), bool)
    cls = np.full(ok.shape, -1, np.int16)
    for k in allowed:
        m = (grid.classes == k).astype(np.int32)
        S = np.zeros((ny + 1, nx + 1), np.int64)
        S[1:, 1:] = m.cumsum(0).cumsum(1)
        tot = S[hc:, wc:] - S[:-hc, wc:] - S[hc:, :-wc] + S[:-hc, :-wc]
        hit = tot == wc * hc
        cls[hit & ~ok] = k
        ok |= hit
    return ok, cls, wc, hc


def best_box(grid: BackgroundGrid, w_mm: float, h_mm: float, allowed: Iterable[int],
             cost: Callable[[np.ndarray, np.ndarray, np.ndarray, np.ndarray], np.ndarray]
             ) -> dict[str, Any] | None:
    """En düşük maliyetli temiz kutu. ``cost(x0, y0, x1, y1)`` mm dizileri alır; ``inf`` = aday değil.
    Eşitlikte satır-öncelikli ilk konum (deterministik)."""
    ok, cls, wc, hc = clear_positions(grid, w_mm, h_mm, allowed)
    if not ok.any():
        return None
    fx0, _fy0, _fx1, fy1 = grid.frame_mm
    c = grid.cell_mm
    rr, cc = np.nonzero(ok)
    x0 = fx0 + cc * c
    y1 = fy1 - rr * c
    x1 = x0 + wc * c
    y0 = y1 - hc * c
    k = cost(x0, y0, x1, y1)
    if not np.isfinite(k).any():
        return None
    i = int(np.argmin(np.where(np.isfinite(k), k, np.inf)))
    return {"box_mm": [float(x0[i]), float(y0[i]), float(x1[i]), float(y1[i])],
            "background_class": BG_NAMES[int(cls[rr[i], cc[i]])], "background_code": int(cls[rr[i], cc[i]]),
            "cost": round(float(k[i]), 4), "clear_positions": int(ok.sum())}
