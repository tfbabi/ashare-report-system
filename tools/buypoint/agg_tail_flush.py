#!/usr/bin/env python3
"""合并邮件尾窗补刷（2026-11-30 建）。

问题：agg_mail.try_flush 只在买点型/黄线回收两个脚本运行时被顺带调用；
上午最后两窗（1120 窗 11:32 到期、1130 窗 11:42 到期）在午休前没有任何
脚本再运行，2026-11-30 实测拖到 13:01 下午第一拍才被顺带刷出（迟到约
90 分钟）；下午尾窗（1440，15:02 到期）同理。本脚本由钩子每分钟轮询、
自门控：交易日 11:44–11:56 与 15:04–15:16 各补刷一次（标记防重），
只调 agg_mail.try_flush，发送口径与防重全部沿用 agg_mail 自身逻辑。
输出一行 JSON：{"decision": "silent"|"wake", ...}，仅刷失败时 wake。
"""
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TZ = ZoneInfo("Asia/Shanghai")
STATE_DIR = os.path.expanduser("~/hooks/state/agg-tail-flush")
TAILS = [("am", (11, 44), (11, 56)), ("pm", (15, 4), (15, 16))]


def main():
    now = datetime.now(TZ)
    date = now.strftime("%Y-%m-%d")
    out = {"decision": "silent", "reason": "not_in_tail_window", "date": date}
    try:
        import trade_calendar
        if not trade_calendar.is_trade_day(now.date()):
            out["reason"] = "not_trade_day"
            print(json.dumps(out, ensure_ascii=False))
            return
    except Exception as e:
        out["reason"] = f"calendar_check_failed: {e}"
        print(json.dumps(out, ensure_ascii=False))
        return
    hm = (now.hour, now.minute)
    for name, start, end in TAILS:
        if start <= hm <= end:
            os.makedirs(STATE_DIR, exist_ok=True)
            marker = os.path.join(STATE_DIR, f"{date}-{name}.done")
            if os.path.exists(marker):
                out["reason"] = f"tail_{name}_already_flushed"
                break
            import agg_mail
            sent, failed = agg_mail.try_flush(date, upto=now.strftime("%H:%M"))
            open(marker, "w").write(
                f"sent={sent} failed={failed} at={now.isoformat()}\n")
            out["reason"] = f"tail_{name}_flushed"
            out["sent"] = sent
            out["failed"] = failed
            if failed:
                out["decision"] = "wake"
            break
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
