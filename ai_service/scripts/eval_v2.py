# -*- coding: utf-8 -*-
"""评测 v2：ID 分离 + 全量 Top5 分数 + 质量分层 + 机械生成差异表。

相对 v1 的三处修正（对应 docs/76 的复核意见）
-----------------------------------------------
1. **片段身份三层分离**（见 `kb_forge/evidence_ids.py`）
   存储用 `unique_chunk_id`（1211 条各自唯一），评分用 `eval_aliases`（显式声明）。
   不再用 `path#表标题` 冒充 id —— 那会把 1211 条压成 112 个评分键。

2. **C 臂按质量分层**
   `C-all`（全部 1211）/ `C-valid`（只取 valid）/ `C-va`（valid+ambiguous）。
   成人肥胖 p70 那种 `merged_rows_suspected` 行不得进入有效组。

3. **保存完整 Top5 + 分数 + 质量状态**
   差异表由 JSON 机械生成，不手写摘要 —— v1 的摘要就写错过
   （e30 在 JSON 里是 file True→True，文档写成了 False→True）。

评分口径
--------
- 主指标沿用旧 T7：strict（chunk 级 ref_key 相交）/ file（同文件）
- 片段默认 `eval_aliases` 为空 → **不参与旧指标评分**（不是"命中失败"，是"不适用"）
- `--assume-title-alias` 打开旧行为做对照，输出里明确标注 `alias_mode`

用法
----
    python scripts/eval_v2.py --md-dir <md> --mapping <m.json> --dataset <t7.json> \
        --fragments <frag.json> --audit <audit-v2.json> --src-dir <原件> --out result.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.knowledge_gate import ref_key, usable_evidence  # noqa: E402
from kb_forge.chunk_retriever import ChunkRetriever  # noqa: E402
from kb_forge.evidence_ids import (  # noqa: E402
    QUALITY_AMBIGUOUS, QUALITY_REJECTED, QUALITY_VALID,
    build_identity,
)
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402
from scripts.eval_three_arms import (  # noqa: E402
    build_pdf_to_md_map,
    fragments_as_chunks,
)

TOP_K = 5


def load_audit(path: str) -> Dict[str, Dict[str, Any]]:
    """读取审核结果，**缺失或格式错直接抛异常**。

    为什么不能返回空字典：`classify_quality({}, None)` 曾经把"没审"当成
    "审核通过"，于是传一个空 audit 就能让全部片段进入 valid 组 ——
    质量门禁被一条参数绕过。现在缺文件 = 报错，缺记录 = unknown。
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f'审核文件不存在：{path}')
    try:
        data = json.loads(p.read_text(encoding='utf-8'))
    except json.JSONDecodeError as exc:
        raise ValueError(f'审核文件不是合法 JSON：{path}（{exc}）') from exc
    rows = data.get('rows') if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'审核文件缺少 rows 列表或为空：{path}')
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        loc = r.get('locator')
        if not loc:
            raise ValueError(f'审核行缺少 locator：{path}')
        out[loc] = r
    return out


def _md_chunks(chunks) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """md chunk → (检索用记录, 评分别名表)。md chunk 的别名就是它自己的 ref_key。"""
    recs, alias = [], {}
    for c in chunks:
        recs.append({'id': c.id, 'path': c.path, 'anchor': c.anchor,
                     'text': f'{c.anchor} {c.text}'})
        alias[c.id] = [ref_key(c.id)]
    return recs, alias


def _frag_chunks(frag_path: str, pdf_to_md: Dict[str, str], src_dir: str,
                 audit: Dict[str, Dict[str, Any]],
                 *, assume_title_alias: bool) -> Tuple[List[Dict[str, Any]],
                                                       Dict[str, List[str]],
                                                       List[Dict[str, Any]]]:
    raw, _info = fragments_as_chunks(frag_path, pdf_to_md, src_dir)

    # **质量标记在片段 JSON 里，不在审核表里。**
    # 审核表（v2）只记来源/顺序/表头/脚注四项检查，没有 quality_flags。
    # 早先版本从审核表取标记 → 永远取到空 → 20 条 merged_rows_suspected
    # 全被当成 valid，分层就白做了。
    flags_by_loc: Dict[str, List[str]] = {}
    # 脚注也要带过来 —— `fragments_as_chunks` 只保留 id/path/anchor/text，
    # footnote_refs 在这一步丢了。不带的话 `EvidenceUnit.footnote_markers`
    # 永远是空，通道 render() 里「含脚注 X，须同时给出」那句永远不触发，
    # 评测里"脚注条件完整性"必然 0%。
    fn_by_loc: Dict[str, List[Dict[str, Any]]] = {}
    label_by_loc: Dict[str, str] = {}
    # 结构化证据（完整表头路径/值格/单位）也必须带过来 ——
    # 不带的话通道只能渲染紧凑检索串，group 类"分组名"永远进不了证据，
    # 判分必然 partial（docs/90 §5.2 就是这么来的）。
    ev_by_loc: Dict[str, Dict[str, Any]] = {}
    for f in json.loads(Path(frag_path).read_text(encoding='utf-8')).get('fragments') or []:
        if f.get('locator'):
            flags_by_loc[f['locator']] = f.get('quality_flags') or []
            fn_by_loc[f['locator']] = f.get('footnote_refs') or []
            label_by_loc[f['locator']] = f.get('label') or ''
            ev_by_loc[f['locator']] = f.get('evidence_fields') or {}

    recs, alias, identities = [], {}, []
    for r in raw:
        loc = r.get('locator') or r['id']
        a = audit.get(loc)
        audit_ok = None if a is None else bool(a.get('ok'))
        ident = build_identity(
            {'locator': loc, 'row': None, 'text': r['text'],
             'quality_flags': flags_by_loc.get(loc) or [],
             'footnote_refs': fn_by_loc.get(loc) or [],
             'label': label_by_loc.get(loc) or '',
             'evidence_fields': ev_by_loc.get(loc) or {}},
            source_path=r['path'], table_id=r['anchor'], audit_ok=audit_ok)
        if assume_title_alias:
            ident.eval_aliases = [ref_key(f"{r['path']}#{r['anchor']}")]
        identities.append(ident.to_dict())
        recs.append({'id': ident.unique_chunk_id, 'path': r['path'],
                     'anchor': r['anchor'], 'text': r['text']})
        alias[ident.unique_chunk_id] = ident.eval_aliases
    return recs, alias, identities


def evaluate(recs: List[Dict[str, Any]], alias: Dict[str, List[str]],
             cases: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
    r = ChunkRetriever(recs)
    by_id = {c['id']: c for c in recs}
    rows = []
    hit_chunk = hit_file = 0
    for case in usable_evidence(cases):
        res = r.search(case['query'], top_k=TOP_K, dedup='part')
        top = []
        keys: set = set()
        for rank, x in enumerate(res, 1):
            a = alias.get(x.id) or []
            keys |= set(a)
            by_id.get(x.id, {})
            top.append({'rank': rank, 'id': x.id, 'score': x.score,
                        'path': x.path, 'anchor': x.anchor,
                        'eval_aliases': a,
                        'alias_count': len(a)})
        rel = {ref_key(x) for x in (case.get('relevant_ids') or [])}
        rel_files = {x.partition('#')[0] for x in (case.get('relevant_ids') or [])}
        got_files = {x.path for x in res}
        ok_c = bool(rel & keys)
        ok_f = bool(rel_files & got_files)
        hit_chunk += ok_c
        hit_file += ok_f
        rows.append({'id': case['id'], 'chunk': ok_c, 'file': ok_f, 'top5': top})
    n = len(usable_evidence(cases)) or 1
    return {'arm': label, 'questions': n,
            'hit5_chunk': round(hit_chunk / n, 4),
            'hit5_file': round(hit_file / n, 4),
            'hit5_chunk_n': hit_chunk, 'hit5_file_n': hit_file,
            'rows': rows}


def diff_table(a: Dict[str, Any], b: Dict[str, Any]) -> List[Dict[str, Any]]:
    """**机械生成**两臂逐题差异。不手写摘要。"""
    ra = {r['id']: r for r in a['rows']}
    rb = {r['id']: r for r in b['rows']}
    out = []
    for qid in ra:
        x, y = ra[qid], rb.get(qid)
        if y is None:
            continue
        if (x['chunk'], x['file']) == (y['chunk'], y['file']):
            continue
        # 键名固定成 a_* / b_*，臂名单独存 —— 臂名里带空格和中文，
        # 拼进键名再反解会出错（第一版就在打印时 KeyError 了）。
        out.append({
            'id': qid, 'a_arm': a['arm'], 'b_arm': b['arm'],
            'a_chunk': x['chunk'], 'b_chunk': y['chunk'],
            'a_file': x['file'], 'b_file': y['file'],
            'b_top1': (y['top5'][0]['id'] if y['top5'] else None),
            'b_top1_score': (y['top5'][0]['score'] if y['top5'] else None),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='评测 v2（ID 分离 / Top5 / 质量分层）')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--mapping')
    ap.add_argument('--dataset', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit')
    ap.add_argument('--src-dir', required=True)
    ap.add_argument('--assume-title-alias', action='store_true',
                    help='把 path#表标题 当评分别名（旧行为对照实验）')
    ap.add_argument('--out')
    args = ap.parse_args()

    cases = json.loads(Path(args.dataset).read_text(encoding='utf-8'))['items']
    mp = load_mapping(args.mapping)

    audit: Dict[str, Dict[str, Any]] = {}
    if args.audit and Path(args.audit).exists():
        a = json.loads(Path(args.audit).read_text(encoding='utf-8'))
        for r in a.get('rows') or []:
            audit[r['locator']] = r

    old = build(args.md_dir, mp, max_chunk_chars=600,
                cap_kinds={'page'}, strict=False)
    new = build(args.md_dir, mp)
    rec_a, alias_a = _md_chunks(old)
    rec_b, alias_b = _md_chunks(new)

    md_paths = sorted({c.path for c in new})
    pdf_names = [p.name for p in Path(args.src_dir).glob('*.pdf')]
    pdf_to_md = build_pdf_to_md_map(pdf_names, md_paths)

    rec_f, alias_f, idents = _frag_chunks(
        args.fragments, pdf_to_md, args.src_dir, audit,
        assume_title_alias=args.assume_title_alias)

    by_q = {QUALITY_VALID: [], QUALITY_AMBIGUOUS: [], QUALITY_REJECTED: []}
    for i in idents:
        by_q[i['quality']].append(i['unique_chunk_id'])

    def subset(ids: List[str]):
        keep = set(ids)
        recs = [r for r in rec_f if r['id'] in keep]
        alias = {k: v for k, v in alias_f.items() if k in keep}
        return recs, alias

    valid = by_q[QUALITY_VALID]
    va = valid + by_q[QUALITY_AMBIGUOUS]

    arms = []
    arms.append(evaluate(rec_a, alias_a, cases, 'A 旧文本'))
    arms.append(evaluate(rec_b, alias_b, cases, 'B 新文本'))
    arms.append(evaluate(rec_b + rec_f, {**alias_b, **alias_f}, cases, 'C-all'))
    rv, av = subset(valid)
    arms.append(evaluate(rec_b + rv, {**alias_b, **av}, cases, 'C-valid'))
    rva, ava = subset(va)
    arms.append(evaluate(rec_b + rva, {**alias_b, **ava}, cases, 'C-va'))

    diffs = {
        'B→C-all': diff_table(arms[1], arms[2]),
        'B→C-valid': diff_table(arms[1], arms[3]),
        'B→C-va': diff_table(arms[1], arms[4]),
    }

    print(f"片段质量分层：valid {len(valid)} / ambiguous {len(by_q[QUALITY_AMBIGUOUS])} "
          f"/ rejected {len(by_q[QUALITY_REJECTED])}")
    print(f"评分别名模式：{'path#表标题（旧行为对照）' if args.assume_title_alias else '显式别名（片段默认不参与旧指标）'}")
    print()
    for a in arms:
        print(f"{a['arm']:10s} chunk {a['hit5_chunk']:.1%} ({a['hit5_chunk_n']}/{a['questions']})   "
              f"file {a['hit5_file']:.1%} ({a['hit5_file_n']}/{a['questions']})")
    print()
    for k, d in diffs.items():
        print(f"{k}：{len(d)} 题变化")
        for x in d:
            print(f"  {x['id']}: chunk {x['a_chunk']}→{x['b_chunk']}  "
                  f"file {x['a_file']}→{x['b_file']}")

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            'alias_mode': 'title_alias' if args.assume_title_alias else 'explicit',
            'note': ('片段默认 eval_aliases 为空 → 不参与旧指标评分（不是命中失败，是不适用）。'
                     '旧 T7 指标只衡量"能否定位到原文片段"，不衡量"证据是否回答了问题"。'),
            'quality_layers': {k: len(v) for k, v in by_q.items()},
            'index_sizes': {'A': len(rec_a), 'B': len(rec_b),
                            'C-all': len(rec_b) + len(rec_f),
                            'C-valid': len(rec_b) + len(rv),
                            'C-va': len(rec_b) + len(rva)},
            'arms': [{k: v for k, v in a.items() if k != 'rows'} for a in arms],
            'diffs': diffs,
            'full_top5': {a['arm']: a['rows'] for a in arms},
            'fragment_identities': idents,
        }, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"\n已写入：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
