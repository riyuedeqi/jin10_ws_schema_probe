"""DeepSeek chat completions 客户端。

news_impact_classifier 和 ai_chat_bot 共用同一套 HTTP 调用逻辑，
统一放这里避免重复。
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any

import config


def chat_completions(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.3,
    max_tokens: int | None = None,
    timeout: float | None = None,
) -> str:
    """调用 DeepSeek chat/completions，返回 assistant 回复文本。"""
    if not config.DEEPSEEK_API_KEY:
        raise ValueError("DEEPSEEK_API_KEY is empty")

    effective_max_tokens = max_tokens if max_tokens is not None else config.DEEPSEEK_MAX_TOKENS
    effective_timeout = timeout if timeout is not None else (
        None if config.DEEPSEEK_TIMEOUT_SECONDS <= 0 else config.DEEPSEEK_TIMEOUT_SECONDS
    )

    payload = {
        "model": config.DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": effective_max_tokens,
        "stream": False,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{config.DEEPSEEK_BASE_URL}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {config.DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=effective_timeout) as response:
        raw = response.read(40000).decode("utf-8", errors="replace")
    result = json.loads(raw)
    return str(result["choices"][0]["message"]["content"]).strip()
