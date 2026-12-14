"""CP03 — Landsat yüzey sıcaklığı (ST) işleme rejimi etiketi (saf; G/Ç yalnız protokol kaynağı).

Rejim, CP01 kaynak envanterindeki ``algorithm_surface_temperature`` ve ``mtl_data_source_reanalysis`` alanlarından,
protokoldeki AÇIK takma ad tablosu uygulandıktan sonra TAM dize eşleşmesiyle belirlenir. Bulanık eşleşme yok; alan
eksikse veya tek bir tanım eşleşmezse ``unknown`` döner (hiçbir zaman varsayılan rejim atanmaz).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

UNKNOWN = "unknown"
PROTOCOL_PATH = Path(__file__).with_name("resources") / "cp03_protocol.json"


@lru_cache(maxsize=1)
def protocol() -> dict[str, Any]:
    return json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))


def _norm(field: str, value: Any, aliases: Mapping[str, Mapping[str, str]]) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    return aliases.get(field, {}).get(s, s)


def label(record: Mapping[str, Any], spec: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Tek gözlem kaydı → ``{"regime", "fields", "reason"}``."""
    spec = spec or protocol()["st_regimes"]
    fields_order = list(spec["fields"])
    aliases = spec.get("aliases") or {}
    fields = {k: _norm(k, record.get(k), aliases) for k in fields_order}
    if any(v is None for v in fields.values()):
        return {"regime": UNKNOWN, "fields": fields, "reason": "field_missing"}
    hits = [rid for rid, d in sorted(spec["definitions"].items())
            if set(d) == set(fields_order) and all(fields[k] == d[k] for k in fields_order)]
    if len(hits) != 1:
        return {"regime": UNKNOWN, "fields": fields, "reason": "no_unique_match"}
    return {"regime": hits[0], "fields": fields, "reason": None}


def composition(records: list[Mapping[str, Any]], spec: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Gözlem kümesinin rejim bileşimi (sayılar, yıl aralıkları, bilinmeyenler)."""
    out: dict[str, dict[str, Any]] = {}
    for r in records:
        lab = label(r, spec)
        e = out.setdefault(lab["regime"], {"observations": 0, "years": set(), "reasons": set()})
        e["observations"] += 1
        if r.get("year") is not None:
            e["years"].add(int(r["year"]))
        if lab["reason"]:
            e["reasons"].add(lab["reason"])
    return {k: {"observations": v["observations"], "years": sorted(v["years"]), "reasons": sorted(v["reasons"])}
            for k, v in sorted(out.items())}


__all__ = ["UNKNOWN", "label", "composition", "protocol"]
