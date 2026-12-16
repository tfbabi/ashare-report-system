#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backtest_grid_surprise.py -- 竞价超预期门槛网格回测（为 2026-12-07 裁决备料）

口径与 auction_brief_kit.py / surprise_finalize.py 现行定义对齐：
- 竞价行：无成交守卫（open/settlement/trade/amount 任一 <=0 剔除），竞价涨幅自算
  chg = open/settlement - 1（不读快照 changepercent）。
- 剔 ST：快照名含 ST/退 或 base_info.st 任一命中即剔（从严）。
- 市值门：base_info.mktcap_yi >= 25 亿（缺失剔除，与 finalize 口径一致；
  注：base_info 为现行一期，历史日以现行市值近似，与生产回放惯例一致）。
- 量门：竞价额较昨日竞价快照不缩量（vr >= 0；基线缺失 vr=None 时保留，
  与 kit 一致）。基线＝日期之前最近一份金额有效行过半的竞价快照。
- 昨日特征（自昨收盘快照 close-<base>.json，base＝上一交易日）：
  amp = (high-low)/prev_close*100；high_pct/low_pct 同基；
  pullback = high_pct - ychg；recovery = ychg - low_pct。
- 主体固定条件：high_pct >= 7；探底固定条件：low_pct <= -7；
  探底与主体重合时主体优先（按主体基础口径 amp>8/回落>=5/最高>=7 判重合，
  与生产 main_super 先行构造、dip 排除 main 的结构一致）。
- 网格（主体）：amp > A, A∈{8,10,12}；pullback >= P, P∈{4,5,6}；
  F <= chg < C, F∈{-0.9,0,0.5,1.0}, C∈{3,5,8}。
  现行口径格＝(8,5,0.5,5)。
- 网格（探底）：amp > A；recovery >= R, R∈{4,5,6}；F/C 同上。
- 结算：竞价价（快照 open）买入 → 当日收盘（close-<D>.json 的 close）。
  统计：只数、胜率（收益>0 占比）、平均、中位。
- 另对现行口径格（主体）计算 MAIN_CAP=15/日（按回落降序截断）版本作对照。
"""
import csv
import glob
import json
import os
import statistics
import sys

HOME = os.path.expanduser("~")
HF = os.path.join(HOME, "workspace/goals/goal/hidden_files")
MD = os.path.join(HOME, "workspace/market-data")
OUT = os.path.join(HOME, "workspace/quant-tools/backtest-grid-surprise-20261127.csv")

AMP_GRID = [8, 10, 12]
PB_GRID = [4, 5, 6]
FLOOR_GRID = [-0.9, 0.0, 0.5, 1.0]
CAP_GRID = [3, 5, 8]
CURRENT = (8, 5, 0.5, 5)
MAIN_CAP = 15


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def stats(rets):
    if not rets:
        return (0, None, None, None)
    win = sum(1 for r in rets if r > 0) / len(rets) * 100
    return (len(rets), round(win, 1), round(statistics.mean(rets), 2),
            round(statistics.median(rets), 2))


def main():
    base_info = load_json(os.path.join(MD, "base_info.json"))
    close_dates = sorted(
        os.path.basename(p)[6:-5]
        for p in glob.glob(os.path.join(MD, "snapshots", "close-*.json")))
    auc_dates = sorted(
        os.path.basename(p)[len("auction-snapshot-"):-5]
        for p in glob.glob(os.path.join(HF, "auction-snapshot-*.json"))
        if ".test" not in p)

    # 竞价额基线（kit 口径：日期之前最近一份、金额有效行过半的快照）
    auc_amounts = {}
    for d in auc_dates:
        rows = load_json(os.path.join(HF, f"auction-snapshot-{d}.json"))
        amts = {}
        valid = 0
        for x in rows:
            try:
                a = float(x.get("amount") or 0)
            except (TypeError, ValueError):
                a = 0
            amts[x["code"]] = a
            if a > 0:
                valid += 1
        auc_amounts[d] = (amts, valid > len(rows) / 2 if rows else False)

    def baseline_for(d):
        prev = [x for x in auc_dates if x < d and auc_amounts[x][1]]
        return auc_amounts[prev[-1]][0] if prev else {}

    records = []  # 每条 = 某日某票通过固定门的候选（含全部特征与收益）
    day_diag = []
    for d in auc_dates:
        prev_closes = [x for x in close_dates if x < d]
        if not prev_closes or d not in close_dates:
            day_diag.append((d, "跳过：无昨收盘快照或无当日收盘快照"))
            continue
        base = prev_closes[-1]
        yday = {}
        for x in load_json(os.path.join(MD, "snapshots", f"close-{base}.json"))["rows"]:
            try:
                prev = float(x.get("prev_close") or 0)
                if prev <= 0:
                    continue
                hi = float(x.get("high") or 0); lo = float(x.get("low") or 0)
                ychg = float(x.get("chg_pct"))
            except (TypeError, ValueError):
                continue
            high_pct = (hi / prev - 1) * 100
            low_pct = (lo / prev - 1) * 100
            yday[x["code"]] = {
                "amp": (hi - lo) / prev * 100, "high_pct": high_pct,
                "low_pct": low_pct, "pullback": high_pct - ychg,
                "recovery": ychg - low_pct}
        close_map = {}
        for x in load_json(os.path.join(MD, "snapshots", f"close-{d}.json"))["rows"]:
            try:
                close_map[x["code"]] = float(x.get("close") or 0)
            except (TypeError, ValueError):
                continue
        base_amts = baseline_for(d)
        rows = load_json(os.path.join(HF, f"auction-snapshot-{d}.json"))
        n_cand = 0
        for x in rows:
            try:
                op = float(x.get("open") or 0); st = float(x.get("settlement") or 0)
                amt = float(x.get("amount") or 0); tr = float(x.get("trade") or 0)
            except (TypeError, ValueError):
                continue
            if op <= 0 or st <= 0 or tr <= 0 or amt <= 0:
                continue  # 无成交守卫
            code = x["code"]; name = x.get("name", "")
            info = base_info.get(code) or {}
            if "ST" in name or "退" in name or info.get("st"):
                continue
            cap = info.get("mktcap_yi")
            if cap is None or cap < 25:
                continue  # 市值门（缺失剔除）
            b = base_amts.get(code, 0)
            if b > 0 and amt < b:
                continue  # 竞价额缩量剔除（基线缺失保留）
            y = yday.get(code)
            if not y:
                continue
            close = close_map.get(code)
            if not close or close <= 0:
                continue
            chg = (op / st - 1) * 100
            records.append({
                "date": d, "code": code, "chg": chg,
                "amp": y["amp"], "high_pct": y["high_pct"],
                "low_pct": y["low_pct"], "pullback": y["pullback"],
                "recovery": y["recovery"],
                "ret": (close / op - 1) * 100})
            n_cand += 1
        flag = "（竞价快照部分缺行）" if len(rows) < 3000 else ""
        day_diag.append((d, f"base={base} 快照行 {len(rows)} 固定门后候选 {n_cand}{flag}"))

    print("== 逐日诊断 ==")
    for d, s in day_diag:
        print(f"  {d}: {s}")
    days_used = [d for d, s in day_diag if "候选" in s]
    print(f"可用交易日 {len(days_used)} 天：{days_used}")
    print(f"固定门后候选总条数 {len(records)}")

    out_rows = []
    # 主体网格
    for A in AMP_GRID:
        for P in PB_GRID:
            for F in FLOOR_GRID:
                for C in CAP_GRID:
                    rets = [r["ret"] for r in records
                            if r["amp"] > A and r["high_pct"] >= 7
                            and r["pullback"] >= P and F <= r["chg"] < C]
                    n, win, avg, med = stats(rets)
                    out_rows.append(["主体", A, P, F, C, n, win, avg, med,
                                     "现行" if (A, P, F, C) == CURRENT else ""])
    # 探底网格（主体优先：基础口径主体命中者不入探底）
    def is_main_base(r):
        return r["amp"] > 8 and r["high_pct"] >= 7 and r["pullback"] >= 5
    for A in AMP_GRID:
        for R in PB_GRID:
            for F in FLOOR_GRID:
                for C in CAP_GRID:
                    rets = [r["ret"] for r in records
                            if r["amp"] > A and r["low_pct"] <= -7
                            and r["recovery"] >= R and F <= r["chg"] < C
                            and not is_main_base(r)]
                    n, win, avg, med = stats(rets)
                    out_rows.append(["探底回升", A, R, F, C, n, win, avg, med,
                                     "现行" if (A, R, F, C) == CURRENT else ""])

    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["segment", "amp_gt", "pullback_gte(主体)/recovery_gte(探底)",
                    "chg_floor_gte", "chg_cap_lt", "n", "win_pct", "avg_pct",
                    "median_pct", "mark"])
        w.writerows(out_rows)
    print(f"\n全表已写 {OUT}（{len(out_rows)} 格）")

    def show(seg):
        cells = [r for r in out_rows if r[0] == seg and r[5] and r[5] >= 10]
        cells.sort(key=lambda r: -r[7])
        print(f"\n== {seg}：按平均收益排序（仅列 n>=10 的格）前 10 ==")
        for r in cells[:10]:
            print(f"  振幅>{r[1]} 门槛>={r[2]} 下限>={r[3]} 上限<{r[4]}: "
                  f"n={r[5]} 胜率{r[6]}% 平均{r[7]}% 中位{r[8]}% {r[9]}")
        print(f"== {seg}：后 10 ==")
        for r in cells[-10:]:
            print(f"  振幅>{r[1]} 门槛>={r[2]} 下限>={r[3]} 上限<{r[4]}: "
                  f"n={r[5]} 胜率{r[6]}% 平均{r[7]}% 中位{r[8]}% {r[9]}")
        cur = [r for r in out_rows if r[0] == seg and r[9] == "现行"]
        for r in cur:
            print(f"  【现行格】振幅>{r[1]} 门槛>={r[2]} 下限>={r[3]} 上限<{r[4]}: "
                  f"n={r[5]} 胜率{r[6]}% 平均{r[7]}% 中位{r[8]}%")
    show("主体")
    show("探底回升")

    # 现行格主体 + MAIN_CAP 15/日截断对照
    A, P, F, C = CURRENT
    by_day = {}
    for r in records:
        if r["amp"] > A and r["high_pct"] >= 7 and r["pullback"] >= P and F <= r["chg"] < C:
            by_day.setdefault(r["date"], []).append(r)
    capped = []
    for d, rs in by_day.items():
        rs.sort(key=lambda r: -r["pullback"])
        capped += [r["ret"] for r in rs[:MAIN_CAP]]
    n, win, avg, med = stats(capped)
    print(f"\n现行格主体加 MAIN_CAP=15/日截断：n={n} 胜率{win}% 平均{avg}% 中位{med}%")


if __name__ == "__main__":
    main()
