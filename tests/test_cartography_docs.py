"""SCE belgeleri koddan kopmasın: MapSpec alan tablosu, RTM'deki test adları ve belge bağlantıları."""

from __future__ import annotations

import re
from pathlib import Path

from thermalis.analysis.cartography import spec as S

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "analysis-lab" / "cartography"
REQUIRED = ("README.md", "MAP-SPEC.md", "ADR.md", "DESIGN-RATIONALE.md", "RTM.md", "LICENSES.md", "LIMITATIONS.md",
            "VISUAL-ACCEPTANCE.md")


def test_required_documents_exist():
    missing = [n for n in REQUIRED if not (DOCS / n).is_file()]
    assert missing == []


def test_map_spec_doc_lists_every_field():
    text = (DOCS / "MAP-SPEC.md").read_text(encoding="utf-8")
    assert S.SCHEMA in text
    rows = set(re.findall(r"^\| ([^|]+?) \| `([^`]+)` \|", text, flags=re.M))
    want = {(r["group"], r["field"]) for r in S.field_table()}
    assert want - rows == set(), "MAP-SPEC.md is out of date with spec.FIELDS"
    assert rows - want == set(), "MAP-SPEC.md lists fields that the code does not define"


def test_rtm_test_names_exist():
    rtm = (DOCS / "RTM.md").read_text(encoding="utf-8")
    names = set(re.findall(r"`(test_[a-z0-9_]+)\b(?!\.py)", rtm))
    tests = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests").glob("test_cartography_*.py"))
    defined = set(re.findall(r"def (test_[a-z0-9_]+)", tests))
    # RTM'de "…" ile kısaltılmış adlar önek olarak eşleşir
    unknown = [n for n in names if not any(d == n or d.startswith(n) for d in defined)]
    assert unknown == []


def test_relative_links_resolve():
    bad = []
    for md in list(DOCS.glob("*.md")) + [ROOT / "docs" / "README.md", ROOT / "docs" / "project-context.md"]:
        for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", md.read_text(encoding="utf-8")):
            if "://" in target:
                continue
            if not (md.parent / target).exists():
                bad.append(f"{md.name} -> {target}")
    assert bad == []
