# -*- coding: utf-8 -*-
"""行情主档每日增量：~/workspace/market-data/qfq5y/（前复权日K）

2026-11-11 瘦身（用户定，优化第 1 条）：15:10 收盘快照已经把今日一根追加进主档，
晚间再全量逐只拉尾部 15 根是重复劳动（2026-11-10 晚拉 4595 只、986 只失败重试、
耗时 71.9 分钟）。新逻辑：先纯本地扫描算「拉取计划」，只拉三类——
  ① missing：无档/缺今日根/今日根与收盘快照 OHLC 对不上（尾部 15 根合并）；
  ② exdiv：除权日在最近 15 个交易日内（除权锚点校对，尾部 15 根重拉，不许跳过）；
  ③ broken：档损坏/薄档断档/历史快照有成交却缺根（全量重拉）。
其余（档内今日根与快照逐根对得上）一律跳过。单只拉取失败最多重试 1 次，
仍失败的写入 market-data/keeper_retry_next.json，次晚开跑先消费该清单，不当晚死磕。
920 段深历史源未通、挂账在 backfill_qfq_gaps.py，其薄档不进 broken（靠快照逐日追加保鲜）。
保留职责：除权锚点校对＋缺失补全。并发 5。日志 update.log。
用法：python3 update_archive_daily.py [--date YYYY-MM-DD] [--dry-run]
（--dry-run 只算计划、不拉不写，供演练/预估今晚拉取量。）
"""
import argparse, csv, json, os, sys, time, random, urllib.request, concurrent.futures
from datetime import date, timedelta

BASE = os.path.expanduser('~/workspace/market-data/qfq5y')
MD = os.path.expanduser('~/workspace/market-data')
TARGET_START = '2021-11-08'
LOG = open(os.path.join(BASE, 'update.log'), 'a', encoding='utf-8')
RETRY_NEXT = os.path.join(MD, 'keeper_retry_next.json')
OHLC_TOL = 0.011  # 与 snapshot_to_archive 的不一致判定同口径

def log(msg):
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + msg
    print(line, flush=True); LOG.write(line + '\n'); LOG.flush()

def mkt(c):
    return 'sh' if c.startswith('6') else ('sz' if c.startswith(('0', '2', '3')) else 'bj')

def fetch_raw(sym, rng=None, count=800):
    param = f'{sym},day,{rng[0]},{rng[1]},{count},qfq' if rng else f'{sym},day,,,{count},qfq'
    url = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=' + param
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
    node = d['data'][sym]
    rows = node.get('qfqday') or node.get('day') or []
    return [{'date': r[0], 'open': float(r[1]), 'close': float(r[2]),
             # vol 单位＝手（腾讯 fqkline r[5] 原口径，与主档全档统一，2026-11-27 对拍确认）
             'high': float(r[3]), 'low': float(r[4]), 'vol': float(r[5])} for r in rows]

def full(code):
    sym = mkt(code) + code
    rows = fetch_raw(sym)
    if not rows: return rows
    earliest, tries = rows[0]['date'], 0
    while earliest > TARGET_START and tries < 3:
        e = date.fromisoformat(earliest)
        older = fetch_raw(sym, ((e - timedelta(days=760)).isoformat(), (e - timedelta(days=1)).isoformat()))
        if not older: break
        seen = {r['date'] for r in rows}
        rows = sorted([r for r in older if r['date'] not in seen] + rows, key=lambda r: r['date'])
        earliest, tries = rows[0]['date'], tries + 1
    return [r for r in rows if r['date'] >= '2021-01-01']

def one(item):
    """(code, mode)：mode=tail 尾部 15 根合并；mode=full 全量重拉（只在不短于旧档时覆盖）。"""
    code, mode = item
    path = os.path.join(BASE, code + '.json')
    for attempt in range(2):  # 初拉＋最多重试 1 次；再失败入次日补拉清单
        try:
            if mode == 'full':
                rows = full(code)
                if not rows: return code, 'empty', 0
                old = []
                if os.path.exists(path):
                    try: old = json.load(open(path))
                    except Exception: old = []
                if len(rows) < len(old): return code, 'kept', 0
                newn = len({r['date'] for r in rows} - {r['date'] for r in old})
                json.dump(rows, open(path, 'w'))
                return code, ('created' if not old else 'updated'), newn
            if os.path.exists(path):
                old = json.load(open(path))
                tail = fetch_raw(mkt(code) + code, count=15)
                if not tail: return code, 'empty', 0
                cut = tail[0]['date']
                merged = [r for r in old if r['date'] < cut] + tail
                merged.sort(key=lambda r: r['date'])
                newn = sum(1 for r in merged if r not in old)
                json.dump(merged, open(path, 'w'))
                return code, 'updated', newn
            rows = full(code)
            json.dump(rows, open(path, 'w'))
            return code, 'created', len(rows)
        except Exception:
            time.sleep(2 + attempt * 3 + random.random())
    return code, 'fail', 0

# ---------------- 拉取计划（纯本地扫描，零网络） ----------------

def _snap_traded(row):
    return bool(row) and (row.get('close') or 0) > 0 and (row.get('volume') or 0) > 0

def _bar_match(bar, srow):
    return all(abs(float(bar[k]) - float(srow[k])) <= OHLC_TOL
               for k in ('open', 'close', 'high', 'low'))

def compute_plan(codes, target):
    """返回 (plan, info)：plan=[(code, cls, mode)] 只含要拉的；info 为计数与口径。
    分类优先级：broken（全量）> exdiv（尾校对）> missing（尾合并）；其余跳过。"""
    t0 = time.time()
    snap = None
    snap_path = os.path.join(MD, 'snapshots', f'close-{target}.json')
    if os.path.exists(snap_path):
        d = json.load(open(snap_path))
        if d.get('date') == target:
            snap = {r['code']: r for r in d.get('rows', []) if r.get('code')}
    # 逐档摘要：只留计数/首末日/今日根/近 100 日日期集，不留全量行（内存友好）
    recent_from = (date.fromisoformat(target) - timedelta(days=100)).isoformat()
    summ, all_dates = {}, set()
    for code in codes:
        path = os.path.join(BASE, code + '.json')
        if not os.path.exists(path):
            summ[code] = None
            continue
        try:
            rows = json.load(open(path))
        except Exception:
            summ[code] = {'corrupt': True, 'n': 0, 'first': None, 'today': None, 'recent': set()}
            continue
        dates = [r['date'] for r in rows]
        all_dates.update(dates)
        summ[code] = {'n': len(rows), 'first': dates[0] if dates else None,
                      'today': next((r for r in rows if r['date'] == target), None),
                      'recent': {d for d in dates if d >= recent_from}}
    cal = sorted(d for d in all_dates if d <= target)
    win15 = cal[-15:]
    win15set = set(win15)
    # 除权集合：除权日落在最近 15 个交易日内
    exdiv = set()
    try:
        ev = json.load(open(os.path.join(MD, 'exdiv_calendar.json'))).get('events', [])
        exdiv = {e['code'] for e in ev if e.get('ex_date') in win15set}
    except Exception as e:
        log(f'exdiv calendar load failed: {e}')
    # 历史快照缺根（broken）：近 15 交易日内有 close 快照的日期（除目标日），
    # 快照里成交了、档里却没这根，且该档当时已存在（首根不晚于该日）
    gap_bad = set()
    for d in win15:
        if d == target:
            continue
        p = os.path.join(MD, 'snapshots', f'close-{d}.json')
        if not os.path.exists(p):
            continue
        try:
            srows = json.load(open(p)).get('rows', [])
        except Exception:
            continue
        for r in srows:
            code = r.get('code')
            s = summ.get(code)
            if (code and _snap_traded(r) and s and not s.get('corrupt')
                    and s['first'] and s['first'] <= d and d not in s['recent']):
                gap_bad.add(code)
    # 次日补拉清单（昨晚失败的）：今晚强制纳入、先拉
    retry_prev = set()
    try:
        if os.path.exists(RETRY_NEXT):
            retry_prev = {c for c in json.load(open(RETRY_NEXT)).get('codes', [])}
            retry_prev &= set(codes)
    except Exception as e:
        log(f'retry list load failed: {e}')
    plan, skip, retry_forced = [], 0, 0
    cnt = {'missing': 0, 'exdiv': 0, 'broken': 0}
    for code in codes:
        s = summ[code]
        cls = mode = None
        if s is None:
            cls, mode = 'missing', 'full'      # 无档（新股等）→ 全量建档
        elif s.get('corrupt') or s['n'] == 0:
            cls, mode = 'broken', 'full'
        elif code in gap_bad:
            cls, mode = 'broken', 'full'
        elif (s['n'] < 130 and not code.startswith('920') and s['first']
              and (date.fromisoformat(target) - date.fromisoformat(s['first'])).days > 200):
            cls, mode = 'broken', 'full'       # 薄档断档；920 段挂账在 backfill、不在此列
        elif code in exdiv:
            cls, mode = 'exdiv', 'tail'        # 除权锚点校对，尾部 15 根重拉，不许跳过
        elif snap is None:
            cls, mode = 'missing', 'tail'      # 无收盘快照可对 → 回退旧行为
        elif s['today'] is None:
            cls, mode = 'missing', 'tail'      # 缺今日根
        elif not _snap_traded(snap.get(code)):
            cls, mode = 'missing', 'tail'      # 快照无此票/今日未成交，无从对账 → 拉尾核对
        elif not _bar_match(s['today'], snap[code]):
            cls, mode = 'missing', 'tail'      # 今日根与快照对不上
        if cls is None:
            if code in retry_prev:
                cls, mode = 'missing', 'tail'
                retry_forced += 1
            else:
                skip += 1
                continue
        cnt[cls] += 1
        plan.append((code, cls, mode))
    plan.sort(key=lambda x: 0 if x[0] in retry_prev else 1)  # 补拉清单先行
    info = {'total': len(codes), 'skip': skip, 'pull': len(plan),
            'missing': cnt['missing'], 'exdiv': cnt['exdiv'], 'broken': cnt['broken'],
            'retry_in': len(retry_prev), 'retry_forced': retry_forced,
            'snap': 'ok' if snap is not None else 'MISSING',
            'win15': win15, 'scan_s': round(time.time() - t0, 1)}
    return plan, info

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=date.today().isoformat())
    ap.add_argument('--dry-run', action='store_true', help='只算拉取计划、不拉不写')
    args = ap.parse_args()
    target = args.date
    uni = os.path.expanduser('~/workspace/stock-screener/全市场快照-2026-10-22.csv')
    codes = []
    with open(uni, encoding='utf-8-sig') as f:
        for row in csv.reader(f):
            if row and len(row[0]) == 6 and row[0].isdigit(): codes.append(row[0])
    # 股票池并入 base_info（每晚由 market_data.build 刷新）：静态 CSV 是 2026-10-22 的表，
    # 之后的新股（如 001381 皇冠新材、920 北交所新股）不在表里、永远进不了增量——2026-11-08 补此并集。
    try:
        bi = json.load(open(os.path.expanduser('~/workspace/market-data/base_info.json')))
        codes = sorted(set(codes) | set(bi.keys()))
    except Exception as e:
        log(f'base_info union failed: {e}')
    plan, info = compute_plan(codes, target)
    log(f"increment plan date={target} total={info['total']} skip={info['skip']} pull={info['pull']} "
        f"missing={info['missing']} exdiv={info['exdiv']} broken={info['broken']} "
        f"retry_in={info['retry_in']} retry_forced={info['retry_forced']} "
        f"snap={info['snap']} scan={info['scan_s']}s")
    if args.dry_run:
        print('DRY-RUN: plan only, no pull, no write')
        return
    stat = {'updated': 0, 'created': 0, 'fail': 0, 'empty': 0, 'kept': 0}
    fails = []
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        for code, st, _ in ex.map(one, [(c, m) for c, _, m in plan]):
            stat[st if st in stat else 'fail'] += 1
            if st == 'fail':
                fails.append(code)
    el = int(time.time() - t0)
    # 失败入次日补拉清单（覆盖写：只留今晚仍失败的，次晚先行消费）
    try:
        json.dump({'date': target, 'codes': sorted(fails)},
                  open(RETRY_NEXT, 'w'), ensure_ascii=False)
    except Exception as e:
        log(f'retry list write failed: {e}')
    log(f"increment done total={info['total']} skipped={info['skip']} pulled={info['pull']} "
        f"missing={info['missing']} exdiv={info['exdiv']} broken={info['broken']} "
        f"updated={stat['updated']} created={stat['created']} empty={stat['empty']} "
        f"kept={stat['kept']} fail={stat['fail']} retry_next={len(fails)} elapsed={el}s")
    try:
        json.dump({'date': target, **info, **stat, 'retry_next': len(fails),
                   'pull_elapsed_s': el,
                   'at': time.strftime('%Y-%m-%d %H:%M:%S')},
                  open(os.path.join(MD, 'increment_status.json'), 'w'),
                  ensure_ascii=False, indent=1)
    except Exception as e:
        log(f'increment status write failed: {e}')
    # 共享数据层日维护：基础信息表＋收盘快照＋当日涨跌停池（失败不影响日K增量结果）
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import market_data
        market_data.build()
        market_data.pools(1)
        market_data.fetch_exdiv('2021-01-01')
        market_data.fetch_events()
        log('market_data refresh ok')
    except Exception as e:
        log(f'market_data refresh failed: {e}')
    try:
        import emotion_series
        emotion_series.main()
        log('emotion series ok')
    except Exception as e:
        log(f'emotion series failed: {e}')
    try:
        import time as _t
        cp = os.path.expanduser('~/workspace/market-data/concepts.json')
        # 2026-11-27 修：概念表重建正式挂入夜间守护链——旧闸 6 天（周更）
        # 导致口径最长旧一周、靠手动补；改 20 小时闸：守护每晚跑一次，
        # 等效每晚重建（当日已重建则跳过），失败不阻断主增量（同 exdiv 段）。
        if (not os.path.exists(cp)) or (_t.time() - os.path.getmtime(cp) > 20 * 3600):
            import build_concepts
            build_concepts.main()
            log('concepts refreshed')
    except Exception as e:
        log(f'concepts refresh failed: {e}')
    # 题材周期台账刷新（全量重算，秒级；失败不阻断主流程）
    try:
        import theme_cycle
        theme_cycle.main()
        log('theme cycle ok')
    except Exception as e:
        log(f'theme cycle failed: {e}')
    # 题材周期摘要（台账紧凑版，供各场选股读取；失败不阻断主流程）
    try:
        import theme_cycle_digest
        theme_cycle_digest.main()
        log('theme cycle digest ok')
    except Exception as e:
        log(f'theme cycle digest failed: {e}')
    # 异动逻辑卡生成（当日版，盘中查卡用；失败不阻断主流程）
    try:
        import logic_cards
        logic_cards.main()
        log('logic cards ok')
    except Exception as e:
        log(f'logic cards failed: {e}')
    # 股东池每日更新（2026-12-18 用户定：全市场落盘、变更才更；失败不阻断）
    try:
        import holder_pool
        holder_pool.update()
        log('holder pool ok')
    except Exception as e:
        log(f'holder pool failed: {e}')
    # 汇总行再打一次：keeper_status 的 detail 取 stdout 末尾数行，保证计数在看板上可见
    log(f"increment summary date={target} skip={info['skip']} pull={info['pull']} "
        f"missing={info['missing']} exdiv={info['exdiv']} broken={info['broken']} "
        f"fail={stat['fail']} retry_next={len(fails)} pull_elapsed={el}s")

if __name__ == '__main__':
    main()
