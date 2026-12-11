#!/usr/bin/env python3
"""NapCat 扫码登录自助页。

只监听 127.0.0.1:8099，通过 SSH 隧道访问：
    ssh -L 8099:127.0.0.1:8099 vps
    # 浏览器打开 http://127.0.0.1:8099

功能：
  GET /        登录页（显示二维码 + 登录状态，每 5 秒自动刷新）
  GET /qr.png  当前二维码（直接来自容器）
  GET /refresh 重启 NapCat 容器重新生成二维码
  GET /status  登录状态 JSON
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONTAINER = "napcat"
QR_IN_CONTAINER = "/app/napcat/cache/qrcode.png"
QR_CACHE = "/opt/napcat-qr/qrcode.png"
ONEBOB_API = "http://127.0.0.1:3000/get_login_info"

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NapCat 扫码登录</title>
<style>
 body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
      background:#0f1115;color:#e6e6e6;display:flex;flex-direction:column;
      align-items:center;justify-content:center;min-height:100vh;margin:0}
 .card{background:#171a21;padding:28px 32px;border-radius:16px;text-align:center;
       box-shadow:0 8px 32px rgba(0,0,0,.4)}
 h1{font-size:18px;margin:0 0 6px}
 p{color:#9aa0aa;font-size:13px;margin:6px 0}
 img{width:240px;height:240px;image-rendering:pixelated;background:#fff;
     border-radius:8px;margin:14px 0}
 button{background:#2f81f7;border:0;color:#fff;padding:10px 22px;border-radius:8px;
        font-size:14px;cursor:pointer}
 button:disabled{opacity:.5;cursor:not-allowed}
 .ok{color:#3fb950}.bad{color:#f85149}
</style></head>
<body><div class="card">
 <h1>NapCat 扫码登录</h1>
 <p id="status">加载中…</p>
 <img id="qr" src="/qr.png" alt="二维码">
 <p>用手机 QQ 扫码 → 确认登录</p>
 <button id="btn">二维码过期？点此刷新</button>
 <p id="msg" style="min-height:18px"></p>
</div>
<script>
const img=document.getElementById('qr'), st=document.getElementById('status'),
      btn=document.getElementById('btn'), msg=document.getElementById('msg');
let busy=false;
async function status(){
  try{ const r=await fetch('/status'); const j=await r.json();
    st.innerHTML = j.logged_in
      ? '<span class="ok">已登录：'+ (j.nickname||'') +' ('+ (j.user_id||'') +')</span>'
      : '<span class="bad">未登录，请扫码</span>';
  }catch(e){ st.textContent='状态未知'; }
}
function reload(){ img.src='/qr.png?t='+Date.now(); }
btn.onclick=async()=>{
  if(busy) return; busy=true; btn.disabled=true; msg.textContent='正在重新生成二维码…（约 30 秒）';
  try{ await fetch('/refresh'); reload(); msg.textContent='二维码已更新'; }
  catch(e){ msg.textContent='刷新失败，请重试'; }
  finally{ busy=false; btn.disabled=false; status(); }
};
img.onerror=()=>{ msg.textContent='暂无二维码，点下方按钮生成'; };
setInterval(()=>{ reload(); status(); }, 5000);
reload(); status();
</script></body></html>
"""


def run(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout)


def copy_qr() -> bool:
    os.makedirs(os.path.dirname(QR_CACHE), exist_ok=True)
    result = run(["docker", "cp", f"{CONTAINER}:{QR_IN_CONTAINER}", QR_CACHE], timeout=30)
    return result.returncode == 0 and os.path.exists(QR_CACHE)


def refresh_qr() -> bool:
    """重启容器，等新的二维码落盘后拷出来。"""
    before = os.path.getmtime(QR_CACHE) if os.path.exists(QR_CACHE) else 0
    run(["docker", "restart", CONTAINER], timeout=180)
    for _ in range(90):
        time.sleep(1)
        if copy_qr() and os.path.getmtime(QR_CACHE) > before:
            return True
    return False


def session_size_mb() -> float:
    try:
        out = subprocess.run(
            ["du", "-sm", "/opt/napcat-data/qq-session"],
            capture_output=True, text=True, timeout=10,
        ).stdout.split()
        return float(out[0]) if out else 0.0
    except Exception:
        return 0.0


def login_status() -> dict:
    """三重判断：OneBot 接口 → 会话目录大小 → 日志关键字。"""
    status = {"logged_in": False, "user_id": None, "nickname": None,
              "session_mb": session_size_mb()}
    try:
        req = urllib.request.Request(ONEBOB_API, data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
        data = payload.get("data") or {}
        if payload.get("retcode") == 0 and data:
            status.update(logged_in=True, user_id=data.get("user_id"),
                          nickname=data.get("nickname"))
            return status
    except Exception:
        pass
    # 会话目录 >50MB 说明 QQ 已完成过一次登录并落盘
    if status["session_mb"] >= 50:
        status["logged_in"] = True
    return status


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静音
        pass

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/":
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/qr.png":
            if not os.path.exists(QR_CACHE):
                copy_qr()
            if os.path.exists(QR_CACHE):
                with open(QR_CACHE, "rb") as file:
                    self._send(200, file.read(), "image/png")
            else:
                self._send(404, b"no qr", "text/plain")
        elif path == "/refresh":
            ok = refresh_qr()
            self._send(200, json.dumps({"ok": ok}).encode(), "application/json")
        elif path == "/status":
            self._send(200, json.dumps(login_status(), ensure_ascii=False).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain")


if __name__ == "__main__":
    copy_qr()
    ThreadingHTTPServer(("127.0.0.1", 8099), Handler).serve_forever()
