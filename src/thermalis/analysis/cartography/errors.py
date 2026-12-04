"""Kartografik motor hata türü: makine okunur ``code`` + isteğe bağlı ayrıntı (yol, belirteç veya kısıtlı kimlik İÇERMEZ)."""

from __future__ import annotations

from typing import Any


class CartographyError(ValueError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code if detail is None else f"{code}:{detail}")
        self.code = code
        self.detail = detail


class SpecValidationError(CartographyError):
    """MapSpec doğrulaması: tüm bulgular ``issues`` listesinde (ilk hatada durmaz)."""

    def __init__(self, issues: list[dict[str, Any]]):
        super().__init__("invalid_map_spec", [i["code"] for i in issues])
        self.issues = issues
