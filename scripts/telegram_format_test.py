"""熬鹰频道推送格式化回归测试。

频道正文末尾固定挂两条引流广告（欧易/币安绑定 8 折、订阅大神开单群），
快照帖又没有动作 emoji，这两点叠加会把广告当成标题。这里用真实帖子的结构锁住行为。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.telegram_preview import format_message, is_promo_only  # noqa: E402

ACTION_POST = """【熬鹰币安实盘】

🟢 开仓 · NVDAUSDT 永续 · 做多
【开仓量】 29,013.28 NVDA
【本次开仓均价】 132.75 USDT（按持仓均价）
【开仓后持仓均价】 132.75 USDT
2026/12/08 22:38:03（北京时间）

当前持仓 · 1 个

NVDAUSDT · 多
【持仓量】 29,013.28 NVDA · 【持仓均价】 132.75 USDT
【浮动收益】 -580.27 USDT（-0.05%）
【实际杠杆】 2.99x · 【强平价格】 91.18 USDT

【账户保证金】 1,295,254.35 USDT

✅点击欧易币安绑定永久8折
✅点击订阅其它大神开单通知群"""

SNAPSHOT_POST = """【熬鹰币安实盘】

熬鹰当前全部持仓
【持仓数量】 1

NVDAUSDT 永续 · 做多 · 全仓
【持仓量】 29,013.28 NVDA · 【持仓均价】 132.75 USDT
【标记价格】 132.36 USDT
【浮动收益】 -11,229.53 USDT（-0.88%）
【实际杠杆】 3x · 【强平价格】 91.31 USDT

【账户保证金】 1,281,327.07 USDT
【总浮动收益】 -11,229.53 USDT
【持仓快照】 2026/12/10 11:19:54（北京时间）

✅点击欧易币安绑定永久8折
✅点击订阅其它大神开单通知群"""

PROMO_POST = """很多兄弟不在乎20%手续费返现
如果1年下来没有返现赚10万，有了这个自动返现，利润就是13万-15万
白白的钱不赚白不赚
补绑后我拉你进熬鹰内部群"""


def main() -> int:
    trade = format_message({"key": "253", "text": ACTION_POST}, "熬鹰-实盘24小时监控")
    assert trade.startswith("【熬鹰实盘】"), trade
    assert "开仓 · NVDAUSDT" in trade.splitlines()[0], trade
    assert "欧易" not in trade and "点击" not in trade, trade
    assert "当前持仓 1 个" in trade, trade

    snapshot = format_message({"key": "256", "text": SNAPSHOT_POST}, "熬鹰-实盘24小时监控")
    assert snapshot.splitlines()[0] == "【熬鹰实盘】📋 持仓快照", snapshot
    assert "当前持仓 1 个" in snapshot, snapshot
    assert "NVDAUSDT" in snapshot, snapshot
    assert "欧易" not in snapshot and "订阅" not in snapshot, snapshot

    assert is_promo_only(PROMO_POST) is True
    assert is_promo_only(ACTION_POST) is False
    assert is_promo_only(SNAPSHOT_POST) is False

    print("telegram_format_test=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
