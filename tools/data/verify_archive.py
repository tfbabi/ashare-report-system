#!/usr/bin/env python3
"""行情主档准确性验收（2026-11-08 用户要求「确保准确性」后建，可复跑）。

四查：
 1) 完整性：每只文件日期递增唯一、OHLC 自洽（low≤open/close≤high）、末根日期分布；
 2) 拼接缝：2021–2023 段单日涨跌幅 >20.5% 且前一交易日间隔 ≤10 天的异常点
    （前复权序列正常不会有，出现＝两段拼接复权口径不一致的嫌疑，人工核）；
 3) 活源对账：随机抽样与腾讯前复权日K现拉比对最近 20 根收盘价（须逐分相等）；
 4) 计算器 A/B：table_fields 的形态/连涨，本地档口径 vs 现拉口径逐只比对。
用法：python3 verify_archive.py [--sample 30]
"""
import argparse, json, random, subprocess, sys
from pathlib import Path

ARCH = Path.home() / "workspace/market-data/qfq5y"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, default=30)
    args = ap.parse_args()
    files = sorted(p for p in ARCH.glob("*.json") if len(p.stem) == 6 and p.stem.isdigit())
    bad_order, bad_ohlc, seam_flags, last_dates = [], [], [], {}
    total_rows = 0
    for p in files:
        try:
            rows = json.loads(p.read_text())
        except Exception:
            bad_order.append((p.stem, "json坏"))
            continue
        total_rows += len(rows)
        dates = [r["date"] for r in rows]
        if dates != sorted(dates) or len(set(dates)) != len(dates):
            bad_order.append((p.stem, "日期乱序/重复"))
        last_dates[dates[-1] if dates else "-"] = last_dates.get(dates[-1] if dates else "-", 0) + 1
        prev = None
        for r in rows:
            if not (r["low"] - 0.001 <= min(r["open"], r["close"]) and max(r["open"], r["close"]) <= r["high"] + 0.001):
                bad_ohlc.append((p.stem, r["date"]))
                break
            if prev is not None and prev["close"] > 0 and r["date"] < "2024-01-01":
                chg = abs(r["close"] / prev["close"] - 1) * 100
                gap = (hash(r["date"]) and None)  # 占位，下行用日期差
                if chg > 20.5:
                    from datetime import date
                    d1 = date.fromisoformat(prev["date"]); d2 = date.fromisoformat(r["date"])
                    if (d2 - d1).days <= 10:
                        seam_flags.append((p.stem, r["date"], round(chg, 1)))
            prev = r
    print(f"[完整性] 文件 {len(files)} 总行 {total_rows} 日期问题 {len(bad_order)} OHLC问题 {len(bad_ohlc)}")
    if bad_order[:5]: print("  日期问题样本:", bad_order[:5])
    if bad_ohlc[:5]: print("  OHLC样本:", bad_ohlc[:5])
    print("  末根日期分布(前5):", sorted(last_dates.items(), reverse=True)[:5])
    print(f"[拼接缝] 异常点 {len(seam_flags)} 例:", seam_flags[:10])

    # 3) 活源对账
    sys.path.insert(0, str(Path.home() / "workspace/quant-tools"))
    from table_fields import daily_closes, symbol_of, form_info
    random.seed(20261108)
    sample = random.sample(files, min(args.sample, len(files)))
    mismatch, checked = [], 0
    for p in sample:
        code = p.stem
        rows = json.loads(p.read_text())
        live = daily_closes(symbol_of(code))
        if not live:
            continue
        live_map = dict(live)
        pairs = [(r["date"], r["close"]) for r in rows if r["date"] in live_map][-20:]
        if not pairs:
            continue
        checked += 1
        for d, c in pairs:
            if abs(live_map[d] - c) > 0.005:
                mismatch.append((code, d, c, live_map[d]))
                break
    print(f"[活源对账] 抽查 {checked} 只 最近20根 不一致 {len(mismatch)} 例:", mismatch[:5])

    # 4) 计算器 A/B（同一函数，强制走网络口径对照本地口径）
    import table_fields as tf
    ab_diff = []
    for p in sample[:15]:
        code = p.stem
        rows = json.loads(p.read_text())
        price = rows[-1]["close"]; today = rows[-1]["date"]
        a = form_info(code, symbol_of(code), price, today)
        saved = tf.archive_closes
        tf.archive_closes = lambda c: []
        try:
            b = form_info(code, symbol_of(code), price, today)
        finally:
            tf.archive_closes = saved
        if a != b:
            ab_diff.append((code, a, b))
    print(f"[计算器A/B] 15 只 本地vs现拉 不一致 {len(ab_diff)} 例:", ab_diff[:5])


if __name__ == "__main__":
    main()
