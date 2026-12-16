#!/usr/bin/env python3
"""盘中扫描候选硬过滤现算
用法: ./venv/bin/python hard_filter_check.py 002077 003021:T 600506
      代码后加 :T 表示科技按主营判（距 250 日高红线 20%），不加则 30%。
数据源: 腾讯报价 qt.gtimg.cn(现价/换手/流通市值/量比/ST) + 腾讯前复权日K
         web.ifzq.gtimg.cn(300天, 高点/VWAP/换手率与现价直接可比)
硬过滤口径: 剔ST; 距250日高跌幅>30%(科技>20%)排除; 现价<120日VWAP排除;
           近20日均换手>8%排除; 流通市值<40亿排除.
输出: 每只一行: 代码 名称 现价 涨幅% 量比 | 今换手 20日均换手 | 流通市值亿 |
      距250日高% 现价vsVWAP120% | 通过 / 剔除(卡线说明)
注: 新浪日K为除权口径, 距高为偏宽松口径(高点偏低, 不利于通过); 换手=成交量(股)/流通股数.
"""
import json
import subprocess
import sys
import urllib.parse


def curl(url, timeout=25):
    """curl 返回原始字节(不做解码, 由调用方按站点编码解码)"""
    out = subprocess.run(["curl", "-s", "-m", str(timeout),
                          "-H", "User-Agent: Mozilla/5.0",
                          "-H", "Referer: https://finance.sina.com.cn/", url],
                         capture_output=True)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"curl 失败 {url[:80]} rc={out.returncode}")
    return out.stdout


def tencent_quote(code):
    mkt = "sh" if code.startswith("6") else "sz"
    raw = curl(f"https://qt.gtimg.cn/q={mkt}{code}")
    try:
        txt = raw.decode("gbk")   # 腾讯报价是 GBK
    except UnicodeDecodeError:
        txt = raw.decode("utf-8", errors="replace")
    seg = txt.split('"')
    if len(seg) < 2 or not seg[1].strip():
        raise RuntimeError(f"腾讯报价为空 {code}")
    f = seg[1].split("~")
    # idx: 2名 3现价? 实际: 1未知 2名字 3代码 4现价 5昨收 6今开 32时间 33涨跌 34涨跌%
    # 37价格/成交量/成交额 38成交量(手) 39成交额(万) 40换手率% 41市盈率 42最高 43最低
    # 振幅→实测f[43]为振幅%(2026-10-23验证: (最高-最低)/昨收即得, 如理工能科11.83)
    # 44流通市值(亿) 45总市值(亿) 46市净率 47涨停价 48跌停价 49量比
    return {
        "name": f[1], "price": float(f[3]), "pre": float(f[4]),
        "chg": float(f[32]) if f[32] not in ("", None) else 0.0,
        "turn": float(f[38]) if f[38] not in ("", None) else 0.0,
        "float_mkt": float(f[44]) if f[44] not in ("", None) else 0.0,
        "lb": float(f[49]) if len(f) > 49 and f[49] not in ("", None) else 0.0,
        "limit_up": float(f[47]) if len(f) > 47 and f[47] not in ("", None) else 0.0,
    }


def tencent_k(code, days=320):
    """腾讯前复权日K: [日期,开,收,高,低,成交量(手),{},换手率%,成交额(万元),""]"""
    mkt = "sh" if code.startswith("6") else "sz"
    url = (f"https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get"
           f"?param={mkt}{code},day,,,{days},qfq")
    txt = curl(url).decode("utf-8")
    arr = json.loads(txt)["data"][f"{mkt}{code}"]
    # 无分红除权记录的票接口返回 day 而非 qfqday(此时两者等价), 做兼容
    arr = arr.get("qfqday") or arr.get("day")
    rows = []
    for r in arr:
        try:
            rows.append({"d": r[0], "o": float(r[1]), "c": float(r[2]),
                         "h": float(r[3]), "l": float(r[4]),
                         "vol": float(r[5]), "turn": float(r[7]),
                         "amount": float(r[8])})
        except Exception:
            continue
    rows = [r for r in rows if r["d"] < "2026-10-23" and r["vol"] > 0]
    rows.sort(key=lambda r: r["d"])
    return rows[-days:]


def check(code, is_tech):
    try:
        q = tencent_quote(code)
    except Exception as e:
        return f"{code} 数据拉取失败(腾讯): {e} | 无法判定, 暂不列"
    price = q["price"]
    name = q["name"]
    chg_pct = (price / q["pre"] - 1) * 100 if q["pre"] else 0
    try:
        ks = tencent_k(code)
    except Exception as e:
        return f"{code} {name} {price} | 数据拉取失败(腾讯日K): {e} | 无法判定, 暂不列"
    if len(ks) < 130:
        return f"{code} {name} {price} | 日K仅{len(ks)}天不足130天 | 无法判定, 暂不列"
    # ST
    if "ST" in name.upper() or "*" in name:
        return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% | 剔除: ST/退市")
    # 流通市值
    fm = q["float_mkt"]
    if fm <= 0:
        return f"{code} {name} {price:.2f} | 剔除: 流通市值取不到"
    if fm < 40:
        return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% 量比{q['lb']:.1f} | "
                f"今换手{q['turn']:.2f}% | 流通市值{fm:.1f}亿 | 剔除: 流通市值<40亿")
    # 换手: 腾讯日K自带换手率(前复权口径下换手率不受除权影响)
    avg_t20 = sum(r["turn"] for r in ks[-20:]) / 20
    if avg_t20 > 8:
        return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% | 流通市值{fm:.1f}亿 | "
                f"今换手{q['turn']:.2f}% 20日均换手{avg_t20:.2f}% | 剔除: 近20日均换手>8%")
    # 距250日高(前复权口径, 与现价直接可比)
    hi250 = max(r["h"] for r in ks[-250:]) if len(ks) >= 250 else max(r["h"] for r in ks)
    drop = price / hi250 - 1
    line = 0.20 if is_tech else 0.30
    if drop < -line:
        return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% | 流通市值{fm:.1f}亿 20日均换手{avg_t20:.2f}% | "
                f"距{len(ks[-250:])}日高{drop*100:.1f}% | 剔除: 跌幅超红线{int(line*100)}%({'科技' if is_tech else '普通'})")
    # 120日VWAP: 成交额(万元)/成交量(手)*100=元
    k120 = ks[-120:]
    vwap = sum(r["amount"] for r in k120) / sum(r["vol"] for r in k120) * 100
    vwap_pos = price / vwap - 1
    if price < vwap:
        return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% | 流通市值{fm:.1f}亿 20日均换手{avg_t20:.2f}% | "
                f"距高{drop*100:.1f}% 现价低于120日VWAP{vwap:.2f}({vwap_pos*100:.1f}%) | 剔除: 低于120日VWAP")
    return (f"{code} {name} {price:.2f} {chg_pct:+.2f}% 量比{q['lb']:.1f} | "
            f"今换手{q['turn']:.2f}% 20日均换手{avg_t20:.2f}% | 流通市值{fm:.1f}亿 | "
            f"距250日高{drop*100:+.1f}% VWAP120{vwap_pos*100:+.1f}% | 通过")


def main():
    for arg in sys.argv[1:]:
        if ":" in arg:
            code, flag = arg.split(":", 1)
            tech = flag.upper() == "T"
        else:
            code, tech = arg, False
        print(check(code.strip(), tech), flush=True)


if __name__ == "__main__":
    main()
