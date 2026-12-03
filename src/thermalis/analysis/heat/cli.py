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
