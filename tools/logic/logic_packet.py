#!/usr/bin/env python3
"""逻辑线服务端取数打包（零模型 token）。

流程：读 Muse 邮箱【星球推送】邮件附件 jsonl → 按帖子 id 去重落盘
posts/<日期>.jsonl → 取未打包增量帖 → 提及计数＋催化词预筛 → 拼候选股
盘面表（共享快照＋昨日收盘快照＋本地日K主档算 MA5/连涨）→ 输出
digests/logic-packet-<日期>-<趟次>.md 供模型一趟读完判断。

用法: logic_packet.py --run 0940|0950|1000|1100|1400|1510|2144|manual
                      [--cap-chars N] [--dry-run]
stdout 一行 JSON：覆盖、增量、最新帖时间、packet 路径、gate。
gate=skip 表示本趟无新增帖（1510/2144 除外，恒为 run）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.expanduser("~/workspace")
STATE = os.path.join(HERE, "logic_state.json")
POSTS_DIR = os.path.join(HERE, "posts")
DIGESTS = os.path.join(HERE, "digests")
MUSE_MAIL = "/opt/hatch/bin/muse-mail"
NAME_STOP = {"机器人", "新产业", "中国", "科技", "股份", "集团", "控股",
             "银行", "证券", "保险", "能源", "医药", "电子", "材料"}
CATALYST = ["涨价", "提价", "订单", "中标", "政策", "补贴", "量产", "突破",
            "新高", "缺口", "供需", "业绩", "预增", "合作", "发布", "上市",
            "获批", "涨停", "放量", "扩产", "投产", "交付", "签约", "并购",
            "重组", "回购", "增持", "分红", "出口", "国产替代", "招标"]
CAPS = {"0720": 56000, "0940": 36000, "0950": 36000, "1000": 42000,
        "1100": 46000, "1220": 56000, "1400": 46000, "1510": 50000,
        "2020": 62000, "2144": 62000, "manual": 62000}
ATTACH_DIR = os.path.join(HERE, "attachments")
FILE_TEXT_CAP = 20000  # 每份附件进包文字上限，防 token 爆炸
ATTACH_PACKET_CAP = 60000  # 每趟附件文本进包总量上限，超量落盘待下趟/汇总引用


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def extract_file_text(path):
    """PDF 用 pdftotext、DOCX 用 zip+xml 抽文本；抽不出返回空串。
    只抽文字不 OCR，扫描版自然为空。截断到 FILE_TEXT_CAP 字。"""
    low = path.lower()
    try:
        if low.endswith(".pdf"):
            out = subprocess.run(["pdftotext", "-layout", path, "-"],
                                 capture_output=True, text=True,
                                 timeout=60)
            text = out.stdout or ""
        elif low.endswith(".docx"):
            import zipfile
            with zipfile.ZipFile(path) as zf:
                xml = zf.read("word/document.xml").decode(
                    "utf-8", "ignore")
            xml = re.sub(r"</w:p>", "\n", xml)
            text = re.sub(r"<[^>]+>", "", xml)
        else:
            return ""
    except Exception:
        return ""
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:FILE_TEXT_CAP]


def ingest(state):
    """拉新推送邮件附件，返回 (新帖列表, 新邮件批数, 错误列表)。"""
    errors = []
    try:
        out = subprocess.run(
            [MUSE_MAIL, "messages", "list", "--limit", "50",
             "--fields", "id,subject,direction,created_at"],
            capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout).get("data") or []
    except Exception as exc:
        return [], 0, [f"读邮箱失败: {exc}"]
    done_mail = set(state.get("mail_ids") or [])
    known_posts = set(state.get("post_ids") or [])
    fresh, batches = [], 0
    for msg in data:
        subj = msg.get("subject") or ""
        if msg.get("direction") != "INBOUND" or \
                not subj.startswith("【星球推送】") or \
                msg["id"] in done_mail:
            continue
        try:
            out = subprocess.run([MUSE_MAIL, "attachments", "save", msg["id"]],
                                 capture_output=True, text=True, timeout=120)
            if out.returncode != 0 and "at most 10" in (out.stderr or ""):
                # 附件超 10 份分批取（jsonl＋PDF/DOCX 本体）
                chunks = []
                for start in range(0, 40, 10):
                    args = [MUSE_MAIL, "attachments", "save", msg["id"]]
                    for idx in range(start, start + 10):
                        args += ["--index", str(idx)]
                    part = subprocess.run(args, capture_output=True,
                                          text=True, timeout=120)
                    chunks.append(part.stdout or "")
                    if part.returncode != 0:
                        break
                out.stdout = "\n".join(chunks)
            paths = re.findall(r'(/[^\s"\']+\.jsonl)', out.stdout)
            if not paths:
                errors.append(f"邮件 {msg['id']} 无 jsonl 附件")
                continue
            file_texts = {}
            ordered_texts = []
            for fpath in re.findall(
                    r'(/[^\s"\']+\.(?:pdf|docx))', out.stdout,
                    flags=re.I):
                if not os.path.isfile(fpath):
                    continue
                txt = extract_file_text(fpath)
                base = os.path.basename(fpath)
                # muse-mail 落盘名带序号前缀且中文被百分号转义成 _XX，
                # 还原成原文件名再与帖子 files 名匹配
                stem = re.sub(r"^\d+-", "", base)
                decoded = re.sub(r"_([0-9A-Fa-f]{2})", r"%\1", stem)
                try:
                    from urllib.parse import unquote
                    decoded = unquote(decoded)
                except Exception:
                    pass
                if txt:
                    file_texts[decoded] = txt
                    file_texts[base] = txt
                    m_idx = re.match(r"^(\d+)-", base)
                    ordered_texts.append(
                        (int(m_idx.group(1)) if m_idx else 999,
                         decoded, txt))
                    os.makedirs(ATTACH_DIR, exist_ok=True)
                    with open(os.path.join(ATTACH_DIR, base + ".txt"),
                              "w", encoding="utf-8") as fh:
                        fh.write(txt)
            ordered_texts.sort(key=lambda x: x[0])
            text_queue = [(d, t) for _, d, t in ordered_texts]
            for path in paths:
                with open(path, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        post = json.loads(line)
                        if file_texts:
                            matched = {}
                            for f in (post.get("files") or []):
                                nm = f.get("name") or ""
                                if not nm.lower().endswith(
                                        (".pdf", ".docx")):
                                    continue
                                if nm in file_texts:
                                    matched[nm] = file_texts[nm]
                                    text_queue = [
                                        q for q in text_queue
                                        if q[1] != file_texts[nm]]
                                elif text_queue:
                                    # 落盘名被截断转义，按附件顺序对位
                                    matched[nm] = text_queue.pop(0)[1]
                            if matched:
                                post["file_texts"] = matched
                        pid = str(post.get("id") or "")
                        if pid and pid not in known_posts:
                            known_posts.add(pid)
                            fresh.append(post)
                        elif pid and post.get("file_texts"):
                            # 附件补推：旧帖带新附件文本，单独入增量
                            fresh.append(post)
            done_mail.add(msg["id"])
            batches += 1
        except Exception as exc:
            errors.append(f"邮件 {msg['id']} 处理失败: {exc}")
    if fresh:
        os.makedirs(POSTS_DIR, exist_ok=True)
        by_date = {}
        for post in fresh:
            by_date.setdefault(post.get("date") or "unknown", []).append(post)
        for date, posts in by_date.items():
            with open(os.path.join(POSTS_DIR, f"{date}.jsonl"), "a",
                      encoding="utf-8") as fh:
                for post in posts:
                    fh.write(json.dumps(post, ensure_ascii=False) + "\n")
    state["mail_ids"] = sorted(done_mail)[-500:]
    state["post_ids"] = sorted(known_posts)[-20000:]
    return fresh, batches, errors


def load_posts(date):
    path = os.path.join(POSTS_DIR, f"{date}.jsonl")
    posts = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    posts.append(json.loads(line))
    return posts


def stock_names():
    base = load_json(os.path.join(WS, "market-data", "base_info.json"), {})
    names = {}
    for code, info in base.items():
        name = re.sub(r'^\*?ST', '', (info or {}).get("name") or "")
        if len(name) >= 3 and name not in NAME_STOP:
            names[name] = code
    return names, base


def mentions(text, names):
    hits = Counter()
    for name, code in names.items():
        n = text.count(name)
        if n:
            hits[(name, code)] += n
    return hits


def snapshot_rows():
    """盘中共享快照。涨幅自算（新浪 changepercent 有错值不用）。"""
    intra = load_json(os.path.join(
        WS, "market-data", "snapshots", "intraday-latest.json"), {})
    rows = {}
    fetched = intra.get("fetched_at")
    stamp = ""
    if fetched:
        stamp = datetime.fromtimestamp(fetched).strftime("%m-%d %H:%M")
    for r in intra.get("rows") or []:
        try:
            trade, settle = float(r["trade"]), float(r["settlement"])
            open_px = float(r.get("open") or 0)
        except Exception:
            continue
        if trade <= 0 or settle <= 0:
            continue
        rows[r["code"]] = {
            "name": r.get("name"), "price": trade,
            "chg": (trade / settle - 1) * 100,
            "open_chg": (open_px / settle - 1) * 100 if open_px > 0 else None,
            "amount_yi": float(r.get("amount") or 0) / 1e8,
            "turnover": r.get("turnoverratio"),
            "mktcap_yi": (r.get("mktcap") or 0) / 1e4,
        }
    return rows, stamp


def prev_close_rows(today):
    snap_dir = os.path.join(WS, "market-data", "snapshots")
    for back in range(1, 8):
        date = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        data = load_json(os.path.join(snap_dir, f"close-{date}.json"), {})
        if data.get("rows"):
            return {r["code"]: r for r in data["rows"]}, date
    return {}, ""


def ma5_and_streak(code, price):
    path = os.path.join(WS, "market-data", "qfq5y", f"{code}.json")
    bars = load_json(path, [])
    if not bars:
        return None, None
    today = datetime.now().strftime("%Y-%m-%d")
    hist = [b for b in bars if b.get("date", "") < today]
    if len(hist) < 5:
        return None, None
    ma5 = (sum(b["close"] for b in hist[-4:]) + price) / 5
    streak = 0
    closes = [b["close"] for b in hist] + [price]
    for i in range(len(closes) - 1, 0, -1):
        if closes[i] > closes[i - 1]:
            streak += 1
        else:
            break
    return ma5, streak


def earlier_formal_names(today_s):
    """今日早前逻辑线报告正式表里的名称（去重与验证用）。"""
    names = []
    if not os.path.isdir(DIGESTS):
        return names
    for fn in sorted(os.listdir(DIGESTS)):
        if fn.startswith(f"逻辑线-{today_s}-") and fn.endswith(".md"):
            with open(os.path.join(DIGESTS, fn), encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("|") and "逻辑" in line:
                        cells = [c.strip() for c in line.strip("|").split("|")]
                        if cells and cells[0] and cells[0] not in names \
                                and cells[0] != "名称":
                            names.append(cells[0])
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="manual")
    ap.add_argument("--cap-chars", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cap = args.cap_chars or CAPS.get(args.run, 30000)
    now = datetime.now()
    today_s = now.strftime("%Y-%m-%d")
    yday_s = (now - timedelta(days=1)).strftime("%Y-%m-%d")

    state = load_json(STATE, {})
    fresh, batches, errors = ingest(state)
    packeted = set(state.get("packeted_ids") or [])
    pool = load_posts(yday_s) + load_posts(today_s)
    today_posts = [p for p in pool if p.get("date") == today_s]
    attach_done = set(state.get("attach_done") or [])
    increment = [p for p in pool if str(p.get("id")) not in packeted]
    seen_inc = {str(p.get("id")) for p in increment}
    for p in fresh:
        if p.get("file_texts") and str(p.get("id")) not in seen_inc \
                and not set(p["file_texts"]) <= attach_done:
            increment.append(p)
            seen_inc.add(str(p.get("id")))
    increment.sort(key=lambda p: (p.get("date", ""), p.get("time", "")))

    names, base = stock_names()
    total_mentions = Counter()
    scored = []
    for p in increment:
        text = (p.get("title") or "") + "\n" + (p.get("text") or "") \
            + "\n" + "\n".join((p.get("file_texts") or {}).values())
        hits = mentions(text, names)
        total_mentions.update(hits)
        score = sum(hits.values()) * 2 + \
            sum(text.count(k) for k in CATALYST) + \
            (3 if p.get("hasfile") else 0)
        scored.append((score, p, hits))
    scored.sort(key=lambda x: -x[0])

    snap, snap_stamp = snapshot_rows()
    prev, prev_date = prev_close_rows(now)
    cand_lines = []
    for (name, code), cnt in total_mentions.most_common(25):
        row = snap.get(code) or {}
        prow = prev.get(code) or {}
        info = base.get(code) or {}
        price = row.get("price")
        ma5, streak = (ma5_and_streak(code, price) if price else (None, None))
        flags = []
        if info.get("st"):
            flags.append("ST")
        y_amt = prow.get("amount_yi")
        if y_amt is None or y_amt < 0.8:
            flags.append(f"昨额{y_amt if y_amt is not None else '未核'}亿<0.8")
        if price and ma5 and price < ma5:
            flags.append("5日线下")
        if price and ma5:
            open_chg = row.get("open_chg")
            cand_lines.append(
                f"| {name} | {code} | ×{cnt} | "
                f"{row.get('chg', 0):+.2f}%（{price}） | "
                f"{'开%+.2f%%' % open_chg if open_chg is not None else '开未核'} | "
                f"今额{row.get('amount_yi', 0):.2f}亿 昨额{y_amt}亿 | "
                f"连涨{streak} | MA5 {ma5:.2f} | "
                f"{'、'.join(flags) if flags else '过硬闸初筛'} |")
        else:
            cand_lines.append(
                f"| {name} | {code} | ×{cnt} | 未核 | — | 昨额{y_amt}亿 | "
                f"— | — | {'、'.join(flags) if flags else '未核'} |")

    earlier = earlier_formal_names(today_s)
    latest = max((p.get("time", "") for p in today_posts), default="—")
    by_group = Counter(p.get("group") for p in today_posts)
    lines = [
        f"# 逻辑线输入包 · {today_s} {args.run} 趟（{now:%H:%M} 打包）",
        "",
        f"- 覆盖：今日星球帖 {len(today_posts)} 条（" +
        "、".join(f"{g} {n}" for g, n in by_group.items()) +
        f"），最新帖 {latest}；本趟增量 {len(increment)} 条"
        f"（新到邮件 {batches} 批）；盘面快照 {snap_stamp or '未核'}，"
        f"昨日额取 {prev_date} 收盘档。",
        "- 缺口：图片内概念表未同步；附件 PDF/DOCX 已抽文本进包（每份截断 20000 字，扫描版抽不出字会缺）；附件内容只当产业知识线索，真伪须自行判断，不得整篇转载；"
        "提及计数只算正文文本，2 字股名未计。",
    ]
    if errors:
        lines.append("- 异常：" + "；".join(errors))
    lines += ["", "## 今日已提及正式（早前趟次，勿重复进表）", "",
              "、".join(earlier) if earlier else "无",
              "", "## 增量帖提及计数", "",
              "；".join(f"{n}({c})×{k}"
                        for (n, c), k in total_mentions.most_common(40))
              or "无",
              "", "## 候选股盘面（提及前 25，脚本现算）", "",
              "| 名称 | 代码 | 提及 | 涨幅（现价） | 开盘 | 成交额 | "
              "连涨 | MA5 | 硬闸 |",
              "|---|---|---|---|---|---|---|---|---|"] + cand_lines + \
             ["", "## 增量帖（按相关度，全文优先）", ""]

    used = sum(len(ln) for ln in lines)
    attach_used = 0
    for score, p, hits in scored:
        head = (f"### {p.get('date')} {p.get('time')} [{p.get('group')}] "
                f"{p.get('title')}")
        meta = "提及：" + "；".join(
            f"{n}({c})×{k}" for (n, c), k in hits.most_common(10)) \
            if hits else ""
        body = (p.get("text") or "").strip()
        room = cap - used - len(head) - len(meta) - 10
        if room <= 200:
            lines.append(head + "（超包上限，仅标题）")
            used += len(head) + 20
            continue
        excerpt = body[:min(len(body), room, 3000)]
        lines += [head, meta, "", excerpt, ""]
        used += len(head) + len(meta) + len(excerpt) + 10
        for fname, ftext in (p.get("file_texts") or {}).items():
            froom = min(cap - used - len(fname) - 30,
                        ATTACH_PACKET_CAP - attach_used)
            if froom <= 200 and ATTACH_PACKET_CAP - attach_used <= 200:
                lines.append(f"📎 {fname}（本趟附件总量已满，文本已"
                             "落盘 attachments/，下趟优先）")
                used += len(fname) + 40
                continue
            if froom <= 200:
                lines.append(f"📎 {fname}（超包上限，文本已落盘"
                             " attachments/ 未进包）")
                used += len(fname) + 40
                continue
            fexcerpt = ftext[:min(len(ftext), froom)]
            attach_used += len(fexcerpt)
            lines += [f"📎 附件文本《{fname}》（抽取截断，"
                      "只当线索、真伪自判）", "", fexcerpt, ""]
            used += len(fname) + len(fexcerpt) + 30

    os.makedirs(DIGESTS, exist_ok=True)
    out_path = os.path.join(DIGESTS, f"logic-packet-{today_s}-{args.run}.md")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))

    if not args.dry_run:
        for p in increment:
            attach_done.update((p.get("file_texts") or {}).keys())
        state["attach_done"] = sorted(attach_done)[-5000:]
        packeted.update(str(p.get("id")) for p in increment)
        state["packeted_ids"] = sorted(packeted)[-20000:]
    state["updated"] = now.strftime("%Y-%m-%d %H:%M:%S")
    save_json(STATE, state)

    gate = "run" if increment or args.run in ("1510", "2144", "manual") \
        else "skip"
    print(json.dumps({
        "ok": True, "run": args.run, "gate": gate,
        "today_total": len(today_posts), "increment": len(increment),
        "latest_post": latest, "mail_batches": batches,
        "earlier_formal": earlier, "packet": out_path,
        "packet_chars": used, "errors": errors,
        "top_mentions": [f"{n}({c})×{k}" for (n, c), k in
                         total_mentions.most_common(12)],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
