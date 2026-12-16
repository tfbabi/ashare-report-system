#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提及集合机械抽取（mention_collect）

用途：给《上午提及午间回测》（12:05）与《全天提及收盘回测》（15:01）做增量组装——
本脚本从当天各来源报告 md 落盘稿机械抽取提及集合，输出紧凑注册表：
  ~/workspace/market-data/mentions-<日期>-<scope>.json
  ~/workspace/market-data/mentions-<日期>-<scope>.md（摘要：各场次首提数＋异常清单）
回测任务先读注册表组装，只对 anomalies 标出的异常项回查来源稿；
注册表缺失/脚本失败时，回测任务回退全量逐场扫描（见两场回测任务正文）。

scope:
  midday —— 八份早间、集中竞价、开盘确认、滚动9:32、滚动9:37、滚动9:42、滚动9:47、滚动9:52、滚动10:00、滚动10:15、滚动10:30、滚动10:50、滚动11:00（现行趟次，2026-11-26 节拍改版定版；其余历史槽位定义保留、文件出现照常收录、无文件静默跳过不报 source_missing）
  close  —— midday 全部 ＋ 滚动11:30、午间八份、图形线午间（滚动13:30 已于 2026-11-17 停用摘除；尾盘已于 2026-12-02 用户定移出回测、不再收录）
  （午间八份 2026-11-13 补入；晚间八份不收——close 注册表 17:19 生成时尚未产出）

口径（与两场回测现行正文完全一致）：
- 只收正式＋观察（含竞价的观察/深水低开/超预期段）；两个机械筛选器不收、图形线盘后场不收。
- 集中竞价以全版为准、无全版用简版；限流日另有（补发）时补发是正式名单
  增补、合并进同一场次（2026-12-15 修，原只取首个候选文件致补发整份漏收）。
- 开盘确认已于 2026-11-11 停用：该场为可选来源——当日有其落盘稿时按旧口径处理
  （只收状态列恰为「已触发」的行、只构成再出现场次、不作首提）；无文件时静默跳过、不标异常。
- 早间八份首提行提及价＝今日开盘价：脚本从当日快照 rows 取 open/昨收（settlement）
  算开盘涨幅填入；取不到则 price/pct 留空并标异常，由回测任务按现行口径回查。
- 其余场次提及价/提及时涨幅取报告表格「涨幅（现价）」单元格（+x.xx%（价格））。
- 按代码去重保首次；同场次内按文件出现顺序定档位（正式/观察取先出现者）。
- 滚动「午间加发」为临时样例趟、不在正文来源清单内，不收（如需收录另行定版）。
- 发送时间取来源文件 mtime（与各场实际发送时间实测一致），字段 send_time。

异常（anomalies，回测任务只回查这些）：
  name_unresolved 名称反查不到代码/一名多码
  price_missing   应有报告价却解析不到
  open_missing    八份行开盘价未取到
  source_missing  来源文件缺失
  section_empty   预期名单章节缺失或为空（图形线正式名单 0 只属正常、不标）
"""
import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone, timedelta

WS = os.path.expanduser("~/workspace")
BASE_INFO = os.path.join(WS, "market-data/base_info.json")
SNAP_DIR = os.path.join(WS, "market-data/snapshots")
OUT_DIR = os.path.join(WS, "market-data")
CST = timezone(timedelta(hours=8))

PCT_PRICE_RE = re.compile(r"([+\-−]?\d+(?:\.\d+)?)\s*%\s*[（(]\s*(\d+(?:\.\d+)?)\s*[）)]")
PCT_ONLY_RE = re.compile(r"([+\-−]?\d+(?:\.\d+)?)\s*%")
CODE_RE = re.compile(r"^\d{6}$")


def norm_num(s):
    return float(s.replace("−", "-"))


def clean_name(cell):
    """名称单元格清洗：去链接、去加粗、剥尾部括号注（如（自选））。"""
    s = cell.strip()
    m = re.match(r"\[([^\]]+)\]\([^)]*\)", s)
    if m:
        s = m.group(1)
    s = s.replace("**", "").strip()
    s = re.sub(r"[（(][^（）()]*[）)]\s*$", "", s).strip()
    return s


def norm_key(name):
    """名称规范化键：全角转半角、去空白（用于反查兜底）。"""
    s = unicodedata.normalize("NFKC", name)
    return re.sub(r"\s+", "", s)


class NameResolver:
    def __init__(self):
        with open(BASE_INFO, encoding="utf-8") as f:
            bi = json.load(f)
        self.exact = {}
        self.normed = {}
        self.by_code = {}
        for code, info in bi.items():
            nm = (info or {}).get("name") or ""
            if not nm:
                continue
            self.exact.setdefault(nm, []).append(code)
            self.normed.setdefault(norm_key(nm), []).append(code)
            # 除权标记在索引侧（base_info 存「XD华丰科」、报告写「华丰科技」）：
            # 剥 XD/XR/DR 后的名一并登记，精确与前缀匹配才有机会命中（2026-12-02 修）。
            nm_clean = re.sub(r"^(XD|XR|DR)", "", nm)
            if nm_clean != nm:
                self.exact.setdefault(nm_clean, []).append(code)
                self.normed.setdefault(norm_key(nm_clean), []).append(code)
            self.by_code[code] = nm

    def canon_name(self, code, fallback):
        """代码→base_info 规范名（注册表落名用，剥 XD/ST 等报告前缀残留）。
        2026-11-27 修：resolve 只保证代码对，行名仍是报告原名（XD青山纸），
        与 base_info 对不上、回测按名匹配会漏；落名一律换规范名。"""
        raw = self.by_code.get(code)
        if not raw:
            return fallback
        # 索引侧名带 XD 前缀（如「XD华丰科」）先剥标记；新浪名截断时报告名更全
        # （「华丰科」是「华丰科技」的前缀）则用报告名，11-27 的反向情形仍用规范名。
        clean = re.sub(r"^(XD|XR|DR)", "", raw)
        fb_clean = re.sub(r"^(XD|XR|DR)", "", fallback or "")
        if fb_clean.startswith(clean) and len(fb_clean) > len(clean):
            return fb_clean
        return clean

    def resolve(self, name):
        """返回 (code or None, ambiguous_bool)。"""
        for table, key in ((self.exact, name), (self.normed, norm_key(name))):
            codes = table.get(key)
            if codes:
                if len(set(codes)) == 1:
                    return codes[0], False
                return None, True
        # ST 前缀剥离再试
        stripped = re.sub(r"^\*?ST", "", name)
        if stripped != name:
            return self.resolve(stripped)
        # 科创板标识后缀（报告写「埃夫特-U」、base_info 存「埃夫特」）剥离再试
        stripped = re.sub(r"-(U|W|UWD)$", "", name)
        if stripped != name:
            return self.resolve(stripped)
        # 除权除息标记前缀（报告写「XD青山纸」、base_info 存「青山纸业」）剥离再试
        # 2026-11-27 修：XD青山纸此前 name_unresolved 漏收。
        stripped = re.sub(r"^(XD|XR|DR)", "", name)
        if stripped != name:
            return self.resolve(stripped)
        # 简称兜底：报告简称是全名的前缀时唯一匹配才认（如「青山纸」→「青山纸业」）；
        # 多只候选时判歧义，不硬认。
        cands = set()
        for nm, codes in self.exact.items():
            if nm.startswith(name) or name.startswith(nm):
                cands.update(codes)
        if len(cands) == 1:
            return next(iter(cands)), False
        if len(cands) > 1:
            return None, True
        return None, False


# ---------------- markdown 解析 ----------------

def split_by_headings(text):
    """按标题切段，返回 [(level, title, body)]，level 0 为首个标题前内容。"""
    parts = []
    cur_level, cur_title, buf = 0, "", []
    for line in text.splitlines():
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m:
            parts.append((cur_level, cur_title, "\n".join(buf)))
            cur_level, cur_title, buf = len(m.group(1)), m.group(2).strip(), []
        else:
            buf.append(line)
    parts.append((cur_level, cur_title, "\n".join(buf)))
    return parts


def iter_tables(body):
    """产出每个 md 表格：(header_cells, [row_cells,...])。"""
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:\-\|]+\|$", lines[i + 1].strip()):
            header = [c.strip() for c in line.strip("|").split("|")]
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            yield header, rows
        else:
            i += 1


def line_of_title(title):
    """标题→线别（分线小节标题含线名/色块）。"""
    t = title.replace(" ", "")
    if "柚子" in t:
        return "柚子"
    if "专家" in t:
        return "专家"
    if "趋势_归因" in t:
        return "趋势_归因"
    if "趋势_乌江" in t:
        return "趋势_乌江"
    if "趋势" in t:
        return "趋势"
    if "ruobing" in t or "核心" in t:
        return "ruobing核心"
    return None


def norm_line(cell):
    """合并观察表的「线」列取值→线别（多线并列取第一个，如「柚子/专家/趋势」）。"""
    for k in ("趋势_归因", "趋势_乌江", "柚子", "专家", "趋势"):
        if k in cell:
            return k
    if "ruobing" in cell or "核心" in cell:
        return "ruobing核心"
    return None


def norm_header(cell):
    """表头单元格归一（名单表签名校验用）：半角括号转全角、去全部空白。"""
    return (cell.replace("(", "（").replace(")", "）")
                .replace(" ", "").replace("　", "").replace("\t", ""))


PICK_LIST_SIGN = "涨幅（现价）"


def table_entries(body, tier, sub, line=None):
    """通用名单表抽取：按表头定位「名称」「涨幅（现价）」列。
    名单表签名（2026-11-16 加固）：表头归一后须含「涨幅（现价）」列，
    否则整表跳过——防状态更新表等非名单表挪进选股段落时被误收。
    线别：优先表内「线」列（合并观察表），否则用小节标题推定的 line。"""
    out = []
    for header, rows in iter_tables(body):
        if not any(norm_header(h) == PICK_LIST_SIGN for h in header):
            continue
        try:
            name_idx = next(i for i, h in enumerate(header) if h == "名称")
        except StopIteration:
            continue
        price_idx = next((i for i, h in enumerate(header) if "涨幅" in h and "现价" in h), None)
        code_idx = next((i for i, h in enumerate(header) if h == "代码"), None)
        line_idx = next((i for i, h in enumerate(header) if h in ("线", "线别")), None)
        for r in rows:
            if len(r) <= name_idx:
                continue
            name = clean_name(r[name_idx])
            if not name or name in ("名称",):
                continue
            row_line = line
            if line_idx is not None and len(r) > line_idx:
                row_line = norm_line(r[line_idx]) or line
            price = pct = None
            if price_idx is not None and len(r) > price_idx:
                cell = r[price_idx]
                m = PCT_PRICE_RE.search(cell)
                if m:
                    pct, price = norm_num(m.group(1)), float(m.group(2))
                else:
                    m2 = PCT_ONLY_RE.search(cell)
                    if m2:
                        pct = norm_num(m2.group(1))
            code = None
            if code_idx is not None and len(r) > code_idx and CODE_RE.match(r[code_idx].strip()):
                code = r[code_idx].strip()
            out.append({"name": name, "code": code, "tier": tier, "sub": sub,
                        "price": price, "pct": pct, "line": row_line})
    return out


# ---------------- 各场次抽取 ----------------

def load_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def find_file(candidates):
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def send_time_of(path):
    mt = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc).astimezone(CST)
    return mt.strftime("%H:%M")


def extract_eight(text):
    """四线八份早间：# …选股 段内的 ## 正式名单/正式、## 观察名单/观察。
    午间版式（2026-11-13）：单 H1「# 四线八份 · … 午间」＋ H2「## 🟦 柚子正式名单」
    式分线表，同样收录；复盘 H2（含「复盘」不含「正式名单」）不收。"""
    out = []
    in_pick = False
    cur_tier = cur_sub = None
    cur_line = None
    for level, title, body in split_by_headings(text):
        if level == 1:
            # 2026-11-13：合并稿把四线观察汇总成一级标题「# 观察名单（四线合并）」
            if title.startswith("观察名单"):
                out += table_entries(body, "观察", "·观察")
            in_pick = "选股" in title or title.startswith("四线八份")
            # 2026-11-16：八份落盘改为分线原文拼接（hf/四线八份-<日期>-早间.md），
            # 各线正式表直接挂在「# …选股」一级标题下、无 H2 正式小节；
            # 合并稿 H1 下无表，此处不产生重复。
            cur_line = line_of_title(title) if "选股" in title else None
            if in_pick and "选股" in title:
                out += table_entries(body, "正式", "", line=cur_line)
            cur_tier = cur_sub = None
            continue
        if not in_pick:
            continue
        if level == 2:
            if title.startswith("正式") or "正式名单" in title:
                cur_tier, cur_sub = "正式", ""
                cur_line = line_of_title(title) or cur_line
            elif "选股" in title and line_of_title(title):
                # 2026-11-17 修：分线原文 H2 为「《🟦 柚子选股 · …》」式
                # （早间、午间同病），正式表挂在此类标题下；旧版只认
                # 「正式名单」标题，整段漏收（当日靠执行体手工补录）。
                cur_tier, cur_sub = "正式", ""
                cur_line = line_of_title(title)
            elif title.startswith("观察"):
                cur_tier, cur_sub = "观察", "·观察"
                cur_line = line_of_title(title) or cur_line
            else:
                cur_tier = cur_sub = None
            if cur_tier:
                out += table_entries(body, cur_tier, cur_sub, line=cur_line)
        if level == 3 and (cur_tier or "正式" in title
                           or "趋势_" in title):
            # 2026-11-27 修：午间合并稿版式为「## 四线正式名单」下挂
            # 「### 《🟦 柚子选股…》」分线小节、表在 H3 下；旧版只处理
            # H2 正文，整段 16 只漏收（section_empty）。与 extract_auction
            # 同款处理：H3 体内的表按分线标题归属收录。
            out += table_entries(body, cur_tier or "正式", cur_sub or "",
                                 line=line_of_title(title) or cur_line)
    return out


def extract_auction(text):
    """集中竞价：四线小节=正式；## 观察/深水低开 分档；超预期段按正式计
    （2026-11-16 用户定，仅提及回测身份）。"""
    out = []
    cur = None  # (tier, sub, line)；line 即回测「提及人」归属
    for level, title, body in split_by_headings(text):
        if level == 3 and cur and cur[0] == "正式":
            # 2026-11-16：新版式「## 四线正式名单」下用 ### 分线，表挂在 H3 下
            out += table_entries(body, "正式", "", line=line_of_title(title))
            continue
        if level == 2:
            t = title.replace(" ", "")
            if t in ("柚子", "专家", "趋势", "趋势_归因", "趋势_乌江", "ruobing核心"):
                cur = ("正式", "", line_of_title(title))
            elif t.startswith("四线正式名单") or t.startswith("补选正式名单"):
                # 旧版式：四线正式共用一张表（线别在表内第一列），如 2026-11-12；
                # 「补选正式名单」为限流日补发版式（2026-12-10），同为正式
                cur = ("正式", "", None)
            elif t.startswith("观察"):
                # 观察为四线合并表，线别取表内「线」列
                cur = ("观察", "·观察", None)
            elif t.startswith("深水低开"):
                cur = ("观察", "·深水低开", "竞价深水低开")
            elif t.startswith("超预期"):
                # 2026-11-16 用户定：超预期在提及回测里算正式（仅回测身份，
                # 竞价报告内仍是提示段、不入账本），提及人记「竞价超预期」
                cur = ("正式", "·超预期", "竞价超预期")
            else:
                cur = None
            if cur:
                out += table_entries(body, cur[0], cur[1], line=cur[2])
    return out


def extract_surprise(text):
    """竞价超预期（2026-11-17 用户定独立报告）：方向与代表个股、超预期平开段
    按正式计、提及人「竞价超预期」；深水低开按观察计、提及人「竞价深水低开」。
    口径与原 extract_auction 的超预期/深水分支一致，仅文件来源独立。"""
    out = []
    cur = None
    for level, title, body in split_by_headings(text):
        if level != 2:
            continue
        t = title.replace(" ", "")
        if t.startswith("方向与代表个股"):
            cur = ("正式", "·方向代表", "竞价超预期")
        elif t.startswith("超预期") and "探底" in t:
            cur = ("正式", "·探底回升", "竞价超预期·探底")
        elif t.startswith("超预期"):
            cur = ("正式", "·超预期", "竞价超预期·主体")
        elif t.startswith("深水低开"):
            cur = ("观察", "·深水低开", "竞价深水低开")
        elif "大面" in t:
            # 2026-12-16 用户定：该报告各段都统计，大面点名也收。
            # 大面表无「涨幅（现价）」列，提及涨幅取「今竞价」，
            # 提及价由回测侧按昨收反推。
            for header, rows in iter_tables(body):
                try:
                    ni = header.index("名称")
                    pi = header.index("今竞价")
                except ValueError:
                    continue
                for r in rows:
                    if len(r) <= max(ni, pi):
                        continue
                    name = clean_name(r[ni])
                    m = PCT_ONLY_RE.search(r[pi])
                    if name and m:
                        out.append({"name": name, "code": None,
                                    "tier": "观察", "sub": "·大面点名",
                                    "price": None,
                                    "pct": norm_num(m.group(1)),
                                    "line": "竞价大面点名"})
            cur = None
        else:
            cur = None
        if cur:
            out += table_entries(body, cur[0], cur[1], line=cur[2])
    return out


def extract_direction(text):
    """竞价方向（2026-11-17 用户定独立报告）：方向个股表的代表个股按正式计、
    提及人「竞价方向」；方向强度总表无「涨幅（现价）」列、天然不被收录。"""
    out = []
    cur = None
    for level, title, body in split_by_headings(text):
        if level != 2:
            continue
        t = title.replace(" ", "")
        if t.startswith("方向个股"):
            cur = ("正式", "·方向代表", "竞价方向")
        else:
            cur = None
        if cur:
            out += table_entries(body, cur[0], cur[1], line=cur[2])
    return out


def extract_open_confirm(text):
    """开盘确认：状态表只收状态列 == 已触发。"""
    out = []
    for _lvl, _title, body in split_by_headings(text):
        for header, rows in iter_tables(body):
            try:
                name_i = header.index("名称")
                code_i = header.index("代码")
                stat_i = header.index("当前状态")
            except ValueError:
                continue
            price_i = next((i for i, h in enumerate(header) if "现价" in h), None)
            for r in rows:
                if len(r) <= max(name_i, code_i, stat_i):
                    continue
                if r[stat_i].strip() != "已触发":
                    continue
                price = pct = None
                if price_i is not None and len(r) > price_i:
                    m = PCT_PRICE_RE.search(r[price_i])
                    if m:
                        pct, price = norm_num(m.group(1)), float(m.group(2))
                out.append({"name": clean_name(r[name_i]), "code": r[code_i].strip(),
                            "tier": "已触发", "sub": "·已触发", "price": price, "pct": pct})
    return out


def extract_rolling(text):
    """盘中滚动一趟：## 选股 下 ### 四线=正式；## 观察/观察汇总=观察汇总。"""
    out = []
    in_pick = False
    cur = None
    for level, title, body in split_by_headings(text):
        if level == 2:
            if title.startswith("正式名单"):
                # 2026-11-18 填字单骨架版式：## 正式名单 下即正式表（线别取表内「线别」列）；
                # 此分支缺失时当日全部滚动正式票漏收（仅观察档进注册表）。
                out += table_entries(body, "正式", "", line=None)
                in_pick, cur = False, None
            elif title.startswith("二、选股") or title == "选股" or title.startswith("增量名单"):
                in_pick, cur = True, None
            elif title.startswith("观察"):
                in_pick, cur = False, ("观察", "·观察")
                out += table_entries(body, cur[0], cur[1])
            elif line_of_title(title):
                # 2026-11-17 9:35起滚动改版：四线小节直接为 ## 柚子/专家/趋势/ruobing核心，
                # 无「## 选股」+「### 四线」结构；此类二级线标题即正式名单
                in_pick, cur = False, None
                out += table_entries(body, "正式", "", line=line_of_title(title))
            else:
                in_pick, cur = False, None
            continue
        if level == 3 and in_pick:
            out += table_entries(body, "正式", "", line=line_of_title(title))
    if not out:
        # 简版平铺表兜底（如 2026-11-12 0935-简版）：整表直接挂在一级标题下，
        # 表头为 线|标的|…，标的格形如 **协创数据** +2.34%（166.10）
        for header, rows in iter_tables(text):
            try:
                sub_idx = next(i for i, h in enumerate(header) if h == "标的")
            except StopIteration:
                continue
            flat_line_idx = next((i for i, h in enumerate(header) if h == "线"), None)
            for r in rows:
                if len(r) <= sub_idx:
                    continue
                flat_line = (norm_line(r[flat_line_idx])
                             if flat_line_idx is not None and len(r) > flat_line_idx else None)
                cell = r[sub_idx].replace("**", "").strip()
                m = re.match(r"(.+?)\s*[+−\-]?\d+(?:\.\d+)?%\s*[（(]", cell)
                name = (m.group(1) if m else cell).strip()
                if not name or name == "无":
                    continue
                price = pct = None
                pm = PCT_PRICE_RE.search(cell)
                if pm:
                    pct, price = norm_num(pm.group(1)), float(pm.group(2))
                out.append({"name": clean_name(name), "code": None, "tier": "正式",
                            "sub": "", "price": price, "pct": pct, "line": flat_line})
    return out


def extract_chartline(text):
    """图形线午间：## 正式名单/## 观察名单（停用淘汰段天然不在内）。"""
    out = []
    cur = None
    for level, title, body in split_by_headings(text):
        if level == 2:
            if title.startswith("正式名单"):
                cur = ("正式", "")
            elif title.startswith("观察名单"):
                cur = ("观察", "·观察")
            else:
                cur = None
            if cur:
                out += table_entries(body, cur[0], cur[1], line="图形线")
    return out


def extract_tail(text):
    """尾盘合并稿：各线段 ## 正式（N只）/## 观察（N只）。偏好形态观察不收。

    2026-11-13 起为四线合并版式：## 🟦 柚子尾盘选股 等四线小节（节内表即正式），
    ## 观察名单（四线合并）为合并观察表；ruobing 正式 0 只时节内无表。
    旧版式（## 正式/## 观察）仍兼容。
    """
    out = []
    cur = None
    cur_line = None
    for level, title, body in split_by_headings(text):
        if level == 2:
            t = title.replace(" ", "")
            if "尾盘选股" in t:
                # 四线合并版式：线小节内的表即正式名单
                cur = ("正式", "")
                cur_line = line_of_title(title)
            elif t.startswith("正式"):
                cur = ("正式", "")
                cur_line = line_of_title(title) or cur_line
            elif t.startswith("观察"):
                cur = ("观察", "·观察")
                cur_line = line_of_title(title)
            elif t.startswith("偏好形态观察"):
                cur = None
            else:
                cur = None
            if cur:
                out += table_entries(body, cur[0], cur[1], line=cur_line)
        elif level == 3 and cur:
            # 线小节内若有 ### 正式/### 观察 子标题，按子标题重定档位
            t = title.replace(" ", "")
            if t.startswith("正式"):
                out += table_entries(body, "正式", "", line=cur_line)
            elif t.startswith("观察"):
                out += table_entries(body, "观察", "·观察", line=cur_line)
    return out


# ---------------- 开盘价（八份行） ----------------

def load_open_map(date, scope):
    """从当日快照取 {code: (open, prev_close)}。"""
    names = []
    if scope == "close":
        names += [f"close-{date}.json", f"midday-{date}.json"]
    else:
        names += [f"midday-{date}.json", "intraday-latest.json", f"close-{date}.json"]
    for fn in names:
        p = os.path.join(SNAP_DIR, fn)
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            rows = d.get("rows") or []
            out = {}
            for r in rows:
                try:
                    # 2026-11-17 修：归一化快照（close-*.json）昨收字段是
                    # prev_close、没有 settlement，旧版逐行 KeyError 被吞、
                    # 整表取空，致 close 口径下八份行全标 open_missing；
                    # 两种字段都认（原始盘中快照用 settlement）。
                    stl = r.get("settlement", r.get("prev_close"))
                    if stl is None:
                        continue
                    out[r["code"]] = (float(r["open"]), float(stl))
                except (KeyError, TypeError, ValueError):
                    continue
            if out:
                return out, fn
        except (OSError, ValueError):
            continue
    return {}, None



def extract_cum_section(text, hhmm):
    """从合集盘中滚动-<日期>.md 切出某趟（H1 含该时间）的一节全文。"""
    parts = split_by_headings(text)
    out, on = [], False
    for lvl, title, body in parts:
        if lvl == 1:
            if on:
                break
            if hhmm in title and "盘中滚动" in title:
                on = True
                out.append("# " + title + "\n" + body)
            continue
        if on:
            out.append("#" * lvl + " " + title + "\n" + body)
    return "\n".join(out) if on else None


# ---------------- 主流程 ----------------

# 现行滚动趟次（2026-11-26 节拍改版定版）：仅这些槽位缺文件才报
# source_missing；其余历史槽位保留收录能力、无文件静默跳过。
ACTIVE_ROLLING = {"滚动9:32", "滚动9:37", "滚动9:42", "滚动9:47", "滚动9:52",
                  "滚动10:00", "滚动10:15", "滚动10:30", "滚动10:50",
                  "滚动11:00", "滚动11:30", "滚动14:00", "滚动14:30"}


def session_plan(date, scope):
    hf = os.path.join(WS, "goals/goal/hidden_files")
    yz = os.path.join(WS, "youzi-ge")
    plan = [
        ("早间八份", "eight",
         # 2026-11-16：八份落盘改为 hf/四线八份-<日期>-早间.md（分线原文拼接，非合并稿）
         [os.path.join(hf, f"四线八份-{date}-早间.md"),
          os.path.join(yz, f"四线八份-{date}-早间.md"),
          # 2026-12-07 修：实际落盘名为「-早间-合并稿.md」，候选缺此名致
          # 当日午间/收盘回测整场漏收早间八份（source_missing）
          os.path.join(hf, f"四线八份-{date}-早间-合并稿.md"),
          os.path.join(yz, f"四线八份-{date}-早间-合并稿.md"),
          os.path.join(hf, f"四线八份-{date}-早间-合并.md"),
          os.path.join(yz, f"四线八份-{date}-早间-合并.md")], extract_eight, True),
        ("竞价超预期", "surprise",
         # 2026-11-17 用户定独立报告；2026-11-23 顺序修正：现行链路超预期由脚本在链内先发
         # （约09:26），早于竞价简版（09:29目标）与全版，故首提归属须排在集中竞价之前
         [os.path.join(hf, f"竞价超预期+深水低开-{date}.md"),
          os.path.join(hf, f"竞价超预期-{date}.md")], extract_surprise, True),
        ("集中竞价", "auction",
         # 2026-11-16：竞价改名 集中竞价选股-<日期>（全版/简版）.md（新竞价简版 09:28 体系）
         [os.path.join(hf, f"集中竞价选股-{date}（全版）.md"),
          os.path.join(hf, f"集中竞价选股-{date}（简版）.md"),
          os.path.join(hf, f"auction-full-{date}.md"),
          os.path.join(hf, f"auction-brief-{date}.md"),
          os.path.join(hf, f"quanban-{date}.md")], extract_auction, True),
        # 竞价方向：2026-11-17 晚用户定「这里的名单不加入到回测里」，不收录（extract_direction 保留未用）
        ("开盘确认", "open_confirm",
         [os.path.join(hf, f"open-confirm-{date}.md")], extract_open_confirm, False),
        ("滚动9:30", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0930.md"),
          os.path.join(hf, f"盘中滚动-{date}-0930.md"),
          os.path.join(hf, f"盘中滚动-{date}-0930-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0930-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0930-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0930-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0930-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0930-简版.md")], extract_rolling, True),
        ("滚动9:31", "rolling",
         # 2026-11-19 用户定新增：早盘第一趟（09:31:30，现拉快照），场次须排在 9:32 之前定首提
         [os.path.join(yz, f"盘中滚动-{date}-0931.md"),
          os.path.join(hf, f"盘中滚动-{date}-0931.md"),
          os.path.join(hf, f"盘中滚动-{date}-0931-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0931-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0931-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0931-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0931-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0931-简版.md")], extract_rolling, True),
        ("滚动9:32", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0932.md"),
          os.path.join(hf, f"盘中滚动-{date}-0932.md"),
          os.path.join(hf, f"盘中滚动-{date}-0932-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0932-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0932-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0932-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0932-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0932-简版.md")], extract_rolling, True),
        ("滚动9:34", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0934.md"),
          os.path.join(hf, f"盘中滚动-{date}-0934.md"),
          os.path.join(hf, f"盘中滚动-{date}-0934-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0934-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0934-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0934-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0934-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0934-简版.md")], extract_rolling, True),
        ("滚动9:35", "rolling",
         # 2026-11-16：滚动落盘为无后缀 盘中滚动-<日期>-0935.md
         [os.path.join(yz, f"盘中滚动-{date}-0935.md"),
          os.path.join(hf, f"盘中滚动-{date}-0935.md"),
          os.path.join(hf, f"盘中滚动-{date}-0935-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0935-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0935-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0935-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0935-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0935-简版.md")], extract_rolling, True),
        ("滚动9:36", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0936.md"),
          os.path.join(hf, f"盘中滚动-{date}-0936.md"),
          os.path.join(hf, f"盘中滚动-{date}-0936-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0936-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0936-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0936-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0936-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0936-简版.md")], extract_rolling, True),
        ("滚动9:37", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0937.md"),
          os.path.join(hf, f"盘中滚动-{date}-0937.md"),
          os.path.join(hf, f"盘中滚动-{date}-0937-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0937-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0937-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0937-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0937-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0937-简版.md")], extract_rolling, True),
        ("滚动9:38", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0938.md"),
          os.path.join(hf, f"盘中滚动-{date}-0938.md"),
          os.path.join(hf, f"盘中滚动-{date}-0938-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0938-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0938-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0938-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0938-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0938-简版.md")], extract_rolling, True),
        ("滚动9:39", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0939.md"),
          os.path.join(hf, f"盘中滚动-{date}-0939.md"),
          os.path.join(hf, f"盘中滚动-{date}-0939-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0939-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0939-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0939-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0939-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0939-简版.md")], extract_rolling, True),
        ("滚动9:40", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0940.md"),
          os.path.join(hf, f"盘中滚动-{date}-0940.md"),
          os.path.join(hf, f"盘中滚动-{date}-0940-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0940-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0940-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0940-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0940-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0940-简版.md")], extract_rolling, True),
        ("滚动9:42", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0942.md"),
          os.path.join(hf, f"盘中滚动-{date}-0942.md"),
          os.path.join(hf, f"盘中滚动-{date}-0942-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0942-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0942-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0942-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0942-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0942-简版.md")], extract_rolling, True),
        ("滚动9:44", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0944.md"),
          os.path.join(hf, f"盘中滚动-{date}-0944.md"),
          os.path.join(hf, f"盘中滚动-{date}-0944-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0944-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0944-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0944-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0944-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0944-简版.md")], extract_rolling, True),
        ("滚动9:45", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0945.md"),
          os.path.join(hf, f"盘中滚动-{date}-0945.md"),
          os.path.join(hf, f"盘中滚动-{date}-0945-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0945-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0945-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0945-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0945-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0945-简版.md")], extract_rolling, True),
        ("滚动9:46", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0946.md"),
          os.path.join(hf, f"盘中滚动-{date}-0946.md"),
          os.path.join(hf, f"盘中滚动-{date}-0946-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0946-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0946-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0946-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0946-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0946-简版.md")], extract_rolling, True),
        ("滚动9:47", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0947.md"),
          os.path.join(hf, f"盘中滚动-{date}-0947.md"),
          os.path.join(hf, f"盘中滚动-{date}-0947-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0947-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0947-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0947-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0947-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0947-简版.md")], extract_rolling, True),
        ("滚动9:48", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0948.md"),
          os.path.join(hf, f"盘中滚动-{date}-0948.md"),
          os.path.join(hf, f"盘中滚动-{date}-0948-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0948-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0948-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0948-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0948-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0948-简版.md")], extract_rolling, True),
        ("滚动9:49", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0949.md"),
          os.path.join(hf, f"盘中滚动-{date}-0949.md"),
          os.path.join(hf, f"盘中滚动-{date}-0949-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0949-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0949-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0949-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0949-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0949-简版.md")], extract_rolling, True),
        ("滚动9:50", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0950.md"),
          os.path.join(hf, f"盘中滚动-{date}-0950.md"),
          os.path.join(hf, f"盘中滚动-{date}-0950-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0950-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0950-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0950-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0950-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0950-简版.md")], extract_rolling, True),
        ("滚动9:52", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0952.md"),
          os.path.join(hf, f"盘中滚动-{date}-0952.md"),
          os.path.join(hf, f"盘中滚动-{date}-0952-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0952-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0952-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0952-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0952-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0952-简版.md")], extract_rolling, True),
        ("滚动9:54", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0954.md"),
          os.path.join(hf, f"盘中滚动-{date}-0954.md"),
          os.path.join(hf, f"盘中滚动-{date}-0954-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0954-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0954-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0954-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0954-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0954-简版.md")], extract_rolling, True),
        ("滚动9:55", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0955.md"),
          os.path.join(hf, f"盘中滚动-{date}-0955.md"),
          # 2026-11-16 补：本趟落盘实名带「稿」后缀（盘中滚动-<日期>-0955稿.md），
          # 候选无此名致整趟漏收、10:00 全版重复 9 只；稿名与标准名内容相同。
          os.path.join(yz, f"盘中滚动-{date}-0955稿.md"),
          os.path.join(hf, f"盘中滚动-{date}-0955稿.md"),
          os.path.join(yz, f"盘中滚动-{date}-0955-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0955-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0955-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0955-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0955-简版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0955-简版.md")], extract_rolling, True),
        ("滚动9:56", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0956.md"),
          os.path.join(hf, f"盘中滚动-{date}-0956.md"),
          os.path.join(hf, f"盘中滚动-{date}-0956-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0956-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0956-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0956-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0956-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0956-简版.md")], extract_rolling, True),
        ("滚动9:57", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-0957.md"),
          os.path.join(hf, f"盘中滚动-{date}-0957.md"),
          os.path.join(hf, f"盘中滚动-{date}-0957-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0957-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0957-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0957-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-0957-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-0957-简版.md")], extract_rolling, True),
        ("滚动10:00", "rolling",
         # 2026-11-16 补：10:00 全版原只作 9:55 候选回退，致整趟漏收；
         # 现为独立场次（任务正文范围含 10:00 全版）。
         [os.path.join(yz, f"盘中滚动-{date}-1000-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1000-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1000-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1000-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1000-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1000-简版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1000.md"),
          os.path.join(yz, f"盘中滚动-{date}-1000.md")], extract_rolling, True),
        ("滚动10:15", "rolling",
         [os.path.join(yz, f"盘中滚动-{date}-1015.md"),
          os.path.join(hf, f"盘中滚动-{date}-1015.md"),
          os.path.join(hf, f"盘中滚动-{date}-1015-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1015-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1015-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1015-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1015-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1015-简版.md")], extract_rolling, True),
        ("滚动10:30", "rolling",
         # 2026-11-16 新增：10:30 选股版趟（用户定，与竞价放量刷新同点、独立邮件）。
         [os.path.join(yz, f"盘中滚动-{date}-1030.md"),
          os.path.join(hf, f"盘中滚动-{date}-1030.md"),
          os.path.join(hf, f"盘中滚动-{date}-1030-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1030-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1030-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1030-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1030-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1030-简版.md")], extract_rolling, True),
        ("滚动10:50", "rolling",
         # 2026-11-16 补：10:50 轻量增量趟原不在 midday 计划内，整趟漏收；
         # 现为独立场次（任务正文范围含 10:50 轻量增量）。
         [os.path.join(yz, f"盘中滚动-{date}-1050.md"),
          os.path.join(hf, f"盘中滚动-{date}-1050.md"),
          os.path.join(hf, f"盘中滚动-{date}-1050-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1050-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1050-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1050-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1050-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1050-简版.md")], extract_rolling, True),
        ("滚动11:00", "rolling",
         # 2026-11-16 新增：11:00 选股版趟（用户定，与成交放量筛选器同点、独立邮件）。
         [os.path.join(yz, f"盘中滚动-{date}-1100.md"),
          os.path.join(hf, f"盘中滚动-{date}-1100.md"),
          os.path.join(hf, f"盘中滚动-{date}-1100-全版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1100-全版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1100-选股版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1100-选股版.md"),
          os.path.join(hf, f"盘中滚动-{date}-1100-简版.md"),
          os.path.join(yz, f"盘中滚动-{date}-1100-简版.md")], extract_rolling, True),
    ]
    if scope == "close":
        plan += [
            ("滚动11:30", "rolling",
             # 2026-11-17 修：11:30 午盘复盘此前不在计划内，整段漏收
             # （当日靠执行体手工补 19 只）；发送 11:36、早于午间八份，
             # 故排在午间八份之前定首提。无单趟文件时走合集切节兜底。
             [os.path.join(yz, f"盘中滚动-{date}-1130.md"),
              os.path.join(hf, f"盘中滚动-{date}-1130.md"),
              os.path.join(hf, f"盘中滚动-{date}-1130-全版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1130-全版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1130-选股版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1130-选股版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1130-简版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1130-简版.md")], extract_rolling, True),
            ("午间八份", "eight",
             # 2026-11-13 补：午间八份（11:48 发）此前不在 close 计划内，
             # 午间正式票（如立新能源/日盈电子/科博达/东方明珠）全程漏收；
             # 晚间八份不加——close 注册表 17:19 生成时晚间尚未产出。
             [os.path.join(hf, f"四线八份-{date}-午间-合并稿.md"),
              os.path.join(yz, f"四线八份-{date}-午间-合并稿.md"),
              os.path.join(hf, f"四线八份-{date}-午间-合并.md"),
              os.path.join(yz, f"四线八份-{date}-午间-合并.md"),
              os.path.join(hf, f"四线八份-{date}-午间.md"),
              os.path.join(yz, f"四线八份-{date}-午间.md")], extract_eight, True),
            ("图形线午间", "chartline",
             [os.path.join(WS, "trading-knowledge/chart-line/reports", f"{date}-午间.md")],
             extract_chartline, True),
            ("滚动14:00", "rolling",
             # 2026-11-17 修：实名是 盘中滚动-<日期>-1400-选股版.md，旧候选
             # 只有无后缀名、靠合集切节兜底（发送时间取不到）；补全版式变体。
             [os.path.join(yz, f"盘中滚动-{date}-1400.md"),
              os.path.join(hf, f"盘中滚动-{date}-1400.md"),
              os.path.join(hf, f"盘中滚动-{date}-1400-全版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1400-全版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1400-选股版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1400-选股版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1400-简版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1400-简版.md")], extract_rolling, True),
            ("滚动14:30", "rolling",
             # 2026-12-08 用户新增趟（14:31 触发），同 14:00 趟收录口径
             [os.path.join(yz, f"盘中滚动-{date}-1430.md"),
              os.path.join(hf, f"盘中滚动-{date}-1430.md"),
              os.path.join(hf, f"盘中滚动-{date}-1430-全版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1430-全版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1430-选股版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1430-选股版.md"),
              os.path.join(hf, f"盘中滚动-{date}-1430-简版.md"),
              os.path.join(yz, f"盘中滚动-{date}-1430-简版.md")], extract_rolling, True),
            # 尾盘已于 2026-12-02 用户定移出提及回测：尾盘名单 14:25 出、
            # 收盘回测只测最后约 35 分钟，与尾盘博次日的口径错位；
            # 尾盘报告本身与 20:50 记账不受影响（记账读报告原文、不读注册表）。
        ]
    return plan


def main():
    ap = argparse.ArgumentParser(description="提及集合机械抽取")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--scope", choices=["midday", "close"], required=True)
    args = ap.parse_args()
    date, scope = args.date, args.scope

    resolver = NameResolver()
    # 数据错误剔除表（日期→[{session, code, reason}]）：源报告已发无法撤回，
    # 但派生注册表不收录假提及；剔除逐条记入异常清单，不静默。
    excl = {}
    try:
        with open(os.path.join(OUT_DIR, "mention-exclusions.json"),
                  encoding="utf-8") as f:
            for item in json.load(f).get(date, []):
                excl[(item["session"], item["code"])] = item.get("reason", "")
    except (OSError, ValueError):
        excl = {}
    open_map, open_src = load_open_map(date, scope)
    registry = {}   # code -> row
    anomalies = []
    session_stats = []

    for sess_name, kind, candidates, extractor, need_price in session_plan(date, scope):
        path = find_file(candidates)
        cum_section = None
        if not path and kind == "rolling":
            # 2026-11-17：当日 9:45/9:55/10:00/10:30 四趟未落单文件，只追加进
            # 合集盘中滚动-<日期>.md；按一级标题时间切出本趟一节再抽取。
            m = re.match(r"滚动(\d{1,2}:\d{2})$", sess_name)
            if m:
                for cp in (os.path.join(WS, "youzi-ge", f"盘中滚动-{date}.md"),
                           os.path.join(WS, "goals/goal/hidden_files", f"盘中滚动-{date}.md")):
                    if os.path.exists(cp):
                        sec = extract_cum_section(load_text(cp), m.group(1))
                        if sec:
                            path, cum_section = cp, sec
                        break
        if not path:
            if kind == "open_confirm" or sess_name == "图形线午间" or \
                    (kind == "rolling" and sess_name not in ACTIVE_ROLLING):
                # 开盘确认已停用（2026-11-11）、图形线午间已停用（2026-11-16）、
                # 非现行滚动槽位（2026-11-27 修：旧节拍槽位每天刷 18 条假
                # source_missing）：文件缺失属正常，静默跳过；文件出现照常收录
                session_stats.append({"session": sess_name, "entries": 0, "first": 0,
                                      "source": None})
                continue
            anomalies.append({"type": "source_missing", "session": sess_name,
                              "detail": " / ".join(candidates)})
            session_stats.append({"session": sess_name, "entries": 0, "first": 0,
                                  "source": None})
            continue
        entries = extractor(cum_section) if cum_section is not None else extractor(load_text(path))
        extra_source = None
        if sess_name == "集中竞价":
            # 2026-12-15 修：限流日简版先发、补发后到，补发是竞价正式名单的
            # 增补而非替代；候选列表只取首个存在文件时补发整份漏收
            # （12-10 补选 4 只、12-15 补选 5 只均未入注册表）。合并进同一
            # 场次，按名称去重防全版已含补选时重复计数。
            supp = os.path.join(WS, "goals/goal/hidden_files",
                                f"集中竞价选股-{date}（补发）.md")
            if os.path.exists(supp) and \
                    os.path.abspath(supp) != os.path.abspath(path):
                seen_names = {e["name"] for e in entries}
                extra = [e for e in extract_auction(load_text(supp))
                         if e["name"] not in seen_names]
                if extra:
                    entries += extra
                    extra_source = os.path.basename(supp)
        if not entries and kind != "open_confirm":
            anomalies.append({"type": "section_empty", "session": sess_name,
                              "detail": os.path.basename(path)})
        stime = None if cum_section is not None else send_time_of(path)
        n_first = 0
        for e in entries:
            code = e.get("code")
            if not code:
                code, ambiguous = resolver.resolve(e["name"])
                if not code:
                    anomalies.append({"type": "name_unresolved", "session": sess_name,
                                      "name": e["name"],
                                      "detail": "一名多码" if ambiguous else "base_info 无此名"})
                    continue
            if (sess_name, code) in excl:
                anomalies.append({"type": "excluded", "session": sess_name,
                                  "name": e["name"], "code": code,
                                  "detail": excl[(sess_name, code)]})
                continue
            price, pct = e["price"], e["pct"]
            if sess_name == "早间八份":
                if code in open_map:
                    op, pc = open_map[code]
                    price = op
                    pct = round((op / pc - 1) * 100, 2) if pc else None
                else:
                    price = pct = None
                    anomalies.append({"type": "open_missing", "session": sess_name,
                                      "name": e["name"], "code": code,
                                      "detail": f"快照无此票（{open_src}）"})
            elif need_price and price is None:
                # 2026-11-27 修：午间八份表「涨幅（现价）」列只有百分比、无
                # 括号内价格；用 pct×昨收反推提及价（open_map 第二元即昨收，
                # close 口径取 close 快照行），否则再标 price_missing。
                if pct is not None and code in open_map:
                    _op, _pc = open_map[code]
                    if _pc:
                        price = round(_pc * (1 + pct / 100), 2)
                if price is None:
                    anomalies.append({"type": "price_missing", "session": sess_name,
                                      "name": e["name"], "code": code,
                                      "detail": "表格涨幅（现价）解析不到价格"})
            appear = {"session": sess_name, "sub": e["sub"], "tier": e["tier"],
                      "send_time": stime, "line": e.get("line")}
            if code not in registry:
                registry[code] = {
                    "code": code, "name": resolver.canon_name(code, e["name"]),
                    "first_session": sess_name, "first_sub": e["sub"],
                    "first_tier": e["tier"], "first_send_time": stime,
                    "first_line": e.get("line"),
                    "price": price, "pct": pct,
                    "price_source": ("open" if sess_name == "早间八份" else "report"),
                    "source_file": os.path.basename(path),
                    "appearances": [],
                }
                n_first += 1
            else:
                row = registry[code]
                seen = {(a["session"], a["sub"]) for a in row["appearances"]}
                seen.add((row["first_session"], row["first_sub"]))
                if (sess_name, e["sub"]) not in seen:
                    row["appearances"].append(appear)
        session_stats.append({"session": sess_name, "entries": len(entries),
                              "first": n_first,
                              "source": os.path.basename(path) + ("（合集切节）" if cum_section is not None else "") + (f"＋{extra_source}" if extra_source else ""),
                              "send_time": stime})

    rows = sorted(registry.values(),
                  key=lambda r: (session_order(r["first_session"]), r["code"]))
    out = {
        "date": date, "scope": scope,
        "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rows),
        "session_stats": session_stats,
        "anomalies": anomalies,
        "rows": rows,
    }
    os.makedirs(OUT_DIR, exist_ok=True)
    jpath = os.path.join(OUT_DIR, f"mentions-{date}-{scope}.json")
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    md = [f"# 提及注册表 · {date} · {scope}", "",
          f"共 {len(rows)} 只（按代码去重保首次）。异常 {len(anomalies)} 条，回测任务只回查异常项。",
          "", "| 场次 | 源文件 | 发送(落盘) | 抽到 | 首提 |", "|---|---|---|---|---|"]
    for s in session_stats:
        md.append(f"| {s['session']} | {s.get('source') or '—'} | {s.get('send_time') or '—'} "
                  f"| {s['entries']} | {s['first']} |")
    if anomalies:
        md += ["", "## 异常清单", "", "| 类型 | 场次 | 名称 | 代码 | 说明 |", "|---|---|---|---|---|"]
        for a in anomalies:
            md.append(f"| {a['type']} | {a['session']} | {a.get('name','')} | "
                      f"{a.get('code','')} | {a.get('detail','')} |")
    mpath = os.path.join(OUT_DIR, f"mentions-{date}-{scope}.md")
    with open(mpath, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print(f"OK {jpath} rows={len(rows)} anomalies={len(anomalies)}")
    for s in session_stats:
        print(f"  {s['session']}: entries={s['entries']} first={s['first']}")
    return 0


_ORDER = ["早间八份", "竞价超预期", "集中竞价", "开盘确认", "滚动9:30", "滚动9:32", "滚动9:34", "滚动9:35", "滚动9:36", "滚动9:37", "滚动9:38", "滚动9:39", "滚动9:40", "滚动9:42", "滚动9:44", "滚动9:45", "滚动9:46", "滚动9:47", "滚动9:48", "滚动9:49", "滚动9:50", "滚动9:52", "滚动9:54", "滚动9:55", "滚动9:56", "滚动9:57", "滚动10:00", "滚动10:15", "滚动10:30", "滚动10:50", "滚动11:00", "滚动11:30", "午间八份", "图形线午间", "滚动14:00", "滚动14:30"]


def session_order(name):
    return _ORDER.index(name) if name in _ORDER else 99


if __name__ == "__main__":
    sys.exit(main())
