"""加密货币向的过滤器评测集。

用法：
    PYTHONPATH=. ./.venv/bin/python scripts/filter_crypto_eval.py

每条用例 = (类别, 文本, 期望决策)。期望 push 的是「可能引发加密货币波动」的新闻，
期望 skip 的是噪声/无关。改规则后必须让这个脚本和 filter_regression_test.py 同时通过。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.news_filter.pipeline import evaluate_optimized_news  # noqa: E402


def flash(content: str) -> dict:
    return {"type": "flash", "time": "2026-12-10 00:00:00", "data": {"content": content}}


CASES: list[tuple[str, str, str]] = [
    # ---------------- 币价 / 主流币 ----------------
    ("crypto", "比特币突破10万美元关口，日内涨超5%，创历史新高。", "push"),
    ("crypto", "以太坊跌破3000美元，24小时跌幅扩大至8%。", "push"),
    ("crypto", "SOL 短线上涨12%，Solana 生态代币普涨。", "push"),
    ("crypto", "XRP 瑞波币日内涨超20%，市场预期现货ETF获批。", "push"),
    ("crypto", "狗狗币 DOGE 大涨15%，马斯克再次发文提及。", "push"),
    ("crypto", "比特币24小时内爆仓金额达12亿美元，多头遭清算。", "push"),
    ("crypto", "主流币普涨，山寨币板块领涨，链上数据回暖。", "push"),
    ("crypto", "门头沟 Mt.Gox 受托人宣布推迟债权人偿还。", "push"),
    ("crypto", "FTX 清算团队开始抛售剩余资产。", "push"),
    # ---------------- 监管 / 政策 ----------------
    ("crypto_policy", "美国SEC批准比特币现货ETF期权上市交易。", "push"),
    ("crypto_policy", "美国证监会起诉某加密交易平台涉嫌违反证券法。", "push"),
    ("crypto_policy", "美国参议院通过稳定币监管法案，明确发行方储备要求。", "push"),
    ("crypto_policy", "香港证监会发放新一批虚拟资产交易平台牌照。", "push"),
    ("crypto_policy", "欧盟MiCA法规正式生效，加密资产服务商需重新注册。", "push"),
    ("crypto_policy", "美国司法部查封价值2亿美元的加密资产。", "push"),
    ("crypto_policy", "俄罗斯将比特币挖矿合法化，允许企业开展相关业务。", "push"),
    ("crypto_policy", "美国推进比特币战略储备计划，拟将查没资产纳入储备。", "push"),
    # ---------------- 交易所 / 稳定币 / 机构 ----------------
    ("crypto_exchange", "币安宣布暂停部分链上提现，称正在排查异常。", "push"),
    ("crypto_exchange", "Coinbase 将上线 SOL 现货交易对。", "push"),
    ("crypto_exchange", "OKX 宣布下架多个交易对并调整保证金规则。", "push"),
    ("crypto_exchange", "Tether 增发10亿枚 USDT，USDT 溢价小幅走高。", "push"),
    ("crypto_exchange", "USDC 短暂脱锚至0.97美元，Circle 称储备充足。", "push"),
    ("crypto_exchange", "微策略再购入5000枚比特币，持仓总量升至45万枚。", "push"),
    ("crypto_exchange", "灰度比特币信托单日资金流出创纪录。", "push"),
    ("crypto_exchange", "某加密交易所遭黑客攻击，损失约6000万美元。", "push"),
    ("crypto_exchange", "比特币现货ETF单日净流入12亿美元，创近三个月新高。", "push"),
    ("crypto_policy", "美国SEC推迟对以太坊现货ETF的审批决定。", "push"),
    ("crypto_policy", "美国证监会处罚某A股上市公司财务造假。", "skip"),
    ("crypto_policy", "某公司因证监会立案调查股价跌停。", "skip"),
    # ---------------- 美联储 / 宏观 ----------------
    ("macro", "美国11月CPI同比上涨3.1%，高于市场预期。", "push"),
    ("macro", "美联储主席鲍威尔：将在必要时调整利率路径。", "push"),
    ("macro", "美国非农就业新增25万人，远超预期。", "push"),
    ("macro", "美联储宣布加息25个基点，点阵图显示明年或降息两次。", "push"),
    ("macro", "美国10年期国债收益率突破5%，为2007年以来首次。", "push"),
    ("macro", "美国债务上限谈判破裂，政府面临停摆风险。", "push"),
    ("macro", "美国11月PPI同比上涨2.8%，通胀压力仍存。", "push"),
    ("macro", "美元指数突破110关口，非美货币普遍走弱。", "push"),
    ("macro", "纳指期货大跌2.5%，科技股集体承压。", "push"),
    # ---------------- 地缘 ----------------
    ("geo", "伊朗宣布关闭霍尔木兹海峡，国际油价暴涨8%。", "push"),
    ("geo", "以色列对伊朗核设施发动空袭，中东局势急剧升级。", "push"),
    # ---------------- 噪声（应丢弃） ----------------
    ("noise", "某A股上市公司发布季度财报，营收同比增长12%。", "skip"),
    ("noise", "美国总统特朗普表示，肯尼迪中心将更改名称。", "skip"),
    ("noise", "金十数据整理：每日美股市场要闻速递。", "skip"),
    ("noise", "世界黄金协会：黄金ETF资金流入疲弱，或延续弱势表现。", "skip"),
    ("noise", "房利美：美国30年期抵押贷款利率降至6.48%。", "skip"),
    ("noise", "欧佩克基金第四季度批准18.5亿美元新融资。", "skip"),
    ("noise", "美股开盘，道指跌0.23%，标普500指数跌0.18%，纳指跌0.08%。", "skip"),
    ("noise", "伊拉克将明年1月销往亚洲的巴士拉中质原油官方售价下调。", "skip"),
    ("noise", "欧元区11月CPI同比上涨2.4%，符合预期。", "skip"),
    ("noise", "美联储戴利：政策处于良好状态，已做好双向应对准备。", "skip"),
    ("noise", "金十VIP会员专享快讯，点击查看详情。", "skip"),
    ("noise", "美国总统特朗普表示正在讨论新的移民计划。", "skip"),
    ("macro", "美国总统特朗普：利率应该更低。", "push"),
    ("macro", "美国总统特朗普：（谈及利率）感到失望。", "push"),
    ("noise", "美国总统特朗普：认为以色列新总理可能会做得很好。", "skip"),
    ("noise", "【美股三大指数低开 科技股普跌】美股开盘，道指跌1.23%，标普500指数跌0.88%，纳指跌0.78%。", "skip"),
    ("noise", "WTI原油期货日内暴涨8.00%，现报94.35美元/桶。", "skip"),
]


def main() -> int:
    failures: list[str] = []
    stats = {"push": 0, "skip": 0}
    for category, text, expected in CASES:
        evaluation = evaluate_optimized_news(flash(text))
        actual = evaluation["decision"]
        stats[actual] = stats.get(actual, 0) + 1
        if actual != expected:
            failures.append(
                f"[{category}] 期望={expected} 实际={actual} score={evaluation['score']} "
                f"skip={evaluation['skip_reason']} reasons={evaluation['reasons']}\n    {text}"
            )

    total = len(CASES)
    print(f"用例={total} push={stats.get('push', 0)} skip={stats.get('skip', 0)} 失败={len(failures)}")
    for failure in failures:
        print("-", failure)
    if failures:
        print(f"filter_crypto_eval=FAILED ({len(failures)}/{total})")
        return 1
    print("filter_crypto_eval=passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
