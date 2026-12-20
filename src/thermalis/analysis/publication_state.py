"""Kabul edilmiş checkpoint sonuçlarının YAYIN DURUMU — okuma anında türetilir, hiçbir yerde sabit yazılmaz.

Kaynaklar (yalnız okuma):
* Kabul kaydı girdisi: bilimsel kabul (``state``, ``owner_decision``) ve yayın KAYITLARI (``publications[]``).
  Girdideki ``publication_status`` alanı kayıt anında dondurulmuş tarihsel bir değerdir (belgelenmiş sözleşme); güncel
  durum olarak KULLANILMAZ, ``publication_status_at_registration`` adıyla ayrıca gösterilir.
* DATA otoritesi: türetilmiş sürüm listesi (``/api/data/v1/derived`` ile aynı içerik; kabuk tarafından enjekte edilir) —
  defterden gelen sürüm durumu (``authorized_current`` / ``superseded`` / ``stale`` / ``historical`` / ``revoked``).

Ayrımlar korunur: bilimsel kabul ≠ yayın kaydı ≠ sürüm durumu ≠ girdi olarak kullanılabilirlik. Kabulden yayın
ÇIKARILMAZ; kaynaklar çelişirse veya DATA otoritesi okunamazsa durum ``unverified`` olur (asla "yayımlandı" ya da
"yetkisiz" tahmini yapılmaz). Depolama sağlayıcısı/kova/önek bilgisi çıktıya konmaz.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Iterable

STATES = ("published_current", "published_superseded", "published_stale", "revoked", "not_published", "unverified",
          "no_accepted_result")
ACCEPTED_ENTRY_STATES = ("owner_accepted", "accepted_with_limitations")
_RELEASE_TO_STATE = {"authorized_current": "published_current", "superseded": "published_superseded",
                     "stale": "published_stale", "revoked": "revoked"}
_PRECEDENCE = ("revoked", "published_stale", "published_current", "published_superseded")
_REF_RE = re.compile(r"(?P<rel>[A-Za-z0-9_./-]{1,300})#sha256=(?P<sha>[0-9a-f]{64})")
_PUB_KEYS = ("dataset_id", "version", "release_id", "published_at")
_REL_KEYS = ("dataset_id", "version", "release_id", "status", "committed_at", "access_class", "authorized_input")


def _matches(rel: dict[str, Any], analysis_id: str, checkpoint: str, city_id: str) -> bool:
    return (rel.get("analysis_id") == analysis_id and rel.get("checkpoint") == checkpoint
            and rel.get("city_id") == city_id)


def canonical_dataset_id(analysis_id: str, checkpoint: str, city_id: str) -> str:
    """Checkpoint'in kanonik türetilmiş koleksiyon kimliği (``THERMALIS_DERIVED/<ANALİZ>_<CP>/<ŞEHİR>``).

    ``city_id`` API'de ``[a-z][a-z0-9_]`` ile doğrulanır (ASCII; Türkçe büyük harf tuzağı yok)."""
    return f"THERMALIS_DERIVED/{analysis_id}_{checkpoint}/{city_id.upper()}"


def _problem_scope(problem: dict[str, Any]) -> str | None:
    """Doğrulanamayan yansının veri kümesi kimliği; güvenle belirlenemiyorsa None (kapsamlanamaz)."""
    ref = problem.get("release_ref")
    if isinstance(ref, str) and "@" in ref:
        return ref.split("@", 1)[0]
    loc = problem.get("location")  # kabuk API'si bu alanı çıkarır; yalnız iç kullanımda bulunur
    if isinstance(loc, str):
        parts = [p for p in loc.replace("\\", "/").split("/") if p]
        if len(parts) == 3:
            return f"THERMALIS_DERIVED/{parts[0]}/{parts[1]}"
    return None


def derive_publication_state(entry: dict[str, Any] | None, releases: Iterable[dict[str, Any]] | None, *,
                             analysis_id: str, checkpoint: str, city_id: str) -> dict[str, Any]:
    """Tek checkpoint'in güncel girdisi için yayın durumu.

    ``entry``: kabul kaydındaki GÜNCEL girdi (yoksa None). ``releases``: DATA türetilmiş sürüm listesi; DATA otoritesi
    okunamadıysa None. Dönüş: ``{"state", "records", "release", "mismatches", "authority", "publication_status_at_registration"}``.
    """
    out: dict[str, Any] = {"state": "unverified", "records": [], "release": None, "mismatches": [],
                           "authority": "data_ledger" if releases is not None else "unavailable",
                           "publication_status_at_registration": (entry or {}).get("publication_status")}
    if entry is None or entry.get("state") not in ACCEPTED_ENTRY_STATES:
        out["state"] = "no_accepted_result"
        return out
    records = [{k: p.get(k) for k in _PUB_KEYS} for p in (entry.get("publications") or []) if isinstance(p, dict)]
    out["records"] = records
    if releases is None:
        out["mismatches"].append("data_authority_unavailable")
        return out
    rels = list(releases)
    mine = [r for r in rels if "problem" not in r and _matches(r, analysis_id, checkpoint, city_id)]
    ds_ids = ({r["dataset_id"] for r in mine} | {p["dataset_id"] for p in records if p.get("dataset_id")}
              | {canonical_dataset_id(analysis_id, checkpoint, city_id)})
    # Doğrulanamayan yansı yayın OLMADIĞINA kanıt değildir: bu checkpoint'e ait olan ya da hangi veri kümesine ait
    # olduğu güvenle belirlenemeyen her sorun kapalı-başarısız ``unverified`` yapar (``not_published`` denmez).
    for r in rels:
        if "problem" not in r:
            continue
        scope = _problem_scope(r)
        if scope is None:
            out["mismatches"].append("release_problem_unscoped")
        elif scope in ds_ids:
            out["mismatches"].append("release_unverifiable")
    by_id = {r.get("release_id"): r for r in mine}
    matched: list[dict[str, Any]] = []
    for p in records:
        r = by_id.get(p.get("release_id"))
        if r is None:
            out["mismatches"].append("record_without_release")
            continue
        if (r.get("acceptance") or {}).get("entry_id") != entry.get("entry_id"):
            out["mismatches"].append("release_bound_to_other_entry")
            continue
        if (r.get("dataset_id"), r.get("version")) != (p.get("dataset_id"), p.get("version")):
            out["mismatches"].append("record_release_identity_mismatch")
            continue
        matched.append(r)
    recorded = {p.get("release_id") for p in records}
    for r in mine:
        if (r.get("acceptance") or {}).get("entry_id") == entry.get("entry_id") and r.get("release_id") not in recorded:
            out["mismatches"].append("release_without_registry_record")
    if out["mismatches"]:
        out["mismatches"] = sorted(set(out["mismatches"]))
        return out
    if not matched:
        out["state"] = "not_published"
        return out
    states = []
    for r in matched:
        s = _RELEASE_TO_STATE.get(r.get("status"))
        if s is None:  # historical / unverified / bilinmeyen: yayın kaydıyla çelişir
            out["mismatches"].append(f"release_status_{r.get('status') or 'missing'}")
        states.append((s, r))
    if out["mismatches"]:
        return out
    state, rel = min(states, key=lambda x: _PRECEDENCE.index(x[0]))
    out["state"] = state
    out["release"] = {k: rel.get(k) for k in _REL_KEYS}
    out["release"]["restriction_gates"] = len(rel.get("gates") or [])
    return out


def owner_limitations(entry: dict[str, Any] | None, analysis_root: Path) -> dict[str, Any]:
    """Sahip kararındaki sınırlılıklar (kayıt notlarından AYRI) + karar kaydının SHA-256 doğrulaması.

    ``verification``: ``verified`` | ``sha_mismatch`` | ``record_missing`` | ``unresolvable_ref`` | ``no_decision``.
    """
    dec = (entry or {}).get("owner_decision") or {}
    lims = list(dec.get("limitations") or [])
    ref = dec.get("decision_ref")
    if not dec:
        return {"limitations": [], "verification": "no_decision"}
    m = _REF_RE.fullmatch(ref or "")
    if not m or ".." in m["rel"].split("/"):
        return {"limitations": lims, "verification": "unresolvable_ref"}
    root = Path(analysis_root).resolve()
    p = (root / m["rel"]).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        return {"limitations": lims, "verification": "record_missing"}
    ok = hashlib.sha256(p.read_bytes()).hexdigest() == m["sha"]
    return {"limitations": lims, "verification": "verified" if ok else "sha_mismatch"}
