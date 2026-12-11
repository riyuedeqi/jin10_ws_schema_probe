"""信号处理与优雅退出：stop_requested 模式。

四个监控 bot 都需要这个模式。
"""
from __future__ import annotations

import signal
from typing import Any


stop_requested = False


def request_stop(signum: int | None = None, frame: Any | None = None) -> None:
    global stop_requested
    stop_requested = True
    print("[STOP] graceful shutdown requested", flush=True)


def install_signal_handlers() -> None:
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
