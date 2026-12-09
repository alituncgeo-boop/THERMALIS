"""Sahip kararlarından türetilen bilimsel kabul kapıları (gösterim değil, ZORLAMA).

Sahip kararı kaydı (``resources/owner_decisions.json``) çözülmemiş veya sınırlı kabul edilmiş konuları içerir. Bu modül
her sonuç ailesi için bir **kapı** üretir: erişilebilecek en yüksek bilimsel statü (``ceiling``), zorunlu sınırlamalar ve
sahip onayının verilip verilemeyeceği. ``contracts.result_record`` CP00 dışındaki her sonuç için kapıyı zorunlu tutar ve
tavanı aşan statüyü veya engellenmiş sonucun onayını **reddeder** (sessiz kırpma yok).

Kurallar (bağımlılık grafiğinden türetilir; şehir/kaynak adı içermez):
- ``cross_crs`` (OD-2 çözülmemişken): kendisi çapraz-CRS işlem yapan CP01+ aileleri ve onlardan türeyen her aile →
  tavan ``INSUFFICIENT_EVIDENCE``; sahip onayı verilemez. Yerel kafes (CP00.grids) bu kuralın dışındadır (OD-3).
  OD-2 ``ACCEPTED_FIT_FOR_PURPOSE`` iken kural aynen sürer; yalnız kararın ``released_families`` listesindeki aileler
  (ve yalnız onlardan türeyenler) ``PASS_WITH_LIMITATIONS`` tavanına geçer ve kararın sınırlılıklarını taşır.
- ``grid_consumers`` (OD-3): CP00.grids'in geçişli tüketicileri → tavan ``PASS_WITH_LIMITATIONS`` (grid kapsamı geçici).
- ``land_classification_consumers`` (OD-4): CP00.domain'in geçişli tüketicileri → tavan ``PASS_WITH_LIMITATIONS``;
  geçici kara doğrulanmış kara sayılmaz.
- ``admin_unit_consumers`` (OD-7): CP00.admin_units'in geçişli tüketicileri → tavan ``PASS_WITH_LIMITATIONS``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .dependencies import RESOURCES, Graph

SCHEMA = "thermalis.analysis.heat.acceptance-gate/1"
# Kabul eden statülerin sıralaması (küçük = daha güçlü kabul). Diğer statüler kabul iddiası taşımaz.
ACCEPTING = {"PASS": 0, "PASS_WITH_LIMITATIONS": 1}
CEILINGS = ("PASS", "PASS_WITH_LIMITATIONS", "INSUFFICIENT_EVIDENCE")
FOUNDATION_CP = "CP00"
# OD-2 v2: belirli uygulama için amaca uygun kabul (genel kabul DEĞİL; aileler yalnız açık listeyle serbest kalır)
FIT_FOR_PURPOSE = "ACCEPTED_FIT_FOR_PURPOSE"


class AcceptanceGateError(ValueError):
    pass


def load_owner_decisions(city_id: str, path: Path | None = None) -> dict[str, Any]:
    """Şehrin sahip kararı kaydı; yoksa karar yok (yalnız CP00 tavanı uygulanır)."""
    p = path or RESOURCES / "owner_decisions" / f"{city_id}.json"
    if not p.is_file():
        return {"schema": "thermalis.analysis.heat.owner-decisions/1", "city_id": city_id, "decisions": {},
                "cp00_acceptance": {"approval_status": "PENDING_OWNER_REVIEW"}}
    rec = json.loads(p.read_text(encoding="utf-8"))
    if rec.get("city_id") != city_id:
        raise AcceptanceGateError(f"owner_decision_city_mismatch:{rec.get('city_id')}!={city_id}")
    return rec


def _decision(decisions: Mapping[str, Any], gate: str) -> tuple[str, dict[str, Any]] | None:
    for did, d in sorted(decisions.get("decisions", {}).items()):
        if d.get("gate") == gate:
            return did, d
    return None


def gates(graph: Graph, decisions: Mapping[str, Any], *, cross_crs_unresolved: bool) -> dict[str, dict[str, Any]]:
    """Her düğüm için kapı: {"ceiling", "approval_allowed", "constraints": [...], "required_limitations": [...]}."""
    def closure(seed_nodes: list[str], include_seeds: bool) -> set[str]:
        if not seed_nodes:
            return set()
        aff = graph.affected([f"node:{n}" for n in seed_nodes])
        out = aff["definite"] | aff["potential"]
        return out if include_seeds else out - set(seed_nodes)

    rules: list[tuple[str, set[str], str, bool]] = []  # (gate, nodes, ceiling, approval_allowed)
    od2 = _decision(decisions, "cross_crs")
    if od2 and od2[1].get("status") != "ACCEPTED" and cross_crs_unresolved:
        seeds = [n for n, d in graph.nodes.items() if d.get("cross_crs") and d["cp"] != FOUNDATION_CP]
        released: set[str] = set()
        if od2[1].get("status") == FIT_FOR_PURPOSE:
            # amaca uygun kabul hiçbir aileyi kendiliğinden yükseltmez: yalnız kararda açıkça listelenen aileler
            # (ve yalnız onlardan türeyenler) tavandan çıkar; listelenmeyen bir çapraz-CRS aileden türeyen her aile engelli kalır
            released = set(od2[1].get("released_families") or [])
            unknown = released - set(graph.nodes)
            if unknown:
                raise AcceptanceGateError(f"released_family_unknown:{sorted(unknown)}")
        blocked = closure([s for s in seeds if s not in released], True)
        rules.append(("cross_crs", blocked, "INSUFFICIENT_EVIDENCE", False))
        if released:
            rules.append(("cross_crs", closure(sorted(released), True) - blocked, "PASS_WITH_LIMITATIONS", True))
    for gate, node in (("grid_consumers", "CP00.grids"), ("land_classification_consumers", "CP00.domain"),
                       ("admin_unit_consumers", "CP00.admin_units")):
        dec = _decision(decisions, gate)
        if dec and dec[1].get("status") != "ACCEPTED" and node in graph.nodes:
            # geçişli: geçici grid kapsamı / geçici kara / ADM-04 sınırlaması türetilen her ürüne miras kalır
            nodes = closure([node], False)
            rules.append((gate, nodes, "PASS_WITH_LIMITATIONS", True))
    out: dict[str, dict[str, Any]] = {}
    for n, node in graph.nodes.items():
        cons, lims, ceiling, approval = [], [], "PASS", True
        for gate, nodes, ceil, appr in rules:
            if n not in nodes:
                continue
            did, d = _decision(decisions, gate)
            cons.append({"decision": did, "gate": gate, "decision_status": d.get("status"), "ceiling": ceil})
            lims.extend(f"{did}: {x}" for x in d.get("limitations", []))
            if CEILINGS.index(ceil) > CEILINGS.index(ceiling):
                ceiling = ceil
            approval = approval and appr
        if node["cp"] == FOUNDATION_CP:
            # CP00 kendi sahip kararıyla yönetilir: en fazla PASS_WITH_LIMITATIONS
            ceiling = "PASS_WITH_LIMITATIONS" if ceiling == "PASS" else ceiling
            cons = [c for c in cons if c["gate"] != "cross_crs"]
        out[n] = {"schema": SCHEMA, "node": n, "ceiling": ceiling, "approval_allowed": approval,
                  "constraints": cons, "required_limitations": lims}
    return out


def enforce(gate: Mapping[str, Any], status: str, approval: str, limitations: list[str]) -> list[str]:
    """Kapıyı uygular; ihlalde ``AcceptanceGateError``. Döner: zorunlu sınırlamalar eklenmiş liste."""
    if status in ACCEPTING and CEILINGS.index(status) < CEILINGS.index(gate["ceiling"]):
        raise AcceptanceGateError(f"status_exceeds_acceptance_ceiling:{gate['node']}:{status}>{gate['ceiling']}")
    if approval != "PENDING_OWNER_REVIEW" and approval != "OWNER_REJECTED" and not gate["approval_allowed"]:
        raise AcceptanceGateError(f"owner_approval_blocked_by_gate:{gate['node']}")
    return list(limitations) + [x for x in gate["required_limitations"] if x not in limitations]
