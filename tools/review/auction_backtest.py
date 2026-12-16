#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
竞价回测维护（picks-ledger-emotion-nightly · 《竞价回测》节机械层）

- 对竞价场（集中竞价选股）正式名单按竞价价买入口径回测，数据以本地主档 qfq5y 为准。
- 更新 ~/workspace/goals/goal/hidden_files/auction-backtest-明细.csv：
  补填可算的次日/第3日收益列，追加当日新增正式行（只加正式，观察档不追加）。
- 打印近 20 个交易日滚动汇总（正式）：总只数、次日胜率、平均/中位收益、被套率，
  及按竞价涨幅分桶（<3% / 3%~5% / >=5%）的次日胜率与平均收益。

用法：python3 auction_backtest.py --date 2026-11-10
"""
import argparse
import csv
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger_local import close_map  # noqa: E402  (复用主档读取缓存)

WS = os.path.expanduser("~/workspace")
HF = os.path.join(WS, "goals/goal/hidden_files")
CSV_PATH = os.path.join(HF, "auction-backtest-明细.csv")
LEDGER_PATH = os.path.join(HF, "picks-ledger.json")
BREADTH = os.path.join(WS, "market-data/breadth_series.json")

COLS = ["日期", "代码", "名称", "线别", "档位", "账本提及价", "提及价来源",
        "竞价价(开盘)", "昨收", "竞价涨幅%", "当日收盘收益%", "次日收盘收益%",
        "次日最高收益%", "次日被套", "第3日收盘收益%", "快照价", "提及价与竞价价差%"]


def trading_days():
    with open(BREADTH, encoding="utf-8") as f:
        return sorted(json.load(f)["series"].keys())


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round((a / b - 1) * 100, 2)


def fmt(v):
    return "" if v is None else f"{v:.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    args = ap.parse_args()
    date = args.date
    days = trading_days()
    idx = {d: i for i, d in enumerate(days)}

    def nth(d0, n):
        i = idx.get(d0)
        if i is None or i + n >= len(days):
            return None
        return days[i + n]

    def row_on(code, d):
        m = close_map(code)
        return m.get(d)

    def high_on(code, d):
        p = os.path.join(WS, "market-data/qfq5y", f"{code}.json")
        if not os.path.exists(p):
            return None
        try:
            for r in json.load(open(p, encoding="utf-8")):
                if r["date"] == d:
                    return r["high"]
        except Exception:
            return None
        return None

    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    # 1) 补填可算的次日 / 第3日列
    filled_t1 = filled_t3 = 0
    for r in rows:
        d0, code = r["日期"], r["代码"]
        auc = float(r["竞价价(开盘)"]) if r["竞价价(开盘)"] else None
        if not auc:
            continue
        d1 = nth(d0, 1)
        if d1 and not r["次日收盘收益%"]:
            c1 = row_on(code, d1)
            h1 = high_on(code, d1)
            if c1 is not None:
                r["次日收盘收益%"] = fmt(pct(c1, auc))
                r["次日最高收益%"] = fmt(pct(h1, auc)) if h1 else ""
                r["次日被套"] = "是" if c1 < auc else "否"
                filled_t1 += 1
        d3 = nth(d0, 3)
        if d3 and not r["第3日收盘收益%"]:
            c3 = row_on(code, d3)
            if c3 is not None:
                r["第3日收盘收益%"] = fmt(pct(c3, auc))
                filled_t3 += 1

    # 2) 追加当日新增正式行（以账本竞价来源条目为准）
    ledger = json.load(open(LEDGER_PATH, encoding="utf-8"))
    have = {(r["日期"], r["代码"], r["档位"]) for r in rows}
    added = 0
    for e in ledger:
        if e["date"] != date or not e.get("source", "").startswith("竞价"):
            continue
        if (date, e["code"], "正式") in have:
            continue
        code = e["code"]
        ref = e["ref_price"]
        prev = None
        i0 = idx.get(date)
        if i0:
            prev = row_on(code, days[i0 - 1])
        close_today = row_on(code, date)
        rows.append({
            "日期": date, "代码": code, "名称": e["name"], "线别": e["line"],
            "档位": "正式", "账本提及价": f"{ref:.2f}" if ref else "",
            "提及价来源": e.get("ref_price_src", ""), "竞价价(开盘)": f"{ref:.2f}" if ref else "",
            "昨收": f"{prev:.2f}" if prev else "", "竞价涨幅%": fmt(pct(ref, prev)),
            "当日收盘收益%": fmt(pct(close_today, ref)),
            "次日收盘收益%": "", "次日最高收益%": "", "次日被套": "",
            "第3日收盘收益%": "", "快照价": f"{ref:.2f}" if ref else "",
            "提及价与竞价价差%": "0.00",
        })
        added += 1

    rows.sort(key=lambda r: (r["日期"], r["代码"]))
    bak = CSV_PATH + f".bak-{date}"
    if not os.path.exists(bak):
        with open(CSV_PATH, "rb") as f:
            open(bak, "wb").write(f.read())
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)

    # 3) 滚动汇总（正式、近 20 个交易日）
    formal = [r for r in rows if r["档位"] == "正式" and r["日期"] in days[-20:]]
    with_t1 = [r for r in formal if r["次日收盘收益%"] != ""]
    t1 = [float(r["次日收盘收益%"]) for r in with_t1]
    trapped = [r for r in with_t1 if r["次日被套"] == "是"]

    def bucket_stats(rs):
        vals = [float(r["次日收盘收益%"]) for r in rs if r["次日收盘收益%"] != ""]
        if not vals:
            return {"n": len(rs), "n_t1": 0, "win_rate_pct": None, "avg_ret_pct": None}
        return {"n": len(rs), "n_t1": len(vals),
                "win_rate_pct": round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1),
                "avg_ret_pct": round(sum(vals) / len(vals), 2)}

    buckets = {}
    for name, cond in (("<3%", lambda x: x < 3), ("3%~5%", lambda x: 3 <= x < 5),
                       (">=5%", lambda x: x >= 5)):
        sel = [r for r in formal if r["竞价涨幅%"] != "" and cond(float(r["竞价涨幅%"]))]
        buckets[name] = bucket_stats(sel)

    out = {
        "date": date, "csv_rows": len(rows), "filled_t1": filled_t1,
        "filled_t3": filled_t3, "added": added,
        "formal_total": len(formal), "formal_with_t1": len(with_t1),
        "t1_win_rate_pct": round(sum(1 for v in t1 if v > 0) / len(t1) * 100, 1) if t1 else None,
        "t1_avg_pct": round(sum(t1) / len(t1), 2) if t1 else None,
        "t1_median_pct": round(statistics.median(t1), 2) if t1 else None,
        "trapped_rate_pct": round(len(trapped) / len(with_t1) * 100, 1) if with_t1 else None,
        "buckets": buckets,
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
