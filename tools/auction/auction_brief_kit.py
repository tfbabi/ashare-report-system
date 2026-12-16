#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
竞价简版素材包（2026-11-11 用户批准的竞价提速件 2/2）。

定位：09:25 竞价数据落盘后，脚本先把简版要用的机械字段与两个提示段
草稿一次算齐，执行体只做定性、四线挑票写理由、拼装发送，不再逐只现算。
只做机械计算与捞取，不做判断：不写理由、不判利空、不写触发条件。

输入（全本地、零网络）：
  - auction-snapshot-<日期>.json（auction_fetch 落盘的竞价全表）
  - auction-prep-<日期>.json（昨收特征：5日线/距高/市值/热度旗）
  - 上一份有效竞价快照（较昨放量基线，口径同 auction_screen）
  - market-data/snapshots/close-<base>.json（昨涨幅/昨日高/昨额）
  - market-data/pools/zt|dt-<base>.json（昨日涨跌停池）
  - qfq5y 主档（连涨拼竞价价现算、近20日平台沿）
输出：auction-kit-<日期>.md（紧凑，目标 ≤6KB），由 auction_screen.py
      在摘要生成后自动调用产出；也可独立运行。

候选字段表口径：预备池候选 ∩ 竞价快照，取「竞价涨幅前 30 ∪ 竞价额
前 30 ∪ 竞价额前 20 ∪ 温和放量前 12」，按竞价额
降序，上限 56 只。连涨＝table_fields 口径（主档收盘序列剔当日根、
拼竞价价，连续收涨天数）；平台沿＝近 20 日最高价（≤base）；市值＝
预备池昨收市值按竞价价折算。
深水低开草稿口径：强势热门（昨日东财涨停池 ∪ 预备池热度旗
zt_last5d/zt_yesterday/prev_lists/gain_ge5 ∪ 昨日成交额 ≥30 亿）
且今日竞价涨幅 ≤-4%，剔 ST，竞价跌停直接剔除（板限×0.98：
主板 ≤-9.8%/双创 ≤-19.6%/北交所 ≤-29.4%，2026-11-19 用户定），
按竞价额降序，上限 15 只。
超预期草稿口径（2026-11-12 最终版）：主体＝昨日高点大跳水
（昨日振幅 >8%、昨日盘中最高涨幅 ≥+7%、昨日收盘涨幅低于
昨日盘中最高涨幅 ≥5 个百分点；不设昨日开盘涨幅门槛、不分
高开/冲高两档；收盘涨跌不重要，昨日单纯杀跌收大面的不是
重点）；次要＝昨日大面（收盘 ≤-7% 或在昨日跌停池）∪ 昨日
炸板收绿（昨高触板限-0.3 且收绿，板限口径同 prep）排最后；
主体与次要取并集，今日竞价涨幅 ≥-0.9%且竞价额较昨日不缩量（2026-11-19 用户改定，原 ≥+0.3%），剔 ST，主体按昨日
回落点数从大到小排（同点数按竞价额降序）、次要按竞价额
降序，上限 12 只。隔夜明确利空无快照字段，不臆造，仍由
执行体按消息底稿补入。
探底回升草稿口径（2026-11-23 用户定）：昨深水探底收回＝昨日
振幅 >8%、盘中最低涨幅 ≤-7%、收盘较最低收回 ≥4 个百分点；
今日竞价 ≥-0.9%且不缩量，剔 ST，与主体重合时主体优先不
重入，按昨收回点数降序，上限 12 只；独立成段，计数不并入
超预期三数（主体/次要/并集）。回测依据见 auction_screen.py。
两段均为草稿，执行体核对后取舍。
（试验点名两桶——近失档/长上影大面——2026-11-23 定试验两周，
2026-11-30 用户点名去掉，整段已删，不再生成。）

口径纪律（2026-11-18 prepfix）：
① 竞价涨跌幅一律按（竞价价-昨收）/昨收自算，禁用新浪快照
   changepercent 字段（该字段有已知错值，如 2026-11-18 金逸影视
   002905 快照 changepercent=0、自算 -9.95%）。
② 头部各计数一律从同一张结果表（super_all / deep 全量列表）
   派生，不许另起炉灶用不同阈值/定义各算各的。
③ 生成时与 auction-digest 同日计数对平：不一致就在 kit 头部
   打旗标行，不留给执行体开工后发现。
"""
import argparse, glob, json, os, sys

ROOT = os.path.expanduser("~/workspace")
HF = os.path.join(ROOT, "goals/goal/hidden_files")
MD = os.path.join(ROOT, "market-data")
QFQ = os.path.join(MD, "qfq5y")

FIELDS_CAP = 80
DEEP_CAP = 15
SUPER_CAP = 12
# 草稿深度（2026-11-24 用户定「多选点，筛完要不没了」）：主体/探底回升草稿挖深到 80 只
# （探底全池今日 67 只、30 深时门后只剩 7 只，故挖到基本覆盖全池），finalize 先过
# 市值/高开上限/20日线门再按序回填展示（探底展示上限仍 12），门后不至于没票。
DRAFT_CAP = 80
DEEP_PREV_AMT_YI = 30.0   # 深水段热度：昨日成交额门槛（亿，同 shortlist）


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_rows(path):
    d = load_json(path)
    return d if isinstance(d, list) else d.get("rows", [])


def limit_pct(code):
    if code.startswith(("30", "688")):
        return 19.7
    if code.startswith(("920", "8", "4")):
        return 29.7
    return 9.8


def limit_down_thr(code):
    """竞价跌停剔除阈值（2026-11-19 用户定）：板限×0.98（主板10/双创20/
    北交所30），chg ≤ 此值按竞价跌停剔，与全线涨跌停严格口径一致。"""
    if code.startswith(("30", "688")):
        return -19.6
    if code.startswith(("920", "8", "4")):
        return -29.4
    return -9.8


def fmt_pct(x, dec=2):
    return "—" if x is None else f"{x:+.{dec}f}%"


def streak_spliced(code, date, price):
    """连涨天数：主档收盘（剔 date 当日根）拼 price 一根，table_fields 口径。"""
    p = os.path.join(QFQ, f"{code}.json")
    if not os.path.exists(p):
        return None
    try:
        bars = load_json(p)
    except Exception:
        return None
    seq = [float(b["close"]) for b in bars if b["date"] != date]
    if len(seq) < 2:
        return None
    seq.append(price)
    s = 0
    for i in range(len(seq) - 1, 0, -1):
        if seq[i] > seq[i - 1]:
            s += 1
        else:
            break
    return s


def platform_edge(code, base):
    """近 20 日平台沿＝截至 base 的近 20 根最高价。"""
    p = os.path.join(QFQ, f"{code}.json")
    if not os.path.exists(p):
        return None
    try:
        bars = load_json(p)
    except Exception:
        return None
    w = [b for b in bars if b["date"] <= base][-20:]
    if not w:
        return None
    return max(float(b["high"]) for b in w)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--snapshot")
    ap.add_argument("--prep")
    ap.add_argument("--out")
    ap.add_argument("--out-dir", default=HF)
    args = ap.parse_args()

    date = args.date
    if not date:
        files = [f for f in sorted(glob.glob(os.path.join(HF, "auction-snapshot-*.json")))
                 if ".test" not in f]
        date = os.path.basename(files[-1]).replace("auction-snapshot-", "").replace(".json", "")
    snap_path = args.snapshot or os.path.join(HF, f"auction-snapshot-{date}.json")
    prep_path = args.prep or os.path.join(HF, f"auction-prep-{date}.json")
    if not os.path.exists(snap_path) or not os.path.exists(prep_path):
        print(f"素材包跳过：快照或预备池缺失（{snap_path} / {prep_path}）")
        return 1
    prep = load_json(prep_path)
    base = prep["base_date"]
    cands = prep.get("candidates", {})

    rows = []
    for x in load_rows(snap_path):
        try:
            op = float(x.get("open") or 0); st = float(x.get("settlement") or 0)
            amt = float(x.get("amount") or 0); tr = float(x.get("trade") or 0)
        except (TypeError, ValueError):
            continue
        # 无竞价成交行一律剔除：新浪对未撮合行 trade=0/amount=0，open/high/low
        # 残留昨日值，拿它算竞价涨幅会造出假深水低开（2026-11-24 有研新材教训）。
        if op <= 0 or st <= 0 or tr <= 0 or amt <= 0:
            continue
        name = x.get("name", "")
        # 竞价涨跌幅只许自算（竞价价/昨收-1）；快照行里的
        # changepercent 字段有已知错值，一律不读、不用。
        rows.append({"code": x["code"], "name": name, "price": op, "prev": st,
                     "amount": amt, "chg": (op / st - 1) * 100,
                     "is_st": "ST" in name or "退" in name})
    live = [r for r in rows if not r["is_st"]]
    snap = {r["code"]: r for r in live}

    # 昨日成交额硬门（2026-12-02 用户定）：昨日成交额（最近一个已收盘
    # 交易日全天额）＜8000万元一律不进任何草稿段；数据取不到按不达标。
    # 数据走共享 helper market_data.prev_amount_map（close 快照 amount_yi）。
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import market_data as _md
    _amt_map = _md.prev_amount_map(date)
    def amt_ok(code):
        a = _amt_map.get(str(code).zfill(6))
        return a is not None and a >= 0.8
    _amt_cut = {"fields": 0, "deep": 0, "super": 0, "dip": 0}

    # 较昨放量基线：日期之前最近一份金额有效的竞价快照（同 screen 口径）
    base_rows = {}
    for f in sorted(glob.glob(os.path.join(HF, "auction-snapshot-*.json")), reverse=True):
        d = os.path.basename(f).replace("auction-snapshot-", "").replace(".json", "")
        if d >= date or ".test" in f:
            continue
        cand = {x["code"]: x for x in load_rows(f)}
        valid = sum(1 for x in cand.values() if float(x.get("amount") or 0) > 0)
        if cand and valid > len(cand) / 2:
            base_rows = {c: float(x.get("amount") or 0) for c, x in cand.items()}
        break

    def vol_ratio(r):
        b = base_rows.get(r["code"], 0)
        return (r["amount"] / b - 1) * 100 if b > 0 and r["amount"] > 0 else None

    # ---------- ① 候选机械字段表 ----------
    merged = []
    for code, c in cands.items():
        r = snap.get(code)
        if r and not amt_ok(code):
            _amt_cut["fields"] += 1
            r = None
        if r:
            merged.append({**r, "c": c, "vr": vol_ratio(r)})
    by_chg = sorted(merged, key=lambda r: -r["chg"])[:40]
    by_amt = sorted(merged, key=lambda r: -r["amount"])[:30]
    # 温和放量桶加竞价额下限 0.05 亿：纯按放量% 排会被基线极小的微量票
    # （放量上万%、竞价额 0.00 亿）挤满，挤掉联创电子这类真候选（11-11 实测）。
    mild = [r for r in merged if -1 <= r["chg"] <= 3 and r["vr"] is not None
            and r["vr"] > 50 and r["amount"] >= 5_000_000]
    mild.sort(key=lambda r: -r["vr"])
    pick, seen = [], set()
    for r in by_chg + by_amt + mild[:30]:
        if r["code"] not in seen:
            seen.add(r["code"]); pick.append(r)
    pick.sort(key=lambda r: -r["amount"])
    pick = pick[:FIELDS_CAP]

    flines = ["|名称|竞价价|涨幅|竞价额(亿)|较昨放量|连涨|5日线|平台沿|距高%|市值(亿)|",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in pick:
        c = r["c"]
        streak = streak_spliced(r["code"], date, r["price"])
        edge = platform_edge(r["code"], base)
        cap = c.get("mktcap_yi")
        cap_now = round(cap * r["price"] / c["prev_close"]) if cap and c.get("prev_close") else None
        edge_s = f"{edge:.2f}" if edge is not None else "—"
        ma5_s = c.get("ma5") if c.get("ma5") is not None else "—"
        cap_s = cap_now if cap_now is not None else "—"
        streak_s = streak if streak is not None else "—"
        flines.append(
            f"|{r['name']} {r['code']}|{r['price']:.2f}|{fmt_pct(r['chg'])}|"
            f"{r['amount'] / 1e8:.2f}|{fmt_pct(r['vr'], 0)}|{streak_s}|"
            f"{ma5_s}|{edge_s}|{fmt_pct(c.get('dist_high250_pct'))}|{cap_s}|")

    # ---------- 昨日收盘底盘（超预期/炸板/深水热度共用） ----------
    close_path = os.path.join(MD, "snapshots", f"close-{base}.json")
    yday = {}
    if os.path.exists(close_path):
        for x in load_rows(close_path):
            try:
                yday[x["code"]] = {"chg": float(x.get("chg_pct")),
                                   "open": float(x.get("open") or 0),
                                   "high": float(x.get("high") or 0),
                                   "low": float(x.get("low") or 0),
                                   "close": float(x.get("close") or 0),
                                   "prev": float(x.get("prev_close") or 0),
                                   "amt_yi": float(x.get("amount_yi") or 0),
                                   "name": x.get("name", "")}
            except (TypeError, ValueError):
                continue
    zt_set = set()
    zt_path = os.path.join(MD, "pools", f"zt-{base}.json")
    if os.path.exists(zt_path):
        try:
            zt_set = {x["code"] for x in load_json(zt_path).get("pool", [])}
        except Exception:
            pass
    dt_set = set()
    dt_path = os.path.join(MD, "pools", f"dt-{base}.json")
    if os.path.exists(dt_path):
        try:
            dt_set = {x["code"] for x in load_json(dt_path).get("pool", [])}
        except Exception:
            pass

    # ---------- ② 深水低开草稿 ----------
    deep = []
    for r in live:
        if r["chg"] > -4:
            continue
        if not amt_ok(r["code"]):
            _amt_cut["deep"] += 1
            continue
        code = r["code"]
        if r["chg"] <= limit_down_thr(code):
            continue  # 竞价跌停直接剔除、不进草稿（2026-11-19 用户定）
        heat = []
        if code in zt_set:
            heat.append("昨池")
        c = cands.get(code)
        if c:
            if c.get("zt_yesterday"):
                heat.append("昨封")
            if c.get("zt_last5d"):
                heat.append("近5封")
            rs = set(c.get("reasons", []))
            if "prev_lists" in rs:
                heat.append("昨提及")
            if "gain_ge5" in rs:
                heat.append("昨涨≥5")
        _y = yday.get(code)
        if _y and _y.get("prev", 0) > 0 and _y.get("high", 0) > 0:
            _lim = limit_pct(code)
            _yhigh = (_y["high"] / _y["prev"] - 1) * 100
            if _yhigh >= _lim - 0.5 and _y["chg"] < _lim - 0.5:
                heat.append("昨破")  # 昨高摸板限-0.5点内、收盘未封（2026-11-26 用户定入热度）
        y = yday.get(code)
        if y and y["amt_yi"] >= DEEP_PREV_AMT_YI:
            heat.append("昨额≥30")
        if not heat:
            continue
        deep.append({**r, "vr": vol_ratio(r), "ychg": y["chg"] if y else None,
                     "heat": "/".join(heat)})
    deep.sort(key=lambda r: -r["amount"])
    deep_total = len(deep)
    deep = deep[:DEEP_CAP]
    dlines = ["|名称|竞价价|涨幅|竞价额(亿)|较昨放量|连涨|昨涨幅|热度来源|",
              "|---|---|---|---|---|---|---|---|"]
    for r in deep:
        dstreak = streak_spliced(r["code"], date, r["price"])
        dstreak_s = dstreak if dstreak is not None else "—"
        dlines.append(f"|{r['name']} {r['code']}|{r['price']:.2f}|{fmt_pct(r['chg'])}|"
                      f"{r['amount'] / 1e8:.2f}|{fmt_pct(r['vr'], 0)}|{dstreak_s}|"
                      f"{fmt_pct(r['ychg'])}|{r['heat']}|")

    # ---------- ③ 超预期平开/红开草稿 ----------
    main_super, old_super, dip_super = {}, {}, {}
    for code, y in yday.items():
        if y["prev"] > 0 and y["high"] > 0 and y["low"] > 0:
            amplitude = (y["high"] - y["low"]) / y["prev"] * 100
            high_pct = (y["high"] / y["prev"] - 1) * 100
            low_pct = (y["low"] / y["prev"] - 1) * 100
            open_pct = (y["open"] / y["prev"] - 1) * 100 if y["open"] > 0 else 0.0
            pullback_pp = high_pct - y["chg"]
            recovery_pp = y["chg"] - low_pct
            if amplitude > 8 and pullback_pp >= 5 and high_pct >= 7:
                main_super[code] = {
                    "amplitude": amplitude, "high_pct": high_pct,
                    "open_pct": open_pct, "pullback_pp": pullback_pp,
                    "src": (f"主体·昨高点大跳水（振幅{amplitude:.2f}%/"
                            f"开{open_pct:+.2f}%/最高{high_pct:+.2f}%/"
                            f"回落{pullback_pp:.2f}个百分点）"),
                }
            if amplitude > 8 and low_pct <= -7 and recovery_pp >= 4 \
                    and code not in main_super:
                dip_super[code] = {
                    "amplitude": amplitude, "low_pct": low_pct,
                    "open_pct": open_pct, "recovery_pp": recovery_pp,
                    "src": (f"探底·昨探底回升（振幅{amplitude:.2f}%/"
                            f"开{open_pct:+.2f}%/最低{low_pct:+.2f}%/"
                            f"收回{recovery_pp:.2f}个百分点）"),
                }
        old_srcs = []
        if y["chg"] <= -7:
            old_srcs.append("昨大面")
        if code in dt_set:
            old_srcs.append("昨跌停池")
        if y["prev"] > 0 and y["high"] > 0 and y["chg"] < 0 \
                and (y["high"] / y["prev"] - 1) * 100 >= limit_pct(code) - 0.3:
            old_srcs.append("昨炸板收绿")
        if old_srcs:
            old_super[code] = "次要·" + "/".join(old_srcs)
    super_all = []
    for r in live:
        if r["chg"] < -0.9:
            continue
        _vr = vol_ratio(r)
        if _vr is not None and _vr < 0:
            continue
        is_main = r["code"] in main_super
        is_old = r["code"] in old_super
        if not (is_main or is_old):
            continue
        if not amt_ok(r["code"]):
            _amt_cut["super"] += 1
            continue
        y = yday.get(r["code"], {})
        if is_main:
            src = main_super[r["code"]]["src"]
            if is_old:
                src += "；" + old_super[r["code"]]
            tier = 0
            pullback_pp = main_super[r["code"]]["pullback_pp"]
        else:
            src = old_super[r["code"]]
            tier = 1
            pullback_pp = 0.0
        super_all.append({**r, "vr": vol_ratio(r), "ychg": y.get("chg"),
                          "src": src, "tier": tier, "is_old": is_old,
                          "pullback_pp": pullback_pp})
    # 头部计数全部从同一张结果表 super_all 派生（同一门槛 ≥-0.9%且不缩量、
    # 同一分类），不许再用另一套过滤各算各的（旧版次要数另按
    # old_super 全集重算、主体数却出自 -1% 阈值的表，两数对不上）。
    super_main_count = sum(1 for r in super_all if r["tier"] == 0)
    super_old_count = sum(1 for r in super_all if r["tier"] == 1)
    super_old_total = sum(1 for r in super_all if r["is_old"])
    super_union_count = len(super_all)
    sup = sorted(super_all, key=lambda r: (r["tier"], -r["pullback_pp"],
                                           -r["amount"]))
    sup = sup[:DRAFT_CAP]
    slines = ["|名称|竞价价|竞价涨幅|竞价额(亿)|较昨放量|连涨|昨涨幅|来源|",
              "|---|---|---|---|---|---|---|---|"]
    for r in sup:
        sstreak = streak_spliced(r["code"], date, r["price"])
        sstreak_s = sstreak if sstreak is not None else "—"
        slines.append(f"|{r['name']} {r['code']}|{r['price']:.2f}|{fmt_pct(r['chg'])}|"
                      f"{r['amount'] / 1e8:.2f}|{fmt_pct(r['vr'], 0)}|{sstreak_s}|"
                      f"{fmt_pct(r['ychg'])}|{r['src']}|")

    # ---------- ③-bis 探底回升草稿（独立段，计数不并入超预期三数） ----------
    dip_all = []
    for r in live:
        if r["chg"] < -0.9:
            continue
        _vr = vol_ratio(r)
        if _vr is not None and _vr < 0:
            continue
        if r["code"] not in dip_super:
            continue
        if not amt_ok(r["code"]):
            _amt_cut["dip"] += 1
            continue
        y = yday.get(r["code"], {})
        dip_all.append({**r, "vr": _vr, "ychg": y.get("chg"),
                        "src": dip_super[r["code"]]["src"],
                        "recovery_pp": dip_super[r["code"]]["recovery_pp"]})
    dip_all.sort(key=lambda r: (-r["recovery_pp"], -r["amount"]))
    dip_total = len(dip_all)
    dip = dip_all[:DRAFT_CAP]
    dilines = ["|名称|竞价价|竞价涨幅|竞价额(亿)|较昨放量|连涨|昨涨幅|来源|",
               "|---|---|---|---|---|---|---|---|"]
    for r in dip:
        d2streak = streak_spliced(r["code"], date, r["price"])
        d2streak_s = d2streak if d2streak is not None else "—"
        dilines.append(f"|{r['name']} {r['code']}|{r['price']:.2f}|{fmt_pct(r['chg'])}|"
                       f"{r['amount'] / 1e8:.2f}|{fmt_pct(r['vr'], 0)}|{d2streak_s}|"
                       f"{fmt_pct(r['ychg'])}|{r['src']}|")

    # ---------- ③-ter 竞价方向汇总（合并口径） ----------
    # 与《竞价方向》报告完全同口径同定义（合并表与统计函数在共享层
    # market_data.DIRECTION_MERGE / merged_direction_stats，禁止另写一套）：
    # 方向内去重计数，领涨＝竞价涨幅 ≥+3%，红盘率＝红盘/成分。
    dir_lines = []
    dir_top = []
    try:
        _cmap = load_json(os.path.join(MD, "concept_map.json")).get("map", {})
        _stocks = {r["code"]: {"name": r["name"], "pct": r["chg"] / 100.0,
                               "amount": r["amount"]} for r in live}
        _dirs = _md.merged_direction_stats(_stocks, _cmap)
        dir_top = _dirs[:5]
        dir_lines = ["| 方向 | 成分 | 红盘率 | 领涨(≥3%) | 竞价额合计(亿) | 领涨前3 |",
                     "|---|---|---|---|---|---|"]
        for d in dir_top:
            _t3 = "、".join(f"{n} +{p * 100:.1f}%" for p, n in d["top3"]) or "—"
            dir_lines.append(
                f"| {d['direction']} | {d['n']} | {d['red_rate']:.1f}% | "
                f"{d['leaders']} | {d['amount_yi']:.2f} | {_t3} |")
    except Exception:
        dir_lines = []
        dir_top = []

    # ---------- ④ 与 digest 计数对平（脚本侧，生成时） ----------
    # digest 由 auction_screen.py 先行生成、全市场口径；kit 超预期
    # 三数（主体/次要独有/并集）应与其逐一相等。对不上就在 kit
    # 头部打旗标行并注明以 digest 计数为准，执行体按旗标机械处置。
    import re as _re
    digest_counts = None
    digest_path = os.path.join(args.out_dir, f"auction-digest-{date}.md")
    if os.path.exists(digest_path):
        try:
            dtext = open(digest_path, encoding="utf-8").read()
            m = _re.search(r"今日竞价≥-0\.9%且不缩量 后主体 (\d+) 只、\s*次要 (\d+) 只、并集 (\d+) 只", dtext)
            if m:
                digest_counts = {"main": int(m.group(1)),
                                 "old_only": int(m.group(2)),
                                 "union": int(m.group(3))}
        except Exception:
            digest_counts = None
    kit_counts = {"main": super_main_count, "old_only": super_old_count,
                  "union": super_union_count}
    if digest_counts is None:
        check_line = (f"\u26a0计数对平未完成：未找到或无法解析 auction-digest-{date}.md，"
                      f"kit 超预期计数（主体 {super_main_count} / 次要 {super_old_count} / "
                      f"并集 {super_union_count}）未经 digest 对平，执行体按异常机械处置、先发后核。")
        digest_check = {"status": "missing", "kit": kit_counts, "digest": None}
    elif digest_counts == kit_counts:
        check_line = (f"计数对平：kit 与 digest 超预期计数一致（主体 {super_main_count} / "
                      f"次要独有 {super_old_count} / 并集 {super_union_count}，竞价涨跌幅均为快照自算口径）。")
        digest_check = {"status": "ok", "kit": kit_counts, "digest": digest_counts}
    else:
        check_line = (f"\u26a0计数不一致：kit 超预期计数（主体 {super_main_count} / 次要 {super_old_count} / 并集 {super_union_count}）"
                      f"与 digest 主体 {digest_counts['main']} / 次要 {digest_counts['old_only']} / 并集 {digest_counts['union']} 不一致，"
                      f"以 digest 计数为准（digest 为全市场快照自算口径、先行生成）；执行体按旗标机械处置、先发后核。")
        digest_check = {"status": "mismatch", "kit": kit_counts, "digest": digest_counts}

    out_lines = [
        f"# 竞价简版素材包 {date}（脚本机械生成·草稿，待执行体核对）",
        "竞价涨跌幅口径：（竞价价-昨收）/昨收 自算，禁用快照 changepercent 字段（已知错值）。",
        check_line,
        f"字段表：候选∩快照，涨幅前30∪额前20∪温和放量（额≥0.05亿）前20、额降序共 {len(pick)} 只；"
        f"5日线/距高＝昨收口径，市值按竞价价折算，连涨拼竞价价，平台沿＝近20日最高价。热度：昨池＝昨涨停池/昨封＝昨涨停/近5封＝近5日涨停/昨破＝昨高摸板未封。",
        "", "## 候选机械字段", *flines,
        "", f"## 竞价方向汇总（合并口径·领涨降序前 {len(dir_top)}）", *dir_lines,
        "", f"## 深水低开草稿（强势热门＋竞价≤-4%、竞价跌停已剔，共 {deep_total} 只、表内展示 {len(deep)} 只，待核对）", *dlines,
        "", f"## 超预期平开/红开草稿（主体=昨高点大跳水 {super_main_count} 只；次要旧口径独有 {super_old_count} 只（旧口径合计 {super_old_total} 只）；并集 {super_union_count} 只，竞价≥-0.9%且不缩量，主体按昨回落点数降序，表内展示 {len(sup)} 只，待核对）", *slines,
        "", f"## 探底回升草稿（昨深水探底收回＋今竞价≥-0.9%且不缩量、主体优先不重入，共 {dip_total} 只、按昨收回点数降序，表内展示 {len(dip)} 只，待核对）", *dilines,
        "",
    ]
    out_path = args.out or os.path.join(args.out_dir, f"auction-kit-{date}.md")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines))
    size = os.path.getsize(out_path)
    print(json.dumps({"kit": out_path, "bytes": size, "fields_rows": len(pick),
                      "deep": len(deep), "deep_total": deep_total,
                      "digest_check": digest_check, "super": len(sup),
                      "super_main": super_main_count,
                      "super_old": super_old_count,
                      "super_union": super_union_count,
                      "dip": len(dip), "dip_total": dip_total,
                      "amt_floor_cut": _amt_cut,
                      "directions": [{"name": d["direction"],
                                      "leaders": d["leaders"],
                                      "red_rate": round(d["red_rate"], 1),
                                      "amount_yi": round(d["amount_yi"], 2)}
                                     for d in dir_top]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
