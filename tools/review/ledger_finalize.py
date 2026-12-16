#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《推荐记账与情绪周期》收尾脚本（ledger_finalize.py）

执行体只写一份小 fills JSON（判断文字），本脚本完成其余全部收尾：
  1) 把 fills 回填进 gen_ledger_report.py 的底稿 md（替换全部【待填：…】槽位、
     删底稿头注释）；底稿带「未跑出」回退标记时拒绝回填（exit 3，须走手工流程）。
  2) sentiment 同步写回 emotion-log.json 当日行。
  3) 回填后仍有【待填 残留 → exit 4 列出所在行，不发送。
  4) 跑 preflight_check.py --type ledger；FAIL → exit 5 打印明细，不发送。
  5) 转 HTML（body 布局）并发送一封（正文全文）：≤110KB 走 gmail +send，
     超出走 .eml raw send；只发一次，失败不重试，exit 6。
  6) 发送防重（send_guard.py）：同日同主题今日已发送过 → exit 7 拦截；
     有意重发加 --force-resend（登记标 forced）。

fills JSON 格式：
  {"sentiment": "晚间八份定性原文",
   "emotion_line": "（仅底稿无当日情绪行时用）整行情绪文字",
   "auction_conclusion": "竞价回测结论",
   "buy_point": {"竞价买点": "…", "确认买点": "…", "回踩买点": "…", "无买点": "…"},
   "notes": "当晚异常说明，无则「无」"}

用法：
  python3 ledger_finalize.py --date 2026-11-13 --fills fills.json [--no-send]
stdout 打印 JSON 结果；退出码 0 = 完成（或 --no-send 下回填+自检通过）。
"""
import argparse, base64, json, os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from safe_store import atomic_write_json, read_json_safe  # noqa: E402
import send_guard  # noqa: E402

WS = os.path.expanduser("~/workspace")
HF = os.path.join(WS, "goals/goal/hidden_files")
EMOTION_LOG = os.path.join(HF, "emotion-log.json")
PDFT = os.path.join(WS, "pdf-tools")
ACCOUNT = "811dc851190c455c8d3770411a262be4"
GMAIL = "/opt/hatch/bin/hatch_gws_cli"
BP_TYPES = ("竞价买点", "确认买点", "回踩买点", "无买点")


def die(code, **kw):
    print(json.dumps({"ok": False, "exit": code, **kw}, ensure_ascii=False))
    sys.exit(code)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--fills", required=True)
    ap.add_argument("--md", default=None)
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--force-resend", action="store_true",
                    help="跳过发送防重（有意重发/更正补发时用）")
    args = ap.parse_args()
    date = args.date
    md_path = args.md or os.path.join(HF, f"推荐记账与情绪周期-{date}.md")
    if not os.path.exists(md_path):
        die(2, error=f"底稿不存在：{md_path}")
    fills = read_json_safe(args.fills)
    if not isinstance(fills, dict):
        die(2, error="fills JSON 读不到或格式不对")
    md = open(md_path, encoding="utf-8").read()

    if "未跑出，执行体按原口径补" in md:
        die(3, error="底稿带子脚本未跑出的回退标记，须按手工流程补该节后再收尾")

    # 1) 回填
    missing = []
    md = re.sub(r"<!-- 底稿由 gen_ledger_report\.py 生成：.*?-->\n?", "", md, count=1, flags=re.S)
    sent = (fills.get("sentiment") or "").strip()
    if "【待填：引晚间八份定性原文】" in md:
        if not sent:
            missing.append("sentiment")
        else:
            md = md.replace("【待填：引晚间八份定性原文】", f"**{sent}**")
    if "【待填：今日情绪数字与定性】" in md:
        el = (fills.get("emotion_line") or "").strip()
        if not el:
            missing.append("emotion_line")
        else:
            md = md.replace("【待填：今日情绪数字与定性】", el)
    if "【待填：点名竞价口径问题" in md:
        ac = (fills.get("auction_conclusion") or "").strip()
        if not ac:
            missing.append("auction_conclusion")
        else:
            md = re.sub(r"【待填：点名竞价口径问题[^】]*】", ac, md, count=1)
    bp_fills = fills.get("buy_point") or {}
    out_lines = []
    for line in md.split("\n"):
        if "【待填：判断——" in line:
            m = re.match(r"- \*\*(.+?)（", line)
            t = m.group(1) if m else None
            txt = (bp_fills.get(t) or "").strip() if t else ""
            if not txt:
                missing.append(f"buy_point.{t}")
            else:
                line = re.sub(r"【待填：判断——[^】]*】", txt, line, count=1)
        out_lines.append(line)
    md = "\n".join(out_lines)
    if "【待填：当晚异常" in md:
        nt = (fills.get("notes") or "").strip()
        if not nt:
            missing.append("notes")
        else:
            md = re.sub(r"【待填：当晚异常[^】]*】", nt, md, count=1)
    if missing:
        die(4, error="fills 缺槽位", missing=missing)
    left = [ln for ln in md.split("\n") if "【待填" in ln]
    if left:
        die(4, error="回填后仍有【待填】残留", lines=left[:6])
    # 2b) 情绪表当日行「待填」定性格回填（2026-11-17 实测漏进已发邮件）：
    # gen 写表时情绪账尚无当日定性，当日行定性格留的是裸「待填」，
    # 不是【待填】槽位，上面 left 检查拦不到。sentiment 为空时不碰。
    if sent:
        _lines = md.split("\n")
        for _i, _ln in enumerate(_lines):
            if _ln.startswith(f"| {date} |") and _ln.rstrip().endswith("| 待填 |"):
                _lines[_i] = _ln[:_ln.rfind("| 待填 |")] + "| " + sent + " |"
                break
        md = "\n".join(_lines)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)

    # 2) 情绪账 sentiment 回写
    if sent:
        log = read_json_safe(EMOTION_LOG)
        if isinstance(log, list):
            for r in log:
                if r.get("date") == date:
                    r["sentiment"] = sent
            atomic_write_json(EMOTION_LOG, log, ensure_ascii=False, indent=1)

    # 3) preflight
    pf = subprocess.run([os.path.join(PDFT, "venv/bin/python"),
                         os.path.join(PDFT, "preflight_check.py"), md_path,
                         "--type", "ledger"],
                        capture_output=True, text=True, timeout=300)
    if pf.returncode != 0:
        die(5, error="preflight FAIL", detail=(pf.stdout + pf.stderr)[-1500:])
    if args.no_send:
        print(json.dumps({"ok": True, "stage": "filled+preflight PASS（--no-send，未发送）",
                          "md": md_path}, ensure_ascii=False))
        return 0

    # 4) 转 HTML 并发送（只发一次）
    html_path = md_path[:-3] + ".html" if md_path.endswith(".md") else md_path + ".html"
    env = dict(os.environ)
    env.pop("MD_HTML_LAYOUT", None)  # 正文版 = body 布局（默认）
    cv = subprocess.run([os.path.join(PDFT, "venv/bin/python"),
                         os.path.join(PDFT, "md_to_html_email.py"), md_path, html_path],
                        capture_output=True, text=True, timeout=300, env=env)
    if cv.returncode != 0:
        die(6, error="HTML 转换失败", detail=(cv.stdout + cv.stderr)[-800:])
    html = open(html_path, encoding="utf-8").read()
    subject = f"推荐记账与情绪周期 · {date}"
    if not args.force_resend:
        prior = send_guard.find_today(subject, "you@example.com")
        if prior:
            die(7, error="发送防重拦截：今日已发送过本报告",
                detail=f"原发送 {prior.get('sent_at')} id={prior.get('message_id')}；"
                       f"确属有意重发时加 --force-resend")
    if len(html.encode("utf-8")) <= 110_000:
        p = subprocess.run([GMAIL, "gmail", "+send", "--account", ACCOUNT,
                            "--to", "you@example.com", "--subject", subject,
                            "--body", html, "--html"],
                           capture_output=True, text=True, timeout=300)
    else:
        eml_path = md_path + ".eml"
        subj_b64 = base64.b64encode(subject.encode("utf-8")).decode()
        eml = (f"To: you@example.com\r\nSubject: =?UTF-8?B?{subj_b64}?=\r\n"
               "MIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n" + html)
        with open(eml_path, "w", encoding="utf-8") as f:
            f.write(eml)
        p = subprocess.run([GMAIL, "gmail", "users", "messages", "send",
                            "--params", '{"userId":"me"}', "--upload", eml_path],
                           capture_output=True, text=True, timeout=300)
    out = (p.stdout + p.stderr).strip()
    if p.returncode != 0:
        die(6, error="发送失败（未重试）", detail=out[-800:])
    send_guard.record_send(subject, "you@example.com",
                           send_guard.extract_message_id(p.stdout),
                           via="ledger_finalize.py", forced=args.force_resend)
    print(json.dumps({"ok": True, "stage": "已发送", "md": md_path,
                      "send_output": out[-400:]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
