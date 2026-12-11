"""OneBot v11 HTTP 客户端（QQ 推送）。

原 qq_pusher.py 保留命令行入口，这里只留纯客户端逻辑。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

import config


def _build_request(api_url: str, payload: dict[str, Any]) -> urllib.request.Request:
    url = api_url
    headers = {"Content-Type": "application/json"}
    if config.QQ_ACCESS_TOKEN and config.QQ_ACCESS_TOKEN_MODE == "header":
        headers["Authorization"] = f"Bearer {config.QQ_ACCESS_TOKEN}"
    elif config.QQ_ACCESS_TOKEN and config.QQ_ACCESS_TOKEN_MODE == "query":
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode({'access_token': config.QQ_ACCESS_TOKEN})}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return urllib.request.Request(url, data=body, headers=headers, method="POST")


def post_onebot(api_url: str, payload: dict[str, Any]) -> tuple[int, str]:
    request = _build_request(api_url, payload)
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read(2000).decode("utf-8", errors="replace")
        return response.status, body


def summarize_body(body: str) -> str:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body[:500]
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        for key in ("user_id", "self_id", "uin", "qq"):
            if key in data:
                value = str(data[key])
                data[key] = value[:3] + "***" + value[-2:] if len(value) > 5 else "***"
    return json.dumps(payload, ensure_ascii=False)[:500]


def send_to_qq_group(text: str) -> bool:
    if not config.QQ_PUSH_ENABLED:
        print("send=blocked reason=QQ_PUSH_ENABLED_FALSE", flush=True)
        return False
    if not config.QQ_GROUP_ID:
        print("send=blocked reason=QQ_GROUP_ID_EMPTY", flush=True)
        return False
    status, body = post_onebot(
        config.QQ_BOT_API_URL,
        {"group_id": config.QQ_GROUP_ID, "message": text},
    )
    print(f"send_http_status={status}", flush=True)
    print(f"send_response={summarize_body(body)}", flush=True)
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return 200 <= status < 300
    return payload.get("retcode") == 0
