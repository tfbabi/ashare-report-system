#!/usr/bin/env python3
"""情绪/宽度日序列（2026-11-08 用户点选 B：脚本化，替代人工留痕）。

数据源全本地：日K主档（A/D、63日新高新低、McClellan、Zweig）＋收盘快照
（自算涨跌停/炸板）＋东财双池（涨停池口径、连板高度、昨涨停溢价）。
输出 ~/workspace/market-data/breadth_series.json（按日期），每晚全量重算
（约数分钟，挂在日增量之后）。口径注记：主档回填段 A/D 为主档覆盖口径
（n 字段记录当日覆盖只数）；快照/双池覆盖的日期以各自口径字段并存，不调和。
"""
import json, os, sys
from pathlib import Path

ROOT = Path.home() / "workspace/market-data"
ARCH = ROOT / "qfq5y"


def board_limit(code, st):
    if st: return 0.05
    if code.startswith(("30", "68")): return 0.20
    if code.startswith(("43", "83", "87", "92")): return 0.30
    return 0.10


def limit_price(prev, lim):
    import decimal
    return float((decimal.Decimal(str(prev)) * (1 + decimal.Decimal(str(lim)))).quantize(
        decimal.Decimal("0.01"), rounding=decimal.ROUND_HALF_UP))


def main():
    base = json.loads((ROOT / "base_info.json").read_text())
    st_set = {c for c, v in base.items() if v.get("st")}
    per_date = {}

    def slot(d):
        return per_date.setdefault(d, {"adv": 0, "dec": 0, "flat": 0, "n": 0, "nh63": 0, "nl63": 0})

    files = [p for p in ARCH.glob("*.json") if len(p.stem) == 6 and p.stem.isdigit()]
    for p in files:
        try:
            rows = json.loads(p.read_text())
        except Exception:
            continue
        closes = [r["close"] for r in rows]
        for i, r in enumerate(rows):
            s = slot(r["date"]); s["n"] += 1
            if i > 0:
                if closes[i] > closes[i - 1]: s["adv"] += 1
                elif closes[i] < closes[i - 1]: s["dec"] += 1
                else: s["flat"] += 1
            if i >= 63:
                w = closes[i - 63:i]
                if closes[i] > max(w): s["nh63"] += 1
                if closes[i] < min(w): s["nl63"] += 1

    # 收盘快照覆盖（自算涨跌停/炸板＋昨涨停溢价）
    snaps = sorted((ROOT / "snapshots").glob("close-*.json"))
    prev_zt_codes = None
    for sp in snaps:
        date = sp.stem.replace("close-", "")
        d = json.loads(sp.read_text())
        rows = d["rows"]
        s = per_date.setdefault(date, {"adv": 0, "dec": 0, "flat": 0, "n": 0, "nh63": 0, "nl63": 0})
        zt = dt = touched = 0
        today_zt = []
        rets = {r["code"]: r for r in rows}
        for r in rows:
            prev = r.get("prev_close") or 0
            if prev <= 0 or r["close"] <= 0: continue
            lim = board_limit(r["code"], r["code"] in st_set)
            lp = limit_price(prev, lim); dp = limit_price(prev, -lim)
            if r["close"] >= lp - 0.001: zt += 1; today_zt.append(r["code"])
            elif (r.get("high") or 0) >= lp - 0.001: touched += 1
            if r["close"] <= dp + 0.001: dt += 1
        s["zt_self"], s["dt_self"] = zt, dt
        s["zha_ban"] = touched
        s["seal_rate"] = round(zt / (zt + touched) * 100, 1) if (zt + touched) else None
        if prev_zt_codes:
            vals = [(rets[c]["close"] / rets[c]["prev_close"] - 1) * 100 for c in prev_zt_codes
                    if c in rets and rets[c].get("prev_close")]
            if vals:
                vals.sort()
                s["prev_zt_premium"] = round(sum(vals) / len(vals), 2)
                s["prev_zt_median"] = round(vals[len(vals) // 2], 2)
                s["prev_zt_red"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1)
        prev_zt_codes = today_zt

    # 东财双池覆盖
    for pf in sorted((ROOT / "pools").glob("zt-*.json")):
        date = pf.stem.replace("zt-", "")
        d = json.loads(pf.read_text())
        s = per_date.setdefault(date, {"adv": 0, "dec": 0, "flat": 0, "n": 0, "nh63": 0, "nl63": 0})
        pool = d["pool"]
        s["zt_pool"] = d["count"]
        lbcs = [r.get("lbc") or 0 for r in pool]
        s["max_lbc"] = max(lbcs) if lbcs else 0
        s["lianban"] = sum(1 for x in lbcs if x >= 2)
    for pf in sorted((ROOT / "pools").glob("dt-*.json")):
        date = pf.stem.replace("dt-", "")
        s = per_date.setdefault(date, {"adv": 0, "dec": 0, "flat": 0, "n": 0, "nh63": 0, "nl63": 0})
        s["dt_pool"] = json.loads(pf.read_text())["count"]

    dates = sorted(d for d in per_date if per_date[d]["n"] >= 100)
    ema19 = ema39 = zweig = None
    out = {}
    for d in dates:
        s = per_date[d]
        tot = s["adv"] + s["dec"]
        s["ad_ratio"] = round(s["adv"] / tot * 100, 2) if tot else None
        s["net"] = s["adv"] - s["dec"]
        ram = (s["adv"] - s["dec"]) / tot * 1000 if tot else 0.0
        ema19 = ram if ema19 is None else ema19 + (ram - ema19) * (2 / 20)
        ema39 = ram if ema39 is None else ema39 + (ram - ema39) * (2 / 40)
        s["mcclellan"] = round(ema19 - ema39, 1)
        ratio = s["adv"] / tot if tot else 0.0
        zweig = ratio if zweig is None else zweig + (ratio - zweig) * (2 / 11)
        s["zweig10"] = round(zweig * 100, 2)
        out[d] = s
    json.dump({"built_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
               "days": len(out), "series": out},
              open(ROOT / "breadth_series.json", "w"), ensure_ascii=False)
    last = dates[-1] if dates else "-"
    print(f"breadth ok days={len(out)} last={last} {out.get(last)}")


if __name__ == "__main__":
    main()
