# -*- coding: utf-8 -*-
"""共享行情数据层（2026-11-08 建）：任务级别复用，落盘在 ~/workspace/market-data/
- base_info.json        个股基础信息表：名称/ST/总市值/流通市值/PE/PB（新浪快照建，每日刷新）
- snapshots/close-<日期>.json  每日收盘全市场快照（归一化，涨跌幅自算不用快照原值）
- snapshots/intraday-latest.json 盘中共享快照缓存（原始新浪行＋fetched_at，read-through，默认240秒）
- pools/zt-<日期>.json / dt-<日期>.json  东财涨停/跌停池日档（归一化＋原始字段）
CLI: build [--date YYYY-MM-DD]  建基础表＋收盘快照（date=快照所属交易日，默认最近交易日近似）
     pools [--days N]           拉今日（或最近交易日）涨跌停池并回填近 N 个工作日
     refresh                    build + pools 一次跑完（供每晚维护调用）
"""
import http.client
import json, os, re, sys, time, urllib.request, concurrent.futures
from datetime import datetime, timedelta

ROOT = os.path.expanduser('~/workspace/market-data')
SNAP_DIR = os.path.join(ROOT, 'snapshots')
POOL_DIR = os.path.join(ROOT, 'pools')
os.makedirs(SNAP_DIR, exist_ok=True); os.makedirs(POOL_DIR, exist_ok=True)
HEADERS = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36',
           'Referer': 'https://finance.sina.com.cn'}
SINA_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
            'Market_Center.getHQNodeData?page={page}&num=50&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=page')
EM_UT = '7eea3edcaed734bea9cbfc24409ed989'

def fetch_text(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('gbk', errors='replace')

def fetch_sina_raw():
    """全市场原始快照行（新浪字段原样）。小页 num=50、并发3、每页重试——沿用 intraday_digest 实测稳定口径。
    2026-12-16 限流修复：全程持跨进程拉取锁，与竞价/盘中拉取互斥。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from sina_pull_lock import sina_pull_lock
    with sina_pull_lock(timeout=180, who="market_data"):
        return _fetch_sina_raw_locked()


def _fetch_sina_raw_locked():
    def page(p):
        last = None
        for att in range(5):
            try:
                return json.loads(fetch_text(SINA_URL.format(page=p)))
            except Exception as e:
                last = e; time.sleep(0.5 * (2 ** att))
        raise last
    first = page(1)
    rows = list(first)
    # 首页满 50 说明还有后续页；总页数未知，用并发拉到空页为止（上限 160 页）
    p = 2
    while p <= 160:
        batch = list(range(p, min(p + 9, 161)))
        got = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            for pg, res in zip(batch, ex.map(lambda x: page(x) if x else [], batch)):
                got[pg] = res
        empty_at = None
        for pg in batch:
            r = got.get(pg) or []
            if len(r) == 0:
                empty_at = pg; break
            rows.extend(r)
        if empty_at is not None and len(got.get(empty_at - 1) or []) < 50:
            break
        if empty_at is not None and empty_at == batch[0]:
            break
        p += 9
        if len(rows) > 6000: break
    seen, out = set(), []
    for r in rows:
        c = str(r.get('code', '')).zfill(6)
        if c and c not in seen:
            seen.add(c); out.append(r)
    return out

def fnum(x):
    try: return float(x)
    except Exception: return 0.0

def normalize(r):
    close, prev = fnum(r.get('trade')), fnum(r.get('settlement'))
    return {'code': str(r.get('code', '')).zfill(6), 'name': r.get('name', ''),
            'open': fnum(r.get('open')), 'high': fnum(r.get('high')), 'low': fnum(r.get('low')),
            'close': close, 'prev_close': prev,
            'chg_pct': round((close / prev - 1) * 100, 2) if prev else 0.0,
            'volume': fnum(r.get('volume')), 'amount_yi': round(fnum(r.get('amount')) / 1e8, 2),
            'turnover': fnum(r.get('turnoverratio')),
            'mktcap_yi': round(fnum(r.get('mktcap')) / 1e4, 1),
            'nmc_yi': round(fnum(r.get('nmc')) / 1e4, 1),
            'per': fnum(r.get('per')), 'pb': fnum(r.get('pb'))}

def st_set():
    """ST 名单：全市场表（东财源，名称含 ST 前缀）——新浪快照名会剥 ST 前缀、名称词典为名→码反序，都不用。"""
    p = os.path.expanduser('~/workspace/stock-screener/全市场快照-2026-10-22.csv')
    out = set()
    if os.path.exists(p):
        import csv as _csv
        with open(p, encoding='utf-8-sig') as f:
            for row in _csv.reader(f):
                if len(row) > 1 and re.search(r'(^|\*)ST', row[1].upper()):
                    out.add(str(row[0]).zfill(6))
    return out

def industry_map():
    """东财行业二级：全市场表第 3 列。"""
    p = os.path.expanduser('~/workspace/stock-screener/全市场快照-2026-10-22.csv')
    out = {}
    if os.path.exists(p):
        import csv as _csv
        with open(p, encoding='utf-8-sig') as f:
            for row in _csv.reader(f):
                if len(row) > 2 and len(row[0]) == 6:
                    out[row[0]] = row[2]
    return out

def list_date(code):
    """上市（档内最早）日期：从日K主档第一根推导，档里没有返回空。"""
    p = os.path.join(ROOT, 'qfq5y', code + '.json')
    if os.path.exists(p):
        try:
            rows = json.load(open(p))
            return rows[0]['date'] if rows else ''
        except Exception:
            return ''
    return ''

def build(date_label=None):
    raw = fetch_sina_raw()
    rows = [normalize(r) for r in raw]
    sts = st_set()
    ind = industry_map()
    base = {r['code']: {'name': r['name'], 'st': r['code'] in sts,
                        'industry': ind.get(r['code'], ''),
                        'list_date': list_date(r['code']),
                        'mktcap_yi': r['mktcap_yi'], 'nmc_yi': r['nmc_yi'],
                        'per': r['per'], 'pb': r['pb']} for r in rows}
    json.dump(base, open(os.path.join(ROOT, 'base_info.json'), 'w'), ensure_ascii=False)
    if not date_label:
        date_label = datetime.now().strftime('%Y-%m-%d')
    json.dump({'date': date_label, 'fetched_at': datetime.now().isoformat(timespec='seconds'),
               'rows': rows}, open(os.path.join(SNAP_DIR, f'close-{date_label}.json'), 'w'), ensure_ascii=False)
    json.dump({'fetched_at': time.time(), 'rows': raw},
              open(os.path.join(SNAP_DIR, 'intraday-latest.json'), 'w'), ensure_ascii=False)
    print(f'build ok rows={len(rows)} base={len(base)} st={sum(1 for v in base.values() if v["st"])} date={date_label}')
    return rows

def prev_amount_map(date=None, inclusive=False):
    """昨日成交额映射 {code: amount_yi（亿元）}（2026-12-02 昨额硬门共享 helper）。
    取已落盘 close 快照中日期 < date 的最近一份（inclusive=True 时含 date 当日，
    供晚间产出、当日即「昨日」口径的名单用）；date=None 取最新一份。
    找不到/读取失败返回 {}——调用方须把取不到当作不达标处理。"""
    try:
        files = sorted(f for f in os.listdir(SNAP_DIR)
                       if f.startswith('close-') and f.endswith('.json'))
    except Exception:
        return {}
    chosen = None
    for f in files:
        d = f[6:16]
        if date is None or d < date or (inclusive and d == date):
            chosen = f
    if not chosen:
        return {}
    try:
        data = json.load(open(os.path.join(SNAP_DIR, chosen)))
        rows = data.get('rows', []) if isinstance(data, dict) else data
        return {str(r['code']).zfill(6): r.get('amount_yi')
                for r in rows if r.get('code')}
    except Exception:
        return {}

_AMT_CACHE = {}

def prev_amount_ok(code, date=None, floor_yi=0.8, inclusive=False):
    """昨额硬门判定：昨日成交额 ≥ floor_yi（默认 0.8 亿＝8000万）才 True；
    代码不在映射内/金额缺失一律 False（数据取不到按不达标）。"""
    key = (date, inclusive)
    if key not in _AMT_CACHE:
        _AMT_CACHE[key] = prev_amount_map(date, inclusive=inclusive)
    amt = _AMT_CACHE[key].get(str(code).zfill(6))
    return amt is not None and amt >= floor_yi

# 合并方向口径（《竞价方向》报告 printed 合并表，2026-12-02 期为准）：
# 方向＝成分概念并集、方向内去重计数。个别 printed 简称在 concept_map 里
# 无此标签，以实际标签代：人形机器人→机器人执行器（11-25 起 printed 口径
# 本含此腿）、流感→禽流感、新能源车→汽车整车。
DIRECTION_MERGE = {
    "光通信": ["通信技术", "5G概念", "CPO概念", "光通信模块", "光纤概念"],
    "半导体": ["半导体概念", "芯片概念", "存储芯片", "先进封装", "第三代半导体"],
    "华为AI": ["华为概念", "人工智能", "物联网", "大数据", "信创", "云计算"],
    "机器人": ["机器人概念", "机器人执行器", "物理AI", "减速器"],
    "算力": ["算力概念", "智算中心（AIDC）", "数据中心", "液冷服务器", "算力租赁"],
    "医药": ["创新药", "病原体防治", "中药概念", "CRO", "医疗器械概念",
             "生物疫苗", "婴童概念", "禽流感"],
    "新能源汽车链": ["汽车电子", "智能驾驶", "特斯拉概念", "汽车整车"],
    "电商消费": ["电商概念", "新零售", "新消费", "零售概念"],
    "军工": ["军工", "军民融合"],
    "商业航天": ["商业航天", "卫星互联网", "卫星导航", "航天航空"],
    "低空经济": ["低空经济", "无人机"],
}

def merged_direction_stats(stocks, concept_map):
    """合并方向统计（与《竞价方向》同口径同定义）：stocks＝{code:
    {name, pct（小数）, amount（元）}}（调用方负责剔 ST/坏行），concept_map
    ＝{code:[概念名]}。每方向按成分概念并集去重：成分 n、红盘（pct>0）、
    红盘率%、领涨（pct≥3%）只数、竞价额合计（亿）、领涨前 3（名称, pct）。
    返回按领涨只数降序（同数按竞价额降序）的列表，只含 n≥5 的方向。"""
    out = []
    for dname, concepts in DIRECTION_MERGE.items():
        cset = set(concepts)
        members = {}
        for code, cs in concept_map.items():
            if code in stocks and cset.intersection(cs or []):
                members[code] = stocks[code]
        if len(members) < 5:
            continue
        leaders = sorted(((s["pct"], s["name"]) for s in members.values()
                          if s["pct"] >= 0.03), reverse=True)
        red = sum(1 for s in members.values() if s["pct"] > 0)
        out.append({
            "direction": dname, "n": len(members), "red": red,
            "red_rate": red / len(members) * 100,
            "leaders": len(leaders),
            "amount_yi": sum(s["amount"] for s in members.values()) / 1e8,
            "top3": leaders[:3],
        })
    out.sort(key=lambda d: (-d["leaders"], -d["amount_yi"]))
    return out

def get_intraday_raw(max_age=240):
    p = os.path.join(SNAP_DIR, 'intraday-latest.json')
    if os.path.exists(p):
        d = json.load(open(p))
        if time.time() - d.get('fetched_at', 0) <= max_age and len(d.get('rows', [])) >= 3000:
            return d['rows']
    raw = fetch_sina_raw()
    json.dump({'fetched_at': time.time(), 'rows': raw}, open(p, 'w'), ensure_ascii=False)
    return raw

def fetch_pool(kind, yyyymmdd):
    api = 'getTopicZTPool' if kind == 'zt' else 'getTopicDTPool'
    sort = 'fbt:asc' if kind == 'zt' else 'fund:asc'  # DT 池用 fbt 排序返回空（2026-11-08 实测），fund 可用
    pool = []
    for page in range(4):
        url = (f'https://push2ex.eastmoney.com/{api}?ut={EM_UT}&dpt=wz.ztzt'
               f'&Pageindex={page}&pagesize=100&sort={sort}&date={yyyymmdd}')
        # pagesize=500 会被服务端直接断连（2026-11-11 实测 RemoteDisconnected），
        # 且旧 except 会把失败吞成空池覆盖好文件；改为 100＋重试＋失败返回 None。
        d = None
        for _attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
                break
            except http.client.IncompleteRead as e:
                try:
                    d = json.loads(e.partial.decode())
                    break
                except Exception:
                    continue
            except Exception:
                continue
        if d is None:
            return None  # 拉取失败：调用方不得用空池覆盖已有好文件
        items = ((d or {}).get('data') or {}).get('pool') or []
        pool.extend(items)
        if len(items) < 100: break
    return pool

def save_pool(kind, yyyymmdd):
    pool = fetch_pool(kind, yyyymmdd)
    if pool is None:
        print(f'pool {kind} {yyyymmdd}: fetch failed, file left untouched')
        return -1
    label = f'{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}'
    norm = []
    for x in pool:
        norm.append({'code': str(x.get('c', '')).zfill(6), 'name': x.get('n', ''),
                     'chg_pct': fnum(x.get('zdp')), 'amount_yi': round(fnum(x.get('amount')) / 1e8, 2),
                     'nmc_yi': round(fnum(x.get('ltsz')) / 1e8, 1), 'turnover': fnum(x.get('hs')),
                     'lbc': x.get('lbc'), 'fbt': x.get('fbt'), 'lbt': x.get('lbt'),
                     'fund_yi': round(fnum(x.get('fund')) / 1e8, 2), 'zttj': x.get('zttj'),
                     'board': x.get('hybk', ''), 'raw': x})
    json.dump({'date': label, 'kind': kind, 'count': len(norm), 'pool': norm},
              open(os.path.join(POOL_DIR, f'{kind}-{label}.json'), 'w'), ensure_ascii=False)
    print(f'pool {kind} {label} count={len(norm)}')
    return len(norm)

def pools(days_back=20):
    d = datetime.now()
    done = 0; tries = 0
    while done < days_back and tries < days_back + 14:
        day = d - timedelta(days=tries); tries += 1
        if day.weekday() >= 5: continue
        ymd = day.strftime('%Y%m%d')
        n = save_pool('zt', ymd)
        save_pool('dt', ymd)
        if n > 0: done += 1

def fetch_exdiv(since='2021-01-01'):
    """除权除息日历：东财数据中心分红配送报表（RPT_SHAREBONUS_DET），按除权日全量分页。
    PRETAX_BONUS_RMB 为每10股税前现金分红（元）；BONUS_RATIO 送股/IT_RATIO 转增（每10股）。"""
    import urllib.parse
    base = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
    events, page = [], 1
    while page <= 60:
        params = {'reportName': 'RPT_SHAREBONUS_DET', 'columns': 'ALL', 'pageSize': '500',
                  'pageNumber': str(page), 'sortColumns': 'EX_DIVIDEND_DATE', 'sortTypes': '-1',
                  'filter': f"(EX_DIVIDEND_DATE>='{since}')"}
        url = base + '?' + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/'})
        d = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
        res = d.get('result') or {}
        data = res.get('data') or []
        for r in data:
            exd = (r.get('EX_DIVIDEND_DATE') or '')[:10]
            if not exd: continue
            events.append({'code': str(r.get('SECURITY_CODE', '')).zfill(6),
                           'name': r.get('SECURITY_NAME_ABBR', ''), 'ex_date': exd,
                           'record_date': (r.get('EQUITY_RECORD_DATE') or '')[:10],
                           'cash_per10': r.get('PRETAX_BONUS_RMB'),
                           'bonus_ratio': r.get('BONUS_RATIO'), 'transfer_ratio': r.get('IT_RATIO'),
                           'profile': r.get('IMPL_PLAN_PROFILE', ''), 'progress': r.get('ASSIGN_PROGRESS', ''),
                           'notice_date': (r.get('NOTICE_DATE') or '')[:10]})
        if page >= (res.get('pages') or 1) or not data: break
        page += 1
    events.sort(key=lambda e: e['ex_date'])
    json.dump({'built_at': datetime.now().isoformat(timespec='seconds'), 'count': len(events), 'events': events},
              open(os.path.join(ROOT, 'exdiv_calendar.json'), 'w'), ensure_ascii=False)
    print(f'exdiv ok events={len(events)} range={events[0]["ex_date"] if events else "-"}..{events[-1]["ex_date"] if events else "-"}')
    return events

def _dc_fetch(report, filt, sort_col, sort_type='1', max_pages=40):
    import urllib.parse
    base = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
    out, page = [], 1
    while page <= max_pages:
        params = {'reportName': report, 'columns': 'ALL', 'pageSize': '500', 'pageNumber': str(page),
                  'sortColumns': sort_col, 'sortTypes': sort_type, 'filter': filt}
        url = base + '?' + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/'})
        d = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
        res = d.get('result') or {}
        data = res.get('data') or []
        out.extend(data)
        if page >= (res.get('pages') or 1) or not data: break
        page += 1
    return out

def fetch_events():
    """事件表（2026-11-08 用户点选 C）：解禁/业绩预告/董监高增减持，东财数据中心同源。
    减持计划预披露无现成报表（已多方探名未果），靠新闻面＋negcache 兜底，特此注明。"""
    lift = []
    for r in _dc_fetch('RPT_LIFT_STAGE', "(FREE_DATE>='2026-08-01')", 'FREE_DATE'):
        lift.append({'code': str(r.get('SECURITY_CODE', '')).zfill(6), 'name': r.get('SECURITY_NAME_ABBR', ''),
                     'free_date': (r.get('FREE_DATE') or '')[:10], 'type': r.get('FREE_SHARES_TYPE', ''),
                     'lift_mktcap_yi': round((r.get('LIFT_MARKET_CAP') or 0) / 1e4, 2),
                     'ratio_total_pct': (round(r['TOTALSHARES_RATIO'] * 100, 2) if r.get('TOTALSHARES_RATIO') is not None else None), 'able_shares_wan': r.get('ABLE_FREE_SHARES')})
    json.dump({'built_at': datetime.now().isoformat(timespec='seconds'), 'count': len(lift), 'events': lift},
              open(os.path.join(ROOT, 'events_lift.json'), 'w'), ensure_ascii=False)
    fc = []
    for r in _dc_fetch('RPT_PUBLIC_OP_NEWPREDICT', "(NOTICE_DATE>='2026-06-01')", 'NOTICE_DATE', '-1'):
        if str(r.get('IS_LATEST')) not in ('T', 'True', '1'): continue
        fc.append({'code': str(r.get('SECURITY_CODE', '')).zfill(6), 'name': r.get('SECURITY_NAME_ABBR', ''),
                   'report_date': (r.get('REPORT_DATE') or '')[:10], 'notice_date': (r.get('NOTICE_DATE') or '')[:10],
                   'type': r.get('PREDICT_TYPE', ''), 'finance': r.get('PREDICT_FINANCE', ''),
                   'content': (r.get('PREDICT_CONTENT') or '')[:200]})
    json.dump({'built_at': datetime.now().isoformat(timespec='seconds'), 'count': len(fc), 'events': fc},
              open(os.path.join(ROOT, 'events_forecast.json'), 'w'), ensure_ascii=False)
    ex = []
    for r in _dc_fetch('RPT_EXECUTIVE_HOLD_DETAILS', "(CHANGE_DATE>='2026-09-08')", 'CHANGE_DATE', '-1'):
        sh = r.get('CHANGE_SHARES') or 0
        ex.append({'code': str(r.get('SECURITY_CODE', '')).zfill(6), 'name': r.get('SECURITY_NAME', ''),
                   'person': r.get('PERSON_NAME', ''), 'position': r.get('POSITION_NAME', ''),
                   'change_date': (r.get('CHANGE_DATE') or '')[:10], 'change_shares': sh,
                   'dir': '减持' if sh < 0 else '增持', 'reason': r.get('CHANGE_REASON', '')})
    json.dump({'built_at': datetime.now().isoformat(timespec='seconds'), 'count': len(ex), 'events': ex},
              open(os.path.join(ROOT, 'events_exec.json'), 'w'), ensure_ascii=False)
    print(f'events ok lift={len(lift)} forecast={len(fc)} exec={len(ex)}')
    return lift, fc, ex

def events_for(code):
    code = str(code).zfill(6)
    out = {'lift': [], 'forecast': None, 'exec': []}
    for key, fn in (('lift', 'events_lift.json'), ('forecast', 'events_forecast.json'), ('exec', 'events_exec.json')):
        p = os.path.join(ROOT, fn)
        if not os.path.exists(p): continue
        evs = [e for e in json.load(open(p))['events'] if e['code'] == code]
        if key == 'forecast': out['forecast'] = evs[0] if evs else None
        else: out[key] = evs
    return out

def exdiv_between(d1, d2, path=None):
    p = path or os.path.join(ROOT, 'exdiv_calendar.json')
    ev = json.load(open(p))['events']
    return [e for e in ev if d1 <= e['ex_date'] <= d2]

if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'build'
    if cmd == 'build':
        date_label = None
        if '--date' in sys.argv: date_label = sys.argv[sys.argv.index('--date') + 1]
        build(date_label)
    elif cmd == 'pools':
        pools(int(sys.argv[sys.argv.index('--days') + 1]) if '--days' in sys.argv else 20)
    elif cmd == 'exdiv':
        fetch_exdiv(sys.argv[sys.argv.index('--since') + 1] if '--since' in sys.argv else '2021-01-01')
    elif cmd == 'events':
        fetch_events()
    elif cmd == 'refresh':
        build(); pools(1); fetch_exdiv('2021-01-01'); fetch_events()


# ---------- 题材概念标签（2026-12-08 用户定：走强名单＋所有回测共用一口径） ----------
CONCEPT_BLOCK = [
    "风格", "大盘", "小盘", "中盘", "权重股", "MSCI", "富时", "标准普尔",
    "沪股通", "深股通", "港股通", "融资融券", "基金", "QFII", "保险", "券商",
    "HS300", "上证", "深证", "中证", "深成", "创业板综", "证金", "百元股",
    "破发", "破净", "破增发", "预增", "预减", "扭亏", "首亏", "增持", "减仓",
    "增仓", "重仓", "新进", "高市盈率", "高市净率", "题材股", "趋势股",
    "反转股", "股权", "行业龙头", "东方财富热股", "昨日", "百日新高",
    "近期新高", "贬值受益", "长江三角", "西部大开发", "深圳特区", "自贸区",
    "央国企改革", "AH股", "连续亏损", "成长股", "价值股", "最近多板", "外资背景",
    "预案", "指数", "回购", "减持", "风险提示", "超跌", "低市盈率",
    "专精特新", "股权激励", "员工持股", "定增",
]
_concept_map_cache = None
_base_info_cache = None


def _load_concept_map():
    global _concept_map_cache
    if _concept_map_cache is None:
        try:
            with open(os.path.join(ROOT, 'concept_map.json'), encoding='utf-8') as f:
                _concept_map_cache = (json.load(f) or {}).get('map', {})
        except Exception:
            _concept_map_cache = {}
    return _concept_map_cache


def _load_base_info():
    global _base_info_cache
    if _base_info_cache is None:
        try:
            with open(os.path.join(ROOT, 'base_info.json'), encoding='utf-8') as f:
                _base_info_cache = json.load(f) or {}
        except Exception:
            _base_info_cache = {}
    return _base_info_cache


def concept_label(code=None, name=None):
    """题材概念一列：concept_map 取前两个真概念（剔风格/指数/资金/回购
    减持类标签）；无概念回退 base_info 行业；再无记「—」。
    code 缺失时按 name 在 base_info 里反查。"""
    base = _load_base_info()
    if not code and name:
        nm = name.replace(' ', '')
        for c, b in base.items():
            if (b.get('name') or '').replace(' ', '') == nm:
                code = c
                break
    if code:
        clean = [c for c in _load_concept_map().get(code, [])
                 if not any(b in c for b in CONCEPT_BLOCK)]
        if clean:
            return '、'.join(clean[:2])
        ind = (base.get(code) or {}).get('industry')
        if ind:
            return ind
    return '—'


_holder_pool_cache = None


def _load_holder_pool():
    global _holder_pool_cache
    if _holder_pool_cache is None:
        try:
            with open(os.path.join(ROOT, 'holder_pool.json'), encoding='utf-8') as f:
                _holder_pool_cache = (json.load(f) or {}).get('stocks', {})
        except Exception:
            _holder_pool_cache = {}
    return _holder_pool_cache


def holder_label(code):
    """股东一列（2026-12-18 用户定版）：查本地股东池 holder_pool.json
    （每晚 update_archive_daily 尾部更新），格式「8.75万（-6.87%）」——
    户数单位万两位小数＋括号内环比带符号两位小数；ratio 缺失只写户数；
    池内无此票或户数缺失写「未核」。"""
    if not code:
        return '未核'
    rec = _load_holder_pool().get(str(code).zfill(6)) or {}
    num = rec.get('holder_num')
    if num is None:
        return '未核'
    try:
        label = f"{float(num) / 10000:.2f}万"
    except (TypeError, ValueError):
        return '未核'
    ratio = rec.get('ratio')
    if ratio is not None:
        try:
            label += f"（{float(ratio):+.2f}%）"
        except (TypeError, ValueError):
            pass
    return label


def theme_label(theme, concept):
    """题材一列（2026-12-18 用户定题材/概念两列合并）：单元格「题材/概念」
    如「智能座舱/操作系统」；两者相同或概念缺失（空/—）只写题材，
    题材缺失只写概念，都缺失写「—」。"""
    t = str(theme or '').strip()
    c = str(concept or '').strip()
    if c in ('', '—', '-'):
        return t or '—'
    if t in ('', '—', '-') or t == c:
        return c
    return f"{t}/{c}"
