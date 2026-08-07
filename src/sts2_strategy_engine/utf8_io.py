from __future__ import annotations

import json
import sys
from typing import Any


def configure_utf8_stdio() -> None:
    """Windows 等环境下避免 print 中文时触发 ascii 编码错误。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def dumps_json(data: Any, *, indent: int | None = None) -> str:
    return json.dumps(data, ensure_ascii=False, indent=indent)
