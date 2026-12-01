# -*- coding: utf-8 -*-
"""把「未路由到带表文件」拆成可归因的子类，并给出反事实估计。

为什么要拆
----------
`no_source_routed` 是一个大杂烩：只要主召回前 N 位里没有带表的文件，
就记成这一类。但里面至少有四种完全不同的原因：

| 子类 | 含义 | 该修哪里 |
|---|---|---|
| `gold_not_recalled` | gold 文件根本没进 Top5 | 主召回质量 |
| `gold_outside_window` | gold 在 Top5，但排名 > N | 窗口大小（策略） |
| `gold_has_no_table` | gold 在窗口内，但它没有表格片段 | 覆盖（语料/映射） |
| `intercepted_by_earlier_file` | 窗口内更靠前的**别的**文件有表，被截走 | 选源策略 |

不拆开就只会得出"主召回不行"这一句结论，而四种原因的修法完全不同。

只读已产出的评测结果，不重跑检索 —— 路由轨迹（有序主召回 + has_tables）
已经存在结果里了。

用法
----
    python scripts/analyze_routing.py --result <eval.json> --out routing.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def classify(row: Dict[str, Any], window: int) -> Dict[str, Any]:
    """给一条 `no_source_routed` 定子类。"""
    routing = row.get('routing') or {}
    hits = routing.get('main_hits') or []
    gold = routing.get('gold_path') or ''
    ranks = [i + 1 for i, h in enumerate(hits) if h.get('path') == gold]
    gold_rank = ranks[0] if ranks else None
    gold_has_table = next((h.get('has_tables') for h in hits
                           if h.get('path') == gold), None)

    if gold_rank is None:
        sub = 'gold_not_recalled'
    elif gold_rank > window:
        sub = 'gold_outside_window'
    elif not gold_has_table:
        sub = 'gold_has_no_table'
    else:
        # gold 在窗口内且有表 —— 那不该是 no_source_routed，除非映射缺失
        sub = 'gold_in_window_but_unmapped'

    # 窗口内有没有"更靠前的别的文件"带着表
    earlier_tabled = [h['path'] for h in hits[:window]
                      if h.get('has_tables') and h.get('path') != gold]
    return {
        'id': row['id'], 'type': row.get('type'),
        'query': row.get('query') or row.get('question'),
        'sub': sub,
        'gold_rank': gold_rank,
        'gold_has_table': gold_has_table,
        'earlier_tabled_files': earlier_tabled,
        'first_tabled_rank': next((i + 1 for i, h in enumerate(hits)
                                   if h.get('has_tables')), None),
    }


def counterfactual(rows: List[Dict[str, Any]], windows=(2, 3, 5, 8)) -> Dict[str, Any]:
    """窗口放大到 N 时，多少题能"摸到 gold 那张表"。"""
    out: Dict[str, Any] = {}
    for w in windows:
        reach = sum(1 for r in rows
                    if r['gold_rank'] and r['gold_rank'] <= w
                    and r['gold_has_table'])
        out[f'window={w}'] = {'reachable': reach, 'total': len(rows),
                              'rate': round(reach / max(1, len(rows)), 4)}
    return out


def analyze(path: str, window: int = 2) -> Dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    rows = data.get('rows') or []

    verdicts = Counter(r['verdict'] for r in rows)
    reasons = Counter(r.get('supplement_reason') or '' for r in rows)

    no_route = [r for r in rows if r['verdict'] == 'no_source_routed']
    details = [classify(r, window) for r in no_route]
    subs = Counter(d['sub'] for d in details)

    # 全部题的"gold 排名分布"，用来区分"没召回"和"召回但排得靠后"
    all_ranks = []
    for r in rows:
        rk = (r.get('routing') or {}).get('main_hits') or []
        gold = (r.get('routing') or {}).get('gold_path') or ''
        all_ranks.append(next((i + 1 for i, h in enumerate(rk)
                               if h.get('path') == gold), None))
    rank_dist = Counter('未进Top5' if x is None else f'rank{x}'
                        for x in all_ranks)

    return {
        'source': path,
        'window': window,
        'items': len(rows),
        'verdicts': dict(verdicts),
        'reasons': dict(reasons),
        'gold_rank_distribution': dict(rank_dist),
        'no_source_routed': {
            'count': len(no_route),
            'subtypes': dict(subs),
            'details': details,
        },
        'counterfactual': counterfactual(details),
        'note': ('子类按"gold 是否进 Top5 / 是否在窗口内 / gold 有没有表"划分；'
                 '反事实只说明"窗口放大能摸到多少"，不代表放大后证据就对。'),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='未路由题归因')
    ap.add_argument('--result', required=True)
    ap.add_argument('--window', type=int, default=2)
    ap.add_argument('--out')
    args = ap.parse_args()

    r = analyze(args.result, args.window)
    if args.out:
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding='utf-8')

    print(f"题数 {r['items']}，窗口 {r['window']}")
    print('判定：', r['verdicts'])
    print('gold 排名：', r['gold_rank_distribution'])
    ns = r['no_source_routed']
    print(f"\n未路由 {ns['count']} 题，拆解：")
    for k, v in sorted(ns['subtypes'].items(), key=lambda x: -x[1]):
        print(f'  {k:28s} {v}')
    print('\n反事实（窗口放大能摸到 gold 表的题数）：')
    for k, v in r['counterfactual'].items():
        print(f"  {k:12s} {v['reachable']}/{v['total']} = {v['rate']:.1%}")
    if args.out:
        print(f'\n已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
