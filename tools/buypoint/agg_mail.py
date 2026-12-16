#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""20 分钟窗双产品合并发送（2026-12-08 用户定：09:45 后 20 分钟一窗、
买点型选股＋黄线回收选股
合并成一封、名「买点型选股+黄线回收选股」、买点型选股在上、黄线回收选股在下）。

机制：各产品把本窗的块（md 正文＋只数）deposit 到 outbox；窗口结束＋
90 秒宽限（等两边都存完块）后，任一产品调 try_flush 认领并一封发出。
认领靠目录原子改名，双钩子并发不双发。已发窗口再存入的块返回 "late"，
由调用方自己单独补发（极少发生，不丢内容）。
AGG_MAIL_DRY=1 时只组装打印、不发送、不改状态。
"""
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

WS = os.path.expanduser("~/workspace")
OUTBOX = os.path.expanduser("~/hooks/state/agg-outbox")
DRY = os.environ.get("AGG_MAIL_DRY") == "1"
PRODUCTS = [("picks", "买点型选股"), ("vwap", "黄线回收选股")]  # 顺序即块序：买点在上
GRACE_MIN = 2  # 窗结束后再等约 2 分钟才 flush（try_flush 按 upto 分钟粒度判）


def win_end(ws):
    step = 20  # 全天 20 分钟一窗（2026-12-08 用户定：上午跟下午一样）
    t = int(ws[:2]) * 60 + int(ws[3:5]) + step
    return f"{t // 60:02d}:{t % 60:02d}"


def _shift(hhmm, mins):
    t = int(hhmm[:2]) * 60 + int(hhmm[3:5]) + mins
    return f"{t // 60:02d}:{t % 60:02d}"


def _wdir(date, w):
    return os.path.join(OUTBOX, date, w.replace(":", ""))


def is_sent(date, w):
    return os.path.exists(os.path.join(_wdir(date, w), "SENT"))


def deposit(date, w, product, block_md, n):
    """存块。窗口已发送时返回 "late"，否则 "ok"。"""
    if is_sent(date, w):
        return "late"
    d = _wdir(date, w)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{product}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"product": product, "n": n, "md": block_md},
                  f, ensure_ascii=False)
    os.replace(tmp, os.path.join(d, f"{product}.json"))
    return "ok"


def _fails_path(date):
    return os.path.join(OUTBOX, date, "fails.json")


def fail_count(date, w):
    try:
        return int(json.load(open(_fails_path(date))).get(w, 0))
    except Exception:
        return 0


def _bump_fail(date, w):
    os.makedirs(os.path.join(OUTBOX, date), exist_ok=True)
    try:
        d = json.load(open(_fails_path(date)))
    except Exception:
        d = {}
    d[w] = int(d.get(w, 0)) + 1
    tmp = _fails_path(date) + ".tmp"
    json.dump(d, open(tmp, "w"), ensure_ascii=False)
    os.replace(tmp, _fails_path(date))


def _board_limit(code):
    if code.startswith(("688", "300", "301")):
        return 19.6
    if code.startswith(("8", "4", "920")):
        return 29.4
    return 9.8


def deposit_strong_pool(date, hhmm, product, label, md):
    """09:45 前逐拍直发的提及存入走强提及池（不进合并窗 outbox，
    try_flush 不会误发）；strong_block 按时点取本拍之前的。"""
    d = os.path.join(OUTBOX, date, "strong-pool")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"{hhmm.replace(':', '')}-{product}.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"label": label, "md": md}, f, ensure_ascii=False)
    os.replace(tmp, p)


def append_strong(date, hhmm, md):
    """给逐拍直发正文末尾附走强名单，返回 (新正文, 走强只数)。"""
    try:
        smd, scodes = strong_block(date, hhmm)
    except Exception:
        return md, 0
    if not smd:
        return md, 0
    return md.rstrip() + "\n\n" + smd + "\n", len(scodes)


def strong_block(date, w):
    """走强名单（2026-12-15 用户定）：当天黄线/买点已提及（本窗之前各窗
    首提为准）x 最新落盘快照，口径同滚动走强名单——较提及涨幅扩大≥2点
    或现价贴近日内高点；涨停不提示。返回 (md, codes)。"""
    cur_hhmm = w.replace(":", "")
    # 提及池（2026-12-15 用户定扩围）：黄线/买点各窗＋八份/竞价超预期/
    # 深水低开/集中竞价/滚动各场，全部当天提及、首提为准
    events = []  # (hhmm, name, pct, concept, src_label)
    base = os.path.join(OUTBOX, date)
    if os.path.isdir(base):
        for wd in sorted(os.listdir(base)):
            if not (len(wd) == 4 and wd.isdigit()) or wd >= cur_hhmm:
                continue
            for prod, label in PRODUCTS:
                p = os.path.join(base, wd, prod + ".json")
                if not os.path.exists(p):
                    continue
                try:
                    md = json.load(open(p, encoding="utf-8")).get("md", "")
                except Exception:
                    continue
                for line in md.split("\n"):
                    if not line.startswith("|"):
                        continue
                    cells = [c.strip() for c in line.strip("|").split("|")]
                    m = re.search(r"([+-]?\d+\.\d+)%（([\d.]+)）", line)
                    if m and cells[0] not in ("名称", "---"):
                        events.append((wd, cells[0], float(m.group(1)),
                                       cells[1] if len(cells) > 1 else "—",
                                       f"{label} {wd[:2]}:{wd[2:]}"))
    # 09:45 前逐拍直发存入的提及（买点/黄线）
    sp = os.path.join(base, "strong-pool")
    if os.path.isdir(sp):
        for fn in sorted(os.listdir(sp)):
            m = re.match(r"(\d{4})-.+\.json$", fn)
            if not m or m.group(1) >= cur_hhmm:
                continue
            try:
                blk = json.load(open(os.path.join(sp, fn), encoding="utf-8"))
            except Exception:
                continue
            for line in blk.get("md", "").split("\n"):
                if not line.startswith("|"):
                    continue
                cells = [c.strip() for c in line.strip("|").split("|")]
                mm = re.search(r"([+-]?\d+\.\d+)%（([\d.]+)）", line)
                if mm and cells[0] not in ("名称", "---"):
                    events.append((m.group(1), cells[0].strip("*"),
                                   float(mm.group(1)),
                                   cells[1] if len(cells) > 1 else "—",
                                   f"{blk.get('label', '')} "
                                   f"{m.group(1)[:2]}:{m.group(1)[2:]}"))
    try:
        sys.path.insert(0, os.path.join(WS, "quant-tools"))
        import mention_collect as _mc
        _sess_t = {"早间八份": "0730", "竞价超预期": "0926",
                   "集中竞价": "0929", "午间八份": "1148"}
        for sess, kind, cands, ext, _need in _mc.session_plan(date, "close"):
            if kind == "open_confirm":
                continue
            path = _mc.find_file(cands)
            if not path:
                continue
            m = re.match(r"滚动(\d{1,2}):(\d{2})$", sess)
            hhmm = (f"{int(m.group(1)):02d}{m.group(2)}" if m
                    else _sess_t.get(sess, "2359"))
            if hhmm >= cur_hhmm:
                continue
            try:
                entries = ext(_mc.load_text(path))
            except Exception:
                continue
            for e in entries:
                if e.get("pct") is None:
                    continue
                src = sess + (e.get("sub") or "")
                events.append((hhmm, e["name"], float(e["pct"]), "—", src))
    except Exception:
        pass
    pool = {}
    for hhmm, name, pct, concept, src in sorted(events, key=lambda x: x[0]):
        if name not in pool:
            pool[name] = {"pct": pct, "concept": concept, "src": src,
                          "win": hhmm[:2] + ":" + hhmm[2:]}
        elif pool[name]["concept"] == "—" and concept != "—":
            pool[name]["concept"] = concept
    if not pool:
        return "", []
    snaps = sorted(glob.glob(os.path.join(
        WS, "market-data/snapshots", f"intraday-{date}-*.json")))
    if not snaps:
        return "", []
    try:
        rows = json.load(open(snaps[-1], encoding="utf-8")).get("rows", [])
    except Exception:
        return "", []
    cur = {}
    for r in rows:
        try:
            trade, prev = float(r["trade"]), float(r["settlement"])
            if trade > 0 and prev > 0:
                vol = float(r.get("volume") or 0)
                amt = float(r.get("amount") or 0)
                cur[r["name"]] = {"code": r["code"], "price": trade,
                                  "pct": (trade / prev - 1) * 100,
                                  "high": float(r.get("high") or 0),
                                  "vwap": (amt / vol if vol > 0 else None)}
        except Exception:
            continue
    hits = []
    for name, e in pool.items():
        c = cur.get(name)
        if not c or c["pct"] >= _board_limit(c["code"]):
            continue
        # 2026-12-15 用户定：走强至少要在黄线（分时均价）之上
        if not c.get("vwap") or c["price"] < c["vwap"]:
            continue
        widen = c["pct"] - e["pct"]
        pts = []
        if widen >= 2.0:
            pts.append(f"较提及涨幅扩大{widen:+.2f}点")
        if c["high"] > 0 and c["price"] >= c["high"] * 0.999:
            pts.append("贴近日内高点")
        if pts:
            hits.append((widen, name, e, c, pts))
    if not hits:
        return "", []
    hits.sort(key=lambda x: -x[0])
    # 2026-12-15 用户定「走强的要全」：不设上限，命中的全列
    lines = [f"## 走强名单（{len(hits)} 只）", "",
             "当天各报告已提及（黄线/买点/滚动/八份/超预期/深水低开等）、此后走强的（较提及涨幅扩大≥2点或贴近日内高点，且现价在黄线之上，涨停不提示）。",
             "", "| 名称 | 题材概念 | 涨幅变化（现价） | 来源 | 走强点 |",
             "|---|---|---|---|---|"]
    codes = []
    try:
        sys.path.insert(0, os.path.join(WS, "quant-tools"))
        from market_data import concept_label as _cl
    except Exception:
        _cl = None
    for widen, name, e, c, pts in hits:
        concept = e["concept"]
        if concept in ("—", "") and _cl:
            try:
                concept = _cl(code=c["code"], name=name)
            except Exception:
                concept = "—"
        lines.append(f"| **{name}** | {concept} | "
                     f"{e['pct']:+.2f}%→{c['pct']:+.2f}%（{c['price']:.2f}） | "
                     f"{e['src']} | {'；'.join(pts)} |")
        codes.append(c["code"])
    # 走强代码落盘，供 muse 分组自动加入用
    try:
        with open(os.path.join(base, "strong-latest.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"date": date, "window": w, "codes": codes,
                       "names": [h[1] for h in hits]}, f, ensure_ascii=False)
    except Exception:
        pass
    return "\n".join(lines), codes


def compose(date, w, blocks):
    we = win_end(w)
    parts, desc = [], []
    for key, label in PRODUCTS:
        if key in blocks and blocks[key].get("md"):
            parts.append(blocks[key]["md"].rstrip())
            desc.append(f"{label} {blocks[key]['n']} 只")
    try:
        smd, scodes = strong_block(date, w)
    except Exception:
        smd, scodes = "", []
    if smd:
        parts.append(smd)
        desc.append(f"走强 {len(scodes)} 只")
    md = "\n\n".join([f"# 买点型选股+黄线回收选股 · {date} {w}–{we}"] + parts) + "\n"
    subject = f"买点型选股+黄线回收选股 · {date} {w}–{we}（{'／'.join(desc)}）"
    return md, subject


def _send(subject, md_text):
    tmp = tempfile.mkdtemp(prefix="agg-mail-")
    md_path = os.path.join(tmp, "s.md")
    html_path = os.path.join(tmp, "s.html")
    open(md_path, "w", encoding="utf-8").write(md_text)
    r = subprocess.run([os.path.join(WS, "pdf-tools/venv/bin/python"),
                        os.path.join(WS, "pdf-tools/md_to_html_email.py"),
                        md_path, html_path],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        return False
    r = subprocess.run([sys.executable,
                        os.path.join(WS, "quant-tools/send_raw.py"),
                        "--subject", subject, "--html", html_path,
                        "--to", "you@example.com"],
                       capture_output=True, text=True, timeout=180)
    return r.returncode in (0, 3)


def try_flush(date, upto=None, all_=False):
    """发送全部到期窗（win_end＋宽限 ≤ upto）的合并邮件。
    返回 (sent_wins, failed_wins)。"""
    sent, failed = [], []
    base = os.path.join(OUTBOX, date)
    if not os.path.isdir(base):
        return sent, failed
    for wd in sorted(os.listdir(base)):
        d = os.path.join(base, wd)
        if not os.path.isdir(d) or wd.startswith("."):
            continue
        if not (len(wd) == 4 and wd.isdigit()):
            continue  # 只认 HHMM 窗口目录；*.claim 是别的进程的认领区，绝不当窗口发（2026-11-30 双发事故根因）
        if os.path.exists(d + ".claim"):
            continue  # 另一进程正在发这个窗，等它发完（SENT 落地后自然跳过）
        w = wd[:2] + ":" + wd[2:]
        if os.path.exists(os.path.join(d, "SENT")):
            continue
        if not all_ and upto is not None and _shift(win_end(w), GRACE_MIN) > upto:
            continue
        claim = d + ".claim"
        try:
            os.rename(d, claim)
        except OSError:
            continue  # 已被另一进程认领
        blocks = {}
        for fn in os.listdir(claim):
            if fn.endswith(".json"):
                try:
                    blocks[fn[:-5]] = json.load(
                        open(os.path.join(claim, fn), encoding="utf-8"))
                except Exception:
                    pass
        if not blocks:
            os.rename(claim, d)
            continue
        md, subject = compose(date, w, blocks)
        if DRY:
            print(md)
            print("SUBJECT:", subject)
            os.rename(claim, d)
            sent.append(w)
            continue
        if _send(subject, md):
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, "SENT"), "w").write("")
            for fn in os.listdir(claim):
                os.replace(os.path.join(claim, fn), os.path.join(d, fn))
            os.rmdir(claim)
            sent.append(w)
        else:
            os.rename(claim, d)
            _bump_fail(date, w)
            failed.append(w)
    return sent, failed
