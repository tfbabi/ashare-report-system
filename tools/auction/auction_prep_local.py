#!/usr/bin/env python3
"""竞价预备池 · 本地脚本版（2026-11-08 用户定：替代 08:50 agent 任务的逐只现拉）。

用本地资产算次日竞价所需的候选特征，产物格式与旧 agent 版完全一致：
  goals/goal/hidden_files/auction-prep-<target>.json
  goals/goal/hidden_files/auction-universe-<target>.json

数据源（全本地、零网络）：
  - 昨收底盘：market-data/snapshots/close-<base>.json 优先；
    缺失时回退既有 auction-universe-<target>.json 的 rows；
    再缺失时用 qfq5y 主档 + base_info 现拼（amount 为收盘价近似）。
  - 特征：qfq5y 五年主档（MA/距高/VWAP120/上影/量比全本地算）。
  - 题材/概念：base_info 行业 + concept_map（口径与旧版东财 F10 略有差异，已知）。
  - prev_lists：market-data/picks_day/<base>.json 当日提及台账。

用法：
  python3 auction_prep_local.py [--date YYYY-MM-DD] [--base YYYY-MM-DD]
                                 [--out-dir DIR] [--dry-run]
  --date 为竞价日（目标日），--base 为其前一交易日（收盘数据日）。
  两者省略时：base=主档最新日期，date=其后第一个交易日。
"""
import argparse, json, os, sys
from datetime import datetime

ROOT = os.path.expanduser("~/workspace")
MD = os.path.join(ROOT, "market-data")
HF = os.path.join(ROOT, "goals/goal/hidden_files")
QFQ = os.path.join(MD, "qfq5y")


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def limit_pct(code):
    if code.startswith(("30", "688")):
        return 19.7
    if code.startswith(("920", "8", "4")):
        return 29.7
    return 9.8


def next_trade_day(base):
    sys.path.insert(0, os.path.join(ROOT, "quant-tools"))
    try:
        from trade_calendar import next_trading_day  # type: ignore
        return str(next_trading_day(base))[:10]
    except Exception:
        # 兜底：跳过周末（节假日不精确，仅兜底）
        from datetime import date, timedelta
        y, m, d = map(int, base.split("-"))
        cur = date(y, m, d) + timedelta(days=1)
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        return cur.isoformat()


def symbol_of(code):
    # 2026-11-10：close 快照是精简行、没有 symbol 字段，原样透传会让
    # universe 文件 symbol 全空，并顺着 auction_fetch 的 name_map 污染
    # 竞价快照（竞价放量筛选器今早因此 101 只过筛只剩 5 只）。一律兜底现算。
    if code.startswith("92"):
        return "bj" + code
    if code.startswith(("60", "68")):
        return "sh" + code
    return "sz" + code


def build_universe_rows(base, target):
    """返回 (rows, source_note)。rows 字段与旧 universe 文件一致。"""
    snap = os.path.join(MD, "snapshots", f"close-{base}.json")
    if os.path.exists(snap):
        d = load_json(snap)
        srows = d["rows"] if isinstance(d, dict) else d
        rows = []
        for r in srows:
            rows.append({
                "symbol": r.get("symbol") or symbol_of(r["code"]),
                "code": r["code"], "name": r["name"],
                "prev_close": r["close"], "gain_pct": r.get("chg_pct"),
                "amount_yi": r.get("amount_yi"), "mktcap_yi": r.get("mktcap_yi"),
                "is_st": "ST" in str(r["name"]).upper(), "in_universe": True,
            })
        return rows, f"close 快照 close-{base}.json"
    uni = os.path.join(HF, f"auction-universe-{target}.json")
    if os.path.exists(uni):
        d = load_json(uni)
        return d["rows"], f"既有 universe-{target} rows 回退"
    # 最后兜底：主档 + base_info 现拼（amount=vol*close 近似）
    bi = load_json(os.path.join(MD, "base_info.json"))
    rows = []
    for code, info in bi.items():
        p = os.path.join(QFQ, f"{code}.json")
        if not os.path.exists(p):
            continue
        bars = load_json(p)
        idx = next((i for i, b in enumerate(bars) if b["date"] == base), None)
        if idx is None or idx == 0:
            continue
        b, pb = bars[idx], bars[idx - 1]
        rows.append({
            "symbol": symbol_of(code), "code": code, "name": info["name"],
            "prev_close": b["close"],
            "gain_pct": round((b["close"] / pb["close"] - 1) * 100, 2) if pb["close"] else None,
            "amount_yi": round(b["vol"] * b["close"] / 10000.0, 2),
            "mktcap_yi": info.get("mktcap_yi"),
            "is_st": bool(info.get("st")), "in_universe": True,
        })
    return rows, "主档+base_info 现拼（近似）"


def features(code, base):
    """从主档算候选特征；返回 dict 或 None（档缺失/数据不足）。"""
    p = os.path.join(QFQ, f"{code}.json")
    if not os.path.exists(p):
        return None
    bars = load_json(p)
    # 取 ≤base 的最后一根（停牌股/北交所档缺日时用其最近交易日，不整只丢弃）
    idx = None
    for i, b in enumerate(bars):
        if b["date"] <= base:
            idx = i
        else:
            break
    if idx is None or idx < 1:
        return None
    closes = [b["close"] for b in bars[: idx + 1]]
    b = bars[idx]

    def ma(n):
        return round(sum(closes[-n:]) / n, 2) if len(closes) >= n else None

    ma5 = ma(5)
    w250 = bars[max(0, idx - 249): idx + 1]
    high250 = max(x["high"] for x in w250)
    w120 = bars[max(0, idx - 119): idx + 1]
    sv = sum(x["vol"] for x in w120)
    vwap120 = round(sum(x["vol"] * x["close"] for x in w120) / sv, 2) if sv else None
    upper = (b["high"] - max(b["open"], b["close"])) / b["close"] * 100 if b["close"] else 0.0
    w20 = bars[max(0, idx - 19): idx + 1]
    v20 = sum(x["vol"] for x in w20) / len(w20)
    lim = limit_pct(code)
    zt_y = False
    zt5 = False
    for j in range(max(1, idx - 4), idx + 1):
        g = (bars[j]["close"] / bars[j - 1]["close"] - 1) * 100 if bars[j - 1]["close"] else 0
        if g >= lim - 0.3:
            zt5 = True
            if j == idx:
                zt_y = True
    return {
        "ma5": ma5, "ma10": ma(10), "ma20": ma(20), "ma60": ma(60),
        "dist_high250_pct": round((b["close"] / high250 - 1) * 100, 2) if high250 else None,
        "vwap120": vwap120,
        "upper_shadow_pct": round(upper, 2),
        "above_ma5": bool(ma5 and b["close"] > ma5),
        "vol_ratio20": round(b["vol"] / v20, 2) if v20 else None,
        "zt_yesterday": zt_y, "zt_last5d": zt5,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date"); ap.add_argument("--base")
    ap.add_argument("--out-dir", default=HF)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    base = args.base
    if not base:
        # 主档最新日期：取指数档末根
        idx_bars = load_json(os.path.join(QFQ, "indices", "000001.json")) \
            if os.path.exists(os.path.join(QFQ, "indices", "000001.json")) else None
        if idx_bars:
            base = idx_bars[-1]["date"]
        else:
            b = load_json(os.path.join(QFQ, "000002.json"))
            base = b[-1]["date"]
    target = args.date or next_trade_day(base)

    bi = load_json(os.path.join(MD, "base_info.json"))
    cm = load_json(os.path.join(MD, "concept_map.json")).get("map", {})

    rows, src_note = build_universe_rows(base, target)
    ex_st = ex_cap = ex_np = 0
    universe = {}
    for r in rows:
        code = r["code"]
        info = bi.get(code, {})
        is_st = bool(info.get("st")) or "ST" in str(r["name"]).upper()
        cap = r.get("mktcap_yi") or info.get("mktcap_yi")
        r["is_st"] = is_st
        r["mktcap_yi"] = cap
        if is_st:
            ex_st += 1; r["in_universe"] = False; continue
        if not r.get("prev_close"):
            ex_np += 1; r["in_universe"] = False; continue
        # 2026-11-12 用户定：取消总市值上限，市值只保留为候选字段、不作剔除条件。
        r["in_universe"] = True
        universe[code] = r

    # 候选超集
    reasons = {}
    def add(code, why):
        reasons.setdefault(code, []).append(why)
    top800 = sorted(universe.values(), key=lambda r: -(r.get("amount_yi") or 0))[:800]
    for r in top800:
        add(r["code"], "amount_top800")
    for code, r in universe.items():
        if r.get("gain_pct") is not None and r["gain_pct"] >= 5:
            add(code, "gain_ge5")
    picks_path = os.path.join(MD, "picks_day", f"{base}.json")
    prev_codes = set()
    if os.path.exists(picks_path):
        pd_ = load_json(picks_path)
        entries = pd_ if isinstance(pd_, list) else pd_.get("entries", [])
        for e in entries:
            c = e.get("code")
            if c:
                prev_codes.add(str(c).zfill(6))
    feat_cache = {}
    # zt_last5d 是主选择条件之一：须对全宇宙逐只扫近 5 日，不能只查已入围者
    for code in universe:
        f = features(code, base)
        if f:
            feat_cache[code] = f
            if f["zt_last5d"]:
                add(code, "zt_last5d")
    for code in prev_codes:
        if code in universe:
            add(code, "prev_lists")

    candidates = {}
    failed = []
    for code, whys in reasons.items():
        f = feat_cache.get(code) or features(code, base)
        if not f:
            failed.append(code); continue
        r = universe[code]
        info = bi.get(code, {})
        candidates[code] = {
            "name": r["name"], "prev_close": r["prev_close"],
            "amount_yi": r.get("amount_yi"), "mktcap_yi": r.get("mktcap_yi"),
            "ma5": f["ma5"], "ma10": f["ma10"], "ma20": f["ma20"], "ma60": f["ma60"],
            "dist_high250_pct": f["dist_high250_pct"], "vwap120": f["vwap120"],
            "upper_shadow_pct": f["upper_shadow_pct"], "above_ma5": f["above_ma5"],
            "theme": info.get("industry", ""), "concepts": cm.get(code, []),
            "zt_yesterday": f["zt_yesterday"], "zt_last5d": f["zt_last5d"],
            "vol_ratio20": f["vol_ratio20"],
            "reasons": sorted(set(whys)),
        }

    snap_base = os.path.join(HF, f"auction-snapshot-{base}.json")
    if os.path.exists(snap_base):
        n = len(load_json(snap_base))
        baseline_note = f"auction-snapshot-{base}.json 在位（{n} 行）"
    else:
        baseline_note = f"auction-snapshot-{base}.json 缺失"

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prep = {
        "date": target, "base_date": base, "generated_at": now,
        "note": f"脚本版 auction_prep_local.py 本地生成（底盘来源：{src_note}）；概念口径=concept_map，与旧版东财F10略有差异。",
        "universe_count": len(universe),
        "candidate_count": len(candidates),
        "counts": {
            "amount_top800": sum(1 for c in candidates.values() if "amount_top800" in c["reasons"]),
            "zt_last5d_pool": sum(1 for c in candidates.values() if "zt_last5d" in c["reasons"]),
            "prev_lists": sum(1 for c in candidates.values() if "prev_lists" in c["reasons"]),
            "phaseB_failed": len(failed), "em_empty": 0,
        },
        "baseline_snapshot_prev_trade_day": baseline_note,
        "candidates": candidates, "failed": failed,
    }
    uni_out = {
        "date": target, "base_date": base, "generated_at": now,
        "note": f"脚本版 auction_prep_local.py 生成；底盘来源：{src_note}。",
        "snapshot_rows": len(rows), "universe_count": len(universe),
        "excluded_st": ex_st, "excluded_mktcap_gt_1000yi": ex_cap,
        "excluded_noprice": ex_np, "rows": rows,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    pp = os.path.join(args.out_dir, f"auction-prep-{target}.json")
    up = os.path.join(args.out_dir, f"auction-universe-{target}.json")
    if not args.dry_run:
        with open(pp, "w", encoding="utf-8") as f:
            json.dump(prep, f, ensure_ascii=False)
        with open(up, "w", encoding="utf-8") as f:
            json.dump(uni_out, f, ensure_ascii=False)
    print(f"竞价预备池 {target} 已生成（脚本版）：宇宙 {len(universe)} 只、候选 {len(candidates)} 只；base={base}；底盘={src_note}；failed={len(failed)}")
    print(f"counts: {prep['counts']}")
    if not args.dry_run:
        # 2026-11-18 prepfix（用户批准）：停 prerank 生成链——prep 写完
        # 后不再自动调用 auction_prerank.build_prerank()。prerank 旧
        # 文件保留不删、auction_prerank.py 本体保留备查，但不再有
        # 任何任务读取它（direction 任务已改用昨晚晚间八份与昨日
        # 《竞价方向》报告的方向定性作隔夜预期基准）。
        pass
    if args.dry_run:
        dp = f"/tmp/prep-dryrun-{target}.json"
        with open(dp, "w", encoding="utf-8") as f:
            json.dump(prep, f, ensure_ascii=False)
        print(f"dry-run 产物: {dp}")


if __name__ == "__main__":
    main()
