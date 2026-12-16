#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
题材周期台账（theme_cycle）——2026-11-09 建，用户定：选股判断不许只看当日截面，
每个候选主线题材先回溯周期定位（点火初期／主升／震荡分歧／退潮）。

口径（定版，改口径先改这里的注释）：
- 每日涨停名单与连板高度：东财涨停池日档 market-data/pools/zt-<日期>.json。
  池内个股的 board 字段是东财行业二级，只作个股行业标注，**不作题材口径**。
- 题材归属：东财概念板块——market-data/concept_map.json（个股→概念标签，
  全市场约 5.6k 只）＋ concepts.json（概念成分表）。一只涨停股按其概念标签
  **多归属**聚合到每个概念（与市场实际炒作归属一致：题材列本就分开记
  行业板块与概念归属，本台账记的是概念这一路）。
- 入账门槛：某题材某日涨停家数 ≥2，或当日最高连板 ≥2（有梯队高度），
  才记一条 daily；active_days 以入账日为准。
- 发酵轮次：以涨停池文件日期序列为交易日历，相邻入账日相隔 ≥5 个交易日
  视为断轮；最后一段是当前轮，其前一段记为 prev_round（上轮发酵），
  peak_height 为该轮内最高 leader 连板。
- leader streak：涨停池 lbc（连板数）；amount_yi 为该题材当日涨停股
  成交额合计（亿元），作量能趋势的近似。
- 已知误差：①涨停池日档自 2026-10-06 起归档，个别早期日期池为空
  （抓取缺失日，只跳过不补造）；②概念成分是 concept_map 建表时点快照，
  早期日期用今日成分回映射，个股概念增删会带来小误差；
  ③first_seen 只是本窗口内首次入账，不是题材历史首次点火。

刷新方式：全量重算（窗口小、秒级）。每晚由 update_archive_daily.py 尾部
调用 main()（失败不阻断日K增量）；也可单独运行：
    python3 theme_cycle.py          # 重建 theme-cycle.json
    python3 theme_cycle.py --check  # 重建并打印自检摘要
输出：market-data/theme-cycle.json
结构：{"_meta": {...}, "<题材>": {first_seen, active_days[], daily{日期:
{zt_count, leader{code,name,streak}, zt_names[], amount_yi}},
prev_round{start,end,peak_height}|null, cur_round{...}}}
"""
import json
import os
import sys
from datetime import datetime

BASE = os.path.expanduser('~/workspace/market-data')
POOLS = os.path.join(BASE, 'pools')
OUT = os.path.join(BASE, 'theme-cycle.json')
MIN_COUNT = 2        # 入账门槛：当日涨停家数
MIN_STREAK = 2       # 或当日最高连板达到此数也入账
ROUND_GAP = 5        # 相邻入账日相隔 ≥ 此交易日数视为断轮


def _pool_rows(path):
    try:
        d = json.load(open(path))
    except Exception:
        return []
    rows = d.get('pool') or []
    out = []
    for r in rows:
        raw = r.get('raw') or {}
        code = r.get('code') or raw.get('c')
        if not code:
            continue
        out.append({
            'code': str(code),
            'name': r.get('name') or raw.get('n') or '',
            'lbc': int(r.get('lbc') or raw.get('lbc') or 1),
            'amount_yi': float(r.get('amount_yi') or 0),
        })
    return out


def build():
    files = sorted(f for f in os.listdir(POOLS)
                   if f.startswith('zt-') and f.endswith('.json'))
    calendar = [f[3:-5] for f in files]
    cal_idx = {d: i for i, d in enumerate(calendar)}
    cmap = json.load(open(os.path.join(BASE, 'concept_map.json')))['map']

    themes = {}   # name -> {date: daily_entry}
    unmapped = 0
    for d in calendar:
        rows = _pool_rows(os.path.join(POOLS, f'zt-{d}.json'))
        if not rows:
            continue
        per = {}
        for r in rows:
            tags = cmap.get(r['code'])
            if not tags:
                unmapped += 1
                continue
            for t in tags:
                e = per.setdefault(t, {'zt_count': 0, 'amount_yi': 0.0,
                                       'names': [], 'leader': None})
                e['zt_count'] += 1
                e['amount_yi'] += r['amount_yi']
                e['names'].append(r['name'])
                if e['leader'] is None or r['lbc'] > e['leader']['streak']:
                    e['leader'] = {'code': r['code'], 'name': r['name'],
                                   'streak': r['lbc']}
        for t, e in per.items():
            if e['zt_count'] >= MIN_COUNT or e['leader']['streak'] >= MIN_STREAK:
                themes.setdefault(t, {})[d] = {
                    'zt_count': e['zt_count'],
                    'leader': e['leader'],
                    'zt_names': e['names'],
                    'amount_yi': round(e['amount_yi'], 2),
                }

    out = {'_meta': {
        'built_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'window': {'start': calendar[0] if calendar else None,
                   'end': calendar[-1] if calendar else None,
                   'trading_days': calendar},
        'caliber': '涨停名单/连板=东财涨停池日档；题材归属=东财概念'
                   '（concept_map 个股概念标签多归属）；入账门槛 zt≥2 或连板≥2',
        'theme_count': len(themes),
        'unmapped_zt_rows': unmapped,
    }}
    for t in sorted(themes, key=lambda x: max(themes[x]), reverse=True):
        daily = themes[t]
        days = sorted(daily)
        rounds = [[days[0]]]
        for prev, cur in zip(days, days[1:]):
            if cal_idx[cur] - cal_idx[prev] >= ROUND_GAP:
                rounds.append([cur])
            else:
                rounds[-1].append(cur)

        def rsum(rd):
            return {'start': rd[0], 'end': rd[-1],
                    'peak_height': max(daily[d]['leader']['streak'] for d in rd)}
        out[t] = {
            'first_seen': days[0],
            'active_days': days,
            'daily': {d: daily[d] for d in days},
            'prev_round': rsum(rounds[-2]) if len(rounds) >= 2 else None,
            'cur_round': rsum(rounds[-1]),
        }
    return out


def main():
    data = build()
    with open(OUT, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    return data


def check(data):
    meta = data['_meta']
    print(f"题材数 {meta['theme_count']}｜窗口 {meta['window']['start']} ~ "
          f"{meta['window']['end']}（{len(meta['window']['trading_days'])} 个交易日档）"
          f"｜未映射涨停行 {meta['unmapped_zt_rows']}")
    for t in ('机器人概念', '商业航天', '光伏概念'):
        e = data.get(t)
        if not e:
            print(f"[{t}] 窗口内未入账")
            continue
        seq = ' '.join(
            f"{d[5:]}:{e['daily'][d]['zt_count']}只/高{e['daily'][d]['leader']['streak']}板"
            for d in e['active_days'])
        print(f"[{t}] 首见 {e['first_seen']}｜活跃 {len(e['active_days'])} 天｜"
              f"上轮 {e['prev_round']}｜序列 {seq}")


if __name__ == '__main__':
    data = main()
    if '--check' in sys.argv:
        check(data)
