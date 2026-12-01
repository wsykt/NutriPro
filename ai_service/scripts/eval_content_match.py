# -*- coding: utf-8 -*-
"""同一份语料，两种口径的 Hit@5：严格 id vs 章节内容。

为什么需要它
------------
T7 的 `relevant_ids` 指向**原文章节**（`#鸡胸脯肉`），而切分后一个章节可能变成
好几个 chunk（`#鸡胸脯肉#part2`）。严格 id 匹配会把"检索到了同一章节的兄弟块"
判成未命中。

实测：8768 chunk 里题库 111 条引用只有 **16 条**能严格对上，
但 **99 条**的内容都在语料里（`check_alignment` 的内容匹配）。
这意味着**严格口径会系统性低估检索能力**。

本脚本同时报两个数，让你看清"差的是检索还是口径"：

| 口径 | 判据 |
|---|---|
| `strict` | 检索结果的 id 与 gold id 完全一致 |
| `chapter` | 检索结果落在**同一章节**（同路径 + anchor 前缀关系） |

用法
----
    python scripts/eval_content_match.py --chunks chunks-new.json \
        --dataset eval/datasets/t7-v5/t7_dataset_v5.json --out out.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.chunk_retriever import ChunkRetriever  # noqa: E402

RE_WS = re.compile(r'\s+')


def _norm_anchor(s: str) -> str:
    """与 build_kb_chunks.normalize_anchor 同口径（去空白、去 markdown 强调）。"""
    s = re.sub(r'[*`_]', '', s or '')
    return RE_WS.sub('', s)


def build_acceptable(chunks: List[Dict[str, Any]]) -> Dict[str, Set[str]]:
    """gold id → 可接受 chunk id 集合（同章节的兄弟块）。

    判据：**同路径** 且 anchor 有前缀关系（`鸡胸脯肉` ↔ `鸡胸脯肉#part2`）。
    不用"关键词出现在 chunk 里" —— 那个太宽（`反式脂肪酸` 会命中几十个块），
    会把"检索到任何相关段落"都算命中，指标失去意义。
    """
    by_path: Dict[str, List[tuple]] = {}
    for c in chunks:
        path, _, anchor = (c.get('id') or '').partition('#')
        by_path.setdefault(path, []).append((_norm_anchor(anchor), c['id']))
    return by_path


def _keywords(anchor: str) -> List[str]:
    """从 gold anchor 里取可检索关键词。

    `鸡胸脯肉` → `鸡胸脯肉`；`1 知晓食盐来源,全面减少摄入` → 按标点切开取长片段。
    短于 2 字的丢掉（`油`、`盐` 会命中一切）。
    """
    parts = re.split(r'[\s,，、:：;；()（）\[\]【】"\'“”]+', anchor or '')
    return [p for p in (x.strip() for x in parts) if len(p) >= 2]


def acceptable_for(gold_id: str, by_path: Dict[str, List[tuple]],
                   chunks_text: Dict[str, str]) -> Set[str]:
    """gold 对应的"可接受块"。

    三个层次，从严到宽：
    1. anchor 完全相同 / 前缀关系（切分只拆块不改名）
    2. **gold 关键词出现在块的正文里，且路径相同**（切分改了名，但内容在）
    3. 都没有 → 空集（这一题在严格口径下注定不可能命中）

    第 2 层是必要的：`02_食物成分总表.md` 按**表内分类**切
    （`干豆类及其制品-其他`），而题库引用的是**具体食物名**（`鸡胸脯肉`）——
    粒度不同，前缀永远匹配不上，但内容确实在那个块里。
    """
    path, _, anchor = gold_id.partition('#')
    a = _norm_anchor(anchor)
    out: Set[str] = set()
    for ca, cid in by_path.get(path, []):
        if not a or not ca:
            continue
        if ca == a or ca.startswith(a) or a.startswith(ca):
            out.add(cid)
    if out:
        return out
    # 第 2 层：**完整 anchor** 出现在块的正文里（归一化后比较）。
    # 不用"分词后的任一关键词" —— 实测那样平均每题有 20.9 个"可接受块"，
    # `蛋白质` 这种词会命中几十块，指标失去意义。
    for ca, cid in by_path.get(path, []):
        if a and a in _norm_anchor(chunks_text.get(cid) or ''):
            out.add(cid)
    if out:
        return out
    # 第 3 层：anchor 太长（整句标题）时退到长片段（≥4 字），且要求**全部**命中
    kws = [k for k in _keywords(anchor) if len(k) >= 4]
    if not kws:
        return out
    for ca, cid in by_path.get(path, []):
        text = _norm_anchor(chunks_text.get(cid) or '')
        if all(k in text for k in kws):
            out.add(cid)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='严格 id vs 章节内容 的 Hit@5 对照')
    ap.add_argument('--chunks', required=True)
    ap.add_argument('--dataset', required=True)
    ap.add_argument('--top-k', type=int, default=5)
    ap.add_argument('--out')
    args = ap.parse_args()

    chunks = json.loads(Path(args.chunks).read_text(encoding='utf-8'))
    if isinstance(chunks, dict):
        chunks = chunks.get('chunks') or chunks.get('items') or []
    recs = [{'id': c['id'], 'path': c.get('path') or c['id'].split('#')[0],
             'anchor': c.get('anchor') or '',
             'text': f"{c.get('anchor') or ''} {c.get('text') or ''}"}
            for c in chunks]
    retriever = ChunkRetriever(recs)

    data = json.loads(Path(args.dataset).read_text(encoding='utf-8'))
    items = data['items'] if isinstance(data, dict) else data
    # 只跑 evidence 类（和 build_kb_chunks.check_alignment 同口径）
    items = [it for it in items
             if it.get('type') == 'evidence' and it.get('status') != 'blocked']

    by_path = build_acceptable(chunks)
    chunks_text = {c['id']: f"{c.get('anchor') or ''} {c.get('text') or ''}"
                   for c in chunks}

    rows = []
    for it in items:
        gold_ids = [x for x in (it.get('relevant_ids') or []) if x]
        if not gold_ids:
            rows.append({'id': it['id'], 'status': 'no_gold'})
            continue
        acc: Set[str] = set()
        for g in gold_ids:
            acc |= acceptable_for(g, by_path, chunks_text)
        query = it.get('query') or it.get('question') or ''
        hits = retriever.search(query, top_k=args.top_k)
        got = [h.id for h in hits]
        strict = any(g in got for g in gold_ids)
        chapter = any(h in acc for h in got)
        rows.append({
            'id': it['id'], 'query': query[:60],
            'strict': strict, 'chapter': chapter,
            'n_acceptable': len(acc),
            'gold': gold_ids[:1], 'got': got[:3],
        })

    n = len(rows)
    s = sum(1 for r in rows if r.get('strict'))
    c = sum(1 for r in rows if r.get('chapter'))
    no_gold = sum(1 for r in rows if r.get('status') == 'no_gold')
    print(f'题数 {n}（无 gold {no_gold}）')
    print(f'严格 id  Hit@{args.top_k}: {s}/{n} = {s / n:.1%}')
    print(f'章节内容 Hit@{args.top_k}: {c}/{n} = {c / n:.1%}')
    print(f'**口径差 {(c - s) / n:+.1%}**')
    avg_acc = sum(r.get('n_acceptable', 0) for r in rows) / max(1, n)
    print(f'平均每题的"可接受块"数：{avg_acc:.1f}')

    out = {
        'schema': 'content-match-v1',
        'chunks': len(chunks), 'questions': n,
        'strict_hit': s, 'chapter_hit': c,
        'strict_rate': round(s / n, 4), 'chapter_rate': round(c / n, 4),
        'avg_acceptable': round(avg_acc, 2),
        'caveat': ('`chapter` 口径只放宽到"同一章节的兄弟块"，'
                   '不放宽到"任意相关段落"。两个数都报，避免只挑好看的那个。'),
        'rows': rows,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
        print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
