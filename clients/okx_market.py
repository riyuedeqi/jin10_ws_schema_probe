"""OKX 公开行情客户端：ticker / candles。

从 ai_chat_bot 拆出，带代理支持。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

import config


def http_get_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "jin10-ai-chat-bot/1.0",
        },
        method="GET",
    )
    opener = (
        urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": config.MARKET_PROXY_URL, "https": config.MARKET_PROXY_URL})
        )
        if config.MARKET_PROXY_URL
        else urllib.request
    )
    with opener.open(request, timeout=config.MARKET_TIMEOUT_SECONDS) as response:
        body = response.read(120000).decode("utf-8", errors="replace")
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("market api response is not an object")
    return payload


def okx_get(path: str, params: dict[str, str]) -> dict[str, Any]:
    query = urllib.parse.urlencode(params)
    return http_get_json(f"{config.MARKET_API_BASE_URL}{path}?{query}")


def fetch_ticker(inst_id: str) -> dict[str, Any]:
    payload = okx_get("/api/v5/market/ticker", {"instId": inst_id})
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError(f"OKX ticker missing data for {inst_id}")
    ticker = data[0]
    if not isinstance(ticker, dict):
        raise ValueError(f"OKX ticker row is invalid for {inst_id}")
    return ticker


def fetch_candles(inst_id: str, bar: str, limit: str = "6") -> list[Any]:
    payload = okx_get("/api/v5/market/candles", {"instId": inst_id, "bar": bar, "limit": limit})
    data = payload.get("data")
    return data if isinstance(data, list) else []
