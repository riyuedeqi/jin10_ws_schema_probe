"""Telegram 频道监控 -> QQ 群推送（熬鹰实盘）。

原 telegram_channel_monitor.py，循环部分。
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
import clients.mihomo as mihomo_control
from clients.onebot import send_to_qq_group
from core.lifecycle import install_signal_handlers, stop_requested
from core.logging import append_jsonl, now_iso
from services.telegram_preview import (
    HtmlFetchError,
    channel_title,
    fetch_channel_html,
    is_promo_only,
    parse_messages,
)
from services.aoying_format import format_message

_last_alert_at = 0.0


def _post_age_seconds(post_time: str) -> float | None:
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


def run() -> int:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    channel = config.TELEGRAM_CHANNEL.strip().lstrip("@")
    if not channel:
        print("[ERROR] TELEGRAM_CHANNEL 未配置", flush=True)
        return 1

    install_signal_handlers()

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
        print("[WARN] QQ_GROUP_ID 未配置：能抓到消息但发不出去", flush=True)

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
                print(f"[BASELINE] channel={title} 历史消息 {len(messages)} 条，最新 #{newest}（不推送）", flush=True)
                state.update({"channel_title": title, "last_key": last_key, "updated_at": now_iso()})
                save_state(state)
            else:
                fresh = [m for m in messages if int(m["key"]) > last_key]
                for msg in fresh:
                    age = _post_age_seconds(msg.get("time"))
                    if age is not None and age > config.TELEGRAM_MAX_BACKLOG:
                        print(f"[SKIP] post=#{msg['key']} 已过期 {age / 60:.0f} 分钟，不补推", flush=True)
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
                    ok = push(text, {
                        "type": "trade", "channel": channel,
                        "post_id": msg["key"], "post_time": msg["time"], "raw": msg["text"],
                    })
                    summary = text.splitlines()[0][:44] if text.splitlines() else "-"
                    print(f"[PUSH] post=#{msg['key']} ok={ok} {summary}", flush=True)
                    if not ok:
                        if msg["key"] not in retry_notified:
                            retry_notified.add(msg["key"])
                            print(f"[RETRY] post=#{msg['key']} 推送失败，保留游标等待重试", flush=True)
                        break
                    last_key = max(last_key, int(msg["key"]))
                    state.update({"last_key": last_key, "channel_title": title, "updated_at": now_iso()})
                    save_state(state)
                else:
                    state.update({"channel_title": title, "updated_at": now_iso()})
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
            append_jsonl(config.ERROR_LOG_PATH, {
                "time": now_iso(), "event": "telegram_poll_failed",
                "error": str(exc), "traceback": traceback.format_exc(),
            })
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
