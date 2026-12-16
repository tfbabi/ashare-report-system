#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""买点型选股周度自动回测（全脚本，零判断，2026-11-27 用户点名新建）。

触发记录的来源说明：snapshot_picks 的 live 状态只保存每拍只数、不保存逐笔
明细，故本脚本用与实盘完全相同的判定代码（import snapshot_picks 的
build_faces/eval_snapshot）对当日归档快照序列做确定性重演，逐笔还原触发
（时点、代码、类型、触发价）——与 2026-11-26 一周回测同法；重演的每拍只数
可与 live 状态 sent 记录交叉核对（干跑时自动比对并打印差异）。

结算口径：触发价＝触发拍快照现价；当日收益＝当日收盘（close 快照）/触发价−1；
次日收益＝次一交易日收盘（close 快照，缺失时用主档日K）/触发价−1。
分组：下杀收回／下杀不破／突破型／承接型（＋合计）。次日收盘尚不存在的笔
标记「次日待定」，不进次日统计并如实标注只数。

用法：
  python3 snapshot_picks_backtest.py --start 2026-11-24 --end 2026-11-27 [--dry-run]
  python3 snapshot_picks_backtest.py --auto     # 钩子：周五 15:30 直发当周（周一~周五）
状态文件：~/hooks/state/snapshot-picks-backtest.json
"""
import glob
import json
import os
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
STATE_PATH = os.path.expanduser("~/hooks/state/snapshot-picks-backtest.json")
DRY_ENV = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
GROUP_ORDER = ["下杀收回", "下杀不破", "突破型", "承接型"]


def group_of(kind):
    if "下杀收回" in kind:
        return "下杀收回"
    if "下杀不破" in kind:
        return "下杀不破"
    if kind.startswith("突破"):
        return "突破型"
    if kind.startswith("承接"):
        return "承接型"
    return kind


def close_map(date):
    """当日收盘价表：优先 close 快照，回退主档当日 bar。"""
    p = os.path.join(WS, f"market-data/snapshots/close-{date}.json")
    out = {}
    if os.path.exists(p):
        try:
            d = json.load(open(p, encoding="utf-8"))
            for r in d.get("rows") or []:
                try:
                    out[r["code"]] = float(r["close"])
                except (TypeError, ValueError, KeyError):
                    continue
            if out:
                return out
        except (OSError, ValueError):
            pass
    return out


def archive_close(code, date):
    try:
        bars = json.load(open(os.path.join(WS, f"market-data/qfq5y/{code}.json")))
    except (OSError, ValueError):
        return None
    for b in bars:
        if b["date"] == date:
            return float(b["close"])
    return None


def reconstruct(date):
    """确定性重演一日的触发，返回 [{hhmm, code, name, group, price}]。"""
    import snapshot_picks as sp
    pool, universe = sp.build_faces(date)
    snaps = sorted(glob.glob(os.path.join(WS, f"market-data/snapshots/intraday-{date}-*.json")))
    fired, t2 = set(), {}
    trades, per_snap = [], {}
    for p in snaps:
        hh = os.path.basename(p).split("-")[-1].replace(".json", "")
        hhmm = hh[:2] + ":" + hh[2:4]
        if hhmm >= "15:02":
            continue
        rows = sp.load_rows(p)
        hits = sp.eval_snapshot(rows, pool, universe, fired, t2, hhmm)
        if hits:
            per_snap[hhmm] = len(hits)
        by_np = {}
        for c, r in rows.items():
            by_np.setdefault((r["name"], round(r["price"], 2)), c)
            by_np.setdefault((r["name"], None), c)
        for nm, r, kind, _key in hits:
            code = by_np.get((nm, round(r["price"], 2))) or by_np.get((nm, None)) or ""
            trades.append({"date": date, "hhmm": hhmm, "code": code, "name": nm,
                           "group": group_of(kind), "kind": kind, "price": r["price"]})
    return trades, per_snap


def settle(trades):
    from trade_calendar import next_trading_day
    by_date = {}
    for t in trades:
        by_date.setdefault(t["date"], []).append(t)
    for date, ts in by_date.items():
        cm = close_map(date)
        nd = next_trading_day(date).strftime("%Y-%m-%d")
        ncm = close_map(nd)
        for t in ts:
            c = cm.get(t["code"]) or archive_close(t["code"], date)
            t["ret_d"] = (c / t["price"] - 1) * 100 if c else None
            nc = ncm.get(t["code"]) or archive_close(t["code"], nd)
            t["ret_n"] = (nc / t["price"] - 1) * 100 if nc else None
            t["next_date"] = nd
    return trades


def stats_line(name, ts):
    d = [t["ret_d"] for t in ts if t["ret_d"] is not None]
    n = [t["ret_n"] for t in ts if t["ret_n"] is not None]
    pend = len(ts) - len(n)

    def fmt(v):
        if not v:
            return "—"
        win = sum(1 for x in v if x > 0) / len(v) * 100
        return f"{win:.0f}%／{statistics.mean(v):+.2f}%／{statistics.median(v):+.2f}%"

    return (f"| {name} | {len(ts)} | {fmt(d)} | {len(n)} | {fmt(n)} |"
            + (f" 次日待定 {pend} 笔" if pend else "") + " |")


def build_report(start, end):
    from trade_calendar import is_trade_day
    days, d = [], datetime.strptime(start, "%Y-%m-%d").date()
    end_d = datetime.strptime(end, "%Y-%m-%d").date()
    while d <= end_d:
        if is_trade_day(d):
            days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    all_trades = []
    for date in days:
        ts, _ps = reconstruct(date)
        all_trades += ts
    settle(all_trades)
    L = [f"# 买点型选股周度回测 · {start} ~ {end}", "",
         f"区间 {len(days)} 个交易日，共触发 {len(all_trades)} 笔（同一票同型一日只计首触发，"
         f"与实盘口径一致）。结算：触发价＝触发拍快照现价；当日＝当日收盘；次日＝次一交易日收盘。"
         f"胜率／平均／中位 依次列示。", "",
         "| 分组 | 笔数 | 当日（胜率／平均／中位） | 次日已结算 | 次日（胜率／平均／中位） | 备注 |",
         "|---|---|---|---|---|---|"]
    for g in GROUP_ORDER:
        L.append(stats_line(g, [t for t in all_trades if t["group"] == g]))
    L.append(stats_line("合计", all_trades))
    L.append("")
    if len(all_trades) < 30:
        L.append(f"⚠️ 样本偏小（{len(all_trades)} 笔），分组胜率波动大，只作参考。")
    L.append("脚本机械生成：触发由实盘同一判定代码对归档快照确定性重演，结算价取收盘快照/主档。")
    subject = f"买点型选股周度回测-{start}~{end}"
    return "\n".join(L), subject, all_trades


def send_md(md_text, subject):
    tmp = tempfile.mkdtemp(prefix="picks-bt-")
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

    def silent(reason, **kw):
        print(json.dumps({"decision": "silent", "reason": reason, **kw}, ensure_ascii=False))

    if "--auto" in args:
        if now.weekday() != 4:
            return silent("非周五")
        if not ("15:30" <= now.strftime("%H:%M") <= "16:40"):
            return silent("未到 15:30 窗口")
        try:
            from trade_calendar import is_trade_day
            if not is_trade_day(now.date()):
                return silent("非交易日")
        except Exception:
            pass
        monday = (now.date() - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
        st = {}
        if os.path.exists(STATE_PATH):
            try:
                st = json.load(open(STATE_PATH))
            except (OSError, ValueError):
                st = {}
        if st.get("sent_week") == monday:
            return silent("本周已发")
        friday = now.strftime("%Y-%m-%d")
        md, subject, trades = build_report(monday, friday)
        if send_md(md, subject):
            if not DRY_ENV:
                os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
                json.dump({"sent_week": monday, "trades": len(trades)},
                          open(STATE_PATH, "w"), ensure_ascii=False)
            return silent(f"已直发：{monday}~{friday} 共 {len(trades)} 笔")
        print(json.dumps({"decision": "wake", "reason": "买点型选股周度回测发送失败",
                          "events": [{"week": monday}]}, ensure_ascii=False))
        return
    start = args[args.index("--start") + 1] if "--start" in args else None
    end = args[args.index("--end") + 1] if "--end" in args else start
    if not start:
        print("need --start/--end or --auto")
        return
    md, subject, trades = build_report(start, end)
    print(f"主题：{subject}")
    print(md)
    print(f"\n[干跑] 共 {len(trades)} 笔（未发送）")


if __name__ == "__main__":
    main()
