"""币安带单员 bapi 客户端（前端非公开只读接口）。

从 binance_lead_tracker 拆出，只含 HTTP 层，不含业务逻辑。
"""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.request
from typing import Any

import config

BAPI_BASE = "https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade"
POSITIONS_URL = f"{BAPI_BASE}/lead-data/positions"
DETAIL_URL = f"{BAPI_BASE}/lead-portfolio/detail"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "clienttype": "web",
    "lang": "zh-CN",
    "Content-Type": "application/json",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Origin": "https://www.binance.com",
    "Referer": "https://www.binance.com/zh-CN/copy-trading",
}

_opener_cache: urllib.request.OpenerDirector | None = None


class RateLimited(Exception):
    """币安限流（code 90801003）。"""


def _opener() -> urllib.request.OpenerDirector:
    global _opener_cache
    if _opener_cache is not None:
        return _opener_cache
    handlers: list[Any] = []
    if config.BINANCE_PROXY_URL:
        handlers.append(
            urllib.request.ProxyHandler(
                {"http": config.BINANCE_PROXY_URL, "https": config.BINANCE_PROXY_URL}
            )
        )
    _opener_cache = urllib.request.build_opener(*handlers)
    return _opener_cache


def http_json(url: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=HEADERS, method="GET")
    with _opener().open(request, timeout=timeout) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("unexpected payload type")
    if payload.get("success") is False:
        code = str(payload.get("code") or "")
        message = str(payload.get("message") or "")
        if code == "90801003":
            raise RateLimited(message or "rate limited")
        raise ValueError(f"bapi error code={code} msg={message}")
    return payload


def fetch_detail(portfolio_id: str) -> dict[str, Any]:
    payload = http_json(f"{DETAIL_URL}?portfolioId={portfolio_id}", config.LEAD_HTTP_TIMEOUT)
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def fetch_positions(portfolio_id: str) -> list[dict[str, Any]]:
    """返回原始持仓行列表（由 services/lead_tracker.py 负责业务处理）。"""
    payload = http_json(f"{POSITIONS_URL}?portfolioId={portfolio_id}", config.LEAD_HTTP_TIMEOUT)
    rows = payload.get("data") or []
    return [r for r in rows if isinstance(r, dict)]
