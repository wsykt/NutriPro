# -*- coding: utf-8 -*-
"""把"同一问法、不同来源"的重复题合并成一条，并标出**可接受来源集合**。

为什么不能简单删一条
--------------------
`「蔬菜类（综合）」的「质量 (g)」在什么条件下适用？` 在两份食养指南里各有一条，
答案都是 250（g）。**这不是题集出错，是同一个自然问题有两个都正确的出处。**
删掉一条等于假装只有一个答案；留着两条等于同一道题算两遍分（docs/91 §5.2）。

正确做法：合并成一条，标 `acceptable_locators = [两边的 locator]`。
评测时命中任意一个都算命中，分母也不再重复计。

判据（什么算"同一问法"）
------------------------
- `question_no_doc` 归一化后完全相同（去空白）
- 去重**只按问法**，不按表：同表不同问法不算重复

合并后保留第一条的 id 与 gold_locator 作为主身份，其余进 `acceptable_locators`。
`gold_answer_text` 必须一致 —— 不一致说明两个来源的答案不同，
那不是重复题，是**冲突题**，要单独标出来交人审，不能合并。

用法
----
    python scripts/build_keepset.py --eval-set 表格评测集-v5-20261031.json \
        --out 表格评测集-v6-保留集-20261031.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RE_SPACE = re.compile(r'\s+')


def _qkey(it: Dict[str, Any]) -> str:
    return RE_SPACE.sub('', it.get('question_no_doc') or it.get('question') or '')


def build(eval_path: str) -> Dict[str, Any]:
    data = json.loads(Path(eval_path).read_text(encoding='utf-8'))
    items: List[Dict[str, Any]] = data.get('items') or []

    groups: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for it in items:
        groups.setdefault(_qkey(it), []).append(it)

    kept: List[Dict[str, Any]] = []
    merged_log: List[Dict[str, Any]] = []
    conflicts: List[Dict[str, Any]] = []

    for key, group in groups.items():
        if len(group) == 1:
            it = dict(group[0])
            it['acceptable_locators'] = [it['gold_locator']]
            kept.append(it)
            continue

        base = dict(group[0])
        answers = {RE_SPACE.sub('', (g.get('gold_answer_text') or ''))
                   for g in group}
        if len(answers) > 1:
            # 答案不同 → 冲突题，不合并，原样保留并标出来
            for g in group:
                it = dict(g)
                it['acceptable_locators'] = [g['gold_locator']]
                it['answer_conflict'] = sorted(answers)
                kept.append(it)
            conflicts.append({
                'question': group[0].get('question_no_doc'),
                'ids': [g['id'] for g in group],
                'answers': sorted(answers),
            })
            continue

        base['acceptable_locators'] = [g['gold_locator'] for g in group]
        base['merged_from'] = [g['id'] for g in group]
        base['merge_note'] = ('同一问法在不同来源下都有同一答案，'
                              '命中任一来源都算命中')
        kept.append(base)
        merged_log.append({
            'question': base.get('question_no_doc'),
            'kept_id': base['id'],
            'merged_ids': base['merged_from'],
            'acceptable_locators': base['acceptable_locators'],
        })

    out = dict(data)
    out['schema'] = 'table-eval-v1-keepset'
    out['source_eval_set'] = eval_path
    out['counts'] = dict(data.get('counts') or {})
    out['counts'].update({
        'items': len(kept),
        'items_before_merge': len(items),
        'merged_groups': len(merged_log),
        'merged_away': len(items) - len(kept),
        'answer_conflicts': len(conflicts),
    })
    out['merge_log'] = merged_log
    out['answer_conflicts'] = conflicts
    out['note'] = ('保留集：同一问法合并为一条，`acceptable_locators` 列可接受来源。'
                   '答案不同的重复题不合并，标 `answer_conflict` 交人审。')
    out['items'] = kept
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='合并重复问法，产出保留集')
    ap.add_argument('--eval-set', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    out = build(args.eval_set)
    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')

    c = out['counts']
    print(f"题数 {c['items_before_merge']} → {c['items']}"
          f"（合并 {c['merged_groups']} 组，去掉 {c['merged_away']} 条）")
    if out['answer_conflicts']:
        print(f"** 答案冲突 {len(out['answer_conflicts'])} 组，未合并，需人审 **")
    for m in out['merge_log']:
        print(f"  合并：{m['question'][:38]}")
        print(f"        {m['merged_ids']} → {m['kept_id']}")
    print(f'已写入：{p}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
