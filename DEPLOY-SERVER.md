# 服务器部署说明（101.42.229.27 · Ubuntu 24.04）

> **2026-12-10 更新：已容器化。**
> 本机不再用 mihomo TUN 接管整机路由；金十 / NapCat / 熬鹰 合并进 `qqbot` 容器直连，
> artex 迁入 `artex` 容器并显式走宿主机 mihomo 代理。
> 最新部署与运维说明见 **`/opt/homelab/README.md`**；本文保留作历史与回滚参考。


金十快讯 → 过滤 → QQ 群推送，外加熬鹰 Telegram 实盘监控。
本机开启 mihomo 全局代理（TUN），但 **QQ 登录与金十拉取全部走直连**。

## 一、整体架构

```text
                  ┌──────────────────────────────────────────┐
                  │ mihomo (Clash Meta)  TUN + 127.0.0.1:7890 │
   境外站点 ←──────┤  节点选择 → 🇸🇬Singapore 01（健康节点）   │
                  └──────────────────────────────────────────┘
                        ▲                          ▲
   熬鹰 Telegram ────────┘                          │ 主机其它流量
   (t.me 走代理)                                    │

   金十 flash_newest.js ──► probe_rest.py ──► optimized_news_filter ──► qq_pusher
                                    │                                     │
   t.me/s/aoying999 ──► telegram_channel_monitor.py ───────────────────┤
                                                                         ▼
                                        NapCat 容器 (OneBot v11) 127.0.0.1:3000
                                                    │  容器流量直连（绕过 TUN）
                                                    ▼
                                              QQ 群 712181801
```

## 二、目录与服务

| 路径 | 说明 |
| --- | --- |
| `/home/ubuntu/jin10_ws_schema_probe/` | 业务项目（金十 + 熬鹰） |
| `/home/ubuntu/jin10_ws_schema_probe/.env` | 全部运行配置（600 权限） |
| `/opt/napcat-data/config/` | NapCat 配置（含 `onebot11_210662574.json`） |
| `/opt/napcat-data/qq-session/` | QQ 登录态（**不要删**，删了要重新扫码） |
| `/opt/napcat-qr/qr_server.py` | 扫码登录自助页（127.0.0.1:8099） |
| `/etc/mihomo/config.yaml` | 代理配置 |

systemd 单元：

| 单元 | 作用 | 状态 |
| --- | --- | --- |
| `mihomo.service` | 全局代理 | enabled / running |
| `docker.service` | 容器运行时 | enabled / running |
| `napcat` (容器) | QQ 机器人，`--restart=always` | running |
| `napcat-qr.service` | 扫码登录页 | enabled / running |
| `docker-direct-routing.service` | 容器流量绕过 TUN 的路由规则 | enabled / running |
| `jin10-news-bot.service` | 金十快讯推送 | enabled / running |
| `aoying-lead-monitor.service` | 熬鹰 Telegram 监控 | enabled / running |

账号：机器人 QQ `210662574`（达瓦加措），推送群 `712181801`（干就完了）。

## 三、代理分流（这台机器的核心问题）

### 3.1 曾整机断网：选择器指针停在死节点

`/etc/mihomo/config.yaml` 的规则末尾是 `MATCH,节点选择`，即所有流量都进选择器。
而 `节点选择` 当时指向 **🇭🇰Hong Kong 03（已失效）**，于是连 DoH（1.1.1.1 / dns.google）
也走死节点 → DNS 全挂 → 整机无网（表现为 `curl` 卡在 `Resolving timed out`，但 `ping 223.5.5.5` 正常）。

修复：把 `节点选择` 切到可用节点。30 个节点实测：HK03 超时，US01 171ms、SG01 83ms、
JP01 69ms、DE01 150ms。当前固定 `🇸🇬Singapore 01`（`profile.store-selected: true` 会持久化）。

> 注意：`自动选择` 是 fallback 组、健康检查 URL 是 gstatic，节点全挂时无法自愈；
> 建议保持固定指向一个健康节点，再依赖监控程序的「先测延迟再切」兜底。

### 3.2 分流规则

在 `rules:` 的 `- MATCH,节点选择` **之前**插入（注意该文件列表是顶格写的，没有缩进）：

```yaml
# 容器流量（NapCat / QQ 登录）直连
- SRC-IP-CIDR,172.16.0.0/12,DIRECT
- SRC-IP-CIDR,192.168.0.0/16,DIRECT
# 金十数据直连
- DOMAIN-SUFFIX,jin10.com,DIRECT
- DOMAIN-SUFFIX,jin10app.com,DIRECT
- DOMAIN-SUFFIX,jin10d.com,DIRECT
# 腾讯 / QQ 直连
- DOMAIN-SUFFIX,qq.com,DIRECT
- DOMAIN-SUFFIX,tencent.com,DIRECT
- DOMAIN-SUFFIX,tencentcloud.com,DIRECT
- DOMAIN-SUFFIX,gtimg.cn,DIRECT
- DOMAIN-SUFFIX,gtimg.com,DIRECT
- DOMAIN-SUFFIX,qpic.cn,DIRECT
- DOMAIN-SUFFIX,idqqimg.com,DIRECT
- DOMAIN-SUFFIX,myqcloud.com,DIRECT
- DOMAIN-KEYWORD,tencent,DIRECT
# 国内镜像 / 国内站
- DOMAIN-SUFFIX,aliyun.com,DIRECT
- DOMAIN-SUFFIX,aliyuncs.com,DIRECT
- DOMAIN-SUFFIX,cn,DIRECT
```

### 3.3 容器直连必须两件套（只加规则不够）

`SRC-IP-CIDR` 对 TUN 接管的流量匹配不到（mihomo 上报的源地址是 TUN 网关 `198.18.0.1`），
而且默认 DNS 是 fake-ip，容器即使「直连」也会被拉回 TUN。所以需要：

1. **给容器真实 DNS**：`--dns 223.5.5.5 --dns 119.29.29.29`
2. **容器网段绕过 TUN**（`docker-direct-routing.service`）：

```bash
ip rule add from 172.17.0.0/16 lookup main priority 50
```

验证（关键判据：容器内打得通国内、打不通被墙站）：

```bash
sudo docker exec napcat sh -c 'curl -s -m 8 -o /dev/null -w "baidu:%{http_code}\n" https://www.baidu.com'
sudo docker exec napcat sh -c 'curl -s -m 8 -o /dev/null -w "google:%{http_code}\n" https://www.google.com'
# 期望 baidu:200 / google:000
curl -s -m 8 -o /dev/null -w "host-google:%{http_code}\n" https://www.google.com   # 期望 200
```

## 四、金十数据源：WS 走不通，改用 REST

官方网页端的 `wss://wss-flash-2.jin10.com/` 实测回的是**私有二进制协议**帧
（16 字节首帧 + 6 字节心跳，非 JSON），带 `user_id` / `token` 也一样，无法用现有过滤器解析。

网页版接口 `https://www.jin10.com/flash_newest.js` 返回的条目结构与过滤器所需字段
（`id/time/type/data.content/important/channel`）完全一致，因此新增 `probe_rest.py` 作为数据源，
过滤 / 去重 / 推送逻辑全部复用 `probe.py` 的 `handle_message()`。

行为：

- 启动首轮**只建基线**（记录当前 50 条），不把历史快讯刷进群。
- 之后每 5 秒轮询，按时间正序推送新条目。
- 已读游标落盘在 `data/rest_seen_ids.txt`。
- **推送失败不推进游标**，下一轮重试；连续失败 5 次才放弃（避免无限刷日志）。
- 实测约 3 分钟推 1 条（过滤器 `PUSH_THRESHOLD=6`，只推美联储/加密/地缘等高分新闻）。

### 4.1 过滤规则（已按加密货币向调优）

8 个计分组：`crypto_direct`(10) / `crypto_policy`(8) / `us_macro`(8) / `middle_east_risk`(7)
/ `us_fiscal`(6) / `trump`(6) / `market_proxy`(5) / `market_move`(3)，阈值 6 分。
完整的组说明、守卫规则和调参入口见 README「过滤规则（加密货币向）」一节。

调完规则必须跑：

```bash
cd ~/jin10_ws_schema_probe
PYTHONPATH=. ./.venv/bin/python scripts/filter_regression_test.py   # 通用回归
PYTHONPATH=. ./.venv/bin/python scripts/filter_crypto_eval.py       # 加密货币标注集
```

2026-12-10 这轮审计的数据：标注集 45 例时基线错 14 例（漏 SOL/XRP/USDT/监管/债务上限/
收益率突破等），补充关键词与守卫后 54 例全过；真实快讯流上误报从 12/50 降到 5/50，
且无加密相关漏报。

## 五、QQ 机器人（NapCat · Docker）

镜像 `lmq8267/napcat:latest`（2.8GB，内含 QQ NT 客户端 + NapCat 4.18.38）。

```bash
sudo docker run -d --name napcat --restart=always --shm-size=1g \
  --dns 223.5.5.5 --dns 119.29.29.29 \
  -p 127.0.0.1:3000:3000 -p 127.0.0.1:6099:6099 -p 127.0.0.1:3001:3001 \
  -v /opt/napcat-data/config:/app/napcat/config \
  -v /opt/napcat-data/qq-session:/root/.config/QQ \
  --entrypoint bash lmq8267/napcat \
  -c "cd /app && ./launcher.sh -q 210662574 > /tmp/qq-run.log 2>&1"
```

要点：

- `--shm-size=1g` 必须加，Docker 默认 64MB 的 `/dev/shm` 会让 Electron 崩。
- 必须持久化 `config` 和 `qq-session` 两个目录；登录态约 189MB，删了要重新扫码。
- OneBot HTTP 服务端写在 `/opt/napcat-data/config/onebot11_210662574.json` 的
  `network.httpServers`（端口 3000，免 token）。**改完必须 `docker restart napcat`**
  ——WebUI 上点保存不会重载运行中的网络配置。

### 扫码登录自助页

二维码约 2 分钟过期，且重启容器会重新出码。用这个页面随时扫码：

```bash
ssh -L 8099:127.0.0.1:8099 vps
# 浏览器打开 http://127.0.0.1:8099
# 过期就点「刷新二维码」（约 30 秒出新的）
```

页面还会显示登录状态（通过 `/status`：OneBot 接口 + 会话目录体积双重判断）。

WebUI 备用入口（同样走隧道）：`ssh -L 6099:127.0.0.1:6099 vps`，
`http://127.0.0.1:6099/webui?token=<见容器日志 WebUi Token>`。

## 六、常用运维

```bash
# 服务状态
sudo systemctl status mihomo docker napcat-qr jin10-news-bot aoying-lead-monitor

# 金十 / 熬鹰 实时日志
sudo journalctl -u jin10-news-bot -f
sudo journalctl -u aoying-lead-monitor -f

# QQ 推送自测
cd ~/jin10_ws_schema_probe
./.venv/bin/python qq_pusher.py --test-api
./.venv/bin/python qq_pusher.py --send-test "测试消息"

# 机器人所在群
curl -s -X POST http://127.0.0.1:3000/get_group_list -H 'Content-Type: application/json' -d '{}'

# 代理连通性 / 当前节点
curl -s -m 8 -o /dev/null -w '%{http_code}\n' https://www.google.com
curl -s -H "Authorization: Bearer $(sudo python3 -c 'import yaml;print(yaml.safe_load(open("/etc/mihomo/config.yaml"))["secret"])')" \
  http://127.0.0.1:9090/proxies | python3 -m json.tool | head -20

# 节点测速（0 表示不可用）
curl -s -H "Authorization: Bearer <secret>" \
  "http://127.0.0.1:9090/proxies/$(python3 -c 'import urllib.parse;print(urllib.parse.quote("🇸🇬Singapore 01"))')/delay?timeout=5000&url=http%3A%2F%2Fwww.gstatic.com%2Fgenerate_204"
```

## 七、踩过的坑

1. **`pkill -f apt-get` 会杀掉自己**：远程命令字符串里含 `apt-get` / `apt/methods` 时，
   `pkill -f` 会匹配到当前 shell 自身，导致 SSH 会话直接静默断开。用 `pkill -x` 精确匹配。
2. **apt 的 https 方法会卡死**：`apt-get install` 在大包下载时挂起（`Get:1 ...` 之后不再动），
   而同样的 URL 用 `curl` 能跑到 10MB/s。绕法：`apt-get install --print-uris docker.io`
   拿 URL → `curl` 下载 → 放进 `/var/cache/apt/archives/` → 再 `apt-get install`。
3. **扫码后点「刷新」会丢登录**：刷新会重启容器，尚未落盘的会话直接作废
   （日志表现为 `快速登录失败，未找到该 QQ 历史登录记录`，会话目录只有 2MB 而不是 189MB）。
   扫码确认后等状态变绿，别动刷新按钮。
4. **容器里 `127.0.0.1` 不是宿主机**：NapCat 若要回调宿主机服务（如群内 @ 查询），
   要用 `172.17.0.1`，且服务监听 `0.0.0.0`。
5. **OneBot HTTP 上报是 chunked 编码**：没有 `Content-Length`，只按长度读会拿到空 body，
   必须实现 chunked 解码（见 `aoying_query_bot.py` 的 `_read_body()`）。
6. **盲切节点会把整机弄断网**：`mihomo_control.rotate_node()` 已改为先 `probe_delay()`
   再切换，避免切到失效节点或流量信息占位节点。

## 八、当前未启用

- `NEWS_IMPACT_CLASSIFIER_ENABLED=false`（没有 DeepSeek Key，只推原文）
- `LEAD_TRACKER_ENABLED=false`（币安带单员，对方已隐藏仓位）
- `AOYING_QUERY_ENABLED=false`（群内 @ 查询，需要额外开 8766 端口与 NapCat 上报配置）
