"""币安带单员持仓实时监控 -> QQ 群推送。

数据来源（币安前端 bapi，非公开接口，只读）：
    持仓  /bapi/futures/v1/friendly/future/copy-trade/lead-data/positions?portfolioId=
    详情  /bapi/futures/v1/friendly/future/copy-trade/lead-portfolio/detail?portfolioId=

两种工作模式（LEAD_MONITOR_MODE=auto / positions / activity）：

  positions  该带单员开放了"持仓展示"（positionShow=true）
             轮询持仓快照 -> 差分 -> 开仓/平仓/加仓/减仓事件，带币种、方向、开仓价、杠杆。

  activity   该带单员隐藏了仓位（positionShow=false），公开接口拿不到持仓
             改盯"动作指纹"：lastTradeTime、保证金余额、未实现分润。
             能告诉你"他动了"（几秒内），但给不出币种和方向。

  auto   默认。每轮先读详情接口，按 positionShow 自动选上面两种；
         他开关持仓展示时会推送一条提示并自动切换。

注意：
    * 首轮只建立基线，不推送，避免把历史持仓当成新开仓刷屏。
    * 持仓接口返回的是最终快照，轮询间隔内"开了又平"的短单会漏，
      但这类动作会被 lastTradeTime 的变化兜住。
    * 币安对持仓接口限流（code 90801003），内置自适应降速。
"""

from __future__ import annotations

import json
import random
import signal
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from qq_pusher import send_to_qq_group

BAPI_BASE = "https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade"
POSITIONS_URL = f"{BAPI_BASE}/lead-data/positions"
DETAIL_URL = f"{BAPI_BASE}/lead-portfolio/detail"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "clienttype": "web",
    "lang": "zh-CN",
    "Content-Type": "application/json",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Origin": "https://www.binance.com",
    "Referer": "https://www.binance.com/zh-CN/copy-trading",
}

stop_requested = False
_last_alert_at = 0.0
_opener_cache: urllib.request.OpenerDirector | None = None


class RateLimited(Exception):
    """币安限流（code 90801003），需要放慢轮询频率。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def hhmmss() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _opener() -> urllib.request.OpenerDirector:
    global _opener_cache
    if _opener_cache is not None:
        return _opener_cache
    handlers: list[Any] = []
    proxy = config.BINANCE_PROXY_URL
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    _opener_cache = urllib.request.build_opener(*handlers)
    return _opener_cache


def http_json(url: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=HEADERS, method="GET")
    with _opener().open(request, timeout=timeout) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            import gzip

            raw = gzip.decompress(raw)
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(payload, dict):
        raise ValueError("unexpected payload type")
    if payload.get("success") is False:
        code = str(payload.get("code") or "")
        message = str(payload.get("message") or "")
        if code == "90801003":
            raise RateLimited(message or "rate limited")
        raise ValueError(f"bapi error code={code} msg={message}")
    return payload


def fnum(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fmt_price(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def fmt_amount(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.6f}".rstrip("0").rstrip(".")


def fmt_money(value: float) -> str:
    return f"{value:,.2f}"


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        file.flush()


def fetch_trader_name(portfolio_id: str) -> str:
    try:
        payload = http_json(f"{DETAIL_URL}?portfolioId={portfolio_id}", config.LEAD_HTTP_TIMEOUT)
    except Exception:
        return ""
    data = payload.get("data") or {}
    return str(data.get("nickname") or "")


def fetch_positions(portfolio_id: str) -> dict[str, dict[str, Any]]:
    """返回 {key: position}，key = symbol_positionSide，只保留有持仓的条目。"""
    payload = http_json(f"{POSITIONS_URL}?portfolioId={portfolio_id}", config.LEAD_HTTP_TIMEOUT)
    rows = payload.get("data") or []
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        amount = abs(fnum(row.get("positionAmount")))
        if amount <= 0:
            continue
        symbol = str(row.get("symbol") or "").upper()
        side = str(row.get("positionSide") or "BOTH").upper()
        key = f"{symbol}_{side}"
        result[key] = {
            "symbol": symbol,
            "side": side,
            "amount": amount,
            "entry": fnum(row.get("entryPrice")),
            "mark": fnum(row.get("markPrice")),
            "notional": abs(fnum(row.get("notionalValue"))),
            "pnl": fnum(row.get("unrealizedProfit")),
            "leverage": int(fnum(row.get("leverage"), 0)),
            "isolated": bool(row.get("isolated")),
        }
    return result


def side_text(position: dict[str, Any]) -> str:
    side = position["side"]
    if side == "LONG":
        return "多"
    if side == "SHORT":
        return "空"
    return ""


def side_text_closed(position: dict[str, Any]) -> str:
    """平仓时用最后记录的进场方向推断。"""
    return side_text(position)


def margin_text(position: dict[str, Any]) -> str:
    return "逐仓" if position.get("isolated") else "全仓"


def passes_filters(position: dict[str, Any]) -> bool:
    if config.LEAD_SYMBOL_WHITELIST:
        allowed = {s.strip().upper() for s in config.LEAD_SYMBOL_WHITELIST if s.strip()}
        if position["symbol"] not in allowed:
            return False
    if position["notional"] < config.LEAD_MIN_NOTIONAL:
        return False
    return True


def build_open_text(position: dict[str, Any], trader: str) -> str:
    lines = [
        f"【{trader} 开{side_text(position)}仓】",
        f"{position['symbol']}  {side_text(position)}  {position['leverage']}x  {margin_text(position)}",
        f"开仓价 {fmt_price(position['entry'])}",
        f"数量 {fmt_amount(position['amount'])}  |  名义 {fmt_money(position['notional'])} USDT",
        f"时间 {hhmmss()}",
    ]
    return "\n".join(lines)


def build_close_text(closed: dict[str, Any], last: dict[str, Any], trader: str) -> str:
    pnl = last.get("pnl", 0.0)
    notional = last.get("notional", 0.0)
    pct = (pnl / notional * 100) if notional else 0.0
    sign = "+" if pnl >= 0 else ""
    lines = [
        f"【{trader} 平{side_text_closed(closed)}仓】",
        f"{last['symbol']}  {side_text_closed(closed)}  {last.get('leverage', 0)}x  {margin_text(last)}",
        f"开仓价 {fmt_price(last.get('entry', 0.0))}  →  标记 {fmt_price(closed.get('mark', 0.0))}",
        f"结算盈亏 {sign}{fmt_money(pnl)} USDT ({sign}{pct:.2f}%)",
        f"时间 {hhmmss()}",
    ]
    return "\n".join(lines)


def build_adjust_text(action: str, position: dict[str, Any], prev_amount: float, trader: str) -> str:
    lines = [
        f"【{trader} {action}】",
        f"{position['symbol']}  {side_text(position)}  {position['leverage']}x",
        f"数量 {fmt_amount(prev_amount)} → {fmt_amount(position['amount'])}",
        f"开仓价 {fmt_price(position['entry'])}  |  名义 {fmt_money(position['notional'])} USDT",
        f"时间 {hhmmss()}",
    ]
    return "\n".join(lines)


def build_flip_text(prev: dict[str, Any], position: dict[str, Any], trader: str) -> str:
    lines = [
        f"【{trader} 反向开{side_text(position)}仓】",
        f"{position['symbol']}  {side_text(position)}  {position['leverage']}x  {margin_text(position)}",
        f"开仓价 {fmt_price(position['entry'])}",
        f"数量 {fmt_amount(position['amount'])}  |  名义 {fmt_money(position['notional'])} USDT",
        f"时间 {hhmmss()}",
    ]
    return "\n".join(lines)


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


def push(text: str, event: dict[str, Any]) -> None:
    record = {"time": now_iso(), "event": event.get("type"), "text": text}
    try:
        ok = send_to_qq_group(text)
        record["ok"] = ok
    except Exception as exc:
        record["ok"] = False
        record["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[PUSH_FAIL] {record['error']}", flush=True)
    append_jsonl(config.LEAD_EVENT_LOG_PATH, {**record, **{k: v for k, v in event.items() if k != "text"}})


def alert(message: str) -> None:
    global _last_alert_at
    now = time.monotonic()
    if now - _last_alert_at < config.LEAD_ALERT_COOLDOWN:
        return
    _last_alert_at = now
    push(message, {"type": "alert"})


def diff_positions(
    prev: dict[str, dict[str, Any]],
    curr: dict[str, dict[str, Any]],
    trader: str,
) -> list[tuple[str, dict[str, Any]]]:
    """产出 (推送文案, 事件对象) 列表。"""
    if mode == "positions":
        show = True
    elif mode == "activity":
        show = False
    else:
        show = api_show

    events: list[tuple[str, dict[str, Any]]] = []
    threshold = config.LEAD_AMOUNT_CHANGE_RATIO

    for key, position in curr.items():
        old = prev.get(key)
        if old is None:
            events.append((build_open_text(position, trader), {"type": "open", "key": key, **position}))
            continue
        if not passes_filters(position):
            continue
        prev_amount = fnum(old.get("amount"))
        if prev_amount <= 0:
            events.append((build_open_text(position, trader), {"type": "open", "key": key, **position}))
            continue
        change = (position["amount"] - prev_amount) / prev_amount
        if abs(change) >= threshold:
            action = "加仓" if change > 0 else "减仓"
            events.append(
                (
                    build_adjust_text(action, position, prev_amount, trader),
                    {"type": "add" if change > 0 else "reduce", "key": key, "ratio": round(change, 4), **position},
                )
            )

    for key, last in prev.items():
        if key in curr:
            continue
        # 反向开仓：同 symbol 换了 side，属于新开仓，已在 curr 循环里报过
        events.append(
            (
                build_close_text(last, last, trader),
                {"type": "close", "key": key, **last},
            )
        )
    return events


def fetch_detail(portfolio_id: str) -> dict[str, Any]:
    payload = http_json(f"{DETAIL_URL}?portfolioId={portfolio_id}", config.LEAD_HTTP_TIMEOUT)
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def snapshot_activity(detail: dict[str, Any]) -> dict[str, Any]:
    """带单员公开的"动作指纹"：仓位被隐藏时，只能靠这些字段判断他有没有动。"""
    return {
        "position_show": bool(detail.get("positionShow")),
        "status": str(detail.get("status") or ""),
        "last_trade_time": detail.get("lastTradeTime"),
        "margin_balance": fnum(detail.get("marginBalance")),
        "unreal_share": fnum(detail.get("unrealizedProfitShareAmount")),
        "copier_pnl": fnum(detail.get("copierPnl")),
        "aum": fnum(detail.get("aumAmount")),
        "copiers": detail.get("currentCopyCount"),
    }


def ts_text(ms: Any) -> str:
    try:
        value = int(ms)
    except (TypeError, ValueError):
        return "未知"
    if value <= 0:
        return "未知"
    return datetime.fromtimestamp(value / 1000).strftime("%m-%d %H:%M:%S")


def build_activity_text(trader: str, act: dict[str, Any], prev_act: dict[str, Any]) -> str:
    lines = [
        f"【{trader} 有交易动作】",
        f"新成交时间 {ts_text(act.get('last_trade_time'))}",
    ]
    prev_margin = fnum(prev_act.get("margin_balance")) if prev_act else 0.0
    delta = act["margin_balance"] - prev_margin
    if prev_act and abs(delta) >= 1:
        sign = "+" if delta > 0 else ""
        lines.append(
            f"保证金余额 {fmt_money(act['margin_balance'])} USDT ({sign}{fmt_money(delta)})"
        )
    else:
        lines.append(f"保证金余额 {fmt_money(act['margin_balance'])} USDT")
    lines.append(f"当前跟单人数 {act.get('copiers')}")
    if not act.get("position_show"):
        lines.append("⚠️ 该带单员已隐藏仓位，只能报告「他动了」，拿不到币种/方向/价格")
    lines.append(f"检测时间 {hhmmss()}")
    return "\n".join(lines)


def fetch_positions_retry(portfolio_id: str, attempts: int = 2) -> dict[str, dict[str, Any]]:
    """代理节点偶发抽风，失败立刻重试一次，避免把抖动当成接口故障。"""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return fetch_positions(portfolio_id)
        except RateLimited:
            raise
        except Exception as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(1.0)
    assert last is not None
    raise last


def handle_cycle(
    portfolio_id: str, trader: str, state: dict[str, Any], mode: str = "auto"
) -> bool:
    """跑一轮。返回本轮是否按「持仓可见」处理。"""
    detail = fetch_detail(portfolio_id)
    act = snapshot_activity(detail)
    prev_act = state.get("activity") or {}

    reset = bool(state.get("portfolio_id")) and state["portfolio_id"] != portfolio_id
    if reset:
        print(
            f"[RESET] portfolioId 变更 {state['portfolio_id']} -> {portfolio_id}，重建基线",
            flush=True,
        )
    baseline = bool(state.get("initialized")) and not reset
    state["portfolio_id"] = portfolio_id

    api_show = act["position_show"]
    prev_show = state.get("position_show")

    if baseline and prev_show is not None and prev_show != api_show:
        if api_show:
            push(
                f"【{trader} 已开启持仓展示】\n后续推送将包含币种、方向、开仓价、杠杆",
                {"type": "position_show_on"},
            )
        else:
            push(
                f"【{trader} 关闭了持仓展示】\n后续只能报告「他有交易动作」，无法给出币种/方向",
                {"type": "position_show_off"},
            )

    if mode == "positions":
        show = True
    elif mode == "activity":
        show = False
    else:
        show = api_show

    events: list[tuple[str, dict[str, Any]]] = []

    # 动作指纹：两种模式都跑，用来兜住"开了又平"这类快照抓不到的动作
    prev_lt = prev_act.get("last_trade_time")
    curr_lt = act.get("last_trade_time")
    if baseline and prev_lt and curr_lt and curr_lt != prev_lt:
        events.append(
            (
                build_activity_text(trader, act, prev_act),
                {"type": "activity", "last_trade_time": curr_lt, "detail": act},
            )
        )

    prev_positions = state.get("positions") or {}
    if show:
        curr = fetch_positions_retry(portfolio_id)
        if baseline:
            events.extend(diff_positions(prev_positions, curr, trader))
        else:
            print(f"[BASELINE] 持仓可见，positions={len(curr)}（首轮建立基线，不推送）", flush=True)
        state["positions"] = curr
    else:
        # 隐藏模式：不留持仓快照，避免他重新开放展示时把一堆老仓当成新开仓刷屏
        state["positions"] = {}
        if not baseline:
            print("[BASELINE] 该带单员隐藏了持仓（positionShow=false），进入动作监控模式", flush=True)

    # 同一轮里持仓事件已经说清楚了，就不再重复推一条"有交易动作"
    if any(ev.get("type") in ("open", "close", "add", "reduce") for _, ev in events):
        events = [(t, ev) for t, ev in events if ev.get("type") != "activity"]

    for text, event in events:
        push(text, event)

    state["activity"] = act
    state["position_show"] = show
    state["initialized"] = True
    state["updated_at"] = now_iso()
    save_state(state)
    return show


def request_stop(signum: int | None = None, frame: Any | None = None) -> None:
    global stop_requested
    stop_requested = True
    print("[STOP] graceful shutdown requested", flush=True)


def run() -> int:
    global stop_requested
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    portfolio_id = config.LEAD_TRADER_PORTFOLIO_ID
    if not portfolio_id:
        print("[ERROR] LEAD_TRADER_PORTFOLIO_ID 未配置", flush=True)
        return 1

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    state = load_state()
    trader = config.LEAD_TRADER_NAME or state.get("trader_name") or "带单员"
    if config.LEAD_RESOLVE_NAME:
        resolved = fetch_trader_name(portfolio_id)
        if resolved:
            trader = config.LEAD_TRADER_NAME or resolved
    state["trader_name"] = trader
    mode = config.LEAD_MONITOR_MODE if config.LEAD_MONITOR_MODE in ("auto", "positions", "activity") else "auto"
    base_interval = config.LEAD_POLL_INTERVAL
    penalty = 1.0
    show = None

    print(
        f"[START] trader={trader} portfolioId={portfolio_id} mode={mode} "
        f"base_interval={base_interval:.1f}s proxy={config.BINANCE_PROXY_URL or 'direct'}",
        flush=True,
    )

    failures = 0
    rate_limited = 0
    ok_streak = 0
    while not stop_requested:
        cycle_started = time.monotonic()
        try:
            show = handle_cycle(portfolio_id, trader, state, mode)
            if failures >= config.LEAD_ALERT_AFTER_FAILURES:
                push(f"【监控恢复】{trader} 持仓监控已恢复", {"type": "recovered"})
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
            print(
                f"[RATE_LIMIT] {exc} -> 间隔 {old:.1f}s => {base_interval * penalty:.1f}s (第 {rate_limited} 次)",
                flush=True,
            )
            if rate_limited == 1 or rate_limited % 10 == 0:
                alert(
                    f"【监控限流】{trader} 接口触发币安限流，已自动放慢到 {base_interval * penalty:.0f}s 轮询"
                )
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"[WARN] http error status={exc.code} failures={failures}", flush=True)
            if exc.code == 429:
                penalty = min(config.LEAD_MAX_INTERVAL / max(base_interval, 0.1), penalty * 1.8)
                time.sleep(5)
            if failures == config.LEAD_ALERT_AFTER_FAILURES:
                alert(f"【监控异常】{trader} 持仓接口连续 {failures} 次失败（HTTP {exc.code}）")
        except Exception as exc:
            failures += 1
            print(f"[WARN] {type(exc).__name__}: {exc} failures={failures}", flush=True)
            append_jsonl(config.ERROR_LOG_PATH, {"time": now_iso(), "event": "lead_poll_failed",
                                                 "error": str(exc), "traceback": traceback.format_exc()})
            if failures == config.LEAD_ALERT_AFTER_FAILURES:
                alert(f"【监控异常】{trader} 持仓接口连续 {failures} 次失败（{type(exc).__name__}）")

        base_interval = (
            config.LEAD_POLL_INTERVAL if show else config.LEAD_ACTIVITY_INTERVAL
        )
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
