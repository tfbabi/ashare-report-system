#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付看门狗（全脚本，零判断，2026-11-27 用户点名新建）。

按「应交付清单」逐项核对当日交付是否落地（证据＝本机真实存在的标记文件/
成稿文件/发送登记 send-log.json，逐项核实过路径）。钩子每 5 分钟轮询：
某项过了截止时刻+5 分钟仍无证据＝缺失，唤醒主聊天点名（同一缺失只报一次，
落盘已报状态）；全齐＝静默无输出。

清单（交付物｜截止｜适用日｜证据）：
  全球盘前      07:45  周一~五   hidden_files/全球与盘前消息汇总-<日期>.md
  竞价超预期    09:30  交易日    hidden_files/auction-surprise-sent-<日期>.json
  竞价简版      09:33  交易日    send-log 主题含「集中竞价选股-<日期>（简版）」
  午间回测      12:15  交易日    market-data/mentions-<日期>-midday.json
  滚动末趟      14:10  交易日    discipline-line/盘中滚动-<日期>.md 存在且含 14:00 趟
  尾盘          14:15  交易日    hidden_files/尾盘选股-<日期>-四线合并.md
  收盘回测      15:15  交易日    market-data/mentions-<日期>-close.json
  晚间消息汇总  20:45  周日~四   discipline-line/消息汇总-<日期>.md
  记账          21:10  交易日    send-log 主题含「推荐记账与情绪周期 · <日期>」

未纳入：订阅邮件——发送走 gmail 逐个单发、本地无已发标记（clash 的 meta.json
只是抓取侧产物、证明不了三封已发），无可靠证据可核，故不臆造判定（2026-11-27 核实）。

用法：
  python3 delivery_watchdog.py                 # 钩子轮询（输出一行 JSON 决策）
  python3 delivery_watchdog.py --report [--date D --now HH:MM]   # 逐项状态（不唤醒）
  测试：--state-path /tmp/x.json --simulate-missing ledger,xxx
状态文件：~/hooks/state/delivery-watchdog.json
"""
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
HF = os.path.join(WS, "goals/goal/hidden_files")
MD = os.path.join(WS, "market-data")
YZ = os.path.join(WS, "discipline-line")
STATE_PATH = os.path.expanduser("~/hooks/state/delivery-watchdog.json")
DRY_ENV = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
GRACE_MIN = 5


def _file(path):
    return lambda date: os.path.exists(path.format(date=date))


def _sendlog(substr):
    def chk(date):
        try:
            d = json.load(open(os.path.join(MD, "send-log.json"), encoding="utf-8"))
        except (OSError, ValueError):
            return False
        pat = substr.format(date=date)
        return any(r.get("date") == date and pat in (r.get("subject") or "")
                   for r in d.get("sends") or [])
    return chk


def _rolling_last(date):
    p = os.path.join(YZ, f"盘中滚动-{date}.md")
    if not os.path.exists(p):
        return False
    try:
        return "14:00" in open(p, encoding="utf-8").read()
    except OSError:
        return False


# key, 名称, 截止 HH:MM, 适用日类型（trade=交易日 / monfri=周一~五 / sunthu=周日~四）, 证据函数, 证据说明
ITEMS = [
    ("global", "全球盘前", "07:45", "monfri",
     _file(HF + "/全球与盘前消息汇总-{date}.md"), "成稿文件 全球与盘前消息汇总-<日期>.md"),
    ("surprise", "竞价超预期", "09:30", "trade",
     _file(HF + "/auction-surprise-sent-{date}.json"), "已发标记 auction-surprise-sent-<日期>.json"),
    ("brief", "竞价简版", "09:33", "trade",
     _sendlog("集中竞价选股-{date}（简版）"), "send-log 主题「集中竞价选股-<日期>（简版）」"),
    ("midday_review", "午间回测", "12:15", "trade",
     _file(MD + "/mentions-{date}-midday.json"), "注册表 mentions-<日期>-midday.json"),
    ("rolling_last", "滚动末趟", "14:10", "trade",
     _rolling_last, "合集 盘中滚动-<日期>.md 含 14:00 趟"),
    ("tail", "尾盘", "14:15", "trade",
     _file(HF + "/尾盘选股-{date}-四线合并.md"), "成稿文件 尾盘选股-<日期>-四线合并.md"),
    ("close_review", "收盘回测", "15:15", "trade",
     _file(MD + "/mentions-{date}-close.json"), "注册表 mentions-<日期>-close.json"),
    ("nightly", "晚间消息汇总", "20:45", "sunthu",
     _file(YZ + "/消息汇总-{date}.md"), "成稿文件 消息汇总-<日期>.md"),
    ("ledger", "记账", "21:10", "trade",
     _sendlog("推荐记账与情绪周期 · {date}"), "send-log 主题「推荐记账与情绪周期 · <日期>」"),
]


def applicable(kind, dt):
    if kind == "monfri":
        return dt.weekday() < 5
    if kind == "sunthu":
        return dt.weekday() in (6, 0, 1, 2, 3)
    # trade
    try:
        sys.path.insert(0, os.path.join(WS, "quant-tools"))
        from trade_calendar import is_trade_day
        return is_trade_day(dt.date())
    except Exception:
        return dt.weekday() < 5


def evaluate(date, now_hhmm, simulate_missing=()):
    """返回 (due_missing, all_status)。due_missing 只含已过截止+宽限且无证据的项。"""
    dt = datetime.strptime(date, "%Y-%m-%d")
    now_min = int(now_hhmm[:2]) * 60 + int(now_hhmm[3:5])
    status, missing = [], []
    for key, name, deadline, kind, chk, basis in ITEMS:
        if not applicable(kind, dt):
            status.append({"key": key, "name": name, "state": "不适用"})
            continue
        ok = chk(date) and key not in simulate_missing
        dl_min = int(deadline[:2]) * 60 + int(deadline[3:5])
        due = now_min >= dl_min + GRACE_MIN
        st = "已到" if ok else ("缺失" if due else "未到点")
        status.append({"key": key, "name": name, "deadline": deadline,
                       "state": st, "basis": basis})
        if not ok and due:
            missing.append({"key": key, "name": name, "deadline": deadline, "basis": basis})
    return missing, status


def main():
    args = sys.argv[1:]
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    if "--date" in args:
        date = args[args.index("--date") + 1]
    if "--now" in args:
        hhmm = args[args.index("--now") + 1]
    state_path = STATE_PATH
    if "--state-path" in args:
        state_path = args[args.index("--state-path") + 1]
    sim = ()
    if "--simulate-missing" in args:
        sim = tuple(args[args.index("--simulate-missing") + 1].split(","))

    missing, status = evaluate(date, hhmm, sim)
    if "--report" in args:
        for s in status:
            print(f"{s.get('name','?'):8s} {s.get('deadline','--:--')}  {s['state']:4s}  {s.get('basis','')}")
        print(f"到期缺失：{len(missing)} 项")
        return

    def silent(reason, **kw):
        print(json.dumps({"decision": "silent", "reason": reason, **kw}, ensure_ascii=False))

    st = {}
    if os.path.exists(state_path):
        try:
            st = json.load(open(state_path, encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
    if st.get("date") != date:
        st = {"date": date, "reported": []}
    fresh = [m for m in missing if m["key"] not in st["reported"]]
    if not missing:
        return silent("交付全齐", checked=len(status))
    if not fresh:
        return silent("缺失已报过", missing=[m["key"] for m in missing])
    st["reported"] = sorted(set(st["reported"]) | {m["key"] for m in fresh})
    if not DRY_ENV:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, state_path)
    print(json.dumps({"decision": "wake", "date": date, "now": hhmm,
                      "missing": fresh}, ensure_ascii=False))


if __name__ == "__main__":
    main()
