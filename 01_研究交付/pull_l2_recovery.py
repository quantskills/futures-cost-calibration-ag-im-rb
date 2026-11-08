# -*- coding: utf-8 -*-
"""补入漏账回执证据（外部复核 .audit5 发现 F1 后的整改动作 A1）。

背景：recon2 执行器 2026-11-02 09:05:23 提交的 L2 平今单 CLI 响应 unparsable 被误判
order_failed，但柜台实际已全部成交（tradeId 2148，@11837，费 9.0553）。
本脚本只读重拉当日 trades/orders 与结算单存证，供 analyze_recon.py 增量入账。

只读白名单：trades / orders / settlements / account。绝不执行任何交易命令。
"""
import json
import os
import subprocess
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
EVID = os.path.join(HERE, "evidence")

HOME = os.path.expanduser("~")
CLI = os.path.join(HOME, "<CLI_HOME>", "node_modules", "@chongqingliangyunzhijing", "contest-cli", "bin", "panda.js")
AUTH = os.path.join(HOME, "<CLI_HOME>", ".auth")
READONLY_OK = {"trades", "orders", "settlements", "account"}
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
    path = os.path.join(EVID, f"L2_recovery_{name}_{stamp}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"_provenance": "外部复核 .audit5 F1 整改补拉（只读）；漏账成交 tradeId=2148 "
                                  "2026-11-02 09:05:24 平多 @11837 费 9.0553，"
                                  "clientOrderId=qs-tc-l2-20261102090523-1",
                   "_pulled_at": stamp, "resp": resp}, f, ensure_ascii=False, indent=1)
    print(f"saved {os.path.basename(path)} ok={resp.get('ok')}")
    return resp


if __name__ == "__main__":
    tr = pull("trades", "trades", "--count", "50", "--date", "20261102")
    od = pull("orders", "orders", "--count", "50", "--date", "20261102")
    st = pull("settlements", "settlements")
    ac = pull("account", "account")
    # 快速自检：2148 必须在场
    rows = (tr.get("data") or [])
    hit = [t for t in rows if str(t.get("tradeId")) == "2148"]
    print("tid2148 on server:", bool(hit), hit[0].get("price") if hit else None, hit[0].get("cost") if hit else None)
    assert hit, "tid2148 未在柜台 trades 中找到，禁止入账"
