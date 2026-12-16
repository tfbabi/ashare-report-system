#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
竞价机械筛选摘要（2026-11-05 为竞价提速新建）。

读 auction_fetch.py 落盘的当日竞价快照＋08:50 预备池，本地一次算出各桶，
输出紧凑摘要 auction-digest-<日期>.md（约几 KB），供竞价执行体直接筛，
免去执行体逐步读全量快照、逐桶现算的步数时间。判断仍由执行体按四线模型做，
本脚本只做机械计算：宽度、涨幅/竞价额/放量榜、深水低开、预备池候选竞价合并表。

基线（昨日竞价额）无效时（金额缺失或为 0，如 2026-11-05 快照竞价额作废），
放量相关各桶明确标注「基线不可用」，不拿 0 或全天额冒充。
"""
import glob
import json
import os
import sys

BASE = os.path.expanduser("~/workspace/goals/goal/hidden_files")


def board_limit(code):
    if code.startswith(("30", "68")):
        return 19.7
    if code.startswith("92") or code.startswith("8"):
        return 29.7
    return 9.8


def limit_down_thr(code):
    """竞价跌停剔除阈值（2026-11-19 用户定）：板限×0.98（主板10/双创20/
    北交所30），chg ≤ 此值按竞价跌停剔，与全线涨跌停严格口径一致。"""
    if code.startswith(("30", "68")):
        return -19.6
    if code.startswith("92") or code.startswith("8"):
        return -29.4
    return -9.8


def load_rows(path):
    data = json.load(open(path, encoding="utf-8"))
    return data if isinstance(data, list) else data.get("rows", [])


def fmt(rows, amt=True):
    out = []
    for r in rows:
        s = f"{r['name']} {r['code']} {r['chg']:+.2f}%"
        if amt:
            s += f" 额{r['amount'] / 1e8:.2f}亿"
        out.append(s)
    return "；".join(out)


def main():
    date = sys.argv[1] if len(sys.argv) > 1 else None
    snap_arg = sys.argv[2] if len(sys.argv) > 2 else None
    if not date:
        files = sorted(glob.glob(os.path.join(BASE, "auction-snapshot-*.json")))
        files = [f for f in files if ".test" not in f]
        date = os.path.basename(files[-1]).replace("auction-snapshot-", "").replace(".json", "")
    snap_path = snap_arg or os.path.join(BASE, f"auction-snapshot-{date}.json")
    rows = []
    for x in load_rows(snap_path):
        try:
            op = float(x.get("open") or 0); st = float(x.get("settlement") or 0)
            amt = float(x.get("amount") or 0); tr = float(x.get("trade") or 0)
        except (TypeError, ValueError):
            continue
        # 无竞价成交行一律剔除：新浪对未撮合行 trade=0/amount=0，open/high/low
        # 残留昨日值，拿它算竞价涨幅会造出假深水低开（2026-11-24 有研新材教训）。
        if op <= 0 or st <= 0 or tr <= 0 or amt <= 0:
            continue
        name = x.get("name", "")
        rows.append({"code": x["code"], "name": name, "open": op, "prev": st,
                     "amount": amt, "chg": (op / st - 1) * 100,
                     "is_st": "ST" in name or "退" in name})
    live = [r for r in rows if not r["is_st"]]

    # 基线：日期之前最近一份快照，金额有效（>0 的行过半）才算数
    base_rows, base_date = {}, None
    for f in sorted(glob.glob(os.path.join(BASE, "auction-snapshot-*.json")), reverse=True):
        d = os.path.basename(f).replace("auction-snapshot-", "").replace(".json", "")
        if d >= date or ".test" in f:
            continue
        cand = {x["code"]: x for x in load_rows(f)}
        valid = sum(1 for x in cand.values() if float(x.get("amount") or 0) > 0)
        if cand and valid > len(cand) / 2:
            base_date = d
            base_rows = {c: float(x.get("amount") or 0) for c, x in cand.items()}
        break

    def vol_ratio(r):
        b = base_rows.get(r["code"], 0)
        return (r["amount"] / b - 1) * 100 if b > 0 else None

    up = sum(1 for r in live if r["chg"] > 0)
    down = sum(1 for r in live if r["chg"] < 0)
    lu = sum(1 for r in live if r["chg"] >= board_limit(r["code"]))
    lines = [f"# 竞价机械摘要 {date}",
             f"宽度：上涨 {up}、下跌 {down}、竞价涨停 {lu}（全市场非ST {len(live)} 只）"]

    top_chg = sorted(live, key=lambda r: -r["chg"])[:35]
    lines.append(f"\n## 竞价涨幅前排\n{fmt(top_chg)}")
    top_amt = sorted(live, key=lambda r: -r["amount"])[:35]
    lines.append(f"\n## 竞价额前排\n{fmt(top_amt)}")

    if base_rows:
        vr = [(r, vol_ratio(r)) for r in live if r["amount"] >= 500_000]
        vr = [(r, v) for r, v in vr if v is not None and v > 100]
        vr.sort(key=lambda t: -t[1])
        seg = "；".join(f"{r['name']} {r['code']} {r['chg']:+.2f}% 放量{v:+.0f}% 额{r['amount']/1e8:.2f}亿"
                        for r, v in vr[:35])
        lines.append(f"\n## 放量>+100%（基线 {base_date}，共 {len(vr)} 只）\n{seg or '无'}")
    else:
        lines.append("\n## 放量榜\n基线不可用（昨日竞价额缺失），放量未核")

    deep = [r for r in live if r["chg"] <= -4
            and r["chg"] > limit_down_thr(r["code"])]
    deep.sort(key=lambda r: r["chg"])
    lines.append(f"\n## 深水低开 ≤-4%（竞价跌停已剔，共 {len(deep)} 只，按深度前 25）\n{fmt(deep[:25])}")

    # 超预期平开/红开（2026-11-12 用户定，最终口径）：主体＝昨日
    # 高点大跳水品种今日竞价平开/红开（≥-0.9%且竞价额较昨日不缩量，2026-11-19 用户改定，原 ≥+0.3%）——振幅 >8%＋盘中
    # 最高涨幅 ≥+7%＋收盘较最高回落 ≥5 个百分点，不设昨日开盘
    # 涨幅门槛、不分高开/冲高两档；段内主体按回落点数从大到小排。
    # 旧口径（昨日大面、昨日跌停池、昨日炸板收绿）为次要情形排
    # 最后。收盘涨跌不重要，昨日单纯杀跌收大面的不是重点。隔夜
    # 明确利空没有收盘快照字段，仍由执行体按消息底稿补入，不臆造。
    # 探底回升（2026-11-23 用户定，与主体并列的第二桶）：昨日振幅
    # >8%＋盘中最低涨幅 ≤-7%＋收盘较最低收回 ≥4 个百分点，今日
    # 竞价 ≥-0.9%且不缩量；与主体重合时主体优先、不重入。依据
    # 2026-10-28~11-20 共 18 日回测：31 只、选中当日收盘平均
    # +1.86%、胜率 68%（同期主体 +0.35%/50%）。同日回测否决的
    # 扩围（近失档高+5~7%、长上影大面、连跌超卖转强）不设桶。
    MD = os.path.expanduser("~/workspace/market-data")
    prev_date, prev_close_f = None, None
    for f in sorted(glob.glob(os.path.join(MD, "snapshots", "close-*.json")),
                    reverse=True):
        d = os.path.basename(f).replace("close-", "").replace(".json", "")
        if d < date:
            prev_date, prev_close_f = d, f
            break
    prev_amt = {}
    if prev_close_f:
        yinfo = {}
        for x in load_rows(prev_close_f):
            _a = x.get("amount_yi")
            if _a is not None:
                prev_amt[str(x["code"]).zfill(6)] = float(_a)
            try:
                prev_close = float(x.get("prev_close") or 0)
                high = float(x.get("high") or 0)
                low = float(x.get("low") or 0)
                close_chg = float(x.get("chg_pct"))
            except (TypeError, ValueError):
                continue
            if prev_close <= 0 or high <= 0 or low <= 0:
                continue
            high_pct = (high / prev_close - 1) * 100
            low_pct = (low / prev_close - 1) * 100
            open_price = float(x.get("open") or 0)
            yinfo[x["code"]] = {
                "chg": close_chg,
                "amplitude": (high - low) / prev_close * 100,
                "high_pct": high_pct,
                "low_pct": low_pct,
                "open_pct": (open_price / prev_close - 1) * 100
                            if open_price > 0 else 0.0,
                "pullback_pp": high_pct - close_chg,
                "recovery_pp": close_chg - low_pct,
                "high": high,
                "prev_close": prev_close,
            }
        dt_codes = set()
        dt_f = os.path.join(MD, "pools", f"dt-{prev_date}.json")
        if os.path.exists(dt_f):
            try:
                for x in json.load(open(dt_f, encoding="utf-8")).get("pool", []):
                    dt_codes.add(x["code"])
                    if x["code"] not in yinfo and x.get("chg_pct") is not None:
                        yinfo[x["code"]] = {"chg": float(x["chg_pct"]),
                                            "amplitude": 0.0, "high_pct": 0.0,
                                            "pullback_pp": 0.0, "high": 0.0,
                                            "prev_close": 0.0}
            except (OSError, ValueError):
                pass

        main_prev, old_prev, dip_prev = {}, {}, {}
        for code, y in yinfo.items():
            if (y["amplitude"] > 8 and y["pullback_pp"] >= 5
                    and y["high_pct"] >= 7):
                main_prev[code] = "主体·昨高点大跳水"
            if (y["amplitude"] > 8 and y["low_pct"] <= -7
                    and y["recovery_pp"] >= 4 and code not in main_prev):
                dip_prev[code] = "探底·昨探底回升"
            old_src = []
            if y["chg"] <= -7:
                old_src.append("昨大面")
            if code in dt_codes:
                old_src.append("昨跌停池")
            if (y["prev_close"] > 0 and y["high"] > 0 and y["chg"] < 0
                    and y["high_pct"] >= board_limit(code) - 0.3):
                old_src.append("昨炸板收绿")
            if old_src:
                old_prev[code] = "/".join(old_src)

        # 昨日成交额硬门（2026-12-02 用户定）：昨额＜8000万元不进任何
        # 名单段；取不到按不达标。与 kit 同口径，保证超预期计数对平。
        def amt_ok(code):
            a = prev_amt.get(str(code).zfill(6))
            return a is not None and a >= 0.8

        def auc_ok(r):
            v = vol_ratio(r)
            return r["chg"] >= -0.9 and (v is None or v >= 0)
        main_sup = [r for r in live
                    if r["code"] in main_prev and auc_ok(r) and amt_ok(r["code"])]
        old_sup = [r for r in live if r["code"] in old_prev and auc_ok(r)
                   and amt_ok(r["code"])]
        union_codes = ({r["code"] for r in main_sup}
                       | {r["code"] for r in old_sup})
        # 主体按昨日回落点数从大到小排（同点数按竞价额降序）
        main_sup.sort(key=lambda r: (-yinfo[r["code"]]["pullback_pp"],
                                     -r["amount"]))
        dip_sup = [r for r in live
                   if r["code"] in dip_prev and auc_ok(r) and amt_ok(r["code"])]
        dip_sup.sort(key=lambda r: (-yinfo[r["code"]]["recovery_pp"],
                                    -r["amount"]))
        old_only = [r for r in old_sup if r["code"] not in main_prev]
        old_only.sort(key=lambda r: -r["amount"])
        old_sup.sort(key=lambda r: -r["amount"])

        def main_fmt(rs):
            return "；".join(
                f"{r['name']} {r['code']} 竞价{r['chg']:+.2f}%"
                f"（昨振幅{yinfo[r['code']]['amplitude']:.2f}%、"
                f"开{yinfo[r['code']]['open_pct']:+.2f}%、"
                f"最高{yinfo[r['code']]['high_pct']:+.2f}%、"
                f"收{yinfo[r['code']]['chg']:+.2f}%、"
                f"回落{yinfo[r['code']]['pullback_pp']:.2f}个百分点）"
                f"额{r['amount'] / 1e8:.2f}亿"
                for r in rs)

        def old_fmt(rs):
            return "；".join(
                f"{r['name']} {r['code']} 竞价{r['chg']:+.2f}%"
                f"（{old_prev[r['code']]}，昨{yinfo.get(r['code'], {}).get('chg', 0):+.1f}%）"
                f"额{r['amount'] / 1e8:.2f}亿"
                for r in rs)
        lines.append(
            f"\n## 超预期平开/红开（昨日 {prev_date} 主体候选 {len(main_prev)} 只、"
            f"旧口径候选 {len(old_prev)} 只；今日竞价≥-0.9%且不缩量 后主体 {len(main_sup)} 只、"
            f"次要 {len(old_only)} 只、并集 {len(union_codes)} 只）\n"
            f"主体（{len(main_sup)} 只，按昨回落点数从大到小排）："
            f"{main_fmt(main_sup[:30]) or '无'}\n"
            f"次要（旧口径独有 {len(old_only)} 只，按竞价额排）："
            f"{old_fmt(old_only[:15]) or '无'}")

        def dip_fmt(rs):
            return "；".join(
                f"{r['name']} {r['code']} 竞价{r['chg']:+.2f}%"
                f"（昨振幅{yinfo[r['code']]['amplitude']:.2f}%、"
                f"开{yinfo[r['code']]['open_pct']:+.2f}%、"
                f"最低{yinfo[r['code']]['low_pct']:+.2f}%、"
                f"收{yinfo[r['code']]['chg']:+.2f}%、"
                f"收回{yinfo[r['code']]['recovery_pp']:.2f}个百分点）"
                f"额{r['amount'] / 1e8:.2f}亿"
                for r in rs)
        lines.append(
            f"\n探底回升（昨深水探底收回、主体优先不重入；今日竞价≥-0.9%且不缩量 后 {len(dip_sup)} 只、"
            f"按昨收回点数从大到小排）：{dip_fmt(dip_sup[:15]) or '无'}")
        # 大面逆势高开点名（2026-11-18 午间用户恢复并改定门槛 +2.5%；2026-11-26 用户改定 +1.5%）：
        # 昨日收盘 ≤-5% 且今日竞价 ≥+1.5%，逐只点名；次要情形整段不恢复。
        named = [r for r in live
                 if yinfo.get(r["code"], {}).get("chg", 0) <= -5
                 and r["chg"] >= 1.5 and amt_ok(r["code"])]
        named.sort(key=lambda r: -r["chg"])
        nseg = "；".join(
            f"{r['name']} {r['code']} 昨收{yinfo[r['code']]['chg']:+.2f}%"
            f" 竞价{r['chg']:+.2f}% 额{r['amount'] / 1e8:.2f}亿"
            for r in named)
        lines.append(
            f"\n## 大面逆势高开点名（昨收≤-5%、今日竞价≥+1.5%，共 {len(named)} 只）\n"
            f"{nseg or '无'}")
    else:
        lines.append("\n## 超预期平开/红开\n昨日收盘快照缺失，未算")

    prep_path = os.path.join(BASE, f"auction-prep-{date}.json")
    if os.path.exists(prep_path):
        prep = json.load(open(prep_path, encoding="utf-8"))
        cands = prep.get("candidates", {})
        snap = {r["code"]: r for r in live}
        merged = []
        for code, c in cands.items():
            r = snap.get(code)
            # 昨额硬门（2026-12-02）：预备池候选同样适用
            _a = prev_amt.get(str(code).zfill(6))
            if r and (_a is None or _a < 0.8):
                r = None
            if r:
                merged.append({**r, "theme": c.get("theme", ""), "c": c})
        m_chg = sorted(merged, key=lambda r: -r["chg"])[:30]
        lines.append(f"\n## 预备池候选（{len(merged)} 只）竞价涨幅前排\n{fmt(m_chg)}")
        m_amt = sorted(merged, key=lambda r: -r["amount"])[:20]
        lines.append(f"\n## 预备池候选竞价额前排\n{fmt(m_amt)}")
        m_deep = [r for r in merged if r["chg"] <= -4
                  and r["chg"] > limit_down_thr(r["code"])]
        m_deep.sort(key=lambda r: r["chg"])
        lines.append(f"\n## 预备池候选深水低开（竞价跌停已剔，共 {len(m_deep)} 只）\n{fmt(m_deep[:20])}")
        mild = [r for r in merged if -1 <= r["chg"] <= 3]
        if base_rows:
            mild = [(r, vol_ratio(r)) for r in mild]
            mild = [(r, v) for r, v in mild if v is not None and v > 50]
            mild.sort(key=lambda t: -t[1])
            seg = "；".join(f"{r['name']} {r['code']} {r['chg']:+.2f}% 放量{v:+.0f}%"
                            for r, v in mild[:30])
            lines.append(f"\n## 候选温和红开/平开（-1%~+3%）且放量>+50%（柚子确认口径）\n{seg or '无'}")
        else:
            lines.append(f"\n## 候选温和红开/平开（-1%~+3%，共 {len(mild)} 只，放量基线不可用）\n"
                         f"{fmt(sorted(mild, key=lambda r: -r['amount'])[:20])}")

    out = os.path.join(BASE, f"auction-digest-{date}.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"摘要已写 {out}（{os.path.getsize(out)} 字节）")
    print("\n".join(lines)[:1200])
    # 竞价提速件 2：简版素材包（机械字段＋深水/超预期草稿），失败不阻断摘要
    try:
        import subprocess
        kit = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "auction_brief_kit.py")
        r = subprocess.run([sys.executable, kit, "--date", date],
                           capture_output=True, text=True, timeout=180)
        print((r.stdout or "").strip()
              or f"素材包生成异常：{(r.stderr or '').strip()[:200]}")
    except Exception as e:
        print(f"素材包生成失败（不阻断摘要）：{e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
