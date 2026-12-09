"""Çalışma zamanı STALE değerlendirmesi — ürün düzeyinde, geçişli, açık gerekçeli.

Girdi: bir sonucun kayıtlı **bağımlılık temeli** (``basis``) ve aynı biçimde hesaplanmış **güncel durum** (``current``).
Her ikisi de ``{"products": {ürün: bileşenler}}`` yapısındadır; bileşenler:

* ``implementation`` {sha256, files}: hesap modülleri (ürünün checkpoint'ine ait; başka checkpoint'in modülü girmez)
* ``decisions`` {ref: içerik özeti}: ürünün bağlı olduğu sahip kararları
* ``sources`` {dataset_id: {version, content_id}}: yalnız ürünün KULLANDIĞI veri setleri (ilgisiz koleksiyon girmez)
* ``items`` {ürün_kimliği: üye özeti} + ``held_out`` [..]: sahne kümesi ve üye içerikleri (koleksiyon ürünleri)
* ``parameters`` özet; ``grid`` kimlik; ``presentation`` özet (yalnız sunum ürünleri)
* ``upstream`` {ürün: sonuç/girdi kimliği}

Bayatlık gerekçe kodları: ``method_implementation_changed``, ``owner_decision_changed``, ``source_version_changed``,
``source_content_changed``, ``scene_added``, ``scene_removed``, ``member_content_changed``, ``parameters_changed``,
``spatial_grid_contract_changed``, ``presentation_config_changed``, ``upstream_changed``, ``upstream_stale``.
Bilinmeyen (kaydı olmayan) bileşen bayatlık sayılmaz; ``unverifiable`` olarak ayrıca raporlanır (uydurma yok).
"""

from __future__ import annotations

from typing import Any, Mapping


def _diff_files(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def compare_product(name: str, basis: Mapping[str, Any], cur: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    reasons: list[dict[str, Any]] = []
    unverifiable: list[str] = []

    def r(code: str, detail: Any = None) -> None:
        reasons.append({"product": name, "code": code, "detail": detail})

    bi, ci = basis.get("implementation"), cur.get("implementation")
    if bi and ci:
        if bi.get("sha256") is None or ci.get("sha256") is None:
            unverifiable.append("implementation")
        elif bi["sha256"] != ci["sha256"]:
            r("method_implementation_changed", _diff_files(bi.get("files") or {}, ci.get("files") or {}))
    for ref, h in (basis.get("decisions") or {}).items():
        c = (cur.get("decisions") or {}).get(ref, "__absent__")
        if h is None or c is None:
            unverifiable.append(f"decision:{ref}")
        elif c != h:
            r("owner_decision_changed", ref)
    for ref in sorted(set(cur.get("decisions") or {}) - set(basis.get("decisions") or {})):
        r("owner_decision_changed", ref)
    for ds, b in (basis.get("sources") or {}).items():
        c = (cur.get("sources") or {}).get(ds)
        if c is None:
            unverifiable.append(f"source:{ds}")
            continue
        if b.get("version") != c.get("version"):
            r("source_version_changed", {"dataset_id": ds, "from": b.get("version"), "to": c.get("version")})
        elif b.get("content_id") and c.get("content_id") and b["content_id"] != c["content_id"]:
            r("source_content_changed", {"dataset_id": ds})
    if "items" in basis:
        bi_, ci_ = basis.get("items") or {}, cur.get("items")
        if ci_ is None:
            unverifiable.append("items")
        else:
            added = sorted(set(ci_) - set(bi_))
            removed = sorted(set(bi_) - set(ci_))
            changed = sorted(k for k in set(bi_) & set(ci_) if bi_[k] != ci_[k])
            if added:
                r("scene_added", added)
            if removed:
                r("scene_removed", removed)
            if changed:
                r("member_content_changed", changed)
            bh, ch = sorted(basis.get("held_out") or []), sorted(cur.get("held_out") or [])
            if bh != ch and cur.get("held_out") is not None:
                r("owner_decision_changed", {"held_out_from": bh, "held_out_to": ch})
    for key, code in (("parameters", "parameters_changed"), ("grid", "spatial_grid_contract_changed"),
                      ("presentation", "presentation_config_changed")):
        if key in basis:
            if cur.get(key) is None or basis[key] is None:
                unverifiable.append(key)
            elif basis[key] != cur[key]:
                r(code, {"from": basis[key], "to": cur[key]})
    for up, rid in (basis.get("upstream") or {}).items():
        c = (cur.get("upstream") or {}).get(up)
        if c is None or rid is None:
            unverifiable.append(f"upstream:{up}")
        elif c != rid:
            r("upstream_changed", {"product": up, "from": rid, "to": c})
    return reasons, unverifiable


def evaluate(basis: Mapping[str, Any], current: Mapping[str, Any], *,
             upstream_stale: Mapping[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Ürün düzeyinde bayatlık. ``upstream_stale``: başka checkpoint'lerin bayat ürünleri {ürün: gerekçeler}
    (geçişlilik için). Döner: {stale, products: {ürün: {stale, reasons, unverifiable}}, reasons}."""
    prods: dict[str, Any] = basis.get("products") or {}
    cur_p: dict[str, Any] = current.get("products") or {}
    ext = dict(upstream_stale or {})
    out: dict[str, dict[str, Any]] = {}
    pending = list(prods)
    guard = 0
    while pending and guard < 1000:
        guard += 1
        name = pending.pop(0)
        deps = list((prods[name].get("upstream") or {}).keys())
        if any(d in prods and d not in out for d in deps):
            pending.append(name)
            continue
        reasons, unver = compare_product(name, prods[name], cur_p.get(name) or {})
        for d in deps:
            src = out.get(d, {}).get("reasons") if d in prods else ext.get(d)
            if src:
                reasons.append({"product": name, "code": "upstream_stale", "detail": {"product": d,
                                "codes": sorted({x["code"] for x in src})}})
        out[name] = {"stale": bool(reasons), "reasons": reasons, "unverifiable": unver}
    all_r = [x for v in out.values() for x in v["reasons"]]
    return {"stale": bool(all_r), "products": out, "reasons": all_r}
