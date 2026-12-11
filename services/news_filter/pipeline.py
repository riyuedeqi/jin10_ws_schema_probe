"""新闻过滤管道：推文构建、去重操作、审计落盘。

依赖 rules.py 和 core/，对外暴露 probe.py 需要的接口。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.logging import append_jsonl, now_iso
from core.dedupe import (
    load_sent_dedupe_keys,
    mark_sent_dedupe_key,
    load_sent_news_ids,
    mark_sent_news_id,
)
from services.news_filter.rules import (
    clean_news_text,
    evaluate_optimized_news,
    extract_news_text,
)


def build_push_text(msg: dict[str, Any], receive_time: str, evaluation: dict[str, Any]) -> str:
    news_time = msg.get("time") or receive_time
    text = str(evaluation.get("text") or extract_news_text(msg))
    compact = clean_news_text(text)
    if len(compact) > 800:
        compact = compact[:799] + "..."
    return "\n".join(["金十快讯", "", f"时间：{news_time}", f"内容：{compact}"])


def append_filter_audit(evaluation: dict[str, Any], path: Path) -> None:
    payload = {
        "timestamp": evaluation.get("timestamp") or now_iso(),
        "kind": evaluation.get("kind") or "",
        "text": evaluation.get("text") or "",
        "score": evaluation.get("score") or 0,
        "reasons": evaluation.get("reasons") or [],
        "decision": evaluation.get("decision") or "",
        "skip_reason": evaluation.get("skip_reason") or "",
        "dedupe_key": evaluation.get("dedupe_key") or "",
    }
    append_jsonl(path, payload)


__all__ = [
    "evaluate_optimized_news",
    "build_push_text",
    "append_filter_audit",
    "load_sent_dedupe_keys",
    "mark_sent_dedupe_key",
    "load_sent_news_ids",
    "mark_sent_news_id",
    "clean_news_text",
]
