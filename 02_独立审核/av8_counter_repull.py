# -*- coding: utf-8 -*-
"""av8: 柜台只读重拉（白名单：trades/orders/settlements/account/positions/quote/contract-spec）。

零交易命令。目的：①10 笔归档回执逐字段防篡改比对 ②确认当前持仓为空 ③账户状态一致。
证据落 .audit6/evidence_repull/。
"""
import json
import os
import subprocess
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
EVID = os.path.join(HERE, "evidence_repull")
SNAP = os.path.join(HERE, "snapshot")
OUT = os.path.join(HERE, "av8_result.json")

HOME = os.path.expanduser("~")
CLI = os.path.join(HOME, "<CLI_HOME>", "node_modules", "@chongqingliangyunzhijing", "contest-cli", "bin", "panda.js")
AUTH = os.path.join(HOME, "<CLI_HOME>", ".auth")
READONLY_OK = {"trades", "orders", "settlements", "account", "positions", "quote", "contract-spec"}
NODE = r"<NODE>"
if not os.path.exists(NODE):
    from shutil import which
    NODE = which("node")


def cli(*args, timeout=90):
    assert args[0] in READONLY_OK, f"非白名单命令被拒绝: {args[0]}"
    env = dict(os.environ, <TRADE_HOME_VAR>=AUTH)
    proc = subprocess.run([NODE, CLI, *args, "--json"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, env=env)
    out = (proc.stdout or "").strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": {"code": "unparsable", "message": (out or proc.stderr)[:300]}}


def pull(name, *args):
    resp = cli(*args)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    with open(os.path.join(EVID, f"{name}_{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump(resp, f, ensure_ascii=False, indent=1)
    return resp


def main():
    os.makedirs(EVID, exist_ok=True)
    tr = pull("trades_all", "trades", "--count", "200")
    st = pull("settlements", "settlements")
    ac = pull("account", "account")
    ps = pull("positions", "positions")
    q = pull("quote_ag", "quote", "ag")

    srv = {t.get("tradeId"): t for t in (tr.get("data") or [])}

    # 归档 10 笔（从快照独立收集，同 av7）
    rows = []
    cal = json.load(open(os.path.join(SNAP, "inputs", "trades_calib_window_20261031_0113.json"), encoding="utf-8"))
    rows += [{"src": "calib", **t} for t in cal.get("data") or []]
    l1 = json.load(open(os.path.join(SNAP, "evidence", "L1_trades_20261031_011204.json"), encoding="utf-8"))
    rows += [{"src": "L1", **t} for t in l1.get("data") or []]
    rec = json.load(open(os.path.join(SNAP, "evidence", "L2_recovery_trades_20261106_015141.json"), encoding="utf-8"))
    rows += [{"src": "L2rec", **t} for t in (rec.get("resp") or {}).get("data") or []]
    import glob
    for f in sorted(glob.glob(os.path.join(SNAP, "evidence", "*_evidence_*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        trd = d.get("trades") or {}
        for t in (trd.get("data") if isinstance(trd, dict) else None) or []:
            rows.append({"src": os.path.basename(f)[:2], **t})
    seen, archived = set(), []
    for r in rows:
        k = (r.get("orderId"), r.get("tradeTime"))
        if k in seen:
            continue
        seen.add(k)
        archived.append(r)

    cmp_rows, all_match = [], True
    for a in archived:
        s = srv.get(a.get("tradeId"))
        d = {"tid": a.get("tradeId"), "src": a["src"], "on_server": s is not None}
        if s:
            for fld in ("price", "volume", "cost", "tradeTime", "side", "offset"):
                d[f"{fld}_match"] = str(s.get(fld)) == str(a.get(fld))
            if not all(v is True for k, v in d.items() if k.endswith("_match")):
                all_match = False
        else:
            all_match = False
        cmp_rows.append(d)

    pos = ps.get("data") or []
    acd = ac.get("data") or {}
    res = {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "n_archived": len(archived), "n_server_trades": len(srv),
           "tamper_check": {"all_match": all_match, "rows": cmp_rows},
           "positions_now": pos, "positions_empty": len(pos) == 0,
           "account_totalProfit": acd.get("totalProfit"), "account_tradeDate": acd.get("tradeDate"),
           "expected_totalProfit": 5003637.06}
    res["account_match"] = abs(float(acd.get("totalProfit") or 0) - 5003637.06) < 0.01
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({"archived": len(archived), "server": len(srv), "all_match": all_match,
                      "positions_empty": len(pos) == 0,
                      "totalProfit": acd.get("totalProfit")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
