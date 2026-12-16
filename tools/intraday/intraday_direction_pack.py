#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中方向素材包（2026-12-08 用户定：09:35/09:45/09:55 三份《盘中方向》，
模式照搬《竞价方向》，数据以最新落盘快照为准）。

纯脚本、零判断、零网络。把最新一拍盘中快照压成紧凑素材包供 agent 判定：
全市场宽度、涨跌停家数（严格板限）、概念聚合（与竞价确认度表同口径）、
合并方向统计（market_data.merged_direction_stats）、靠前方向候选个股。

用法：
  python3 intraday_direction_pack.py --slot 0935 [--date YYYY-MM-DD]
  python3 intraday_direction_pack.py --slot 0945 --snapshot <快照文件>  # 干跑指定拍

快照选取：market-data/snapshots/intraday-<日期>-<时分秒>.json 中
不晚于时点+2 分钟的最新一拍（09:35 份通常用 09:33 拍，余类推）；
快照时点距时点 >6 分钟在包头标注陈旧。涨幅自算（现价/昨收-1），
不用 changepercent（新浪该字段有错值）；无成交行（trade<=0）剔除。

输出：goals/goal/hidden_files/intraday-direction-pack-<日期>-<时点>.md
"""
import argparse
import glob
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market_data as md  # noqa: E402

ROOT = os.path.expanduser("~/workspace")
MDIR = os.path.join(ROOT, "market-data")
SNAP_DIR = os.path.join(MDIR, "snapshots")
HF = os.path.join(ROOT, "goals/goal/hidden_files")
CST = timezone(timedelta(hours=8))


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def board_limit_pct(code, symbol=""):
    """严格板限阈值（%）：主板 9.8 / 双创 19.6 / 北交所 29.4。"""
    if symbol.startswith("bj") or code.startswith(("920", "43", "83", "87", "88")):
        return 29.4
    if code.startswith(("688", "689", "300", "301")):
        return 19.6
    return 9.8


def pick_snapshot(date_s, slot):
    """时点+2 分钟内最新一拍；返回 (path, HHMMSS) 或 (None, None)。"""
    slot_dt = datetime.strptime(f"{date_s} {slot[:2]}:{slot[2:]}", "%Y-%m-%d %H:%M")
    deadline = slot_dt + timedelta(minutes=2)
    best = None
    for p in glob.glob(os.path.join(SNAP_DIR, f"intraday-{date_s}-*.json")):
        m = re.search(r"-(\d{6})\.json$", p)
        if not m:
            continue
        t = datetime.strptime(f"{date_s} {m.group(1)}", "%Y-%m-%d %H%M%S")
        if t <= deadline and (best is None or t > best[1]):
            best = (p, t)
    return best if best else (None, None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", required=True, choices=["0945", "1000", "1030"])
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天（CST）")
    ap.add_argument("--snapshot", default=None, help="指定快照文件（干跑用）")
    args = ap.parse_args()
    date_s = args.date or datetime.now(CST).strftime("%Y-%m-%d")
    slot = args.slot
    slot_label = f"{slot[:2]}:{slot[2:]}"

    if args.snapshot:
        snap_path = args.snapshot
        m = re.search(r"-(\d{6})\.json$", snap_path)
        snap_dt = (datetime.strptime(f"{date_s} {m.group(1)}", "%Y-%m-%d %H%M%S")
                   if m else None)
    else:
        snap_path, snap_dt = pick_snapshot(date_s, slot)
    if not snap_path or not os.path.exists(snap_path):
        print(f"ERROR: {date_s} {slot_label} 无可用快照（时点+2分钟内无落盘拍）",
              file=sys.stderr)
        return 2

    with open(snap_path, encoding="utf-8") as f:
        data = json.load(f)
    rows = data.get("rows", []) if isinstance(data, dict) else data
    cmap = json.load(open(os.path.join(MDIR, "concept_map.json"),
                          encoding="utf-8")).get("map", {})
    base = json.load(open(os.path.join(MDIR, "base_info.json"), encoding="utf-8"))
    prev_amt = md.prev_amount_map(date_s)  # {code: 昨额亿}，缺失按不达标

    stocks = {}
    skipped = 0
    for r in rows:
        name = str(r.get("name") or "").strip()
        code = str(r.get("code", "")).zfill(6)
        trade, settle = fnum(r.get("trade")), fnum(r.get("settlement"))
        if not name or trade <= 0 or settle <= 0:
            skipped += 1
            continue
        st = bool((base.get(code) or {}).get("st")) or "ST" in name.upper()
        pct = trade / settle - 1.0
        stocks[code] = {
            "name": name, "price": trade, "pct": pct,
            # 新股首日等无涨跌幅限制的异常涨幅：不进领涨/涨跌停/候选，防污染
            "anomaly": abs(pct) > 0.6,
            "amount": fnum(r.get("amount")), "st": st,
            "symbol": str(r.get("symbol") or ""),
            "prev_amt_yi": prev_amt.get(code),
        }

    # ---- 全市场宽度 + 涨跌停（严格板限，ST 另计） ----
    up = sum(1 for s in stocks.values() if s["pct"] > 0)
    down = sum(1 for s in stocks.values() if s["pct"] < 0)
    flat = len(stocks) - up - down
    zt = dt = zt_st = dt_st = 0
    for code, s in stocks.items():
        if s["anomaly"]:
            continue
        lim = board_limit_pct(code, s["symbol"]) / 100.0
        if s["pct"] >= lim:
            zt_st += 1 if s["st"] else 0
            zt += 0 if s["st"] else 1
        elif s["pct"] <= -lim:
            dt_st += 1 if s["st"] else 0
            dt += 0 if s["st"] else 1

    # ---- 概念聚合（同竞价确认度口径，另剔风格/指数/资金类标签） ----
    agg = defaultdict(lambda: {"n": 0, "red": 0, "leaders": [], "amount": 0.0})
    for code, s in stocks.items():
        for c in cmap.get(code, []):
            if any(b in c for b in md.CONCEPT_BLOCK):
                continue
            a = agg[c]
            a["n"] += 1
            if s["pct"] > 0:
                a["red"] += 1
            if s["pct"] >= 0.03 and not s["anomaly"]:
                a["leaders"].append((s["pct"], s["name"]))
            a["amount"] += s["amount"]
    concepts = []
    for c, a in agg.items():
        if a["n"] < 5:
            continue
        a["leaders"].sort(reverse=True)
        concepts.append({"concept": c, "n": a["n"], "red": a["red"],
                         "leader_count": len(a["leaders"]),
                         "amount_yi": a["amount"] / 1e8,
                         "top3": a["leaders"][:3]})
    concepts.sort(key=lambda x: (-x["leader_count"], -x["amount_yi"]))
    strong_concepts = [c for c in concepts if c["leader_count"] >= 1][:45]
    weak_pool = [c for c in concepts if c["n"] >= 20]
    weak_pool.sort(key=lambda x: (x["leader_count"], x["red"] / x["n"]))
    weak_concepts = weak_pool[:10]

    # ---- 合并方向统计 + 靠前方向候选个股 ----
    # merged_direction_stats 约定调用方先剔 ST/坏行
    merged = md.merged_direction_stats(
        {c: s for c, s in stocks.items() if not s["st"] and not s["anomaly"]},
        cmap)
    cand_dirs = merged[:8]
    cand_lines = []
    for d in cand_dirs:
        cset = set(md.DIRECTION_MERGE[d["direction"]])
        members = [(code, s) for code, s in stocks.items()
                   if not s["anomaly"]
                   and cset.intersection(cmap.get(code, []))]
        by_pct = sorted(members, key=lambda x: -x[1]["pct"])[:6]
        by_amt = sorted(members, key=lambda x: -x[1]["amount"])[:6]
        seen, picked = set(), []
        for code, s in by_pct + by_amt:
            if code not in seen:
                seen.add(code)
                picked.append((code, s))
        cand_lines.append(f"### {d['direction']}（成分{d['n']} 领涨{d['leaders']} "
                          f"红盘率{d['red_rate']:.0f}% 额{d['amount_yi']:.1f}亿）")
        for code, s in picked:
            amt_ok = (s["prev_amt_yi"] is not None and s["prev_amt_yi"] >= 0.8)
            flags = (" ST" if s["st"] else "") + ("" if amt_ok else " 昨额<0.8亿")
            cand_lines.append(
                f"- {s['name']} {s['pct']*100:+.2f}%（{s['price']:.2f}） "
                f"额{s['amount']/1e8:.2f}亿{flags}")
        cand_lines.append("")

    snap_stamp = snap_dt.strftime("%H:%M:%S") if snap_dt else "未知"
    slot_dt = datetime.strptime(f"{date_s} {slot_label}", "%Y-%m-%d %H:%M")
    age_min = (slot_dt - snap_dt).total_seconds() / 60 if snap_dt else 99
    stale = " ⚠️快照陈旧（距时点>6分钟）" if age_min > 6 else ""

    L = [
        f"# 盘中方向素材包 · {date_s} {slot_label}（脚本机械统计，零判断）",
        "",
        f"> 快照：{os.path.basename(snap_path)}（{snap_stamp} 拍）{stale}",
        "",
        f"全市场有效 {len(stocks)} 只（剔无成交/坏行 {skipped}）："
        f"涨 {up} / 跌 {down} / 平 {flat}；涨停 {zt}（ST {zt_st}）、"
        f"跌停 {dt}（ST {dt_st}），严格板限口径。",
        "",
        "## 合并方向统计（方向内去重，领涨=涨幅≥3%）",
        "",
        "| 方向 | 成分 | 红盘 | 红盘率 | 领涨 | 成交额(亿) | 领涨前3 |",
        "|---|---|---|---|---|---|---|",
    ]
    for d in merged:
        top3 = "、".join(f"{n} {p*100:+.1f}%" for p, n in d["top3"]) or "—"
        L.append(f"| {d['direction']} | {d['n']} | {d['red']} | "
                 f"{d['red_rate']:.0f}% | {d['leaders']} | "
                 f"{d['amount_yi']:.1f} | {top3} |")
    L += ["", "## 概念聚合·强势前45（成分≥5，剔风格/指数/资金类；领涨降序）",
          "", "| 概念 | 成分 | 红盘 | 领涨(≥3%) | 成交额(亿) | 领涨前3 |",
          "|---|---|---|---|---|---|"]
    for c in strong_concepts:
        top3 = "、".join(f"{n} {p*100:+.1f}%" for p, n in c["top3"]) or "—"
        L.append(f"| {c['concept']} | {c['n']} | {c['red']} | "
                 f"{c['leader_count']} | {c['amount_yi']:.1f} | {top3} |")
    L += ["", "## 概念聚合·弱势10（成分≥20，领涨最少/红盘率最低，供证伪对照）",
          "", "| 概念 | 成分 | 红盘 | 领涨(≥3%) | 成交额(亿) | 领涨前3 |",
          "|---|---|---|---|---|---|"]
    for c in weak_concepts:
        top3 = "、".join(f"{n} {p*100:+.1f}%" for p, n in c["top3"]) or "—"
        L.append(f"| {c['concept']} | {c['n']} | {c['red']} | "
                 f"{c['leader_count']} | {c['amount_yi']:.1f} | {top3} |")
    L += ["", "## 靠前方向候选个股（涨幅前6＋成交额前6去重；昨额<0.8亿/ST 已标注，"
              "代表个股不得选标注票）", ""] + cand_lines

    out_path = os.path.join(HF, f"intraday-direction-pack-{date_s}-{slot}.md")
    text = "\n".join(L).rstrip() + "\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"OK slot={slot} date={date_s} snap={os.path.basename(snap_path)} "
          f"stocks={len(stocks)} up={up} down={down} zt={zt} dt={dt} "
          f"bytes={len(text.encode())} -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
