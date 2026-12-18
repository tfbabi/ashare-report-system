#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""堆量池（全脚本，零判断，2026-11-27 用户点名新建，点子 31；同日晚改版：
价格只分层不设闸，用户点选「加启动初期层」）。

口径（源自用户偏好形态家族与纪律对量打法；标本：旋极信息地量约 40 万手
-> 250~400 万手连堆 9 日、华胜天成对量两周不衰、盛合晶微启动区持续放量）：
数据源只用本地 qfq5y 五年主档（vol 单位「手」，档内自洽）＋ base_info.json。

入池判定（以基准日收盘为锚，i＝锚日 bar 下标）——只判量与守底，价格不设闸：
- 基线量＝此前第 60~21 日（40 个交易日）日均量；堆量窗＝最近 10 个交易日。
- 堆量成立：窗日均量 >= 基线 x2.5，且窗内 >=6 天单日量 >= 基线 x1.5
  （持续性，剔除单日爆量型）。
- 守底：堆量窗内最低价 >= 窗前基底低点（第 30~11 日最低价）x0.97。
- 硬过滤：剔 ST、总市值 >=20 亿、上市满 60 日（档内锚日前 bar 数 >=61）。

价格分层（只标注、不决定进出）：
- 未启动：收盘较堆量窗起点前一日收盘涨幅 <= +15%，且最近 20 日涨幅 <= +12%。
- 启动初期：超出未启动界，但窗涨幅 <= +45% 且 20 日涨幅 <= +40%。
- 已走趋势：其余。
- 「深跌」标记＝收盘距 120 日高点 <= -20%（名称后加注）。
- 表内「窗涨幅%」＝收盘较堆量窗起点前一日收盘的涨幅。

池子连续性：落盘 market-data/duiliang-pool-<日期>.json，与上一日 diff：
新进标「新进」、连续在池标天数；离池按原因分「量衰离池」（堆量条件不再
成立）/「守底破位离池」/「其他离池」，邮件尾巴汇总。价格层间迁移不算离池。

调度：钩子 duiliang-pool 交易日 21:20 窗口调用 --auto（20:40 数据守护之后），
脚本直发 you@example.com，当日只发一次；池为空也发一句话版。
状态文件：~/hooks/state/duiliang-pool.json

用法：
  python3 duiliang_pool.py --auto
  python3 duiliang_pool.py --date 2026-11-27 --dry-run [--save]   # 干跑（--save 落盘种子）
  python3 duiliang_pool.py --date 2026-11-25 --explain 300324     # 单只逐项拆解
"""
import glob
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
ADIR = os.path.join(WS, "market-data/qfq5y")
MDIR = os.path.join(WS, "market-data")
STATE_PATH = os.path.expanduser("~/hooks/state/duiliang-pool.json")
DRY_ENV = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"


def evaluate(bars, i):
    """bars 为锚日（含）之前的 bar 列表，i＝锚日下标。返回指标 dict。
    bars 长度须 >=61（由调用方保证）。"""
    base_vols = [b["vol"] for b in bars[i - 60:i - 20]]
    baseline = sum(base_vols) / len(base_vols)
    win = bars[i - 9:i + 1]
    win_vols = [b["vol"] for b in win]
    win_mean = sum(win_vols) / len(win_vols)
    volx = (win_mean / baseline) if baseline > 0 else 0.0
    days_hit = sum(1 for v in win_vols if baseline > 0 and v >= 1.5 * baseline)
    stack_ok = baseline > 0 and volx >= 2.5 and days_hit >= 6
    close = bars[i]["close"]
    prev_close = bars[i - 10]["close"]
    rise_win = (close / prev_close - 1) * 100 if prev_close > 0 else 999.0
    rise20 = (close / bars[i - 20]["close"] - 1) * 100 if bars[i - 20]["close"] > 0 else 999.0
    not_started = rise_win <= 15.0 and rise20 <= 12.0
    base_low = min(b["low"] for b in bars[i - 30:i - 10])
    win_low = min(b["low"] for b in win)
    hold_ok = win_low >= base_low * 0.97
    hi_seg = bars[max(0, i - 119):i + 1]
    hi120 = max(b["high"] for b in hi_seg)
    dist120 = (close / hi120 - 1) * 100 if hi120 > 0 else 0.0
    if not_started:
        price_layer = "未启动"
    elif rise_win <= 45.0 and rise20 <= 40.0:
        price_layer = "启动初期"
    else:
        price_layer = "已走趋势"
    return {"baseline": baseline, "win_mean": win_mean, "volx": volx,
            "days_hit": days_hit, "stack_ok": stack_ok,
            "close": close, "rise_win": rise_win, "rise20": rise20,
            "not_started": not_started, "price_layer": price_layer,
            "base_low": base_low,
            "win_low": win_low, "hold_ok": hold_ok,
            "hi120": hi120, "dist120": dist120,
            "ok": stack_ok and hold_ok}


def load_bars(code, upto):
    try:
        bars = json.load(open(os.path.join(ADIR, f"{code}.json")))
    except (OSError, ValueError):
        return None
    bars = [b for b in bars if b["date"] <= upto]
    return bars or None


def scan(date):
    """全市场扫描。返回 (entries, evals)；evals 含所有通过硬过滤且数据
    足够的票的评估结果（供离池复盘）。date＝基准日（锚取 <=date 的最后一根）。"""
    base = json.load(open(os.path.join(MDIR, "base_info.json"), encoding="utf-8"))
    # 昨日成交额硬门（2026-12-02 用户定）：本池晚间产出，「昨日」＝当日
    # （刚收盘）成交额，<8000万元不入池；数据走共享 helper（inclusive 当日
    # close 快照 amount_yi），取不到按不达标。
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import market_data as _md
    _am = _md.prev_amount_map(date, inclusive=True)
    entries, evals = [], {}
    for code, info in base.items():
        if info.get("st") or (info.get("mktcap_yi") or 0) < 20:
            continue
        bars = load_bars(code, date)
        if not bars or len(bars) < 61:
            continue
        i = len(bars) - 1
        # 上市满 60 日：base_info list_date 与锚日相差 >=84 个自然日（约 60 交易日）
        ld = info.get("list_date")
        if ld:
            try:
                gap = (datetime.strptime(date, "%Y-%m-%d")
                       - datetime.strptime(ld, "%Y-%m-%d")).days
                if gap < 84:
                    continue
            except ValueError:
                pass
        ev = evaluate(bars, i)
        ev["anchor_date"] = bars[i]["date"]
        evals[code] = ev
        if ev["ok"] and (_am.get(code) or 0) >= 0.8:
            entries.append({
                "code": code, "name": info.get("name", code),
                "layer": ev["price_layer"],
                "deep": ev["dist120"] <= -20.0,
                "volx": round(ev["volx"], 2), "days_hit": ev["days_hit"],
                "close": ev["close"], "base_rise": round(ev["rise_win"], 2),
                "rise20": round(ev["rise20"], 2),
                "dist120": round(ev["dist120"], 2),
                "mktcap": info.get("mktcap_yi")})
    layer_order = {"未启动": 0, "启动初期": 1, "已走趋势": 2}
    entries.sort(key=lambda e: (layer_order.get(e["layer"], 3), -e["volx"]))
    return entries, evals


def prev_pool(date):
    files = sorted(glob.glob(os.path.join(MDIR, "duiliang-pool-*.json")))
    prev = None
    for f in files:
        d = os.path.basename(f)[len("duiliang-pool-"):-len(".json")]
        if d < date:
            prev = f
    if not prev:
        return None, {}
    try:
        data = json.load(open(prev))
    except (OSError, ValueError):
        return None, {}
    return data.get("date"), {e["code"]: e for e in data.get("entries", [])}


def build(date, save=False):
    """返回 (md_text, subject, pool_obj)。"""
    entries, evals = scan(date)
    pdate, pmap = prev_pool(date)
    exits = []
    for e in entries:
        old = pmap.get(e["code"])
        if old:
            e["days_in_pool"] = int(old.get("days_in_pool", 1)) + 1
            e["is_new"] = False
        else:
            e["days_in_pool"] = 1
            e["is_new"] = True
    cur_codes = {e["code"] for e in entries}
    for code, old in pmap.items():
        if code in cur_codes:
            continue
        ev = evals.get(code)
        name = old.get("name", code)
        if ev is None:
            reason = "其他离池"
        elif not ev["stack_ok"]:
            reason = "量衰离池"
        elif not ev["hold_ok"]:
            reason = "守底破位离池"
        else:
            reason = "其他离池"
        exits.append({"code": code, "name": name, "reason": reason})
    pool_obj = {"date": date, "prev_date": pdate, "entries": entries, "exits": exits}
    if save:
        json.dump(pool_obj, open(os.path.join(MDIR, f"duiliang-pool-{date}.json"), "w"),
                  ensure_ascii=False, indent=1)
    n0 = sum(1 for e in entries if e["layer"] == "未启动")
    n1 = sum(1 for e in entries if e["layer"] == "启动初期")
    n2 = len(entries) - n0 - n1
    subject = f"堆量池-{date}"
    if not entries:
        md = (f"# 堆量池 · {date}\n\n今日池为空：全市场无「持续堆量＋守底」"
              f"同时成立的票。\n")
        if exits:
            md += "\n" + exit_lines(exits)
        return md, subject, pool_obj
    L = [f"# 堆量池 · {date}", "",
         f"共 {len(entries)} 只（未启动 {n0} 只、启动初期 {n1} 只、已走趋势 {n2} 只）。"
         f"入池只判量与守底：近 10 日日均量 ≥ 此前 40 日基线 ×2.5 且 ≥6 天单日量 ≥ 基线 ×1.5；"
         f"窗内低点不破基底低点 ×0.97（守底）；剔 ST、市值 ≥20 亿、当日成交额 ≥8000万（昨额硬门）。"
         f"价格只分层不设闸：未启动＝窗涨幅 ≤+15% 且 20 日涨幅 ≤+12%；"
         f"启动初期＝窗涨幅 ≤+45% 且 20 日涨幅 ≤+40%；超出为已走趋势。"
         f"名称后「深跌」＝距 120 日高 ≤-20%。", "",
         "| 名称 | 分层 | 堆量倍数 | 达标天数 | 现价 | 窗涨幅% | 20日涨幅% | 距120日高% | 市值(亿) |",
         "|---|---|---|---|---|---|---|---|---|"]
    for e in entries:
        tag = "（新进）" if e["is_new"] else f"（连续{e['days_in_pool']}天）"
        if e.get("deep"):
            tag += "（深跌）"
        L.append(f"| {e['name']}{tag} | {e['layer']} | {e['volx']:.2f} | {e['days_hit']} | "
                 f"{e['close']:.2f} | {e['base_rise']:+.2f}% | {e['rise20']:+.2f}% | "
                 f"{e['dist120']:+.2f}% | {e['mktcap']:.0f} |")
    L.append("")
    if exits:
        L.append(exit_lines(exits))
    L.append("脚本机械生成：数据＝本地五年主档收盘；窗涨幅＝收盘较堆量窗起点前一日收盘涨幅。")
    return "\n".join(L), subject, pool_obj


def exit_lines(exits):
    by = {}
    for x in exits:
        by.setdefault(x["reason"], []).append(x["name"])
    out = []
    for reason in ("量衰离池", "守底破位离池", "其他离池"):
        names = by.get(reason)
        if names:
            out.append(f"{reason}（{len(names)} 只）：{'、'.join(names)}")
    return "\n".join(out)


def send_md(md_text, subject):
    tmp = tempfile.mkdtemp(prefix="duiliang-")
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


def explain(code, date):
    base = json.load(open(os.path.join(MDIR, "base_info.json"), encoding="utf-8"))
    info = base.get(code) or {}
    bars = load_bars(code, date)
    print(f"{info.get('name', code)} {code}｜基准日 {date}｜ST={info.get('st')}｜"
          f"总市值={info.get('mktcap_yi')} 亿｜上市={info.get('list_date')}")
    if not bars:
        print("无日K数据")
        return
    print(f"档内 bar 数（锚日前）={len(bars)}，锚日={bars[-1]['date']}")
    if len(bars) < 61:
        print("卡点：上市/数据不足 61 根（上市满 60 日＋基线窗要求）")
        return
    ev = evaluate(bars, len(bars) - 1)
    def mark(ok):
        return "过" if ok else "卡"
    print(f"基线量（第60~21日均量）={ev['baseline']:,.0f} 手；堆量窗均量={ev['win_mean']:,.0f} 手")
    print(f"1) 堆量倍数 {ev['volx']:.2f}（需 >=2.50）[{mark(ev['volx'] >= 2.5)}]；"
          f"达标天数 {ev['days_hit']}/10（需 >=6）[{mark(ev['days_hit'] >= 6)}]"
          f" -> 堆量成立 [{mark(ev['stack_ok'])}]")
    print(f"2) 价格分层（不设闸）：窗涨幅 {ev['rise_win']:+.2f}%、"
          f"20 日涨幅 {ev['rise20']:+.2f}% -> {ev['price_layer']}"
          f"（未启动界：窗 <=+15% 且 20 日 <=+12%；启动初期界：窗 <=+45% 且 20 日 <=+40%）")
    print(f"3) 守底：窗内最低 {ev['win_low']:.2f} vs 基底低点 {ev['base_low']:.2f} x0.97="
          f"{ev['base_low'] * 0.97:.2f} [{mark(ev['hold_ok'])}]")
    print(f"4) 距 120 日高 {ev['dist120']:+.2f}%"
          f"{'（深跌）' if ev['dist120'] <= -20 else ''}；现价 {ev['close']:.2f}")
    print(f"结论：{'在池' if ev['ok'] else '不在池'}")


def main():
    args = sys.argv[1:]
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    if "--date" in args:
        date = args[args.index("--date") + 1]
    dry = "--dry-run" in args or DRY_ENV
    save = "--save" in args

    def silent(reason, **kw):
        print(json.dumps({"decision": "silent", "reason": reason, **kw}, ensure_ascii=False))

    if "--explain" in args:
        explain(args[args.index("--explain") + 1], date)
        return

    if "--auto" in args:
        try:
            from trade_calendar import is_trade_day
            if not is_trade_day(now.date()):
                return silent("非交易日")
        except Exception:
            pass
        if not ("21:15" <= now.strftime("%H:%M") <= "21:50"):
            return silent("未到 21:20 窗口")
        st = {}
        if os.path.exists(STATE_PATH):
            try:
                st = json.load(open(STATE_PATH))
            except (OSError, ValueError):
                st = {}
        if st.get("sent_date") == date:
            return silent("今日已发")
        md, subject, pool_obj = build(date, save=True)
        n = len(pool_obj["entries"])
        if send_md(md, subject):
            if not DRY_ENV:
                os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
                json.dump({"sent_date": date, "pool": n},
                          open(STATE_PATH, "w"), ensure_ascii=False)
            return silent(f"已直发：池 {n} 只")
        print(json.dumps({"decision": "wake", "reason": "堆量池发送失败",
                          "events": [{"date": date, "pool": n}]}, ensure_ascii=False))
        return
    md, subject, pool_obj = build(date, save=save)
    print(f"主题：{subject}")
    print(md)
    n = len(pool_obj["entries"])
    cnt = {}
    for e in pool_obj["entries"]:
        cnt[e["layer"]] = cnt.get(e["layer"], 0) + 1
    print(f"\n[干跑] 池 {n} 只｜未启动 {cnt.get('未启动', 0)}｜启动初期 {cnt.get('启动初期', 0)}"
          f"｜已走趋势 {cnt.get('已走趋势', 0)}｜落盘={'是' if save else '否'}"
          + ("（未发送）" if dry else "（手工模式未发送，加 --auto 由钩子发送）"))


if __name__ == "__main__":
    main()
