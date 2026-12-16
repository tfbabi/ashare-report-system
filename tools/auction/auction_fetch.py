#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
竞价双通道竞速取数（2026-11-05 为竞价提速新建，当晚实测新浪全量约 17 秒）。

09:25 定格后由竞价任务调用一次：
- 腾讯完整版批量报价（按预备池宇宙分批 ≤60、并发 5）与新浪全市场分页快照同时跑，
  逐段先到先用、互相补缺，不再串行等一条通道超时才切另一条。
- 合并结果按历史快照的规范格式（新浪原始行构成的 JSON 数组）落盘
  ~/workspace/goals/goal/hidden_files/auction-snapshot-<日期>.json，
  腾讯命中的行用腾讯的今开/竞价额覆盖 open/trade/amount 并标 src=tencent，
  保证竞价放量筛选器（读快照本地算）与竞价较昨日对比口径不变。
- 覆盖报告写 auction-coverage-<日期>.json（总数、双通道行数、缺段、双通道对账抽样）。
- 完整性兜底（2026-11-19 保供令）：落盘行数低于 4000 只判不完整，立即自动
  重拉一次（只一次，防打爆源站），重拉结果无论行数多少都落盘；coverage 里
  attempts 字段注明每次拉取的序号与行数，attempt 为最终落盘的第几次。
- 若当前时间在 09:25:05 之前（09:24 提前启动做准备），先等待到 09:25:05 再取数。
- 单请求超时：腾讯 8s / 新浪 10s / 东财 8s；整体软上限 ~150s，到点用已合并数据落盘并报告缺口。
- 竞速优化（2026-11-20）：三通道共享覆盖检查——任一通道每完成一段就看三通道
  并集对宇宙的覆盖，缺口 ≤5 只即三池同时收工合并（个别停牌票三通道都不出
  行，为它们跑满全程不值；缺口仍写进 missing_codes 交下游补拉），不再等最
  慢通道的长尾（2026-11-20 实测：新浪 5579 行已覆盖全宇宙，主流程仍等东财
  跑完才合并，总耗时 73s；盘后复测又见新浪降级 56s、东财 14s 先完——谁慢
  不定，靠覆盖收工对两边都成立）。东财并发 5→8、单试超时 10→8s；新浪分页
  加一次重试；各池 1 秒一拍查覆盖/截止；进程落盘后直接退出不等死通道线程。
  coverage 新增 channel_elapsed_sec 逐通道耗时，供日后耗时对账。

口径：竞价价＝今开；竞价额＝09:25–09:30 窗口内累计成交额（该窗口无连续交易，即竞价额）。
腾讯成交额字段单位万元，写入时换算为元（与新浪 amount 同口径）。
"""
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.expanduser("~/workspace/goals/goal/hidden_files")
UA = {"User-Agent": "Mozilla/5.0"}
# 本机系统时区为 UTC：一切日期/时刻判断必须显式按北京时间，
# 否则 09:24 CST＝01:24 UTC 会被误判为不在竞价窗口、落盘成 .test 测试文件
# （2026-11-10、2026-11-16 两次因此重跑丢时）。
BJ = ZoneInfo("Asia/Shanghai")
TODAY = datetime.now(BJ).strftime("%Y-%m-%d")


def http_get(url, timeout):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_tencent_batch(symbols):
    # 2026-12-16 限流修复：urllib 经本机代理拉 qt.gtimg 大面积超时/截断
    # （晚间实测腾讯通道仅 240–360 只；intraday_digest 同接口走 curl
    # 5581 只全覆盖 35 秒），改 curl 传输与 digest 同路线，单批 -m 45。
    import subprocess
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    raw = subprocess.run(["curl", "-s", "-m", "45", url],
                         capture_output=True).stdout.decode("gbk", "ignore")
    out = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part.startswith("v_") or '="' not in part:
            continue
        sym = part[2:part.index("=")]
        f = part.split('="', 1)[1].rstrip('"').split("~")
        if len(f) < 38:
            continue
        code = sym[2:]
        try:
            open_px = float(f[5]); prev = float(f[4])
            amt_yuan = float(f[37]) * 10000.0
        except (ValueError, IndexError):
            continue
        if prev <= 0:
            continue
        out[code] = {"open": open_px, "prev": prev, "amount": amt_yuan}
    return out


EM_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"


def fetch_em_page(page):
    """东方财富 82.push2 全市场列表（第三通道）：f17 开盘、f18 昨收、f6 成交额（元）、f14 名称。"""
    url = ("https://82.push2.eastmoney.com/api/qt/clist/get?"
           f"pn={page}&pz=100&po=1&np=1&fltt=2&invt=2&fid=f12&fs={EM_FS}"
           "&fields=f2,f6,f12,f14,f17,f18")
    for attempt in range(3):  # 2026-12-16：代理断连率高，重试 2 次退避
        try:
            d = json.loads(http_get(url, 8))
            out = {}
            for x in d["data"]["diff"]:
                try:
                    open_px = float(x["f17"]); prev = float(x["f18"])
                    amt = float(x["f6"])
                except (TypeError, ValueError, KeyError):
                    continue
                if prev <= 0:
                    continue
                out[x["f12"]] = {"open": open_px, "prev": prev, "amount": amt}
            return out
        except Exception:
            if attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))


def fetch_sina_page(page):
    # 2026-12-16 限流修复：num=100 大响应经本机代理频繁 IncompleteRead
    # （晚间串行单页实测 5/6 失败），改 num=50 与 intraday_digest 同口径；
    # 每页重试 4 次退避 0.5/1/2s（digest 实测稳定口径），单页最终失败率
    # 从约三成降到百分级，缺页再由东财/腾讯并集补。
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"Market_Center.getHQNodeData?page={page}&num=50&sort=symbol&asc=1&node=hs_a")
    for attempt in range(4):
        try:
            raw = http_get(url, 10).decode("gbk", "ignore")
            out = {}
            for x in json.loads(raw):
                out[x.get("code", "")] = x  # 新浪原始行，原样保留
            return out
        except Exception:
            if attempt == 3:
                raise
            time.sleep(0.5 * (2 ** attempt))


MIN_COMPLETE_ROWS = 4000  # 竞价快照完整性下限（2026-11-19 保供令）：低于此行数判不完整、自动重拉一次


def _is_incomplete(n_rows):
    return n_rows < MIN_COMPLETE_ROWS


def _symbol_of(code):
    # 2026-11-10：universe 文件 symbol 可能全空（prep 数据源 close 快照
    # 无 symbol 字段），空 symbol 会让腾讯批次与落盘行全部丢 symbol，
    # 下游竞价放量筛选器因此静默丢名单——读入时一律兜底现算。
    if code.startswith("92"):
        return "bj" + code
    if code.startswith(("60", "68")):
        return "sh" + code
    return "sz" + code


def _run_pool(fn, jobs, workers, sink, deadline, probe=0, cover=None):
    # 三通道各用独立线程池并行跑：死通道（如腾讯超时）只耗自己的池，
    # 不许饿死新浪/东财。腾讯先探活：前 6 批全无返回就整条放弃，不陪它超时到底。
    # cover 不为空时：每完成一段就查三通道并集是否已覆盖全宇宙，覆盖齐
    # 立即收工（2026-11-20 竞速优化），不等最慢通道的重试长尾。
    ex = cf.ThreadPoolExecutor(max_workers=workers)
    futs = [ex.submit(fn, j) for j in jobs]
    try:
        done_n = 0
        pending = set(futs)
        stop = False
        while pending and not stop:
            try:
                # 1 秒一拍：无新完成时也醒来查 cover/deadline，
                # 不被慢通道（如腾讯 8 秒超时批）拖住收工时机
                for fut in cf.as_completed(list(pending), timeout=1.0):
                    pending.discard(fut)
                    done_n += 1
                    try:
                        sink.update(fut.result())
                    except Exception:
                        pass
                    if probe and done_n >= probe and not sink:
                        stop = True  # 探活失败，放弃该通道
                        break
                    if cover is not None and cover():
                        stop = True  # 三通道并集已覆盖全宇宙，收工合并
                        break
                    if time.time() > deadline:
                        stop = True
                        break
            except cf.TimeoutError:
                pass
            if not stop and (time.time() > deadline
                             or (cover is not None and cover())):
                stop = True
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def run_attempt(deadline_secs):
    """跑一轮三通道竞速取数，返回 (rows, cov_core)。"""
    symbols, name_map = [], {}
    upath = os.path.join(BASE, f"auction-universe-{TODAY}.json")
    if os.path.exists(upath):
        try:
            u = json.load(open(upath, encoding="utf-8"))
            for r in u.get("rows", []):
                sym = r.get("symbol") or _symbol_of(r["code"])
                name_map[r["code"]] = (sym, r.get("name", ""))
                if r.get("in_universe"):
                    symbols.append(sym)
        except Exception:
            symbols = []
    batches = [symbols[i:i + 60] for i in range(0, len(symbols), 60)]

    sina_rows, tencent, em = {}, {}, {}
    t0 = time.time()
    deadline = t0 + deadline_secs
    uni_codes = {s[2:] for s in symbols}

    def _covered():
        # 宇宙清单缺失/为空时不启用提前收工，保持原全量跑完口径。
        # 容忍 ≤5 只缺口：个别停牌/无报价代码三通道都可能不出行（实测
        # 600185），为等它们跑满全程不值——缺口照常写进 coverage 的
        # missing_codes，下游有定点补拉环节，完整性下限守卫也不受影响。
        return bool(uni_codes) and len(
            uni_codes - (set(sina_rows) | set(em) | set(tencent))) <= 5

    chan_elapsed = {}

    def _timed(key, *a, **kw):
        ts = time.time()
        try:
            _run_pool(*a, **kw)
        finally:
            chan_elapsed[key] = round(time.time() - ts, 1)

    # 外层池手动管理：退出时 shutdown(wait=False)，不许腾讯池拖住全程
    outer = cf.ThreadPoolExecutor(max_workers=3)
    try:
        # 2026-12-16 限流修复：三通道总并发 21→13（新浪4+东财4+腾讯5），
        # 本机代理扛不住 21 路大响应并发（12-15 仅拉到 819 只）；覆盖收工
        # 机制不变，正常日耗时仍在竞价窗口内。
        f_s = outer.submit(_timed, "sina", fetch_sina_page, list(range(1, 116)), 4, sina_rows, deadline, cover=_covered)
        f_e = outer.submit(_timed, "em", fetch_em_page, list(range(1, 61)), 4, em, deadline, cover=_covered)
        f_t = outer.submit(_timed, "tencent", fetch_tencent_batch, batches, 5, tencent, deadline, 6, cover=_covered)
        for fut in (f_s, f_e):
            try:
                fut.result(timeout=max(0, deadline - time.time()))
            except Exception:
                pass
        # 尽快切换（2026-11-05 用户定）：新浪＋东财已覆盖齐宇宙就不等腾讯；
        # 只有还有缺口时才给腾讯最多 30 秒补缺，超时照样往下走。
        if uni_codes - (set(sina_rows) | set(em)):
            try:
                f_t.result(timeout=min(30, max(0, deadline - time.time())))
            except Exception:
                pass
    finally:
        outer.shutdown(wait=False, cancel_futures=True)

    rows, both, err_sum, err_max = [], 0, 0.0, 0.0
    for code in sorted(set(sina_rows) | set(tencent) | set(em)):
        t = tencent.get(code)
        s = sina_rows.get(code)
        e = em.get(code)
        if s is not None:
            row = dict(s)
            if not row.get("symbol"):
                row["symbol"] = _symbol_of(code)
            if t is not None:
                try:
                    sa = float(row.get("amount") or 0)
                    if sa > 0 and t["amount"] > 0:
                        er = abs(t["amount"] - sa) / sa
                        both += 1; err_sum += er; err_max = max(err_max, er)
                except (TypeError, ValueError):
                    pass
                row["open"] = f'{t["open"]:.2f}'
                row["trade"] = f'{t["open"]:.2f}'
                row["amount"] = int(t["amount"])
                row["src"] = "tencent"
            rows.append(row)
        elif t is not None:
            sym, nm = name_map.get(code, ("", ""))
            rows.append({"symbol": sym, "code": code, "name": nm,
                         "trade": f'{t["open"]:.2f}', "settlement": f'{t["prev"]:.2f}',
                         "open": f'{t["open"]:.2f}', "amount": int(t["amount"]),
                         "src": "tencent"})
        elif e is not None:
            sym, nm = name_map.get(code, ("", ""))
            rows.append({"symbol": sym, "code": code, "name": nm,
                         "trade": f'{e["open"]:.2f}', "settlement": f'{e["prev"]:.2f}',
                         "open": f'{e["open"]:.2f}', "amount": int(e["amount"]),
                         "src": "em"})

    universe_codes = {s[2:] for s in symbols}
    missing = sorted(c for c in universe_codes
                     if c not in sina_rows and c not in tencent and c not in em)
    core = {"total_rows": len(rows), "tencent_rows": len(tencent),
            "sina_rows": len(sina_rows), "em_rows": len(em),
            "universe": len(universe_codes), "missing_codes": missing,
            "reconcile_sample": both,
            "reconcile_avg_err": round(err_sum / both, 4) if both else None,
            "reconcile_max_err": round(err_max, 4) if both else None,
            "channel_elapsed_sec": dict(chan_elapsed),
            "elapsed_sec": round(time.time() - t0, 1)}
    return rows, core


def main():
    now = datetime.now(BJ)
    target = now.replace(hour=9, minute=25, second=0, microsecond=0)
    if now < target and now.hour == 9:
        time.sleep((target - now).total_seconds())

    # 2026-12-16 限流修复：全程持跨进程拉取锁，09:30 节拍器/预热/滚动
    # 自拉排队等竞价拉完，不再叠加打源（sina_pull_lock）。
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from sina_pull_lock import sina_pull_lock
    with sina_pull_lock(timeout=240, who="auction_fetch"):
        return _main_locked()


def _main_locked():
    rows, core = run_attempt(130)
    attempts = [{"attempt": 1, "rows": len(rows), "elapsed_sec": core["elapsed_sec"]}]
    if _is_incomplete(len(rows)):
        # 完整性兜底（2026-11-19 保供令）：第 1 次拉取行数低于下限判不完整，
        # 立即自动重拉一次（只一次，防打爆源站）；重拉结果无论行数多少都落盘，
        # 第几次拉取与每次行数写进 coverage 报告并打日志。
        print(f"竞价快照完整性自检：第 1 次拉取仅 {len(rows)} 只，低于完整下限 "
              f"{MIN_COMPLETE_ROWS} 只，退避 6 秒后自动重拉一次并与首拉合并")
        time.sleep(6)  # 限流修复：重拉前退避，不立即再打一轮
        rows2, core = run_attempt(100)
        # 两拉取并集（重拉行优先）：首拉已拿到的行不因重拉更差而丢失
        merged = {r.get("code", ""): r for r in rows}
        merged.update({r.get("code", ""): r for r in rows2})
        rows = [merged[c] for c in sorted(merged) if c]
        core["total_rows"] = len(rows)
        attempts.append({"attempt": 2, "rows": len(rows),
                         "elapsed_sec": core["elapsed_sec"]})

    # 防误覆盖：只在竞价窗口（09:20–10:00）写正式快照，其余时间写 .test 后缀
    now = datetime.now(BJ)
    in_window = (now.hour == 9 and now.minute >= 20) or (now.hour == 10 and now.minute == 0)
    suffix = "" if in_window else ".test"
    with open(os.path.join(BASE, f"auction-snapshot-{TODAY}.json{suffix}"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    cov = {"date": TODAY}
    cov.update(core)
    cov["attempt"] = len(attempts)
    cov["attempts"] = attempts
    cov["incomplete"] = _is_incomplete(len(rows))
    cov["test_mode"] = bool(suffix)
    with open(os.path.join(BASE, f"auction-coverage-{TODAY}.json{suffix}"), "w", encoding="utf-8") as f:
        json.dump(cov, f, ensure_ascii=False, indent=1)
    print(f"竞价快照 {TODAY}：第 {len(attempts)} 次拉取落盘，共 {len(rows)} 只（腾讯命中 {core['tencent_rows']}、新浪 {core['sina_rows']}、"
          f"东财 {core['em_rows']}），宇宙 {core['universe']}、缺 {len(core['missing_codes'])} 只，"
          f"对账抽样 {core['reconcile_sample']} 只平均误差 {core['reconcile_avg_err']}，耗时 {core['elapsed_sec']}s"
          f"{'（测试模式，未覆盖正式快照）' if suffix else ''}")
    return 0


if __name__ == "__main__":
    _rc = main()
    sys.stdout.flush()
    # 落盘已完成：直接退出，不等已放弃通道（如全超时的腾讯）的在途线程
    # 被 atexit 逐个 join 拖住进程退出（实测可达 10 秒以上，纯空耗）。
    os._exit(_rc)
