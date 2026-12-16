#!/usr/bin/env python3
"""发送防重登记（send_guard.py，2026-11-18 建）。

起因：2026-11-18 收盘提及回测被执行体重跑发送命令、重复发了两封。
本模块给所有脚本发送咽喉提供一个共享登记：

- 登记文件：~/workspace/market-data/send-log.json（环境变量 SEND_GUARD_LOG 可覆盖，
  仅供测试）。结构 {"sends": [{key, date, subject, to, sent_at, message_id, via, forced}]}。
- 报告标识（key）＝「日期（Asia/Shanghai 当日）|收件人|主题（空白归一）」。
  现行各报告主题天然带区分要素：滚动带趟次时间、八份带场次、状态更新带趟次、
  筛选器带时点、订阅同主题但三个收件人各一份（收件人在 key 里，互不误拦）。
- 发送前查：今日已有同 key 记录 → 视为重复发送，调用方应以非零码拦下；
  确属有意重发（如更正补发）时用各脚本的 --force-resend 显式放行，登记 forced=true。
- 发送成功后登记。写登记时顺带清掉 14 天前的旧记录。
- 读写用文件锁串行化（09:27 三任务并行发送互不踩踏）。

命令行用法（供手工/正文外调用与自检）：
  send_guard.py check  --subject <主题> [--to you@example.com]
      → exit 0 放行；exit 9 已发送过（stdout 打印原记录 JSON）。
  send_guard.py record --subject <主题> [--to ...] [--id <messageId>] [--via X] [--forced]
  send_guard.py list [--date YYYY-MM-DD]
"""
import argparse, fcntl, json, os, re, sys
from datetime import datetime, timedelta

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    TZ = None

DEFAULT_LOG = os.path.expanduser("~/workspace/market-data/send-log.json")
KEEP_DAYS = 14


def log_path():
    return os.environ.get("SEND_GUARD_LOG") or DEFAULT_LOG


def today_str():
    now = datetime.now(TZ) if TZ else datetime.now()
    return now.strftime("%Y-%m-%d")


def norm_subject(subject):
    return re.sub(r"\s+", " ", (subject or "").strip())


def make_key(date, subject, to):
    return f"{date}|{(to or '').strip()}|{norm_subject(subject)}"


class _Lock:
    """登记文件旁的 .lock 文件锁，串行化读-改-写。"""

    def __enter__(self):
        path = log_path() + ".lock"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._fh = open(path, "a+")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._fh, fcntl.LOCK_UN)
        self._fh.close()
        return False


def _load():
    path = log_path()
    if not os.path.isfile(path):
        return {"sends": []}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("sends"), list):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"sends": []}


def _save(data):
    path = log_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def find_today(subject, to="you@example.com"):
    """今日是否已发送过同标识报告；是则返回原记录 dict，否则 None。"""
    key = make_key(today_str(), subject, to)
    for rec in _load()["sends"]:
        if rec.get("key") == key:
            return rec
    return None


def record_send(subject, to="you@example.com", message_id="", via="", forced=False):
    """发送成功后登记；顺带清理 KEEP_DAYS 天前的旧记录。返回写入的记录。"""
    date = today_str()
    now = datetime.now(TZ) if TZ else datetime.now()
    rec = {
        "key": make_key(date, subject, to),
        "date": date,
        "subject": norm_subject(subject),
        "to": (to or "").strip(),
        "sent_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "message_id": message_id or "",
        "via": via or "",
        "forced": bool(forced),
    }
    with _Lock():
        data = _load()
        cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        data["sends"] = [r for r in data["sends"] if r.get("date", "") >= cutoff]
        data["sends"].append(rec)
        _save(data)
    return rec


def extract_message_id(text):
    """从 gmail CLI 的 stdout 里尽力提取 message id（+send / raw send 均返回 JSON）。"""
    if not text:
        return ""
    try:
        info = json.loads(text)
        if isinstance(info, dict) and info.get("id"):
            return str(info["id"])
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r'"id"\s*:\s*"([^"]+)"', text)
    return m.group(1) if m else ""


def main():
    ap = argparse.ArgumentParser(description="发送防重登记")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--subject", required=True)
    c.add_argument("--to", default="you@example.com")
    r = sub.add_parser("record")
    r.add_argument("--subject", required=True)
    r.add_argument("--to", default="you@example.com")
    r.add_argument("--id", default="")
    r.add_argument("--via", default="")
    r.add_argument("--forced", action="store_true")
    li = sub.add_parser("list")
    li.add_argument("--date", default=None)
    args = ap.parse_args()

    if args.cmd == "check":
        rec = find_today(args.subject, args.to)
        if rec:
            print(json.dumps({"blocked": True, "reason": "今日已发送过同主题报告",
                              "record": rec}, ensure_ascii=False))
            sys.exit(9)
        print(json.dumps({"blocked": False}, ensure_ascii=False))
        return
    if args.cmd == "record":
        rec = record_send(args.subject, args.to, args.id, args.via, args.forced)
        print(json.dumps({"recorded": rec}, ensure_ascii=False))
        return
    if args.cmd == "list":
        date = args.date or today_str()
        rows = [r for r in _load()["sends"] if r.get("date") == date]
        print(json.dumps({"date": date, "count": len(rows), "sends": rows},
                         ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
