# -*- coding: utf-8 -*-
"""av7: 独立复算（不 import 被审代码）。

从归档回执 JSON 独立重算：
  R1 逐笔隐含费率与公式命中（round(价×乘数×rate,4)）
  R2 交易日口径分腿（含 L6 周五夜盘=平昨的关键判定）
  R3 五个往返净利与 CAL/S1 回测净利
  R4 结算对账（2 个已归因 + 3 个待结算）
  R5 跨腿留一法误差（分品种）
对照被审产物 recon_analysis.json / reconciliation_table.csv 逐项判定。
"""
import csv
import json
import os
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, "snapshot")
OUT = os.path.join(HERE, "av7_result.json")

HOLIDAYS = set()


def trade_day(ts):
    t = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    d = t.date() + dt.timedelta(days=1) if t.hour >= 21 else t.date()
    while d.weekday() >= 5 or d.strftime("%Y%m%d") in HOLIDAYS:
        d += dt.timedelta(days=1)
    return d.strftime("%Y%m%d")


def collect():
    """独立收集全部回执（校准窗口 + L1 + L2恢复 + recon3 各腿证据包），按 (orderId,tradeTime) 去重。"""
    rows = []
    cal = json.load(open(os.path.join(SNAP, "inputs", "trades_calib_window_20261031_0113.json"), encoding="utf-8"))
    for t in cal.get("data") or []:
        rows.append({"window": "calibration", **t})
    l1 = json.load(open(os.path.join(SNAP, "evidence", "L1_trades_20261031_011204.json"), encoding="utf-8"))
    for t in l1.get("data") or []:
        if str(t.get("tradeTime") or "") >= "2026-10-31":
            rows.append({"window": "holdout", **t})
    rec = json.load(open(os.path.join(SNAP, "evidence", "L2_recovery_trades_20261106_015141.json"), encoding="utf-8"))
    for t in (rec.get("resp") or {}).get("data") or []:
        rows.append({"window": "holdout", **t})
    import glob
    for f in sorted(glob.glob(os.path.join(SNAP, "evidence", "*_evidence_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        tr = d.get("trades") or {}
        for t in (tr.get("data") if isinstance(tr, dict) else None) or []:
            if str(t.get("tradeTime") or "") >= "2026-10-31":
                rows.append({"window": "holdout", **t})
    best = {}
    for r in rows:
        k = (r.get("orderId"), r.get("tradeTime"))
        cur = best.get(k)
        if cur is None or (r.get("tradeId") and not cur.get("tradeId")):
            best[k] = r
    out = sorted(best.values(), key=lambda r: r.get("tradeTime") or "")
    for r in out:
        code = str(r.get("contractCode") or "")
        prod = ""
        for ch in code.upper():
            if ch.isalpha():
                prod += ch
            else:
                break
        r["product"] = prod or "AG"
    return out


MULTS = {"AG": 15.0, "IM": 200.0, "RB": 10.0}
RATE_S1 = {"open": 5.0e-5, "close_today": 0.0, "close_yesterday": 5.0e-5}


def main():
    receipts = collect()
    # R1/R2: 费率与分腿
    open_pool = {}   # prod -> list of (trade_day, rate)
    for r in receipts:
        m = MULTS[r["product"]]
        r["notional"] = float(r["price"]) * m * int(r["volume"])
        r["rate"] = float(r["cost"]) / r["notional"]
        r["td"] = trade_day(r["tradeTime"])
    for r in receipts:
        if "open" in str(r.get("tradeDirection")):
            r["leg"] = "open"
            open_pool.setdefault(r["product"], []).append(r)
    for r in receipts:
        if r.get("leg"):
            continue
        pool = [x for x in open_pool.get(r["product"], []) if x["td"] <= r["td"]]
        r["leg"] = "close_today" if (pool and pool[-1]["td"] == r["td"]) else "close_yesterday"
    calib = [r for r in receipts if r["window"] == "calibration"]
    RATE = {}
    for prod in ("AG", "IM", "RB"):
        RATE[prod] = {}
        for leg in ("open", "close_today", "close_yesterday"):
            # 回落链（与被审规则一致）：①校准窗口中位 ②本品种自身回执中位（holdout_measured）
            # ③兜底=开仓费率
            xs = [r["rate"] for r in calib if r["product"] == prod and r["leg"] == leg]
            if xs:
                RATE[prod][leg] = sorted(xs)[len(xs) // 2]
                continue
            ys = [r["rate"] for r in receipts if r["product"] == prod and r["leg"] == leg]
            if ys:
                RATE[prod][leg] = sorted(ys)[len(ys) // 2]
            else:
                RATE[prod][leg] = None
        if RATE[prod]["close_yesterday"] is None:
            RATE[prod]["close_yesterday"] = RATE[prod]["open"]

    # 公式命中检查（每笔：用其品种腿校准率预测）
    formula = []
    for r in receipts:
        rate = RATE[r["product"]][r["leg"]]
        pred = round(r["price"] * MULTS[r["product"]] * rate, 4)
        formula.append({"tid": r.get("tradeId"), "prod": r["product"], "leg": r["leg"],
                        "rate_bp": round(rate * 1e4, 4), "pred": pred, "actual": float(r["cost"]),
                        "match": pred == float(r["cost"])})

    # R3: 往返
    roundtrips, pending_open = [], {}
    for r in receipts:
        prod = r["product"]
        if r["leg"] == "open":
            if prod in pending_open:
                continue
            pending_open[prod] = r
        elif prod in pending_open:
            o = pending_open.pop(prod)
            m = MULTS[prod]
            gross = (float(r["price"]) - float(o["price"])) * m * int(o["volume"])
            fees = float(o["cost"]) + float(r["cost"])
            leg_close = "close_today" if o["td"] == r["td"] else "close_yesterday"
            cal_fees = (RATE[prod]["open"] * o["notional"] + RATE[prod][leg_close] * r["notional"])
            s1_fees = RATE_S1["open"] * o["notional"] + RATE_S1[leg_close] * r["notional"]
            roundtrips.append({"product": prod, "open": o["tradeTime"], "close": r["tradeTime"],
                               "gross": round(gross, 4), "fees": round(fees, 4),
                               "net_receipt": round(gross - fees, 4),
                               "net_CAL": round(gross - cal_fees, 4),
                               "net_S1": round(gross - s1_fees, 4)})

    # R4: 结算对账（归档结算 + 恢复结算）
    settle = {}
    st1 = json.load(open(os.path.join(SNAP, "inputs", "settlements_calib_window_20261031_0113.json"), encoding="utf-8"))
    for it in ((st1.get("data") or {}).get("items") or []):
        settle[str(it.get("settleDate")).replace("-", "")] = it
    rec = json.load(open(os.path.join(SNAP, "evidence", "L2_recovery_settlements_20261106_015142.json"), encoding="utf-8"))
    for it in ((rec.get("resp") or {}).get("data") or {}).get("items") or []:
        settle[str(it.get("settleDate")).replace("-", "")] = it
    settle_checks = []
    for rt in roundtrips:
        sd = trade_day(rt["close"])[:8]
        it = settle.get(sd)
        chk = {"close_day": sd, "net": rt["net_receipt"], "fees": rt["fees"]}
        if it and it.get("dailyPnl") is not None:
            chk.update({"settle_pnl": it.get("dailyPnl"), "settle_com": it.get("commission"),
                        "net_err": round(rt["net_receipt"] - it.get("dailyPnl"), 4),
                        "com_2dp_ok": abs(round(rt["fees"], 2) - (it.get("commission") or 0)) <= 0.005,
                        "pass": abs(rt["net_receipt"] - it.get("dailyPnl")) <= 1.0})
        else:
            chk["note"] = "结算单未生成（待该交易日结算）"
        settle_checks.append(chk)

    # R5: 留一法
    loo = {}
    for prod in ("AG", "IM", "RB"):
        sub = [r for r in receipts if r["product"] == prod]
        errs = []
        for t in sub:
            pool = [x for x in sub if x is not t and x.get("leg") == t.get("leg")] or \
                   [x for x in sub if x is not t]
            if not pool:
                continue
            rate = sorted(x["rate"] for x in pool)[len(pool) // 2]
            pred = round(t["price"] * MULTS[prod] * rate, 4)
            errs.append(abs((pred - float(t["cost"])) / float(t["cost"]) * 100))
        loo[prod] = round(sum(errs) / len(errs), 4) if errs else None

    # 对照被审产物
    aud = json.load(open(os.path.join(SNAP, "recon_analysis.json"), encoding="utf-8"))
    aud_rt = aud.get("roundtrips") or []
    rt_compare = []
    for a in aud_rt:
        match = [x for x in roundtrips if x["open"] == a["open_time"] and x["close"] == a["close_time"]]
        if match:
            x = match[0]
            rt_compare.append({"open": a["open_time"], "product": a.get("product"),
                               "net_frozen": a["net_yuan_receipt"], "net_audit": x["net_receipt"],
                               "match": abs(x["net_receipt"] - a["net_yuan_receipt"]) < 5e-4})

    res = {
        "at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n_receipts_audit": len(receipts),
        "R1_formula_all_match": all(f["match"] for f in formula),
        "R1_formula_detail": formula,
        "R2_legs": {str(r.get("tradeId")): {"prod": r["product"], "leg": r["leg"], "td": r["td"]}
                    for r in receipts if r.get("leg")},
        "R3_roundtrips": roundtrips,
        "R3_vs_frozen": rt_compare,
        "R4_settlement": settle_checks,
        "R5_loo": loo,
        "verdict_frozen": aud.get("success_criteria", {}).get("verdict"),
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({"n": len(receipts), "formula_all_match": res["R1_formula_all_match"],
                      "roundtrips": len(roundtrips),
                      "rt_match_frozen": all(x["match"] for x in rt_compare) if rt_compare else None,
                      "loo": res["R5_loo"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
