#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘面事实底稿（2026-11-11 建，报告准时优化二期·先建脚本后报批接线）。

一张底稿供同场次各报告共读，免得每场各自拉数、各自现算宽度/梯队/涨跌停。

数据源（只读本地落盘资产；缺失时才走 market_data 现拉并在产出里注明）：
- 快照：午间 snapshots/midday-<日期>.json（新浪原始行，涨跌幅由 trade/settlement
  自算，绝不用 changepercent 字段——该字段有错值，2026-11-03 实测）；
  收盘 snapshots/close-<日期>.json（market_data.normalize 归一化行，chg_pct 已自算）；
  盘中 snapshots/intraday-latest.json（原始行，仅当 fetched_at 为目标日才用）。
- 涨跌停池：pools/zt|dt-<日期>.json（东财池口径）。
- 板块：base_info.json 东财行业二级 × 快照自算；收盘另附 boards/board-<日期>.json
  （board_series 自算 ret_1d，概念+行业）。
- 指数：qfq5y/indices/<代码>.json 当日根；无当日根且目标日=今天时现拉腾讯完整版
  （复用 intraday_digest.fetch_indices，涨跌幅现价/昨收自算）；再无则标缺失。
  注意：指数日K主档目前只更到 2026-11-06（snapshot_to_archive 只追加个股），
  历史日期的指数点位本地不可再生，底稿如实标缺，不拿现拉值冒充。

产出（~/workspace/market-data/）：
- fact-sheet-<日期>-<场次>.json  结构化全量（每数字带 caliber 口径字段）
- fact-sheet-<日期>-<场次>.md    紧凑摘要（目标 ≤2KB 量级，供任务侧直接读）

用法：market_fact_sheet.py --date 2026-11-11 --session midday|close|intraday
无第三方依赖，仅标准库（同目录 import market_data / intraday_digest 做兜底与指数）。
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.expanduser('~/workspace/market-data')
SNAP_DIR = os.path.join(ROOT, 'snapshots')
POOL_DIR = os.path.join(ROOT, 'pools')
CST = timezone(timedelta(hours=8))

INDEX_FILES = {'000001': '上证指数', '399001': '深证成指', '399006': '创业板指', '000688': '科创50'}


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


# ---------------- 快照 ----------------

def load_snapshot(date, session):
    """返回 (rows统一格式, 来源说明)。统一格式字段：
    code/name/pct(自算)/amount_yi/volume/turnover。
    本地缺失时走 market_data 现拉（仅 close/intraday 有现拉路径），来源注明现拉。"""
    if session == 'midday':
        p = os.path.join(SNAP_DIR, f'midday-{date}.json')
        if os.path.exists(p):
            d = load_json(p)
            tick = datetime.fromtimestamp(d['fetched_at'], CST).strftime('%H:%M:%S') if d.get('fetched_at') else '?'
            return norm_raw(d['rows']), f'本地落盘 midday 快照（{tick} 定格）', False
        return None, f'本地无 midday-{date}.json（午间快照只在当日 11:30 后落盘，不可事后补拉）', False
    if session == 'close':
        p = os.path.join(SNAP_DIR, f'close-{date}.json')
        if os.path.exists(p):
            d = load_json(p)
            return norm_close(d['rows']), f'本地落盘 close 快照（{d.get("fetched_at", "?")}）', False
        # 兜底现拉：仅当目标日就是今天才有意义（拉到的即今日收盘）
        if date == datetime.now(CST).strftime('%Y-%m-%d'):
            sys.path.insert(0, HERE)
            import market_data
            rows = market_data.build(date)
            return norm_close(rows), '本地缺失→market_data 现拉收盘快照（当日）', True
        return None, f'本地无 close-{date}.json 且非当日，不现拉冒充', False
    # intraday
    p = os.path.join(SNAP_DIR, 'intraday-latest.json')
    if os.path.exists(p):
        d = load_json(p)
        fdate = datetime.fromtimestamp(d.get('fetched_at', 0), CST).strftime('%Y-%m-%d')
        if fdate == date and len(d.get('rows', [])) >= 3000:
            tick = datetime.fromtimestamp(d['fetched_at'], CST).strftime('%H:%M:%S')
            return norm_raw(d['rows']), f'本地 intraday-latest 快照（{tick}）', False
        return None, f'intraday-latest 为 {fdate} 的数据，与目标日 {date} 不符，不用', False
    return None, '本地无 intraday-latest.json', False


def norm_raw(rows):
    """新浪原始行 → 统一格式。涨跌幅自算：trade/settlement-1（round 2 位）。
    trade=0 的停牌票 pct 记 0 并以 volume=0 标记，宽度统计时剔除。"""
    out = []
    for r in rows:
        t, s = fnum(r.get('trade')), fnum(r.get('settlement'))
        pct = round((t / s - 1) * 100, 2) if s and t else 0.0
        out.append({'code': str(r.get('code', '')).zfill(6), 'name': r.get('name', ''),
                    'pct': pct, 'amount_yi': round(fnum(r.get('amount')) / 1e8, 4),
                    'volume': fnum(r.get('volume')), 'turnover': fnum(r.get('turnoverratio'))})
    return out


def norm_close(rows):
    out = []
    for r in rows:
        out.append({'code': str(r.get('code', '')).zfill(6), 'name': r.get('name', ''),
                    'pct': fnum(r.get('chg_pct')), 'amount_yi': fnum(r.get('amount_yi')),
                    'volume': fnum(r.get('volume')), 'turnover': fnum(r.get('turnover'))})
    return out


# ---------------- 涨跌停口径 ----------------

def limit_pct(code):
    """板块真实涨跌幅限：北交所 30%、创业板/科创 20%、其余 10%。"""
    if code.startswith(('920',)) or (code.startswith(('8', '4')) and not code.startswith('688')):
        return 30.0
    if code.startswith(('300', '301', '688', '689')):
        return 20.0
    return 10.0


def zt_dt_self(rows):
    """快照自算涨跌停（剔无成交）：两套口径并存——
    strict：板块真实限价阈值（10%→9.8 / 20%→19.6 / 30%→29.7，容价格四舍五入）；
    digest：沿 intraday_digest 旧阈值（双创 19.6、其余含北交所一律 9.8），
    供与历史报告对账（旧报告涨停数出自此口径，北交所会多计未封板票）。"""
    strict_up = strict_dn = dig_up = dig_dn = 0
    for r in rows:
        if r['volume'] <= 0:
            continue
        lim = limit_pct(r['code'])
        thr = lim - 0.3 if lim == 30.0 else lim * 0.98
        if r['pct'] >= thr:
            strict_up += 1
        if r['pct'] <= -thr:
            strict_dn += 1
        dthr = 19.6 if r['code'].startswith(('300', '301', '688', '689')) else 9.8
        if r['pct'] >= dthr:
            dig_up += 1
        if r['pct'] <= -dthr:
            dig_dn += 1
    return strict_up, strict_dn, dig_up, dig_dn


# ---------------- 指数 ----------------

def load_indices(date, session='close'):
    """本地指数日K当日根优先；目标日=今天且无当日根时现拉腾讯（复用 digest）。
    午间场次例外：现拉只能在 11:25–11:40 窗口内取（拉到的才是午间定格值），
    窗口外拉到的是收盘值，不许冒充午间点位——标缺失。"""
    out, notes = [], []
    need_live = False
    for code, name in INDEX_FILES.items():
        p = os.path.join(ROOT, 'qfq5y', 'indices', f'{code}.json')
        bar = None
        if os.path.exists(p):
            rows = load_json(p)
            for row in rows:
                if row['date'] == date:
                    bar = row
                    prev = rows[rows.index(row) - 1] if rows.index(row) > 0 else None
                    break
        if bar and prev:
            pct = round((bar['close'] / prev['close'] - 1) * 100, 2)
            out.append({'name': name, 'close': bar['close'], 'pct': pct, 'caliber': '本地指数日K主档'})
        else:
            need_live = True
    if out and not need_live:
        return out, '本地指数日K主档'
    if date == datetime.now(CST).strftime('%Y-%m-%d'):
        if session == 'midday' and not ('11:25' <= datetime.now(CST).strftime('%H:%M') <= '11:40'):
            return out, '本地指数档无当日根；午间点位未归档，现拉窗口已过（拉到的是收盘值，不冒充）——指数缺失'
        sys.path.insert(0, HERE)
        try:
            import intraday_digest
            live = intraday_digest.fetch_indices()
        except Exception:
            live = None
        if live:
            now = datetime.now(CST).strftime('%H:%M:%S')
            return [{'name': n, 'close': p, 'pct': round(c, 2),
                     'caliber': f'现拉腾讯完整版（{now} 时点值）'} for n, p, c in live], \
                   f'本地指数档无当日根→现拉腾讯（{now} 时点；午间场次勿用收盘后拉的值冒充午间点位）'
    return out, '本地指数日K主档无当日根（主档只更到 2026-11-06）、且非当日不可现拉——指数点位缺失'


# ---------------- 板块 ----------------

def sector_from_snapshot(rows):
    """东财行业二级（base_info）×快照自算：成员 ≥15 的行业，按成员平均涨幅排。"""
    p = os.path.join(ROOT, 'base_info.json')
    if not os.path.exists(p):
        return None
    base = load_json(p)
    agg = {}
    for r in rows:
        if r['volume'] <= 0:
            continue
        ind = (base.get(r['code']) or {}).get('industry') or ''
        if not ind:
            continue
        a = agg.setdefault(ind, {'n': 0, 'sum': 0.0, 'adv': 0})
        a['n'] += 1
        a['sum'] += r['pct']
        if r['pct'] > 0:
            a['adv'] += 1
    items = [{'name': k, 'avg_pct': round(v['sum'] / v['n'], 2), 'n': v['n'],
              'adv_ratio': round(v['adv'] / v['n'] * 100, 1)}
             for k, v in agg.items() if v['n'] >= 15]
    items.sort(key=lambda x: x['avg_pct'], reverse=True)
    return {'caliber': '快照自算×base_info东财行业二级（成员≥15，等权平均）',
            'strong': items[:5], 'weak': items[-5:][::-1]}


def sector_from_boards(date):
    p = os.path.join(ROOT, 'boards', f'board-{date}.json')
    if not os.path.exists(p):
        return None
    d = load_json(p)
    boards = sorted(d.get('boards', []), key=lambda b: b.get('ret_1d_pct', 0), reverse=True)
    pick = lambda b: {'name': b['name'], 'type': b.get('type', ''), 'ret_1d_pct': b.get('ret_1d_pct'),
                      'breadth': b.get('breadth'), 'members': b.get('members')}
    return {'caliber': 'board_series 当日文件（成分日K自算 ret_1d，概念+行业混合）',
            'strong': [pick(b) for b in boards[:5]], 'weak': [pick(b) for b in boards[-5:][::-1]]}


# ---------------- 梯队 ----------------

def ladder(date, session, rows, pool_zt):
    if pool_zt is not None and session == 'close':
        lbc = Counter(x.get('lbc') or 1 for x in pool_zt)
        top = max(lbc) if lbc else 0
        names = [x['name'] for x in pool_zt if (x.get('lbc') or 1) == top]
        return {'caliber': '东财涨停池 lbc 字段（收盘归档）', 'max_lbc': top,
                'max_names': names, 'ge2': sum(v for k, v in lbc.items() if k >= 2),
                'dist': {str(k): lbc[k] for k in sorted(lbc)}}
    # 盘中/午间无池归档：今日自算涨停 ∩ 昨日涨停池 ≈ 连板≥2（近似）
    prev = prev_trading_date(date)
    prev_pool = load_pool(prev, 'zt') if prev else None
    if prev_pool is None or rows is None:
        return {'caliber': '无昨日池归档，梯队缺失', 'max_lbc': None}
    prev_codes = {x['code'] for x in prev_pool}
    def _at_limit(r):
        lim = limit_pct(r['code'])
        return r['pct'] >= (lim - 0.3 if lim == 30.0 else lim * 0.98)
    cont = [r for r in rows if r['volume'] > 0 and _at_limit(r) and r['code'] in prev_codes]
    cont.sort(key=lambda r: -r['amount_yi'])
    return {'caliber': f'近似：今日快照自算涨停∩{prev}东财涨停池=连板≥2（盘中无池归档，不知确切板数）',
            'ge2_approx': len(cont), 'names': [r['name'] for r in cont[:10]]}


def prev_trading_date(date):
    p = os.path.join(ROOT, 'breadth_series.json')
    if os.path.exists(p):
        days = sorted(load_json(p).get('series', {}).keys())
        prev = [d for d in days if d < date]
        return prev[-1] if prev else None
    return None


def load_pool(date, kind):
    p = os.path.join(POOL_DIR, f'{kind}-{date}.json')
    if os.path.exists(p):
        d = load_json(p)
        if d.get('count', 0) > 0 or os.path.getsize(p) > 60:
            return d.get('pool', [])
        return d.get('pool', [])  # count=0 也是有效归档（当日真无跌停等），池文件在即认
    return None


# ---------------- 主流程 ----------------

def build(date, session):
    sheet = {'date': date, 'session': session,
             'built_at': datetime.now(CST).isoformat(timespec='seconds'), 'sources': {}}
    rows, src_note, live = load_snapshot(date, session)
    sheet['sources']['snapshot'] = src_note
    sheet['snapshot_live_fetched'] = live
    if rows is None:
        sheet['error'] = src_note
        return sheet
    traded = [r for r in rows if r['volume'] > 0]
    sheet['breadth'] = {
        'n_total': len(rows), 'n_traded': len(traded), 'n_notraded': len(rows) - len(traded),
        'adv': sum(1 for r in traded if r['pct'] > 0), 'dec': sum(1 for r in traded if r['pct'] < 0),
        'flat': sum(1 for r in traded if r['pct'] == 0),
        'caliber': '快照自算涨跌幅（昨收基准、未复权），剔除无成交（停牌）行'}
    su, sd, du, dd = zt_dt_self(rows)
    sheet['zt_dt_self'] = {'zt_strict': su, 'dt_strict': sd, 'zt_digest': du, 'dt_digest': dd,
                           'caliber': '快照自算；strict=板块真实限价阈值，digest=旧报告阈值（北交所按10%计）'}
    sheet['amount_yi'] = {'value': round(sum(r['amount_yi'] for r in rows), 1),
                          'caliber': '快照成交额求和，全市场含北交所，自算'}
    pool_zt, pool_dt = load_pool(date, 'zt'), load_pool(date, 'dt')
    if session != 'close':
        # 池归档是收盘口径：午间/盘中场次引用当日池文件＝拿收盘数冒充午间，禁用
        sheet['pools'] = {'zt_count': None, 'dt_count': None,
                          'caliber': '东财池为收盘归档口径，本场次不适用（防时点错位）'}
        sheet['sources']['pools'] = '不适用（池是收盘归档）'
        pool_zt = None  # 梯队改走近似口径
    else:
        sheet['pools'] = {
            'zt_count': len(pool_zt) if pool_zt is not None else None,
            'dt_count': len(pool_dt) if pool_dt is not None else None,
            'caliber': '东方财富涨停/跌停池归档（池口径与快照自算有差异，引用须注明）'}
        sheet['sources']['pools'] = '本地池归档' if pool_zt is not None else '本地无当日池归档'
    idx, idx_note = load_indices(date, session)
    sheet['indices'] = idx
    sheet['sources']['indices'] = idx_note
    sheet['ladder'] = ladder(date, session, rows, pool_zt)
    sec = sector_from_snapshot(rows)
    if sec:
        sheet['sectors_industry'] = sec
    if session == 'close':
        sb = sector_from_boards(date)
        if sb:
            sheet['sectors_board'] = sb
    # 宽度序列对账位（收盘）：同日 breadth_series 条目并存，差异在 JSON 里可查
    p = os.path.join(ROOT, 'breadth_series.json')
    if os.path.exists(p):
        ent = (load_json(p).get('series') or {}).get(date)
        if ent:
            sheet['breadth_series_entry'] = ent
    return sheet


def render_md(sheet):
    date, session = sheet['date'], sheet['session']
    label = {'midday': '午间', 'close': '收盘', 'intraday': '盘中'}[session]
    L = [f"# 盘面底稿 {date} {label}"]
    if sheet.get('error'):
        L.append(f"⚠️ 快照缺失：{sheet['error']}")
        return '\n'.join(L) + '\n'
    if sheet['indices']:
        L.append('指数：' + '｜'.join(f"{i['name']} {i['close']:,.2f} {i['pct']:+.2f}%" for i in sheet['indices'])
                 + f"（{sheet['sources']['indices']}）")
    else:
        L.append(f"指数：缺失（{sheet['sources']['indices']}）")
    b, z, amt, pools = sheet['breadth'], sheet['zt_dt_self'], sheet['amount_yi'], sheet['pools']
    zt_pool = f"，东财池 {pools['zt_count']} 只" if pools['zt_count'] is not None else ''
    dt_pool = f"，东财池 {pools['dt_count']} 只" if pools['dt_count'] is not None else ''
    L.append(f"宽度（快照自算，剔无成交{b['n_notraded']}只）：涨 {b['adv']}／跌 {b['dec']}／平 {b['flat']}"
             f"｜涨停 {z['zt_strict']}（严格板限；旧口径 {z['zt_digest']}）{zt_pool}"
             f"｜跌停 {z['dt_strict']}（旧口径 {z['dt_digest']}）{dt_pool}"
             f"｜成交 {amt['value']:,.0f} 亿（含北交所）")
    lad = sheet['ladder']
    if lad.get('max_lbc'):
        L.append(f"梯队（东财池）：最高 {lad['max_lbc']} 板（{'、'.join(lad['max_names'][:4])}）｜连板≥2 共 {lad['ge2']} 只")
    elif lad.get('ge2_approx') is not None:
        L.append(f"梯队（近似）：连板≥2 约 {lad['ge2_approx']} 只（{'、'.join(lad.get('names', [])[:6])}）")
    sec = sheet.get('sectors_industry')
    if sec:
        L.append('强行业（均涨幅）：' + '、'.join(f"{s['name']} {s['avg_pct']:+.2f}%" for s in sec['strong'][:3]))
        L.append('弱行业：' + '、'.join(f"{s['name']} {s['avg_pct']:+.2f}%" for s in sec['weak'][:3]))
    sb = sheet.get('sectors_board')
    if sb:
        L.append('强板块（board自算）：' + '、'.join(f"{s['name']} {s['ret_1d_pct']:+.2f}%" for s in sb['strong'][:3]))
        L.append('弱板块：' + '、'.join(f"{s['name']} {s['ret_1d_pct']:+.2f}%" for s in sb['weak'][:3]))
    L.append(f"数据源：{sheet['sources']['snapshot']}；池：{sheet['sources']['pools']}")
    return '\n'.join(L) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--session', required=True, choices=['midday', 'close', 'intraday'])
    ap.add_argument('--out-dir', default=ROOT)
    args = ap.parse_args()
    t0 = time.time()
    sheet = build(args.date, args.session)
    md = render_md(sheet)
    base = os.path.join(args.out_dir, f'fact-sheet-{args.date}-{args.session}')
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(sheet, f, ensure_ascii=False, indent=1)
    with open(base + '.md', 'w', encoding='utf-8') as f:
        f.write(md)
    sheet['_timing'] = {'elapsed_sec': round(time.time() - t0, 2), 'md_bytes': len(md.encode('utf-8'))}
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(sheet, f, ensure_ascii=False, indent=1)
    sys.stdout.write(md)
    print(f"[fact_sheet] elapsed={sheet['_timing']['elapsed_sec']}s md={sheet['_timing']['md_bytes']}B -> {base}.json/.md", file=sys.stderr)
    return 0 if not sheet.get('error') else 1


if __name__ == '__main__':
    sys.exit(main())
