#!/usr/bin/env python3
"""盘中多桶扫描（脚本化⑧ · 2026-11-09）：全市场快照 → 五桶摘要。

供盘中滚动各趟开跑时先行生成扫描面摘要，执行体只读摘要做判断，
不再在上下文里逐只现算。输入为一份盘中全市场快照（新浪原始行口径，
与 intraday_digest 同源；另兼容 close-<日期>.json 的收盘精简行格式），
输出紧凑 JSON＋MD 到 ~/workspace/market-data/intraday-buckets/。

五桶口径与盘中滚动共用正文／intraday_digest 分桶完全一致（只剔 ST）：
  涨停梯队（近似涨停口径，按成交额）／放量走强未涨停（涨幅 1%–7.5%，
  按成交额）／走强未封板（涨幅 3% 起、主板 <9.8%/双创 <19.6% 分线，按涨幅）／换手活跃（按换手）／
  成交额前排·容量核心（按成交额）。每桶上限 40 只。

每只附表格六列，复用 table_fields.py 函数（量比列除外，见下）：
  开盘涨幅（今开/昨收）｜量比（腾讯实时报价字段 49，近 5 日同时段平均
  量节奏口径；2026-11-18 用户定，替代旧「当前较昨日放量」——时点累计
  额÷昨日全天额早盘机械性 −90%、无区分度。main 对全部桶候选批量拉一
  次腾讯报价，拉不到/缺字段写未核并在文件头注明未核只数，绝不回退
  旧口径）｜黄均线（现价较分时均价
  ＝累计额÷累计量，均价须落在当日高低 2% 容差内否则未核）｜图形形态
  （5 日线位置＋距离，table_fields.form_info，本地主档优先）｜连涨天数
  ｜市值（总市值，亿）。
涨幅一律由 现价/昨收 自算（不用新浪 changepercent 字段：该字段有错值，
  2026-11-03 已实证；table_fields 亦为自算口径）。ST 以 base_info.json
  的 st 标记为准（新浪快照 name 会剥掉 ST 前缀，不能靠名称判）。
离线纪律：form_info 的网络回退在本脚本内禁用（daily_closes 置空），
  主档不足 10 根的票形态/连涨写未核，绝不现拉网络。
"""
import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import table_fields as tf  # noqa: E402
from intraday_digest import fnum, is_limit_board  # noqa: E402

tf.daily_closes = lambda symbol: []  # noqa: E731  离线：禁用 form_info 的网络回退

HOME = Path.home()
SNAP_DIR = HOME / "workspace/market-data/snapshots"
OUT_DIR = HOME / "workspace/market-data/intraday-buckets"
BASE_INFO_PATH = HOME / "workspace/market-data/base_info.json"
BUCKET_CAP = 40


def load_base_info():
    try:
        return json.loads(BASE_INFO_PATH.read_text())
    except Exception:
        return {}


def fetch_liangbi(codes):
    """批量拉腾讯实时报价取量比（字段 49，近 5 日同时段平均量节奏口径；
    2026-11-18 实证：浦发 f[49]=0.90、平安 f[49]=0.83，与主档近 5 日均量
    收盘口径手算 0.9009/0.8288 一致）。一趟一个请求（curl 走本机代理，
    与 table_fields.fetch_batch 同法）；失败/缺字段的代码不进返回 dict，
    调用方写「未核」，绝不回退旧「较昨日放量」口径。"""
    out = {}
    if not codes:
        return out
    symbols = [tf.symbol_of(c) for c in sorted(codes)]
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    try:
        raw = subprocess.run(["curl", "-s", "-m", "30", url],
                             capture_output=True).stdout
        txt = raw.decode("gbk", errors="replace")
    except Exception:
        return out
    for line in txt.splitlines():
        if "=" not in line or '"' not in line:
            continue
        f = line.split('"')[1].split("~")
        if len(f) < 50:
            continue
        code = line.split("=")[0].replace("v_", "").strip()[2:]
        try:
            lb = float(f[49])
        except (ValueError, IndexError):
            continue
        if lb > 0:
            out[code] = lb
    return out


def norm_row(raw):
    """新浪原始行 / 收盘精简行 → 统一内部字段；识别不了返回 None。"""
    code = str(raw.get("code", "")).zfill(6)
    if not code.strip("0") and code != "000000":
        pass
    if "trade" in raw:  # 新浪原始行
        return {
            "code": code,
            "name": str(raw.get("name", "")),
            "price": fnum(raw.get("trade")),
            "open": fnum(raw.get("open")),
            "prev": fnum(raw.get("settlement")),
            "high": fnum(raw.get("high")),
            "low": fnum(raw.get("low")),
            "vol_shares": fnum(raw.get("volume")),
            "amount": fnum(raw.get("amount")),
            "turnover": fnum(raw.get("turnoverratio")),
            "mktcap_yi": fnum(raw.get("mktcap")) / 1e4 or None,
            "ticktime": str(raw.get("ticktime", "")),
        }
    if "close" in raw:  # 收盘精简行（close-<日期>.json）
        return {
            "code": code,
            "name": str(raw.get("name", "")),
            "price": fnum(raw.get("close")),
            "open": fnum(raw.get("open")),
            "prev": fnum(raw.get("prev_close")),
            "high": fnum(raw.get("high")),
            "low": fnum(raw.get("low")),
            "vol_shares": fnum(raw.get("volume")),
            "amount": fnum(raw.get("amount_yi")) * 1e8,
            "turnover": fnum(raw.get("turnover")),
            "mktcap_yi": fnum(raw.get("mktcap_yi")) or None,
            "ticktime": "",
        }
    return None


def six_fields(row, date, yday_amt, base_info, lb=None):
    """表格六列：量比列（volchg）取腾讯报价字段 49（lb，调用方批量拉好
    传入）；其余列口径与 table_fields.main 一致。yday_amt 仅为签名兼容
    保留（旧「较昨日放量」口径已废）。"""
    code, price = row["code"], row["price"]
    out = {"code": code, "name": row["name"]}
    if price <= 0:
        out.update({"openchg": "未核", "volchg": "未核", "vwap": "未核",
                    "form": "未核", "streak": "未核", "mktcap": "未核"})
        return out
    out["openchg"] = (f"{(row['open'] / row['prev'] - 1) * 100:+.2f}%"
                      if row["open"] and row["prev"] > 0 else "未核")
    out["volchg"] = f"量比 {lb:.2f}" if lb else "未核"
    if row["vol_shares"] > 0 and row["amount"] > 0:
        vwap = row["amount"] / row["vol_shares"]
        ok = not (row["low"] > 0 and row["high"] > 0) or (
            row["low"] * 0.98 <= vwap <= row["high"] * 1.02)
        out["vwap"] = f"{(price / vwap - 1) * 100:+.2f}%" if ok else "未核"
    else:
        out["vwap"] = "未核"
    disp, streak = tf.form_info(code, tf.symbol_of(code), price, date)
    out["form"] = disp
    out["streak"] = f"{streak}天" if streak is not None else "未核"
    mc = row["mktcap_yi"]
    if not mc:
        bi = base_info.get(code) or {}
        mc = fnum(bi.get("mktcap_yi")) or None
    out["mktcap"] = f"{mc:.1f}亿" if mc else "未核"
    return out


def build(rows_raw, date, base_info):
    rows = []
    for raw in rows_raw:
        r = norm_row(raw)
        if r is None or r["price"] <= 0 or r["prev"] <= 0:
            continue
        r["pct"] = (r["price"] / r["prev"] - 1) * 100
        bi = base_info.get(r["code"]) or {}
        r["is_st"] = bool(bi.get("st")) or "ST" in r["name"].upper()
        rows.append(r)
    pool = [r for r in rows if not r["is_st"]]

    ups = sum(1 for r in rows if r["pct"] > 0)
    downs = sum(1 for r in rows if r["pct"] < 0)
    flats = len(rows) - ups - downs
    lu = sum(1 for r in rows if is_limit_board(r["code"], r["pct"])[0])
    ld = sum(1 for r in rows if is_limit_board(r["code"], r["pct"])[1])
    breadth = {
        "total": len(rows), "up": ups, "down": downs, "flat": flats,
        "limit_up": lu, "limit_down": ld,
        "amount_yi": round(sum(r["amount"] for r in rows) / 1e8, 1),
    }

    def not_lu(r):
        return not is_limit_board(r["code"], r["pct"])[0]

    def unsealed_cap(code):
        # 走强未封板上限按板块分线（2026-11-09 用户定版）：双创 19.6、主板 9.8，
        # 与 is_limit_board 的板块口径一致。
        return 19.6 if code.startswith(("300", "301", "688", "689")) else 9.8

    buckets = {
        "涨停梯队": sorted((r for r in pool if not not_lu(r)),
                           key=lambda r: r["amount"], reverse=True),
        "放量走强未涨停": sorted(
            (r for r in pool if 1.0 <= r["pct"] <= 7.5 and not_lu(r)),
            key=lambda r: r["amount"], reverse=True),
        "走强未封板": sorted(
            (r for r in pool if 3.0 <= r["pct"] < unsealed_cap(r["code"]) and not_lu(r)),
            key=lambda r: r["pct"], reverse=True),
        "换手活跃": sorted(pool, key=lambda r: r["turnover"], reverse=True),
        "成交额前排": sorted(pool, key=lambda r: r["amount"], reverse=True),
    }
    counts = {k: len(v) for k, v in buckets.items()}
    return rows, pool, breadth, buckets, counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default=str(SNAP_DIR / "intraday-latest.json"),
                    help="快照文件（新浪原始行或收盘精简行）")
    ap.add_argument("--date", required=True)
    ap.add_argument("--label", default="",
                    help="时点标签（如 0955/1130/close），缺省由快照 ticktime 推断")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    args = ap.parse_args()

    t0 = time.time()
    snap = json.loads(Path(args.snapshot).read_text())
    rows_raw = snap.get("rows") if isinstance(snap, dict) else snap
    if not rows_raw:
        print("快照无 rows", file=sys.stderr)
        return 2
    ticks = Counter(str(r.get("ticktime", "")) for r in rows_raw
                    if isinstance(r, dict))
    tick = ticks.most_common(1)[0][0] if ticks else ""
    label = args.label or (tick.replace(":", "")[:4] if tick else "latest")

    base_info = load_base_info()
    yday_amt, base_date = tf.load_yday_amounts(args.date)
    rows, pool, breadth, buckets, counts = build(rows_raw, args.date, base_info)

    capped = {k: v[:BUCKET_CAP] for k, v in buckets.items()}
    lb_codes = {r["code"] for v in capped.values() for r in v}
    try:
        lb_map = fetch_liangbi(lb_codes)
    except Exception:
        lb_map = {}
    lb_missing = len([c for c in lb_codes if c not in lb_map])

    fields_cache = {}

    def entry(r):
        if r["code"] not in fields_cache:
            fields_cache[r["code"]] = six_fields(r, args.date, yday_amt,
                                                  base_info,
                                                  lb_map.get(r["code"]))
        e = dict(fields_cache[r["code"]])
        e.update({"price": r["price"], "pct": round(r["pct"], 2),
                  "amount_yi": round(r["amount"] / 1e8, 2),
                  "turnover": round(r["turnover"], 2)})
        return e

    out_buckets = {k: [entry(r) for r in v] for k, v in capped.items()}
    result = {
        "date": args.date, "label": label,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "snapshot": {"path": args.snapshot, "ticktime": tick,
                     "fetched_at": snap.get("fetched_at") if isinstance(snap, dict) else None,
                     "rows": len(rows_raw)},
        "yday_base_date": base_date,
        "liangbi_missing": lb_missing, "liangbi_codes": len(lb_codes),
        "breadth": breadth, "bucket_counts": counts,
        "cap": BUCKET_CAP, "buckets": out_buckets,
    }
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"buckets-{args.date}-{label}"
    (out_dir / f"{stem}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1))

    b = breadth
    md = [f"# 盘中多桶摘要 {args.date} {label}（快照定格 {tick or '收盘'}，"
          f"共 {b['total']} 只）",
          f"宽度：涨 {b['up']}／跌 {b['down']}／平 {b['flat']}｜"
          f"涨停 {b['limit_up']}／跌停 {b['limit_down']}｜"
          f"两市成交 {b['amount_yi']:,.0f} 亿",
          f"量比：腾讯实时报价口径（近 5 日同时段均量）；未核 {lb_missing} 只"
          f"（候选 {len(lb_codes)} 只）", ""]
    for name, items in out_buckets.items():
        md.append(f"## {name}（共 {counts[name]} 只，列前 {len(items)}）")
        for e in items:
            md.append(
                f"- {e['name']} {e['code']}｜{e['price']:,.2f} {e['pct']:+.2f}%"
                f"｜额 {e['amount_yi']:.2f} 亿｜换手 {e['turnover']:.2f}%"
                f"｜开盘 {e['openchg']}｜{e['volchg']}｜黄线 {e['vwap']}"
                f"｜{e['form']}｜连涨 {e['streak']}｜市值 {e['mktcap']}")
        md.append("")
    (out_dir / f"{stem}.md").write_text("\n".join(md))
    print(json.dumps({"out": stem, "breadth": breadth, "counts": counts,
                      "liangbi_missing": lb_missing,
                      "secs": round(time.time() - t0, 1)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
