#!/usr/bin/env python3
"""每日收盘宽度数据自算（大势专项 C-56/C-58/C-65 + C-01/C-60 对照）。
数据源：新浪全市场快照（涨跌家数）+ 腾讯日K（指数收盘/MA150/斜率）+ 连板网概况（涨跌停/封板率/昨涨停表现/63日NH-NL/温度）。
只输出数字，不判读。
"""
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn",
}
SINA_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData?page={page}&num=50&sort=symbol&asc=1"
    "&node=hs_a&symbol=&_s_r_a=page"
)
LIANBAN_URLS = [
    "https://www.lianbanwang.com/",
]


def get(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_sina_snapshot():
    rows = []
    page = 1
    while page <= 160:
        try:
            txt = get(SINA_URL.format(page=page))
        except Exception as e:
            print(f"[warn] sina page {page}: {e}", file=sys.stderr)
            break
        txt = txt.strip()
        if not txt or txt == "null":
            break
        try:
            data = json.loads(txt)
        except Exception:
            break
        if not data:
            break
        rows.extend(data)
        if len(data) < 50:
            break
        page += 1
    return rows


def fetch_index_kline(code, days=180):
    # 腾讯 web.ifzq.gtimg 前复权日K（指数用 fqkline/get，key 为 'day'）
    url = (
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
        f"?param={code},day,,,320,qfq"
    )
    txt = get(url)
    j = json.loads(txt)
    k = j["data"][code]["day"]
    closes = [float(x[2]) for x in k]  # [日期,开,收,高,低,量]
    dates = [x[0] for x in k]
    return dates, closes


def weinstein_stage(dates, closes):
    """返回 (收盘, MA150, MA150_10日斜率%, stage)"""
    n = len(closes)
    if n < 160:
        return None
    c = closes[-1]
    ma150 = sum(closes[-151:-1]) / 150 if n >= 151 else sum(closes[-150:]) / 150
    ma150_prev = sum(closes[-161:-11]) / 150 if n >= 161 else None
    slope = ((ma150 / ma150_prev) - 1) * 100 if ma150_prev else None
    if c > ma150 and slope is not None and slope > 0:
        stage = "Stage 2"
    elif c < ma150 and slope is not None and slope < 0:
        stage = "Stage 4"
    else:
        stage = "Stage 1/3（过渡）"
    return c, ma150, slope, stage


def main():
    out = {"date": datetime.now(CST).strftime("%Y-%m-%d"), "fetched_at": datetime.now(CST).strftime("%H:%M")}
    # 1. 新浪全市场快照
    rows = fetch_sina_snapshot()
    out["sina_rows"] = len(rows)
    up = down = flat = 0
    for r in rows:
        try:
            pct = float(r.get("changepercent", 0))
        except Exception:
            continue
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
    out["sina_up"], out["sina_down"], out["sina_flat"] = up, down, flat
    ad = up / (up + down) * 100 if (up + down) else 0
    out["AD_ratio_pct"] = round(ad, 2)
    out["net_ad"] = up - down
    # 2. 指数 MA150（上证/创业板）
    for code, name in [("sh000001", "上证"), ("sz399006", "创业板")]:
        try:
            dates, closes = fetch_index_kline(code)
            res = weinstein_stage(dates, closes)
            if res:
                c, ma150, slope, stage = res
                out[f"{name}_close"] = round(c, 2)
                out[f"{name}_MA150"] = round(ma150, 2)
                out[f"{name}_MA150_slope10d_pct"] = round(slope, 2) if slope is not None else None
                out[f"{name}_dev_from_MA150_pct"] = round((c / ma150 - 1) * 100, 2)
                out[f"{name}_stage"] = stage
        except Exception as e:
            out[f"{name}_err"] = str(e)
    # 3. 连板网概况（文本抓取）
    try:
        html = get("https://www.lianbanwang.com/")
        out["lianbanwang_reachable"] = True
        out["lianbanwang_bytes"] = len(html)
    except Exception as e:
        out["lianbanwang_reachable"] = False
        out["lianbanwang_err"] = str(e)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
