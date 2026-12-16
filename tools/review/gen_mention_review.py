#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提及回测整表生成（gen_mention_review）

给《上午提及午间回测》（12:05）与《全天提及收盘回测》（15:01）整表生成成品 md：
汇总数字＋总表全部由脚本按现行定版口径算出，cron 执行体只核对异常清单、
写/改开头结论句、转 HTML 发送；脚本失败时执行体才回退手工组装。

输入（全本地，不联网）：
  - 提及注册表 ~/workspace/market-data/mentions-<日期>-<scope>.json
    （缺失时先自动跑 mention_collect.py 生成；仍失败则 exit 2）
  - 时点价：midday 读 snapshots/midday-<日期>.json（新浪原始行 trade/settlement），
    缺失回退 intraday-latest.json；close 读 snapshots/close-<日期>.json
    （close/prev_close），缺失回退 qfq5y 主档当日根/昨收。
  - 连阳数：qfq5y 主档（只用目标日之前的根算截至昨日连阳）。

口径（与两场回测任务正文定版完全一致）：
  - 列集：名称｜首提场次｜题材概念｜提及人｜来源｜提及时涨幅｜午间/收盘涨幅｜提后变化｜连阳数｜备注（无代码列；
    题材概念 2026-12-08 用户定替换原档位列，档位信息在首提场次后缀里；口径 market_data.concept_label）。
  - 首提场次格：[场次+档位后缀](来源文件)（HH:MM 发）；档位格＝注册表
    first_tier（正式/观察，源自来源报告原文名单章节；竞价超预期段按正式
    计，2026-11-16 用户定）；提及人格＝注册表 first_line（四线线名，或
    竞价超预期/竞价深水低开/图形线等来源段名，2026-11-16 用户定加列）；
    来源格：[来源报告标题 HH:MM](来源文件)，标题为报告列表标题（下方
    TITLE_TEMPLATES 按各场邮件主题定版）；身份不是正式/观察时来源格留空
    并报异常，不许硬标。
  - 提及时涨幅＝注册表 pct（早间八份行已是开盘涨幅口径）；时点涨幅＝
    时点价÷昨收−1（昨收取同一快照行）；提后变化＝时点价÷提及价−1。
  - 连阳数：midday＝截至昨日连阳＋（午间价>昨收 ? 1 : 0）；
    close＝今日收盘上涨 ? 截至昨日连阳＋1 : 0。主档缺失标「—」。
  - 汇总：共提及 N 只（附各场首提只数）、按提及人分组战绩（逐组只数/
    胜率/平均/最大/最大负，最大与最大负带股名；2026-11-16 用户定，替换
    原时点红/绿只数——红/绿没意义）、提后涨/平/跌（按提后变化四舍五入
    到 2 位判，平＝恰 0.00）、平均/中位、最好/最差各 3 只；midday 另附
    分场次平均。异常行（价格/身份未核）不进涨跌统计、分母注明。
  - 异常一律标「未核」并在 stdout 以 ANOMALY 行列清单，绝不编数。
  - 观察档触发统计（2026-11-18 加）：汇总区对首提档位＝观察的条目单列——
    总数、当日后续升入任一正式名单只数（注册表 appearances 的 tier=正式）、
    观察档整体提后变化平均/胜率；并尽力回源文件观察小节抓理由文本机械解析
    升级触发价（站稳/站上/收复/突破/回踩＋价位，先剥「N日线」防误抓、与提及价
    比值越界视为歧义跳过），按时点高低价判兑现，解析不到只报覆盖数不强算。
    午间场仅统计至午间时点；尾盘等晚场次首提的观察在收盘场按全日高低判
    （含提及前时段），小节内已注明仅作参考。

用法：
  python3 gen_mention_review.py --date 2026-11-11 --scope midday [--out 路径]
默认输出：midday → ~/workspace/goals/goal/hidden_files/上午提及午间回测-<日期>.md
          close  → ~/workspace/goals/goal/hidden_files/全天提及收盘回测-<日期>.md
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time

WS = os.path.expanduser("~/workspace")
MD_DIR = os.path.join(WS, "market-data")
SNAP_DIR = os.path.join(MD_DIR, "snapshots")
ARCHIVE_DIR = os.path.join(MD_DIR, "qfq5y")
HF_DIR = os.path.join(WS, "goals/goal/hidden_files")
QT_DIR = os.path.join(WS, "quant-tools")
sys.path.insert(0, QT_DIR)
from market_data import concept_label  # noqa: E402  题材概念列共用口径

SESSION_ORDER = ["早间八份", "竞价超预期", "集中竞价", "开盘确认", "滚动9:32", "滚动9:35",
                 "滚动9:37", "滚动9:42", "滚动9:45", "滚动9:47", "滚动9:52", "滚动9:55",
                 "滚动10:00", "滚动10:15", "滚动10:30", "滚动10:50", "滚动11:00", "滚动11:30",
                 "午间八份", "图形线午间", "滚动13:30", "滚动14:00", "滚动14:30", "尾盘"]

# 来源报告在报告列表里的标题（各场邮件主题定版；早间八份与任务正文示例一致）
TITLE_TEMPLATES = {
    "早间八份": "四线八份 · {date} 早间",
    "午间八份": "四线八份 · {date} 午间",
    "集中竞价": "集中竞价选股 · {date}",
    "竞价超预期": "竞价超预期+深水低开-{date}",
    "滚动9:31": "盘中滚动 · {date} 9:31",
    "滚动9:32": "盘中滚动 · {date} 9:32",
    "滚动9:34": "盘中滚动 · {date} 9:34",
    "滚动9:35": "盘中滚动 · {date} 9:35",
    "滚动9:36": "盘中滚动 · {date} 9:36",
    "滚动9:38": "盘中滚动 · {date} 9:38",
    "滚动9:40": "盘中滚动 · {date} 9:40",
    "滚动9:42": "盘中滚动 · {date} 9:42",
    "滚动9:44": "盘中滚动 · {date} 9:44",
    "滚动9:45": "盘中滚动 · {date} 9:45",
    "滚动9:46": "盘中滚动 · {date} 9:46",
    "滚动9:48": "盘中滚动 · {date} 9:48",
    "滚动9:50": "盘中滚动 · {date} 9:50",
    "滚动9:52": "盘中滚动 · {date} 9:52",
    "滚动9:54": "盘中滚动 · {date} 9:54",
    "滚动9:55": "盘中滚动 · {date} 9:55",
    "滚动9:56": "盘中滚动 · {date} 9:56",
    "滚动10:00": "盘中滚动 · {date} 10:00",
    "滚动10:15": "盘中滚动 · {date} 10:15",
    "滚动10:30": "盘中滚动 · {date} 10:30",
    "滚动10:50": "盘中滚动 · {date} 10:50",
    "滚动11:00": "盘中滚动 · {date} 11:00",
    "滚动11:30": "盘中滚动 · {date} 11:30",
    "图形线午间": "图形线午间选股 · {date}",
    "滚动13:30": "盘中滚动 · {date} 13:30",
    "滚动14:00": "盘中滚动 · {date} 14:00",
    "尾盘": "尾盘选股 · {date}",
}


def load_registry(date, scope):
    path = os.path.join(MD_DIR, f"mentions-{date}-{scope}.json")
    if not os.path.exists(path):
        mc = os.path.join(QT_DIR, "mention_collect.py")
        r = subprocess.run([sys.executable, mc, "--date", date, "--scope", scope],
                           capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(path):
            print(f"FATAL registry missing and mention_collect failed: {r.stdout} {r.stderr}",
                  file=sys.stderr)
            sys.exit(2)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_point_prices(date, scope):
    """返回 ({code: (point_price, prev_close)}, source_desc)。"""
    if scope == "midday":
        candidates = [(f"midday-{date}.json", "trade", "settlement"),
                      ("intraday-latest.json", "trade", "settlement"),
                      (f"close-{date}.json", "close", "prev_close")]
    else:
        candidates = [(f"close-{date}.json", "close", "prev_close"),
                      (f"midday-{date}.json", "trade", "settlement")]
    for fn, pk, ck in candidates:
        p = os.path.join(SNAP_DIR, fn)
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            out = {}
            for r in d.get("rows") or []:
                try:
                    out[r["code"]] = (float(r[pk]), float(r[ck]))
                except (KeyError, TypeError, ValueError):
                    continue
            if out:
                return out, fn
        except (OSError, ValueError):
            continue
    # 兜底：主档当日根（仅 close 有意义）
    if scope == "close":
        out = {}
        reg_codes = None
        for fn in os.listdir(ARCHIVE_DIR):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            bars = load_archive(code)
            if not bars:
                continue
            today = [b for b in bars if b["date"] == date]
            prev = [b for b in bars if b["date"] < date]
            if today and prev:
                out[code] = (float(today[-1]["close"]), float(prev[-1]["close"]))
        if out:
            return out, "qfq5y-archive"
    return {}, None


_archive_cache = {}


def load_archive(code):
    if code in _archive_cache:
        return _archive_cache[code]
    p = os.path.join(ARCHIVE_DIR, f"{code}.json")
    bars = None
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                bars = json.load(f)
        except (OSError, ValueError):
            bars = None
    _archive_cache[code] = bars
    return bars


def streak_through_yesterday(code, date):
    """截至目标日前最后收盘的连续收涨天数；主档缺失返回 None。"""
    bars = load_archive(code)
    if not bars:
        return None
    prev = [b for b in bars if b["date"] < date]
    if len(prev) < 2:
        return 0 if prev else None
    s = 0
    for i in range(len(prev) - 1, 0, -1):
        if prev[i]["close"] > prev[i - 1]["close"]:
            s += 1
        else:
            break
    return s


def fmt_pct(v):
    if v is None:
        return "未核"
    return f"{v:+.2f}%"


# ---------- 观察档触发统计辅助（2026-11-18 加） ----------

def _strip_ma_txt(s):
    """剥掉「N日线／N日均线」防触发价误抓均线周期数字。"""
    return re.sub(r"\d+(?:\.\d+)?\s*日(?:均)?线", "", s or "")


_TRIG_KWS = (("站稳", "hold"), ("站上", "hold"), ("收复", "hold"),
             ("突破", "break"), ("回踩", "pullback"))


def parse_watch_trigger(reason):
    """观察理由→(kind, price)：取文本中最先出现的触发关键词后的价位；
    价位后跟 % 的不算价位；解析不到返回 None。"""
    if not reason:
        return None
    txt = _strip_ma_txt(reason)
    best = None
    for kw, kind in _TRIG_KWS:
        for m in re.finditer(re.escape(kw) + r"[^，。；：:\d]{0,6}?(\d+(?:\.\d+)?)(?!\s*%)", txt):
            if best is None or m.start() < best[0]:
                best = (m.start(), kind, float(m.group(1)))
    return (best[1], best[2]) if best else None


def load_watch_reasons(reg_rows):
    """{名称: 理由}：回源文件的观察/深水小节名单表抓「理由」列（尽力解析，
    抓不到就不进表）。复用 mention_collect 的切段/表格解析。"""
    out = {}
    try:
        sys.path.insert(0, QT_DIR)
        import mention_collect as mc
    except Exception:
        return out
    files = sorted({r["source_file"] for r in reg_rows
                    if r.get("first_tier") == "观察" and r.get("source_file")})
    for base in files:
        path = None
        for d in (HF_DIR, os.path.join(WS, "youzi-ge")):
            p = os.path.join(d, base)
            if os.path.exists(p):
                path = p
                break
        if not path:
            continue
        try:
            text = mc.load_text(path)
        except Exception:
            continue
        ctx_level = None  # 当前观察小节上下文（标题层级）
        for lvl, title, body in mc.split_by_headings(text):
            if "观察" in title or "深水" in title:
                if lvl > 0:
                    ctx_level = lvl
                in_watch = True
            elif ctx_level is not None and 0 < lvl <= ctx_level:
                ctx_level = None
                in_watch = False
            else:
                in_watch = ctx_level is not None
            if not in_watch:
                continue
            for header, trows in mc.iter_tables(body):
                if not any(mc.norm_header(h) == mc.PICK_LIST_SIGN for h in header):
                    continue
                try:
                    name_idx = next(i for i, h in enumerate(header) if h == "名称")
                except StopIteration:
                    continue
                rsn_idx = next((i for i, h in enumerate(header) if "理由" in h), None)
                if rsn_idx is None:
                    continue
                for cells in trows:
                    if len(cells) <= max(name_idx, rsn_idx):
                        continue
                    nm = mc.clean_name(cells[name_idx])
                    if nm and nm not in out:
                        out[nm] = cells[rsn_idx]
    return out


def load_hilo(date, scope, codes):
    """{code: (high, low)}：midday 取 midday 快照新浪原始行 high/low；
    close 取 qfq5y 主档当日根。取不到的票不进表。"""
    out = {}
    if scope == "midday":
        for fn in (f"midday-{date}.json", "intraday-latest.json"):
            p = os.path.join(SNAP_DIR, fn)
            if not os.path.exists(p):
                continue
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                continue
            for r in d.get("rows") or []:
                try:
                    out[r["code"]] = (float(r["high"]), float(r["low"]))
                except (KeyError, TypeError, ValueError):
                    continue
            if out:
                break
        return out
    for code in codes:
        bars = load_archive(code)
        if not bars:
            continue
        tb = [b for b in bars if b["date"] == date]
        if tb:
            out[code] = (float(tb[-1]["high"]), float(tb[-1]["low"]))
    return out


def r2(v):
    return round(v + 0.0, 2)


def main():
    ap = argparse.ArgumentParser(description="提及回测整表生成")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--scope", choices=["midday", "close"], required=True)
    ap.add_argument("--out", default=None, help="输出 md 路径（默认按场次定版路径）")
    args = ap.parse_args()
    date, scope = args.date, args.scope
    midday = scope == "midday"
    point_label = "午间" if midday else "收盘"

    reg = load_registry(date, scope)
    anomalies = [dict(a) for a in reg.get("anomalies") or []]

    prices, price_src = load_point_prices(date, scope)
    if not prices:
        print("FATAL no point-price source available", file=sys.stderr)
        return 2
    # 快照戳（2026-11-26 用户定：报告开头必须注明所用快照时间）
    # 2026-11-27 修：旧版用 time.localtime，本机 UTC 环境下打出 03:32:04
    # （午间回测实测错 8 小时）；一律钉死 Asia/Shanghai 换算。
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI

    def _cst_hms(epoch):
        return _dt.fromtimestamp(epoch, _ZI("Asia/Shanghai")).strftime("%H:%M:%S")

    _sp = os.path.join(SNAP_DIR, price_src)
    if price_src == "intraday-latest.json":
        try:
            with open(_sp, encoding="utf-8") as f:
                _fa = float(json.load(f).get("fetched_at", 0))
            _st = _cst_hms(_fa)
        except (OSError, ValueError):
            _st = "?"
        stamp_line = f"> 快照：{_st} 落盘（盘中快照）"
    elif price_src.startswith("close-"):
        _st = _cst_hms(os.path.getmtime(_sp))
        stamp_line = f"> 快照：15:00 收盘档（落盘 {_st}）"
    elif price_src.startswith("midday-"):
        _st = _cst_hms(os.path.getmtime(_sp))
        stamp_line = f"> 快照：11:30 定格（落盘 {_st}）"
    else:
        stamp_line = f"> 快照：{price_src}"

    rows = []
    for r in reg["rows"]:
        code, name = r["code"], r["name"]
        mention_price, mention_pct = r.get("price"), r.get("pct")
        if mention_price is None and mention_pct is not None:
            _pt = prices.get(code)
            if _pt and _pt[1]:
                mention_price = _pt[1] * (1 + mention_pct / 100)
        if mention_price is None or mention_pct is None:
            anomalies.append({"type": "mention_price_missing", "session": r["first_session"],
                              "name": name, "code": code, "detail": "注册表提及价/涨幅为空"})
        pt = prices.get(code)
        if pt is None:
            anomalies.append({"type": "point_price_missing", "session": r["first_session"],
                              "name": name, "code": code,
                              "detail": f"时点快照无此票（{price_src}）"})
            point_price = prev_close = None
        else:
            point_price, prev_close = pt
        point_pct = change = None
        if point_price is not None and prev_close:
            point_pct = (point_price / prev_close - 1) * 100
        if point_price is not None and mention_price:
            change = (point_price / mention_price - 1) * 100
        # 连阳数
        s = streak_through_yesterday(code, date)
        if s is None or point_price is None or not prev_close:
            streak_disp = "—"
        elif midday:
            streak_disp = f"{s + (1 if point_price > prev_close else 0)}天"
        else:
            streak_disp = f"{s + 1 if point_price > prev_close else 0}天"
        # 首提场次格
        first_label = r["first_session"] + (r.get("first_sub") or "")
        first_cell = f"[{first_label}]({r['source_file']})（{r['first_send_time']} 发）"
        # 来源格
        tier = r.get("first_tier")
        tmpl = TITLE_TEMPLATES.get(r["first_session"])
        if tmpl is None:
            # 兜底：未登记的滚动场次按统一标题格式生成（排班改了也不再留空，
            # 2026-11-18 的 87 行空白就是模板没跟上 4 分钟新排班）
            _m = re.match(r"^滚动(\d{1,2}:\d{2})$", r["first_session"])
            if _m:
                tmpl = "盘中滚动 · {date} " + _m.group(1)
        if tier in ("正式", "观察") and tmpl:
            title = tmpl.format(date=date)
            source_cell = f"[{title} {r['first_send_time']}]({r['source_file']})"
        else:
            source_cell = ""
            anomalies.append({"type": "tier_unresolved", "session": r["first_session"],
                              "name": name, "code": code,
                              "detail": f"首提身份={tier!r}，来源格留空待人工核对"})
        # 备注
        apps = r.get("appearances") or []
        if apps:
            remark = "、".join(f"{a['session']}{a.get('sub') or ''}（{a['send_time']} 发）"
                                for a in apps)
        else:
            remark = "—"
        who = r.get("first_line") or (
            "开盘确认" if r["first_session"] == "开盘确认" else "未分线")
        rows.append({
            "code": code, "name": name, "first_cell": first_cell,
            "tier_disp": tier if tier else "—", "who": who,
            "source_cell": source_cell, "mention_pct": mention_pct,
            "point_pct": point_pct, "change": change, "streak": streak_disp,
            "remark": remark, "first_session": r["first_session"],
        })

    # 排序：提后变化降序，未核垫底；同值按代码
    rows.sort(key=lambda x: (x["change"] is None,
                             -(x["change"] if x["change"] is not None else 0.0),
                             x["code"]))

    # 八份（早间＋午间）与盘中分开成表、胜率分开算（2026-12-08 用户定）
    BAFEN = ("早间八份", "午间八份")
    rows_bafen = [x for x in rows if x["first_session"] in BAFEN]
    rows_intra = [x for x in rows if x["first_session"] not in BAFEN]

    # ---------- 汇总 ----------
    n = len(rows)
    valid = [x for x in rows if x["change"] is not None]
    n_valid = len(valid)
    changes = [x["change"] for x in valid]
    up = sum(1 for v in changes if r2(v) > 0)
    flat = sum(1 for v in changes if r2(v) == 0)
    down = n_valid - up - flat
    avg = statistics.mean(changes) if changes else None
    med = statistics.median(changes) if changes else None
    pt_valid = [x for x in rows if x["point_pct"] is not None]
    red = sum(1 for x in pt_valid if r2(x["point_pct"]) > 0)
    green = sum(1 for x in pt_valid if r2(x["point_pct"]) < 0)
    pt_flat = len(pt_valid) - red - green
    best = sorted(valid, key=lambda x: -x["change"])[:3]
    worst = sorted(valid, key=lambda x: x["change"])[:3]

    sess_first = []
    for st in reg.get("session_stats") or []:
        if st.get("first"):
            sess_first.append(f"{st['session']} {st['first']} 只")
    sess_first.sort(key=lambda s: SESSION_ORDER.index(s.rsplit(" ", 2)[0])
                    if s.rsplit(" ", 2)[0] in SESSION_ORDER else 99)

    def names3(lst):
        return "、".join(f"{x['name']} {x['code']}（{fmt_pct(x['change'])}）" for x in lst)

    title = f"{'上午提及午间回测' if midday else '全天提及收盘回测'} · {date}"
    scope_line = ("范围：今日上午各场选股交付的提及个股（按代码去重；两个机械筛选器不计入）。"
                  if midday else
                  "范围：今日 15:00 前各场选股交付的提及个股（按代码去重；两个机械筛选器不计入）。")
    caliber_line = (f"口径注：提及→{point_label}变化＝{point_label}价÷提及价−1，是按提及价买入"
                    f"{'的真实涨跌' if midday else '到收盘的真实涨跌'}；早间八份提及价取今日开盘价。")

    lines = [f"# {title}", "", stamp_line, "", scope_line, caliber_line, "", "## 汇总", ""]
    lines.append(f"- **共提及 {n} 只**（按代码去重，{'、'.join(sess_first)}），"
                 "已排除竞价放量筛选器、成交放量筛选器两个机械筛选器名单。")
    # 分组战绩（2026-11-16 用户定，替换时点红/绿只数；2026-11-20 用户定改拆
    # 正式/观察两档）：按提及人分组，逐组分档给只数、胜率、平均、最大、
    # 最大负（提后变化口径，最大/最大负带股名）；档位以 tier_disp 为准，
    # 非正式/观察的行（注册表 first_tier 异常）行尾注「另有 X 只档位未定」
    WHO_ORDER = ["柚子", "专家", "趋势", "趋势_归因", "趋势_乌江", "ruobing核心",
                 "竞价超预期·主体", "竞价超预期·探底", "竞价超预期",
                 "竞价深水低开", "竞价大面点名", "图形线", "开盘确认", "未分线"]
    def _tier_stats(tx):
        vs = [x["change"] for x in tx]
        wins = sum(1 for v in vs if r2(v) > 0)
        mx = max(tx, key=lambda x: x["change"])
        mn = min(tx, key=lambda x: x["change"])
        return (f"{len(tx)} 只，胜率 {wins / len(tx) * 100:.1f}%，"
                f"平均 {fmt_pct(statistics.mean(vs))}，"
                f"最大 {fmt_pct(mx['change'])}（{mx['name']}），"
                f"最大负 {fmt_pct(mn['change'])}（{mn['name']}）")

    def emit_stats(sub_rows, heading):
        """一个子集（盘中/八份）的分组战绩＋涨平跌汇总，胜率分开算。"""
        sub_valid = [x for x in sub_rows if x["change"] is not None]
        if not sub_rows:
            return
        lines.append(f"### {heading}（{len(sub_rows)} 只）")
        lines.append("")
        groups = {}
        for x in sub_valid:
            groups.setdefault(x["who"], []).append(x)
        who_seq = WHO_ORDER + [g for g in groups if g not in WHO_ORDER]
        for g in who_seq:
            if g not in groups:
                continue
            gx = groups[g]
            # 2026-12-15 用户定：观察的不要说了——汇总只报正式，
            # 纯观察组（竞价深水低开）整行不出现
            parts = []
            # 2026-12-16 用户定：竞价超预期报告各段都统计，
            # 深水/大面虽为观察档也单独出战绩行
            tiers = ("正式", "观察") if g.startswith("竞价") else ("正式",)
            for tname in tiers:
                tx = [x for x in gx if x["tier_disp"] == tname]
                if tx:
                    parts.append(f"{tname} {_tier_stats(tx)}")
            if not parts:
                continue
            other = [x for x in gx if x["tier_disp"] not in ("正式", "观察")]
            gline = f"- **{g}**：" + "；".join(parts)
            if other:
                gline += f"；另有 {len(other)} 只档位未定"
            lines.append(gline + "。")
        chs = [x["change"] for x in sub_valid]
        u = sum(1 for v in chs if r2(v) > 0)
        f = sum(1 for v in chs if r2(v) == 0)
        d = len(chs) - u - f
        avg_txt = (f"平均变化 {fmt_pct(statistics.mean(chs))}、"
                   f"中位 {fmt_pct(statistics.median(chs))}" if chs else "平均/中位未核")
        n_note = (f"（n={len(chs)}）" if len(chs) == len(sub_rows)
                  else f"（n={len(chs)}，另 {len(sub_rows) - len(chs)} 只未核不计）")
        lines.append(f"- **提及后涨 {u} 只／平 {f} 只／跌 {d} 只，{avg_txt}**{n_note}。")
        lines.append("")

    emit_stats(rows_intra, "盘中（竞价＋滚动等）")
    emit_stats(rows_bafen, "八份（早间＋午间）")
    if midday:
        by_sess = {}
        for x in valid:
            by_sess.setdefault(x["first_session"], []).append(x["change"])
        parts = []
        # 定版顺序优先，未列入的场次按滚动时刻序补全，不许静默漏列
        def _sess_key(s):
            m = re.match(r"滚动(\d{1,2}):(\d{2})$", s)
            return (0, int(m.group(1)) * 60 + int(m.group(2))) if m else (1, s)
        sess_seq = [s for s in SESSION_ORDER if s in by_sess] + \
            sorted((s for s in by_sess if s not in SESSION_ORDER), key=_sess_key)
        for sess in sess_seq:
            parts.append(f"{sess} {len(by_sess[sess])} 只、平均 {fmt_pct(statistics.mean(by_sess[sess]))}")
        if parts:
            lines.append(f"- 分场次看：{'、'.join(parts)}。")
    # 观察档触发统计段 2026-12-15 用户定删除（观察的不要说了）
    lines.append(f"- **提及后涨得最好的 3 只**：{names3(best)}。")
    lines.append(f"- **提及后跌得最多的 3 只**：{names3(worst)}。")
    def emit_table(title, sub_rows):
        lines.extend(["", f"## {title}",
                  f"| 名称 | 首提场次 | 题材概念 | 提及人 | 来源 | 提及时涨幅 | {point_label}涨幅 | 提后变化 | 连阳数 | 备注 |",
                  "|---|---|---|---|---|---|---|---|---|---|"])
        for x in sub_rows:
            lines.append(f"| {x['name']} | {x['first_cell']} | {concept_label(code=x.get('code'), name=x['name'])} | {x['who']} | {x['source_cell']} | "
                         f"{fmt_pct(x['mention_pct'])} | {fmt_pct(x['point_pct'])} | "
                         f"{fmt_pct(x['change'])} | {x['streak']} | {x['remark']} |")

    emit_table("总表·盘中（按提后变化降序）", rows_intra)
    if rows_bafen:
        emit_table("八份表（早间＋午间，按提后变化降序）", rows_bafen)

    out = args.out or os.path.join(
        HF_DIR, f"{'上午提及午间回测' if midday else '全天提及收盘回测'}-{date}.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"OK {out} rows={n} valid={n_valid} up={up} flat={flat} down={down} "
          f"avg={fmt_pct(avg)} median={fmt_pct(med)} red={red} green={green} price_src={price_src}")
    for a in anomalies:
        print(f"ANOMALY {a.get('type')} session={a.get('session')} name={a.get('name', '')} "
              f"code={a.get('code', '')} detail={a.get('detail', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
