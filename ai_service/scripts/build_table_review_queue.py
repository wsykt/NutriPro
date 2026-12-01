# -*- coding: utf-8 -*-
"""生成待修队列与表格题集候选证据池。

三件事分开，互不混用
--------------------
1. **疑似合并行队列**（`merged_rows_suspected`）

   "一格超过 5 个视觉行"是**启发式**，合法多行菜谱也会命中。
   不能把标记全局等同提取错误。所以队列里给每行附：视觉行数、单元格数、
   是否已审核失败、片段原文，供人判断"是漏切了还是本来就该合并"。

2. **子表头作用范围队列**

   4 条子表头的问题不是"role 没改成 header"，而是**作用范围没界定** ——
   下方值会继承错误的上级标题。所以队列要记：子表头所在行、上方最近的真表头行、
   下方第一个数据行，供人界定"这个子表头管到哪一行"。

3. **表格题集候选证据池**

   不是出题，是**选料**：从 valid 片段里挑"带数值 + 带单位 + 带脚注"的行，
   每条附完整来源（sha / 页码 / 表题 / 行号 / locator）。
   出题和审核由人做 —— 机器不假装能出题。

用法
----
    python scripts/build_table_review_queue.py --fragments <frag.json> \
        --audit <audit.json> --out-queue queue.json --out-pool pool.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 单位（只用于挑候选料，不参与判定）
RE_UNIT = re.compile(r'(?:g|mg|kg|kcal|kJ|mL|ml|%|克|毫克|毫升|千卡|千焦)')
# 数值
RE_NUMBER = re.compile(r'\d')
# 子表头嫌疑：整行没有数值，但下一行有
RE_FORMULA = re.compile(r'[A-Za-z]\s*=\s*[A-Za-z]\s*[×*/+\-]')


def _load(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding='utf-8'))


def build_merged_queue(frags: List[Dict[str, Any]],
                       audit: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for f in frags:
        flags = f.get('quality_flags') or []
        if 'merged_rows_suspected' not in flags:
            continue
        loc = f.get('locator') or ''
        a = audit.get(loc) or {}
        out.append({
            'locator': loc,
            'source_file': f.get('source_file'),
            'source_path': (f.get('source_ref') or {}).get('doc_id'),
            'page': (f.get('source_ref') or {}).get('pdf_page'),
            'region_id': f.get('region_id'),
            'row': f.get('row'),
            'table_label': (f.get('source_ref') or {}).get('region_label'),
            'text': f.get('text'),
            'quality_flags': flags,
            'audit_ok': a.get('ok'),
            'audit_checks': a.get('checks'),
            'review_status': 'pending_repair',
            'review_note': '',
            'decision': '',
            'candidates': [],
        })
    return out


def build_subheader_queue(frags: List[Dict[str, Any]],
                          audit: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """审核表头失败的行 = 子表头嫌疑。

    不只看"表头缺"，还要记上下相邻行，才能界定作用范围。
    """
    by_region: Dict[str, List[Dict[str, Any]]] = {}
    for f in frags:
        by_region.setdefault(f.get('region_id') or '', []).append(f)
    for v in by_region.values():
        v.sort(key=lambda x: x.get('row') or 0)

    out = []
    for loc, a in audit.items():
        if a.get('ok'):
            continue
        checks = a.get('checks') or {}
        if checks.get('cells_text_exact', True) is False:
            continue  # 字符对不上是另一类问题
        rid = a.get('region_id')
        row = a.get('row')
        sibs = by_region.get(rid or '') or []
        idx = next((i for i, x in enumerate(sibs) if x.get('row') == row), None)
        out.append({
            'locator': loc,
            'source_file': a.get('file'),
            'page': a.get('page'),
            'region_id': rid,
            'row': row,
            'text': a.get('text'),
            'above': sibs[idx - 1]['text'][:60] if idx not in (None, 0) else None,
            'below': sibs[idx + 1]['text'][:60] if idx is not None and idx + 1 < len(sibs) else None,
            'review_status': 'pending_scope',
            'header_scope': {'from_row': row, 'to_row': None},
            'review_note': '',
        })
    return out


def build_candidate_pool(frags: List[Dict[str, Any]],
                         *, limit: int = 40) -> Dict[str, Any]:
    """挑"带数值 + 带单位 + 带脚注"的 valid 行作为出题原料。"""
    pool = []
    for f in frags:
        if f.get('kind') != 'table_row':
            continue
        flags = set(f.get('quality_flags') or [])
        if flags & {'merged_rows_suspected', 'label_only_no_value',
                    'empty_row_label', 'unit_row'}:
            continue
        text = f.get('text') or ''
        if not RE_NUMBER.search(text):
            continue
        if not RE_UNIT.search(text):
            continue
        notes = [n.get('marker') for n in (f.get('footnote_refs') or [])]
        # 优先选带脚注的（条件完整性最值得考）
        score = (3 if notes else 0) + (1 if '%' in text or 'kcal' in text else 0)
        pool.append({
            'locator': f.get('locator'),
            'source_file': f.get('source_file'),
            'page': (f.get('source_ref') or {}).get('pdf_page'),
            'region_id': f.get('region_id'),
            'row': f.get('row'),
            'table_label': (f.get('source_ref') or {}).get('region_label'),
            'text': text,
            'footnote_markers': notes,
            'has_unit': True,
            'has_number': True,
            'priority': score,
            'suggested_kinds': _suggest_kinds(text, notes),
            'question': '',
            'gold_evidence_scope': '',
            'review_status': 'draft_candidate',
        })
    pool.sort(key=lambda x: (-x['priority'], x['locator'] or ''))
    return {'note': ('这是**选料**不是出题。每条附完整来源，'
                     '出题/审核/绑定 gold 由人完成。'),
            'count': len(pool), 'items': pool[:limit]}


def _suggest_kinds(text: str, notes: List[str]) -> List[str]:
    kinds = []
    if RE_UNIT.search(text):
        kinds.append('单位')
    if '%' in text or 'kcal' in text or '～' in text or '~' in text:
        kinds.append('数值范围')
    if notes:
        kinds.append('脚注条件')
    if any(w in text for w in ('岁', '孕期', '哺乳', '老年', '儿童', '男性', '女性')):
        kinds.append('人群')
    return kinds


def main() -> int:
    ap = argparse.ArgumentParser(description='待修队列 + 题集候选池')
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--out-queue')
    ap.add_argument('--out-pool')
    ap.add_argument('--pool-limit', type=int, default=40)
    args = ap.parse_args()

    frag_data = _load(args.fragments)
    frags = frag_data.get('fragments') or []
    audit_raw = _load(args.audit)
    audit = {r['locator']: r for r in (audit_raw.get('rows') or [])}

    merged = build_merged_queue(frags, audit)
    sub = build_subheader_queue(frags, audit)
    pool = build_candidate_pool(frags, limit=args.pool_limit)

    print(f"疑似合并行：{len(merged)} 条 → 待修队列")
    print(f"子表头嫌疑：{len(sub)} 条 → 待定作用范围")
    print(f"题集候选料：{pool['count']} 条（截取前 {args.pool_limit}）")
    if merged:
        print()
        print('合并行样例：')
        for x in merged[:3]:
            print(f"  {x['locator']}  {x['text'][:60]!r}")

    if args.out_queue:
        p = Path(args.out_queue)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            'note': ('merged_rows_suspected 是启发式，合法多行菜谱也会命中。'
                     '队列是**待判断**，不是"已确认错误"。'
                     'p70 那类已观察到对应关系丢失的，decision 应保持 reject。'),
            'merged_rows': merged,
            'subheader_scope': sub,
        }, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"\n队列：{p}")

    if args.out_pool:
        p = Path(args.out_pool)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(pool, ensure_ascii=False, indent=2),
                     encoding='utf-8')
        print(f"候选池：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
