"""金十快讯 REST 轮询版采集器。

官方快讯 WebSocket（wss-flash-2）走的是私有二进制协议，需要官方客户端
签名/token 才能解出 JSON；而网页版 `flash_newest.js` 返回的条目结构与
过滤器所需的字段（id/time/type/data.content/important/channel）完全一致。

因此这里用 REST 轮询作为数据源，后续过滤 / 去重 / 推送逻辑全部复用
probe.py 里的 handle_message()，两条链路行为保持完全一致。

用法：
    ./.venv/bin/python probe_rest.py
"""

from __future__ import annotations

import json
import signal
import sys
import time
import urllib.request
from typing import Any

import config
from probe import ensure_dirs, handle_message, log_error, now_iso, write_raw

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

stop_requested = False


# ---------------------------------------------------------------- 拉取与解析

def fetch_flash_list() -> list[dict[str, Any]]:
    request = urllib.request.Request(
        config.JIN10_REST_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://www.jin10.com/",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(request, timeout=config.JIN10_REST_TIMEOUT) as response:
        body = response.read().decode("utf-8", errors="replace")
    return parse_flash_list(body)


def parse_flash_list(body: str) -> list[dict[str, Any]]:
    """解析 `var newest = [...];` 形式的响应，也兼容裸 JSON 数组。"""
    text = body.strip()
    start = text.find("[")
    if start < 0:
        raise ValueError("flash list payload has no JSON array")
    decoder = json.JSONDecoder()
    items, _ = decoder.raw_decode(text[start:])
    if not isinstance(items, list):
        raise ValueError("flash list payload is not a list")
    return [item for item in items if isinstance(item, dict)]


# ---------------------------------------------------------------- 已读游标

def load_seen_ids() -> set[str]:
    path = config.JIN10_SEEN_IDS_PATH
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def mark_seen(news_ids: list[str]) -> None:
    ids = [news_id for news_id in news_ids if news_id]
    if not ids:
        return
    config.JIN10_SEEN_IDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with config.JIN10_SEEN_IDS_PATH.open("a", encoding="utf-8") as file:
        for news_id in ids:
            file.write(news_id + "\n")
        file.flush()


def item_id(item: dict[str, Any]) -> str:
    value = item.get("id")
    return str(value or "")


# ---------------------------------------------------------------- 主循环

def baseline(items: list[dict[str, Any]]) -> set[str]:
    """首次启动只建基线，不把当前列表里的历史快讯全部推一遍。"""
    ids = [item_id(item) for item in items]
    mark_seen(ids)
    return {news_id for news_id in ids if news_id}


MAX_PUSH_RETRIES = 5


def poll_once(seen: set[str], failures: dict[str, int]) -> int:
    items = fetch_flash_list()
    fresh = [item for item in items if item_id(item) not in seen]
    if not fresh:
        return 0

    # 接口按时间倒序返回，推送时按时间正序，保证群里顺序自然。
    fresh.reverse()
    receive_time = now_iso()
    pushed = 0
    for item in fresh:
        news_id = item_id(item)
        if not news_id:
            continue
        write_raw(receive_time, json.dumps(item, ensure_ascii=False))
        status = handle_message(receive_time, item)
        if status == "failed":
            # 推送失败不推进游标，下一轮重试；重试到上限后放弃，避免无限刷日志。
            attempt = failures.get(news_id, 0) + 1
            failures[news_id] = attempt
            if attempt < MAX_PUSH_RETRIES:
                continue
            print(f"[DROP] id={news_id} 连续 {attempt} 次推送失败，放弃", flush=True)
        seen.add(news_id)
        failures.pop(news_id, None)
        mark_seen([news_id])
        if status == "pushed":
            pushed += 1
    return pushed


def request_stop(signum: int | None = None, frame: Any | None = None) -> None:
    global stop_requested
    stop_requested = True
    print("[STOP] graceful shutdown requested", flush=True)


def run() -> int:
    ensure_dirs()
    if not config.JIN10_REST_URL:
        print("[ERROR] JIN10_REST_URL is missing", flush=True)
        return 1
    if config.QQ_PUSH_ENABLED and not config.QQ_GROUP_ID:
        print("[ERROR] QQ_GROUP_ID is missing in .env", flush=True)
        return 1

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    seen = load_seen_ids()
    first_round = not seen
    print(
        f"[START] source=rest url={config.JIN10_REST_URL} interval={config.JIN10_REST_POLL_INTERVAL}s "
        f"seen={len(seen)} baseline={first_round}",
        flush=True,
    )

    failures = 0
    polls = 0
    push_failures: dict[str, int] = {}
    while not stop_requested:
        try:
            if first_round:
                items = fetch_flash_list()
                seen = baseline(items)
                first_round = False
                print(f"[BASELINE] recorded={len(seen)} (不推送历史快讯)", flush=True)
            else:
                pushed = poll_once(seen, push_failures)
                polls += 1
                if pushed:
                    print(f"[POLL] new={pushed} total_seen={len(seen)}", flush=True)
                elif polls % 12 == 0:
                    print(f"[HEARTBEAT] polls={polls} seen={len(seen)} ok", flush=True)
            failures = 0
        except Exception as exc:
            failures += 1
            log_error("rest_poll_failed", exc, failures=failures)
            print(f"[ERROR] poll failed ({failures}): {type(exc).__name__}: {exc}", flush=True)
            if failures >= 30:
                print("[FATAL] 连续 30 次拉取失败，退出交由 systemd 重启", flush=True)
                return 1

        slept = 0.0
        while not stop_requested and slept < config.JIN10_REST_POLL_INTERVAL:
            time.sleep(0.5)
            slept += 0.5

    print("[EXIT] stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
