#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中滚动骨架生成器（rolling_skeleton.py，2026-11-17 建，用户批准「砍执行体轮次」）。

在 rolling_prep.py 打包之后运行：把一趟报告的机械部分预生成，执行体只写判断。
产物两份：
  1) 骨架 md（market-data/rolling-prep/rolling-skeleton-<日期>-<HHMM>.md）：
     点火方向机械计数（照抄 prep 段）、名单下限过滤（照抄 prep 段）、
     盘面广度机械稿（仅全版/午盘：赚钱/亏钱效应代表票，从摘要梯队与涨跌前排机械摘）、
     成稿结构清单（与 rolling_finalize 的组装口径一致，供执行体对照填 fills）。
  2) 字段表 JSON（market-data/rolling-prep/rolling-fields-<日期>-<HHMM>.json）：
     prep 包多桶摘要里每只票的表格机械字段（开盘涨幅/现价涨幅/连涨/量比/黄线/
     5日线形态/市值），rolling_finalize 按名称取用，执行体不许在 fills 里重复给。

用法：python3 rolling_skeleton.py --date 2026-11-17 --label 1400 --time 14:00 \
        --form selection|full|increment|midday [--prep <prep包路径>]
stdout 输出 JSON 计数；prep 缺失/解析失败 exit 2（执行体回退旧手工流程）。
"""
import argparse, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import rolling_pool as _rp
except Exception:
    _rp = None

WS = os.path.expanduser("~/workspace")
PREP_DIR = os.path.join(WS, "market-data/rolling-prep")
LINES = ["柚子", "专家", "趋势", "趋势_归因", "趋势_乌江", "ruobing核心"]  # 2026-11-24 用户定：趋势线按来源标 趋势_归因/趋势_乌江（与 auction_brief_finalize.py 同口径）
FORMS = ("selection", "full", "increment", "midday")

ROW_RE = re.compile(r"^- (.+?) (\d{6})｜(.+)$")
PCT_RE = re.compile(r"([+-]\d+\.\d+%)")


def _pct_after(text, key):
    """取 '开盘 +0.35%' / '黄线 未核' 这类字段的显示值。"""
    m = re.search(re.escape(key) + r"\s*(\S+)", text)
    return m.group(1) if m else "未核"


def parse_bucket_row(line):
    """解析多桶摘要一行 → 机械字段 dict；解析不了返回 None。"""
    m = ROW_RE.match(line.strip())
    if not m:
        return None
    name, code, rest = m.group(1).strip(), m.group(2), m.group(3)
    parts = rest.split("｜")
    if len(parts) < 9:
        return None
    pm = re.match(r"^(\S+)\s+([+-]\d+\.\d+%)$", parts[0].strip())
    if not pm:
        return None
    price, pct = pm.group(1), pm.group(2)
    vol_raw = parts[4].strip()
    if vol_raw.startswith("量比"):
        v = vol_raw[2:].strip()
        vol = f"量比 {v}" if v else "未核"
    else:
        vol = "未核"
    ma5_raw = parts[6].strip()
    if ma5_raw.startswith("5日线"):
        ma5 = ma5_raw
    else:
        ma5 = "未核"
    streak_raw = parts[7].strip()
    sm = re.search(r"连涨\s*(\d+)\s*天", streak_raw)
    streak = sm.group(1) if sm else "未核"
    cap_raw = parts[8].strip()
    cm = re.search(r"市值\s*(\S+)", cap_raw)
    return {
        "name": name, "code": code, "price": price, "pct": pct,
        "open_pct": _pct_after(parts[3], "开盘"),
        "vol": vol,
        "yellow": _pct_after(parts[5], "黄线"),
        "ma5": ma5, "streak": streak,
        "mktcap": cm.group(1) if cm else "未核",
    }


def parse_alt_bucket_row(line):
    """低涨幅/跌幅异动桶行（格式与多桶摘要行不同）→ 最小字段 dict；解析不了返回 None。
    跌幅桶：-3.28%（478.78）｜…｜量比 1.18；低涨幅桶：7.15 +2.00%｜换手 …。
    均线/连涨/市值由 gate2 从主档与 base_info 现算，行内字段只取价/涨幅/量比。"""
    m = re.match(r"^- (.+?) (\d{6})｜(.+)$", line.strip())
    if not m:
        return None
    name, code, rest = m.group(1).strip(), m.group(2), m.group(3)
    first = rest.split("｜")[0].strip()
    price = pct = None
    dm = re.match(r"^([+-]\d+\.\d+)%（([\d.]+)）$", first)
    if dm:
        pct, price = dm.group(1) + "%", dm.group(2)
    else:
        lm = re.match(r"^([\d.]+)\s+([+-]\d+\.\d+)%$", first)
        if lm:
            price, pct = lm.group(1), lm.group(2) + "%"
    if price is None:
        return None
    vol = "未核"
    vm = re.search(r"量比\s*([\d.]+)", rest)
    if vm:
        vol = f"量比 {vm.group(1)}"
    return {"name": name, "code": code, "price": price, "pct": pct,
            "open_pct": "未核", "vol": vol, "yellow": "未核",
            "ma5": "未核", "streak": "未核", "mktcap": "未核"}


def parse_mentioned_names(text):
    """解析 prep 包「今日已提及（滚动口径）」段 → 股票名列表（首现顺序）。

    段格式（rolling_prep.mentioned_section）：标题行后空行，接着
    「共 N 只（来源：X）：」一行＋顿号分隔的名字行（单行）；无名单时段内是
    「无（首趟或源缺失）。」或「（汇总失败：…）」，返回空列表。
    rolling_finalize 的正式名单对撞拦截与本函数共用此解析。
    """
    names, on = [], False
    for ln in text.split("\n"):
        if ln.startswith("## 今日已提及"):
            on = True
            continue
        if on and (ln.startswith("## ") or ln.startswith("# ")):
            break
        if on and "、" in ln:
            for part in ln.split("、"):
                n = part.strip().rstrip("。").strip()
                if n and n not in names:
                    names.append(n)
    return names


def parse_prep(text):
    """把 prep 包拆成：摘要头、点火段、下限过滤段、已提及段、广度机械稿原料、字段表。"""
    out = {"snap_title": "", "width": "", "ignition_md": "", "floor_md": "",
           "buckets_md": "", "overseas_md": "",
           "mentioned": parse_mentioned_names(text),
           "fields": {}, "zt_names": [], "gain_names": [], "lose_names": []}
    lines = text.split("\n")
    # 摘要头：第一条 # 盯盘摘要 行 + 宽度行
    for ln in lines:
        if ln.startswith("# 盯盘摘要"):
            out["snap_title"] = ln[2:].strip()
        if ln.startswith("宽度：") and not out["width"]:
            out["width"] = ln.strip()
    # 点火段 / 下限过滤段（prep 内固定标题）
    def grab(start_pred, end_preds):
        buf, on = [], False
        for ln in lines:
            if start_pred(ln):
                on = True
            elif on and any(p(ln) for p in end_preds):
                break
            if on:
                buf.append(ln)
        return "\n".join(buf).strip()
    out["ignition_md"] = grab(
        lambda l: l.startswith("## 点火方向机械计数"),
        [lambda l: l.startswith("## 名单下限过滤"), lambda l: l.startswith("# 盘中多桶摘要")])
    out["floor_md"] = grab(
        lambda l: l.startswith("## 名单下限过滤"),
        [lambda l: l.startswith("# 盘中多桶摘要")])
    # 五桶扫描面整段（多桶摘要标题至文件尾）——2026-11-24 起骨架自带，
    # 执行体只读骨架判定、不再通读 prep 包。
    bidx = next((i for i, l in enumerate(lines) if l.startswith("# 盘中多桶摘要")), None)
    out["buckets_md"] = "\n".join(lines[bidx:]).strip() if bidx is not None else ""
    # 外围联动块（摘要内最后一处「外围联动：」至点火段标题前）
    oidx = [i for i, l in enumerate(lines) if l.startswith("外围联动：")]
    if oidx:
        s = oidx[-1]
        e = next((i for i in range(s + 1, len(lines))
                  if lines[i].startswith("## 点火方向机械计数")), len(lines))
        out["overseas_md"] = "\n".join(lines[s:e]).strip()
    else:
        out["overseas_md"] = ""
    # 广度原料：摘要内的涨停梯队 / 全市场涨幅前20 / 全市场跌幅前10（多桶摘要之前）
    section = ""
    for ln in lines:
        if ln.startswith("# 盘中多桶摘要"):
            break
        if ln.startswith("涨停梯队"):
            section = "zt"
            continue
        if ln.startswith("全市场涨幅前20"):
            section = "gain"
            continue
        if ln.startswith("全市场跌幅前10"):
            section = "lose"
            continue
        if ln.startswith(("池内", "外围", "## 点火", "## 名单")):
            section = ""
        elif section and ln.strip() and not ln.startswith("- ") and ln.rstrip().endswith("："):
            section = ""
        if section and ln.startswith("- "):
            mm = re.match(r"^- (.+?) \d{6}｜\S+｜([+-]\d+\.\d+%)", ln)
            if mm:
                out[section + "_names"].append((mm.group(1), mm.group(2)))
    # 字段表：低涨幅/跌幅异动桶（多桶摘要之前）＋多桶摘要的所有桶行（同代码先到为准）
    # 2026-11-26 闸门脚本化：候选面须与 prep 口径一致（五桶＋低涨幅＋跌幅并集），
    # 此前只扫多桶摘要，低涨幅/跌幅桶的票不进闸面、逼执行体手查——已改。
    src = None
    for ln in lines:
        if ln.startswith("## 低涨幅异动桶"):
            src = "lowgain"
            continue
        if ln.startswith("## 跌幅异动桶"):
            src = "dip"
            continue
        if ln.startswith("# 盘中多桶摘要"):
            src = "main"
            continue
        if src and (ln.startswith("## ") or ln.startswith("# ")):
            if src in ("lowgain", "dip"):
                src = None
            continue
        if src:
            r = None
            if src in ("lowgain", "dip"):
                r = parse_alt_bucket_row(ln) or parse_bucket_row(ln)
            else:
                r = parse_bucket_row(ln)
            if r and r["code"] not in out["fields"]:
                r["src"] = src
                out["fields"][r["code"]] = r
    return out



BUCKET_KEEP = 10  # slimming rule: each bucket keeps header + first 10 rows

def _f(x):
    try: return float(str(x).replace("%","").replace(",",""))
    except Exception: return None

def board_kind(code):
    return "gem" if code.startswith(("300","301","688","689")) else "main"

def gate_of(r, mentioned_set, ma20map):
    """Mechanical gates (staging): returns (zone, reasons). zone in pass/watch/ban.
    Floors: price<MA20, price<MA5 (from fields ma5 string), mktcap<20yi -> ban.
    Dip exemption: pct<0 and only MA5 hit -> pass(soft).
    Gain gates: pct>+10 ban; main >+6 watch; gem >=+9 watch. Mentioned -> ban(formal)."""
    reasons = []
    pct = _f(r.get("pct")); price = _f(r.get("price")); cap = _f(r.get("mktcap"))
    ma5s = str(r.get("ma5") or "")
    hits = []
    if cap is not None and cap < 20: hits.append(f"市值{cap:.0f}亿<20亿")
    if "5日线下" in ma5s: hits.append("MA5下")
    ma20 = (ma20map or {}).get(r.get("code"))
    if ma20 is not None and price is not None and price < ma20: hits.append(f"MA20下(线{ma20:.2f})")
    soft = pct is not None and pct < 0 and hits == ["MA5下"]
    if hits and not soft: reasons += hits
    if r.get("name") in mentioned_set: reasons.append("已提及排重")
    if pct is not None and pct > 10.0: reasons.append(f"涨幅{pct:+.2f}%>+10%禁入")
    if reasons: return "ban", reasons
    watch = []
    if pct is not None:
        if board_kind(r.get("code") or "") == "main" and pct > 6.0: watch.append(f"主板涨幅{pct:+.2f}%>+6%降观察")
        if board_kind(r.get("code") or "") == "gem" and pct >= 9.0: watch.append(f"双创涨幅{pct:+.2f}%>=+9%降观察")
    if soft: watch.append("跌幅通道仅触MA5(软提示)")
    if watch: return "watch", watch
    return "pass", []

def ma20_map(fields):
    """MA20 (prev19 closes + current price)/20 from qfq5y archive; missing -> absent."""
    arch = os.path.join(WS, "market-data/qfq5y"); out = {}
    for code, r in fields.items():
        price = _f(r.get("price"))
        if price is None: continue
        try:
            rows = json.load(open(os.path.join(arch, f"{code}.json"), encoding="utf-8"))
            closes = [x["close"] for x in rows]
            if len(closes) >= 19: out[code] = (sum(closes[-19:]) + price) / 20
        except Exception: pass
    return out

def fact_phrase(r, ma20map):
    bits = []
    ma20 = (ma20map or {}).get(r.get("code"))
    price = _f(r.get("price"))
    if ma20 is not None and price is not None: bits.append(f"距MA20 {(price/ma20-1)*100:+.1f}%")
    bits.append(str(r.get("ma5") or "MA5未核"))
    bits.append(str(r.get("vol") or "量比未核"))
    bits.append(f"涨幅{r.get('pct')} 开盘{r.get('open_pct')} 连涨{r.get('streak')}天 黄线{r.get('yellow')} 市值{r.get('mktcap')}")
    return "；".join(bits)

# ---------- 2026-11-26 闸门全脚本化（用户定：闸全部脚本化，执行体只判定） ----------
# 事实一律从一手数据源现算（前复权主档/base_info/本趟快照原始行），不依赖桶行
# 文本里可能缺失的字段；此前 gate_of 靠桶行字段、缺项即静默放行，逼执行体逐只手查。
_ARCH_CACHE = {}
_BASE_INFO = None


def _base_info():
    global _BASE_INFO
    if _BASE_INFO is None:
        try:
            _BASE_INFO = json.load(open(os.path.join(WS, "market-data/base_info.json"),
                                        encoding="utf-8"))
        except Exception:
            _BASE_INFO = {}
    return _BASE_INFO


def _board_limit_pct(code):
    if code.startswith(("688", "689", "300", "301")):
        return 19.6
    if code.startswith(("920", "8", "4")):
        return 29.4
    return 9.8


def archive_facts(code, price, date):
    """主档（不含当日）＋现价补当日：距MA5/MA20、连涨天数、昨高昨低、近5/10日高点。"""
    if code in _ARCH_CACHE:
        rows = _ARCH_CACHE[code]
    else:
        try:
            rows = json.load(open(os.path.join(WS, "market-data/qfq5y", f"{code}.json"),
                                  encoding="utf-8"))
            if isinstance(rows, dict):
                rows = rows.get("data", [])
        except Exception:
            rows = []
        _ARCH_CACHE[code] = rows
    out = {}
    if price is None:
        return out
    hist = [r for r in rows if str(r.get("date", "")) < date]
    if not hist:
        return out
    closes = [r["close"] for r in hist]
    if len(closes) >= 4:
        out["ma5_dist"] = (price / ((sum(closes[-4:]) + price) / 5) - 1) * 100
    if len(closes) >= 19:
        out["ma20_dist"] = (price / ((sum(closes[-19:]) + price) / 20) - 1) * 100
    seq = closes + [price]
    streak = 0
    for i in range(len(seq) - 1, 0, -1):
        if seq[i] > seq[i - 1]:
            streak += 1
        else:
            break
    out["streak"] = streak
    out["prev_high"] = hist[-1].get("high")
    out["prev_low"] = hist[-1].get("low")
    if len(hist) >= 5:
        out["high5"] = max(r["high"] for r in hist[-5:])
    if len(hist) >= 10:
        out["high10"] = max(r["high"] for r in hist[-10:])
    return out


def raw_snap_rows(path):
    """本趟快照原始行 {code: price/pct/high/low/prev/黄线距}，供炸板与回踩事实。"""
    out = {}
    if not path:
        return out
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return out
    for r in (d.get("rows", []) if isinstance(d, dict) else d) or []:
        try:
            price = float(r.get("trade") or 0)
            prev = float(r.get("settlement") or 0)
            vol = float(r.get("volume") or 0)
            amt = float(r.get("amount") or 0)
            high = float(r.get("high") or 0)
            low = float(r.get("low") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or prev <= 0:
            continue
        vd = None
        if vol > 0 and amt > 0:
            vwap = amt / vol
            if low > 0 and high > 0 and low * 0.98 <= vwap <= high * 1.02:
                vd = (price / vwap - 1) * 100
        out[r.get("code") or ""] = {"price": price, "pct": (price / prev - 1) * 100,
                                    "high": high, "low": low, "prev": prev,
                                    "vwap_dist": vd}
    return out


def gate2(r, snap, facts, mentioned_set):
    """全机械闸（2026-11-26 定版）。返回 (zone, reasons, fact_str)。
    zone: pass / ban（硬闸，翻案无效）/ ban_soft（连涨≥5、涨幅闸：翻案须按闸因写明依据）。
    观察档已取消，原 watch 级按此二分：结构性闸（均线/市值/派发/封板/>+10%）为硬闸，
    连涨与涨幅闸保留规则书原有的例外通道、归可翻案。"""
    code = r.get("code") or ""
    name = r.get("name") or ""
    pct = _f(r.get("pct"))
    price = _f(r.get("price"))
    bi = _base_info().get(code, {})
    reasons, soft = [], []
    if bi.get("st") or "ST" in name:
        reasons.append("ST")
    if name in mentioned_set:
        reasons.append("已提及排重")
    lim = _board_limit_pct(code)
    if pct is not None and pct >= lim:
        reasons.append(f"已封板{pct:+.1f}%")
    elif pct is not None and pct > 10.0:
        reasons.append(f"涨幅{pct:+.1f}%>+10%禁入")
    if snap and snap.get("high") and snap.get("prev") and price:
        hpct = (snap["high"] / snap["prev"] - 1) * 100
        dd = (price / snap["high"] - 1) * 100
        if hpct >= lim - 0.5 and dd <= -7.0:
            reasons.append(f"炸板派发(今高回落{dd:.1f}%)")
    yd = snap.get("vwap_dist") if snap else None
    volr = None
    vm = re.search(r"([\d.]+)", str(r.get("vol") or ""))
    if vm:
        try:
            volr = float(vm.group(1))
        except Exception:
            pass
    if yd is not None and yd <= -3.0 and volr is not None and volr >= 2.5:
        reasons.append(f"派发(黄线下{yd:.1f}%＋量比{volr:.1f})")
    cap = _f(r.get("mktcap")) or bi.get("mktcap_yi")
    if cap is not None and cap > 0 and cap < 20:
        reasons.append(f"市值{cap:.0f}亿<20亿")
    ma5d = facts.get("ma5_dist")
    ma20d = facts.get("ma20_dist")
    if ma20d is not None and ma20d < 0:
        reasons.append(f"MA20下{ma20d:.1f}%")
    if ma5d is not None and ma5d < 0:
        dip_exempt = (r.get("src") == "dip" and pct is not None and pct < 0
                      and not reasons)
        if not dip_exempt:
            reasons.append(f"MA5下{ma5d:.1f}%")
    if pct is not None:
        if board_kind(code) == "main" and pct > 6.0:
            soft.append(f"主板涨幅{pct:+.1f}%>+6%闸(翻案须写明龙头/前排身位＋未透支依据＋承接型买点)")
        if board_kind(code) == "gem" and pct >= 9.0:
            soft.append(f"双创涨幅{pct:+.1f}%≥+9%闸(翻案须写明龙头/前排身位＋未透支依据＋承接型买点)")
    streak = facts.get("streak")
    if streak is not None and streak >= 5:
        soft.append(f"连涨{streak}天(翻案须理由写明依据)")
    bits = []
    if streak is not None:
        bits.append(f"连涨{streak}天")
        if streak == 4:
            bits.append("连涨4天:进正式须当日回踩承接")
    if ma5d is not None:
        bits.append(f"距MA5 {ma5d:+.1f}%")
    if ma20d is not None:
        bits.append(f"距MA20 {ma20d:+.1f}%")
    bits.append(str(r.get("vol") or "量比未核"))
    if yd is not None:
        bits.append(f"黄线{yd:+.1f}%")
    if cap:
        bits.append(f"市值{cap:.0f}亿")
    if snap and snap.get("high") and price and snap["high"] > price:
        bits.append(f"今高回落{(price / snap['high'] - 1) * 100:.1f}%")
    if snap and snap.get("low") and snap.get("prev") and price:
        rec = (price - snap["low"]) / snap["prev"] * 100
        if rec >= 2:
            bits.append(f"自低点回升{rec:.1f}点")
    h5 = facts.get("high5")
    if h5 and price:
        bits.append(f"5日高{h5:.2f}(距现价{(h5 / price - 1) * 100:+.1f}%)")
    if facts.get("prev_high"):
        bits.append(f"昨高{facts['prev_high']:.2f}")
    if r.get("src"):
        bits.append(f"来源:{r['src']}")
    fstr = "；".join(bits)
    if reasons:
        return "ban", reasons, fstr
    if soft:
        return "ban_soft", soft, fstr
    return "pass", [], fstr


def draft_card(r, facts, snap, form, label):
    """草稿卡（2026-11-27 用户点选「预填再加深」）：买点串＋事实串＋时段标，价位全现算。
    只给事实与价位、不给结论词；判定改写后使用，原样照抄由 finalize 标记。"""
    price = _f(r.get("price"))
    pct = _f(r.get("pct"))
    if price is None:
        return None
    vd = snap.get("vwap_dist") if snap else None
    vwap = price / (1 + vd / 100) if vd is not None else None
    ma5d = facts.get("ma5_dist")
    ma5p = price / (1 + ma5d / 100) if ma5d is not None else None
    low = snap.get("low") if snap else None
    inval_cands = [(v, t) for v, t in
                   [(ma5p, "MA5"), (facts.get("prev_low"), "昨低")] if v]
    inval = max(inval_cands) if inval_cands else (None, "")
    inval_s = f"跌破 {inval[0]:.2f}（{inval[1]}）" if inval[0] else "跌破结构位（未核）"
    trigs = [(facts.get("prev_high"), "昨高"), (facts.get("high5"), "5日高")]
    above = [(v, t) for v, t in trigs if v and v > price]
    if pct is not None and pct < 0:
        if vwap and low:
            buy = f"买点：站回黄线 {vwap:.2f} 上方企稳；不买：跌破今低 {low:.2f}"
        elif vwap:
            buy = f"买点：站回黄线 {vwap:.2f} 上方企稳；不买：{inval_s}"
        else:
            buy = f"买点：企稳确认（黄线未核）；不买：{inval_s}"
    elif above:
        tv, tt = min(above)
        gap = (tv / price - 1) * 100
        if gap <= 3.0:
            buy = f"买点：放量站稳 {tv:.2f}（{tt}，距现价 {gap:+.1f}%）；不买：{inval_s}"
        else:
            ref = f"黄线 {vwap:.2f}" if vwap else (f"今低 {low:.2f}" if low else "日内结构位")
            buy = (f"买点：触发位 {tv:.2f}（{tt}）距现价 {gap:+.1f}% 超可达档，"
                   f"须改写日内结构位（{ref}）；不买：{inval_s}")
    else:
        ref = f"，回踩不破黄线 {vwap:.2f} 企稳" if vwap else ""
        buy = f"买点：现价 {price:.2f} 已过昨高/5日高{ref}；不买：{inval_s}"
    fb = []
    st = facts.get("streak")
    if st is not None:
        fb.append(f"连涨{st}天")
    vm = re.search(r"([\d.]+)", str(r.get("vol") or ""))
    if vm:
        fb.append(f"量比 {vm.group(1)}")
    if vd is not None:
        fb.append(f"黄线 {vd:+.1f}%")
    if ma5d is not None:
        fb.append(f"距MA5 {ma5d:+.1f}%")
    ma20d = facts.get("ma20_dist")
    if ma20d is not None:
        fb.append(f"距MA20 {ma20d:+.1f}%")
    if snap and snap.get("high") and snap["high"] > price:
        fb.append(f"今高回落 {(price / snap['high'] - 1) * 100:.1f}%")
    if snap and snap.get("low") and snap.get("prev"):
        rec = (price - snap["low"]) / snap["prev"] * 100
        if rec >= 2:
            fb.append(f"自低点回升 {rec:.1f} 点")
    h5 = facts.get("high5")
    if h5:
        fb.append(f"5日高 {h5:.2f}（距现价 {(h5 / price - 1) * 100:+.1f}%）")
    horizon = "博弈次日" if (form == "midday" or label in ("1400", "1130")) else "博弈日内"
    # parts（2026-11-30 判定瘦身）：结构化价位组件供 rolling_merge 按裁决
    # buy_type 机械拼买点串/触发判定，判定员不再手写买点串与理由全文。
    parts = {"price": price, "pct": pct,
             "vwap": round(vwap, 2) if vwap else None,
             "low": low, "high": snap.get("high") if snap else None,
             "ma5": round(ma5p, 2) if ma5p else None,
             "prev_low": facts.get("prev_low"),
             "prev_high": facts.get("prev_high"),
             "high5": facts.get("high5"),
             "inval": round(inval[0], 2) if inval[0] else None,
             "inval_label": inval[1] or None}
    return {"buy": buy, "facts": "；".join(fb), "horizon": horizon,
            "parts": parts}


def slim_buckets(buckets_md):
    """Keep bucket headers + first BUCKET_KEEP rows per bucket; note truncation."""
    out, keep = [], 0
    for ln in buckets_md.split("\n"):
        if ln.startswith("## "):
            keep = 0; out.append(ln); continue
        if ln.startswith("- "):
            keep += 1
            if keep <= BUCKET_KEEP: out.append(ln)
            elif keep == BUCKET_KEEP + 1: out.append(f"（本桶截断：仅列前 {BUCKET_KEEP} 行，余略；截断规则见骨架头部）")
            continue
        if not ln.startswith("- "): out.append(ln)
    return "\n".join(out)


def group_bans(gated):
    """硬闸名单按闸因分组（2026-11-26 瘦身）：逐只 249 行 → 每闸因一行，
    名字齐全可审计；判定只面对过闸/可翻案两档，不逐行读硬闸。"""
    groups = {}
    for r, reasons in gated:
        groups.setdefault("、".join(reasons), []).append(r["name"])
    return [f"- {key}（{len(names)} 只）：{'、'.join(names)}"
            for key, names in sorted(groups.items(), key=lambda kv: -len(kv[1]))]


_BUCKET_ROW = re.compile(r"^- (.+?)\s+\d{6}｜[\d.]+ ([+-][\d.]+%)")
_LOWGAIN_ROW = re.compile(
    r"^- (.+?)\s+\d{6}｜[\d.]+ ([+-][\d.]+%)｜换手 ([\d.]+%)｜距MA5 [^｜]*｜距MA20 [^｜]*｜(.*)$")
_DIP_ROW = re.compile(
    r"^- (.+?)\s+\d{6}｜([+-][\d.]+%)（[\d.]+）｜自低点回升 ([+-][\d.]+%)｜额 ([\d.]+亿)"
    r"｜距MA5 [^｜]*｜距MA20 [^｜]*｜连跌 (\d+天)｜量比 [\d.]+$")


def compact_buckets(buckets_md, top=8):
    """五桶压成每桶一行（2026-11-26 瘦身）：桶名＋前 8 只名称涨幅。判定面在
    机械闸段，桶段只作广度背景；解析不了的行原样保留、不丢数据。"""
    out, cur = [], None

    def flush():
        if cur is not None:
            out.append(cur[0])
            if cur[1]:
                out.append("、".join(cur[1]))

    for ln in buckets_md.split("\n"):
        if ln.startswith("## "):
            flush()
            cur = [re.sub(r"列前 \d+", f"前 {top} 只", ln), []]
            continue
        if ln.startswith("# "):
            flush()
            cur = None
            out.append(ln)
            continue
        m = _BUCKET_ROW.match(ln)
        if m and cur is not None:
            if len(cur[1]) < top:
                cur[1].append(f"{m.group(1)} {m.group(2)}")
            continue
        if ln.startswith("- ") and cur is not None:
            cur[1].append(ln)  # 异格式行整行保留（罕见）
            continue
        if ln.strip():
            flush()
            cur = None
            out.append(ln)
    flush()
    return "\n".join(out)


_FLOOR_DROP = ("## 名单下限过滤", "## 涨幅闸分级", "## 观察池触发预检")


def slim_floor_span(text):
    """floor 段瘦身（2026-11-26）：下限过滤/涨幅闸分级与机械闸重复、观察池
    触发预检与 finalize 走强名单重复，整段删；低涨幅/跌幅异动桶压行（留桶
    自有字段、删与闸门事实重复的字段）；可达性预检/今日已提及原样保留。"""
    out, mode = [], "keep"
    for ln in text.split("\n"):
        if ln.startswith("## "):
            if any(ln.startswith(h) for h in _FLOOR_DROP):
                mode = "drop"
                continue
            mode = ("lowgain" if ln.startswith("## 低涨幅异动桶") else
                    "dip" if ln.startswith("## 跌幅异动桶") else "keep")
            out.append(ln)
            continue
        if mode == "drop":
            continue
        if mode == "lowgain" and ln.startswith("- "):
            m = _LOWGAIN_ROW.match(ln)
            out.append(f"- {m.group(1)} {m.group(2)}｜换手 {m.group(3)}｜{m.group(4)}"
                       if m else ln)
            continue
        if mode == "dip" and ln.startswith("- "):
            m = _DIP_ROW.match(ln)
            out.append(f"- {m.group(1)} {m.group(2)}｜自低点回升 {m.group(3)}"
                       f"｜额 {m.group(4)}｜连跌 {m.group(5)}" if m else ln)
            continue
        out.append(ln)
    return "\n".join(out)

def deepwater_names(date):
    """竞价深水段名单（2026-12-18 深水企稳升正式通道）：读当日
    《竞价超预期+深水低开》报告（含刷新版）「## 深水低开」段表格首列名。
    文件缺失返回空集（通道自动关闭、不报错）。"""
    import glob as _glob
    names = set()
    pats = [os.path.join(WS, "goals/goal/hidden_files",
                         f"竞价超预期+深水低开-{date}*.md")]
    for path in sorted(_glob.glob(pats[0])):
        try:
            text = open(path, encoding="utf-8").read()
        except Exception:
            continue
        on = False
        for ln in text.split("\n"):
            if ln.startswith("## 深水低开"):
                on = True
                continue
            if on and ln.startswith("## "):
                break
            if on and ln.startswith("|"):
                cells = [c.strip() for c in ln.strip("|").split("|")]
                if cells and cells[0] and cells[0] not in ("名称",) \
                        and not set(cells[0]) <= set("-: "):
                    names.add(cells[0].replace("**", "").strip())
    return names


def upgrade_channel(name, snap, pool_entry, deep_set):
    """升正式通道判定（2026-12-18 用户定）：深水段票企稳（站回黄线或
    翻红）/观察池预写触发价已到 → 返回通道标注串，否则 None。
    只解决「已提及排重」一道闸，其余硬闸照旧拦截。"""
    price = snap.get("price") if snap else None
    if pool_entry and pool_entry.get("trigger_price") and price:
        trig = pool_entry["trigger_price"]
        if price >= trig:
            return f"观察池触发升正式（触发价 {trig:.2f} 已到，现价 {price:.2f}）"
    if name in deep_set and snap:
        vd = snap.get("vwap_dist")
        pct = snap.get("pct")
        if vd is not None and vd >= 0:
            return f"深水企稳升正式（站回黄线 {vd:+.1f}%）"
        if pct is not None and pct >= 0:
            return f"深水企稳升正式（翻红 {pct:+.2f}%）"
    return None


def trigger_precheck(date, label, fields_by_name, static):
    """Watch-pool trigger precheck: pool entries (before this label) with a written
    trigger price; hit when current price >= trigger price. Current price from fields
    table first, else static snapshot rows are unavailable -> skip."""
    lines = ["## 观察池触发预检（机械，staging：预写触发价 vs 本趟价）", ""]
    pool = {}
    if static and static.get("pool"): pool = static["pool"]
    elif _rp is not None:
        try: pool = _rp.parse_pool(date, before_label=label)
        except Exception: pool = {}
    hits, miss = [], 0
    for name, e in pool.items():
        trig = e.get("trigger_price")
        if not trig: continue
        code = fields_by_name.get(name)
        r = None
        if code: 
            pass
        cur = None
        for c2, r2 in (static or {}).get("_cur_by_code", {}).items():
            if r2.get("name") == name: cur = r2
        if cur is None: miss += 1; continue
        if cur["price"] >= trig: hits.append(f"- {name}：触发价 {trig:.2f} 已到（现价 {cur['price']:.2f}，{cur['pct']:+.2f}%）")
    if hits: lines += hits
    else: lines.append("无触发已到的观察池票（或现价不可得）。")
    lines.append(f"（池内带预写触发价者逐只核对；现价不可得 {miss} 只未核）")
    return "\n".join(lines), len(hits)

def breadth_draft(parsed):
    """赚钱/亏钱效应机械稿：涨停梯队前 6＋涨幅前排未封板前 4 / 跌幅前 6。"""
    zt = parsed["zt_names"][:6]
    extra = [x for x in parsed["gain_names"] if x not in zt][:4]
    earn = "、".join(f"{n} {p}" for n, p in zt + extra) or "（摘要无梯队数据，执行体自填）"
    lose = "、".join(f"{n} {p}" for n, p in parsed["lose_names"][:6]) or "（摘要无跌幅数据，执行体自填）"
    return earn, lose


NOTES_NOTE = ("走强名单由 finalize 机械生成（已提及池 x 本趟快照：涨幅扩大>=2点／创日内新高／"
              "预写触发价已到，三居一），判定员不再手写 notes 走强行；fills.notes 即使带了也会被忽略。"
              "本趟说明段已取消（2026-11-26 定），fills 不必再写 meta。"
              "正式名单含今日已提及的票会被 finalize 对撞拦截报错（exit 3），不许硬塞正式名单；""唯一例外是草稿卡标「升正式通道」的深水企稳/观察池触发票，裁决须带 upgrade:true 且 basis 写明企稳/触发事实。"
              "观察段已取消（2026-11-26 定版）：fills.watch 不再渲染）")


VERDICT_NOTE = ("裁决（2026-11-30 判定瘦身）：执行体只写短裁决 JSON"
                "（rolling-verdict-<日期>-<HHMM>.json），逐只只有 "
                "{name,line,tier=正式,dir,buy_type,basis≤40字}，"
                "买点串/题材/触发/理由由 rolling_merge.py 按草稿卡 parts 机械拼装，"
                "再走 rolling_finalize 全套硬校验发送；不许再手写 fills 全文。")


def structure_note(form):
    if form == "selection":
        return ("成稿结构（选股版）：# 标题 → **一句话结论** → ## 正式名单（四线合并一表＋线别列）"
                " → ## 走强名单（finalize 机械生成，有才有，表） → 固定尾句（无观察段）。"
                + VERDICT_NOTE + "裁决字段：conclusion、picks[]。" + NOTES_NOTE + "。")
    if form in ("full", "midday"):
        return ("成稿结构（全版/午盘）：# 标题 → **一句话结论** → ## 四线分段正式名单（带触发列）"
                " → ## 走强名单（finalize 机械生成，有才有，表） → ## 盘面广度"
                " → ## 当时情况 → ## 各线看法"
                " → 固定尾句（无观察段）。"
                + VERDICT_NOTE + "裁决字段：conclusion、picks[]、"
                "situation{定性,关键数字,钱往哪搬,情绪,下一观察点}（各≤2句）、"
                "views{线名:一句≤60字}、leads{线名:一句}（可省）、"
                "breadth{earn,lose}（缺省用骨架机械稿）、" + NOTES_NOTE + "。")
    return ("成稿结构（增量）：# 标题 → **一句话结论** → ## 变化定性（相对 base_time 趟）"
            " → ## 增量名单（### 四线分段，带触发列） → ## 走强名单（finalize 机械生成，有才有，表）"
            " → ## 降级提示"
            " → 固定尾句（无观察段）。"
            + VERDICT_NOTE + "裁决字段：conclusion、base_time、changes[≤5行短句]、"
            "picks[]、downgrades[{name,basis≤30字}]（现价涨幅由脚本按本趟字段表拼）、"
            + NOTES_NOTE + "。")


def main():
    ap = argparse.ArgumentParser(description="盘中滚动骨架生成器")
    ap.add_argument("--date", required=True)
    ap.add_argument("--label", required=True, help="HHMM，如 1400")
    ap.add_argument("--time", required=True, help="档位时间显示，如 14:00 / 9:32")
    ap.add_argument("--form", required=True, choices=FORMS)
    ap.add_argument("--prep", default=None)
    ap.add_argument("--out-dir", default=None, help="staging: output dir override (default PREP_DIR)")
    ap.add_argument("--static", default=None, help="staging: rolling-static JSON from rolling_static_prep.py")
    args = ap.parse_args()
    out_dir = args.out_dir or PREP_DIR
    date, label = args.date, args.label
    prep_path = args.prep or os.path.join(PREP_DIR, f"rolling-prep-{date}-{label}.md")
    if not os.path.exists(prep_path):
        print(json.dumps({"ok": False, "exit": 2, "error": f"prep 包不存在：{prep_path}"},
                         ensure_ascii=False))
        return 2
    parsed = parse_prep(open(prep_path, encoding="utf-8").read())
    if not parsed["fields"]:
        print(json.dumps({"ok": False, "exit": 2, "error": "prep 包多桶摘要解析出 0 只字段"},
                         ensure_ascii=False))
        return 2

    fields_path = os.path.join(out_dir, f"rolling-fields-{date}-{label}.json")
    by_name = {}
    for code, r in parsed["fields"].items():
        by_name.setdefault(r["name"], code)
    with open(fields_path, "w", encoding="utf-8") as f:
        json.dump({"date": date, "label": label, "by_code": parsed["fields"],
                   "by_name": by_name}, f, ensure_ascii=False)

    # ---- staging gates (mechanical, computed here; judgement sees only pass candidates) ----
    static = None
    if args.static and os.path.exists(args.static):
        try: static = json.load(open(args.static, encoding="utf-8"))
        except Exception: static = None
    if _rp is not None:
        try:
            if static is None:
                static = {"pool": _rp.parse_pool(date, before_label=label)}
            _sp = _rp.snapshot_for(date, label)
            if _sp: static["_cur_by_code"] = _rp.load_snapshot(_sp)
        except Exception: pass
    mentioned_set = set(parsed["mentioned"])
    if static and static.get("pool"):
        mentioned_set |= set(static["pool"].keys())
    snap_path = None
    if _rp is not None:
        try:
            snap_path = _rp.snapshot_for(date, label)
        except Exception:
            snap_path = None
    raw = raw_snap_rows(snap_path)
    # 点火成员补面（2026-11-26 回放实证）：执行体常从点火方向成员里挑票（如 14:00
    # 金龙机电），这些名字不在桶行里、原先不进闸面，逼执行体手查 K 线——补进闸面，
    # 价格/涨幅取本趟快照原始行，src=ignition。
    cand = dict(parsed["fields"])
    try:
        name2code = json.load(open(os.path.join(WS, "pdf-tools/stock_names.json"),
                                   encoding="utf-8"))
    except Exception:
        name2code = {}
    have_names = {r["name"] for r in cand.values()}
    for nm in re.findall(r"([一-龥][一-龥A-Za-z0-9·]*)\s*[+-]\d+\.\d+%",
                         parsed.get("ignition_md") or ""):
        if nm in have_names:
            continue
        code = name2code.get(nm)
        if not code or code in cand or code not in raw:
            continue
        q = raw[code]
        cand[code] = {"name": nm, "code": code, "price": f"{q['price']:.2f}",
                      "pct": f"{q['pct']:+.2f}%", "open_pct": "未核", "vol": "未核",
                      "yellow": "未核", "ma5": "未核", "streak": "未核",
                      "mktcap": "未核", "src": "ignition"}
        have_names.add(nm)
    # 升正式通道补面（2026-12-18）：深水段/观察池触发票常不在桶行里，
    # 按快照原始行补进闸面（src=deepwater/watchpool），否则无草稿卡、
    # merge 拦截，升正式只能回退手工。
    deep_set = deepwater_names(date)
    pool = (static or {}).get("pool") or {}
    for nm in sorted(deep_set | {n for n, e in pool.items()
                                 if e.get("trigger_price")}):
        if nm in have_names:
            continue
        code = name2code.get(nm) or (pool.get(nm) or {}).get("code")
        if not code or code in cand or code not in raw:
            continue
        q = raw[code]
        cand[code] = {"name": nm, "code": code, "price": f"{q['price']:.2f}",
                      "pct": f"{q['pct']:+.2f}%", "open_pct": "未核", "vol": "未核",
                      "yellow": "未核", "ma5": "未核", "streak": "未核",
                      "mktcap": "未核",
                      "src": "deepwater" if nm in deep_set else "watchpool"}
        have_names.add(nm)
    gated, soft_list, passed, upgraded = [], [], [], []
    for code, r in cand.items():
        facts = archive_facts(code, _f(r.get("price")), date)
        zone, reasons, fstr = gate2(r, raw.get(code), facts, mentioned_set)
        if zone == "ban" and reasons == ["已提及排重"]:
            chan = upgrade_channel(r["name"], raw.get(code),
                                   pool.get(r["name"]), deep_set)
            if chan:
                upgraded.append((r, chan, fstr, facts, raw.get(code)))
                continue
        if zone == "ban":
            gated.append((r, reasons))
        elif zone == "ban_soft":
            soft_list.append((r, reasons, fstr, facts, raw.get(code)))
        else:
            passed.append((r, fstr, facts, raw.get(code)))
    trig_hits = 0
    gates_md = ["## 机械闸（2026-11-26 全脚本化：判定只面对过闸候选，禁止回原始文件自核）", "",
                f"过闸候选 {len(passed)} 只｜拦下 {len(gated)} 只｜可翻案 {len(soft_list)} 只"
                f"｜升正式通道 {len(upgraded)} 只（已提及池 {len(mentioned_set)} 只）。",
                "", "### 过闸候选（判定面，事实齐全）"]
    for r, fstr, _fc, _sn in sorted(passed, key=lambda x: -(_f(x[0].get("pct")) or -99)):
        gates_md.append(f"- {r['name']} {r['code']}｜{r['price']} {r['pct']}｜{fstr}")
    if upgraded:
        gates_md += ["", "### 升正式通道（深水企稳/观察池触发：已提及例外，"
                     "裁决须 upgrade:true 且 basis 写明企稳/触发事实；其余硬闸已过）"]
        gates_md += [f"- {r['name']} {r['code']}｜{r['price']} {r['pct']}｜{chan}｜{fs_}"
                     for r, chan, fs_, _fc3, _sn3 in upgraded]
    gates_md += ["", "### 拦下·可翻案（连涨≥5天/涨幅闸：进正式须按闸因在理由里写明依据）"]
    gates_md += [f"- {r['name']} {r['code']}｜{'、'.join(rs_)}｜{fs_}"
                 for r, rs_, fs_, _fc2, _sn2 in soft_list] or ["无。"]
    gates_md += ["", "### 拦下·硬闸（不得进正式，翻案无效；按闸因分组）"]
    gates_md += group_bans(gated) or ["无。"]
    gates_md += [""]
    # 草稿卡（2026-11-27 预填加深）：过闸＋可翻案逐只预填买点串/事实串/时段，
    # sidecar JSON 供 finalize 做照抄标记。
    drafts = {}
    draft_lines = ["### 草稿卡（脚本预填买点串＋结构化价位 parts，2026-11-30 起供 "
                   "rolling_merge 按裁决 buy_type 机械拼装；判定只写短裁决、不改写买点串）"]
    for r, _fs, _fc, _sn in sorted(passed, key=lambda x: -(_f(x[0].get("pct")) or -99)):
        dc = draft_card(r, _fc, _sn, args.form, label)
        if dc:
            drafts[r["name"]] = dc
            draft_lines.append(f"- {r['name']}｜{dc['buy']}｜{dc['horizon']}")
    for r, _rs, _fs, _fc, _sn in soft_list:
        dc = draft_card(r, _fc, _sn, args.form, label)
        if dc:
            drafts[r["name"]] = dc
            draft_lines.append(f"- {r['name']}（可翻案）｜{dc['buy']}｜{dc['horizon']}")
    for r, chan, _fs, _fc, _sn in upgraded:
        dc = draft_card(r, _fc, _sn, args.form, label)
        if dc:
            dc["upgrade"] = True
            dc["channel"] = chan
            drafts[r["name"]] = dc
            draft_lines.append(f"- {r['name']}（{chan}，裁决须 upgrade:true）"
                               f"｜{dc['buy']}｜{dc['horizon']}")
    gates_md += draft_lines + [""]
    try:
        with open(os.path.join(out_dir, f"rolling-drafts-{date}-{label}.json"),
                  "w", encoding="utf-8") as f:
            json.dump(drafts, f, ensure_ascii=False)
    except Exception:
        pass
    earn, lose = breadth_draft(parsed)
    out = [f"# 盘中滚动骨架 {date} {args.time}（{args.form}）· rolling_skeleton.py 生成（staging 2026-11-26）",
           f"快照：{parsed['snap_title']}", f"{parsed['width']}",
           "瘦身规则（2026-11-26 二轮）：硬闸按闸因分组一行；五桶每桶一行（前 8 只名称涨幅）；"
           "下限过滤/涨幅闸分级/触发预检已并入机械闸与 finalize 走强名单、不再单列；异动桶压行；"
           "可达性预检只列前 20 行；判定只写短裁决（2026-11-30 瘦身），买点串与理由由 merge 机械拼装；"
           "草稿卡已预填买点串/事实串/时段（2026-11-27 预填加深）。", ""]
    out += gates_md
    out.append(parsed["ignition_md"] or "## 点火方向机械计数\n\n（prep 包无此段）")
    out.append("")
    _floor = slim_floor_span(parsed["floor_md"]) if parsed["floor_md"] else ""
    _fl = _floor.split("\n"); _capped, _in_reach, _n = [], False, 0
    for _ln in _fl:
        if _ln.startswith("## 可达性预检"): _in_reach, _n = True, 0
        elif _ln.startswith("## ") and _in_reach: _in_reach = False
        if _in_reach and _ln.startswith("- "):
            _n += 1
            if _n > 20: continue
            if _n == 20: _capped.append(_ln); _capped.append("（可达性预检截断：仅列前 20 行，余见 prep 包/reach JSON）"); continue
        _capped.append(_ln)
    out.append("\n".join(_capped))
    out.append("")
    if parsed["overseas_md"]:
        out.append("## 外围联动（背景参考）")
        out.append(parsed["overseas_md"])
        out.append("")
    out.append(compact_buckets(parsed["buckets_md"]) or "# 盘中多桶摘要\n\n（prep 包无此段）")
    out.append("")
    if args.form in ("full", "midday"):
        out.append("## 盘面广度机械稿（fills.breadth 缺省时用此稿，执行体可改写）")
        out.append(f"赚钱效应：{earn}")
        out.append(f"亏钱效应：{lose}")
        out.append("")
    out.append("## 成稿结构")
    out.append(structure_note(args.form))
    out.append("")
    out.append(f"字段表：{fields_path}（{len(parsed['fields'])} 只，finalize 按名称自动取机械列，"
               "fills 不许重复给开盘涨幅/涨幅/连涨/黄线/形态/市值）")
    skel_path = os.path.join(out_dir, f"rolling-skeleton-{date}-{label}.md")
    with open(skel_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print(json.dumps({"ok": True, "skeleton": skel_path, "fields": fields_path,
                      "fields_n": len(parsed["fields"]),
                      "zt_n": len(parsed["zt_names"]),
                      "pass_n": len(passed), "watch_n": len(soft_list), "upgrade_n": len(upgraded),
                      "gated_n": len(gated), "trig_hits": trig_hits,
                      "skeleton_bytes": os.path.getsize(skel_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
