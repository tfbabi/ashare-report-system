#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
买点统计（picks-ledger-emotion-nightly · 《买点统计》节机械层）

对账本全部正式票（近 20 个交易日窗口）按买点类型分类统计：
  竞价买点 / 确认买点 / 回踩买点 / 无买点。
买点原文取自各条目来源报告的理由列（ledger_local.parse_report 复用解析器）。

触发判定口径（任务正文 2026-11-09 定）：
  - 有 09:40 开盘确认记录的（今竞价/早间条目、当日为 2026-11-10）按记录判触发；
    有 13:30 回踩核对记录的（回踩型、今早八份与竞价名单）按记录判触发。
  - 记录缺失期以买点价位与当日/次日行情主档机械判定：
    回踩型：当日或次日最低价触及买点价 ±1%；
    确认型：当日或次日收盘站上买点价；
    竞价型：按竞价价开盘买入即触发。
  - 买点写明「明日/次日」的（晚间/尾盘场次），触发窗口自次日起算，当日无数据记「待核」。
触发后次日收益＝触发日后一交易日收盘相对提及价；未触发票对照＝入账次日收盘相对提及价。
样本 <10 只的类型只报数、不下结论。

触发价口径（平行，2026-11-18 加）：确认型/竞价型已触发票另算一份
「触发价买入→触发日次日收盘」收益，与提及价口径并排（stats[t]["trig_price"]）；
触发价取买点原文解析价位，解析不到或与提及价比值越界（疑误抓）的跳过并计数，
覆盖率随统计输出。现行提及价口径数字一律不动。

用法：python3 buy_point_stats.py --date 2026-11-10
产出：ledger-local/buy-point-stats-<date>.json、buy-point-detail-<date>.json
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger_local import close_map, parse_report  # noqa: E402

WS = os.path.expanduser("~/workspace")
HF = os.path.join(WS, "goals/goal/hidden_files")
DISCIPLINE_DIR = os.path.join(WS, "discipline-line")
LEDGER_PATH = os.path.join(HF, "picks-ledger.json")
BREADTH = os.path.join(WS, "market-data/breadth_series.json")
OPEN_CONFIRM = os.path.join(HF, "open-confirm-{}.md")
ROLLING = os.path.join(DISCIPLINE_DIR, "盘中滚动-{}.md")

TYPES = ("竞价买点", "确认买点", "回踩买点", "无买点")


def trading_days():
    with open(BREADTH, encoding="utf-8") as f:
        return sorted(json.load(f)["series"].keys())


def find_source_file(basename):
    for d in (HF, DISCIPLINE_DIR):
        p = os.path.join(d, basename)
        if os.path.exists(p):
            return p
    return None


def strip_ma(s):
    return re.sub(r"\d+(?:\.\d+)?\s*日线", "", s or "")


def first_num_after(s, kw):
    """取 kw 之后第一个数字（先去掉「N 日线」干扰）。"""
    i = s.find(kw)
    if i < 0:
        return None
    tail = strip_ma(s[i + len(kw):])
    m = re.search(r"(\d+(?:\.\d+)?)", tail)
    return float(m.group(1)) if m else None


def classify(reason):
    """返回 (类型, 买点价位或 None, 备注)。
    只对「买点/买法/次日验证点」子句分类，不对整句理由里的描述性措辞（如「站上5日线」）分类：
    旧写法「买法：开盘买入」即竞价买点；尾盘「次日验证点：守住 X 且站上 Y」即确认买点。"""
    if not reason:
        return "无买点", None, "未找到原文"
    has_buy = ("买点" in reason) or ("买法" in reason) or ("次日验证点" in reason)
    if not has_buy:
        return "无买点", None, "理由无买点原文"
    clause = reason
    for kw in ("买点：", "买点:", "买法：", "买法:", "次日验证点：", "次日验证点:"):
        if kw in reason:
            clause = reason.split(kw, 1)[1]
            break
    if "回踩" in clause:
        return "回踩买点", first_num_after(clause, "回踩"), ""
    if "站稳" in clause or "站上" in clause or "站回" in clause:
        for kw in ("站稳", "站上", "站回"):
            p = first_num_after(clause, kw)
            if p is not None:
                return "确认买点", p, ""
        return "确认买点", None, "确认买点无价位"
    if "竞价" in clause or "开盘买入" in clause:
        return "竞价买点", None, "竞价/开盘买入、无单价"
    return "无买点", None, "买点写法未分类"


def parse_open_confirm(date):
    """返回 {(session_key, code): status}；session_key in 竞价/早间八份/昨日尾盘/昨晚八份。"""
    p = OPEN_CONFIRM.format(date)
    out = {}
    if not os.path.exists(p):
        return out
    for line in open(p, encoding="utf-8"):
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 5 or cells[1] == "代码":
            continue
        m = re.search(r"(\d{6})", cells[1])
        if not m:
            continue
        src = cells[2]
        key = None
        for k in ("竞价", "早间八份", "昨日尾盘", "昨晚八份"):
            if src.startswith(k):
                key = k
                break
        if key:
            out[(key, m.group(1))] = cells[4]
    return out


def parse_huicai_check(date):
    """13:30 回踩买点核对表：{code: status}。"""
    p = ROLLING.format(date)
    out = {}
    if not os.path.exists(p):
        return out
    in_sec = False
    for line in open(p, encoding="utf-8"):
        s = line.strip()
        if s.startswith("##"):
            in_sec = "回踩买点核对" in s
            continue
        if not in_sec or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 4 or cells[1] == "代码":
            continue
        m = re.search(r"(\d{6})", cells[1])
        if not m:
            continue
        st = cells[3]
        out[m.group(1)] = ("已触发" if st.startswith("已触发") else
                           "已作废" if st.startswith("已作废") else "未触发")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    args = ap.parse_args()
    date = args.date
    days = trading_days()
    idx = {d: i for i, d in enumerate(days)}
    win_dates = days[-20:]
    ledger = json.load(open(LEDGER_PATH, encoding="utf-8"))
    entries = [e for e in ledger if e["date"] in win_dates]

    # 买点原文：按来源文件解析正式行理由，取同线同票最早时点
    reason_cache = {}
    src_files = {}
    for e in entries:
        base = e["source"].split("·", 1)[1]
        if base not in src_files:
            src_files[base] = find_source_file(base)
    parsed = {}
    for base, path in src_files.items():
        if not path:
            continue
        label = base.split("·")[0] if "·" in base else ""
        try:
            rows = parse_report(path, label)
        except Exception as ex:
            print(f"parse fail {base}: {ex}", file=sys.stderr)
            continue
        best = {}
        for r in rows:
            k = (r["line"], r["code"])
            if k not in best or r["ts"] < best[k]["ts"]:
                best[k] = r
        parsed[base] = best
    for e in entries:
        base = e["source"].split("·", 1)[1]
        r = (parsed.get(base) or {}).get((e["line"], e["code"]))
        reason_cache[(e["date"], e["line"], e["code"])] = r["reason"] if r else None

    confirm = parse_open_confirm(date)
    huicai = parse_huicai_check(date)

    def day_offset(d0, n):
        i = idx.get(d0)
        if i is None or i + n >= len(days) or i + n < 0:
            return None
        return days[i + n]

    def ohlc(code, d):
        p = os.path.join(WS, "market-data/qfq5y", f"{code}.json")
        if not os.path.exists(p):
            return None
        try:
            for r in json.load(open(p, encoding="utf-8")):
                if r["date"] == d:
                    return r
        except Exception:
            return None
        return None

    detail = []
    for e in entries:
        reason = reason_cache[(e["date"], e["line"], e["code"])]
        btype, price, note = classify(reason)
        if btype == "竞价买点":
            price = e.get("ref_price")
        # 买点时效：写明明日/次日的，窗口自次日起算
        next_day = bool(reason and ("明日" in reason or "次日" in reason))
        d0 = e["date"]
        start = day_offset(d0, 1) if next_day else d0
        ref = e.get("ref_price")
        trig = None  # True/False/None(待核）
        trig_day = None
        trig_src = ""
        session = e["source"].split("·", 1)[0]
        if btype == "回踩买点":
            if e["date"] == date and session in ("竞价", "早间") and e["code"] in huicai:
                st = huicai[e["code"]]
                trig = st == "已触发"
                trig_day = date if trig else None
                trig_src = "13:30 回踩核对"
            elif price:
                win = [start, day_offset(start, 1)] if start else [None, None]
                complete = all(w is not None for w in win)
                for dd in win:
                    if not dd:
                        continue
                    row = ohlc(e["code"], dd)
                    if row and row["low"] <= price * 1.01:
                        trig, trig_day = True, dd
                        trig_src = "主档机械（最低触及买点价±1%)"
                        break
                if trig is None:
                    trig = False if complete else None
                    trig_src = ("主档机械（两日未触及）" if complete
                                else "待核（触发窗口未到/未完）")
            else:
                trig, trig_src = None, "待核（无买点价位、无法机械判定）"
        elif btype == "确认买点":
            ck = None
            if e["date"] == date and session in ("竞价", "早间"):
                ck = confirm.get(("竞价" if session == "竞价" else "早间八份", e["code"]))
            elif e["date"] == day_offset(date, -1) and session == "尾盘":
                ck = confirm.get(("昨日尾盘", e["code"]))
            if ck is not None:
                trig = ck == "已触发"
                trig_day = date if trig else None
                trig_src = "09:40 开盘确认"
            elif price:
                win = [start, day_offset(start, 1)] if start else [None, None]
                complete = all(w is not None for w in win)
                for dd in win:
                    if not dd:
                        continue
                    row = ohlc(e["code"], dd)
                    if row and row["close"] >= price:
                        trig, trig_day = True, dd
                        trig_src = "主档机械（收盘站上买点价）"
                        break
                if trig is None:
                    trig = False if complete else None
                    trig_src = ("主档机械（两日未站上）" if complete
                                else "待核（触发窗口未到/未完）")
            else:
                trig, trig_src = None, "待核（无买点价位、无法机械判定）"
        elif btype == "竞价买点":
            trig, trig_day, trig_src = True, d0, "按竞价价开盘买入即触发"
        # 触发后次日收益 / 未触发对照（T+1 收盘相对提及价）
        post_ret = None
        if trig and trig_day:
            nd = day_offset(trig_day, 1)
            if nd:
                row = ohlc(e["code"], nd)
                if row and ref:
                    post_ret = round((row["close"] / ref - 1) * 100, 2)
        # 触发价口径（平行，2026-11-18 加）：确认型/竞价型已触发票，
        # 收益＝触发日后一交易日收盘相对触发价（买点价位原文解析值）。
        # 解析不到、或价位与提及价比值越界（<0.5 或 >2，疑误抓歧义数字）→ 跳过并计数。
        tp_price, tp_ret, tp_skip = None, None, ""
        if trig and trig_day and btype in ("确认买点", "竞价买点"):
            cand = price  # 竞价买点 price 已在上方置为 ref_price（竞价价本身即触发价）
            if cand is None:
                tp_skip = "无可解析触发价"
            elif ref and not (0.5 * ref <= cand <= 2.0 * ref):
                tp_skip = "触发价与提及价比值越界（疑解析歧义）"
            else:
                tp_price = cand
                nd = day_offset(trig_day, 1)
                if nd:
                    row = ohlc(e["code"], nd)
                    if row:
                        tp_ret = round((row["close"] / tp_price - 1) * 100, 2)
                    else:
                        tp_skip = "触发日次日主档缺失"
                else:
                    tp_skip = "触发日次日未到"
        t1_ret = None
        d1 = day_offset(d0, 1)
        if d1:
            row = ohlc(e["code"], d1)
            if row and ref:
                t1_ret = round((row["close"] / ref - 1) * 100, 2)
        detail.append({
            "date": d0, "line": e["line"], "code": e["code"], "name": e["name"],
            "type": btype, "buy_price": price, "ref_price": ref,
            "triggered": trig, "trigger_day": trig_day, "trigger_src": trig_src,
            "post_trigger_next_ret": post_ret, "t1_ret": t1_ret,
            "trig_price": tp_price, "trig_price_ret": tp_ret, "trig_price_skip": tp_skip,
            "note": note, "source": e["source"],
        })

    stats = {}
    for t in TYPES:
        sel = [d for d in detail if d["type"] == t]
        judged = [d for d in sel if d["triggered"] is not None]
        trigged = [d for d in judged if d["triggered"]]
        post = [d["post_trigger_next_ret"] for d in trigged
                if d["post_trigger_next_ret"] is not None]
        untrig = [d for d in judged if not d["triggered"]]
        untrig_t1 = [d["t1_ret"] for d in untrig if d["t1_ret"] is not None]
        stats[t] = {
            "n": len(sel),
            "pending": len(sel) - len(judged),
            "triggered": len(trigged),
            "trigger_rate_pct": round(len(trigged) / len(judged) * 100, 1) if judged else None,
            "post_n": len(post),
            "post_win_rate_pct": round(sum(1 for v in post if v > 0) / len(post) * 100, 1) if post else None,
            "post_avg_pct": round(sum(post) / len(post), 2) if post else None,
            "untrig_n": len(untrig),
            "untrig_t1_n": len(untrig_t1),
            "untrig_t1_win_rate_pct": round(sum(1 for v in untrig_t1 if v > 0) / len(untrig_t1) * 100, 1) if untrig_t1 else None,
            "untrig_t1_avg_pct": round(sum(untrig_t1) / len(untrig_t1), 2) if untrig_t1 else None,
        }
        # 触发价口径平行统计（仅确认买点/竞价买点；回踩/无买点为 None）
        if t in ("确认买点", "竞价买点"):
            tp_trig = [d for d in trigged if d["type"] == t]
            tp_cov = [d for d in tp_trig if d.get("trig_price") is not None]
            tp_rets = [d["trig_price_ret"] for d in tp_cov
                       if d.get("trig_price_ret") is not None]
            stats[t]["trig_price"] = {
                "triggered_n": len(tp_trig),
                "covered": len(tp_cov),
                "skipped": len(tp_trig) - len(tp_cov),
                "coverage_pct": round(len(tp_cov) / len(tp_trig) * 100, 1) if tp_trig else None,
                "n": len(tp_rets),
                "win_rate_pct": round(sum(1 for v in tp_rets if v > 0) / len(tp_rets) * 100, 1) if tp_rets else None,
                "avg_pct": round(sum(tp_rets) / len(tp_rets), 2) if tp_rets else None,
            }
        else:
            stats[t]["trig_price"] = None
    out = {"date": date, "window": win_dates, "total": len(detail),
           "missing_source_files": [b for b, p in src_files.items() if not p],
           "stats": stats}
    od = os.path.join(HF, "ledger-local")
    json.dump(out, open(os.path.join(od, f"buy-point-stats-{date}.json"), "w"),
              ensure_ascii=False, indent=1)
    json.dump(detail, open(os.path.join(od, f"buy-point-detail-{date}.json"), "w"),
              ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
