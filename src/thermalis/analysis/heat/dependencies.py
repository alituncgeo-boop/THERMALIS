"""CP00-E — bildirimsel bağımlılık modeli (yürütme motoru DEĞİL).

Kavramlar:
- Düğüm = sonuç ailesi / alt görev (ör. ``CP03.D_representativeness``); girdi = kaynak (``source:<id>``) veya düğüm
  (``node:<id>``).
- Gereklilik türleri: ``mandatory`` (engeller), ``optional`` (engellemez), ``conditional`` (koşul sağlanırsa kullanılır;
  engellemez), ``validation`` (geliştirmeyi engellemez; KABUL edilmiş çıktıyı ``BLOCKED_VALIDATION`` yapar).
- Alternatif grup: aynı gruptaki zorunlu girdilerden en az biri yeterlidir.
- Etkilenen sonuç çözümü: değişiklik → geçişli kapanış. Zorunlu/isteğe bağlı/doğrulama kenarları **kesin**; koşullu ve
  alternatif grup kenarları **olası** (yalnız fiilen etkin bağımlılık ise) etkiler. Tarihsel sonuçlar silinmez; güncel
  kullanım için ``STALE`` işaretlenir.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

RESOURCES = Path(__file__).resolve().parent / "resources"
KINDS = ("mandatory", "optional", "conditional", "validation")


class DependencyError(ValueError):
    pass


@dataclass(frozen=True)
class Edge:
    target: str      # tüketen düğüm
    ref: str         # "source:<id>" | "node:<id>"
    kind: str
    alt_group: str | None = None

    @property
    def potential(self) -> bool:
        return self.kind == "conditional" or self.alt_group is not None


def load_methodology(path: Path | None = None) -> dict[str, Any]:
    return json.loads((path or RESOURCES / "methodology.json").read_text(encoding="utf-8"))


class Graph:
    def __init__(self, registry: Mapping[str, Any]):
        self.registry = registry
        self.nodes = {n["id"]: n for n in registry["nodes"]}
        if len(self.nodes) != len(registry["nodes"]):
            raise DependencyError("duplicate_node_id")
        self.sources = set(registry["sources"])
        self.edges: list[Edge] = []
        for n in registry["nodes"]:
            for spec in n["inputs"]:
                typ, ref, kind = spec[0], spec[1], spec[2]
                alt = spec[3] if len(spec) > 3 else None
                if kind not in KINDS:
                    raise DependencyError(f"unknown_kind:{n['id']}:{kind}")
                if typ == "source" and ref not in self.sources:
                    raise DependencyError(f"unknown_source:{n['id']}:{ref}")
                if typ == "node" and ref not in self.nodes:
                    raise DependencyError(f"unknown_node:{n['id']}:{ref}")
                self.edges.append(Edge(n["id"], f"{typ}:{ref}", kind, alt))
        self._consumers: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges:
            self._consumers[e.ref].append(e)
        self.order = self.topological_order()

    # --- yapı ---------------------------------------------------------------------------------------------------
    def topological_order(self) -> list[str]:
        indeg = {n: 0 for n in self.nodes}
        for e in self.edges:
            if e.ref.startswith("node:"):
                indeg[e.target] += 1
        q = deque(sorted(n for n, d in indeg.items() if d == 0))
        out = []
        while q:
            n = q.popleft()
            out.append(n)
            for e in self._consumers.get(f"node:{n}", []):
                indeg[e.target] -= 1
                if indeg[e.target] == 0:
                    q.append(e.target)
        if len(out) != len(self.nodes):
            cyc = sorted(n for n, d in indeg.items() if d > 0)
            raise DependencyError(f"cycle_detected:{cyc}")
        return out

    def inputs_of(self, node: str) -> list[Edge]:
        return [e for e in self.edges if e.target == node]

    # --- engelleme ----------------------------------------------------------------------------------------------
    def evaluate(self, sources: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        """Her düğüm için AYRI hazırlık boyutları. ``sources``: kaynak → durum (str) veya geriye uyum için bool.

        Kaynak durumları: available | unreadable (mevcut, okuyucu yok) | inaccessible | semantics_unverified | missing.
        - mandatory_input_readiness: READY | BLOCKED_MISSING_DATA | BLOCKED_READER_UNSUPPORTED | BLOCKED_ACCESS |
          REQUIRES_SEMANTIC_VALIDATION (alternatif grupta biri yeterli; KOŞULLU üye, koşulu doğrulanmadıkça grubu
          karşılamaz)
        - upstream_result_readiness: NONE_REQUIRED | REQUIRES_DERIVATION | BLOCKED_UPSTREAM
        - independent_validation_readiness: NOT_REQUIRED | AVAILABLE | BLOCKED_VALIDATION
        - method_development: CAN_START (gerçek girdiyle) | SYNTHETIC_FIXTURES_ONLY (yöntem kodlanabilir, gerçek çıktı yok)
        - development (geriye uyum): BLOCKED | CAN_START_METHOD_DEVELOPMENT
        - output_status (yöntem sözlüğü): NOT_RUN | BLOCKED_MISSING_DATA | BLOCKED_VALIDATION; okuyucu engeli eksik veri
          DEĞİLDİR (NOT_RUN + blocking_reasons=UNSUPPORTED_READER)
        """
        st = {k: (("available" if v else "missing") if isinstance(v, bool) else v) for k, v in sources.items()}
        state: dict[str, dict[str, Any]] = {}
        for n in self.order:
            src_block, up_block, degraded, validation, reasons = [], [], [], [], set()
            up_required = False
            groups: dict[str, list[tuple[Edge, bool, str]]] = defaultdict(list)
            for e in self.inputs_of(n):
                ok, why = self._status(e.ref, st, state)
                if e.ref.startswith("node:") and e.kind == "mandatory":
                    up_required = True
                if e.alt_group and e.kind in ("mandatory", "conditional"):
                    groups[e.alt_group].append((e, ok and e.kind == "mandatory",
                                                why if e.kind == "mandatory" else "CONDITION_UNVERIFIED"))
                    continue
                if e.kind == "mandatory" and not ok:
                    (up_block if e.ref.startswith("node:") else src_block).append(e.ref)
                    reasons.add(why)
                elif e.kind == "optional" and not ok:
                    degraded.append(e.ref)
                elif e.kind == "validation" and not ok:
                    validation.append(e.ref)
            for g, members in sorted(groups.items()):
                if any(m.ref.startswith("node:") for m, _, _ in members):
                    up_required = True
                if not any(ok for _, ok, _ in members):
                    tag = f"alternatives:{g}[" + "|".join(m.ref for m, _, _ in members) + "]"
                    (src_block if all(m.ref.startswith("source:") for m, _, _ in members) else up_block).append(tag)
                    reasons.update(why for m, _, why in members if m.kind == "mandatory")
                else:
                    degraded.extend(m.ref for m, ok, _ in members if not ok)
            src_reasons = {r for r in reasons if not r.startswith("UPSTREAM")}
            if not src_block:
                mir = "READY"
            elif "MISSING_SOURCE" in src_reasons:
                mir = "BLOCKED_MISSING_DATA"
            elif "UNSUPPORTED_READER" in src_reasons:
                mir = "BLOCKED_READER_UNSUPPORTED"
            elif "ACCESS" in src_reasons:
                mir = "BLOCKED_ACCESS"
            else:
                mir = "REQUIRES_SEMANTIC_VALIDATION"
            urr = "BLOCKED_UPSTREAM" if up_block else ("REQUIRES_DERIVATION" if up_required else "NONE_REQUIRED")
            has_val = any(e.kind == "validation" for e in self.inputs_of(n))
            ivr = "BLOCKED_VALIDATION" if validation else ("AVAILABLE" if has_val else "NOT_REQUIRED")
            blocked = bool(src_block or up_block)
            if blocked:
                out = "BLOCKED_MISSING_DATA" if any("MISSING_SOURCE" in r for r in reasons) else "NOT_RUN"
            else:
                out = "BLOCKED_VALIDATION" if validation else "NOT_RUN"
            state[n] = {"development": "BLOCKED" if blocked else "CAN_START_METHOD_DEVELOPMENT",
                        "method_development": "SYNTHETIC_FIXTURES_ONLY" if blocked else "CAN_START",
                        "mandatory_input_readiness": mir, "upstream_result_readiness": urr,
                        "independent_validation_readiness": ivr, "output_status": out,
                        "blocking_reasons": sorted(reasons), "blockers": src_block + up_block,
                        "missing_optional_or_alternative": sorted(set(degraded)), "missing_validation": validation,
                        "cross_crs": bool(self.nodes[n].get("cross_crs"))}
        return state

    REASON = {"missing": "MISSING_SOURCE", "unreadable": "UNSUPPORTED_READER", "inaccessible": "ACCESS",
              "semantics_unverified": "SEMANTICS_UNVERIFIED"}

    def _status(self, ref: str, st: Mapping[str, str], state: Mapping[str, dict[str, Any]]) -> tuple[bool, str]:
        typ, rid = ref.split(":", 1)
        if typ == "source":
            s = st.get(rid, "missing")
            return s == "available", self.REASON.get(s, "AVAILABLE")
        up = state[rid]
        if up["development"] == "BLOCKED":
            root = sorted({r.replace("UPSTREAM:", "") for r in up["blocking_reasons"]}) or ["UNKNOWN"]
            return False, "UPSTREAM:" + "+".join(root)
        return True, "AVAILABLE"

    # --- değişiklik etkisi ---------------------------------------------------------------------------------------
    def affected(self, seeds: Iterable[str]) -> dict[str, set[str]]:
        """``seeds``: "source:<id>" / "node:<id>". Döner: {"definite": {...}, "potential": {...}} (düğüm kimlikleri)."""
        definite: set[str] = set()
        potential: set[str] = set()
        seeds = list(seeds)
        for s in seeds:
            if s.startswith("node:"):
                definite.add(s.split(":", 1)[1])
        q = deque((s, False) for s in seeds)
        seen: set[tuple[str, bool]] = set()
        while q:
            ref, pot = q.popleft()
            if (ref, pot) in seen:
                continue
            seen.add((ref, pot))
            for e in self._consumers.get(ref, []):
                p = pot or e.potential
                if p:
                    if e.target not in definite:
                        potential.add(e.target)
                else:
                    definite.add(e.target)
                    potential.discard(e.target)
                q.append((f"node:{e.target}", p))
        potential -= definite
        return {"definite": definite, "potential": potential}

    def affected_by_change_kind(self, kind: str) -> dict[str, set[str]]:
        ck = self.registry["change_kinds"].get(kind)
        if ck is None:
            raise DependencyError(f"unknown_change_kind:{kind}")
        return self.affected(ck["seeds"])


def stale_results(records: Iterable[Mapping[str, Any]], changed_refs: Iterable[str]) -> dict[str, Any]:
    """Gerçek sonuç kayıtları üzerinde etkilenen sonuçlar.

    ``records``: {"result_id", "inputs": [{"dataset_id", "content_id", ...}], "upstream_result_ids": [...]}.
    ``changed_refs``: değişen ``dataset_id`` veya ``result_id`` değerleri. Yalnız **fiilî etkin** bağımlılıklar izlenir.
    Döner: güncel kullanım için STALE olacak sonuç kimlikleri; tarihsel kayıtlar değiştirilmez/silinmez.
    """
    records = list(records)
    changed = set(changed_refs)
    by_upstream: dict[str, list[str]] = defaultdict(list)
    direct = set()
    for r in records:
        for u in r.get("upstream_result_ids", []):
            by_upstream[u].append(r["result_id"])
        if any(i.get("dataset_id") in changed for i in r.get("inputs", [])) or r["result_id"] in changed:
            direct.add(r["result_id"])
    stale = set(direct)
    q = deque(direct | (changed & set(by_upstream)))
    while q:
        rid = q.popleft()
        for c in by_upstream.get(rid, []):
            if c not in stale:
                stale.add(c)
                q.append(c)
    return {"stale_for_current_use": sorted(stale), "historical_records_modified": 0,
            "policy": "superseded results remain immutable and identifiable; only current-use status changes"}
