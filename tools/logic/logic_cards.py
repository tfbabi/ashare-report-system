#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
异动逻辑卡（logic_cards）——2026-11-09 建，用户点选排进工程（源于当日投喂的
「AI 做粗活、人做判断」分工文）。盘前（每晚维护）预生成，盘中执行体遇异动
个股先查卡确认题材逻辑、对标与身位，再做判断；卡只做回溯/归类/统计这类
粗活，不给买卖结论。

口径（定版，改口径先改这里的注释）：
- 覆盖面（当日口径）：
  ①当日涨停股全量＝东财涨停池日档 pools/zt-<日期>.json（收盘封板口径）；
  ②三连板以上高标＝①中 lbc≥3，跨题材单列；
  ③题材台账当日最活跃 15 个题材（见下方题材口径）各自的涨停股＋龙头；
  ④当日炸板股（触板未封）——2026-11-09 首版抽验暴露的口径缺口：信维通信、
    中国卫星当日均触板后开板回落、不在涨停池内，却正是盘中异动确认的
    头号对象，故以收盘全市场快照（snapshots/close-<日期>.json）自算补入：
    最高价触及涨停价（按板块涨幅比、涨停价半进位到分、最高价 ≥ 涨停价
    为触及——首版曾用 −0.01 容差，会把差一分未触板的票误收，已修订）
    而收盘低于涨停价者。上市 7 日内新股无涨跌幅限制、跳过此判定。强势未触板股
    （如当日同星科技 +10% 未触板）不在卡面，由多桶扫描负责，不在此列。
- 题材归属（概念这一路，与 theme_cycle 台账同源）：
  * 个股概念标签＝concept_map.json 的 map[code]；
  * **首选开盘啦涨停原因板块归类**：GetPlateInfo_w38 接口把每只涨停股
    归到唯一板块（市场通行的涨停归类口径），板块名与个股概念标签
    归一化（去尾「概念」）对上者即主导题材（如闽发铝业：开盘啦归「光伏」
    →光伏概念，尽管其新能源车标签当日涨停家数更高）；
  * 无开盘啦归类（接口失败/炸板股）时打分回退（v1.1，2026-11-09 首版抽验
    修订）：具体题材优先于宽口径概念——先在「台账当日涨停家数 ≥3 且概念
    成分 ≤400 只」的具体题材标签里按涨停家数取首位（同分比成分更小者），
    无合格者再回到全部真实标签按涨停家数排序。修订动因：中国卫星被
    一带一路（成分 531、伞形政策标签）压过商业航天、信维通信被
    机器人概念（成分 824 的宽口径标签）压过商业航天，均属归类失真；
  * 本轮明牌状态（2026-11-09 用户追加）：按台账该题材 cur_round 内
    （且不晚于卡生成日）的 daily 序列，首次出现单日涨停家数 ≥5 或
    龙头连板 ≥3 的一天记为本轮点火日；有点火日记
    「已明牌（点火日 YYYY-MM-DD）」，无点火日或轮次数据缺失记
    「未明牌（未确认点火）」，不硬标。同题材各卡一致。
  * 「真实题材」过滤：concept_map 含大量非题材标签（昨日高振幅、连续
    亏损、QFII 重仓、小盘股、标准普尔之类统计/风格/机构属性），只在
    主导题材选择与 Top15 排名时用 NON_THEME_PAT 剔除，台账本身不动。
- 身位：同一主导题材内按（连板数 desc、成交额 desc）排名：第 1 名＝龙头，
  前 3 名＝前排，其余＝梯队；对标：龙头的对标是次高位，其余的对标是龙头；
  单只成组时对标为空。炸板股身位记「炸板未封」，对标＝其题材涨停梯队龙头。
- 昨日反馈：行情主档 qfq5y 最近一根（当日之前）——昨涨跌幅（%），
  昨涨停（查昨日涨停池，带连板数）、昨炸板（昨最高触涨停价而收盘未封，
  同④的自算口径）可知则标注。
- 涨停原因：开盘啦 GetPlateInfo_w38（apphwhq DailyLimitResumption，
  失败回退 apphis HisLimitResumption）StockList 行 s[17] 原文，取首个
  分号前的短归类（过长截 60 字）；拉不到留空，不编造。
- 行业：涨停池 board（东财行业二级），缺失回退 base_info.industry。

刷新：每晚 update_archive_daily.py 尾部（theme_cycle 之后）调用 main()
生成当日版（失败只 log 不阻断）；也可单独运行：
    python3 logic_cards.py [--date YYYY-MM-DD] [--check]
输出：market-data/logic-cards/cards-<日期>.json ＋同名 .md 摘要。
"""
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlencode

BASE = os.path.expanduser('~/workspace/market-data')
POOLS = os.path.join(BASE, 'pools')
SNAPS = os.path.join(BASE, 'snapshots')
QFQ = os.path.join(BASE, 'qfq5y')
OUTDIR = os.path.join(BASE, 'logic-cards')
TOPN_THEME = 15
HIGH_STREAK = 3

NON_THEME_PAT = re.compile(
    r'昨日|前日|触板|连板|多板|破板|涨停|跌停|振幅|换手率'
    r'|QFII|社保|养老金|机构重仓|基金|证金|汇金|融资融券|转融券'
    r'|沪股通|深股通|陆股通|MSCI|标准普尔|富时|罗素|中证|上证|深证|沪深300|创业板综'
    r'|亏损|首亏|预亏|预减|预增|扭亏|破净|破发|高股息|红利|股息|业绩预|市盈率'
    r'|私募|增发价'
    r'|小盘|中盘|大盘|低价股|高价股|风格|白马|蓝筹|绩优'
    r'|增持|减持|回购|股东|员工持股|股权激励|股权分散|股权集中|举牌'
    r'|长江三角|珠江三角|环渤海|热股|新高|微利股|题材股|ST板块|摘帽'
)


def is_theme_label(label):
    return bool(label) and not NON_THEME_PAT.search(label)


def _load(path, default=None):
    try:
        return json.load(open(path))
    except Exception:
        return default


def pool_rows(date):
    d = _load(os.path.join(POOLS, f'zt-{date}.json'))
    if not d:
        return None
    out = []
    for r in d.get('pool') or []:
        raw = r.get('raw') or {}
        code = r.get('code') or raw.get('c')
        if not code:
            continue
        out.append({
            'code': code, 'name': r.get('name') or raw.get('n') or '',
            'lbc': int(r.get('lbc') or 0),
            'amount_yi': float(r.get('amount_yi') or 0),
            'fund_yi': float(r.get('fund_yi') or 0),
            'board': r.get('board') or raw.get('hybk') or '',
        })
    return out


def limit_ratio(code, name, st_flag):
    if st_flag or 'ST' in (name or '').upper():
        return 1.05
    if code.startswith(('300', '301', '688', '689')):
        return 1.20
    if code.startswith(('920', '4', '8')):
        return 1.30
    return 1.10


def limit_price(prev_close, ratio):
    import math
    return math.floor(prev_close * ratio * 100 + 0.5) / 100


def touched_not_sealed(high, close, prev_close, ratio):
    if not prev_close or prev_close <= 0:
        return False
    lp = limit_price(prev_close, ratio)
    return high >= lp and close < lp


# ---------------- 开盘啦涨停原因 ----------------
_KPL_UA = ("Dalvik/2.1.0 (Linux; U; Android 9; SHARK PRS-A0 "
           "Build/PQ3A.190605.09261326; Cronet/TTNetVersion:046b326a "
           "2020-07-07 QuicVersion:446d3360 2020-06-22)")


def _kpl_post(host, a, c, extra, ver="6.2.20.2", apiv="w47"):
    pub = {"apiv": apiv, "PhoneOSNew": "1", "VerSion": ver}
    body = dict(pub)
    body.update({"a": a, "c": c, "DeviceID": str(uuid.uuid4())})
    if extra:
        body.update(extra)
    url = f"https://{host}.longhuvip.com/w1/api/index.php?" + urlencode(pub)
    req = urllib.request.Request(
        url, data=urlencode(body).encode(),
        headers={"User-Agent": _KPL_UA,
                 "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def reason_short(text):
    t = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not t:
        return ''
    head = t.split('；')[0].strip()
    if head and len(head) <= 40:
        return head
    return t[:60]


def fetch_kpl_reasons(date):
    """返回 {code: {'plate': 板块名, 'reason': 短句}}；全失败返回 ({}, 'failed')。"""
    endpoints = [("apphwhq", "DailyLimitResumption"),
                 ("apphis", "HisLimitResumption")]
    for host, cname in endpoints:
        try:
            got = {}
            for idx in range(5):
                r = _kpl_post(host, "GetPlateInfo_w38", cname,
                              {"Day": date, "st": "100", "Index": str(idx),
                               "Red": "0"})
                lst = (r or {}).get('list') or []
                if not lst:
                    break
                for sec in lst:
                    plate = sec.get('ZSName') or ''
                    for s in sec.get('StockList') or []:
                        if len(s) > 17 and str(s[0]) not in got:
                            got[str(s[0])] = {
                                'plate': plate,
                                'reason': reason_short(s[17]),
                            }
            if got:
                return got, f'{host}/{cname}'
        except Exception:
            continue
    return {}, 'failed'


# ---------------- 昨日反馈 ----------------
def yday_feedback(code, name, st_flag, date, prev_pool):
    rows = _load(os.path.join(QFQ, f'{code}.json'), [])
    if not rows:
        return ''
    idx = None
    for i, r in enumerate(rows):
        if r['date'] == date:
            idx = i
            break
    if idx is None:  # 当日一根尚未入档：以最后一根为「昨」
        yday = rows[-1]
        prev2 = rows[-2] if len(rows) >= 2 else None
    else:
        if idx == 0:
            return ''
        yday = rows[idx - 1]
        prev2 = rows[idx - 2] if idx >= 2 else None
    parts = []
    if prev2 and prev2['close']:
        pct = (yday['close'] / prev2['close'] - 1) * 100
        parts.append(f'昨{pct:+.2f}%')
    if prev_pool and code in prev_pool:
        lbc = prev_pool[code]['lbc']
        parts.append(f'昨涨停{lbc}板' if lbc > 1 else '昨涨停')
    elif prev2:
        ratio = limit_ratio(code, name, st_flag)
        if touched_not_sealed(yday['high'], yday['close'], prev2['close'], ratio):
            parts.append('昨炸板（触板未封）')
    return ' · '.join(parts)


def main(date_str=None, check=False):
    date = date_str or datetime.now().strftime('%Y-%m-%d')
    zt = pool_rows(date)
    if zt is None:
        print(f'logic_cards: 涨停池缺失 zt-{date}.json，跳过')
        return {'date': date, 'ok': False, 'reason': 'pool missing'}

    tc = _load(os.path.join(BASE, 'theme-cycle.json'), {})
    trading_days = ((tc.get('_meta') or {}).get('window') or {}).get('trading_days') or []
    prev_date = None
    for d in trading_days:
        if d < date:
            prev_date = d
    prev_rows = pool_rows(prev_date) if prev_date else None
    prev_pool = {r['code']: r for r in prev_rows} if prev_rows else {}

    cmap = (_load(os.path.join(BASE, 'concept_map.json'), {}) or {}).get('map') or {}
    binfo = _load(os.path.join(BASE, 'base_info.json'), {}) or {}

    # 台账当日活跃题材（原始计数）与涨停池标签计数
    ledger_today = {}
    for theme, v in tc.items():
        if theme == '_meta':
            continue
        day = (v.get('daily') or {}).get(date)
        if day:
            ledger_today[theme] = day
    pool_label_count = {}
    for r in zt:
        for lab in cmap.get(r['code']) or []:
            pool_label_count[lab] = pool_label_count.get(lab, 0) + 1
    label_members = {}
    for labs in cmap.values():
        for lab in labs or []:
            label_members[lab] = label_members.get(lab, 0) + 1

    kpl, kpl_src = fetch_kpl_reasons(date)

    def norm(s):
        return s[:-2] if s and s.endswith('概念') else s

    def primary_theme(code):
        labels = cmap.get(code) or []
        real = [l for l in labels if is_theme_label(l)]
        # 首选：开盘啦板块归类对上的概念标签
        plate = (kpl.get(code) or {}).get('plate') or ''
        if plate and real:
            hits = [l for l in real if norm(l) == norm(plate) or l == plate]
            if hits:
                hits.sort(key=lambda l: -(ledger_today.get(l, {}).get('zt_count') or 0))
                return hits[0], '开盘啦板块归类'
        cand = real or labels
        if not cand:
            return '', '无概念标签'

        def zt_n(l):
            return ledger_today.get(l, {}).get('zt_count') or 0

        # v1.1：具体题材（涨停家数≥3 且成分≤400）优先于宽口径/伞形标签
        specific = [l for l in cand
                    if zt_n(l) >= 3 and label_members.get(l, 10 ** 9) <= 400]
        if specific:
            specific.sort(key=lambda l: (-zt_n(l), -pool_label_count.get(l, 0),
                                         label_members.get(l, 0), l))
            return specific[0], '台账/概念打分'
        cand.sort(key=lambda l: (-zt_n(l), -pool_label_count.get(l, 0), l))
        return cand[0], '台账/概念打分'

    # ---- 涨停卡：主导题材分组与身位 ----
    cards = {}
    groups = {}
    for r in zt:
        theme, src = primary_theme(r['code'])
        r['_theme'], r['_src'] = theme, src
        groups.setdefault(theme, []).append(r)
    for theme, members in groups.items():
        members.sort(key=lambda r: (-r['lbc'], -r['amount_yi'], -r['fund_yi']))
        for i, r in enumerate(members):
            rank = i + 1
            pos = '龙头' if rank == 1 else ('前排' if rank <= 3 else '梯队')
            if rank == 1:
                bench = ({'code': members[1]['code'], 'name': members[1]['name']}
                         if len(members) > 1 else None)
            else:
                bench = {'code': members[0]['code'], 'name': members[0]['name']}
            bi = binfo.get(r['code']) or {}
            cards[r['code']] = {
                'code': r['code'], 'name': r['name'], 'kind': '涨停',
                'theme': theme, 'theme_src': r['_src'],
                'industry': r['board'] or bi.get('industry') or '',
                'position': pos, 'rank_in_theme': rank,
                'theme_group_size': len(members),
                'lbc': r['lbc'], 'benchmark': bench,
                'amount_yi': r['amount_yi'], 'fund_yi': r['fund_yi'],
                'kpl_plate': (kpl.get(r['code']) or {}).get('plate') or '',
                'zt_reason': (kpl.get(r['code']) or {}).get('reason') or '',
                'yday_feedback': '',
            }

    # ---- 炸板卡（收盘快照自算） ----
    snap = _load(os.path.join(SNAPS, f'close-{date}.json'), {})
    zha = []
    for row in (snap.get('rows') or []):
        code = str(row.get('code') or '')
        if not code or code in cards:
            continue
        if not row.get('volume'):
            continue
        bi = binfo.get(code) or {}
        ld = bi.get('list_date') or ''
        if ld:
            try:
                if (datetime.strptime(date, '%Y-%m-%d')
                        - datetime.strptime(ld, '%Y-%m-%d')).days <= 7:
                    continue
            except Exception:
                pass
        ratio = limit_ratio(code, row.get('name') or '', bool(bi.get('st')))
        if touched_not_sealed(float(row.get('high') or 0),
                              float(row.get('close') or 0),
                              float(row.get('prev_close') or 0), ratio):
            zha.append({'code': code, 'name': row.get('name') or bi.get('name') or '',
                        'amount_yi': float(row.get('amount_yi') or 0),
                        'chg_pct': float(row.get('chg_pct') or 0)})
    zha.sort(key=lambda r: -r['amount_yi'])
    for r in zha:
        theme, src = primary_theme(r['code'])
        leader = None
        gm = groups.get(theme) or []
        if gm:
            leader = {'code': gm[0]['code'], 'name': gm[0]['name']}
        bi = binfo.get(r['code']) or {}
        cards[r['code']] = {
            'code': r['code'], 'name': r['name'], 'kind': '炸板',
            'theme': theme, 'theme_src': src,
            'industry': bi.get('industry') or '',
            'position': '炸板未封', 'rank_in_theme': None,
            'theme_group_size': len(gm),
            'lbc': 0, 'benchmark': leader,
            'amount_yi': r['amount_yi'], 'fund_yi': 0,
            'kpl_plate': '', 'zt_reason': '', 'yday_feedback': '',
        }

    # ---- 本轮明牌状态（题材层，同题材各卡一致） ----
    def theme_status(theme):
        v = tc.get(theme) if theme else None
        if not v:
            return '未明牌（未确认点火）'
        start = (v.get('cur_round') or {}).get('start') or ''
        daily = v.get('daily') or {}
        for d in sorted(daily.keys()):
            if d < start or d > date:
                continue
            day = daily[d] or {}
            if ((day.get('zt_count') or 0) >= 5
                    or ((day.get('leader') or {}).get('streak') or 0) >= 3):
                return f'已明牌（点火日 {d}）'
        return '未明牌（未确认点火）'

    for card in cards.values():
        card['theme_status'] = theme_status(card.get('theme') or '')

    # ---- 昨日反馈（只读卡内个股主档） ----
    for code, card in cards.items():
        bi = binfo.get(code) or {}
        card['yday_feedback'] = yday_feedback(
            code, card['name'], bool(bi.get('st')), date, prev_pool)

    # ---- 高标与 Top15 题材 ----
    high = [c for c in cards.values() if c['kind'] == '涨停' and c['lbc'] >= HIGH_STREAK]
    high.sort(key=lambda c: (-c['lbc'], -c['amount_yi']))
    themes_ranked = [(t, d) for t, d in ledger_today.items() if is_theme_label(t)]
    themes_ranked.sort(key=lambda kv: (-(kv[1].get('zt_count') or 0),
                                       -((kv[1].get('leader') or {}).get('streak') or 0),
                                       -(kv[1].get('amount_yi') or 0)))
    top_themes = []
    for theme, day in themes_ranked[:TOPN_THEME]:
        members = [r['code'] for r in zt
                   if theme in (cmap.get(r['code']) or [])]
        members.sort(key=lambda cd: (-(next((x['lbc'] for x in zt if x['code'] == cd), 0)),
                                     -(next((x['amount_yi'] for x in zt if x['code'] == cd), 0))))
        top_themes.append({
            'theme': theme, 'zt_count': day.get('zt_count'),
            'leader': day.get('leader'), 'members': members,
            'status': theme_status(theme),
        })

    out = {
        '_meta': {
            'date': date, 'built_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'prev_date': prev_date, 'kpl_src': kpl_src,
            'counts': {'zt': len(zt), 'zha': len(zha),
                       'high_marks': len(high), 'themes_top': len(top_themes),
                       'cards': len(cards)},
            'caliber': ('涨停=东财池收盘封板；炸板=收盘快照自算触板未封；'
                        '题材首选开盘啦板块归类对概念标签、无则台账/概念打分'
                        '（非题材标签已过滤、具体题材优先于宽口径标签）；'
                        '身位按题材内连板/成交额排名；明牌状态按台账本轮'
                        '点火日（单日涨停≥5 或龙头≥3板首现日）判定'),
        },
        'high_marks': [c['code'] for c in high],
        'themes_top': top_themes,
        'cards': cards,
    }
    os.makedirs(OUTDIR, exist_ok=True)
    jpath = os.path.join(OUTDIR, f'cards-{date}.json')
    with open(jpath, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    # ---- MD 摘要 ----
    def bench_s(c):
        b = c.get('benchmark')
        return f"{b['name']} {b['code']}" if b else '—'

    lines = [f"# 异动逻辑卡 · {date}", '',
             f"覆盖：涨停 {len(zt)} 只、炸板 {len(zha)} 只、高标（三板+）{len(high)} 只、"
             f"活跃题材 Top{len(top_themes)}；开盘啦涨停原因：{kpl_src}。"
             f"昨日反馈对 {prev_date}。", '']
    lines += ['## 高标（三连板以上）', '',
              '| 代码 | 名称 | 题材 | 明牌状态 | 连板 | 身位 | 对标 | 昨日反馈 | 涨停原因 |',
              '|---|---|---|---|---|---|---|---|---|']
    for c in high:
        lines.append(f"| {c['code']} | {c['name']} | {c['theme']} | {c['theme_status']} | {c['lbc']} | "
                     f"{c['position']} | {bench_s(c)} | {c['yday_feedback']} | {c['zt_reason']} |")
    lines += ['', '## 炸板（触板未封）', '',
              '| 代码 | 名称 | 题材 | 明牌状态 | 对标（题材龙头） | 昨日反馈 |',
              '|---|---|---|---|---|---|']
    for code in [c['code'] for c in sorted(
            (c for c in cards.values() if c['kind'] == '炸板'),
            key=lambda c: -c['amount_yi'])]:
        c = cards[code]
        lines.append(f"| {c['code']} | {c['name']} | {c['theme']} | {c['theme_status']} | {bench_s(c)} | {c['yday_feedback']} |")
    lines += ['', f'## 活跃题材 Top{len(top_themes)}', '']
    for t in top_themes:
        ld = t['leader'] or {}
        mem = '、'.join(
            f"{(binfo.get(cd) or {}).get('name') or cd}"
            f"（{(cards.get(cd) or {}).get('lbc', '')}板）" for cd in t['members'])
        lines.append(f"- **{t['theme']}**（涨停 {t['zt_count']} 只｜{t['status']}）龙头："
                     f"{ld.get('name', '')} {ld.get('code', '')}｜梯队：{mem}")
    lines += ['', '## 涨停全量', '',
              '| 代码 | 名称 | 题材 | 明牌状态 | 身位 | 连板 | 对标 | 昨日反馈 | 涨停原因 |',
              '|---|---|---|---|---|---|---|---|---|']
    zt_cards = [c for c in cards.values() if c['kind'] == '涨停']
    zt_cards.sort(key=lambda c: (-c['lbc'], -c['amount_yi']))
    for c in zt_cards:
        lines.append(f"| {c['code']} | {c['name']} | {c['theme']} | {c['theme_status']} | {c['position']} | "
                     f"{c['lbc']} | {bench_s(c)} | {c['yday_feedback']} | {c['zt_reason']} |")
    lines.append('')
    mpath = os.path.join(OUTDIR, f'cards-{date}.md')
    with open(mpath, 'w') as f:
        f.write('\n'.join(lines))

    stats = {'date': date, 'ok': True, 'zt': len(zt), 'zha': len(zha),
             'high_marks': len(high), 'themes_top': len(top_themes),
             'cards': len(cards), 'kpl_src': kpl_src,
             'json': jpath, 'md': mpath}
    if check:
        print(json.dumps(stats, ensure_ascii=False))
    return stats


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()
    r = main(args.date, check=True)
    if not r.get('ok'):
        sys.exit(1)
