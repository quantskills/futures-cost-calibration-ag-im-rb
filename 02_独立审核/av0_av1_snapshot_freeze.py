# -*- coding: utf-8 -*-
"""av0+av1: 审核时点快照（保留 mtime）+ v13 冻结核查（22 文件逐位比对）。"""
import hashlib
import json
import os
import shutil
import subprocess
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, "snapshot")
STUDY = os.path.join(os.path.expanduser("~"), "Documents", "QuantSkills", "AG成交成本对账校准")
OUT = os.path.join(HERE, "av0_av1_result.json")


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 16), b""):
            h.update(c)
    return h.hexdigest()


def main():
    res = {"at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    # av0: 快照
    if os.path.exists(SNAP):
        shutil.rmtree(SNAP)
    os.makedirs(SNAP, exist_ok=True)
    r = subprocess.run(["robocopy", STUDY, SNAP, "/E", "/COPY:DT", "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS"],
                       capture_output=True, text=True)
    res["snapshot_robocopy_exit"] = r.returncode  # 0-7 均为成功

    # av1: v13 冻结核查
    manifest, checked = {}, []
    mf = os.path.join(STUDY, "outputs_sha256_v13_final.txt")
    for line in open(mf, encoding="utf-8"):
        if line.startswith("#"):
            continue
        h, rel = line.strip().split(" *", 1)
        manifest[rel.replace("\\", "/")] = h
    for rel, h in sorted(manifest.items()):
        fp = os.path.join(STUDY, rel.replace("/", os.sep))
        cur = sha(fp) if os.path.exists(fp) else None
        checked.append({"file": rel, "frozen": h[:12], "current": (cur or "MISSING")[:12],
                        "match": cur == h})
    res["v13_check"] = {"n": len(checked), "match": sum(c["match"] for c in checked),
                        "mismatch": [c["file"] for c in checked if not c["match"]]}

    # 快照自身的审核时点清单
    all_files = []
    for root, _, files in os.walk(SNAP):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), SNAP).replace("\\", "/")
            all_files.append(f"{sha(os.path.join(root, fn))} *{rel}")
    with open(os.path.join(HERE, "snapshot_manifest.txt"), "w", encoding="utf-8") as f:
        f.write(f"# .audit6 审核时点快照 {res['at']}\n" + "\n".join(sorted(all_files)) + "\n")
    res["snapshot_files"] = len(all_files)

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res["v13_check"], ensure_ascii=False), "| snapshot files:", res["snapshot_files"])


if __name__ == "__main__":
    main()
