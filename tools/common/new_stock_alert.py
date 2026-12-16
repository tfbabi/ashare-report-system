#!/usr/bin/env python3
"""新股上市提前一天提示：脚本筛名单 + 落事实卡。

数据源：东方财富数据中心 RPTA_APP_IPOAPPLY（与 market_data.fetch_exdiv 同主机通道，
2026-11-27 实测可用）。字段：LISTING_DATE 上市日期 / ISSUE_PRICE 发行价 /
AFTER_ISSUE_PE 发行市盈率(发行后) / INDUSTRY_PE_NEW 行业市盈率 /
TOTAL_ISSUE_NUM 发行量(万股) / ONLINE_ISSUE_NUM 网上发行量(股) /
APPLY_DATE 申购日 / MAIN_BUSINESS 主营业务原文。
注：该报表 PROFIT(净利润)/TOTAL_SHARES(总股本) 常为空，估值锚改用
隐含EPS = 发行价 / 发行市盈率 折算。

用法：
  new_stock_alert.py                  查明天上市（CLI：无则静默退出0，有则落卡+打印）
  new_stock_alert.py --date 2026-11-30  查指定上市日期
  new_stock_alert.py --today 2026-11-27  以指定日期为“今天”查其明天（干跑/回放）
  new_stock_alert.py --auto           钩子模式：每晚 20:00 窗口内查一次明天，
                                      无新股 silent、有新股 wake（载荷带事实卡路径与要点）
事实卡落盘：~/workspace/market-data/newstock-<上市日期>.json
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

ROOT = os.path.expanduser('~/workspace/market-data')
REPORT = 'RPTA_APP_IPOAPPLY'
DC_BASE = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
STATE_DIR = os.environ.get('HATCH_HOOK_STATE_DIR') or os.path.expanduser('~/hooks/state')
STATE_PATH = os.path.join(STATE_DIR, 'new-stock-alert.json')
WINDOW_START = (19, 55)   # 钩子模式生效窗口起
WINDOW_END = (23, 30)     # 窗口止（抓取失败可在窗口内重试）


def fetch_listings(listing_date):
    """拉某上市日期的全部新股，返回事实 dict 列表。网络失败抛异常。"""
    filt = f"(LISTING_DATE>='{listing_date}')(LISTING_DATE<='{listing_date}')"
    params = {'reportName': REPORT, 'columns': 'ALL', 'pageSize': '100', 'pageNumber': '1',
              'sortColumns': 'SECURITY_CODE', 'sortTypes': '1', 'filter': filt}
    url = DC_BASE + '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                                'Referer': 'https://data.eastmoney.com/'})
    d = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
    rows = (d.get('result') or {}).get('data') or []
    out = []
    for r in rows:
        price = r.get('ISSUE_PRICE')
        pe = r.get('AFTER_ISSUE_PE') or r.get('PREDICT_ISSUE_PE')
        total_wan = r.get('TOTAL_ISSUE_NUM')  # 万股
        online_raw = r.get('ONLINE_ISSUE_NUM')
        online_wan = None
        if online_raw is not None and total_wan:
            # ONLINE_ISSUE_NUM 单位为股，TOTAL_ISSUE_NUM 单位为万股；
            # 若个别行已是万股口径（不大于发行量）则不换算。
            online_wan = round(online_raw / 10000, 2) if online_raw > total_wan * 10 else online_raw
        out.append({
            'code': str(r.get('SECURITY_CODE', '')).zfill(6),
            'name': r.get('SECURITY_NAME_ABBR') or r.get('SECURITY_NAME') or '',
            'market': r.get('MARKET_TYPE_NEW') or r.get('TRADE_MARKET') or '',
            'listing_date': (r.get('LISTING_DATE') or '')[:10],
            'apply_date': (r.get('APPLY_DATE') or '')[:10],
            'issue_price': price,
            'issue_pe': pe,
            'industry_pe': r.get('INDUSTRY_PE_NEW') or r.get('INDUSTRY_PE'),
            'issue_num_wan': total_wan,
            'online_issue_wan': online_wan,
            'issue_scale_yi': round(price * total_wan / 10000, 2) if price and total_wan else None,
            'implied_eps': round(price / pe, 2) if price and pe else None,
            'main_business': (r.get('MAIN_BUSINESS') or '').strip(),
        })
    return out


def write_card(listing_date, stocks):
    card = {'listing_date': listing_date,
            'built_at': datetime.now().isoformat(timespec='seconds'),
            'source': 'eastmoney datacenter RPTA_APP_IPOAPPLY',
            'stocks': stocks}
    path = os.path.join(ROOT, f'newstock-{listing_date}.json')
    with open(path, 'w') as f:
        json.dump(card, f, ensure_ascii=False, indent=1)
    return path


def compact_line(s):
    return (f"{s['name']} {s['code']}｜上市 {s['listing_date']}｜{s['market']}｜"
            f"发行价 {s['issue_price']}｜发行PE {s['issue_pe']}｜行业PE {s['industry_pe']}｜"
            f"发行 {s['issue_num_wan']} 万股｜网上 {s['online_issue_wan']} 万股｜"
            f"发行规模约 {s['issue_scale_yi']} 亿｜主业：{s['main_business']}")


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    if os.environ.get('HATCH_HOOK_DRY_RUN') == '1':
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def emit(decision, reason, payload=None):
    obj = {'decision': decision, 'reason': reason}
    if payload:
        obj['payload'] = payload
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def auto(now):
    """钩子模式：20:00 窗口内、每天只查一次；无新股 silent，有新股 wake。"""
    hm = (now.hour, now.minute)
    if hm < WINDOW_START or hm > WINDOW_END:
        return emit('silent', 'not_window')
    today = now.strftime('%Y-%m-%d')
    target = (now + timedelta(days=1)).strftime('%Y-%m-%d')
    state = load_state()
    if state.get('last_check_date') == today:
        return emit('silent', 'already_checked_today', {'target': target})
    if target in (state.get('alerted') or []):
        state['last_check_date'] = today
        save_state(state)
        return emit('silent', 'already_alerted', {'target': target})
    try:
        stocks = fetch_listings(target)
    except Exception as e:
        # 抓取失败不落状态，窗口内下轮重试
        return emit('silent', 'fetch_error', {'target': target, 'error': str(e)[:120]})
    state['last_check_date'] = today
    if not stocks:
        save_state(state)
        return emit('silent', 'no_listing_tomorrow', {'target': target})
    card_path = write_card(target, stocks)
    state.setdefault('alerted', []).append(target)
    save_state(state)
    payload = {'listing_date': target, 'card_path': card_path,
               'count': len(stocks), 'lines': [compact_line(s) for s in stocks]}
    return emit('wake', f'明日({target})有{len(stocks)}只新股上市', payload)


def main():
    args = sys.argv[1:]
    if '--auto' in args:
        now = datetime.now()
        if '--today' in args:
            base = datetime.strptime(args[args.index('--today') + 1], '%Y-%m-%d')
            now = base.replace(hour=20, minute=5)
        return auto(now)
    if '--date' in args:
        target = args[args.index('--date') + 1]
    elif '--today' in args:
        base = datetime.strptime(args[args.index('--today') + 1], '%Y-%m-%d')
        target = (base + timedelta(days=1)).strftime('%Y-%m-%d')
    else:
        target = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')
    stocks = fetch_listings(target)
    if not stocks:
        return 0  # 无新股：静默，退出码 0，无输出
    write_card(target, stocks)
    for s in stocks:
        print(compact_line(s))
    return 0


if __name__ == '__main__':
    sys.exit(main())
