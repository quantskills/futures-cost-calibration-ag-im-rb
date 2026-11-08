# -*- coding: utf-8 -*-
"""三品种成本区间（AG / IM / RB）—— 官方任务"本期新增研究"跨品种要求的条件4扩展。

方法复用研究 A `AG成本校准研究/cost_calibration.py` 的 Roll 隐含半价差：
  cov_lag1 = cov(Δp_t, Δp_{t+1}) 按 (品种, 交易日, 时段) 分组；half_spread = sqrt(-cov)（cov<0 才有效）
  成本 = 半价差×2×乘数 + 往返费率×名义

与 AG 研究 A 的唯一差别：费率项用本研究的柜台**实测**费率（往返 bp），非 S1/S2 假设；
同时并列给出 S1（开万0.5/平今0）与 S2（双边万0.5）作为历史对照。

数据：
  AG: <DATA_ROOT>/AG/1min_dominant.parquet（与 IM/RB 同源，20211106~20261106 日盘）
  IM: <DATA_ROOT>/IM/1min_dominant.parquet
  RB: <DATA_ROOT>/RB/1min_dominant.parquet

输出：cal_cost_multi.csv（品种×月×时段）、cal_cost_multi_summary.json
"""
import json
import os

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
# 期货分钟数据根目录：优先环境变量 QS_FUTURES_DATA，否则取工作区相对路径 <workspace>/期货数据
DATA_ROOT = os.environ.get("QS_FUTURES_DATA") or os.path.join(os.path.dirname(HERE), "期货数据")

# 品种口径（乘数/tick：AG/RB 来自 contract-spec+交易所细则；IM 来自 contract-spec 200 + 0.2）
PRODUCTS = {
    "AG": {"mult": 15.0, "tick": 1.0, "rate_rt_bp": 1.02},
    "IM": {"mult": 200.0, "tick": 0.2, "rate_rt_bp": 0.48},
    "RB": {"mult": 10.0, "tick": 1.0, "rate_rt_bp": 2.02},
}
RATE_S1_RT = 0.5e-4   # 开万0.5 + 平今0
RATE_S2_RT = 1.0e-4   # 双边万0.5
SESSIONS = ["day"]     # 三品种日盘同源（AG 夜盘可另跑）


def load_product(prod):
    path = os.path.join(DATA_ROOT, prod, "1min_dominant.parquet")
    df = pd.read_parquet(path, columns=["symbol", "close", "volume", "datetime", "trading_date", "dominant_id"])
    df["datetime_dt"] = pd.to_datetime(df["datetime"])
    # 防跨合约混用：按 symbol（=当日主力合约）分组，差分只在同合约同交易日连续 60 秒内
    df["sym_base"] = df["symbol"].astype(str).str.split(".").str[0]
    td = pd.to_datetime(df["trading_date"].astype(str), format="%Y%m%d", errors="coerce")
    df["month"] = td.dt.strftime("%Y%m")
    df["month"] = df["month"].fillna(df["datetime_dt"].dt.strftime("%Y%m"))
    return df


def build_pairs(df):
    keys = ["sym_base", "trading_date"]
    g = df.groupby(keys, sort=False)
    prev_close = g["close"].shift(1)
    prev_dt = g["datetime_dt"].shift(1)
    contiguous = prev_close.notna() & ((df["datetime_dt"] - prev_dt).dt.total_seconds() == 60)
    d = (df["close"] - prev_close).where(contiguous)
    df = df.copy()
    df["d"] = d
    df["d_next"] = df.groupby(keys, sort=False)["d"].shift(-1)
    ok = df["d"].notna() & df["d_next"].notna()
    return df.loc[ok, ["month", "trading_date", "d", "d_next"]].rename(columns={"d": "x", "d_next": "y"})


def roll_stats(pairs, key):
    g = pairs.groupby(key, sort=True)
    agg = g.agg(n=("x", "size"), sx=("x", "sum"), sy=("y", "sum"),
                sxx=("x", lambda s: float(np.dot(s, s))),
                sxy=("x", lambda s: float(np.dot(s, pairs.loc[s.index, "y"])))).reset_index()
    n = agg["n"].to_numpy(float)
    cov = (agg["sxy"] - agg["sx"] * agg["sy"] / n) / (n - 1.0)
    agg["cov_lag1"] = cov
    neg = cov < 0
    agg["roll_valid"] = neg & (agg["n"] >= 3)
    agg["half_spread"] = np.where(agg["roll_valid"], np.sqrt(np.where(neg, -cov, np.nan)), np.nan)
    return agg


def main():
    rows, summary = [], {}
    for prod, cfg in PRODUCTS.items():
        df = load_product(prod)
        pairs = build_pairs(df)
        monthly = roll_stats(pairs, ["month"])
        # 月内 VWAP（成交量加权收盘）
        vw = df.groupby("month", sort=True).apply(
            lambda g: float(np.dot(g["close"], g["volume"]) / max(float(g["volume"].sum()), 1e-12)),
            include_groups=False).rename("price_vwap").reset_index()
        m = monthly.merge(vw, on="month", how="left")
        m["product"] = prod
        m["mult"] = cfg["mult"]
        m["notional"] = m["price_vwap"] * cfg["mult"]
        m["fee_measured_yuan"] = m["notional"] * cfg["rate_rt_bp"] * 1e-4
        m["fee_S1_yuan"] = m["notional"] * RATE_S1_RT
        m["fee_S2_yuan"] = m["notional"] * RATE_S2_RT
        m["spread_cost_yuan"] = m["half_spread"] * 2.0 * cfg["mult"]
        for tag, fee in (("measured", "fee_measured_yuan"), ("S1", "fee_S1_yuan"), ("S2", "fee_S2_yuan")):
            m[f"cost_{tag}_yuan"] = m[fee] + m["spread_cost_yuan"]
            m[f"cost_{tag}_bps"] = m[f"cost_{tag}_yuan"] / m["notional"] * 1e4
        rows.append(m[["product", "month", "n", "cov_lag1", "roll_valid", "half_spread", "price_vwap",
                       "notional", "fee_measured_yuan", "fee_S1_yuan", "fee_S2_yuan", "spread_cost_yuan",
                       "cost_measured_yuan", "cost_measured_bps", "cost_S1_yuan", "cost_S2_yuan"]])
        valid = m[m["roll_valid"] & m["cost_measured_yuan"].notna()]
        def pct(col, q):
            v = valid[col].to_numpy(float)
            return float(np.percentile(v, q)) if len(v) else None
        summary[prod] = {
            "multiplier": cfg["mult"], "tick": cfg["tick"], "rate_rt_bp": cfg["rate_rt_bp"],
            "n_months_total": int(len(m)), "n_months_roll_valid": int(len(valid)),
            "invalid_months": sorted(m.loc[~m["roll_valid"], "month"].tolist()),
            "median_cost_yuan": pct("cost_measured_yuan", 50),
            "p10_cost_yuan": pct("cost_measured_yuan", 10),
            "p90_cost_yuan": pct("cost_measured_yuan", 90),
            "median_cost_bps": pct("cost_measured_bps", 50),
            "median_S1_yuan": pct("cost_S1_yuan", 50),
            "median_S2_yuan": pct("cost_S2_yuan", 50),
            "median_half_spread": pct("half_spread", 50),
        }
        print(f'{prod}: valid {len(valid)}/{len(m)} months  median {summary[prod]["median_cost_yuan"]:.2f} 元/手 '
              f'P10-P90 {summary[prod]["p10_cost_yuan"]:.2f}-{summary[prod]["p90_cost_yuan"]:.2f}')

    out = pd.concat(rows, ignore_index=True)
    out.to_csv(os.path.join(HERE, "cal_cost_multi.csv"), index=False, encoding="utf-8-sig")
    with open(os.path.join(HERE, "cal_cost_multi_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_for": "官方任务新增研究：跨品种成本区间",
                   "method": "Roll 隐含半价差（同研究 A）+ 柜台实测往返费率",
                   "rate_source": "本研究报告 §6a 实测（AG 万1.02 / IM 万0.48 / RB 万2.02 往返）",
                   "data": "<DATA_ROOT>/{prod}/1min_dominant.parquet（20211106~20261106 日盘）",
                   "products": summary}, f, ensure_ascii=False, indent=1)
    print("written: cal_cost_multi.csv / cal_cost_multi_summary.json")


if __name__ == "__main__":
    main()
