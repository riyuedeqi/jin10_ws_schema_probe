"""AI 聊天 bot 市场行情上下文构建（OKX）。

从 ai_chat_bot 拆出，纯业务逻辑，不含 HTTP 服务器。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import config
from clients.okx_market import fetch_candles, fetch_ticker

MARKET_SYMBOL_ALIASES = {
    "BTC": ("BTC", "比特币", "bitcoin"),
    "ETH": ("ETH", "以太坊", "ethereum"),
}
MARKET_KEYWORDS = (
    "价格", "现价", "行情", "k线", "K线", "走势", "涨跌",
    "支撑", "压力", "突破", "回调", "做多", "做空", "多空",
)
MARKET_SWAP_KEYWORDS = ("合约", "永续", "swap", "perp", "做多", "做空", "多空", "开多", "开空", "杠杆")


def _fmt_float(value: Any, digits: int = 4) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    text = f"{number:.{digits}f}"
    return text.rstrip("0").rstrip(".")


def _fmt_percent(value: Any) -> str:
    try:
        return f"{float(value) * 100:.2f}%"
    except (TypeError, ValueError):
        return "-"


def _calc_change_percent(last: Any, open_price: Any) -> str:
    try:
        open_number = float(open_price)
        if open_number == 0:
            return "-"
        return _fmt_percent(float(last) / open_number - 1)
    except (TypeError, ValueError):
        return "-"


def _okx_ts_to_iso(ts_ms: Any) -> str:
    try:
        timestamp = int(str(ts_ms)) / 1000
    except (TypeError, ValueError):
        return "-"
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone().isoformat(timespec="minutes")


def _summarize_candles(candles: list[Any], limit: int = 6) -> str:
    rows: list[str] = []
    for row in reversed(candles[:limit]):
        if not isinstance(row, list) or len(row) < 6:
            continue
        rows.append(
            " ".join([
                _okx_ts_to_iso(row[0]),
                f"O={_fmt_float(row[1])}",
                f"H={_fmt_float(row[2])}",
                f"L={_fmt_float(row[3])}",
                f"C={_fmt_float(row[4])}",
                f"Vol={_fmt_float(row[5], 2)}",
            ])
        )
    return "\n".join(rows) or "-"


def detect_market_symbols(question: str) -> list[str]:
    lowered = question.lower()
    return [sym for sym, aliases in MARKET_SYMBOL_ALIASES.items() if any(a.lower() in lowered for a in aliases)]


def should_fetch_market_context(question: str) -> bool:
    if not detect_market_symbols(question):
        return False
    return any(kw in question for kw in MARKET_KEYWORDS)


def _detect_inst_id(symbol: str, question: str) -> str:
    lowered = question.lower()
    if any(kw.lower() in lowered for kw in MARKET_SWAP_KEYWORDS):
        return f"{symbol}-USDT-SWAP"
    return f"{symbol}-USDT"


def _fetch_symbol_context(symbol: str, question: str) -> str:
    inst_id = _detect_inst_id(symbol, question)
    ticker = fetch_ticker(inst_id)
    candles_1h = fetch_candles(inst_id, "1H", "6")
    candles_15m = fetch_candles(inst_id, "15m", "6")
    return "\n".join([
        f"{inst_id} OKX ticker",
        f"time={_okx_ts_to_iso(ticker.get('ts'))}",
        f"last={_fmt_float(ticker.get('last'))} bid={_fmt_float(ticker.get('bidPx'))} ask={_fmt_float(ticker.get('askPx'))}",
        f"24h_high={_fmt_float(ticker.get('high24h'))} 24h_low={_fmt_float(ticker.get('low24h'))}",
        f"24h_open={_fmt_float(ticker.get('open24h'))} 24h_change={_calc_change_percent(ticker.get('last'), ticker.get('open24h'))}",
        f"24h_volume_base={_fmt_float(ticker.get('vol24h'), 2)}",
        "recent_1h_candles:",
        _summarize_candles(candles_1h),
        "recent_15m_candles:",
        _summarize_candles(candles_15m),
    ])


def build_market_context(question: str) -> str:
    if not should_fetch_market_context(question):
        return ""
    sections: list[str] = []
    errors: list[str] = []
    for symbol in detect_market_symbols(question):
        try:
            sections.append(_fetch_symbol_context(symbol, question))
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
    if not sections and errors:
        return "实时行情数据获取失败，回答时必须说明没有拿到实时价格/K线，不要编造。\n" + "\n".join(errors)
    if errors:
        sections.append("partial_fetch_errors:\n" + "\n".join(errors))
    return "实时行情数据来源：OKX public market API。\n" + "\n\n".join(sections)


def build_user_content(question: str, market_context: str) -> str:
    if not market_context:
        return question
    return "\n\n".join([
        "下面是程序刚刚获取的实时行情数据，请优先基于这些数据回答。不要编造未提供的数据。",
        market_context,
        f"用户问题：{question}",
    ])
