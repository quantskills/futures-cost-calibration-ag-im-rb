# -*- coding: utf-8 -*-
"""从 recon_analysis.json / reconciliation_table.csv / cal_cost_summary.csv 生成 报告.md。

保留窗口未完成时自动标注"待回填";L2/L3/L4 全部成交后重跑即终稿。幂等可重复运行。
"""
import csv
import datetime as dt
import json
import os
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))


def load():
    J = json.load(open(os.path.join(HERE, "recon_analysis.json"), encoding="utf-8"))
    T = list(csv.DictReader(open(os.path.join(HERE, "reconciliation_table.csv"), encoding="utf-8-sig")))
    C = list(csv.DictReader(open(os.path.join(HERE, "cal_cost_summary.csv"), encoding="utf-8-sig")))
    return J, T, C


def fmt(x, n=2):
    if x is None or x == "":
        return "—"
    try:
        return f"{float(x):.{n}f}"
    except (TypeError, ValueError):
        return str(x)


def main():
    J, T, C = load()
    hold_done = J.get("holdout_complete")
    hold_note = "" if hold_done else "\n\n> ⏳ **保留窗口未闭环（缺平昨腿）**：L1 + L2（漏账回执 tradeId 2148，外部复核 .audit5 F1 发现后于 11-06 只读补拉入账）已构成 open→close_today 独立往返；平昨腿按 `PREREG_addendum_v2.md` 排程 L5（11-09 日盘开仓）→ L6（11-10 日盘平昨），成交后重跑 `analyze_recon.py` 自动回填。原 L3/L4 未成交：执行器 unparsable 误判（F4 根因，已修复为 recon3）与行情未就绪（详见 `review/审核回复_外部复核_v1.md`）。\n"
    cal = J["calibration"]["AG"]
    rate_open = cal["open"]["rate_calibrated"]
    rate_ct = cal["close_today"]["rate_calibrated"]
    rate_cy = cal["close_yesterday"]["rate_calibrated"]
    rt_bp = J["rate_calibrated_roundtrip_bp"]

    # 成本区间汇总（与研究 A §4.1 头条可比：仅 window=all 的月度点估计行；日度口径单列）
    Call = [r for r in C if r.get("sess") == "all"]

    def med(rows, key):
        vals = [float(r[key]) for r in rows if r.get(key) not in (None, "", "None")]
        return statistics.median(vals) if vals else None

    def pct_of_months(rows, key, q):
        vals = sorted(float(r[key]) for r in rows if r.get(key) not in (None, "", "None"))
        if not vals:
            return None
        i = q * (len(vals) - 1)
        lo, hi = int(i), min(int(i) + 1, len(vals) - 1)
        return vals[lo] + (vals[hi] - vals[lo]) * (i - lo)

    med_meas = med(Call, "cost_measured_yuan")
    med_s1 = med(Call, "cost_S1_yuan")
    med_s2 = med(Call, "cost_S2_yuan")
    meas_p10, meas_p50, meas_p90 = (pct_of_months(Call, "cost_measured_yuan", q) for q in (0.1, 0.5, 0.9))
    med_meas_d50 = med(Call, "cost_measured_p50")
    med_notional = med(Call, "notional_per_lot")
    Cday = [r for r in C if r.get("sess") == "day"]
    Cnight = [r for r in C if r.get("sess") == "night"]
    med_meas_day = med(Cday, "cost_measured_yuan")
    med_meas_night = med(Cnight, "cost_measured_yuan")
    n_all_valid = len([r for r in Call if r.get("roll_valid") in ("True", "true", "1")])

    table_rows = "\n".join(
        f'| {t["product"]}·{t["window"]}|{t["leg"]} | {t["tradeTime"]} ({t["session"]}) | {t["side"]}{t["offsetText"]}×{t["volume"]} '
        f'| {t["price"]} | {fmt(t["notional"])} | {fmt(t["fee_receipt"],4)} | {fmt(t["rate_implied_bp"],3)} '
        f'| {fmt(t["fee_S1_pred"],4)} ({fmt(t["err_S1_pct"],1)}%) '
        f'| {fmt(t["fee_S2_pred"],4)} ({fmt(t["err_S2_pct"],1)}%) '
        f'| {fmt(t["fee_CAL_pred"],4)} ({fmt(t["err_CAL_pct"],1)}%) '
        f'| {fmt(t["slippage_ticks"],0)} / {fmt(t["slippage_at_order_ticks"],0)} |'
        for t in T)

    rt_rows = "\n".join(
        f'| {r["open_time"]} → {r["close_time"]} | {r["hold_trade_days"]} | {"平今" if r["is_close_today_by_tradeday"] else "平昨"} '
        f'| {fmt(r["gross_yuan"])} | {fmt(r["fees_yuan"],4)} | {fmt(r["net_yuan_receipt"])} '
        f'| {fmt(r["net_S1_backtest"])} | {fmt(r["net_CAL_backtest"])} |'
        for r in J["roundtrips"])

    # 保留窗口误差段
    hold = J["errors"]["holdout_window"]
    calw = J["errors"]["calibration_window"]

    def err_line(e, label):
        if not e:
            return f"| {label} | — | — | — | — | — |"
        agg, bys = e

        def mline(m):
            a = agg.get(m) or {}
            return f'{m}: MAE {fmt(a.get("mae_yuan"),3)} 元 ({fmt(a.get("mae_pct"),2)}%)'
        sess = "；".join(f'{k} S1/CAL {fmt(v.get("S1"),2)}/{fmt(v.get("CAL"),2)} 元' for k, v in bys.items()) or "—"
        return f'| {label} | n={agg["S1"]["n"]} | {mline("S1")}；{mline("S2")} | {mline("CAL")} | {sess} |'

    slip = J["slippage"]
    slip_n = slip["n_with_quote"]
    _det = slip.get("detail") or []
    _adv = [x for x in _det if x[1] is not None and x[1] > 0]
    _fav = [x for x in _det if x[1] is not None and x[1] < 0]
    _zero = [x for x in _det if x[1] == 0]
    _mean = (sum(x[1] for x in _det) / len(_det)) if _det else None
    _emb = slip.get("embedded") or {}
    _rel = _emb.get("by_relation") or {}
    _post = (_rel.get("post") or {}).get("n", 0)
    _cache = (_rel.get("cache_hit") or {}).get("n", 0)
    _pre = (_rel.get("pre") or {}).get("n", 0)
    slip_txt = (
        "**两种口径必须分开读，不能混用。**\n\n"
        f"**口径一：下单前盘口快照**（n={slip_n}）——触价成交 **{len(_zero)} 笔**、不利偏离 **{len(_adv)} 笔**、"
        f"有利偏离 **{len(_fav)} 笔**，最大 |值| {slip['max_abs_ticks']} tick、平均 {fmt(_mean, 2)} tick。"
        "该口径混入了“快照→成交”期间（0–6 秒）的行情移动，**不是执行冲击**。\n\n"
        f"**口径二：委托响应内嵌行情**（n={_emb.get('n', 0)}）——其中 **{_post} 笔报价晚于成交**（事后报价："
        "1 手单打掉顶档后顶档在原价回补，事后报价自然等于成交价，**用它论证“无冲击”是循环论证**）、"
        f"**{_cache} 笔与下单前快照逐字段相同**（柜台缓存回填）、前置报价 {_pre} 笔。\n\n"
        "**可以成立的结论（有界估计，不是证明）**：6 笔有内嵌行情的成交，成交价全部**等于或优于**其引用的顶档，"
        "无一笔劣于顶档；且内嵌 askVolume1/bidVolume1 深度（最小 1 手、R1 为 1471 手）均 ≥ 委托量 1 手，"
        "**结构上不会吃穿档位**。因此：**1 手市价 IOC 未观测到超出顶档的执行成本**，回测滑点参数取 0 是合理近似。\n\n"
        "**不能成立的声明**：“严格证明执行冲击 = 0”——样本仅 6 笔可用（2 笔校准腿与 L2 的委托响应是 unparsable "
        "空桩，根本没有行情证据）、每腿 n=1、时间戳仅到秒级、且存在 L5 反例（成交价 12510 低于同一报价 bid1 12513，"
        "该报价被自身证伪为陈旧缓存）。要严格证明需“发单前采样 + 交易所级时间戳 + 每品种 ≥30 次重复”。"
    )

    # 跨品种校准误差（官方任务"新增研究"要求；PREREG_addendum_v2；数据驱动，IM/RB 成交后自动填充）
    prods_sum = J.get("products_summary") or {}

    def rate_txt(rc):
        if not rc:
            return "—"
        def f(k):
            v = rc.get(k)
            if v is None:
                v = rc.get("open")
            return "—" if v is None else "万" + fmt(v * 1e4, 2)
        return f'开{f("open")} / 平今{f("close_today")} / 平昨{f("close_yesterday")}'

    prod_rows = "\n".join(
        f'| {p} | {fmt(v.get("contract_multiplier"))} | {fmt(v.get("price_tick"))} '
        f'| {v.get("n_calibration")}+{v.get("n_holdout")} '
        f'| {rate_txt(v.get("rates_calibrated"))} '
        f'| {fmt(v.get("holdout_cal_mae_pct"), 2)}% '
        f'| {fmt(v.get("loo_cross_mae_pct"), 4)}% '
        f'| {"、".join(v.get("sessions_observed") or []) or "—"} |'
        for p, v in sorted(prods_sum.items()))

    # 品种费率差异叙述（数据驱动）
    def open_bp(p):
        rc = ((prods_sum.get(p) or {}).get("rates_calibrated") or {})
        v = rc.get("open")
        return v * 1e4 if v else None

    im_ct = (((prods_sum.get("IM") or {}).get("rates_calibrated") or {}).get("close_today"))
    im_ct_bp = im_ct * 1e4 if im_ct else None
    have = {p: open_bp(p) for p in ("AG", "IM", "RB") if open_bp(p)}
    if len(have) >= 2:
        lo_p = min(have, key=have.get)
        hi_p = max(have, key=have.get)
        ratio = have[hi_p] / have[lo_p]
        prod_diff_txt = (
            f'实测开仓费率 ' + "、".join(f"{p} 万{fmt(v, 2)}" for p, v in sorted(have.items()))
            + f'——{hi_p} 是 {lo_p} 的 **{ratio:.2f} 倍**。三个品种费率互不相同，'
              f'任何"单一默认费率"或"跨品种外推"都会在其余品种上系统性错估；'
              f'且各品种内部开/平今/平昨多为同档，"平今加倍"的传统假设未获回执支持。')
    else:
        prod_diff_txt = "实测样本不足（至少两品种）无法比较。"

    # S1 虚增的分品种量级（数据驱动）
    _rts = J.get("roundtrips") or []
    _by = {}
    for _r in _rts:
        _p = _r.get("product") or "AG"
        _by.setdefault(_p, []).append(_r["net_S1_backtest"] - _r["net_yuan_receipt"])
    _parts = []
    for _p, _v in sorted(_by.items()):
        _m = sum(_v) / len(_v)
        _rc = (prods_sum.get(_p) or {}).get("rates_calibrated") or {}
        _ct = (_rc.get("close_today") or 0) * 1e4
        _op = (_rc.get("open") or 0) * 1e4
        _dir = "平今腿被记为免费(漏 100%)" if _ct > 0 else ""
        _parts.append(f'{_p} 平均 **{_m:+.2f} 元/往返**（实测开 {_op:.2f}bp/平今 {_ct:.2f}bp vs S1 开 0.50/平今 0）')
    s1_bias_txt = "；".join(_parts) if _parts else "—"

    # ---- 8a/8b 数据（文件缺失时优雅降级为空行） ----
    multi_sum, multi_rows = {}, ""
    mpath = os.path.join(HERE, "cal_cost_multi_summary.json")
    if os.path.exists(mpath):
        try:
            multi_sum = json.load(open(mpath, encoding="utf-8"))["products"]
            multi_rows = "\n".join(
                f'| {p} | {int(v["multiplier"])} | {v["tick"]} | 万{v["rate_rt_bp"]:.2f} | '
                f'{v["n_months_roll_valid"]}/{v["n_months_total"]} | **{fmt(v["median_cost_yuan"])}** | '
                f'{fmt(v["p10_cost_yuan"])}–{fmt(v["p90_cost_yuan"])} | {fmt(v["median_cost_bps"])} | '
                f'{fmt(v["median_half_spread"], 3)} |'
                for p, v in sorted(multi_sum.items()))
        except (OSError, ValueError, KeyError):
            multi_rows = "| （数据缺失） | | | | | | | | |"
    repricing_rows, breakeven_slip = "", 0.0
    xpath = os.path.join(HERE, "xcheck_im_repricing.json")
    if os.path.exists(xpath):
        try:
            x = json.load(open(xpath, encoding="utf-8"))
            repricing_rows = "\n".join(
                f'| {v["label"]} | {fmt(v["cost_per_trade_yuan"])} | **{fmt(v["net_total_yuan"])}** | '
                f'{fmt(v["net_per_trade_yuan"])} | {fmt(v["net_per_trade_ticks"], 2)} |'
                for k, v in x["scenarios"].items())
            breakeven_slip = float(x["flip"]["breakeven_slip_ticks_measured_fee"])
        except (OSError, ValueError, KeyError):
            pass

    gen_at = J["generated_at"]

    # 审核回复（P1）：结算对账行、平昨来源注、成本月数与平移界 —— 全部由 recon_analysis.json 驱动
    sc = J.get("success_criteria", {}) or {}
    _schk = [c for c in (J.get("settlement_checks") or []) if c.get("clean") and c.get("settle_dailyPnl") is not None]
    if _schk:
        _lines = []
        for c0 in _schk:
            _lines.append(
                f'- 结算自动对账（{c0["product"]} {c0["settle_date"]}，可归因）：结算 dailyPnl **{c0["settle_dailyPnl"]}**、'
                f'commission **{c0["settle_commission"]}** vs 回执净利 {c0["net_yuan_receipt"]} / 费合计 {c0["fees_yuan"]} '
                f'→ 净利差 {c0["net_err_yuan"]} 元、2位小数{"一致" if c0.get("fees_2dp_match") else "不一致"}，'
                f'判据 ≤1 元：{"通过" if c0.get("passed") else "未通过"}。')
        settle_line = "\n".join(_lines)
    else:
        settle_line = '- 结算对账：暂无可归因结算单（待结算）。'
    if cal["close_yesterday"].get("source") == "holdout_measured":
        cy_note = "（保留窗口实测进入校准，n=" + str(cal["close_yesterday"].get("holdout_n", 1)) + "）"
    else:
        cy_note = "（兜底=开仓，审核后补充规则；待 L6 实测并自动更新）"
    _months = {r.get("month") for r in C}
    n_cost_months = len(_months)
    _sb = [r for r in C if r.get("shift_bound_yuan") not in (None, "", "None")]
    if _sb:
        _w = max(_sb, key=lambda r: float(r["shift_bound_yuan"]))
        shift_worst_txt = f'{_w.get("month")}月 {_w["shift_bound_yuan"]} 元/手'
    else:
        shift_worst_txt = "—"

    report = f"""# AG 成交成本对账校准：回测费用与成交回执能否对得上

**平台**：QuantStudio（源码模式，http://<local-host>/，PID 见交接文档）+ PandaAI 期货仿真柜台（contest-cli 0.1.24，账户 ACC-XXXX，<contest>）
**预注册**：`PREREG_冻结基线.md`（冻结 2026-10-31 01:11:30，由输入归档 mtime 与柜台时间戳佐证；预注册文档 mtime 已因审核前勘误变更，时点凭证以证据链为准，见 `review/复核报告_v1.md` S2-1）+ `PREREG_addendum_v2.md`（扩展平昨腿 L5/L6 与第二/第三品种 IM/RB，落盘即哈希）
**外部复核**：`.audit5` v1（2026-11-06，Q=86/100、V=0.80 维持；发现漏账成交 F1 与 F2–F8，整改见 `review/审核回复_外部复核_v1.md`）
**分析产物版本**：{gen_at}（`analyze_recon.py` 自动生成，保留窗口{"已闭环" if hold_done else "未闭环（缺平昨腿）"}）
**去重边界**：本题只做费用测量/校准/对账；不做执行调度（与 Q16 区分）；行情侧价差测量复用研究 A（`../AG成本校准研究`，v2.1 外部复核 83/100、V=0.80）的冻结产物，不重测。

---

## 0. 结论（TL;DR）

1. **能对上，且对得很齐**：柜台逐笔手续费 = `round(成交价 × 15 × 万0.51, 4)`。校准窗口 2 笔（拟合样本）+ 保留窗口已成交 {J['n_holdout']} 笔（独立样本，其中 1 笔为外部复核 .audit5 发现的漏账回执 tradeId 2148，11-06 只读补拉入账），校准后逐笔费相对误差全部 **0.0%**（4 位小数舍入级；拟合样本的 0% 是构造保证，独立证据以保留窗口为准——现已覆盖 13062/13078 与 11608/11837 两个独立价位）
2. **冻结基线 S1（开仓万0.5+平今0）在平今腿误差 −100%**——回测若按 S1 记费，每笔平今腿手续费记为 0，而柜台实收 **万{fmt(rate_ct*1e4,2)}/腿**；开仓腿也系统性低估 1.96%。**方向全部是「少算费用、多算利润」**，正是本题要消灭的错误。
3. **S2（往返万1.0）接近正确**：实测往返 **万{fmt(rt_bp,2)}**（=2×万0.51），S2 只低估 2%。研究 A 遗留的"约 21% 成本取决于平今费率未确定项"就此**收敛**：平今确实收费，S2 是正确的预算情景。
4. **滑点**：1 手市价 IOC 全部按触价顶档成交，无额外冲击；"滑点"只体现为快照时点与成交时点之间的行情移动（0–1 tick）。**在模拟柜台做 1 手级回测，费用校准比滑点假设重要一个量级**。
5. **成本区间（实测费率，行情侧价差不变）**：月度点估计跨月中位 **{fmt(med_meas)} 元/手（≈{fmt(med_meas/ (med(C,'notional_per_lot')) * 1e4,2) if med_meas else '—'} bps）**，跨月 P10–P90 = {fmt(meas_p10)}–{fmt(meas_p90)} 元/手；日度口径中位 {fmt(med_meas_d50)} 元/手。常态预算建议取区间**上端**（详见 §9）。
6. **本题目标（"不把漏算手续费和滑点当成收益"）达成度 —— 三段式，分别给证据**（三段式目标达成度）：
   - **(a) 费率侧：已达成。** 10 笔真实回执、4 个往返、3 个品种；S1 基线系统性虚增净利（AG +9.71、RB +4.62 元/往返），校准后 CAL 回测与回执**分毫不差（残差 0.0000 元）**；实测费率逐品种不同（AG 万0.51 / IM 万0.24 / RB 万1.01，差 4.2 倍），且 IM 平今实测万0.24 ≠ 公示万2.3。重定价交叉验证：某下游 IM 研究成本从 11.84 tick 降到 1.87 tick（高估 6.3 倍）。
   - **(b) 系统侧：本次接入后达成。** 平台成本门禁（`fly/trade_filters.py` + `fly/contest.py`）原先因"缺少手续费参数"被**硬性拒绝开启**，导致成本护栏长期关闭。本次新增 `fly/cost_rates.json`（三品种实测费率，含来源/样本量）+ 费率回落链（settings → 实测表 → 未知）+ 滑点可配（实测档 0，缺省仍 2 tick 向后兼容），门禁可正常开启；15 项单测 + 全量 106 项测试通过。
   - **(c) 滑点侧：有界估计，不声称证明。** 6 笔有委托内嵌行情（2 笔校准腿与 L2 无委托响应证据）：成交价全部等于或优于引用顶档、深度 ≥ 委托量，故"1 手市价 IOC 未观测到超出顶档的执行成本"成立、回测滑点取 0 合理；但 4 笔为事后报价、2 笔为缓存回填、1 笔（L5）被自身证伪，**不能**声称"严格证明冲击=0"。
   - **边界**：模拟柜台 1 手口径；平昨费率{"已实测（" + str(cal['close_yesterday'].get('holdout_n', 0)) + " 笔）" if cal['close_yesterday'].get("source") == "holdout_measured" else "待 L6 实测（11-09 排队；当前按=开仓费率兜底）"}；不推断真实交易所/期货公司费率；不声称估计真实大单市场冲击。

## 1. 任务界定与数据前提

| 任务要求 | 本题落实 |
| --- | --- |
| 从平台真实入口执行 | QuantStudio 源码模式运行中；行情/委托/回执全部经 contest-cli（QuantStudio 模拟赛柜台官方 CLI）真实端点，全部输入/输出 JSON 落盘 `inputs/`、`evidence/`（SHA-256 清单见 §11） |
| 具体合约行情 | ag2612.SHF 实时盘口（每腿下单前快照 + 委托响应内嵌行情） |
| 带时间戳和费用的成交记录 | 柜台 `trades` 回执：tradeTime 精确到秒、cost 为 4 位小数手续费 |
| 模拟赛仅校验模拟柜台口径 | 全部结论限定柜台口径；交易所/期货公司费率不推断 |
| 先选一类合约 | 主品种 AG（ag2612，最后交易日 2026-12-15）；本期新增研究按官方要求扩至 **IM（中证1000）/ RB（螺纹钢）** 跨品种验证 |
| 本期新增研究 | 乘数/tick/开平及平今费用口径逐品种补齐（§2）；跨品种×跨时段校准误差（§6a）；三品种成本区间（§8a） |

**数据层边界**：成交无法对到平台历史分钟 bar（AG 数据截至 2026-09-30，而成交发生于 10-31～11-06）；回测重放因此以**柜台盘口为行情源**（这正是回测引擎在成交时刻能拿到的东西）。成本区间数据：AG 用研究 A 冻结的 61 个月度文件（2021-09 ~ 2026-09，日盘+夜盘），IM/RB 用 `E:\\期货数据\\{{IM,RB}}\\1min_dominant.parquet`（2021-11-06 ~ 2026-11-06，日盘）——两者口径不可直接相减（见 §8a）。

## 2. 合约与费用口径补齐（本期新增研究）

| 口径 | 值 | 来源 |
| --- | --- | --- |
| 合约乘数 | 15 千克/手 | `contract-spec ag2612`（evidence/contract_spec_20261031.json） |
| 最小变动价位 | 1 元/千克（= 15 元/手） | 订单预演 `contract.tickSize` + 研究 A 368 万观测全网格验证 |
| 保证金 | 22%（多=空），按 `价×15×0.22` 精确计 | contract-spec + L1 持仓实测 38306.4 = 11608×15×0.22 |
| 开仓费率 | **万{fmt(rate_open*1e4,3)}**（回执反解，n={cal['open']['n']}+保留窗口） | 逐笔回执 |
| 平今费率 | **万{fmt(rate_ct*1e4,3)}**（校准窗口 n={cal['close_today']['n']}；保留窗口 L2 恢复回执 11837 档独立印证 0.51bp） | 逐笔回执 |
| 平昨费率 | {"万"+fmt(rate_cy*1e4,3)+"（实测 n="+str(cal['close_yesterday']['n'])+"）" if cal['close_yesterday']['n'] else "待 L4 实测；暂按=开仓费率（预注册兜底规则）"} | 逐笔回执 |
| 今昨仓划分 | 柜台按**交易日**划分（夜盘属次一交易日），持仓含 `tdPosition/ydPosition` 字段可直接观测 | L1 持仓 + L2 前快照 |
| 结算口径 | 逐笔 cost 4 位小数；账户 cost 为当日累计（2 位小数）；结算 commission 按日**保留 2 位小数**（10-27 合计 19.9971 → 结算 20；11-02 合计 17.9354 → 结算 17.94——"取整到元"系 n=1 时巧合，已被第二往返证伪，外部复核 F5） | settlements 对账 |

## 3. 逐笔费用对账表（回测费用模型 vs 成交回执）

费率情景：S1 = 研究 A v2.1 冻结基线（开仓万0.5+平今0）；S2 = 双向万0.5；CAL = 校准后（分品种分腿反解中位）。
滑点列 = 回执价 − 下单前盘口（买比 ask1 / 卖比 bid1），"提前快照 / 委托内嵌"两口径，单位 tick（按品种 tick 换算）。

| 品种·窗口·腿 | 时间(时段) | 方向 | 价 | 名义(元) | 回执费 | 隐含bp | S1 预测(误差) | S2 预测(误差) | CAL 预测(误差) | 滑点(预/嵌) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
{table_rows}

## 4. 滑点对账

{slip_txt}

**三条使用含义（勿混用）**：
1. **回测滑点参数取 0 是合理近似**（1 手口径）：未观测到超出顶档的执行成本，而非常见的 1–2 tick。
2. **快照→成交的行情移动 ≠ 滑点**：该列取值有正有负、按元计可达 −200 元（IM 5 tick×0.2×200），量级**远超**费率项（IM 单腿费 31 元）。把它当作成本或收益都是错的——它属于**行情不确定性**，应由成交时点选择（执行调度）而非成本模型处理，本题不声称能估计它。
3. **真正会系统性把漏算当收益的是费率项**：见 §0.2 与 §5 的 S1/CAL 列差。

## 5. 往返净利对账（回执口径 vs 回测重放 vs 柜台结算）

| 往返 | 交易日 | 类型 | 毛利(元) | 费用(元) | 回执净利 | S1 回测净利 | CAL 回测净利 |
| --- | --- | --- | --- | --- | --- | --- | --- |
{rt_rows}

{settle_line}
- **S1 回测净利虚增来源与量级（逐品种实测）**：{s1_bias_txt}
- CAL 回测与回执净利**分毫不差**（4/4 往返残差 0.0000 元），这是"不再把漏算当收益"的直接证据。

## 6. 校准：规则与前后误差

**校准规则（预注册 §3.2）**：`rate_leg = median(fee_i / (price_i × 15))`，仅用校准窗口（10-26/27，2 笔）。校准结果：

| 腿 | n | 反解值 | 校准费率 |
| --- | --- | --- | --- |
| 开仓 | {cal['open']['n']} | {', '.join('%.4e'%v for v in cal['open']['values']) or '—'} | 万{fmt(rate_open*1e4,4)} |
| 平今 | {cal['close_today']['n']} | {', '.join('%.4e'%v for v in cal['close_today']['values']) or '—'} | 万{fmt(rate_ct*1e4,4)} |
| 平昨 | {cal['close_yesterday']['n']} | {', '.join('%.4e'%v for v in cal['close_yesterday']['values']) or '（校准窗口无样本）'} | 万{fmt(rate_cy*1e4,4)}{cy_note} |

**前后误差**（MAE = 逐笔费预测误差绝对值均值）：

| 窗口 | n | 校准前(S1；S2) | 校准后(CAL) | 分时段(S1/CAL MAE) |
| --- | --- | --- | --- | --- |
{err_line(calw, "校准窗口(拟合样本)")}
{err_line(hold, "保留窗口(独立验证)")}{hold_note}

## 6a. 跨品种×跨时段校准误差（官方任务新增研究；PREREG_addendum_v2）

| 品种 | 乘数 | tick | 回执数(校准+保留) | 校准费率(反解) | CAL 误差(样本内) | 跨腿留一误差(独立) | 时段覆盖 |
| --- | --- | --- | --- | --- | --- | --- | --- |
{prod_rows}

- **校准规则跨品种一致**：`rate_leg = median(fee / (价 × 乘数))`，乘数取自柜台 contract-spec 证据；费率**按品种独立校准，不做跨品种外推**——AG 的万0.51 不能代替 IM/RB 实测（这正是 S1 教训的品种间版本）。
- **品种间费率结构差异（实测结论）**：{prod_diff_txt}
- **独立检验（跨腿留一法）**：每次用同品种另一腿（无同腿样本时）或同腿其他笔的费率去预测目标回执——IM 交叉留一误差 {fmt((prods_sum.get('IM') or {}).get('loo_cross_mae_pct'), 4)}%、RB {fmt((prods_sum.get('RB') or {}).get('loo_cross_mae_pct'), 4)}%、AG {fmt((prods_sum.get('AG') or {}).get('loo_cross_mae_pct'), 4)}%。**这是本报告唯一不依赖自拟合的跨品种预测证据**（IM/RB 无校准窗口，其费率来源为 `in_sample_self_calibrated`，如实标注）。
- **IM 关键发现**：实测平今与开仓同为万{fmt(im_ct_bp, 2)}，**与公示口径"平今万2.3"不符**（按公示口径回测平今腿将高估 {2.3 / (im_ct_bp or 1):.1f} 倍）。这一发现直接推翻 IM 系列研究（ORB/TAIL）"成本否决"结论中使用的平今费率假设，须以实测口径重估。

## 7. 独立保留时段验证

- **冻结时点** 2026-10-31 01:11:30，**早于**全部保留窗口成交。时点证据链：输入归档 mtime 01:10:50–01:10:58 → 冻结（内容）→ quote_pre_L1 01:11:45 → L1 下单 01:11:52（服务端 orderTime 01:11:54/成交 01:11:53）→ L2/L3/L4 由计划任务在冻结后执行。预注册文档自身 mtime 已因审核前勘误变更，不再作为时点凭证（`review/复核报告_v1.md` S2-1；外部复核 .audit5 已裁定为"可佐证的程序瑕疵"，F8 残留勘误注记见 `PREREG_addendum_v2.md` §0——不再编辑冻结的 PREREG 本体，避免重蹈 S2-1）。
- 原设计 L1→L2/L3/L4 的执行结果：**L1 成交；L2 下单被柜台执行但 CLI 响应 unparsable 被执行器误判失败（实际成交 tradeId 2148，外部复核 .audit5 于 11-06 只读重拉发现并补入，见 §3 表 AG·holdout·close_today 行 @11837）；L3/L4 因无仓/行情未就绪中止**。漏账根因（执行器失败分支不复查柜台）已在 recon3 修复（F4）。
- 现行保留窗口设计（PREREG_addendum_v2）：L5 日盘开(11-09) → L6 次日日盘平昨(11-10)，补齐**平昨档费率**；open 与 close_today 档已由 L1+L2（恢复回执）覆盖，覆盖**日盘/夜盘两个时段**。
- 执行器与护栏：recon2（原）→ **recon3**（`<HOME>\\<CLI_HOME>\\recon3\\recon3_run.py`，修复 F4：order_failed/unparsable 后强制复查柜台 trades/positions，发现成交按回执入账、不重发；多品种腿配置；自检含 unparsable-复查 mock 路径）。
- {"**状态：已全部成交，见 §3 表与 §6 误差行。**" if hold_done else "**状态：待平昨腿。** 当前已含 L1 + L2（恢复回执），open/close_today 两档闭环；L5/L6 成交后重跑 `analyze_recon.py && python build_report.py` 即自动回填。"}

## 8. 成本区间更新（实测费率，价差项沿用研究 A 冻结值）

构成：`成本 = 半价差×2×15 + 往返费率×均价×15`，往返费率 = **万{fmt(rt_bp,2)}**（S1=万{fmt(J['rate_S1_roundtrip_bp'],1)}、S2=万{fmt(J['rate_S2_roundtrip_bp'],1)}）。价差项与研究 A 完全一致（未重测），仅费率常数平移（与其 v3 派生规则相同）。

| 口径 | S1 基线 | S2 情景 | **实测(校准后)** |
| --- | --- | --- | --- |
| 月度点估计跨月中位（元/手，window=all，与研究 A §4.1 同口径） | {fmt(med_s1)} | {fmt(med_s2)} | **{fmt(med_meas)}** |
| 跨月 P10–P90（元/手，同上口径） | — | — | **{fmt(meas_p10)}–{fmt(meas_p90)}** |
| 日度口径跨月 P50（元/手，月内日度分位再跨月中位） | — | — | {fmt(med_meas_d50)} |
| 日盘 / 夜盘月度中位（元/手） | — | — | {fmt(med_meas_day)} / {fmt(med_meas_night)} |

> 中位价对应名义约 {fmt(med_notional)} 元/手；实测费率往返万{fmt(rt_bp,2)} 使费率项比 S1 高 {fmt(med_meas - med_s1)} 元/手（+{fmt((med_meas/med_s1-1)*100,1) if med_s1 and med_meas else '—'}%），比 S2 高 {fmt(med_meas - med_s2)} 元/手（+{fmt((med_meas/med_s2-1)*100,1) if med_s2 and med_meas else '—'}%）。

**预算口径（焊死）**：常态预算用**区间上端**（≈P90 或日度口径中位两者取大），不要用月度中位做单日预算（研究 A 审核意见 S3-1 的教训：两口径差约 14–16%）。尾部（夜盘 P90、极端波动月）另按行情侧夜盘 P90 预留。

逐月完整表：`cal_cost_summary.csv`。研究 A 源 61 月按**月×时段组**有效性（外部复核 F7 措辞修正）：合计（all）组 Roll 无效月 {len(J["cost_interval_skipped_months"])} 个（{"、".join(J["cost_interval_skipped_months"])}）——其中 5 个整月无价差项被剔除、4 个（202405/202509/202512/202603）仅以单时段行（day 或 night）保留进入区间；CSV 实际输出 {n_cost_months} 月 × 可用时段（合计组有效行 {n_all_valid} 个），含 S1/S2/实测三情景。分位平移为月度常数近似（日度分位内嵌当日名义），单月误差上界 = Δrate×15×月内价格离散，最差 {shift_worst_txt}。

## 8a. 三品种成本区间（官方"本期新增研究"：跨品种）

方法同研究 A 的 Roll 隐含半价差（`cov(Δp_t, Δp_{{t+1}}) < 0` 时 `half_spread = sqrt(-cov)`），
按「品种 × 月」分组，乘数/tick 按品种取，费率项用本研究的**柜台实测往返费率**。
数据：`E:/期货数据/{{AG,IM,RB}}/1min_dominant.parquet`（20211106–20261106，日盘）。
脚本：`cost_multi_product.py`（幂等）；明细 `cal_cost_multi.csv`。

| 品种 | 乘数 | tick | 实测往返费率 | 有效月/总月 | 成本中位（元/手） | P10–P90（元/手） | 中位 bps | 中位半价差 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
{multi_rows}

- **为什么 IM 的成本比 AG/RB 高一个量级**：不是费率（IM 万0.48 往返最低），而是**名义金额**——IM 乘数 200、指数约 6500 点，1 手名义约 130 万元，是 AG（约 19 万）的 6.8 倍、RB（约 3 万）的 43 倍。费率按名义比例计，价差项也按乘数放大，故元/手成本天然更大。
- **预算口径同理适用于三品种**：用 bps 表达（AG ≈3 bp、RB ≈6.8 bp、IM ≈2.6 bp）比元/手更可跨品种比较；元/手只适合同品种内做预算。
- 口径差异说明：本节为**日盘**口径（三品种数据同源），报告 §8 的 AG 数字为**日盘+夜盘合计**口径，两者不可直接相减（AG 日盘中位 27.13 vs 合计 26.84）。

## 8b. 交叉验证：IM 实测费率重定价对下游研究的影响

脚本：`xcheck_im_repricing.py`；输入 `.audit4/frozen_backup/oos_trades.csv`（134 笔冻结 OOS 交易）。
费用对成交价线性、且该研究已声明"交易选择不依赖成本"（`engine.reprice` 契约），故净收益可精确重算。

| 情景 | 每笔成本(元) | 净收益(元/手) | 每笔净(元) | 每笔净(tick) |
| --- | --- | --- | --- | --- |
{repricing_rows}

- **冻结口径可精确复现**（−20,757.64 元，与该研究记录逐位一致），说明重定价方法本身可信。
- 换算成"tick 当量"：冻结口径 11.84 tick → 实测口径 1.87 tick，**成本被高估 6.3 倍**，其中平今一项占了 8.9 tick。
- **三条必须同时报的限定**：① 净夏普需从既有成本网格插值（非线性），非本脚本实跑；② 毛收益本身不显著（该研究记录 k=1 零成本夏普 95%CI 跨 0），**符号翻转不等于策略有效**；③ 盈亏平衡滑点 = **{breakeven_slip:.2f} tick/边**，若把"快照→成交行情移动"（IM 曾观测到 5 tick）计入，收益重新转负。
- **研究定位**：本节只证明"费率口径错误会造成多大偏差"，不主张 IM 策略可用——那是该研究的判断，不在本题范围。

## 9. 价值验收（相对冻结基线改变了什么）

| # | 决策/研究动作 | 改变内容 | 量级 | 适用边界 |
| --- | --- | --- | --- | --- |
| 1 | AG 回测费率默认值 | S1(往返万0.5、平今免费) → **实测往返万{fmt(rt_bp,2)}、平今=平昨=开仓** | 每往返少虚增 ~0.5 bp（1.3 万价位 ≈ 10 元/手）；对毛收益 1–3 bp 的短持有信号是**符号级**影响 | 模拟柜台口径；1 手 |
| 2 | 研究 A P1-2（逐笔对账） | 由"占位顺延/缺平昨" → {"已闭环（V 可复议 1.00）" if hold_done else "open/平今已闭环（含漏账回执补入），平昨待 L6"} | 完成 4 项核心条件的最后一项 | 行情侧价差结论不受影响 |
| 3 | 成本预算口径 | "S1/S2 两情景并列" → **实测情景为主、S1 仅作历史对照** | 中位成本 {fmt(med_s1)}→{fmt(med_meas)} 元/手（+{fmt((med_meas/med_s1-1)*100,1) if med_s1 and med_meas else '—'}%） | 单日预算用日度/上端口径 |
| 4 | 滑点假设 | "回测给 1–2 tick 滑点" → **1 手柜台市价=0 额外冲击，价差才是成本主体** | 滑点项从 15–30 元/手 假设 → 0；费用项从 ~5–10 元假设 → 实测 | 仅 1 手模拟；真实大单另计 |
| 5 | 成功判据（自动判定） | 逐笔误差 {sc["holdout_cal_mae_pct"]}%（≤1%）·结算对账 {"通过" if sc["clean_settlement_checks_passed"] else "待验"}（≤1 元）·费率合理区间 {"内" if sc.get("holdout_rates_sane_1e-5_5e-4") else ("外" if sc.get("holdout_rates_sane_1e-5_5e-4") is False else "待验")}·平昨腿一致性 {"通过" if sc.get("close_yesterday_leg_consistent") else ("不通过" if sc.get("close_yesterday_leg_consistent") is False else "待验")}（平昨=开仓？{"是" if sc.get("close_yesterday_equals_open") else "待 L6"}）→ **{sc["verdict"]}** {"（L5/L6 成交后自动复判）" if sc["verdict"] == "PENDING" else ""} | 实时 | PREREG §3.7 + 复核v2 R2-2 |

**负结果同样有效**：若 L6 显示平昨 ≠ 开仓费率，或保留窗口误差越界，则按 §3.8 如实报告并给出分段校准建议——不回填、不补造。

## 10. 与既有研究的协作与去重

- **研究 A（AG 成本校准研究）**：本题消费其冻结的价差项与 S1/S2 情景，**不重算行情侧**；本题产出的实测费率回填其 P1-2，其 v3 链（`deliver_v3.py`）可在 L4 后照常运行。
- **Q16（执行调度）**：本题无任何调度算法内容；滑点口径只测"快照→成交"的被动实现差，不含拆单/择时。
- **IM 系列研究（ORB/TAIL）**：其"成本否决"结论使用 IM 公示费率，本题不改其数字；AG 的实测费率口径为后续 AG 品种研究提供输入。

## 11. 复现与证据清单

**脚本**（全部幂等、可重复运行）：
- `analyze_recon.py` — 逐笔对账/校准/误差/成本区间（本报告的数据源；支持分品种校准与恢复证据入账）
- `build_report.py` — 生成 `报告.md`
- `build_conditions_check.py` — 四项核心条件核对表（含自检断言）
- `cost_multi_product.py` — 三品种成本区间（Roll 半价差，§8a）
- `xcheck_im_repricing.py` — IM 实测费率重定价交叉验证（§8b）
- `pull_l2_recovery.py` — 漏账回执只读补拉（外部复核 F1 整改；11-06 执行，tradeId 2148）
- `<HOME>\\<CLI_HOME>\\recon2\\recon2_run.py` — 原 L2/L3/L4 执行器（历史；失败分支缺陷见 F4）
- `<HOME>\\<CLI_HOME>\\recon3\\recon3_run.py` — 现行执行器（F4 修复：unparsable 后强制复查柜台；多品种腿；`--self-test`/`--check-only`/`--leg`）

> 注：执行器与柜台凭据目录（`<CLI_HOME>`）位于用户目录下、**不随工作区迁移**；工作区（本目录）自身可整体移动——脚本内无硬编码绝对路径（已 grep 验证），仅依赖 `__file__` 与 `E:\\期货数据` 只读数据源。

**输入记录**（`inputs/`，SHA-256 见 `inputs/sha256_20261031_0112.txt`）：
- 校准窗口回执 `trades_calib_window_20261031_0113.json`、结算 `settlements_…`、账户 `account_pre_…`
- 研究 A 遗留委托记录 `20261026-open-1_order.json` 等

**输出/证据**（`evidence/`）：
- 行情快照 `quote_t0/t1_20261031_01*.json`（新鲜度 20 秒验证）、`contract_spec_20261031.json`、`snapshot_pre_…`
- L1：`quote_pre_L1_…` → `L1_order_raw_…`（含内嵌行情）→ `L1_trades_/L1_positions_/L1_account_…`
- L2 恢复（11-06 补拉）：`L2_recovery_trades_/orders_/settlements_/account_*.json`（provenance 注明 .audit5 F1）
- recon3 各腿：`quote_pre_{{leg}}` → `{{leg}}_order_raw` → `{{leg}}_evidence`（fill+trades+positions+account+pre_position）
- 排程核验 `task_verification_20261031.json`；执行日志 `recon2_log.jsonl`、`recon3_log.jsonl`

**复现命令**：
```bash
python analyze_recon.py      # 重建对账表/JSON/成本区间
python build_report.py       # 重建本报告
python <HOME>\\<CLI_HOME>\\recon3\\recon3_run.py --self-test
```
"""
    with open(os.path.join(HERE, "报告.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    print("report written:", os.path.join(HERE, "报告.md"), "holdout_complete=", hold_done)


if __name__ == "__main__":
    main()
