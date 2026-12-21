"""Bulut sürümüne yerel erişim: doğrulanmış malzemeleştirme (materialization).

Analiz bileşenleri bu bilgisayarda çalışır. Bulut sürümünde yerel dosya yolu yoktur; bileşen bir varlığı
(ör. File Geodatabase klasörü) okumak istediğinde varlığın nesneleri sınırlı önbelleğe indirilir, her biri
commit işaretindeki SHA-256 ile doğrulanır ve klasör yapısıyla yerel bir yol olarak verilir.

- Yalnız istenen varlık indirilir (sürümün tamamı değil).
- Önbellek sınırı (varsayılan 20 GB) bir veri seti boyut sınırı DEĞİLDİR; yalnız aynı anda yerelde tutulabilecek
  çalışma kümesinin sınırıdır. Tek bir varlık sınırdan büyükse malzemeleştirilmez (``cache_capacity_exceeded``);
  bu durumda büyük bulut-yerel biçimler için aralıklı okuma (``/vsis3/``) kullanılmalıdır.
- İndirmeden önce disk boşluğu denetlenir (``insufficient_disk_space``).
- Yerel sürümde hiçbir şey kopyalanmaz: yerel yol olduğu gibi verilir.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from ..objectstore.base import ObjectStore
from ..objectstore.cache import CacheFull, CacheItem, ObjectCache
from ..objectstore.errors import StorageError

DISK_MARGIN = 512 * 1024 * 1024


class CacheCapacityExceeded(StorageError):
    code = "cache_capacity_exceeded"


class InsufficientDiskSpace(StorageError):
    code = "insufficient_disk_space"


def asset_items(commit: dict[str, Any], prefix: str, asset_path: str) -> list[CacheItem]:
    """Bir varlığın (dosya veya kapsayıcı klasör) commit işaretindeki nesneleri."""
    base = prefix + "payload/"
    target = base + asset_path
    items = [CacheItem(o["key"], o["key"][len(base):], o["sha256"], o["size"]) for o in commit["objects"]
             if o["key"] == target or o["key"].startswith(target + "/")]
    return sorted(items, key=lambda i: i.relpath)


def bundle_items(folder: Path, prefix: str, archive: str, member: str) -> list[CacheItem]:
    """Kaynak paketi arşivindeki bir üyenin (veya GDB gibi bir klasörün) önbellek öğeleri.

    Her üye için yalnız sıkıştırılmış veri aralığı okunur (``data_offset``, ``compressed_size``); deflate ise yerelde açılır
    ve açılmış içerik ``records/bundle.json``'daki (iç manifestle doğrulanmış) SHA-256 ile karşılaştırılır.
    """
    from ..data.bundle import read_bundle

    bundle = read_bundle(folder)
    if bundle is None or bundle.get("archive") != archive:
        raise StorageError("bundle_record_missing", key=archive)
    key = f"{prefix}payload/{archive}"
    items = [CacheItem(key, m["name"], m["sha256"], m["size"], offset=m["data_offset"],
                       codec=None if m["method"] == "stored" else m["method"], stored_size=m["compressed_size"])
             for m in bundle["members"] if m["name"] == member or m["name"].startswith(member + "/")]
    return sorted(items, key=lambda i: i.relpath)


def materialize_asset(data_root: Path, store: ObjectStore | None, cache: ObjectCache | None, layer_dataset_id: str,
                      version: str | None = None, *, disk_free: Callable[[Path], int] | None = None,
                      directory_member: str | None = None, lease_seconds: float | None = None) -> dict[str, Any]:
    """``lease_seconds`` verilirse döndürülen önbellek kopyası hesaplama süresince süreli kirayla tahliyeye karşı korunur
    (``compute_lease``); kira yanıt dönmeden, malzemeleştirme kirası bırakılmadan önce alınır. Verilmezse davranış
    değişmez (kira yanıt sonrası bırakılır)."""
    from ..data.catalog_index import storage_location
    from ..data.contract import _layer, _physical

    layer = _layer(data_root, layer_dataset_id, version)
    asset, folder = _physical(data_root, layer)
    if asset is None:
        raise StorageError("asset_not_recorded", key=layer_dataset_id)
    loc = storage_location(data_root, layer["dataset_id"], layer["version"]) or {"backend": "local"}
    directory = asset["format"] == "directory_manifest"
    if directory_member is not None:
        from ..objectstore.keys import validate_key

        if not directory or loc["backend"] != "r2":
            raise StorageError("raw_directory_cloud_access_required", key=layer_dataset_id)
        asset = {**asset, "path": validate_key(directory_member)}
    archive, _, member = ("", "", "") if directory else asset["path"].partition(".zip/")
    if loc["backend"] == "local":
        if member:
            from ..data.formats.zip_index import vsizip

            return {"backend": "local", "path": vsizip((folder / "payload" / f"{archive}.zip").as_posix(), member),
                    "materialized": False, "dataset_version": layer["dataset_version"], **_local_lease(lease_seconds)}
        return {"backend": "local", "path": str(folder / "payload" / asset["path"]), "materialized": False,
                "dataset_version": layer["dataset_version"], **_local_lease(lease_seconds)}
    if store is None or cache is None:
        raise StorageError("cloud_store_not_available", key=layer_dataset_id)
    commit = json.loads((folder / "_COMMIT.json").read_text(encoding="utf-8"))
    if member:
        items = bundle_items(folder, loc["prefix"], f"{archive}.zip", member)
        asset = {**asset, "path": member}  # malzeme klasöründe arşiv içi yol korunur
    else:
        items = asset_items(commit, loc["prefix"], asset["path"])
        if directory:
            items = [item for item in items if item.relpath == asset["path"]]
    if not items:
        raise StorageError("asset_not_in_commit", key=asset["path"])
    total = sum(i.size for i in items)
    if total > cache.max_bytes or any(i.size > cache.max_bytes for i in items):
        raise CacheCapacityExceeded(f"asset={total} cache_max={cache.max_bytes}", key=asset["path"])
    missing = sum(i.size for i in items if not cache.contains(i.sha256, i.size))
    free = (disk_free or (lambda p: shutil.disk_usage(p).free))(cache.root)
    if free < missing + DISK_MARGIN:
        raise InsufficientDiskSpace(f"needed={missing + DISK_MARGIN} free={free}", key=asset["path"])
    name = "m-" + hashlib.sha256(f"{layer['dataset_id']}|{layer['version']}|{asset['path']}".encode("utf-8")).hexdigest()[:16]
    try:
        with cache.materialize(store, name, items) as root:
            path = root.joinpath(*asset["path"].split("/"))
            lease = _compute_lease(cache, items, lease_seconds)
    except CacheFull as exc:
        raise CacheCapacityExceeded(exc.detail, key=asset["path"]) from None
    return {**lease, "backend": "r2", "path": str(path), "materialized": True, "bytes": total, "files": len(items),
            "dataset_version": layer["dataset_version"],
            # Arşiv içi üyeler: sıkıştırılmış aralık okunur, yerelde açılır; içerik SHA-256'sı iç manifestle doğrulanmış üye
            # özetiyle (records/bundle.json) karşılaştırılır. Aksi hâlde nesne özeti commit işaretindekiyle karşılaştırılır.
            "verification": "member_sha256_against_inner_manifest_after_range_read_and_inflate" if member
            else "sha256_per_object_against_commit",
            "lease": "compute_lease" if lease else "released_after_response",
            "note": "Önbellekteki kopya salt okunurdur. Süreli kira yoksa önbellek dolduğunda tahliye edilebilir; kullanmadan hemen "
                    "önce yeniden isteyin. Süreli kira varsa hesaplama bitince bırakın."}


def _compute_lease(cache: ObjectCache, items: list[CacheItem], lease_seconds: float | None) -> dict[str, Any]:
    if lease_seconds is None:
        return {}
    return {"compute_lease": cache.acquire_lease([i.sha256 for i in items], lease_seconds)}


def _local_lease(lease_seconds: float | None) -> dict[str, Any]:
    # Yerel sürüm önbelleğe kopyalanmaz ve hiçbir zaman tahliye edilmez: kira gerekmez.
    return {} if lease_seconds is None else {"compute_lease": None, "lease": "not_applicable_local_release"}


# --------------------------------------------------------------------------- raster koleksiyonu: aralıklı erişim

def _collection_context(data_root: Path, layer_dataset_id: str, version: str | None) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(katman, koleksiyon kaydı, depolama konumu)."""
    from ..data.catalog_index import storage_location
    from ..data.collection import read_collection
    from ..data.contract import _layer, _physical

    layer = _layer(data_root, layer_dataset_id, version)
    _, folder = _physical(data_root, layer)
    coll = read_collection(folder)
    if coll is None:
        raise StorageError("not_a_raster_collection", key=layer_dataset_id)
    loc = storage_location(data_root, layer["dataset_id"], layer["version"]) or {"backend": "local"}
    loc = {**loc, "record_dir": str(folder)}
    return layer, coll, loc


def find_asset(coll: dict[str, Any], item_id: str, member: str) -> tuple[dict[str, Any], dict[str, Any]]:
    item = next((i for i in coll.get("items", []) if i["item_id"] == item_id), None)
    if item is None:
        raise StorageError("item_not_found", key=item_id)
    asset = next((a for a in item.get("assets", []) if (a.get("member") or item["archive"]["path"]) == member
                  or (a.get("band_code") and a.get("band_code") == member)), None)
    if asset is None:
        raise StorageError("asset_not_found", key=member)
    return item, asset


def asset_location(data_root: Path, loc: dict[str, Any], item: dict[str, Any], asset: dict[str, Any]) -> dict[str, Any]:
    """Varlığın okunma yolu. Arşiv üyesi → ``/vsisubfile/<konum>_<boyut>,<kapsayıcı>``; kapsayıcı yerel yol veya ``/vsis3/``."""
    from ..data.formats.tar_index import vsisubfile

    archive = item["archive"]["path"]
    if loc["backend"] == "r2":
        key = f"{loc.get('namespace') or ''}{loc['prefix']}payload/{archive}"
        container = f"/vsis3/{loc.get('bucket')}/{key}"
        out = {"backend": "r2", "bucket": loc.get("bucket"), "object_key": key}
    else:
        container = (Path(loc["record_dir"]) / "payload" / Path(*archive.split("/"))).as_posix()
        out = {"backend": "local", "path": container}
    member = asset.get("member")
    gdal = vsisubfile(asset, container) if member else container
    return {**out, "container": container, "gdal_path": gdal, "member": member, "byte_offset": asset.get("offset"),
            "bytes": asset.get("bytes"), "sha256": asset.get("sha256"),
            "range_read": "vsisubfile_over_vsis3" if member and loc["backend"] == "r2" else ("vsisubfile" if member else "direct")}


def describe_asset(data_root: Path, layer_dataset_id: str, version: str | None, item_id: str, member: str) -> dict[str, Any]:
    layer, coll, loc = _collection_context(data_root, layer_dataset_id, version)
    item, asset = find_asset(coll, item_id, member)
    return {"dataset_version": layer["dataset_version"], "item_id": item_id, "asset": asset,
            "location": asset_location(data_root, loc, item, asset)}


@contextmanager
def remote_raster_session(settings) -> Iterator[None]:
    """``/vsis3/`` okumaları için yalnız kovaya özel, bellekte tutulan geçici GDAL kimlik yapılandırması."""
    from ..objectstore.credentials import load_credential
    from ..objectstore.s3 import gdal_vsis3_session

    cloud = settings.cloud
    with gdal_vsis3_session(cloud.bucket, cloud.endpoint, load_credential(cloud.credential_profile, "publisher"),
                            region=cloud.region):
        yield


def materialize_member(data_root: Path, store: ObjectStore | None, cache: ObjectCache | None, layer_dataset_id: str,
                       version: str | None, item_id: str, member: str, *,
                       disk_free: Callable[[Path], int] | None = None, lease_seconds: float | None = None) -> dict[str, Any]:
    """Tek bir arşiv üyesini (ör. ST_B10 COG) arşivin tamamını indirmeden, aralıklı okumayla önbelleğe getirir.

    Yalnız üyenin baytları ``Range`` istekleriyle indirilir; üye SHA-256'sı koleksiyon kaydıyla doğrulanmadan
    önbelleğe girmez. Değerler dönüştürülmez (kaynak DN).
    """
    if item_id == "files":
        from ..data.contract import _layer, _physical

        asset, _ = _physical(data_root, _layer(data_root, layer_dataset_id, version))
        if asset and asset["format"] == "directory_manifest":
            return materialize_asset(data_root, store, cache, layer_dataset_id, version,
                                     disk_free=disk_free, directory_member=member, lease_seconds=lease_seconds)
    layer, coll, loc = _collection_context(data_root, layer_dataset_id, version)
    item, asset = find_asset(coll, item_id, member)
    where = asset_location(data_root, loc, item, asset)
    if loc["backend"] != "r2":
        return {"backend": "local", "path": where["gdal_path"], "materialized": False, "dataset_version": layer["dataset_version"],
                "note": "Yerel arşiv: üye /vsisubfile/ ile doğrudan okunur (kopya yok).", **_local_lease(lease_seconds)}
    if store is None or cache is None:
        raise StorageError("cloud_store_not_available", key=layer_dataset_id)
    size = int(asset["bytes"])
    if size > cache.max_bytes:
        raise CacheCapacityExceeded(f"asset={size} cache_max={cache.max_bytes}", key=member)
    free = (disk_free or (lambda p: shutil.disk_usage(p).free))(cache.root)
    if not cache.contains(asset["sha256"], size) and free < size + DISK_MARGIN:
        raise InsufficientDiskSpace(f"needed={size + DISK_MARGIN} free={free}", key=member)
    key = f"{loc['prefix']}payload/{item['archive']['path']}"  # depo zaten ad alanıyla sarılı
    name = (member.rsplit("/", 1)[-1] if asset.get("member") else item["archive"]["path"].rsplit("/", 1)[-1])
    items = [CacheItem(key, name, asset["sha256"], size, offset=int(asset["offset"]) if asset.get("member") else None)]
    tag = "r-" + hashlib.sha256(f"{layer['dataset_id']}|{layer['version']}|{item_id}|{member}".encode("utf-8")).hexdigest()[:16]
    try:
        with cache.materialize(store, tag, items) as root:
            path = root / name
            lease = _compute_lease(cache, items, lease_seconds)
    except CacheFull as exc:
        raise CacheCapacityExceeded(exc.detail, key=member) from None
    return {**lease, "backend": "r2", "path": str(path), "materialized": True, "bytes": size,
            "dataset_version": layer["dataset_version"], "lease": "compute_lease" if lease else "released_after_response",
            "verification": "member_sha256_against_collection_record", "transfer": "http_range_requests_member_only",
            "values": "source_values_unconverted"}
