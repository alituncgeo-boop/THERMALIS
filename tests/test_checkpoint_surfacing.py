"""PKG-02 — veri güdümlü checkpoint görünürlüğü (D-02, D-05, D-06, D-08, D-13, I-F1) ve içe aktarma sınırı (I-F3).

* CP02 bildirimi CP00/CP01'in uygulama kimliğini ve ürün kümesini DEĞİŞTİRMEZ (yanlış bayatlık yok).
* Sunum, güncel kabul girdisinin ``origin.presentation_id`` kaydından gelir; dosya zamanına göre seçim yok.
* Önizleme yalnız manifestte SHA-256 ile kayıtlı dosyayı verir; yol kaçışı reddedilir.
* ANALYSIS → ``thermalis.cloud`` içe aktarmaları yalnız izinli listede (yeni bağ eklenemez).
Sentetik analiz kökü; gerçek veri yok.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from thermalis.analysis.accepted import AcceptedRegistry
from thermalis.analysis.checkpoints import IMPL_FILE, CheckpointRegistry

CITY = "istanbul"
RUN = "cp02-20260101T000000Z-abcdef"
PRES = "pres-0123456789abcdef"
MAP = "m-cp02"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"
SRC = Path(__file__).resolve().parents[1] / "src" / "thermalis"


def _client(root: Path) -> TestClient:
    from thermalis.analysis.api import register

    app = FastAPI()
    register(app, analysis_root=lambda: root, error=lambda c, m: HTTPException(c, m),
             verification_channel=lambda _r: None, derived_releases=lambda: [])
    return TestClient(app, base_url="http://127.0.0.1")


def _accept_cp02(root: Path, *, presentation_id: str | None = PRES) -> str:
    reg = AcceptedRegistry(root, "HEAT", CITY)
    origin = {"kind": "run", **({"presentation_id": presentation_id} if presentation_id else {})}
    e = reg.register(checkpoint="CP02", run_id=RUN, run_dir="x", manifest_sha256="a" * 64, implementation_version="1",
                     method_sha256=None, implementation=None, computation_fingerprints=[], inputs=[], limitations=[],
                     basis={"kind": "cp02_run"}, production_mode="production", origin=origin)
    reg.technically_validate(e["entry_id"], passed=True, evidence={})
    reg.owner_decide(e["entry_id"], decision="accept_with_limitations", decided_by="owner", channel="test",
                     decision_ref="none", limitations=["synthetic limitation"])
    return e["entry_id"]


def _presentation(root: Path, pres_id: str = PRES, *, qa: str = "FAIL") -> Path:
    d = root / "HEAT" / CITY / "CP02" / "presentations" / RUN / pres_id
    bundle = f"previews/{MAP}/p1"  # kısa yol (Windows MAX_PATH)
    f = d / "maps" / bundle / "en_screen_preview.png"
    f.parent.mkdir(parents=True)
    f.write_bytes(PNG)
    (d / "manifest.json").write_text(json.dumps({"files": [{"path": f"maps/{bundle}/en_screen_preview.png",
                                                            "sha256": hashlib.sha256(PNG).hexdigest()}]}), encoding="utf-8")
    (d / "presentation_index.json").write_text(json.dumps({"maps": [{
        "map_id": MAP, "item": "spectral_period", "render": {"bundle": bundle, "statuses": {
            "cartographic_qa_status": qa, "scientific_acceptance_status": "PENDING_OWNER_REVIEW",
            "publication_eligibility_status": "NOT_ELIGIBLE"}}}]}), encoding="utf-8")
    (d / "presentation_record.json").write_text("{}", encoding="utf-8")
    return d


# ---- bildirim: CP00/CP01 kimliği değişmez ---------------------------------------------------------------------------
def test_cp02_declaration_does_not_change_cp00_cp01_identity_or_products() -> None:
    decl = json.loads(IMPL_FILE.read_text(encoding="utf-8"))
    without = copy.deepcopy(decl)
    without["implementations"].pop("CP02")
    a, b = CheckpointRegistry(), CheckpointRegistry(implementations=without)
    for cp in ("CP00", "CP01"):
        assert a.implementation_identity(cp, city_id=CITY) == b.implementation_identity(cp, city_id=CITY)
        assert a.products(cp) == b.products(cp)
    assert a.implementation_identity("CP01", city_id=CITY, modules_key="normalization_modules") == \
        b.implementation_identity("CP01", city_id=CITY, modules_key="normalization_modules")


def test_cp02_declaration_is_read_side_only() -> None:
    impl = CheckpointRegistry().require_implemented("CP02")
    assert impl["execution_modes"] == []                       # LAB'dan çalıştırılamaz
    assert "products" not in impl                              # değerlendirici yok → bayatlık "değerlendirilemez"
    assert impl["staleness"]["status"] == "not_evaluable"
    assert impl["outputs"]["not_accepted_families"] == ["CP02.s2_spectral"]  # Sentinel-2 kabul edilmedi
    assert "status" not in impl["publication"]                 # yayın durumu bildirilmez (PKG-01)


def test_job_checkpoints_match_job_request_pattern() -> None:
    from thermalis.analysis.api import JOB_CHECKPOINTS, JobRequest

    pattern = JobRequest.model_fields["checkpoint"].metadata[0].pattern
    assert pattern == "^(" + "|".join(JOB_CHECKPOINTS) + ")$" or pattern == "^" + JOB_CHECKPOINTS[0] + "$"


# ---- sunum: güncel kabul girdisine bağlı --------------------------------------------------------------------------
def test_presentation_follows_current_entry_not_mtime(tmp_path: Path) -> None:
    eid = _accept_cp02(tmp_path)
    _presentation(tmp_path)
    _presentation(tmp_path, "pres-ffffffffffffffff", qa="PASS")  # daha yeni ama kabule bağlı değil
    r = _client(tmp_path).get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP02/presentation").json()
    assert r["state"] == "present" and r["entry_id"] == eid and r["presentation_id"] == PRES and r["run_id"] == RUN
    (m,) = r["maps"]
    assert m["qa_status"] == "FAIL" and m["publication_eligibility_status"] == "NOT_ELIGIBLE"  # FAIL gizlenmez


def test_presentation_states_without_binding(tmp_path: Path) -> None:
    c = _client(tmp_path)
    assert c.get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP02/presentation").json()["state"] == "no_accepted_result"
    _accept_cp02(tmp_path, presentation_id=None)
    assert c.get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP02/presentation").json()["state"] == "none"
    assert c.get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP00/presentation").json()["state"] == "not_supported"
    assert c.get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP03/presentation").status_code == 404
    assert c.get(f"/api/analysis/v1/heat/{CITY}/checkpoints/cp02/presentation").status_code == 400


def test_presentation_missing_directory_is_reported(tmp_path: Path) -> None:
    _accept_cp02(tmp_path)
    r = _client(tmp_path).get(f"/api/analysis/v1/heat/{CITY}/checkpoints/CP02/presentation").json()
    assert r["state"] == "missing"


def test_generic_preview_serves_only_manifest_bound_file(tmp_path: Path) -> None:
    _accept_cp02(tmp_path)
    d = _presentation(tmp_path)
    c = _client(tmp_path)
    url = f"/api/analysis/v1/heat/{CITY}/presentations/CP02/{RUN}/{PRES}/preview/{MAP}?locale=en"
    r = c.get(url)
    assert r.status_code == 200 and r.content == PNG
    # PKG-05: SHA-bağlı değişmez URL → tarayıcı önbelleği; ETag = bildirimdeki SHA-256
    assert r.headers["cache-control"] == "private, max-age=86400, immutable"
    assert r.headers["etag"] == f'"{hashlib.sha256(PNG).hexdigest()}"'
    assert c.get(url.replace("locale=en", "locale=tr")).status_code == 404       # tr dosyası yok → kullanılamaz
    next(d.rglob("en_screen_preview.png")).write_bytes(b"tampered")
    assert c.get(url).status_code == 404                                        # SHA-256 uyuşmazlığı
    assert c.get(url.replace(f"/{RUN}/", "/cp01-20260101T000000Z-abcdef/")).status_code == 400  # kimlik/checkpoint uyuşmaz
    assert c.get(url.replace("/CP02/", "/CP03/")).status_code == 404
    assert c.get(url.replace(PRES, "pres-..")).status_code in (400, 404)


def test_runs_discovery_is_declaration_driven(tmp_path: Path) -> None:
    root = tmp_path / "HEAT" / CITY / "CP02" / "runs"
    root.mkdir(parents=True)
    (root / "runs_index.json").write_text(json.dumps({"runs": [{"run_id": RUN}]}), encoding="utf-8")
    c = _client(tmp_path)
    assert c.get(f"/api/analysis/v1/heat/{CITY}/runs/CP02").json()["runs"] == [{"run_id": RUN}]
    assert c.get(f"/api/analysis/v1/heat/{CITY}/runs/CP05").status_code == 404


def test_overview_exposes_capabilities(tmp_path: Path) -> None:
    _accept_cp02(tmp_path)
    ov = _client(tmp_path).get(f"/api/analysis/v1/heat/{CITY}/overview").json()
    cp02 = next(c for c in ov["checkpoints"] if c["checkpoint"] == "CP02")
    assert cp02["status"] == "implemented" and cp02["capabilities"]["stale_evaluation"] is False
    assert cp02["owner_limitations"]["limitations"] == ["synthetic limitation"]


# ---- I-F3: içe aktarma sınırı -----------------------------------------------------------------------------------------
ALLOWED_CLOUD_IMPORTS = {  # mevcut DATA politika işlevleri (karar kuralı / paket planı); R2 anahtarı/yerleşimi değil
    "analysis/derived_package.py": {"thermalis.cloud.derived", "thermalis.objectstore.publication"},  # ReleaseFile veri tipi
    "analysis/heat/cp02_temporal.py": {"thermalis.cloud.derived"},
}


def _cloud_imports(path: Path) -> set[str]:
    rel_pkg = path.relative_to(SRC.parent).with_suffix("").parts[:-1]
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = list(rel_pkg[: len(rel_pkg) - node.level + 1]) if node.level else []
            mod = ".".join(base + ([node.module] if node.module else []))
            out.add(mod)
            out |= {f"{mod}.{a.name}" for a in node.names if mod.endswith(".cloud")}
    return {m for m in out if m == "thermalis.cloud" or m.startswith("thermalis.cloud.")
            or m.startswith("thermalis.objectstore")}


def test_rt_if3_analysis_does_not_bind_to_cloud_storage() -> None:
    found = {}
    for p in sorted((SRC / "analysis").rglob("*.py")):
        mods = _cloud_imports(p)
        if mods:
            found[p.relative_to(SRC).as_posix()] = {m for m in mods if m != "thermalis.cloud"}
    assert found == ALLOWED_CLOUD_IMPORTS, "yeni ANALYSIS → cloud/objectstore bağı: DATA API/sözleşmesi üzerinden okuyun"
