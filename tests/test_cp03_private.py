import hashlib

import pytest

from thermalis.analysis import derived_package as dp


def _h(b):
    return hashlib.sha256(b).hexdigest()


PRIV_A = b"private-a-bytes"
PRIV_B = b"private-b-bytes"
PATH_A = "local/private_a.txt"
PATH_B = "local/private_b.txt"


def _man(include_a=True, include_b=True):
    ents = []
    if include_a:
        ents.append({"path": PATH_A, "sha256": _h(PRIV_A), "bytes": len(PRIV_A)})
    if include_b:
        ents.append({"path": PATH_B, "sha256": _h(PRIV_B), "bytes": len(PRIV_B)})
    ents.append({"path": "ok.txt", "sha256": _h(b"ok"), "bytes": 2})
    return {"files": ents}


@pytest.fixture(autouse=True)
def _paths(monkeypatch):
    monkeypatch.setattr(dp, "_CP03_LOCAL_ONLY_PATHS", (PATH_A, PATH_B), raising=False)


def _clean():
    return [
        {"path": "ok.txt", "sha256": _h(b"ok")},
        {"path": "presentation.html", "sha256": _h(b"deck")},
    ]


def test_clean_files_allowed():
    assert dp._cp03_no_private_duplicates(_man(), _clean())


def test_collision_with_first_private_rejected():
    files = _clean() + [{"path": "renamed_a.txt", "sha256": _h(PRIV_A)}]
    with pytest.raises(dp.PackageError, match="cp03_private_duplicate"):
        dp._cp03_no_private_duplicates(_man(), files)


def test_collision_with_second_private_rejected():
    files = _clean() + [{"path": "renamed_b.txt", "sha256": _h(PRIV_B)}]
    with pytest.raises(dp.PackageError, match="cp03_private_duplicate"):
        dp._cp03_no_private_duplicates(_man(), files)


def test_renamed_presentation_copy_rejected():
    files = [
        {"path": "ok.txt", "sha256": _h(b"ok")},
        {"path": "presentation.html", "sha256": _h(PRIV_A).upper()},
    ]
    with pytest.raises(dp.PackageError, match="cp03_private_duplicate"):
        dp._cp03_no_private_duplicates(_man(), files)


@pytest.mark.parametrize("a,b", [(False, True), (True, False), (False, False)])
def test_missing_private_reference_rejected(a, b):
    with pytest.raises(dp.PackageError, match="cp03_private_duplicate"):
        dp._cp03_no_private_duplicates(_man(a, b), _clean())
