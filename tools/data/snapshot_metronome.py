#!/usr/bin/env python3
"""快照节拍器（2026-11-26 用户定，晚间三版）：
- 早盘 09:30–10:00：缓存年龄达到 200 秒就拉一份落盘（早盘各趟密集）。
- 10:00 后（10:00–11:30、13:00–15:00）：每 3 分钟拉一份落盘（缓存年龄
  ≥180 秒即拉；用户原话「三分钟行吗不行三分半」——慢拉时在途守卫自动
  顺延、实际间隔约 3–3.5 分钟，不叠拉）。10 点后各任务只读最近一份
  落盘快照复用、一律不自拉（intraday_digest 读闸强制）。
钩子每 60 秒调用本脚本；已有在途拉取时跳过本拍。恒输出 silent 决策。"""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

WS = os.path.expanduser("~/workspace")
STATE = os.path.expanduser("~/hooks/state/snapshot-metronome.json")
DRY = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
WINDOW = ("09:30", "10:00")
FRESH_AGE = 200  # 秒：早盘缓存年龄达到此值即再拉一份（用户定 200 秒一拍）
AFTER_WINDOWS = [("10:00", "11:30"), ("13:00", "15:05")]
AFTER_AGE = 180  # 秒：10 点后缓存年龄达到 3 分钟即再拉一份
# 收盘拍（2026-12-09 修）：原窗口 15:00 止＋年龄门 180 秒，末拍落在
# 14:57–14:59 时 15:00 年龄不足被跳过、15:01 出窗，收盘拍系统性缺失
# （12-09 及此前多日回测场靠保命自拉）。现窗口延到 15:05，且 15:02 后
# 若缓存仍是 15:02 前的，忽略年龄门强制拉一拍真收盘快照。


def out(reason, **kw):
    print(json.dumps({"decision": "silent", "reason": reason, **kw},
                     ensure_ascii=False))


def _cache_fetched_at(dg):
    """共享缓存的 fetched_at（epoch 秒）；无缓存/读失败返回 None。"""
    try:
        with open(dg.SHARED_CACHE, encoding="utf-8") as f:
            d = json.load(f)
        return float(d.get("fetched_at", 0))
    except Exception:
        return None


def _in_after_window(hhmm):
    return any(a <= hhmm <= b for a, b in AFTER_WINDOWS)


def main():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    date = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    force = os.environ.get("METRO_FORCE") == "1"
    morning = WINDOW[0] <= hhmm <= WINDOW[1]
    afternoon = _in_after_window(hhmm)
    if not force and not morning and not afternoon:
        return out("窗口外")
    sys.path.insert(0, os.path.join(WS, "quant-tools"))
    try:
        from trade_calendar import is_trade_day
        if not is_trade_day(now.date()):
            return out("非交易日")
    except Exception:
        pass
    import intraday_digest as dg
    if dg._read_inflight_marker() is not None:
        return out("有在途拉取，跳过本拍")  # 防抢：已有拉取在跑，本拍不另起
    fetched = _cache_fetched_at(dg)
    age = (time.time() - fetched) if fetched is not None else None
    threshold = FRESH_AGE if morning else AFTER_AGE
    # 收盘拍强制：15:02 后缓存仍停在 15:02 前 → 不看年龄门，必拉一拍
    close_beat = False
    if hhmm >= "15:02":
        if fetched is None:
            close_beat = True
        else:
            fdt = datetime.fromtimestamp(fetched, ZoneInfo("Asia/Shanghai"))
            close_beat = fdt.strftime("%Y-%m-%d %H:%M") < f"{date} 15:02"
    if age is not None and age < threshold and not force and not close_beat:
        return out("快照仍新鲜，跳过本拍", age=int(age))
    if DRY:
        return out("dry-run：应拉取但跳过")
    dg._mark_inflight()
    try:
        stocks, _missing = dg._pull_snapshot()
    finally:
        dg._clear_inflight()
    ts = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%H:%M:%S")
    st = {}
    if os.path.exists(STATE):
        try:
            st = json.load(open(STATE, encoding="utf-8"))
        except Exception:
            st = {}
    if st.get("date") != date:
        st = {"date": date, "pulls": []}
    st["last_ts"] = time.time()
    st["last_hhmmss"] = ts
    st["pulls"].append({"at": ts, "rows": len(stocks)})
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE)
    return out("已拉取落盘", at=ts, rows=len(stocks))


if __name__ == "__main__":
    main()
