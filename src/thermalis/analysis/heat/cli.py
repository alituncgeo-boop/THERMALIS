"""``thermalis analysis heat cp00 …`` komutları (ağır modüller yalnız çalıştırmada içe aktarılır)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def register(sub: argparse._SubParsersAction) -> None:
    an = sub.add_parser("analysis", help="ANALYSIS LAB bilimsel analizleri / scientific analyses")
    an_sub = an.add_subparsers(dest="analysis_command", required=True)
    heat = an_sub.add_parser("heat", help="HEAT — Kentsel Isı Analizi / Urban Heat Analysis")
    heat_sub = heat.add_subparsers(dest="heat_command", required=True)
    cp = heat_sub.add_parser("cp00", help="CP00 — Scientific Foundation")
    cp_sub = cp.add_subparsers(dest="cp00_command", required=True)
    run = cp_sub.add_parser("run", help="CP00'ı gerçek DATA girdileriyle çalıştır (yerel çıktı; yayın yok)")
    run.add_argument("--city", default="istanbul")
    run.add_argument("--api", default="http://127.0.0.1:8765", help="Çalışan THERMALIS DATA API'si (yalnız yerel)")
    run.add_argument("--out", default=None, help="Çıktı kökü (varsayılan: <veri kökü>/analysis_lab/HEAT/<şehir>/CP00/runs)")
    run.add_argument("--no-raster-crs-check", action="store_true", help="DSM GeoTIFF başlık CRS kontrolünü atla")
    run.set_defaults(func=_run)
    st = cp_sub.add_parser("status", help="CP00 yürütme dizini ve son kabul özeti")
    st.add_argument("--city", default="istanbul")
    st.add_argument("--out", default=None)
    st.set_defaults(func=_status)
    c1 = heat_sub.add_parser("cp01", help="CP01 — Landsat LST (pilot; Kapı 1'de durur / stops at Gate 1)")
    c1_sub = c1.add_subparsers(dest="cp01_command", required=True)
    r1 = c1_sub.add_parser("run", help="Tüm arşiv Q0/Q1/Q2 akış değerlendirmesi + deterministik pilot paketi (yayın yok)")
    r1.add_argument("--city", default="istanbul")
    r1.add_argument("--api", default="http://127.0.0.1:8765", help="Çalışan THERMALIS DATA API'si (yalnız yerel)")
    r1.add_argument("--out", default=None, help="Çıktı kökü (varsayılan: <veri kökü>/analysis_lab/HEAT/<şehir>/CP01/runs)")
    r1.add_argument("--resume", default=None, metavar="RUN_ID", help="Başarısız/kesilmiş yürütmeyi doğrulayarak sürdür")
    r1.add_argument("--min-free-gib", type=float, default=None, help="Disk güvenlik payı (GiB)")
    r1.set_defaults(func=_run_cp01)
    pl = c1_sub.add_parser("plan", help="Üretim yürütmesi planı (salt okuma: önkoşul, STALE, yeniden kullanım)")
    pl.add_argument("--city", default="istanbul")
    pl.add_argument("--api", default="http://127.0.0.1:8765")
    pl.add_argument("--execution", choices=("initial", "update", "full", "resume"), required=True)
    pl.add_argument("--resume", default=None, metavar="RUN_ID")
    pl.set_defaults(func=_plan_cp01)
    pr = c1_sub.add_parser("produce", help="Üretim yürütmesi (kabul edilmiş CP00'a bağlı; aday kaydı; yayın yok)")
    pr.add_argument("--city", default="istanbul")
    pr.add_argument("--api", default="http://127.0.0.1:8765")
    pr.add_argument("--execution", choices=("initial", "update", "full", "resume"), required=True)
    pr.add_argument("--resume", default=None, metavar="RUN_ID")
    pr.add_argument("--confirm-production", action="store_true",
                    help="Kalıcı üretim yürütmesi sahip yetkisi gerektirir; bu bayrak olmadan yalnız plan yazdırılır")
    pr.set_defaults(func=_produce_cp01)
    c2 = heat_sub.add_parser("cp02", help="CP02 — Spectral Environment (Landsat; S2 blocked)")
    c2_sub = c2.add_subparsers(dest="cp02_command", required=True)
    r2 = c2_sub.add_parser("run", help="Aday üretim + önceden kayıtlı tutarlılık tanıları (özel yöntem kaydına bağlı; yayın yok)")
    r2.add_argument("--city", default="istanbul")
    r2.add_argument("--api", default="http://127.0.0.1:8765", help="Çalışan THERMALIS DATA API'si (yalnız yerel)")
    r2.add_argument("--resume", default=None, metavar="RUN_ID", help="Kesilmiş yürütmeyi doğrulayarak sürdür")
    r2.add_argument("--scene-limit", type=int, default=None, help="Duman testi (smoke): ilk N uygun sahne; üretim değildir")
    r2.add_argument("--min-free-gib", type=float, default=None, help="Disk güvenlik payı (GiB)")
    r2.set_defaults(func=_run_cp02)
    t2 = c2_sub.add_parser("temporal", help="Kabul edilmiş yürütmenin sahne rasterlerinden aylık/yıllık ürünler (arşiv okunmaz)")
    t2.add_argument("--city", default="istanbul")
    t2.add_argument("--run", required=True, metavar="RUN_ID")
    t2.add_argument("--run-manifest-sha256", required=True, help="Kabul edilen yürütme manifestinin SHA-256'sı (bağlama)")
    t2.set_defaults(func=_temporal_cp02)
    p2 = c2_sub.add_parser("present", help="SCE spektral indeks paftaları (yerel önizleme; yayın yok)")
    p2.add_argument("--city", default="istanbul")
    p2.add_argument("--run", required=True, metavar="RUN_ID")
    p2.add_argument("--api", default="http://127.0.0.1:8765", help="Bağlam katmanları için çalışan DATA API'si")
    p2.set_defaults(func=_present_cp02)
    a2 = c2_sub.add_parser("record-acceptance", help="Sahip kararını (dosyadan) kabul kaydına bağla; yayın yok")
    a2.add_argument("--city", default="istanbul")
    a2.add_argument("--run", required=True, metavar="RUN_ID")
    a2.add_argument("--extension", required=True)
    a2.add_argument("--presentation", required=True)
    a2.add_argument("--run-manifest-sha256", required=True, metavar="SHA256",
                    help="Sahibin bağımsız olarak incelediği yürütme manifest kimliği (diskten hesaplanmaz)")
    a2.add_argument("--decision-file", required=True,
                    help="Sahip kararı JSON: {decision: {id, decided_by, channel, ...}, limitations: [...], recorded_at}")
    a2.set_defaults(func=_accept_cp02)
    c3 = heat_sub.add_parser("cp03", help="CP03 — Thermal Time Series (descriptive A1-A8; no publication)")
    c3_sub = c3.add_subparsers(dest="cp03_command", required=True)
    r3 = c3_sub.add_parser("run", help="A1-A8 üretimi + doğrulama (kabul edilmiş CP01/CP00; temiz git ağacı; yayın/kayıt yok)")
    r3.add_argument("--city", default="istanbul")
    r3.add_argument("--reference-pilot", default=None, metavar="JSON",
                    help="Karşılaştırma için kayıtlı pilot özeti (toplu sayımlar birebir aynı olmalı)")
    r3.set_defaults(func=_run_cp03)
    p3 = c3_sub.add_parser("present", help="SCE dönem LST paftaları (sabit 15-55 °C; yerel; yayın yok)")
    p3.add_argument("--city", default="istanbul")
    p3.add_argument("--run", required=True, metavar="RUN_ID")
    p3.add_argument("--api", default="http://127.0.0.1:8765", help="Bağlam katmanları için çalışan DATA API'si")
    p3.set_defaults(func=_present_cp03)
    v3 = c3_sub.add_parser("verify", help="Tamamlanmış CP03 yürütmesinin manifest bütünlüğü (salt okuma)")
    v3.add_argument("--city", default="istanbul")
    v3.add_argument("--run", required=True, metavar="RUN_ID")
    v3.set_defaults(func=_verify_cp03)
    stl = heat_sub.add_parser("stale", help="Kabul kaydındaki sonuçların ürün düzeyinde bayatlık raporu (salt okuma)")
    stl.add_argument("--city", default="istanbul")
    stl.add_argument("--api", default="http://127.0.0.1:8765")
    stl.add_argument("--offline", action="store_true", help="DATA'ya bağlanma (kaynak bileşenleri doğrulanamaz)")
    stl.set_defaults(func=_stale)
    rg = heat_sub.add_parser("registry", help="Kabul edilmiş sonuç kaydı / accepted-result registry")
    rg_sub = rg.add_subparsers(dest="registry_command", required=True)
    rs = rg_sub.add_parser("show"); rs.add_argument("--city", default="istanbul"); rs.set_defaults(func=_registry_show)
    ri = rg_sub.add_parser("import-cp00", help="CP00 kapanış kaydını (değiştirmeden) kabul kaydına bağla")
    ri.add_argument("--city", default="istanbul")
    ri.add_argument("--run-id", required=True)
    ri.add_argument("--closure", required=True, help="Kapanış kaydı JSON (veri kökü içinde)")
    ri.add_argument("--commit", required=True, help="CP00 yürütmesinin kod commit'i")
    ri.set_defaults(func=_registry_import_cp00)
    rh = rg_sub.add_parser("historical", help="Önceki yürütmeyi tarihsel girdi olarak kaydet (kabul anlamı yok)")
    rh.add_argument("--city", default="istanbul")
    rh.add_argument("--checkpoint", choices=("CP00", "CP01"), required=True)
    rh.add_argument("--run-id", required=True)
    rh.add_argument("--note", required=True)
    rh.set_defaults(func=_registry_historical)


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _plan_cp01(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .data_client import HttpDataSource
    from .lifecycle import LifecycleError, plan

    src = HttpDataSource(args.api)
    try:
        _print({"status": "plan", **plan(default_analysis_root(), args.city, args.execution, source=src,
                                         resume_run_id=args.resume)})
        return 0
    except LifecycleError as exc:
        _print({"status": "blocked", "error": exc.code, "detail": exc.detail})
        return 2
    finally:
        src.close()


def _produce_cp01(args: argparse.Namespace) -> int:
    if not args.confirm_production:
        return _plan_cp01(args)
    from .cp01 import CP01Error, default_analysis_root
    from .data_client import DataAccessError, HttpDataSource
    from .lifecycle import LifecycleError, execute

    src = HttpDataSource(args.api)
    try:
        _print(execute(default_analysis_root(), args.city, args.execution, source=src, resume_run_id=args.resume,
                       log=lambda m: print(m, file=sys.stderr, flush=True), requested_by="cli", channel="cli"))
        return 0
    except (LifecycleError, CP01Error, DataAccessError) as exc:
        _print({"status": "failed", "error": exc.code, "detail": getattr(exc, "detail", None)})
        return 2
    finally:
        src.close()


def _stale(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .data_client import HttpDataSource
    from .lifecycle import stale_report

    src = None if args.offline else HttpDataSource(args.api)
    try:
        _print(stale_report(default_analysis_root(), args.city, source=src))
        return 0
    finally:
        if src is not None:
            src.close()


def _registry_show(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .lifecycle import registry

    _print(registry(default_analysis_root(), args.city).load())
    return 0


def _registry_import_cp00(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .lifecycle import import_cp00_closure

    root = default_analysis_root()
    closure = Path(args.closure).resolve()
    if not closure.is_relative_to(root.resolve()) or not closure.is_file():
        _print({"status": "failed", "error": "closure_outside_data_root"})
        return 2
    c = json.loads(closure.read_text(encoding="utf-8"))
    runs = {r["run_id"] for r in c.get("closure_runs") or []}
    if c.get("checkpoint") != "CP00" or args.run_id not in runs:
        _print({"status": "failed", "error": "run_not_in_closure_record", "closure_runs": sorted(runs)})
        return 2
    # kapanış kaydı olduğu gibi anılır: durum ve tarih kayıttan, sınırlılıklar yürütmenin kendi sonuç kayıtlarından
    _print(import_cp00_closure(root, args.city, run_id=args.run_id, closure_path=closure, commit=args.commit,
                               decided_by="owner", decided_at=str(c.get("recorded_at") or ""),
                               status=str(c.get("status")), limitations=None))
    return 0


def _registry_historical(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .lifecycle import register_historical

    _print(register_historical(default_analysis_root(), args.city, args.checkpoint, args.run_id, args.note))
    return 0


def _run_cp01(args: argparse.Namespace) -> int:
    from .cp01 import DEFAULT_MIN_FREE_GIB, CP01Error, CP01Run, default_analysis_root, default_out_root
    from .data_client import DataAccessError, HttpDataSource

    src = HttpDataSource(args.api)
    try:
        run = CP01Run(city_id=args.city, source=src, out_root=Path(args.out) if args.out else default_out_root(args.city),
                      analysis_root=default_analysis_root(), resume_run_id=args.resume,
                      min_free_gib=args.min_free_gib if args.min_free_gib is not None else DEFAULT_MIN_FREE_GIB,
                      log=lambda m: print(m, file=sys.stderr, flush=True))
        summary = run.execute()
    except (CP01Error, DataAccessError) as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "run_id": getattr(locals().get("run"), "run_id", None)},
                         ensure_ascii=False))
        return 2
    finally:
        src.close()
    print(json.dumps({"status": "completed", "run_dir": str(run.final), "run_id": summary["run_id"],
                      "implementation_acceptance": summary["implementation_acceptance"],
                      "inventory": summary["inventory"], "pilot": summary["pilot"]}, ensure_ascii=False, indent=2))
    return 0 if summary["implementation_acceptance"] == "TECHNICAL_PASS" else 1


def _run_cp02(args: argparse.Namespace) -> int:
    from .cp02 import DEFAULT_MIN_FREE_GIB, CP02Error, CP02Run, default_analysis_root, default_out_root
    from .data_client import DataAccessError, HttpDataSource

    src = HttpDataSource(args.api)
    run = None
    try:
        run = CP02Run(city_id=args.city, source=src, out_root=default_out_root(args.city),
                      analysis_root=default_analysis_root(), resume_run_id=args.resume, scene_limit=args.scene_limit,
                      min_free_gib=args.min_free_gib if args.min_free_gib is not None else DEFAULT_MIN_FREE_GIB,
                      log=lambda m: print(m, file=sys.stderr, flush=True))
        summary = run.execute()
    except (CP02Error, DataAccessError) as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "run_id": getattr(run, "run_id", None)}, ensure_ascii=False))
        return 2
    finally:
        src.close()
    print(json.dumps({"status": "completed", "run_id": summary["run_id"], "mode": summary["mode"],
                      "implementation_acceptance": summary["implementation_acceptance"],
                      "validation": summary["validation"]}, ensure_ascii=False, indent=2))
    return 0 if summary["implementation_acceptance"] == "TECHNICAL_PASS" else 1


def _cp02_run_dir(args: argparse.Namespace) -> Path:
    from .cp02 import RUN_ID_RE, default_out_root

    if not RUN_ID_RE.fullmatch(args.run or ""):
        raise SystemExit(json.dumps({"status": "failed", "error": "invalid_run_id"}))
    return default_out_root(args.city) / args.run


def _temporal_cp02(args: argparse.Namespace) -> int:
    from . import cp02_temporal as T
    from .cp02 import default_analysis_root

    try:
        rec = T.derive(_cp02_run_dir(args), args.run_manifest_sha256,
                       T.default_out_root(default_analysis_root(), args.city),
                       log=lambda m: print(m, file=sys.stderr, flush=True))
    except T.TemporalError as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "detail": exc.detail}, ensure_ascii=False, default=str))
        return 2
    print(json.dumps({"status": "completed", "extension_id": rec["extension_id"], "products": len(rec["products"]),
                      "verification": rec["verification"]}, ensure_ascii=False, indent=2))
    return 0


def _present_cp02(args: argparse.Namespace) -> int:
    from ..presentation import heat_cp02 as PR
    from .cp02 import default_analysis_root
    from .data_client import HttpDataSource

    src = HttpDataSource(args.api)
    try:
        rec = PR.build(_cp02_run_dir(args), city_id=args.city, analysis_root=default_analysis_root(), data_source=src,
                       log=lambda m: print(m, file=sys.stderr, flush=True))
    except PR.PresentationError as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "detail": exc.detail}, ensure_ascii=False, default=str))
        return 2
    finally:
        src.close()
    print(json.dumps({"status": "completed", "presentation_id": rec["presentation_id"], "maps_valid": rec["maps_valid"],
                      "compositions": rec["compositions"]}, ensure_ascii=False, indent=2))
    return 0 if rec["maps_valid"] else 1


def _cp03_run_dir(args: argparse.Namespace) -> Path:
    from .cp01 import default_analysis_root
    from .cp03_production import RUN_ID_RE, default_out_root

    if not RUN_ID_RE.fullmatch(args.run or ""):
        raise SystemExit(json.dumps({"status": "failed", "error": "invalid_run_id"}))
    return default_out_root(default_analysis_root(), args.city) / args.run


def _run_cp03(args: argparse.Namespace) -> int:
    from .cp01 import default_analysis_root
    from .cp03 import CP03InputError
    from .cp03_production import CP03ProductionError, CP03ProductionRun

    run = None
    try:
        run = CP03ProductionRun(city_id=args.city, analysis_root=default_analysis_root(),
                                reference_pilot=Path(args.reference_pilot) if args.reference_pilot else None,
                                log=lambda m: print(m, file=sys.stderr, flush=True))
        summary = run.execute()
    except (CP03ProductionError, CP03InputError) as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "run_id": getattr(run, "run_id", None)}, ensure_ascii=False))
        return 2
    print(json.dumps({"status": "completed", "run_id": summary["run_id"], "mode": summary["mode"],
                      "implementation_acceptance": summary["implementation_acceptance"],
                      "failed_checks": summary["failed_checks"]}, ensure_ascii=False, indent=2))
    return 0 if summary["implementation_acceptance"] == "TECHNICAL_PASS" else 1


def _present_cp03(args: argparse.Namespace) -> int:
    from ..presentation import heat_cp03 as PR
    from .cp01 import default_analysis_root
    from .data_client import HttpDataSource

    src = HttpDataSource(args.api)
    try:
        rec = PR.build(_cp03_run_dir(args), city_id=args.city, analysis_root=default_analysis_root(), data_source=src,
                       log=lambda m: print(m, file=sys.stderr, flush=True))
    except PR.PresentationError as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "detail": exc.detail}, ensure_ascii=False, default=str))
        return 2
    finally:
        src.close()
    print(json.dumps({"status": "completed", "presentation_id": rec["presentation_id"], "maps_valid": rec["maps_valid"],
                      "compositions": rec["compositions"]}, ensure_ascii=False, indent=2))
    return 0 if rec["maps_valid"] else 1


def _verify_cp03(args: argparse.Namespace) -> int:
    from .cp03_production import verify_run

    r = verify_run(_cp03_run_dir(args))
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["ok"] else 1


def _accept_cp02(args: argparse.Namespace) -> int:
    from . import cp02_acceptance as A
    from .cp02 import default_analysis_root

    _cp02_run_dir(args)
    d = json.loads(Path(args.decision_file).read_text(encoding="utf-8"))
    try:
        out = A.record(default_analysis_root(), args.city, run_id=args.run, extension_id=args.extension,
                       presentation_id=args.presentation, expected_run_manifest_sha256=args.run_manifest_sha256,
                       decision=d["decision"], limitations=d["limitations"],
                       recorded_at=d["recorded_at"])
    except A.AcceptanceError as exc:
        print(json.dumps({"status": "failed", "error": exc.code, "detail": exc.detail}, ensure_ascii=False, default=str))
        return 2
    print(json.dumps({"status": "recorded", "entry_id": out["entry"]["entry_id"], "state": out["entry"]["state"],
                      "acceptance_record": out["acceptance_record"], "restrictions": out["restrictions"]},
                     ensure_ascii=False, indent=2))
    return 0


def _root(args: argparse.Namespace) -> Path:
    from .cp00 import default_out_root

    return Path(args.out) if args.out else default_out_root(args.city)


def _run(args: argparse.Namespace) -> int:
    from .cp00 import CP00Error, CP00Run
    from .data_client import DataAccessError, HttpDataSource

    src = HttpDataSource(args.api)
    unauth = HttpDataSource(args.api, authorized=False)
    try:
        run = CP00Run(city_id=args.city, source=src, unauthorized_source=unauth, out_root=_root(args),
                      verify_raster_crs=not args.no_raster_crs_check, log=lambda m: print(m, file=sys.stderr))
        summary = run.execute()
    except (CP00Error, DataAccessError) as exc:
        print(json.dumps({"status": "failed", "error": exc.code}, ensure_ascii=False))
        return 2
    finally:
        src.close(); unauth.close()
    print(json.dumps({"status": "completed", "run_dir": str(run.final), **summary}, ensure_ascii=False, indent=2))
    return 0 if summary["implementation_acceptance"] == "TECHNICAL_PASS" else 1


def _status(args: argparse.Namespace) -> int:
    root = _root(args)
    idx = root / "runs_index.json"
    if not idx.exists():
        print(json.dumps({"runs": 0, "root": str(root)}))
        return 0
    data = json.loads(idx.read_text(encoding="utf-8"))
    last = next((r for r in reversed(data["runs"]) if r["state"] == "completed"), None)
    out = {"root": str(root), "runs": len(data["runs"]), "last_completed": last}
    if last:
        acc = json.loads((root / last["run_id"] / "acceptance.json").read_text(encoding="utf-8"))
        out["summary"] = acc["summary"]
        out["owner_approval"] = acc["scientific_owner_approval"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0
