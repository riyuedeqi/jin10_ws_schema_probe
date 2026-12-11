"""币安带单员持仓监控 -> QQ 群推送。

原 binance_lead_tracker.py。
"""
from __future__ import annotations

import json
import random
import sys
import time
import traceback
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from clients.binance_bapi import RateLimited, fetch_detail, fetch_positions
from clients.onebot import send_to_qq_group
from core.lifecycle import install_signal_handlers, stop_requested
from core.logging import append_jsonl, now_iso

_last_alert_at = 0.0


# ---------------------------------------------------------------------------
# 格式化工具
# ---------------------------------------------------------------------------

def _fnum(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _fmt_price(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def _fmt_amount(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _fmt_money(value: float) -> str:
    return f"{value:,.2f}"


def _hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _side_text(position: dict[str, Any]) -> str:
    side = position.get("side", "")
    return "多" if side == "LONG" else ("空" if side == "SHORT" else "")


def _margin_text(position: dict[str, Any]) -> str:
    return "逐仓" if position.get("isolated") else "全仓"


# ---------------------------------------------------------------------------
# 持仓快照处理
# ---------------------------------------------------------------------------

def _parse_positions(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        amount = abs(_fnum(row.get("positionAmount")))
        if amount <= 0:
            continue
        symbol = str(row.get("symbol") or "").upper()
        side = str(row.get("positionSide") or "BOTH").upper()
        key = f"{symbol}_{side}"
        result[key] = {
            "symbol": symbol, "side": side, "amount": amount,
            "entry": _fnum(row.get("entryPrice")),
            "mark": _fnum(row.get("markPrice")),
            "notional": abs(_fnum(row.get("notionalValue"))),
            "pnl": _fnum(row.get("unrealizedProfit")),
            "leverage": int(_fnum(row.get("leverage"), 0)),
            "isolated": bool(row.get("isolated")),
        }
    return result


def _passes_filters(position: dict[str, Any]) -> bool:
    if config.LEAD_SYMBOL_WHITELIST:
        allowed = {s.strip().upper() for s in config.LEAD_SYMBOL_WHITELIST if s.strip()}
        if position["symbol"] not in allowed:
            return False
    return position["notional"] >= config.LEAD_MIN_NOTIONAL


# ---------------------------------------------------------------------------
# 推送文案
# ---------------------------------------------------------------------------

def _build_open_text(position: dict[str, Any], trader: str) -> str:
    return "\n".join([
        f"【{trader} 开{_side_text(position)}仓】",
        f"{position['symbol']}  {_side_text(position)}  {position['leverage']}x  {_margin_text(position)}",
        f"开仓价 {_fmt_price(position['entry'])}",
        f"数量 {_fmt_amount(position['amount'])}  |  名义 {_fmt_money(position['notional'])} USDT",
        f"时间 {_hhmmss()}",
    ])


def _build_close_text(last: dict[str, Any], trader: str) -> str:
    pnl = last.get("pnl", 0.0)
    notional = last.get("notional", 0.0)
    pct = (pnl / notional * 100) if notional else 0.0
    sign = "+" if pnl >= 0 else ""
    return "\n".join([
        f"【{trader} 平{_side_text(last)}仓】",
        f"{last['symbol']}  {_side_text(last)}  {last.get('leverage', 0)}x  {_margin_text(last)}",
        f"开仓价 {_fmt_price(last.get('entry', 0.0))}  →  标记 {_fmt_price(last.get('mark', 0.0))}",
        f"结算盈亏 {sign}{_fmt_money(pnl)} USDT ({sign}{pct:.2f}%)",
        f"时间 {_hhmmss()}",
    ])


def _build_adjust_text(action: str, position: dict[str, Any], prev_amount: float, trader: str) -> str:
    return "\n".join([
        f"【{trader} {action}】",
        f"{position['symbol']}  {_side_text(position)}  {position['leverage']}x",
        f"数量 {_fmt_amount(prev_amount)} → {_fmt_amount(position['amount'])}",
        f"开仓价 {_fmt_price(position['entry'])}  |  名义 {_fmt_money(position['notional'])} USDT",
        f"时间 {_hhmmss()}",
    ])


def _ts_text(ms: Any) -> str:
    try:
        value = int(ms)
    except (TypeError, ValueError):
        return "未知"
    if value <= 0:
        return "未知"
    return datetime.fromtimestamp(value / 1000).strftime("%m-%d %H:%M:%S")


def _build_activity_text(trader: str, act: dict[str, Any], prev_act: dict[str, Any]) -> str:
    lines = [
        f"【{trader} 有交易动作】",
        f"新成交时间 {_ts_text(act.get('last_trade_time'))}",
    ]
    prev_margin = _fnum(prev_act.get("margin_balance")) if prev_act else 0.0
    delta = act["margin_balance"] - prev_margin
    if prev_act and abs(delta) >= 1:
        sign = "+" if delta >= 0 else ""
        lines.append(f"保证金余额 {_fmt_money(act['margin_balance'])} USDT ({sign}{_fmt_money(delta)})")
    else:
        lines.append(f"保证金余额 {_fmt_money(act['margin_balance'])} USDT")
    lines.append(f"当前跟单人数 {act.get('copiers')}")
    if not act.get("position_show"):
        lines.append("⚠️ 该带单员已隐藏仓位，只能报告「他动了」，拿不到币种/方向/价格")
    lines.append(f"检测时间 {_hhmmss()}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 持仓差分
# ---------------------------------------------------------------------------

def _diff_positions(
    prev: dict[str, dict[str, Any]],
    curr: dict[str, dict[str, Any]],
    trader: str,
) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    threshold = config.LEAD_AMOUNT_CHANGE_RATIO
    for key, position in curr.items():
        if not _passes_filters(position):
            continue
        old = prev.get(key)
        if old is None:
            events.append((_build_open_text(position, trader), {"type": "open", "key": key, **position}))
            continue
        prev_amount = _fnum(old.get("amount"))
        if prev_amount <= 0:
            events.append((_build_open_text(position, trader), {"type": "open", "key": key, **position}))
            continue
        change = (position["amount"] - prev_amount) / prev_amount
        if abs(change) >= threshold:
            action = "加仓" if change > 0 else "减仓"
            events.append((
                _build_adjust_text(action, position, prev_amount, trader),
                {"type": "add" if change > 0 else "reduce", "key": key, "ratio": round(change, 4), **position},
            ))
    for key, last in prev.items():
        if key not in curr:
            events.append((_build_close_text(last, trader), {"type": "close", "key": key, **last}))
    return events


# ---------------------------------------------------------------------------
# 状态与推送
# ---------------------------------------------------------------------------

def _snapshot_activity(detail: dict[str, Any]) -> dict[str, Any]:
    return {
        "position_show": bool(detail.get("positionShow")),
        "status": str(detail.get("status") or ""),
        "last_trade_time": detail.get("lastTradeTime"),
        "margin_balance": _fnum(detail.get("marginBalance")),
        "unreal_share": _fnum(detail.get("unrealizedProfitShareAmount")),
        "copier_pnl": _fnum(detail.get("copierPnl")),
        "aum": _fnum(detail.get("aumAmount")),
        "copiers": detail.get("currentCopyCount"),
    }


def load_state() -> dict[str, Any]:
    path = config.LEAD_STATE_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state: dict[str, Any]) -> None:
    path = config.LEAD_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _push(text: str, event: dict[str, Any]) -> None:
    record = {"time": now_iso(), "event": event.get("type"), "text": text}
    try:
        ok = send_to_qq_group(text)
        record["ok"] = ok
    except Exception as exc:
        record["ok"] = False
        record["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[PUSH_FAIL] {record['error']}", flush=True)
    append_jsonl(config.LEAD_EVENT_LOG_PATH, {**record, **{k: v for k, v in event.items() if k != "text"}})


def _alert(message: str) -> None:
    global _last_alert_at
    now = time.monotonic()
    if now - _last_alert_at < config.LEAD_ALERT_COOLDOWN:
        return
    _last_alert_at = now
    _push(message, {"type": "alert"})


def _fetch_positions_retry(portfolio_id: str, attempts: int = 2) -> dict[str, dict[str, Any]]:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            rows = fetch_positions(portfolio_id)
            return _parse_positions(rows)
        except RateLimited:
            raise
        except Exception as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(1.0)
    assert last is not None
    raise last


def handle_cycle(portfolio_id: str, trader: str, state: dict[str, Any], mode: str = "auto") -> bool:
    detail = fetch_detail(portfolio_id)
    act = _snapshot_activity(detail)
    prev_act = state.get("activity") or {}

    reset = bool(state.get("portfolio_id")) and state["portfolio_id"] != portfolio_id
    if reset:
        print(f"[RESET] portfolioId 变更 {state['portfolio_id']} -> {portfolio_id}，重建基线", flush=True)
    baseline = bool(state.get("initialized")) and not reset
    state["portfolio_id"] = portfolio_id

    api_show = act["position_show"]
    prev_show = state.get("position_show")

    if baseline and prev_show is not None and prev_show != api_show:
        if api_show:
            _push(f"【{trader} 已开启持仓展示】\n后续推送将包含币种、方向、开仓价、杠杆", {"type": "position_show_on"})
        else:
            _push(f"【{trader} 关闭了持仓展示】\n后续只能报告「他有交易动作」，无法给出币种/方向", {"type": "position_show_off"})

    show = True if mode == "positions" else (False if mode == "activity" else api_show)
    events: list[tuple[str, dict[str, Any]]] = []

    prev_lt = prev_act.get("last_trade_time")
    curr_lt = act.get("last_trade_time")
    if baseline and prev_lt and curr_lt and curr_lt != prev_lt:
        events.append((_build_activity_text(trader, act, prev_act), {"type": "activity", "last_trade_time": curr_lt, "detail": act}))

    prev_positions = state.get("positions") or {}
    if show:
        curr = _fetch_positions_retry(portfolio_id)
        if baseline:
            events.extend(_diff_positions(prev_positions, curr, trader))
        else:
            print(f"[BASELINE] 持仓可见，positions={len(curr)}（首轮建立基线，不推送）", flush=True)
        state["positions"] = curr
    else:
        state["positions"] = {}
        if not baseline:
            print("[BASELINE] 该带单员隐藏了持仓（positionShow=false），进入动作监控模式", flush=True)

    if any(ev.get("type") in ("open", "close", "add", "reduce") for _, ev in events):
        events = [(t, ev) for t, ev in events if ev.get("type") != "activity"]

    for text, event in events:
        _push(text, event)

    state.update({"activity": act, "position_show": show, "initialized": True, "updated_at": now_iso()})
    save_state(state)
    return show


# ---------------------------------------------------------------------------
# 主循环
# ---------------------------------------------------------------------------

def run() -> int:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    portfolio_id = config.LEAD_TRADER_PORTFOLIO_ID
    if not portfolio_id:
        print("[ERROR] LEAD_TRADER_PORTFOLIO_ID 未配置", flush=True)
        return 1

    install_signal_handlers()

    state = load_state()
    trader = config.LEAD_TRADER_NAME or state.get("trader_name") or "带单员"
    if config.LEAD_RESOLVE_NAME:
        from clients.binance_bapi import fetch_detail as _fd
        detail = _fd(portfolio_id)
        resolved = str(detail.get("nickname") or "")
        if resolved:
            trader = config.LEAD_TRADER_NAME or resolved
    state["trader_name"] = trader
    mode = config.LEAD_MONITOR_MODE if config.LEAD_MONITOR_MODE in ("auto", "positions", "activity") else "auto"
    base_interval = config.LEAD_POLL_INTERVAL
    penalty = 1.0
    show = None

    print(f"[START] trader={trader} portfolioId={portfolio_id} mode={mode} "
          f"base_interval={base_interval:.1f}s proxy={config.BINANCE_PROXY_URL or 'direct'}", flush=True)

    failures = 0
    rate_limited = 0
    ok_streak = 0

    while not stop_requested:
        cycle_started = time.monotonic()
        try:
            show = handle_cycle(portfolio_id, trader, state, mode)
            if failures >= config.LEAD_ALERT_AFTER_FAILURES:
                _push(f"【监控恢复】{trader} 持仓监控已恢复", {"type": "recovered"})
            failures = 0
            ok_streak += 1
            if ok_streak >= 5 and penalty > 1.0:
                penalty = max(1.0, penalty * 0.85)
                ok_streak = 0
                print(f"[TUNE] 稳定，恢复节奏 penalty={penalty:.2f}", flush=True)
        except RateLimited as exc:
            ok_streak = 0
            rate_limited += 1
            old = base_interval * penalty
            penalty = min(config.LEAD_MAX_INTERVAL / max(base_interval, 0.1), penalty * 1.8)
            print(f"[RATE_LIMIT] {exc} -> 间隔 {old:.1f}s => {base_interval * penalty:.1f}s (第 {rate_limited} 次)", flush=True)
            if rate_limited == 1 or rate_limited % 10 == 0:
                _alert(f"【监控限流】{trader} 接口触发币安限流，已自动放慢到 {base_interval * penalty:.0f}s 轮询")
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"[WARN] http error status={exc.code} failures={failures}", flush=True)
            if exc.code == 429:
                penalty = min(config.LEAD_MAX_INTERVAL / max(base_interval, 0.1), penalty * 1.8)
                time.sleep(5)
            if failures == config.LEAD_ALERT_AFTER_FAILURES:
                _alert(f"【监控异常】{trader} 持仓接口连续 {failures} 次失败（HTTP {exc.code}）")
        except Exception as exc:
            failures += 1
            print(f"[WARN] {type(exc).__name__}: {exc} failures={failures}", flush=True)
            append_jsonl(config.ERROR_LOG_PATH, {"time": now_iso(), "event": "lead_poll_failed",
                                                 "error": str(exc), "traceback": traceback.format_exc()})
            if failures == config.LEAD_ALERT_AFTER_FAILURES:
                _alert(f"【监控异常】{trader} 持仓接口连续 {failures} 次失败（{type(exc).__name__}）")

        base_interval = config.LEAD_POLL_INTERVAL if show else config.LEAD_ACTIVITY_INTERVAL
        target = base_interval * penalty
        elapsed = time.monotonic() - cycle_started
        sleep_for = target - elapsed + random.uniform(-0.2, 0.3)
        if sleep_for > 0:
            time.sleep(sleep_for)
        elif elapsed > target * 2.5:
            print(f"[SLOW] cycle elapsed={elapsed:.2f}s target={target:.1f}s", flush=True)

    print("[EXIT] stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
