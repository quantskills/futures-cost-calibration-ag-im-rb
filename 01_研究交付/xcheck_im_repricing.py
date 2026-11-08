# -*- coding: utf-8 -*-
"""交叉验证：IM 实测费率重定价（把 .audit4 冻结的 OOS 逐笔按实测费率重算）。

用途：检验"把漏算/高估的费率修正后，错误有多大"在下游研究上的量级。
**只作交叉验证输入**——本研究的结论不依赖 IM 策略是否有效；反之亦然。

方法：费用对成交价线性、且 .audit4 已声明"交易选择不依赖成本"（engine.reprice 契约），
所以净收益可精确重算，无需重跑回测信号：
  net = gross_pnl - slip_ticks*tick*mult*(2 legs) - f_open*|entry_raw|*mult - f_close*|exit_raw|*mult

数据：<WORKSPACE>/.audit4/frozen_backup/oos_trades.csv（134 笔，冻结口径）
"""
import json
import os

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
# 交叉验证输入（外部 IM 研究的冻结 OOS 逐笔）：优先环境变量 QS_OOS_TRADES，
# 否则取工作区相对路径 <workspace>/.audit4/frozen_backup/oos_trades.csv
SRC = (os.environ.get("QS_OOS_TRADES")
       or os.path.join(os.path.dirname(HERE), ".audit4", "frozen_backup", "oos_trades.csv"))
IM_MULT, IM_TICK = 200.0, 0.2

SCENARIOS = {
    "frozen_public": {"fee_open": 2.3e-5, "fee_close": 2.3e-4, "slip_ticks": 1.0,
                      "label": "冻结口径（公示费率 开万0.23/平今万2.3 + 1 tick/边滑点）"},
    "measured_fee_slip1": {"fee_open": 2.4e-5, "fee_close": 2.4e-5, "slip_ticks": 1.0,
                           "label": "实测费率 + 1 tick/边滑点（保守）"},
    "measured_fee_slip0": {"fee_open": 2.4e-5, "fee_close": 2.4e-5, "slip_ticks": 0.0,
                           "label": "实测费率 + 滑点 0（实测档）"},
}


def net_pnl(df, fee_open, fee_close, slip_ticks):
    slip = slip_ticks * IM_TICK * IM_MULT * 2.0
    fees = fee_open * df["entry_raw"].abs() * IM_MULT + fee_close * df["exit_raw"].abs() * IM_MULT
    return df["gross_pnl"] - slip - fees


def main():
    df = pd.read_csv(SRC)
    n = len(df)
    out = {"source": SRC, "n_trades": n, "multiplier": IM_MULT, "tick": IM_TICK,
           "note": "费用对成交价线性 + 交易选择不依赖成本（.audit4 engine.reprice 契约），故可精确重算",
           "scenarios": {}}
    for key, s in SCENARIOS.items():
        net = net_pnl(df, s["fee_open"], s["fee_close"], s["slip_ticks"])
        per = float(net.mean())
        out["scenarios"][key] = {
            "label": s["label"], "fee_open": s["fee_open"], "fee_close": s["fee_close"],
            "slip_ticks": s["slip_ticks"],
            "net_total_yuan": round(float(net.sum()), 2),
            "net_per_trade_yuan": round(per, 2),
            "net_per_trade_ticks": round(per / (IM_TICK * IM_MULT), 2),
            "cost_per_trade_yuan": round(float((df["gross_pnl"] - net).mean()), 2),
        }
    f = out["scenarios"]["frozen_public"]
    m0 = out["scenarios"]["measured_fee_slip0"]
    m1 = out["scenarios"]["measured_fee_slip1"]
    out["flip"] = {
        "delta_total_slip0": round(m0["net_total_yuan"] - f["net_total_yuan"], 2),
        "delta_total_slip1": round(m1["net_total_yuan"] - f["net_total_yuan"], 2),
        "breakeven_slip_ticks_measured_fee": round(
            (m0["net_total_yuan"]) / (IM_TICK * IM_MULT * 2.0 * n), 2),
        "caveats": [
            "净夏普需从既有成本网格插值，非本脚本实跑（Sharpe 对费率非线性）",
            "毛收益本身不显著（.audit4 记录 k=1 零成本 Sharpe 95%CI 跨 0）→ 符号翻转不等于策略有效",
            "仿真柜台实测费率 ≠ 交易所费率；'执行冲击未观测到' ≠ '总滑点=0'",
        ],
    }
    with open(os.path.join(HERE, "xcheck_im_repricing.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    for k, v in out["scenarios"].items():
        print(f'{k:22s} net {v["net_total_yuan"]:>12,.2f} 元  per-trade {v["net_per_trade_yuan"]:>9,.2f} '
              f'({v["net_per_trade_ticks"]:>7.2f} tick)  cost/trade {v["cost_per_trade_yuan"]:>8,.2f}')
    print("flip:", json.dumps(out["flip"], ensure_ascii=False)[:300])


if __name__ == "__main__":
    main()
