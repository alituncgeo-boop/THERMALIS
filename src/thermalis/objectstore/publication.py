"""Değişmez sürüm yayın protokolü (bulut). Bu fazda üretim yayını AÇIK DEĞİLDİR.

Düzen (``releases/`` altında, yerel ``datasets/`` düzeninin karşılığı):

    releases/<SEG>/<SEG>/<sürüm>/payload/<göreli yol>        yalnız-oluştur
    releases/<SEG>/<SEG>/<sürüm>/records/version.json        yalnız-oluştur (bilimsel kayıt)
    releases/<SEG>/<SEG>/<sürüm>/records/quality.json        yalnız-oluştur
    releases/<SEG>/<SEG>/<sürüm>/records/integrity.json      yalnız-oluştur
    releases/<SEG>/<SEG>/<sürüm>/_COMMIT.json                yalnız-oluştur, EN SON yazılır
    state/datasets/<SEG>/<SEG>/releases.json                 türetilmiş işaretçi (If-Match ile güncellenir)

**Yetkili yayın kaydı ``_COMMIT.json``'dır.** Bir sürüm yalnız bu işaret varsa ve geçerliyse görünür;
önek altında nesnelerin bulunması tek başına hiçbir şey ifade etmez (yarım yayın görünmez).
İşaret, tüm nesneler yazılıp **her biri baştan sona okunarak SHA-256 ile bağımsız doğrulandıktan sonra**
yazılır ve her nesnenin anahtarını, boyutunu ve SHA-256'sını listeler.

Kurtarma: yayın aynı ``operation_id`` ile yeniden çalıştırılır. Yalnız-oluştur yazımları aynı işlemin aynı
içeriğini başarı sayar, kalan nesneler yazılır, doğrulama yapılır, işaret yazılır. Farklı işlem kimliğiyle
aynı sürüme yazma girişimi çakışmadır (:class:`AlreadyExists`); hiçbir nesnenin üzerine yazılmaz, silme yoktur.

Yerel katalog dizini buluttan şöyle yeniden kurulur: :func:`committed_releases` ile yalnız işaretli sürümler
listelenir, her birinin ``records/*.json`` dosyaları (işaretteki SHA-256 ile doğrulanarak) okunur ve bugünkü
``catalog_index`` kurulumuna verilir. ``state/`` altındaki işaretçiler yetkili değildir; işaretlerden yeniden üretilir.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from .base import CancelToken, ObjectStore, is_sha256_hex
from .errors import AlreadyExists, NotFound, PreconditionFailed, PublicationError, PublicationNotAuthorized
from .keys import validate_key

COMMIT_NAME = "_COMMIT.json"
COMMIT_SCHEMA = "thermalis.release-commit/1"
# Türetilmiş bilimsel sürümler (``derived/``): v2 işaret; fiziksel nesneler ``objects``, başka commit'li sürümün aynı
# SHA-256'lı nesnesine başvurular ``references`` (eski okuyucular yalnız ``objects``'i görür → başvuru sessizce okunmaz).
COMMIT_SCHEMA_V2 = "thermalis.release-commit/2"
POINTER_SCHEMA = "thermalis.release-pointer/1"
RELEASES_ROOT = "releases/"
DERIVED_ROOT = "derived/"
DERIVED_ID_PATTERN = re.compile(r"^THERMALIS_DERIVED(/[A-Z0-9_]+){2}$")
REQUIRED_RECORDS = ("version.json", "quality.json", "integrity.json")
DERIVED_REQUIRED_RECORDS = REQUIRED_RECORDS + ("derived.json", "lineage.json", "gates.json")
# Erişim sınıfı sırası: başvuru hedefi, başvuran sürümden daha kısıtlı olamaz (yetki yükseltmesi yok).
ACCESS_RANK = {"SYNTHETIC": 0, "PUBLIC": 0, "RESTRICTED": 1, "UNKNOWN": 2}


@dataclass(frozen=True)
class PublicationPolicy:
    """Bulut yayın kapısı. Varsayılan: kapalı. Geliştirme kovası yalnız sentetik/açık lisanslı veri alır."""

    allow_cloud_publication: bool = False
    allowed_access_classes: tuple[str, ...] = ("SYNTHETIC",)


@dataclass(frozen=True)
class ReleaseFile:
    relpath: str
    path: Path
    sha256: str
    size: int
    # Çağıran SHA-256'yı az önce akışla doğruladıysa True: yüklemeden önce yeniden okunmaz (boyut + zaman denetlenir).
    verified: bool = False


@dataclass(frozen=True)
class ReleaseReference:
    """Türetilmiş sürümde ``payload/<relpath>`` yolunun, başka bir commit'li sürümün fiziksel nesnesiyle karşılanması."""

    relpath: str
    target_prefix: str
    target_key: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ReleaseState:
    status: str  # ABSENT | INCOMPLETE | COMMITTED | CORRUPT
    prefix: str
    operation_ids: tuple[str, ...] = ()
    object_count: int = 0
    problems: tuple[str, ...] = field(default_factory=tuple)


def new_operation_id(kind: str = "pub") -> str:
    return f"{kind}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}"


def is_derived(dataset_id: str) -> bool:
    return isinstance(dataset_id, str) and dataset_id.startswith("THERMALIS_DERIVED/")


def _segments(dataset_id: str) -> list[str]:
    """Kaynak (``THERMALIS_DATA/…``) veya türetilmiş (``THERMALIS_DERIVED/<AİLE>/<YER>``) kimliğin önek parçaları."""
    if is_derived(dataset_id):
        if not DERIVED_ID_PATTERN.match(dataset_id):
            raise PublicationError("invalid_derived_dataset_id")
        return dataset_id.split("/")[1:]
    from ..data.catalog import dataset_segments

    return dataset_segments(dataset_id)


def release_root(dataset_id: str) -> str:
    """Kök kimlikten türetilir: türetilmiş sürümler hiçbir zaman ``releases/`` altına yazılmaz (ve tersi)."""
    return DERIVED_ROOT if is_derived(dataset_id) else RELEASES_ROOT


def release_prefix(dataset_id: str, version: str) -> str:
    from ..data.transfer_package import VERSION_PATTERN

    if not VERSION_PATTERN.match(version):
        raise PublicationError("invalid_version")
    return validate_key("/".join([release_root(dataset_id).rstrip("/"), *_segments(dataset_id), version])) + "/"


def pointer_key(dataset_id: str) -> str:
    root = ["state", "derived"] if is_derived(dataset_id) else ["state", "datasets"]
    return validate_key("/".join([*root, *_segments(dataset_id), "releases.json"]))


def release_id(commit: dict) -> str:
    """Sürüm kimliği: işaretin kanonik baytlarının SHA-256'sı (içerikten türetilir; konumdan bağımsız)."""
    import hashlib

    return hashlib.sha256(_canonical(commit)).hexdigest()


def _canonical(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _validate_commit(prefix: str, data: object) -> dict:
    derived = prefix.startswith(DERIVED_ROOT)
    schema = COMMIT_SCHEMA_V2 if derived else COMMIT_SCHEMA
    if not isinstance(data, dict) or data.get("schema") != schema:
        raise PublicationError("commit_schema_invalid", key=prefix + COMMIT_NAME)
    for name in ("dataset_id", "version", "operation_id", "committed_at", "objects", "access_class"):
        if name not in data:
            raise PublicationError(f"commit_field_missing:{name}", key=prefix + COMMIT_NAME)
    for obj in data["objects"]:
        if not isinstance(obj, dict) or not str(obj.get("key", "")).startswith(prefix) or not is_sha256_hex(obj.get("sha256")) \
                or not isinstance(obj.get("size"), int):
            raise PublicationError("commit_object_entry_invalid", key=prefix + COMMIT_NAME)
    records = {o["key"][len(prefix):] for o in data["objects"]}
    if any(f"records/{r}" not in records for r in (DERIVED_REQUIRED_RECORDS if derived else REQUIRED_RECORDS)):
        raise PublicationError("commit_missing_required_records", key=prefix + COMMIT_NAME)
    if derived:
        refs = data.get("references")
        if not isinstance(refs, list):
            raise PublicationError("commit_field_missing:references", key=prefix + COMMIT_NAME)
        own = {o["key"] for o in data["objects"]}
        for ref in refs:
            ok = isinstance(ref, dict) and str(ref.get("key", "")).startswith(prefix + "payload/") \
                and ref.get("key") not in own and is_sha256_hex(ref.get("sha256")) and isinstance(ref.get("size"), int) \
                and isinstance(ref.get("target_prefix"), str) and ref["target_prefix"] != prefix \
                and ref["target_prefix"].startswith((RELEASES_ROOT, DERIVED_ROOT)) \
                and str(ref.get("target_key", "")).startswith(ref["target_prefix"]) \
                and ref.get("target_access_class") in ACCESS_RANK \
                and ACCESS_RANK[ref["target_access_class"]] <= ACCESS_RANK.get(data["access_class"], -1)
            if not ok:
                raise PublicationError("commit_reference_entry_invalid", key=prefix + COMMIT_NAME)
        held = sorted({r["target_prefix"] for r in refs})
        if (data.get("retention") or {}).get("referenced_prefixes") != held:
            raise PublicationError("commit_retention_hold_mismatch", key=prefix + COMMIT_NAME)
    return data


def read_commit(store: ObjectStore, prefix: str) -> dict | None:
    try:
        with store.open_read(prefix + COMMIT_NAME) as handle:
            raw = handle.read()
    except NotFound:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PublicationError("commit_not_json", key=prefix + COMMIT_NAME) from None
    return _validate_commit(prefix, data)


def _verify_full(store: ObjectStore, key: str, sha256: str, size: int, cancel: CancelToken | None,
                 tick: Callable[[int], None] | None) -> str | None:
    """Nesnenin tamamını akışla okuyup SHA-256 karşılaştırır (sınırlı bellek). Sorun yoksa ``None``."""
    import hashlib

    from .base import CHUNK
    from .errors import NotFound as _NotFound

    digest, total = hashlib.sha256(), 0
    try:
        with store.open_read(key) as stream:
            for block in iter(lambda: stream.read(CHUNK), b""):
                if cancel is not None:
                    cancel.raise_if_cancelled(key)
                digest.update(block)
                total += len(block)
                if tick is not None:
                    tick(len(block))
    except _NotFound:
        return "MISSING"
    if total != size:
        return "SIZE_MISMATCH"
    return None if digest.hexdigest() == sha256 else "SHA256_MISMATCH"


class VerificationJournal:
    """Tam geri okuma doğrulaması tamamlanan nesnelerin günlüğü (yeniden başlatmada aynı nesne yeniden okunmaz).

    Girdi yalnız nesnenin ETag'i (sürüm doğrulayıcı) değişmediyse geçerlidir; yalnız-oluştur nesneler değişmez,
    ETag değişmişse nesne yeniden okunur. Günlük yerel ve türetilmiştir: silinirse doğrulama baştan yapılır.
    """

    def __init__(self, path: Path | None, operation_id: str) -> None:
        self.path, self.operation_id = path, operation_id
        self.entries: dict[str, dict] = {}
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("operation_id") == operation_id:
                    self.entries = dict(data.get("verified") or {})
            except (OSError, ValueError, AttributeError):
                self.entries = {}

    def valid(self, key: str, sha256: str, size: int, etag: str | None) -> bool:
        e = self.entries.get(key)
        return bool(e and etag and e.get("sha256") == sha256 and e.get("size") == size and e.get("etag") == etag)

    def record(self, key: str, sha256: str, size: int, etag: str | None) -> None:
        self.entries[key] = {"sha256": sha256, "size": size, "etag": etag,
                             "verified_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if self.path is not None:
            from ..storage import write_json_atomic

            write_json_atomic(self.path, {"schema": "thermalis.verification-journal/1", "operation_id": self.operation_id,
                                          "verified": self.entries})


MULTIPART_MIN_PART_BYTES = 5 * 1024 * 1024  # S3 en küçük parça boyutu: bunun altı/eşiti hiçbir arka uçta çok parçalı olmaz
MAX_WORKERS = 8  # PKG-13: sınırlı eşzamanlılık üst sınırı (bant genişliği/istek sınırları; sahip onayıyla değişir)


def publish_release(store: ObjectStore, *, dataset_id: str, version: str, access_class: str, files: list[ReleaseFile],
                    records: dict[str, bytes], operation_id: str, policy: PublicationPolicy,
                    cancel: CancelToken | None = None, journal: Path | None = None,
                    progress: Callable[[str, int, int], None] | None = None,
                    heartbeat: Callable[[], None] | None = None,
                    references: list[ReleaseReference] | tuple[ReleaseReference, ...] = (),
                    workers: int = 1, metrics: dict | None = None) -> dict:
    """Sürümü yayımlar veya aynı ``operation_id`` ile yarım kalmış yayını tamamlar. Yetkili kaydı döndürür.

    Sürdürme (uzun aktarımlar): aynı işlem kimliği ve aynı SHA-256 ile zaten yazılmış nesne yeniden yüklenmez;
    ``journal`` verilirse tam geri okuması tamamlanmış nesneler (ETag değişmediyse) yeniden okunmaz.
    ``progress(aşama, bayt, toplam)``: ``upload`` / ``verify``. ``heartbeat()``: talep yenileme (parça aralarında).

    ``references`` yalnız türetilmiş sürümlerde: hedef **commit'li** bir sürümün fiziksel nesnesi olmalı (işaretteki
    SHA-256 + boyut eşit), hedef erişim sınıfı başvurandan kısıtlı olamaz ve hedef nesne baştan sona okunarak doğrulanır.
    Başvurulan önekler işarette ``retention.referenced_prefixes`` olarak kaydedilir (saklama koruması).

    ``workers`` (PKG-13): yükleme ve tam geri okuma doğrulaması için sınırlı eşzamanlılık (1–``MAX_WORKERS``; varsayılan 1 =
    önceki sıralı davranış). İşaret içeriği ve nesne sırası işçi sayısından bağımsızdır; tam SHA-256 geri okuma korunur,
    tek bir doğrulama hatası işareti engeller. ``metrics`` verilirse aşama başına süre/bayt/nesne sayıları yazılır
    (yalnız ölçüm; yayın kararını etkilemez).
    """
    if not isinstance(workers, int) or not 1 <= workers <= MAX_WORKERS:
        raise PublicationError(f"workers_out_of_range:1..{MAX_WORKERS}")
    if not policy.allow_cloud_publication:
        raise PublicationNotAuthorized("cloud_publication_disabled")
    if access_class not in policy.allowed_access_classes:
        raise PublicationNotAuthorized(f"access_class_not_allowed:{access_class}")
    derived = is_derived(dataset_id)
    if references and not derived:
        raise PublicationError("references_only_for_derived_releases")
    missing = [r for r in (DERIVED_REQUIRED_RECORDS if derived else REQUIRED_RECORDS) if r not in records]
    if missing:
        raise PublicationError(f"required_records_missing:{','.join(missing)}")
    prefix = release_prefix(dataset_id, version)
    own_paths = {f.relpath for f in files}
    if len({r.relpath for r in references}) != len(references) or own_paths & {r.relpath for r in references}:
        raise PublicationError("reference_path_collision", key=prefix)
    existing = read_commit(store, prefix)
    if existing is not None:
        if existing["operation_id"] == operation_id:
            return existing  # tekrar: zaten tamam
        raise AlreadyExists("release_already_committed_by_other_operation", key=prefix + COMMIT_NAME)

    import hashlib
    import threading
    import time

    lock = threading.RLock()  # sayaçlar, ilerleme, talep yenileme ve doğrulama günlüğü tek iş parçacığından yazılır
    # Sürdürülebilir çok parçalı yükleme durumu arka uçta yayın düzeyindeki ``operation_id`` ile anahtarlanır (tek durum
    # dosyası). Eşzamanlı iki büyük yükleme bu durumu paylaşamaz ve sürdürmede durumun sahibi olan nesne önce gelmelidir:
    # çok parçalıya dönüşebilecek nesneler (S3 en küçük parça boyutunun üstü) ``workers>1`` iken tek bir zincirde,
    # ``workers=1`` ile AYNI sırada (relpath) yüklenir; küçük nesneler ve tam geri okuma doğrulaması eşzamanlı kalır.
    serial_multipart = workers > 1 and store.capabilities.resumable_multipart
    _beat = heartbeat or (lambda: None)
    total_payload = sum(f.size for f in files)
    counters = {"upload": 0, "verify": 0}
    meter: dict = {"workers": workers, "stages": {}}

    def beat() -> None:
        with lock:
            _beat()

    def stage(name: str) -> dict:
        return meter["stages"].setdefault(name, {"seconds": 0.0, "objects": 0, "bytes": 0})

    def tick(stage_name: str, total: int):
        def _t(n: int) -> None:
            with lock:
                counters[stage_name] += n
                _beat()
                if progress is not None:
                    progress(stage_name, counters[stage_name], total)
        return _t

    def run_bounded(fn, items: list) -> list:
        """Sırayı koruyarak sınırlı eşzamanlı çalıştırır; ilk hata (sıraya göre) tüm görevler bittikten sonra yükseltilir."""
        if workers == 1 or len(items) < 2:
            return [fn(i) for i in items]
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="thermalis-pub") as pool:
            futures = [pool.submit(fn, i) for i in items]
            results, first = [], None
            for fut in futures:
                try:
                    results.append(fut.result())
                except BaseException as exc:  # noqa: BLE001 — sırayla ilk hata korunur
                    results.append(None)
                    first = first or exc
        if first is not None:
            raise first
        return results

    def upload_one(f: ReleaseFile) -> dict:
        key = validate_key(prefix + "payload/" + validate_key(f.relpath))
        if cancel is not None:
            cancel.raise_if_cancelled(key)
        beat()
        existing = store.head(key)
        if existing is not None and existing.operation_id == operation_id and existing.sha256 == f.sha256 \
                and existing.size == f.size:
            tick("upload", total_payload)(f.size)  # sürdürme: bu işlemin aynı içeriği zaten yazılmış
            resumed = True
        else:
            store.upload_file(key, f.path, expected_sha256=f.sha256, operation_id=operation_id,
                              metadata={"thermalis-part": "payload"}, cancel=cancel, progress=tick("upload", total_payload),
                              source_verified=f.verified)
            resumed = False
        with lock:
            s = stage("upload")
            s["objects"] += 1
            s["bytes"] += 0 if resumed else f.size
            s["resumed_objects"] = s.get("resumed_objects", 0) + (1 if resumed else 0)
        return {"key": key, "sha256": f.sha256, "size": f.size}

    t0 = time.perf_counter()
    stage("upload")
    ordered = sorted(files, key=lambda f: f.relpath)
    if serial_multipart:
        chain = [f for f in ordered if f.size > MULTIPART_MIN_PART_BYTES]
        units = ([chain] if chain else []) + [[f] for f in ordered if f.size <= MULTIPART_MIN_PART_BYTES]
        done = {r["key"]: r for unit in run_bounded(lambda u: [upload_one(f) for f in u], units) for r in unit}
        planned: list[dict] = [done[validate_key(prefix + "payload/" + validate_key(f.relpath))] for f in ordered]
    else:
        planned = run_bounded(upload_one, ordered)
    stage("upload")["seconds"] = round(time.perf_counter() - t0, 6)

    t0 = time.perf_counter()
    for name in sorted(records):
        key = validate_key(prefix + "records/" + validate_key(name))
        data = records[name]
        store.put_bytes(key, data, create_only=True, operation_id=operation_id, metadata={"thermalis-part": "record"}, cancel=cancel)
        planned.append({"key": key, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
        stage("records")["objects"] += 1
        stage("records")["bytes"] += len(data)
    stage("records")["seconds"] = round(time.perf_counter() - t0, 6)

    # Bağımsız doğrulama: her nesne baştan sona okunur. Biri bile tutmazsa işaret yazılmaz.
    verified = VerificationJournal(journal, operation_id)
    total_all = sum(o["size"] for o in planned)

    def verify_one(obj: dict) -> str | None:
        if cancel is not None:
            cancel.raise_if_cancelled(obj["key"])
        beat()
        info = store.head(obj["key"])
        with lock:
            hit = info is not None and verified.valid(obj["key"], obj["sha256"], obj["size"], info.etag)
        if hit:
            tick("verify", total_all)(obj["size"])
            with lock:
                stage("verify")["journal_hits"] = stage("verify").get("journal_hits", 0) + 1
            return None
        problem = _verify_full(store, obj["key"], obj["sha256"], obj["size"], cancel, tick("verify", total_all))
        with lock:
            s = stage("verify")
            s["objects"] += 1
            s["bytes"] += obj["size"]
            if not problem:
                verified.record(obj["key"], obj["sha256"], obj["size"], info.etag if info else None)
        return f"{obj['key']}:{problem}" if problem else None

    t0 = time.perf_counter()
    stage("verify")
    failures = [p for p in run_bounded(verify_one, planned) if p]
    stage("verify")["seconds"] = round(time.perf_counter() - t0, 6)
    if metrics is not None:
        metrics.update(meter)
    if failures:
        raise PublicationError("verification_failed_release_not_committed:" + ";".join(failures[:10]), key=prefix)

    ref_entries: list[dict] = []
    target_commits: dict[str, dict | None] = {}
    for ref in sorted(references, key=lambda r: r.relpath):
        beat()
        key = validate_key(prefix + "payload/" + validate_key(ref.relpath))
        tp = ref.target_prefix
        if tp == prefix or not tp.startswith((RELEASES_ROOT, DERIVED_ROOT)) or not ref.target_key.startswith(tp):
            raise PublicationError("reference_target_invalid", key=key)
        if tp not in target_commits:
            target_commits[tp] = read_commit(store, tp)
        tc = target_commits[tp]
        if tc is None:
            raise PublicationError("reference_target_not_committed", key=ref.target_key)
        phys = next((o for o in tc["objects"] if o["key"] == ref.target_key), None)
        if phys is None or phys["sha256"] != ref.sha256 or phys["size"] != ref.size:
            raise PublicationError("reference_target_mismatch", key=ref.target_key)
        if ACCESS_RANK.get(tc["access_class"], 99) > ACCESS_RANK.get(access_class, -1):
            raise PublicationNotAuthorized(f"reference_access_escalation:{tc['access_class']}>{access_class}")
        info = store.head(ref.target_key)
        if not (info is not None and verified.valid(ref.target_key, ref.sha256, ref.size, info.etag)):
            problem = _verify_full(store, ref.target_key, ref.sha256, ref.size, cancel, None)
            if problem:
                raise PublicationError(f"reference_target_unverified:{problem}", key=ref.target_key)
            verified.record(ref.target_key, ref.sha256, ref.size, info.etag if info else None)
        ref_entries.append({"key": key, "sha256": ref.sha256, "size": ref.size, "target_prefix": tp,
                            "target_key": ref.target_key, "target_access_class": tc["access_class"],
                            "target_operation_id": tc["operation_id"]})

    commit = {"schema": COMMIT_SCHEMA_V2 if derived else COMMIT_SCHEMA, "dataset_id": dataset_id, "version": version,
              "access_class": access_class,
              "operation_id": operation_id, "committed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "verification": "full_sha256_read_back", "objects": planned}
    if derived:
        commit["references"] = ref_entries
        commit["retention"] = {"referenced_prefixes": sorted({r["target_prefix"] for r in ref_entries}),
                               "rule": "referenced committed objects must never be deleted or expired while this release exists"}
    if metrics is not None:
        metrics.update(meter)
    try:
        store.put_bytes(prefix + COMMIT_NAME, _canonical(commit), create_only=True, operation_id=operation_id,
                        metadata={"thermalis-part": "commit"}, cancel=cancel)
    except AlreadyExists:
        current = read_commit(store, prefix)
        if current is not None and current["operation_id"] == operation_id:
            return current
        raise
    return _validate_commit(prefix, commit)


def inspect_release(store: ObjectStore, prefix: str, *, full: bool = False) -> ReleaseState:
    """Bir sürüm önekinin durumu. Yalnız işaret + işaretteki tüm nesneler tutarlıysa ``COMMITTED``."""
    objects = list(store.list(prefix))
    if not objects:
        return ReleaseState("ABSENT", prefix)
    try:
        commit = read_commit(store, prefix)
    except PublicationError as exc:
        return ReleaseState("CORRUPT", prefix, object_count=len(objects), problems=(exc.detail,))
    if commit is None:
        ops = sorted({i.operation_id for i in (store.head(o.key) for o in objects) if i is not None and i.operation_id})
        return ReleaseState("INCOMPLETE", prefix, tuple(ops), len(objects))
    problems = []
    for obj in commit["objects"]:
        check = store.verify_object(obj["key"], obj["sha256"], expected_size=obj["size"]) if full else \
            store.check_metadata(obj["key"], expected_size=obj["size"], expected_sha256=obj["sha256"])
        if not check.ok:
            problems.append(f"{obj['key']}:{check.problem}")
    for ref in commit.get("references") or []:  # başvuru bütünlüğü: hedef commit'li kalmalı ve nesnesi sağlam olmalı
        try:
            tc = read_commit(store, ref["target_prefix"])
        except PublicationError:
            tc = None
        if tc is None or not any(o["key"] == ref["target_key"] and o["sha256"] == ref["sha256"] for o in tc["objects"]):
            problems.append(f"{ref['key']}:REFERENCE_TARGET_NOT_COMMITTED")
            continue
        check = store.verify_object(ref["target_key"], ref["sha256"], expected_size=ref["size"]) if full else \
            store.check_metadata(ref["target_key"], expected_size=ref["size"], expected_sha256=ref["sha256"])
        if not check.ok:
            problems.append(f"{ref['key']}:REFERENCE_{check.problem}")
    return ReleaseState("CORRUPT" if problems else "COMMITTED", prefix, (commit["operation_id"],), len(objects), tuple(problems))


def referencing_releases(store: ObjectStore, target_prefix: str) -> list[str]:
    """Saklama koruması: ``target_prefix``'teki nesnelere başvuran commit'li türetilmiş sürümlerin önekleri.
    Boş değilse hedef sürümün hiçbir nesnesi silinemez veya süre sonu kuralına bağlanamaz."""
    return sorted(p for p, c, problem in committed_releases(store, DERIVED_ROOT)
                  if c and not problem and target_prefix in (c.get("retention") or {}).get("referenced_prefixes", []))


def committed_releases(store: ObjectStore, root: str = RELEASES_ROOT) -> Iterator[tuple[str, dict | None, str | None]]:
    """(önek, işaret, sorun) — yalnız işaret dosyası olan sürümler. Geçersiz işaret ``sorun`` ile döner, sürüm sayılmaz."""
    for info in store.list(root):
        if info.key.rsplit("/", 1)[-1] != COMMIT_NAME:
            continue
        prefix = info.key[: -len(COMMIT_NAME)]
        try:
            yield prefix, read_commit(store, prefix), None
        except PublicationError as exc:
            yield prefix, None, exc.detail


def reconcile_dataset_pointer(store: ObjectStore, dataset_id: str, *, operation_id: str, attempts: int = 5) -> dict:
    """``state/.../releases.json`` işaretçisini işaretlerden yeniden üretir (If-Match ile; yarışta tekrar dener).

    Yayından sonra işaretçi güncellenmeden kesilen işlemler bu çağrıyla uzlaştırılır. İşaretçi yetkili değildir.
    """
    from ..data.catalog_index import version_sort_key

    prefix = release_prefix(dataset_id, "0.0.0")[: -len("0.0.0/")]
    key = pointer_key(dataset_id)
    for _ in range(attempts):
        versions = sorted({c["version"] for _, c, problem in committed_releases(store, prefix) if c and not problem},
                          key=version_sort_key)
        body = _canonical({"schema": POINTER_SCHEMA, "dataset_id": dataset_id, "versions": versions,
                           "latest": versions[-1] if versions else None, "derived_from": "release commit markers",
                           "authoritative": False})
        current = store.head(key)
        try:
            if current is None:
                store.put_bytes(key, body, create_only=True, operation_id=operation_id)
            else:
                with store.open_read(key) as handle:
                    if handle.read() == body:
                        return json.loads(body)
                store.put_bytes(key, body, if_match=current.etag, operation_id=operation_id)
            return json.loads(body)
        except (AlreadyExists, PreconditionFailed):
            continue  # başka yazar araya girdi: yeniden oku, yeniden üret
    raise PublicationError("pointer_update_contended", key=key)
