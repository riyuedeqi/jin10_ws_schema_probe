"""熬鹰实盘消息格式化与持仓对比。

被 telegram_monitor.py（推送）和 aoying_query.py（@查询回复）共用。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import config
from services.telegram_preview import TRADE_ACTION_VERBS, SNAPSHOT_MARKERS, _is_promo


def _clean_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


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


def format_message(msg: dict[str, Any], channel_title: str) -> str:
    """把频道原文压成适合 QQ 显示的短消息。"""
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


def _fmt_num(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    return f"{value:,.6f}".rstrip("0").rstrip(".")


def _to_float(text: str) -> float:
    try:
        return float(text.replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def parse_positions(text: str) -> dict[str, dict[str, Any]]:
    """从帖子文本里抽出当前持仓区块 -> {symbol: {...}}。"""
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
            positions[current]["amount"] = _to_float(amount.group(1))
            entry = re.search(r"【持仓均价】\s*([\d,.]+)", line)
            if entry:
                positions[current]["entry"] = _to_float(entry.group(1))
            continue
        pnl = re.search(r"【浮动收益】\s*([+\-]?[\d,.]+)\s*USDT\s*(（[^）]*）)?", line)
        if pnl:
            positions[current]["pnl"] = (pnl.group(1) + " USDT " + (pnl.group(2) or "")).strip()
    return positions


def diff_positions(
    old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> list[str]:
    """对比两份持仓快照，输出人类可读的变化行。"""
    lines: list[str] = []
    for symbol, info in new.items():
        prev = old.get(symbol)
        if prev is None:
            lines.append(f"🆕 新开 {symbol} {info['side']}  数量 {_fmt_num(info['amount'])}")
            continue
        if prev["side"] != info["side"]:
            lines.append(f"🔄 {symbol} 由{prev['side']}转{info['side']}  数量 {_fmt_num(info['amount'])}")
            continue
        delta = info["amount"] - prev["amount"]
        if abs(delta) < max(1e-9, abs(prev["amount"]) * 0.005):
            continue
        action = "加仓" if delta > 0 else "减仓"
        lines.append(
            f"{'➕' if delta > 0 else '➖'} {symbol} {action}  "
            f"{_fmt_num(prev['amount'])} → {_fmt_num(info['amount'])}"
        )
    for symbol, prev in old.items():
        if symbol not in new:
            lines.append(f"❌ 已平 {symbol} {prev['side']}（原数量 {_fmt_num(prev['amount'])}）")
    return lines


def post_time_short(msg: dict[str, Any]) -> str:
    raw = msg.get("time") or ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone()
        return dt.strftime("%m-%d %H:%M")
    except (ValueError, AttributeError):
        return ""
