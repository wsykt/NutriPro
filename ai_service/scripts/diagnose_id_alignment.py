# -*- coding: utf-8 -*-
"""T7 题库的 gold id 与 Chroma 集合里的 id 能不能对上。

为什么先做这一步
----------------
docs/97 发现：用生产向量检索跑 T7，`目标键覆盖只有 26/108`。
82 题的 gold key 不在集合里 —— 那"18/108 命中"就不是检索能力，
而是"分母里有 82 题注定不可能命中"。

**在讨论"要不要换检索/要不要上线"之前，先得知道 id 能不能对齐。**
对不上，任何检索对比都不成立。

分类（从可修到不可修）
--------------------
| 类别 | 含义 | 可修性 |
|---|---|---|
| `exact` | 完全一致 | — |
| `anchor_ws` | 文件在，anchor 只差空白/标点 | **可自动修** |
| `anchor_diff` | 文件在，anchor 文本不同 | 要人看是不是同一段 |
| `file_missing` | 文件本身不在集合里 | 要重新灌库 |
| `empty` | 题目没绑 gold | 题集问题 |

用法
----
    python scripts/diagnose_id_alignment.py --collection kb_v5 \
        --dataset eval/datasets/t7-v5/t7_dataset_v5.json --out out.json
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import resolve_chroma_db_path  # noqa: E402

CHROMA = Path(resolve_chroma_db_path()) / 'chroma.sqlite3'

RE_WS = re.compile(r'\s+')
# 中文标点归一：全角/半角、括号、顿号
PUNCT_MAP = str.maketrans({
    '（': '(', '）': ')', '，': ',', '、': ',', '：': ':',
    '；': ';', '～': '~', '－': '-', '—': '-', '《': '"', '》': '"',
})


def _norm_key(s: str) -> str:
    """只用于**比较**，不用于存储：去空白 + 标点归一。"""
    return RE_WS.sub('', (s or '').translate(PUNCT_MAP))


def load_collection_ids(collection: str) -> Set[str]:
    con = sqlite3.connect(f'file:{CHROMA}?mode=ro', uri=True)
    try:
        cur = con.cursor()
        rows = cur.execute(
            '''select e.embedding_id from embeddings e
               join segments s on s.id = e.segment_id
               join collections c on c.id = s.collection
               where c.name = ?''', (collection,)).fetchall()
        return {r[0] for r in rows}
    finally:
        con.close()


def load_gold(dataset: str) -> Dict[str, List[str]]:
    """题 id → gold id 列表（relevant + acceptable 合并）。"""
    data = json.loads(Path(dataset).read_text(encoding='utf-8'))
    items = data['items'] if isinstance(data, dict) else data
    out = {}
    for it in items:
        ids = []
        for k in ('relevant_ids', 'acceptable_ids'):
            ids += [x for x in (it.get(k) or []) if x]
        out[it['id']] = ids
    return out


def classify(gold_ids: List[str], kb_ids: Set[str]) -> Dict[str, Any]:
    if not gold_ids:
        return {'status': 'empty', 'detail': '题目没绑 gold'}

    # 文件级索引：文件 → 该文件下所有 id
    by_file: Dict[str, List[str]] = defaultdict(list)
    for i in kb_ids:
        by_file[i.split('#', 1)[0]].append(i)

    statuses = []
    for g in gold_ids:
        if g in kb_ids:
            statuses.append('exact')
            continue
        f = g.split('#', 1)[0]
        cands = by_file.get(f)
        if not cands:
            statuses.append('file_missing')
            continue
        # 文件在：比 anchor
        g_anchor = g.split('#', 1)[1] if '#' in g else ''
        anchors = [c.split('#', 1)[1] if '#' in c else '' for c in cands]
        if any(_norm_key(a) == _norm_key(g_anchor) for a in anchors):
            statuses.append('anchor_ws')
        else:
            statuses.append('anchor_diff')

    # 一条题只要有一个 gold 命中就算 exact
    if 'exact' in statuses:
        return {'status': 'exact', 'detail': ''}
    # 否则取"最好的"那一档
    for s in ('anchor_ws', 'anchor_diff', 'file_missing'):
        if s in statuses:
            return {'status': s,
                    'detail': f'{sum(1 for x in statuses if x == s)}/{len(statuses)} 条 gold 落此档'}
    return {'status': statuses[0], 'detail': ''}


def main() -> int:
    ap = argparse.ArgumentParser(description='T7 gold id 与集合 id 对齐诊断')
    ap.add_argument('--collection', default='kb_v5')
    ap.add_argument('--dataset',
                    default='eval/datasets/t7-v5/t7_dataset_v5.json')
    ap.add_argument('--out')
    args = ap.parse_args()

    kb_ids = load_collection_ids(args.collection)
    gold = load_gold(args.dataset)
    if not kb_ids:
        print(f'集合 {args.collection} 没有 id（是不是名字写错/集合为空）',
              file=sys.stderr)
        return 2

    rows = []
    for qid, gids in gold.items():
        c = classify(gids, kb_ids)
        rows.append({'id': qid, 'gold': gids, **c})

    by_status = Counter(r['status'] for r in rows)
    n = len(rows)
    print(f'集合 {args.collection}：{len(kb_ids)} 个 id')
    print(f'题库 {n} 题；对齐情况：{dict(by_status)}')
    usable = by_status.get('exact', 0) + by_status.get('anchor_ws', 0)
    print(f'可直接使用（exact + anchor_ws，只差空白/标点）：{usable}/{n} '
          f'= {usable / n:.1%}')
    print(f'文件不在集合里：{by_status.get("file_missing", 0)} 题')
    print(f'anchor 文本不同：{by_status.get("anchor_diff", 0)} 题')
    print()

    for st in ('file_missing', 'anchor_diff'):
        bad = [r for r in rows if r['status'] == st]
        if not bad:
            continue
        print(f'-- {st}（前 5 例）')
        for r in bad[:5]:
            print(f"   {r['id']}: {r['gold'][0][:88]}")
        print()

    out = {
        'schema': 'id-alignment-v1',
        'collection': args.collection,
        'kb_ids': len(kb_ids),
        'questions': n,
        'by_status': dict(by_status),
        'usable': usable,
        'usable_rate': round(usable / n, 4),
        'note': ('`anchor_ws` 只差空白/标点，可自动归一后匹配；'
                 '`anchor_diff` 要人看是不是同一段；'
                 '`file_missing` 要重新灌库。'
                 '**本脚本只诊断，不改任何集合。**'),
        'rows': rows,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
        print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
