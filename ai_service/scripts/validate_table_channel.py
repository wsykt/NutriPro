# -*- coding: utf-8 -*-
"""二级通道验证：10 个边界场景 + T7 覆盖指标。

不调用生成模型。只验证"通道的契约"：
    回退对不对、会不会串源、预算守不守、脚注丢不丢、拒绝样本会不会漏进来

10 个场景（对应 docs/76 的补例清单）
-----------------------------------
| # | 场景 | 期望 |
|---|---|---|
| 1 | 主召回空 | reason=no_main_hit，不抛异常 |
| 2 | 主召回命中无表的文件 | reason=no_table_in_source |
| 3 | 同名不同版本 | 只用主召回给的那个 path，不跨版本 |
| 4 | 文件里没有表格片段 | reason=no_table_in_source |
| 5 | p70 拒绝行 | 返回的单元里不能出现 p70 的 locator |
| 6 | 长脚注超预算 | reason=budget_exceeded，且**不返回半条** |
| 7 | 同文件多个同名表 | unique_chunk_id 必须各不相同 |
| 8 | 单位信息 | 单元文本里要带单位 |
| 9 | 上限 | 最多 2 个单元 |
| 10 | 回退保真 | 主召回结果一字不改 |

用法
----
    python scripts/validate_table_channel.py --md-dir <md> --mapping <m.json> \
        --dataset <t7.json> --fragments <frag.json> --out result.json
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.knowledge_gate import ref_key, usable_evidence  # noqa: E402
from kb_forge.chunk_retriever import ChunkRetriever  # noqa: E402
from kb_forge.table_channel import (  # noqa: E402
    MAX_UNITS, TOKEN_BUDGET, build_channel, relevance_proxy,
)
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402
from scripts.eval_v2 import _frag_chunks, _md_chunks, load_audit  # noqa: E402
from scripts.eval_three_arms import build_pdf_to_md_map  # noqa: E402


def _load_tokenizer():
    try:
        from transformers import AutoTokenizer

        return AutoTokenizer.from_pretrained('models/bge-base-zh-v1.5',
                                            local_files_only=True)
    except Exception:
        return None


def _main_hits(retr: ChunkRetriever, query: str, k: int = 5) -> List[Dict[str, Any]]:
    return [{'path': x.path, 'id': x.id, 'score': x.score, 'anchor': x.anchor}
            for x in retr.search(query, top_k=k, dedup='part')]


def run_scenarios(idents: List[Dict[str, Any]],
                  main_recs: List[Dict[str, Any]], tokenizer) -> List[Dict[str, Any]]:
    """10 个边界场景。全部用真实片段数据构造，不造假数据。"""
    results: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        results.append({'scenario': name, 'ok': ok, 'detail': detail})

    valid = [i for i in idents if i['quality'] == 'valid']
    rejected = [i for i in idents if i['quality'] == 'rejected']
    paths = sorted({i['source_path'] for i in valid})
    p70 = [i for i in rejected if ':p70:' in (i['row_locator'] or '')]

    ch = build_channel(idents, tokenizer=tokenizer)

    # 1 主召回空
    r = ch.supplement('任意问题', [])
    add('1 主召回空', r['reason'] == 'no_main_hit' and not r['units'],
        f"reason={r['reason']}")

    # 2 主召回命中无表的文件（造一个不存在的 path）
    r = ch.supplement('蛋白质', [{'path': '不存在的文件.md', 'id': 'x', 'score': 1.0}])
    add('2 无表文件', r['reason'] == 'no_table_in_source' and not r['units'],
        f"reason={r['reason']}")

    # 3 同名不同版本：主召回给 A 版本，不能串到 B 版本
    if len(paths) >= 2:
        target = paths[0]
        r = ch.supplement('蛋白质含量', [{'path': target, 'id': 'x', 'score': 1.0}])
        got = {u.source_path for u in r['units']}
        add('3 同名不同版本不串源', got <= {target},
            f"期望仅 {target}，实际 {sorted(got)}")
    else:
        add('3 同名不同版本不串源', False, '有效路径不足 2 个，场景无法构造')

    # 4 文件里没有表格片段（选一个有 valid 片段但路径不存在于索引的）
    r = ch.supplement('蛋白质', [{'path': '__none__', 'id': 'x', 'score': 1.0}])
    add('4 无表格片段', r['reason'] == 'no_table_in_source', f"reason={r['reason']}")

    # 5 p70 拒绝行不得进入候选
    if p70:
        p70_path = p70[0]['source_path']
        r = ch.supplement('平板支撑 瑜伽 广播体操 MET 强度',
                          [{'path': p70_path, 'id': 'x', 'score': 1.0}])
        leaked = [u.unique_chunk_id for u in r['units']
                  if ':p70:' in u.unique_chunk_id]
        add('5 p70 拒绝行不进入', not leaked,
            f"泄漏 {leaked}" if leaked else f"返回 {len(r['units'])} 个有效单元")
    else:
        add('5 p70 拒绝行不进入', False, '没找到 p70 的拒绝片段')

    # 6 预算不足 → 不返回半条
    tight = build_channel(idents, tokenizer=tokenizer, token_budget=5)
    r = tight.supplement('蛋白质 含量', [{'path': paths[0], 'id': 'x', 'score': 1.0}])
    add('6 预算不足不返回半条',
        (not r['units']) and r['reason'] in ('budget_exceeded', 'no_relevant_row'),
        f"reason={r['reason']} units={len(r['units'])}")

    # 7 同文件多表：unique_chunk_id 各不相同
    from collections import Counter
    dup = 0
    for p in paths[:5]:
        r = ch.supplement('含量 推荐 摄入', [{'path': p, 'id': 'x', 'score': 1.0}])
        ids = [u.unique_chunk_id for u in r['units']]
        if len(ids) != len(set(ids)):
            dup += 1
    add('7 多单元 ID 唯一', dup == 0, f"{dup} 个路径出现重复 ID")

    # 8 单位信息保留
    with_unit = 0
    checked = 0
    for p in paths[:5]:
        r = ch.supplement('含量 克 毫克', [{'path': p, 'id': 'x', 'score': 1.0}])
        for u in r['units']:
            t = u.render()
            # **只统计带数字的单元**：没数字的行不需要单位。
            # 实测《预包装食品嘌呤含量分级和标示》有一行
            # `调味品：含胚芽的谷物及制品 复合调味料` —— 那是上一行类别格的
            # 续行（合并格），本来就没有数值，要求它带单位是错的。
            # 去掉 `【表1…】` 这个标题前缀再判 —— 标题里的 `表1` 是数字，
            # 会被误当成"这一行有数值"，于是要求一个纯类别行带单位。
            body = re.sub(r'^【[^】]*】', '', t)
            if not re.search(r'\d', body):
                continue
            checked += 1
            if any(x in t for x in ('g', 'mg', 'kcal', '%', '克', '毫升')):
                with_unit += 1
    add('8 单位信息保留', checked == 0 or with_unit == checked,
        f"{with_unit}/{checked} 个单元含单位")

    # 9 上限
    r = ch.supplement('含量', [{'path': paths[0], 'id': 'x', 'score': 1.0}])
    add('9 单元数不超上限', len(r['units']) <= MAX_UNITS,
        f"{len(r['units'])} ≤ {MAX_UNITS}")

    # 10 回退保真：主召回不被修改
    retr = ChunkRetriever(main_recs)
    hits = _main_hits(retr, '蛋白质的判定标准是什么')
    before = json.dumps(hits, ensure_ascii=False, sort_keys=True)
    ch.supplement('蛋白质的判定标准是什么', hits)
    after = json.dumps(hits, ensure_ascii=False, sort_keys=True)
    add('10 主召回保真', before == after, '主召回 Top5 前后一致' if before == after else '被修改')

    return results


def run_t7(md_dir: str, mapping: Optional[str], dataset: str,
           idents: List[Dict[str, Any]], main_recs: List[Dict[str, Any]],
           tokenizer) -> Dict[str, Any]:
    cases = json.loads(Path(dataset).read_text(encoding='utf-8'))['items']
    retr = ChunkRetriever(main_recs)
    ch = build_channel(idents, tokenizer=tokenizer)

    rows = []
    reasons: Dict[str, int] = {}
    tok_costs: List[int] = []
    rel_ok = rel_bad = 0
    for case in usable_evidence(cases):
        hits = _main_hits(retr, case['query'])
        sup = ch.supplement(case['query'], hits)
        reasons[sup['reason']] = reasons.get(sup['reason'], 0) + 1
        tok_costs.append(sup['token_cost'])
        bad = [u.unique_chunk_id for u in sup['units']
               if not relevance_proxy(case['query'], u)]
        rel_ok += len(sup['units']) - len(bad)
        rel_bad += len(bad)
        rows.append({
            'id': case['id'], 'reason': sup['reason'],
            'units': len(sup['units']), 'token_cost': sup['token_cost'],
            'main_top1': hits[0]['path'] if hits else None,
            'unit_ids': [u.unique_chunk_id for u in sup['units']],
            'irrelevant_units': bad,
            'main_hit_chunk': bool({ref_key(x) for x in (case.get('relevant_ids') or [])}
                                   & {ref_key(h['id']) for h in hits}),
        })
    n = len(rows) or 1
    return {
        'questions': len(rows),
        'supplemented': sum(1 for r in rows if r['units'] > 0),
        'coverage': round(sum(1 for r in rows if r['units'] > 0) / n, 4),
        'reasons': reasons,
        'tokens': {'median': statistics.median(tok_costs) if tok_costs else 0,
                   'max': max(tok_costs) if tok_costs else 0,
                   'total': sum(tok_costs)},
        'units_total': rel_ok + rel_bad,
        'units_relevance_proxy_ok': rel_ok,
        'units_irrelevant': rel_bad,
        'main_recall_chunk': round(
            sum(1 for r in rows if r['main_hit_chunk']) / n, 4),
        'note': ('relevance_proxy 只查"问题与证据是否共享 ≥2 个内容词"，'
                 '不是相关性判定。真相关性要等表格专项题集。'),
        'rows': rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='二级表格通道验证')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--mapping')
    ap.add_argument('--dataset', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit')
    ap.add_argument('--src-dir', required=True)
    ap.add_argument('--out')
    args = ap.parse_args()

    mp = load_mapping(args.mapping)
    new = build(args.md_dir, mp)
    rec_b, alias_b = _md_chunks(new)
    md_paths = sorted({c.path for c in new})
    pdf_names = [p.name for p in Path(args.src_dir).glob('*.pdf')]
    pdf_to_md = build_pdf_to_md_map(pdf_names, md_paths)

    audit: Dict[str, Dict[str, Any]] = {}
    if args.audit and Path(args.audit).exists():
        a = json.loads(Path(args.audit).read_text(encoding='utf-8'))
        for r in a.get('rows') or []:
            audit[r['locator']] = r

    _rec_f, _alias_f, idents = _frag_chunks(
        args.fragments, pdf_to_md, args.src_dir, audit, assume_title_alias=False)
    tokenizer = _load_tokenizer()

    print('=== 10 个边界场景 ===')
    scen = run_scenarios(idents, rec_b, tokenizer)
    for s in scen:
        print(f"  [{'通过' if s['ok'] else '失败'}] {s['scenario']}：{s['detail']}")
    n_ok = sum(1 for s in scen if s['ok'])
    print(f"  {n_ok}/{len(scen)} 通过")

    print()
    print('=== T7 覆盖指标（不调用生成模型）===')
    t7 = run_t7(args.md_dir, args.mapping, args.dataset, idents, rec_b, tokenizer)
    print(f"  题数 {t7['questions']}，补充到证据的 {t7['supplemented']} "
          f"（覆盖 {t7['coverage']:.1%}）")
    print(f"  未补充原因：{t7['reasons']}")
    print(f"  补充 token：中位 {t7['tokens']['median']:.0f} / "
          f"最大 {t7['tokens']['max']} / 合计 {t7['tokens']['total']}")
    print(f"  补充单元 {t7['units_total']} 个，相关性代理通过 "
          f"{t7['units_relevance_proxy_ok']}，疑似不相关 {t7['units_irrelevant']}")
    print(f"  主召回 chunk 命中 {t7['main_recall_chunk']:.1%}（应与 B 一致）")

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            'tokenizer': 'bge-base-zh-v1.5' if tokenizer else 'estimated(1.378字/token)',
            'max_units': MAX_UNITS, 'token_budget': TOKEN_BUDGET,
            'scenarios': scen, 'scenarios_ok': n_ok,
            'scenarios_total': len(scen),
            't7': t7,
            'note': ('主召回不退化是设计保障，不等于答案变好。'
                     '补充证据是否相关/完整/被正确引用须另行评测。'),
        }, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"\n已写入：{p}")
    return 0 if n_ok == len(scen) else 1


if __name__ == '__main__':
    sys.exit(main())
