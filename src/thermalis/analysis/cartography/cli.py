"""``thermalis analysis carto …`` komutları: render, fixtures (sentetik kabul seti), validate.

Varsayılan çıktı kökü veri kökündedir (``<veri kökü>/analysis_lab/cartography``); repoya yazılmaz. Kısıtlı girdili
paftalar yerel kalır; motor hiçbir şeyi yayınlamaz veya yüklemez.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def register(analysis_sub: argparse._SubParsersAction) -> None:
    c = analysis_sub.add_parser("carto", help="Scientific Cartographic Engine (SCE) — bilimsel pafta üretimi")
    cs = c.add_subparsers(dest="carto_command", required=True)
    r = cs.add_parser("render", help="MapSpec JSON → doğrulanmış pafta bundle'ı (yerel)")
    r.add_argument("--spec", required=True, help="MapSpec JSON dosyası")
    r.add_argument("--out", default=None, help="Çıktı kökü (varsayılan: <veri kökü>/analysis_lab/cartography)")
    r.add_argument("--api", default=None, help="data_source başvuruları için yerel DATA API (ör. http://127.0.0.1:8765)")
    r.add_argument("--group-spec", action="append", default=[],
                   help="comparison_group_id taşıyan paftalar için grubun TÜM MapSpec'leri (bu pafta dahil; tekrarlanır)")
    r.set_defaults(func=_render)
    f = cs.add_parser("fixtures", help="Sentetik kabul setini üret (yalnız sentetik fikstürler)")
    f.add_argument("--out", default=None)
    f.set_defaults(func=_fixtures)
    v = cs.add_parser("validate", help="Bir bundle'ı bağımsız doğrula")
    v.add_argument("bundle")
    v.set_defaults(func=_validate)
    x = cs.add_parser("context", help="Coğrafi bağlam kaynakları (Natural Earth): hazırla / doğrula")
    xs = x.add_subparsers(dest="context_command", required=True)
    xp = xs.add_parser("prepare", help="Kayıtlı arşivleri indir, SHA-256 doğrula, yerel kopyayı hazırla (tek ağ adımı)")
    xp.add_argument("--resource", action="append", default=None, help="Yalnız bu kaynak(lar)")
    xp.add_argument("--root", default=None, help="Varsayılan: <veri kökü>/analysis_lab/cartography/context")
    xp.set_defaults(func=_context_prepare)
    xv = xs.add_parser("verify", help="Yerel bağlam kopyalarını çevrimdışı doğrula")
    xv.add_argument("--root", default=None)
    xv.set_defaults(func=_context_verify)


def default_context_root() -> Path:
    return default_out_root() / "context"


def _context_prepare(args: argparse.Namespace) -> int:
    from . import context
    from .errors import CartographyError

    root = Path(args.root) if args.root else default_context_root()
    try:
        recs = context.prepare(root, args.resource)
    except CartographyError as exc:
        print(json.dumps({"status": "blocked", "error": exc.code, "detail": exc.detail}, ensure_ascii=False,
                         default=str))
        return 2
    print(json.dumps({"status": "prepared", "root": str(root),
                      "resources": {r["resource"]: r["version"] for r in recs}}, ensure_ascii=False, indent=2))
    return 0


def _context_verify(args: argparse.Namespace) -> int:
    from . import context
    from .errors import CartographyError

    root = Path(args.root) if args.root else default_context_root()
    out, rc = {}, 0
    for rid in sorted(context.registry()["resources"]):
        try:
            out[rid] = context.verify(root, rid)["version"]
        except CartographyError as exc:
            out[rid] = exc.code; rc = 1
    print(json.dumps({"root": str(root), "resources": out}, ensure_ascii=False, indent=2))
    return rc


def default_out_root() -> Path:
    from ...settings import effective_data_root, load_settings

    return effective_data_root(load_settings()) / "analysis_lab" / "cartography"


def _analysis_root() -> Path:
    from ...settings import effective_data_root, load_settings

    return effective_data_root(load_settings()) / "analysis_lab"


def _render(args: argparse.Namespace) -> int:
    from . import render_map
    from .errors import CartographyError, SpecValidationError
    from .resolve import ResolveContext

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    src = None
    if args.api:
        from ..heat.data_client import HttpDataSource

        src = HttpDataSource(args.api)
    try:
        out = Path(args.out) if args.out else default_out_root()
        group = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.group_spec] or None
        res = render_map(spec, ResolveContext(data_source=src, analysis_root=_analysis_root(),
                                                context_root=default_context_root()), out,
                         comparison_group=group)
    except SpecValidationError as exc:
        print(json.dumps({"status": "invalid_map_spec", "issues": exc.issues}, ensure_ascii=False, indent=2))
        return 2
    except CartographyError as exc:
        print(json.dumps({"status": "blocked", "error": exc.code, "detail": exc.detail}, ensure_ascii=False,
                         default=str))
        return 2
    finally:
        if src is not None:
            src.close()
    print(json.dumps({"status": "rendered", "out_root": str(out), **res}, ensure_ascii=False, indent=2))
    return 0 if res["qa_status"] != "FAIL" else 1


def _fixtures(args: argparse.Namespace) -> int:
    from . import examples, render_map

    out = Path(args.out) if args.out else default_out_root()
    rc = 0
    for name, kw in examples.ACCEPTANCE_SET:
        spec = examples.synthetic_spec(name, **kw)
        r = render_map(spec, None, out)
        print(f"{spec['identity']['map_id']}: qa={r['qa_status']} bundle={r['bundle']}", file=sys.stderr)
        rc |= int(r["qa_status"] == "FAIL")
    return rc


def _validate(args: argparse.Namespace) -> int:
    from . import validate_map_artifacts

    rep = validate_map_artifacts(Path(args.bundle))
    print(json.dumps({k: rep[k] for k in ("status", "qa_status", "statuses")}, ensure_ascii=False, indent=2))
    for c in rep["checks"]:
        if c["status"] != "PASS":
            print(json.dumps(c, ensure_ascii=False), file=sys.stderr)
    return 0 if rep["status"] == "PASS" else 1
