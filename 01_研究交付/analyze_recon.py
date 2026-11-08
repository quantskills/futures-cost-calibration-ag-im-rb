# -*- coding: utf-8 -*-
"""AG 成交成本对账校准 · 分析器（按 PREREG_冻结基线.md §3 预注册规则实现）。

输入：
  inputs/trades_calib_window_*.json   校准窗口回执（2026-10-26/27，研究 A 遗留真实成交）
  evidence/L1_*                       L1 夜盘开仓（2026-10-31 手动执行）
  evidence/L2_recovery_*              漏账回执补拉（外部复核 .audit5 F1 整改；tradeId 2148）
  evidence/*_evidence_*.json          recon3 各腿证据包（L5/L6/IM/RB 等，trades 子结构）
  <HOME>\\<CLI_HOME>\\recon2\\recon2_state.json   recon2 L2/L3/L4 状态（历史兼容）
  ../AG成本校准研究/monthly_cost.csv  研究 A 冻结的月度价差/成本（费率项替换用）

输出（本目录）：
  reconciliation_table.csv  逐笔费用对账表（回执 vs S1/S2/校准后预测）
  recon_analysis.json       关键数字（费率分腿、校准前后误差、往返对账、时段拆分）
  cal_cost_summary.csv      实测费率下的成本区间（月度 × 时段，P10/P50/P90）

可重复运行：保留窗口每完成一腿重跑即可增量回填。
"""
import csv
import datetime as dt
import glob
import json
import os
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
PRIOR = os.path.join(os.path.dirname(HERE), "AG成本校准研究")
STATE = os.path.join(os.path.expanduser("~"), "<CLI_HOME>", "recon2", "recon2_state.json")

MULT = 15.0
TICK = 1.0
# 按品种乘数/tick（外部复核 .audit5 整改：跨品种校准需要按品种口径；
# AG=15 已由 contract-spec 与持仓实测双重锚定；其余品种从 evidence/contract_spec_*.json 读取）
MULTS = {"AG": 15.0}
TICKS = {"AG": 1.0}
# 台账兜底 tick（contract-spec 不返回 priceTick，取交易所细则；docs/futures-instruments.md）
TICKS_FALLBACK = {"IM": 0.2, "IF": 0.2, "IH": 0.2, "IC": 0.2, "RB": 1.0, "AG": 1.0}
# 冻结基线（研究 A v2.1 §4.1，外部复核确认）——AG 口径；其他品种基线在品种章节另列
RATE_S1 = {"open": 5.0e-5, "close_today": 0.0, "close_yesterday": 5.0e-5}
RATE_S2 = {"open": 5.0e-5, "close_today": 5.0e-5, "close_yesterday": 5.0e-5}
# 校准规则（PREREG §3.2 + PREREG_addendum_v2）：分品种分腿反解取中位
CAL_WINDOW = {}


def load_contract_specs():
    """从 evidence/contract_spec_*.json 读取各品种乘数与 tick。"""
    import glob as _g
    for f in sorted(_g.glob(os.path.join(HERE, "evidence", "contract_spec_*.json")) +
                    _g.glob(os.path.join(HERE, "evidence", "*_contract_spec_*.json"))):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        spec = d.get("data") if isinstance(d.get("data"), dict) else d
        spec = spec.get("data") if isinstance(spec, dict) and isinstance(spec.get("data"), dict) else spec
        if not isinstance(spec, dict):
            continue
        sym = str(spec.get("symbol") or "")
        prod = ""
        for ch in sym.upper():          # "IM2612.CFE" → "IM"（遇非字母即止，勿把交易所后缀并入）
            if ch.isalpha():
                prod += ch
            else:
                break
        m = spec.get("contractMultiplier")
        tk = spec.get("priceTick") or spec.get("tickSize")
        if prod:
            if isinstance(m, (int, float)) and m > 0:
                MULTS[prod] = float(m)
            if isinstance(tk, (int, float)) and tk > 0:
                TICKS[prod] = float(tk)


def product_of(r):
    """contractCode 'AG2612.SHF' → 'AG'（取前导字母）；无 code 时按 AG 兜底。"""
    code = str(r.get("contractCode") or "")
    prod = ""
    for ch in code.upper():
        if ch.isalpha():
            prod += ch
        else:
            break
    return prod or "AG"


# 法定假日（交易日顺延用）。覆盖 2026Q4（本研究所需窗口 10-31~11-04 无假日，仅防御性）；
# 用于其他时间窗口前必须先更新此表（审核 P2：原实现无假日表）。
HOLIDAYS = {"20261001", "20261002", "20261003", "20261004",
            "20261005", "20261006", "20261007", "20261008"}


def trade_day_of(ts: str) -> str:
    """回执 tradeTime → 交易日（夜盘 21:00-02:30 属下一交易日；跳过周末与法定假日）。"""
    t = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    d = t.date() + dt.timedelta(days=1) if t.hour >= 21 else t.date()
    while d.weekday() >= 5 or d.strftime("%Y%m%d") in HOLIDAYS:
        d += dt.timedelta(days=1)
    return d.strftime("%Y%m%d")


def session_of(ts: str) -> str:
    t = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    if t.hour >= 21 or t.hour < 3:
        return "night"
    return "day"


def classify(ts: str, offset: str, open_day_hint=None):
    """分腿：open / close_today / close_yesterday，按交易日口径。"""
    if offset == "open":
        return "open"
    td = trade_day_of(ts)
    if open_day_hint is None or open_day_hint == td:
        return "close_today"
    return "close_yesterday"


def collect_receipts():
    rows = []
    # 校准窗口（研究 A 遗留，2 笔）
    for f in sorted(glob.glob(os.path.join(HERE, "inputs", "trades_calib_window_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        for t in d.get("data") or []:
            rows.append({"window": "calibration", **t})
    # L1（本目录 evidence）
    for f in sorted(glob.glob(os.path.join(HERE, "evidence", "L1_trades_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        for t in d.get("data") or []:
            # L1 识别改按成交时间（审核 P2：orderId 前缀依赖柜台编号格式，且 orderId 为 None 会崩；
            # L1_trades_*.json 均为 10-31 01:12 拉取，其后无其他腿，时间过滤即充分）
            if str(t.get("tradeTime") or "") >= "2026-10-31":
                rows.append({"window": "holdout", **t})
    # L2 恢复证据（外部复核 .audit5 F1 整改：recon2 L2 单 11-02 09:05:23 CLI 响应 unparsable
    # 被误判失败，柜台实际已成交 tradeId 2148；pull_l2_recovery.py 只读补拉）
    for f in sorted(glob.glob(os.path.join(HERE, "evidence", "L2_recovery_trades_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        for t in (d.get("resp") or {}).get("data") or []:
            if str(t.get("tradeTime") or "") >= "2026-10-31":
                rows.append({"window": "holdout", **t})
    # recon3 各腿证据包（{leg}_evidence_*.json：trades 子结构含最近多笔，跨文件重叠靠去重）
    for f in sorted(glob.glob(os.path.join(HERE, "evidence", "*_evidence_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        tr = d.get("trades") or {}
        for t in (tr.get("data") if isinstance(tr, dict) else None) or []:
            if str(t.get("tradeTime") or "") >= "2026-10-31":
                rows.append({"window": "holdout", **t})
    # L2/L3/L4（执行器 state）
    if os.path.exists(STATE):
        st = json.load(open(STATE, encoding="utf-8"))
        for leg in ("L2", "L3", "L4"):
            info = st.get("legs", {}).get(leg) or {}
            if info.get("status") == "done" and info.get("fill", {}).get("price"):
                rows.append({"window": "holdout", "leg_hint": leg,
                             "tradeTime": info["fill"]["time"], "side": info["fill"].get("side"),
                             "offset": "open" if leg == "L3" else "close",
                             "offsetText": info["fill"].get("offset"),
                             "volume": 1, "price": info["fill"]["price"], "cost": info["fill"]["fee"],
                             "orderId": info.get("orderId")})
    # 去重：主键 (orderId, tradeTime)；同单多源（回执 vs state 行）时优先保留有 tradeId 的回执行
    # （外部复核 .audit5：state 行 tradeId=None 而回执行有值，旧五元组 key 会造成重复入账）
    best = {}
    for r in rows:
        k = (r.get("orderId"), r.get("tradeTime"))
        cur = best.get(k)
        if cur is None:
            best[k] = r
        elif r.get("tradeId") and not cur.get("tradeId"):
            best[k] = r
        # 其余情况（含完全重复）保留先出现者
    out = sorted(best.values(), key=lambda r: r.get("tradeTime") or "")
    return out


def fee_predictions(price, leg, mult, prod="AG"):
    """逐笔三情景预测。S1/S2 为 AG 冻结基线（PREREG_addendum_v2：其他品种基线另列）；
    CAL 按品种取校准费率（无校准时回退该品种 open 费率，再回退 AG 5.1e-5）。"""
    notional = price * mult
    cal = RATE_CAL_BY_PROD.get(prod) or RATE_CAL_BY_PROD.get("AG") or {}
    rate_cal = cal.get(leg)
    if rate_cal is None:
        rate_cal = cal.get("open") or 5.1e-5
    p = {}
    for name, rate in (("S1", RATE_S1[leg]), ("S2", RATE_S2[leg]), ("CAL", rate_cal)):
        p[name] = round(notional * rate, 4)
    return p, notional


def pre_order_quote(trade_time: str, side: str):
    """取下单前最近一次柜台盘口快照：买→ask1，卖→bid1（回测 1 手市价成交假设）。

    来源：校准窗口用研究 A recon_tmp 的 first/second 双采样；保留窗口用本目录
    evidence/quote_pre_*.json 与执行器落盘的 quote_pre_L*.json。
    返回 (pred_price, quote_time, source)。"""
    cands = []
    t = dt.datetime.strptime(trade_time, "%Y-%m-%d %H:%M:%S")
    for f in glob.glob(os.path.join(PRIOR, "recon_tmp", "quote_2*.json")):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for k in ("second", "first"):
            x = d.get(k)
            if x and x.get("quoteTime"):
                cands.append((x.get("quoteTime"), x, os.path.basename(f) + ":" + k))
    for f in glob.glob(os.path.join(HERE, "evidence", "quote_pre_*.json")):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        x = d.get("data", d)
        if x.get("quoteTime"):
            cands.append((x.get("quoteTime"), x, os.path.basename(f)))
    best = None
    for qt, x, src in cands:
        tq = parse_quote_time(qt, t)
        if tq is None or tq > t:
            continue
        gap = (t - tq).total_seconds()
        if gap <= 300 and (best is None or gap < best[0]):
            best = (gap, x, src)
    if best is None:
        return None, None, None
    _, x, src = best
    pred = x.get("askPrice1") if side == "buy" else x.get("bidPrice1")
    return pred, x.get("quoteTime"), src


def parse_quote_time(qt, ref):
    """quoteTime 兼容 'YYYY-MM-DD HHMMSS'（5 位时补零=0HHMMSS）。"""
    if not qt:
        return None
    try:
        date_part, t_part = qt.rsplit(" ", 1)
        t_part = t_part.zfill(6)
        return dt.datetime.strptime(f"{date_part} {t_part}", "%Y-%m-%d %H%M%S")
    except ValueError:
        return None


def order_response_quote(trade_time: str, side: str):
    """委托响应内嵌行情：evidence/*_order_raw_*.json 的 data.marketQuote。

    外部复核结论（.audit5 后续核查）：这是"委托响应内嵌口径"，**不是 0 延迟口径**——
    6 笔可用样本中 4 笔的内嵌 quoteTime 晚于成交 1 秒（事后报价），2 笔与 quote_pre 逐字段
    相同（柜台缓存回填）。因此返回值增加相对时点关系，供报告区分"前置/后置"。
    返回 (pred_price, quote_time, source, relation)，relation ∈ pre/post/cache_hit。
    """
    best = None
    for f in glob.glob(os.path.join(HERE, "evidence", "*order_raw*.json")):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        q = (d.get("data") or {}).get("marketQuote") or d.get("marketQuote")
        if not q or not q.get("quoteTime"):
            continue
        t = dt.datetime.strptime(trade_time, "%Y-%m-%d %H:%M:%S")
        tq = parse_quote_time(q.get("quoteTime"), t)
        if tq is None:
            continue
        delta = (tq - t).total_seconds()
        if abs(delta) > 5:
            continue
        pred = q.get("askPrice1") if side == "buy" else q.get("bidPrice1")
        if not pred:
            continue
        relation = "post" if delta > 0 else "pre"
        # 缓存命中判定：与同名 quote_pre_* 逐字段相同即视为柜台回填（非新 tick）
        if relation == "pre" and _cache_hit(q):
            relation = "cache_hit"
        cand = (0 if relation == "pre" else 1 if relation == "cache_hit" else 2, abs(delta), pred,
                q.get("quoteTime"), os.path.basename(f), relation)
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is None:
        return None, None, None, None
    return best[2], best[3], best[4], best[5]


def _cache_hit(quote):
    """内嵌行情与任一 quote_pre_* 快照的 volume/turnover/quoteTime 全同 → 视为缓存回填。"""
    key = (str(quote.get("quoteTime")), quote.get("volume"), quote.get("turnover"))
    for f in glob.glob(os.path.join(HERE, "evidence", "quote_pre_*.json")):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        x = d.get("data", d)
        if (str(x.get("quoteTime")), x.get("volume"), x.get("turnover")) == key:
            return True
    return False


def main():
    global RATE_CAL, RATE_CAL_BY_PROD
    receipts = collect_receipts()
    if not receipts:
        print("no receipts")
        return

    # 品种口径解析（外部复核整改：跨品种校准需按品种乘数/tick）
    load_contract_specs()
    for r in receipts:
        r["product"] = product_of(r)
        r["mult"] = MULTS.get(r["product"], MULT)
        r["tick"] = TICKS.get(r["product"]) or TICKS_FALLBACK.get(r["product"], 1.0)

    # 第一遍：分腿反解（校准窗口拟合，保留窗口验证）；配对按品种隔离（跨品种不串配）
    last_open = {}  # prod -> {"td": 交易日, "cal": 自然日}
    st_data = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {"legs": {}}
    for r in receipts:
        prod = r["product"]
        r["trade_day"] = trade_day_of(r["tradeTime"])
        r["session"] = session_of(r["tradeTime"])
        if r["offset"] == "open":
            last_open[prod] = {"td": r["trade_day"], "cal": r["tradeTime"][:10].replace("-", "")}
            r["leg"] = "open"
            r["leg_by_calendar"] = "open"
        else:
            hint = (last_open.get(prod) or {}).get("td")
            r["leg"] = classify(r["tradeTime"], "close", hint)
            cal_day = r["tradeTime"][:10].replace("-", "")
            prev_cal = (last_open.get(prod) or {}).get("cal")
            # 自然日口径：open 与 close 同一自然日 → 平今，否则平昨
            r["leg_by_calendar"] = ("close_today" if prev_cal == cal_day else "close_yesterday") if prev_cal else None
            r["convention_differs"] = (r["leg"] != r["leg_by_calendar"])
        r["rate_implied"] = r["cost"] / (r["price"] * r["mult"])
        # 柜台今昨仓字段消费（执行器 pre_position，PREREG §3.1 交叉验证）
        r["counter_td_yd"] = None
        hint_leg = r.get("leg_hint")
        if hint_leg:
            pp = ((st_data.get("legs", {}).get(hint_leg) or {}).get("pre_position")) or None
            if pp is not None:
                r["counter_td_yd"] = {"td": pp.get("tdPosition"), "yd": pp.get("ydPosition")}
        if r["window"] == "calibration":
            CAL_WINDOW.setdefault((prod, r["leg"]), []).append(r["rate_implied"])

    # 校准费率 = 分品种 × 校准窗口分腿中位（PREREG §3.2 + PREREG_addendum_v2）；离散度一并列报（审核 S3-1c）
    RATE_CAL_BY_PROD = {}
    cal_detail = {}
    prods = sorted({r["product"] for r in receipts})
    for prod in prods:
        rate_cal_prod = {}
        detail_prod = {}
        for leg in ("open", "close_today", "close_yesterday"):
            vals = CAL_WINDOW.get((prod, leg)) or []
            if vals:
                rate_cal_prod[leg] = statistics.median(vals)
                src = "calibration_window"
            elif leg == "close_yesterday":
                # 校准窗口无平昨样本。兜底=校准后开仓费率（审核 S2-3 注：此为审核后补充规则，
                # 非预注册 §3.2 原文；预注册 §3.6 仅要求"若平昨实测不同则分列"）
                rate_cal_prod[leg] = rate_cal_prod.get("open", 5.1e-5)
                src = "fallback_open"
            else:
                rate_cal_prod[leg] = None
                src = "none"
            if vals:
                disp = {"std": statistics.pstdev(vals), "range": max(vals) - min(vals)}
            else:
                disp = None
            detail_prod[leg] = {"n": len(vals), "values": vals, "rate_calibrated": rate_cal_prod[leg],
                                "dispersion": disp, "source": src}
        # 保留窗口平昨实测（审核 S2-3：平昨成交后进入校准表，与校准窗口分列）
        hy_yd_p = [r for r in receipts if r["product"] == prod and r.get("leg") == "close_yesterday"
                   and r.get("window") == "holdout"]
        if hy_yd_p:
            hy_rate = statistics.median([r["rate_implied"] for r in hy_yd_p])
            rate_cal_prod["close_yesterday"] = hy_rate
            detail_prod["close_yesterday"]["rate_holdout_measured"] = hy_rate
            detail_prod["close_yesterday"]["source"] = "holdout_measured"
            detail_prod["close_yesterday"]["holdout_n"] = len(hy_yd_p)
        # 第二/三品种（IM/RB）无校准窗口样本：用本品种全部回执自校准（PREREG_addendum_v2 §2）。
        # 口径如实标注 in_sample_self_calibrated —— 它是"水平锚"，不是独立验证；
        # 独立性由下述留一法（leave-one-out）交叉预测单独评估。
        if prod != "AG" and all(rate_cal_prod.get(l) is None for l in ("open", "close_today")):
            for leg in ("open", "close_today", "close_yesterday"):
                vals = [r["rate_implied"] for r in receipts
                        if r["product"] == prod and r.get("leg") == leg]
                if vals:
                    rate_cal_prod[leg] = statistics.median(vals)
                    detail_prod[leg].update({"n": len(vals), "values": vals,
                                             "rate_calibrated": rate_cal_prod[leg],
                                             "dispersion": {"std": statistics.pstdev(vals),
                                                            "range": max(vals) - min(vals)},
                                             "source": "in_sample_self_calibrated"})
            if rate_cal_prod.get("close_yesterday") is None:
                rate_cal_prod["close_yesterday"] = rate_cal_prod.get("open")
                detail_prod["close_yesterday"].update({
                    "rate_calibrated": rate_cal_prod["close_yesterday"], "source": "fallback_open"})
        RATE_CAL_BY_PROD[prod] = rate_cal_prod
        cal_detail[prod] = detail_prod
    # AG 兼容别名（成本区间/往返对账代码沿用）
    RATE_CAL = RATE_CAL_BY_PROD.get("AG", {})

    # 第二遍：逐笔对账表
    table = []
    for r in receipts:
        preds, notional = fee_predictions(r["price"], r["leg"], r["mult"], r["product"])
        fee = r["cost"]
        pred_fill, qtime, qsrc = pre_order_quote(r["tradeTime"], r["side"])
        slip = None
        slip_ticks = None
        if pred_fill:
            slip = (r["price"] - pred_fill) if r["side"] == "buy" else (pred_fill - r["price"])
            slip_ticks = round(slip / r["tick"], 2) if r["tick"] else None
        oq_fill, oq_time, oq_src, oq_rel = order_response_quote(r["tradeTime"], r["side"])
        slip0 = None
        slip0_ticks = None
        if oq_fill:
            slip0 = (r["price"] - oq_fill) if r["side"] == "buy" else (oq_fill - r["price"])
            slip0_ticks = round(slip0 / r["tick"], 2) if r["tick"] else None
        row = {
            "product": r["product"],
            "window": r["window"], "leg": r["leg"], "trade_day": r["trade_day"],
            "session": r["session"], "tradeTime": r["tradeTime"],
            "side": r.get("sideText") or r.get("side"), "offsetText": r.get("offsetText"),
            "volume": r["volume"], "price": r["price"], "notional": round(notional, 2),
            "fee_receipt": fee, "rate_implied_bp": round(r["rate_implied"] * 1e4, 4),
            "fee_S1_pred": preds["S1"], "err_S1_yuan": round(preds["S1"] - fee, 4),
            "err_S1_pct": round((preds["S1"] - fee) / fee * 100, 3) if fee else None,
            "fee_S2_pred": preds["S2"], "err_S2_yuan": round(preds["S2"] - fee, 4),
            "err_S2_pct": round((preds["S2"] - fee) / fee * 100, 3) if fee else None,
            "fee_CAL_pred": preds["CAL"], "err_CAL_yuan": round(preds["CAL"] - fee, 4),
            "err_CAL_pct": round((preds["CAL"] - fee) / fee * 100, 3) if fee else None,
            "leg_by_calendar": r.get("leg_by_calendar"),
            "convention_differs": r.get("convention_differs"),
            "counter_td_yd": json.dumps(r["counter_td_yd"], ensure_ascii=False) if r.get("counter_td_yd") else None,
            "bt_fill_pred": pred_fill, "quote_time": qtime, "quote_src": qsrc,
            "slippage_ticks": slip_ticks,
            "order_quote_pred": oq_fill, "order_quote_time": oq_time,
            "slippage_at_order_ticks": slip0_ticks,
            "order_quote_relation": oq_rel,
        }
        table.append(row)

    with open(os.path.join(HERE, "reconciliation_table.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(table[0].keys()))
        w.writeheader()
        w.writerows(table)

    # 往返对账（receipts 顺序配对：open → 下一笔同品种 close；按品种维护未平仓，跨品种不串配）
    roundtrips = []
    anomalies = []
    open_pending = {}
    for r in receipts:
        prod = r["product"]
        if r["offset"] == "open":
            if open_pending.get(prod) is not None:
                # 连续两笔 open：前一笔未平即被覆盖（审核 P2）——登记为异常，不与后续 close 配对。
                # 末尾在途持仓属实验中间态，不记异常。
                prev = open_pending[prod]
                anomalies.append({"type": "consecutive_open_without_close", "product": prod,
                                  "open_time": prev["tradeTime"], "open_price": prev["price"]})
            open_pending[prod] = r
        elif open_pending.get(prod) is not None:
            open_r = open_pending[prod]
            mult = open_r["mult"]
            cal_prod = RATE_CAL_BY_PROD.get(prod) or {}
            rate_cal_open = cal_prod.get("open") or 5.1e-5
            leg_close = "close_today" if open_r["trade_day"] == r["trade_day"] else "close_yesterday"
            rate_cal_close = cal_prod.get(leg_close)
            if rate_cal_close is None:
                rate_cal_close = rate_cal_open
            vol_match = (r.get("volume") == open_r.get("volume"))
            gross = (r["price"] - open_r["price"]) * mult * open_r["volume"]
            fees = open_r["cost"] + r["cost"]
            roundtrips.append({
                "product": prod,
                "open_time": open_r["tradeTime"], "open_price": open_r["price"],
                "close_time": r["tradeTime"], "close_price": r["price"],
                "hold_trade_days": f'{open_r["trade_day"]}→{r["trade_day"]}',
                "is_close_today_by_tradeday": open_r["trade_day"] == r["trade_day"],
                "close_leg": leg_close,
                "volume_match": vol_match,
                "gross_yuan": round(gross, 4), "fees_yuan": round(fees, 4),
                "net_yuan_receipt": round(gross - fees, 4),
                "net_S1_backtest": round(gross - (open_r["price"] * mult * RATE_S1["open"] + r["price"] * mult * RATE_S1[leg_close]), 4),
                "net_CAL_backtest": round(gross - (open_r["price"] * mult * rate_cal_open + r["price"] * mult * rate_cal_close), 4),
                "window": open_r["window"] if open_r["window"] == r["window"] else "cross",
                "close_rec": r,
            })
            open_pending[prod] = None

    # 保留窗口校准前后误差汇总（PREREG §3.5）；按品种过滤（外部复核整改：跨品种不混算）
    def window_errors(win, prod="AG"):
        sub = [t for t in table if t["window"] == win and t["product"] == prod]
        if not sub:
            return None
        agg = {}
        for m in ("S1", "S2", "CAL"):
            errs = [t[f"err_{m}_yuan"] for t in sub if t.get(f"err_{m}_yuan") is not None]
            pcts = [t[f"err_{m}_pct"] for t in sub if t.get(f"err_{m}_pct") is not None]
            agg[m] = {"n": len(errs),
                      "mae_yuan": round(sum(abs(e) for e in errs) / len(errs), 4) if errs else None,
                      "max_abs_yuan": round(max(abs(e) for e in errs), 4) if errs else None,
                      "mae_pct": round(sum(abs(p) for p in pcts) / len(pcts), 3) if pcts else None}
        by_sess = {}
        for sess in ("day", "night"):
            ss = [t for t in sub if t["session"] == sess]
            if ss:
                by_sess[sess] = {m: round(sum(abs(t[f"err_{m}_yuan"]) for t in ss) / len(ss), 4)
                                 for m in ("S1", "S2", "CAL")}
        return agg, by_sess

    cal_err = window_errors("calibration", "AG")
    hold_err = window_errors("holdout", "AG")
    # 分品种误差汇总（跨品种校准误差，官方任务"新增研究"要求）
    errors_by_product = {}
    for prod in prods:
        we = window_errors("holdout", prod)
        wce = window_errors("calibration", prod)
        errors_by_product[prod] = {"calibration": wce, "holdout": we}

    slips = [(t["tradeTime"], t["slippage_ticks"], t["session"], t["product"]) for t in table if t["slippage_ticks"] is not None]
    # 委托内嵌口径统计（与"下单前快照"口径并列；外部复核：该口径非 0 延迟，需按时点关系分列）
    embedded = [t for t in table if t.get("slippage_at_order_ticks") is not None]
    emb_by_rel = {}
    for t in embedded:
        emb_by_rel.setdefault(t.get("order_quote_relation") or "unknown", []).append(t["slippage_at_order_ticks"])
    slip_summary = {
        "n_with_quote": len(slips),
        "all_zero": bool(slips) and all(s[1] == 0 for s in slips),
        "max_abs_ticks": max((abs(s[1]) for s in slips), default=None),
        "detail": slips,
        "embedded": {
            "n": len(embedded),
            "n_zero": sum(1 for t in embedded if t["slippage_at_order_ticks"] == 0),
            "max_abs_ticks": max((abs(t["slippage_at_order_ticks"]) for t in embedded), default=None),
            "by_relation": {k: {"n": len(v), "values": v} for k, v in emb_by_rel.items()},
            "note": "委托响应内嵌行情口径：post=报价晚于成交（事后报价，不能证明无冲击）；"
                    "cache_hit=与下单前快照逐字段相同（柜台缓存回填）；pre=报价早于成交（可作前置基准）",
        },
    }

    # 成本区间更新（研究 A 月度价差不变，费率替换为实测往返 2×rate_cal.open；
    # 隔夜往返 = 开仓 + 平昨（若平昨实测≠开仓则分列，PREREG §3.6））
    cal_cost_rows = []
    skipped_months = []
    fee_rate_rt_meas = 2 * (RATE_CAL.get("open") or 5.1e-5)
    fee_rate_rt_overnight = (RATE_CAL.get("open") or 5.1e-5) + (RATE_CAL.get("close_yesterday") or 5.1e-5)
    roundtrip_split = abs(fee_rate_rt_overnight - fee_rate_rt_meas) > 1e-9
    fee_rate_rt_s1 = RATE_S1["open"] + RATE_S1["close_today"]
    fee_rate_rt_s2 = RATE_S2["open"] + RATE_S2["close_today"]
    mcsv = os.path.join(PRIOR, "monthly_cost.csv")
    if os.path.exists(mcsv):
        with open(mcsv, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                try:
                    notional = float(row["price_vwap"]) * MULT
                    spread = float(row["spread_cost_yuan"])
                except (KeyError, TypeError, ValueError):
                    if row.get("sess") == "all" and row.get("month") and row["month"] not in skipped_months:
                        skipped_months.append(row["month"])
                    continue
                base = {k: row[k] for k in ("month", "sess", "price_vwap", "half_spread")}

                def shift(col):
                    try:
                        return round(float(row[col]) + notional * (fee_rate_rt_meas - fee_rate_rt_s1), 4)
                    except (ValueError, TypeError):
                        return None

                def fnum(k):
                    try:
                        return float(row[k])
                    except (TypeError, ValueError):
                        return None

                meas_cost = round(spread + notional * fee_rate_rt_meas, 4)
                # 平移近似误差上界（审核 S3-5）：日度分位内嵌当日 VWAP 名义，月度常数平移的
                # 单月误差 ≤ Δrate × 15 × 当日价对月度 VWAP 的最大偏离
                pmin, pmax, pv = fnum("price_min"), fnum("price_max"), fnum("price_vwap")
                shift_bound = None
                if None not in (pmin, pmax, pv):
                    shift_bound = round((fee_rate_rt_meas - fee_rate_rt_s1) * MULT * max(pmax - pv, pv - pmin), 2)
                cal_cost_rows.append({
                    **base,
                    "notional_per_lot": round(notional, 2),
                    "fee_measured_yuan": round(notional * fee_rate_rt_meas, 4),
                    "cost_measured_yuan": meas_cost,
                    "cost_measured_bps": round(meas_cost / notional * 1e4, 3),
                    "cost_measured_overnight_yuan": round(spread + notional * fee_rate_rt_overnight, 4),
                    "cost_S1_yuan": row.get("cost_S1_yuan"), "cost_S2_yuan": row.get("cost_S2_yuan"),
                    "cost_measured_p10": shift("cost_S1_yuan_p10"),
                    "cost_measured_p50": shift("cost_S1_yuan_p50"),
                    "cost_measured_p90": shift("cost_S1_yuan_p90"),
                    "shift_bound_yuan": shift_bound,
                    "roll_valid": row.get("roll_valid"),
                })
        if cal_cost_rows:
            with open(os.path.join(HERE, "cal_cost_summary.csv"), "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=list(cal_cost_rows[0].keys()))
                w.writeheader()
                w.writerows(cal_cost_rows)

    # 结算对账自动化（PREREG §3.4；审核 S3-1d）：仅"平仓交易日无其他回执"的往返可归因
    # （外部复核 .audit5 F5 整改：结算 commission 口径实测为保留 2 位小数——RT1 的 19.9971→20
    #   恰好进位不可区分，RT2 的 17.9354→17.94 证伪"取整到元"；比对改为 2 位小数）
    settle_map = {}
    settle_sources = (glob.glob(os.path.join(HERE, "inputs", "settlements_*.json")) +
                      glob.glob(os.path.join(HERE, "evidence", "L2_recovery_settlements_*.json")))
    for f in settle_sources:
        try:
            sd = json.load(open(f, encoding="utf-8"))
            items = ((sd.get("data") or {}).get("items")
                     or ((sd.get("resp") or {}).get("data") or {}).get("items") or [])
            for it in items:
                settle_map[it.get("settleDate")] = it
        except Exception:
            continue
    settle_checks = []
    for rt in roundtrips:
        rc = rt.get("close_rec") or {}
        sd = rc.get("trade_day")
        if not sd:
            continue
        ds = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
        it = settle_map.get(ds)
        others = [x for x in receipts if x["trade_day"] == sd and x["product"] == rt["product"]
                  and x["tradeTime"] not in (rt["open_time"], rt["close_time"])]
        chk = {"product": rt["product"],
               "open_time": rt["open_time"], "close_time": rt["close_time"], "settle_date": ds,
               "clean": not others, "net_yuan_receipt": rt["net_yuan_receipt"], "fees_yuan": rt["fees_yuan"]}
        if it is None:
            chk["note"] = "结算单未生成（待该交易日结算）"
        elif chk["clean"]:
            chk["settle_dailyPnl"] = it.get("dailyPnl")
            chk["settle_commission"] = it.get("commission")
            chk["net_err_yuan"] = round(rt["net_yuan_receipt"] - (it.get("dailyPnl") or 0), 4)
            # 结算 commission = 逐笔 cost 之和保留 2 位小数（.audit5 F5 实测口径）
            chk["fees_2dp_match"] = abs(round(rt["fees_yuan"], 2) - (it.get("commission") or 0)) <= 0.005
            chk["passed"] = abs(chk["net_err_yuan"]) <= 1.0 and bool(chk["fees_2dp_match"])
        else:
            chk["note"] = "平仓交易日存在并行持仓，结算损益不可归因，仅列值"
        settle_checks.append(chk)

    # 平昨=开仓费率 假设检验（预注册 §2 基线行的直接检验，审核 S2-3；AG 口径）
    hy_yd = [r for r in receipts if r["product"] == "AG" and r.get("leg") == "close_yesterday"
             and r.get("window") == "holdout"]
    fallback_check = None
    if hy_yd:
        matches = [r["cost"] == round(r["price"] * r["mult"] * RATE_CAL["open"], 4) for r in hy_yd]
        fallback_check = {"hypothesis": "平昨=开仓费率（PREREG §2 基线行）",
                          "n": len(hy_yd), "match": matches, "all_match": all(matches)}

    # 闭环判定改按回执（外部复核 .audit5 整改：recon2 state 曾因 unparsable 误判与实际成交背离——
    # 以柜台回执为准：AG 保留窗口需同时具备 open、close_today、close_yesterday 回执）
    ag_hold = [r for r in receipts if r.get("window") == "holdout" and r.get("product") == "AG"]
    holdout_complete = bool(ag_hold) and (
        any(r["offset"] == "open" for r in ag_hold)
        and any(r.get("leg") == "close_today" for r in ag_hold)
        and any(r.get("leg") == "close_yesterday" for r in ag_hold))

    # 成功判据自动判定（PREREG §3.7；审核 S3-1e；复核 v2 R2-2 增加两道门槛）
    hold_mae_pct = (hold_err or (None, None))[0]["CAL"]["mae_pct"] if hold_err else None
    clean_chks = [c for c in settle_checks if c.get("clean") and c.get("passed") is not None]
    rt_ok = bool(clean_chks) and all(c["passed"] for c in clean_chks)
    per_trade_ok = hold_mae_pct is not None and hold_mae_pct <= 1.0
    # R2-2：平昨实测进校准后其 CAL 误差构造性恒 0，§3.7 原判据对平昨腿失明——
    # 增设 (a) 费率合理区间（防坏回执）(b) 平昨腿内部一致性（确定性检验）。
    # "平昨≠开仓"本身不是 FAIL（PREREG §3.6：按腿分列并改写预算口径），由 fallback_check 报告。
    SANITY_LO, SANITY_HI = 1e-5, 5e-4
    hold_rates = [r["rate_implied"] for r in receipts if r.get("window") == "holdout"]
    rates_sane = all(SANITY_LO <= v <= SANITY_HI for v in hold_rates) if hold_rates else None
    if hy_yd:
        _cy = [r["rate_implied"] for r in hy_yd]
        cy_consistent = (max(_cy) - min(_cy)) <= 1e-8
    else:
        cy_consistent = None

    # 分品种汇总（外部复核整改：跨品种校准误差——官方任务"新增研究"要求）
    products_summary = {}
    for prod in prods:
        sub = [t for t in table if t["product"] == prod]
        sub_hold = [t for t in sub if t["window"] == "holdout"]
        hp = errors_by_product[prod]["holdout"]
        # 留一法（leave-one-out）：每次剔除一笔回执、用其余笔中位费率预测该笔——真正独立的预测检验，
        # 对 IM/RB 这类"无校准窗口、只能自校准"的品种给出无自证偏差的误差度量。
        loo_errs, loo_rows = [], []
        prod_recs = [r for r in receipts if r["product"] == prod]
        for i, target in enumerate(prod_recs):
            # 独立预测池优先级：① 同腿其他回执（真·留一）② 同品种其他腿（跨腿检验）
            same_leg = [r for r in prod_recs if r is not target and r.get("leg") == target.get("leg")]
            pool, kind = (same_leg, "same_leg") if same_leg else \
                         ([r for r in prod_recs if r is not target], "cross_leg")
            if not pool:
                continue
            rate = statistics.median([r["rate_implied"] for r in pool])
            pred = round(target["price"] * target["mult"] * rate, 4)
            err = (pred - target["cost"]) / target["cost"] * 100 if target["cost"] else None
            loo_errs.append(abs(err))
            loo_rows.append({"tradeId": target.get("tradeId"), "leg": target.get("leg"),
                             "pool": kind, "n_pool": len(pool),
                             "rate_used_bp": round(rate * 1e4, 4), "pred": pred,
                             "actual": target["cost"], "err_pct": round(err, 4) if err is not None else None})
        products_summary[prod] = {
            "n_receipts": len(sub),
            "n_calibration": sum(1 for t in sub if t["window"] == "calibration"),
            "n_holdout": len(sub_hold),
            "contract_multiplier": MULTS.get(prod), "price_tick": TICKS.get(prod) or TICKS_FALLBACK.get(prod),
            "rates_calibrated": RATE_CAL_BY_PROD.get(prod),
            "rates_source": (cal_detail.get(prod, {}).get("open") or {}).get("source"),
            "holdout_cal_mae_pct": (hp or (None, None))[0]["CAL"]["mae_pct"] if hp else None,
            "loo_cross_mae_pct": round(sum(loo_errs) / len(loo_errs), 4) if loo_errs else None,
            "loo_detail": loo_rows,
            "sessions_observed": sorted({t["session"] for t in sub}),
        }
    if not holdout_complete:
        verdict = "PENDING"
    elif per_trade_ok and rt_ok and rates_sane and cy_consistent:
        verdict = "PASS"
    else:
        verdict = "FAIL"
    success_criteria = {
        "prereg_source": "PREREG_冻结基线.md §3.7 + 复核v2 R2-2 门槛",
        "holdout_cal_mae_pct": hold_mae_pct, "per_trade_ok_le_1pct": per_trade_ok,
        "clean_settlement_checks_passed": rt_ok, "n_clean_checks": len(clean_chks),
        "holdout_rates_sane_1e-5_5e-4": rates_sane,
        "close_yesterday_leg_consistent": cy_consistent,
        "close_yesterday_equals_open": (fallback_check or {}).get("all_match"),
        "close_yesterday_measured": fallback_check is not None,
        "holdout_complete": holdout_complete, "verdict": verdict,
    }

    result = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "prereg": "PREREG_冻结基线.md（冻结 2026-10-31 01:11:30，由输入归档 mtime 与柜台时间戳佐证；"
                  "文档 mtime 已因审核前勘误变更，见 review/复核报告_v1.md S2-1）+ PREREG_addendum_v2.md"
                  "（扩展 L5/L6 与 IM/RB，落盘即哈希）",
        "audit_fixes_applied": [
            "F1: L2_recovery 证据入账（tradeId 2148，外部复核 .audit5 发现的漏账成交）",
            "F5: 结算 commission 口径改为保留 2 位小数（RT2 17.9354→17.94 证伪取整到元）",
            "去重: (orderId, tradeTime) 主键，同单优先保留有 tradeId 的回执行",
            "跨品种: 分品种乘数/tick/校准/配对（官方任务'新增研究'要求）",
        ],
        "n_receipts": len(table),
        "n_calibration": sum(1 for t in table if t["window"] == "calibration"),
        "n_holdout": sum(1 for t in table if t["window"] == "holdout"),
        "contract_specs": {"multipliers": MULTS, "ticks": TICKS},
        "products_summary": products_summary,
        "errors_by_product": errors_by_product,
        "calibration": cal_detail,
        "holdout_close_yesterday_fallback_check": fallback_check,
        "rate_calibrated_roundtrip_bp": round(fee_rate_rt_meas * 1e4, 3),
        "rate_overnight_roundtrip_bp": round(fee_rate_rt_overnight * 1e4, 3),
        "roundtrip_split_by_close_yesterday": roundtrip_split,
        "rate_S1_roundtrip_bp": fee_rate_rt_s1 * 1e4,
        "rate_S2_roundtrip_bp": fee_rate_rt_s2 * 1e4,
        "errors": {"calibration_window": cal_err, "holdout_window": hold_err},
        "slippage": slip_summary,
        "roundtrips": roundtrips,
        "anomalies": anomalies,
        "settlement_checks": settle_checks,
        "success_criteria": success_criteria,
        "cost_interval_skipped_months": skipped_months,
        "shift_bound_worst": sorted([r for r in cal_cost_rows if r.get("shift_bound_yuan") is not None],
                                    key=lambda r: -r["shift_bound_yuan"])[:3],
        "holdout_complete": holdout_complete,
    }
    with open(os.path.join(HERE, "recon_analysis.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)

    print(json.dumps({k: result[k] for k in ("n_receipts", "n_calibration", "n_holdout",
                                             "rate_calibrated_roundtrip_bp", "holdout_complete",
                                             "products_summary")},
                     ensure_ascii=False))
    for t in table:
        print(f'{t["product"]:>3} {t["window"][:4]} {t["leg"]:15s} {t["tradeTime"]} p={t["price"]:<6} '
              f'fee={t["fee_receipt"]:<8} S1_err={t["err_S1_pct"]}% CAL_err={t["err_CAL_pct"]}%')
    for rt in roundtrips:
        print("RT", rt["open_time"], "→", rt["close_time"], "today?" , rt["is_close_today_by_tradeday"],
              "gross", rt["gross_yuan"], "fees", rt["fees_yuan"], "net", rt["net_yuan_receipt"],
              "| S1bt", rt["net_S1_backtest"], "CALbt", rt["net_CAL_backtest"])


if __name__ == "__main__":
    main()
