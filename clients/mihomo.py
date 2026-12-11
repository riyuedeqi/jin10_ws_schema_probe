"""mihomo（Clash Meta）控制器小工具：查询/切换出口节点。

代理订阅的节点会随机抽风（TLS 直接 EOF、握手超时），
mihomo 自带的健康检查是"探测通过就认为可用"，但探测用的是普通 HTTP，
和真实业务（币安 bapi / Telegram 的 TLS）不一定一致。

所以监控程序在连续失败时主动调这里，把选择器切到下一个节点，
做到"节点挂了自动换，不用人工盯着"。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import config

HEADERS = {"Content-Type": "application/json"}


def _headers() -> dict:
    """控制器若配置了 secret，所有请求都要带 Authorization。"""
    headers = dict(HEADERS)
    if config.MIHOMO_SECRET:
        headers["Authorization"] = f"Bearer {config.MIHOMO_SECRET}"
    return headers


def _req(url: str, method: str = "GET", body: dict | None = None, timeout: float = 6) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=_headers(), method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {}


def proxy_groups() -> dict:
    try:
        return _req(f"{config.MIHOMO_CONTROLLER_URL}/proxies").get("proxies") or {}
    except Exception:
        return {}


def current_node(group: str | None = None) -> str:
    group = group or config.MIHOMO_GROUP
    data = proxy_groups().get(group) or {}
    return str(data.get("now") or "")


def probe_delay(name: str, timeout_ms: int = 3000) -> int:
    """测节点延迟（毫秒），不可用返回 0。"""
    quoted = urllib.parse.quote(name, safe="")
    target = urllib.parse.quote("http://www.gstatic.com/generate_204", safe="")
    try:
        data = _req(
            f"{config.MIHOMO_CONTROLLER_URL}/proxies/{quoted}/delay"
            f"?timeout={timeout_ms}&url={target}",
            timeout=timeout_ms / 1000 + 3,
        )
        return int(data.get("delay") or 0)
    except Exception:
        return 0


def rotate_node(group: str | None = None) -> str:
    """把选择器切到下一个「实测可用」的节点，返回切换后的节点名（失败返回空串）。

    订阅里除了真节点还有「剩余流量 / 套餐到期」这类信息占位项，部分节点也可能
    已经失效；盲切会把代理切死（整机断网），所以候选节点必须先过延迟探测。
    """
    group = group or config.MIHOMO_GROUP
    proxies = proxy_groups()
    info = proxies.get(group) or {}
    nodes = [n for n in (info.get("all") or []) if n in proxies]
    current = info.get("now") or ""
    if not nodes:
        return ""
    try:
        index = nodes.index(current)
    except ValueError:
        index = -1
    for offset in range(1, len(nodes) + 1):
        candidate = nodes[(index + offset) % len(nodes)]
        candidate_info = proxies.get(candidate) or {}
        # 跳过嵌套策略组（只选真实节点）
        if candidate_info.get("type") in ("Selector", "URLTest", "Fallback", "LoadBalance"):
            continue
        if probe_delay(candidate) <= 0:
            continue
        quoted = urllib.parse.quote(group, safe="")
        try:
            _req(
                f"{config.MIHOMO_CONTROLLER_URL}/proxies/{quoted}",
                method="PUT",
                body={"name": candidate},
            )
        except Exception:
            continue
        return candidate
    return ""


def switch_to(name: str, group: str | None = None) -> bool:
    group = group or config.MIHOMO_GROUP
    try:
        quoted = urllib.parse.quote(group, safe="")
        _req(
            f"{config.MIHOMO_CONTROLLER_URL}/proxies/{quoted}",
            method="PUT",
            body={"name": name},
        )
        return True
    except Exception:
        return False
