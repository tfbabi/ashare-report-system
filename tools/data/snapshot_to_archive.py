# -*- coding: utf-8 -*-
"""收盘快照落盘即增量（2026-11-08 用户定）。

思路：15:00 收盘快照本身就是今天的全市场日K——归一化存 snapshots/close-<日期>.json，
再把今日一根追加进五年主档 qfq5y/，档案当天下午即完整，不必等晚间增量。
晚间 update_archive_daily 的 tail-15 前复权拉取降为校对：负责除权日锚点修正与缺口补全。

口径：
- 只追加档里没有的日期；已有日期一律不覆盖（校对归晚间 tail 拉取）。
- 停牌/无成交（open=0 且 volume=0 或 close<=0）不追加。
- vol 单位换算：快照 volume 为股，主档为手，vol = volume/100。
- 新股无档文件：只建当日一根并标记 created，完整历史由晚间缺失补全回填。
- 写入用同目录临时文件 + os.replace 原子替换。

用法：
  python3 snapshot_to_archive.py [--date YYYY-MM-DD] [--dry-run]
  python3 snapshot_to_archive.py --from-close snapshots/close-2026-11-06.json --dry-run
默认数据源：snapshots/intraday-latest.json（调用方先跑 intraday_digest.py 刷新）；
其 fetched_at 非目标日期时退出码 2，不拿旧快照冒充当日增量。
"""
import argparse, json, os, sys, time, urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market_data  # noqa: E402  复用 normalize()

ROOT = os.path.expanduser("~/workspace/market-data")
SNAP = os.path.join(ROOT, "snapshots")
QFQ = os.path.join(ROOT, "qfq5y")

# 指数当日根（2026-11-11 接线）：归档个股当日根时顺带把四指数当日根
# 写进 qfq5y/indices/，免指数子档再滞后（此前靠手工补，曾滞后 3 个交易日）。
IDX_SYMS = {"000001": "sh", "399001": "sz", "399006": "sz", "000688": "sh"}


def atomic_dump(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def fetch_index_bars(date):
    """腾讯完整版 q= 拉四指数当日根（完整版口径、不用 s_ 简版陈旧值）。

    字段位（本机已验）：[3]现价 [4]昨收 [5]今开 [6]成交量
    [30]时间戳 [33]最高 [34]最低 [37]成交额(万元)。
    [6] 单位不稳定（2026-11-11 实测同一接口先后返回过「手」与「股」
    两种变体），用成交额反推判定：成交额(元)/[6] < 200 像个股均价
    → [6] 是股、vol＝[6]/100；否则 [6] 已是手、直接用。两种变体
    校准后均与已归档根逐项一致。
    报价时间戳日期 != 目标日期的指数整只拒绝，防陈旧值冒充当日根。"""
    url = "http://qt.gtimg.cn/q=" + ",".join(
        m + c for c, m in IDX_SYMS.items())
    raw = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=30).read().decode("gbk")
            break
        except Exception:  # noqa: BLE001
            if attempt == 0:
                time.sleep(3)
    bars = {}
    if not raw:
        return bars
    want = date.replace("-", "")
    for line in raw.strip().splitlines():
        if '="' not in line:
            continue
        f = line.partition('="')[2].rstrip('";').split("~")
        if len(f) < 35:
            continue
        code = f[2]
        if code not in IDX_SYMS:
            continue
        if not f[30].startswith(want):
            continue
        try:
            v6 = float(f[6])
            amt_yuan = float(f[37]) * 10000.0
            vol = v6 / 100.0 if (v6 > 0 and amt_yuan / v6 < 200) else v6
            bar = {"date": date, "open": float(f[5]),
                   "close": float(f[3]), "high": float(f[33]),
                   "low": float(f[34]),
                   "vol": float(round(vol))}
        except (TypeError, ValueError, IndexError):
            continue
        if bar["close"] > 0:
            bars[code] = bar
    return bars


def _fetched_dt(value):
    """fetched_at 归一为 datetime：epoch 秒或 ISO 字符串；解析失败返回 None。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value)
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except ValueError:
        return None


def archive_indices(date, dry_run, replace_today=False):
    """把指数当日根幂等追加进 qfq5y/indices/：已有当日根一律不覆盖
    （口径同个股：只追加缺失日期，校对归晚间）。仅目标日期＝今天时
    才拉实时报价；失败只记状态、不阻断个股归档（晚间守护有补拉兜底）。"""
    res = {}
    if date != datetime.now().strftime("%Y-%m-%d"):
        return {"status": "skipped_not_today"}
    try:
        bars = fetch_index_bars(date)
    except Exception as e:  # noqa: BLE001
        return {"status": f"fetch_error:{e}"}
    for code in IDX_SYMS:
        path = os.path.join(QFQ, "indices", code + ".json")
        if code not in bars:
            res[code] = "no_quote"
            continue
        if not os.path.exists(path):
            res[code] = "no_file"
            continue
        rows_k = json.load(open(path))
        dates = {x["date"] for x in rows_k}
        if date in dates and not replace_today:
            res[code] = "existing"
            continue
        if rows_k and rows_k[-1]["date"] > date:
            res[code] = "existing"
            continue
        rows_k = [x for x in rows_k if x["date"] != date]
        rows_k.append(bars[code])
        rows_k.sort(key=lambda x: x["date"])
        res[code] = "would_append" if dry_run else "appended"
        if not dry_run:
            atomic_dump(rows_k, path)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--from-close", default=None,
                    help="直接读已归一化的 close-<日期>.json（校验/补档用）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-early", action="store_true",
                    help="显式允许 15:00 前快照归档（默认拒绝，防盘中快照冒充收盘）")
    args = ap.parse_args()
    date = args.date
    replace_today = False

    if args.from_close:
        d = json.load(open(args.from_close))
        rows = d["rows"]
        date = d.get("date", date)
        src = args.from_close
        src_dt = _fetched_dt(d.get("fetched_at"))
    else:
        p = os.path.join(SNAP, "intraday-latest.json")
        d = json.load(open(p))
        src_dt = _fetched_dt(d["fetched_at"])
        fa = src_dt.strftime("%Y-%m-%d")
        if fa != date:
            print(f"ABORT 快照 fetched_at={fa} 不是目标日期 {date}，拒绝冒充当日增量")
            return 2
        rows = [market_data.normalize(r) for r in d["rows"]]
        src = p

    # 收盘时间闸（2026-12-14 事故）：节拍器午后停摆后尾盘场 14:42 自拉
    # 快照构造 close 档，close-<日期>.json 被盘中数据提前占住，真收盘
    # 快照到时因「已存在不覆盖」写不进去，靠人工重建才救回。现：源
    # 快照 fetched_at 在目标日 15:00 前一律拒绝归档（不写 close 档、
    # 不追加主档）；已有 close 档若是 15:00 前的残档，真收盘归档时
    # 覆盖它，并替换主档当日根（防残档时期已追加的盘中根留档）。
    if (src_dt is not None and src_dt.strftime("%Y-%m-%d") == date
            and src_dt.strftime("%H:%M") < "15:00" and not args.allow_early):
        print(f"ABORT 源快照 fetched_at={src_dt.isoformat(timespec='seconds')} "
              f"在 {date} 15:00 前，盘中快照不得冒充收盘归档")
        return 3
    if not args.from_close and not args.dry_run:
        cp = os.path.join(SNAP, f"close-{date}.json")
        existing_dt = None
        if os.path.exists(cp):
            try:
                existing_dt = _fetched_dt(
                    json.load(open(cp)).get("fetched_at"))
            except Exception:
                existing_dt = None
        premature = (existing_dt is not None
                     and existing_dt.strftime("%Y-%m-%d") == date
                     and existing_dt.strftime("%H:%M") < "15:00")
        if not os.path.exists(cp) or premature:
            replace_today = premature
            atomic_dump({"date": date,
                         "fetched_at": src_dt.isoformat(timespec="seconds"),
                         "rows": rows}, cp)

    stats = {"appended": 0, "created": 0, "skipped_existing": 0,
             "skipped_notraded": 0, "no_code": 0}
    mism = []
    for r in rows:
        code = r.get("code")
        if not code:
            stats["no_code"] += 1
            continue
        close = r.get("close") or 0
        vol = round((r.get("volume") or 0) / 100.0, 2)
        if close <= 0 or ((r.get("open") or 0) == 0 and vol == 0):
            stats["skipped_notraded"] += 1
            continue
        bar = {"date": date, "open": r["open"], "close": close,
               "high": r["high"], "low": r["low"], "vol": vol}
        path = os.path.join(QFQ, code + ".json")
        if not os.path.exists(path):
            stats["created"] += 1
            if not args.dry_run:
                atomic_dump([bar], path)
            continue
        rows_k = json.load(open(path))
        dates = {x["date"] for x in rows_k}
        if date in dates and not replace_today:
            stats["skipped_existing"] += 1
            if args.dry_run and args.from_close:
                old = next(x for x in rows_k if x["date"] == date)
                if any(abs(old[k] - bar[k]) > 0.011 for k in ("open", "close", "high", "low")):
                    mism.append((code, old, bar))
            continue
        if date in dates:
            rows_k = [x for x in rows_k if x["date"] != date]
            stats["replaced_premature"] = stats.get("replaced_premature", 0) + 1
        if rows_k and rows_k[-1]["date"] > date:
            stats["skipped_existing"] += 1
            continue
        rows_k.append(bar)
        rows_k.sort(key=lambda x: x["date"])
        stats["appended"] += 1
        if not args.dry_run:
            atomic_dump(rows_k, path)

    idx_res = archive_indices(date, args.dry_run, replace_today)

    out = {"date": date, "src": src, "snapshot_rows": len(rows), **stats,
           "indices": idx_res,
           "dry_run": args.dry_run,
           "at": datetime.now().isoformat(timespec="seconds")}
    print(json.dumps(out, ensure_ascii=False))
    if mism:
        print(f"OHLC 不一致 {len(mism)} 只（示例前 5）:")
        for code, old, bar in mism[:5]:
            print(" ", code, "档", old, "快照", bar)
    if not args.dry_run:
        atomic_dump(out, os.path.join(SNAP, f"appended-{date}.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
