"""Analiz etiketleri: bilimsel koleksiyonlar ile analiz tanımları arasında çoktan çoğa ilişki (ör. HEAT).

Tasarım:
- Tanımlar ve ilişkiler bulut defterinde (``analysis_tags`` akışı) değişmez OLAYLAR olarak tutulur: ``define`` / ``update``
  (tanım) ve ``assign`` / ``remove`` (ilişki). Kimlik içerikten türetilir; içeriği değiştirilmiş olay yok sayılır.
  Durum olaylardan türetilir; yerel yansı silinse bile R2'den aynen kurulur (katalog eşitlemesi defteri de çeker).
- Her olay aynı anahtardaki (analiz veya analiz+koleksiyon) önceki olayı ``previous`` ile gösterir: zincirin başı geçerlidir
  (aynı saniyedeki işlemler de doğru sıralanır).
- İlişki koleksiyon kimliğine bağlıdır (``THERMALIS_DATA/<AİLE>/<YER>``), sürüme değil: yeni sürümler ilişkiyi korur. Bir analiz
  çalıştırmasında kullanılan kesin sürümler ayrı bir yürütme sözleşmesinde sabitlenir (bu modülün işi değildir).
- Etiket yalnız "analizin bilimsel girdi envanterine ait" demektir: veri erişimi VERMEZ, lisansı/erişim sınıfını, kaliteyi, analiz
  hazırlığını veya aşamaya özgü gerekliliği DEĞİŞTİRMEZ. Yük ve commit'li kayıtlara dokunulmaz.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..cloud import ledger

STREAM = "analysis_tags"
DEF_SCHEMA = "thermalis.analysis-definition/1"
ASSOC_SCHEMA = "thermalis.analysis-association/1"
ANALYSIS_ID = re.compile(r"^[A-Z][A-Z0-9_]{1,31}$")
PARENT_MODULES = ("ANALYSIS_LAB", "RISK_ENGINE", "CITY_3D", "INTELLIGENCE")


class TagError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _valid(entry: dict[str, Any]) -> bool:
    eid = str(entry.get("id") or "")
    if eid != entry.get("_ledger_id") or entry.get("schema") not in (DEF_SCHEMA, ASSOC_SCHEMA):
        return False
    return ledger.content_id({k: v for k, v in entry.items() if k not in ("id", "_ledger_id")}) == eid.split("-", 1)[-1]


def _events(data_root: Path) -> list[dict[str, Any]]:
    try:
        return [e for e in ledger.entries(data_root, STREAM) if _valid(e)]
    except ledger.LedgerError:
        return []


def _heads(events: Iterable[dict[str, Any]], key) -> dict[Any, dict[str, Any]]:
    """Anahtar başına zincir başı (``previous`` ile işaret edilmeyen olay); çatallanmada en son zamanlı."""
    groups: dict[Any, list[dict[str, Any]]] = {}
    for e in events:
        groups.setdefault(key(e), []).append(e)
    out = {}
    for k, items in groups.items():
        replaced = {e.get("previous") for e in items}
        heads = [e for e in items if e["id"] not in replaced] or items
        out[k] = max(heads, key=lambda e: (str(e.get("at")), e["id"]))
    return out


def state(data_root: Path) -> dict[str, Any]:
    """Geçerli tanımlar ve ilişkiler (olaylardan türetilir)."""
    events = _events(data_root)
    defs = _heads([e for e in events if e["schema"] == DEF_SCHEMA], lambda e: e["analysis_id"])
    created = {}
    for e in events:
        if e["schema"] == DEF_SCHEMA and e.get("op") == "define":
            created.setdefault(e["analysis_id"], e)
    assoc_heads = _heads([e for e in events if e["schema"] == ASSOC_SCHEMA], lambda e: (e["analysis_id"], e["collection_id"]))
    associations: dict[str, dict[str, dict[str, Any]]] = {}
    for (aid, cid), head in assoc_heads.items():
        if head.get("op") == "assign" and aid in defs:
            associations.setdefault(aid, {})[cid] = {"assigned_at": head.get("at"), "assigned_by": head.get("by"), "event": head["id"]}
    definitions = {}
    for aid, head in sorted(defs.items()):
        definitions[aid] = {"id": aid, "title": head.get("title") or {}, "description": head.get("description") or {},
                            "parent_module": head.get("parent_module"), "created_at": (created.get(aid) or head).get("at"),
                            "created_by": (created.get(aid) or head).get("by"), "updated_at": head.get("at"), "updated_by": head.get("by"),
                            "event": head["id"]}
    return {"definitions": definitions, "associations": associations, "_assoc_heads": assoc_heads, "_def_heads": defs}


def _record(data_root: Path, body: dict[str, Any]) -> dict[str, Any]:
    prefix = "adef" if body["schema"] == DEF_SCHEMA else "assoc"
    body["id"] = f"{prefix}-" + ledger.content_id(body)
    ledger.record_local(data_root, STREAM, body["id"], body)
    return body


def _text(value: Any, name: str, required: bool) -> dict[str, str]:
    value = value or {}
    if not isinstance(value, dict):
        raise TagError("analysis_text_invalid", name)
    out = {k: str(value.get(k) or "").strip() for k in ("tr", "en") if str(value.get(k) or "").strip()}
    if required and not (out.get("tr") and out.get("en")):
        raise TagError("analysis_title_required", "tr + en")
    if any(len(v) > (200 if name == "title" else 2000) for v in out.values()):
        raise TagError("analysis_text_too_long", name)
    return out


def define(data_root: Path, analysis_id: str, *, title: dict[str, str], description: dict[str, str] | None = None,
           parent_module: str = "ANALYSIS_LAB", by: str, reason: str = "") -> dict[str, Any]:
    """Yeni analiz tanımı veya mevcut tanımın sunum alanlarının güncellenmesi (kimlik değişmez). Aynı içerik → olay yok."""
    aid = str(analysis_id or "").strip()
    if not ANALYSIS_ID.match(aid):
        raise TagError("analysis_id_invalid", aid)
    if parent_module not in PARENT_MODULES:
        raise TagError("analysis_parent_invalid", parent_module)
    if not by:
        raise TagError("analysis_actor_required")
    title_v, desc_v = _text(title, "title", True), _text(description, "description", False)
    current = state(data_root)["_def_heads"].get(aid)
    if current and (current.get("title"), current.get("description") or {}, current.get("parent_module")) == (title_v, desc_v, parent_module):
        return {**state(data_root)["definitions"][aid], "changed": False}
    _record(data_root, {"schema": DEF_SCHEMA, "op": "update" if current else "define", "analysis_id": aid, "title": title_v,
                        "description": desc_v, "parent_module": parent_module, "by": by, "reason": reason, "at": _now(),
                        "previous": current["id"] if current else None})
    return {**state(data_root)["definitions"][aid], "changed": True}


def known_collections(data_root: Path) -> set[str]:
    from .catalog_index import _query

    return {r["dataset_id"] for r in _query(data_root, "SELECT DISTINCT dataset_id FROM dataset_versions")}


def change(data_root: Path, analysis_id: str, *, assign: Iterable[str] = (), remove: Iterable[str] = (), by: str,
           reason: str = "") -> dict[str, Any]:
    """Toplu ilişkilendirme/kaldırma. Eşgüçlü: zaten var olan ilişki için olay yazılmaz; kopya ilişki oluşmaz."""
    st = state(data_root)
    if analysis_id not in st["definitions"]:
        raise TagError("analysis_not_found", analysis_id)
    if not by:
        raise TagError("analysis_actor_required")
    assign, remove = sorted(set(assign)), sorted(set(remove))
    if set(assign) & set(remove):
        raise TagError("analysis_assign_remove_conflict")
    known = known_collections(data_root)
    unknown = [c for c in assign if c not in known]
    if unknown:
        raise TagError("collection_not_found", ",".join(unknown[:5]))
    current = st["associations"].get(analysis_id, {})
    heads = st["_assoc_heads"]
    done = {"assigned": [], "removed": [], "unchanged": []}
    for cid, op in [(c, "assign") for c in assign] + [(c, "remove") for c in remove]:
        present = cid in current
        if (op == "assign" and present) or (op == "remove" and not present):
            done["unchanged"].append(cid)
            continue
        head = heads.get((analysis_id, cid))
        _record(data_root, {"schema": ASSOC_SCHEMA, "op": op, "analysis_id": analysis_id, "collection_id": cid, "by": by,
                            "reason": reason, "at": _now(), "previous": head["id"] if head else None})
        done["assigned" if op == "assign" else "removed"].append(cid)
    return done


def collections_by_analysis(data_root: Path) -> dict[str, list[str]]:
    """Koleksiyon kimliği → analiz kimlikleri (sıralı)."""
    out: dict[str, list[str]] = {}
    for aid, members in state(data_root)["associations"].items():
        for cid in members:
            out.setdefault(cid, []).append(aid)
    return {k: sorted(v) for k, v in out.items()}


def history(data_root: Path, analysis_id: str | None = None) -> list[dict[str, Any]]:
    """Denetim izi: bu analizle ilgili tüm olaylar (zaman sırasıyla)."""
    events = [e for e in _events(data_root) if analysis_id is None or e.get("analysis_id") == analysis_id]
    return [{k: v for k, v in e.items() if k != "_ledger_id"} for e in sorted(events, key=lambda e: (str(e.get("at")), e["id"]))]


def push(store, data_root: Path) -> dict[str, int]:
    """Yerel bekleyen olayları buluta yalnız-oluştur iter (yapılandırılmışsa)."""
    return ledger.push_pending(store, data_root)
