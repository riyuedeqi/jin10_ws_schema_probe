"""Telegram 频道监控 -> QQ 群推送。

熬鹰把实盘动作同步发布在自己的 Telegram 频道（公开频道，带网页预览），
每条消息就是一个交易动作：开仓 / 加仓 / 减仓 / 平仓，含币种、方向、均价、
仓位变化和当前持仓快照。

这里用 Telegram 的公开预览页 https://t.me/s/<channel> 抓取，不需要登录、
不需要 bot token、不需要 MTProto。因为服务器在国内直连 t.me 是被墙的，
必须走 mihomo 代理（默认 http://127.0.0.1:7890）。

工作方式：
    轮询预览页 -> 解析出消息列表 -> 与上次记录的最大消息号比较
    -> 新消息格式化 -> qq_pusher 推送到群 -> 状态落盘。

注意：
    * 首轮只建基线，不推送历史消息。
    * 预览页只保留最近 ~20 条，停机太久会漏消息，但不会推错。
    * 轮询间隔别低于 5s，Telegram 会限流甚至给你验证页。
"""

from __future__ import annotations

import html
import json
import random
import re
import signal
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import config
import mihomo_control
from qq_pusher import send_to_qq_group

PREVIEW_URL = "https://t.me/s/{channel}"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip",
}

stop_requested = False
_last_alert_at = 0.0


class HtmlFetchError(Exception):
    pass


class _ChannelParser(HTMLParser):
    """把 t.me 预览页解析成 [{key, time, text}]。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.messages: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        self._in_text = False
        self._depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_d = {k: (v or "") for k, v in attrs}
        cls = attrs_d.get("class", "")

        if "tgme_widget_message_wrap" in cls:
            self._current = None
        if "tgme_widget_message" in cls.split() and "data-post" in attrs_d:
            post = attrs_d["data-post"]
            self._current = {"key": post.split("/")[-1], "time": "", "text": ""}
            self.messages.append(self._current)

        if self._current is not None and tag == "time" and attrs_d.get("datetime"):
            self._current["time"] = attrs_d["datetime"]

        if self._current is not None and "tgme_widget_message_text" in cls:
            self._in_text = True
            self._depth = 1
            self._buf = []
        elif self._in_text:
            self._depth += 1
            if tag in ("br", "p", "div"):
                self._buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self._in_text:
            return
        self._depth -= 1
        if self._depth <= 0:
            self._in_text = False
            if self._current is not None:
                self._current["text"] = "".join(self._buf).strip()

    def handle_data(self, data: str) -> None:
        if self._in_text:
            self._buf.append(data)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _opener() -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    proxy = config.TELEGRAM_PROXY_URL
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        file.flush()


def fetch_channel_html(channel: str) -> str:
    url = PREVIEW_URL.format(channel=channel)
    request = urllib.request.Request(url, headers=HEADERS, method="GET")
    try:
        with _opener().open(request, timeout=config.TELEGRAM_HTTP_TIMEOUT) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                import gzip

                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as exc:
        raise HtmlFetchError(f"HTTP {exc.code}") from exc
    except Exception as exc:
        raise HtmlFetchError(f"{type(exc).__name__}: {exc}") from exc
    text = raw.decode("utf-8", errors="replace")
    if "tgme_widget_message" not in text:
        raise HtmlFetchError("预览页没有消息节点（频道可能关闭了网页预览或被限流）")
    return text


def parse_messages(page_html: str) -> list[dict[str, Any]]:
    parser = _ChannelParser()
    parser.feed(page_html)
    out: list[dict[str, Any]] = []
    for msg in parser.messages:
        key = str(msg.get("key") or "")
        text = html.unescape(str(msg.get("text") or "")).strip()
        if not key.isdigit() or not text:
            continue
        out.append({"key": key, "time": msg.get("time") or "", "text": text})
    out.sort(key=lambda m: int(m["key"]))
    return out


def _clean_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


PROMO_PATTERNS = (
    "欧易",
    "币安绑定",
    "手续费",
    "8折",
    "8 折",
    "返现",
    "返佣",
    "订阅",
    "大神",
    "开单通知群",
    "点击",
    "邀请码",
    "注册",
    "开户",
    "福利",
    "白嫖",
    "撸毛",
    "补绑",
    "内部群",
    "拉你进",
    "返利",
)

TRADE_ACTION_VERBS = (
    "开仓",
    "平仓",
    "加仓",
    "减仓",
    "建仓",
    "增仓",
    "加空",
    "加多",
    "止盈",
    "止损",
    "转仓",
    "持仓增加",
    "持仓减少",
)

SNAPSHOT_MARKERS = ("持仓快照", "全部持仓")


def _is_promo(line: str) -> bool:
    """频道正文末尾固定挂着引流广告，不能当成动作，也不能进正文。"""
    return any(term in line for term in PROMO_PATTERNS)


def is_promo_only(text: str) -> bool:
    """整条只有引流话术、没有持仓或交易信息的帖子，不推送。"""
    lines = [line for line in _clean_lines(text) if not _is_promo(line)]
    lines = [line for line in lines if not re.match(r"^【[^】]*】$", line)]
    if not lines:
        return True
    has_trade = any(verb in line for line in lines for verb in TRADE_ACTION_VERBS)
    has_snapshot = any(marker in line for line in lines for marker in SNAPSHOT_MARKERS)
    has_detail = any(line.startswith("【") for line in lines)
    return not (has_trade or has_snapshot or has_detail)


def _pick_action(lines: list[str]) -> str:
    """优先用交易动词定位动作行；纯持仓帖没有动作行，就标成持仓快照。"""
    for verb in TRADE_ACTION_VERBS:
        for line in lines:
            if verb in line and not _is_promo(line):
                return line
    if any(marker in line for line in lines for marker in SNAPSHOT_MARKERS):
        return "📋 持仓快照"
    for line in lines:
        if line.startswith(("📈", "📉", "🔻", "🔺", "✅", "⚠️", "💰", "🟢", "🔴")):
            return line
    return lines[1] if len(lines) > 1 else lines[0]


def format_message(msg: dict[str, Any], channel_title: str) -> str:
    """把频道原文压成适合 QQ 显示的短消息，保留关键数字。"""
    lines = [line for line in _clean_lines(msg["text"]) if not _is_promo(line)]
    if not lines:
        return msg["text"][:500]

    action = _pick_action(lines)

    detail: list[str] = []
    positions: list[str] = []
    in_positions = False
    symbol = ""

    for line in lines:
        if line.startswith("当前持仓") or any(marker in line for marker in SNAPSHOT_MARKERS):
            in_positions = True
            continue

        if not in_positions:
            # 正文里自带的栏目名（如【熬鹰币安实盘】）不再重复展示
            if re.match(r"^【[^】]*(实盘|监控)[^】]*】$", line):
                continue
            if line.startswith("【") or "北京时间" in line:
                detail.append(line)
            continue

        # 持仓段：先记住币种行，再把量价、浮盈挂上去
        if re.match(r"^[A-Z0-9]{2,}\s*(永续)?\s*·", line) and "【" not in line:
            symbol = line
            continue
        if "【持仓量】" in line:
            amount = re.sub(r"^【持仓量】\s*", "", line)
            positions.append(f"{symbol + '  ' if symbol else ''}{amount}")
            symbol = ""
            continue
        if "【浮动收益】" in line and positions:
            pnl = re.search(r"【浮动收益】\s*([+\-0-9,.]+\s*USDT[^【]*)", line)
            if pnl:
                positions[-1] = f"{positions[-1]}  浮盈 {pnl.group(1).strip()}"
            if len(positions) >= 8:
                break

    head = f"【{config.TELEGRAM_DISPLAY_NAME}】{action}" if action else f"【{config.TELEGRAM_DISPLAY_NAME}】"
    text = head
    if detail:
        text += "\n" + "\n".join(detail[:8])
    if positions:
        count = re.search(r"当前持仓\s*·\s*(\d+)\s*个", msg["text"]) or re.search(
            r"【持仓数量】\s*·?\s*(\d+)", msg["text"]
        )
        total = count.group(1) if count else str(len(positions))
        text += f"\n—— 当前持仓 {total} 个 ——\n" + "\n".join(positions)

    if len(text) > 900:
        text = text[:900].rstrip() + "\n…(已截断)"
    return text


def _post_age_seconds(post_time: str) -> float | None:
    """频道消息发布时间距现在多少秒；解析不出来就返回 None（不做过期判断）。"""
    if not post_time:
        return None
    try:
        dt = datetime.fromisoformat(post_time.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()


def load_state() -> dict[str, Any]:
    path = config.TELEGRAM_STATE_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state: dict[str, Any]) -> None:
    path = config.TELEGRAM_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def push(text: str, event: dict[str, Any]) -> bool:
    record = {"time": now_iso(), "event": event.get("type"), "text": text}
    ok = False
    try:
        ok = send_to_qq_group(text)
        record["ok"] = ok
    except Exception as exc:
        record["ok"] = False
        record["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[PUSH_FAIL] {record['error']}", flush=True)
    append_jsonl(config.TELEGRAM_EVENT_LOG_PATH, {**record, **{k: v for k, v in event.items() if k != "text"}})
    return ok


def alert(message: str) -> None:
    global _last_alert_at
    now = time.monotonic()
    if now - _last_alert_at < config.TELEGRAM_ALERT_COOLDOWN:
        return
    _last_alert_at = now
    push(message, {"type": "alert"})


def channel_title(page_html: str) -> str:
    match = re.search(r"<title>([^<]*)</title>", page_html)
    if not match:
        return config.TELEGRAM_CHANNEL
    title = html.unescape(match.group(1))
    title = title.replace(" – Telegram", "").replace(" - Telegram", "").strip()
    return title or config.TELEGRAM_CHANNEL


def request_stop(signum: int | None = None, frame: Any | None = None) -> None:
    global stop_requested
    stop_requested = True
    print("[STOP] graceful shutdown requested", flush=True)


def run() -> int:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    channel = config.TELEGRAM_CHANNEL.strip().lstrip("@")
    if not channel:
        print("[ERROR] TELEGRAM_CHANNEL 未配置", flush=True)
        return 1

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    state = load_state()
    last_key = int(state.get("last_key") or 0)
    title = state.get("channel_title") or channel
    channel_changed = bool(state.get("channel")) and state["channel"] != channel
    if channel_changed:
        print(f"[RESET] 频道变更 {state['channel']} -> {channel}，重建基线", flush=True)
        last_key = 0
    state["channel"] = channel

    print(
        f"[START] channel=@{channel} last_key={last_key} "
        f"interval={config.TELEGRAM_POLL_INTERVAL}s proxy={config.TELEGRAM_PROXY_URL or 'direct'}",
        flush=True,
    )

    if config.QQ_PUSH_ENABLED and not config.QQ_GROUP_ID:
        print(
            "[WARN] QQ_GROUP_ID 未配置：能抓到消息但发不出去，"
            "配置好群号后会自动补推最近 30 分钟内的消息",
            flush=True,
        )

    failures = 0
    retry_notified: set[str] = set()
    while not stop_requested:
        cycle_started = time.monotonic()
        try:
            page_html = fetch_channel_html(channel)
            title = channel_title(page_html) or title
            messages = parse_messages(page_html)
            if not messages:
                raise HtmlFetchError("解析到 0 条消息")

            if last_key == 0:
                newest = int(messages[-1]["key"])
                last_key = newest
                print(
                    f"[BASELINE] channel={title} 历史消息 {len(messages)} 条，最新 #{newest}（不推送）",
                    flush=True,
                )
                state["channel_title"] = title
                state["last_key"] = last_key
                state["updated_at"] = now_iso()
                save_state(state)
            else:
                fresh = [m for m in messages if int(m["key"]) > last_key]
                for msg in fresh:
                    age = _post_age_seconds(msg.get("time"))
                    if age is not None and age > config.TELEGRAM_MAX_BACKLOG:
                        print(
                            f"[SKIP] post=#{msg['key']} 已过期 {age / 60:.0f} 分钟(>"
                            f"{config.TELEGRAM_MAX_BACKLOG / 60:.0f} 分钟)，不补推",
                            flush=True,
                        )
                        last_key = max(last_key, int(msg["key"]))
                        state["last_key"] = last_key
                        save_state(state)
                        continue

                    if is_promo_only(msg["text"]):
                        print(f"[SKIP] post=#{msg['key']} 纯引流广告，不推送", flush=True)
                        last_key = max(last_key, int(msg["key"]))
                        state["last_key"] = last_key
                        save_state(state)
                        continue

                    text = format_message(msg, title)
                    ok = push(
                        text,
                        {
                            "type": "trade",
                            "channel": channel,
                            "post_id": msg["key"],
                            "post_time": msg["time"],
                            "raw": msg["text"],
                        },
                    )
                    summary = text.splitlines()[0][:44] if text.splitlines() else "-"
                    print(f"[PUSH] post=#{msg['key']} ok={ok} {summary}", flush=True)
                    # 推送失败不推进游标，下一轮重试，避免 QQ 掉线时静默丢单
                    if not ok:
                        if msg["key"] not in retry_notified:
                            retry_notified.add(msg["key"])
                            print(
                                f"[RETRY] post=#{msg['key']} 推送失败，保留游标等待重试"
                                f"（QQ_GROUP_ID={config.QQ_GROUP_ID or '未配置'}）",
                                flush=True,
                            )
                        break
                    last_key = max(last_key, int(msg["key"]))
                    state["last_key"] = last_key
                    state["channel_title"] = title
                    state["updated_at"] = now_iso()
                    save_state(state)
                else:
                    state["channel_title"] = title
                    state["updated_at"] = now_iso()
                    save_state(state)

            if failures >= config.TELEGRAM_ALERT_AFTER_FAILURES:
                push(f"【频道监控恢复】{title} 抓取已恢复正常", {"type": "recovered"})
            failures = 0
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"[WARN] http {exc.code} failures={failures}", flush=True)
            if exc.code == 429:
                time.sleep(30)
            if failures == config.TELEGRAM_ALERT_AFTER_FAILURES:
                alert(f"【频道监控异常】{title} 连续 {failures} 次抓取失败（HTTP {exc.code}）")
        except Exception as exc:
            failures += 1
            print(f"[WARN] {type(exc).__name__}: {exc} failures={failures}", flush=True)
            append_jsonl(
                config.ERROR_LOG_PATH,
                {"time": now_iso(), "event": "telegram_poll_failed",
                 "error": str(exc), "traceback": traceback.format_exc()},
            )
            # 连续失败大概率是代理节点抽风，主动换一个再试
            if failures % max(1, config.MIHOMO_ROTATE_AFTER) == 0:
                old = mihomo_control.current_node()
                new = mihomo_control.rotate_node()
                if new:
                    print(f"[NODE] 切换节点 {old or '?'} -> {new}（已连续失败 {failures} 次）", flush=True)
            if failures == config.TELEGRAM_ALERT_AFTER_FAILURES:
                alert(f"【频道监控异常】{title} 连续 {failures} 次抓取失败（{type(exc).__name__}）")

        elapsed = time.monotonic() - cycle_started
        sleep_for = config.TELEGRAM_POLL_INTERVAL - elapsed + random.uniform(-0.5, 0.8)
        if sleep_for > 0:
            time.sleep(sleep_for)
        elif elapsed > config.TELEGRAM_POLL_INTERVAL * 2.5:
            print(f"[SLOW] cycle elapsed={elapsed:.2f}s", flush=True)

    print("[EXIT] stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
