"""QQ 群里被 @ 时，回复熬鹰的当前最新状态与最近变化。

数据链路：
    NapCat(OneBot v11) --HTTP POST 事件--> 本服务(:8766)
    本服务 --读取--> t.me/s/aoying999 最新几条帖子
    本服务 --OneBot HTTP--> send_group_msg 回复到原群（带引用）

"最新变化"是怎么算的：
    一个帖子里同时包含「本次动作」和「当前持仓快照」，所以拿最新两条帖子
    各自的持仓做对比，就能得到"相对上一条消息"的变化：
        新出现的币种 = 新开仓
        消失的币种   = 已平仓
        数量变大/变小 = 加仓 / 减仓
    不需要额外落盘状态，天然与频道内容一致。

触发方式（任选其一）：
    * 群里 @机器人
    * 消息里带「熬鹰」两个字
"""

from __future__ import annotations

import json
import re
import signal
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import config
from telegram_channel_monitor import (
    channel_title,
    fetch_channel_html,
    format_message,
    parse_messages,
)

BODY_HEADERS = {"Content-Type": "application/json"}

stop_requested = False
_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "messages": [], "title": ""}
_reply_cooldown: dict[str, float] = {}
_self_id: str = ""
_stats = {"received": 0, "group_msg": 0, "hit": 0, "replied": 0, "last_event": ""}


def _raw_log(message: str) -> None:
    try:
        with open("/tmp/aoying_query_in.log", "a", encoding="utf-8") as file:
            file.write(f"{datetime.now().strftime('%H:%M:%S')} {message}\n")
    except Exception:
        pass


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def hhmm() -> str:
    return datetime.now().strftime("%H:%M:%S")


def log(message: str) -> None:
    print(f"[{hhmm()}] {message}", flush=True)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception as exc:
        log(f"写日志失败 {exc}")


def onebot(action: str, payload: dict[str, Any], timeout: float = 10) -> dict[str, Any]:
    url = config.QQ_BOT_API_URL.rsplit("/", 1)[0] + "/" + action
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=BODY_HEADERS, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(4000).decode("utf-8", errors="replace")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return {}


def resolve_self_id() -> str:
    try:
        data = onebot("get_login_info", {}).get("data") or {}
        return str(data.get("user_id") or "")
    except Exception as exc:
        log(f"获取机器人自身 QQ 号失败: {exc}")
        return ""


def load_posts(force: bool = False) -> tuple[str, list[dict[str, Any]]]:
    """带短缓存地取频道帖子，避免群里刷屏时把 Telegram 打爆。"""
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


def fmt_num(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    return f"{value:,.6f}".rstrip("0").rstrip(".")


def to_float(text: str) -> float:
    try:
        return float(text.replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def parse_positions(text: str) -> dict[str, dict[str, Any]]:
    """从帖子里抽出「当前持仓」区块 -> {symbol: {...}}。"""
    positions: dict[str, dict[str, Any]] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        head = re.match(r"^([A-Z0-9]{2,})\s*·\s*(多|空)$", line)
        if head:
            current = head.group(1)
            positions[current] = {"side": head.group(2), "amount": 0.0, "entry": 0.0, "pnl": ""}
            continue
        if current is None:
            continue
        amount = re.search(r"【持仓量】\s*([\d,.]+)", line)
        if amount:
            positions[current]["amount"] = to_float(amount.group(1))
            entry = re.search(r"【持仓均价】\s*([\d,.]+)", line)
            if entry:
                positions[current]["entry"] = to_float(entry.group(1))
            continue
        pnl = re.search(r"【浮动收益】\s*([+\-]?[\d,.]+)\s*USDT\s*(（[^）]*）)?", line)
        if pnl:
            positions[current]["pnl"] = (pnl.group(1) + " USDT " + (pnl.group(2) or "")).strip()
            continue
    return positions


def action_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("📈", "📉", "🔻", "🔺", "✅", "⚠️", "🟢", "🔴")):
            return line
    return ""


def post_time_short(msg: dict[str, Any]) -> str:
    raw = msg.get("time") or ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%m-%d %H:%M")
    except (ValueError, AttributeError):
        return ""


def diff_positions(old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]) -> list[str]:
    """对比两份持仓快照，输出人类可读的变化行。"""
    lines: list[str] = []
    for symbol, info in new.items():
        prev = old.get(symbol)
        if prev is None:
            lines.append(f"🆕 新开 {symbol} {info['side']}  数量 {fmt_num(info['amount'])}")
            continue
        if prev["side"] != info["side"]:
            lines.append(f"🔄 {symbol} 由{prev['side']}转{info['side']}  数量 {fmt_num(info['amount'])}")
            continue
        delta = info["amount"] - prev["amount"]
        if abs(delta) < max(1e-9, abs(prev["amount"]) * 0.005):
            continue
        action = "加仓" if delta > 0 else "减仓"
        lines.append(
            f"{'➕' if delta > 0 else '➖'} {symbol} {action}  "
            f"{fmt_num(prev['amount'])} → {fmt_num(info['amount'])}"
        )
    for symbol, prev in old.items():
        if symbol not in new:
            lines.append(f"❌ 已平 {symbol} {prev['side']}（原数量 {fmt_num(prev['amount'])}）")
    return lines


def build_reply(title: str, messages: list[dict[str, Any]]) -> str:
    latest = messages[-1]
    text = format_message(latest, title)
    # format_message 自己带了「【熬鹰实盘】」前缀，这里用统一标题，去掉重复
    prefix = f"【{config.TELEGRAM_DISPLAY_NAME}】"
    if text.startswith(prefix):
        text = text[len(prefix):].lstrip()

    parts = ["【熬鹰实盘 · 最新动态】", "", text]

    # 相对上一条的变化
    if len(messages) >= 2:
        prev_post = messages[-2]
        changes = diff_positions(
            parse_positions(prev_post["text"]), parse_positions(latest["text"])
        )
        if changes:
            parts += ["", f"—— 相对上一条（{post_time_short(prev_post)}）的变化 ——"]
            parts += changes[:8]

    # 最近几条动作时间线
    timeline: list[str] = []
    for msg in reversed(messages[-max(2, config.AOYING_QUERY_HISTORY + 1) :]):
        line = action_line(msg["text"])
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


def mentioned(event: dict[str, Any]) -> bool:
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


def wants_query(event: dict[str, Any]) -> bool:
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


def reply_group(group_id: str, message_id: Any, text: str) -> bool:
    payload: dict[str, Any] = {"group_id": group_id, "message": text}
    if message_id:
        payload["message"] = [
            {"type": "reply", "data": {"id": str(message_id)}},
            {"type": "text", "data": {"text": text}},
        ]
    try:
        response = onebot("send_group_msg", payload)
        ok = response.get("retcode") == 0
        if not ok:
            log(f"发送失败: {str(response)[:200]}")
        return ok
    except Exception as exc:
        log(f"发送异常: {type(exc).__name__}: {exc}")
        return False


def handle_event(event: dict[str, Any]) -> None:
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
    hit_at = mentioned(event)
    hit_kw = wants_query(event)
    if not (hit_at or hit_kw):
        return
    _stats["hit"] += 1

    last = _reply_cooldown.get(group_id, 0.0)
    if time.monotonic() - last < config.AOYING_QUERY_COOLDOWN and not hit_at:
        log(f"群 {group_id} 冷却中，跳过关键词触发")
        return
    _reply_cooldown[group_id] = time.monotonic()

    user_id = str(event.get("user_id") or "")
    log(f"命中查询 群={group_id} 用户={user_id} at={hit_at} kw={hit_kw}")

    try:
        title, messages = load_posts()
        text = build_reply(title, messages)
    except Exception as exc:
        log(f"查询失败: {type(exc).__name__}: {exc}")
        append_jsonl(
            config.ERROR_LOG_PATH,
            {"time": now_iso(), "event": "aoying_query_failed",
             "error": str(exc), "traceback": traceback.format_exc()},
        )
        text = f"【熬鹰实盘】暂时取不到数据（{type(exc).__name__}），稍后再试。"

    ok = reply_group(group_id, event.get("message_id"), text)
    _stats["replied"] += 1
    append_jsonl(
        config.AOYING_QUERY_LOG_PATH,
        {"time": now_iso(), "group_id": group_id, "user_id": user_id,
         "trigger": "at" if hit_at else "keyword", "ok": ok, "text": text},
    )
    log(f"回复完成 ok={ok} 长度={len(text)}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _read_body(self) -> bytes:
        """OneBot 的 Http 上报用 chunked 编码（没有 Content-Length），这里两种都支持。"""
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
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        _raw_log(
            f"POST {self.path} te={te or 'no'} cl={self.headers.get('Content-Length')} "
            f"bytes={len(raw)} ua={self.headers.get('User-Agent','-')[:30]}"
        )
        response = b'{"status":"ok","retcode":0}'
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(response)
            self.wfile.flush()
        except Exception as exc:
            _raw_log(f"响应写入失败: {type(exc).__name__}: {exc}")
        try:
            event = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            _raw_log(f"body 解析失败: {raw[:120]!r}")
            return
        if not isinstance(event, dict):
            return
        # 群聊消息不记录，只记录非 message 事件（心跳、通知等）
        if event.get('post_type') != 'message':
            _raw_log(
                f"event post_type={event.get('post_type')} message_type={event.get('message_type')} "
                f"sub={event.get('sub_type')} group={event.get('group_id')} user={event.get('user_id')}"
            )
        _stats["received"] += 1
        _stats["last_event"] = f"{event.get('post_type')}/{event.get('message_type')}/{hhmm()}"
        threading.Thread(target=self._safe_handle, args=(event,), daemon=True).start()

    def _safe_handle(self, event: dict[str, Any]) -> None:
        try:
            handle_event(event)
        except Exception as exc:
            log(f"处理事件异常: {type(exc).__name__}: {exc}")
            append_jsonl(
                config.ERROR_LOG_PATH,
                {"time": now_iso(), "event": "aoying_event_failed",
                 "error": str(exc), "traceback": traceback.format_exc()},
            )

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps(
            {"service": "aoying-query-bot", "self_id": _self_id,
             "channel": config.TELEGRAM_CHANNEL, "time": now_iso(),
             "stats": _stats},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


def request_stop(signum: int | None = None, frame: Any | None = None) -> None:
    global stop_requested
    stop_requested = True
    log("收到停止信号")


def run() -> int:
    global _self_id
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    _self_id = resolve_self_id()
    if not _self_id:
        log("拿不到机器人 QQ 号，OneBot 可能没起来，先继续启动（收到事件时再判断）")

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    server = ThreadingHTTPServer((config.AOYING_QUERY_HOST, config.AOYING_QUERY_PORT), Handler)
    log(
        f"启动 @查询服务 http://{config.AOYING_QUERY_HOST}:{config.AOYING_QUERY_PORT} "
        f"self_id={_self_id} channel=@{config.TELEGRAM_CHANNEL} "
        f"群白名单={config.AOYING_QUERY_GROUPS or '全部'}"
    )

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while not stop_requested:
            time.sleep(1)
    finally:
        server.shutdown()
        log("已退出")
    return 0


if __name__ == "__main__":
    sys.exit(run())
