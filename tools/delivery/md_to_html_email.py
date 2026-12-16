#!/usr/bin/env python3
"""把 markdown 转成带内联样式的 HTML 片段（供 Gmail --html 正文使用）。
用法: md_to_html_email.py <输入.md> <输出.html>"""
import json
import re
import sys
from pathlib import Path

import markdown

STYLES = {
    "h1": "font-size:22px;border-bottom:3px solid #444;padding-bottom:8px;margin:0 0 14px 0;color:#111;",
    "h2": "font-size:17px;background:#f2f4f7;border-left:4px solid #666;padding:7px 11px;margin:20px 0 10px 0;color:#111;",
    "h3": "font-size:15px;margin:14px 0 6px 0;color:#111;",
    "table": "border-collapse:collapse;width:100%;margin:10px 0 14px 0;font-size:15px;line-height:1.65;",
    "th": "border:1px solid #b6c2d2;padding:8px 10px;background:#dbe4f0;color:#1f3a5f;font-weight:bold;text-align:left;white-space:nowrap;",
    "td": "border:1px solid #c9ced6;padding:8px 10px;vertical-align:top;",
    "blockquote": "border-left:3px solid #d4a017;background:#fffbe9;margin:8px 0;padding:6px 10px;color:#444;",
    "p": "margin:7px 0;",
    "li": "margin:4px 0;",
}

def inline_styles(html: str) -> str:
    for tag, style in STYLES.items():
        html = re.sub(rf"<{tag}(\s[^>]*)?>", lambda m, t=tag, s=style: f'<{t} style="{s}">', html)
    return html

def apply_highlight(md: str) -> str:
    """重点标注（用户 2026-10-22 可读性规范）：!!!文字!!! → 大号红字（全篇最重要的一条）；
    ==文字== → 红色加粗。"""
    md = re.sub(r"!!!(.+?)!!!", r'<span style="color:#c0392b;font-weight:bold;font-size:19px;">\1</span>', md)
    md = re.sub(r"==(.+?)==", r'<span style="color:#c0392b;font-weight:bold;">\1</span>', md)
    return md


def conclusion_box(html: str) -> str:
    """以【结论】开头的段落 → 红色结论框（更大字号、浅红底、红左边框）。
    在 inline_styles 之后运行，整段替换 p 的开标签样式。"""
    return re.sub(
        r"<p(?:\s[^>]*)?>(【结论】)",
        '<p style="background:#fdf0ef;border-left:4px solid #c0392b;padding:8px 12px;font-size:15px;font-weight:bold;color:#7b1c12;margin:10px 0;">\\1',
        html,
    )


def _em_market(code: str) -> str:
    """东方财富个股页市场前缀：沪市 sh、深市 sz、北交所 bj。
    920 必须先判：首位 9 会被沪市分支抢先命中（原顺序下北交所 920 永远拼成 sh，
    2026-11-04 验证代码格链接时发现并修正）。"""
    if code.startswith("920") or code[0] in "48":
        return "bj"
    if code[0] in "69":
        return "sh"
    return "sz"


def _link_html(code: str, text: str) -> str:
    url = f"https://quote.eastmoney.com/{_em_market(code)}{code}.html"
    return (f'<a href="{url}" target="_blank" '
            f'style="color:#1a5fb4;text-decoration:none;">{text}</a>')


def _jump_link_html(code: str, text: str) -> str:
    """名称链接（用户 2026-11-04 定版）：hammerspoon://emjump?code=裸 6 位代码，
    Mac 上点名称经 Hammerspoon 唤醒东方财富经典版并跳到个股页。
    （同日早先的「看盘」胶囊按钮＋末列方案已废，名称本身即唤醒链接。）"""
    url = f"hammerspoon://emjump?code={code}"
    return (f'<a href="{url}" target="_blank" '
            f'style="color:#1a5fb4;text-decoration:none;">{text}</a>')


def linkify_codes(html: str) -> str:
    """表格个股链接（用户 2026-11-04 定版）：名称挂 Hammerspoon 唤醒链接
    （点名称跳东方财富经典版个股页），代码挂东方财富网页链接（点代码开
    网页版）。分列（名称、代码两列）为主：纯 6 位代码独占一格时，名称取
    相邻格（代码在首列取后一格、否则取前一格）加唤醒链接，代码格本身加
    网页链接。同格（名称 代码在一个格里）一般已由散文路径处理成对链接，
    这里只兜底未被散文命中的裸文本格。不再有「看盘」按钮与末列。"""

    def process_row(row):
        tds = list(re.finditer(r"<td(\s[^>]*)?>(.*?)</td>", row, flags=re.S))
        if not tds:
            return row
        # 分列：纯 6 位代码独占一格
        code_idx, code = None, None
        for i, td in enumerate(tds):
            text = re.sub(r"<[^>]+>", "", td.group(2)).strip()
            if re.fullmatch(r"\d{6}", text):
                code_idx, code = i, text
                break
        if code is not None:
            target = code_idx - 1 if code_idx > 0 else code_idx + 1
            if target >= len(tds):
                return row
            td = tds[target]
            inner = td.group(2)
            if "<a " in inner or not inner.strip():
                return row
            new_td = f"<td{td.group(1) or ''}>{_jump_link_html(code, inner.strip())}</td>"
            row = row[:td.start()] + new_td + row[td.end():]
            # 替换后格数不变，按原下标重新定位代码格再包网页链接
            tds2 = list(re.finditer(r"<td(\s[^>]*)?>(.*?)</td>", row, flags=re.S))
            ctd = tds2[code_idx]
            new_ctd = f"<td{ctd.group(1) or ''}>{_link_html(code, code)}</td>"
            return row[:ctd.start()] + new_ctd + row[ctd.end():]
        # 同格兜底：裸文本「名称 代码」、未被散文路径处理
        for td in tds:
            inner = td.group(2)
            if "<" not in inner:
                mm = re.fullmatch(r"(\S.{0,11}?)\s+(\d{6})", inner.strip())
                if mm:
                    code = mm.group(2)
                    new_td = (f"<td{td.group(1) or ''}>"
                              f"{_jump_link_html(code, mm.group(1))} {_link_html(code, code)}</td>")
                    return row[:td.start()] + new_td + row[td.end():]
        return row

    def table_repl(m):
        block = m.group(0)
        rows = list(re.finditer(r"<tr>.*?</tr>", block, flags=re.S))
        if not rows:
            return block
        out, pos = [], 0
        for rm in rows:
            out.append(block[pos:rm.start()])
            row = rm.group(0)
            out.append(row if "<th" in row else process_row(row))
            pos = rm.end()
        out.append(block[pos:])
        return "".join(out)

    return re.sub(r"<table.*?</table>", table_repl, html, flags=re.S)


def linkify_prose_codes(html: str) -> str:
    """正文/简介里「名称 代码」挨在一起的散文写法 → 成对链接（用户 2026-11-04
    定版，与表格路径同规）：名称挂 Hammerspoon 唤醒链接（点名称跳东方财富
    经典版个股页），代码挂东方财富网页链接（点代码开网页版），中间空格
    原样。已在 <a> 内的片段跳过，不套娃。"""
    pat = re.compile(r"([一-龥A-Za-z][一-龥A-Za-z·]{1,7})\s(\d{6})(?!\d)")
    parts = re.split(r"(<a\s[^>]*>.*?</a>)", html, flags=re.S)
    for i, part in enumerate(parts):
        if part.startswith("<a "):
            continue
        parts[i] = pat.sub(lambda m: _jump_link_html(m.group(2), m.group(1))
                           + " " + _link_html(m.group(2), m.group(2)), part)
    return "".join(parts)


_PCT_TOKEN = re.compile(r"([+\-−])(\d+(?:\.\d+)?)%")


def _color_pct_text(text: str) -> str:
    """带符号百分比按红涨绿跌着色加粗（用户 2026-11-06 定：所有百分比列都这样、
    涉及所有表格形式）。无符号的百分比不动。"""
    def repl(m):
        color = "#c0392b" if m.group(1) == "+" else "#1e8449"
        return f'<span style="color:{color};font-weight:bold;">{m.group(0)}</span>'
    return _PCT_TOKEN.sub(repl, text)


def _color_pct_html(inner: str) -> str:
    """只给标签外的文本段着色，不碰链接 href 等属性。"""
    parts = re.split(r"(<[^>]+>)", inner)
    return "".join(p if p.startswith("<") else _color_pct_text(p) for p in parts)


_BARE_NUM = re.compile(r"^[+\-−]?\d+(?:\.\d+)?$")


def fix_gain_diff_pct(html: str) -> str:
    """涨幅差列裸数字补 % 号（2026-11-11 用户指出状态更新表涨幅差 +2.44 丢了 %）：
    正文口径已定「涨幅差按百分比书写、带 % 号」，转换器再兜底一道机械保险——
    表头含「涨幅差」的列，单元格纯文本是裸数字（可带正负号）时自动补 %；
    已带 % 的、「—」等非数字一律不动。必须在 emphasize_table_columns 之前跑，
    补完的带符号 % 才能被其百分比规则正常红涨绿跌着色。"""
    state = {"g": None}

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["g"] = next((i for i, h in enumerate(headers)
                               if "涨幅差" in h), None)
            return row
        g = state["g"]
        if g is None:
            return row
        cells = list(re.finditer(r"<td(\s[^>]*)?>(.*?)</td>", row, flags=re.S))
        if g >= len(cells):
            return row
        td = cells[g]
        inner = td.group(2)
        parts = re.split(r"(<[^>]+>)", inner)
        texts = [i for i, p in enumerate(parts)
                 if not p.startswith("<") and p.strip()]
        if len(texts) != 1:
            return row
        seg = parts[texts[0]].strip()
        if not _BARE_NUM.match(seg):
            return row
        parts[texts[0]] = parts[texts[0]].replace(seg, seg + "%", 1)
        new = f'<td{td.group(1) or ""}>{"".join(parts)}</td>'
        return row[:td.start()] + new + row[td.end():]

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def emphasize_table_columns(html: str) -> str:
    """重点突出（用户 2026-11-03 定，2026-11-06 修订）：
    证伪线/失效线列橙色加粗（警示位，与结论红区分）；
    所有表格单元格里的带符号百分比一律红涨绿跌着色加粗（不限于涨幅列——
    开盘涨幅、当前较昨日放量、黄均线、图形形态、现价括号内涨幅都算）；
    现价列改「涨幅在前、价格在后」：52.22（+12.57%）→ +12.57%（52.22），
    涨幅着色、价格深色加粗。正文核心结论的红色由 == == 标注负责。"""
    state = {"f": None, "p": None}

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["f"] = next((i for i, h in enumerate(headers)
                                if "证伪线" in h or "失效线" in h), None)
            state["p"] = next((i for i, h in enumerate(headers) if "现价" in h), None)
            return row
        f, p = state["f"], state["p"]
        cells = list(re.finditer(r"<td(\s[^>]*)?>(.*?)</td>", row, flags=re.S))
        for i in range(len(cells) - 1, -1, -1):
            td = cells[i]
            inner = td.group(2)
            if i == f:
                new_inner = f'<span style="color:#d35400;font-weight:bold;">{inner}</span>'
            elif i == p:
                plain = re.sub(r"<[^>]+>", "", inner).strip()
                cm = re.fullmatch(
                    r"([\d,]+(?:\.\d+)?)\s*[（(]\s*([+\-−]?\d+(?:\.\d+)?%)\s*[）)]",
                    plain)
                if cm and "<" not in inner:
                    price, pct = cm.group(1), cm.group(2)
                    new_inner = (_color_pct_text(pct) +
                                 f'<span style="color:#111;font-weight:bold;">（{price}）</span>')
                elif "%" in plain:
                    new_inner = (f'<span style="color:#111;font-weight:bold;">'
                                 f'{_color_pct_html(inner)}</span>')
                else:
                    new_inner = f'<span style="color:#111;font-weight:bold;">{inner}</span>'
            else:
                new_inner = _color_pct_html(inner)
            if new_inner != inner:
                new = f'<td{td.group(1) or ""}>{new_inner}</td>'
                row = row[:td.start()] + new + row[td.end():]
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


_WRAP_HEADER_KEYS = ("理由", "验证点", "口径", "说明", "备注", "路径",
                     "结论", "解读", "描述")
_LONG_CELL_CHARS = 28


def _cell_text_len(inner: str) -> int:
    return len(re.sub(r"<[^>]+>", "", inner).strip())


_KEEP_NOWRAP_KEYS = ("名称", "代码")

# 表头简写（2026-11-10 用户定）：列头不许撑开两行——长表头先改短名，
# 再配合 th 全列 nowrap 保持单行。只改显示名，不动数据与口径。
_HEADER_SHORTEN = {
    "当前较昨日放量": "较昨放量",
    "首次提及场次": "首提场次",
    "提及→午间变化": "提后变化",
}


def _sentence_minwidths(ncols: int):
    """句子列 min-width 按全表列数分档让路（2026-11-09 晚）：窄表（≤10 列）
    维持原保底（理由 160／其他句子列 140）；11–14 列降到 120/100；
    ≥15 列的宽表直接取消保底——保底本身也是撑宽的一部分，不许它把
    整表顶出容器。返回 (理由列, 其他句子列) 的 min-width，0＝不加。"""
    if ncols <= 10:
        return 160, 140
    if ncols <= 14:
        return 120, 100
    return 0, 0


def nowrap_short_columns(html: str) -> str:
    """列换行规则（2026-11-09 晚重定）：只有「名称」「代码」两列保持
    nowrap，其余列一律允许换行——题材/概念、证伪线/失效线、次日验证点、
    开盘涨幅等数值列都可折行；句子列（理由/验证点/口径/说明/备注/路径/
    结论/解读/描述）同样换行，其 min-width 按全表列数分档让路（见
    _sentence_minwidths）。缘起：用户看尾盘 15–18 列宽表又出现横向滚动
    条，重申已定版的「不要拉，放不开就挤着、不许拖动条」。此前规则
    （除句子列外全 nowrap＋单格超 28 字才放行）兜不住多列叠加：表头
    全局 nowrap、短格 nowrap、句子列 min-width 保底逐列相加，15 列
    表 1560–1630px、18 列表 1800–1840px，1200/1600 两档视口都溢出。
    名称/代码是短内容且承担链接锚点，保留 nowrap 不折行。历史：
    2026-11-03 初版全 nowrap、11-04 加句子列保底、11-09 白天加 28 字
    兜底，均被今晚宽表实测推翻，细节见 git/备份记录。"""
    state = {"wrap": set(), "keep": set(), "reason": None,
             "min_reason": 160, "min_wrap": 140, "squeeze": False}

    def add_style(td_open: str, style: str) -> str:
        if 'style="' in td_open:
            return td_open.replace('style="', f'style="{style}', 1)
        return td_open[:-1] + f' style="{style}">'

    def set_wspace(open_tag: str, allow_wrap: bool) -> str:
        """th 的基础样式（STYLES）自带 white-space:nowrap，放行列必须
        原位改成 normal（往 style 前面插入会被后面那条 nowrap 覆盖）。"""
        val = "white-space:normal" if allow_wrap else "white-space:nowrap"
        if "white-space:" in open_tag:
            return re.sub(r"white-space:[^;\"]+", val, open_tag, count=1)
        return add_style(open_tag, val + ";")

    def squeeze_padding(open_tag: str) -> str:
        """≥15 列的宽表把单元格左右内边距 10px 挤到 6px（原位改基础
        样式的 padding 简写，前置插入长属性会被后面的简写覆盖）：18 列
        合计让出约 144px，专治放行换行后仍残余的十几像素溢出。"""
        return open_tag.replace("padding:8px 10px", "padding:8px 6px")

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["wrap"] = {i for i, h in enumerate(headers)
                             if any(k in h for k in _WRAP_HEADER_KEYS)}
            state["keep"] = {i for i, h in enumerate(headers)
                             if any(k in h for k in _KEEP_NOWRAP_KEYS)}
            state["reason"] = next((i for i, h in enumerate(headers) if "理由" in h), None)
            state["min_reason"], state["min_wrap"] = _sentence_minwidths(len(headers))
            state["squeeze"] = len(headers) >= 15
            cells = list(re.finditer(r"(<th(?:\s[^>]*)?>)(.*?)(</th>)", row, flags=re.S))
            for i in range(len(cells) - 1, -1, -1):
                th = cells[i]
                # 表头全列 nowrap 单行（2026-11-10 用户定：列头撑开两行
                # 太难看）——长表头已由 _HEADER_SHORTEN 改短名，单行宽度
                # 可控；td 的换行规则不变，仍只有名称/代码两列 nowrap。
                open_tag = set_wspace(th.group(1), False)
                if state["squeeze"]:
                    open_tag = squeeze_padding(open_tag)
                if i == state["reason"] and state["min_reason"]:
                    open_tag = add_style(open_tag, f"min-width:{state['min_reason']}px;")
                elif i in state["wrap"] and state["min_wrap"]:
                    open_tag = add_style(open_tag, f"min-width:{state['min_wrap']}px;")
                inner = th.group(2)
                plain = re.sub(r"<[^>]+>", "", inner).strip()
                if plain in _HEADER_SHORTEN:
                    inner = _HEADER_SHORTEN[plain]
                row = row[:th.start()] + open_tag + inner + th.group(3) + row[th.end():]
            return row
        cells = list(re.finditer(r"(<td(?:\s[^>]*)?>)(.*?)(</td>)", row, flags=re.S))
        for i in range(len(cells) - 1, -1, -1):
            td = cells[i]
            if i in state["keep"]:
                open_tag = add_style(td.group(1), "white-space:nowrap;")
            elif i == state["reason"] and state["min_reason"]:
                open_tag = add_style(td.group(1), f"min-width:{state['min_reason']}px;")
            elif i in state["wrap"] and state["min_wrap"]:
                open_tag = add_style(td.group(1), f"min-width:{state['min_wrap']}px;")
            else:
                open_tag = td.group(1)
            if state["squeeze"]:
                open_tag = squeeze_padding(open_tag)
            if open_tag == td.group(1):
                continue
            row = row[:td.start()] + open_tag + td.group(2) + td.group(3) + row[td.end():]
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


LINE_BANNERS = [
    # (关键词, 底色, 字色, 色块) —— 浅底深字（用户 2026-11-03 定：深色太重，弄浅点）
    ("柚子", "#dbeafe", "#1e40af", "🟦"),
    ("专家", "#ffedd5", "#9a3412", "🟧"),
    ("趋势", "#dcfce7", "#166534", "🟩"),
    ("ruobing", "#ede9fe", "#5b21b6", "🟪"),
    ("核心", "#ede9fe", "#5b21b6", "🟪"),
]


def style_line_banners(html: str) -> str:
    """四线段标题 → 整行浅色横幅（用户 2026-11-03 定：每条线看不清，要一眼知道是谁选的）。
    柚子浅蓝／专家浅橙／趋势浅绿／ruobing核心浅紫，浅底＋同色系深字，加粗大字号。"""
    def repl(m):
        tag, text = m.group(1), m.group(3)
        plain = re.sub(r"<[^>]+>", "", text).strip()
        for key, bg, fg, emoji in LINE_BANNERS:
            if key in plain:
                label = plain if emoji in plain else f"{emoji} {plain}"
                return (f'<{tag} style="background:{bg};color:{fg};font-size:17px;'
                        f'font-weight:bold;padding:9px 14px;margin:20px 0 10px 0;">{label}</{tag}>')
        return m.group(0)

    return re.sub(r"<(h2|h3)(\s[^>]*)?>(.*?)</\1>", repl, html, flags=re.S)


def color_line_cells(html: str) -> str:
    """表格首列若是线别名（柚子/专家/趋势/ruobing核心），整格染成线别色底白字，
    与段头横幅同色系——简介小表里也能一眼对上是谁选的（用户 2026-11-03 定）。"""
    def row_repl(m):
        row = m.group(0)
        cells = list(re.finditer(r"(<td)(\s[^>]*)?>(.*?)(</td>)", row, flags=re.S))
        if not cells:
            return row
        td = cells[0]
        plain = re.sub(r"<[^>]+>", "", td.group(3)).strip()
        for key, bg, fg, emoji in LINE_BANNERS:
            if key in plain and len(plain) <= 10:
                attrs = td.group(2) or ""
                extra = f"background:{bg};color:{fg};font-weight:bold;"
                if 'style="' in attrs:
                    attrs = attrs.replace('style="', f'style="{extra}', 1)
                else:
                    attrs = attrs + f' style="{extra}"'
                new = f"<td{attrs}>{td.group(3)}</td>"
                return row[:td.start()] + new + row[td.end():]
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def _limit_threshold(code: str, name: str) -> float:
    """涨停判定阈值（按板块涨幅限制，取略低于名义值容误差）：
    ST 5%、双创 20%、北交所 30%、主板 10%（口径同独钓：主板≥9.8/双创≥19.7）。"""
    if "ST" in name.upper():
        return 4.8
    if code.startswith(("688", "689", "300", "301")):
        return 19.7
    if code.startswith("920") or (code and code[0] in "48"):
        return 29.7
    return 9.8


def highlight_outrun_rows(html: str) -> str:
    """整行分级突出（用户 2026-11-03 定）：表格同时有「竞价涨幅」列和当前侧涨幅列
    （当前涨幅／今日涨幅／收盘涨幅）时——
    ① 已涨停的行（当前涨幅达到该板块涨停阈值）：整行深红背景＋白字加粗；
    ② 当前涨幅 > 竞价涨幅的行（开盘后继续走强）：整行深蓝背景＋白字加粗
    （原浅黄，用户 22:25 改定深蓝、22:32 嫌 #1e40af 太深调浅到 #4472c4）。
    涨停优先于深蓝。背景同时写到 tr 与每个 td 上（部分邮件客户端不认 tr 背景）。"""
    LIGHT = "background:#4472c4;color:#ffffff;font-weight:bold;"
    DEEP = "background:#d64545;color:#ffffff;font-weight:bold;"
    state = {"a": None, "c": None, "code": None, "name": None}

    def pct(text: str):
        m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text)
        return float(m.group(1)) if m else None

    def add_style(open_tag: str, style: str) -> str:
        if 'style="' in open_tag:
            return open_tag.replace('style="', f'style="{style}', 1)
        return open_tag[:-1] + f' style="{style}">'

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["a"] = next((i for i, h in enumerate(headers) if "竞价涨幅" in h), None)
            state["c"] = next((i for i, h in enumerate(headers)
                                if h in ("当前涨幅", "今日涨幅", "收盘涨幅")), None)
            state["code"] = next((i for i, h in enumerate(headers) if "代码" in h), None)
            state["name"] = next((i for i, h in enumerate(headers) if "名称" in h), None)
            return row
        a, c = state["a"], state["c"]
        if a is None or c is None:
            return row
        cells = list(re.finditer(r"<td(?:\s[^>]*)?>.*?</td>", row, flags=re.S))
        if max(a, c) >= len(cells):
            return row
        texts = [re.sub(r"<[^>]+>", "", cell.group(0)).strip() for cell in cells]
        va, vc = pct(texts[a]), pct(texts[c])
        if vc is None:
            return row
        code = texts[state["code"]] if state["code"] is not None and state["code"] < len(texts) else ""
        if not code:
            # 无代码列时从名称/代码的链接里提取代码（判涨停阈值要用）：
            # 代码的东财网页链接或名称的 Hammerspoon 唤醒链接都带裸代码
            mm = re.search(r"quote\.eastmoney\.com/(?:sh|sz|bj)(\d{6})", row)
            if not mm:
                mm = re.search(r"emjump\?code=(\d{6})", row)
            code = mm.group(1) if mm else ""
        name = texts[state["name"]] if state["name"] is not None and state["name"] < len(texts) else ""
        if vc >= _limit_threshold(code, name) or (va is not None and vc > va):
            style = DEEP if vc >= _limit_threshold(code, name) else LIGHT
            # 深底行：内部链接/彩色 span 的深色字改白，否则在深底上看不清；
            # md 直写的 <a> 没有内联颜色（客户端默认蓝/紫），也要强制改白
            for old in ("color:#1a5fb4", "color:#c0392b", "color:#1e8449",
                        "color:#d35400", "color:#111"):
                row = row.replace(old, "color:#ffffff")
            row = re.sub(r'<a (?![^>]*style=)', '<a style="color:#ffffff;" ', row)
            # 名称（Hammerspoon 唤醒链接）与代码（网页链接）都不是胶囊，
            # 一律白字化，否则深底上看不清（2026-11-04 定版后无按钮豁免）。
            row = re.sub(r'(<a[^>]*style="[^"]*?)color:#[0-9a-fA-F]{3,6}',
                         r"\1color:#ffffff", row)
            row = re.sub(r"(<td(?:\s[^>]*)?>)", lambda mm: add_style(mm.group(1), style), row)
            return re.sub(r"<tr>", f'<tr style="{style}">', row, count=1)
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def style_ma5_cells(html: str) -> str:
    """在 5 日线上的形态格重点突出：「图形形态」列里写明「5日线上」的单元格
    只加粗、不加背景（2026-11-11 用户改定：这类列没必要加背景色，背景色
    只给当前涨幅列——见 shade_gain_cells；此前 2026-11-03 定版的浅绿底
    #dcfce7 就此取消）。整行已是深底（涨停深红/走强深蓝）的本来就已加粗，
    直接跳过。"""
    state = {"form": None}

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["form"] = next((i for i, h in enumerate(headers) if "形态" in h), None)
            return row
        idx = state["form"]
        if idx is None:
            return row
        cells = list(re.finditer(r"(<td(?:\s[^>]*)?>)(.*?)(</td>)", row, flags=re.S))
        if idx >= len(cells):
            return row
        td = cells[idx]
        plain = re.sub(r"<[^>]+>", "", td.group(2))
        if "5日线上" not in plain:
            return row
        open_tag = td.group(1)
        if "background:#d64545" in open_tag or "background:#4472c4" in open_tag:
            return row  # 深底行已白字加粗，无需再动
        if 'style="' in open_tag:
            new_open = open_tag.replace('style="', 'style="font-weight:bold;', 1)
        else:
            new_open = open_tag[:-1] + ' style="font-weight:bold;">'
        return row[:td.start()] + new_open + td.group(2) + td.group(3) + row[td.end():]

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def shade_gain_cells(html: str) -> str:
    """当前涨幅列按涨跌幅分档加底色（用户 2026-11-11 定：背景色都换到当前
    涨幅上边）：目标列按表头精确匹配——涨幅、涨幅（现价）、当前涨幅、
    午间涨幅、收盘涨幅（开盘涨幅/提及时涨幅/竞价涨幅/提及→午间·收盘变化
    都不在内）。取单元格内第一个带符号百分比 x 分档（红涨绿跌、与文字
    着色同系，涨幅越大底色越深）：x≥+7 #f6c6c6；+3≤x<+7 #fadcdc；
    0<x<+3 #fdeeee；x≤−7 #bfe3bf；−7<x≤−3 #d5edd5；−3<x<0 #eaf6ea；
    x=0 或无带符号百分比不加。背景追加到单元格既有 style 末尾（后声明
    生效），只合并 background、不覆盖 nowrap 等。本 pass 在着色类 pass
    之后、highlight_triggered_rows 之前：已触发行的浅红高亮在本 pass
    之后追加 background，会自然盖住本底色（期望行为）。"""
    TARGETS = {"涨幅", "涨幅(现价)", "当前涨幅", "午间涨幅", "收盘涨幅"}

    def norm(h: str) -> str:
        return h.replace("（", "(").replace("）", ")").replace(" ", "")

    def shade(x: float):
        if x >= 7:
            return "#f6c6c6"
        if x >= 3:
            return "#fadcdc"
        if x > 0:
            return "#fdeeee"
        if x <= -7:
            return "#bfe3bf"
        if x <= -3:
            return "#d5edd5"
        if x < 0:
            return "#eaf6ea"
        return None

    def add_bg(open_tag: str, bg: str) -> str:
        m = re.search(r'style="([^"]*)"', open_tag)
        if m:
            cur = m.group(1)
            sep = "" if (not cur or cur.endswith(";")) else ";"
            return open_tag[:m.start(1)] + cur + sep + f"background:{bg};" + open_tag[m.end(1):]
        return open_tag[:-1] + f' style="background:{bg};">'

    state = {"g": None}

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["g"] = next((i for i, h in enumerate(headers) if norm(h) in TARGETS), None)
            return row
        idx = state["g"]
        if idx is None:
            return row
        cells = list(re.finditer(r"(<td(?:\s[^>]*)?>)(.*?)(</td>)", row, flags=re.S))
        if idx >= len(cells):
            return row
        td = cells[idx]
        plain = re.sub(r"<[^>]+>", "", td.group(2))
        pm = re.search(r"([+\-−]\d+(?:\.\d+)?)\s*%", plain)
        if not pm:
            return row
        bg = shade(float(pm.group(1).replace("−", "-")))
        if bg is None:
            return row
        return row[:td.start()] + add_bg(td.group(1), bg) + td.group(2) + td.group(3) + row[td.end():]

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def highlight_triggered_rows(html: str) -> str:
    """已触发行整行高亮（用户 2026-11-11 定：触发的加背景色、一眼看到）：
    任意表格一行中，若某单元格纯文本（strip 后）恰为「已触发」，该行全部
    单元格加浅红粉底 #ffe0e0，「已触发」四字本身再红色加粗。背景追加到
    单元格既有 style 的末尾（同一 style 内后声明的 background 生效），
    只合并 background，不覆盖 nowrap/min-width 等其他 pass 已写的样式；
    本 pass 排在全部表格 pass 最后（outrun 深底、涨幅列分档底色之后），触发
    高亮对已触发行优先。"""
    BG = "background:#ffe0e0;"

    def add_bg(open_tag: str) -> str:
        m = re.search(r'style="([^"]*)"', open_tag)
        if m:
            cur = m.group(1)
            sep = "" if (not cur or cur.endswith(";")) else ";"
            return open_tag[:m.start(1)] + cur + sep + BG + open_tag[m.end(1):]
        return open_tag[:-1] + f' style="{BG}">'

    def row_repl(m):
        row = m.group(0)
        cells = list(re.finditer(r"(<td(?:\s[^>]*)?>)(.*?)(</td>)", row, flags=re.S))
        if not cells:
            return row
        trig = next((i for i, td in enumerate(cells)
                     if re.sub(r"<[^>]+>", "", td.group(2)).strip() == "已触发"), None)
        if trig is None:
            return row
        for i in range(len(cells) - 1, -1, -1):
            td = cells[i]
            inner = td.group(2)
            if i == trig:
                inner = f'<span style="color:#c0392b;font-weight:bold;">{inner}</span>'
            row = row[:td.start()] + add_bg(td.group(1)) + inner + td.group(3) + row[td.end():]
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def fold_reason_cells(html: str) -> str:
    """长理由列折叠（用户 2026-11-11 定，同日两度改版）：名单表的长理由
    列太长、把整表撑宽——格内只留一个 👁（.rsn-eye），全文藏进同格的
    .rsn-store（内联 style="display:none"，任何 CSS 都盖不住），点击
    👁 由 SORT_SNIPPET 的脚本把全文克隆进 body 级浮层 .rsn-pop 弹出来
    看；同时给该表每行的每个单元格加 title＝该行首个命中列的纯文本
    全文，鼠标停在行内任意格上都弹全文提示。初版用 <details> 折叠，
    实测 macOS 11.5.1 老 WebKit 不藏 closed details 的非 summary 内
    容（👁 与全文同时显示），故弃用 details。作用列（2026-11-11 用户
    看图形线稿再定，从只认「一句理由」放宽）：表头含「理由」二字的列
    （一句理由/理由/理由（买点在前）等），或表头恰为「验证点」的列；
    同一表多列命中时逐列都折，行 title 取第一个命中列的文本。「状
    态」「口径」「说明」列不在范围、不折。【2026-11-18 用户定：表头
    恰为「备注」的列同理由列一并折叠——提及回测的备注列逐次罗列后
    续出现场次、长文撑表，改 👁 浮层（选股报告同款）。】纯呈现层：md 源稿
    不变，理由原文（含股票链接与着色）原样存进 .rsn-store，弹窗内链
    接照常可点。点 👁 不许触发整行跳股：脚本的捕获阶段监听先行
    stopPropagation，行点击 handler 另有 .rsn 守卫双保险。本 pass 排
    在全部内容 pass 最后（结论框之前），包的是定稿内容，后续 pass
    不再碰表格单元格。
    注意：title 全文不截断——理由多长就弹多长，正是「不用细看整列、
    悬停即见全文」的本意。"""
    state = {"cols": [], "title_col": None}

    def is_fold_header(h: str) -> bool:
        return "理由" in h or h == "验证点" or h == "备注"

    def plain_of(inner: str) -> str:
        t = re.sub(r"<br\s*/?>", " ", inner)
        t = re.sub(r"<[^>]+>", "", t)
        # 先反转义回纯文本（&amp; 最后处理防二次转义），再按下行属性转义
        t = (t.replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&#39;", "'")
              .replace("&amp;", "&"))
        return re.sub(r"\s+", " ", t).strip()

    def esc_attr(t: str) -> str:
        return (t.replace("&", "&amp;").replace('"', "&quot;")
                 .replace("<", "&lt;").replace(">", "&gt;"))

    def narrow_fold_col(open_tag: str) -> str:
        """折叠列格内只剩 👁：nowrap_short_columns 先前给理由列加的
        min-width 保底（160/120px）纯属浪费（2026-11-16 用户看截图点名
        「这个列长有点浪费」）——去掉 min-width 并钉 width:1%，列宽只剩
        表头文字＋👁 的宽度；其他样式（底色等）原样保留。"""
        if 'style="' in open_tag:
            new = re.sub(r"min-width:\d+px;", "", open_tag)
            return new.replace('style="', 'style="width:1%;', 1)
        return open_tag[:-1] + ' style="width:1%;">'

    def row_repl(m):
        row = m.group(0)
        if "<th" in row:
            headers = [re.sub(r"<[^>]+>", "", h).strip()
                       for h in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", row, flags=re.S)]
            state["cols"] = [i for i, h in enumerate(headers) if is_fold_header(h)]
            state["title_col"] = state["cols"][0] if state["cols"] else None
            if state["cols"]:
                ths = list(re.finditer(r"(<th(?:\s[^>]*)?>)(.*?)(</th>)", row, flags=re.S))
                for i in range(len(ths) - 1, -1, -1):
                    if i in state["cols"]:
                        th = ths[i]
                        row = (row[:th.start()] + narrow_fold_col(th.group(1))
                               + th.group(2) + th.group(3) + row[th.end():])
            return row
        cols = state["cols"]
        if not cols:
            return row
        cells = list(re.finditer(r"(<td(?:\s[^>]*)?>)(.*?)(</td>)", row, flags=re.S))
        tcol = state["title_col"]
        if tcol is None or tcol >= len(cells):
            return row
        title = esc_attr(plain_of(cells[tcol].group(2)))
        fold = {i for i in cols if i < len(cells)}
        for i in range(len(cells) - 1, -1, -1):
            td = cells[i]
            open_tag, inner = td.group(1), td.group(2)
            if i in fold and plain_of(inner):
                inner = ('<span class="rsn rsn-eye">👁</span>'
                         '<div class="rsn rsn-store" style="display:none">'
                         f'{inner}</div>')
                open_tag = narrow_fold_col(open_tag)
            if "title=" not in open_tag:
                open_tag = open_tag[:-1] + f' title="{title}">'
            row = row[:td.start()] + open_tag + inner + td.group(3) + row[td.end():]
        return row

    return re.sub(r"<tr>.*?</tr>", row_repl, html, flags=re.S)


def linkify_prose_names(html: str) -> str:
    """名称词典链接（用户 2026-11-04 晚定：凡提到股票名称就复用链接规则）：
    正文句子、没有代码列的表格里只出现名称时，用同目录 stock_names.json
    （全市场名录：10-22 全市场表＋每日竞价快照补充）查代码，给名称挂
    经典版跳转链接。已成对挂上的链接、标签与样式块不动；只处理纯文本段。
    名录缺失就原样返回，不阻断转换。"""
    try:
        name2code = json.loads(
            (Path(__file__).parent / "stock_names.json").read_text(encoding="utf-8"))
    except Exception:
        return html
    # 通用词与公司名撞车的排除名单（散文里多为通用义，挂上会误导）：
    # 「机器人」多指行业（≠300024 机器人）、「新产业」多指新产业逻辑（≠300832 新产业）
    stoplist = {"机器人", "新产业"}
    plain = re.sub(r"<[^>]+>", "", html)
    hits = sorted({n for n in name2code
                   if len(n) >= 3 and n not in stoplist and n in plain},
                  key=len, reverse=True)
    if not hits:
        return html
    pat = re.compile("|".join(re.escape(n) for n in hits))

    def repl(m):
        name = m.group(0)
        return (f'<a href="hammerspoon://emjump?code={name2code[name]}" '
                f'target="_blank" style="color:#1a5fb4;text-decoration:none;">{name}</a>')

    parts = re.split(r"(<a\b[^>]*>.*?</a>|<style.*?</style>|<[^>]+>)",
                     html, flags=re.S)
    return "".join(p if p.startswith("<") else pat.sub(repl, p) for p in parts)


# 附件页表格点击排序（2026-11-05 用户问后加）：整页布局才注入；点表头按该列升/降序，
# 数字列按数值（金额自动换算万/亿），其余按文本。邮箱正文里脚本会被邮箱剥掉，无副作用。
SORT_SNIPPET = """
<style>th[data-sortable]{cursor:pointer}th[data-sortable]:hover{background:#dbe7f7}
tbody tr:hover{filter:brightness(1.15)}tbody tr:hover td{background-color:rgba(255,183,28,.38)!important}tbody tr:hover td:first-child{box-shadow:inset 5px 0 0 #f59e0b}tbody tr[data-jump]{cursor:pointer}
.rsn-eye{cursor:pointer;font-size:17px;line-height:1.25}</style>
<script>
function __cellNum(td){
  if(!td) return null;
  var t=td.textContent.replace(/,/g,'').trim();
  if(t===''||t==='未核'||t==='—'||t==='-') return null;
  var m=t.match(/([+-]?[0-9]+(?:\\.[0-9]+)?)\\s*亿/); if(m) return parseFloat(m[1])*1e8;
  m=t.match(/([+-]?[0-9]+(?:\\.[0-9]+)?)\\s*万/); if(m) return parseFloat(m[1])*1e4;
  if(t.indexOf('%')>=0){ var all=t.match(/[+-]?[0-9]+(?:\\.[0-9]+)?\\s*%/g);
    if(all) return parseFloat(all[all.length-1]); }
  m=t.match(/[+-]?[0-9]+(?:\\.[0-9]+)?/); if(m) return parseFloat(m[0]);
  return t;
}
function __formTier(td){
  if(!td) return 2;
  var t=td.textContent.trim();
  if(t.indexOf('形态好')===0) return 0;
  if(t.indexOf('形态一般')===0) return 1;
  return 2;
}
function __sortBy(tb, spec){
  var body=tb.querySelector('tbody'); if(!body) return;
  var rows=Array.prototype.slice.call(body.querySelectorAll('tr'));
  rows.sort(function(a,b){
    for(var k=0;k<spec.length;k++){
      var idx=spec[k][0], kind=spec[k][1], va, vb, c=0;
      if(kind==='tier'){ va=__formTier(a.children[idx]); vb=__formTier(b.children[idx]); c=va-vb; }
      else if(__cellNum(a.children[idx])===null||__cellNum(b.children[idx])===null){
        var na=__cellNum(a.children[idx])===null, nb=__cellNum(b.children[idx])===null;
        if(na&&nb) continue; return na?1:-1; }
      else { va=__cellNum(a.children[idx]); vb=__cellNum(b.children[idx]);
        if(typeof va==='number'&&typeof vb==='number') c=va-vb; else c=String(va).localeCompare(String(vb),'zh');
        if(kind==='desc') c=-c; }
      if(c!==0) return c;
    }
    return 0;
  });
  rows.forEach(function(r){body.appendChild(r);});
}
document.querySelectorAll('table').forEach(function(tb){
  var ths=tb.querySelectorAll('thead th');
  var heads=Array.prototype.map.call(ths,function(x){return x.textContent.trim();});
  ths.forEach(function(th,i){
    th.setAttribute('data-sortable','1'); th.title='点击按此列排序';
    th.addEventListener('click',function(){
      var dir=th.getAttribute('data-dir')==='asc'?'desc':'asc';
      ths.forEach(function(x){x.removeAttribute('data-dir'); x.textContent=x.textContent.replace(/ [▲▼]$/,'');});
      th.setAttribute('data-dir',dir); th.textContent=th.textContent+' '+(dir==='asc'?'\\u25B2':'\\u25BC');
      __sortBy(tb,[[i,dir]]);
    });
  });
  // 默认排序（用户 2026-11-05 23:11 改定）：打开即按「竞价额」降序；
  // 没有竞价额列的表，依次用「当前涨幅」「提后变化」「涨幅」降序。
  var iAmt=heads.indexOf('竞价额'), iNow=heads.indexOf('当前涨幅'), iChg=heads.indexOf('涨幅');
  var iAft=heads.indexOf('提后变化');
  var iDef=iAmt>=0?iAmt:(iNow>=0?iNow:(iAft>=0?iAft:iChg));
  if(iDef>=0){
    __sortBy(tb,[[iDef,'desc']]);
    var th=ths[iDef];
    th.setAttribute('data-dir','desc'); th.textContent=th.textContent+' \\u25BC';
  }
  // 整行点击唤醒（用户 2026-11-05 要）：行内有经典版跳转链接时，点本行任意
  // 空白处都跳经典版；点名称链接本身走默认、点代码的网页链接仍开网页。
  tb.querySelectorAll('tbody tr').forEach(function(tr){
    var link=tr.querySelector('a[href^="hammerspoon://"]');
    if(!link) return;
    tr.setAttribute('data-jump','1'); tr.title='点击本行任意处跳经典版个股';
    tr.addEventListener('click',function(e){
      if(e.target.closest('a')) return;
      if(e.target.closest('.rsn')) return;
      window.location.href=link.getAttribute('href');
    });
  });
});
// 一句理由弹窗（2026-11-11 改版）：<details> 在 macOS 11.5 老 WebKit 里藏不住
// 全文，改成格内只留 👁（.rsn-eye），全文藏同格 .rsn-store（内联 display:none）。
// 点 👁 把全文克隆进 body 级浮层 .rsn-pop 显示；再点同一 👁、点浮层外任意处、
// 按 Esc 关闭。捕获阶段监听先行：点 👁 与点浮层都 stopPropagation，不触发整行
// 跳股；浮层内链接照常可点（走原跳股逻辑，点后关浮层）。
(function(){
  var pop=null, curEye=null;
  function hidePop(){ if(pop) pop.style.display='none'; curEye=null; }
  function ensurePop(){
    if(pop) return pop;
    pop=document.createElement('div');
    pop.className='rsn rsn-pop';
    pop.setAttribute('style','position:fixed;display:none;background:#fff;border:1px solid #d9d9d9;border-radius:10px;box-shadow:0 8px 30px rgba(0,0,0,.28);padding:14px 16px;max-width:480px;max-height:60vh;overflow:auto;z-index:99999;font-size:17px;line-height:1.75;color:#222;word-break:break-word;');
    document.body.appendChild(pop);
    return pop;
  }
  document.addEventListener('click',function(e){
    var eye=(e.target&&e.target.closest)?e.target.closest('.rsn-eye'):null;
    if(eye){
      e.stopPropagation();
      if(curEye===eye&&pop&&pop.style.display!=='none'){ hidePop(); return; }
      var store=eye.parentNode?eye.parentNode.querySelector('.rsn-store'):null;
      if(!store) return;
      var p=ensurePop();
      p.innerHTML=store.innerHTML;
      p.style.display='block';
      var vw=window.innerWidth||document.documentElement.clientWidth;
      var vh=window.innerHeight||document.documentElement.clientHeight;
      var x=e.clientX+14, y=e.clientY+14;
      if(x+492>vw) x=Math.max(8,vw-492);
      p.style.left=x+'px'; p.style.top=y+'px';
      var h=p.offsetHeight;
      if(y+h>vh-8) p.style.top=Math.max(8,vh-h-8)+'px';
      curEye=eye;
      return;
    }
    if(pop&&pop.style.display!=='none'){
      if(e.target&&e.target.closest&&e.target.closest('.rsn-pop')){
        e.stopPropagation();
        if(e.target.closest('a')) hidePop();
        return;
      }
      hidePop();
    }
  },true);
  document.addEventListener('keydown',function(e){
    if(e.key==='Escape'||e.keyCode===27) hidePop();
  });
})();
</script>
"""


_SEP_CELL = re.compile(r"^:?-{3,}:?$")


def normalize_table_separators(md):
    """分隔行格数与表头不一致时 python-markdown 会把整张表当普通段落输出
    （2026-11-06 盘中放量筛选样例实测踩坑：表头 12 格、分隔行 11 格，
    邮件正文整表变纯文本）。转换前把分隔行按上一行表头的格数重写。"""
    lines = md.split("\n")
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not (s.startswith("|") and s.endswith("|")):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells or not all(_SEP_CELL.match(c) for c in cells):
            continue
        for j in range(i - 1, -1, -1):
            prev = lines[j].strip()
            if not prev:
                continue
            if prev.startswith("|") and prev.endswith("|"):
                n = len(prev.strip("|").split("|"))
                if n != len(cells):
                    lines[i] = "|" + "---|" * n
            break
    return "\n".join(lines)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    with open(src, encoding="utf-8") as fh:
        md = fh.read()
    md = normalize_table_separators(md)
    md = apply_highlight(md)
    html = markdown.markdown(md, extensions=["tables", "sane_lists"])
    html = inline_styles(html)
    html = linkify_prose_codes(html)
    html = linkify_codes(html)
    # 名称词典兜底必须最后跑：先让成对路径（散文对/表格对）把名称＋代码挂全，
    # 词典只补剩下裸提的名称；若它先跑，表格名称格会被抢先挂上单链接，
    # linkify_codes 见格内已有 <a> 就整行跳过，代码格的网页链接会丢。
    html = linkify_prose_names(html)
    html = fix_gain_diff_pct(html)
    html = emphasize_table_columns(html)
    html = nowrap_short_columns(html)
    html = style_line_banners(html)
    html = color_line_cells(html)
    html = highlight_outrun_rows(html)
    html = style_ma5_cells(html)
    html = shade_gain_cells(html)
    html = highlight_triggered_rows(html)
    html = fold_reason_cells(html)
    html = conclusion_box(html)
    # 布局两种（用户 2026-11-03 定）：默认＝邮件正文（不居中、全宽左对齐），所有任务统一；
    # 附件/整页报告才用居中版心，转换时显式设 MD_HTML_LAYOUT=page
    import os
    if os.environ.get("MD_HTML_LAYOUT") == "page":
        wrap_style = ('font-family:\'Noto Sans CJK SC\',\'PingFang SC\',\'Microsoft YaHei\',sans-serif;'
                      'font-size:16px;line-height:1.75;color:#222;max-width:1600px;margin:0 auto;padding:18px 24px;')
    else:
        wrap_style = ('font-family:\'Noto Sans CJK SC\',\'PingFang SC\',\'Microsoft YaHei\',sans-serif;'
                      'font-size:16px;line-height:1.75;color:#222;padding:6px 4px;')
    # 悬停/整行点击/排序脚本两种布局都注入（2026-11-06 改）：正文版以前不带，
    # 在本地报告服务里打开正文时就没悬停、点行内空白不跳、只能点股票名；
    # 邮件客户端会自己剥掉脚本，对邮件本身无副作用。
    html += SORT_SNIPPET
    wrapped = f'<div style="{wrap_style}">' + html + "</div>"
    with open(dst, "w", encoding="utf-8") as fh:
        fh.write(wrapped)
    print("written", dst)

if __name__ == "__main__":
    main()
