"""HEAT bağımlılık temeli (dependency basis) — tamamlanmış yürütmelerden ve güncel durumdan ürün düzeyinde bileşenler.

``stale.evaluate`` ikisini karşılaştırır. Temel kayıt yalnız yürütmenin kendi kanıtından (manifest-doğrulamalı
``evidence/results.json``, ``evidence/source_inventory.json``, ``run_summary.json``) ve git'teki kod/karar içeriğinden
türetilir; tahmin yoktur. Bilinmeyen bileşen ``None`` olarak kalır (STALE değerlendirmesinde ``unverifiable``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..checkpoints import CheckpointRegistry, decision_hashes
from .contracts import fingerprint, sha256_file

class BasisError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def _verified_json(run: Path, rel: str) -> Any:
    man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    e = next((f for f in man["files"] if f["path"] == rel), None)
    p = run / rel
    if e is None or not p.is_file() or sha256_file(p) != e["sha256"]:
        raise BasisError("run_artifact_integrity_failure", f"{run.name}/{rel}")
    return json.loads(p.read_text(encoding="utf-8"))


def manifest_sha(run: Path) -> str:
    return sha256_file(Path(run) / "manifest.json")


def presentation_identity() -> str | None:
    """Harita ürünlerinin sunum bileşeni; hesaplama sunum paketindedir (HEAT kartografi motoruna bağımlı değildir)."""
    from ..presentation.identity import presentation_identity as _pi
    return _pi()


def _pins(record_inputs: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in record_inputs:
        out[i["dataset_id"]] = {"version": i.get("dataset_version"), "content_id": i.get("content_id")}
    return out


# ---- CP00 ----------------------------------------------------------------------------------------------------------

def cp00_basis(run: Path, *, city_id: str, commit: str | None, reg: CheckpointRegistry | None = None) -> dict[str, Any]:
    reg = reg or CheckpointRegistry()
    run = Path(run)
    recs = _verified_json(run, "evidence/results.json")["records"]
    impl = reg.implementation_identity("CP00", city_id=city_id, commit=commit) if commit else None
    products = {}
    for name, spec in reg.products("CP00").items():
        sub = name.split(".", 1)[1]
        rec = next((r for r in recs if r["identity"]["subtask_id"] == sub), None)
        if rec is None:
            raise BasisError("cp00_family_record_missing", name)
        products[name] = {"result_id": rec["result_id"], "scientific_status": rec["scientific_status"],
                          "implementation": impl,
                          "decisions": decision_hashes(spec["decisions"], city_id, commit) if commit else
                          {d.replace("{city}", city_id): None for d in spec["decisions"]},
                          "sources": _pins(rec.get("inputs") or []), "upstream": {}}
    return {"checkpoint": "CP00", "run_id": run.name, "products": products}


def cp00_current(basis: Mapping[str, Any], *, city_id: str, source: Any | None,
                 reg: CheckpointRegistry | None = None) -> dict[str, Any]:
    reg = reg or CheckpointRegistry()
    impl = reg.implementation_identity("CP00", city_id=city_id)
    out = {}
    desc_cache: dict[str, Any] = {}
    for name, spec in reg.products("CP00").items():
        b = (basis.get("products") or {}).get(name) or {}
        srcs: dict[str, Any] | None = {}
        for ds in (b.get("sources") or {}):
            if source is None:
                srcs = None
                break
            if ds not in desc_cache:
                try:
                    d = source.descriptor(ds)
                    desc_cache[ds] = {"version": d.get("dataset_version") or d.get("version"),
                                      "content_id": (d.get("content") or {}).get("content_id")}
                except Exception:  # noqa: BLE001 — erişilemeyen kaynak: doğrulanamaz (STALE sayılmaz)
                    desc_cache[ds] = None
            if desc_cache[ds] is not None:
                srcs[ds] = desc_cache[ds]
        out[name] = {"implementation": impl, "decisions": decision_hashes(spec["decisions"], city_id),
                     "sources": srcs or {}, "upstream": {}}
    return {"checkpoint": "CP00", "products": out}


# ---- CP01 ----------------------------------------------------------------------------------------------------------

def item_digest(members: Mapping[str, Any]) -> str:
    return fingerprint({b: (m or {}).get("sha256") for b, m in sorted(members.items())})


HELD_OUT_PREFIXES = ("owner_excluded:", "pending_owner_evaluation:")


def cp01_basis(run: Path, *, city_id: str, reg: CheckpointRegistry | None = None,
               cp00_results: Mapping[str, str] | None = None,
               presentation_record: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``cp00_results``: CP00 aile → sonuç kimliği (yürütmenin kullandığı CP00 yürütmesinden).
    ``presentation_record``: yürütmenin ayrı sunum kaydı (normalizasyon + haritalar); yoksa bu iki ürün temelde yoktur."""
    reg = reg or CheckpointRegistry()
    run = Path(run)
    summary = _verified_json(run, "run_summary.json")
    inv = _verified_json(run, "evidence/source_inventory.json")
    mode = summary.get("production_mode", "pilot")
    commit = (summary.get("git") or {}).get("commit")
    impl = summary.get("implementation") or (reg.implementation_identity("CP01", city_id=city_id, commit=commit)
                                             if commit else None)
    decisions_rec = summary.get("decisions") or {}
    items = {s["product_id"]: item_digest(s["members"]) for s in inv["scenes"]}
    held = sorted(s["product_id"] for s in inv["scenes"]
                  if any(str(x).startswith(HELD_OUT_PREFIXES) for x in s.get("exclusion_reasons") or []))
    ds = inv["dataset"]
    sources = {ds["dataset_id"]: {"version": ds["dataset_version"], "content_id": ds["content_id"]}}
    params = fingerprint({"method_sha256": summary.get("method_sha256"), "mode": mode})
    cp00 = dict(cp00_results or {})
    cp00.setdefault("CP00.grids", (summary.get("cp00") or {}).get("grid_result_id"))
    products: dict[str, Any] = {}
    for name, spec in reg.products("CP01").items():
        refs = [d.replace("{city}", city_id) for d in spec["decisions"]]
        dec = {r: decisions_rec.get(r) for r in refs} if decisions_rec else \
            (decision_hashes(spec["decisions"], city_id, commit) if commit else {r: None for r in refs})
        up = {u: (cp00.get(u) if u.startswith("CP00.") else "run") for u in spec["upstream"]}
        p: dict[str, Any] = {"decisions": dec, "upstream": up}
        pin = (presentation_record or {}).get("inputs") or {}
        if name == "CP01.maps":
            if not pin:
                continue
            p["presentation"] = pin.get("presentation")
        elif name == "CP01.display_normalization":
            if not pin:
                continue
            p.update({"implementation": pin.get("normalization_implementation"), "items": items, "held_out": held,
                      "sources": sources})
        else:
            p.update({"implementation": impl, "sources": sources, "parameters": params,
                      "grid": summary.get("grid_id"), "items": items, "held_out": held})
        products[name] = p
    return {"checkpoint": "CP01", "run_id": run.name, "production_mode": mode, "products": products}


def cp01_current(basis: Mapping[str, Any], *, city_id: str, source: Any | None, cp00_current_results: Mapping[str, str],
                 grid_id: str | None, reg: CheckpointRegistry | None = None) -> dict[str, Any]:
    """Güncel durum. ``source`` None ise kaynak/sahne bileşenleri ``None`` (doğrulanamaz) kalır."""
    from . import cp01
    from .cp00 import load_city

    reg = reg or CheckpointRegistry()
    cfg = load_city(city_id)["cp01"]
    impl = reg.implementation_identity("CP01", city_id=city_id)
    norm_impl = reg.implementation_identity("CP01", city_id=city_id, modules_key="normalization_modules")
    mode = basis.get("production_mode", "pilot")
    params = fingerprint({"method_sha256": fingerprint(cp01.method_config()), "mode": mode})
    sources = items = held = None
    if source is not None:
        try:
            ds_id = load_city(city_id)["sources"][cfg["source_role"]]["datasets"][0]
            desc = source.descriptor(ds_id, cfg["dataset_version"])
            sources = {ds_id: {"version": desc.get("dataset_version") or desc.get("version"),
                               "content_id": (desc.get("content") or {}).get("content_id")}}
            coll = source.collection(ds_id, cfg["dataset_version"])
            items, recs = {}, []
            for it in coll.get("items", []):
                full = source.collection_item(ds_id, it["item_id"], cfg["dataset_version"])
                pid = full["item"].get("product_id")
                members = {a.get("band_code"): {"sha256": a.get("sha256")} for a in full.get("assets", [])
                           if a.get("band_code") in cp01.MEMBERS}
                items[pid] = item_digest(members)
                recs.append({"product_id": pid, "observation_id": cp01.observation_identity(full),
                             "members": members, "eligible": True, "exclusion_reasons": []})
            if mode == "production":
                cp01.apply_owner_exclusions(recs, cp01.load_cp01_decisions(city_id), strict=False)
            held = sorted(r["product_id"] for r in recs
                          if any(str(x).startswith(HELD_OUT_PREFIXES) for x in r["exclusion_reasons"]))
        except Exception:  # noqa: BLE001 — DATA erişilemez: doğrulanamaz, STALE sayılmaz
            sources = items = held = None
    pres = presentation_identity()
    out: dict[str, Any] = {}
    for name, spec in reg.products("CP01").items():
        dec = decision_hashes(spec["decisions"], city_id)
        up = {u: (cp00_current_results.get(u) if u.startswith("CP00.") else "run") for u in spec["upstream"]}
        p: dict[str, Any] = {"decisions": dec, "upstream": up}
        if name == "CP01.maps":
            p["presentation"] = pres
        elif name == "CP01.display_normalization":
            p.update({"implementation": norm_impl, "items": items, "held_out": held, "sources": sources or {}})
        else:
            p.update({"implementation": impl, "sources": sources or {}, "parameters": params, "grid": grid_id,
                      "items": items, "held_out": held})
        out[name] = p
    return {"checkpoint": "CP01", "products": out}
