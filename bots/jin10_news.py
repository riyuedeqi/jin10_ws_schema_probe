"""金十快讯 WebSocket 监控 -> 过滤 -> QQ 推送（主服务）。

原 probe.py。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
from typing import Any

from websocket import WebSocketApp

import config
from clients.onebot import post_onebot, summarize_body
from core.dedupe import load_sent_dedupe_keys, mark_sent_dedupe_key
from core.lifecycle import install_signal_handlers, request_stop, stop_requested  # noqa: F401
from core.logging import append_jsonl, log_error, now_iso
from services.news_filter.pipeline import (
    append_filter_audit,
    build_push_text,
    evaluate_optimized_news,
)
from services.news_filter.rules import clean_news_text  # noqa: F401 供脚本复用
from core.dedupe import load_sent_news_ids, mark_sent_news_id
from services.news_impact import (
    classify_news_impact,
    extract_news_impact_input,
    format_impact_for_push,
)

SUBSCRIBE_MESSAGE = {"type": "subscribe", "channels": ["flash"]}

active_ws: WebSocketApp | None = None


def mask_ws_url(url: str) -> str:
    return re.sub(r"([?&]token=)[^&]*", r"\1***", url, flags=re.IGNORECASE)


def message_id(msg: dict[str, Any]) -> str:
    value = msg.get("id")
    if value is None and isinstance(msg.get("data"), dict):
        value = msg["data"].get("id")
    return str(value or "")


def write_raw(receive_time: str, raw_text: str) -> None:
    if config.RAW_LOG_ENABLED:
        append_jsonl(config.RAW_LOG_PATH, {"receive_time": receive_time, "raw_text": raw_text})


def write_push(record: dict[str, Any]) -> None:
    append_jsonl(config.PUSH_LOG_PATH, record)


def write_impact_log(record: dict[str, Any]) -> None:
    try:
        append_jsonl(config.NEWS_IMPACT_LOG_PATH, record)
    except Exception as exc:
        print(f"[IMPACT] log_write_failed error={exc}", flush=True)


def classify_and_append_impact(push_text: str, receive_time: str, msg: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    if not config.NEWS_IMPACT_CLASSIFIER_ENABLED:
        return push_text, None

    news_id = message_id(msg)
    impact_input = extract_news_impact_input(msg, receive_time)
    started = time.monotonic()
    log_record: dict[str, Any] = {
        "time": now_iso(),
        "news_id": news_id,
        "title": impact_input.title or impact_input.content[:80],
        "provider": config.NEWS_IMPACT_CLASSIFIER_PROVIDER,
    }

    try:
        impact = classify_news_impact(impact_input)
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        write_impact_log({**log_record, "success": False, "elapsed_ms": elapsed_ms,
                          "error_type": type(exc).__name__, "error": str(exc)})
        print(f"[IMPACT] success=false id={news_id or '-'} elapsed_ms={elapsed_ms} title={log_record['title'][:80]}", flush=True)
        return push_text, None

    elapsed_ms = int((time.monotonic() - started) * 1000)
    write_impact_log({**log_record, "success": True, "elapsed_ms": elapsed_ms, "impact": impact})
    print(f"[IMPACT] success=true id={news_id or '-'} elapsed_ms={elapsed_ms} impact={impact}", flush=True)
    return f"{push_text}\n\n{format_impact_for_push(impact)}", impact


def send_push(push_text: str, receive_time: str, msg: dict[str, Any], evaluation: dict[str, Any]) -> bool:
    dedupe_key = str(evaluation.get("dedupe_key") or "")
    base_record = {
        "time": now_iso(), "receive_time": receive_time,
        "news_id": message_id(msg), "dedupe_key": dedupe_key,
        "score": evaluation.get("score"),
        "reasons": evaluation.get("reasons") or [],
        "text": evaluation.get("text") or "",
        "push_text": push_text,
    }
    if not config.QQ_PUSH_ENABLED:
        write_push({**base_record, "status": "dry_run"})
        print(f"[QQ_DISABLED] key={dedupe_key}", flush=True)
        return True
    try:
        status, body = post_onebot(config.QQ_BOT_API_URL, {"group_id": config.QQ_GROUP_ID, "message": push_text})
    except Exception as exc:
        http_status = exc.code if isinstance(exc, urllib.error.HTTPError) else None
        write_push({**base_record, "status": "failed", "http_status": http_status, "error": str(exc)})
        log_error(config.ERROR_LOG_PATH, "onebot_send_exception", exc,
                  dedupe_key=dedupe_key, news_id=message_id(msg))
        return False
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = None
    ok = 200 <= status < 300 and isinstance(payload, dict) and payload.get("retcode") == 0
    write_push({**base_record, "status": "sent" if ok else "failed",
                "http_status": status, "response": summarize_body(body)})
    return ok


def handle_message(receive_time: str, msg: dict[str, Any]) -> None:
    evaluation = evaluate_optimized_news(msg, receive_time)
    dedupe_key = str(evaluation.get("dedupe_key") or "")
    news_id = message_id(msg)

    if evaluation.get("decision") == "push" and dedupe_key in load_sent_dedupe_keys(config.SENT_DEDUPE_KEYS_PATH):
        evaluation = {**evaluation, "decision": "skip", "skip_reason": "duplicate_dedupe_key"}
    if evaluation.get("decision") == "push" and news_id and news_id in load_sent_news_ids(config.SENT_NEWS_IDS_PATH):
        evaluation = {**evaluation, "decision": "skip", "skip_reason": "duplicate_news_id"}

    if config.AUDIT_LOG_ENABLED:
        append_filter_audit(evaluation, config.AUDIT_LOG_PATH)
    if evaluation.get("decision") != "push":
        return

    push_text = build_push_text(msg, receive_time, evaluation)
    push_text, impact = classify_and_append_impact(push_text, receive_time, msg)
    if impact is not None:
        evaluation = {**evaluation, "news_impact": impact}
    if send_push(push_text, receive_time, msg, evaluation):
        mark_sent_dedupe_key(dedupe_key, config.SENT_DEDUPE_KEYS_PATH)
        mark_sent_news_id(news_id, config.SENT_NEWS_IDS_PATH)
        reasons = ";".join(evaluation.get("reasons") or [])
        print(f"[PUSH] key={dedupe_key} id={news_id or '-'} reasons={reasons}", flush=True)


def on_open(ws: WebSocketApp) -> None:
    ws.send(json.dumps(SUBSCRIBE_MESSAGE, ensure_ascii=False))
    print("[OPEN] connected, subscribed channels=flash", flush=True)


def on_message(ws: WebSocketApp, message: Any) -> None:
    receive_time = now_iso()
    raw_text = message if isinstance(message, str) else str(message)
    try:
        write_raw(receive_time, raw_text)
    except Exception as exc:
        log_error(config.ERROR_LOG_PATH, "write_raw_failed", exc)
    try:
        msg = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        log_error(config.ERROR_LOG_PATH, "json_parse_failed", exc, raw_text=raw_text[:1000])
        return
    if not isinstance(msg, dict):
        return
    try:
        handle_message(receive_time, msg)
    except Exception as exc:
        log_error(config.ERROR_LOG_PATH, "handle_message_failed", exc, raw_text=raw_text[:1000])
        print(f"[ERROR] handle message failed: {exc}", flush=True)


def on_error(ws: WebSocketApp, error: Any) -> None:
    log_error(config.ERROR_LOG_PATH, "websocket_error", None, error=str(error))
    print(f"[ERROR] websocket: {error}", flush=True)


def on_close(ws: WebSocketApp, close_status_code: Any, close_msg: Any) -> None:
    log_error(config.ERROR_LOG_PATH, "websocket_closed", None,
              close_status_code=close_status_code, close_msg=close_msg)
    print(f"[CLOSE] code={close_status_code} msg={close_msg}", flush=True)


def run() -> int:
    global active_ws
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not config.JIN10_WS_URL:
        print("[ERROR] JIN10_WS_URL is missing in .env", flush=True)
        return 1
    if config.QQ_PUSH_ENABLED and not config.QQ_GROUP_ID:
        print("[ERROR] QQ_GROUP_ID is missing in .env", flush=True)
        return 1

    install_signal_handlers()

    print(f"[START] url={mask_ws_url(config.JIN10_WS_URL)}", flush=True)
    reconnect_delay = 3
    while not stop_requested:
        active_ws = WebSocketApp(
            config.JIN10_WS_URL,
            on_open=on_open, on_message=on_message,
            on_error=on_error, on_close=on_close,
        )
        try:
            active_ws.run_forever(ping_interval=20, ping_timeout=10)
        except KeyboardInterrupt:
            request_stop()
            break
        except Exception as exc:
            log_error(config.ERROR_LOG_PATH, "run_forever_failed", exc)
            print(f"[ERROR] run_forever failed: {exc}", flush=True)
        finally:
            active_ws = None
        if not stop_requested:
            print(f"[RECONNECT] sleeping={reconnect_delay}s", flush=True)
            time.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, 60)
    print("[EXIT] stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
