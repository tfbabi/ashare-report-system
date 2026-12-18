#!/usr/bin/env python3
"""rolling_prep.py — 盘中滚动选股版一趟打包取数（2026-11-17 建，用户定「选股最快最轻量」）。

一条命令备齐选股版一趟要的全部数据，执行体只读一份文件、只做判断：
  1) intraday_digest.py（共享快照 read-through，写 盯盘摘要-最新.md）
  2) intraday_buckets.py（五桶扫描面，字段与 table_fields 同口径）
  3) 点火方向机械计数：快照涨幅 ≥+4% 按 base_info 行业二级分组，
     同方向 ≥3 只列出（方向点名规矩的机械底稿；题材口径仍由执行体确认）
  4) 可达性预检（2026-11-20 加）：候选面并集逐只算确认触发位（近 10 日
     平台上沿）/证伪线候选/可达性三档旗标，全量落 rolling-reach-*.json

用法：python3 rolling_prep.py --date YYYY-MM-DD --label HHMM
输出：~/workspace/market-data/rolling-prep/rolling-prep-<日期>-<HHMM>.md
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

QT = os.path.expanduser("~/workspace/quant-tools")
VENV_PY = os.path.join(QT, "venv/bin/python")
WS = os.path.expanduser("~/workspace")
DIGEST_MD = os.path.join(WS, "discipline-line/盯盘摘要-最新.md")
SNAP = os.path.join(WS, "market-data/snapshots/intraday-latest.json")
BASE_INFO = os.path.join(WS, "market-data/base_info.json")
OUT_DIR = os.path.join(WS, "market-data/rolling-prep")
YZ_DIR = os.path.join(WS, "discipline-line")
HF_DIR = os.path.join(WS, "goals/goal/hidden_files")


def run(cmd, timeout=300):
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, time.time() - t0, (p.stdout or "")[-400:], (p.stderr or "")[-400:]


def ignition_section():
    """快照 ≥+4% 按行业分组的点火机械计数；失败返回空串不阻断。"""
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        base = json.load(open(BASE_INFO, encoding="utf-8"))
        groups = {}
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0)
                settle = float(r.get("settlement") or 0)
            except (TypeError, ValueError):
                continue
            if settle <= 0 or trade <= 0:
                continue
            pct = trade / settle - 1
            if pct < 0.04:
                continue
            info = base.get(r.get("code") or "", {})
            ind = info.get("industry") or "（无行业）"
            groups.setdefault(ind, []).append((r.get("name") or "", pct))
        hits = [(ind, sorted(v, key=lambda x: -x[1])) for ind, v in groups.items()
                if len(v) >= 3]
        hits.sort(key=lambda x: -len(x[1]))
        if not hits:
            return "## 点火方向机械计数（行业口径，涨幅≥+4%）\n\n无同方向 ≥3 只的方向。\n"
        lines = ["## 点火方向机械计数（行业口径，涨幅≥+4%，同方向≥3只）", ""]
        for ind, members in hits:
            tops = "、".join(f"{n} {p:+.1%}" for n, p in members[:8])
            lines.append(f"- **{ind}**（{len(members)} 只）：{tops}")
        lines.append("")
        lines.append("注：此为东财行业二级口径的机械计数，只作点火方向底稿；"
                     "题材/概念口径的方向认定仍按正文方向点名规矩由执行体结合板块数据确认。")
        return "\n".join(lines) + "\n"
    except Exception as e:  # noqa: BLE001
        return f"## 点火方向机械计数\n\n（计算失败：{e}，执行体自行分桶计数）\n"


CONCEPTS = os.path.join(WS, "market-data/concepts.json")
# 非题材类板块（风格/指数成分/财务属性/交易属性）不进概念点火计数
_BOARD_DENY = ("破发", "QFII", "富时罗素", "标准普尔", "MSCI", "证金", "社保",
               "基金重仓", "机构重仓", "融资融券", "转融券", "沪股通", "深股通",
               "陆股通", "北上资金", "预盈", "预增", "预减", "预亏", "中报预",
               "年报预", "低价股", "百元股", "微盘股", "大盘股", "权重股",
               "ST股", "摘帽", "连板", "涨停", "昨日", "首板", "趋势股", "强势股",
               "连续亏损", "基金减仓", "基金增仓", "成份股", "股东户数", "增发价")


def ignition_concept_section():
    """快照 ≥+4% 按东财概念板块聚合的点火计数（2026-11-23 用户点名加）。

    行业口径会把同一题材拆碎（机器人链散在汽车零部件/通用设备/电子等多个
    行业里），方向点名优先看概念口径：同一概念跨行业聚合计数。
    概念库 market-data/concepts.json（东财概念板块成分）。
    """
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        cj = json.load(open(CONCEPTS, encoding="utf-8"))
        boards = cj.get("boards", {})
        px = {}
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0)
                settle = float(r.get("settlement") or 0)
            except (TypeError, ValueError):
                continue
            if settle > 0 and trade > 0:
                px[r.get("code") or ""] = (r.get("name") or "", trade / settle - 1)
        hits = []
        for b in boards.values():
            name = b.get("name") or ""
            codes = b.get("codes") or []
            if any(k in name for k in _BOARD_DENY) or name.endswith("综"):
                continue
            if not (15 <= len(codes) <= 1200):
                continue
            members = [(px[c][0], px[c][1]) for c in codes
                       if c in px and px[c][1] >= 0.04]
            if len(members) >= 3:
                members.sort(key=lambda x: -x[1])
                hits.append((name, members))
        hits.sort(key=lambda x: -len(x[1]))
        if not hits:
            return ("## 点火方向机械计数（概念口径，涨幅≥+4%）\n\n"
                    "无同概念 ≥3 只的方向。\n")
        lines = ["## 点火方向机械计数（概念口径，涨幅≥+4%，同方向≥3只）", ""]
        for name, members in hits[:8]:
            tops = "、".join(f"{n} {p:+.1%}" for n, p in members[:8])
            lines.append(f"- **{name}**（{len(members)} 只）：{tops}")
        lines.append("")
        lines.append(f"注：概念库 {cj.get('built_at', '?')} 建，方向点名优先以概念口径"
                     "认定（同一题材跨行业聚合），行业口径只作对照；同族概念"
                     "（如机器人概念/人形机器人/物理AI）合并看、按最热的命名。")
        return "\n".join(lines) + "\n"
    except Exception as e:  # noqa: BLE001
        return f"## 点火方向机械计数（概念口径）\n\n（计算失败：{e}）\n"


def _bucket_codes(buckets_text):
    """从五桶摘要文本抽候选代码集合：桶行格式「- 名称 代码｜…」。"""
    codes = set()
    for ln in buckets_text.splitlines():
        if ln.startswith("- "):
            m = re.search(r"(\d{6})｜", ln)
            if m:
                codes.add(m.group(1))
    return codes


def filter_section(cand_codes=None, date=None):
    """名单下限过滤（2026-11-17 用户定，盘中选股专属）：候选面内现价低于
    20 日线（MA20＝昨收前 19 根收盘＋现价）、现价低于 5 日线（MA5＝前 4 根
    收盘＋现价，2026-11-18 用户加：5 日线下不考虑）、总市值 <20 亿或昨日
    成交额 <8000万元（2026-12-02 用户定全线硬门，昨额走共享 helper
    market_data.prev_amount_map，取不到按不达标）的，逐只
    列出，执行体不得把它们放进正式/观察名单。候选面＝本趟五桶＋低涨幅
    异动桶＋跌幅异动桶的股票并集（2026-11-18 晚用户改定：不设涨幅界）；并集为空
    （桶数据拿不到）时回退旧口径（快照涨幅 ≥+2%）并在段头标注。
    跌幅异动通道对齐（2026-11-18 晚用户定）：当日跌幅 <0 且仅触 5 日线下
    一条的票不进硬名单、另起软提示行（企稳确认后可进正式）；触 MA20 或
    市值线的照常硬拦，涨票的 5 日线下照常硬拦。失败返回空串不阻断。"""
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        base = json.load(open(BASE_INFO, encoding="utf-8"))
        arch = os.path.join(WS, "market-data/qfq5y")
        if not date:
            _fetched = snap.get("fetched_at") or time.time()
            date = datetime.fromtimestamp(
                _fetched, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import market_data as _md
        amt_map = _md.prev_amount_map(date)
        fallback = not cand_codes
        bad = []
        soft = []
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0)
                settle = float(r.get("settlement") or 0)
            except (TypeError, ValueError):
                continue
            if settle <= 0 or trade <= 0:
                continue
            code = r.get("code") or ""
            pct = trade / settle - 1
            if fallback:
                if pct < 0.02:
                    continue
            elif code not in cand_codes:
                continue
            name = r.get("name") or code
            info = base.get(code, {})
            reasons = []
            ma5_hit = None
            cap = info.get("mktcap_yi")
            if cap is not None and cap < 20:
                reasons.append(f"市值{cap:.0f}亿")
            _amt = amt_map.get(str(code).zfill(6))
            if _amt is None:
                reasons.append("昨额缺失")
            elif _amt < 0.8:
                reasons.append(f"昨额{_amt:.2f}亿")
            try:
                rows = json.load(open(os.path.join(arch, f"{code}.json"),
                                      encoding="utf-8"))
                closes = [x["close"] for x in rows]
                if len(closes) >= 19:
                    ma20 = (sum(closes[-19:]) + trade) / 20
                    if trade < ma20:
                        reasons.append(f"20线下（线{ma20:.2f}）")
                if len(closes) >= 4:
                    ma5 = (sum(closes[-4:]) + trade) / 5
                    if trade < ma5:
                        reasons.append(f"5日线下（线{ma5:.2f}）")
                        ma5_hit = ma5
            except Exception:  # noqa: BLE001
                pass
            if not reasons:
                continue
            if pct < 0 and len(reasons) == 1 and ma5_hit is not None:
                soft.append(f"{name}（5日线下（线{ma5_hit:.2f}），跌幅桶，"
                            f"企稳确认后可进正式）")
            else:
                bad.append(f"{name}（{'、'.join(reasons)}）")
        if fallback:
            head = ("## 名单下限过滤（机械，⚠桶候选面缺失、回退快照涨幅"
                    "≥+2%口径；下列票不进正式/观察）\n")
        else:
            head = (f"## 名单下限过滤（机械，候选面＝本趟五桶＋低涨幅异动桶"
                    f"＋跌幅异动桶并集 {len(cand_codes)} 只；"
                    f"下列票不进正式/观察）\n")
        out_text = head + "\n" + ("、".join(bad) if bad else "无。") + "\n"
        if soft:
            out_text += ("\n软提示（跌票仅触 5 日线下，不进硬名单）：\n"
                         + "、".join(soft) + "\n")
        return out_text
    except Exception as e:  # noqa: BLE001
        return f"## 名单下限过滤\n\n（计算失败：{e}，执行体按正文规则逐只自查）\n"


def _board_limit(code):
    """板块涨幅限制（近似）：双创 20%、北交所 30%、主板 10%。"""
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("92", "83", "87", "43")):
        return 0.30
    return 0.10


def _reach_for(code, price, bars):
    """单只可达性预检（纯函数，供干跑/复算复用）。bars＝已完成日K升序
    （须已截到快照日前一交易日为止），price＝参考价（盘中＝快照现价）。
    算法与 auction_prewrite.draft_for 对齐：确认触发位＝近 10 日平台上沿
    （昨高与之重合时注明）、证伪线候选＝昨涨停价规则（昨涨停→昨收）或
    5 日线/昨低/近 10 日平台下沿三者取近（高于现价者不取）。
    与竞价预写的差异：①参考价用盘中现价（竞价版用昨收，因预写在盘前）；
    ②昨涨停由主档昨涨幅≥板限×0.97 近似判定（竞价版用预备池 zt 旗标）；
    ③5 日线用已完成日 K 口径（prep 名单下限过滤的 MA5 含现价口径不同，
    证伪线候选只作预检提示、不作判定）；④旗标三档（见 reach_section）。
    数据不足返回 None。"""
    if not bars or len(bars) < 2 or not price or price <= 0:
        return None
    last10 = bars[-10:]
    trig = max(b["high"] for b in last10)
    trig_src = "近10日平台上沿"
    if abs(trig - bars[-1]["high"]) < 1e-9:
        trig_src = "昨高（＝近10日平台上沿）"
    reach = trig / price - 1
    if reach <= 0.03:
        tier = "可达"
    elif reach <= 0.06:
        tier = "存疑"
    else:
        tier = "远"
    prev_close = bars[-1]["close"]
    prev2_close = bars[-2]["close"]
    last_pct = prev_close / prev2_close - 1 if prev2_close else 0.0
    zt = last_pct >= _board_limit(code) * 0.97
    if zt:
        inv, inv_src = prev_close, "昨涨停价（昨收）"
    else:
        supports = []
        if len(bars) >= 5:
            ma5 = sum(b["close"] for b in bars[-5:]) / 5
            if ma5 < price:
                supports.append((ma5, "5日线（已完成日K）"))
        ylow = bars[-1]["low"]
        if ylow < price:
            supports.append((ylow, "昨低"))
        plow = min(b["low"] for b in last10)
        if plow < price:
            supports.append((plow, "近10日平台下沿"))
        if supports:
            inv, inv_src = max(supports, key=lambda x: x[0])
        else:
            inv, inv_src = ylow, "昨低（无更近结构位）"
    return {"trigger_price": round(trig, 2), "trigger_source": trig_src,
            "reach_pct": reach * 100, "tier": tier,
            "invalidation_price": round(inv, 2),
            "invalidation_source": inv_src, "zt_yesterday_approx": zt}


def reach_section(cand_codes, date, label, dip_codes=None):
    """可达性预检（2026-11-20 用户点选·滚动复用改造第 3 项）：对候选面
    并集每只票机械算确认触发位/证伪线候选/可达性旗标，让执行体判定前
    就看见哪些票的平台确认触发价够不着（动因：2026-11-19 波长光电、
    北纬科技触发未达却进正式）。旗标只是预检提示、不删票、不改判定
    口径（进不进正式仍按共用正文确认买点可达性 3% 条款）。

    旗标分三档（吸取竞价预写教训：其二值旗标在预备池标了 727/867＝
    84%，区分度太低——池内多为未启动票、昨收离平台上沿天然远；滚动
    候选面是盘中异动票、现价已贴近结构位，分布不同，且三档把「刚过
    3% 线」与「远不可及」分开，执行体可区别处置）：
      可达＝距触发位 ≤+3%（含已站上触发位）；存疑＝+3%~+6%（超正文 3%
      可达线，但强势票一个日内冲高可及，须执行体改用日内结构位作触发
      并在理由写明）；远＝>+6%（平台突破确认今日基本不可达）。
    本节只列存疑＋远（按距%降序，上限 80 只、余数指向 JSON 全量）；
    全量逐只落盘 rolling-reach-<日期>-<label>.json。结构位取已完成
    日 K（主档截到快照日之前），参考价＝快照现价。失败不阻断。"""
    head = "## 可达性预检（机械，确认触发位＝已完成日K近10日平台上沿，参考价＝本趟快照现价）\n"
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        rows = {r.get("code"): r for r in snap.get("rows", [])}
        fetched = snap.get("fetched_at") or time.time()
        snap_date = datetime.fromtimestamp(
            fetched, tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        arch = os.path.join(WS, "market-data/qfq5y")
        dip_codes = dip_codes or set()
        detail = {}
        tiers = {"可达": 0, "存疑": 0, "远": 0}
        nodata = 0
        flagged = []
        for code in sorted(cand_codes):
            r = rows.get(code)
            if not r:
                nodata += 1
                continue
            try:
                price = float(r.get("trade") or 0)
            except (TypeError, ValueError):
                price = 0
            name = r.get("name") or code
            try:
                bars = json.load(open(os.path.join(arch, f"{code}.json"),
                                      encoding="utf-8"))
                bars = [b for b in bars if b["date"] < snap_date]
            except Exception:  # noqa: BLE001
                bars = []
            res = _reach_for(code, price, bars)
            if res is None:
                nodata += 1
                detail[code] = {"name": name, "price": price,
                                "status": "no_data"}
                continue
            tiers[res["tier"]] += 1
            entry = {"name": name, "price": price, "bars_n": len(bars)}
            entry.update(res)
            entry["reach_pct"] = round(res["reach_pct"], 2)
            detail[code] = entry
            if res["tier"] != "可达":
                flagged.append((res["reach_pct"], code, name, price, res,
                                code in dip_codes))
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(os.path.join(
                OUT_DIR, f"rolling-reach-{date}-{label}.json"),
                "w", encoding="utf-8") as f:
            json.dump({"date": date, "label": label,
                       "snap_date": snap_date, "by_code": detail},
                      f, ensure_ascii=False)
        total = len(cand_codes)
        lines = [head,
                 f"候选面 {total} 只：可达 {tiers['可达']} 只（距触发位≤+3%）"
                 f"｜存疑 {tiers['存疑']} 只（+3%~+6%）｜远 {tiers['远']} 只"
                 f"（>+6%）｜数据不足 {nodata} 只。",
                 "下列存疑/远的票：确认型买点若以平台上沿为触发位即超正文"
                 "3% 可达线；执行体改用日内结构位（今日高点/分时黄线）作触发"
                 "须在理由中写明，不许默认平台触发可达。跌幅桶票为企稳型"
                 "买点、不看平台触发，旗标仅供参考。",
                 ""]
        flagged.sort(key=lambda x: -x[0])
        for reach_pct, code, name, price, res, in_dip in flagged[:80]:
            tag = "（跌幅桶）" if in_dip else ""
            lines.append(
                f"- {name} {code}｜现价 {price:,.2f}｜触发位 "
                f"{res['trigger_price']:,.2f}（{res['trigger_source']}）"
                f"｜距 {reach_pct:+.2f}%｜{res['tier']}{tag}")
        if len(flagged) > 80:
            lines.append(f"（余 {len(flagged) - 80} 只略，全量见 "
                         f"rolling-reach-{date}-{label}.json）")
        if not flagged:
            lines.append("无存疑/远的票。")
        return "\n".join(lines) + "\n"
    except Exception as e:  # noqa: BLE001
        return head + f"\n（计算失败：{e}，执行体按正文 3% 可达性条款逐只自查）\n"


def dip_section():
    """跌幅异动桶（2026-11-18 晚用户定）：当日跌幅 -3%~-8.5%、成交额
    ≥0.3 亿、剔 ST，上限 40 只按成交额降序——跌的票企稳确认后同样可进
    正式，不许只从涨的票里选。每行给企稳判定字段：自日内低点回升%
    （(现价/日内低点-1)×100）、距 MA5/MA20（口径同 filter_section）、
    连跌天数（主档算，table_fields.form_info 连涨口径的镜像）、量比
    （腾讯报价字段 49，复用 intraday_buckets.fetch_liangbi，取不到记未核）。
    返回 (文本, 代码集)；失败不阻断。"""
    head = ("## 跌幅异动桶（跌幅-3%~-8.5%、额≥0.3亿、剔ST，按额降序前40；"
            "企稳确认后可进正式）\n")
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        base = json.load(open(BASE_INFO, encoding="utf-8"))
        arch = os.path.join(WS, "market-data/qfq5y")
        picked = []
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0)
                settle = float(r.get("settlement") or 0)
                low = float(r.get("low") or 0)
                amt = float(r.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if settle <= 0 or trade <= 0:
                continue
            pct = trade / settle - 1
            if pct < -0.085 or pct > -0.03 or amt < 3e7:
                continue
            code = r.get("code") or ""
            info = base.get(code, {})
            if info.get("st"):
                continue
            name = r.get("name") or code
            if "ST" in name.upper():
                continue
            picked.append([code, name, trade, pct, low, amt])
        picked.sort(key=lambda x: -x[5])
        picked = picked[:40]
        if not picked:
            return head + "\n无。\n", set()
        try:
            from intraday_buckets import fetch_liangbi
            lb_map = fetch_liangbi([p[0] for p in picked])
        except Exception:  # noqa: BLE001
            lb_map = {}
        lines = [head, f"共 {len(picked)} 只："]
        codes = set()
        for code, name, trade, pct, low, amt in picked:
            codes.add(code)
            rebound = (trade / low - 1) * 100 if low > 0 else None
            d5 = d20 = None
            dstreak = None
            try:
                rows = json.load(open(os.path.join(arch, f"{code}.json"),
                                      encoding="utf-8"))
                closes = [x["close"] for x in rows]
                if len(closes) >= 19:
                    ma20 = (sum(closes[-19:]) + trade) / 20
                    d20 = trade / ma20 - 1
                if len(closes) >= 4:
                    ma5 = (sum(closes[-4:]) + trade) / 5
                    d5 = trade / ma5 - 1
                if closes:
                    seq = closes + [trade]
                    dstreak = 0
                    for i in range(len(seq) - 1, 0, -1):
                        if seq[i] < seq[i - 1]:
                            dstreak += 1
                        else:
                            break
            except Exception:  # noqa: BLE001
                pass
            s_reb = f"{rebound:+.2f}%" if rebound is not None else "未核"
            s5 = f"{d5:+.1%}" if d5 is not None else "未核"
            s20 = f"{d20:+.1%}" if d20 is not None else "未核"
            s_streak = f"{dstreak}天" if dstreak is not None else "未核"
            lb = lb_map.get(code)
            s_lb = f"{lb:.2f}" if lb is not None else "未核"
            lines.append(f"- {name} {code}｜{pct * 100:+.2f}%（{trade:,.2f}）"
                         f"｜自低点回升 {s_reb}｜额 {amt / 1e8:.2f}亿"
                         f"｜距MA5 {s5}｜距MA20 {s20}｜连跌 {s_streak}"
                         f"｜量比 {s_lb}")
        return "\n".join(lines) + "\n", codes
    except Exception as e:  # noqa: BLE001
        return (f"## 跌幅异动桶\n\n（计算失败：{e}，执行体自行补查跌幅面）\n",
                set())


def _names_from_rolling_text(text):
    """从滚动报告文本抽正式+观察名单的股票名（仅名称列）。
    标题判定与 mention_collect.extract_rolling 同口径：## 正式名单、
    ## 观察*、## 四线线别标题（纪律/专家/趋势/核心线）为名单节；
    ## 选股/增量名单 下的 ### 线别小节为正式名单。"""
    names = []
    collect = False
    in_pick = False
    name_idx = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("### "):
            collect = in_pick
            name_idx = None
            continue
        if line.startswith("## "):
            title = line[3:].strip().replace(" ", "")
            in_pick = False
            collect = False
            name_idx = None
            if title.startswith("正式名单") or title.startswith("观察"):
                collect = True
            elif title.startswith("二、选股") or title == "选股" \
                    or title.startswith("增量名单"):
                in_pick = True
            elif "纪律" in title or "专家" in title or "趋势" in title \
                    or "core" in title or "核心" in title:
                collect = True
            continue
        if line.startswith("# "):
            collect = False
            in_pick = False
            name_idx = None
            continue
        if not collect or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if name_idx is None:
            for i, h in enumerate(cells):
                if h.replace("*", "") in ("名称", "标的"):
                    name_idx = i
                    break
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if len(cells) <= name_idx:
            continue
        name = cells[name_idx].replace("**", "").strip()
        m = re.match(r"(.+?)\s*[+−\-]?\d+(?:\.\d+)?%\s*[（(]", name)
        if m:
            name = m.group(1).strip()
        if name and name != "无":
            names.append(name)
    return names


def mentioned_section(date, label):
    """今日已提及（滚动口径）（2026-11-18 晚用户定）：汇总今天此前各趟已落盘
    滚动报告里正式+观察名单出现过的股票名（去重、按首现顺序），供执行体
    避开本趟正式名单。首选当日合集 discipline-line/盘中滚动-<日期>.md（含名单表
    时）；拿不到名单时回退 mention_collect 同源的单趟文件（discipline-line/ 与
    hidden_files/ 下 盘中滚动-<日期>-<HHMM>*.md）。都拿不到输出「无（首趟
    或源缺失）」，绝不回退旧日期文件，失败不阻断。"""
    head = "## 今日已提及（滚动口径；下列票不进本趟正式名单，走强只作正文文字提示）\n"
    try:
        cur = f"{label[:2]}:{label[2:]}" if len(label) == 4 else label
        names, seen = [], set()

        def add(ns):
            for n in ns:
                if n not in seen:
                    seen.add(n)
                    names.append(n)

        src = ""
        combo = os.path.join(YZ_DIR, f"盘中滚动-{date}.md")
        if os.path.exists(combo):
            text = open(combo, encoding="utf-8").read()
            chunks, cur_chunk = [], []
            for ln in text.splitlines():
                if ln.startswith("# "):
                    if cur_chunk:
                        chunks.append(cur_chunk)
                    cur_chunk = [ln]
                else:
                    cur_chunk.append(ln)
            if cur_chunk:
                chunks.append(cur_chunk)
            kept = [c for c in chunks
                    if not (c and c[0].startswith("# ") and cur in c[0])]
            add(_names_from_rolling_text(
                "\n".join("\n".join(c) for c in kept)))
            if names:
                src = "合集"
        if not names:
            files = []
            for d in (YZ_DIR, HF_DIR):
                files += glob.glob(os.path.join(d, f"盘中滚动-{date}-*.md"))
            for p in sorted(files):
                base = os.path.basename(p)
                if f"-{label}." in base or f"-{label}-" in base:
                    continue
                try:
                    add(_names_from_rolling_text(
                        open(p, encoding="utf-8").read()))
                except Exception:  # noqa: BLE001
                    pass
            if names:
                src = "单趟文件"
        if not names:
            return head + "\n无（首趟或源缺失）。\n"
        return head + f"\n共 {len(names)} 只（来源：{src}）：\n" \
            + "、".join(names) + "\n"
    except Exception as e:  # noqa: BLE001
        return head + f"\n（汇总失败：{e}，执行体按正文规则自行避开已提及票）\n"


def lowgain_section():
    """低涨幅异动桶（2026-11-18 新增，用户批准·预备层修复项4）：涨幅 -1%~+2%、
    五桶之外的未启动/回踩型露出面。快照无量比字段，量能异动以现成字段
    换手率（turnoverratio）≥3% 判定；回踩企稳以现价相对 MA5/MA20 位置近似：
    距 MA5 或 MA20 在 -1%~+2% 内（贴线未破）。剔 ST，上限 40 只，按换手降序。
    失败返回空串不阻断。"""
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        base = json.load(open(BASE_INFO, encoding="utf-8"))
        arch = os.path.join(WS, "market-data/qfq5y")
        picked = []
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0)
                settle = float(r.get("settlement") or 0)
                turn = float(r.get("turnoverratio") or 0)
            except (TypeError, ValueError):
                continue
            if settle <= 0 or trade <= 0:
                continue
            pct = trade / settle - 1
            if pct < -0.01 or pct > 0.02:
                continue
            code = r.get("code") or ""
            info = base.get(code, {})
            if info.get("st"):
                continue
            name = r.get("name") or code
            if "ST" in name.upper():
                continue
            tags = []
            if turn >= 3.0:
                tags.append("换手异动")
            d5 = d20 = None
            try:
                rows = json.load(open(os.path.join(arch, f"{code}.json"),
                                      encoding="utf-8"))
                closes = [x["close"] for x in rows]
                if len(closes) >= 19:
                    ma20 = (sum(closes[-19:]) + trade) / 20
                    d20 = trade / ma20 - 1
                if len(closes) >= 4:
                    ma5 = (sum(closes[-4:]) + trade) / 5
                    d5 = trade / ma5 - 1
            except Exception:  # noqa: BLE001
                pass
            if d5 is not None and -0.01 <= d5 <= 0.02:
                tags.append("回踩MA5贴线")
            if d20 is not None and -0.01 <= d20 <= 0.02:
                tags.append("回踩MA20贴线")
            if not tags:
                continue
            picked.append((turn, name, code, pct, trade, d5, d20, tags))
        picked.sort(key=lambda x: -x[0])
        head = ("## 低涨幅异动桶（新增，涨幅-1%~+2%；换手≥3%异动或回踩MA5/MA20贴线"
                "（距线-1%~+2%）；剔ST，前40）\n")
        if not picked:
            return head + "\n无。\n", set()
        lines = [head, f"共 {len(picked)} 只，列前 {min(len(picked), 40)}："]
        for turn, name, code, pct, trade, d5, d20, tags in picked[:40]:
            s5 = f"{d5:+.1%}" if d5 is not None else "未核"
            s20 = f"{d20:+.1%}" if d20 is not None else "未核"
            lines.append(f"- {name} {code}｜{trade:,.2f} {pct * 100:+.2f}%"
                         f"｜换手 {turn:.2f}%｜距MA5 {s5}｜距MA20 {s20}"
                         f"｜{'/'.join(tags)}")
        # 代码集只收列出的前 40 只（与五桶同口径：过滤候选面＝各段实际
        # 出现过的股票；全 picked 集上千只会让过滤名单失去可用性）
        return "\n".join(lines) + "\n", {p[2] for p in picked[:40]}
    except Exception as e:  # noqa: BLE001
        return (f"## 低涨幅异动桶\n\n（计算失败：{e}，执行体自行补查低涨幅面）\n",
                set())


_BUCKET_PCT_RE = re.compile(r"^- .+? \d{6}｜\S+\s+([+-]\d+\.\d+)%")




def gain_gate_section(cand_codes=None):
    """Gain-gate grading (staging 2026-11-26): candidate set graded by today's pct:
    >+10% banned (formal+watch), main-board >+6% watch-only, ChiNext/STAR >=+9% watch-only.
    Snapshot-based; failure returns note, never blocks."""
    head = "## 涨幅闸分级（机械，staging 前移）\n"
    try:
        snap = json.load(open(SNAP, encoding="utf-8"))
        ban, watch = [], []
        for r in snap.get("rows", []):
            try:
                trade = float(r.get("trade") or 0); settle = float(r.get("settlement") or 0)
            except (TypeError, ValueError):
                continue
            if settle <= 0 or trade <= 0: continue
            code = r.get("code") or ""
            if cand_codes and code not in cand_codes: continue
            pct = (trade / settle - 1) * 100
            name = r.get("name") or code
            if pct > 10.0: ban.append(f"{name}（{pct:+.2f}%）")
            elif code.startswith(("300", "301", "688", "689")) and pct >= 9.0:
                watch.append(f"{name}（双创 {pct:+.2f}%）")
            elif pct > 6.0: watch.append(f"{name}（主板 {pct:+.2f}%）")
        return (head + "\n禁入（>+10%）：" + ("、".join(ban) if ban else "无。")
                + "\n降观察级：" + ("、".join(watch) if watch else "无。") + "\n")
    except Exception as e:  # noqa: BLE001
        return head + f"\n（计算失败：{e}）\n"


def watch_trigger_precheck_section(date, label):
    """Watch-pool trigger precheck (staging): triggers written in prior trips'
    watch/formal reasons vs this trip's snapshot price. Uses rolling_pool if
    importable (staging dir), else returns a note. Never blocks."""
    head = "## 观察池触发预检（机械，staging）\n"
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import rolling_pool as rp
        pool = rp.parse_pool(date, before_label=label)
        snap_path = rp.snapshot_for(date, label)
        cur = rp.load_snapshot(snap_path) if snap_path else {}
        hits = []
        for name, e in pool.items():
            trig = e.get("trigger_price"); code = e.get("code") or ""
            row = cur.get(code)
            if trig and row and row["price"] >= trig:
                hits.append(f"{name}（触发 {trig:.2f}，现价 {row['price']:.2f}）")
        return head + "\n" + ("触发已到：" + "、".join(hits) if hits else "无触发已到的票。") + "\n"
    except Exception as e:  # noqa: BLE001
        return head + f"\n（计算失败：{e}，回退判定员逐只核对）\n"


def load_static_pool(date, label):
    """Read rolling-static JSON from rolling_static_prep.py when present;
    returns {} when missing (fallback: live computation, never hard-fail)."""
    path = os.path.join(OUT_DIR, f"rolling-static-{date}-{label}.json")
    if os.path.exists(path):
        try: return json.load(open(path, encoding="utf-8"))
        except Exception: return {}
    return {}

def mark_gain10(buckets_text):
    """五桶行涨幅 >+10% 的行尾加「⚠超10%禁入」标记（2026-11-19 用户定：
    涨幅超过 +10% 的票正式、观察均不进名单，备数时先标出来）。
    桶行格式「- 名称 代码｜价格 +涨幅%｜…」：涨幅取代码后第一段的
    百分比；标记以新一段追加在行尾，不动原有字段——rolling_skeleton
    .parse_bucket_row 按 parts[0..8] 按位解析、_bucket_codes 按代码
    正则抽取，均不受行尾追加影响。低涨幅/跌幅异动桶涨幅区间构造上
    不超过 +10%，无需标记。"""
    out = []
    for ln in buckets_text.splitlines():
        m = _BUCKET_PCT_RE.match(ln.strip())
        if m and float(m.group(1)) > 10.0:
            ln = ln.rstrip() + "｜⚠超10%禁入"
        out.append(ln)
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="盘中滚动选股版一趟打包取数")
    ap.add_argument("--date", required=True)
    ap.add_argument("--label", required=True, help="本趟 HHMM，如 0932")
    args = ap.parse_args()
    t_start = time.time()

    # 在途等待开启时（INFLIGHT_WAIT=1，0931/0932/0936 趟保供口径）摘要子进程
    # 可能先等在途拉取落盘（最长 420 秒）再计算，300 秒默认超时会把等待中的
    # 子进程误杀——仅该开关下放宽到 900 秒，其余趟行为不变。
    digest_timeout = 900 if os.environ.get("INFLIGHT_WAIT") == "1" else 300
    if args.label == "0932":
        # 09:32 趟自拉（2026-11-26 用户定）：不读节拍器落盘快照，摘要子进程
        # 自己拉一份最新快照（digest 的 SNAPSHOT_SELF_PULL 分支处理）。
        os.environ["SNAPSHOT_SELF_PULL"] = "1"
        digest_timeout = max(digest_timeout, 900)
    rc1, dt1, _o1, e1 = run([VENV_PY, os.path.join(QT, "intraday_digest.py")],
                            timeout=digest_timeout)
    if rc1 != 0 or not os.path.exists(DIGEST_MD):
        print(f"rolling_prep FAILED at digest rc={rc1}: {e1}", file=sys.stderr)
        sys.exit(1)
    digest = open(DIGEST_MD, encoding="utf-8").read()

    rc2, dt2, _o2, e2 = run([VENV_PY, os.path.join(QT, "intraday_buckets.py"),
                             "--snapshot", SNAP, "--date", args.date,
                             "--label", args.label])
    buckets_path = os.path.join(
        WS, f"market-data/intraday-buckets/buckets-{args.date}-{args.label}.md")
    if rc2 != 0 or not os.path.exists(buckets_path):
        print(f"rolling_prep FAILED at buckets rc={rc2}: {e2}", file=sys.stderr)
        sys.exit(1)
    buckets = mark_gain10(open(buckets_path, encoding="utf-8").read())

    snap_age = None
    try:
        snap_age = int(time.time() - json.load(open(SNAP, encoding="utf-8")).get("fetched_at", 0))
    except Exception:  # noqa: BLE001
        pass

    lowgain_text, lowgain_codes = lowgain_section()
    dip_text, dip_codes = dip_section()
    cand_codes = _bucket_codes(buckets) | lowgain_codes | dip_codes
    reach_text = reach_section(cand_codes, args.date, args.label,
                               dip_codes=dip_codes)

    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, f"rolling-prep-{args.date}-{args.label}.md")
    head = (f"# 滚动打包取数 {args.date} {args.label}"
            f"（rolling_prep.py 生成；快照年龄 {snap_age}s；"
            f"摘要 {dt1:.0f}s＋分桶 {dt2:.0f}s）\n\n")
    with open(out, "w", encoding="utf-8") as f:
        f.write(head + digest.rstrip() + "\n\n" + ignition_section() + "\n"
                + ignition_concept_section() + "\n"
                + filter_section(cand_codes, args.date) + "\n"
                + gain_gate_section(cand_codes) + "\n"
                + watch_trigger_precheck_section(args.date, args.label) + "\n"
                + reach_text + "\n"
                + mentioned_section(args.date, args.label) + "\n"
                + lowgain_text + "\n"
                + dip_text + "\n"
                + buckets.rstrip() + "\n")
    kb = os.path.getsize(out) / 1024
    print(f"rolling_prep OK: {out} ({kb:.1f} KB) total {time.time() - t_start:.0f}s "
          f"snapshot_age={snap_age}s")


if __name__ == "__main__":
    main()
