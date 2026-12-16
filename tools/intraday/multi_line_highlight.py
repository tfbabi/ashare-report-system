#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""11点多线正式名单重点提示（2026-12-15 用户定）：交易日 11:00 前，
统计早间八份/集中竞价/滚动各趟正式名单，同一只票被 ≥2 条线
（柚子/专家/趋势_归因/趋势_乌江/ruobing核心）正式提及的，
重点提示一封邮件。纯脚本零 token；无多线票不发。"""
import glob
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mention_collect as mc
from market_data import concept_label

WS = os.path.expanduser("~/workspace")
STATE = os.path.expanduser("~/hooks/state/multi-line-highlight.json")
LINES = {"柚子", "专家", "趋势_归因", "趋势_乌江", "ruobing核心", "趋势"}
SESS_T = {"早间八份": "0730", "竞价超预期": "0926",
          "集中竞价": "0929", "午间八份": "1148"}


def collect(date, cutoff="1100", multi_only=True):
    by = defaultdict(dict)  # name -> line -> (session, pct)
    for sess, kind, cands, ext, _need in mc.session_plan(date, "close"):
        if kind == "open_confirm":
            continue
        m = re.match(r"滚动(\d{1,2}):(\d{2})$", sess)
        hhmm = (f"{int(m.group(1)):02d}{m.group(2)}" if m
                else SESS_T.get(sess, "2359"))
        if hhmm >= cutoff:
            continue
        path = mc.find_file(cands)
        if not path:
            continue
        try:
            entries = ext(mc.load_text(path))
        except Exception:
            continue
        for e in entries:
            if e.get("tier") == "正式" and e.get("line") in LINES:
                by[e["name"]].setdefault(e["line"], (sess, e.get("pct")))
    if multi_only:
        return {k: v for k, v in by.items() if len(v) >= 2}
    return dict(by)


def snapshot_map(date):
    snaps = sorted(glob.glob(os.path.join(
        WS, "market-data/snapshots", f"intraday-{date}-*.json")))
    cur = {}
    if not snaps:
        return cur
    try:
        rows = json.load(open(snaps[-1], encoding="utf-8")).get("rows", [])
    except Exception:
        return cur
    for r in rows:
        try:
            trade, prev = float(r["trade"]), float(r["settlement"])
            if trade > 0 and prev > 0:
                cur[r["name"]] = {"code": r["code"], "price": trade,
                                  "pct": (trade / prev - 1) * 100}
        except Exception:
            continue
    return cur


def main():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    force = "--force" in sys.argv
    if not force:
        if now.weekday() >= 5 or not ("1058" <= now.strftime("%H%M") <= "1115"):
            print(json.dumps({"decision": "silent", "reason": "outside_window"}))
            return
        try:
            if json.load(open(STATE, encoding="utf-8")).get("date") == date:
                print(json.dumps({"decision": "silent", "reason": "already_sent"}))
                return
        except Exception:
            pass
    multi = collect(date)
    cur = snapshot_map(date)
    # 只留能对上代码的真票（防未上市名混入）
    multi = {k: v for k, v in multi.items() if k in cur}
    if not force:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump({"date": date, "count": len(multi)},
                  open(STATE, "w", encoding="utf-8"))
    if not multi:
        print(json.dumps({"decision": "silent", "reason": "no_multi",
                          "date": date}, ensure_ascii=False))
        return
    rows = []
    for name, lines in sorted(multi.items(), key=lambda kv: -len(kv[1])):
        c = cur[name]
        src = "、".join(f"{ln}（{s}）" for ln, (s, _p) in lines.items())
        rows.append((name, c, len(lines), src))
    md = [f"# 多线正式名单重点提示-{date} 11:00", "",
          f"11:00 前被 ≥2 条线正式名单提及的个股，共 {len(rows)} 只"
          "（早间八份/集中竞价/滚动各趟，正式档）。", "",
          "| 名称 | 题材概念 | 涨幅（现价） | 线数 | 提及线别 |",
          "|---|---|---|---|---|"]
    for name, c, n, src in rows:
        md.append(f"| **{name}** | {concept_label(c['code'])} | "
                  f"{c['pct']:+.2f}%（{c['price']:.2f}） | {n} | {src} |")
    md_path = f"/tmp/multi-line-{date}.md"
    open(md_path, "w", encoding="utf-8").write("\n".join(md) + "\n")
    if not force:
        subprocess.run(
            [sys.executable,
             os.path.join(WS, "quant-tools/send_report.py"),
             "--subject", f"多线正式名单重点提示-{date}",
             "--brief-md", md_path, "--to", "you@example.com"],
            capture_output=True, text=True, timeout=180)
    print(json.dumps(
        {"decision": "wake", "date": date, "count": len(rows),
         "lines": [f"{name} {c['pct']:+.2f}%（{c['price']:.2f}）"
                   f" {n}线：{src}" for name, c, n, src in rows]},
        ensure_ascii=False))


if __name__ == "__main__":
    main()
