"""Windows: hedef kısa süre kilitliyken atomik yazım yeniden dener; kalıcı hata gizlenmez."""

from __future__ import annotations

import os

import pytest

from thermalis import storage


def test_replace_retries_transient_permission_error(tmp_path, monkeypatch):
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked")
        real(src, dst)

    monkeypatch.setattr(storage.os, "replace", flaky)
    storage.write_json_atomic(tmp_path / "a.json", {"x": 1})
    assert storage.read_json(tmp_path / "a.json") == {"x": 1} and len(calls) == 3


def test_persistent_permission_error_raises_and_cleans_up(tmp_path, monkeypatch):
    def locked(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr(storage.os, "replace", locked)
    with pytest.raises(PermissionError):
        storage.write_json_atomic(tmp_path / "a.json", {})
    assert list(tmp_path.iterdir()) == []
