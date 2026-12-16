#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""触发位晨报（全脚本，零判断，2026-11-27 用户点名新建）。

池口径与 shadow_trigger_check.build_pool 完全一致（直接 import 复用）：
近 5 日放量长上影（摸高 ≥+7%、回落 ≥4 点、收盘 ≥-2%、量 ≥1.8 倍 20 日均量），
其后收盘不破上影日低点×0.97 与上影日收盘×0.95，昨收距 120 日高 ≤-20%，
剔 ST、市值 ≥20 亿。触发位＝上影高点（同窗多个试盘日取群上沿＝最高的高点）。

每交易日 08:25 由钩子调用（--auto）：用最新收盘归档算池，逐只算昨收距
触发位 %，按距离升序生成邮件直发 you@example.com；距离 ≤3% 置顶加 🔥，
>10% 的只计数不列行。非交易日/未到点/已发过一律静默（输出 JSON 决策行）。

用法：
  python3 shadow_morning_report.py --auto          # 钩子模式
  python3 shadow_morning_report.py --date 2026-11-30 --dry-run   # 干跑出样张（不发信）
状态文件：~/hooks/state/shadow-morning-report.json
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
STATE_PATH = os.path.expanduser("~/hooks/state/shadow-morning-report.json")
DRY_ENV = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"


def cluster_trig(code, anchor_date, upto):
    """同窗（近 5 个交易日）内所有合格上影日的高点取群上沿，并数试盘次数。
    合格口径与 build_pool 内层判定逐字一致。返回 (群上沿, 试盘次数)。"""
    adir = os.path.join(WS, "market-data/qfq5y")
    try:
        bars = json.load(open(os.path.join(adir, f"{code}.json")))
    except (OSError, ValueError):
        return None, 0
    bars = [b for b in bars if b["date"] < upto]
    if len(bars) < 25:
        return None, 0
    highs, cnt = [], 0
    for i in range(len(bars) - 5, len(bars)):
        b, pb = bars[i], bars[i - 1]
        hipct = (b["high"] / pb["close"] - 1) * 100
        clpct = (b["close"] / pb["close"] - 1) * 100
        avg20 = sum(x["vol"] for x in bars[i - 20:i]) / 20
        if (hipct >= 7.0 and (hipct - clpct) >= 4.0 and clpct >= -2.0
                and avg20 > 0 and b["vol"] >= 1.8 * avg20):
            cnt += 1
            highs.append(b["high"])
    if not highs:
        return None, 0
    return max(highs), cnt


def build_report(date):
    """返回 (md_text, subject, stats)。date＝晨报日（池用 <date 的日K）。"""
    from shadow_trigger_check import build_pool
    pool = build_pool(date)
    base = json.load(open(os.path.join(WS, "market-data/base_info.json"), encoding="utf-8"))
    adir = os.path.join(WS, "market-data/qfq5y")
    rows = []
    for code, p in pool.items():
        try:
            bars = json.load(open(os.path.join(adir, f"{code}.json")))
        except (OSError, ValueError):
            continue
        bars = [b for b in bars if b["date"] < date]
        if not bars:
            continue
        last_close = bars[-1]["close"]
        trig, cnt = cluster_trig(code, p["sdate"], date)
        if trig is None:
            trig, cnt = p["trig"], 1
        dist = (trig / last_close - 1) * 100
        rows.append({"code": code, "name": p["name"], "trig": trig,
                     "close": last_close, "dist": dist, "sdate": p["sdate"],
                     "cnt": cnt, "pre_fired": bool(p.get("pre_fired"))})
    rows.sort(key=lambda r: r["dist"])
    near = [r for r in rows if r["dist"] <= 3.0]
    mid = [r for r in rows if 3.0 < r["dist"] <= 10.0]
    far = [r for r in rows if r["dist"] > 10.0]
    L = [f"# 触发位晨报 · {date}", "",
         f"上影试盘池共 {len(rows)} 只（口径：近 5 日放量长上影＋横住消化＋距 120 日高 ≤-20%）。"
         f"昨收距触发位 ≤3% 的 {len(near)} 只置顶；3%~10% {len(mid)} 只；"
         f">10% 的 {len(far)} 只只计数不列行。触发位＝上影高点（群上沿）。", ""]
    shown = near + mid
    if shown:
        L += ["| 名称 | 触发位 | 昨收 | 距离% | 上影日 | 试盘次数 |", "|---|---|---|---|---|---|"]
        for r in shown:
            mark = "🔥 " if r["dist"] <= 3.0 else ""
            fired = "（昨收已站上）" if r["dist"] <= 0 else ""
            L.append(f"| {mark}{r['name']}{fired} | {r['trig']:.2f} | {r['close']:.2f} | "
                     f"{r['dist']:+.2f}% | {r['sdate'][5:]} | {r['cnt']} |")
        L.append("")
    L.append("脚本机械生成：池与触发位按定版上影口径现算，距离＝触发位/昨收−1。")
    subject = f"触发位晨报-{date}"
    return "\n".join(L), subject, {"pool": len(rows), "near": len(near),
                                   "mid": len(mid), "far": len(far), "rows": rows}


def send_md(md_text, subject):
    tmp = tempfile.mkdtemp(prefix="shadow-morning-")
    md_path = os.path.join(tmp, "r.md")
    html_path = os.path.join(tmp, "r.html")
    open(md_path, "w", encoding="utf-8").write(md_text)
    r = subprocess.run([os.path.join(WS, "pdf-tools/venv/bin/python"),
                        os.path.join(WS, "pdf-tools/md_to_html_email.py"), md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False
    r = subprocess.run([sys.executable, os.path.join(WS, "quant-tools/send_raw.py"),
                        "--subject", subject, "--html", html_path, "--to", "you@example.com"],
                       capture_output=True, text=True, timeout=180)
    return r.returncode in (0, 3)


def main():
    args = sys.argv[1:]
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    if "--date" in args:
        date = args[args.index("--date") + 1]
    dry = "--dry-run" in args or DRY_ENV

    def silent(reason, **kw):
        print(json.dumps({"decision": "silent", "reason": reason, **kw}, ensure_ascii=False))

    if "--auto" in args:
        try:
            from trade_calendar import is_trade_day
            if not is_trade_day(now.date()):
                return silent("非交易日")
        except Exception:
            pass
        if not ("08:20" <= now.strftime("%H:%M") <= "08:40"):
            return silent("未到 08:25 窗口")
        st = {}
        if os.path.exists(STATE_PATH):
            try:
                st = json.load(open(STATE_PATH))
            except (OSError, ValueError):
                st = {}
        if st.get("sent_date") == date:
            return silent("今日已发")
        md, subject, stats = build_report(date)
        if send_md(md, subject):
            if not DRY_ENV:
                os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
                json.dump({"sent_date": date, "pool": stats["pool"]},
                          open(STATE_PATH, "w"), ensure_ascii=False)
            return silent(f"已直发：池 {stats['pool']} 只，≤3% {stats['near']} 只")
        print(json.dumps({"decision": "wake", "reason": "触发位晨报发送失败",
                          "events": [{"date": date, "pool": stats["pool"]}]}, ensure_ascii=False))
        return
    # 干跑/手工：出样张
    md, subject, stats = build_report(date)
    print(f"主题：{subject}")
    print(md)
    print(f"\n[干跑] 池 {stats['pool']} 只｜≤3% {stats['near']}｜3~10% {stats['mid']}｜>10% {stats['far']}"
          + ("（未发送）" if dry else "（手工模式未发送，加 --auto 由钩子发送）"))


if __name__ == "__main__":
    main()
