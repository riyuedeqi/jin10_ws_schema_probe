"""熬鹰实盘 @查询 HTTP 服务（群里 @机器人 或提到"熬鹰"时回复最新持仓）。

原 aoying_query_bot.py。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import config
from clients.onebot import post_onebot
from core.lifecycle import install_signal_handlers, stop_requested
from core.logging import append_jsonl, now_iso
from services.telegram_preview import fetch_channel_html, parse_messages, channel_title
from services.aoying_format import format_message, diff_positions, parse_positions, post_time_short

BODY_HEADERS = {"Content-Type": "application/json"}

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "messages": [], "title": ""}
_reply_cooldown: dict[str, float] = {}
_self_id: str = ""
_stats = {"received": 0, "group_msg": 0, "hit": 0, "replied": 0, "last_event": ""}


def _hhmm() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _log(message: str) -> None:
    print(f"[{_hhmm()}] {message}", flush=True)


def _resolve_self_id() -> str:
    try:
        base_url = config.QQ_BOT_API_URL.rsplit("/", 1)[0]
        status, body = post_onebot(f"{base_url}/get_login_info", {})
        if not (200 <= status < 300):
            raise RuntimeError(f"get_login_info http_status={status}")
        payload = json.loads(body)
        user_id = payload.get("data", {}).get("user_id") if isinstance(payload, dict) else None
        if user_id is None:
            raise RuntimeError(f"get_login_info missing user_id")
        return str(user_id)
    except Exception as exc:
        _log(f"获取机器人自身 QQ 号失败: {exc}")
        return ""


def _load_posts(force: bool = False) -> tuple[str, list[dict[str, Any]]]:
    with _cache_lock:
        fresh = time.monotonic() - _cache["at"] < config.AOYING_QUERY_CACHE
        if not force and fresh and _cache["messages"]:
            return _cache["title"], _cache["messages"]
        page_html = fetch_channel_html(config.TELEGRAM_CHANNEL)
        title = channel_title(page_html)
        messages = parse_messages(page_html)
        if not messages:
            raise ValueError("频道里没有解析到消息")
        _cache.update({"at": time.monotonic(), "messages": messages, "title": title})
        return title, messages


def _action_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("📈", "📉", "🔻", "🔺", "✅", "⚠️", "🟢", "🔴")):
            return line
    return ""


def _build_reply(title: str, messages: list[dict[str, Any]]) -> str:
    latest = messages[-1]
    text = format_message(latest, title)
    prefix = f"【{config.TELEGRAM_DISPLAY_NAME}】"
    if text.startswith(prefix):
        text = text[len(prefix):].lstrip()

    parts = ["【熬鹰实盘 · 最新动态】", "", text]

    if len(messages) >= 2:
        prev_post = messages[-2]
        changes = diff_positions(parse_positions(prev_post["text"]), parse_positions(latest["text"]))
        if changes:
            parts += ["", f"—— 相对上一条（{post_time_short(prev_post)}）的变化 ——"]
            parts += changes[:8]

    timeline: list[str] = []
    for msg in reversed(messages[-max(2, config.AOYING_QUERY_HISTORY + 1):]):
        line = _action_line(msg["text"])
        if not line:
            continue
        timeline.append(f"· {post_time_short(msg)}  {line.lstrip('📈📉🔻🔺✅⚠️🟢🔴 ').strip()}")
        if len(timeline) >= config.AOYING_QUERY_HISTORY:
            break
    if timeline:
        parts += ["", "—— 最近动作 ——"] + timeline

    parts += ["", f"更新于 {datetime.fromisoformat(latest['time'].replace('Z', '+00:00')).astimezone().strftime('%m-%d %H:%M')}｜数据源 TG @{config.TELEGRAM_CHANNEL}"]
    reply = "\n".join(parts)
    if len(reply) > 1800:
        reply = reply[:1800].rstrip() + "\n…(已截断)"
    return reply


def _mentioned(event: dict[str, Any]) -> bool:
    message = event.get("message") or []
    if isinstance(message, str):
        return bool(_self_id) and f"[CQ:at,qq={_self_id}]" in message
    for segment in message:
        if not isinstance(segment, dict):
            continue
        if segment.get("type") == "at":
            qq = str(((segment.get("data") or {})).get("qq") or "")
            if qq == _self_id:
                return True
    return False


def _wants_query(event: dict[str, Any]) -> bool:
    raw = event.get("raw_message") or ""
    if isinstance(raw, str) and "熬鹰" in raw:
        return True
    message = event.get("message") or []
    if isinstance(message, list):
        joined = "".join(
            str((seg.get("data") or {}).get("text") or "")
            for seg in message
            if isinstance(seg, dict) and seg.get("type") == "text"
        )
        if "熬鹰" in joined:
            return True
    return False


def _reply_group(group_id: str, message_id: Any, text: str) -> bool:
    payload: dict[str, Any] = {"group_id": group_id, "message": text}
    if message_id:
        payload["message"] = [
            {"type": "reply", "data": {"id": str(message_id)}},
            {"type": "text", "data": {"text": text}},
        ]
    try:
        base_url = config.QQ_BOT_API_URL.rsplit("/", 1)[0]
        status, body = post_onebot(f"{base_url}/send_group_msg", payload)
        response = json.loads(body)
        ok = response.get("retcode") == 0
        if not ok:
            _log(f"发送失败: {str(response)[:200]}")
        return ok
    except Exception as exc:
        _log(f"发送异常: {type(exc).__name__}: {exc}")
        return False


def _handle_event(event: dict[str, Any]) -> None:
    if event.get("post_type") != "message":
        return
    if event.get("message_type") != "group":
        return
    if str(event.get("user_id")) == _self_id:
        return

    group_id = str(event.get("group_id") or "")
    if not group_id:
        return
    if config.AOYING_QUERY_GROUPS:
        allowed = {g.strip() for g in config.AOYING_QUERY_GROUPS.split(",") if g.strip()}
        if allowed and group_id not in allowed:
            return

    _stats["group_msg"] += 1
    hit_at = _mentioned(event)
    hit_kw = _wants_query(event)
    if not (hit_at or hit_kw):
        return
    _stats["hit"] += 1

    last = _reply_cooldown.get(group_id, 0.0)
    if time.monotonic() - last < config.AOYING_QUERY_COOLDOWN and not hit_at:
        _log(f"群 {group_id} 冷却中，跳过关键词触发")
        return
    _reply_cooldown[group_id] = time.monotonic()

    user_id = str(event.get("user_id") or "")
    _log(f"命中查询 群={group_id} 用户={user_id} at={hit_at} kw={hit_kw}")

    try:
        title, messages = _load_posts()
        text = _build_reply(title, messages)
    except Exception as exc:
        _log(f"查询失败: {type(exc).__name__}: {exc}")
        append_jsonl(config.ERROR_LOG_PATH, {
            "time": now_iso(), "event": "aoying_query_failed",
            "error": str(exc), "traceback": traceback.format_exc(),
        })
        text = f"【熬鹰实盘】暂时取不到数据（{type(exc).__name__}），稍后再试。"

    ok = _reply_group(group_id, event.get("message_id"), text)
    _stats["replied"] += 1
    append_jsonl(config.AOYING_QUERY_LOG_PATH, {
        "time": now_iso(), "group_id": group_id, "user_id": user_id,
        "trigger": "at" if hit_at else "keyword", "ok": ok, "text": text,
    })
    _log(f"回复完成 ok={ok} 长度={len(text)}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _read_body(self) -> bytes:
        encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in encoding:
            chunks: list[bytes] = []
            while True:
                line = self.rfile.readline(65536).strip()
                if not line:
                    break
                try:
                    size = int(line.split(b";")[0], 16)
                except ValueError:
                    break
                if size == 0:
                    self.rfile.readline(65536)
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_POST(self) -> None:  # noqa: N802
        raw = self._read_body()
        response = b'{"status":"ok","retcode":0}'
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(response)
            self.wfile.flush()
        except Exception:
            pass
        try:
            event = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        _stats["received"] += 1
        _stats["last_event"] = f"{event.get('post_type')}/{event.get('message_type')}/{_hhmm()}"
        threading.Thread(target=lambda: _handle_event(event), daemon=True).start()

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({
            "service": "aoying-query-bot", "self_id": _self_id,
            "channel": config.TELEGRAM_CHANNEL, "time": now_iso(),
            "stats": _stats,
        }, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


def run() -> int:
    global _self_id
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    _self_id = _resolve_self_id()
    if not _self_id:
        _log("拿不到机器人 QQ 号，OneBot 可能没起来，先继续启动")

    install_signal_handlers()

    server = ThreadingHTTPServer((config.AOYING_QUERY_HOST, config.AOYING_QUERY_PORT), Handler)
    _log(f"启动 @查询服务 http://{config.AOYING_QUERY_HOST}:{config.AOYING_QUERY_PORT} "
         f"self_id={_self_id} channel=@{config.TELEGRAM_CHANNEL} 群白名单={config.AOYING_QUERY_GROUPS or '全部'}")

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while not stop_requested:
            time.sleep(1)
    finally:
        server.shutdown()
        _log("已退出")
    return 0


if __name__ == "__main__":
    sys.exit(run())
