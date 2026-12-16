#!/usr/bin/env python3
"""筛选器系一条龙交付脚本（2026-11-08 建，替代六趟 agent 任务的人工拼装环节）。

覆盖六种模式：
  竞价放量筛选器五趟：--mode 0936|0950|1005|1040|1110
    跑 auction_vol_screen.py（口径固化在该脚本内，本脚本不改参数）
    → 解析完整表组装正文简要 md（结论行＋高亮计数＋大额/小额各按竞价额
      降序前 5 只小表，列序按 2026-11-06 定版）
    → 完整 md 转 page 版 HTML 作附件、简要 md 转正文版 HTML
  成交放量筛选器：--mode 1100
    跑 intraday_vol_screen.py --label 11:00（脚本自带 --out/--brief-out）
    → 完整 md 转 -完整版.html（page）、简要 md 转 -简要.html（正文版）

落盘目录/文件名与现行 agent 版完全一致（默认 hidden_files）：
  竞价：竞价放量筛选器-<日期>[-<HHMM>].md/.html、竞价放量筛选器-<日期>[-<HHMM>]-简要.md/.html
  盘中：盘中放量筛选-<日期>-1100.md、盘中放量筛选-<日期>-1100-简要.md、
        盘中放量筛选-<日期>-1100-简要.html、盘中放量筛选-<日期>-1100-完整版.html

发送：本脚本不实现发送。deliver() 为函数桩（主题/简要md/完整md/收件人），
后续统一接 send_report.py；--send 时仅登记待发送并在状态行注明未发送。
主题：竞价＝「竞价放量筛选器 <日期> <HH:MM>」；盘中＝「成交放量筛选器 · <日期> 11:00」。
失败口径与现行任务一致：竞价快照缺失 exit 2 且只打印一行状态，严禁用盘中
数据冒充竞价数据。--out-dir 可改落盘目录（对拍验证用，不影响输入读取）。
"""
import argparse, json, os, re, subprocess, sys
from pathlib import Path

WS = Path.home() / "workspace"
HF = WS / "goals/goal/hidden_files"
QT = WS / "quant-tools"
CONV_PY = WS / "pdf-tools/venv/bin/python"
CONV = WS / "pdf-tools/md_to_html_email.py"
TO = "you@example.com"

AUCTION_MODES = {"0936": "09:36", "0950": "09:50", "1005": "10:05",
                 "1040": "10:40", "1110": "11:10"}


def limit_threshold(code, name):
    """涨停阈值，与转换器 md_to_html_email._limit_threshold 同口径。"""
    if "ST" in name.upper():
        return 4.8
    if code.startswith(("688", "689", "300", "301")):
        return 19.7
    if code.startswith("920") or (code and code[0] in "48"):
        return 29.7
    return 9.8


def pct(text):
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text or "")
    return float(m.group(1)) if m else None


def amt_wan(text):
    """竞价额文本（942万 / 1.30亿）→ 万为单位的数值，排序用。"""
    m = re.match(r"([\d.]+)\s*(万|亿)", text or "")
    if not m:
        return -1.0
    v = float(m.group(1))
    return v * 10000 if m.group(2) == "亿" else v


def parse_auction_md(text):
    """解析 auction_vol_screen.py 的完整表 md，返回 (meta, tiers)。
    tiers = {"大额档": [row...], "小额档": [row...]}，row 为列名→文本 dict。"""
    meta = {}
    m = re.search(r"基线日\s*(\d{4}-\d{2}-\d{2})，基础池\s*(\d+)\s*只", text)
    if m:
        meta["base_date"], meta["base"] = m.group(1), int(m.group(2))
    tiers, cur, headers = {}, None, None
    for line in text.splitlines():
        hm = re.match(r"##\s*(大额档|小额档)", line)
        if hm:
            cur = hm.group(1)
            tiers[cur] = []
            headers = None
            continue
        if cur and line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if headers is None:
                headers = cells
                continue
            if cells and set(cells[0]) <= set("-: "):
                continue
            if len(cells) == len(headers):
                tiers[cur].append(dict(zip(headers, cells)))
    return meta, tiers


def highlight_counts(rows):
    """深红（已涨停）/深蓝（当前涨幅>竞价涨幅，涨停优先）/在5日线上 计数，
    与转换器整行高亮同一判定。"""
    red = blue = above = 0
    for r in rows:
        now, auc = pct(r.get("当前涨幅", "")), pct(r.get("竞价涨幅", ""))
        if now is not None and now >= limit_threshold(r.get("代码", ""), r.get("名称", "")):
            red += 1
        elif now is not None and auc is not None and now > auc:
            blue += 1
        if (r.get("图形形态") or "").startswith("5日线上"):
            above += 1
    return red, blue, above


BRIEF_COLS = ["名称", "代码", "竞价涨幅", "当前涨幅", "黄均线",
              "当前成交额", "竞价较昨日", "竞价额", "当前较昨日放量"]


def build_brief_auction(date, hhmm, meta, tiers):
    big = sorted(tiers.get("大额档", []), key=lambda r: -amt_wan(r.get("竞价额", "")))
    small = sorted(tiers.get("小额档", []), key=lambda r: -amt_wan(r.get("竞价额", "")))
    total = len(big) + len(small)
    red, blue, above = highlight_counts(big + small)
    refresh = "" if hhmm == "09:36" else f"，为 {hhmm} 刷新版"
    lines = [f"# 竞价放量筛选器 {date} {hhmm}", "",
             f"**结论：基础池 {meta.get('base', '?')} 只，两档共 {total} 只"
             f"（大额档 {len(big)} 只、小额档 {len(small)} 只）{refresh}。** "
             f"本期深红（已涨停）{red} 只、深蓝（当前涨幅＞竞价涨幅）{blue} 只、"
             f"在 5 日线上 {above} 只。基线日 {meta.get('base_date', '未知')}。", ""]
    for title, data in (("大额档", big), ("小额档", small)):
        lines += [f"## {title}（按竞价额降序）", ""]
        if not data:
            lines += ["（本档无入选）", ""]
            continue
        lines.append("| " + " | ".join(BRIEF_COLS) + " |")
        lines.append("|" + "---|" * len(BRIEF_COLS))
        for r in data[:5]:
            lines.append("| " + " | ".join(r.get(c, "—") for c in BRIEF_COLS) + " |")
        lines.append("")
    lines.append(f"现价与当前涨幅为 {hhmm} 时点数据。完整名单见附件。")
    return "\n".join(lines) + "\n"


def convert(md_path, html_path, page=False):
    env = dict(os.environ)
    if page:
        env["MD_HTML_LAYOUT"] = "page"
    r = subprocess.run([str(CONV_PY), str(CONV), str(md_path), str(html_path)],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"转换失败 {md_path}: {r.stderr.strip()[:200]}")


def deliver(subject, brief_md, full_md, recipient):
    """【发送环节·函数桩】统一交付脚本接入点（用户 2026-11-08 定：第 6 项
    「统一交付脚本」先行，本脚本不自带发送实现）。

    入参：subject 邮件主题、brief_md 正文简要 md 路径、full_md 完整报告
    md 路径、recipient 收件人。后续由 send_report.py 统一接管：读 md →
    转 HTML（简要正文版＋完整 page 版）→ hatch_gws_cli 发送。
    当前实现：只确认文件已落盘并返回状态字符串，不发送任何邮件。
    """
    for p in (brief_md, full_md):
        if not Path(p).exists():
            raise FileNotFoundError(f"交付文件缺失: {p}")
    return (f"已登记待发送（统一交付脚本 send_report.py 未接入，本轮未发送；"
            f"收件人 {recipient}，主题「{subject}」）")


def prev_snapshot_date(date):
    files = sorted(HF.glob("auction-snapshot-*.json"))
    prev = [f.stem.replace("auction-snapshot-", "") for f in files
            if f.stem.replace("auction-snapshot-", "") < date]
    return prev[-1] if prev else None


def run_auction(mode, date, out_dir, send):
    hhmm = AUCTION_MODES[mode]
    if not (HF / f"auction-snapshot-{date}.json").exists():
        if mode == "0936":
            print(f"竞价放量筛选器 {date} 09:36：无当日竞价快照，未运行")
        else:
            print(f"竞价放量筛选器 {date} {hhmm}版：无当日竞价快照，未运行")
        return 2
    stem = f"竞价放量筛选器-{date}" + ("" if mode == "0936" else f"-{mode}")
    full_md = out_dir / f"{stem}.md"
    r = subprocess.run([sys.executable, str(QT / "auction_vol_screen.py"),
                        "--date", date, "--out", str(full_md)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"竞价放量筛选器 {date} {hhmm}：筛选脚本失败（exit {r.returncode}）："
              f"{r.stderr.strip()[:200]}")
        return r.returncode
    summary = json.loads(r.stdout.strip().splitlines()[-1])
    meta, tiers = parse_auction_md(full_md.read_text())
    # 基线被作废快照跳过时在结论里注明（meta 的基线日与最近快照日不一致）
    prev = prev_snapshot_date(date)
    brief = build_brief_auction(date, hhmm, meta, tiers)
    if prev and meta.get("base_date") and meta["base_date"] != prev:
        brief = brief.replace(
            f"基线日 {meta['base_date']}。",
            f"基线日 {meta['base_date']}（{prev} 竞价快照作废，竞价较昨日以基线日为准）。")
    brief_md = out_dir / f"{stem}-简要.md"
    brief_md.write_text(brief)
    full_html = out_dir / f"{stem}.html"
    brief_html = out_dir / f"{stem}-简要.html"
    convert(full_md, full_html, page=True)
    convert(brief_md, brief_html, page=False)
    subject = f"竞价放量筛选器 {date} {hhmm}"
    status = (f"竞价放量筛选器 {date} {hhmm}：基础池{summary['base']}只、"
              f"大额档{summary['big']}只、小额档{summary['small']}只；")
    if send:
        status += deliver(subject, brief_md, full_md, TO)
    else:
        status += f"文件已生成（未发送）：{full_md.name}／{brief_md.name}"
    print(status)
    print(json.dumps({"mode": mode, "date": date, "subject": subject,
                      "summary": summary, "sent": send,
                      "files": [str(full_md), str(full_html),
                                str(brief_md), str(brief_html)]},
                     ensure_ascii=False))
    return 0


def run_intraday_1100(date, out_dir, send):
    full_md = out_dir / f"盘中放量筛选-{date}-1100.md"
    brief_md = out_dir / f"盘中放量筛选-{date}-1100-简要.md"
    r = subprocess.run([sys.executable, str(QT / "intraday_vol_screen.py"),
                        "--date", date, "--label", "11:00",
                        "--out", str(full_md), "--brief-out", str(brief_md)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"成交放量筛选器 · {date} 11:00：筛选脚本失败（exit {r.returncode}）："
              f"{r.stderr.strip()[:200]}")
        return r.returncode
    summary = json.loads(r.stdout.strip().splitlines()[-1])
    brief_html = out_dir / f"盘中放量筛选-{date}-1100-简要.html"
    full_html = out_dir / f"盘中放量筛选-{date}-1100-完整版.html"
    convert(brief_md, brief_html, page=False)
    convert(full_md, full_html, page=True)
    subject = f"成交放量筛选器 · {date} 11:00"
    status = (f"成交放量筛选器 · {date} 11:00：昨日额达标{summary['yday_ok']}只"
              f"→放量达标{summary['vol_ok']}只→黄线上{summary['vwap_ok']}只"
              f"→站上5日线{summary['kept']}只；")
    if send:
        status += deliver(subject, brief_md, full_md, TO)
    else:
        status += f"文件已生成（未发送）：{full_md.name}／{brief_md.name}"
    print(status)
    print(json.dumps({"mode": "1100", "date": date, "subject": subject,
                      "summary": summary, "sent": send,
                      "files": [str(full_md), str(full_html),
                                str(brief_md), str(brief_html)]},
                     ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True,
                    choices=list(AUCTION_MODES) + ["1100"])
    ap.add_argument("--date", required=True)
    ap.add_argument("--out-dir", default=str(HF))
    ap.add_argument("--send", action="store_true",
                    help="真正发邮件（默认只生成文件）")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.mode == "1100":
        return run_intraday_1100(args.date, out_dir, args.send)
    return run_auction(args.mode, args.date, out_dir, args.send)


if __name__ == "__main__":
    sys.exit(main())
