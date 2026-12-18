#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""买点型选股（偏好形态·形态买点三型）——按快照时点逐份出名单，只列当时能买的。
突破型：上影池冲过上影高点；承接型：上影后两日内高开横住守黄线；
低吸型：对量＋近10日上行趋势，早盘下杀不破近5日低（深度上限 -8%，跌幅超过 -8% 不考虑）；
下杀收回进正式须过量能门（2026-12-18 用户拍板，三条满足至少两条）：①收回时点量比≥1.2
（腾讯 f[49] 同时段口径）；②收回段成交量>下杀段成交量（快照序列累计量增量，低点拍为界）；
③累计成交额≥昨日全天额×时段进度 pace（与突破型同表）。过不了门只出提示行、注明量能未跟上，
后续拍量能补齐可升级正式。排序权重同日调整：承接型最前（回测三型唯一双正）、突破型压后
（次日胜率 34%/−2.10%，追高型下压）。
用法：snapshot_picks.py [日期] [--send] [--auto] [--live]
--live：钩子模式（2026-11-27 用户定「落一个快照就发」）——节拍器每落一拍新快照，
  就对该拍逐只判定；状态跨拍持久化（fired 锁、T2 下杀不破→收回升级）。
  当日首次运行先把已落盘的拍静默补算建状态、不补发。
  发送节奏（2026-12-08 用户改定）：09:45 前逐拍直发；09:45 起改
  20 分钟窗汇总一封（全天同宽、与黄线回收选股合并）——同窗各拍攒进
  pending，窗口结束（下一窗首拍到达或
  墙钟过窗）时按窗一封发出，封内仍按时点分段；15:00 收盘拍后全量 flush。
--auto：旧收盘后汇总模式（钩子已改用 --live，保留备查）。"""
import json, os, glob, subprocess, sys, tempfile, datetime
WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
from market_data import concept_label  # noqa: E402  题材概念列共用口径（2026-12-08 用户定）
STATE = os.path.expanduser("~/hooks/state/snapshot-picks.json")
LIVE_STATE = os.path.expanduser("~/hooks/state/snapshot-picks-live.json")

def limit_pct(code):
    if code.startswith(("300", "301", "688", "689")): return 20.0
    if code.startswith(("8", "4", "920")): return 30.0
    return 10.0

def step_up(bars):
    amt = [b["vol"] * b["close"] for b in bars[-15:]]
    if len(amt) < 10 or min(amt[-10:]) <= 0: return False
    if max(amt) / min(x for x in amt if x > 0) > 40:
        amt = amt[-8:]
        if len(amt) < 8: return False
        return sum(amt[-4:]) / 4 >= 1.6 * (sum(amt[:4]) / 4)
    return sum(amt[-5:]) / 5 >= 1.6 * (sum(amt[-10:-5]) / 5)


def _enrich_amt_yday(universe, date):
    """给对量面补昨日全天额（亿，量能门③用）；已有则跳过。"""
    if all(v.get("amt_yday") for v in universe.values()):
        return
    try:
        import market_data as _md
        _am = _md.prev_amount_map(date)
    except Exception:
        _am = {}
    for c, v in universe.items():
        v.setdefault("amt_yday", _am.get(c) or 0)

def pace_of(hhmm):
    """时段进度系数（与突破型放量门同表，2026-12-07 定）：累计额须达昨额×pace。"""
    return 0.35 if hhmm <= "09:40" else 0.5 if hhmm <= "10:30" else 0.65 if hhmm <= "11:30" else 0.8 if hhmm <= "14:00" else 0.9

def vol_gate(series, r, pre, hhmm, liangbi):
    """下杀收回量能门（2026-12-18 用户拍板）：三条满足至少两条才进正式。
    series＝本票当日快照序列 [(hhmm, lo, vol, price)]（含当前拍，累计量口径）；
    ②收回段量>下杀段量：下杀起点取低点拍之前现价最高的拍（下杀前高点），
    低点拍累计量减起点拍累计量＝下杀段量，当前拍累计量减低点拍累计量＝
    收回段量（快照粒度 3–5 分钟一拍，各界取最接近的拍，属近似口径；
    不从首拍算，避免把开盘量全记进下杀段）。
    liangbi 为 None（历史重演取不到当日量比）时①按未满足计，须②③全过。
    返回 (过门 bool, 明细串)。"""
    items = []
    ok1 = liangbi is not None and liangbi >= 1.2
    items.append(f"量比{liangbi:.2f}" + ("✓" if ok1 else "✗") if liangbi is not None else "量比未核✗")
    ok2 = False
    if series and len(series) >= 2:
        low_i = min(range(len(series)), key=lambda i: series[i][1])
        start_i = max(range(low_i + 1),
                      key=lambda i: series[i][3] if len(series[i]) > 3 else 0)
        down_vol = series[low_i][2] - series[start_i][2]
        up_vol = series[-1][2] - series[low_i][2]
        ok2 = up_vol > down_vol and up_vol > 0
        items.append(f"收回段量{up_vol/1e4:.0f}万股{'>' if ok2 else '≤'}下杀段{down_vol/1e4:.0f}万股" + ("✓" if ok2 else "✗"))
    else:
        items.append("段量无序列✗")
    pace = pace_of(hhmm)
    amt_yday = pre.get("amt_yday") or 0
    ok3 = amt_yday > 0 and r.get("amt", 0) >= amt_yday * pace
    items.append(f"累计额{r.get('amt',0):.2f}亿{'≥' if ok3 else '<'}昨额{amt_yday:.2f}亿×{pace}" + ("✓" if ok3 else "✗"))
    passed = sum([ok1, ok2, ok3]) >= 2
    return passed, "量能门" + ("过" if passed else "未过") + "（" + "；".join(items) + "）"

def fetch_liangbi(codes):
    """批量拉腾讯实时报价量比 f[49]（仅当日实盘用；历史重演不调用）。"""
    def sym(c):
        return ("bj" + c) if c.startswith("92") else ("sh" + c) if c.startswith(("60", "68")) else ("sz" + c)
    out = {}
    codes = list(codes)
    for i in range(0, len(codes), 100):
        batch = codes[i:i + 100]
        try:
            raw = subprocess.run(["curl", "-s", "-m", "20",
                                  "https://qt.gtimg.cn/q=" + ",".join(sym(c) for c in batch)],
                                 capture_output=True).stdout
            for line in raw.decode("gbk", errors="replace").splitlines():
                if "=" not in line or '"' not in line:
                    continue
                f = line.split('"')[1].split("~")
                code = line.split("=")[0].replace("v_", "").strip()[2:]
                try:
                    if len(f) > 49 and f[49]:
                        out[code] = float(f[49])
                except ValueError:
                    pass
        except Exception:
            pass
    return out

def build_faces(date):
    """上影池＋对量面，按日缓存（池只用 <date 的日K，当日恒定）。"""
    cache = os.path.expanduser(f"~/hooks/state/snapshot-picks-faces-{date}.json")
    if os.path.exists(cache):
        try:
            d = json.load(open(cache))
            _enrich_amt_yday(d["universe"], date)
            return d["pool"], d["universe"]
        except Exception:
            pass
    base = json.load(open(f"{WS}/market-data/base_info.json", encoding="utf-8"))
    pool, universe = {}, {}
    adir = f"{WS}/market-data/qfq5y"
    for fn in os.listdir(adir):
        if not fn.endswith(".json"): continue
        code = fn[:-5]
        if not code.isdigit(): continue
        try: allb = json.load(open(os.path.join(adir, fn)))
        except (OSError, ValueError): continue
        if not isinstance(allb, list): continue
        bars = [b for b in allb if b["date"] < date]
        if len(bars) < 120: continue
        info = base.get(code)
        if info is not None and info.get("st"): continue
        if step_up(bars) and (bars[-1]["close"] / bars[-11]["close"] - 1) * 100 >= 10.0:
            universe[code] = {"low5": min(b["low"] for b in bars[-5:])}
        if info is not None and (info.get("mktcap_yi") or 0) < 20: continue
        hi120 = max(b["high"] for b in bars[-120:])
        if bars[-1]["close"] > hi120 * 0.80: continue
        low60 = min(b["low"] for b in bars[-60:])
        shadow = None
        for i in range(len(bars) - 10, len(bars)):
            b, pb = bars[i], bars[i - 1]
            hipct = (b["high"] / pb["close"] - 1) * 100
            clpct = (b["close"] / pb["close"] - 1) * 100
            if not (hipct >= 7.0 and (hipct - clpct) >= 4.0 and clpct >= -2.0): continue
            avg20 = sum(x["vol"] for x in bars[i-20:i]) / 20
            vol_ok = (avg20 > 0 and b["vol"] >= 1.5 * avg20) or step_up(bars[:i + 1])
            if vol_ok:
                shadow = {"high": b["high"], "close": b["close"], "idx": i}
        if not shadow: continue
        after = bars[shadow["idx"] + 1:]
        if any(b["low"] < low60 * 1.02 for b in after): continue
        if bars[-1]["close"] < shadow["close"] * 0.85: continue
        pool[code] = {"trig": shadow["high"], "fresh": shadow["idx"] >= len(bars) - 2,
                      "near": bars[-1]["close"] >= shadow["high"] * 0.85,
                      "amt5": sum(b["vol"] * b["close"] for b in bars[-5:]) / 5 / 1e8}
    # 昨日成交额硬门（2026-12-02 用户定）：昨额＜8000万元不进上影池/对量面；
    # 数据走共享 helper（close 快照 amount_yi），取不到按不达标。
    import market_data as _md
    _am = _md.prev_amount_map(date)
    pool = {c: v for c, v in pool.items() if (_am.get(c) or 0) >= 0.8}
    universe = {c: v for c, v in universe.items() if (_am.get(c) or 0) >= 0.8}
    for _c, _v in universe.items():
        _v["amt_yday"] = _am.get(_c) or 0
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        json.dump({"pool": pool, "universe": universe}, open(cache, "w"))
    except Exception:
        pass
    return pool, universe

def load_rows(p):
    d = json.load(open(p))
    rows = {}
    for r in d["rows"]:
        try:
            price = float(r["trade"]); prev = float(r["settlement"])
            hi = float(r["high"]); lo = float(r["low"])
            amt = float(r["amount"] or 0); vol = float(r["volume"] or 0)
            opn = float(r.get("open") or 0)
        except (TypeError, ValueError): continue
        if price <= 0 or prev <= 0: continue
        rows[r["code"]] = {"code": r["code"], "name": r.get("name", ""), "price": price, "prev": prev,
                           "pct": (price / prev - 1) * 100, "hi": hi, "lo": lo,
                           "lopct": (lo / prev - 1) * 100,
                           "vwap": amt / vol if vol else 0, "open": opn, "amt": amt / 1e8, "vol": vol}
    return rows

def eval_snapshot(rows, pool, universe, fired, t2_state, hhmm, vol_series=None, liangbi_map=None):
    """对一拍快照逐只判定三型；fired/t2_state 就地更新，返回 hits。"""
    hits = []
    for code, pre in pool.items():
        r = rows.get(code)
        if not r or "ST" in r["name"] or r["pct"] <= -8.0: continue
        lim = limit_pct(code); sealed = r["pct"] >= lim * 0.98
        # 突破型加门（2026-12-07 用户定）：当日涨幅≥+2% 且放量（今日累计额≥近5日均额×时段系数）
        # 才触发——旧口径只判站上旧上影高点，跌着的票也报「突破」。
        pace = pace_of(hhmm)
        if ("T1", code) not in fired and r["price"] >= pre["trig"] * 1.01 \
                and r["vwap"] and r["price"] >= r["vwap"] \
                and r["pct"] >= 2.0 and pre.get("amt5") and r.get("amt", 0) >= pre["amt5"] * pace:
            fired.add(("T1", code))
            if not sealed:
                hits.append((r["name"], r, "突破型", f"站稳上影高点 {pre['trig']:.2f} 上方（超 1%＋黄线之上＋涨幅≥2%放量）"))
        elif ("T3", code) not in fired and pre["fresh"] and pre["near"] and r["open"] \
                and (r["open"] / r["prev"] - 1) * 100 >= 1.0 \
                and r["pct"] >= 0 and r["vwap"] and r["price"] >= r["vwap"] * 0.995 and r["hi"] < pre["trig"]:
            fired.add(("T3", code))
            hits.append((r["name"], r, "承接型", f"高开横住守黄线，触发位 {pre['trig']:.2f}"))
    if vol_series is not None:
        for code in universe:
            r0 = rows.get(code)
            if r0:
                vol_series.setdefault(code, []).append((hhmm, r0["lo"], r0.get("vol", 0), r0["price"]))
    if hhmm <= "11:33":
        for code, pre in universe.items():
            r = rows.get(code)
            if not r or "ST" in r["name"] or r["pct"] <= -8.0: continue
            lim = limit_pct(code); sealed = r["pct"] >= lim * 0.98
            if sealed: continue
            state = t2_state.get(code)
            if state == "收回": continue
            if not (-8.0 < r["lopct"] <= -2.0 and r["lo"] >= pre["low5"] * 0.99): continue
            if r["pct"] >= r["lopct"] + 2.5:
                # 量能门（2026-12-18 用户拍板）：过门才进正式；未过只出提示行，
                # 状态记「收回未过门」，后续拍量能补齐可再判升级正式。
                passed, gate_note = vol_gate(
                    (vol_series or {}).get(code), r, pre, hhmm,
                    (liangbi_map or {}).get(code))
                note = ("下杀后收回确认（由下杀不破升级）" if state == "不破"
                        else f"日内低 {r['lo']:.2f}（{r['lopct']:.1f}%）未破近5日低、已收回")
                if passed:
                    t2_state[code] = "收回"
                    hits.append((r["name"], r, "低吸型·下杀收回", note + "；" + gate_note))
                elif state != "收回未过门":
                    t2_state[code] = "收回未过门"
                    hits.append((r["name"], r, "低吸型·下杀收回（提示）",
                                 note + "；量能未跟上，不进正式、只提示；" + gate_note))
            elif state is None and r["pct"] <= r["lopct"] + 1.5:
                t2_state[code] = "不破"
                hits.append((r["name"], r, "低吸型·下杀不破", f"日内低 {r['lo']:.2f}（{r['lopct']:.1f}%）未破近5日低"))
    return hits

def hits_table(hits):
    lines = ["| 名称 | 题材概念 | 涨幅（现价） | 买点类型 | 关键位 |", "|---|---|---|---|---|"]
    # 排序权重（2026-12-18 用户拍板）：承接型最前（回测唯一双正），
    # 下杀收回（过量能门）次之，下杀不破再次，突破型压后（追高型下压），
    # 量能未过门提示行垫底。
    def _rank(kind):
        if kind == "承接型": return 0
        if kind == "低吸型·下杀收回": return 1
        if kind == "低吸型·下杀不破": return 2
        if kind == "突破型": return 3
        return 4
    for nm, r, kind, key in sorted(hits, key=lambda x: (_rank(x[2]), -x[1]["pct"])):
        lines.append(f"| {nm} | {concept_label(code=r.get('code'), name=nm)} | {r['pct']:+.2f}%（{r['price']:.2f}） | {kind} | {key} |")
    return lines

def send_md(md_text, subject):
    tmp = tempfile.mkdtemp(prefix="snap-picks-")
    md_path = os.path.join(tmp, "s.md"); html_path = os.path.join(tmp, "s.html")
    open(md_path, "w", encoding="utf-8").write(md_text)
    r = subprocess.run([os.path.join(WS, "pdf-tools/venv/bin/python"),
                        os.path.join(WS, "pdf-tools/md_to_html_email.py"), md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print("convert failed:", r.stderr[-200:], file=sys.stderr); return False
    r = subprocess.run([sys.executable, os.path.join(WS, "quant-tools/send_raw.py"),
                        "--subject", subject, "--html", html_path, "--to", "you@example.com"],
                       capture_output=True, text=True, timeout=180)
    print("send rc:", r.returncode, r.stdout.strip()[-140:], file=sys.stderr)
    return r.returncode in (0, 3)

INTRO = ("形态买点三型（排序按权重：承接型优先、突破型压后，2026-12-18 用户拍板）：承接型＝上影后两日内、高开横住守黄线不等突破；"
         "低吸型＝对量＋近10日上行趋势中早盘下杀不破近5日低（或下杀后收回），下杀收回进正式须过量能门（量比≥1.2／收回段量>下杀段量／累计额达昨额时段进度，三条满足两条），未过门只提示；"
         "突破型＝站稳上影高点上方（超 1% 且在黄线之上，当日涨幅≥+2% 且放量，2026-12-07 加门）。下杀深度上限 −8%、盘中跌幅超过 −8% 一律不考虑。")

AGG_START = "09:45"  # 此刻起（含）改 20 分钟窗汇总，之前逐拍直发（2026-12-08 用户定）

def win_len(ws):
    """窗长：全天 20 分钟（2026-12-08 用户定：上午跟下午一样）。"""
    return 20

def win_start(hhmm):
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    step = win_len(hhmm)
    return f"{h:02d}:{(m // step) * step:02d}"

def win_end(ws):
    t = int(ws[:2]) * 60 + int(ws[3:5]) + win_len(ws)
    return f"{t // 60:02d}:{t % 60:02d}"

MERGE_START = "09:40"  # 此窗起与黄线回收选股合并一封（买点型选股+黄线回收选股）

def _win_md(st, date, w, secs, total, pool_n, universe_n, level):
    """一窗的正文：level=1 独立成封（H1＋## 分段），level=2 合并块（##＋###）。"""
    h1, h2 = ("#", "##") if level == 1 else ("##", "###")
    L = [f"{h1} 买点型选股 · {date} {w}–{win_end(w)}" + (" 汇总" if level == 1 else f"（{total} 只）"), "",
         f"本{'封' if level == 1 else '段'}汇总 {w}–{win_end(w)} 共 {len(secs)} 拍、{total} 只（09:45 后汇总：20 分钟一窗）。" + INTRO +
         f"上影池 {pool_n} 只、对量活跃面 {universe_n} 只。只列当时能买的（未封死涨停）。", ""]
    for s in secs:
        hits = [(h[0], h[1], h[2], h[3]) for h in s["hits"]]
        L += [f"{h2} {s['hhmm']}（{len(hits)} 只）", ""] + hits_table(hits) + [""]
    return "\n".join(L)

def flush_windows(st, date, pool_n, universe_n, upto=None, all_=False):
    """pending 里窗口已结束的段按窗汇总发送；成功才移除，失败留 pending
    下趟重试并累计 fails。10:00 起的窗存块进 agg_mail 与黄线回收选股
    合并一封（宽限未到时留 pending、不算失败）。返回 (sent_wins, fail_wins)。"""
    import agg_mail
    pend = st.setdefault("pending", [])
    if not pend:
        if upto is not None:
            agg_mail.try_flush(date, upto=upto, all_=all_)
        return [], []
    sent_w, fail_w = [], []

    def _done(w, total):
        st["pending"] = [s for s in st["pending"] if s["win"] != w]
        st["sent"].append({"hhmm": f"{w}–{win_end(w)}", "n": total})
        st["fails"].pop("win" + w, None)
        sent_w.append(w)

    for w in sorted({s["win"] for s in pend}):
        if not all_ and upto is not None and win_end(w) > upto:
            continue
        secs = [s for s in pend if s["win"] == w]
        total = sum(len(s["hits"]) for s in secs)
        if w >= MERGE_START:
            if agg_mail.is_sent(date, w):
                _done(w, total)
                continue
            block = _win_md(st, date, w, secs, total, pool_n, universe_n, 2)
            r = agg_mail.deposit(date, w, "picks", block, total)
            if r == "late":  # 窗已合并发出，本块单独补发
                md = _win_md(st, date, w, secs, total, pool_n, universe_n, 1)
                if send_md(md, f"买点型选股 · {date} {w}–{win_end(w)}（{total} 只）"):
                    _done(w, total)
                else:
                    st["fails"]["win" + w] = st["fails"].get("win" + w, 0) + 1
                    fail_w.append(w)
                continue
            sw2, fw2 = agg_mail.try_flush(date, upto=upto, all_=all_)
            if w in sw2 or agg_mail.is_sent(date, w):
                _done(w, total)
            elif w in fw2:
                st["fails"]["win" + w] = st["fails"].get("win" + w, 0) + 1
                fail_w.append(w)
            continue
        md = _win_md(st, date, w, secs, total, pool_n, universe_n, 1)
        if send_md(md, f"买点型选股 · {date} {w}–{win_end(w)}（{total} 只）"):
            _done(w, total)
        else:
            st["fails"]["win" + w] = st["fails"].get("win" + w, 0) + 1
            fail_w.append(w)
    return sent_w, fail_w

def run(date, send):
    pool, universe = build_faces(date)
    snaps = sorted(glob.glob(f"{WS}/market-data/snapshots/intraday-{date}-*.json"))
    fired, sections = set(), []
    t2_state = {}
    vol_series = {}
    is_today = date == datetime.datetime.now().strftime("%Y-%m-%d")
    for p in snaps:
        hh = p.split("-")[-1].replace(".json", "")
        hhmm = hh[:2] + ":" + hh[2:4]
        if hhmm >= "15:02": continue
        rows = load_rows(p)
        lb = fetch_liangbi(universe.keys()) if is_today else None
        hits = eval_snapshot(rows, pool, universe, fired, t2_state, hhmm, vol_series, lb)
        if hits:
            lines = [f"## {hhmm}（{len(hits)} 只）", ""] + hits_table(hits) + [""]
            sections.append((hhmm, len(hits), lines))
    L = [f"# 买点型选股 · {date}（按时点·形态买点三型）", "",
         INTRO + f"上影池 {len(pool)} 只、对量活跃面 {len(universe)} 只。每个快照时间一张独立选股表，只列当时能买的（未封死涨停）。", ""]
    for _h, _n, lines in sections: L += lines
    if not send:
        for hhmm, n, _l in sections: print(hhmm, n, "只")
        print(f"pool {len(pool)} universe {len(universe)} sections {len(sections)}")
        return True
    return send_md("\n".join(L), f"买点型选股 · {date}（按时点·形态买点三型）")

def live():
    now = datetime.datetime.now()
    date = now.strftime("%Y-%m-%d")
    try:
        from trade_calendar import is_trade_day
        if not is_trade_day():
            print(json.dumps({"decision": "silent", "reason": "非交易日"})); return
    except Exception:
        pass
    st = {}
    if os.path.exists(LIVE_STATE):
        try: st = json.load(open(LIVE_STATE))
        except Exception: st = {}
    if st.get("date") != date:
        st = {"date": date, "armed": False, "processed": [], "fired": [], "t2": {}, "sent": [], "fails": {}, "vol_series": {}}
    st.setdefault("fails", {})
    st.setdefault("pending", [])
    snaps = sorted(glob.glob(f"{WS}/market-data/snapshots/intraday-{date}-*.json"))
    todo = []
    for p in snaps:
        hh = os.path.basename(p).split("-")[-1].replace(".json", "")
        hhmm = hh[:2] + ":" + hh[2:4]
        if hhmm >= "15:02": continue
        if hh not in st["processed"]: todo.append((hh, hhmm, p))
    if not todo and not st["pending"]:
        print(json.dumps({"decision": "silent", "reason": "无新快照"})); return
    pool, universe = build_faces(date)
    fired = set(tuple(x) for x in st["fired"])
    t2 = dict(st["t2"])
    vol_series = {k: [tuple(x) for x in v] for k, v in (st.get("vol_series") or {}).items()}
    def save():
        st["fired"] = sorted(list(x) for x in fired)
        st["t2"] = t2
        st["vol_series"] = vol_series
        os.makedirs(os.path.dirname(LIVE_STATE), exist_ok=True)
        json.dump(st, open(LIVE_STATE, "w"), ensure_ascii=False)
    if not st["armed"]:
        for hh, hhmm, p in todo:
            rows = load_rows(p)
            eval_snapshot(rows, pool, universe, fired, t2, hhmm, vol_series)
            st["processed"].append(hh)
        st["armed"] = True
        save()
        print(json.dumps({"decision": "silent", "reason": f"已建状态（静默补算 {len(todo)} 拍，不补发），后续新拍实时发"}))
        return
    failed = []
    sent_n = 0
    if not todo:
        # 无新快照：墙钟过窗也要把到期窗口汇总发出
        sw, _fw = flush_windows(st, date, len(pool), len(universe),
                                upto=now.strftime("%H:%M"))
        save()
        bad = [w for w in {s["win"] for s in st["pending"]}
               if st["fails"].get("win" + w, 0) >= 2]
        if bad:
            print(json.dumps({"decision": "wake", "reason": "汇总发送失败",
                              "events": [{"date": date, "hhmm": bad}]}))
        else:
            print(json.dumps({"decision": "silent",
                              "reason": f"无新快照；汇总发送 {len(sw)} 封"}))
        return
    for hh, hhmm, p in todo:
        rows = load_rows(p)
        fired_before = set(fired); t2_before = dict(t2)
        vs_before = {k: list(v) for k, v in vol_series.items()}
        if hhmm >= AGG_START:
            flush_windows(st, date, len(pool), len(universe), upto=hhmm)
        hits = eval_snapshot(rows, pool, universe, fired, t2, hhmm, vol_series,
                             fetch_liangbi(universe.keys()))
        if hhmm < AGG_START:
            if hits:
                L = [f"# 买点型选股 · {date} {hhmm}", "",
                     f"本拍快照落盘 {hh[:2]}:{hh[2:4]}:{hh[4:6]}。" + INTRO +
                     f"上影池 {len(pool)} 只、对量活跃面 {len(universe)} 只。只列本拍当时能买的（未封死涨停）。", "",
                     f"## {hhmm}（{len(hits)} 只）", ""] + hits_table(hits) + [""]
                # 09:45 前逐拍直发同样附走强名单（2026-12-15 用户定「每次发」）
                import agg_mail as _am
                md_out, n_strong = _am.append_strong(date, hhmm, "\n".join(L))
                subj = f"买点型选股 · {date} {hhmm}（{len(hits)} 只"
                subj += f"／走强 {n_strong} 只）" if n_strong else "）"
                if send_md(md_out, subj):
                    try:
                        _am.deposit_strong_pool(date, hhmm, "picks",
                                                "买点型选股",
                                                "\n".join(hits_table(hits)))
                    except Exception:
                        pass
                    st["sent"].append({"hhmm": hhmm, "n": len(hits)}); sent_n += 1
                    st["processed"].append(hh); st["fails"].pop(hh, None)
                else:
                    fired = fired_before; t2 = t2_before; vol_series = vs_before
                    st["fails"][hh] = st["fails"].get(hh, 0) + 1
                    if st["fails"][hh] >= 2: failed.append(hhmm)
            else:
                st["processed"].append(hh); st["fails"].pop(hh, None)
        else:
            if hits:
                st["pending"].append({
                    "win": win_start(hhmm), "hhmm": hhmm,
                    "stamp": f"{hh[:2]}:{hh[2:4]}:{hh[4:6]}",
                    "hits": [[nm, r, kind, key] for nm, r, kind, key in hits]})
            st["processed"].append(hh); st["fails"].pop(hh, None)
            if hhmm >= "15:00":
                flush_windows(st, date, len(pool), len(universe), all_=True)
        save()
    bad = [w for w in {s["win"] for s in st["pending"]}
           if st["fails"].get("win" + w, 0) >= 2]
    if failed or bad:
        print(json.dumps({"decision": "wake", "reason": "发送失败",
                          "events": [{"date": date, "hhmm": failed + bad}]}))
    else:
        print(json.dumps({"decision": "silent",
                          "reason": f"已处理 {len(todo)} 拍、直发 {sent_n} 封、待汇总 {len(st['pending'])} 段"}))

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    send = "--send" in sys.argv
    auto = "--auto" in sys.argv
    now = datetime.datetime.now()
    date = args[0] if args else now.strftime("%Y-%m-%d")
    if "--live" in sys.argv:
        live(); return
    if auto:
        try:
            from trade_calendar import is_trade_day
            if not is_trade_day(): print(json.dumps({"decision": "silent", "reason": "非交易日"})); return
        except Exception:
            pass
        if now.strftime("%H:%M") < "15:04":
            print(json.dumps({"decision": "silent", "reason": "未到收盘后"})); return
        snaps = glob.glob(f"{WS}/market-data/snapshots/intraday-{date}-*.json")
        if not any(os.path.basename(p).split("-")[-1][:2] >= "15" for p in snaps):
            print(json.dumps({"decision": "silent", "reason": "收盘快照未落盘"})); return
        st = {}
        if os.path.exists(STATE):
            try: st = json.load(open(STATE))
            except Exception: st = {}
        if st.get("last_run") == date:
            print(json.dumps({"decision": "silent", "reason": "今日已跑"})); return
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = run(date, True)
        if ok:
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            json.dump({"last_run": date}, open(STATE, "w"))
            print(json.dumps({"decision": "silent", "reason": "已发送"}))
        else:
            print(json.dumps({"decision": "wake", "reason": "发送失败", "events": [{"date": date}]}))
        return
    run(date, send)

if __name__ == "__main__":
    main()
