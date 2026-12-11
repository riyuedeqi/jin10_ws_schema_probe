"""AI 聊天 bot（群里 @机器人 时调用 DeepSeek 回复，支持 OKX 实时行情）。

原 ai_chat_bot.py。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import config
from clients.deepseek import chat_completions
from clients.onebot import post_onebot, summarize_body
from core.lifecycle import install_signal_handlers, stop_requested
from core.logging import append_jsonl, now_iso
from services.news_filter.rules import clean_news_text
from services.market_context import build_market_context, build_user_content

SYSTEM_PROMPT = (
    "你是QQ群里的中文AI助手。回答要简洁、准确、友好。"
    "如果问题涉及金融市场，只做信息分析，不给确定性投资建议。"
    "如果用户问题附带了实时行情数据，必须优先基于这些数据回答，并说明数据来源和时间；"
    "如果没有实时数据，不要假装看到了实时价格或K线。"
)

server: ThreadingHTTPServer | None = None


@dataclass(frozen=True)
class ChatRequest:
    group_id: str
    user_id: str
    message_id: str
    question: str


def _write_chat_log(record: dict[str, Any]) -> None:
    try:
        append_jsonl(config.AI_CHAT_LOG_PATH, {"time": now_iso(), **record})
    except Exception as exc:
        print(f"[AI_CHAT] log_write_failed error={exc}", flush=True)


def _get_bot_user_id() -> str:
    base_url = config.QQ_BOT_API_URL.rsplit("/", 1)[0]
    status, body = post_onebot(f"{base_url}/get_login_info", {})
    if not (200 <= status < 300):
        raise RuntimeError(f"get_login_info http_status={status}")
    payload = json.loads(body)
    user_id = payload.get("data", {}).get("user_id") if isinstance(payload, dict) else None
    if user_id is None:
        raise RuntimeError(f"get_login_info missing user_id: {summarize_body(body)}")
    return str(user_id)


def _extract_question(message: Any, bot_user_id: str) -> str:
    mentioned = False
    parts: list[str] = []
    if isinstance(message, list):
        for item in message:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "")
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            if item_type == "at" and str(data.get("qq") or "") == bot_user_id:
                mentioned = True
                continue
            if item_type == "text":
                parts.append(str(data.get("text") or ""))
    elif isinstance(message, str):
        marker = f"[CQ:at,qq={bot_user_id}]"
        if marker in message:
            mentioned = True
            parts.append(message.replace(marker, " "))
    if not mentioned:
        return ""
    return clean_news_text(" ".join(parts)).strip()


def _parse_chat_request(event: dict[str, Any], bot_user_id: str) -> ChatRequest | None:
    if not config.AI_CHAT_BOT_ENABLED:
        return None
    if str(event.get("post_type") or "") != "message":
        return None
    if str(event.get("message_type") or "") != "group":
        return None
    group_id = str(event.get("group_id") or "")
    if config.QQ_GROUP_ID and group_id != str(config.QQ_GROUP_ID):
        return None
    user_id = str(event.get("user_id") or "")
    if user_id == bot_user_id:
        return None

    question = _extract_question(event.get("message"), bot_user_id)
    if not question:
        return None
    if len(question) > config.AI_CHAT_MAX_QUESTION_CHARS:
        question = question[:config.AI_CHAT_MAX_QUESTION_CHARS]

    return ChatRequest(
        group_id=group_id,
        user_id=user_id,
        message_id=str(event.get("message_id") or ""),
        question=question,
    )


def _classify_question(question: str) -> str:
    if not config.DEEPSEEK_API_KEY:
        raise ValueError("DEEPSEEK_API_KEY is empty")

    market_context = build_market_context(question)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_content(question, market_context)},
    ]
    answer = chat_completions(
        messages,
        temperature=0.3,
        max_tokens=max(256, config.DEEPSEEK_MAX_TOKENS * 4),
    )
    answer = clean_news_text(answer)
    if len(answer) > config.AI_CHAT_MAX_REPLY_CHARS:
        answer = answer[:config.AI_CHAT_MAX_REPLY_CHARS - 3] + "..."
    return answer or "我没想好怎么回答这个问题。"


def _send_group_reply(chat: ChatRequest, answer: str) -> bool:
    text = f"{config.AI_CHAT_REPLY_PREFIX}{answer}" if config.AI_CHAT_REPLY_PREFIX else answer
    message: list[dict[str, Any]] = []
    if chat.message_id:
        message.append({"type": "reply", "data": {"id": chat.message_id}})
    message.append({"type": "text", "data": {"text": text}})
    status, body = post_onebot(config.QQ_BOT_API_URL, {"group_id": chat.group_id, "message": message})
    payload = json.loads(body)
    ok = 200 <= status < 300 and isinstance(payload, dict) and payload.get("retcode") == 0
    _write_chat_log({
        "event": "reply_sent" if ok else "reply_failed",
        "group_id": chat.group_id, "user_id": chat.user_id,
        "message_id": chat.message_id,
        "http_status": status, "response": summarize_body(body),
    })
    return ok


def _handle_chat_event(event: dict[str, Any], bot_user_id: str) -> None:
    chat = _parse_chat_request(event, bot_user_id)
    if chat is None:
        return
    started = time.monotonic()
    _write_chat_log({
        "event": "question_received",
        "group_id": chat.group_id, "user_id": chat.user_id,
        "message_id": chat.message_id, "question": chat.question,
    })
    try:
        answer = _classify_question(chat.question)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        _write_chat_log({
            "event": "ai_success",
            "group_id": chat.group_id, "user_id": chat.user_id,
            "message_id": chat.message_id,
            "elapsed_ms": elapsed_ms, "answer": answer,
        })
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        _write_chat_log({
            "event": "ai_failed",
            "group_id": chat.group_id, "user_id": chat.user_id,
            "message_id": chat.message_id, "elapsed_ms": elapsed_ms,
            "error_type": type(exc).__name__, "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        answer = "我刚刚连接 AI 失败了，稍后再试一下。"

    try:
        _send_group_reply(chat, answer)
    except Exception as exc:
        _write_chat_log({
            "event": "send_failed",
            "group_id": chat.group_id, "user_id": chat.user_id,
            "message_id": chat.message_id,
            "error_type": type(exc).__name__, "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        print(f"[AI_CHAT] send_failed error={exc}", flush=True)


class OneBotWebhookHandler(BaseHTTPRequestHandler):
    bot_user_id = ""

    def do_POST(self) -> None:  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
            event = json.loads(raw_body)
            if not isinstance(event, dict):
                raise ValueError("event is not an object")
        except Exception as exc:
            _write_chat_log({"event": "bad_request", "error_type": type(exc).__name__, "error": str(exc)})
            self.send_response(400)
            self.end_headers()
            return

        self.send_response(204)
        self.end_headers()
        threading.Thread(target=_handle_chat_event, args=(event, self.bot_user_id), daemon=True).start()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def run() -> int:
    global server
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    if not config.AI_CHAT_BOT_ENABLED:
        print("[AI_CHAT] disabled by AI_CHAT_BOT_ENABLED", flush=True)
        return 1

    bot_user_id = _get_bot_user_id()
    OneBotWebhookHandler.bot_user_id = bot_user_id
    install_signal_handlers()

    server = ThreadingHTTPServer((config.AI_CHAT_HOST, config.AI_CHAT_PORT), OneBotWebhookHandler)
    print(
        f"[AI_CHAT] listening={config.AI_CHAT_HOST}:{config.AI_CHAT_PORT} "
        f"group={config.QQ_GROUP_ID} bot={bot_user_id}",
        flush=True,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    print("[AI_CHAT] stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
