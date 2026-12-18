#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
surprise_finalize.py -- 《竞价超预期+深水低开》脚本直发管线

把原先由 cron 执行体（LLM）通读素材包再写作的环节（2026-11-20 实测约 4分37秒）
改为纯脚本机械组装：只读当日已落盘素材，秒级生成与金标准同段序、同列集的报告。

只读输入（全部为已落盘文件，禁止现拉）：
  ~/workspace/goals/goal/hidden_files/auction-snapshot-<日期>.json  竞价快照（计数用）
  ~/workspace/goals/goal/hidden_files/auction-digest-<日期>.md     机械摘要（宽度/深水总数/超预期计数/大面点名）
  ~/workspace/goals/goal/hidden_files/auction-kit-<日期>.md        素材包（超预期草稿表/探底回升草稿表/深水草稿表/候选字段表）
  ~/workspace/goals/goal/hidden_files/auction-prep-<日期>.json     预备池（theme/concepts/ma5/universe）
  ~/workspace/market-data/base_info.json                           行业兜底
  ~/workspace/market-data/concept_map.json                         概念兜底

段序：标题 -> 数据时点说明 -> 一句话结论 -> 深水低开表（2026-11-27 用户定前置）
  -> 超预期平开/红开表 -> 超预期·探底回升表（2026-11-23 新增）
  -> 下一观察点 -> 大面逆势高开点名（2026-11-24 用户定放全文最后）
  （试验点名两桶 2026-11-23 定试验两周，2026-11-30 用户点名去掉，整段已删。）
表格列集：名称｜题材｜涨幅（现价）｜竞价较昨日｜连涨天数｜量比｜股东｜一句理由（不带代码列；题材列＝「题材/概念」合并，2026-12-18 用户定；
量比＝腾讯 f[49]、股东查本地股东池单位万，均 2026-12-18 用户定全报告加，取不到写未核）

深水展示选取（脚本定版规则，透明可复算）：
  kit 深水草稿（强势热门 + 竞价<=-4% + 竞价跌停已剔 + 深水跌幅下限门 <-8% 剔除，2026-11-26 定）内展示 6 只
  （2026-11-24 用户定，此前 8 只且常只剩 1~2 只）：
  1) 先按硬规则选：热度来源须含「昨额>=30」或「昨池」或「昨封」或「昨破」
     （强势热门硬证据），且昨涨幅 > -5%（昨大面续杀型剔除）；
  2) 不足 5 只时从草稿其余票按竞价额降序递补（续杀型排最后），凑满 5 只。
  注：金标准为执行体按方向身位人工取舍，与本规则的差异逐日由 --compare 输出。

市值门（2026-11-20 用户定）：总市值 <25 亿的票不进本报告——超预期主体、
超预期·探底回升（2026-11-23 起）、大面逆势高开点名、深水低开四段全适用。市值取 base_info.json 的
mktcap_yi（昨收口径、每晚更新）；数据缺失按剔除处理（口径从严），
剔除明细在运行状态输出里计数说明。深水段在草稿池层面先过滤，
展示 top8 由后面的合格票自然递补。

竞价涨幅上限门（2026-11-24 用户定）：主体/探底回升段竞价涨幅 ≥+5% 不进
竞价涨幅下限门（2026-11-25 用户定）：主体/探底回升段竞价涨幅 <+0.5% 不进（原 ≥-0.9% 口径作废）
（开太高已不是平开/红开超预期、没法博弈，与竞价正式名单涨幅闸同线）。
剔除明细在运行状态输出里计数说明。
（均线门 MA20/MA30 于 2026-11-24 当日定、当日取消：用户复核 2026-11-20
三只线下票后定「还是去掉吧」，不设均线门。）

用法：
  python3 surprise_finalize.py --date 2026-11-20 --dry-run [--compare]
  python3 surprise_finalize.py --date 2026-11-20 --send     （真发，本轮未启用）
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
HF = os.path.join(HOME, "workspace/goals/goal/hidden_files")
MD = os.path.join(HOME, "workspace/market-data")
PDFTOOLS = os.path.join(HOME, "workspace/pdf-tools")
CONVERTER_PY = os.path.join(PDFTOOLS, "venv/bin/python")
CONVERTER = os.path.join(PDFTOOLS, "md_to_html_email.py")
PREFLIGHT = os.path.join(PDFTOOLS, "preflight_check.py")
GMAIL_CLI = "/opt/hatch/bin/hatch_gws_cli"
GMAIL_ACCOUNT = "811dc851190c455c8d3770411a262be4"
MAIL_TO = "you@example.com"
DEEP_SHOW = 6  # 深水低开展示数（2026-11-26 用户定改 6 只；2026-11-24 曾定 5 只、此前 8）
CAP_MIN_YI = 25  # 市值门：总市值（亿）低于此值不进本报告（四段全适用）
AMT_MIN_YI = 0.8  # 昨额硬门（2026-12-02 用户定）：昨日成交额（亿）低于此值不进本报告（四段全适用）
CHG_CAP = 5.0  # 竞价涨幅上限：主体/探底回升段竞价涨幅 ≥+5% 不进（2026-11-24 用户定）
CHG_FLOOR = 0.5  # 竞价涨幅下限：主体/探底回升段竞价涨幅 <+0.5% 不进（2026-11-25 用户定「超预期低于0.5的不要了」；取代原 ≥-0.9% 口径，kit 草稿仍按 -0.9% 挖深、由本门收口）
DIP_DISPLAY_CAP = 12  # 探底回升展示上限：草稿深度 30 先过门、按昨收回点数序回填到此数
MAIN_CAP = 15  # 主体展示上限（staging-20261126）：三道门（市值/涨幅上限/涨幅下限）全过后按现行排序（回落点数降序）截断至此数

# concept_map 原始序位不是题材相关度序；先剔除风格/指数/资金类标签再取前 2 个，
# 与金标准（执行体按题材相关度人工挑 2 个）的差距见试跑差异清单。
CONCEPT_BLOCK = [
    "风格", "大盘", "小盘", "中盘", "权重股", "MSCI", "富时", "标准普尔",
    "沪股通", "深股通", "港股通", "融资融券", "基金", "QFII", "保险", "券商",
    "HS300", "上证", "深证", "中证", "深成", "创业板综", "证金", "百元股",
    "破发", "破净", "破增发", "预增", "预减", "扭亏", "首亏", "增持", "减仓",
    "增仓", "重仓", "新进", "高市盈率", "高市净率", "题材股", "趋势股",
    "反转股", "股权", "行业龙头", "东方财富热股", "昨日", "百日新高",
    "近期新高", "贬值受益", "长江三角", "西部大开发", "深圳特区", "自贸区", "央国企改革",
    "AH股", "连续亏损", "成长股", "价值股", "最近多板", "外资背景",
]


def die(msg):
    print(f"[surprise_finalize] 失败：{msg}")
    sys.exit(1)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def fmt_pct(v, digits=2):
    return f"{v:+.{digits}f}%"


def fmt_price(v):
    return f"{v:.2f}"


# ---------------- 素材解析 ----------------

def parse_kit(path):
    """解析 auction-kit：头部计数、候选字段表（5日线）、超预期草稿、探底回升草稿、深水草稿。"""
    text = open(path, encoding="utf-8").read()
    kit = {"main": [], "dip": [], "deep_draft": [], "ma5": {}, "counts": None,
           "directions": []}
    m = re.search(r"kit 超预期计数（主体 (\d+) / 次要 (\d+) / 并集 (\d+)）", text)
    if not m:
        # 兜底：从超预期草稿段标题取三数（该标题恒含三数、格式稳定）
        m = re.search(r"主体=昨高点大跳水 (\d+) 只；次要旧口径独有 (\d+) 只（旧口径合计 \d+ 只）；并集 (\d+) 只", text)
    if m:
        kit["counts"] = tuple(int(x) for x in m.groups())
    section = None
    for line in text.splitlines():
        if line.startswith("## "):
            if "候选机械字段" in line:
                section = "fields"
            elif "深水低开草稿" in line:
                section = "deep"
                mm = re.search(r"共 (\d+) 只", line)
                kit["deep_total"] = int(mm.group(1)) if mm else None
            elif "竞价方向汇总" in line:
                section = "dir"
            elif "超预期平开/红开草稿" in line:
                section = "super"
            elif "探底回升草稿" in line:
                section = "dip"
                mm = re.search(r"共 (\d+) 只", line)
                kit["dip_total"] = int(mm.group(1)) if mm else None
            else:
                section = None
            continue
        if not line.startswith("|") or "---" in line or "名称" in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if section == "dir" and len(cells) >= 6 and cells[0] != "方向":
            try:
                kit["directions"].append({
                    "name": cells[0], "n": int(cells[1]),
                    "red_rate": float(cells[2].rstrip("%")),
                    "leaders": int(cells[3]),
                    "amount_yi": float(cells[4])})
            except (ValueError, IndexError):
                pass
            continue
        nm = re.match(r"(.+?)\s+(\d{6})$", cells[0])
        if not nm:
            continue
        name, code = re.sub(r"\s+", "", nm.group(1)), nm.group(2)
        try:
            if section == "fields" and len(cells) >= 10:
                kit["ma5"][code] = float(cells[6])
            elif section == "super" and len(cells) >= 8:
                src = cells[7]
                row = {
                    "name": name, "code": code,
                    "price": float(cells[1]), "chg": float(cells[2].rstrip("%")),
                    "amt": float(cells[3]),
                    "vr": None if cells[4] in ("—", "-", "") else float(cells[4].rstrip("%")),
                    "streak": int(cells[5]), "ychg": float(cells[6].rstrip("%")),
                    "src": src, "main": src.startswith("主体"),
                }
                sm = re.search(r"振幅([\d.]+)%/开([+-][\d.]+)%/最高([+-][\d.]+)%/回落([\d.]+)个百分点", src)
                if sm:
                    row.update({"amp": float(sm.group(1)), "open_pct": float(sm.group(2)),
                                "high_pct": float(sm.group(3)), "pullback": float(sm.group(4))})
                if row["main"]:
                    kit["main"].append(row)
            elif section == "dip" and len(cells) >= 8:
                src = cells[7]
                row = {
                    "name": name, "code": code,
                    "price": float(cells[1]), "chg": float(cells[2].rstrip("%")),
                    "amt": float(cells[3]),
                    "vr": None if cells[4] in ("—", "-", "") else float(cells[4].rstrip("%")),
                    "streak": int(cells[5]), "ychg": float(cells[6].rstrip("%")),
                    "src": src,
                }
                sm = re.search(r"振幅([\d.]+)%/开([+-][\d.]+)%/最低([+-][\d.]+)%/收回([\d.]+)个百分点", src)
                if sm:
                    row.update({"amp": float(sm.group(1)), "open_pct": float(sm.group(2)),
                                "low_pct": float(sm.group(3)), "recovery": float(sm.group(4))})
                kit["dip"].append(row)
            elif section == "deep" and len(cells) >= 8:
                kit["deep_draft"].append({
                    "name": name, "code": code,
                    "price": float(cells[1]), "chg": float(cells[2].rstrip("%")),
                    "amt": float(cells[3]),
                    "vr": None if cells[4] in ("—", "-", "") else float(cells[4].rstrip("%")),
                    "streak": int(cells[5]), "ychg": float(cells[6].rstrip("%")),
                    "heat": cells[7],
                })
        except (ValueError, IndexError):
            continue
    return kit


def parse_digest(path):
    """解析 auction-digest：宽度、深水总数、超预期计数、大面逆势高开点名。"""
    text = open(path, encoding="utf-8").read()
    d = {"face": []}
    m = re.search(r"上涨 (\d+)、下跌 (\d+)", text)
    if m:
        d["up"], d["down"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"## 深水低开 ≤-4%（竞价跌停已剔，共 (\d+) 只", text)
    if m:
        d["deep_total"] = int(m.group(1))
    m = re.search(r"后主体 (\d+) 只、次要 (\d+) 只、并集 (\d+) 只", text)
    if m:
        d["super_counts"] = tuple(int(x) for x in m.groups())
    m = re.search(r"## 大面逆势高开点名（昨收≤-5%、今日竞价≥\+1\.5%，共 (\d+) 只）\n(.+)", text)
    if m:
        d["face_total"] = int(m.group(1))
        for part in m.group(2).split("；"):
            em = re.match(r"(.+?) (\d{6}) 昨收([+-][\d.]+)% 竞价([+-][\d.]+)% 额([\d.]+)亿", part.strip())
            if em:
                d["face"].append({"name": em.group(1), "code": em.group(2),
                                   "ychg": float(em.group(3)), "chg": float(em.group(4)),
                                   "amt": float(em.group(5))})
    return d


# ---------------- 字段补全 ----------------

def board_limit(code):
    if code.startswith(("688", "689", "300", "301")):
        return 19.6
    if code.startswith(("920", "8", "4")):
        return 29.4
    return 9.8


def clean_theme(theme):
    return re.sub(r"[ⅡⅢ]+$", "", theme or "")


def pick_concepts(concepts, theme):
    out = []
    for c in concepts or []:
        if any(b in c for b in CONCEPT_BLOCK):
            continue
        if c == theme or c in out:
            continue
        out.append(c)
        if len(out) >= 2:
            break
    return "、".join(out) if out else "未核"


def enrich(row, prep_cands, base_info, concept_map):
    cand = prep_cands.get(row["code"], {})
    info = base_info.get(row["code"], {})
    row["theme"] = clean_theme(cand.get("theme") or info.get("industry") or "") or "未核"
    concepts = cand.get("concepts") or concept_map.get(row["code"], [])
    row["concepts"] = pick_concepts(concepts, row["theme"])
    row["all_concepts"] = [c for c in concepts if not any(b in c for b in CONCEPT_BLOCK)]
    if cand.get("ma5"):
        row["ma5"] = cand["ma5"]
    return row


def vr_text(vr):
    if vr is None:
        return "未核"
    if vr > 0:
        return f"放量 {vr:+.0f}%"
    if vr < 0:
        return f"缩量 {vr:.0f}%"
    return "持平"


def support_price(row):
    """深水触发/证伪位：竞价价在 5 日线上方且距离 <=5% 时用 5 日线，否则竞价价向下取整。"""
    price, ma5 = row["price"], row.get("ma5")
    if ma5 and price > ma5 and price / ma5 - 1 <= 0.05:
        return ma5, True
    return float(math.floor(price)), False


# ---------------- 选取与理由 ----------------

def cap_gate(rows, base_info, section, stats):
    """市值门（2026-11-20 用户定）：总市值 <25 亿不进本报告，主体/点名/深水三段全适用。
    市值取 base_info.mktcap_yi（昨收口径）；数据缺失按剔除处理（口径从严），
    剔除明细计入 stats 供状态输出说明。深水段在草稿池层面过滤，
    select_deep 的排序 top8 自然递补。"""
    kept = []
    for r in rows:
        cap = (base_info.get(r["code"]) or {}).get("mktcap_yi")
        if cap is None:
            stats["missing"].append((section, r["name"]))
            continue
        if cap < CAP_MIN_YI:
            stats["below"].append((section, r["name"], cap))
            continue
        kept.append(r)
    return kept


def amt_gate(rows, amt_map, section, stats):
    """昨日成交额硬门（2026-12-02 用户定）：昨日成交额 <8000万元不进本报告，
    主体/探底回升/深水/点名四段全适用。数据走共享 helper
    market_data.prev_amount_map（close 快照 amount_yi）；缺失按剔除处理。"""
    kept = []
    for r in rows:
        amt = amt_map.get(str(r["code"]).zfill(6))
        if amt is None:
            stats["missing"].append((section, r["name"]))
            continue
        if amt < AMT_MIN_YI:
            stats["below"].append((section, r["name"], amt))
            continue
        kept.append(r)
    return kept


def chg_cap_gate(rows, section, stats):
    """竞价涨幅上限门（2026-11-24 用户定「开这个高就不要出现在名单了」）：主体/探底回升段
    竞价涨幅 ≥+5% 剔除——开太高已不是平开/红开超预期、没法博弈，与竞价正式名单涨幅闸同线。"""
    kept = []
    for r in rows:
        if r.get("chg") is not None and r["chg"] >= CHG_CAP:
            stats["above"].append((section, r["name"], r["chg"]))
            continue
        kept.append(r)
    return kept


def chg_floor_gate(rows, section, stats):
    """竞价涨幅下限门（2026-11-25 用户定「超预期低于0.5的不要了」）：主体/探底回升段
    竞价涨幅 <+0.5% 剔除——平开偏弱与负开不再算超预期（原口径 ≥-0.9% 作废）。
    深水低开段（定义即深水低开）不适用。"""
    kept = []
    for r in rows:
        if r.get("chg") is not None and r["chg"] < CHG_FLOOR:
            stats["below"].append((section, r["name"], r["chg"]))
            continue
        kept.append(r)
    return kept


DEEP_FLOOR = -8.0  # 深水低开竞价跌幅下限（2026-11-26 用户定「超过-8的不要出现在深水低开了」）


def deep_floor_gate(rows, stats):
    """深水低开跌幅下限门（2026-11-26 用户定）：竞价涨幅 <-8% 剔除——深过 8 个点
    已不是错杀/获利回吐的深水，是续杀/崩坏，不进深水低开段。草稿池层面过滤，
    select_deep 的递补自然补位；竞价跌停剔除（板限×0.98）仍在 kit 侧先生效。"""
    kept = []
    for r in rows:
        if r.get("chg") is not None and r["chg"] < DEEP_FLOOR:
            stats["below"].append((r["name"], r["chg"]))
            continue
        kept.append(r)
    return kept


def select_deep(draft):
    """深水展示 6 只（2026-11-26 用户定；此前 5 只）：先按硬规则选（热度须含昨额≥30/昨池/昨封/昨破
    且昨涨幅 >-5%），不足 5 只时从草稿其余票按竞价额递补（昨大面续杀型排最后），
    凑满 5 只；草稿本身不足 5 只则有几只显示几只。"""
    primary, rest = [], []
    for r in draft:
        heat = r["heat"]
        if any(k in heat for k in ("昨额≥30", "昨池", "昨封", "昨破")) and r["ychg"] > -5:
            primary.append(r)
        else:
            rest.append(r)
    primary.sort(key=lambda r: -r["amt"])
    rest.sort(key=lambda r: (r["ychg"] <= -5, -r["amt"]))
    return (primary + rest)[:DEEP_SHOW]


def main_reason(r, rank):
    s = (f"昨振幅 {r.get('amp', 0):.2f}%、盘中最高 {fmt_pct(r.get('high_pct', 0))} 后回落 "
         f"{r.get('pullback', 0):.2f} 个百分点收 {fmt_pct(r['ychg'])}，今竞价 {fmt_pct(r['chg'])}")
    if rank == 0:
        s += "，主体里回落幅度第一"
    if r["vr"] is not None and r["vr"] > 0:
        s += f"，且放量 {r['vr']:+.0f}%"
    if r["amt"] < 0.05 and r["chg"] != 0:
        s += f"；但竞价额仅 {r['amt']:.2f} 亿，量能弱，只看开盘能否放量站稳 {fmt_price(r['price'])}"
    elif r["chg"] > 0:
        s += "，本该低开补跌却反核，只博弈日内修复"
    elif r["chg"] == 0:
        s += "，平开不跌即超预期，只看开盘放量方向"
    else:
        s += "，未补跌即超预期，只博弈日内修复"
    s += (f"；触发：开盘守住竞价价 {fmt_price(r['price'])} 放量站稳才看，"
          f"证伪：跌破 {fmt_price(r['price'])}")
    return s


def dip_reason(r):
    s = (f"昨振幅 {r.get('amp', 0):.2f}%、盘中最低 {fmt_pct(r.get('low_pct', 0))} 后收回收回 "
         f"{r.get('recovery', 0):.2f} 个百分点收 {fmt_pct(r['ychg'])}，今竞价 {fmt_pct(r['chg'])}")
    if r["vr"] is not None and r["vr"] > 0:
        s += f"，且放量 {r['vr']:+.0f}%"
    if r["amt"] < 0.05 and r["chg"] != 0:
        s += f"；但竞价额仅 {r['amt']:.2f} 亿，量能弱，只看开盘能否放量站稳 {fmt_price(r['price'])}"
    elif r["chg"] > 0:
        s += "，深水探底已被买回、今红开确认，只博弈日内延续"
    elif r["chg"] == 0:
        s += "，平开不跌即超预期，只看开盘放量方向"
    else:
        s += "，未补跌即超预期，只博弈日内延续"
    s += (f"；触发：开盘守住竞价价 {fmt_price(r['price'])} 放量站稳才看，"
          f"证伪：跌破 {fmt_price(r['price'])}")
    return s


def deep_reason(r):
    sup, on_ma5 = support_price(r)
    r["support"] = sup
    head = f"昨 {fmt_pct(r['ychg'])} 今跟随方向低开，竞价额 {r['amt']:.2f} 亿（热度：{r['heat']}）"
    if on_ma5:
        return (f"{head}，竞价价仍在 5 日线 {fmt_price(sup)} 上方；"
                f"触发：守住 {fmt_price(sup)} 企稳，证伪：跌破 {fmt_price(sup)}")
    return (f"{head}；触发：回踩 {fmt_price(sup)} 企稳才看，证伪：跌破 {fmt_price(sup)}")


def regime_flag(date, digest):
    """下跌中途环境标记（2026-11-24 用户定：只提示、不删名单）：上证连跌
    ≥2 日、最近 3 个交易日未见冰点（收盘上涨占比 ≤10% 或上证单日 ≤-2%）、
    且今日竞价本身不是冰点竞价（竞价红盘率 ≤10% 时属本报告主场、不标记）
    时返回提示语，否则返回空串。本报告逆势逻辑在下跌中途历史最弱
    （2026-11-16 同类环境正式名单平均 -4.5%），冰点日反而最强。"""
    try:
        with open(os.path.join(MD, "qfq5y", "indices", "000001.json"),
                  encoding="utf-8") as f:
            bars = json.load(f)
        rows = sorted(bars if isinstance(bars, list) else bars.get("rows", []),
                      key=lambda r: r["date"])
        prev = [r for r in rows if r["date"] < date]
        if len(prev) < 3:
            return ""
        chgs = [(prev[i]["close"] / prev[i - 1]["close"] - 1) * 100
                for i in range(1, len(prev))]
        if not (chgs[-1] < 0 and chgs[-2] < 0):
            return ""
        for b, c in zip(prev[-3:], chgs[-3:]):
            if c <= -2.0:
                return ""
            try:
                with open(os.path.join(MD, "snapshots", f"close-{b['date']}.json"),
                          encoding="utf-8") as f:
                    snap = json.load(f)
                sr = snap.get("rows", snap) if isinstance(snap, dict) else snap
                valid = [r for r in sr if r.get("prev_close")]
                if valid and sum(1 for r in valid if r["close"] > r["prev_close"]) / len(valid) <= 0.10:
                    return ""
            except (OSError, ValueError, KeyError, TypeError):
                pass
        up, down = digest.get("up"), digest.get("down")
        if up is not None and down and up / (up + down) <= 0.10:
            return ""
        return ("⚠ 环境标记：下跌中途——指数连跌且未见冰点，本报告在此环境下历史最弱"
                "（2026-11-16 同类环境正式名单平均 -4.5%），名单照常给出，参与与否自酌。")
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return ""


def env_label(date):
    """竞价环境档位（2026-12-10 用户定加）：竞价定格后按全场竞价红盘率
    与竞价均涨分档，提示深水段当日预期，只提示、不删名单。依据近 20 个
    交易日深水展示名单当日均收（竞价价→当日收盘）：
    真修复（红盘率≥55% 且均涨≥+0.35%）6 天均收全正、平均约 +6%；
    冰点竞价（红盘率<15%）6 天 5 正、平均 +1.73%；
    假修复（红盘率≥40% 但均涨<+0.35%）温和高开无增量资金、均收为负，
    高开低走最易杀深水；其余退潮延续均收为负。
    大高开（均涨≥+0.9%）样本仅 2 天且深水均收 +5% 以上，单独提示
    高开低走风险、不直接归修复。refresh 版同口径复制此函数，改阈值两处同步。"""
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


def load_prev_zt_codes(date):
    """昨日涨停池代码集（东财池日档）：取 pools/zt-*.json 中日期早于当日的最新一份。"""
    import glob as _glob
    files = sorted(_glob.glob(os.path.join(MD, "pools", "zt-*.json")))
    prev = [f for f in files if os.path.basename(f)[3:13] < date]
    if not prev:
        return set()
    try:
        with open(prev[-1], encoding="utf-8") as f:
            d = json.load(f)
        return {str(r.get("code")) for r in d.get("pool", []) if r.get("code")}
    except Exception:
        return set()


def load_zb_codes(rows, date):
    """昨日炸板代码集（2026-11-24 用户定：单独提示）：昨日最高涨幅摸到板限
    （≥板限-0.5 点）但收盘没封住（<板限-0.5 点）。板限主板 10/双创 20/
    北交所 30。本地主档现算，读不到的从严不标。"""
    out = set()
    for r in rows:
        code = r.get("code")
        if not code:
            continue
        lim = 20.0 if code.startswith(("30", "68")) else 30.0 if code.startswith(("92", "8")) else 10.0
        try:
            with open(os.path.join(MD, "qfq5y", f"{code}.json"), encoding="utf-8") as f:
                bars = json.load(f)
            rs = sorted(bars if isinstance(bars, list) else bars.get("rows", []),
                        key=lambda b: b["date"])
            prev = [b for b in rs if b["date"] < date]
            if len(prev) < 2:
                continue
            y, pc = prev[-1], prev[-2]["close"]
            hi = (y["high"] / pc - 1) * 100
            cl = (y["close"] / pc - 1) * 100
            if hi >= lim - 0.5 and cl < lim - 0.5:
                out.add(code)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


_LB_CACHE = {}


def liangbi_of(codes):
    """量比批量取数（腾讯 f[49]，缓存合并）；取不到的代码不在返回 dict，写未核。"""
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


def table(rows, reason_fn, zt_codes=frozenset(), zb_codes=frozenset()):
    lb_map = liangbi_of([r.get("code") for r in rows])
    try:
        sys.path.insert(0, os.path.join(HOME, "workspace/quant-tools"))
        from market_data import holder_label, theme_label
    except Exception:
        holder_label = lambda _c: "未核"
        theme_label = lambda t, c: t or c or "—"
    lines = ["| 名称 | 题材 | 涨幅（现价） | 竞价较昨日 | 连涨天数 | 量比 | 股东 | 一句理由 |",
             "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows):
        if r.get("code") in zt_codes:
            streak = f"{r['streak']}（昨日涨停）"
        elif r.get("code") in zb_codes:
            streak = f"{r['streak']}（昨日炸板）"
        else:
            streak = f"{r['streak']}"
        lines.append(
            f"| {r['name']} | {theme_label(r['theme'], r['concepts'])} | "
            f"{fmt_pct(r['chg'])}（{fmt_price(r['price'])}） | {vr_text(r['vr'])} | "
            f"{streak} | {f'{lb_map[r['code']]:.2f}' if lb_map.get(r.get('code')) else '未核'} | "
            f"{holder_label(r.get('code'))} | "
            f"{reason_fn(r, i) if reason_fn is main_reason else reason_fn(r)} |")
    return "\n".join(lines)


# ---------------- 组装 ----------------

def assemble(date, kit, digest, snap_rows, universe):
    main = kit["main"]
    dip = kit.get("dip", [])
    deep = select_deep(kit["deep_draft"])
    for r in deep:
        r["support"], _ = support_price(r)
    face = digest.get("face", [])
    zt_codes = load_prev_zt_codes(date)
    zb_codes = load_zb_codes(main + dip, date)

    # 深水方向：入选深水票过滤后概念的最高频者，其次题材
    from collections import Counter
    cc = Counter()
    for r in deep:
        cc.update(r.get("all_concepts", []))
    tc = Counter(r["theme"] for r in deep if r["theme"] != "未核")
    direction = cc.most_common(1)[0][0] if cc and cc.most_common(1)[0][1] >= 2 else (
        tc.most_common(1)[0][0] if tc else "深水方向")

    # 数据时点说明与计数对平
    kc, dc = kit.get("counts"), digest.get("super_counts")
    if kc and dc and kc == dc:
        reconcile = (f"脚本对平：素材包与摘要计数一致（超预期主体 {kc[0]} 只、次要 {kc[1]} 只），异常 0 只。")
    elif kc and dc:
        reconcile = (f"计数旗标：素材包主体 {kc[0]}/次要 {kc[1]} 与摘要主体 {dc[0]}/次要 {dc[1]} "
                     f"不一致，按素材包口径取数，异常 {abs(kc[0] - dc[0]) + abs(kc[1] - dc[1])} 只。")
    else:
        reconcile = "计数旗标：素材包或摘要计数缺失，按素材包草稿取数。"
    note = (f"> 数据时点：{date} 09:25 竞价定格（快照 {snap_rows} 行，全市场 {universe} 只，覆盖完整）。"
            f"本报告只做提示观察、只博弈日内不过夜，个股不进正式名单。{reconcile}")

    # 一句话结论
    m1 = main[0] if main else None
    f1 = face[0] if face else None
    up, down = digest.get("up"), digest.get("down")
    if up is not None and down is not None and down > up * 5:
        breadth = f"全场下跌 {down} 只对上涨 {up} 只，今日主线是退潮不是修复"
    elif up is not None and down is not None and up > down:
        breadth = f"全场上涨 {up} 只对下跌 {down} 只，今日看修复扩散"
    else:
        breadth = "今日先看分歧方向"
    # 方向锚定（2026-12-02 用户定）：结论第一句先锚方向——点名素材包
    # 「竞价方向汇总（合并口径）」段的最强 1–2 个方向（领涨家数＋红盘率），
    # 再点个股；点名个股凡属锚定方向者表述挂回方向。方向数据只用素材包
    # 汇总段，合并表走共享层 market_data.DIRECTION_MERGE，不另算一套。
    anchor_dirs = (kit.get("directions") or [])[:2]
    def dir_of(row):
        try:
            import market_data as _md
            _merge = _md.DIRECTION_MERGE
        except Exception:
            return None
        cs = set(row.get("all_concepts", []))
        for d in anchor_dirs:
            if cs.intersection(_merge.get(d["name"], [])):
                return d["name"]
        return None
    concl = []
    if anchor_dirs:
        a1 = anchor_dirs[0]
        _s = (f"今日竞价最强方向在=={a1['name']}==（领涨 {a1['leaders']} 只、"
              f"红盘率 {a1['red_rate']:.0f}%、竞价额 {a1['amount_yi']:.2f} 亿）")
        if len(anchor_dirs) > 1:
            a2 = anchor_dirs[1]
            _s += (f"，其次=={a2['name']}==（领涨 {a2['leaders']} 只、"
                   f"红盘率 {a2['red_rate']:.0f}%）")
        concl.append(_s)
    if m1:
        _d1 = dir_of(m1)
        _tag = f"（{_d1}方向）" if _d1 else ""
        concl.append(
            f"今天竞价最大的预期差在=={m1['name']}=={_tag}：昨盘中冲高 {fmt_pct(m1.get('high_pct', 0))} 后跳水收 "
            f"{fmt_pct(m1['ychg'])}，回落 {m1.get('pullback', 0):.2f} 个百分点，本该低开补跌，今竞价反核 {fmt_pct(m1['chg'])}")
    if f1:
        sealed = "，已封涨停" if f1["chg"] >= board_limit(f1["code"]) else ""
        _df = dir_of(f1)
        if _df:
            concl.append(f"=={f1['name']}==昨收 {fmt_pct(f1['ychg'])}，今竞价 {fmt_pct(f1['chg'])}{sealed}，是{_df}方向大面反核之首")
        else:
            concl.append(f"=={f1['name']}==昨收 {fmt_pct(f1['ychg'])}，今竞价 {fmt_pct(f1['chg'])}{sealed}，是大面逆势高开之首")
    if deep:
        concl.append(f"与此同时=={direction}整排深水==，{'、'.join(r['name'] for r in deep[:2])}竞价额前排齐跌，{breadth}")
    conclusion = "；".join(concl) + "。"

    # 大面点名段（2026-12-08 用户定改表格，原散文罗列难读）
    face_lines = []
    if face:
        face_lines.append(
            f"昨日收盘 ≤-5% 且今日竞价 ≥+1.5%，全场共 {len(face)} 只，按竞价涨幅降序。")
        face_lines.append("")
        face_lines.append("| 名称 | 方向 | 昨收 | 今竞价 | 竞价额（亿） |")
        face_lines.append("|---|---|---|---|---|")
        for f in face:
            face_lines.append(
                f"| {f['name']} | {dir_of(f) or '—'} | {fmt_pct(f['ychg'])} | "
                f"{fmt_pct(f['chg'])} | {f['amt']:.2f} |")
        face_lines.append("")
        face_lines.append("只点名、不进正式，盘中参与须被某条线独立选出。")
    else:
        face_lines.append("昨日收盘 ≤-5% 且今日竞价 ≥+1.5% 的个股：无。")

    # 探底回升段
    dip_intro = (f"昨深水探底收回（振幅 >8%、盘中最低 ≤-7%、收盘较最低收回 ≥4 个百分点），"
                 f"今竞价 ≥-0.9%且不缩量，共 {kit.get('dip_total', '未核')} 只，"
                 f"本段展示 {len(dip)} 只（按昨收回点数降序）。")
    dip_section = (dip_intro + "\n\n" + table(dip, dip_reason, zt_codes, zb_codes)) if dip else "昨日无探底回升形态、今日竞价达标的个股：无。"

    # 深水段
    deep_intro = (f"竞价 ≤-4% 且竞价跌停已剔，全场 {digest.get('deep_total', '未核')} 只；"
                  f"强势热门草稿 {kit.get('deep_total', '未核')} 只，本段展示 {len(deep)} 只（按竞价额降序）。")

    # 下一观察点
    watch = []
    if m1 and f1:
        watch.append(f"①{m1['name']}能否放量站稳 {fmt_price(m1['price'])}、{f1['name']}能否守住涨停，守不住则超预期证伪、日内放弃")
    elif m1:
        watch.append(f"①{m1['name']}能否放量站稳 {fmt_price(m1['price'])}，守不住则超预期证伪、日内放弃")
    if deep:
        sup_first = deep[0].get("support") or support_price(deep[0])[0]
        ma5_row = next((r for r in deep if r.get("support") == r.get("ma5")), None)
        second = ma5_row or (deep[1] if len(deep) > 1 else deep[0])
        sup_second = second.get("support") or support_price(second)[0]
        watch.append(f"②{direction}深水票有没有承接（{deep[0]['name']}守 {fmt_price(sup_first)}、"
                     f"{second['name']}守 {fmt_price(sup_second)}），有承接看方向止跌、无承接只记录不动")
    if len(face) >= 2:
        watch.append(f"③{face[1]['name']} {fmt_pct(face[1]['chg'])} 能否放量延续，放量延续看大面修复扩散")
    elif main and len(main) >= 2:
        watch.append(f"③{main[1]['name']} {fmt_pct(main[1]['chg'])} 能否放量延续，放量延续看超预期扩散")
    watch_text = "开盘后看三件：" + "；".join(watch) + "。" if watch else "开盘后先看主体与深水方向的承接情况再定。"

    flag = regime_flag(date, digest)
    _snap_p = os.path.join(HF, f"auction-snapshot-{date}.json")
    # 2026-11-27 修：落盘戳钉死 Asia/Shanghai 换算，不随运行环境 TZ 漂移
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI
    _stamp = (_dt.fromtimestamp(os.path.getmtime(_snap_p), _ZI("Asia/Shanghai")).strftime("%H:%M:%S")
              if os.path.exists(_snap_p) else "?")
    md = "\n\n".join([
        f"# 竞价超预期+深水低开-{date}",
        f"> 竞价快照：09:25 定格（落盘 {_stamp}）",
        note,
        *([f"> {env}"] if (env := env_label(date)) else []),
        *([f"> {flag}"] if flag else []),
        "## 一句话结论\n\n" + conclusion,
        # 深水低开前置（2026-11-27 用户定：紧跟结论、排在主体之前）
        "## 深水低开\n\n" + deep_intro + "\n\n" + table(deep, deep_reason, zt_codes),
        "## 超预期平开/红开\n\n" + table(main, main_reason, zt_codes, zb_codes),
        "## 超预期·探底回升\n\n" + dip_section,
        "## 下一观察点\n\n" + watch_text,
        # 大面逆势高开点名放全文最后（2026-11-24 用户定「这个放最后」）
        "## 大面逆势高开点名\n\n" + "\n".join(face_lines),
    ]) + "\n"
    return md, {"regime": flag,
                "main": [r["name"] for r in main], "dip": [r["name"] for r in dip],
                "face": [f["name"] for f in face],
                "deep": [r["name"] for r in deep]}


# ---------------- 转换 / 自检 / 发送 ----------------

def convert(md_path, html_path):
    r = subprocess.run([CONVERTER_PY, CONVERTER, md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        die(f"HTML 转换失败：{r.stderr[-500:]}")
    return html_path


def preflight(md_path):
    r = subprocess.run([CONVERTER_PY, PREFLIGHT, "--type", "auction", md_path],
                       capture_output=True, text=True, timeout=120)
    return r.returncode, (r.stdout + r.stderr).strip()


def send_report(html_path, date):
    """发送路径（现行路子：Gmail 正文直发、无附件）。仅 --send 时调用，本轮不调用。"""
    with open(html_path, encoding="utf-8") as f:
        html = f.read()
    r = subprocess.run([GMAIL_CLI, "gmail", "+send", "--account", GMAIL_ACCOUNT,
                        "--to", MAIL_TO, "--subject", f"竞价超预期+深水低开-{date}",
                        "--body", html, "--html"],
                       capture_output=True, text=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def parse_gold_names(md_path):
    """从金标准 md 抽四段名单（主体表/探底回升表/点名段/深水表），供 --compare 对表。"""
    text = open(md_path, encoding="utf-8").read()
    out = {"main": [], "dip": [], "face": [], "deep": []}
    section = None
    for line in text.splitlines():
        if line.startswith("## "):
            section = {"超预期平开/红开": "main", "超预期·探底回升": "dip",
                       "大面逆势高开点名": "face",
                       "深水低开": "deep"}.get(line[3:].strip(), None)
            continue
        if section in ("main", "dip", "deep") and line.startswith("|") and "名称" not in line and "---" not in line:
            out[section].append(line.strip().strip("|").split("|")[0].strip())
        elif section == "face":
            # 新表格格式（2026-12-08 起）取首列名称；旧散文格式取加粗名，兼容两种
            if line.startswith("|") and "名称" not in line and "---" not in line:
                out["face"].append(line.strip().strip("|").split("|")[0].strip())
            else:
                out["face"] += re.findall(r"\*\*(.+?)\*\*", line)
    return out


def main():
    t0 = time.time()
    ap = argparse.ArgumentParser(description="竞价超预期+深水低开 脚本直发管线")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true", help="只生成 -scripted 产物，不发送")
    ap.add_argument("--send", action="store_true", help="生成正式产物并真发邮件（慎用）")
    ap.add_argument("--compare", action="store_true", help="与金标准成品逐段对表")
    args = ap.parse_args()
    date = args.date

    snap_path = os.path.join(HF, f"auction-snapshot-{date}.json")
    digest_path = os.path.join(HF, f"auction-digest-{date}.md")
    kit_path = os.path.join(HF, f"auction-kit-{date}.md")
    prep_path = os.path.join(HF, f"auction-prep-{date}.json")
    for p in (snap_path, digest_path, kit_path):
        if not os.path.exists(p):
            die(f"素材缺失：{p}")

    snap = load_json(snap_path)
    snap_rows = len(snap) if isinstance(snap, list) else len(snap.get("rows", []))
    kit = parse_kit(kit_path)
    digest = parse_digest(digest_path)
    prep = load_json(prep_path) if os.path.exists(prep_path) else {}
    prep_cands = prep.get("candidates", {})
    universe = prep.get("universe_count", snap_rows)
    base_info = load_json(os.path.join(MD, "base_info.json"))
    cm_raw = load_json(os.path.join(MD, "concept_map.json"))
    concept_map = cm_raw.get("map", cm_raw)

    for r in kit["main"]:
        enrich(r, prep_cands, base_info, concept_map)
        if r["code"] in kit["ma5"]:
            r.setdefault("ma5", kit["ma5"][r["code"]])
    for r in kit["dip"]:
        enrich(r, prep_cands, base_info, concept_map)
        if r["code"] in kit["ma5"]:
            r.setdefault("ma5", kit["ma5"][r["code"]])
    for r in digest.get("face", []):
        r["all_concepts"] = [c for c in concept_map.get(r["code"], [])
                             if not any(b in c for b in CONCEPT_BLOCK)]
    deep_all = [enrich(r, prep_cands, base_info, concept_map) for r in kit["deep_draft"]]
    for r in deep_all:
        if r["code"] in kit["ma5"]:
            r.setdefault("ma5", kit["ma5"][r["code"]])
    kit["deep_draft"] = deep_all

    # 市值门（2026-11-20 用户定）：四段选取前统一过滤，总市值 <25 亿剔除
    cap_stats = {"below": [], "missing": []}
    kit["main"] = cap_gate(kit["main"], base_info, "主体", cap_stats)
    kit["dip"] = cap_gate(kit["dip"], base_info, "探底回升", cap_stats)
    kit["deep_draft"] = cap_gate(kit["deep_draft"], base_info, "深水草稿", cap_stats)
    digest["face"] = cap_gate(digest.get("face", []), base_info, "点名", cap_stats)

    # 昨额硬门（2026-12-02 用户定）：四段统一过滤，昨日成交额 <8000万剔除
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import market_data as _md
    amt_map = _md.prev_amount_map(date)
    amt_stats = {"below": [], "missing": []}
    kit["main"] = amt_gate(kit["main"], amt_map, "主体", amt_stats)
    kit["dip"] = amt_gate(kit["dip"], amt_map, "探底回升", amt_stats)
    kit["deep_draft"] = amt_gate(kit["deep_draft"], amt_map, "深水草稿", amt_stats)
    digest["face"] = amt_gate(digest.get("face", []), amt_map, "点名", amt_stats)

    # 深水低开跌幅下限门（2026-11-26 用户定）：竞价 <-8% 剔除
    deep_floor_stats = {"below": []}
    kit["deep_draft"] = deep_floor_gate(kit["deep_draft"], deep_floor_stats)

    # 竞价涨幅上限门（2026-11-24 用户定）：主体/探底回升段竞价 ≥+5% 剔除
    chg_stats = {"above": []}
    kit["main"] = chg_cap_gate(kit["main"], "主体", chg_stats)
    kit["dip"] = chg_cap_gate(kit["dip"], "探底回升", chg_stats)

    # 竞价涨幅下限门（2026-11-25 用户定）：主体/探底回升段竞价 <+0.5% 剔除
    floor_stats = {"below": []}
    kit["main"] = chg_floor_gate(kit["main"], "主体", floor_stats)
    kit["dip"] = chg_floor_gate(kit["dip"], "探底回升", floor_stats)

    # 回填（2026-11-24 用户定「多选点，筛完要不没了」）：探底草稿已挖深到 30，
    # 全部过滤门过完后按原序（昨收回点数降序）取展示上限，门剔掉的由后面递补。
    kit["dip"] = kit["dip"][:DIP_DISPLAY_CAP]

    # 主体 15 上限（staging-20261126）：全部过滤门过完之后按现行排序截断
    main_truncated = []
    if len(kit["main"]) > MAIN_CAP:
        main_truncated = kit["main"][MAIN_CAP:]
        kit["main"] = kit["main"][:MAIN_CAP]

    md, names = assemble(date, kit, digest, snap_rows, universe)

    suffix = "" if args.send else "-scripted"
    md_path = os.path.join(HF, f"竞价超预期+深水低开-{date}{suffix}.md")
    html_path = os.path.join(HF, f"竞价超预期+深水低开-{date}{suffix}.html")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    convert(md_path, html_path)
    pf_rc, pf_out = preflight(md_path)

    elapsed = time.time() - t0
    print(f"[surprise_finalize] {date} 生成完成，用时 {elapsed:.1f} 秒")
    print(f"  md:   {md_path}")
    print(f"  html: {html_path}（{os.path.getsize(html_path)} 字节）")
    print(f"  名单：主体 {len(names['main'])} 只 {names['main']}；"
          f"探底回升 {len(names['dip'])} 只 {names['dip']}；"
          f"点名 {len(names['face'])} 只 {names['face']}；深水 {len(names['deep'])} 只 {names['deep']}")
    below_txt = "、".join(f"{s}·{n}（{c:.1f}亿）" for s, n, c in cap_stats["below"])
    miss_txt = "、".join(f"{s}·{n}" for s, n in cap_stats["missing"])
    print(f"  市值门（总市值<25亿剔除）：低于门槛 {len(cap_stats['below'])} 只"
          + (f" [{below_txt}]" if below_txt else "")
          + f"；市值缺失从严剔除 {len(cap_stats['missing'])} 只"
          + (f" [{miss_txt}]" if miss_txt else ""))
    amt_below_txt = "、".join(f"{s}·{n}（{c:.2f}亿）" for s, n, c in amt_stats["below"])
    amt_miss_txt = "、".join(f"{s}·{n}" for s, n in amt_stats["missing"])
    print(f"  昨额硬门（昨日成交额<8000万剔除）：低于门槛 {len(amt_stats['below'])} 只"
          + (f" [{amt_below_txt}]" if amt_below_txt else "")
          + f"；昨额缺失从严剔除 {len(amt_stats['missing'])} 只"
          + (f" [{amt_miss_txt}]" if amt_miss_txt else ""))
    above_txt = "、".join(f"{s}·{n}（{c:+.2f}%）" for s, n, c in chg_stats["above"])
    print(f"  竞价涨幅上限门（主体/探底回升 ≥+5% 剔除）：{len(chg_stats['above'])} 只"
          + (f" [{above_txt}]" if above_txt else ""))
    belowf_txt = "、".join(f"{s}·{n}（{c:+.2f}%）" for s, n, c in floor_stats["below"])
    _trunc_txt = "、".join(f"{r.get('name','?')}（{r.get('code','?')}）" for r in main_truncated)
    print(f"  主体上限截断（MAIN_CAP={MAIN_CAP}，三门后截断）：{len(main_truncated)} 只"
          + (f" [{_trunc_txt}]" if _trunc_txt else ""))
    print(f"  竞价涨幅下限门（主体/探底回升 <+0.5% 剔除）：{len(floor_stats['below'])} 只"
          + (f" [{belowf_txt}]" if belowf_txt else ""))
    deepf_txt = "、".join(f"{n}（{c:+.2f}%）" for n, c in deep_floor_stats["below"])
    print(f"  深水跌幅下限门（深水低开 <-8% 剔除）：{len(deep_floor_stats['below'])} 只"
          + (f" [{deepf_txt}]" if deepf_txt else ""))
    print(f"  preflight(--type auction) rc={pf_rc}：{pf_out[:300]}")

    if args.compare:
        gold_path = os.path.join(HF, f"竞价超预期+深水低开-{date}.md")
        if os.path.exists(gold_path):
            gold = parse_gold_names(gold_path)
            for key, label in (("main", "主体"), ("dip", "探底回升"), ("face", "点名"), ("deep", "深水")):
                mine, g = names[key], gold[key]
                same = mine == g
                print(f"  [对表-{label}] {'一致' if same else '不一致'}：脚本 {mine} vs 金标准 {g}")
        else:
            print("  [对表] 金标准成品不存在，跳过")

    if args.send and pf_rc != 0:
        # 硬闸（2026-12-15）：preflight FAIL 不许带病发送——2026-12-14 主体/探底
        # 9 行缺触发位、预检已 FAIL 仍发出。拦截后由 09:29 看门狗/执行体处置，
        # 不写已发标记。
        print(f"  preflight FAIL（rc={pf_rc}），硬闸拦截、不发送：{pf_out[:500]}")
        sys.exit(3)
    if args.send:
        rc, out = send_report(html_path, date)
        print(f"  发送 rc={rc}：{out[:300]}")
        if rc != 0:
            sys.exit(1)
        # 已发标记（2026-11-20 事件链）：供 09:29 看门狗判「链内已直发、勿补发」
        from datetime import datetime, timedelta, timezone
        bj = datetime.now(timezone(timedelta(hours=8)))
        marker = {"date": date, "sent_at": bj.strftime("%H:%M:%S"),
                  "main": len(names["main"]), "dip": len(names["dip"]),
                  "face": len(names["face"]),
                  "deep": len(names["deep"]), "names": names}
        marker_path = os.path.join(HF, f"auction-surprise-sent-{date}.json")
        with open(marker_path, "w", encoding="utf-8") as f:
            json.dump(marker, f, ensure_ascii=False)
        print(f"  已发标记：{marker_path}")
    else:
        print("  dry-run：未发送邮件")


if __name__ == "__main__":
    main()
