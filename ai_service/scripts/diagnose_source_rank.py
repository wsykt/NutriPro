# -*- coding: utf-8 -*-
"""来源选择的**离线诊断**：只判「选中的来源里有没有 gold 文件」，不跑完整评测。

为什么单独做这一步
------------------
31 题上的完整评测要 40 秒、且混淆了两件事：
  ① 有没有选对**文件**（来源选择）
  ② 选对文件后有没有选对**那一行**（通道内部排序）

docs/84 的归因已经把①定为主瓶颈（未路由 54.8%，其中 10 题 gold 不在 Top5、
7 题 gold 在 rank3~5）。所以先单独把①的准确率提上去，再跑完整评测 ——
否则改动的效应会被②的噪声吃掉。

比较的策略
----------
| 策略 | 说明 |
|---|---|
| `first_table` | 现行：前 N 位里第一个有表的文件 |
| `main_only` | 纯主召回排名取前 N 个有表文件（等于放宽窗口，不重排） |
| `table_rerank` | 主召回分 + 表内匹配分融合后重排（α 控制权重） |
| `table_only` | 只看表内匹配分（检验"表格信号本身够不够用"） |

用法
----
    python scripts/diagnose_source_rank.py --eval-set ... --fragments ... \
        --audit ... --md-dir ... --mapping ... --src-dir ... --out diag.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.chunk_retriever import ChunkRetriever          # noqa: E402
from kb_forge.table_channel import build_channel             # noqa: E402
from scripts.build_kb_chunks import build, load_mapping      # noqa: E402
from scripts.eval_three_arms import (                        # noqa: E402
    build_pdf_to_md_map,
    map_candidates,
)
from scripts.eval_v2 import _frag_chunks, load_audit          # noqa: E402

# 诊断时往后看多少位。20 位已经覆盖 45 份语料里的绝大多数相关文件，
# 再往后基本是噪声，且"从第 30 位捞一张表"没有产品意义。
LOOK_DEPTH = 20


def _norm(vals: List[float]) -> List[float]:
    if not vals:
        return []
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        return [1.0 if v > 0 else 0.0 for v in vals]
    return [(v - lo) / (hi - lo) for v in vals]


def collect(eval_path: str, frag_path: str, audit_path: str, md_dir: str,
            mapping: Optional[str], src_dir: str, query_field: str
            ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    evalset = json.loads(Path(eval_path).read_text(encoding='utf-8'))
    items = evalset.get('items') or []

    chunks = build(md_dir, load_mapping(mapping) if mapping else None)
    recs = [{'id': c.id, 'path': c.path, 'anchor': c.anchor,
             'text': f'{c.anchor} {c.text}'} for c in chunks]
    retriever = ChunkRetriever(recs)

    md_paths = sorted({c.path for c in chunks})
    pdf_names = [p.name for p in Path(src_dir).glob('*.pdf')]
    map_detail = map_candidates(pdf_names, md_paths)
    pdf_to_md = build_pdf_to_md_map(pdf_names, md_paths, strict=False)
    audit = load_audit(audit_path)
    _, _, idents = _frag_chunks(frag_path, pdf_to_md, src_dir, audit,
                               assume_title_alias=False)
    channel = build_channel(idents)

    by_locator = {i['unique_chunk_id']: i for i in idents}
    rows: List[Dict[str, Any]] = []
    for it in items:
        gold = by_locator.get(it['gold_locator']) or {}
        gold_path = gold.get('source_path')
        query = it.get(query_field) or it['question']
        hits = retriever.search(query, top_k=LOOK_DEPTH)

        # 每个候选文件：主召回最高分 + 表内最高分
        main_best: Dict[str, float] = {}
        main_rank: Dict[str, int] = {}
        for rank, h in enumerate(hits, 1):
            p = h.path
            if p not in main_best:
                main_best[p] = h.score
                main_rank[p] = rank
            else:
                main_best[p] = max(main_best[p], h.score)

        table_best: Dict[str, float] = {}
        for p in main_best:
            r = channel._retriever(p)
            if r is None:
                continue
            top = r.search(query, top_k=1, dedup='part')
            if top:
                table_best[p] = top[0].score

        paths = [p for p in main_best]
        m_norm = _norm([main_best[p] for p in paths])
        t_norm = _norm([table_best.get(p, 0.0) for p in paths])
        rows.append({
            'id': it['id'], 'type': it['type'], 'query': query,
            'gold_path': gold_path,
            'gold_in_main': gold_path in main_best,
            'gold_main_rank': main_rank.get(gold_path),
            'gold_has_table': gold_path in table_best,
            'gold_table_score': table_best.get(gold_path),
            'gold_main_score': main_best.get(gold_path),
            'candidates': [
                {'path': p, 'rank': main_rank[p],
                 'main': round(main_best[p], 3),
                 'table': round(table_best.get(p, 0.0), 3),
                 'has_table': p in table_best,
                 'm_norm': round(m, 4), 't_norm': round(t, 4)}
                for p, m, t in zip(paths, m_norm, t_norm)],
        })
    return rows, {'pdf_md_map': {k: v['method'] for k, v in map_detail.items()}}


def pick(strategy: str, row: Dict[str, Any], alpha: float, n: int,
         window: int) -> List[str]:
    """按策略返回被选中的来源（有序，最多 n 个）。"""
    cands = row['candidates']
    if strategy == 'first_table':
        for c in cands[:window]:
            if c['has_table']:
                return [c['path']]
        return []
    if strategy == 'main_only':
        return [c['path'] for c in cands[:window] if c['has_table']][:n]
    if strategy == 'table_only':
        pool = [c for c in cands[:window] if c['has_table']]
        pool.sort(key=lambda c: -c['t_norm'])
        return [c['path'] for c in pool][:n]
    if strategy == 'table_rerank':
        pool = [c for c in cands[:window] if c['has_table']]
        pool.sort(key=lambda c: -(alpha * c['m_norm'] + (1 - alpha) * c['t_norm']))
        return [c['path'] for c in pool][:n]
    raise ValueError(strategy)


def evaluate(rows: List[Dict[str, Any]], strategy: str, alpha: float,
             n: int, window: int) -> Dict[str, Any]:
    hit = 0
    rank_sum = 0
    detail = []
    for r in rows:
        sel = pick(strategy, r, alpha, n, window)
        ok = bool(r['gold_path']) and r['gold_path'] in sel
        hit += ok
        if ok:
            rank_sum += sel.index(r['gold_path']) + 1
        detail.append({'id': r['id'], 'ok': ok, 'selected': sel[:3]})
    return {
        'strategy': strategy, 'alpha': alpha, 'n': n, 'window': window,
        'source_acc': round(hit / max(1, len(rows)), 4),
        'avg_pick_rank': round(rank_sum / hit, 2) if hit else None,
        'detail': detail,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='来源选择离线诊断')
    ap.add_argument('--eval-set', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--mapping')
    ap.add_argument('--src-dir', required=True)
    ap.add_argument('--query-field', default='question_no_doc')
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    rows, meta = collect(args.eval_set, args.fragments, args.audit,
                         args.md_dir, args.mapping, args.src_dir,
                         args.query_field)

    # gold 文件到底在第几位、有没有表 —— 先把天花板量出来
    in_top = sum(1 for r in rows if r['gold_in_main'])
    print(f'题数 {len(rows)}；gold 文件在 Top{LOOK_DEPTH} 内 {in_top} '
          f'({in_top / len(rows):.1%})')
    has_tbl = sum(1 for r in rows if r['gold_has_table'])
    print(f'gold 文件本身有表 {has_tbl} ({has_tbl / len(rows):.1%})')
    for k in (1, 2, 3, 5, 10):
        c = sum(1 for r in rows
                if r['gold_main_rank'] and r['gold_main_rank'] <= k)
        print(f'  gold 在 Top{k:<2d}：{c} ({c / len(rows):.1%})')

    results = []
    for window in (2, 5, 10, 20):
        results.append(evaluate(rows, 'first_table', 0, 1, window))
    for window in (5, 10, 20):
        results.append(evaluate(rows, 'main_only', 0, 2, window))
        for alpha in (0.0, 0.25, 0.5, 0.75, 1.0):
            results.append(evaluate(rows, 'table_rerank', alpha, 2, window))
        results.append(evaluate(rows, 'table_only', 0, 2, window))

    print()
    print(f"{'策略':<14}{'α':>6}{'N':>3}{'窗口':>5}{'来源命中':>10}")
    best = max(results, key=lambda x: x['source_acc'])
    for r in results:
        mark = ' ←' if r is best else ''
        print(f"{r['strategy']:<14}{r['alpha']:>6.2f}{r['n']:>3}"
              f"{r['window']:>5}{r['source_acc']:>9.1%}{mark}")

    out = {'look_depth': LOOK_DEPTH, 'n': len(rows),
           'gold_in_top': in_top, 'gold_has_table': has_tbl,
           'pdf_md_map': meta['pdf_md_map'],
           'runs': results, 'rows': rows}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                              encoding='utf-8')
    print(f'\n已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
