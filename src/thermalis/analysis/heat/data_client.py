"""THERMALIS DATA erişim sınırı (ANALYSIS LAB tarafı).

ANALYSIS LAB veriyi YALNIZ çalışan programın ``/api/data/v1`` sözleşmesi üzerinden bulur ve okur
(docs/analysis-lab-integration.md §1–3). Kısıtlı veri için yerel bileşen belirteci ``X-Thermalis-Component-Token``
başlığında taşınır; belirteç günlüğe, çıktıya veya hata iletisine yazılmaz. Kova, R2 anahtarı veya veri kökü düzenine
doğrudan bağlanılmaz.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Protocol

import httpx

from .contracts import InputPin

TOKEN_HEADER = "X-Thermalis-Component-Token"
DEFAULT_BASE = "http://127.0.0.1:8765"


class DataAccessError(RuntimeError):
    def __init__(self, code: str, status: int | None = None, detail: str | None = None):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


class DataSource(Protocol):
    def inventory(self, analysis_id: str) -> dict[str, Any]: ...
    def catalog_collections(self) -> dict[str, Any]: ...
    def descriptor(self, dataset_id: str, version: str | None = None) -> dict[str, Any]: ...
    def access(self, dataset_id: str, version: str | None = None) -> dict[str, Any]: ...
    def qa(self, dataset_id: str, version: str | None = None) -> dict[str, Any]: ...
    def collection(self, dataset_id: str, version: str | None = None) -> dict[str, Any]: ...
    def collection_item(self, dataset_id: str, item: str, version: str | None = None) -> dict[str, Any]: ...
    def materialize(self, dataset_id: str, version: str) -> dict[str, Any]: ...


LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_local_url(base_url: str) -> None:
    """URL ayrıştırılır; şema ``http``, ana bilgisayar adı TAM OLARAK yerel döngü adresi olmalı ve kimlik bilgisi/yol
    içermemelidir. Önek eşleşmesi kullanılmaz (``http://localhost.attacker.example`` reddedilir)."""
    from urllib.parse import urlsplit

    try:
        u = urlsplit(base_url)
        port = u.port  # geçersiz port → ValueError
    except ValueError as exc:
        raise DataAccessError("non_local_data_api") from exc
    host = (u.hostname or "").lower()
    if (u.scheme != "http" or host not in LOCAL_HOSTS or u.username or u.password
            or u.path not in ("", "/") or u.query or u.fragment or port is None and u.netloc.endswith(":")):
        raise DataAccessError("non_local_data_api")


class HttpDataSource:
    """``/api/data/v1`` istemcisi. ``authorized=False`` yetkisiz erişim reddini doğrulamak içindir."""

    def __init__(self, base_url: str = DEFAULT_BASE, token: str | None = None, timeout: float = 600.0,
                 authorized: bool = True):
        validate_local_url(base_url)  # belirteç yalnız gerçekten yerel sunucuya gider
        headers = {}
        if authorized:
            if token is None:
                from ...settings import component_token
                token = component_token()
            headers[TOKEN_HEADER] = token
        self._c = httpx.Client(base_url=base_url, timeout=timeout, headers=headers)

    def close(self) -> None:
        self._c.close()

    def _req(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = self._c.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise DataAccessError("data_api_unavailable", None, type(exc).__name__) from exc
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            code = detail.get("code") if isinstance(detail, dict) else (detail if isinstance(detail, str) else "http_error")
            raise DataAccessError(code or "http_error", r.status_code, None)
        return r.json()

    def inventory(self, analysis_id: str) -> dict[str, Any]:
        return self._req("GET", f"/api/data/v1/analyses/{analysis_id}/collections")

    def history(self, analysis_id: str) -> dict[str, Any]:
        return self._req("GET", f"/api/data/v1/analyses/{analysis_id}/history")

    def catalog_collections(self) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/catalog/collections")

    def descriptor(self, dataset_id: str, version: str | None = None) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/descriptor", params={"id": dataset_id, **({"version": version} if version else {})})

    def access(self, dataset_id: str, version: str | None = None) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/access", params={"id": dataset_id, **({"version": version} if version else {})})

    def qa(self, dataset_id: str, version: str | None = None) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/qa", params={"id": dataset_id, **({"version": version} if version else {})})

    def collection(self, dataset_id: str, version: str | None = None) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/collection", params={"id": dataset_id, **({"version": version} if version else {})})

    def collection_item(self, dataset_id: str, item: str, version: str | None = None) -> dict[str, Any]:
        return self._req("GET", "/api/data/v1/collection/item",
                         params={"id": dataset_id, "item": item, **({"version": version} if version else {})})

    def materialize(self, dataset_id: str, version: str) -> dict[str, Any]:
        """Doğrulanmış, salt okunur yerel yol. Önbellek tahliye edilebilir: yol kalıcı saklanmaz, her kullanımda istenir."""
        return self._req("POST", "/api/data/v1/materialize", json={"id": dataset_id, "version": version})

    def materialize_member(self, dataset_id: str, version: str, item: str, asset: str,
                           lease_seconds: float | None = None) -> dict[str, Any]:
        """Raster koleksiyonu üyesi (ör. tek Landsat bandı): DATA üyeyi koleksiyon kaydındaki SHA-256'ya karşı doğrular
        ve salt okunur önbellek yolunu döndürür. Yol kalıcı saklanmaz; çağıran ayrıca yerel baytları yeniden özetler.

        ``lease_seconds`` verilirse kopya bu süre boyunca tahliyeye karşı kiralanır (``compute_lease``); hesaplama bitince
        ``release_lease`` çağrılmalıdır (``leased_member`` bunu kendisi yapar)."""
        body: dict[str, Any] = {"id": dataset_id, "version": version, "item": item, "asset": asset}
        if lease_seconds is not None:
            body["lease_seconds"] = lease_seconds
        return self._req("POST", "/api/data/v1/materialize", json=body)

    def renew_lease(self, lease_id: str, lease_seconds: float) -> dict[str, Any]:
        return self._req("POST", "/api/data/v1/materialize/lease", json={"lease_id": lease_id, "lease_seconds": lease_seconds})

    def release_lease(self, lease_id: str) -> dict[str, Any]:
        return self._req("POST", "/api/data/v1/materialize/lease", json={"lease_id": lease_id})

    @contextmanager
    def leased_member(self, dataset_id: str, version: str, item: str, asset: str,
                      lease_seconds: float = 3600.0) -> Iterator[dict[str, Any]]:
        """Üyeyi hesaplama süresince kiralı tutar; blok bitince (hata olsa da) kira bırakılır. Yerel sürümde kira gerekmez."""
        r = self.materialize_member(dataset_id, version, item, asset, lease_seconds=lease_seconds)
        lease = r.get("compute_lease")
        try:
            yield r
        finally:
            if lease:
                try:
                    self.release_lease(lease["lease_id"])
                except DataAccessError:
                    pass  # süreli kira kendiliğinden düşer; bırakma hatası hesaplama sonucunu değiştirmez


def pin_from_descriptor(desc: dict[str, Any]) -> InputPin:
    """Yetkili DATA kimliklerinden sabitlenmiş girdi. İçerik kimliği yoksa REDDEDİLİR (yeni kimlik uydurulmaz)."""
    content = (desc.get("content") or {}).get("content_id")
    if not content:
        raise DataAccessError("missing_content_fingerprint", None, desc.get("dataset_id"))
    pkg = desc.get("package") or {}
    return InputPin(dataset_id=desc["dataset_id"], package_version=pkg.get("package_version") or desc.get("version"),
                    dataset_version=desc["dataset_version"], content_id=content, package_id=pkg.get("package_id"),
                    package_fingerprint_sha256=pkg.get("fingerprint_sha256"))


def resolve_pinned(source: DataSource, dataset_id: str, version: str) -> tuple[dict[str, Any], InputPin]:
    """Açık sürümle çöz; katalogdaki güncel sürüm farklıysa sessizce ikame ETMEZ."""
    desc = source.descriptor(dataset_id, version)
    if desc.get("version") != version and desc.get("dataset_version") != version:
        raise DataAccessError("pinned_version_mismatch", None, dataset_id)
    return desc, pin_from_descriptor(desc)
