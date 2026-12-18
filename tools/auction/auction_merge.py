#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价简版脚本合并器（2026-11-27 提速改造：判定短裁决 + 合并脚本化）。

读四线判定员落盘的短裁决 auction-verdict-<line>-<日期>.json（有几份读几份，
line = youzi/expert/trend/ruobing），每条 pick = {name, tier, basis}，数组
顺序即本线排名；再读字段表 auction-brief-fields-<日期>.json 与预写
auction-prewrite-<日期>.json，机械拼装出 auction-brief-filled-<日期>.md
（格式与 auction_brief_finalize.py 的输入完全兼容：标题 + 一句话结论 +
四线正式名单 7 列表 + 下一观察点）。

跨线同名机械裁定主归属：正式优先于观察；同档取 verdict 内排名靠前者；
同档同名次按 youzi -> expert -> trend -> ruobing 固定序。落败方不进正式
（现行简版口径：不另列任何名单），只在裁定打印中记为观察并注主归属；
tier=观察 的胜出票同样不进简版、只打印留痕。

理由拼装（定版格式）：买点串在理由最前，价位只许取预写 confirm_buy
结构位（trigger_price / invalidation_price）与字段表（price / ma5_auc）：
  - basis 点名触发价（数字与 trigger 相符）-> 用预写确认串原文；
  - 现价已站上触发价 -> 竞价站稳串（买点价 = 现价）；
  - 触发价在现价上方 3% 内 -> 预写确认串；
  - 触发价够不着 -> 竞价型串（买点价 = 现价，承接不破分时黄线）。
不买价按是否已触发分源（2026-11-27 定，对齐执行体现行做法、干跑 5/5）：
未触发（确认型/待触发竞价型）用预写结构位证伪价（确认串用预写原文）；
现价已站稳触发价的，原结构位已被穿越，改用字段表 ma5_auc，缺失回退
预写 invalidation_price；两源全缺报错。
其后接判定员 basis（竞价涨幅 >= +5% 时自动以强依据领起）与预写理由
草稿（剥离判定标记）。缺字段/缺预写/无证伪价来源的票报错剔除、不编价。

退出码：0 = 干净；2 = 有报错票（filled 仍产出供复核，执行体须先处理
报错再定稿）。裁定结果逐条打印到 stdout，末尾附一行 JSON 摘要。

用法：python3 auction_merge.py --date 2026-11-27 [--dir <hidden_files>]
      [--verdict-dir <dir>] [--out <filled 输出路径>]
"""
import argparse, json, os, re, sys

WS = os.path.expanduser("~/workspace")
HF_DEFAULT = os.path.join(WS, "goals/goal/hidden_files")
LINE_ORDER = ["youzi", "expert", "trend-guiyin", "trend-wujiang", "ruobing"]
LINE_DISP = {"youzi": "柚子", "expert": "专家", "trend-guiyin": "趋势_归因",
             "trend-wujiang": "趋势_乌江", "ruobing": "ruobing核心"}
FORMAL_HEADER = ["名称", "题材", "涨幅（现价）", "竞价较昨日",
                 "连涨天数", "线别", "一句理由"]  # 题材/概念 2026-12-18 合并一列


def board_limit(code):
    if code.startswith(("300", "301", "688", "689")):
        return 19.6
    if code.startswith(("92", "4", "8")):
        return 29.4
    return 9.8


def fmt_vol(ratio):
    """与 auction_brief_finalize.fmt_vol 同口径。"""
    if ratio is None:
        return "—"
    p = ratio * 100
    if abs(p) <= 10:
        return "基本持平"
    s = f"放量 +{p:.0f}%" if p > 0 else f"缩量 {p:.0f}%"
    if p > 100:
        s = f"=={s}=="
    return s


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def clean_cell(s):
    s = str(s or "")
    s = s.replace("⟦", "").replace("⟧", "")
    s = s.replace("|", "／").replace("\n", " ")
    return re.sub(r"\s+", " ", s).strip()


def clean_draft(s):
    s = re.sub(r"⟦[^⟧]*⟧", "", str(s or ""))
    s = s.replace("|", "／").replace("\n", " ")
    return re.sub(r"\s+", " ", s).strip().rstrip("；;。 ")


def basis_mentions(basis, price):
    for m in re.finditer(r"\d+\.\d+", basis or ""):
        if abs(float(m.group(0)) - price) <= 0.011:
            return True
    return False


def build_buy(rec, draft, basis):
    """返回 (买点串, 类型标签)；无证伪价来源返回 (None, 原因)。"""
    price = rec["price"]
    cb = (draft or {}).get("confirm_buy") or {}
    trig = cb.get("trigger_price")
    inval_pw = cb.get("invalidation_price")
    inval_ma5 = rec.get("ma5_auc")
    if inval_pw is None and inval_ma5 is None:
        return None, "预写与字段表均无证伪价来源"
    # 已站稳/兜底串用 MA5 口径；确认串用预写结构位（其原文内含证伪价）
    inval_fast = inval_ma5 if inval_ma5 is not None else inval_pw
    inval_plan = inval_pw if inval_pw is not None else inval_ma5
    confirm_text = cb.get("text") or (
        f"买点：站稳 {trig:.2f} 放量，竞价/开盘放量确认；"
        f"不买：跌破 {inval_plan:.2f}" if trig is not None else None)
    if trig is not None and price >= trig - 0.005:
        src = cb.get("trigger_source") or ""
        tag = "平台上沿" if "平台上沿" in src else ("昨高" if "昨高" in src
                                                  else "结构位")
        return (f"买点：{price:.2f}，竞价放量站稳 {trig:.2f} {tag}；"
                f"不买：跌破 {inval_fast:.2f}"), "竞价型(已站稳触发价)"
    if trig is not None and basis_mentions(basis, trig):
        return confirm_text, "确认型(basis点名触发价)"
    if trig is not None and trig <= price * 1.03:
        return confirm_text, "确认型(触发价3%内)"
    return (f"买点：{price:.2f}，竞价放量确认、开盘半小时承接不破分时黄线；"
            f"不买：跌破 {inval_plan:.2f}"), "竞价型"


def main():
    ap = argparse.ArgumentParser(description="竞价简版脚本合并器")
    ap.add_argument("--date", required=True)
    ap.add_argument("--dir", default=HF_DEFAULT)
    ap.add_argument("--verdict-dir", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    date, d = a.date, a.dir
    vdir = a.verdict_dir or d
    out_path = a.out or os.path.join(d, f"auction-brief-filled-{date}.md")

    fields = load_json(os.path.join(d, f"auction-brief-fields-{date}.json"),
                       {}) or {}
    by_code = fields.get("by_code", {})
    by_name = fields.get("by_name", {})
    pre = load_json(os.path.join(d, f"auction-prewrite-{date}.json"), {}) or {}
    drafts = pre.get("drafts", {}) if isinstance(pre, dict) else {}

    # ---- 读 verdict（有几份读几份） ----
    claims = {}          # name -> [(line, tier, rank, basis)]
    present, absent = [], []
    line_formal_n = {}
    _verdict_sources = [(ln, ln) for ln in LINE_ORDER]
    if not any(os.path.exists(os.path.join(vdir, f"auction-verdict-{ln}-{date}.json"))
               for ln in ("trend-guiyin", "trend-wujiang")):
        _verdict_sources.append(("trend", None))  # 旧版单趋势 verdict 兼容
    for src_line, line in _verdict_sources:
        p = os.path.join(vdir, f"auction-verdict-{src_line}-{date}.json")
        v = load_json(p)
        if v is None:
            if line:
                absent.append(line)
            continue
        if line:
            present.append(line)
        else:
            absent = [x for x in absent
                      if x not in ("trend-guiyin", "trend-wujiang")]
        picks = v.get("picks", []) if isinstance(v, dict) else v
        seen_here = set()
        for i, pk in enumerate(picks or []):
            name = clean_cell(pk.get("name"))
            tier = (pk.get("tier") or "正式").strip()
            basis = clean_cell(pk.get("basis"))
            if not name:
                continue
            if name in seen_here:
                print(f"警告：{LINE_DISP[line]} verdict 内同名重复，"
                      f"只取先行：{name}")
                continue
            seen_here.add(name)
            _ln = line or ("trend-wujiang" if pk.get("subline") == "趋势_乌江"
                           else "trend-guiyin")
            claims.setdefault(name, []).append(
                (_ln, tier, i + 1, basis))
        line_formal_n[line] = sum(
            1 for c in claims.values()
            for cc in c if cc[0] == line and cc[1] == "正式")

    # ---- 跨线机械裁定 ----
    tier_rank = {"正式": 0, "观察": 1}
    winners, losers = {}, {}
    for name, cs in claims.items():
        cs_sorted = sorted(
            cs, key=lambda c: (tier_rank.get(c[1], 9), c[2],
                               LINE_ORDER.index(c[0])))
        winners[name] = cs_sorted[0]
        losers[name] = cs_sorted[1:]

    errors, notes, formal_rows, confirm_picks = [], [], [], []
    for name, (line, tier, rank, basis) in sorted(winners.items()):
        disp = LINE_DISP[line]
        lose_txt = "；".join(
            f"{LINE_DISP[l]}(第{r}位,{t})" for l, t, r, _b in losers[name])
        if tier != "正式":
            print(f"裁定：{name} 观察（主归属 {disp} 第{rank}位）"
                  + (f"；同选落败 {lose_txt} 记观察" if lose_txt else "")
                  + " -> 不进简版")
            continue
        code = by_name.get(name)
        rec = by_code.get(code) if code else None
        if rec is None:
            errors.append(f"{name}（{disp}）：字段表无此名，无法拼装，剔除")
            print(f"裁定：{name} 主归属 {disp} 第{rank}位 [正式] "
                  f"-> 报错剔除：字段表缺失")
            continue
        if rec.get("is_st"):
            errors.append(f"{name}（{disp}）：ST 票触红线，剔除")
            print(f"裁定：{name} 主归属 {disp} [正式] -> 闸剔除：ST")
            continue
        if rec["chg"] >= board_limit(rec["code"]):
            errors.append(f"{name}（{disp}）：已封板，剔除")
            print(f"裁定：{name} 主归属 {disp} [正式] -> 闸剔除：已封板")
            continue
        if rec.get("ma5_auc") is not None and \
                rec["price"] < rec["ma5_auc"] - 0.005:
            errors.append(
                f"{name}（{disp}）：竞价价 {rec['price']:.2f} 低于 5 日线 "
                f"{rec['ma5_auc']:.2f}，剔除")
            print(f"裁定：{name} 主归属 {disp} [正式] -> 闸剔除：5 日线下")
            continue
        draft = drafts.get(rec["code"])
        buy, btype = build_buy(rec, draft, basis)
        if buy is None:
            errors.append(f"{name}（{disp}）：{btype}，剔除")
            print(f"裁定：{name} 主归属 {disp} [正式] -> 报错剔除：{btype}")
            continue
        if "确认型" in btype and draft:
            cb = draft.get("confirm_buy") or {}
            if cb.get("trigger_price") is not None:
                confirm_picks.append((name, cb["trigger_price"]))
        basis_part = basis.rstrip("。；; ")
        if rec["chg"] >= 5:
            basis_part = "强依据：" + basis_part if basis_part else ""
            if not basis_part:
                errors.append(f"{name}（{disp}）：竞价涨幅 >=+5% 且无依据，剔除")
                print(f"裁定：{name} 主归属 {disp} [正式] -> 闸剔除："
                      f">=+5% 无强依据")
                continue
        draft_part = clean_draft((draft or {}).get("reason_draft"))
        parts = [buy]
        if basis_part:
            parts.append(basis_part)
        if draft_part:
            parts.append(draft_part)
        reason = "。".join(parts) + "。"
        sys.path.insert(0, os.path.join(WS, "quant-tools"))
        from market_data import theme_label
        cells = [name, theme_label(clean_cell(rec.get("theme")), clean_cell(rec.get("concept"))),
                 f"{rec['chg']:+.2f}%（{rec['price']:.2f}）",
                 fmt_vol(rec.get("vr")), str(int(rec["streak"])),
                 disp, reason]
        formal_rows.append((rec["amt"], cells))
        print(f"裁定：{name} 主归属 {disp} 第{rank}位 [正式] 买点={btype}"
              + (f"；同选落败 {lose_txt} -> 记观察(注主归属 {disp})"
                 if lose_txt else ""))

    formal_rows.sort(key=lambda x: -x[0])
    formal = [c for _amt, c in formal_rows]

    # ---- 缺席 / 无正式注记（进正式段注记行） ----
    for line in LINE_ORDER:
        if line in absent:
            notes.append(f"{LINE_DISP[line]}缺席（判定未落盘），本版未纳入。")
        elif not any(c[5] == LINE_DISP[line] for c in formal):
            notes.append(f"{LINE_DISP[line]}今日无正式。")

    # ---- 一句话结论（机械拼装） ----
    up = down = None
    digest_path = os.path.join(d, f"auction-digest-{date}.md")
    if os.path.exists(digest_path):
        m = re.search(r"上涨\s*(\d+)、下跌\s*(\d+)",
                      open(digest_path, encoding="utf-8").read())
        if m:
            up, down = m.group(1), m.group(2)
    width = f"竞价宽度 {up} 涨对 {down} 跌" if up else "竞价宽度未核"
    consensus = ""
    if len(formal) >= 3:
        from collections import Counter
        top_theme, top_n = Counter(c[1] for c in formal).most_common(1)[0]
        if top_n > len(formal) / 2:
            consensus = f"，==四线共识日==（{top_theme}方向占正式过半）"
    if formal:
        top = formal[0]
        top_basis = ""
        w = winners.get(top[0])
        if w:
            top_basis = w[3].rstrip("。；; ")
        conclusion = (f"{width}，==正式 {len(formal)} 只全部可买=={consensus}；"
                      f"最值得盯的是=={top[0]}==，{top_basis}。")
    else:
        conclusion = f"{width}，==正式 0 只==，四线均无达标票，不硬凑。"

    # ---- 下一观察点（机械拼装） ----
    if formal:
        np_parts = [f"盯{formal[0][0]}开盘半小时承接（不破分时黄线）"]
        for nm, trig in confirm_picks[:2]:
            np_parts.append(f"{nm}能否放量站稳 {trig:.2f} 平台上沿")
        np_parts.append("方向竞价强度能否延续到开盘")
        next_point = "；".join(np_parts) + "。"
    else:
        next_point = "开盘先看竞价强势方向的承接情况再定。"

    # ---- 产出 filled 稿 ----
    out = [f"# 集中竞价选股-{date}（简版）", "",
           "## 一句话结论", "", conclusion, "",
           "## 四线正式名单", ""]
    if formal:
        out.append("| " + " | ".join(FORMAL_HEADER) + " |")
        out.append("|" + "---|" * len(FORMAL_HEADER))
        for cells in formal:
            out.append("| " + " | ".join(cells) + " |")
    else:
        out.append("无")
    if notes:
        out.append("")
        out.extend(notes)
    out += ["", "## 下一观察点", "", next_point, ""]
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))

    print(json.dumps({
        "ok": not errors, "exit": 2 if errors else 0,
        "filled": out_path,
        "formal": len(formal),
        "formal_names": [c[0] for c in formal],
        "present_lines": [LINE_DISP[l] for l in present],
        "absent_lines": [LINE_DISP[l] for l in absent],
        "errors": errors,
    }, ensure_ascii=False))
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
