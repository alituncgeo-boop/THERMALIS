"""Yerelleştirme: merkezi çeviri kaydı, sayı/derece biçimi, Türkçe büyük/küçük harf güvenliği.

Kurallar: eksik anahtar ENGELLEYİCİ hatadır (sessiz yedek yok); başlıklar ``str.title()`` ile üretilmez (kaynaktan
olduğu gibi alınır); Türkçe ondalık virgül, İngilizce nokta; eksi işareti tipografik U+2212. Makine çıktıları
(JSON/CSV) bu modülü kullanmaz: her zaman nokta ondalıktır.
"""

from __future__ import annotations

import math
from typing import Any

from . import registry
from .errors import CartographyError

MINUS = "−"


class Translator:
    def __init__(self, locale: str):
        data, ref = registry.translations()
        if locale not in data["locales"]:
            raise CartographyError("unsupported_locale", locale)
        self.locale = locale
        self.table: dict[str, str] = data["locales"][locale]
        self.ref = ref
        self.used: set[str] = set()
        self.missing: list[str] = []

    def t(self, key: str, **fmt: Any) -> str:
        if key not in self.table:
            self.missing.append(key)
            raise CartographyError("missing_translation", f"{self.locale}:{key}")
        self.used.add(key)
        s = self.table[key]
        return s.format(**fmt) if fmt else s

    def has(self, key: str) -> bool:
        return key in self.table

    # --- sayılar -----------------------------------------------------------------------------------------------
    def number(self, value: float, decimals: int, *, group: bool = True) -> str:
        if value is None or not math.isfinite(value):
            raise CartographyError("non_finite_number_for_display", value)
        v = round(float(value), decimals)
        if v == 0:
            v = 0.0  # −0 gösterilmez
        neg = v < 0
        s = f"{abs(v):,.{decimals}f}" if group else f"{abs(v):.{decimals}f}"
        dec, grp = self.table["number.decimal"], self.table["number.group"]
        s = s.replace(",", "\x00").replace(".", dec).replace("\x00", grp if group else "")
        # Türkçe ve İngilizce bilimsel metinde 4 basamaklı sayılarda grup ayırıcı kullanılmaz (ör. 1500 m)
        if group and abs(v) < 10000:
            s = s.replace(grp, "")
        return (MINUS if neg else "") + s

    def degree(self, value: float, axis: str, decimals: int) -> str:
        """Koordinat etiketi: "41,2° K" / "41.2° N"; yarımküre harfi yerelleştirilir, işaret kullanılmaz."""
        if axis == "lat":
            hemi = "N" if value >= 0 else "S"
        else:
            hemi = "E" if value >= 0 else "W"
        if abs(value) < 10 ** -(decimals + 1):
            return self.number(0.0, decimals) + "°"
        return f"{self.number(abs(value), decimals, group=False)}° {self.t('compass.' + hemi)}"


def decimals_for(values: list[float], max_decimals: int = 3) -> int:
    """Sınıf sınırlarını kayıpsız gösteren en az ondalık basamak (ör. 22.5 → 1)."""
    for d in range(max_decimals + 1):
        if all(abs(round(v, d) - v) < 1e-9 for v in values):
            return d
    return max_decimals


def upper(s: str, locale: str) -> str:
    """Yerel büyük harf: Türkçede ``thermalis.text.tr_upper`` (i → İ, ı → I); ``str.upper`` tuzağı yok."""
    from ...text import tr_upper

    return tr_upper(s) if locale.startswith("tr") else s.upper()
