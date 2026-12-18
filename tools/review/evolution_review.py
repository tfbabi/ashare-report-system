#!/usr/bin/env python3
"""每周进化复盘素材包（2026-12-16 用户拍板）：纯脚本零 token。
读 mentions-<日期>-close.json 注册表 + qfq5y 主档算提及后收益
（当日收盘/次日收盘/3日收盘，相对提及价），按线/场次/提及涨幅档/
市场环境（breadth 上涨比）聚合胜率与平均，周环比；交叉：环境×线。
输出 market-data/evolution-<周五日期>.md + .json。只读不改口径。
逻辑线正式票不在 mentions 注册表内（2026-12-18 核实），单独从
trading-knowledge/planet-line/digests/逻辑线-*.md 的正式表
（表头「名称｜涨幅（现价）｜概念｜线｜理由」、线=逻辑）解析首提，
同口径算 d0/d1/d3，素材包单列一节，不混入各线汇总。"""
import json, os, glob, re, statistics, collections, datetime

WS = os.path.expanduser("~/workspace")
MD = os.path.join(WS, "market-data")
QFQ = os.path.join(MD, "qfq5y")

_cache = {}
def bars(code):
    if code not in _cache:
        p = os.path.join(QFQ, code + ".json")
        try:
            d = json.load(open(p, encoding="utf-8"))
            rows = d if isinstance(d, list) else d.get("bars") or d.get("data") or []
            _cache[code] = {r["date"]: r for r in rows}
        except Exception:
            _cache[code] = {}
    return _cache[code]

def trading_days():
    idx = json.load(open(os.path.join(QFQ, "indices", "000001.json"),
                         encoding="utf-8"))
    rows = idx if isinstance(idx, list) else idx.get("bars") or []
    return [r["date"] for r in rows]

def load_week(days):
    out = []
    for date in days:
        p = os.path.join(MD, f"mentions-{date}-close.json")
        if not os.path.exists(p):
            continue
        d = json.load(open(p, encoding="utf-8"))
        for r in d["rows"]:
            if r.get("first_tier") != "正式" or not r.get("price"):
                continue
            b = bars(r["code"])
            rec = dict(date=date, code=r["code"], name=r["name"],
                       line=r.get("first_line") or "?", session=r["first_session"],
                       pct=r.get("pct"), price=r["price"])
            all_days = trading_days()
            i = all_days.index(date) if date in all_days else -1
            for k, off in (("d0", 0), ("d1", 1), ("d3", 3)):
                rec[k] = None
                if i >= 0 and i + off < len(all_days):
                    bar = b.get(all_days[i + off])
                    if bar and bar.get("close"):
                        rec[k] = (bar["close"] / r["price"] - 1) * 100
            out.append(rec)
    return out

_SESSION_ORDER = {"首跑": "1200", "0720汇总": "0720", "2020汇总": "2020",
                  "1220汇总": "1220"}

def load_logic():
    """逻辑线正式首提：同日首提为准；晚间汇总/学习与次日早间汇总同名同价
    是同一决策的复述（提及价同为昨收），3 天内同名同价只算一次，
    不同价的再入选照常新算。返回 (rows, unmatched_names)。"""
    dig = os.path.join(WS, "trading-knowledge", "planet-line", "digests")
    files = []
    for p in glob.glob(os.path.join(dig, "逻辑线-*.md")):
        m = re.match(r"逻辑线-(\d{4}-\d{2}-\d{2})-(.+)\.md$",
                     os.path.basename(p))
        if not m:
            continue
        date, sess = m.groups()
        files.append((date, _SESSION_ORDER.get(sess, sess), sess, p))
    files.sort()
    base = json.load(open(os.path.join(MD, "base_info.json"),
                          encoding="utf-8"))
    name2code = {}
    for code, info in base.items():
        nm = re.sub(r"^(XD|XR|DR)", "", info.get("name") or "")
        name2code.setdefault(nm, code)
    all_days = trading_days()
    rows, unmatched, last = [], [], {}
    for date, _ord, sess, p in files:
        lines = open(p, encoding="utf-8").read().splitlines()
        for i, l in enumerate(lines):
            if not l.startswith("| 名称 | 涨幅（现价）"):
                continue
            for r in lines[i + 2:]:
                if not r.startswith("|"):
                    break
                c = [x.strip() for x in r.strip().strip("|").split("|")]
                if len(c) < 4 or c[3] != "逻辑":
                    continue
                name = re.sub(r"^(XD|XR|DR)", "", c[0])
                pm = re.search(r"[（(]([\d.]+)[）)]", c[1])
                xm = re.search(r"([+-]?[\d.]+)%", c[1])
                if not pm:
                    continue
                price = float(pm.group(1))
                prev = last.get(name)
                if prev and prev[1] == price and \
                        (datetime.date.fromisoformat(date) -
                         datetime.date.fromisoformat(prev[0])).days <= 3:
                    continue  # 晚间→次日早间同价复述，或同日重复
                if prev and prev[0] == date:
                    continue  # 同日首提为准
                code = name2code.get(name)
                if not code:
                    unmatched.append(name)
                    continue
                rec = dict(date=date, code=code, name=name, line="逻辑",
                           session=f"逻辑线{sess}",
                           pct=float(xm.group(1)) if xm else None,
                           price=price)
                idx = all_days.index(date) if date in all_days else -1
                for k, off in (("d0", 0), ("d1", 1), ("d3", 3)):
                    rec[k] = None
                    if idx >= 0 and idx + off < len(all_days):
                        bar = bars(code).get(all_days[idx + off])
                        if bar and bar.get("close"):
                            rec[k] = (bar["close"] / price - 1) * 100
                rows.append(rec)
                last[name] = (date, price)
    return rows, sorted(set(unmatched))

def agg(recs, key="d1"):
    vals = [r[key] for r in recs if r.get(key) is not None]
    if not vals:
        return None
    return dict(n=len(vals), win=round(100 * sum(v > 0 for v in vals) / len(vals), 1),
                avg=round(statistics.mean(vals), 2),
                med=round(statistics.median(vals), 2))

def group(recs, fn, key="d1"):
    g = collections.defaultdict(list)
    for r in recs:
        g[fn(r)].append(r)
    return {k: agg(v, key) for k, v in sorted(g.items()) if agg(v, key)}

def pct_bucket(r):
    p = r.get("pct")
    if p is None: return "未知"
    if p < -4: return "深水(<-4%)"
    if p < 0: return "绿盘(-4~0)"
    if p < 3: return "温和(0~3%)"
    if p < 6: return "强势(3~6%)"
    return "高位(>=6%)"

def main():
    days = trading_days()
    # 最近一个有注册表的交易日往前取 10 个交易日：本周5 + 上周5
    have = [d for d in days if os.path.exists(
        os.path.join(MD, f"mentions-{d}-close.json"))]
    last10 = have[-10:]
    prev, cur = last10[:5], last10[5:]
    cur_recs, prev_recs = load_week(cur), load_week(prev)
    breadth = json.load(open(os.path.join(MD, "breadth_series.json"),
                             encoding="utf-8"))["series"]
    def env(date):
        b = breadth.get(date) or {}
        ratio = b.get("ad_ratio")
        if ratio is None: return "未知"
        if ratio < 25: return "冰点/退潮"
        if ratio < 45: return "弱势"
        if ratio < 60: return "震荡"
        return "强势"
    for r in cur_recs + prev_recs:
        r["env"] = env(r["date"])
    logic_all, logic_unmatched = load_logic()
    logic_cur = [r for r in logic_all if r["date"] in cur]
    logic_prev = [r for r in logic_all if r["date"] in prev]
    for r in logic_cur + logic_prev:
        r["env"] = env(r["date"])
    pack = dict(week=cur, prev_week=prev, generated=datetime.datetime.now().isoformat(),
                n_cur=len(cur_recs), n_prev=len(prev_recs),
                overall_cur={k: agg(cur_recs, k) for k in ("d0", "d1", "d3")},
                overall_prev={k: agg(prev_recs, k) for k in ("d0", "d1", "d3")},
                by_line_cur=group(cur_recs, lambda r: r["line"]),
                by_line_prev=group(prev_recs, lambda r: r["line"]),
                by_session=group(cur_recs, lambda r: r["session"]),
                by_pct=group(cur_recs, pct_bucket),
                by_env=group(cur_recs, lambda r: r["env"]),
                env_x_line=group(cur_recs, lambda r: f"{r['env']}×{r['line']}"),
                logic_cur={k: agg(logic_cur, k) for k in ("d0", "d1", "d3")},
                logic_prev={k: agg(logic_prev, k) for k in ("d0", "d1", "d3")},
                logic_by_date={d: {k: agg([r for r in logic_cur
                                            if r["date"] == d], k)
                                   for k in ("d0", "d1")}
                               for d in sorted({r["date"]
                                                for r in logic_cur})},
                logic_rows=logic_cur,
                logic_unmatched=logic_unmatched,
                top=sorted([r for r in cur_recs if r["d1"] is not None],
                           key=lambda r: -r["d1"])[:15],
                bottom=sorted([r for r in cur_recs if r["d1"] is not None],
                              key=lambda r: r["d1"])[:15])
    tag = cur[-1]
    with open(os.path.join(MD, f"evolution-{tag}.json"), "w",
              encoding="utf-8") as f:
        json.dump(pack, f, ensure_ascii=False, indent=1)
    def tbl(title, curd, prevd=None):
        lines = [f"## {title}", "", "| 组 | n | 胜率% | 平均% | 中位% |" +
                 (" 上周胜率% | 上周平均% |" if prevd else ""), "|---|---|---|---|---|" +
                 ("---|---|" if prevd else "")]
        for k, v in curd.items():
            row = f"| {k} | {v['n']} | {v['win']} | {v['avg']} | {v['med']} |"
            if prevd:
                p = prevd.get(k)
                row += f" {p['win'] if p else '—'} | {p['avg'] if p else '—'} |"
            lines.append(row)
        return lines + [""]
    md = [f"# 进化复盘素材包 · {cur[0]}~{cur[-1]}（上周 {prev[0]}~{prev[-1]}）",
          "", f"正式提及 本周{len(cur_recs)}只 上周{len(prev_recs)}只；"
          "收益=相对提及价，d1=次日收盘（主口径）", ""]
    md += tbl("各线（d1，周环比）", pack["by_line_cur"], pack["by_line_prev"])
    md += tbl("按场次（d1）", pack["by_session"])
    md += tbl("按提及时涨幅档（d1）", pack["by_pct"])
    md += tbl("按市场环境（d1）", pack["by_env"])
    md += tbl("环境×线交叉（d1，n>=8 才看）",
              {k: v for k, v in pack["env_x_line"].items() if v["n"] >= 8})
    md += ["## 逻辑线单独账（正式首提，相对提及价）", "",
           "逻辑线不在 mentions 注册表，此节单独解析其正式表；"
           "晚间→次日早间同名同价复述只算一次；晚间场次提及价为当日"
           "收盘、d0 恒为 0 只看 d1。d1 未到的批次"
           "（如周五提及、次日为下周一）只看 d0，报告须注明。", ""]
    if logic_cur:
        def _a(a):
            return (f"n={a['n']} 胜率{a['win']}% 平均{a['avg']}%"
                    if a else "n=0（收益未到）")
        md += [f"- 本周正式 {len(logic_cur)} 只：d0 {_a(pack['logic_cur']['d0'])}；"
               f"d1 {_a(pack['logic_cur']['d1'])}；"
               f"d3 {_a(pack['logic_cur']['d3'])}",
               f"- 上周正式 {len(logic_prev)} 只：d1 {_a(pack['logic_prev']['d1'])}"]
        for d in sorted(pack["logic_by_date"]):
            b = pack["logic_by_date"][d]
            md.append(f"- {d} 批次：d0 {_a(b['d0'])}；d1 {_a(b['d1'])}")
        md += ["", "| 日期 | 名称 | 首提场次 | 提及时涨幅% | 提及价 | d0% | d1% | d3% |",
               "|---|---|---|---|---|---|---|---|"]
        for r in logic_cur:
            f = lambda x: "—" if x is None else f"{x:.2f}"
            md.append(f"| {r['date']} | {r['name']} | {r['session']} "
                      f"| {f(r['pct'])} | {r['price']} | {f(r['d0'])} "
                      f"| {f(r['d1'])} | {f(r['d3'])} |")
        md.append("")
    else:
        md += ["本周无逻辑线正式提及。", ""]
    if logic_unmatched:
        md += [f"名称未匹配代码（未入账）：{'、'.join(logic_unmatched)}", ""]
    for title, rows in (("涨幅前列（d1）", pack["top"]),
                        ("跌幅前列（d1）", pack["bottom"])):
        md += [f"## {title}", "", "| 日期 | 名称 | 线 | 场次 | 提及时涨幅% | d0% | d1% | d3% | 环境 |",
               "|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            f = lambda x: "—" if x is None else f"{x:.2f}"
            md.append(f"| {r['date']} | {r['name']} | {r['line']} | {r['session']} "
                      f"| {f(r['pct'])} | {f(r['d0'])} | {f(r['d1'])} | {f(r['d3'])} | {r['env']} |")
        md.append("")
    with open(os.path.join(MD, f"evolution-{tag}.md"), "w",
              encoding="utf-8") as f:
        f.write("\n".join(md))
    print(f"evolution-{tag}: cur={len(cur_recs)} prev={len(prev_recs)}")
    print(json.dumps(pack["by_line_cur"], ensure_ascii=False))

if __name__ == "__main__":
    main()
