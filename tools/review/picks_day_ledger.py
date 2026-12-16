#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
名单结构化落盘＋日内提及台账（资产1）

用途：各趟选股任务交付时把名单登记进当日台账
     ~/workspace/market-data/picks_day/<YYYY-MM-DD>.json
     后续任务用 mentioned/check 子命令以极小上下文查"今天已提及哪些票"，
     不再回读前面各趟全文报告。

条目字段：code, name, line, tier, time, price, pct, source
去重规则：同日同代码同线别只留一条，保留最早时点（time 为 "HH:MM"；
         无时点的条目视为最晚，新条目带时点时补进时点/空字段）。

子命令：
  add         --date D --line L --source S --file picks.json [--time HH:MM] [--tier T]
              picks.json：list[{code,name?,tier?,time?,price?,pct?}]
              或 {"picks":[...]} / {"entries":[...]}；
              price 兼容 ref_price，pct 兼容 day_chg。
  add-from-md --date D --line L --source S --file report.md [--time HH:MM] [--tier T]
              从报告 markdown 表格解析「名称｜代码」成对登记；
              章节标题含 柚子/专家/趋势/ruobing核心 时自动切换线别，
              表格自带「线」列时以该列为准；名称缺失用 base_info 补，
              只有名称无代码时用 base_info 名称反查兜底。
  mentioned   --date D [--line L]
              一行一只紧凑输出：代码 名称 线别 层级 时点，并报告字节数。
  check       --date D --codes 000021,600519
              逐只返回是否已提及（含线别/层级/时点/来源）。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from safe_store import asset_lock, atomic_write_json

BASE_DIR = os.path.expanduser("~/workspace/market-data")
DAY_DIR = os.path.join(BASE_DIR, "picks_day")
BASE_INFO = os.path.join(BASE_DIR, "base_info.json")

LINE_KEYWORDS = ["ruobing核心", "柚子", "专家", "趋势", "核心"]
CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


# ---------------- base_info ----------------

_base_cache = None


def load_base():
    global _base_cache
    if _base_cache is None:
        try:
            with open(BASE_INFO, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            raw = {}
        name2code = {}
        for code, info in raw.items():
            nm = (info.get("name") or "").replace(" ", "").replace("　", "")
            if nm:
                name2code[nm] = code
        _base_cache = (raw, name2code)
    return _base_cache


def base_name(code):
    raw, _ = load_base()
    info = raw.get(code) or {}
    return (info.get("name") or "").replace(" ", "").replace("　", "")


# ---------------- day file io ----------------

def day_path(date):
    return os.path.join(DAY_DIR, f"{date}.json")


def load_day(date):
    p = day_path(date)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("entries", [])
    return []


def save_day(date, entries):
    os.makedirs(DAY_DIR, exist_ok=True)
    entries = sorted(
        entries,
        key=lambda e: (e.get("time") or "99:99", e.get("line") or "", e.get("code") or ""),
    )
    payload = {"date": date, "count": len(entries), "entries": entries}
    p = day_path(date)
    # 运维甲：资产锁串行化同日台账写，原子写防半成品（safe_store）
    with asset_lock("picks_day"):
        atomic_write_json(p, payload, ensure_ascii=False, indent=1)
    return p


def norm_entry(e, line, source, default_time="", default_tier=""):
    code = str(e.get("code") or "").strip()
    m = CODE_RE.search(code)
    if not m:
        return None
    code = m.group(1)
    name = (e.get("name") or "").strip() or base_name(code)
    price = e.get("price", e.get("ref_price"))
    pct = e.get("pct", e.get("day_chg"))
    try:
        price = float(price) if price not in (None, "") else None
    except (TypeError, ValueError):
        price = None
    try:
        pct = float(pct) if pct not in (None, "") else None
    except (TypeError, ValueError):
        pct = None
    return {
        "code": code,
        "name": name,
        "line": e.get("line") or line,
        "tier": e.get("tier") or default_tier or "",
        "time": (e.get("time") or default_time or ""),
        "price": price,
        "pct": pct,
        "source": e.get("source") or source,
    }


def merge_entries(existing, new_entries):
    """同日同代码同线别去重，保留最早时点。返回 (merged, added, skipped)。"""
    by_key = {(e["code"], e["line"]): e for e in existing}
    added = skipped = 0
    for ne in new_entries:
        key = (ne["code"], ne["line"])
        old = by_key.get(key)
        if old is None:
            by_key[key] = ne
            added += 1
            continue
        skipped += 1
        ot, nt = old.get("time") or "", ne.get("time") or ""
        if nt and (not ot or nt < ot):
            # 新条目时点更早：以新条目为准（保留最早时点）
            by_key[key] = ne
        elif nt and ot == nt:
            pass
        elif nt and not ot:
            by_key[key] = ne
        # 其余情况保留旧条目；仅补空字段
        cur = by_key[key]
        for f in ("name", "tier", "price", "pct"):
            if cur.get(f) in (None, "") and ne.get(f) not in (None, ""):
                cur[f] = ne[f]
    return list(by_key.values()), added, skipped


# ---------------- add ----------------

def cmd_add(args):
    with open(args.file, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        rows = data.get("picks") or data.get("entries") or data.get("list") or []
    else:
        rows = data
    new = []
    for r in rows:
        e = norm_entry(r, args.line, args.source, args.time or "", args.tier or "")
        if e:
            new.append(e)
    existing = load_day(args.date)
    merged, added, skipped = merge_entries(existing, new)
    p = save_day(args.date, merged)
    print(f"add: 新增 {added} 条，跳过(重复) {skipped} 条，当日累计 {len(merged)} 条 -> {p}")
    return 0


# ---------------- add-from-md ----------------

def clean_cell(c):
    c = c.strip()
    c = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", c)          # [名称](url)
    c = re.sub(r"<a[^>]*>(.*?)</a>", r"\1", c, flags=re.S)  # <a>名称</a>
    c = re.sub(r"<[^>]+>", "", c)
    c = c.replace("**", "").replace("`", "")
    return c.strip()


def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [clean_cell(c) for c in s.split("|")]


def is_sep_row(cells):
    return all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c != "") and cells


def parse_pct(s):
    if not s:
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", s)
    return float(m.group(1)) if m else None


def parse_price(s):
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", s.replace(",", ""))
    return float(m.group(1)) if m else None


def detect_line(text, fallback):
    for kw in LINE_KEYWORDS:
        if kw in text:
            return "ruobing核心" if kw in ("核心", "ruobing核心") else kw
    return fallback


def parse_md(path, default_line):
    _, name2code = load_base()
    entries = []
    cur_line = default_line
    cur_tier = ""
    colmap = None
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    for raw in lines:
        s = raw.strip()
        if s.startswith("#"):
            cur_line = detect_line(s, cur_line)
            if "观察" in s:
                cur_tier = "观察"
            elif "选股" in s or "正式" in s:
                cur_tier = "正式"
            colmap = None
            continue
        if not s.startswith("|"):
            if s == "":
                colmap = None
            continue
        cells = split_row(s)
        if is_sep_row(cells):
            continue
        # 表头行：含「代码」
        joined = "|".join(cells)
        if "代码" in joined and ("名称" in joined or "线" in joined):
            colmap = {}
            for i, c in enumerate(cells):
                if c == "代码":
                    colmap["code"] = i
                elif "名称" in c:
                    colmap["name"] = i
                elif c == "线" or c == "线别":
                    colmap["line"] = i
                elif ("现价" in c or "竞价价" in c or c == "价格") and "price" not in colmap:
                    colmap["price"] = i
                    if "涨幅" in c:  # 现价（涨幅）合并列
                        colmap["pct_in_price"] = True
                elif c in ("涨幅", "竞价涨幅") or (c.endswith("涨幅") and "pct" not in colmap):
                    colmap["pct"] = i
            continue
        # 数据行
        code = name = None
        price = pct = None
        row_line = cur_line
        if colmap and "code" in colmap and colmap["code"] < len(cells):
            m = CODE_RE.search(cells[colmap["code"]])
            if m:
                code = m.group(1)
            if "name" in colmap and colmap["name"] < len(cells):
                name = cells[colmap["name"]]
            if "line" in colmap and colmap["line"] < len(cells) and cells[colmap["line"]]:
                row_line = detect_line(cells[colmap["line"]], row_line)
            if "price" in colmap and colmap["price"] < len(cells):
                price = parse_price(cells[colmap["price"]])
                if colmap.get("pct_in_price"):
                    pct = parse_pct(cells[colmap["price"]])
            if "pct" in colmap and colmap["pct"] < len(cells):
                pct = parse_pct(cells[colmap["pct"]])
        if not code:
            # 兜底：任意格是 6 位代码，名称取其前一格
            for i, c in enumerate(cells):
                m = CODE_RE.fullmatch(c.replace(" ", ""))
                if m:
                    code = m.group(1)
                    if i > 0 and cells[i - 1]:
                        name = cells[i - 1]
                    break
        if not code and name:
            code = name2code.get(name.replace(" ", ""))
        if not code:
            continue
        if not name:
            name = base_name(code)
        entries.append({
            "code": code, "name": name, "line": row_line, "tier": cur_tier,
            "time": "", "price": price, "pct": pct, "source": "",
        })
    return entries


def cmd_add_from_md(args):
    parsed = parse_md(args.file, args.line)
    new = []
    for r in parsed:
        e = norm_entry(r, args.line, args.source, args.time or "", args.tier or r.get("tier") or "")
        if e:
            new.append(e)
    existing = load_day(args.date)
    merged, added, skipped = merge_entries(existing, new)
    p = save_day(args.date, merged)
    print(f"add-from-md: 解析出 {len(parsed)} 条，新增 {added} 条，跳过(重复) {skipped} 条，"
          f"当日累计 {len(merged)} 条 -> {p}")
    return 0


# ---------------- mentioned ----------------

def cmd_mentioned(args):
    entries = load_day(args.date)
    if args.line:
        entries = [e for e in entries if e["line"] == args.line]
    lines_out = []
    for e in entries:
        lines_out.append("{} {} {} {} {}".format(
            e["code"], e["name"] or "—", e["line"] or "—",
            e["tier"] or "—", e["time"] or "—"))
    text = "\n".join(lines_out)
    if text:
        print(text)
    nbytes = len((text + ("\n" if text else "")).encode("utf-8"))
    fbytes = os.path.getsize(day_path(args.date)) if os.path.exists(day_path(args.date)) else 0
    codes = len({e["code"] for e in entries})
    print(f"# 共 {len(entries)} 条（{codes} 只）| 紧凑清单 {nbytes} 字节 | 台账文件 {fbytes} 字节",
          file=sys.stderr)
    return 0


# ---------------- check ----------------

def cmd_check(args):
    entries = load_day(args.date)
    by_code = {}
    for e in entries:
        by_code.setdefault(e["code"], []).append(e)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    hit = 0
    for c in codes:
        m = CODE_RE.search(c)
        code = m.group(1) if m else c
        if code in by_code:
            hit += 1
            for e in by_code[code]:
                print(f"{code} {e['name']}: 已提及 | {e['line']} | {e['tier'] or '—'} | "
                      f"{e['time'] or '—'} | {e['source']}")
        else:
            nm = base_name(code)
            print(f"{code} {nm}: 未提及" if nm else f"{code}: 未提及")
    print(f"# {len(codes)} 只中已提及 {hit} 只", file=sys.stderr)
    return 0


def main():
    ap = argparse.ArgumentParser(description="日内提及台账")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add")
    p.add_argument("--date", required=True)
    p.add_argument("--line", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--time", default="")
    p.add_argument("--tier", default="")
    p.set_defaults(fn=cmd_add)

    p = sub.add_parser("add-from-md")
    p.add_argument("--date", required=True)
    p.add_argument("--line", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--time", default="")
    p.add_argument("--tier", default="")
    p.set_defaults(fn=cmd_add_from_md)

    p = sub.add_parser("mentioned")
    p.add_argument("--date", required=True)
    p.add_argument("--line", default="")
    p.set_defaults(fn=cmd_mentioned)

    p = sub.add_parser("check")
    p.add_argument("--date", required=True)
    p.add_argument("--codes", required=True)
    p.set_defaults(fn=cmd_check)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
