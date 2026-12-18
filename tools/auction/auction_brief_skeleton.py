#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价简版骨架生成器 v2（2026-11-20 重建·现场判定版）。

旧版（2026-11-13）依赖 08:50 预判定文件 auction-prejudge-*.md，预判定已于
2026-11-17 停用，旧骨架自此只能出空壳。本版按现行【现场判定】口径重建：
在 auction_fetch / auction_screen / auction_sector_confirm / auction_brief_kit
落盘之后运行，从素材包机械拼出简版骨架稿＋字段表，执行体只做四件事：
定线别归属（跨线零重合）、删行/定正式观察分档、填买点与一句话理由、写一句话
结论。不再通读 kit/digest/confirm 全文、不再从零组装。

产物（均在 hidden_files）：
  1) auction-brief-skeleton-<日期>.md：头部＝填空说明＋线包索引＋五段候选速览（共同/
     柚子/专家/趋势/ruobing核心）＋候选池全表（定稿时整段删除）；<<<DRAFT>>>
     之后＝简版成稿骨架：段序同一句话结论→四线正式合并表（带线别列）→观察
     合并表→下一观察点，机械格全预填，判断格留 ⟦⟧ 标记，机械旗标以
     【核对：…】挂在理由格末尾。
  2) auction-brief-fields-<日期>.json：候选池逐只机械字段（finalize 硬校验
     与 muse-codes 生成用，口径与骨架同源）。
  3) auction-judge-<线别>-<日期>.md：分线判定文件（线别 youzi/expert/trend/
     ruobing），并行判定员专用摘录：共同头部（填空要点＋宽度/环境数字＋
     候选速览·共同段）＋本线包索引行＋本线速览段＋正式/观察合并草稿全表
     ＋候选池本线子集（按速览段提及的代码/名称过滤，未命中附全池防漏）。
     与主骨架同源摘录，主骨架逐字节不变；草稿理由格的统一样式占位串逐行
     重复、零信息，摘录时只保留各行【核对】旗标，统一样式在表前注明。

【staging-20261126 提速改造·未切生产】
- 跨线预裁：正式草稿行在骨架生成时由 preassign() 脚本预裁主归属，规则见
  preassign docstring；线别格直接填预裁线别，待主裁行填「待主裁」。
  判定员只在本线预裁范围（本线预裁行＋待主裁行）内取舍，不再跨线重过
  机械闸——机械闸结果（ST/封板/MA5/涨幅闸）逐行以【闸：…】标在理由格末尾，
  且骨架头部明示已过。观察取消：简版不再输出观察表，原观察草稿行直接不输出。
- 分线判定文件瘦身：只留共同头（宽度＋共同速览）＋本线包索引＋本线速览
  ＋本线预裁正式草稿＋待主裁清单＋本线候选池子集，不再附正式/观察全表。

预置分档只是机械初筛（硬门：剔ST、未封板、竞价价≥5日线（竞价口径）；
正式草稿另须过涨幅闸<+5%、连涨<5、非深水且属某个强度集合），执行体逐行
判定、删改自由，预置不构成入选结论。

用法：python3 auction_brief_skeleton.py --date 2026-11-20 [--dir <hidden_files>]
stdout 输出 JSON 计数；关键素材缺失 exit 2（执行体回退旧手工流程）。
"""
import argparse, json, os, re, sys

WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
try:
    from market_data import theme_label as _theme_label
except Exception:
    _theme_label = lambda t, c: t or c or "—"
HF_DEFAULT = os.path.join(WS, "goals/goal/hidden_files")
MD_DIR = os.path.join(WS, "market-data")
LINES = ["柚子", "专家", "趋势_归因", "趋势_乌江", "ruobing核心"]  # 2026-12-08 用户定：趋势拆归因/乌江两判定员
LINE_PACK_DIR = os.path.join(WS, "quant-tools", "line-packs")
LINE_PACK_FILES = {"柚子": os.path.join(LINE_PACK_DIR, "youzi.md"),
                   "专家": os.path.join(LINE_PACK_DIR, "expert.md"),
                   "趋势_归因": os.path.join(LINE_PACK_DIR, "trend.md"),
                   "趋势_乌江": os.path.join(LINE_PACK_DIR, "trend-wujiang.md"),
                   "ruobing核心": os.path.join(LINE_PACK_DIR, "ruobing.md")}
FORMAL_CAP = 40
WATCH_CAP = 12

STYLE_STOP = ("风格", "中盘", "大盘", "小盘", "低价", "MSCI", "富时", "标准普尔",
              "QFII", "融资融券", "沪股通", "深股通", "昨日", "预增", "预亏", "摘帽",
              "增持", "减持", "重仓", "基金", "证金", "社保", "养老金", "百元股",
              "高价股", "破净", "机构", "热门股", "趋势股", "中报", "扭亏", "亏损",
              "市盈率", "市净率", "外资", "题材股", "预减", "破发", "破增发", "连续",
              "近期", "东方财富热股", "券商金股", "高成长股", "权重股", "行业龙头",
              "保险新进", "社保新进", "贬值受益", "低市盈率", "ST股", "超跌")


def board_limit(code):
    if code.startswith(("300", "301", "688", "689")):
        return 19.6
    if code.startswith(("92", "4", "8")):
        return 29.4
    return 9.8


def fmt_pct(v):
    return f"{v:+.2f}%"


def fmt_vol(ratio):
    """竞价额较昨日竞价额变化率（小数）→ 展示串；>+100% 按口径 == 包裹。"""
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


def split_name_code(cell):
    m = re.match(r"^(.*?)\s+(\d{6})$", cell.strip())
    if m:
        return m.group(1).strip(), m.group(2)
    return cell.strip(), ""


def parse_md_tables(text):
    out, section, lines = [], "", text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("## "):
            section = ln[3:].strip()
        if ln.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            header = [c.strip() for c in ln.strip().strip("|").split("|")]
            rows, j = [], i + 2
            while j < len(lines) and lines[j].startswith("|"):
                cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                if len(cells) == len(header):
                    rows.append(dict(zip(header, cells)))
                j += 1
            out.append((section, header, rows))
            i = j
            continue
        i += 1
    return out


def parse_pct(s):
    try:
        return float(str(s).rstrip("%"))
    except Exception:
        return None


def clean_theme(t):
    if not t:
        return "—"
    return re.sub(r"[ⅡⅠ]$", "", str(t)).strip() or "—"


def ok_concept(c):
    if not c or any(ch.isdigit() for ch in c):
        return False
    return not any(s in c for s in STYLE_STOP)


# ---------------- 素材解析 ----------------

def clean_name(n):
    return n.strip().lstrip("；、，, ").replace("*", "").strip()


def parse_digest(text):
    d = {"width": ("?", "?", "?"), "gain": [], "amt": [], "vol": [], "mild": [],
         "super_main": [], "deep_count": None}
    m = re.search(r"宽度：上涨\s*(\d+)、下跌\s*(\d+)、竞价涨停\s*(\d+)", text)
    if m:
        d["width"] = (m.group(1), m.group(2), m.group(3))
    m = re.search(r"深水低开 ≤-4%（竞价跌停已剔，共\s*(\d+)\s*只", text)
    if m:
        d["deep_count"] = int(m.group(1))
    sec = ""
    for ln in text.splitlines():
        if ln.startswith("## "):
            sec = ln[3:].strip()
            continue
        if sec.startswith("竞价涨幅前排"):
            for name, code, chg, amt in re.findall(r"(.+?)\s(\d{6})\s([+-]\d+\.\d+)%\s额([\d.]+)亿", ln):
                d["gain"].append((clean_name(name), code, float(chg), float(amt)))
        elif sec.startswith("竞价额前排"):
            for name, code, chg, amt in re.findall(r"(.+?)\s(\d{6})\s([+-]\d+\.\d+)%\s额([\d.]+)亿", ln):
                d["amt"].append((clean_name(name), code, float(chg), float(amt)))
        elif sec.startswith("放量>"):
            for name, code, chg, vr, amt in re.findall(r"(.+?)\s(\d{6})\s([+-]\d+\.\d+)%\s放量([+-]\d+)%\s额([\d.]+)亿", ln):
                d["vol"].append((clean_name(name), code, float(chg), float(vr), float(amt)))
        elif sec.startswith("超预期平开"):
            mm = re.search(r"主体（[^）]*）：(.*)$", ln)
            if mm:
                for entry in mm.group(1).split("；"):
                    em = re.match(r"\s*(.+?)\s(\d{6})\s竞价", entry)
                    if em:
                        d["super_main"].append((clean_name(em.group(1)), em.group(2)))
        elif "温和红开" in sec:
            for name, code, chg, vr in re.findall(r"(.+?)\s(\d{6})\s([+-]\d+\.\d+)%\s放量\+(\d+)%", ln):
                d["mild"].append((clean_name(name), code, float(chg), float(vr)))
    return d


def parse_confirm(text):
    """→ (方向列表[dict], 领涨股名集合, 热概念集合)"""
    dirs, leaders, hot = [], set(), set()
    for sec, _hdr, rows in parse_md_tables(text):
        for r in rows:
            if "概念" not in r or "领涨(≥3%)" not in r:
                continue
            concept = r["概念"].strip()
            try:
                lead_n = int(r["领涨(≥3%)"])
                red_n = int(r["红盘"])
                amt = float(r["竞价额合计(亿)"])
            except Exception:
                continue
            lead3 = r.get("领涨前3", "—")
            names = re.findall(r"(.+?)\s[+-]\d+\.\d+%", lead3) if lead3 != "—" else []
            for n in names:
                leaders.add(clean_name(n))
            if ok_concept(concept) and lead_n >= 1:
                hot.add(concept)
            dirs.append({"concept": concept, "red": red_n, "lead": lead_n,
                         "amt": amt, "lead3": lead3})
    dirs.sort(key=lambda x: (-x["lead"], -x["amt"]))
    return dirs, leaders, hot


def parse_kit(text):
    fields, over, deep = {}, {}, {}
    for sec, _hdr, rows in parse_md_tables(text):
        if sec.startswith("候选机械字段"):
            for r in rows:
                name, code = split_name_code(r.get("名称", ""))
                if not code:
                    continue
                vr = r.get("较昨放量", "—")
                fields[code] = {
                    "name": name, "price": parse_pct(r.get("竞价价")) if False else None,
                    "chg": parse_pct(r.get("涨幅")), "amt": None,
                    "vr": (parse_pct(vr) / 100.0) if vr not in ("—", "", None) else None,
                    "streak": int(r.get("连涨") or 0),
                    "ma5_prev": None, "platform": None, "mktcap": None,
                }
                try:
                    fields[code]["price"] = float(r.get("竞价价"))
                    fields[code]["amt"] = float(r.get("竞价额(亿)"))
                    fields[code]["ma5_prev"] = float(r.get("5日线"))
                    fields[code]["platform"] = float(r.get("平台沿"))
                    fields[code]["mktcap"] = float(r.get("市值(亿)"))
                except Exception:
                    pass
        elif sec.startswith("超预期"):
            for r in rows:
                name, code = split_name_code(r.get("名称", ""))
                if code:
                    over[code] = r.get("来源", "")
        elif sec.startswith("深水低开草稿"):
            for r in rows:
                name, code = split_name_code(r.get("名称", ""))
                if code:
                    deep[code] = {"ychg": r.get("昨涨幅", ""), "heat": r.get("热度来源", "")}
    return fields, over, deep


def parse_fish(brief_path):
    fallback = ["冰山冷热", "华胜天成", "华丰科技", "利通电子"]
    try:
        text = open(brief_path, encoding="utf-8").read()
        m = re.search(r"现行名单[＝=]([^）\)。]+)", text)
        if m:
            names = [x.strip() for x in re.split(r"[、，,]", m.group(1)) if x.strip()]
            names = [n for n in names if 2 <= len(n) <= 5]
            if len(names) >= 2:
                return names
    except Exception:
        pass
    return fallback


# ---------------- 主流程 ----------------

def main():
    ap = argparse.ArgumentParser(description="竞价简版骨架生成器 v2（现场判定版）")
    ap.add_argument("--date", required=True)
    ap.add_argument("--dir", default=HF_DEFAULT)
    args = ap.parse_args()
    date, d = args.date, args.dir

    snap = load_json(os.path.join(d, f"auction-snapshot-{date}.json"))
    digest_text = ""
    p = os.path.join(d, f"auction-digest-{date}.md")
    if os.path.exists(p):
        digest_text = open(p, encoding="utf-8").read()
    kit_text = ""
    p = os.path.join(d, f"auction-kit-{date}.md")
    if os.path.exists(p):
        kit_text = open(p, encoding="utf-8").read()
    if not snap or not digest_text or not kit_text:
        print(json.dumps({"ok": False, "exit": 2,
                          "error": "快照/digest/kit 素材缺失，骨架不生成，执行体回退旧流程"},
                         ensure_ascii=False))
        return 2
    confirm_text = ""
    p = os.path.join(d, f"auction-confirm-{date}.md")
    if os.path.exists(p):
        confirm_text = open(p, encoding="utf-8").read()
    prep = load_json(os.path.join(d, f"auction-prep-{date}.json"), {}) or {}
    prep_c = prep.get("candidates", {}) or {}
    base_info = load_json(os.path.join(MD_DIR, "base_info.json"), {}) or {}
    cmap = (load_json(os.path.join(MD_DIR, "concept_map.json"), {}) or {}).get("map", {})

    digest = parse_digest(digest_text)
    dirs, leader_names, hot_concepts = parse_confirm(confirm_text)
    kit_fields, kit_over, kit_deep = parse_kit(kit_text)
    fish_names = parse_fish(os.path.join(WS, "youzi-ge/BRIEF.md"))

    snap_by_code, snap_by_name = {}, {}
    for r in snap if isinstance(snap, list) else []:
        if not isinstance(r, dict) or "code" not in r:
            continue
        snap_by_code[r["code"]] = r
        snap_by_name[r.get("name", "").replace(" ", "")] = r
    name2code = {}
    for code, b in base_info.items():
        if b.get("name"):
            name2code.setdefault(b["name"].replace(" ", ""), code)
    for code, r in snap_by_code.items():
        name2code.setdefault(r.get("name", "").replace(" ", ""), code)

    # 昨日竞价额基线（竞价较昨日）
    prev_amt = {}
    prev_dates = sorted(fn[17:-5] for fn in os.listdir(d)
                        if fn.startswith("auction-snapshot-") and fn.endswith(".json")
                        and fn[17:-5] < date)
    if prev_dates:
        prev = load_json(os.path.join(d, f"auction-snapshot-{prev_dates[-1]}.json"), []) or []
        prev_amt = {r["code"]: float(r.get("amount") or 0) for r in prev if isinstance(r, dict)}

    # ---- 候选池组装 ----
    pool_codes = set(kit_fields)
    for lst in (digest["gain"], digest["amt"]):
        for _n, c, _chg, _a in lst:
            pool_codes.add(c)
    for _n, c, _chg, _vr, _a in digest["vol"]:
        pool_codes.add(c)
    for _n, c, _chg, _vr in digest["mild"]:
        pool_codes.add(c)
    for _n, c in digest["super_main"]:
        pool_codes.add(c)
    pool_codes |= set(kit_over) | set(kit_deep)
    fish_codes = set()
    for n in fish_names:
        c = name2code.get(n.replace(" ", ""))
        if c:
            fish_codes.add(c)
            pool_codes.add(c)

    gain_codes = {c for _n, c, _x, _a in digest["gain"]}
    amt_codes = {c for _n, c, _x, _a in digest["amt"]}
    vol_codes = {c for _n, c, _x, _v, _a in digest["vol"]}
    mild_codes = {c for _n, c, _x, _v in digest["mild"]}
    super_codes = {c for _n, c in digest["super_main"]} | {c for c, s in kit_over.items() if s.startswith("主体")}

    bars_cache = {}

    def bars_of(code):
        if code not in bars_cache:
            raw = load_json(os.path.join(MD_DIR, "qfq5y", f"{code}.json"), []) or []
            bars_cache[code] = [b for b in raw if b.get("date", "") < date]
        return bars_cache[code]

    def streak_of(bars, chg):
        closes = [b["close"] for b in bars]
        s = 0
        for i in range(len(closes) - 1, 0, -1):
            if closes[i] > closes[i - 1]:
                s += 1
            else:
                break
        return s + (1 if chg and chg > 0 else 0)

    members = {}
    for code in sorted(pool_codes):
        s = snap_by_code.get(code)
        if not s:
            continue
        try:
            price = float(s.get("open") or s.get("trade") or 0)
            prev_close = float(s.get("settlement") or 0)
            amt = float(s.get("amount") or 0)
            trd = float(s.get("trade") or 0)
        except (TypeError, ValueError):
            continue
        # 无竞价成交行（trade=0/amount=0）open 残留昨日值，一律跳过（2026-11-24 教训）
        if price <= 0 or prev_close <= 0 or trd <= 0 or amt <= 0:
            continue
        chg = (price / prev_close - 1) * 100
        name = (s.get("name") or "").strip()
        bi = base_info.get(code, {}) or {}
        is_st = bool(bi.get("st")) or "ST" in name or "退" in name
        kf = kit_fields.get(code, {})
        vr = kf.get("vr")
        if vr is None:
            pa = prev_amt.get(code)
            vr = (amt / pa - 1) if pa else None
        if amt <= 0:
            vr = None
        bars = bars_of(code)
        streak = kf.get("streak")
        if streak is None:
            streak = streak_of(bars, chg)
        closes = [b["close"] for b in bars]
        ma5_auc = (sum(closes[-4:]) + price) / 5 if len(closes) >= 4 else None
        platform = kf.get("platform")
        if platform is None and bars:
            platform = max(b["high"] for b in bars[-20:])
        pc = prep_c.get(code, {}) or {}
        theme = clean_theme(pc.get("theme") or bi.get("industry"))
        concepts = pc.get("concepts") or cmap.get(code, [])
        members[code] = {
            "code": code, "name": name, "price": price, "chg": chg,
            "amt": amt / 1e8, "vr": vr, "streak": streak,
            "ma5_auc": ma5_auc, "platform": platform, "theme": theme,
            "concepts": concepts, "is_st": is_st,
            "mktcap": kf.get("mktcap") or pc.get("mktcap_yi"),
            "in_gain": code in gain_codes, "in_amt": code in amt_codes,
            "in_vol": code in vol_codes, "in_mild": code in mild_codes,
            "in_super": code in super_codes, "in_deep": code in kit_deep,
            "is_fish": code in fish_codes,
            "is_leader": name.replace(" ", "") in leader_names,
            "deep_heat": (kit_deep.get(code) or {}).get("heat", ""),
            "over_src": kit_over.get(code, ""),
        }

    # 概念预填：今日消息底稿提及 > 题材周期台账活跃题材 > 全市场稀有度（IDF）；
    # 巨型泛概念（新能源车/华为概念等）同层垫底。命中不了实际炒作归属时执行体改一格。
    dossier_text = ""
    dp = os.path.join(MD_DIR, "news", f"{date}.json")
    if os.path.exists(dp):
        try:
            dossier_text = open(dp, encoding="utf-8").read()
        except Exception:
            dossier_text = ""
    cycle_text = ""
    cp2 = os.path.join(MD_DIR, "theme-cycle-digest.md")
    if os.path.exists(cp2):
        try:
            cycle_text = open(cp2, encoding="utf-8").read()
        except Exception:
            cycle_text = ""
    import collections as _col
    cdf = _col.Counter()
    for _c in prep_c.values():
        for _x in set((_c or {}).get("concepts") or []):
            cdf[_x] += 1
    MEGA = ("新能源车", "华为概念", "人工智能", "机器人概念", "半导体概念", "芯片概念",
            "储能概念", "光伏概念", "物联网", "消费电子概念", "汽车电子", "节能环保",
            "专精特新", "央国企改革", "通信技术")
    for m in members.values():
        cands = [c for c in m["concepts"] if ok_concept(c)]
        if not cands:
            m["concept"] = "—"
        else:
            def _ck(c, _cands=cands):
                tier = 0 if (dossier_text and c in dossier_text) else (
                    1 if (cycle_text and c in cycle_text) else 2)
                return (tier, 1 if c in MEGA else 0, cdf.get(c, 9999), _cands.index(c))
            m["concept"] = sorted(cands, key=_ck)[0]

    def flags_of(m):
        fl = []
        if m["chg"] >= board_limit(m["code"]):
            fl.append("已封板→仅记录")
        if m["chg"] >= 5:
            fl.append("竞价涨幅≥+5%：进正式须写强依据")
        if m["streak"] >= 5:
            fl.append("连涨≥5默认降观察")
        elif m["streak"] == 4:
            fl.append("连涨4天：进正式须有当日回踩承接结构")
        if m["ma5_auc"] is not None and m["price"] < m["ma5_auc"]:
            fl.append(f"竞价价低于5日线{m['ma5_auc']:.2f}→不进名单")
        if m["chg"] <= -4:
            fl.append("竞价深水低开")
        return fl

    def strong(m):
        return (m["in_gain"] or m["in_amt"] or m["in_mild"] or m["in_super"]
                or m["is_leader"] or (m["in_vol"] and m["chg"] > -1))

    def score(m):
        s = 0
        if m["in_super"]:
            s += 3
        if m["in_mild"]:
            s += 2
        if m["in_vol"]:
            s += 2
        if m["is_leader"]:
            s += 2
        if m["in_gain"]:
            s += 1
        if m["in_amt"] and m["chg"] > 0:
            s += 1
        return s

    pool = [m for m in members.values() if not m["is_st"]]
    st_n = sum(1 for m in members.values() if m["is_st"])
    for m in pool:
        m["flags"] = flags_of(m)
        m["hard_ok"] = (m["chg"] < board_limit(m["code"])
                        and not (m["ma5_auc"] is not None and m["price"] < m["ma5_auc"]))
    formal_draft = sorted(
        [m for m in pool if m["hard_ok"] and strong(m) and m["chg"] < 5
         and m["streak"] < 5 and m["chg"] > -4],
        key=lambda m: (-score(m), -m["amt"]))[:FORMAL_CAP]
    formal_codes = {m["code"] for m in formal_draft}
    def watch_tier(m):
        if m["chg"] >= 5 or m["streak"] >= 4:
            return 0
        if m["is_fish"]:
            return 1
        return 2
    watch_draft = sorted(
        [m for m in pool if m["hard_ok"] and m["code"] not in formal_codes
         and (strong(m) or m["in_deep"] or m["is_fish"])],
        key=lambda m: (watch_tier(m), -m["amt"]))[:WATCH_CAP]
    watch_codes = {m["code"] for m in watch_draft}
    # staging-20261126 观察取消：原观察草稿行直接不输出（并入候选池 rest 供晋级参考）
    watch_draft_orig = watch_draft
    watch_draft = []
    watch_codes = set()
    rest = sorted([m for m in pool if m["code"] not in formal_codes],
                  key=lambda m: -m["amt"])


    # ---- 跨线预裁（staging-20261126）----
    # 确定性规则（按现行分线速览的生成逻辑）：
    #   信号定义：柚子=is_fish(鱼池,特异性10) 或 in_mild(温和红开放量,4)；
    #   趋势=is_leader(方向聚合领涨,9)；专家=in_super(超预期主体,8) /
    #   in_vol(放量红盘,6) / in_amt(额前排,3)；ruobing=in_deep(深水低吸位,7) /
    #   in_amt(人气额前排,3)。取特异性最高信号定主归属；
    #   最高信号并列（典型：仅 in_amt 同时命中专家与 ruobing 的通用额前排）
    #   或无任何分线信号（仅 in_gain 涨幅前排）→「待主裁」，由主执行体裁定。
    def preassign(m):
        sig = []
        if m["is_fish"]: sig.append((10, "柚子", "鱼池"))
        if m["is_leader"]: sig.append((9, "趋势", "方向领涨"))
        if m["in_super"]: sig.append((8, "专家", "超预期主体"))
        if m["in_deep"]: sig.append((7, "ruobing核心", "深水低吸位"))
        if m["in_vol"]: sig.append((6, "专家", "放量红盘"))
        if m["in_mild"]: sig.append((4, "柚子", "温和红开放量"))
        if m["in_amt"]:
            sig.append((3, "专家", "额前排")); sig.append((3, "ruobing核心", "额前排人气"))
        if not sig:
            return "待主裁", "无分线信号"
        top = max(s[0] for s in sig)
        winners = [s for s in sig if s[0] == top]
        lines = {s[1] for s in winners}
        if len(lines) > 1:
            return "待主裁", "/".join(sorted(s[2] for s in winners)) + "并列"
        return winners[0][1], winners[0][2]

    def gate_label(m):
        parts = ["ST:过(非ST)"]
        parts.append("封板:过(未封板)" if m["chg"] < board_limit(m["code"]) else "封板:未过(已封板)")
        if m["ma5_auc"] is None:
            parts.append("MA5:未核")
        else:
            parts.append("MA5:过" if m["price"] >= m["ma5_auc"] else "MA5:未过")
        parts.append("涨幅闸:过(<+5%)" if m["chg"] < 5 else "涨幅闸:未过(≥+5%须强依据)")
        return "【闸：" + "；".join(parts) + "】"

    for m in formal_draft:
        m["pre_line"], m["pre_why"] = preassign(m)
    pre_counts = {}
    for m in formal_draft:
        pre_counts[m["pre_line"]] = pre_counts.get(m["pre_line"], 0) + 1
    n_pending = pre_counts.get("待主裁", 0)

    # ---- 字段表落盘 ----
    fields = {"date": date, "by_code": {}, "by_name": {}}
    for m in members.values():
        rec = {k: m[k] for k in ("code", "name", "price", "chg", "amt", "vr", "streak",
                                 "ma5_auc", "platform", "theme", "concept", "is_st",
                                 "mktcap")}
        fields["by_code"][m["code"]] = rec
        fields["by_name"].setdefault(m["name"], m["code"])
    fields_path = os.path.join(d, f"auction-brief-fields-{date}.json")
    with open(fields_path, "w", encoding="utf-8") as f:
        json.dump(fields, f, ensure_ascii=False)

    # ---- 骨架稿 ----
    w = digest["width"]
    out = []
    out.append(f"<!-- 竞价简版骨架 {date} · auction_brief_skeleton.py v2 生成 -->")
    out.append(f"# 填空说明（定稿时本段与候选池全表整段删除，只保留 DRAFT 标记行之后）")
    out.append(f"宽度：上涨 {w[0]} 只、下跌 {w[1]} 只、竞价涨停 {w[2]} 只；深水低开 {digest['deep_count']} 只。"
               f"候选池 {len(pool)} 只（另剔 ST {st_n} 只）。正式草稿 {len(formal_draft)} 行均为机械初筛（观察已取消，原观察草稿 {len(watch_draft_orig)} 行不输出）；"
               f"跨线预裁：直接预裁 {len(formal_draft) - n_pending} 行、待主裁 {n_pending} 行 {pre_counts}；机械闸（ST/封板/MA5/涨幅闸）已由脚本逐行过闸、结果以【闸：…】标在理由格末尾，判定员不再跨线重过机械闸，只在本线预裁范围内取舍；"
               "执行体逐行判定：删行、晋级候选池行（整行复制后改标记）均可；"
               "机械格（题材/概念/涨幅/较昨/连涨）不许改，要改先核对字段表。"
               "填完把 DRAFT 标记行之后另存为填好稿，跑 auction_brief_finalize.py 定稿。")
    out.append("")
    out.append("## 线包索引（并行判定每线一页摘要包）")
    for ln in LINES:
        pp = LINE_PACK_FILES[ln]
        if os.path.exists(pp):
            out.append(f"- {ln}：{pp}（{os.path.getsize(pp)} 字节）")
        else:
            out.append(f"- {ln}：{pp}（缺失，先补线包再判定）")
    out.append("")
    out.append("## 候选速览·共同（方向确认度，confirm 概念聚合前排）")
    top_dirs = [x for x in dirs if ok_concept(x["concept"])][:8]
    if top_dirs:
        for x in top_dirs:
            out.append(f"- {x['concept']}：领涨 {x['lead']} 只、红盘 {x['red']} 只、竞价额 {x['amt']:.2f} 亿；领涨前3：{x['lead3']}")
    else:
        out.append("- （confirm 无有效方向聚合）")
    out.append("")
    out.append("## 候选速览·柚子（鱼池现状＋温和红开/平开放量＝柚子确认口径）")
    out.append(f"> 判定只读本线包＋本速览段＋预写，源文件仅争议时回查（线包：{LINE_PACK_FILES['柚子']}）")
    for m in sorted((members[c] for c in fish_codes if c in members), key=lambda m: -m["amt"]):
        dist = (m["price"] / m["ma5_auc"] - 1) * 100 if m["ma5_auc"] else None
        out.append(f"- 鱼池·{m['name']} {m['code']}：竞价 {fmt_pct(m['chg'])}（{m['price']:.2f}）额 {m['amt']:.2f} 亿、"
                   f"较昨 {fmt_vol(m['vr'])}、连涨 {m['streak']}、距5日线 {dist:+.1f}%" if dist is not None else
                   f"- 鱼池·{m['name']} {m['code']}：竞价 {fmt_pct(m['chg'])}（{m['price']:.2f}）额 {m['amt']:.2f} 亿")
        if m["flags"]:
            out[-1] += "；" + "；".join(m["flags"])
    for name, code, chg, vr in digest["mild"]:
        if code not in fish_codes:
            out.append(f"- 温和放量·{name} {code}：竞价 {fmt_pct(chg)}、放量 +{vr:.0f}%")
    out.append("")
    out.append("## 候选速览·专家（红盘额前排＋放量红盘＋超预期主体）")
    out.append(f"> 判定只读本线包＋本速览段＋预写，源文件仅争议时回查（线包：{LINE_PACK_FILES['专家']}）")
    for name, code, chg, amt in digest["amt"]:
        if chg > 0:
            out.append(f"- 额前排·{name} {code}：{fmt_pct(chg)} 额 {amt:.2f} 亿")
    for name, code, chg, vr, amt in digest["vol"][:10]:
        if chg > 0:
            out.append(f"- 放量·{name} {code}：{fmt_pct(chg)} 放量 {vr:+.0f}% 额 {amt:.2f} 亿")
    for name, code in digest["super_main"]:
        out.append(f"- 超预期主体·{name} {code}（独立报告已出，本线只作强度确认）")
    out.append("")
    _lead_rows, seen_lead = [], []
    for x in top_dirs[:6]:
        for n in re.findall(r"(.+?)\s([+-]\d+\.\d+)%", x["lead3"]):
            nm = clean_name(n[0])
            if nm and nm not in seen_lead:
                seen_lead.append(nm)
                _lead_rows.append(f"- {x['concept']}领涨·{nm}：{n[1]}%")
    for _tl in ("趋势_归因", "趋势_乌江"):
        out.append(f"## 候选速览·{_tl}（方向聚合领涨股）")
        out.append(f"> 判定只读本线包＋本速览段＋预写，源文件仅争议时回查（线包：{LINE_PACK_FILES[_tl]}）")
        out.extend(_lead_rows)
        out.append("")
    out.append("## 候选速览·ruobing核心（人气核心额前排＋深水强势热门低吸位）")
    out.append(f"> 判定只读本线包＋本速览段＋预写，源文件仅争议时回查（线包：{LINE_PACK_FILES['ruobing核心']}）")
    for name, code, chg, amt in sorted((x for x in digest["amt"] if x[2] > -2), key=lambda x: -x[2])[:8]:
        out.append(f"- 人气·{name} {code}：{fmt_pct(chg)} 额 {amt:.2f} 亿")
    for code, dd in list(kit_deep.items())[:8]:
        m = members.get(code)
        if m:
            out.append(f"- 低吸位·{m['name']} {code}：竞价 {fmt_pct(m['chg'])}、昨 {dd['ychg']}、热度 {dd['heat']}")
    out.append("")
    out.append("## 候选池全表（定稿删除；晋级时整行复制到对应表后改标记）")
    out.append("| 名称 | 代码 | 题材 | 涨幅（现价） | 竞价较昨日 | 连涨 | 竞价额(亿) | 5日线(竞价口径) | 平台沿 | 旗标 |")
    out.append("|---|---|---|---|---|---|---|---|---|---|")
    for m in rest:
        out.append(f"| {m['name']} | {m['code']} | {_theme_label(m['theme'], m['concept'])} | "
                   f"{fmt_pct(m['chg'])}（{m['price']:.2f}） | {fmt_vol(m['vr'])} | {m['streak']} | "
                   f"{m['amt']:.2f} | {m['ma5_auc']:.2f} | {m['platform']:.2f} | {'；'.join(m['flags']) or '—'} |"
                   if m["ma5_auc"] and m["platform"] else
                   f"| {m['name']} | {m['code']} | {m['theme']} | {m['concept']} | "
                   f"{fmt_pct(m['chg'])}（{m['price']:.2f}） | {fmt_vol(m['vr'])} | {m['streak']} | "
                   f"{m['amt']:.2f} | — | — | {'；'.join(m['flags']) or '—'} |")
    out.append("")
    out.append("<<<DRAFT>>>")
    out.append(f"# 集中竞价选股-{date}（简版）")
    out.append("")
    out.append("## 一句话结论")
    out.append("")
    out.append("⟦结论：定性＋正式只数与可买性＋最值得盯的一只及一句原因，重点 3–5 处用 == == 标红⟧")
    out.append("")
    out.append("## 四线正式名单")
    out.append("")
    if formal_draft:
        out.append("| 名称 | 题材 | 涨幅（现价） | 竞价较昨日 | 连涨天数 | 线别 | 一句理由 |")
        out.append("|---|---|---|---|---|---|---|")
        for m in formal_draft:
            reason = "买点：⟦价位，条件⟧；不买：跌破 ⟦证伪线⟧。⟦理由：先方向位置、后形态强度，含三件套⟧"
            if m["flags"]:
                reason += "【核对：" + "；".join(m["flags"]) + "】"
            reason += gate_label(m) + f"【预裁：{m['pre_line']}·{m['pre_why']}】"
            _line_cell = ("⟦趋势_归因/趋势_乌江⟧" if m["pre_line"] == "趋势"
                          else m["pre_line"] if m["pre_line"] != "待主裁" else "⟦线别⟧")
            out.append(f"| {m['name']} | {_theme_label(m['theme'], m['concept'])} | "
                       f"{fmt_pct(m['chg'])}（{m['price']:.2f}） | {fmt_vol(m['vr'])} | {m['streak']} | "
                       f"{_line_cell} | {reason} |")
    else:
        out.append("无")
    out.append("")
    out.append("自检：【finalize自动生成】")
    out.append("⟦各线无正式说明：逐线写明无正式的原因（鱼池状态/无方向确认/无拐点等），四线都有正式则删本行⟧")
    out.append("")
    # staging-20261126：观察段已取消，不输出
    out.append("## 下一观察点")
    out.append("")
    out.append("⟦下一观察点：一句，盯正式第一只的守位/走强与大盘关键位⟧")
    out.append("")

    text = "\n".join(out)
    dst = os.path.join(d, f"auction-brief-skeleton-{date}.md")
    with open(dst, "w", encoding="utf-8") as f:
        f.write(text)

    # ---- 分线判定文件（额外产物，不改主骨架一字）----
    JUDGE_SLUG = {"柚子": "youzi", "专家": "expert", "趋势_归因": "trend-guiyin",
                  "趋势_乌江": "trend-wujiang", "ruobing核心": "ruobing"}
    FORMAL_BOILER = ("买点：⟦价位，条件⟧；不买：跌破 ⟦证伪线⟧。"
                     "⟦理由：先方向位置、后形态强度，含三件套⟧")
    WATCH_BOILER = "⟦升级触发：回踩结构位企稳或放量再起⟧；不买：跌破 ⟦证伪线⟧。⟦理由⟧"

    def _seg(prefix):
        seg, on = [], False
        for ln2 in text.split("\n"):
            if ln2.startswith("## "):
                on = ln2.startswith("## " + prefix)
                if on:
                    seg.append(ln2)
                continue
            if on:
                seg.append(ln2)
        while seg and seg[-1] == "":
            seg.pop()
        return seg

    def _strip_boiler(tbl_lines, boiler):
        out2 = []
        for l in tbl_lines:
            cells = [c.strip() for c in l.strip().strip("|").split("|")]
            if cells and cells[-1].startswith(boiler):
                cells[-1] = cells[-1][len(boiler):] or "—"
                l = "| " + " | ".join(cells) + " |"
            out2.append(l)
        return out2

    width_line = next((l for l in text.split("\n") if l.startswith("宽度：")), "")
    common_seg = _seg("候选速览·共同")
    index_seg = _seg("线包索引")
    formal_tbl = [l for l in _seg("四线正式名单") if l.startswith("|")]
    pool_tbl = [l for l in _seg("候选池全表") if l.startswith("|")]
    pool_head, pool_rows_all = pool_tbl[:2], pool_tbl[2:]
    # 本线预裁行（按名称匹配正式草稿行）＋待主裁行
    formal_by_name = {}
    for l in formal_tbl[2:]:
        _cs = [c.strip() for c in l.strip().strip("|").split("|")]
        if _cs:
            formal_by_name[_cs[0]] = l
    judge_files = {}
    for ln in LINES:
        line_seg = _seg(f"候选速览·{ln}")
        line_text = "\n".join(line_seg)
        idx_line = next((l for l in index_seg if l.startswith(f"- {ln}：")), "")
        codes_in_seg = set(re.findall(r"\d{6}", line_text))
        sub_rows = []
        for r in pool_rows_all:
            cs = [c.strip() for c in r.strip().strip("|").split("|")]
            if len(cs) >= 2 and (cs[1] in codes_in_seg or cs[0] in line_text):
                sub_rows.append(r)
        pool_note = "（按本线速览段提及的代码/名称过滤）"
        if not sub_rows:
            sub_rows = pool_rows_all
            pool_note = "（本线速览段未命中候选池行，附全池防漏）"
        mine = [formal_by_name[m["name"]] for m in formal_draft
                if (m["pre_line"] == ln or (ln in ("趋势_归因", "趋势_乌江")
                    and m["pre_line"] == "趋势")) and m["name"] in formal_by_name]
        pending = [formal_by_name[m["name"]] for m in formal_draft
                   if m["pre_line"] == "待主裁" and m["name"] in formal_by_name]
        jf = []
        jf.append(f"<!-- 竞价分线判定文件 {date} · {ln} · staging-20261126 瘦身版：只留本线预裁候选＋本线速览＋必要共用头；机械闸已由骨架逐行过闸（理由格【闸：…】），判定员只在本线预裁范围内取舍 -->")
        jf.append(f"# 分线判定·{ln}")
        jf.append("")
        jf.append("## 共同头部（当日环境，与主骨架同源，不另算）")
        jf.append(width_line)
        jf.extend(common_seg)
        jf.append("")
        jf.append("## 本线包索引")
        jf.append(idx_line)
        jf.append("")
        jf.extend(line_seg)
        jf.append("")
        jf.append(f"## 本线预裁正式草稿（{len(mine)} 行，只在本范围内取舍）")
        jf.append(f"> 理由格统一样式：{FORMAL_BOILER}——正式行理由格保留【核对】【闸】【预裁】标记，定稿时【闸】【预裁】须删、【核对】按 finalize 规则处理。")
        if mine:
            jf.extend(formal_tbl[:2])
            jf.extend(mine)
        else:
            jf.append("无")
        jf.append("")
        jf.append(f"## 待主裁清单（{len(pending)} 行，四线共见，主执行体按契合度裁定）")
        if pending:
            jf.extend(formal_tbl[:2])
            jf.extend(pending)
        else:
            jf.append("无")
        jf.append("")
        jf.append(f"## 候选池附录·本线子集{pool_note}")
        jf.extend(pool_head)
        jf.extend(sub_rows)
        jf.append("")
        jpath = os.path.join(d, f"auction-judge-{JUDGE_SLUG[ln]}-{date}.md")
        with open(jpath, "w", encoding="utf-8") as f:
            f.write("\n".join(jf))
        judge_files[ln] = {"path": jpath, "bytes": os.path.getsize(jpath),
                           "pool_subset": len(sub_rows), "preassigned": len(mine),
                           "pending": len(pending)}

    blanks = text.count("⟦")
    print(json.dumps({
        "ok": True, "skeleton": dst, "fields": fields_path,
        "pool": len(pool), "st_excluded": st_n,
        "formal_draft": len(formal_draft), "watch_draft": len(watch_draft),
        "pool_rest": len(rest), "blanks_total": blanks,
        "formal_names": [m["name"] for m in formal_draft],
        "preassign": pre_counts, "preassigned": len(formal_draft) - n_pending, "pending": n_pending,
        "watch_draft_orig": len(watch_draft_orig),
        "watch_names": [m["name"] for m in watch_draft],
        "width": w,
        "judge_files": judge_files,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
