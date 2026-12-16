#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
尾盘长上影线机械扫描（2026-11-17 用户定：尾盘选股再加一个长上影名单）。

以尾盘时点全市场快照（共享缓存 intraday-latest.json，即尾盘选股所用快照）
为基准，全市场机械筛选当日长上影线个股：剔 ST、停牌/无成交不算。
口径（昨收口径）：
  振幅       = (最高 - 最低) / 昨收
  上影线幅度 = (最高 - max(开盘, 现价)) / 昨收
  上影占比   = 上影线 / (最高 - 最低)
入选：振幅 ≥3%、上影线幅度 ≥2%、上影占比 ≥45%；按上影线幅度降序取前 40 只。
用法：tail_shadow_scan.py --date <日期> [--snapshot <json>] [--out <md>]
产物：一段可直接并入尾盘合并稿的 md（小节标题＋表），stdout 同步输出计数 JSON。
"""
import argparse, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market_data as _md

BASE = os.path.expanduser("~/workspace/market-data")
SNAP = os.path.join(BASE, "snapshots", "intraday-latest.json")


def f(v):
    try:
        return float(v)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--snapshot", default=SNAP)
    ap.add_argument("--out", default="")
    ap.add_argument("--top", type=int, default=40)
    a = ap.parse_args()

    snap = json.load(open(a.snapshot))
    rows = snap if isinstance(snap, list) else snap.get("rows", [])
    base = json.load(open(os.path.join(BASE, "base_info.json")))
    items = base if isinstance(base, list) else base.get("stocks", base)
    if isinstance(items, dict):
        items = list(items.values())
    info = {}
    for it in items:
        if isinstance(it, dict) and it.get("code"):
            info[str(it["code"])] = it

    picked = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol", ""))
        code = sym[2:] if sym[:2] in ("sh", "sz", "bj") else sym
        name = r.get("name", "")
        o, h, l = f(r.get("open")), f(r.get("high")), f(r.get("low"))
        px, prev = f(r.get("trade")), f(r.get("settlement"))
        vol = f(r.get("volume"))
        if prev <= 0 or px <= 0 or vol <= 0 or h <= l:
            continue
        bi = info.get(code, {})
        if bi.get("is_st") or "ST" in str(name).upper():
            continue
        # 昨日成交额硬门（2026-12-02 用户定）：昨额＜8000万不进名单，
        # 数据走共享 helper（close 快照 amount_yi），取不到按不达标。
        if not _md.prev_amount_ok(code, a.date):
            continue
        amp = (h - l) / prev * 100
        upper = h - max(o, px)
        upper_pct = upper / prev * 100
        share = upper / (h - l) * 100 if h > l else 0.0
        if amp >= 3.0 and upper_pct >= 2.0 and share >= 45.0:
            picked.append({
                "code": code, "name": name or bi.get("name", ""),
                "theme": bi.get("industry") or "—",
                "chg": (px / prev - 1) * 100, "price": px,
                "amp": amp, "upper": upper_pct, "share": share,
            })
    picked.sort(key=lambda x: -x["upper"])
    picked = picked[: a.top]

    out = [f"## 长上影线名单（机械扫描，尾盘快照口径）",
           f"口径：振幅 ≥3%、上影线幅度（高点至开盘/现价较高者，昨收口径）≥2%、上影占振幅 ≥45%，剔 ST、昨额 ≥8000万（昨额硬门），按上影线幅度降序，共 {len(picked)} 只。",
           "",
           "| 名称 | 题材 | 涨幅（现价） | 振幅 | 上影线 | 上影占比 |",
           "|---|---|---|---|---|---|"]
    for p in picked:
        out.append(f"| {p['name']} | {p['theme']} | {p['chg']:+.2f}%（{p['price']:.2f}） | "
                   f"{p['amp']:.1f}% | {p['upper']:.1f}% | {p['share']:.0f}% |")
    text = "\n".join(out) + "\n"
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    print(json.dumps({"date": a.date, "picked": len(picked),
                      "top1": picked[0]["name"] if picked else None},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
