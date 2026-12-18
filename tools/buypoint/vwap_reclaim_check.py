#!/usr/bin/env python3
"""黄线回收检测（快照驱动）。

当日提及名单（正式／观察／竞价超预期）里的票，盘中跌破分时黄线（均价线
＝累计成交额÷累计成交量）后又重新站回黄线时，产出一个回收事件。
检测节奏＝盘中快照落盘节奏：只在新快照出现时评估，不另行取数。

用法：
  python3 vwap_reclaim_check.py            # 实时一趟（hook 调用），输出一行 JSON 决策
  python3 vwap_reclaim_check.py --replay 2026-11-23   # 回放某日全部归档快照，打印事件
状态文件：~/hooks/state/vwap-reclaim.json（HATCH_HOOK_DRY_RUN=1 时不写）

发送节奏（2026-12-08 用户改定）：09:45 前逐拍直发；09:45 起改
20 分钟窗汇总一封（全天同宽）——事件先攒进 state.pending（按 20 分钟
窗分组），窗口结束（下一窗首拍到达）时按窗一封发出，封内仍两池分段、
带站回时点。各窗与买点型选股合并
一封（agg_mail）。【2026-11-27 12:30 用户定】原 10:00–11:00 静默
时段取消，该时段事件照常入窗、随合并邮件发出。15:00 收盘拍后全量
flush。
"""
import glob
import json
import os
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
sys.path.insert(0, os.path.join(WS, "quant-tools"))
from market_data import concept_label  # noqa: E402  题材概念列共用口径（2026-12-08 用户定）
SNAP_DIR = os.path.join(WS, "market-data/snapshots")
HIDDEN = os.path.join(WS, "goals/goal/hidden_files")
DISCIPLINE_DIR = os.path.join(WS, "discipline-line")
STATE_PATH = os.path.expanduser("~/hooks/state/vwap-reclaim.json")
TIER_RANK = {"观察": 1, "超预期": 2, "正式": 3}
DRY = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"


def clean_name(cell):
    cell = cell.strip()
    m = re.match(r"\[([^\]]+)\]\([^)]*\)", cell)
    if m:
        cell = m.group(1)
    return cell.replace("**", "").strip()


def parse_md_pool(path, pool, name2code):
    """按标题切换档位（正式/观察），收集表格首列名称。"""
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return
    mode = None
    for ln in lines:
        if ln.startswith("#"):
            lvl = len(ln) - len(ln.lstrip("#"))
            if "正式" in ln:
                mode = "正式"
            elif "观察" in ln:
                mode = "观察"
            elif lvl <= 2:
                mode = None
            # 三级及以下标题（如「### 纪律（5 只）」）不重置、继承上级档位
            # （2026-11-26 修：尾盘四线合并的线别小节标题曾把正式名单整段漏掉）
            continue
        if mode and ln.startswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if not cells:
                continue
            name = clean_name(cells[0])
            if not name or name in ("名称", "---") or set(name) <= set("-: "):
                continue
            code = name2code.get(name)
            if not code:
                continue
            old = pool.get(code)
            if old is None or TIER_RANK[mode] > TIER_RANK[old["tier"]]:
                pool[code] = {"name": name, "tier": mode}


def load_pool(date):
    name2code = json.load(open(os.path.join(WS, "pdf-tools/stock_names.json"), encoding="utf-8"))
    pool = {}
    for path in [
        os.path.join(HIDDEN, f"auction-brief-filled-{date}.md"),
        os.path.join(HIDDEN, f"四线八份-{date}-早间.md"),
        os.path.join(HIDDEN, f"四线八份-{date}-午间.md"),
        os.path.join(HIDDEN, f"尾盘选股-{date}-四线合并.md"),
        os.path.join(DISCIPLINE_DIR, f"盘中滚动-{date}.md"),
    ]:
        parse_md_pool(path, pool, name2code)
    # 竞价超预期（已发标记名单）
    sp = os.path.join(HIDDEN, f"auction-surprise-sent-{date}.json")
    if os.path.exists(sp):
        try:
            names = json.load(open(sp, encoding="utf-8")).get("names", {})
            for lst in names.values():
                for name in lst:
                    code = name2code.get(name)
                    if not code:
                        continue
                    old = pool.get(code)
                    if old is None or TIER_RANK["超预期"] > TIER_RANK[old["tier"]]:
                        pool[code] = {"name": name, "tier": "超预期"}
        except (OSError, ValueError):
            pass
    return pool


def _limit_pct(code):
    if code[:3] in ("688", "689", "300", "301"):
        return 20.0
    if code.startswith("920") or code[0] in "84":
        return 30.0
    return 10.0


def _close_rows(date):
    p = os.path.join(WS, "market-data", "snapshots", f"close-{date}.json")
    if not os.path.exists(p):
        return []
    try:
        d = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d.get("rows") if isinstance(d, dict) else d


def load_hot_pool(date, exclude):
    """热门强势池（2026-11-26 用户定，纯脚本、无模型判断）：昨日强势证据任一即入——
    昨涨≥5%／昨额≥30亿／昨池（昨涨停池）／昨破（昨高摸板未封）／近5日封过板。
    与当日提及池重合的剔除（提及池已有自己的提示），ST 剔除。tier 统一标「强势」。"""
    sys.path.insert(0, os.path.join(WS, "quant-tools"))
    try:
        from trade_calendar import prev_trading_day
        from datetime import date as _d
        y, m, dd = (int(x) for x in date.split("-"))
        cur = _d(y, m, dd)
    except Exception:
        return {}
    try:
        bi = json.load(open(os.path.join(WS, "market-data", "base_info.json"),
                            encoding="utf-8"))
    except (OSError, ValueError):
        bi = {}
    days = []
    for _ in range(5):
        cur = prev_trading_day(cur)
        days.append(cur.strftime("%Y-%m-%d"))
    prev = days[0]
    hot = {}

    def add(code, name):
        if not code or code in exclude or code in hot:
            return
        info = bi.get(code) or {}
        nm = info.get("name") or name or ""
        if info.get("st") or "ST" in nm:
            return
        hot[code] = {"name": nm or name, "tier": "强势"}

    for x in _close_rows(prev):
        code = x.get("code")
        try:
            chg = float(x.get("chg_pct"))
            hi = float(x.get("high") or 0)
            pc = float(x.get("prev_close") or 0)
            amt = float(x.get("amount_yi") or 0)
        except (TypeError, ValueError):
            continue
        lim = _limit_pct(code)
        if (chg >= 5 and amt >= 5) or amt >= 30:
            add(code, x.get("name", ""))
        elif pc > 0 and hi > 0 and (hi / pc - 1) * 100 >= lim - 0.5 and chg < lim - 0.5:
            add(code, x.get("name", ""))  # 昨破
    zt_path = os.path.join(WS, "market-data", "pools", f"zt-{prev}.json")
    if os.path.exists(zt_path):
        try:
            zd = json.load(open(zt_path, encoding="utf-8"))
            for x in (zd.get("pool") if isinstance(zd, dict) else zd) or []:
                add(x.get("code"), x.get("name", ""))
        except (OSError, ValueError):
            pass
    for dstr in days:  # 近5日封过板
        for x in _close_rows(dstr):
            code = x.get("code")
            try:
                if float(x.get("chg_pct")) >= _limit_pct(code) - 0.5:
                    add(code, x.get("name", ""))
            except (TypeError, ValueError):
                continue
    return hot


def snap_rows(path):
    try:
        data = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("rows") if isinstance(data, dict) else data
    out = {}
    for r in rows or []:
        try:
            price = float(r.get("trade") or 0)
            vol = float(r.get("volume") or 0)
            amt = float(r.get("amount") or 0)
            prev = float(r.get("settlement") or 0)
            hi = float(r.get("high") or 0)
            lo = float(r.get("low") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or vol <= 0 or amt <= 0:
            continue
        vwap = amt / vol
        if lo > 0 and hi > 0 and not (lo * 0.98 <= vwap <= hi * 1.02):
            continue
        out[r["code"]] = {"price": price, "vwap": vwap, "prev": prev, "low": lo}
    return out


MIN_DEPTH = 0.5      # 跌破深度门槛：曾低于黄线至少 0.5% 才算「掉下去」
MIN_BELOW_SNAPS = 2  # 持续门槛：至少连续 2 张快照在线下才算「过段时间」
RECLAIM_DIST = 0.3   # 站回门槛：站回时须高于黄线至少 0.3%，防贴线 flicker
MAX_ALERTS_PER_DAY = 2


def evaluate(state, pool, rows, hhmm):
    """state: {code: {side, below_since, below_snaps, max_depth, alerts, prev_dist,
    fired}}；返回回收事件。两条触发路径（2026-11-26 晚加「快回」）：
    慢回＝连续 ≥2 张快照在线下、最深 ≤-0.5% 后站回 +0.3%；
    快回＝上一张快照还在 +0.3% 以下、本张站回 +0.3%，且日内最低价曾低于黄线
    ≥1%（下杀发生在两张快照之间、慢回抓不到时用，襄阳轴承 11-26 10:41 实证）。
    同一轮站回只报一次（fired），再次跌破后重新武装。"""
    events = []
    for code, info in pool.items():
        q = rows.get(code)
        if not q:
            continue
        st = state.setdefault(code, {"side": None, "below_since": None,
                                     "below_snaps": 0, "max_depth": 0.0,
                                     "alerts": 0, "prev_dist": None, "fired": False})
        dist = (q["price"] / q["vwap"] - 1) * 100
        low_dist = (q["low"] / q["vwap"] - 1) * 100 if q.get("low", 0) > 0 else 0.0
        if dist < 0:
            if st["side"] != "below":
                st["side"] = "below"
                st["below_since"] = hhmm
                st["below_snaps"] = 1
                st["max_depth"] = dist
            else:
                st["below_snaps"] += 1
                st["max_depth"] = min(st["max_depth"], dist)
            st["fired"] = False
        elif dist >= RECLAIM_DIST:
            slow_ok = (st["side"] == "below" and st["below_snaps"] >= MIN_BELOW_SNAPS
                       and st["max_depth"] <= -MIN_DEPTH)
            fast_ok = (st.get("prev_dist") is not None
                       and st["prev_dist"] < 0 and low_dist <= -3.0
                       and dist >= 1.0)
            chg_now = (q["price"] / q["prev"] - 1) * 100 if q["prev"] > 0 else 0.0
            if chg_now >= _limit_pct(code) * 0.98:
                # 已涨停的不出现（2026-12-08 用户定，同走强名单口径：
                # 板限×0.98 严格判定）；标记 fired 防止开板后补报
                st["fired"] = True
            elif ((slow_ok or fast_ok) and not st.get("fired")
                    and st["alerts"] < MAX_ALERTS_PER_DAY):
                chg = chg_now
                depth = st["max_depth"] if slow_ok else low_dist
                events.append({
                    "name": info["name"], "code": code, "tier": info["tier"],
                    "below_since": st["below_since"] or "快照间",
                    "back_at": hhmm,
                    "price": round(q["price"], 2), "chg_pct": round(chg, 2),
                    "vwap_dist_pct": round(dist, 2),
                    "max_depth_pct": round(depth, 2),
                })
                st["alerts"] += 1
                st["fired"] = True
            st["side"] = "above"
            st["below_snaps"] = 0
            st["max_depth"] = 0.0
        st["prev_dist"] = dist
    return events


def archived_snapshots(date):
    files = sorted(glob.glob(os.path.join(SNAP_DIR, f"intraday-{date}-*.json")))
    out = []
    for f in files:
        m = re.search(r"-(\d{2})(\d{2})\d{2}\.json$", f)
        out.append((f, f"{m.group(1)}:{m.group(2)}" if m else "??:??"))
    return out


def apply_amt_floor(pool, date):
    """昨日成交额硬门（2026-12-02 用户定）：昨额＜8000万元不进回收提示池
    （提及池＋强势池同适用）；数据走共享 helper（close 快照 amount_yi），
    取不到按不达标。就地剔除，返回被剔只数。"""
    sys.path.insert(0, os.path.join(WS, "quant-tools"))
    import market_data as _md
    am = _md.prev_amount_map(date)
    cut = [c for c in pool if (am.get(str(c).zfill(6)) or 0) < 0.8]
    for c in cut:
        del pool[c]
    return len(cut)


def replay(date):
    pool = load_pool(date)
    _c1 = apply_amt_floor(pool, date)
    if _c1:
        print(f"昨额硬门：提及池剔除 {_c1} 只（昨额<8000万）")
    print(f"名单池 {len(pool)} 只（正式 {sum(1 for v in pool.values() if v['tier']=='正式')}／"
          f"超预期 {sum(1 for v in pool.values() if v['tier']=='超预期')}／"
          f"观察 {sum(1 for v in pool.values() if v['tier']=='观察')}）")
    hot = load_hot_pool(date, set(pool))
    _c2 = apply_amt_floor(hot, date)
    if _c2:
        print(f"昨额硬门：强势池剔除 {_c2} 只（昨额<8000万）")
    print(f"热门强势池 {len(hot)} 只（与提及池不重合部分）")
    state = {}
    hot_state = {}
    total = {"已提及": 0, "强势热门": 0}
    for path, hhmm in archived_snapshots(date):
        if hhmm > "15:00":
            continue  # 收盘后快照不报（与实盘口径一致）
        rows = snap_rows(path)
        for label, evs in (("已提及", evaluate(state, pool, rows, hhmm)),
                           ("强势热门", evaluate(hot_state, hot, rows, hhmm))):
            for e in evs:
                total[label] += 1
                print(f"  [{label}] {e['back_at']} 站回｜{e['name']}（{e['tier']}）现价 {e['price']} "
                      f"涨幅 {e['chg_pct']:+.2f}% 黄线 {e['vwap_dist_pct']:+.2f}%｜"
                      f"{e['below_since']} 跌破、最深 {e['max_depth_pct']:.2f}%")
    print(f"共 {sum(total.values())} 次回收事件（已提及 {total['已提及']}／强势热门 {total['强势热门']}）")


AGG_START = "09:45"  # 此刻起（含）改 20 分钟窗汇总，之前逐拍直发（2026-12-08 用户定）
MERGE_START = "09:40"  # 此窗起与买点型选股合并一封（买点型选股+黄线回收选股）

def vwap_block(evs, w):
    """合并邮件里的黄线回收选股块（## 标题＋### 分池表，带站回时点）。"""
    groups = [(label, [e for e in evs if e["pool"] == label])
              for label in ("已提及", "强势热门")]
    groups = [(label, g) for label, g in groups if g]
    desc = "、".join(f"{label} {len(g)} 只" for label, g in groups)
    lines = [f"## 黄线回收选股 · {w}–{win_end(w)}（{len(evs)} 只）", "",
             f"本段汇总 {w}–{win_end(w)} 站回黄线 {len(evs)} 只（{desc}，脚本检测、直发）。", ""]
    for label, g in groups:
        lines += [f"### {label}（{len(g)} 只）", "",
                  "| 名称 | 题材概念 | 档位 | 涨幅（现价） | 黄线距 | 站回 | 跌破起 | 最深 |",
                  "|---|---|---|---|---|---|---|---|"]
        for e in sorted(g, key=lambda x: -x["chg_pct"]):
            lines.append(f"| {e['name']} | {concept_label(code=e.get('code'), name=e['name'])} | {e['tier']} | {e['chg_pct']:+.2f}%（{e['price']:.2f}） | "
                         f"{e['vwap_dist_pct']:+.2f}% | {e['back_at']} | {e['below_since']} | {e['max_depth_pct']:.2f}% |")
        lines.append("")
    return "\n".join(lines)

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

def send_window_summary(evs, date, w):
    """20 分钟窗汇总一封（2026-12-08 改定）：evs 为该窗全部事件（带 pool
    标签），封内仍按已提及／强势热门分段，表内带每只的站回时点。"""
    import subprocess
    import tempfile
    groups = [(label, [e for e in evs if e["pool"] == label])
              for label in ("已提及", "强势热门")]
    groups = [(label, g) for label, g in groups if g]
    desc = "、".join(f"{label} {len(g)} 只" for label, g in groups)
    lines = [f"# 黄线回收选股 · {date} {w}–{win_end(w)} 汇总", "",
             f"本封汇总 {w}–{win_end(w)} 站回黄线 {len(evs)} 只（{desc}，脚本检测、直发）。", ""]
    for label, g in groups:
        lines += [f"## {label}（{len(g)} 只）", "",
                  "| 名称 | 题材概念 | 档位 | 涨幅（现价） | 黄线距 | 站回 | 跌破起 | 最深 |",
                  "|---|---|---|---|---|---|---|---|"]
        for e in sorted(g, key=lambda x: -x["chg_pct"]):
            lines.append(f"| {e['name']} | {concept_label(code=e.get('code'), name=e['name'])} | {e['tier']} | {e['chg_pct']:+.2f}%（{e['price']:.2f}） | "
                         f"{e['vwap_dist_pct']:+.2f}% | {e['back_at']} | {e['below_since']} | {e['max_depth_pct']:.2f}% |")
        lines.append("")
    tmp = tempfile.mkdtemp(prefix="vwap-sum-")
    md_path = os.path.join(tmp, "alert.md")
    html_path = os.path.join(tmp, "alert.html")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    pdftools = os.path.join(WS, "pdf-tools")
    r = subprocess.run([os.path.join(pdftools, "venv/bin/python"),
                        os.path.join(pdftools, "md_to_html_email.py"), md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False
    r = subprocess.run([sys.executable, os.path.join(WS, "quant-tools", "send_raw.py"),
                        "--subject", f"黄线回收选股 · {date} {w}–{win_end(w)}（{len(evs)} 只）",
                        "--html", html_path, "--to", "you@example.com"],
                       capture_output=True, text=True, timeout=180)
    return r.returncode in (0, 3)


def send_alert(groups, date, snap_hhmm):
    """脚本直发邮件（2026-11-26 用户定：不经模型唤醒；两池放同一封、
    封内分段，groups＝[(「已提及」, events), (「强势热门」, events)]）。
    成功（含防重拦截）返回 True。"""
    import subprocess
    import tempfile
    total = sum(len(evs) for _label, evs in groups)
    desc = "、".join(f"{label} {len(evs)} 只" for label, evs in groups)
    lines = [f"# 黄线回收选股 · {date} {snap_hhmm}", "",
             f"快照 {snap_hhmm} 站回黄线 {total} 只（{desc}，脚本检测、直发）。", ""]
    for label, evs in groups:
        lines += [f"## {label}（{len(evs)} 只）", "",
                  "| 名称 | 题材概念 | 档位 | 涨幅（现价） | 黄线距 | 跌破起 | 最深 |",
                  "|---|---|---|---|---|---|---|"]
        for e in sorted(evs, key=lambda x: -x["chg_pct"]):
            lines.append(f"| {e['name']} | {concept_label(code=e.get('code'), name=e['name'])} | {e['tier']} | {e['chg_pct']:+.2f}%（{e['price']:.2f}） | "
                         f"{e['vwap_dist_pct']:+.2f}% | {e['below_since']} | {e['max_depth_pct']:.2f}% |")
        lines.append("")
    # 09:45 前逐拍直发同样附走强名单（2026-12-15 用户定「每次发」）
    import agg_mail as _am
    md_out, n_strong = _am.append_strong(date, snap_hhmm, "\n".join(lines))
    tmp = tempfile.mkdtemp(prefix="vwap-alert-")
    md_path = os.path.join(tmp, "alert.md")
    html_path = os.path.join(tmp, "alert.html")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_out)
    pdftools = os.path.join(WS, "pdf-tools")
    r = subprocess.run([os.path.join(pdftools, "venv/bin/python"),
                        os.path.join(pdftools, "md_to_html_email.py"), md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False
    subj = f"黄线回收选股 · {date} {snap_hhmm}（{total} 只"
    subj += f"／走强 {n_strong} 只）" if n_strong else "）"
    r = subprocess.run([sys.executable, os.path.join(WS, "quant-tools", "send_raw.py"),
                        "--subject", subj,
                        "--html", html_path, "--to", "you@example.com"],
                       capture_output=True, text=True, timeout=180)
    if r.returncode in (0, 3):  # 3=防重拦截，视为已发
        try:
            _am.deposit_strong_pool(date, snap_hhmm, "vwap", "黄线回收选股",
                                    "\n".join(lines))
        except Exception:
            pass
        return True
    return False


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--replay":
        replay(sys.argv[2])
        return
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    def silent(reason):
        print(json.dumps({"decision": "silent", "reason": reason}, ensure_ascii=False))
    sys.path.insert(0, os.path.join(WS, "quant-tools"))
    try:
        from trade_calendar import is_trade_day
        if not is_trade_day(now.date()):
            return silent("非交易日")
    except Exception:
        pass
    if not ("09:20" <= hhmm <= "15:10"):
        return silent("不在盘中时段")
    snaps = archived_snapshots(date)
    if snaps:
        path, snap_hhmm = snaps[-1]
        watermark = os.path.basename(path)
    else:
        latest = os.path.join(SNAP_DIR, "intraday-latest.json")
        if not os.path.exists(latest):
            return silent("无盘中快照")
        mt = datetime.fromtimestamp(os.path.getmtime(latest), ZoneInfo("Asia/Shanghai"))
        if mt.strftime("%Y-%m-%d") != date:
            return silent("无今日快照")
        path, snap_hhmm = latest, mt.strftime("%H:%M")
        watermark = f"latest-{int(os.path.getmtime(latest))}"
    state_all = {}
    if os.path.exists(STATE_PATH):
        try:
            state_all = json.load(open(STATE_PATH, encoding="utf-8"))
        except (OSError, ValueError):
            state_all = {}
    if state_all.get("date") != date:
        state_all = {"date": date, "watermark": None, "stocks": {}}
    if state_all.get("watermark") == watermark:
        return silent("快照未更新")
    if snap_hhmm > "15:00":
        return silent("收盘后快照不报")
    pool = load_pool(date)
    apply_amt_floor(pool, date)
    rows = snap_rows(path)
    ev_mention = evaluate(state_all["stocks"], pool, rows, snap_hhmm)
    hot = load_hot_pool(date, set(pool))
    apply_amt_floor(hot, date)
    hot_state = state_all.setdefault("hot", {})
    ev_hot = evaluate(hot_state, hot, rows, snap_hhmm)
    events = ev_mention + ev_hot
    state_all["watermark"] = watermark
    pending = state_all.setdefault("pending", [])
    notes, wake_events = [], []
    if snap_hhmm < AGG_START:
        # 09:45 前逐拍直发（两池同一封、封内分段，2026-11-26 定版）；
        # 直发失败才回退唤醒转述，提示不能丢
        if events:
            groups = [(label, evs) for label, evs in
                      (("已提及", ev_mention), ("强势热门", ev_hot)) if evs]
            sent = False
            if not DRY:
                try:
                    sent = send_alert(groups, date, snap_hhmm)
                except Exception:
                    sent = False
            if sent:
                desc = "、".join(f"{label} {len(evs)} 只" for label, evs in groups)
                notes.append(f"已邮件直发：{desc}")
            else:
                wake_events = list(events)
    else:
        # 09:45 起 20 分钟窗汇总：新事件先攒 pending，已结束窗口按窗
        # 一封 flush（10:00–11:00 不再静默，2026-11-27 12:30 定）
        if events:
            w = win_start(snap_hhmm)
            for e in ev_mention:
                pending.append({**e, "pool": "已提及", "win": w})
            for e in ev_hot:
                pending.append({**e, "pool": "强势热门", "win": w})
        flush_all = snap_hhmm >= "15:00"
        for w in sorted({p["win"] for p in pending}):
            if not flush_all and win_end(w) > snap_hhmm:
                continue
            evs = [p for p in pending if p["win"] == w]
            ok, deferred = True, False
            if not DRY and w >= MERGE_START:
                # 存块进 agg_mail 与买点型选股合并一封
                import agg_mail
                if agg_mail.is_sent(date, w):
                    ok = True
                elif agg_mail.deposit(date, w, "vwap",
                                      vwap_block(evs, w), len(evs)) == "late":
                    try:
                        ok = send_window_summary(evs, date, w)
                    except Exception:
                        ok = False
                else:
                    sw2, fw2 = agg_mail.try_flush(date, upto=snap_hhmm,
                                                  all_=flush_all)
                    if w in sw2 or agg_mail.is_sent(date, w):
                        ok = True
                    elif w in fw2:
                        ok = False
                    else:
                        deferred = True  # 宽限未到，留 pending 下拍再试
            elif not DRY:
                try:
                    ok = send_window_summary(evs, date, w)
                except Exception:
                    ok = False
            if deferred:
                continue
            if ok:
                pending = [p for p in pending if p["win"] != w]
                state_all["pending"] = pending
                notes.append(f"汇总直发 {w}–{win_end(w)}（{len(evs)} 只）")
            else:
                wake_events += evs
        if not DRY:
            # 兜底：替对方 flush 已到期窗（只有买点块的窗也照发）
            try:
                import agg_mail
                agg_mail.try_flush(date, upto=snap_hhmm)
            except Exception:
                pass
    if not DRY:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state_all, f, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    if wake_events:
        print(json.dumps({"decision": "wake", "date": date, "snapshot": snap_hhmm,
                          "pool_size": len(pool), "events": wake_events},
                         ensure_ascii=False))
    elif notes:
        print(json.dumps({"decision": "silent", "reason": "；".join(notes),
                          "snapshot": snap_hhmm}, ensure_ascii=False))
    else:
        print(json.dumps({"decision": "silent",
                          "reason": f"无新发送（待汇总 {len(pending)} 只）",
                          "snapshot": snap_hhmm, "pool_size": len(pool)},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
