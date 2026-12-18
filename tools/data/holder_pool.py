#!/usr/bin/env python3
"""股东池：全市场最新股东户数落盘 + 每日增量更新（零 token，纯脚本）。

数据源：东财数据中心 RPT_HOLDERNUMLATEST（全市场每只最新一期，含月度披露，
非只有季报）。每日全量拉取（约 12 页、秒级），与本地池逐只比对：
报告期或户数变了才更新并记入当日变更档，没变的不动。

落盘：
  ~/workspace/market-data/holder_pool.json          全市场池（每只最新一期）
  ~/workspace/market-data/holder_changes-<日期>.json 当日变更清单（有变更才写）

用法：
  python3 holder_pool.py            # 更新池，打印摘要（变更数+户数降幅/增幅前列）
  python3 holder_pool.py 300496     # 查单只：池内户数 + 十大流通股东（实时拉）
挂载：update_archive_daily.py 尾部每晚调用，失败不阻断主流程。
"""
import json
import os
import subprocess
import sys
import time
from datetime import date

BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
POOL_PATH = os.path.expanduser("~/workspace/market-data/holder_pool.json")
CHANGES_DIR = os.path.expanduser("~/workspace/market-data")


def fetch(report, params, timeout=30):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BASE}?reportName={report}&{q}"
    for attempt in range(3):
        out = subprocess.run(
            ["curl", "-s", "-m", str(timeout), url, "-H", "User-Agent: Mozilla/5.0"],
            capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            try:
                d = json.loads(out.stdout)
                if d.get("success"):
                    return d["result"]
            except Exception:
                pass
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed: {report} {params}")


def fetch_all_latest():
    rows = {}
    page = 1
    while True:
        r = fetch("RPT_HOLDERNUMLATEST", {
            "columns": "ALL", "pageNumber": page, "pageSize": 500,
            "sortColumns": "HOLD_NOTICE_DATE", "sortTypes": -1})
        data = r.get("data") or []
        for row in data:
            code = row["SECURITY_CODE"]
            if code not in rows:  # 已按披露日倒序，先到的是最新
                rows[code] = {
                    "name": row.get("SECURITY_NAME_ABBR"),
                    "end_date": (row.get("END_DATE") or "")[:10],
                    "notice_date": (row.get("HOLD_NOTICE_DATE") or "")[:10],
                    "holder_num": row.get("HOLDER_NUM"),
                    "pre_holder_num": row.get("PRE_HOLDER_NUM"),
                    "ratio": row.get("HOLDER_NUM_RATIO"),
                    "avg_hold_num": row.get("AVG_HOLD_NUM"),
                    "avg_market_cap": row.get("AVG_MARKET_CAP"),
                    "interval_chrate": row.get("INTERVAL_CHRATE"),
                }
        if page >= (r.get("pages") or 1) or not data:
            break
        page += 1
        time.sleep(0.3)
    return rows


def load_pool():
    if os.path.exists(POOL_PATH):
        try:
            with open(POOL_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"updated": None, "stocks": {}}


def update():
    fresh = fetch_all_latest()
    if len(fresh) < 4000:
        raise RuntimeError(f"覆盖异常：只拉到 {len(fresh)} 只，拒绝覆盖旧池")
    pool = load_pool()
    old = pool.get("stocks") or {}
    changes = []
    for code, rec in fresh.items():
        prev = old.get(code)
        if prev is None:
            changes.append({"code": code, "kind": "new", **rec})
        elif prev.get("end_date") != rec["end_date"] or prev.get("holder_num") != rec["holder_num"]:
            changes.append({"code": code, "kind": "update",
                            "old_end_date": prev.get("end_date"),
                            "old_holder_num": prev.get("holder_num"), **rec})
    today = date.today().isoformat()
    pool = {"updated": today, "count": len(fresh), "stocks": fresh}
    tmp = POOL_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pool, f, ensure_ascii=False)
    os.replace(tmp, POOL_PATH)
    upd = [c for c in changes if c["kind"] == "update"]
    if changes:
        path = os.path.join(CHANGES_DIR, f"holder_changes-{today}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"date": today, "changes": changes}, f, ensure_ascii=False)
    print(f"holder pool: total={len(fresh)} changed={len(upd)} new={len(changes)-len(upd)}")
    if upd:
        upd_sorted = sorted(upd, key=lambda c: (c.get("ratio") is None, c.get("ratio") or 0))
        print("户数降幅前5（筹码集中）:")
        for c in upd_sorted[:5]:
            print(f"  {c['name']}({c['code']}) {c['old_holder_num']}->{c['holder_num']} "
                  f"{c['ratio']:+.2f}% 报告期{c['end_date']}")
        print("户数增幅前5（筹码分散）:")
        for c in upd_sorted[-5:][::-1]:
            print(f"  {c['name']}({c['code']}) {c['old_holder_num']}->{c['holder_num']} "
                  f"{c['ratio']:+.2f}% 报告期{c['end_date']}")
    return pool


def secucode(code):
    if code.startswith(("6", "9")) and not code.startswith("920"):
        return f"{code}.SH"
    if code.startswith(("4", "8", "920")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def query(code):
    pool = load_pool()
    rec = (pool.get("stocks") or {}).get(code)
    if rec:
        print(f"{rec['name']}({code}) 股东户数 {rec['holder_num']} "
              f"环比{rec['ratio']:+.2f}% 报告期{rec['end_date']} 披露{rec['notice_date']} "
              f"户均持股{rec['avg_hold_num']:.0f}股")
    else:
        print(f"{code} 池内无记录")
    r = fetch("RPT_F10_EH_FREEHOLDERS", {
        "columns": "ALL", "pageNumber": 1, "pageSize": 10,
        "sortColumns": "END_DATE,HOLDER_RANK", "sortTypes": "-1,1",
        "filter": f'(SECUCODE%3D%22{secucode(code)}%22)'})
    rows = r.get("data") or []
    if rows:
        print(f"十大流通股东（{rows[0]['END_DATE'][:10]}）:")
        for row in rows:
            chg = row.get("HOLD_NUM_CHANGE") or ""
            print(f"  {row['HOLDER_RANK']}. {row['HOLDER_NAME']} "
                  f"占流通{row.get('FREE_HOLDNUM_RATIO'):.2f}% {chg}")


def main():
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        query(sys.argv[1])
    else:
        update()


if __name__ == "__main__":
    main()
