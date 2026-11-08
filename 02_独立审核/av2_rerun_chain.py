# -*- coding: utf-8 -*-
"""av2: 主链重跑（analyze_recon → build_report → build_conditions_check）+ 剥时间戳内容比对。

比对口径（v8 起声明）：产物内嵌生成时间戳字段不参与比对。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, "snapshot")
STUDY = os.path.join(os.path.expanduser("~"), "Documents", "QuantSkills", "AG成交成本对账校准")
OUT = os.path.join(HERE, "av2_result.json")
PY = sys.executable

TS_PATTERNS = [
    (r'\*\*分析产物版本\*\*：\d{4}-\d{2}-\d{2}T[\d:]+', '**分析产物版本**：<TS>'),
    (r'"generated_at": "[^"]*"', '"generated_at": "<TS>"'),
    (r'\*\*生成\*\*：\d{4}-\d{2}-\d{2} [\d:]+', '**生成**：<TS>'),
    (r'## 待办（截至 \d{4}-\d{2}-\d{2} [\d:]+）', '## 待办（截至 <TS>）'),
]


def strip_ts(text):
    for pat, rep in TS_PATTERNS:
        text = re.sub(pat, rep, text)
    return text


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 16), b""):
            h.update(c)
    return h.hexdigest()


def main():
    steps = []
    for name in ("analyze_recon.py", "build_report.py", "build_conditions_check.py"):
        r = subprocess.run([PY, "-I", name], cwd=STUDY, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        steps.append({"script": name, "exit_code": r.returncode,
                      "stdout_head": (r.stdout or "")[-500:], "stderr_head": (r.stderr or "")[-500:]})
    res = {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "steps": steps}

    # 重跑后与冻结快照做"剥时间戳"比对
    diffs, compared = [], 0
    for rel, ts_pat in (("报告.md", TS_PATTERNS[0]), ("recon_analysis.json", TS_PATTERNS[1]),
                        ("review/核心完成条件核对表.md", TS_PATTERNS[2])):
        a = os.path.join(SNAP, rel.replace("/", os.sep))
        b = os.path.join(STUDY, rel.replace("/", os.sep))
        if not (os.path.exists(a) and os.path.exists(b)):
            diffs.append({"file": rel, "error": "missing"})
            continue
        compared += 1
        ta = strip_ts(open(a, encoding="utf-8").read())
        tb = strip_ts(open(b, encoding="utf-8").read())
        if ta != tb:
            # 找出第一个差异位置
            i = next((k for k, (x, y) in enumerate(zip(ta, tb)) if x != y), min(len(ta), len(tb)))
            diffs.append({"file": rel, "pos": i, "frozen": ta[max(0, i-60):i+60], "rerun": tb[max(0, i-60):i+60]})
    res["content_diff"] = {"compared": compared, "diffs": diffs}

    # 重跑后的关键指标
    try:
        J = json.load(open(os.path.join(STUDY, "recon_analysis.json"), encoding="utf-8"))
        res["metrics"] = {"n_receipts": J["n_receipts"], "n_holdout": J["n_holdout"],
                          "verdict": J["success_criteria"]["verdict"],
                          "holdout_complete": J["holdout_complete"]}
    except Exception as e:
        res["metrics"] = {"error": str(e)}

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({"steps_ok": all(s["exit_code"] == 0 for s in steps),
                      "content_diffs": len(diffs), "metrics": res.get("metrics")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
