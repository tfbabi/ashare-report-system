#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件日历引擎（2026-11-27 用户定：由新股 T-1 提示举一反三）。

股票池 = 关注池（watch-pool.json：持仓＋关注）＋最近 5 个交易日提及注册表代码集。
事件类与数据源（2026-11-27 逐类实测）：
  1. 限售解禁  东财数据中心 RPT_LIFT_STAGE（实时拉窗＋本地过滤）；
               本地 events_lift.json 作兜底（无占流通比时降级用占总股本比并标注）。
               提示节奏：T-3、T-1 各一次（状态去重）。
  2. 业绩预告  本地 events_forecast.json（东财 RPT_PUBLIC_OP_NEWPREDICT，数据守护每晚刷新）。
               预告公告日无法预知，数据里出现 notice_date<=次日 的即纳入（多为当日刚披露）。
  3. 除权除息  本地 exdiv_calendar.json（东财 RPT_SHAREBONUS_DET 全量）；T-1 提示。
  4. 财报披露预约日 —— 拉不通：东财数据中心 12 个候选报表名全部「报表配置不存在」，跳过。
  5. 大股东增减持计划起始/到期 —— 拉不通：6 个候选报表名全部不存在
     （与 market_data.fetch_events 既有结论一致：减持计划预披露无现成报表），跳过。

每晚生成《事件日历-<次日>.md》（未来 3 天命中逐行），落 market-data/。
钩子模式（--auto --lane watch|mentions）：19:55–21:30 窗口内、每 lane 每日只跑一次；
有「新到提示时点」的事件才 wake，载荷带事件行与目标说明；无则 silent。
干跑：--dry-run [--days N] [--from YYYY-MM-DD] 只打印不写状态、不落盘日历文件。
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Shanghai')  # VM 时钟为 UTC，窗口/日期判断必须走北京时间

WS = os.path.expanduser('~/workspace')
MD = os.path.join(WS, 'market-data')
WATCH_POOL = os.path.join(WS, 'goals/zhongke-chuangda-margin-t-trading/hidden_files/watch-pool.json')
STATE_PATH = os.path.expanduser('~/hooks/state/event-calendar.json')

WATCH_CHAT = 'a6770c82-4610-44dc-abef-83ae9299b76b'   # 长线关注专用聊天
DELIVERY_CHAT = '2fa430c7-72f7-43fb-b8cc-ffd84d61a2d2'  # 定时交付聊天


def load_pool():
    watch = {}
    try:
        for p in json.load(open(WATCH_POOL))['pool']:
            watch[p['code']] = {'name': p['name'], 'role': p.get('role', '')}
    except Exception:
        pass
    mentions = {}
    import glob
    files = sorted(glob.glob(os.path.join(MD, 'mentions-*-close.json')))[-5:]
    for f in files:
        try:
            for r in json.load(open(f))['rows']:
                mentions.setdefault(r['code'], r['name'])
        except Exception:
            continue
    return watch, mentions


def fetch_lift(today, horizon_days=45):
    """实时拉解禁窗。返回 (events, source_note)。events 字段统一：
    code/name/free_date/type/able_wan/ratio_float_pct/ratio_total_pct/lift_yi"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    d1 = (today - timedelta(days=1)).isoformat()
    d2 = (today + timedelta(days=horizon_days)).isoformat()
    try:
        from market_data import _dc_fetch
        rows = _dc_fetch('RPT_LIFT_STAGE',
                         f"(FREE_DATE>='{d1}')(FREE_DATE<='{d2}')", 'FREE_DATE')
        out = []
        for r in rows:
            out.append({
                'code': str(r.get('SECURITY_CODE', '')).zfill(6),
                'name': r.get('SECURITY_NAME_ABBR', ''),
                'free_date': (r.get('FREE_DATE') or '')[:10],
                'type': r.get('FREE_SHARES_TYPE', ''),
                'able_wan': r.get('ABLE_FREE_SHARES'),
                'ratio_float_pct': (round(r['FREE_RATIO'] * 100, 2)
                                    if r.get('FREE_RATIO') is not None else None),
                'ratio_total_pct': (round(r['TOTALSHARES_RATIO'] * 100, 2)
                                    if r.get('TOTALSHARES_RATIO') is not None else None),
                'lift_yi': (round(r['LIFT_MARKET_CAP'] / 1e4, 2)
                            if r.get('LIFT_MARKET_CAP') is not None else None),
            })
        if out:
            return out, '东财数据中心 RPT_LIFT_STAGE 实时'
    except Exception as e:
        print(f'[lift] live fetch failed: {e}', file=sys.stderr)
    # 兜底：本地事件表（无占流通比）
    try:
        evs = json.load(open(os.path.join(MD, 'events_lift.json')))['events']
        out = [{'code': e['code'], 'name': e['name'], 'free_date': e['free_date'],
                'type': e['type'], 'able_wan': e.get('able_shares_wan'),
                'ratio_float_pct': None, 'ratio_total_pct': e.get('ratio_total_pct'),
                'lift_yi': e.get('lift_mktcap_yi')} for e in evs]
        return out, '本地 events_lift.json 兜底（占流通比缺失，降级占总股本比）'
    except Exception:
        return [], '解禁源不可用'


def load_forecast():
    try:
        d = json.load(open(os.path.join(MD, 'events_forecast.json')))
        seen, out = set(), []
        for e in d['events']:
            key = (e['code'], e['report_date'], e.get('finance', ''))
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out, f"本地 events_forecast.json（built {d.get('built_at', '?')}）"
    except Exception:
        return [], '预告源不可用'


def load_exdiv():
    try:
        return json.load(open(os.path.join(MD, 'exdiv_calendar.json')))['events']
    except Exception:
        return []


def build_events(today, days_ahead=3):
    """返回 (calendar_rows, meta)。calendar_rows：未来 days_ahead 天内（含今天）命中的全部事件，
    每行 dict：date/code/name/lane('watch'|'mention')/kind/text/alert_stage(None|'T-3'|'T-1'|'T-0')"""
    watch, mentions = load_pool()
    pool = dict(mentions)
    for c, v in watch.items():
        pool[c] = v['name']
    rows = []

    def lane(code):
        return 'watch' if code in watch else 'mention'

    lift, lift_src = fetch_lift(today)
    for e in lift:
        if e['code'] not in pool or not e['free_date']:
            continue
        delta = (date.fromisoformat(e['free_date']) - today).days
        if not (0 <= delta <= days_ahead):
            continue
        ratio = (f"占当前流通 {e['ratio_float_pct']}%" if e['ratio_float_pct'] is not None
                 else f"占总股本 {e['ratio_total_pct']}%（流通比缺失）")
        txt = (f"解禁 {e['able_wan']} 万股，{ratio}"
               + (f"，解禁市值约 {e['lift_yi']} 亿" if e['lift_yi'] else '')
               + (f"，{e['type']}" if e['type'] else ''))
        stage = 'T-3' if delta == 3 else ('T-1' if delta == 1 else None)
        rows.append({'date': e['free_date'], 'code': e['code'], 'name': pool[e['code']],
                     'lane': lane(e['code']), 'kind': '限售解禁', 'text': txt,
                     'alert_stage': stage, 'delta': delta})

    fc, fc_src = load_forecast()
    for e in fc:
        if e['code'] not in pool or not e.get('notice_date'):
            continue
        delta = (date.fromisoformat(e['notice_date']) - today).days
        if not (0 <= delta <= days_ahead):
            continue
        txt = (f"业绩预告（{e['report_date']} 报告期）{e.get('type', '')}："
               f"{(e.get('content') or '')[:80]}")
        rows.append({'date': e['notice_date'], 'code': e['code'], 'name': pool[e['code']],
                     'lane': lane(e['code']), 'kind': '业绩预告', 'text': txt,
                     'alert_stage': 'T-0' if delta <= 1 else None, 'delta': delta})

    for e in load_exdiv():
        if e['code'] not in pool:
            continue
        delta = (date.fromisoformat(e['ex_date']) - today).days
        if not (0 <= delta <= days_ahead):
            continue
        txt = (f"除权除息：{e.get('profile', '')}（登记日 {e.get('record_date', '')}）")
        rows.append({'date': e['ex_date'], 'code': e['code'], 'name': pool[e['code']],
                     'lane': lane(e['code']), 'kind': '除权除息', 'text': txt,
                     'alert_stage': 'T-1' if delta == 1 else None, 'delta': delta})

    rows.sort(key=lambda r: (r['date'], r['lane'], r['code']))
    return rows, {'lift_src': lift_src, 'forecast_src': fc_src,
                  'watch_n': len(watch), 'mention_n': len(mentions)}


def fmt_row(r):
    lane_tag = '持仓/关注' if r['lane'] == 'watch' else '提及池'
    return f"{r['date']}｜{r['name']}（{r['code']}，{lane_tag}）｜{r['kind']}｜{r['text']}"


def load_state():
    try:
        return json.load(open(STATE_PATH))
    except Exception:
        return {}


def save_state(st):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    json.dump(st, open(STATE_PATH, 'w'), ensure_ascii=False, indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--auto', action='store_true', help='钩子模式：窗口/状态门控，输出 decision JSON')
    ap.add_argument('--lane', choices=['watch', 'mentions'], default='watch')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--days', type=int, default=3, help='日历前瞻天数（干跑可放大）')
    ap.add_argument('--from', dest='from_date', default=None)
    args = ap.parse_args()

    today = (date.fromisoformat(args.from_date) if args.from_date
             else datetime.now(TZ).date())
    dry = args.dry_run or os.environ.get('HATCH_HOOK_DRY_RUN') == '1'

    if args.auto and not dry:
        now = datetime.now(TZ)
        if not (now.hour == 19 and now.minute >= 55 or now.hour in (20, 21)):
            print(json.dumps({'decision': 'silent', 'reason': 'outside_window'}))
            return
        st = load_state()
        key = f'run:{args.lane}:{today.isoformat()}'
        if st.get(key):
            print(json.dumps({'decision': 'silent', 'reason': 'already_ran'}))
            return

    rows, meta = build_events(today, days_ahead=args.days)

    if args.dry_run:
        print(f"# 事件日历干跑 基准日 {today} 前瞻 {args.days} 天 "
              f"池：关注 {meta['watch_n']} 只＋提及 {meta['mention_n']} 只")
        print(f"# 解禁源：{meta['lift_src']}；预告源：{meta['forecast_src']}")
        print(f"# 披露预约/增减持计划：数据源拉不通，已跳过（详见脚本头注）")
        for r in rows:
            stage = f" [{r['alert_stage']} 提示]" if r['alert_stage'] else ''
            print(fmt_row(r) + stage)
        print(f"# 合计 {len(rows)} 条")
        return

    # 正式/钩子模式：写日历文件（次日命名）
    tomorrow = today + timedelta(days=1)
    cal_path = os.path.join(MD, f'event-calendar-{tomorrow.isoformat()}.md')
    lines = [f"# 事件日历-{tomorrow.isoformat()}",
             f"> 生成于 {today.isoformat()} 20:00；未来 3 天池内事件。数据源：{meta['lift_src']}。", '']
    lines += [fmt_row(r) for r in rows] or ['（未来 3 天无命中）']
    with open(cal_path, 'w') as f:
        f.write('\n'.join(lines) + '\n')

    # 提示判定：本 lane 内、到提示时点、未报过的事件
    st = load_state()
    lane_name = 'watch' if args.lane == 'watch' else 'mention'
    fresh = []
    for r in rows:
        if r['lane'] != lane_name or not r['alert_stage']:
            continue
        akey = f"alert:{r['code']}:{r['kind']}:{r['date']}:{r['alert_stage']}"
        if st.get(akey):
            continue
        fresh.append((akey, r))

    if args.auto:
        st[f'run:{args.lane}:{today.isoformat()}'] = True
        if not dry:
            for akey, _ in fresh:
                st[akey] = True
            save_state(st)
        if not fresh:
            print(json.dumps({'decision': 'silent', 'reason': 'no_fresh_alerts',
                              'calendar': cal_path}, ensure_ascii=False))
            return
        payload = {
            'decision': 'wake',
            'target_chat': WATCH_CHAT if args.lane == 'watch' else DELIVERY_CHAT,
            'calendar_file': cal_path,
            'events': [fmt_row(r) for _, r in fresh],
        }
        print(json.dumps(payload, ensure_ascii=False))
        return

    # 非 auto 手工跑：打印新到提示时点的事件
    for _, r in fresh:
        print(fmt_row(r))
    if not fresh:
        print('（本 lane 无新到提示时点的事件）')


if __name__ == '__main__':
    main()
