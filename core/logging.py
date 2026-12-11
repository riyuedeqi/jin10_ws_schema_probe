"""基础日志工具：JSONL 写入、时间戳、错误记录。

全项目共用，不依赖任何业务模块。
"""
from __future__ import annotations

import json
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()


def log_error(error_log_path: Path, event: str, exc: Any | None = None, **extra: Any) -> None:
    payload: dict[str, Any] = {"time": now_iso(), "event": event, **extra}
    if exc is not None:
        payload["error_type"] = type(exc).__name__
        payload["error"] = str(exc)
        payload["traceback"] = traceback.format_exc()
    try:
        append_jsonl(error_log_path, payload)
    except Exception as write_exc:
        print(f"[ERROR] write error log failed: {write_exc}", flush=True)
