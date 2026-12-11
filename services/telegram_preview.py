"""Telegram 频道预览页抓取、解析与消息格式化。"""
from __future__ import annotations

import gzip
import html
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from typing import Any

import config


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

PROMO_PATTERNS = (
    "欧易", "币安绑定", "手续费", "8折", "8 折", "返现", "返佣", "订阅",
    "大神", "开单通知群", "点击", "邀请码", "注册", "开户", "福利",
    "白嫖", "撸毛", "补绑", "内部群", "拉你进", "返利",
)
TRADE_ACTION_VERBS = (
    "开仓", "平仓", "加仓", "减仓", "建仓", "增仓", "加空", "加多",
    "止盈", "止损", "转仓", "持仓增加", "持仓减少",
)
SNAPSHOT_MARKERS = ("持仓快照", "全部持仓")


class HtmlFetchError(Exception):
    pass


class _ChannelParser(HTMLParser):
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


def _opener() -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    proxy = config.TELEGRAM_PROXY_URL
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def fetch_channel_html(channel: str) -> str:
    url = PREVIEW_URL.format(channel=channel)
    request = urllib.request.Request(url, headers=HEADERS, method="GET")
    try:
        with _opener().open(request, timeout=config.TELEGRAM_HTTP_TIMEOUT) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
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


def channel_title(page_html: str) -> str:
    match = re.search(r"<title>([^<]*)</title>", page_html)
    if not match:
        return config.TELEGRAM_CHANNEL
    title = html.unescape(match.group(1))
    title = title.replace(" – Telegram", "").replace(" - Telegram", "").strip()
    return title or config.TELEGRAM_CHANNEL


def _is_promo(line: str) -> bool:
    return any(term in line for term in PROMO_PATTERNS)


def is_promo_only(text: str) -> bool:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not _is_promo(ln)]
    lines = [ln for ln in lines if not re.match(r"^【[^】]*】$", ln)]
    if not lines:
        return True
    has_trade = any(verb in ln for ln in lines for verb in TRADE_ACTION_VERBS)
    has_snapshot = any(marker in ln for ln in lines for marker in SNAPSHOT_MARKERS)
    has_detail = any(ln.startswith("【") for ln in lines)
    return not (has_trade or has_snapshot or has_detail)


def _pick_action(lines: list[str]) -> str:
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


def format_message(msg: dict[str, Any], channel_title_str: str) -> str:
    """把频道原文压成适合 QQ 显示的短消息。"""
    lines = [line for line in [ln.strip() for ln in msg["text"].splitlines() if ln.strip()] if not _is_promo(line)]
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
            if re.match(r"^【[^】]*(实盘|监控)[^】]*】$", line):
                continue
            if line.startswith("【") or "北京时间" in line:
                detail.append(line)
            continue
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

    display_name = config.TELEGRAM_DISPLAY_NAME
    head = f"【{display_name}】{action}" if action else f"【{display_name}】"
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
