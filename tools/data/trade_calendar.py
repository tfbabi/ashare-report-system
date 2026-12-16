"""交易日判断（A股/上交所）——纯标准库实现，不依赖任何第三方包。

is_trade_day(date=None) -> bool
  date 可为 'YYYY-MM-DD' 字符串、datetime.date/datetime；None 表示今天。

实现口径（2026-11-11 根治版）：
- 首选同目录静态表 trade_days.json（覆盖 2025–2027，由 gen_trade_days.py
  用 pandas_market_calendars XSHG 一次生成，已与本地 breadth_series /
  指数档 / close 快照逐日交叉核对）。任何解释器、任何工作目录都能跑。
- 静态表缺失或日期超出覆盖范围时，才懒加载 pandas_market_calendars 兜底；
  它也不可用时最后退到「周一至周五为交易日」的粗判（仅救急，会误判假期）。
- 注意：trade_days.json 中 2027 年为暂定（官方假期未公布、假期未扣减），
  官方安排公布后须重跑 gen_trade_days.py 刷新（见表内 meta.warning）。

旧版教训：顶层 import pandas_market_calendars 使系统 python3（缺 toolz 等
依赖）与 venv（没装该包）全部在 import 阶段失败，只有 venv2 能用；
且旧签名 is_trade_day(date_str) 无默认值，任务正文无参调用直接 TypeError。
"""
import json
import os
from datetime import date as _date
from datetime import datetime as _datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_TABLE_PATH = os.path.join(_HERE, "trade_days.json")
_cache = None  # (frozenset_of_str, coverage_start, coverage_end)


def _load_table():
    global _cache
    if _cache is None:
        with open(_TABLE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        days = frozenset(data["trade_days"])
        cov = data.get("meta", {}).get("coverage") or [min(days), max(days)]
        _cache = (days, cov[0], cov[1])
    return _cache


def _fallback_mcal(ds: str) -> bool:
    import pandas_market_calendars as mcal

    cal = mcal.get_calendar("XSHG")
    return len(cal.valid_days(start_date=ds, end_date=ds)) > 0


def is_trade_day(date=None) -> bool:
    """date: None（今天）/ 'YYYY-MM-DD' / datetime.date / datetime.datetime。"""
    if date is None:
        d = _date.today()
    elif isinstance(date, _datetime):
        d = date.date()
    elif isinstance(date, _date):
        d = date
    else:
        d = _datetime.strptime(str(date).strip(), "%Y-%m-%d").date()
    ds = d.isoformat()

    try:
        days, lo, hi = _load_table()
        if lo <= ds <= hi:  # 覆盖范围内一律以静态表为准
            return ds in days
    except (OSError, ValueError, KeyError):
        pass  # 静态表缺失/损坏 → 走兜底

    try:
        return _fallback_mcal(ds)
    except Exception:
        return d.weekday() < 5  # 最后救急：粗判（会误判法定假期）


def _to_date(date) -> _date:
    if date is None:
        return _date.today()
    if isinstance(date, _datetime):
        return date.date()
    if isinstance(date, _date):
        return date
    return _datetime.strptime(str(date).strip(), "%Y-%m-%d").date()


def next_trading_day(date=None) -> _date:
    """date 之后第一个交易日（不含 date 当日）。返回 datetime.date。"""
    from datetime import timedelta

    cur = _to_date(date) + timedelta(days=1)
    for _ in range(370):
        if is_trade_day(cur):
            return cur
        cur += timedelta(days=1)
    raise ValueError(f"370 天内找不到下一个交易日: {date}")


def prev_trading_day(date=None) -> _date:
    """date 之前第一个交易日（不含 date 当日）。返回 datetime.date。"""
    from datetime import timedelta

    cur = _to_date(date) - timedelta(days=1)
    for _ in range(370):
        if is_trade_day(cur):
            return cur
        cur -= timedelta(days=1)
    raise ValueError(f"370 天内找不到上一个交易日: {date}")


if __name__ == "__main__":
    cases = [
        ("2026-11-11", True),   # 周三，普通交易日
        ("2026-11-08", False),  # 周六（注：2026-11-08 实际为周日，同为周末）
        ("2026-10-01", False),  # 国庆假期
        ("2026-10-11", False),  # 周日
        ("2027-03-03", True),   # 2027 普通工作日（周三，按生成表）
        ("2027-02-08", True),   # 2027 春节期间周一：生成表暂定为 True（假期未公布未扣减，已知偏差）
    ]
    ok = True
    for d, expect in cases:
        got = is_trade_day(d)
        flag = "OK" if got == expect else "MISMATCH"
        ok &= got == expect
        print(f"{d}: is_trade_day={got} expected={expect} {flag}")
    print("no-arg today:", is_trade_day())
    print("ALL OK" if ok else "HAS MISMATCH")
