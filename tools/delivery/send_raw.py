#!/usr/bin/env python3
"""全版直发 raw 上传发送（正文 HTML 超 128KB 时用；2026-11-10 定版）。
用法: send_raw.py --subject <主题> --html <正文html文件> --to <收件人> [--eml <输出eml路径>] [--attach <附件路径>（可重复）] [--no-send]
带 --attach 时组装 multipart/mixed .eml（第一部分 text/html 正文＋各附件 base64）；--no-send 只组装落盘、不发送。
无 --attach 时组装 .eml（头＋空行＋HTML，主题 =?UTF-8?B?...?= 编码）后走
  hatch_gws_cli gmail users messages send --params '{"userId":"me"}' --upload <eml>
stdout 输出 Gmail 返回 JSON（含 id 即 SENT）。
"""
import argparse, base64, json, os, subprocess, sys, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_guard  # noqa: E402

GWS_CLI = "/opt/hatch/bin/hatch_gws_cli"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject", required=True)
    ap.add_argument("--html", required=True)
    ap.add_argument("--to", default="you@example.com")
    ap.add_argument("--eml", default=None)
    ap.add_argument("--attach", action="append", default=[])
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--force-resend", action="store_true",
                    help="跳过发送防重（有意重发/更正补发时用，登记会标 forced）")
    args = ap.parse_args()
    html = open(args.html, encoding="utf-8").read()
    for att in args.attach:
        if not os.path.isfile(att):
            print(f"附件不存在，不发送: {att}", file=sys.stderr)
            sys.exit(2)
    subj_b64 = base64.b64encode(args.subject.encode("utf-8")).decode()
    eml_path = args.eml or args.html + ".eml"
    if not args.attach:
        eml = (
            f"To: {args.to}\r\n"
            f"Subject: =?UTF-8?B?{subj_b64}?=\r\n"
            "MIME-Version: 1.0\r\n"
            "Content-Type: text/html; charset=UTF-8\r\n"
            "Content-Transfer-Encoding: 8bit\r\n"
            "\r\n"
            + html
        )
    else:
        boundary = "----=_MusePart_" + uuid.uuid4().hex[:24]
        parts = [
            f"To: {args.to}\r\n"
            f"Subject: =?UTF-8?B?{subj_b64}?=\r\n"
            "MIME-Version: 1.0\r\n"
            f'Content-Type: multipart/mixed; boundary="{boundary}"\r\n'
            "\r\n"
            f"--{boundary}\r\n"
            "Content-Type: text/html; charset=UTF-8\r\n"
            "Content-Transfer-Encoding: 8bit\r\n"
            "\r\n"
            + html
        ]
        if not html.endswith("\n"):
            parts.append("\r\n")
        for att in args.attach:
            name = os.path.basename(att)
            raw = open(att, "rb").read()
            b64 = base64.b64encode(raw).decode()
            wrapped = "\r\n".join(
                b64[i:i + 76] for i in range(0, len(b64), 76))
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Type: text/plain; charset=UTF-8; name="{name}"\r\n'
                "Content-Transfer-Encoding: base64\r\n"
                f'Content-Disposition: attachment; filename="{name}"\r\n'
                "\r\n"
                + wrapped + "\r\n"
            )
        parts.append(f"--{boundary}--\r\n")
        eml = "".join(parts)
    open(eml_path, "w", encoding="utf-8").write(eml)
    if args.no_send:
        print(f"ASSEMBLED {eml_path} (no-send)", file=sys.stderr)
        return
    if not args.force_resend:
        prior = send_guard.find_today(args.subject, args.to)
        if prior:
            print(f"发送防重拦截：今日已发送过同主题报告（{prior.get('sent_at')}，"
                  f"id={prior.get('message_id')}），本次不发。"
                  f"确属有意重发时加 --force-resend。", file=sys.stderr)
            sys.exit(3)
    proc = subprocess.run(
        [GWS_CLI, "gmail", "users", "messages", "send",
         "--params", '{"userId":"me"}', "--upload", eml_path],
        capture_output=True, text=True)
    print(proc.stdout)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        sys.exit(1)
    msg_id = ""
    try:
        info = json.loads(proc.stdout)
        msg_id = str(info.get("id") or "")
        print("SENT id=" + msg_id, file=sys.stderr)
    except Exception:
        pass
    send_guard.record_send(args.subject, args.to, msg_id,
                           via="send_raw.py", forced=args.force_resend)

if __name__ == "__main__":
    main()
