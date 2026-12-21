"""ANALYSIS → DATA türetilmiş sürüm entegrasyonu (P2): kabul kaydından değişmez paket planı ve tek çözücü.

* :func:`plan` — sahip kabulü almış GÜNCEL kayıt girdisinden (``accepted_results.json``) salt okuma ile türetilmiş sürüm
  planı kurar: yürütme manifesti kayıt girdisindeki SHA-256 ile eşit olmalı, her dosya manifestteki SHA/boyutla
  doğrulanır; kabul kaydı (``decision_ref`` SHA'sı), kapı hücre listeleri, sahip karar kayıtları ve hücre dosyaları SHA
  ile bağlanır. Eşleşmeyen veya eksik her şey → :class:`PackageError` (``release_not_eligible``…); tahmin yok.
* Kapılar (DATA sözleşmesi ``thermalis.derived-gates/1``):
  - kabul kaydındaki ``downstream_gate`` (ör. CP01-G1, 713 hücre) → ``exclude_cells`` (yalnız :data:`GATE_SCOPES`
    içinde tanımlı katmanlara; tanımsız kapsam → ret);
  - bayat ürünler (sahip kararıyla her zaman bayat: ``CP00.crs_registry``; ayrıca çağıranın verdiği güncel bayatlık
    bulguları) → ``not_authorized_input``. Dosya eşlemesi bilinmeyen bayat ürün → paket uygun değil.
* :func:`write_plan` — planı yalnız-oluştur yazar (aynı içerik → idempotent, farklı içerik → çakışma).
* :func:`release_inputs` — plandan DATA ``derived.publish`` girdileri (dosyalar + kayıt baytları; yeniden doğrulamalı).
  Plan bütünlüğü, planın güncel kabul girdisine ait olması ve o girdinin bilinen kısıtlarını (kalıcı bayraklar +
  kaydedilmiş plan kapıları) birebir içermesi zorunludur. :func:`plan` kaydedilmiş plan kısıtlarını korur.
  Bu modül YAYIN YAPMAZ; canlı yayın ayrı sahip yetkisi ister.
* :func:`accepted_product` / :func:`accepted_raster` — analiz tüketimi için tek çözücü: yerel kabul edilmiş yürütme
  (manifest SHA = kayıt girdisi, üye SHA = manifest) varsa yerel, yoksa DATA türetilmiş sürümü (``authorized_current``,
  SHA doğrulamalı). Yerelde güncel kabul varsa türetilmiş sürüm o kabul girdisine (``entry_id`` + yürütme manifest SHA)
  bağlı olmalıdır; yerel yürütme klasörü var ama manifest yok/bozuksa geri dönüş yapılmaz. Her iki yolda aynı kapılar
  uygulanır (çağıranın ``stale_products`` kısıtları, girdinin kalıcı ``stale_flags`` bayrakları ve bu girdi için
  yazılmış plan kapıları dahil; yerel yürütme yokken bağlı türetilmiş yolda da; eşlenemeyen bayrak → ret):
  ``not_authorized_input`` analiz girdisi olarak reddedilir, ``exclude_cells`` yalnız :func:`accepted_raster` ile
  (hücreler maskelenerek) verilir.
* Sürüm sırası: ``<N>.0.0``, N = değişmez kabul olayı sırası (kayıt sırası değil).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from importlib import resources as _res
from pathlib import Path, PurePosixPath
from typing import Any

from . import fsutil
from .accepted import ACCEPTED_STATES, IDENTITY_FIELDS, AcceptedRegistry
from .heat.contracts import canonical_json, fingerprint, sha256_file

PLAN_SCHEMA = "thermalis.analysis.derived-package-plan/1"
PURPOSES = ("analysis_input", "archive")
CITY_RE = re.compile(r"^[a-z0-9_]+$")
ACCESS_RANK = {"SYNTHETIC": 0, "PUBLIC": 0, "RESTRICTED": 1}

# Kabul kaydı kapılarının uygulandığı katmanlar (paket içi yol kalıpları). CP01-G1: "Q0-valid LST" gözlemleri.
GATE_SCOPES: dict[str, tuple[str, ...]] = {"CP01": ("scientific/lst_scene/*.tif",)}
# Sahip kararı (türetilmiş veri mimari kararı 3, 2026-12-09): bayat arşiv olarak pakette kalır, girdi olarak reddedilir.
ALWAYS_STALE: dict[str, tuple[str, ...]] = {"CP00": ("CP00.crs_registry",)}
# Bayat ürün → yürütme dosyaları (yalnız açıkça bilinen eşlemeler; bilinmeyen eşleme → paket uygun değil).
STALE_PRODUCT_FILES: dict[str, tuple[str, ...]] = {"CP00.crs_registry": ("evidence/crs_registry.json",)}
# Paketlenen sahip karar kayıtları (git'teki içerik; SHA soy kaydına girer).
DECISION_RECORDS: dict[str, tuple[str, ...]] = {"CP00": ("{city}.json",), "CP01": ("{city}.json", "{city}_cp01.json")}
# Checkpoint başına bağlı hücre geçersizleştirme kararları (karar kaydındaki ``products[].cells_file``).
CELL_DECISIONS: dict[str, tuple[str, ...]] = {"CP01": ("CP01-D5",)}
# Sonuca bağlı karşılaştırma kısıtları ZORUNLU checkpoint'ler (CP02-FINALIZATION-01: rejimler arası karşılaştırma, eğilim
# ve fiziksel değişim kısıtları tüketicide kapalı-başarısız uygulanır). Kabul kaydında ``comparison_gate`` yoksa paket
# uygun değildir.
COMPARISON_GATED: tuple[str, ...] = ("CP02", "CP03")
# Kabul kaydına bağlı türetilmiş ürün uzantıları (değişmez yürütmenin dışında; manifest SHA'sı kabul kaydında):
# checkpoint → (kabul kaydı anahtarı, klasör kökü, paket içi alt yol öneki).
EXTENSIONS: dict[str, tuple[str, str, str]] = {"CP02": ("temporal_extension", "extensions", "temporal")}


class PackageError(RuntimeError):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(f"{code}: {detail}" if detail is not None else code)
        self.code, self.detail = code, detail


# ---- yardımcılar -----------------------------------------------------------------------------------------------
def derived_dataset_id(analysis_id: str, checkpoint: str, city_id: str) -> str:
    if not CITY_RE.fullmatch(city_id or "") or not re.fullmatch(r"[A-Z0-9]+", analysis_id or "") \
            or not re.fullmatch(r"CP[0-9]{2}", checkpoint or ""):
        raise PackageError("invalid_package_identity", {"analysis_id": analysis_id, "checkpoint": checkpoint, "city_id": city_id})
    return f"THERMALIS_DERIVED/{analysis_id}_{checkpoint}/{city_id.upper()}"


def _safe_rel(rel: str) -> str:
    if not isinstance(rel, str) or not rel or "\\" in rel or ":" in rel:
        raise PackageError("unsafe_path", rel)
    if rel.startswith("/") or any(part in ("", ".", "..") for part in rel.split("/")):
        raise PackageError("unsafe_path", rel)
    return rel


def _under(root: Path, rel: str) -> Path:
    return Path(root).joinpath(*_safe_rel(rel).split("/"))


def _read_bound(analysis_root: Path, path: str, sha256: str, what: str) -> bytes:
    p = _under(analysis_root, path)
    try:
        raw = p.read_bytes()
    except OSError:
        raise PackageError("bound_file_missing", {"what": what, "path": path}) from None
    if fingerprint_bytes(raw) != sha256:
        raise PackageError("bound_file_sha_mismatch", {"what": what, "path": path})
    return raw


def fingerprint_bytes(raw: bytes) -> str:
    import hashlib
    return hashlib.sha256(raw).hexdigest()


def _decision_ref(entry: dict[str, Any]) -> tuple[str, str]:
    ref = ((entry.get("owner_decision") or {}).get("decision_ref") or "")
    m = re.fullmatch(r"(.+)#sha256=([0-9a-f]{64})", ref)
    if not m:
        raise PackageError("release_not_eligible", "acceptance_decision_ref_unbound")
    return m.group(1), m.group(2)


def _decision_resource(name: str) -> bytes:
    return (_res.files("thermalis.analysis.heat") / "resources" / "owner_decisions" / name).read_bytes()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _current_entry(analysis_root: Path, analysis_id: str, city_id: str, checkpoint: str) -> dict[str, Any]:
    e = AcceptedRegistry(analysis_root, analysis_id, city_id).current(checkpoint)
    if e is None:
        raise PackageError("release_not_eligible", "no_current_acceptance")
    if e["state"] not in ACCEPTED_STATES:
        raise PackageError("release_not_eligible", f"state:{e['state']}")
    return e


def _verified_manifest(run: Path, expected_sha: str) -> dict[str, Any]:
    p = run / "manifest.json"
    if not p.is_file() or sha256_file(p) != expected_sha:
        raise PackageError("release_not_eligible", "run_manifest_mismatch")
    man = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(man.get("files"), list):
        raise PackageError("release_not_eligible", "run_manifest_unreadable")
    return man


def _bound_extension(analysis_root: Path, analysis_id: str, city_id: str, checkpoint: str,
                     e: dict[str, Any]) -> dict[str, Any] | None:
    """Kabul kaydına (ve girdi kökenine) bağlı türetilmiş ürün uzantısı; checkpoint uzantı tanımlamıyorsa ``None``.
    Uzantı tanımlı checkpoint'te: kabul kaydı ve girdi kökeni aynı uzantı kimliğini taşımalı, manifest SHA'sı kabul
    kaydındakine eşit olmalı ve uzantı manifesti kabul edilen yürütmeye (yürütme manifest SHA'sı) bağlı olmalıdır."""
    spec = EXTENSIONS.get(checkpoint)
    if spec is None:
        return None
    key, folder, prefix = spec
    acc_path, acc_sha = _decision_ref(e)
    acc = json.loads(_read_bound(analysis_root, acc_path, acc_sha, "acceptance_record").decode("utf-8"))
    rec = acc.get(key) or {}
    ext_id = rec.get("extension_id")
    if not ext_id or (e.get("origin") or {}).get(f"{key}_id") != ext_id or len(rec.get("manifest_sha256") or "") != 64:
        raise PackageError("release_not_eligible", f"{key}_not_bound_by_acceptance")
    if not re.fullmatch(r"[a-z]+-[0-9a-f]{16}", ext_id):
        raise PackageError("unsafe_path", ext_id)
    rel = f"{analysis_id}/{city_id}/{checkpoint}/{folder}/{e['run_id']}/{ext_id}"
    d = _under(analysis_root, rel)
    man = _verified_manifest(d, rec["manifest_sha256"])
    if man.get("run_manifest_sha256") != e["manifest_sha256"] or man.get("extension_id") != ext_id:
        raise PackageError("release_not_eligible", f"{key}_not_bound_to_accepted_run")
    return {"id": ext_id, "prefix": prefix, "dir": d, "rel": rel, "manifest": man,
            "manifest_sha256": rec["manifest_sha256"]}


def _acceptance_version(e: dict[str, Any]) -> int | None:
    """Girdinin İLK sahip kabulü olayının ``registry_version`` değeri (yalnız-ekleme olay günlüğü; kayıt genelinde
    kesin artan). Kabul olayı yoksa ``None``."""
    vs = [int(ev["registry_version"]) for ev in e.get("events") or []
          if ev.get("state") in ACCEPTED_STATES and isinstance(ev.get("registry_version"), int)]
    return min(vs) if vs else None


def _acceptance_ordinal(analysis_root: Path, analysis_id: str, city_id: str, entry: dict[str, Any]) -> int:
    """N: girdinin, checkpoint'te sahip kabulü almış girdiler arasındaki KABUL sırası (değişmez kabul olayı sırası;
    kayıt sırasından bağımsız, sonradan gelen kabul/yerini alma ile değişmez). Etiket ``a<N>``; DATA sürüm sözleşmesi
    semver istediğinden sürüm ``<N>.0.0``. Kabul durumunda olup kabul olayı olmayan girdi → kapalı-başarısız."""
    order: list[tuple[int, str]] = []
    for x in AcceptedRegistry(analysis_root, analysis_id, city_id).entries(entry["checkpoint"]):
        v = _acceptance_version(x)
        if v is None:
            if x["state"] in ACCEPTED_STATES + ("superseded",):
                raise PackageError("release_not_eligible", f"acceptance_event_missing:{x['entry_id']}")
            continue
        order.append((v, x["entry_id"]))
    order.sort()
    ids = [eid for _, eid in order]
    if entry["entry_id"] not in ids:
        raise PackageError("release_not_eligible", "acceptance_event_missing")
    return ids.index(entry["entry_id"]) + 1


# ---- kapılar ----------------------------------------------------------------------------------------------------
def _cell_gate(analysis_root: Path, checkpoint: str, dg: dict[str, Any]) -> tuple[dict[str, Any], str, bytes]:
    gid, cf = dg.get("id"), dg.get("cells_file") or {}
    if not gid or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(gid)) or len(cf.get("sha256") or "") != 64:
        raise PackageError("gate_record_invalid", gid)
    scope = GATE_SCOPES.get(checkpoint)
    if not scope:
        raise PackageError("gate_scope_unknown", {"gate": gid, "checkpoint": checkpoint})
    raw = _read_bound(analysis_root, cf["path"], cf["sha256"], f"gate:{gid}")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    if not reader.fieldnames or not {"product_id", "row", "col"} <= set(reader.fieldnames):
        raise PackageError("gate_cells_unreadable", gid)
    rows = list(reader)
    per = Counter(r["product_id"] for r in rows)
    if dg.get("cells_total") is not None and len(rows) != int(dg["cells_total"]):
        raise PackageError("gate_cells_count_mismatch", {"gate": gid, "rows": len(rows), "recorded": dg["cells_total"]})
    if dg.get("per_product") is not None and dict(per) != {k: int(v) for k, v in dg["per_product"].items()}:
        raise PackageError("gate_cells_count_mismatch", {"gate": gid, "per_product": dict(per)})
    name = f"gates/{gid}.csv"
    gate = {"id": gid, "enforcement": "exclude_cells", "applies_to": list(scope), "key": "stem",
            "cells": {"path": f"records/{name}", "sha256": cf["sha256"]}, "rule": dg.get("rule"),
            "cells_total": len(rows), "grid_id": dg.get("grid_id")}
    return gate, name, raw


def _comparison_gate(analysis_root: Path, checkpoint: str, cg: dict[str, Any],
                     member_paths: set[str] | None) -> tuple[dict[str, Any], str, bytes]:
    """Kabul kaydındaki ``comparison_gate`` → DATA ``comparison_restricted`` kapısı. Kısıt dosyası SHA ile bağlıdır;
    üye yolları paket yollarıdır (``scientific/...``) ve verilirse pakette bulunmalıdır (eksik → ret)."""
    from ..cloud import derived as D

    gid, rf = cg.get("id"), cg.get("restrictions_file") or {}
    if not gid or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(gid)) or len(rf.get("sha256") or "") != 64:
        raise PackageError("gate_record_invalid", gid)
    if checkpoint not in COMPARISON_GATED:
        raise PackageError("gate_scope_unknown", {"gate": gid, "checkpoint": checkpoint})
    raw = _read_bound(analysis_root, rf.get("path", ""), rf["sha256"], f"gate:{gid}")
    try:
        body = D.parse_restrictions(raw, gid)
    except D.DerivedError as exc:
        raise PackageError("gate_restrictions_unreadable", exc.detail) from None
    if checkpoint == "CP03":
        if set(body["members"]) != _CP03_GATE_SCOPE or body["v4_status"] != {}:
            _cp03_fail("cp03_comparison_scope")
        for record in body["members"].values():
            regs = record["regimes_present"]
            if (not all(isinstance(r, str) and r in ("A", "B", "C") for r in regs)
                    or len(set(regs)) < 2 or record.get("anomaly_permitted") is not False
                    or record.get("domain_wide_estimate_permitted") is not False):
                _cp03_fail("cp03_comparison_restriction")
    members = sorted(body["members"])
    if any(not m.startswith("scientific/") for m in members):
        raise PackageError("gate_restrictions_unreadable", f"{gid}:member_outside_scientific")
    if member_paths is not None:
        missing = [m for m in members if m not in member_paths]
        if missing:
            raise PackageError("release_not_eligible", f"comparison_gate_members_missing:{missing[:3]}")
    name = f"gates/{gid}.json"
    gate = {"id": gid, "enforcement": "comparison_restricted", "applies_to": members,
            "restrictions": {"path": f"records/{name}", "sha256": rf["sha256"]}, "rule": cg.get("rule")}
    return gate, name, raw


def gates_for_entry(analysis_root: Path, entry: dict[str, Any], *, manifest_paths: set[str],
                    stale_products: tuple[str, ...] | list[str] | set[str] = (),
                    package_paths: set[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, bytes], bytes]:
    """Kayıt girdisinin kapıları + kapı kayıt baytları + kabul kaydı baytları (hepsi SHA bağlı).
    ``package_paths``: paket üye yolları (verilirse karşılaştırma kapısı üyeleri pakette bulunmalıdır)."""
    cp = entry["checkpoint"]
    acc_path, acc_sha = _decision_ref(entry)
    acc_raw = _read_bound(analysis_root, acc_path, acc_sha, "acceptance_record")
    acc = json.loads(acc_raw.decode("utf-8"))
    dgs = acc.get("downstream_gate") or []
    dgs = [dgs] if isinstance(dgs, dict) else list(dgs)
    gates, records = [], {}
    for dg in dgs:
        g, name, raw = _cell_gate(analysis_root, cp, dg)
        gates.append(g)
        records[name] = raw
    cgs = acc.get("comparison_gate") or []
    cgs = [cgs] if isinstance(cgs, dict) else list(cgs)
    if cp in COMPARISON_GATED and not cgs:
        raise PackageError("release_not_eligible", "comparison_gate_required")
    for cg in cgs:
        g, name, raw = _comparison_gate(analysis_root, cp, cg, package_paths)
        gates.append(g)
        records[name] = raw
    gates.extend(_stale_gates(cp, stale_products, manifest_paths))
    return gates, records, acc_raw


def _stale_gates(checkpoint: str, stale_products: tuple[str, ...] | list[str] | set[str],
                 manifest_paths: set[str] | None) -> list[dict[str, Any]]:
    """Bayat ürün kapıları (``not_authorized_input``): sahip kararıyla her zaman bayat + çağıranın verdiği. Eşlemesi
    bilinmeyen ürün → ret. ``manifest_paths`` verilirse eşlenen dosyalar yürütmede bulunmalıdır."""
    stale = sorted(set(ALWAYS_STALE.get(checkpoint, ())) | {p for p in stale_products if p.startswith(checkpoint + ".")})
    out = []
    for prod in stale:
        files = STALE_PRODUCT_FILES.get(prod)
        if not files:
            raise PackageError("release_not_eligible", f"stale_product_unmapped:{prod}")
        if manifest_paths is not None and any(f not in manifest_paths for f in files):
            raise PackageError("release_not_eligible", f"stale_product_files_missing:{prod}")
        out.append({"id": f"STALE-{prod}", "enforcement": "not_authorized_input",
                    "applies_to": [f"scientific/{f}" for f in files],
                    "rule": f"{prod} is stale; archived for provenance only and never a current analysis input"})
    return out


def _planned_input_gates(analysis_root: Path, analysis_id: str, city_id: str, checkpoint: str,
                         entry_id: str) -> list[dict[str, Any]]:
    """Bu girdi için yazılmış paket planlarındaki ``not_authorized_input`` kapıları (planlamada kullanılan bayatlık
    kısıtları yerel yolda kaybolmasın). Bütünlüğü doğrulanamayan plan → kapalı-başarısız."""
    folder = Path(analysis_root) / analysis_id / city_id / "registry" / "package_plans"
    out: list[dict[str, Any]] = []
    for path in sorted(folder.glob(f"{checkpoint}-*.json")) if folder.is_dir() else []:
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise PackageError("package_plan_integrity_failure", path.name) from None
        if not isinstance(body, dict) or \
                fingerprint({k: v for k, v in body.items() if k != "plan_sha256"}) != body.get("plan_sha256"):
            raise PackageError("package_plan_integrity_failure", path.name)
        if body.get("entry_id") != entry_id:
            continue
        out.extend(g for g in body.get("gates") or [] if g.get("enforcement") == "not_authorized_input")
    return out


def _persisted_stale_products(entry: dict[str, Any]) -> set[str]:
    """Kayıt girdisinde kalıcı işaretlenmiş bayat ürünler (``stale_flags[].reasons[].product``). Bayatlık kabulü
    değiştirmez ama girdi yetkisini kaldırır; çağıran bildirmese de uygulanır. Ürüne eşlenemeyen bayrak (ürünsüz
    gerekçe, başka checkpoint'in ürünü) → kapalı-başarısız (kural uydurulmaz)."""
    cp, out = entry["checkpoint"], set()
    for flag in entry.get("stale_flags") or []:
        reasons = flag.get("reasons") if isinstance(flag, dict) else None
        if not isinstance(reasons, list) or not reasons:
            raise PackageError("stale_flag_unmapped", {"entry_id": entry.get("entry_id"), "flag": "no_reasons"})
        for r in reasons:
            prod = r.get("product") if isinstance(r, dict) else None
            if not isinstance(prod, str) or not prod.startswith(cp + "."):
                raise PackageError("stale_flag_unmapped", {"entry_id": entry.get("entry_id"), "product": prod})
            out.add(prod)
    return out


def _entry_input_gates(analysis_root: Path, analysis_id: str, city_id: str, entry: dict[str, Any],
                       manifest_paths: set[str] | None) -> list[dict[str, Any]]:
    """Bilinen güncel kabul girdisinin girdi kısıtları (``not_authorized_input``): kalıcı bayatlık bayrakları +
    bu girdi için yazılmış plan kapıları. Yerel ve bağlı türetilmiş yolda aynı küme; bütünlük hatası → ret."""
    gates = _stale_gates(entry["checkpoint"], _persisted_stale_products(entry), manifest_paths)
    return _merge_gates(gates, _planned_input_gates(analysis_root, analysis_id, city_id, entry["checkpoint"],
                                                    entry["entry_id"]))


def _merge_gates(gates: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = {g["id"] for g in gates}
    return gates + [g for g in extra if g["id"] not in ids and not ids.add(g["id"])]


def _saved_plan_gates(analysis_root: Path, analysis_id: str, city_id: str, checkpoint: str, entry_id: str,
                      manifest_paths: set[str]) -> list[dict[str, Any]]:
    """Planlamada korunacak kaydedilmiş plan kısıtları: hedefleri yürütme manifestinde bulunmalıdır; aynı kimlikli
    ama farklı içerikli kısıtlar sonradan çakışma denetiminde reddedilir (:func:`_require_restrictions`)."""
    out = _planned_input_gates(analysis_root, analysis_id, city_id, checkpoint, entry_id)
    for g in out:
        targets = g.get("applies_to") or []
        if not targets or any(not t.startswith("scientific/") or t[len("scientific/"):] not in manifest_paths
                              for t in targets):
            raise PackageError("release_not_eligible", f"saved_restriction_files_missing:{g.get('id')}")
    return out


def _require_restrictions(gates: list[dict[str, Any]], required: list[dict[str, Any]]) -> None:
    """Bilinen kısıtların her biri kapı listesinde birebir bulunmalı: eksik → ``package_plan_restrictions_missing``,
    aynı kimlik farklı içerik → ``package_plan_restriction_conflict`` (kapalı-başarısız)."""
    by_id = {g.get("id"): g for g in gates}
    conflict = sorted(g["id"] for g in required if g["id"] in by_id and by_id[g["id"]] != g)
    if conflict:
        raise PackageError("package_plan_restriction_conflict", conflict)
    missing = sorted(g["id"] for g in required if g["id"] not in by_id)
    if missing:
        raise PackageError("package_plan_restrictions_missing", missing)


# ---- plan --------------------------------------------------------------------------------------------------------
_CP03_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CP03_PRESENTATION_ID_RE = re.compile(r"pres-[0-9a-f]{16}")

_CP03_PERIOD_Q0 = (
    "fixed_reference",
    "fixed_reference_sensitivity",
    "rolling_reference_2022_2026",
    "historical",
    "protect_baseline",
)
_CP03_PERIOD_Q1 = ("fixed_reference", "historical", "protect_baseline")

_CP03_RASTER_PATHS = tuple(
    [f"period/Q0/{n}{s}.tif" for n in _CP03_PERIOD_Q0 for s in ("", "_support")]
    + [f"period/Q1/{n}{s}.tif" for n in _CP03_PERIOD_Q1 for s in ("", "_support")]
    + [f"annual/Q0/{n}.tif" for n in ("complete_summer_median", "summer_status")]
    + [f"monthly/Q0/{n}.tif" for n in ("monthly_median", "monthly_obs_count")]
)
_CP03_OTHER_PATHS = tuple(
    [f"unit_weights/{n}.parquet" for n in ("admin_districts", "admin_neighborhoods")]
    + ["run_summary.json"]
    + [
        f"evidence/{n}.json"
        for n in (
            "checks",
            "inputs",
            "reference_pilot_comparison",
            "results",
            "unit_weights",
            "value_ranges",
            "verification_v01_v10",
        )
    ]
)
_CP03_ALLOWED_PATHS = frozenset(_CP03_RASTER_PATHS + _CP03_OTHER_PATHS)
_CP03_LOCAL_ONLY_PATHS = frozenset(
    {
        "diagnostics/temporal_p90_historical_Q0.tif",
        "evidence/aggregate_counts.json",
    }
)
_CP03_GATE_NAME = "comparison_restricted"
_CP03_GATE_SCOPE = frozenset("scientific/" + p for p in _CP03_RASTER_PATHS)


def _cp03_fail(reason: str) -> None:
    raise PackageError("release_not_eligible", reason)


def _cp03_sha(value: Any) -> bool:
    return isinstance(value, str) and _CP03_SHA256_RE.fullmatch(value) is not None


def _cp03_no_private_duplicates(man, files):
    def _norm(h):
        return h.strip().lower() if isinstance(h, str) else None

    manifest_files = man.get("files") if isinstance(man, dict) else None
    if not manifest_files:
        _cp03_fail('cp03_private_duplicate')

    by_path = {}
    for entry in manifest_files:
        path = entry.get("path")
        if isinstance(path, str):
            by_path[path] = _norm(entry.get("sha256"))

    private_hashes = set()
    for private_path in _CP03_LOCAL_ONLY_PATHS:
        digest = by_path.get(private_path)
        if not digest:
            # A missing private reference means the check cannot be performed.
            _cp03_fail('cp03_private_duplicate')
        private_hashes.add(digest)

    if len(_CP03_LOCAL_ONLY_PATHS) < 2:
        _cp03_fail('cp03_private_duplicate')

    for f in files:
        digest = _norm(f.get("sha256"))
        if not digest or digest in private_hashes:
            _cp03_fail('cp03_private_duplicate')

    return True


def _cp03_scope(man: Any, acc: Any, entry: Any, gates: Any) -> list:
    """Return the exact manifest rows releasable for HEAT CP03, else raise."""
    if not isinstance(man, dict):
        _cp03_fail("cp03_manifest_invalid")
    if not isinstance(acc, dict):
        _cp03_fail("cp03_acceptance_invalid")
    if not isinstance(entry, dict):
        _cp03_fail("cp03_entry_invalid")

    run_id = man.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        _cp03_fail("cp03_run_id_invalid")

    access = man.get("derived_access")
    if (
        not isinstance(access, dict)
        or access.get("classification") != "RESTRICTED"
        or access.get("redistribution") != "not_permitted"
    ):
        _cp03_fail("cp03_access_not_restricted")

    # Entry
    if entry.get("state") != "accepted_with_limitations":
        _cp03_fail("cp03_entry_state")
    if entry.get("run_id") != run_id:
        _cp03_fail("cp03_entry_run_mismatch")
    man_sha = entry.get("manifest_sha256")
    if not _cp03_sha(man_sha):
        _cp03_fail("cp03_entry_manifest_sha")
    origin = entry.get("origin")
    pres_id = origin.get("presentation_id") if isinstance(origin, dict) else None
    if not isinstance(pres_id, str) or not _CP03_PRESENTATION_ID_RE.fullmatch(pres_id):
        _cp03_fail("cp03_presentation_id_invalid")

    # Acceptance
    if acc.get("status") != "ACCEPTED_WITH_LIMITATIONS":
        _cp03_fail("cp03_acceptance_status")
    if acc.get("run_id") != run_id:
        _cp03_fail("cp03_acceptance_run_mismatch")
    scope = acc.get("archive_scope")
    if not isinstance(scope, dict):
        _cp03_fail("cp03_archive_scope_missing")
    if scope.get("decision_id") != "D03":
        _cp03_fail("cp03_decision_mismatch")
    if scope.get("approved") is not True:
        _cp03_fail("cp03_not_approved")
    if scope.get("access_class") != "RESTRICTED":
        _cp03_fail("cp03_scope_access_class")
    if scope.get("redistribution") != "not_permitted":
        _cp03_fail("cp03_scope_redistribution")
    if not _cp03_sha(scope.get("run_manifest_sha256")) or scope["run_manifest_sha256"] != man_sha:
        _cp03_fail("cp03_run_manifest_sha_mismatch")
    if scope.get("presentation_id") != pres_id:
        _cp03_fail("cp03_scope_presentation_mismatch")
    pres_sha = scope.get("presentation_manifest_sha256")
    if not _cp03_sha(pres_sha):
        _cp03_fail("cp03_presentation_sha_invalid")
    pres = acc.get("presentation")
    if not isinstance(pres, dict):
        _cp03_fail("cp03_presentation_missing")
    if pres.get("presentation_id") != pres_id:
        _cp03_fail("cp03_presentation_id_mismatch")
    if pres.get("manifest_sha256") != pres_sha:
        _cp03_fail("cp03_presentation_sha_mismatch")

    # Approval path list: exact, complete, no duplicates
    approved_paths = scope.get("paths")
    if not isinstance(approved_paths, list) or not all(
        isinstance(p, str) for p in approved_paths
    ):
        _cp03_fail("cp03_approval_paths_invalid")
    if len(approved_paths) != len(set(approved_paths)):
        _cp03_fail("cp03_approval_paths_duplicate")
    if set(approved_paths) != _CP03_ALLOWED_PATHS:
        _cp03_fail("cp03_approval_paths_mismatch")

    # Source manifest rows
    files = man.get("files")
    if not isinstance(files, list):
        _cp03_fail("cp03_files_invalid")
    seen = set()
    selected = []
    for row in files:
        private = isinstance(row, dict) and row.get("path") == "diagnostics/temporal_p90_historical_Q0.tif"
        columns = {"path", "sha256", "bytes", "class"} if private else {"path", "sha256", "bytes"}
        if private and row.get("class") != "PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION":
            _cp03_fail("cp03_diagnostic_class_invalid")
        if not isinstance(row, dict) or set(row) != columns:
            _cp03_fail("cp03_row_invalid")
        path = row["path"]
        if not isinstance(path, str) or not path:
            _cp03_fail("cp03_row_invalid")
        if not _cp03_sha(row["sha256"]):
            _cp03_fail("cp03_row_sha_invalid")
        size = row["bytes"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            _cp03_fail("cp03_row_bytes_invalid")
        if path in seen:
            _cp03_fail("cp03_manifest_duplicate")
        seen.add(path)
        if path in _CP03_ALLOWED_PATHS:
            selected.append(row)
        elif path not in _CP03_LOCAL_ONLY_PATHS:
            _cp03_fail("cp03_manifest_unexpected")
    if not _CP03_LOCAL_ONLY_PATHS <= seen:
        _cp03_fail("cp03_local_only_missing")
    if not _CP03_ALLOWED_PATHS <= seen:
        _cp03_fail("cp03_manifest_missing")

    # Gate
    if not isinstance(gates, list):
        _cp03_fail("cp03_gate_invalid")
    matches = [
        g
        for g in gates
        if isinstance(g, dict)
        and g.get("enforcement") == _CP03_GATE_NAME
    ]
    if len(matches) != 1:
        _cp03_fail("cp03_gate_count")
    applies = matches[0].get("applies_to")
    if not isinstance(applies, list) or not all(isinstance(p, str) for p in applies):
        _cp03_fail("cp03_gate_scope_invalid")
    if len(applies) != len(set(applies)) or set(applies) != _CP03_GATE_SCOPE:
        _cp03_fail("cp03_gate_scope_mismatch")

    _cp03_no_private_duplicates(man, selected)
    return selected


def plan(analysis_root: Path, city_id: str, checkpoint: str, *, analysis_id: str = "HEAT", verify_files: bool = True,
         stale_products: tuple[str, ...] | list[str] | set[str] = ()) -> dict[str, Any]:
    """Salt okuma paket planı. ``_records`` (bayt) anahtarı plan kimliğine ve yazılan plana girmez."""
    from ..cloud import derived as D

    analysis_root = Path(analysis_root)
    dataset_id = derived_dataset_id(analysis_id, checkpoint, city_id)
    e = _current_entry(analysis_root, analysis_id, city_id, checkpoint)
    run = _under(analysis_root, e["run_dir"])
    man = _verified_manifest(run, e["manifest_sha256"])
    files: list[dict[str, Any]] = []

    def add(component: str, base: Path, base_rel: str, entries: list[dict[str, Any]]) -> None:
        for f in entries:
            rel = _safe_rel(f["path"])
            p = _under(base, rel)
            size = f.get("bytes", f.get("size"))
            if not p.is_file() or (size is not None and p.stat().st_size != int(size)):
                raise PackageError("release_not_eligible", f"file_missing_or_size:{base_rel}/{rel}")
            if verify_files and sha256_file(p) != f["sha256"]:
                raise PackageError("release_not_eligible", f"file_sha_mismatch:{base_rel}/{rel}")
            files.append({"relpath": f"{component}/{rel}", "source": f"{base_rel}/{rel}", "sha256": f["sha256"],
                          "size": p.stat().st_size})

    run_rel = _safe_rel(e["run_dir"])
    add("scientific", run, run_rel, man["files"])
    files.append({"relpath": "scientific/manifest.json", "source": f"{run_rel}/manifest.json",
                  "sha256": e["manifest_sha256"], "size": (run / "manifest.json").stat().st_size})
    manifest_paths = {f["path"] for f in man["files"]}
    # kabul kaydına bağlı türetilmiş ürün uzantısı (ör. CP02 aylık/yıllık ürünler): ``scientific/<önek>/...``. Kabul
    # başına tek uzantı bağlanır; kimliği ``identities.extension_ids`` içindedir (yollar Windows yol sınırına yakın)
    ext = _bound_extension(analysis_root, analysis_id, city_id, checkpoint, e)
    if ext is not None:
        add(f"scientific/{ext['prefix']}", ext["dir"], ext["rel"], ext["manifest"]["files"])
        files.append({"relpath": f"scientific/{ext['prefix']}/manifest.json",
                      "source": f"{ext['rel']}/manifest.json", "sha256": ext["manifest_sha256"],
                      "size": (ext["dir"] / "manifest.json").stat().st_size})
    gates, gate_records, acc_raw = gates_for_entry(analysis_root, e, manifest_paths=manifest_paths,
                                                   stale_products=set(stale_products) | _persisted_stale_products(e),
                                                   package_paths={f["relpath"] for f in files})
    # bu girdi için kaydedilmiş planların kısıtları yeni planda korunur (çağıran vermese de; bozuk plan → ret)
    saved = _saved_plan_gates(analysis_root, analysis_id, city_id, checkpoint, e["entry_id"], manifest_paths)
    gates = _merge_gates(gates, saved)
    _require_restrictions(gates, saved)  # aynı kimlik farklı içerik → çakışma
    acc = json.loads(acc_raw.decode("utf-8"))
    if checkpoint == "CP03":
        if analysis_id != "HEAT" or city_id != "istanbul":
            _cp03_fail("cp03_unapproved_context")
        permitted = {"scientific/" + r["path"] for r in _cp03_scope(man, acc, e, gates)}
        files = [f for f in files if f["relpath"] in permitted or f["relpath"] == "scientific/manifest.json"]
        if len(files) != len(permitted) + 1:
            _cp03_fail("cp03_approved_files_missing")
    records: dict[str, bytes] = {"acceptance.json": acc_raw, **gate_records}

    # sunum (gözlem arşivi figürleri) — yalnız kayıt girdisinin bağlı olduğu, SHA'sı kabul kaydında olan paket
    pres_ids: list[str] = []
    pres_id = (e.get("origin") or {}).get("presentation_id")
    pres_sha = None
    if pres_id:
        rec_pres = acc.get("presentation") or {}
        if rec_pres.get("presentation_id") != pres_id or len(rec_pres.get("manifest_sha256") or "") != 64:
            raise PackageError("release_not_eligible", "presentation_not_bound_by_acceptance")
        if not re.fullmatch(r"pres-[0-9a-f]{16}", pres_id):
            raise PackageError("unsafe_path", pres_id)
        pres_rel = f"{analysis_id}/{city_id}/{checkpoint}/presentations/{e['run_id']}/{pres_id}"
        pres = _under(analysis_root, pres_rel)
        pman = _verified_manifest(pres, rec_pres["manifest_sha256"])
        if pman.get("referenced_files"):
            raise PackageError("release_not_eligible", "presentation_references_unsupported")
        add(f"archive_figures/{pres_id}", pres, pres_rel, pman["files"])
        files.append({"relpath": f"archive_figures/{pres_id}/manifest.json", "source": f"{pres_rel}/manifest.json",
                      "sha256": rec_pres["manifest_sha256"], "size": (pres / "manifest.json").stat().st_size})
        pres_ids, pres_sha = [pres_id], rec_pres["manifest_sha256"]

    # sahip karar kayıtları + bağlı hücre karar dosyaları
    decision_shas: dict[str, str] = {}
    decisions_cp: dict[str, Any] = {}
    for tmpl in DECISION_RECORDS.get(checkpoint, ()):
        name = tmpl.format(city=city_id)
        try:
            raw = _decision_resource(name)
        except OSError:
            raise PackageError("release_not_eligible", f"owner_decision_record_missing:{name}") from None
        records[f"owner_decisions/{name}"] = raw
        decision_shas[name] = fingerprint_bytes(raw)
        if name.endswith("_cp01.json"):
            decisions_cp = json.loads(raw.decode("utf-8"))
    for did in CELL_DECISIONS.get(checkpoint, ()):
        d = (decisions_cp.get("decisions") or {}).get(did)
        if not d or d.get("status") != "ACCEPTED":
            raise PackageError("release_not_eligible", f"cell_decision_missing:{did}")
        for prod in d.get("products") or []:
            cf = prod.get("cells_file") or {}
            raw = _read_bound(analysis_root, cf.get("path", ""), cf.get("sha256", ""), f"{did}:{prod.get('product_id')}")
            records[f"decisions/{did}/{PurePosixPath(cf['path']).name}"] = raw

    # erişim sınıfı: en kısıtlayıcı (manifest ``derived_access`` + sonuç kayıtları); bilinmeyen → ret
    classes = [(man.get("derived_access") or {}).get("classification")]
    results_path = run / "evidence" / "results.json"
    result_ids: list[str] = []
    if "evidence/results.json" in manifest_paths:
        for r in json.loads(results_path.read_text(encoding="utf-8")).get("records") or []:
            classes.append((r.get("derived_access") or {}).get("classification"))
            if r.get("result_id"):
                result_ids.append(r["result_id"])
    if ext is not None:
        classes.append((ext["manifest"].get("derived_access") or {}).get("classification") or "UNKNOWN")
    classes = [c for c in classes if c is not None]
    if not classes or any(c not in ACCESS_RANK for c in classes):
        raise PackageError("release_not_eligible", f"access_class_unknown:{sorted(set(map(str, classes)))}")
    access_class = max(classes, key=lambda c: ACCESS_RANK[c])

    ordinal = _acceptance_ordinal(analysis_root, analysis_id, city_id, e)
    version = f"{ordinal}.0.0"
    d7 = (decisions_cp.get("decisions") or {}).get("CP01-D7") if checkpoint == "CP01" else None
    display = ({"approved_range_degC": [float(x) for x in d7["range_degC"]], "decision": "CP01-D7", "display_only": True}
               if d7 and d7.get("status") == "ACCEPTED" else None)
    od = e.get("owner_decision") or {}
    derived = {"schema": D.DERIVED_SCHEMA, "dataset_id": dataset_id, "version": version, "kind": "scientific_derived",
               "analysis_id": analysis_id, "checkpoint": checkpoint, "city_id": city_id,
               "acceptance": {"state": e["state"], "entry_id": e["entry_id"], "ordinal": f"a{ordinal}",
                              "decision_ref": od.get("decision_ref"),
                              "decided_at": od.get("decided_at"), "status": acc.get("status")},
               "identities": {"scientific_result_ids": sorted(result_ids),
                              "computation_fingerprints": sorted(e.get("computation_fingerprints") or []),
                              "presentation_ids": pres_ids, "run_id": e["run_id"],
                              "run_manifest_sha256": e["manifest_sha256"], "presentation_manifest_sha256": pres_sha,
                              **({"extension_ids": [ext["id"]], "extension_manifest_sha256": ext["manifest_sha256"]}
                                 if ext is not None else {})},
               "display": display, "limitations": list(od.get("limitations") or e.get("limitations") or [])}
    records.update({
        "derived.json": _json_bytes(derived),
        "version.json": _json_bytes({"dataset_id": dataset_id, "version": version, "entry_id": e["entry_id"]}),
        "lineage.json": _json_bytes({"inputs": e.get("inputs") or [], "implementation": e.get("implementation"),
                                     "implementation_version": e.get("implementation_version"),
                                     "method_sha256": e.get("method_sha256"),
                                     "code_commit": (acc.get("accepted_run") or {}).get("code_commit"),
                                     "basis": e.get("basis"), "owner_decision_records_sha256": decision_shas}),
        "quality.json": _json_bytes({"state": e["state"], "limitations": derived["limitations"],
                                     "gates": [g["id"] for g in gates]}),
        "integrity.json": _json_bytes({"run_manifest_sha256": e["manifest_sha256"],
                                       "presentation_manifest_sha256": pres_sha,
                                       **({"extension_manifest_sha256": ext["manifest_sha256"]} if ext is not None else {}),
                                       "files": len(files), "bytes": sum(f["size"] for f in files)}),
        # yalnız değişmez kimlik alanları + kabul kararı (olay/yayın listeleri planı değiştirmesin)
        "registry_entry.json": _json_bytes({**{k: e.get(k) for k in IDENTITY_FIELDS}, "state": e["state"],
                                            "owner_decision": e.get("owner_decision"),
                                            "identity_sha256": e.get("identity_sha256")}),
        "gates.json": _json_bytes({"schema": D.GATES_SCHEMA, "gates": gates}),
    })
    D.validate_records(dataset_id, version, records, [f["relpath"] for f in files])

    if checkpoint == "CP03":
        _cp03_no_private_duplicates(man, files + [{"sha256": fingerprint_bytes(raw)} for raw in records.values()])
    inv: dict[str, dict[str, int]] = {}
    for f in files:
        comp = f["relpath"].split("/", 1)[0]
        s = inv.setdefault(comp, {"files": 0, "bytes": 0})
        s["files"] += 1
        s["bytes"] += f["size"]
    inv["records"] = {"files": len(records), "bytes": sum(len(b) for b in records.values())}
    out = {"schema": PLAN_SCHEMA, "dataset_id": dataset_id, "version": version, "access_class": access_class,
           "analysis_id": analysis_id, "city_id": city_id, "checkpoint": checkpoint, "entry_id": e["entry_id"],
           "run_id": e["run_id"], "verified_file_sha256": bool(verify_files),
           "files": sorted(files, key=lambda f: f["relpath"]),
           "records": {k: {"sha256": fingerprint_bytes(v), "size": len(v)} for k, v in sorted(records.items())},
           "gates": gates, "inventory": inv,
           "total": {"files": len(files) + len(records), "bytes": sum(s["bytes"] for s in inv.values())},
           "publication": "NOT_AUTHORIZED"}
    out["plan_sha256"] = fingerprint(out)
    out["_records"] = records
    return out


def public_plan(p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in p.items() if not k.startswith("_")}


def write_plan(analysis_root: Path, p: dict[str, Any]) -> Path:
    """Planı yalnız-oluştur yazar: ``<analiz>/<şehir>/registry/package_plans/<checkpoint>-<sürüm>.json``."""
    body = public_plan(p)
    if fingerprint({k: v for k, v in body.items() if k != "plan_sha256"}) != body.get("plan_sha256"):
        raise PackageError("package_plan_integrity_failure")
    folder = Path(analysis_root) / p["analysis_id"] / p["city_id"] / "registry" / "package_plans"
    path = folder / f"{p['checkpoint']}-{p['version']}.json"
    folder.mkdir(parents=True, exist_ok=True)
    with fsutil.locked(folder / ".package_plans.lock", "package-plan", timeout_s=30.0):
        old = fsutil.read_json(path)
        if old is not None:
            if old.get("plan_sha256") != body["plan_sha256"]:
                raise PackageError("package_plan_conflict", path.name)
            return path
        fsutil.atomic_write_json(path, body, sort_keys=True)
    return path


def release_inputs(analysis_root: Path, p: dict[str, Any]) -> tuple[list[Any], dict[str, bytes]]:
    """Plandan ``derived.publish`` girdileri. Kayıt baytları planla yeniden doğrulanır; dosyalar yayında tam
    SHA ile doğrulanır (``publish_release``). Önce plan bütünlüğü doğrulanır; plan hâlâ güncel kabul girdisine ait
    olmalı ve o girdinin bilinen kısıtlarını (kalıcı bayatlık bayrakları + kaydedilmiş plan kapıları) birebir
    içermelidir — eski/kısıtsız bellek içi plan yayın girdisi üretemez."""
    from ..objectstore.publication import ReleaseFile

    body = public_plan(p)
    if fingerprint({k: v for k, v in body.items() if k != "plan_sha256"}) != body.get("plan_sha256"):
        raise PackageError("package_plan_integrity_failure")
    records = p.get("_records") or {}
    if set(records) != set(p["records"]) or any(fingerprint_bytes(records[k]) != v["sha256"] for k, v in p["records"].items()):
        raise PackageError("package_records_mismatch")
    try:
        rec_gates = json.loads(records["gates.json"].decode("utf-8")).get("gates")
    except (KeyError, ValueError, AttributeError):
        raise PackageError("package_records_mismatch", "gates.json") from None
    if rec_gates != p["gates"]:
        raise PackageError("package_records_mismatch", "gates.json")
    e = _current_entry(Path(analysis_root), p["analysis_id"], p["city_id"], p["checkpoint"])
    if e["entry_id"] != p["entry_id"]:
        raise PackageError("package_plan_not_current", {"plan_entry_id": p["entry_id"], "current_entry_id": e["entry_id"]})
    _require_restrictions(p["gates"], _entry_input_gates(Path(analysis_root), p["analysis_id"], p["city_id"], e, None))
    if e["checkpoint"] == "CP03":
        current = plan(analysis_root, p["city_id"], "CP03", analysis_id=p["analysis_id"])
        if public_plan(current) != body:
            _cp03_fail("cp03_release_scope_changed")
    files = [ReleaseFile(f["relpath"], _under(analysis_root, f["source"]), f["sha256"], f["size"]) for f in p["files"]]
    return files, dict(records)


# ---- tüketim: tek çözücü -----------------------------------------------------------------------------------------
def _local(analysis_root: Path, analysis_id: str, city_id: str, checkpoint: str, rel: str,
           stale_products: tuple[str, ...] | list[str] | set[str] = ()) -> dict[str, Any]:
    """Yerel çözüm. Dönüş: ``{"local": {...}}`` (doğrulanmış yerel yürütme) veya ``{"local": None, "bind": ...}``.
    ``bind`` None → yerelde güncel kabul bilinmiyor (kayıt yok / kabul yok); aksi hâlde türetilmiş sürüm bu kabul
    girdisine (``entry_id`` + yürütme manifest SHA'sı) bağlı OLMALIDIR. Yürütme klasörü hiç yoksa ``missing``
    (bağlı geri dönüş); klasör var ama manifest yok/SHA farklı → bozuk, geri dönüş yok (kapalı-başarısız)."""
    if checkpoint == "CP03" and rel not in _CP03_ALLOWED_PATHS:
        raise PackageError("accepted_product_member_not_found", rel)
    reg = AcceptedRegistry(analysis_root, analysis_id, city_id)
    if not reg.path.is_file():
        return {"local": None, "bind": None}
    e = reg.current(checkpoint)
    if e is None or e["state"] not in ACCEPTED_STATES:
        return {"local": None, "bind": None}
    bind = {"entry_id": e["entry_id"], "run_manifest_sha256": e["manifest_sha256"]}
    run = _under(analysis_root, e["run_dir"])
    mp = run / "manifest.json"
    if not run.exists():
        # yerel yürütme yok → yalnız bu kabule bağlı DATA türetilmiş sürümü; girdinin kalıcı bayatlık bayrakları ve
        # yazılmış plan kısıtları bu yolda da uygulanır (bütünlük hatası → ret)
        return {"local": None, "bind": bind,
                "restrictions": _entry_input_gates(analysis_root, analysis_id, city_id, e, None)}
    if not mp.is_file() or sha256_file(mp) != e["manifest_sha256"]:
        raise PackageError("local_manifest_integrity_failure", e["entry_id"])  # sessizce başka kaynağa geçilmez
    man = json.loads(mp.read_text(encoding="utf-8"))
    spec = EXTENSIONS.get(checkpoint)
    if spec is not None and rel.startswith(spec[2] + "/"):
        # kabul kaydına bağlı uzantı üyesi: ``<önek>/<uzantı içi yol>`` (uzantı kimliği kabul kaydından)
        ext = _bound_extension(analysis_root, analysis_id, city_id, checkpoint, e)
        sub = rel[len(spec[2]) + 1:]
        f = next((x for x in ext["manifest"]["files"] if x["path"] == sub), None)
        if f is None:
            raise PackageError("accepted_product_member_not_found", rel)
        p = _under(ext["dir"], sub)
    else:
        f = next((x for x in man["files"] if x["path"] == rel), None)
        if f is None:
            raise PackageError("accepted_product_member_not_found", rel)
        p = _under(run, rel)
    if not p.is_file() or sha256_file(p) != f["sha256"]:
        raise PackageError("local_product_integrity_failure", rel)  # sessizce başka kaynağa geçilmez
    mpaths = {x["path"] for x in man["files"]}
    gates, gate_records, _ = gates_for_entry(analysis_root, e, manifest_paths=mpaths, stale_products=stale_products)
    gates = _merge_gates(gates, _entry_input_gates(analysis_root, analysis_id, city_id, e, mpaths))
    return {"local": {"entry": e, "path": p, "sha256": f["sha256"], "gates": gates, "gate_records": gate_records},
            "bind": bind}


def _applicable(gates: list[dict[str, Any]], rel: str) -> list[dict[str, Any]]:
    from ..cloud import derived as D
    return D.gates_for(gates, f"scientific/{rel}")


def _derived_version(data_root: Path, dataset_id: str, bind: dict[str, Any] | None) -> str:
    from ..cloud import derived as D
    cur = [r for r in D.list_releases(data_root) if r.get("dataset_id") == dataset_id and r.get("status") == "authorized_current"]
    if not cur:
        raise PackageError("accepted_product_unavailable", f"no authorized_current derived release of {dataset_id}")
    if len(cur) > 1:
        raise PackageError("accepted_product_ambiguous", sorted(r["version"] for r in cur))
    version = cur[0]["version"]
    if bind is not None:
        try:
            d = D.describe(data_root, dataset_id, version, detail=True)
        except D.DerivedError as exc:
            raise PackageError(exc.code, exc.detail) from None
        got = {"entry_id": (d.get("acceptance") or {}).get("entry_id"),
               "run_manifest_sha256": (d.get("identities") or {}).get("run_manifest_sha256")}
        if got != bind:
            raise PackageError("derived_release_acceptance_mismatch",
                               {"version": version, "expected_entry_id": bind["entry_id"], "release_entry_id": got["entry_id"]})
    return version


def _check_fallback_restrictions(checkpoint: str, rel: str, stale_products: tuple[str, ...] | list[str] | set[str],
                                 restrictions: list[dict[str, Any]], purpose: str) -> list[str]:
    """Türetilmiş sürüm yolunda da çağıranın bayatlık kısıtları ve bilinen güncel kabul girdisinin kısıtları (kalıcı
    bayatlık bayrakları + yazılmış plan kapıları) uygulanır (sürüm kapılarına ek olarak). ``archive`` amacında
    uygulanmaz ama üyeye uyan yerel kısıtların kimlikleri döner (meta veride açıkça bildirilir)."""
    gates = _merge_gates(_stale_gates(checkpoint, stale_products, None), list(restrictions))
    app = [g["id"] for g in _applicable(gates, rel) if g.get("enforcement") == "not_authorized_input"]
    if purpose == "analysis_input" and app:
        raise PackageError("derived_input_not_authorized_by_gate", app[0])
    return app


def accepted_product(analysis_root: Path, city_id: str, checkpoint: str, item: str, *, analysis_id: str = "HEAT",
                     purpose: str = "analysis_input", data_root: Path | None = None, store: Any = None,
                     cache: Any = None, stale_products: tuple[str, ...] | list[str] | set[str] = ()) -> dict[str, Any]:
    """Kabul edilmiş bir ürün üyesinin (yürütmeye göre yol, ör. ``lst_scene/<ürün>.tif``) doğrulanmış yolu.
    ``stale_products``: planlamadaki gibi çağıranın güncel bayatlık bulguları (her iki yolda uygulanır)."""
    if purpose not in PURPOSES:
        raise PackageError("invalid_read_purpose", purpose)
    rel = _safe_rel(item)
    res = _local(Path(analysis_root), analysis_id, city_id, checkpoint, rel, stale_products)
    loc = res["local"]
    dataset_id = derived_dataset_id(analysis_id, checkpoint, city_id)
    if loc is not None:
        app = _applicable(loc["gates"], rel)
        if purpose == "analysis_input":
            for g in app:
                if g["enforcement"] == "not_authorized_input":
                    raise PackageError("derived_input_not_authorized_by_gate", g["id"])
                if g["enforcement"] == "comparison_restricted":
                    continue  # tekil okuma serbest; birlikte kullanım yalnız :func:`authorize_comparison` ile
                raise PackageError("derived_gate_requires_gated_reader", g["id"])
        return {"source": "local", "path": str(loc["path"]), "sha256": loc["sha256"], "entry_id": loc["entry"]["entry_id"],
                "dataset_id": dataset_id, "purpose": purpose, "authorized_input": purpose == "analysis_input",
                "gates_unapplied": [g["id"] for g in app] if purpose == "archive" else [],
                "comparison_restricted": [g["id"] for g in app if g["enforcement"] == "comparison_restricted"]}
    if data_root is None or store is None or cache is None:
        raise PackageError("accepted_product_unavailable", "no verified local run and no DATA store configured")
    from ..cloud import derived as D
    local_only = _check_fallback_restrictions(checkpoint, rel, stale_products, res.get("restrictions") or [], purpose)
    version = _derived_version(Path(data_root), dataset_id, res["bind"])
    try:
        out = D.materialize(Path(data_root), store, cache, dataset_id, version, f"scientific/{rel}", purpose=purpose)
    except D.DerivedError as exc:
        raise PackageError(exc.code, exc.detail) from None
    # arşiv okumasında sürüm kapılarına ek olarak uygulanmayan yerel kısıtlar da açıkça listelenir
    out["gates_unapplied"] = list(out.get("gates_unapplied") or []) + [g for g in local_only
                                                                         if g not in (out.get("gates_unapplied") or [])]
    return {"source": "derived", "dataset_id": dataset_id, "version": version, **out,
            "local_restrictions_unapplied": local_only}


def accepted_raster(analysis_root: Path, city_id: str, checkpoint: str, item: str, *, analysis_id: str = "HEAT",
                    data_root: Path | None = None, store: Any = None, cache: Any = None,
                    stale_products: tuple[str, ...] | list[str] | set[str] = ()):
    """Analiz girdisi raster: ``exclude_cells`` kapıları uygulanmış maskeli dizi (yerel veya türetilmiş sürüm)."""
    import numpy as np
    from osgeo import gdal

    rel = _safe_rel(item)
    res = _local(Path(analysis_root), analysis_id, city_id, checkpoint, rel, stale_products)
    loc = res["local"]
    if loc is None:
        if data_root is None or store is None or cache is None:
            raise PackageError("accepted_product_unavailable", "no verified local run and no DATA store configured")
        from ..cloud import derived as D
        _check_fallback_restrictions(checkpoint, rel, stale_products, res.get("restrictions") or [], "analysis_input")
        dataset_id = derived_dataset_id(analysis_id, checkpoint, city_id)
        version = _derived_version(Path(data_root), dataset_id, res["bind"])
        try:
            arr, meta = D.read_raster(Path(data_root), store, cache, dataset_id, version, f"scientific/{rel}")
        except D.DerivedError as exc:
            raise PackageError(exc.code, exc.detail) from None
        return arr, {"source": "derived", "dataset_id": dataset_id, "version": version, **meta}
    app_all = _applicable(loc["gates"], rel)
    for g in app_all:
        if g["enforcement"] == "not_authorized_input":
            raise PackageError("derived_input_not_authorized_by_gate", g["id"])
    app = [g for g in app_all if g["enforcement"] == "exclude_cells"]
    gdal.UseExceptions()
    ds = gdal.Open(str(loc["path"]))
    try:
        if app and ds.RasterCount != 1:
            raise PackageError("derived_gate_unsupported_raster_layout", f"bands={ds.RasterCount}")
        b = ds.GetRasterBand(1)
        arr = b.ReadAsArray()
        nodata = b.GetNoDataValue()
        mask = np.zeros(arr.shape, dtype=bool)
        if not b.GetMaskFlags() & gdal.GMF_ALL_VALID:
            mask |= b.GetMaskBand().ReadAsArray() == 0
    finally:
        ds = None
    if nodata is not None:
        mask |= arr == nodata
    if np.issubdtype(arr.dtype, np.floating):
        mask |= np.isnan(arr)
    stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    applied = []
    for g in app:
        raw = loc["gate_records"][g["cells"]["path"][len("records/"):]]
        cells = [(int(r["row"]), int(r["col"])) for r in csv.DictReader(io.StringIO(raw.decode("utf-8")))
                 if r["product_id"] == stem]
        if any(not (0 <= y < arr.shape[0] and 0 <= x < arr.shape[1]) for y, x in cells):
            raise PackageError("derived_gate_cells_out_of_bounds", g["id"])
        for y, x in cells:
            mask[y, x] = True
        applied.append({"id": g["id"], "cells": len(cells)})
    return np.ma.MaskedArray(arr, mask=mask), {"source": "local", "entry_id": loc["entry"]["entry_id"],
                                              "gates_applied": applied, "relpath": rel,
                                              "comparison_restricted": [g["id"] for g in app_all
                                                                        if g["enforcement"] == "comparison_restricted"]}


def authorize_comparison(analysis_root: Path, city_id: str, checkpoint: str, item_a: str, item_b: str, *,
                         use: str = "descriptive_comparison", analysis_id: str = "HEAT", data_root: Path | None = None,
                         store: Any = None, stale_products: tuple[str, ...] | list[str] | set[str] = ()) -> dict[str, Any]:
    """Aynı kabul edilmiş checkpoint ürününün iki üyesinin birlikte kullanımı (karşılaştırma) için TEK karar noktası.

    İzin yoksa ``PackageError("derived_comparison_not_authorized", karar)``; her iki üye analiz girdisi olarak yetkili
    olmalı (yerel doğrulanmış kabul veya bağlı türetilmiş sürüm) ve karşılaştırma kapısı altında kısıt kaydı taşımalıdır
    (kapsam dışı → ``derived_comparison_not_covered``). Eğilim / fiziksel değişim / nedensel atıf her zaman yasaktır.
    Karar kuralı DATA sözleşmesindeki :func:`thermalis.cloud.derived.comparison_decision` ile aynıdır."""
    from ..cloud import derived as D

    ra, rb = _safe_rel(item_a), _safe_rel(item_b)
    res_a = _local(Path(analysis_root), analysis_id, city_id, checkpoint, ra, stale_products)
    res_b = _local(Path(analysis_root), analysis_id, city_id, checkpoint, rb, stale_products)
    if res_a["local"] is None or res_b["local"] is None:
        if data_root is None or store is None:
            raise PackageError("accepted_product_unavailable", "no verified local run and no DATA store configured")
        dataset_id = derived_dataset_id(analysis_id, checkpoint, city_id)
        for rel, r in ((ra, res_a), (rb, res_b)):
            _check_fallback_restrictions(checkpoint, rel, stale_products, r.get("restrictions") or [], "analysis_input")
        version = _derived_version(Path(data_root), dataset_id, res_a["bind"])
        try:
            return D.authorize_comparison(Path(data_root), store, dataset_id, version, f"scientific/{ra}",
                                          f"scientific/{rb}", use=use)
        except D.DerivedError as exc:
            raise PackageError(exc.code, exc.detail) from None
    out = []
    for rel, loc in ((ra, res_a["local"]), (rb, res_b["local"])):
        for g in _applicable(loc["gates"], rel):
            if g["enforcement"] == "not_authorized_input":
                raise PackageError("derived_input_not_authorized_by_gate", g["id"])
        cg = [g for g in _applicable(loc["gates"], rel) if g["enforcement"] == "comparison_restricted"]
        if len(cg) != 1:
            raise PackageError("derived_comparison_not_covered" if not cg else "derived_comparison_gate_ambiguous", rel)
        raw = loc["gate_records"][cg[0]["restrictions"]["path"][len("records/"):]]
        if fingerprint_bytes(raw) != cg[0]["restrictions"]["sha256"]:
            raise PackageError("derived_gate_restrictions_tampered", cg[0]["id"])
        try:
            body = D.parse_restrictions(raw, cg[0]["id"])
        except D.DerivedError as exc:
            raise PackageError(exc.code, exc.detail) from None
        m = body["members"].get(f"scientific/{rel}")
        if m is None:
            raise PackageError("derived_comparison_not_covered", rel)
        out.append((m, body["v4_status"], cg[0]["id"]))
    if out[0][2] != out[1][2] or out[0][1] != out[1][1]:
        # farklı kapılardaki üyeler tek bir V4 kanıtıyla karşılaştırılamaz (sıraya bağlı karar olmaz)
        raise PackageError("derived_comparison_gate_mismatch", {"a": out[0][2], "b": out[1][2]})
    dec = D.comparison_decision(out[0][1], out[0][0], out[1][0], use)
    if not dec["permitted"]:
        raise PackageError("derived_comparison_not_authorized", dec)
    return {**dec, "source": "local", "entry_id": res_a["local"]["entry"]["entry_id"], "members": [ra, rb]}


__all__ = ["PackageError", "derived_dataset_id", "plan", "public_plan", "write_plan", "release_inputs",
           "accepted_product", "accepted_raster", "authorize_comparison", "gates_for_entry", "canonical_json"]
