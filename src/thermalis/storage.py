"""Güvenli dosya yazımı."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def _replace(src: str, dst: Path, attempts: int = 8) -> None:
    """``os.replace``; Windows'ta hedef o an başka bir okuyucu/yazarda açıksa kısa süre yeniden dener."""
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02 * (attempt + 1))


def write_json_atomic(path: Path, data: Any) -> None:
    """JSON'u önce geçici dosyaya yazar, sonra tek adımda yerine koyar.

    Yazım yarıda kesilirse eski dosya bozulmadan kalır.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        _replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)
