"""PKG-07b (F-R3) — v2 başvurulu GÜNCELLEME uçtan uca (sentetik; yerel ve S3 uyumlu arka uç).

Senaryo: türetilmiş koleksiyon 1.0.0 yayımlanır; 1.1.0 yalnız değişen dosyayı yükler, değişmeyen raster ve şekil için
1.0.0 nesnelerine ``references`` ile başvurur (``_COMMIT.json`` v2). Ardından BOŞ bir iş istasyonu bulut defterini ve
türetilmiş yansıyı eşitler ve:

* başvurulan (kapısız) rasteri 1.1.0 üzerinden okur — değerler 1.0.0 ile aynı;
* KAPILI üyeye (G1, ``scientific/lst/*.tif``) başvuru reddedilir — kapı başvuruyla atlatılamaz; bu üyeler güncellemede
  yeniden yüklenir (güncelleme maliyeti yalnız kapısız üyelerde değişen bayta indirgenir — PKG-13 notu);
* yansıdaki her işaret R2 nesnesinin aynı baytlarıdır (PKG-07) ve konum kaydı ``commit_sha256`` taşır;
* 1.0.0 ``superseded`` olur ama başvuru meşru kalır; saklama tutması (retention hold) 1.0.0 önekini korur;
* yüklenen bayt yalnız değişen dosyalardır (güncelleme maliyeti ∝ değişen bayt);
* hedef nesne bozulursa okuma kapalı-başarısızdır.
Gerçek veri, gerçek bulut veya kimlik bilgisi kullanılmaz.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from s3fake import make_s3_backend
from test_derived_releases import DS, _cache, _file, _publish, _raster, _records
from thermalis.cloud import derived as D
from thermalis.cloud import ledger
from thermalis.objectstore.errors import ChecksumMismatch
from thermalis.objectstore.local import LocalBackend
from thermalis.objectstore.publication import COMMIT_NAME, COMMIT_SCHEMA_V2, ReleaseReference, read_commit


def _v1_files(tmp_path: Path) -> list:
    return [_raster(tmp_path, GATED), _raster(tmp_path, RASTER), _file(tmp_path, "scientific/evidence/crs.json", b"{}"),
            _file(tmp_path, FIGURE, b"png1")]

GATED = "scientific/lst/SCENE_A.tif"
RASTER = "scientific/support/SUPPORT.tif"
FIGURE = "archive_figures/m1/en.png"


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path: Path):
    if request.param == "local":
        return LocalBackend(tmp_path / "bucket")
    return make_s3_backend(tmp_path)[0]


def _obj(commit: dict, rel: str) -> dict:
    return next(o for o in commit["objects"] if o["key"].endswith("payload/" + rel))


def test_v2_reference_update_end_to_end(store, tmp_path: Path) -> None:
    author = tmp_path / "author"
    v1 = _publish(store, author, tmp_path, version="1.0.0", op="v1", files=_v1_files(tmp_path))
    c1 = read_commit(store, v1["release_prefix"])
    raster, figure, gated = _obj(c1, RASTER), _obj(c1, FIGURE), _obj(c1, GATED)
    with pytest.raises(D.DerivedError) as e:  # kapılı üyeye başvuru: kapı atlatılamaz
        _publish(store, author, tmp_path, version="1.0.9", op="gated", files=[_file(tmp_path / "g", "scientific/evidence/crs.json", b"{}")],
                 refs=[ReleaseReference(GATED, v1["release_prefix"], gated["key"], gated["sha256"], gated["size"])],
                 records=_records("1.0.9"))
    assert e.value.code == "derived_reference_target_gated"

    # 1.1.0: yalnız kanıt dosyası değişti; raster ve şekil 1.0.0'a başvuru (yeniden yüklenmez)
    changed = [_file(tmp_path / "v2", "scientific/evidence/crs.json", b'{"v": 2}'), _raster(tmp_path / "v2", GATED)]
    refs = [ReleaseReference(RASTER, v1["release_prefix"], raster["key"], raster["sha256"], raster["size"]),
            ReleaseReference(FIGURE, v1["release_prefix"], figure["key"], figure["sha256"], figure["size"])]
    v2 = _publish(store, author, tmp_path, version="1.1.0", op="v2", files=changed, refs=refs,
                  records=_records("1.1.0"))
    c2 = read_commit(store, v2["release_prefix"])
    assert c2["schema"] == COMMIT_SCHEMA_V2
    payload2 = [o for o in c2["objects"] if "/payload/" in o["key"]]
    assert sorted(o["key"].split("/payload/", 1)[1] for o in payload2) == sorted(["scientific/evidence/crs.json", GATED])
    assert raster["size"] + figure["size"] > 0 and not any(o["key"].endswith((RASTER, FIGURE)) for o in payload2)
    assert sorted(r["target_key"] for r in c2["references"]) == sorted([raster["key"], figure["key"]])
    assert c2["retention"]["referenced_prefixes"] == [v1["release_prefix"]]

    # boş iş istasyonu: defter + türetilmiş yansı eşitlemesi (tam)
    fresh = tmp_path / "fresh"
    assert ledger.safe_sync(store, fresh)["status"] == "ok"
    out = D.sync(store, fresh, provider="r2", bucket="synthetic-bucket", full=True)
    assert not out.get("problems"), out
    for ver, rel in (("1.0.0", v1), ("1.1.0", v2)):
        folder = D.mirror_folder(fresh, DS, ver)
        with store.open_read(rel["release_prefix"] + COMMIT_NAME) as h:
            remote = h.read()
        assert (folder / COMMIT_NAME).read_bytes() == remote  # PKG-07: bayt-birebir
        loc = json.loads((folder / D.LOCATION_NAME).read_text(encoding="utf-8"))
        assert loc["commit_sha256"] == hashlib.sha256(remote).hexdigest() and loc["reference_count"] == (2 if ver == "1.1.0" else 0)

    assert D.describe(fresh, DS, "1.1.0")["status"] == "authorized_current"
    assert D.describe(fresh, DS, "1.0.0")["status"] == "superseded"
    assert [h["holder_prefix"] for h in D.holds_on(fresh, v1["release_prefix"])] == [v2["release_prefix"]]

    cache = _cache(tmp_path / "fresh_cache")
    old = D.materialize(fresh, store, cache, DS, "1.0.0", RASTER, purpose="archive")  # yerini alan sürüm: arşiv amaçlı
    new = D.materialize(fresh, store, cache, DS, "1.1.0", RASTER)
    assert Path(old["path"]).read_bytes() == Path(new["path"]).read_bytes()
    assert hashlib.sha256(Path(new["path"]).read_bytes()).hexdigest() == raster["sha256"]
    a2, m2 = D.read_raster(fresh, store, cache, DS, "1.1.0", RASTER)
    assert np.array_equal(np.ma.getdata(a2), np.arange(12, dtype=np.float32).reshape(3, 4) - 2)
    assert m2["gates_applied"] == []  # kapısız üye
    g2, gm = D.read_raster(fresh, store, cache, DS, "1.1.0", GATED)  # yeniden yüklenen kapılı üye: G1 uygulanır
    assert gm["gates_applied"] and gm["gates_applied"][0]["id"] == "G1"
    fig = D.materialize(fresh, store, cache, DS, "1.1.0", FIGURE)
    assert fig["reference_target_status"] == "superseded"  # yerini alan hedefin aynı içeriği meşru yeniden kullanılır
    assert hashlib.sha256(Path(fig["path"]).read_bytes()).hexdigest() == figure["sha256"]


def test_v2_reference_target_corruption_fails_closed(tmp_path: Path) -> None:
    store = LocalBackend(tmp_path / "bucket")
    author = tmp_path / "author"
    v1 = _publish(store, author, tmp_path, version="1.0.0", op="v1", files=_v1_files(tmp_path))
    fig = _obj(read_commit(store, v1["release_prefix"]), FIGURE)
    _publish(store, author, tmp_path, version="1.1.0", op="v2", files=[_file(tmp_path / "v2", "scientific/evidence/crs.json", b"{}")],
             refs=[ReleaseReference(FIGURE, v1["release_prefix"], fig["key"], fig["sha256"], fig["size"])],
             records=_records("1.1.0"))
    target = tmp_path / "bucket" / Path(*fig["key"].split("/"))
    target.chmod(0o600)
    original = target.read_bytes()
    tampered = bytes(b ^ 0xFF for b in original)  # AYNI uzunluk: boyut denetimi değil, yalnız SHA-256 yakalayabilir
    assert len(tampered) == len(original) == fig["size"] and tampered != original
    target.write_bytes(tampered)  # yalnız sentetik yerel kova
    with pytest.raises(ChecksumMismatch):  # SHA doğrulamalı getirme: bozuk hedef asla verilmez (yetki/çözüm hatası sayılmaz)
        D.materialize(author, store, _cache(tmp_path / "c2"), DS, "1.1.0", FIGURE)
