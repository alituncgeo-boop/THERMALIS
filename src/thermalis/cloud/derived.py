"""Kalıcı türetilmiş bilimsel veri sürümleri (``THERMALIS_DERIVED/<AİLE>/<YER>``).

Mevcut DATA altyapısını kullanır: yayın protokolü (``objectstore.publication``: yalnız-oluştur, tam geri okuma,
``_COMMIT.json`` en son; türetilmiş sürümler için v2 işaret ve başvurular), bulut defteri (``ledger``), operatör
yetkisi (``grants``), SHA adresli önbellek (``objectstore.cache``). Yeni platform yoktur.

Ayrımlar
* Kaynak veri ``releases/`` altında, türetilmiş bilimsel veri ``derived/`` altında; kök kimlikten türetilir.
* Paket içi bileşen sınıfları (``payload/<sınıf>/…``): ``scientific`` (bilimsel sonuçlar), ``archive_figures``
  (gözlem arşivi figürleri) ve ``records`` (kanıt/karar belgeleri). Yetkili yayın figürleri bu koleksiyon türüne
  girmez (``publication_figures`` ayrı tür; burada reddedilir).
* Kimlikler: koleksiyon (``dataset_id``), bilimsel sonuç (``derived.json → identities``), sunum
  (``identities.presentation_ids``), sürüm (``release_id`` = işaretin kanonik SHA-256'sı).

Geçişler (her biri eşgüçlü ve kurtarılabilir; aynı ``operation_id`` ile yeniden çalıştırma veya
:func:`reconcile` eksik adımı tamamlar):
  1. commit (``publish_release``)  2. defter: saklama tutmaları + durum  3. katalog girdisi  4. yerel yansı.
Durum ve tutmalar **commit'li kayıtlardan deterministik** türetilir: uzlaştırma, işaretlenmiş kabulün ötesinde
hiçbir şeyi yetkilendiremez. Durum kaydı olmayan commit'li sürüm ``unverified`` görünür ve analiz girdisi olamaz.

Okuyucular (yerel ``LocalBackend`` ve uzak R2 için aynı yol) kapalı-başarısızdır: yansı/işaret/kayıt SHA'ları
tutmazsa, durum ``authorized_current`` değilse (analiz girdisi), erişim yetkisi yoksa, başvuru hedefi commit'li
değilse, kapı okunamaz/bilinmeyen türdeyse veya uygulanamıyorsa veri verilmez.
"""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..objectstore.base import ObjectStore
from ..objectstore.errors import AlreadyExists, NotFound, PublicationError, PublicationNotAuthorized, StorageError
from ..objectstore.keys import validate_key
from ..objectstore.publication import (ACCESS_RANK, COMMIT_NAME, DERIVED_ID_PATTERN, DERIVED_ROOT, PublicationPolicy,
                                       ReleaseFile, ReleaseReference, _validate_commit, commit_bytes_for_mirror,
                                       committed_releases, is_derived,
                                       publish_release, read_commit, release_id, release_prefix)
from ..storage import read_json, write_json_atomic
from . import ledger

DERIVED_SCHEMA = "thermalis.derived-release/1"
GATES_SCHEMA = "thermalis.derived-gates/1"
STATUS_SCHEMA = "thermalis.derived-status/1"
HOLD_SCHEMA = "thermalis.retention-hold/1"
CATALOG_ENTRY_SCHEMA = "thermalis.derived-catalog-entry/1"
LOCATION_SCHEMA = "thermalis.derived-location/1"
CATALOG_DERIVED = "catalog/derived/"
COMPONENT_CLASSES = ("scientific", "archive_figures", "records")
ACCEPTED_STATES = ("owner_accepted", "accepted_with_limitations")
STATUSES = ("authorized_current", "superseded", "stale", "historical", "revoked")
# ``historical`` (hiç kabul edilmemiş) ``superseded``dan önce gelir: yerini alma kabulsüz sürümü yetkilendiremez.
_PRECEDENCE = {"revoked": 4, "stale": 3, "historical": 2, "superseded": 1, "authorized_current": 0}
ENFORCEMENTS = ("exclude_cells", "not_authorized_input", "comparison_restricted")
PURPOSES = ("analysis_input", "archive")
RESTRICTIONS_SCHEMA = "thermalis.derived-restrictions/1"
REGIME_IDS = ("A", "B", "C")
# Karşılaştırma kapısı altındaki üyeler için hiçbir koşulda izin verilmeyen kullanımlar (sahip kararı CP02-FINALIZATION-01)
FORBIDDEN_USES = ("trend", "physical_change", "causal_attribution")
COMPARISON_USES = ("descriptive_comparison",) + FORBIDDEN_USES
LOCATION_NAME = "DERIVED_LOCATION.json"
OPEN_ACCESS = ("SYNTHETIC", "PUBLIC")


class DerivedError(Exception):
    def __init__(self, code: str, detail: Any = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _segments(dataset_id: str) -> list[str]:
    if not DERIVED_ID_PATTERN.match(dataset_id or ""):
        raise DerivedError("invalid_derived_dataset_id", dataset_id)
    return dataset_id.split("/")[1:]


def catalog_entry_key(dataset_id: str, version: str) -> str:
    return validate_key(CATALOG_DERIVED + "/".join(_segments(dataset_id)) + f"/{version}.json")


def mirror_root(data_root: Path) -> Path:
    from ..data import catalog

    return catalog.data_dir(data_root) / "_cloud" / "derived"


def mirror_folder(data_root: Path, dataset_id: str, version: str) -> Path:
    segs = _segments(dataset_id)  # yalnız THERMALIS_DERIVED kimlikleri
    try:
        release_prefix(dataset_id, version)  # sürüm biçimi doğrulaması
    except (PublicationError, ValueError):
        raise DerivedError("invalid_derived_version", version) from None
    return mirror_root(data_root).joinpath(*segs, version)


# ---- kayıtlar ve kapılar -----------------------------------------------------------------------------------------
def parse_gates(raw: bytes, records: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    """``gates.json``'u katı biçimde okur. Bilinmeyen tür, eksik alan veya SHA uyuşmazlığı → hata (kapalı-başarısız)."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DerivedError("derived_gates_unreadable") from None
    if not isinstance(data, dict) or data.get("schema") != GATES_SCHEMA or not isinstance(data.get("gates"), list):
        raise DerivedError("derived_gates_unreadable")
    ids = set()
    for g in data["gates"]:
        if not isinstance(g, dict) or not g.get("id") or g.get("enforcement") not in ENFORCEMENTS \
                or not isinstance(g.get("applies_to"), list) or not g["applies_to"] \
                or not all(isinstance(p, str) and p for p in g["applies_to"]) or g["id"] in ids:
            raise DerivedError("derived_gate_unsupported", g.get("id") if isinstance(g, dict) else None)
        ids.add(g["id"])
        if g["enforcement"] == "exclude_cells":
            cells = g.get("cells") or {}
            if g.get("key") != "stem" or not str(cells.get("path", "")).startswith("records/") or len(cells.get("sha256") or "") != 64:
                raise DerivedError("derived_gate_unsupported", g["id"])
            if records is not None:
                name = cells["path"][len("records/"):]
                if name not in records or _sha(records[name]) != cells["sha256"]:
                    raise DerivedError("derived_gate_cells_missing", g["id"])
        if g["enforcement"] == "comparison_restricted":
            rs = g.get("restrictions") or {}
            # yalnız açık üye yolları (joker yok): her kapsanan üyenin kendi kısıt kaydı olmalıdır
            if not str(rs.get("path", "")).startswith("records/") or len(rs.get("sha256") or "") != 64 \
                    or any(any(c in p for c in "*?[") for p in g["applies_to"]):
                raise DerivedError("derived_gate_unsupported", g["id"])
            if records is not None:
                name = rs["path"][len("records/"):]
                if name not in records or _sha(records[name]) != rs["sha256"]:
                    raise DerivedError("derived_gate_restrictions_missing", g["id"])
                body = parse_restrictions(records[name], g["id"])
                if set(body["members"]) != set(g["applies_to"]):
                    raise DerivedError("derived_gate_restrictions_mismatch", g["id"])
    return data["gates"]


def parse_restrictions(raw: bytes, gate_id: str = "") -> dict[str, Any]:
    """Karşılaştırma kısıt kaydını katı biçimde okur (``thermalis.derived-restrictions/1``). Eksik/bilinmeyen alan →
    hata. Üye kaydı: ``regimes_present`` (boş olmayan liste), ``trend_permitted`` ve
    ``physical_change_inference_permitted`` (False olmalı)."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DerivedError("derived_restrictions_unreadable", gate_id) from None
    if not isinstance(body, dict) or body.get("schema") != RESTRICTIONS_SCHEMA or not isinstance(body.get("members"), dict) \
            or not body["members"] or not isinstance(body.get("v4_status"), dict):
        raise DerivedError("derived_restrictions_unreadable", gate_id)
    for rel, m in body["members"].items():
        if not isinstance(m, dict) or not isinstance(m.get("regimes_present"), list) or not m["regimes_present"] \
                or m.get("trend_permitted") is not False or m.get("physical_change_inference_permitted") is not False:
            raise DerivedError("derived_restrictions_unreadable", f"{gate_id}:{rel}")
    return body


def comparison_decision(v4_status: dict[str, Any], a: dict[str, Any] | None, b: dict[str, Any] | None,
                        use: str = "descriptive_comparison") -> dict[str, Any]:
    """İki kısıtlı ürünün birlikte kullanım kararı (saf; kapalı başarısızlık).

    * ``trend`` / ``physical_change`` / ``causal_attribution`` → her zaman yasak.
    * ``descriptive_comparison`` → yalnız iki ürünün birleşik rejim kümesindeki HER rejim çifti V4 ``PASS`` ise izinli;
      eksik kayıt, bilinmeyen rejim, değerlendirilmemiş çift → yasak. İzin, tutarlılıkla nitelenmiş betimlemedir;
      eğilim veya nedensel değişim değildir."""
    if use not in COMPARISON_USES:
        return {"permitted": False, "reason": "use_unknown", "use": use}
    if use in FORBIDDEN_USES:
        return {"permitted": False, "reason": "use_forbidden", "use": use}
    for x in (a, b):
        if not isinstance(x, dict) or not isinstance(x.get("regimes_present"), list) or not x["regimes_present"]:
            return {"permitted": False, "reason": "restrictions_missing", "use": use}
    regs = sorted(set(a["regimes_present"]) | set(b["regimes_present"]))
    if any(r not in REGIME_IDS for r in regs):
        return {"permitted": False, "reason": "regime_unknown", "regimes": regs, "use": use}
    pairs = {f"{y}-{x}": (v4_status or {}).get(f"{y}-{x}", "NOT_EVALUATED")
             for i, x in enumerate(regs) for y in regs[i + 1:]}
    bad = sorted(p for p, s in pairs.items() if s != "PASS")
    return {"permitted": not bad, "reason": None if not bad else "regime_pair_not_v4_pass", "regimes": regs,
            "pair_status": pairs, "failing_pairs": bad, "use": use,
            "note": "a permitted comparison is consistency-qualified description only; never trend or causal change"}


def gates_for(gates: list[dict[str, Any]], relpath: str) -> list[dict[str, Any]]:
    return [g for g in gates if any(fnmatch.fnmatchcase(relpath, p) for p in g["applies_to"])]


def validate_records(dataset_id: str, version: str, records: dict[str, bytes], relpaths: list[str]) -> dict[str, Any]:
    """Türetilmiş sürüm kayıtlarını yayından önce denetler; ``derived.json`` içeriğini döndürür."""
    if not is_derived(dataset_id):
        raise DerivedError("not_a_derived_dataset", dataset_id)
    try:
        derived = json.loads(records["derived.json"].decode("utf-8"))
        version_rec = json.loads(records["version.json"].decode("utf-8"))
        json.loads(records["lineage.json"].decode("utf-8"))
    except KeyError as exc:
        raise DerivedError("derived_record_missing", str(exc)) from None
    except (UnicodeDecodeError, ValueError):
        raise DerivedError("derived_record_unreadable") from None
    if derived.get("schema") != DERIVED_SCHEMA or (derived.get("dataset_id"), derived.get("version")) != (dataset_id, version) \
            or (version_rec.get("dataset_id"), version_rec.get("version")) != (dataset_id, version):
        raise DerivedError("derived_record_identity_mismatch")
    if derived.get("kind") != "scientific_derived":
        raise DerivedError("derived_kind_not_supported", derived.get("kind"))  # yayın figürleri ayrı tür
    for key in ("analysis_id", "checkpoint", "city_id", "acceptance", "identities"):
        if not derived.get(key):
            raise DerivedError("derived_record_field_missing", key)
    acc = derived["acceptance"]
    if not acc.get("state") or not acc.get("decision_ref") or not acc.get("entry_id"):
        raise DerivedError("derived_acceptance_incomplete")
    for rel in relpaths:
        if rel.split("/", 1)[0] not in COMPONENT_CLASSES:
            raise DerivedError("derived_component_class_invalid", rel)
    parse_gates(records["gates.json"], records)
    return derived


# ---- defter: durum ve saklama tutmaları --------------------------------------------------------------------------
def _entry(stream: str, prefix: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return f"{prefix}-{ledger.content_id(body)}", body


def status_entry(commit: dict[str, Any], status: str, basis: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if status not in STATUSES:
        raise DerivedError("invalid_derived_status", status)
    return _entry("derived_status", "ds", {"schema": STATUS_SCHEMA, "dataset_id": commit["dataset_id"],
                                           "version": commit["version"], "release_id": release_id(commit),
                                           "status": status, "basis": basis})


def hold_entries(prefix: str, commit: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    rid = release_id(commit)
    out = []
    for target in (commit.get("retention") or {}).get("referenced_prefixes", []):
        keys = sorted(r["target_key"] for r in commit["references"] if r["target_prefix"] == target)
        out.append(_entry("retention_holds", "rh", {"schema": HOLD_SCHEMA, "holder_prefix": prefix, "holder_release_id": rid,
                                                      "target_prefix": target, "objects": len(keys),
                                                      "target_keys_sha256": _sha("\n".join(keys).encode("utf-8"))}))
    return out


def release_status(data_root: Path, dataset_id: str, version: str, rid: str,
                   rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Durum defterden: en yüksek öncelikli kayıt (iptal > bayat > tarihsel > yerini aldı > yetkili güncel).
    Bu sürüm için hiç kayıt yoksa ``unverified`` (analiz girdisi olamaz). ``rows`` verilmezse yerel yansı okunur
    (yalnız görüntüleme); veri kararları :class:`Authority` görünümüyle verilir."""
    source = ledger.entries(data_root, "derived_status") if rows is None else rows
    rows = [e for e in source
            if e.get("schema") == STATUS_SCHEMA and (e.get("dataset_id"), e.get("version"), e.get("release_id")) == (dataset_id, version, rid)
            and e.get("_ledger_id") == "ds-" + ledger.content_id({k: v for k, v in e.items() if k != "_ledger_id"})]
    accepted = any(r.get("status") == "authorized_current" for r in rows)
    if not accepted:  # ``superseded`` yalnız daha önce commit'li kabulle yetkilenmiş sürüm için anlamlıdır
        rows = [r for r in rows if r.get("status") != "superseded"]
    if not rows:
        return {"status": "unverified", "entries": [], "accepted": False}
    top = max(rows, key=lambda e: _PRECEDENCE.get(e.get("status"), 5))
    return {"status": top["status"], "basis": top.get("basis"), "entries": [r["_ledger_id"] for r in rows],
            "accepted": accepted}


def _valid_status_entry(eid: str, body: Any) -> bool:
    return isinstance(body, dict) and body.get("schema") == STATUS_SCHEMA and body.get("status") in STATUSES \
        and all(isinstance(body.get(k), str) and body.get(k) for k in ("dataset_id", "version", "release_id")) \
        and eid == "ds-" + ledger.content_id(body)


def _valid_authorization_entry(eid: str, body: Any) -> bool:
    from . import grants

    if not isinstance(body, dict) or body.get("id") != eid or not grants.is_well_formed(body):
        return False  # içerik kimliği tutsa bile yapısal olarak biçimsiz kayıt yetki vermez
    if body.get("schema") == grants.GRANT_SCHEMA:
        return eid == "grant-" + ledger.content_id(body)
    if body.get("schema") == grants.REVOKE_SCHEMA:
        return eid == "revoke-" + ledger.content_id(body) and isinstance(body.get("grant_id"), str)
    return False


def _verified_stream(store: ObjectStore | None, data_root: Path, stream: str, validate: Callable[[str, Any], bool],
                     code: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Paylaşılan defterde **listelenen** girdiler (yetkili) + yerel bekleyen girdiler.

    Her listelenen girdi için yerel kopya, deposunun kayıtlı SHA-256'sı ile kanonik içerik eşleşirse kullanılır; aksi
    halde nesne okunur, SHA-256 doğrulanır ve yerel yansı onarılır. Listeleme/okuma hatası, SHA uyuşmazlığı, biçimsiz
    veya içerik kimliği tutmayan girdi (uzak ya da bekleyen) → ``code`` ile karar verilmez (kapalı-başarısız).
    Yalnız yerelde bulunan, bekleyen olmayan kopyalar yetkili sayılmaz."""
    if store is None:
        raise DerivedError(code, "store_not_available")
    prefix = f"{ledger.PREFIX}{stream}/"
    folder = ledger.ledger_dir(data_root, stream)
    remote: dict[str, dict[str, Any]] = {}
    try:
        infos = list(store.list(prefix))
    except (StorageError, OSError) as exc:
        raise DerivedError(code, getattr(exc, "code", type(exc).__name__)) from None
    for info in infos:
        name = info.key[len(prefix):]
        if "/" in name or not name.endswith(".json"):
            raise DerivedError(code, f"unexpected_key:{info.key}")
        eid, local, body = name[: -len(".json")], folder / name, None
        if info.sha256 and local.is_file():
            try:
                candidate = json.loads(local.read_text(encoding="utf-8"))
                if _sha(ledger.canonical(candidate)) == info.sha256:
                    body = candidate
            except (OSError, ValueError):
                body = None
        if body is None:
            try:
                with store.open_read(info.key) as handle:
                    raw = handle.read()
            except (StorageError, OSError) as exc:
                raise DerivedError(code, getattr(exc, "code", type(exc).__name__)) from None
            if info.sha256 and _sha(raw) != info.sha256:
                raise DerivedError(code, f"sha256_mismatch:{eid}")
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise DerivedError(code, f"unreadable:{eid}") from None
            if validate(eid, body):
                write_json_atomic(local, body)  # bozuk/eksik yerel kopyayı onar
        if not validate(eid, body):
            raise DerivedError(code, f"malformed:{eid}")
        remote[eid] = body
    pending: dict[str, dict[str, Any]] = {}
    pfolder = ledger.pending_dir(data_root, stream)
    for path in sorted(pfolder.glob("*.json")) if pfolder.is_dir() else []:
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DerivedError(code, f"pending_unreadable:{path.stem}") from None
        if not validate(path.stem, body):
            raise DerivedError(code, f"pending_malformed:{path.stem}")
        pending[path.stem] = body
    return remote, pending


class Authority:
    """Bir veri kararı için yetkili görünüm (okuma veya başvurulu yayın başına bir kez kurulur).

    * Durum: paylaşılan defterde listelenen ``derived_status`` girdileri + yerel bekleyen **kısıtlayıcı** girdiler
      (``authorized_current`` dışındaki). Yalnız yerelde duran izin verici kayıt yetkili değildir.
    * Yetki: paylaşılan defterdeki operatör yetkileri/geri almaları + yerel bekleyen **geri almalar**.
    Çekilemeyen veya doğrulanamayan defter → ``derived_status_unverifiable`` / ``derived_authorization_unverifiable``."""

    def __init__(self, store: ObjectStore | None, data_root: Path) -> None:
        self.store, self.data_root = store, data_root
        self._status: list[dict[str, Any]] | None = None
        self._auth: list[dict[str, Any]] | None = None

    def status(self, dataset_id: str, version: str, rid: str) -> dict[str, Any]:
        if self._status is None:
            remote, pending = _verified_stream(self.store, self.data_root, "derived_status", _valid_status_entry,
                                               "derived_status_unverifiable")
            rows = dict(remote)
            for eid, body in pending.items():
                if body["status"] != "authorized_current":
                    rows.setdefault(eid, body)
            self._status = [{**b, "_ledger_id": eid} for eid, b in rows.items()]
        return release_status(self.data_root, dataset_id, version, rid, rows=self._status)

    def grant(self, *, dataset_id: str, version: str, operation: str, provider: str | None,
              bucket: str | None) -> dict[str, Any] | None:
        from . import grants

        if self._auth is None:
            remote, pending = _verified_stream(self.store, self.data_root, "authorizations", _valid_authorization_entry,
                                               "derived_authorization_unverifiable")
            rows = dict(remote)
            for eid, body in pending.items():
                if body.get("schema") == grants.REVOKE_SCHEMA:
                    rows.setdefault(eid, body)
            self._auth = [{**b, "_ledger_id": eid} for eid, b in rows.items()]
        # Türetilmiş sürümlerin doğrulanmış bir paket bildirim özeti yoktur: bildirim özetine bağlı kapsam bağlantısı
        # kurulamaz → o kapsam kapsamaz (kapalı-başarısız). Bağsız dataset/version kapsamı çalışmaya devam eder.
        return grants.find(self.data_root, dataset_id=dataset_id, version=version, operation=operation,
                           provider=provider, bucket=bucket, entries=self._auth, manifest_sha256=None,
                           require_manifest_binding=True)


def holds_on(data_root: Path, target_prefix: str) -> list[dict[str, Any]]:
    """Yerel defter yansısına göre bir öneki tutan sürümler (silme/süre sonu kuralı öncesi zorunlu denetim)."""
    return [e for e in ledger.entries(data_root, "retention_holds") if e.get("target_prefix") == target_prefix]


def mark_status(data_root: Path, commit: dict[str, Any], status: str, *, decided_by: str, reason: str,
                reference: str | None = None) -> str:
    """Sahip/sistem kararıyla durum ekler (ör. ``stale``, ``revoked``). Yalnız ekleme; sürüm değişmez."""
    if status == "authorized_current":
        raise DerivedError("authorization_only_from_committed_acceptance")
    if not decided_by or not reason:
        raise DerivedError("status_decision_identity_required")
    eid, body = status_entry(commit, status, {"decided_by": decided_by, "reason": reason, "reference": reference})
    ledger.record_local(data_root, "derived_status", eid, body)
    return eid


def _derived_from_store(store: ObjectStore, prefix: str, commit: dict[str, Any]) -> dict[str, Any]:
    obj = next(o for o in commit["objects"] if o["key"] == prefix + "records/derived.json")
    with store.open_read(obj["key"]) as handle:
        raw = handle.read()
    if _sha(raw) != obj["sha256"]:
        raise DerivedError("derived_record_does_not_match_commit", prefix)
    return json.loads(raw.decode("utf-8"))


def _deterministic_entries(store: ObjectStore, prefix: str, commit: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Commit'li kayıtlardan türeyen defter girdileri: tutmalar + (kabul edilmişse) yetkili durum + önceki sürümlerin
    yerini alma kayıtları. Aynı commit her zaman aynı girdileri üretir (eşgüçlü kurtarma)."""
    derived = _derived_from_store(store, prefix, commit)
    out = [("retention_holds", i, b) for i, b in hold_entries(prefix, commit)]
    acc = derived["acceptance"]
    basis = {"acceptance_entry": acc.get("entry_id"), "acceptance_state": acc.get("state"),
             "decision_ref": acc.get("decision_ref"),
             "derived_record_sha256": next(o["sha256"] for o in commit["objects"] if o["key"] == prefix + "records/derived.json")}
    if acc.get("state") in ACCEPTED_STATES:
        out.append(("derived_status", *status_entry(commit, "authorized_current", basis)))
        from ..data.catalog_index import version_sort_key

        base = prefix[: -len(commit["version"] + "/")]
        for p, c, problem in committed_releases(store, base):
            if not c or problem or c["version"] == commit["version"] or p.count("/") != prefix.count("/"):
                continue
            older = version_sort_key(c["version"]) < version_sort_key(commit["version"])
            c_accepted = _derived_from_store(store, p, c).get("acceptance", {}).get("state") in ACCEPTED_STATES
            if older and c_accepted:  # kabul edilmemiş eski sürüm ``historical`` kalır; yerini alma onu yetkilendirmez
                out.append(("derived_status", *status_entry(c, "superseded", {
                    "superseded_by": {"version": commit["version"], "release_id": release_id(commit)}})))
            elif not older and c_accepted:
                # sıra dışı yayın (geri doldurma/eşzamanlı): daha yeni kabul edilmiş sürüm varsa bu sürüm güncel değildir
                out.append(("derived_status", *status_entry(commit, "superseded", {
                    "superseded_by": {"version": c["version"], "release_id": release_id(c)}})))
    else:
        out.append(("derived_status", *status_entry(commit, "historical", {**basis, "reason": "acceptance_state_not_accepted"})))
    return out


# ---- yansı (katalog görünürlüğü) ---------------------------------------------------------------------------------
def _drop(folder: Path) -> None:
    import shutil

    for p in folder.rglob("*"):
        if p.is_file():
            try:
                os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
            except OSError:
                pass
    shutil.rmtree(folder, ignore_errors=True)


def mirror_release(store: ObjectStore, data_root: Path, prefix: str, commit: dict[str, Any], *, provider: str, bucket: str,
                   namespace: str = "") -> Path:
    """Commit'li türetilmiş sürümün tüm kayıtlarını (SHA doğrulamalı) ``_cloud/derived/…`` altına atomik yansıtır."""
    target = mirror_folder(data_root, commit["dataset_id"], commit["version"])
    root = mirror_root(data_root)
    root.mkdir(parents=True, exist_ok=True)
    staging = root / f".tmp-{uuid.uuid4().hex[:12]}"
    try:
        for obj in commit["objects"]:
            name = obj["key"][len(prefix):]
            if not name.startswith("records/"):
                continue
            with store.open_read(obj["key"]) as handle:
                data = handle.read()
            if len(data) != obj["size"] or _sha(data) != obj["sha256"]:
                raise DerivedError("mirrored_object_does_not_match_commit", obj["key"])
            dest = staging.joinpath(*name.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        raw = commit_bytes_for_mirror(store, prefix, commit)  # R2 baytları aynen (yeniden serileştirme yok)
        (staging / COMMIT_NAME).write_bytes(raw)
        write_json_atomic(staging / LOCATION_NAME, {
            "schema": LOCATION_SCHEMA, "provider": provider, "bucket": bucket, "namespace": namespace, "release_prefix": prefix,
            "commit_sha256": _sha(raw),
            "release_id": release_id(commit), "operation_id": commit["operation_id"], "access_class": commit["access_class"],
            "object_count": len(commit["objects"]), "reference_count": len(commit.get("references") or []),
            "total_bytes": sum(o["size"] for o in commit["objects"]),
            "synced_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        for p in staging.rglob("*"):
            if p.is_file():
                os.chmod(p, stat.S_IREAD)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _drop(target)
        os.replace(staging, target)
    finally:
        if staging.exists():
            _drop(staging)
    return target


def _catalog_entry(prefix: str, commit: dict[str, Any]) -> dict[str, Any]:
    return {"schema": CATALOG_ENTRY_SCHEMA, "dataset_id": commit["dataset_id"], "version": commit["version"],
            "release_prefix": prefix, "operation_id": commit["operation_id"], "release_id": release_id(commit)}


def _ensure_catalog_entry(store: ObjectStore, prefix: str, commit: dict[str, Any]) -> str:
    key = catalog_entry_key(commit["dataset_id"], commit["version"])
    body = _catalog_entry(prefix, commit)
    data = (json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    try:
        store.put_bytes(key, data, create_only=True, operation_id=commit["operation_id"])
        return "written"
    except AlreadyExists:
        with store.open_read(key) as handle:
            if json.loads(handle.read().decode("utf-8")) == body:
                return "exists"
        raise DerivedError("derived_catalog_entry_conflict", key) from None


def _complete(store: ObjectStore, data_root: Path, prefix: str, commit: dict[str, Any], *, provider: str, bucket: str,
              namespace: str) -> dict[str, Any]:
    """Commit sonrası geçişler (2–4). Her biri eşgüçlü; yarıda kalırsa yeniden çağrı tamamlar."""
    out: dict[str, Any] = {}
    for stream, eid, body in _deterministic_entries(store, prefix, commit):
        ledger.record_local(data_root, stream, eid, body)
    try:
        out["ledger"] = ledger.push_pending(store, data_root)
        out["ledger_state"] = "pushed" if not out["ledger"]["conflicts"] else "conflicts"
    except StorageError as exc:  # defter yerelde bekler; sonraki eşitleme veya uzlaştırma iter
        out["ledger_state"] = f"pending:{exc.code}"
    out["catalog_entry"] = _ensure_catalog_entry(store, prefix, commit)
    mirror_release(store, data_root, prefix, commit, provider=provider, bucket=bucket, namespace=namespace)
    out["mirror"] = "ok"
    return out


# ---- başvuru hedefi koruması (yayında ve her okumada) ------------------------------------------------------------
# Başvuru hedefi durum politikası (türetilmiş hedef; tüketim anında defterden, yayından sonra değişen durum dahil):
#   analiz girdisi: hedef ``authorized_current`` veya ``superseded`` olmalı (aynı içeriğin meşru yeniden kullanımı;
#   yerini alma bir geçersizlik değildir); ``stale``/``historical``/``unverified`` → ret; ``revoked`` her amaçta ret.
#   arşiv: ``revoked`` dışında verilir, hedef durumu sonuçta açıkça bildirilir.
REFERENCE_INPUT_STATUSES = ("authorized_current", "superseded")


def _guard_target(store: ObjectStore, auth: Authority, tc: dict[str, Any], target_prefix: str, target_key: str, *,
                  provider: str | None, bucket: str | None, purpose: str = "analysis_input") -> str | None:
    """Başvuru, hedefin kendi yetki, kapı ve durumunu aşamaz: kısıtlı hedef, **hedef** sürüm için etkin
    ``scientific_analysis_internal`` yetkisi ister; türetilmiş hedefte hedef nesneye uygulanan kapı varsa başvuru
    reddedilir (kapı başvuranın yolunda yeniden adlandırılarak atlatılamaz); türetilmiş hedefin güncel durumu
    :data:`REFERENCE_INPUT_STATUSES` politikasına uymalıdır. Türetilmiş hedefin durumunu döndürür (kaynak hedef: ``None``)."""
    if tc["access_class"] not in OPEN_ACCESS:
        if auth.grant(dataset_id=tc["dataset_id"], version=tc["version"], operation="scientific_analysis_internal",
                      provider=provider, bucket=bucket) is None:
            raise DerivedError("derived_reference_access_denied", tc["access_class"])
    if target_prefix.startswith(DERIVED_ROOT):
        obj = next((o for o in tc["objects"] if o["key"] == target_prefix + "records/gates.json"), None)
        if obj is None:
            raise DerivedError("derived_reference_target_gates_missing", target_prefix)
        with store.open_read(obj["key"]) as handle:
            raw = handle.read()
        if _sha(raw) != obj["sha256"]:
            raise DerivedError("derived_reference_target_gates_tampered", target_prefix)
        rel = target_key[len(target_prefix + "payload/"):] if target_key.startswith(target_prefix + "payload/") else None
        if rel is None or gates_for(parse_gates(raw), rel):
            raise DerivedError("derived_reference_target_gated", target_key)
        st = auth.status(tc["dataset_id"], tc["version"], release_id(tc))
        status = st["status"]
        if status == "revoked" or (purpose == "analysis_input" and (status not in REFERENCE_INPUT_STATUSES
                                                                    or not st["accepted"])):
            raise DerivedError("derived_reference_target_not_authorized", status)
        return status
    return None


# ---- yayın ve uzlaştırma ---------------------------------------------------------------------------------------
def _authorization_record(auth: Authority, *, dataset_id: str, version: str, access_class: str, provider: str,
                          bucket: str) -> bytes | None:
    if access_class in OPEN_ACCESS:
        return None
    g = auth.grant(dataset_id=dataset_id, version=version, operation="cloud_storage", provider=provider, bucket=bucket)
    if g is None:
        raise PublicationNotAuthorized("derived_publication_grant_missing")
    body = {"schema": "thermalis.derived-authorization/1", "dataset_id": dataset_id, "version": version,
            "access_class": access_class, "grant_id": g["id"], "evidence_type": g.get("evidence_type"),
            "operations": sorted(g.get("operations", [])), "redistribution": "not_permitted",
            "destination": {"provider": provider, "bucket": bucket}}
    return (json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def publish(store: ObjectStore, data_root: Path, *, dataset_id: str, version: str, access_class: str,
            files: list[ReleaseFile], records: dict[str, bytes], operation_id: str, provider: str, bucket: str,
            namespace: str = "", references: list[ReleaseReference] | tuple[ReleaseReference, ...] = (),
            journal: Path | None = None, progress: Callable[[str, int, int], None] | None = None,
            allow_publication: bool = False) -> dict[str, Any]:
    """Türetilmiş sürüm yayını (ve aynı ``operation_id`` ile kurtarma). ``allow_publication`` açık sahip yetkisi
    olmadan ``True`` yapılmaz; RESTRICTED sürüm kapsayan etkin operatör yetkisi ister (yetki kaydı sürüme bağlanır)."""
    records = dict(records)
    authority = Authority(store, data_root)  # yetki ve hedef durumu paylaşılan defterden doğrulanmış görünümle
    auth = _authorization_record(authority, dataset_id=dataset_id, version=version, access_class=access_class,
                                 provider=provider, bucket=bucket)
    if auth is not None:
        if records.setdefault("THERMALIS_AUTHORIZATION.json", auth) != auth:
            raise PublicationNotAuthorized("derived_authorization_record_mismatch")
    validate_records(dataset_id, version, records, [f.relpath for f in files] + [r.relpath for r in references])
    for ref in references:
        try:
            tc = read_commit(store, ref.target_prefix)
        except PublicationError:
            tc = None
        if tc is not None:  # commit'siz/geçersiz hedef ``publish_release`` içinde reddedilir
            _guard_target(store, authority, tc, ref.target_prefix, ref.target_key, provider=provider, bucket=bucket)
    policy = PublicationPolicy(allow_cloud_publication=allow_publication, allowed_access_classes=(access_class,))
    commit = publish_release(store, dataset_id=dataset_id, version=version, access_class=access_class, files=files,
                             records=records, operation_id=operation_id, policy=policy, journal=journal,
                             progress=progress, references=references)
    prefix = release_prefix(dataset_id, version)
    out = {"dataset_id": dataset_id, "version": version, "release_prefix": prefix, "release_id": release_id(commit),
           "committed": True}
    out.update(_complete(store, data_root, prefix, commit, provider=provider, bucket=bucket, namespace=namespace))
    return out


def reconcile(store: ObjectStore, data_root: Path, *, provider: str, bucket: str, namespace: str = "") -> dict[str, Any]:
    """Tüm commit'li türetilmiş sürümler için eksik geçişleri (defter, katalog girdisi, yansı) tamamlar.
    Commit'siz önekler hiçbir zaman görünür olmaz; durum yalnız commit'li kabul kaydından türetilir."""
    report: dict[str, Any] = {"completed": [], "problems": []}
    for prefix, commit, problem in committed_releases(store, DERIVED_ROOT):
        if problem or commit is None:
            report["problems"].append(f"{prefix}:{problem}")
            continue
        try:
            _complete(store, data_root, prefix, commit, provider=provider, bucket=bucket, namespace=namespace)
            report["completed"].append(f"{commit['dataset_id']}@{commit['version']}")
        except (DerivedError, PublicationError, StorageError, ledger.LedgerError, StopIteration) as exc:
            report["problems"].append(f"{prefix}:{getattr(exc, 'code', type(exc).__name__)}")
    return report


def sync(store: ObjectStore, data_root: Path, *, provider: str, bucket: str, namespace: str = "",
         full: bool = False) -> dict[str, Any]:
    """Katalog eşitlemesi: ``catalog/derived/`` girdileri (veya ``full`` ile tüm işaretler) → yansı. Girdisi olup
    işareti olmayan sürüm yansıtılmaz. Defter, kaynak eşitlemesiyle birlikte zaten çekilmiştir."""
    out: dict[str, Any] = {"mirrored": [], "unchanged": 0, "problems": []}
    if full:
        sources = [(p, c) for p, c, problem in committed_releases(store, DERIVED_ROOT) if c and not problem]
    else:
        sources = []
        for info in store.list(CATALOG_DERIVED):
            try:
                with store.open_read(info.key) as handle:
                    entry = json.loads(handle.read().decode("utf-8"))
                prefix = entry["release_prefix"]
                folder = mirror_folder(data_root, entry["dataset_id"], entry["version"])
                loc = read_json(folder / LOCATION_NAME) if (folder / LOCATION_NAME).is_file() else {}
                if loc.get("release_id") == entry.get("release_id") and isinstance(loc.get("commit_sha256"), str):
                    out["unchanged"] += 1
                    continue
                commit = read_commit(store, prefix)
            except (NotFound, ValueError, KeyError, PublicationError, DerivedError) as exc:
                out["problems"].append(f"{info.key}:{getattr(exc, 'code', type(exc).__name__)}")
                continue
            if commit is None or release_id(commit) != entry.get("release_id"):
                out["problems"].append(f"{info.key}:release_not_committed_or_mismatch")
                continue
            sources.append((prefix, commit))
    for prefix, commit in sources:
        try:
            mirror_release(store, data_root, prefix, commit, provider=provider, bucket=bucket, namespace=namespace)
            out["mirrored"].append(f"{commit['dataset_id']}@{commit['version']}")
        except (DerivedError, StorageError) as exc:
            out["problems"].append(f"{prefix}:{getattr(exc, 'code', type(exc).__name__)}")
    return out


# ---- katalog görünümü --------------------------------------------------------------------------------------------
def _mirror_state(data_root: Path, dataset_id: str, version: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """Yansıyı kapalı-başarısız doğrular: işaret geçerli, konumdaki sürüm kimliği işaretle aynı, kayıt baytları işaretle eşit."""
    folder = mirror_folder(data_root, dataset_id, version)
    try:
        loc = read_json(folder / LOCATION_NAME)
        raw = (folder / COMMIT_NAME).read_bytes()
        commit = _validate_commit(loc["release_prefix"], json.loads(raw.decode("utf-8")))
    except (OSError, ValueError, KeyError, PublicationError):
        raise DerivedError("derived_release_not_synced", f"{dataset_id}@{version}") from None
    if release_id(commit) != loc.get("release_id") or (commit["dataset_id"], commit["version"]) != (dataset_id, version):
        raise DerivedError("derived_mirror_tampered", f"{dataset_id}@{version}")
    # Bayt-birebir yansılarda (PKG-07 sonrası) işaret baytları da bağlıdır; eski yansılarda alan yoktur (uyumlu).
    if loc.get("commit_sha256") is not None and _sha(raw) != loc["commit_sha256"]:
        raise DerivedError("derived_mirror_tampered", f"{dataset_id}@{version}:{COMMIT_NAME}")
    prefix = loc["release_prefix"]
    for obj in commit["objects"]:
        name = obj["key"][len(prefix):]
        if name.startswith("records/"):
            p = folder.joinpath(*name.split("/"))
            if not p.is_file() or _sha(p.read_bytes()) != obj["sha256"]:
                raise DerivedError("derived_mirror_tampered", name)
    return folder, loc, commit


def list_releases(data_root: Path) -> list[dict[str, Any]]:
    """Türetilmiş koleksiyon sürümleri (yansıdan; doğrulanamayan yansı ``problem`` ile listelenir, gizlenmez)."""
    out = []
    root = mirror_root(data_root)
    for loc_path in sorted(root.rglob(LOCATION_NAME)) if root.is_dir() else []:
        if any(part.startswith(".tmp-") for part in loc_path.parts):
            continue
        commit: Any = None
        try:
            read_json(loc_path)
            commit = json.loads((loc_path.parent / COMMIT_NAME).read_text(encoding="utf-8"))
            out.append(describe(data_root, commit["dataset_id"], commit["version"]))
        except (OSError, ValueError, KeyError, TypeError, DerivedError) as exc:
            out.append({"location": str(loc_path.parent.relative_to(root)), "problem": getattr(exc, "code", type(exc).__name__),
                        "release_ref": _problem_ref(commit)})
    return out


def _problem_ref(commit: Any) -> str | None:
    """Doğrulanamayan yansı için yalnız gösterim amaçlı kimlik (``<dataset_id>@<version>``); depolama yolu içermez.

    Doğrulanmamış işaretten okunur; kimlik ve sürüm mevcut kanonik türetilmiş sürüm sözleşmesine (``THERMALIS_DERIVED``
    kimliği, sürüm biçimi, geçerli depolama anahtarı) uymuyorsa ya da okunamıyorsa ``None`` (arayüz "tanımlanamadı"
    gösterir); doğrulanmamış serbest metin API'ye aktarılmaz."""
    if not isinstance(commit, dict):
        return None
    ds, ver = commit.get("dataset_id"), commit.get("version")
    if not (isinstance(ds, str) and isinstance(ver, str)):
        return None
    try:
        _segments(ds)
        release_prefix(ds, ver)
    except (DerivedError, PublicationError, ValueError):
        return None
    return f"{ds}@{ver}"


def describe(data_root: Path, dataset_id: str, version: str, *, detail: bool = False) -> dict[str, Any]:
    folder, loc, commit = _mirror_state(data_root, dataset_id, version)
    derived = json.loads((folder / "records" / "derived.json").read_text(encoding="utf-8"))
    gates = parse_gates((folder / "records" / "gates.json").read_bytes())
    state = release_status(data_root, dataset_id, version, loc["release_id"])
    comps: dict[str, int] = {}
    prefix = loc["release_prefix"]
    for o in [*commit["objects"], *(commit.get("references") or [])]:
        rel = o["key"][len(prefix):]
        if rel.startswith("payload/"):
            c = rel[len("payload/"):].split("/", 1)[0]
            comps[c] = comps.get(c, 0) + 1
    out = {"dataset_id": dataset_id, "version": version, "kind": "derived", "release_id": loc["release_id"],
           "access_class": commit["access_class"], "committed_at": commit["committed_at"], "status": state["status"],
           "authorized_input": state["status"] == "authorized_current" and derived.get("scope") != "presentation_only",
           "analysis_id": derived["analysis_id"], "checkpoint": derived["checkpoint"], "city_id": derived["city_id"],
           "acceptance": derived["acceptance"], "components": comps,
           "objects": len(commit["objects"]), "references": len(commit.get("references") or []),
           "referenced_prefixes": (commit.get("retention") or {}).get("referenced_prefixes", []),
           "bytes": sum(o["size"] for o in commit["objects"]),
           "gates": [{"id": g["id"], "enforcement": g["enforcement"], "applies_to": g["applies_to"], "rule": g.get("rule")}
                     for g in gates],
           "display": derived.get("display"), "limitations": derived.get("limitations", [])}
    if derived.get("scope") == "presentation_only":
        out["scope"] = "presentation_only"
    if detail:
        out["identities"] = derived["identities"]
        out["lineage"] = json.loads((folder / "records" / "lineage.json").read_text(encoding="utf-8"))
        out["status_basis"] = state.get("basis")
    return out


# ---- okuyucular (kapalı-başarısız) -------------------------------------------------------------------------------
def _resolve(data_root: Path, store: ObjectStore | None, dataset_id: str, version: str, relpath: str, purpose: str,
             allow_cell_gates: bool) -> dict[str, Any]:
    if purpose not in PURPOSES:
        raise DerivedError("invalid_read_purpose", purpose)
    folder, loc, commit = _mirror_state(data_root, dataset_id, version)
    # karar paylaşılan defterin doğrulanmış güncel durumundan; doğrulanamazsa veri verilmez
    auth = Authority(store, data_root)
    state = auth.status(dataset_id, version, loc["release_id"])
    if state["status"] == "revoked":
        raise DerivedError("derived_not_authorized", "revoked")
    if purpose == "analysis_input" and state["status"] != "authorized_current":
        raise DerivedError("derived_not_authorized", state["status"])
    if commit["access_class"] not in OPEN_ACCESS:
        if auth.grant(dataset_id=dataset_id, version=version, operation="scientific_analysis_internal",
                      provider=loc.get("provider"), bucket=loc.get("bucket")) is None:
            raise DerivedError("derived_access_denied", commit["access_class"])
    gates = parse_gates((folder / "records" / "gates.json").read_bytes())
    applicable = gates_for(gates, relpath)
    if purpose == "analysis_input":
        for g in applicable:
            if g["enforcement"] == "not_authorized_input":
                raise DerivedError("derived_input_not_authorized_by_gate", g["id"])
            if g["enforcement"] == "exclude_cells" and not allow_cell_gates:
                raise DerivedError("derived_gate_requires_gated_reader", g["id"])
    prefix = loc["release_prefix"]
    key = validate_key(prefix + "payload/" + validate_key(relpath))
    if store is None:
        raise DerivedError("derived_store_not_available")
    obj = next((o for o in commit["objects"] if o["key"] == key), None)
    target_status = None
    if obj is not None:
        phys = {"key": key, "sha256": obj["sha256"], "size": obj["size"]}
    else:
        ref = next((r for r in commit.get("references") or [] if r["key"] == key), None)
        if ref is None:
            raise DerivedError("derived_member_not_in_release", relpath)
        try:
            tc = read_commit(store, ref["target_prefix"])
        except PublicationError:
            tc = None
        if tc is None or not any(o["key"] == ref["target_key"] and o["sha256"] == ref["sha256"] and o["size"] == ref["size"]
                                 for o in tc["objects"]) or ACCESS_RANK.get(tc["access_class"], 99) > ACCESS_RANK[commit["access_class"]]:
            raise DerivedError("derived_reference_broken", relpath)
        target_status = _guard_target(store, auth, tc, ref["target_prefix"], ref["target_key"],
                                      provider=loc.get("provider"), bucket=loc.get("bucket"), purpose=purpose)
        phys = {"key": ref["target_key"], "sha256": ref["sha256"], "size": ref["size"]}
    return {"folder": folder, "loc": loc, "commit": commit, "state": state, "gates": applicable, "phys": phys,
            "target_status": target_status}


def _fetch(store: ObjectStore, cache, r: dict[str, Any], relpath: str) -> Path:
    from ..objectstore.cache import CacheItem

    name = "d-" + _sha(f"{r['loc']['release_id']}|{relpath}".encode("utf-8"))[:16]
    item = CacheItem(r["phys"]["key"], relpath, r["phys"]["sha256"], r["phys"]["size"])
    # Önbellek isabeti yalnız boyutu denetler; burada blob tam doğrulanır ve verilen dosyanın kendisi SHA-256 ile
    # yeniden hesaplanır. Uyuşmazlıkta veri verilmez (önbellek atlatma yolu yok).
    with cache.materialize(store, name, [item], full_verify=True) as root:
        path = root.joinpath(*relpath.split("/"))
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != r["phys"]["sha256"]:
            raise DerivedError("derived_cache_integrity_failed", relpath)
        return path


def materialize(data_root: Path, store: ObjectStore | None, cache, dataset_id: str, version: str, relpath: str, *,
                purpose: str = "analysis_input") -> dict[str, Any]:
    """Ham üye (SHA doğrulamalı önbellek yolu). Analiz girdisi olarak hücre kapısı olan üye verilmez (kapılı okuyucu
    gerekir); ``archive`` amacıyla verilir ama ``authorized_input``/``gates_unapplied`` açıkça işaretlenir."""
    r = _resolve(data_root, store, dataset_id, version, relpath, purpose, allow_cell_gates=False)
    path = _fetch(store, cache, r, relpath)
    return {"path": str(path), "purpose": purpose, "release_id": r["loc"]["release_id"], "status": r["state"]["status"],
            "authorized_input": purpose == "analysis_input",
            "gates_unapplied": [g["id"] for g in r["gates"]] if purpose == "archive" else [],
            "comparison_restricted": _comparison_gate_ids(r["gates"]),
            "reference_target_status": r["target_status"]}


def _comparison_gate_ids(gates: list[dict[str, Any]]) -> list[str]:
    return [g["id"] for g in gates if g.get("enforcement") == "comparison_restricted"]


def member_restrictions(folder: Path, gates: list[dict[str, Any]], relpath: str
                        ) -> tuple[dict[str, Any], dict[str, Any], str] | None:
    """Üyenin karşılaştırma kısıt kaydı, kapının V4 durumları ve kapı kimliği (kayıt SHA'sı yeniden doğrulanır). Üye bir
    karşılaştırma kapısı altında değilse ``None``; birden fazla kapı → belirsizlik, hata (kapalı-başarısız)."""
    app = [g for g in gates_for(gates, relpath) if g.get("enforcement") == "comparison_restricted"]
    if not app:
        return None
    if len(app) > 1:
        raise DerivedError("derived_comparison_gate_ambiguous", relpath)
    g = app[0]
    raw = folder.joinpath(*g["restrictions"]["path"].split("/")).read_bytes()
    if _sha(raw) != g["restrictions"]["sha256"]:
        raise DerivedError("derived_gate_restrictions_tampered", g["id"])
    body = parse_restrictions(raw, g["id"])
    m = body["members"].get(relpath)
    if m is None:
        raise DerivedError("derived_gate_restrictions_mismatch", g["id"])
    return m, body["v4_status"], g["id"]


def authorize_comparison(data_root: Path, store: ObjectStore | None, dataset_id: str, version: str, relpath_a: str,
                         relpath_b: str, *, use: str = "descriptive_comparison") -> dict[str, Any]:
    """Aynı türetilmiş sürümün iki üyesinin birlikte kullanımına (karşılaştırma) karar verir; izin yoksa
    ``derived_comparison_not_authorized`` hatası (kapalı-başarısız). Her iki üye de analiz girdisi olarak yetkili
    olmalı (durum, erişim izni, girdi kapıları) VE aynı karşılaştırma kapısı altında kısıt kaydı taşımalıdır; kapsam
    dışı üye → ``derived_comparison_not_covered``."""
    ra = _resolve(data_root, store, dataset_id, version, relpath_a, "analysis_input", allow_cell_gates=True)
    _resolve(data_root, store, dataset_id, version, relpath_b, "analysis_input", allow_cell_gates=True)
    dec = compare_members(ra["folder"], relpath_a, relpath_b, use=use)
    return {**dec, "dataset_id": dataset_id, "version": version, "release_id": ra["loc"]["release_id"],
            "members": [relpath_a, relpath_b]}


def compare_members(folder: Path, relpath_a: str, relpath_b: str, *, use: str = "descriptive_comparison") -> dict[str, Any]:
    """Bir sürüm klasöründeki iki üye için karşılaştırma kararı (kapı + kısıt kaydı yeniden doğrulanır). Kapsam dışı
    üye, farklı kapılar veya izin yok → hata (kapalı-başarısız; karar argüman sırasından bağımsız)."""
    gates = parse_gates((Path(folder) / "records" / "gates.json").read_bytes())
    ma = member_restrictions(Path(folder), gates, relpath_a)
    mb = member_restrictions(Path(folder), gates, relpath_b)
    if ma is None or mb is None:
        raise DerivedError("derived_comparison_not_covered", relpath_a if ma is None else relpath_b)
    if ma[2] != mb[2] or ma[1] != mb[1]:
        # farklı kapılardaki üyeler tek bir V4 kanıtıyla karşılaştırılamaz (sıraya bağlı karar olmaz)
        raise DerivedError("derived_comparison_gate_mismatch", {"a": ma[2], "b": mb[2]})
    dec = comparison_decision(ma[1], ma[0], mb[0], use)
    if not dec["permitted"]:
        raise DerivedError("derived_comparison_not_authorized", dec)
    return dec


def _gate_cells(folder: Path, gate: dict[str, Any], key: str) -> list[tuple[int, int]]:
    raw = folder.joinpath(*gate["cells"]["path"].split("/")).read_bytes()
    if _sha(raw) != gate["cells"]["sha256"]:
        raise DerivedError("derived_gate_cells_tampered", gate["id"])
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    if not reader.fieldnames or not {"product_id", "row", "col"} <= set(reader.fieldnames):
        raise DerivedError("derived_gate_cells_unreadable", gate["id"])
    return [(int(r["row"]), int(r["col"])) for r in reader if r["product_id"] == key]


def read_raster(data_root: Path, store: ObjectStore | None, cache, dataset_id: str, version: str, relpath: str, *,
                band: int = 1):
    """Analiz girdisi raster okuyucusu: tüm ``exclude_cells`` kapıları uygulanmış maskeli dizi döner.
    Kapı hücresi raster dışındaysa veya kapı uygulanamıyorsa veri verilmez."""
    import numpy as np
    from osgeo import gdal

    r = _resolve(data_root, store, dataset_id, version, relpath, "analysis_input", allow_cell_gates=True)
    path = _fetch(store, cache, r, relpath)
    cell_gates = [g for g in r["gates"] if g["enforcement"] == "exclude_cells"]
    ds = gdal.Open(str(path))
    if ds is None:
        raise DerivedError("derived_raster_unreadable", relpath)
    try:
        # Hücre kapıları (satır, sütun) yalnız tek bantlı raster için tanımlıdır; çok bantlı/farklı bantlı kapılı girdi
        # doğrulanmamış bir kapı uygulamasına izin vermek yerine reddedilir (kapalı-başarısız).
        if cell_gates and (band != 1 or ds.RasterCount != 1):
            raise DerivedError("derived_gate_unsupported_raster_layout", f"bands={ds.RasterCount};band={band}")
        if not 1 <= band <= ds.RasterCount:
            raise DerivedError("derived_raster_band_invalid", band)
        b = ds.GetRasterBand(band)
        arr = b.ReadAsArray()
        nodata = b.GetNoDataValue()
        mask = np.zeros(arr.shape, dtype=bool)
        if not b.GetMaskFlags() & gdal.GMF_ALL_VALID:  # iç/kapsam maskesi (ör. GeoTIFF iç maskesi): geçersiz = 0
            mask |= b.GetMaskBand().ReadAsArray() == 0
    finally:
        ds = None
    if nodata is not None:
        mask |= arr == nodata
    if np.issubdtype(arr.dtype, np.floating):
        mask |= np.isnan(arr)
    applied = []
    stem = relpath.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    for g in cell_gates:
        cells = _gate_cells(r["folder"], g, stem)
        if any(not (0 <= y < arr.shape[0] and 0 <= x < arr.shape[1]) for y, x in cells):
            raise DerivedError("derived_gate_cells_out_of_bounds", g["id"])
        for y, x in cells:
            mask[y, x] = True
        applied.append({"id": g["id"], "cells": len(cells)})
    return np.ma.MaskedArray(arr, mask=mask), {"release_id": r["loc"]["release_id"], "status": r["state"]["status"],
                                              "gates_applied": applied, "relpath": relpath,
                                              "comparison_restricted": _comparison_gate_ids(r["gates"])}
