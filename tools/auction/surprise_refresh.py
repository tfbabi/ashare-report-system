#!/usr/bin/env python3
"""竞价超预期+深水低开 · 当时盘面重选（2026-12-10 用户定，替代同名单刷新）。

交易日 09:32 / 09:37 / 09:42 三个时点，快照落盘后各发一封。
四段全部按当时盘面重新选择：昨日形态门与竞价版一致（深水热度/
主体回落/探底收回/大面昨跌，竞价额不缩量门保留），涨幅门改用
当时涨幅（深水当时 ≤-4% 且 ≥-8%、主体/探底当时 +0.5%~+5%、
大面当时 ≥+1.5%）。纯脚本零 token，钩子 surprise-refresh 每分钟
轮询 --live，脚本直发 you@example.com。文件命名仍带 -0932刷新
后缀（mention_collect 按精确文件名收录竞价版，不会误收本版，
重选名单不进提及回测，与竞价版口径一致）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

HOME = os.path.expanduser("~")
HF = os.path.join(HOME, "workspace/goals/goal/hidden_files")
MD = os.path.join(HOME, "workspace/market-data")
SNAP_DIR = os.path.join(MD, "snapshots")
PDFTOOLS = os.path.join(HOME, "workspace/pdf-tools")
CONVERTER_PY = os.path.join(PDFTOOLS, "venv/bin/python")
CONVERTER = os.path.join(PDFTOOLS, "md_to_html_email.py")
MAIL_TO = "you@example.com"
BJ = timezone(timedelta(hours=8))

# 槽位：(标记名, 显示时点, 窗口起秒, 窗口止秒)；窗口内首拍快照触发，过期不补发
SLOTS = [
    ("0932", "09:32", 9 * 3600 + 31 * 60 + 30, 9 * 3600 + 34 * 60 + 59),
    ("0937", "09:37", 9 * 3600 + 36 * 60 + 30, 9 * 3600 + 39 * 60 + 59),
    ("0942", "09:42", 9 * 3600 + 41 * 60 + 30, 9 * 3600 + 44 * 60 + 59),
]
SECTIONS = {"深水低开": "deep", "超预期平开/红开": "main",
            "超预期·探底回升": "dip", "大面逆势高开点名": "face"}


def env_label(date):
    """竞价环境档位，与 surprise_finalize.env_label 同口径复制
    （2026-12-10 用户定加），改阈值两处同步。"""
    try:
        with open(os.path.join(HF, f"auction-snapshot-{date}.json"),
                  encoding="utf-8") as f:
            rows = json.load(f)
        pcts = []
        for r in rows:
            try:
                trade = float(r["trade"])
                settle = float(r["settlement"])
                amt = float(r["amount"])
            except (KeyError, TypeError, ValueError):
                continue
            if trade <= 0 or amt <= 0 or settle <= 0:
                continue
            pcts.append((trade / settle - 1) * 100)
        if len(pcts) < 500:
            return ""
        red = sum(1 for p in pcts if p > 0) / len(pcts) * 100
        mean = sum(pcts) / len(pcts)
        base = f"竞价红盘率 {red:.1f}%、竞价均涨 {mean:+.2f}%（有效 {len(pcts)} 只）"
        if len(pcts) < 2000:
            base += "，快照样本残缺、档位仅供参考"
        if red < 15:
            return (f"环境档位：冰点竞价（{base}）——恐慌开盘，深水票已砸透，"
                    "近 20 日此类日深水当日均收平均 +1.73%（6 天 5 正），可博弈日内修复、收盘必走。")
        if red >= 55 and mean >= 0.9:
            return (f"环境档位：大高开（{base}）——提示高开低走风险，深水票防开盘兑现砸盘；"
                    "近 20 日 2 天大高开深水均收 +5% 以上但样本少，参与须等承接确认。")
        if red >= 55 and mean >= 0.35:
            return (f"环境档位：真修复（{base}）——增量资金进场，"
                    "近 20 日此类日深水当日均收 6 天全正、平均约 +6%，深水段可积极博弈日内。")
        if red >= 40 and mean < 0.35:
            return (f"⚠ 环境档位：假修复警戒（{base}）——红盘近半或过半但均涨贴零、无增量资金，"
                    "高开低走最易杀深水，近 20 日此类日深水当日均收为负，深水段谨慎、宁可不做。")
        return (f"环境档位：退潮延续（{base}）——不恐慌也不修复，"
                "近 20 日此类日深水当日均收为负，深水段只记录、参与从严。")
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def now_bj():
    return datetime.now(BJ)


def log_file(date, msg):
    try:
        with open(os.path.join(HF, f"surprise-refresh-{date}.log"), "a", encoding="utf-8") as f:
            f.write(f"{now_bj().strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


def emit(decision, reason, **kw):
    print(json.dumps({"decision": decision, "reason": reason, **kw}, ensure_ascii=False))
    return 0


def strip_prefix(name):
    return re.sub(r"^(XD|XR|DR|\*ST|ST)", "", name.strip())


def board_limit(code, name):
    if "ST" in name:
        return 5.0
    if code.startswith(("688", "300", "301")):
        return 20.0
    if code.startswith(("92", "4", "8")):
        return 30.0
    return 10.0


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _prev_close_map(date):
    """当日之前最近一份收盘快照（昨日全市场 OHLC/额/市值），返回 (日期, {code: row})。"""
    import glob as _glob
    files = sorted(_glob.glob(os.path.join(SNAP_DIR, "close-*.json")))
    prev = [f for f in files
            if os.path.basename(f)[6:16] < date]
    if not prev:
        return None, {}
    d = os.path.basename(prev[-1])[6:16]
    snap = _load_json(prev[-1])
    rows = snap.get("rows", []) if isinstance(snap, dict) else snap
    return d, {r["code"]: r for r in rows if r.get("code")}


def _auction_map(date):
    """竞价快照 {code: (竞价涨幅%, 竞价额亿)}，无成交行剔除（口径同 finalize）。"""
    path = os.path.join(HF, f"auction-snapshot-{date}.json")
    if not os.path.exists(path):
        return {}
    rows = _load_json(path)
    rows = rows if isinstance(rows, list) else rows.get("rows", [])
    out = {}
    for r in rows:
        try:
            trade = float(r["trade"]); settle = float(r["settlement"])
            amt = float(r["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        if trade <= 0 or amt <= 0 or settle <= 0:
            continue
        out[r["code"]] = ((trade / settle - 1) * 100, amt / 1e8)
    return out


def _zt_code_sets(date, prev_date):
    """昨日涨停池 + 近 5 个交易日涨停池并集（东财池日档）。"""
    import glob as _glob
    files = sorted(_glob.glob(os.path.join(MD, "pools", "zt-*.json")))
    prev_files = [f for f in files if os.path.basename(f)[3:13] < date]
    def codes(path):
        try:
            d = _load_json(path)
            return {str(r.get("code")) for r in d.get("pool", []) if r.get("code")}
        except Exception:
            return set()
    zt_prev = codes(prev_files[-1]) if prev_files else set()
    zt_5d = set()
    for f in prev_files[-5:]:
        zt_5d |= codes(f)
    return zt_prev, zt_5d


def _ma5_streak(code, date, cur_price):
    """MA5（前 4 日收盘＋现价）与连涨天数（主档收盘序列拼现价），口径同竞价版。"""
    path = os.path.join(MD, "qfq5y", f"{code}.json")
    try:
        bars = _load_json(path)
    except Exception:
        return None, "0"
    rows = bars if isinstance(bars, list) else bars.get("rows", [])
    closes = [r["close"] for r in sorted(rows, key=lambda x: x["date"])
              if r["date"] < date]
    if not closes:
        return None, "0"
    ma5 = (sum(closes[-4:]) + cur_price) / 5 if len(closes) >= 4 else None
    seq = closes + [cur_price]
    streak = 0
    for i in range(len(seq) - 1, 0, -1):
        if seq[i] > seq[i - 1]:
            streak += 1
        else:
            break
    return ma5, str(streak)


def reselect(date, snap_rows):
    """按当时盘面重选四段（2026-12-10 用户定：替代同名单刷新）。

    昨日形态门与竞价版一致（深水热度/主体回落/探底收回/大面昨跌），
    涨幅门改用当时涨幅：深水当时 ≤-4% 且 ≥-8%、主体/探底当时
    +0.5%~+5%、大面当时 ≥+1.5%；竞价额不缩量门保留（竞价数据
    09:25 已定格）。共同门：剔 ST、总市值 ≥25 亿、昨额 ≥8000 万。
    展示上限同竞价版：深水 6、主体 15、探底 12、大面全列。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import market_data as _md
        concept_label = _md.concept_label
    except Exception:
        concept_label = lambda code=None, name=None: "—"
    base_info = _load_json(os.path.join(MD, "base_info.json"))
    prev_date, prev_map = _prev_close_map(date)
    auc_today = _auction_map(date)
    auc_yday = _auction_map(prev_date) if prev_date else {}
    zt_prev, zt_5d = _zt_code_sets(date, prev_date)

    cands = []
    for s in snap_rows:
        code = s.get("code")
        if not code:
            continue
        try:
            trade = float(s["trade"]); settle = float(s["settlement"])
            amount = float(s["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        if trade <= 0 or amount <= 0 or settle <= 0:
            continue
        name = (s.get("name") or "").replace(" ", "")
        info = base_info.get(code) or {}
        if info.get("st") or "ST" in name or "退" in name:
            continue
        y = prev_map.get(code)
        if not y or not y.get("prev_close"):
            continue
        mktcap = info.get("mktcap_yi") or y.get("mktcap_yi") or 0
        yamt = y.get("amount_yi") or 0
        if mktcap < 25 or yamt < 0.8:
            continue
        ypc = y["prev_close"]
        ychg = y.get("chg_pct")
        if ychg is None:
            ychg = (y["close"] / ypc - 1) * 100
        high_pct = (y["high"] / ypc - 1) * 100
        low_pct = (y["low"] / ypc - 1) * 100
        amp = (y["high"] - y["low"]) / ypc * 100
        cur_pct = (trade / settle - 1) * 100
        auc_pct, auc_amt = auc_today.get(code, (None, None))
        y_auc_amt = auc_yday.get(code, (None, None))[1]
        vr = ((auc_amt / y_auc_amt - 1) * 100
              if auc_amt and y_auc_amt else None)
        lim = board_limit(code, name)
        heat = []
        if yamt >= 30:
            heat.append("昨额≥30")
        if code in zt_prev:
            heat.append("昨池/昨封")
        elif code in zt_5d:
            heat.append("近5封")
        if high_pct >= lim - 0.5 and ychg < lim - 0.2:
            heat.append("昨破")
        if ychg >= 5:
            heat.append("昨涨≥5")
        cands.append({
            "code": code, "name": strip_prefix(name),
            "industry": info.get("industry") or "—",
            "cur_price": trade, "cur_pct": cur_pct,
            "cur_amt": amount / 1e8,
            "auction_pct": auc_pct, "auction_amt": auc_amt, "vr": vr,
            "delta": (cur_pct - auc_pct) if auc_pct is not None else None,
            "ychg": ychg, "amp": amp, "high_pct": high_pct,
            "low_pct": low_pct, "pullback": high_pct - ychg,
            "recovery": ychg - low_pct, "yamt": yamt,
            "heat": heat, "lim": lim,
            "status": ("涨停" if cur_pct >= lim * 0.98 else
                       "跌停" if cur_pct <= -lim * 0.98 else ""),
        })

    def finish(r, reason):
        ma5, streak = _ma5_streak(r["code"], date, r["cur_price"])
        r["ma5"] = ma5
        r["streak"] = streak + ("（昨日涨停）" if r["code"] in zt_prev else "")
        r["concept"] = concept_label(code=r["code"])
        if r["vr"] is None:
            r["auction_vs_yday"] = "未核"
        elif r["vr"] >= 0:
            r["auction_vs_yday"] = f"放量 +{r['vr']:.0f}%"
        else:
            r["auction_vs_yday"] = f"缩量 {r['vr']:.0f}%"
        r["reason"] = reason(r)
        return r

    # 深水低开：当时 ≤-4% 且 ≥-8%、非跌停、昨日强势热门
    deep_pool = [r for r in cands
                 if -8 <= r["cur_pct"] <= -4 and r["heat"]
                 and r["cur_pct"] > -r["lim"] * 0.98]
    primary = [r for r in deep_pool
               if any(k in "/".join(r["heat"])
                      for k in ("昨额≥30", "昨池", "昨破")) and r["ychg"] > -5]
    rest = [r for r in deep_pool if r not in primary]
    primary.sort(key=lambda r: -r["cur_amt"])
    rest.sort(key=lambda r: (r["ychg"] <= -5, -r["cur_amt"]))
    deep = (primary + rest)[:6]
    for r in deep:
        def deep_reason(r):
            ma5, _ = _ma5_streak(r["code"], date, r["cur_price"])
            import math as _math
            if ma5 and r["cur_price"] > ma5 and r["cur_price"] / ma5 - 1 <= 0.05:
                sup, on_ma5 = ma5, True
            else:
                sup, on_ma5 = float(_math.floor(r["cur_price"])), False
            head = (f"昨 {r['ychg']:+.2f}% 今跌至 {r['cur_pct']:+.2f}%"
                    f"（竞价 {fmt_pct(r['auction_pct'])}），当时额 {r['cur_amt']:.2f} 亿"
                    f"（热度：{'/'.join(r['heat'])}）")
            if on_ma5:
                return (f"{head}，现价仍在 5 日线 {sup:.2f} 上方；"
                        f"触发：守住 {sup:.2f} 企稳，证伪：跌破 {sup:.2f}")
            return f"{head}；触发：回踩 {sup:.2f} 企稳才看，证伪：跌破 {sup:.2f}"
        finish(r, deep_reason)

    # 超预期主体：昨日高点大跳水 + 当时 +0.5%~+5% + 竞价不缩量
    main_pool = [r for r in cands
                 if r["amp"] > 8 and r["high_pct"] >= 7 and r["pullback"] >= 5
                 and 0.5 <= r["cur_pct"] < 5
                 and r["vr"] is not None and r["vr"] >= 0]
    main_pool.sort(key=lambda r: (-r["pullback"], -r["cur_amt"]))
    main = main_pool[:15]
    for i, r in enumerate(main):
        def main_reason(r, i=i):
            s = (f"昨振幅 {r['amp']:.2f}%、盘中最高 {r['high_pct']:+.2f}% 后回落 "
                 f"{r['pullback']:.2f} 个百分点收 {r['ychg']:+.2f}%，"
                 f"今当时 {r['cur_pct']:+.2f}%（竞价 {fmt_pct(r['auction_pct'])}）")
            if i == 0:
                s += "，主体里回落幅度第一"
            if r["vr"] and r["vr"] > 0:
                s += f"，竞价放量 {r['vr']:+.0f}%"
            return s + (f"，本该低开补跌却反核，只博弈日内修复；触发：守住当时价 {r['cur_price']:.2f} 放量站稳才看，证伪：跌破 {r['cur_price']:.2f}")
        finish(r, main_reason)

    # 探底回升：昨日深水探底收回 + 当时 +0.5%~+5% + 竞价不缩量，主体优先
    main_codes = {r["code"] for r in main_pool}
    dip_pool = [r for r in cands
                if r["code"] not in main_codes
                and r["amp"] > 8 and r["low_pct"] <= -7 and r["recovery"] >= 4
                and 0.5 <= r["cur_pct"] < 5
                and r["vr"] is not None and r["vr"] >= 0]
    dip_pool.sort(key=lambda r: (-r["recovery"], -r["cur_amt"]))
    dip = dip_pool[:12]
    for r in dip:
        def dip_reason(r):
            s = (f"昨振幅 {r['amp']:.2f}%、盘中最低 {r['low_pct']:+.2f}% 后收回收回 "
                 f"{r['recovery']:.2f} 个百分点收 {r['ychg']:+.2f}%，"
                 f"今当时 {r['cur_pct']:+.2f}%（竞价 {fmt_pct(r['auction_pct'])}）")
            if r["vr"] and r["vr"] > 0:
                s += f"，竞价放量 {r['vr']:+.0f}%"
            return s + (f"，深水探底已被买回、盘中红盘确认，只博弈日内延续；触发：守住当时价 {r['cur_price']:.2f} 放量站稳才看，证伪：跌破 {r['cur_price']:.2f}")
        finish(r, dip_reason)

    # 大面逆势高开点名：昨收 ≤-5% + 当时 ≥+1.5%
    face = [r for r in cands if r["ychg"] <= -5 and r["cur_pct"] >= 1.5]
    face.sort(key=lambda r: -r["cur_pct"])
    for r in face:
        r["direction"] = concept_label(code=r["code"]).split("、")[0]
        r["yday_pct"] = r["ychg"]

    return {"deep": deep, "main": main, "dip": dip, "face": face,
            "deep_pool_n": len(deep_pool), "prev_date": prev_date}


def fmt_pct(v):
    return f"{v:+.2f}%" if v is not None else "—"


def cur_cell(r):
    if r["cur_pct"] is None:
        return r["status"] or "未成交"
    return f"{r['cur_pct']:+.2f}%（{r['cur_price']:.2f}）"


def delta_cell(r):
    if r["delta"] is None:
        return "—"
    txt = f"{r['delta']:+.2f}点"
    if r["status"] in ("涨停", "跌停"):
        txt += f"·{r['status']}"
    return txt


def section_stats(rows):
    traded = [r for r in rows if r["cur_pct"] is not None]
    if not rows:
        return "无"
    avg = sum(r["cur_pct"] for r in traded) / len(traded) if traded else None
    up = sum(1 for r in traded if (r["delta"] or 0) > 0)
    down = sum(1 for r in traded if (r["delta"] or 0) < 0)
    zt = sum(1 for r in rows if r["status"] == "涨停")
    dt = sum(1 for r in rows if r["status"] == "跌停")
    txt = f"{len(rows)} 只平均当前涨幅 {fmt_pct(avg)}，较竞价走强 {up} 只、走弱 {down} 只"
    if zt:
        txt += f"，涨停 {zt} 只"
    if dt:
        txt += f"，跌停 {dt} 只"
    return txt


_LB_CACHE = {}


def liangbi_of(codes):
    """量比批量取数（腾讯 f[49]，2026-12-18 用户定全报告加；取不到写未核）。"""
    want = [c for c in codes if c and c not in _LB_CACHE]
    if want:
        try:
            sys.path.insert(0, os.path.join(HOME, "workspace/quant-tools"))
            from intraday_buckets import fetch_liangbi
            got = fetch_liangbi(want)
        except Exception:
            got = {}
        for c in want:
            _LB_CACHE[c] = got.get(c)
    return _LB_CACHE


def table_md(rows):
    lb_map = liangbi_of([r.get("code") for r in rows])
    try:
        sys.path.insert(0, os.path.join(HOME, "workspace/quant-tools"))
        from market_data import holder_label, theme_label
    except Exception:
        holder_label = lambda _c: "未核"
        theme_label = lambda t, c: t or c or "—"
    lines = ["| 名称 | 题材 | 涨幅（现价） | 竞价涨幅 | 较竞价 | 竞价较昨日 | 连涨天数 | 量比 | 股东 | 一句理由 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lb = lb_map.get(r.get("code"))
        lines.append("| " + " | ".join([
            r["name"], theme_label(r["industry"], r["concept"]), cur_cell(r),
            fmt_pct(r.get("auction_pct")), delta_cell(r),
            r["auction_vs_yday"], r["streak"],
            f"{lb:.2f}" if lb else "未核", holder_label(r.get("code")), r["reason"]]) + " |")
    return "\n".join(lines)


def face_table_md(rows):
    lines = ["| 名称 | 方向 | 昨收 | 今竞价 | 当前涨幅（现价） | 较竞价 | 竞价额（亿） |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        amt = r.get("auction_amt")
        lines.append("| " + " | ".join([
            r["name"], r["direction"] or "—", fmt_pct(r["yday_pct"]),
            fmt_pct(r["auction_pct"]), cur_cell(r), delta_cell(r),
            f"{amt:.2f}" if amt is not None else "—"]) + " |")
    return "\n".join(lines)


def assemble(date, slot_label, snap_name, snap_time, data):
    deep, main, dip, face = data["deep"], data["main"], data["dip"], data["face"]
    parts = [
        f"# 竞价超预期+深水低开·{slot_label}重选-{date}",
        "",
        f"> 数据时点：{date} {snap_time} 快照（{snap_name}）。四段按当时盘面重新选择"
        f"（昨日形态门不变，涨幅门用当时涨幅），与竞价版名单独立；"
        f"本报告只做提示观察、只博弈日内不过夜，个股不进正式名单。",
        *([f"> {env}"] if (env := env_label(date)) else []),
        "",
        "## 一句话结论",
        "",
        f"{slot_label} 重选：深水低开 {section_stats(deep)}；超预期主体 {section_stats(main)}；"
        f"探底回升 {section_stats(dip)}；大面点名 {section_stats(face)}。",
        "",
        "## 深水低开",
        "",
        table_md(deep) if deep else "无。",
        "",
        "## 超预期平开/红开",
        "",
        table_md(main) if main else "无。",
        "",
        "## 超预期·探底回升",
        "",
        table_md(dip) if dip else "昨日探底回升形态、当时涨幅达标的个股：无。",
        "",
        "## 下一观察点",
        "",
        "看深水段有没有承接企稳、主体/探底能否放量站稳当时价位；"
        "环境档位为假修复警戒或退潮延续时深水段从严，收盘前不留仓。",
        "",
        "## 大面逆势高开点名",
        "",
        face_table_md(face) if face else "无。",
        "",
        "只点名、不进正式，盘中参与须被某条线独立选出。",
        "",
    ]
    return "\n".join(parts)


def find_snapshot(date, win_start, win_end):
    """槽位窗口内首拍快照（文件名时分秒落在窗口内）。"""
    cands = []
    for fn in os.listdir(SNAP_DIR):
        m = re.fullmatch(rf"intraday-{date}-(\d{{2}})(\d{{2}})(\d{{2}})\.json", fn)
        if not m:
            continue
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if win_start <= secs <= win_end:
            cands.append((secs, fn))
    return sorted(cands)[0][1] if cands else None


def generate(date, slot, slot_label, snap_name, send, marker_dir):
    snap = json.load(open(os.path.join(SNAP_DIR, snap_name), encoding="utf-8"))
    rows = snap.get("rows", []) if isinstance(snap, dict) else snap
    data = reselect(date, rows)
    counts = {k: len(data[k]) for k in ("deep", "main", "dip", "face")}

    m = re.search(r"-(\d{2})(\d{2})(\d{2})\.json$", snap_name)
    snap_time = f"{m.group(1)}:{m.group(2)}:{m.group(3)}" if m else slot_label
    md = assemble(date, slot_label, snap_name, snap_time, data)
    md_path = os.path.join(HF, f"竞价超预期+深水低开-{date}-{slot}刷新.md")
    html_path = os.path.join(HF, f"竞价超预期+深水低开-{date}-{slot}刷新.html")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    r = subprocess.run([CONVERTER_PY, CONVERTER, md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        log_file(date, f"{slot} HTML 转换失败：{r.stderr[-300:]}")
        return emit("wake", "convert_failed", slot=slot, err=r.stderr[-300:])

    subject = f"竞价超预期+深水低开·{slot_label}重选-{date}"
    if not send:
        return emit("silent", "dry_run_generated", slot=slot, md=md_path,
                    html=html_path, counts=counts, snapshot=snap_name, subject=subject)
    sp = subprocess.run(
        ["python3", os.path.join(HOME, "workspace/quant-tools/send_raw.py"),
         "--subject", subject, "--html", html_path, "--to", MAIL_TO],
        capture_output=True, text=True, timeout=300)
    if sp.returncode not in (0, 3):
        log_file(date, f"{slot} 发送失败 rc={sp.returncode}：{(sp.stderr or sp.stdout)[-300:]}")
        return emit("wake", "send_failed", slot=slot, rc=sp.returncode,
                    err=(sp.stderr or sp.stdout)[-300:])
    marker = {"date": date, "slot": slot, "sent_at": now_bj().strftime("%H:%M:%S"),
              "snapshot": snap_name, "counts": counts, "subject": subject,
              "dedup_intercepted": sp.returncode == 3}
    with open(os.path.join(marker_dir, f"surprise-refresh-sent-{date}-{slot}.json"),
              "w", encoding="utf-8") as f:
        json.dump(marker, f, ensure_ascii=False)
    log_file(date, f"{slot} 重选已发（快照 {snap_name}，计数 {counts}，"
                   f"防重拦截={sp.returncode == 3}）")
    return emit("silent", "sent", slot=slot, counts=counts, snapshot=snap_name)


def live(marker_dir):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from trade_calendar import is_trade_day
    now = now_bj()
    date = now.strftime("%Y-%m-%d")
    if not is_trade_day(date):
        return emit("silent", "not_trade_day", date=date)
    secs = now.hour * 3600 + now.minute * 60 + now.second
    for slot, label, ws, we in SLOTS:
        if ws <= secs <= we:
            if os.path.exists(os.path.join(marker_dir, f"surprise-refresh-sent-{date}-{slot}.json")):
                return emit("silent", "already_sent", slot=slot)
            snap_name = find_snapshot(date, ws, we)
            if not snap_name:
                return emit("silent", "waiting_snapshot", slot=slot)
            dry = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
            return generate(date, slot, label, snap_name, send=not dry,
                            marker_dir=marker_dir)
    return emit("silent", "outside_slots", time=now.strftime("%H:%M:%S"))


def main():
    ap = argparse.ArgumentParser(description="竞价超预期+深水低开 当时盘面重选")
    ap.add_argument("--live", action="store_true", help="钩子轮询模式")
    ap.add_argument("--date", help="干跑日期 YYYY-MM-DD")
    ap.add_argument("--slot", choices=[s[0] for s in SLOTS], help="干跑槽位")
    ap.add_argument("--snapshot", help="干跑快照文件名（snapshots/ 下）")
    ap.add_argument("--dry-run", action="store_true", help="只生成不发送、不写标记")
    ap.add_argument("--marker-dir", default=HF, help="已发标记目录（测试用）")
    args = ap.parse_args()
    if args.live:
        return live(args.marker_dir)
    if args.date and args.slot and args.snapshot:
        label = {s[0]: s[1] for s in SLOTS}[args.slot]
        return generate(args.date, args.slot, label, args.snapshot,
                        send=not args.dry_run, marker_dir=args.marker_dir)
    ap.error("--live 或 --date/--slot/--snapshot 三选一")


if __name__ == "__main__":
    sys.exit(main())
