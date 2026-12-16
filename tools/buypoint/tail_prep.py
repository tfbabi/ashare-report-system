#!/usr/bin/env python3
"""Tail-pick digest: distill scan_daily tail output + fact-sheet + registry
into one compact brief for the 14:00 tail-pick run.

The executor reads this digest as its data base instead of the full
scan_daily markdown (~160 rows x 19 cols) and the raw line materials.
scan_daily's full JSON stays on disk for code-level lookups.

Usage:
  python3 tail_prep.py --date <YYYY-MM-DD>
    [--scan <tail-scan json>] [--out <digest md>]
Defaults:
  scan = ~/workspace/goals/goal/hidden_files/tail-scan-<date>.json
  out  = ~/workspace/goals/goal/hidden_files/tail-digest-<date>.md
"""
import argparse, json, os, sys
from collections import Counter

W = os.path.expanduser('~/workspace')
HF = f'{W}/goals/goal/hidden_files'

TAG_SKIP = ('指数', '风格', 'MSCI', '富时', '标普', '股通', '融资融券',
            '中证', '上证', '国证', '昨日', '预增', '预减', '板块')


def limit_pct(code):
    if code.startswith(('688', '300', '301')):
        return 20.0
    if code.startswith(('92', '43', '83', '87')):
        return 30.0
    return 10.0


def fmt_row(r):
    return (f"{r.get('name')}({r.get('code')}) {r.get('chg', 0):+.2f}% "
            f"现价{r.get('price')} 额{r.get('amount_yi', 0):.1f}亿 "
            f"换手{r.get('turn', 0):.1f}% 堆量{r.get('heap_ratio')} "
            f"距MA5{r.get('dist_ma5_pct', 0):+.1f}% 连涨{r.get('streak')} "
            f"{r.get('form') or ''}").strip()


def main():
    ap = argparse.ArgumentParser(description='Distill tail-pick data base')
    ap.add_argument('--date', required=True)
    ap.add_argument('--scan', default=None)
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    date = args.date
    scan_path = args.scan or f'{HF}/tail-scan-{date}.json'
    out_path = args.out or f'{HF}/tail-digest-{date}.md'

    if not os.path.exists(scan_path):
        sys.exit(f'scan json missing: {scan_path} (run scan_daily --mode tail --json-out first)')
    rows = json.load(open(scan_path, encoding='utf-8'))
    if isinstance(rows, dict):  # tolerate bucketed legacy format
        flat = []
        for v in rows.values():
            if isinstance(v, list):
                flat.extend(v)
        rows = flat
    seen = {}
    for r in rows:
        seen[r.get('code')] = r
    rows = list(seen.values())
    for r in rows:
        r.setdefault('amount_yi', r.get('amt_yi', 0) or 0)

    L = [f'# 尾盘底稿摘要 {date}（脚本生成；执行体以此为数据面，原始扫描 JSON 只作按代码回查）', '']
    snap_label = next((r.get('snapshot_label') for r in rows
                       if r.get('snapshot_label')), None)
    if snap_label:
        L.append(f'扫描快照：{snap_label}')
        L.append('')

    # --- status card from midday fact sheet (verbatim key lines) ---
    fs = f'{W}/market-data/fact-sheet-{date}-midday.md'
    L.append('## 状态卡（午间口径，来源 fact-sheet-midday；尾盘动向由执行体按 14:00 快照补一句）')
    if os.path.exists(fs):
        keep = ('指数：', '宽度', '梯队', '强行业', '弱行业')
        got = [ln.strip() for ln in open(fs, encoding='utf-8')
               if ln.strip().startswith(keep)]
        L.extend(got if got else ['（底稿关键行未匹配，执行体回查原文件）'])
    else:
        L.append('（fact-sheet-midday 缺失，执行体自行补状态卡）')
    L.append('')

    # --- candidate buckets ---
    strong = sorted([r for r in rows if r.get('chg', 0) >= 3 and r.get('amount_yi', 0) >= 2],
                    key=lambda r: -r['chg'])[:25]
    strong_codes = {r['code'] for r in strong}
    mild = sorted([r for r in rows
                   if -3 <= r.get('chg', 0) <= 9.5 and r.get('turn', 0) >= 2
                   and r.get('amount_yi', 0) >= 1.5 and r['code'] not in strong_codes],
                  key=lambda r: -r['amount_yi'])[:25]
    lim = [r for r in rows if r.get('chg', 0) >= limit_pct(r.get('code', '')) * 0.98]
    L.append(f'## 候选桶（scan_daily tail 全字段共 {len(rows)} 只已分析）')
    L.append(f'### 强势桶（涨幅≥3%、成交额≥2亿，前 {len(strong)}）')
    L.extend(f'- {fmt_row(r)}' for r in strong)
    L.append(f'### 温和桶（-3%~+9.5%、换手≥2%、成交额≥1.5亿，前 {len(mild)}）')
    L.extend(f'- {fmt_row(r)}' for r in mild)
    L.append(f'### 涨停/临近涨停 {len(lim)} 只（只作强度确认、不进正式）')
    L.append('、'.join(f"{r.get('name')}({r.get('code')}) {r.get('chg', 0):+.1f}%"
                        for r in sorted(lim, key=lambda r: -r['chg'])[:12]))
    L.append('')

    # --- full analysis-set exposure (2026-11-18, prep-fix item 5) ---
    # Digest previously surfaced only strong25+mild25+limit12 (~50 of 274);
    # append the whole scan analysis set in compact form, grouped by the
    # same bucket definitions without caps, plus the remainder, so the
    # executor's read surface matches the actual selection universe.
    def short(r):
        return (f"{r.get('name')}({r.get('code')}) {r.get('chg', 0):+.1f}% "
                f"额{r.get('amount_yi', 0):.1f}亿 换手{r.get('turn', 0):.1f}%")
    strong_all = sorted([r for r in rows if r.get('chg', 0) >= 3
                         and r.get('amount_yi', 0) >= 2],
                        key=lambda r: -r['chg'])
    sa_codes = {r['code'] for r in strong_all}
    mild_all = sorted([r for r in rows
                       if -3 <= r.get('chg', 0) <= 9.5 and r.get('turn', 0) >= 2
                       and r.get('amount_yi', 0) >= 1.5
                       and r['code'] not in sa_codes],
                      key=lambda r: -r['amount_yi'])
    ma_codes = {r['code'] for r in mild_all}
    rest = sorted([r for r in rows
                   if r['code'] not in sa_codes and r['code'] not in ma_codes],
                  key=lambda r: -r.get('amount_yi', 0))
    L.append(f'## 分析集全量露出（scan 分析集共 {len(rows)} 只，与候选桶同口径未截断＋其余）')
    L.append(f'### 强势桶全量（涨幅≥3%、成交额≥2亿，共 {len(strong_all)}）')
    L.extend(f'- {short(r)}' for r in strong_all)
    L.append(f'### 温和桶全量（-3%~+9.5%、换手≥2%、成交额≥1.5亿，共 {len(mild_all)}）')
    L.extend(f'- {short(r)}' for r in mild_all)
    L.append(f'### 分析集其余（未入两桶，共 {len(rest)}）')
    L.extend(f'- {short(r)}' for r in rest)
    L.append('')

    # --- concept aggregation over the analysed universe ---
    cm_path = f'{W}/market-data/concept_map.json'
    if os.path.exists(cm_path):
        cm = json.load(open(cm_path, encoding='utf-8'))
        cmap = cm.get('map') or cm.get('codes') or {}
        cnt = Counter()
        reps = {}
        for r in rows:
            for c in cmap.get(r.get('code'), []) or []:
                if any(s in c for s in TAG_SKIP):
                    continue
                cnt[c] += 1
                reps.setdefault(c, []).append(r.get('name'))
        L.append('## 候选概念聚合（候选全集计数，前 8）')
        for c, n in cnt.most_common(8):
            L.append(f'- {c}：{n} 只（{"、".join(reps[c][:3])}）')
        L.append('')

    # --- today's mentions so far (midday registry) ---
    reg_path = f'{W}/market-data/mentions-{date}-midday.json'
    L.append('## 今日已提及（提及注册表 midday 口径）')
    if os.path.exists(reg_path):
        reg = json.load(open(reg_path, encoding='utf-8'))
        rrows = reg.get('rows', [])
        by_sess = Counter(r.get('first_session', '?') for r in rrows)
        tiers = Counter(r.get('first_tier', '?') for r in rrows)
        L.append(f"共 {len(rrows)} 只（{'、'.join(f'{k} {v}' for k, v in by_sess.items())}；"
                 f"{'、'.join(f'{k} {v}' for k, v in tiers.items())}）。"
                 f"去重细查走 picks_day_ledger.py，本摘要不列全名。")
    else:
        L.append('（midday 注册表缺失，执行体走 picks_day_ledger.py 紧凑清单）')
    L.append('')

    txt = '\n'.join(L)
    open(out_path, 'w', encoding='utf-8').write(txt)
    print(f'digest written: {out_path} ({len(txt)} chars, rows={len(rows)})',
          file=sys.stderr)


if __name__ == '__main__':
    main()
