# -*- coding: utf-8 -*-
"""答案可推导性：注入的证据里**能不能机械读出** gold 答案。

为什么需要这一层
----------------
`complete` 只判"必要条件齐不齐"（单位/脚注/表头/基准）。它**不判答案对不对** ——
证据里可能齐了所有条件，但那个数字根本不在里面，或者挂在别的列下面。
docs/84 把这列为"答案正确性未测"，这是它的**可自动化部分**。

判的是什么
----------
不判"答对"，判"**读得出来**"：

1. gold 答案的数值是否出现在**gold 那一行**（含被合并的同名表）的渲染文本里
2. 该数值旁边是否有 `gold_column` 的列名（同一分组内）
3. 单位是否跟着（`required.unit`）

三条都过 → `derivable`；缺任何一条 → 记原因。
**`derivable` 不等于答对**，但 `not derivable` 一定答不对。
这是必要条件检验，不是充分条件。

用法
----
    python scripts/check_answer_derivable.py --run <评测结果.json> --out <out.json>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RE_NUM = re.compile(r'\d+(?:\.\d+)?')
RE_SPACE = re.compile(r'\s+')


def _norm(s: str) -> str:
    return RE_SPACE.sub('', s or '')


def _numbers(text: str) -> List[str]:
    return RE_NUM.findall(text or '')


def _find_gold_units(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """命中里属于 gold 那一行的单元（含被合并进来的同名表）。"""
    gold = row.get('gold_locator') or ''
    out = []
    for u in row.get('unit_records') or []:
        ids = [u.get('id')] + list(u.get('also_ids') or [])
        if gold and gold in ids:
            out.append(u)
    return out


def check_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """判一题：答案能不能从注入证据里读出来。"""
    answer = _norm(row.get('gold_answer') or '')
    req = row.get('required') or {}
    gold_col = _norm((req.get('header_path') or [''])[-1]
                     if req.get('header_path') else '')
    res: Dict[str, Any] = {
        'id': row['id'], 'type': row['type'],
        'verdict': row.get('verdict'),
        'gold_answer': row.get('gold_answer'),
        'status': '', 'reason': '',
    }

    if not answer:
        res['status'], res['reason'] = 'no_gold', '题集没绑答案'
        return res

    units = _find_gold_units(row)
    if not units:
        # 没命中 gold 行时，"可推导性"无从谈起（这是检索失败，不是可推导性问题）
        res['status'] = 'not_reached'
        res['reason'] = f"未命中 gold 行（{row.get('verdict')}）"
        return res

    texts = [_norm(u.get('rendered_text') or '') for u in units]
    blob = ' '.join(texts)

    # 1) 数值在不在
    nums = _numbers(answer)
    if not nums:
        res['status'], res['reason'] = 'no_number', '答案是文字，无法机械核对'
        return res
    missing = [n for n in nums if n not in blob]
    if missing:
        res['status'] = 'number_missing'
        res['reason'] = f'答案数值 {"、".join(missing)} 不在 gold 行的证据里'
        return res

    # 2) 列名在不在（group/unit 类有 header_path；range 类用 range_text）
    if gold_col and gold_col not in blob:
        res['status'] = 'column_missing'
        res['reason'] = f'列名「{gold_col}」不在证据里，数值无法定位到列'
        return res

    # 3) 单位
    unit = _norm(req.get('unit') or '')
    if unit and unit not in blob:
        res['status'] = 'unit_missing'
        res['reason'] = f'单位 {unit} 不在证据里'
        return res

    # 4) 脚注正文（footnote 类）
    for item in req.get('footnote_texts') or []:
        need = _norm(item.get('text') or '')
        if need and need not in blob:
            res['status'] = 'footnote_text_missing'
            res['reason'] = f"脚注 {item.get('marker')} 正文不在证据里"
            return res

    res['status'] = 'derivable'
    res['reason'] = '数值、列名、单位都在 gold 行的证据里'
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description='答案可推导性检验')
    ap.add_argument('--run', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    data = json.loads(Path(args.run).read_text(encoding='utf-8'))
    rows = data.get('rows') or []
    checks = [check_row(r) for r in rows]

    by_status: Dict[str, int] = {}
    for c in checks:
        by_status[c['status']] = by_status.get(c['status'], 0) + 1

    reached = [c for c in checks if c['status'] != 'not_reached']
    derivable = [c for c in checks if c['status'] == 'derivable']

    out = {
        'schema': 'answer-derivable-v1',
        'run': args.run,
        'n': len(checks),
        'by_status': by_status,
        # 分母是"命中 gold 行的题"，不是全部题 —— 检索失败另算
        'reached': len(reached),
        'derivable': len(derivable),
        'derivable_rate_of_reached': (round(len(derivable) / len(reached), 4)
                                      if reached else 0.0),
        'caveat': ('`derivable` 只说明"数值/列名/单位都在证据里"，'
                   '**不等于答对**；但 `not derivable` 一定答不对。'),
        'checks': checks,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    print(f"题数 {len(checks)}：{by_status}")
    print(f"命中 gold 行 {len(reached)}，其中可推导 {len(derivable)}"
          f"（{out['derivable_rate_of_reached']:.1%}）")
    for c in checks:
        if c['status'] not in ('derivable', 'not_reached'):
            print(f"  [{c['status']}] {c['id']} {c['reason']}")
    print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
