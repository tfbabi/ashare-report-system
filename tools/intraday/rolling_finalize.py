#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中滚动一键收尾（rolling_finalize.py，2026-11-17 建，用户批准「砍执行体轮次」）。

执行体只写判断类 fills JSON，本脚本完成全部机械收尾：
  fills 校验 → 按名称从骨架字段表（rolling_skeleton 的 rolling-fields-*.json）取
  机械列组装成稿（字段表没有的票走 intraday_buckets.six_fields 同口径快照兜底）
  → 写单趟 md（~/workspace/discipline-line/盘中滚动-<日期>-<HHMM>.md）
  → 追加当日合集（盘中滚动-<日期>.md，分趟小节与现行格式逐字一致，
    mention_collect 靠它切节收录）
  → 全版/增量/午盘跑 preflight_check.py --type rolling（选股版零复核跳过）
  → md_to_html_email 转换（body 版式）→ gmail 发送（>110KB 走 .eml raw 通道）。

fills 字段（只许判断类，机械列不许出现）：
  通用：conclusion（一句话结论）
  staging 2026-11-26：走强名单由脚本机械生成（已提及池 x 本趟归档快照：
    涨幅扩大>=2点／创日内新高／预写触发价已到，三居一；触发已到标「触发已兑现」），
    表列固定 名称｜题材概念｜涨幅变化（现价）｜连涨天数｜走强点（题材概念
    2026-12-08 用户加，concept_map 前两个真概念；连涨天数 2026-11-26 用户加，
    与 table_fields 同口径、读本地主档）；fills.notes 即使带了也被忽略。
  staging 2026-11-26：watch_check 已废除（触发检查整表 2026-11-25 取消，残留清除）；
    fills.watch 不再渲染（观察段取消）；fills.notes 不再手写，走强名单机械生成。
  通用可选：meta["...", ...]（取数说明与自检计数；2026-11-26 用户点名取消
    「## 本趟说明」段——meta 只作内部校验入参、不再渲染进成稿）
  硬门槛（2026-11-18 晚用户定）：正式名单不得含本趟 prep 包「今日已提及
    （滚动口径）」段里的票——组装前对撞，命中即 exit 4 逐只列出报错，
    不静默剔除、不继续成稿；观察名单不对撞。走强的已提及票改走 notes。
  硬门槛（2026-11-19 用户定）：入选时点当日涨幅 >+10% 的票正式、观察
    均禁入——组装前逐只按字段表/快照解析出的涨幅（即成稿「涨幅（现价）」
    列将显示的值）校验，任一只 >+10.00% 即 exit 4 点名拦截、不组装、
    不发送。恰好 +10.00% 不拦（双创 +9%～+10% 仍可观察）。
  硬门槛（2026-11-19 用户改定）：跨线零重合——四线正式名单完全不
    重合，一只票只许进一条线的正式名单；同一只票挂 2 条及以上线
    （选股版线别并列或同名多行挂不同线；全版/增量版同一只票出现在
    2 条线的分线表里）即 exit 4 点名拦截、不组装、不发送。观察
    名单不查（同选票本就该降观察）。
  selection：formal[{name,line,theme,concept,reason}]、watch[{name,theme,reason}]
  full/midday：formal_by_line{线名:{lead?,picks[{name,theme,concept,trigger,reason}]}}、
    watch[{name,line,theme,concept,trigger,reason}]、breadth{earn,lose}（缺省骨架机械稿）、
    situation{定性,关键数字,钱往哪搬,情绪,下一观察点}、line_views{线名:文字}
  increment：base_time、changes（正文逐行原样）、formal_by_line（同上，### 分段）、
    watch（同上）、downgrades（正文逐行原样）

exit 码（照 ledger_finalize 约定）：0 成功；2 输入缺失（fills/prep/字段表）；
3 名单票字段解析不了（名称对不上字段表与快照，执行体核对名称后重跑或回退手工）；
4 fills 缺项、正式名单与今日已提及对撞、名单涨幅>+10%、正式名单跨线重合或成稿残留标记；5 preflight FAIL（不发送）；
6 转换/发送失败；7 发送防重拦截（同日同趟次已发送过，send_guard.py；
有意重发加 --force-resend）。
任一步失败都不发半成品；md 已落盘时在 JSON 里标 stage 供定位。

用法：python3 rolling_finalize.py --date 2026-11-17 --label 1400 --time 14:00 \
        --form selection --fills <fills.json> [--no-send] [--out-md X] [--combined Y]
"""
import argparse, base64, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rolling_skeleton as rs
try:
    import rolling_pool as _rp
except Exception:
    _rp = None
import send_guard

WS = os.path.expanduser("~/workspace")
PREP_DIR = os.path.join(WS, "market-data/rolling-prep")
YZ_DIR = os.path.join(WS, "discipline-line")
CONVERTER = os.path.join(WS, "pdf-tools/venv/bin/python")
CONVERTER_SCRIPT = os.path.join(WS, "pdf-tools/md_to_html_email.py")
PREFLIGHT = os.path.join(WS, "pdf-tools/preflight_check.py")
ACCOUNT = "811dc851190c455c8d3770411a262be4"
TO = "you@example.com"
FOOTER = "本名单为公开信息分析与观察清单，非买入指令。"
LINES = rs.LINES
FORMAL_H = ["名称", "题材", "开盘涨幅", "涨幅（现价）", "连涨天数",
            "黄均线", "量比", "股东", "市值"]  # 量比 2026-12-18 恢复替代图形形态；股东同日定：查本地股东池、单位万
SIT_KEYS = ["定性", "关键数字", "钱往哪搬", "情绪", "下一观察点"]


def die(code, **kw):
    print(json.dumps({"ok": False, "exit": code, **kw}, ensure_ascii=False))
    sys.exit(code)


# ---------- 字段解析 ----------
class FieldBook:
    def __init__(self, date, label, prep_path):
        self.date, self.label = date, label
        fields_path = os.path.join(os.environ.get("STAGING_PREP_DIR", PREP_DIR), f"rolling-fields-{date}-{label}.json")
        self.by_code, self.by_name = {}, {}
        if os.path.exists(fields_path):
            d = json.load(open(fields_path, encoding="utf-8"))
            self.by_code, self.by_name = d.get("by_code", {}), d.get("by_name", {})
        if not self.by_code:
            if not os.path.exists(prep_path):
                die(2, stage="fields", error=f"字段表与 prep 包都缺失：{prep_path}")
            parsed = rs.parse_prep(open(prep_path, encoding="utf-8").read())
            self.by_code = parsed["fields"]
            for code, r in self.by_code.items():
                self.by_name.setdefault(r["name"], code)
        self._snap_ctx = None

    def resolve(self, name):
        name = str(name).replace("**", "").strip()
        code = self.by_name.get(name)
        if code and code in self.by_code:
            return self.by_code[code]
        return self._fallback(name)

    def _fallback(self, name):
        """字段表没有（不在五桶前排）：快照＋主档同口径现算（intraday_buckets.six_fields）。"""
        try:
            if self._snap_ctx is None:
                import intraday_buckets as ib
                import table_fields as tf
                _sp = _rp.snapshot_for(self.date, self.label) if _rp else None
                snap = json.load(open(_sp or os.path.join(
                    WS, "market-data/snapshots/intraday-latest.json"), encoding="utf-8"))
                rows = snap.get("rows") if isinstance(snap, dict) else snap
                by_name, raw_by_name = {}, {}
                for raw in rows or []:
                    r = ib.norm_row(raw)
                    if r:
                        by_name.setdefault(r["name"], r)
                        raw_by_name.setdefault(r["name"], raw)
                yday, _ = tf.load_yday_amounts(self.date)
                self._snap_ctx = (by_name, raw_by_name, yday, ib.load_base_info(), ib)
            by_name, raw_by_name, yday, base, ib = self._snap_ctx
            row = by_name.get(name)
            if not row or row["price"] <= 0 or row["prev"] <= 0:
                return None
            sf = ib.six_fields(row, self.date, yday, base)
            # 量比须由 intraday_buckets 批量拉腾讯报价注入；回退现算无此
            # 数据源 → 未核（不许用旧「较昨日放量」口径兜底）。
            vol = sf["volchg"] if sf["volchg"].startswith("量比") else "未核"
            streak = sf["streak"]
            if streak.endswith("天"):
                streak = streak[:-1]
            raw = raw_by_name.get(name, {})
            price = str(raw.get("trade") or f"{row['price']:.2f}")
            return {"name": name, "code": row["code"], "price": price,
                    "pct": f"{(row['price'] / row['prev'] - 1) * 100:+.2f}%",
                    "open_pct": sf["openchg"], "vol": vol, "yellow": sf["vwap"],
                    "ma5": sf["form"], "streak": streak, "mktcap": sf["mktcap"]}
        except Exception:
            return None


# ---------- 表格组装 ----------
def mech(r, form):
    if form == "selection":
        streak = r["streak"] + "天" if r["streak"] != "未核" else "未核"
        pct = f"**{r['pct']}（{r['price']}）**"
    else:
        streak = r["streak"]
        pct = f"{r['pct']}（{r['price']}）"
    vol = str(r.get("vol") or "未核").replace("量比", "").strip() or "未核"
    try:
        from market_data import holder_label
        holder = holder_label(r.get("code"))
    except Exception:
        holder = "未核"
    return [r["open_pct"], pct, streak, r["yellow"], vol, holder, r["mktcap"]]


def table(headers, rows, form):
    if form == "selection":
        sep = "| " + " | ".join(["---"] * len(headers)) + " |"
    else:
        sep = "|" + "---|" * len(headers)
    out = ["| " + " | ".join(headers) + " |", sep]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return out


def formal_row(entry, r, form, tail_key):
    # 题材/概念 2026-12-18 用户定合并一列「题材/概念」（fills 仍分开填）
    try:
        from market_data import theme_label
        theme = theme_label(entry["theme"], entry["concept"])
    except Exception:
        theme = entry["theme"]
    return [f"**{entry['name']}**", theme,
            *mech(r, form), entry[tail_key], entry["reason"]]


def watch_row_full(entry, r, form):
    # 线列放概念之后（2026-11-24 用户定，不再放首列）
    try:
        from market_data import theme_label
        theme = theme_label(entry["theme"], entry["concept"])
    except Exception:
        theme = entry["theme"]
    return [f"**{entry['name']}**", theme, entry["line"],
            *mech(r, form), entry["trigger"], entry["reason"]]


# ---------- fills 校验 ----------
def need(entry, keys, where, problems):
    for k in keys:
        if not str(entry.get(k, "")).strip():
            problems.append(f"{where} 缺 {k}：{entry.get('name', '?')}")


def validate(fills, form):
    problems = []
    if not str(fills.get("conclusion", "")).strip():
        problems.append("缺 conclusion")
    if form == "selection":
        for i, e in enumerate(fills.get("formal") or []):
            need(e, ["name", "line", "theme", "concept", "reason"], f"formal[{i}]", problems)
            if e.get("line") not in LINES:
                problems.append(f"formal[{i}] 线别非法：{e.get('line')}")
    else:
        fbl = fills.get("formal_by_line") or {}
        for line, blk in fbl.items():
            if line not in LINES:
                problems.append(f"formal_by_line 线名非法：{line}")
                continue
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            for i, e in enumerate(picks or []):
                need(e, ["name", "theme", "concept", "trigger", "reason"],
                     f"{line}[{i}]", problems)
        if form in ("full", "midday"):
            sit = fills.get("situation") or {}
            for k in SIT_KEYS:
                if not str(sit.get(k, "")).strip():
                    problems.append(f"situation 缺 {k}")
            views = fills.get("line_views") or {}
            for line in LINES:
                if not str(views.get(line, "")).strip():
                    problems.append(f"line_views 缺 {line}")
        if form == "increment":
            if not str(fills.get("base_time", "")).strip():
                problems.append("increment 缺 base_time")
            if not str(fills.get("changes", "")).strip():
                problems.append("increment 缺 changes")
            if not str(fills.get("downgrades", "")).strip():
                problems.append("increment 缺 downgrades")
    # staging 2026-11-26: fills.watch ignored (observation section abolished);
    # fills.notes ignored (strong list is mechanical); fills.watch_check dropped
    # (trigger-check table abolished 2026-11-25, residue removed here).
    for i, t in enumerate(fills.get("meta") or []):
        if not isinstance(t, str) or not t.strip():
            problems.append(f"meta[{i}] 不是非空文字行")
    return problems


def _norm_name(n):
    return re.sub(r"\s+", "", str(n).replace("**", "")).strip()


def formal_names(fills, form):
    names = []
    if form == "selection":
        names += [e.get("name", "") for e in fills.get("formal") or []]
    else:
        for blk in (fills.get("formal_by_line") or {}).values():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            names += [e.get("name", "") for e in picks or []]
    return names


def check_mentioned_collision(fills, form, prep_path):
    """已提及不进正式名单的收尾拦截（2026-11-18 晚用户定）。

    已提及名单读本趟 prep 包「今日已提及（滚动口径）」段，解析与
    rolling_skeleton.parse_mentioned_names 共用；只对正式名单对撞，
    观察不对撞。命中即 die(4) 逐只列出，不静默剔除、不继续成稿。
    prep 缺失或段内无名单（首趟/汇总失败）时无名单可对，不拦截
    （prep 缺失另有 FieldBook 的 exit 2 兜底）。
    """
    if not os.path.exists(prep_path):
        return
    mentioned = rs.parse_mentioned_names(open(prep_path, encoding="utf-8").read())
    if not mentioned:
        return
    mset = {_norm_name(n) for n in mentioned}
    # 观察池升级例外（2026-11-18 共用正文「先清观察池」）：picks 标
    # upgrade:true 的票（观察理由预写触发条件在本趟快照兑现）不受
    # 已提及限制，须在理由里写明触发事实。
    upgraded = set()
    if form == "selection":
        for e in fills.get("formal") or []:
            if isinstance(e, dict) and e.get("upgrade"):
                upgraded.add(_norm_name(e.get("name", "")))
    else:
        for blk in (fills.get("formal_by_line") or {}).values():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            for e in picks or []:
                if isinstance(e, dict) and e.get("upgrade"):
                    upgraded.add(_norm_name(e.get("name", "")))
    hits = []
    for n in formal_names(fills, form):
        disp = str(n).replace("**", "").strip()
        if _norm_name(n) in upgraded:
            continue
        if _norm_name(n) in mset and disp not in hits:
            hits.append(disp)
    if hits:
        die(4, stage="mentioned", collisions=hits,
            error="正式名单含今日已提及的票（新规：已提及不进正式名单）："
                  + "、".join(hits)
                  + "；走强的改填 fills.notes 走强提示、无新变化的删掉，换新面孔后重跑")


def board_limit(code):
    """涨停判定阈值（板限×0.98 严格口径，与 surprise_finalize 同）。"""
    if code.startswith(("688", "689", "300", "301")):
        return 19.6
    if code.startswith(("920", "8", "4")):
        return 29.4
    return 9.8


ARCHIVE_DIR = os.path.join(WS, "market-data/qfq5y")
_streak_cache = {}


def streak_days(code, date, price):
    """连涨天数（与 table_fields 同口径：历史收盘剔除当日＋现价，尾部连续收涨计数）。
    读本地前复权主档；缺档/数据不足返回 None（显示未核）。"""
    key = (code, date)
    if key not in _streak_cache:
        try:
            h = json.load(open(os.path.join(ARCHIVE_DIR, f"{code}.json"),
                               encoding="utf-8"))
            h = h if isinstance(h, list) else h.get("data", h)
            _streak_cache[key] = [float(r["close"]) for r in h
                                  if r.get("date") != date]
        except Exception:
            _streak_cache[key] = None
    closes = _streak_cache[key]
    if not closes or len(closes) < 2 or price <= 0:
        return None
    seq = closes + [price]
    streak = 0
    for i in range(len(seq) - 1, 0, -1):
        if seq[i] > seq[i - 1]:
            streak += 1
        else:
            break
    return streak


def _concept_label(code):
    """题材概念一列（2026-12-08 用户定）：共用 market_data.concept_label
    （concept_map 前两个真概念、剔风格/指数/资金类标签，无概念回退行业）。"""
    try:
        import market_data
        return market_data.concept_label(code=code)
    except Exception:
        return "—"


def build_strong_rows(date, label):
    """Mechanical strong list (staging 2026-11-26): mentioned pool (combined file,
    trips strictly before this label; static JSON preferred when present) x this
    trip's archived snapshot. In when any of: pct widened >=2pts vs mention pct /
    price >= prior intraday high of the day / written trigger price reached.
    Names already at limit-up (pct >= board_limit) are excluded (2026-11-26
    用户定：走强名单涨停的不要再提示).
    Returns rows [name, move_str, point_str]; empty when pool/snapshot missing."""
    if _rp is None: return []
    pool = None
    sp_static = os.path.join(os.environ.get("STAGING_PREP_DIR", PREP_DIR),
                             f"rolling-static-{date}-{label}.json")
    if os.path.exists(sp_static):
        try: pool = json.load(open(sp_static, encoding="utf-8")).get("pool")
        except Exception: pool = None
    if not pool:
        try: pool = _rp.parse_pool(date, before_label=label)
        except Exception: return []
    snap_path = _rp.snapshot_for(date, label)
    if not snap_path: return []
    cur = _rp.load_snapshot(snap_path)
    highs = _rp.prior_highs(date, snap_path)
    rows = []
    for name, e in pool.items():
        code = e.get("code") or ""
        row = cur.get(code)
        if not row: continue
        if row["pct"] >= board_limit(code): continue  # 涨停不提示（2026-11-26 用户定）
        # 2026-12-15 用户定：走强至少要在黄线（分时均价）之上
        if not row.get("vwap") or row["price"] < row["vwap"]: continue
        pts = []
        if e.get("trigger_price") and row["price"] >= e["trigger_price"]:
            pts.append("触发已兑现")
        if e.get("mention_pct") is not None and row["pct"] - e["mention_pct"] >= 2.0:
            pts.append(f"较提及涨幅扩大{row['pct'] - e['mention_pct']:+.2f}点")
        ph = highs.get(code)
        if ph and row["price"] >= ph: pts.append("创日内新高")
        if not pts: continue
        mp = e.get("mention_pct")
        move = (f"{mp:+.2f}%→{row['pct']:+.2f}%（{row['price']:.2f}）" if mp is not None
                else f"{row['pct']:+.2f}%（{row['price']:.2f}）")
        st = streak_days(code, date, row["price"])
        rows.append([f"**{name}**", _concept_label(code), move,
                     f"{st}天" if st is not None else "未核",
                     "；".join(pts)])
    return rows


def notes_block(fills, date=None, label=None):
    """Mechanical strong list -> table; fills.notes is ignored by design."""
    rows = build_strong_rows(date, label) if date and label else []
    if not rows: return []
    return (["## 走强名单", ""]
            + table(["名称", "题材概念", "涨幅变化（现价）", "连涨天数", "走强点"], rows, "selection")
            + [""])


def multi_block(fills, date=None, label=None):
    """多线正式名单重点提示（2026-12-15 用户定，放进滚动报告）：
    11:00 前各趟，11:00 前被 ≥2 条线正式名单提及的个股单列一段
    （含本趟正式名单）。无多线票不出现。"""
    if not date or not label:
        return []
    m = re.match(r"(\d{1,2}):(\d{2})$", str(label))
    if not m:
        return []
    hhmm = f"{int(m.group(1)):02d}{m.group(2)}"
    if hhmm >= "1100":
        return []
    try:
        import multi_line_highlight as _ml
        by = _ml.collect(date, cutoff=hhmm, multi_only=False)
    except Exception:
        return []
    # 并入本趟正式名单
    formal = fills.get("formal") or []
    if formal:
        for e in formal:
            if e.get("line"):
                by.setdefault(e["name"], {}).setdefault(
                    e["line"], (f"滚动{label}", None))
    else:
        for line, blk in (fills.get("formal_by_line") or {}).items():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            for e in picks or []:
                by.setdefault(e["name"], {}).setdefault(
                    line, (f"滚动{label}", None))
    multi = {k: v for k, v in by.items() if len(v) >= 2}
    if not multi or _rp is None:
        return []
    snap_path = _rp.snapshot_for(date, label)
    cur = _rp.load_snapshot(snap_path) if snap_path else {}
    rows = []
    for name, lines in sorted(multi.items(), key=lambda kv: -len(kv[1])):
        src = "、".join(f"{ln}（{s}）" for ln, (s, _p) in lines.items())
        c = next((v for v in cur.values()
                  if v.get("name") in (name, name + "-U", name + "-W")), None)
        move = (f"{c['pct']:+.2f}%（{c['price']:.2f}）" if c else "未核")
        code = next((k for k, v in cur.items()
                     if v.get("name") in (name, name + "-U", name + "-W")), "")
        rows.append([f"**{name}**", _concept_label(code) if code else "—",
                     move, f"{len(lines)}线", src])
    return (["## 多线正式名单重点提示", "",
             "11:00 前被 ≥2 条线正式名单提及的个股。", ""]
            + table(["名称", "题材概念", "涨幅（现价）", "线数", "提及线别"],
                    rows, "selection")
            + [""])


def watch_check_block(fills):
    """Abolished 2026-11-25 (whole table removed); kept as no-op shim so old
    fills carrying watch_check assemble without the table. Trigger hits now
    surface only via the mechanical strong list."""
    return []


def meta_block(fills):
    """「## 本趟说明」段已取消（2026-11-26 用户点名）：meta 不再渲染进成稿，
    内部校验（格式校验/硬门槛/退出码）照旧全跑。此函数恒返回空。"""
    return []


def collect_names(fills, form):
    names = []
    if form == "selection":
        names += [e["name"] for e in fills.get("formal") or []]
    else:
        for blk in (fills.get("formal_by_line") or {}).values():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            names += [e["name"] for e in picks or []]
    return names


_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")


def check_gain_cap(fills, form, book):
    """涨幅 >+10% 禁入硬拦（2026-11-19 用户定，全板块统一）。

    正式与观察名单逐只校验：涨幅取字段表/快照解析值（即成稿「涨幅
    （现价）」列将显示的那个数），任一只 >+10.00% 即 die(4) 点名
    （名单类＋名称＋涨幅），不组装、不发送。恰好 +10.00% 不拦
    （双创 +9%～+10% 仍可观察）；负涨幅（跌幅异动通道）不受影响；
    涨幅解析不出的不在此处拦（解析不了另有 exit 3 兜底）。
    """
    bad = []

    def probe(kind, e):
        r = book.resolve(e.get("name", ""))
        if not r:
            return
        m = _PCT_RE.search(str(r.get("pct", "")))
        if not m:
            return
        if float(m.group(1)) > 10.00:
            disp = str(e.get("name", "")).replace("**", "").strip()
            bad.append(f"{kind}：{disp}（{r['pct']}）")

    if form == "selection":
        for e in fills.get("formal") or []:
            probe("正式", e)
    else:
        for line, blk in (fills.get("formal_by_line") or {}).items():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            for e in picks or []:
                probe(f"正式（{line}）", e)
    if bad:
        die(4, stage="gain-cap", violations=bad,
            error="名单含入选时点涨幅 >+10% 的票（2026-11-19 新规："
                  ">+10% 正式、观察均禁入）："
                  + "；".join(bad) + "；剔除后重跑")


def check_final_collision(fills, form, date, label):
    """Final dedup gate (staging 2026-11-26): re-read combined file + landed trip
    files at finalize time; a formal name already mentioned in an earlier trip
    (strong list excluded by construction) aborts with exit 3. Trips at/after
    this label and this trip's own file are excluded. upgrade:true exempt
    (watch-pool trigger promotion, precheck-verified)."""
    if _rp is None: return
    pool = _rp.parse_pool(date, before_label=label)
    if not pool: return
    pset = {_norm_name(n) for n in pool}
    upgraded = set()
    srcs = (fills.get("formal") or []) if form == "selection" else [
        e for blk in (fills.get("formal_by_line") or {}).values()
        for e in ((blk.get("picks", []) if isinstance(blk, dict) else blk) or [])]
    for e in srcs:
        if isinstance(e, dict) and e.get("upgrade"):
            upgraded.add(_norm_name(e.get("name", "")))
    hits = []
    for n in formal_names(fills, form):
        disp = str(n).replace("**", "").strip()
        if _norm_name(n) in pset and _norm_name(n) not in upgraded and disp not in hits:
            hits.append(disp)
    if hits:
        die(3, stage="final-collision", collisions=hits,
            error="收尾排重拦截：正式名单含当日已提及票（合集现读复核）："
                  + "、".join(hits) + "；剔除后重跑（走强票只进机械走强名单）")


def check_zero_overlap(fills, form):
    """跨线零重合硬拦（2026-11-19 用户改定，取代重合闸「最多进 2 条线」）。

    四线正式名单完全不重合：一只票只许进一条线的正式名单（主归属＝
    先提的那条线），其他线同选只能降观察。校验对象＝成稿正式表将
    呈现的线别归属：
    - selection：formal 每条的 line 字段即合并表线别列——单条线别
      含 2 条及以上线、或同一只票以不同线别出现多次，均违规；
    - full/midday/increment：同一只票出现在 formal_by_line 的 2 条
      及以上线下，违规。
    命中即 die(4) 点名（名称＋涉及线），不组装、不发送。观察名单
    不查（同选票降观察是正解，观察同名去重按正文口径）。
    """
    owner = {}
    bad = []

    def claim(name, line_text):
        disp = str(name).replace("**", "").strip()
        # 2026-11-25 修：线别按分隔符切词后精确匹配——「趋势」是「趋势线A」的子串，旧子串匹配会把单线误判为并列
        _t = str(line_text)
        for _sep in ("＋", "+", "/", "、", "，", ",", " "):
            _t = _t.replace(_sep, "\n")
        _parts = [p.strip() for p in _t.split("\n") if p.strip()]
        ls = [ln for ln in LINES if ln in _parts]
        if len(ls) >= 2:
            bad.append(f"正式：{disp} 线别并列 {'＋'.join(ls)}")
        slot = owner.setdefault(_norm_name(name), (disp, set()))
        slot[1].update(ls)

    if form == "selection":
        for e in fills.get("formal") or []:
            claim(e.get("name", ""), e.get("line", ""))
    else:
        for line, blk in (fills.get("formal_by_line") or {}).items():
            picks = blk.get("picks", []) if isinstance(blk, dict) else blk
            for e in picks or []:
                claim(e.get("name", ""), line)
    for _key, (disp, ls) in owner.items():
        if len(ls) >= 2:
            ordered = [ln for ln in LINES if ln in ls]
            bad.append(f"正式：{disp} 同时进 {'、'.join(ordered)} 的正式名单")
    if bad:
        die(4, stage="zero-overlap", violations=bad,
            error="正式名单跨线重合（2026-11-19 新规：四线正式名单零重合，"
                  "一只票只许进一条线）："
                  + "；".join(bad)
                  + "；保留主归属线（先提的一线），其余线同选降观察后重跑")


# ---------- 成稿 ----------
def title_of(form, time_s, date):
    suffix = {"selection": "选股版", "full": "全版", "increment": "全版",
              "midday": "午盘复盘"}[form]
    return f"盘中滚动 · {time_s} 趟（{suffix}）· {date}"


def per_line_sections(fills, book, form, heading):
    out = []
    fbl = fills.get("formal_by_line") or {}
    for line in LINES:
        blk = fbl.get(line) or {}
        picks = blk.get("picks", []) if isinstance(blk, dict) else blk
        lead = blk.get("lead", "") if isinstance(blk, dict) else ""
        out.append(f"{heading} {line}")
        out.append("")
        if lead:
            out.append(str(lead).strip())
            out.append("")
        if not picks:
            out.append("无")
            out.append("")
            continue
        rows = [formal_row(e, book.resolve(e["name"]), form, "trigger") for e in picks]
        out += table(FORMAL_H + ["触发", "一句理由"], rows, form)
        out.append("")
    return out


def label_of(book):
    return getattr(book, "label", None)


def snap_stamp(date, label):
    """本趟快照时点（机械，2026-11-26 用户定「提示用的是哪个时间的快照」）：
    趟次归档快照文件名 → HH:MM:SS；缺失时回退共享缓存 fetched_at。"""
    try:
        p = _rp.snapshot_for(date, label) if _rp else None
        if p:
            m = re.search(r"-(\d{2})(\d{2})(\d{2})\.json$", os.path.basename(p))
            if m:
                return f"{m.group(1)}:{m.group(2)}:{m.group(3)}"
        with open(os.path.join(WS, "market-data/snapshots/intraday-latest.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(float(d["fetched_at"]),
                                      ZoneInfo("Asia/Shanghai")).strftime("%H:%M:%S")
    except Exception:
        return ""


def assemble(fills, book, form, time_s, date, prep_path):
    L = [f"# {title_of(form, time_s, date)}", "",
         f"**一句话结论：{str(fills['conclusion']).strip()}**", ""]
    stamp = snap_stamp(date, label_of(book))
    if stamp:
        L.insert(2, f"> 本趟快照：{stamp} 落盘")
        L.insert(3, "")
    if form == "selection":
        formal = list(fills.get("formal") or [])
        formal.sort(key=lambda e: LINES.index(e["line"]))  # 稳定排序：线序分组
        L.append("## 正式名单")
        L.append("")
        if formal:
            rows = [formal_row(e, book.resolve(e["name"]), form, "line") for e in formal]
            L += table(FORMAL_H + ["线别", "一句理由"], rows, form)
        else:
            L.append("无")
        L.append("")
        L += notes_block(fills, date, label_of(book))
        L += multi_block(fills, date, label_of(book))
    elif form in ("full", "midday"):
        L += per_line_sections(fills, book, form, "##")
        L += notes_block(fills, date, label_of(book))
        L += multi_block(fills, date, label_of(book))
        breadth = dict(fills.get("breadth") or {})
        if not breadth.get("earn") or not breadth.get("lose"):
            parsed = rs.parse_prep(open(prep_path, encoding="utf-8").read())
            earn_d, lose_d = rs.breadth_draft(parsed)
            breadth.setdefault("earn", earn_d)
            breadth.setdefault("lose", lose_d)
        L.append("## 盘面广度")
        L.append("")
        L.append(f"**赚钱效应在哪：** {str(breadth['earn']).strip()}")
        L.append("")
        L.append(f"**亏钱效应在哪：** {str(breadth['lose']).strip()}")
        L.append("")
        L.append("## 当时情况")
        L.append("")
        sit = fills["situation"]
        for k in SIT_KEYS:
            L.append(f"**{k}：** {str(sit[k]).strip()}")
            L.append("")
        L.append("## 各线看法")
        L.append("")
        views = fills["line_views"]
        for line in LINES:
            L.append(f"**{line}：** {str(views[line]).strip()}")
            L.append("")
    elif form == "increment":
        L.append(f"## 变化定性（相对 {str(fills['base_time']).strip()} 趟）")
        L.append("")
        L.append(str(fills["changes"]).strip())
        L.append("")
        L.append("## 增量名单")
        L.append("")
        L += per_line_sections(fills, book, form, "###")
        L += notes_block(fills, date, label_of(book))
        L += multi_block(fills, date, label_of(book))
        L.append("## 降级提示")
        L.append("")
        L.append(str(fills["downgrades"]).strip())
        L.append("")
    L += watch_check_block(fills)
    L += meta_block(fills)
    L.append(FOOTER)
    return "\n".join(L) + "\n"


def append_combined(path, trip_text):
    # 与现行合集逐字一致：每趟小节＝单趟稿正文＋一个空行（含最后一趟，文件以空行收尾）
    if os.path.exists(path):
        data = open(path, encoding="utf-8").read()
        if data:
            if not data.endswith("\n"):
                data += "\n"
            if not data.endswith("\n\n"):
                data += "\n"
            data += trip_text + "\n"
        else:
            data = trip_text + "\n"
    else:
        data = trip_text + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)


def main():
    ap = argparse.ArgumentParser(description="盘中滚动一键收尾")
    ap.add_argument("--date", required=True)
    ap.add_argument("--label", required=True, help="HHMM，如 1400")
    ap.add_argument("--time", required=True, help="档位时间显示，如 14:00 / 9:32")
    ap.add_argument("--form", required=True,
                    choices=("selection", "full", "increment", "midday"))
    ap.add_argument("--fills", required=True)
    ap.add_argument("--prep", default=None)
    ap.add_argument("--no-send", action="store_true", help="只组装落盘（不追加合集、不发送）")
    ap.add_argument("--force-resend", action="store_true",
                    help="跳过发送防重（有意重发/更正补发时用）")
    ap.add_argument("--append", action="store_true", help="配合 --no-send 测试合集追加")
    ap.add_argument("--out-md", default=None)
    ap.add_argument("--combined", default=None)
    args = ap.parse_args()
    date, label, form = args.date, args.label, args.form
    prep_path = args.prep or os.path.join(PREP_DIR, f"rolling-prep-{date}-{label}.md")

    if not os.path.exists(args.fills):
        die(2, stage="fills", error=f"fills 不存在：{args.fills}")
    try:
        fills = json.load(open(args.fills, encoding="utf-8"))
    except Exception as e:
        die(2, stage="fills", error=f"fills 解析失败：{e}")

    problems = validate(fills, form)
    if problems:
        die(4, stage="validate", problems=problems)

    check_mentioned_collision(fills, form, prep_path)

    check_final_collision(fills, form, date, label)

    check_zero_overlap(fills, form)

    book = FieldBook(date, label, prep_path)
    unresolved = [n for n in collect_names(fills, form) if book.resolve(n) is None]
    if unresolved:
        die(3, stage="resolve", unresolved=unresolved,
            error="以上名称在字段表与快照都解析不了，核对名称后重跑或回退手工")

    check_gain_cap(fills, form, book)

    # 草稿照抄标记（2026-11-27 预填加深）：正式理由整段含草稿买点串或事实串
    # 原文 → 判定未改写，标记出来供抽查（不拦截发送）。
    # 2026-11-30 判定瘦身：rolling_merge 由裁决拼装的 fills（merged_from_verdict）
    # 理由本就由脚本按草稿 parts 拼成，照抄标记无意义，跳过。
    draft_copied = []
    try:
        _dp = os.path.join(os.path.dirname(prep_path),
                           f"rolling-drafts-{date}-{label}.json")
        _drafts = (json.load(open(_dp, encoding="utf-8"))
                   if os.path.exists(_dp) else {})
    except Exception:
        _drafts = {}
    if _drafts and not fills.get("merged_from_verdict"):
        _entries = list(fills.get("formal") or [])
        for _blk in (fills.get("formal_by_line") or {}).values():
            _entries += _blk.get("picks") or []
        for _e in _entries:
            _d = _drafts.get(_e.get("name", ""))
            _rsn = str(_e.get("reason", ""))
            if _d and ((_d.get("buy") and _d["buy"] in _rsn)
                       or (_d.get("facts") and _d["facts"] in _rsn)):
                draft_copied.append(_e.get("name"))

    md = assemble(fills, book, form, args.time, date, prep_path)
    if "【" in md:
        die(4, stage="assemble", error="成稿残留【】标记")

    out_md = args.out_md or os.path.join(YZ_DIR, f"盘中滚动-{date}-{label}.md")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(md)
    combined = args.combined or os.path.join(YZ_DIR, f"盘中滚动-{date}.md")

    if form != "selection":  # 选股版零复核（共用正文定版），其余形态过 preflight
        pf = subprocess.run([CONVERTER, PREFLIGHT, out_md, "--type", "rolling"],
                            capture_output=True, text=True)
        if pf.returncode != 0:  # preflight 退出码：0 无 FAIL，1 有 FAIL，2 用法错误
            die(5, stage="preflight", md=out_md,
                detail=(pf.stdout + pf.stderr)[-1500:])

    appended = False
    if not args.no_send or args.append:
        append_combined(combined, md)
        appended = True
    if args.no_send:
        print(json.dumps({"ok": True, "stage": "assembled", "md": out_md,
                          "combined_appended": appended,
                          "draft_copied": draft_copied,
                          "preflight": "skip-selection" if form == "selection" else "pass"},
                         ensure_ascii=False))
        return 0

    tmp_html = out_md + ".html"
    cp = subprocess.run([CONVERTER, CONVERTER_SCRIPT, out_md, tmp_html],
                        capture_output=True, text=True)
    if cp.returncode != 0 or not os.path.exists(tmp_html):
        die(6, stage="convert", md=out_md, combined_appended=appended,
            detail=(cp.stdout + cp.stderr)[-1200:])
    html = open(tmp_html, encoding="utf-8").read()
    subject = title_of(form, args.time, date)
    if not args.force_resend:
        prior = send_guard.find_today(subject, TO)
        if prior:
            die(7, stage="send-guard", md=out_md, combined_appended=appended,
                error="发送防重拦截：今日已发送过同趟次报告",
                detail=f"原发送 {prior.get('sent_at')} id={prior.get('message_id')}；"
                       f"确属有意重发时加 --force-resend")
    if len(html.encode("utf-8")) <= 110 * 1024:
        sp = subprocess.run(["hatch_gws_cli", "gmail", "+send", "--account", ACCOUNT,
                             "--to", TO, "--subject", subject, "--body", html, "--html"],
                            capture_output=True, text=True)
        send_out = sp.stdout + sp.stderr
        ok = sp.returncode == 0
    else:
        raw = (f"From: me\nTo: {TO}\n"
               f"Subject: =?UTF-8?B?{base64.b64encode(subject.encode()).decode()}?=\n"
               f"MIME-Version: 1.0\nContent-Type: text/html; charset=UTF-8\n\n" + html)
        eml = out_md + ".eml"
        with open(eml, "w", encoding="utf-8") as f:
            f.write(raw)
        sp = subprocess.run(["hatch_gws_cli", "gmail", "users", "messages", "send",
                             "--account", ACCOUNT, "--params", '{"userId":"me"}',
                             "--upload", eml], capture_output=True, text=True)
        send_out = sp.stdout + sp.stderr
        ok = sp.returncode == 0
    if not ok:
        die(6, stage="send", md=out_md, combined_appended=appended,
            detail=send_out[-1200:])
    send_guard.record_send(subject, TO,
                           send_guard.extract_message_id(sp.stdout),
                           via="rolling_finalize.py", forced=args.force_resend)
    print(json.dumps({"ok": True, "stage": "sent", "md": out_md,
                      "combined_appended": appended, "subject": subject,
                      "draft_copied": draft_copied,
                      "send_tail": send_out[-300:]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
