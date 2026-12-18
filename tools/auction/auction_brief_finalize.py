#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""竞价简版定稿器 v2（2026-11-20 重建·现场判定版）。

旧版（2026-11-16）依赖预判定骨架＋填字单 JSON，预判定停用后失效。本版与
auction_brief_skeleton.py v2 配套：执行体在骨架稿上删行/移行/填 ⟦⟧ 标记，
另存为 auction-brief-filled-<日期>.md，本脚本机械完成定稿：

  1) 截取 <<<DRAFT>>> 之后的成稿部分（骨架头部速览/候选池不进成稿）；
  2) 硬校验（任一不过 exit 3，执行体回退手工组装）：
     - 残留 ⟦⟧ / 【核对 / 待填标记；
     - 【staging-20261126·观察取消】段序与表头列集（正式 7 列含线别，题材/概念合并；旧 8 列兼容）；简版不再有观察表，
       填好稿若残留「## 观察」段直接忽略不校验、不输出；
     - 正式名单跨线零重合（正式表内同名只一行＝查重、线别合法）；
     - 每只正式理由含「买点：」与「不买：跌破」；
     - 竞价涨幅 ≥+5% 进正式须有「强依据：」标记；
     - 剔 ST（base_info）、竞价价低于 5 日线（竞价口径）不进正式、
       已封板不进正式；
     - 机械格（涨幅（现价）/竞价较昨日/连涨天数）与字段表逐格对平，
       字段表外的新增名按快照/prep/主档现场补算同口径字段再验；
  3) 自检行自动生成（跨线重合只数＋「买点：」齐全数）；
  4) 转 HTML（md_to_html_email.py 定版命令）；
  5) 生成 muse-codes-<日期>.txt（正式名单代码逗号分隔单行；正式为空不生成）；
  6) 发送简版邮件（send_raw.py 组装 .eml、附带 muse-codes 附件——2026-11-24
     用户定：原随 10:02 全版邮件附带，全版停发后改挂简版；--dry-run 时只
     校验+转换+生成 codes，不发送，成稿 md/html 写到 --out 指定路径或默认落盘名）。

用法：python3 auction_brief_finalize.py --date 2026-11-20 [--filled <填好稿>]
      [--dir <hidden_files>] [--dry-run]
"""
import argparse, json, os, re, subprocess, sys

WS = os.path.expanduser("~/workspace")
HF_DEFAULT = os.path.join(WS, "goals/goal/hidden_files")
MD_DIR = os.path.join(WS, "market-data")
LINES = ["柚子", "专家", "趋势_归因", "趋势_乌江", "ruobing核心"]  # 2026-12-08 起裸「趋势」线别非法、硬拦
FORMAL_HEADER = ["名称", "题材", "涨幅（现价）", "竞价较昨日", "连涨天数", "线别", "一句理由"]
FORMAL_HEADER_OLD8 = ["名称", "题材", "概念", "涨幅（现价）", "竞价较昨日", "连涨天数", "线别", "一句理由"]  # 2026-12-18 题材/概念合并前旧填好稿兼容
# 2026-12-18 用户定：成稿正式表加「量比」列（腾讯 f[49]，定稿时机械注入，
# 骨架/填好稿仍 8 列不增执行体负担；竞价时点取不到写未核，不许旧口径兜底）
OUT_HEADER = ["名称", "题材", "涨幅（现价）", "竞价较昨日", "连涨天数", "量比", "股东", "线别", "一句理由"]  # 股东 2026-12-18 定查本地池；题材/概念同日合并一列「题材/概念」（填好稿 7 列，旧 8 列定稿兼容合并）
WATCH_HEADER = FORMAL_HEADER
GMAIL_ACCOUNT = "811dc851190c455c8d3770411a262be4"
CONVERT = [os.path.join(WS, "pdf-tools/venv/bin/python"),
           os.path.join(WS, "pdf-tools/md_to_html_email.py")]


def board_limit(code):
    if code.startswith(("300", "301", "688", "689")):
        return 19.6
    if code.startswith(("92", "4", "8")):
        return 29.4
    return 9.8


def fmt_vol(ratio):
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


def parse_tables_in(section_text):
    """段内全部表格行 → (header, [cells,...])；无表返回 (None, [])。

    按整段扫描所有 | 开头行（首行表头、分隔行跳过、余皆数据行），不按空行
    切块——游离在表格之外的 | 行也算数据行参与校验，防执行体把行写到
    表格外被静默当作注记透传（2026-11-20 试跑实测漏洞）。"""
    header, rows = None, []
    for ln in section_text.splitlines():
        if not ln.startswith("|"):
            continue
        if re.match(r"^\|[\s:|-]+\|$", ln.strip()):
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if header is None:
            header = cells
        elif len(cells) == len(header):
            rows.append(cells)
        else:
            rows.append(cells)  # 列数不对也收下，交由行校验报错
    return header, rows


def split_sections(text):
    secs, cur, buf = {}, None, []
    for ln in text.splitlines():
        if ln.startswith("## "):
            if cur is not None:
                secs[cur] = "\n".join(buf)
            cur, buf = ln[3:].strip(), []
        elif cur is not None:
            buf.append(ln)
    if cur is not None:
        secs[cur] = "\n".join(buf)
    return secs


def first_para(section_text):
    for ln in section_text.splitlines():
        if ln.strip():
            return ln.strip()
    return ""


class Resolver:
    """字段表优先；表外名按快照/prep/base_info/主档现场补算（同骨架口径）。"""

    def __init__(self, date, d):
        self.date, self.dir = date, d
        f = load_json(os.path.join(d, f"auction-brief-fields-{date}.json"), {}) or {}
        self.by_code = f.get("by_code", {})
        self.by_name = f.get("by_name", {})
        self.base_info = load_json(os.path.join(MD_DIR, "base_info.json"), {}) or {}
        self.name2code = {}
        for code, b in self.base_info.items():
            if b.get("name"):
                self.name2code.setdefault(b["name"].replace(" ", ""), code)
        snap = load_json(os.path.join(d, f"auction-snapshot-{date}.json"), []) or []
        self.snap = {r["code"]: r for r in snap if isinstance(r, dict) and "code" in r}
        for code, r in self.snap.items():
            self.name2code.setdefault((r.get("name") or "").replace(" ", ""), code)
        prep = load_json(os.path.join(d, f"auction-prep-{date}.json"), {}) or {}
        self.prep_c = prep.get("candidates", {}) or {}
        prev_dates = sorted(fn[17:-5] for fn in os.listdir(d)
                            if fn.startswith("auction-snapshot-") and fn.endswith(".json")
                            and fn[17:-5] < date)
        self.prev_amt = {}
        if prev_dates:
            prev = load_json(os.path.join(d, f"auction-snapshot-{prev_dates[-1]}.json"), []) or []
            self.prev_amt = {r["code"]: float(r.get("amount") or 0)
                             for r in prev if isinstance(r, dict)}

    def get(self, name):
        code = self.by_name.get(name) or self.name2code.get(name.replace(" ", ""))
        if not code:
            return None
        if code in self.by_code:
            return self.by_code[code]
        s = self.snap.get(code)
        if not s:
            return None
        try:
            price = float(s.get("open") or s.get("trade") or 0)
            prev_close = float(s.get("settlement") or 0)
            amt = float(s.get("amount") or 0)
            trd = float(s.get("trade") or 0)
        except (TypeError, ValueError):
            return None
        # 无竞价成交行（trade=0/amount=0）open 残留昨日值，一律无效（2026-11-24 教训）
        if price <= 0 or prev_close <= 0 or trd <= 0 or amt <= 0:
            return None
        chg = (price / prev_close - 1) * 100
        pa = self.prev_amt.get(code)
        vr = (amt / pa - 1) if pa and amt > 0 else None
        raw = load_json(os.path.join(MD_DIR, "qfq5y", f"{code}.json"), []) or []
        bars = [b for b in raw if b.get("date", "") < self.date]
        closes = [b["close"] for b in bars]
        streak = 0
        for i in range(len(closes) - 1, 0, -1):
            if closes[i] > closes[i - 1]:
                streak += 1
            else:
                break
        streak += 1 if chg > 0 else 0
        ma5 = (sum(closes[-4:]) + price) / 5 if len(closes) >= 4 else None
        bi = self.base_info.get(code, {}) or {}
        rec = {"code": code, "name": name, "price": price, "chg": chg,
               "amt": amt / 1e8, "vr": vr, "streak": streak, "ma5_auc": ma5,
               "is_st": bool(bi.get("st")) or "ST" in name}
        self.by_code[code] = rec
        return rec


def check_mech_cells(cells, rec, errors, tag):
    """机械格对平（7 列合并版）：涨幅（现价）idx2、竞价较昨日 idx3、连涨 idx4。"""
    m = re.match(r"^([+-]\d+\.\d+)%（([\d.]+)）$", cells[2])
    if not m:
        errors.append(f"{tag}：涨幅（现价）格式不对「{cells[2]}」")
    else:
        if abs(float(m.group(1)) - rec["chg"]) > 0.011 or abs(float(m.group(2)) - rec["price"]) > 0.011:
            errors.append(f"{tag}：涨幅（现价）与字段表不符「{cells[2]}」≠ {rec['chg']:+.2f}%（{rec['price']:.2f}）")
    want_vol = fmt_vol(rec.get("vr"))
    if cells[3].replace("=", "") != want_vol.replace("=", ""):
        errors.append(f"{tag}：竞价较昨日与字段表不符「{cells[3]}」≠「{want_vol}」")
    try:
        if int(cells[4]) != int(rec["streak"]):
            errors.append(f"{tag}：连涨天数与字段表不符「{cells[4]}」≠ {rec['streak']}")
    except Exception:
        errors.append(f"{tag}：连涨天数格式不对「{cells[4]}」")


def main():
    ap = argparse.ArgumentParser(description="竞价简版定稿器 v2（现场判定版）")
    ap.add_argument("--date", required=True)
    ap.add_argument("--filled", default=None)
    ap.add_argument("--dir", default=HF_DEFAULT)
    ap.add_argument("--out", default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    date, d = a.date, a.dir

    filled_path = a.filled or os.path.join(d, f"auction-brief-filled-{date}.md")
    if not os.path.exists(filled_path):
        filled_path = os.path.join(d, f"auction-brief-skeleton-{date}.md")
    if not os.path.exists(filled_path):
        print(json.dumps({"ok": False, "exit": 2, "error": f"填好稿不存在：{filled_path}"},
                         ensure_ascii=False))
        return 2
    text = open(filled_path, encoding="utf-8").read()
    # 按独占一行的 DRAFT 标记切分（取最后一个）：执行体保留骨架头部另存时，
    # 说明文字里的行内提及不许冒充标记行
    _lines = text.splitlines()
    _marks = [i for i, ln in enumerate(_lines) if ln.strip() == "<<<DRAFT>>>"]
    if _marks:
        text = "\n".join(_lines[_marks[-1] + 1:])
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    # staging-20261126：骨架预裁/过闸标记为判定辅助，定稿时自动剥离
    text = re.sub(r"【闸：[^】]*】", "", text)
    text = re.sub(r"【预裁：[^】]*】", "", text)

    errors = []
    for mark in ("⟦", "⟧", "【核对", "待填"):
        if mark in text:
            bad = [x.strip() for x in text.splitlines() if mark in x][:5]
            errors.append(f"残留标记 {mark}：{' / '.join(bad)}")
    if errors:
        print(json.dumps({"ok": False, "exit": 3, "errors": errors}, ensure_ascii=False))
        return 3

    secs = split_sections(text)
    order = ["一句话结论", "四线正式名单", "下一观察点"]  # staging-20261126 观察取消
    for sname in order:
        if sname not in secs:
            errors.append(f"缺段：{sname}")
    if errors:
        print(json.dumps({"ok": False, "exit": 3, "errors": errors}, ensure_ascii=False))
        return 3
    conclusion = first_para(secs["一句话结论"])
    if not conclusion:
        errors.append("一句话结论为空")
    next_point = first_para(secs["下一观察点"])
    if not next_point:
        errors.append("下一观察点为空")

    res = Resolver(date, d)
    # ---- 正式名单 ----
    f_header, f_rows = parse_tables_in(secs["四线正式名单"])
    formal = []
    if f_header is not None:
        if f_header not in (FORMAL_HEADER, FORMAL_HEADER_OLD8):
            errors.append(f"正式表头列集不对：{f_header}")
        seen = {}
        for cells in f_rows:
            if f_header == FORMAL_HEADER_OLD8 and len(cells) == 8:
                # 旧 8 列填好稿：题材/概念先合并成 7 列再走现行校验
                try:
                    sys.path.insert(0, os.path.join(WS, "quant-tools"))
                    from market_data import theme_label as _tl
                except Exception:
                    _tl = lambda t, c: t or c or "—"
                cells = [cells[0], _tl(cells[1], cells[2])] + cells[3:]
            if len(cells) != 7:
                errors.append(f"正式行列数不对：{cells[0] if cells else '?'}")
                continue
            name, line, reason = cells[0], cells[5], cells[6]
            tag = f"正式·{name}"
            if name in seen:
                errors.append(f"{tag}：正式名单同名重复（跨线零重合不过）")
                continue
            seen[name] = line
            if line not in LINES:
                errors.append(f"{tag}：线别非法「{line}」")
            rec = res.get(name)
            if rec is None:
                errors.append(f"{tag}：字段表与快照均无此名，无法校验")
                continue
            if rec.get("is_st"):
                errors.append(f"{tag}：ST 票不进名单")
            if rec["chg"] >= board_limit(rec["code"]):
                errors.append(f"{tag}：已封板不进正式")
            if rec.get("ma5_auc") is not None and rec["price"] < rec["ma5_auc"] - 0.005:
                errors.append(f"{tag}：竞价价 {rec['price']:.2f} 低于 5 日线 {rec['ma5_auc']:.2f}（名单下限）")
            check_mech_cells(cells, rec, errors, tag)
            if "买点：" not in reason:
                errors.append(f"{tag}：理由缺「买点：」")
            if "不买：跌破" not in reason:
                errors.append(f"{tag}：理由缺「不买：跌破」")
            if rec["chg"] >= 5 and "强依据：" not in reason:
                errors.append(f"{tag}：竞价涨幅 ≥+5% 进正式缺「强依据：」标记")
            formal.append((cells, rec))
    # 自检与线别说明（正式段内表格之外的非空行）
    note_lines = []
    in_formal = secs["四线正式名单"]
    for ln in in_formal.splitlines():
        s = ln.strip()
        if s and not s.startswith("|"):
            note_lines.append(s)
    watch = []  # staging-20261126：观察已取消，不校验不输出
    if errors:
        print(json.dumps({"ok": False, "exit": 3, "errors": errors}, ensure_ascii=False))
        return 3

    # ---- 组装成稿 ----
    n_buy = sum(1 for c, _r in formal if "买点：" in c[6])
    self_check = (f"自检：正式名单跨线重合 0 只（目标 0）；"
                  f"「买点：」{n_buy}/{len(formal)} 只齐全。")
    _snap_p = os.path.join(d, f"auction-snapshot-{date}.json")
    import time as _t
    # 2026-11-27 修：落盘戳钉死 Asia/Shanghai 换算，不随运行环境 TZ 漂移
    from datetime import datetime as _dt2
    from zoneinfo import ZoneInfo as _ZI2
    _stamp = (_dt2.fromtimestamp(os.path.getmtime(_snap_p), _ZI2("Asia/Shanghai")).strftime("%H:%M:%S")
              if os.path.exists(_snap_p) else "?")
    out = [f"# 集中竞价选股-{date}（简版）", "",
           f"> 竞价快照：09:25 定格（落盘 {_stamp}）", "",
           "## 一句话结论", "", conclusion, "",
           "## 四线正式名单", ""]
    if formal:
        try:
            sys.path.insert(0, os.path.join(WS, "quant-tools"))
            from intraday_buckets import fetch_liangbi
            _lb = fetch_liangbi([rec["code"] for _c, rec in formal])
        except Exception:
            _lb = {}
        try:
            from market_data import holder_label
        except Exception:
            holder_label = lambda _c: "未核"
        out.append("| " + " | ".join(OUT_HEADER) + " |")
        out.append("|" + "---|" * len(OUT_HEADER))
        for cells, rec in formal:
            lb = _lb.get(rec["code"])
            lb_s = f"{lb:.2f}" if lb else "未核"
            out.append("| " + " | ".join(cells[:5] + [lb_s, holder_label(rec["code"])] + cells[5:]) + " |")
    else:
        out.append("无")
    out.append("")
    out.append(self_check)
    kept_notes = [x for x in note_lines if not x.startswith("自检：")]
    if kept_notes:
        out.append("")
        out.extend(kept_notes)
    # staging-20261126：成稿不再输出观察段
    out += ["", "## 下一观察点", "", next_point, ""]
    final_md = "\n".join(out)

    out_path = a.out or os.path.join(d, f"集中竞价选股-{date}（简版）.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(final_md)
    html_path = out_path[:-3] + ".html" if out_path.endswith(".md") else out_path + ".html"
    cp = subprocess.run(CONVERT + [out_path, html_path], capture_output=True, text=True)
    if cp.returncode != 0 or not os.path.exists(html_path):
        print(json.dumps({"ok": False, "exit": 3,
                          "errors": [f"HTML 转换失败：{cp.stderr[-500:]}"]},
                         ensure_ascii=False))
        return 3
    codes_path = None
    if formal:
        codes_path = os.path.join(d, f"muse-codes-{date}.txt")
        with open(codes_path, "w", encoding="utf-8") as f:
            f.write(",".join(rec["code"] for _c, rec in formal))
    sent = False
    if not a.dry_run:
        # 2026-11-24 起：简版改走 send_raw.py 并附带 muse-codes 附件
        # （原 10:02 全版邮件附带；全版停发后用户定改挂简版）。
        cmd = ["python3", os.path.join(WS, "quant-tools/send_raw.py"),
               "--subject", f"集中竞价选股-{date}（简版）", "--html", html_path,
               "--to", "you@example.com"]
        if codes_path:
            cmd += ["--attach", codes_path]
        sp = subprocess.run(cmd, capture_output=True, text=True)
        if sp.returncode == 3:
            sent = True  # 发送防重：今日同主题已发，按已发送处理
        elif sp.returncode != 0:
            print(json.dumps({"ok": False, "exit": 3,
                              "errors": [f"发送失败：{sp.stderr[-500:] or sp.stdout[-500:]}"]},
                             ensure_ascii=False))
            return 3
        sent = True
    print(json.dumps({
        "ok": True, "md": out_path, "html": html_path, "sent": sent,
        "formal": len(formal), "watch": len(watch),
        "formal_names": [c[0] for c, _r in formal],
        "muse_codes": codes_path,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
