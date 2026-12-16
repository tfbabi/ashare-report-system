#!/usr/bin/env python3
"""统一交付脚本：把「简要 md + 完整 md」按现行定版交付成一封邮件。

收口的现行做法（2026-11-03【交付格式条款】定版，各任务正文一致）：
- 正文简要：简要 md 用 pdf-tools/md_to_html_email.py 默认布局（body，全宽）
  转 HTML，作为 gmail --body 以 --html 发送；
- 完整版：完整 md 用同一转换器在 MD_HTML_LAYOUT=page（居中版心）下转 HTML，
  作为附件（gmail +send 的 -a）随邮件发送；
- 落盘命名与现行产物一致：HTML 与输入 md 同目录、同名（仅换 .html 后缀），
  如 四线八份-<日期>-早间-简要.md → …-简要.html、…-合并.md → …-合并.html。

用法：
  send_report.py --subject "四线八份 · 2026-11-09 早间（精简版）" \
                 --brief-md <简要.md> --full-md <完整.md> [--to you@example.com] \
                 [--account <gmail account id>] [--out-dir <目录>] [--dry-run]

- --dry-run：只转换、落盘并输出状态 JSON，不调用 Gmail 发送。
- --out-dir：改写 HTML 落盘目录（默认与各自 md 同目录）；对拍验证时用它避免
  覆盖历史产物。
- 只给 --full-md 时：正文回退为完整 md 的 body 布局转换（文件名加 -body 后缀
  以免与 page 版附件同名覆盖），附件仍为 page 版。
- 只给 --brief-md 时：只发正文、不带附件。
- 结束时向 stdout 输出一行状态 JSON：成功 {"ok": true, "stage": "done", ...}；
  失败 {"ok": false, "stage": "convert_brief|convert_full|send", "error": "..."}
  且退出码非 0。转换器用 pdf-tools 自带 venv 的 python 运行（与现行任务一致）。
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_guard  # noqa: E402

WS = os.path.expanduser("~/workspace")
VENV_PY = os.path.join(WS, "pdf-tools", "venv", "bin", "python")
CONVERTER = os.path.join(WS, "pdf-tools", "md_to_html_email.py")
GWS_CLI = "/opt/hatch/bin/hatch_gws_cli"
DEFAULT_ACCOUNT = "811dc851190c455c8d3770411a262be4"
DEFAULT_TO = "you@example.com"


def fail(stage, error, **extra):
    out = {"ok": False, "stage": stage, "error": str(error)}
    out.update(extra)
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(1)


def convert(md_path, layout, out_dir, suffix=""):
    """用转换器把 md 转成 HTML，返回产物路径。layout: body|page。"""
    if not os.path.isfile(md_path):
        raise RuntimeError(f"md 不存在: {md_path}")
    stem = os.path.splitext(os.path.basename(md_path))[0]
    directory = out_dir or os.path.dirname(os.path.abspath(md_path))
    os.makedirs(directory, exist_ok=True)
    dst = os.path.join(directory, stem + suffix + ".html")
    env = dict(os.environ)
    if layout == "page":
        env["MD_HTML_LAYOUT"] = "page"
    else:
        env.pop("MD_HTML_LAYOUT", None)
    proc = subprocess.run(
        [VENV_PY, CONVERTER, md_path, dst],
        capture_output=True, text=True, env=env,
    )
    if proc.returncode != 0 or not os.path.isfile(dst):
        raise RuntimeError(
            f"转换失败 rc={proc.returncode}: "
            f"{proc.stderr.strip() or proc.stdout.strip()}")
    return dst


def main():
    ap = argparse.ArgumentParser(description="统一交付：简要正文 + 完整版附件发 Gmail")
    ap.add_argument("--subject", required=True)
    ap.add_argument("--brief-md", help="正文简要 md（body 布局转 HTML 作正文）")
    ap.add_argument("--full-md", help="完整版 md（page 布局转 HTML 作附件）")
    ap.add_argument("--to", default=DEFAULT_TO)
    ap.add_argument("--account", default=DEFAULT_ACCOUNT)
    ap.add_argument("--out-dir", help="HTML 落盘目录（默认与 md 同目录）")
    ap.add_argument("--extra-attach", action="append", default=[],
                    help="额外附件路径，可重复")
    ap.add_argument("--dry-run", action="store_true",
                    help="只转换落盘，不发送")
    ap.add_argument("--force-resend", action="store_true",
                    help="跳过发送防重（有意重发/更正补发时用，登记会标 forced）")
    args = ap.parse_args()

    if not args.brief_md and not args.full_md:
        fail("args", "至少要给 --brief-md 或 --full-md 之一")

    brief_html = full_html = None
    if args.brief_md:
        try:
            brief_html = convert(args.brief_md, "body", args.out_dir)
        except Exception as e:  # noqa: BLE001
            fail("convert_brief", e)
    if args.full_md:
        try:
            full_html = convert(args.full_md, "page", args.out_dir)
        except Exception as e:  # noqa: BLE001
            fail("convert_full", e)
        if brief_html is None:
            # 回退：正文用完整 md 的 body 布局版（-body 后缀避开附件同名）
            try:
                brief_html = convert(args.full_md, "body", args.out_dir,
                                     suffix="-body")
            except Exception as e:  # noqa: BLE001
                fail("convert_brief", e)

    result = {
        "ok": True,
        "stage": "done",
        "to": args.to,
        "subject": args.subject,
        "brief_html": brief_html,
        "full_html": full_html,
        "dry_run": args.dry_run,
        "sent": False,
    }
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False))
        return

    if not args.force_resend:
        prior = send_guard.find_today(args.subject, args.to)
        if prior:
            fail("send_guard",
                 f"今日已发送过同主题报告（{prior.get('sent_at')}，"
                 f"id={prior.get('message_id')}），防重拦截；"
                 f"确属有意重发时加 --force-resend",
                 brief_html=brief_html, full_html=full_html)

    with open(brief_html, encoding="utf-8") as fh:
        body_html = fh.read()
    cmd = [GWS_CLI, "gmail", "+send", "--account", args.account,
           "--to", args.to, "--subject", args.subject,
           "--body", body_html, "--html"]
    if full_html:
        cmd += ["-a", full_html]
    for extra in args.extra_attach:
        cmd += ["-a", extra]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        fail("send",
             f"rc={proc.returncode}: {proc.stderr.strip() or proc.stdout.strip()}",
             brief_html=brief_html, full_html=full_html)
    result["sent"] = True
    msg_id = ""
    try:
        sent_info = json.loads(proc.stdout)
        if isinstance(sent_info, dict):
            result["gmail"] = sent_info
            msg_id = str(sent_info.get("id") or "")
    except (ValueError, TypeError):
        result["gmail_stdout"] = proc.stdout.strip()[:500]
    if not msg_id:
        msg_id = send_guard.extract_message_id(proc.stdout)
    send_guard.record_send(args.subject, args.to, msg_id,
                           via="send_report.py", forced=args.force_resend)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
