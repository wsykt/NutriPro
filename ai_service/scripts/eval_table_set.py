# -*- coding: utf-8 -*-
"""表格专项评测：量「证据相关性」和「条件完整性」，不碰旧 T7 指标。

为什么不复用 T7 指标
--------------------
T7 的 chunk 命中要求 `ref_key(检索到的 id) ∈ relevant_ids`，
而 relevant_ids 是 md 章节标题、片段锚点是 PDF 表标题 —— 两套命名体系。
用它评表格方案，量到的是命名差异（112 个去重锚点只有 1 个能对上），
不是表格质量。所以这里 gold 直接绑 `locator`（`sha:页:区域:行`）。

四个指标
--------
| 指标 | 含义 | 谁负责 |
|---|---|---|
| `file_recall` | 主召回 Top5 里有没有 gold 所在文件 | 主召回（B 臂） |
| `evidence_hit` | 补充单元里有没有 gold 那一行 | 二级通道 |
| `complete_rate` | 命中单元是否**同时**带齐必要条件（单位/脚注/表头/界限） | 片段层 |
| `partial_rate` | 命中了行，但缺必要条件 | 片段层 |

`complete` 才是能拿去答题的证据；`partial` 只能当线索。
把两者合并成一个"命中率"会掩盖真正的问题 —— 这正是上一轮 C 臂的教训。

必要条件怎么判
--------------
只看**检索到的那个单元渲染出来的文本**，不看 gold 片段本身。
换句话说：判的是"给到模型的东西里有没有这些信息"，不是"原文里有没有"。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.chunk_retriever import ChunkRetriever          # noqa: E402
from kb_forge.table_channel import build_channel             # noqa: E402
from scripts.build_kb_chunks import build, load_mapping      # noqa: E402
from scripts.eval_three_arms import (  # noqa: E402
    build_pdf_to_md_map,
    map_candidates,
)
from scripts.eval_v2 import _frag_chunks, load_audit          # noqa: E402

TOP_K = 5


def _norm(s: str) -> str:
    return re.sub(r'\s+', ' ', s or '').strip()


# 单位 token：可选分母（`mg/100g`）。
# **必须带左边界**，否则要求 `g` 时会在 `mg` 里匹配到 g —— 复核复现过：
# 证据写「质量25（mg）」，要求 `g` 也判通过，完整率被高估。
RE_UNIT_TOKEN = re.compile(
    r'(?<![A-Za-z])'
    r'(?:kcal|kJ|kj|mg|kg|mL|ml|cm|g|%|克|毫克|毫升|千卡|千焦)'
    r'(?:\s*/\s*(?:\d+\s*)?[A-Za-z%克毫克毫升千卡千焦]+)?')


def _unit_tokens(text: str) -> List[str]:
    """从文本里抽出所有单位 token（含分母形式）。"""
    out = []
    for m in RE_UNIT_TOKEN.finditer(text or ''):
        t = re.sub(r'\s+', '', m.group(0))
        out.append(t)
    return out


def _unit_ok(required: str, text: str) -> bool:
    """要求单位是否**作为完整单位**出现。

    不做换算：`kJ` 和 `kcal` 是不同量纲，除非数值一起换算，
    否则"单位对了"是假的。宁可判失败让人复核。
    """
    req = re.sub(r'\s+', '', required or '')
    if not req:
        return True
    return req in _unit_tokens(text)


def _main_hits(retriever: ChunkRetriever, query: str) -> List[Dict[str, Any]]:
    return [{'id': h.id, 'path': h.path, 'anchor': h.anchor,
             'text': h.text, 'score': h.score}
            for h in retriever.search(query, top_k=TOP_K)]


def split_items(items: List[Dict[str, Any]], split: str) -> List[Dict[str, Any]]:
    """按**表身份**切分 dev/test，保证同一张表只落在一折。

    按题 ID 哈希会让同一张表的 unit/footnote/group 题分到不同折 ——
    实测 31 题里 5 张表同时出现在 dev 和 test，
    于是"test 表现"里混着已经在 dev 上看过的表，不能证明对新表的泛化。
    """
    def is_dev(it: Dict[str, Any]) -> bool:
        key = it.get('table_key') or it['id']
        h = int(hashlib.sha256(key.encode()).hexdigest(), 16)
        return h % 2 == 0

    return [it for it in items if is_dev(it) == (split == 'dev')]


def _unit_paths(units) -> set:
    """证据涉及的全部来源文件（含被合并进来的同名表）。"""
    out = {u.source_path for u in units}
    for u in units:
        for a in (getattr(u, 'also_in', None) or []):
            if a.get('path'):
                out.add(a['path'])
    return out


def _all_ids(u) -> List[str]:
    """单元的全部身份：主 locator + 被合并进来的同名表 locator。"""
    out = [u.unique_chunk_id]
    out += [a.get('unique_chunk_id') for a in (getattr(u, 'also_in', None) or [])
            if a.get('unique_chunk_id')]
    return out


def _table_key_from_uid(uid: str) -> str:
    """`sha12:p8:p8_grid_0:r3` → `sha12:p8:p8_grid_0`。

    **不能只比 region**：两份不同 PDF 各自都有 `p1_grid_0`，
    只比区域号会把它们认成同一张表（复核 P2-5）。
    """
    parts = (uid or '').split(':')
    return ':'.join(parts[:3]) if len(parts) >= 3 else ''


def _check_required(required: Dict[str, Any], unit_text: str,
                    unit_markers: List[str]) -> Dict[str, Any]:
    """逐个必要条件核对。返回 {key: ok} 与缺失明细。"""
    checks: Dict[str, bool] = {}
    missing: List[str] = []
    t = _norm(unit_text)

    if 'unit' in required:
        u = required['unit']
        ok = _unit_ok(u, t)
        checks['unit'] = ok
        if not ok:
            missing.append(f'unit:{u}')

    if 'range_text' in required:
        r = _norm(required['range_text'])
        ok = r in t
        checks['range_text'] = ok
        if not ok:
            missing.append(f'range:{r}')

    if 'header_path' in required:
        ok = True
        for h in required['header_path']:
            if _norm(h) not in t:
                ok = False
                missing.append(f'header:{h}')
        checks['header_path'] = ok

    if 'footnote_markers' in required:
        need = set(required['footnote_markers'])
        have = set(unit_markers)
        ok = need <= have
        checks['footnote'] = ok
        if not ok:
            missing.append('footnote:' + ','.join(sorted(need - have)))

    # **脚注正文必须真的在证据里**。
    # 只查 marker 等于"字母在场就算条件给了" —— 复核复现过：
    # 源脚注 `a:仅适用于成年人`，注入文本没有这句话，评分仍判完整。
    if 'footnote_texts' in required:
        ok = bool(required['footnote_texts'])
        if not ok:
            missing.append('footnote_text:(gold缺正文)')
        for item in required['footnote_texts']:
            marker = item.get('marker') or ''
            need = _norm(item.get('text') or '')
            if not need:
                ok = False
                missing.append(f'footnote_text:{marker}(gold缺正文)')
                continue
            # 定位前缀不能证明条件完整：人群和否定词可能在后半段。
            # 这里只忽略版式空白；原文内容须全部保留，不做语义补全。
            probe = re.sub(r'\s+', '', need)
            if probe not in re.sub(r'\s+', '', t):
                ok = False
                missing.append(f'footnote_text:{marker}')
        checks['footnote_text'] = ok

    return {'checks': checks, 'missing': missing,
            'ok': all(checks.values()) if checks else True}


def load_tokenizer():
    """真实分词器（BGE）。取不到就返回 None，并在结果里标注是估算。

    复核 §8：`tokenizer=None` 时预算按 1.378 字/token 估，
    那是**字符比例**不是 token 数 —— 带完整脚注正文后渲染变长，
    估算误差会直接影响"预算是否够"的判断。
    """
    try:
        from transformers import AutoTokenizer

        return AutoTokenizer.from_pretrained('models/bge-base-zh-v1.5',
                                            local_files_only=True)
    except Exception:
        return None


def run(eval_path: str, frag_path: str, audit_path: str, md_dir: str,
        mapping: Optional[str], dataset: str, src_dir: str,
        focus_single_table: bool = False,
        query_field: str = 'question',
        split: str = 'all',
        anchor_boost: float = 0.0,
        max_source_rank: int = 2,
        strict_after_rank: int = 2,
        use_tokenizer: bool = True,
        strict_map: bool = False,
        max_sources: int = 1,
        token_budget: Optional[int] = None,
        label_boost: float = 0.0) -> Dict[str, Any]:
    evalset = json.loads(Path(eval_path).read_text(encoding='utf-8'))
    items = evalset.get('items') or []

    # dev/test 切分：按 id 哈希，**确定性**且与题目顺序无关。
    # 存在的意义：调参只能看 dev，test 只用来报数。
    # 31 题的时候不分，任何改动都只是"总数变了"，分不出是信号还是噪声。
    if split in ('dev', 'test'):
        items = split_items(items, split)

    # 主召回：新文本（B 臂），和 T7 评测用的是同一份切分
    chunks = build(md_dir, load_mapping(mapping) if mapping else None)
    main_recs = [{'id': c.id, 'path': c.path, 'anchor': c.anchor,
                  'text': f'{c.anchor} {c.text}'} for c in chunks]
    retriever = ChunkRetriever(main_recs)

    # 片段 → 主召回用的 chunk（只为拿到 path 映射，不参与评分）
    md_paths = sorted({c.path for c in chunks})
    pdf_names = [p.name for p in Path(src_dir).glob('*.pdf')]
    # PDF→MD 映射是**模糊匹配**，必须把猜测过程留下来供审核。
    map_detail = map_candidates(pdf_names, md_paths)
    pdf_to_md = build_pdf_to_md_map(pdf_names, md_paths, strict=strict_map)
    # **必须真的读审核文件**。原实现传空字典 → 全部片段 unknown→valid，
    # 传一个不存在的路径也能跑完并给出"完整率"。
    audit = load_audit(audit_path)
    _, _, idents = _frag_chunks(frag_path, pdf_to_md, src_dir, audit,
                                assume_title_alias=False)
    tok = load_tokenizer() if use_tokenizer else None
    channel = build_channel(idents, tokenizer=tok,
                            focus_single_table=focus_single_table,
                            anchor_boost=anchor_boost,
                            max_source_rank=max_source_rank,
                            strict_after_rank=strict_after_rank,
                            max_sources=max_sources,
                            label_boost=label_boost,
                            token_budget=(token_budget
                                          if token_budget is not None else 300))

    # gold locator → 补充单元用的 (path, table_id)
    by_locator = {i['unique_chunk_id']: i for i in idents}

    rows: List[Dict[str, Any]] = []
    for it in items:
        gold_loc = it['gold_locator']
        gold_ident = by_locator.get(gold_loc)
        gold_path = (gold_ident or {}).get('source_path')

        query = it.get(query_field) or it['question']
        hits = _main_hits(retriever, query)
        hit_paths = [h['path'] for h in hits]
        file_hit = bool(gold_path) and gold_path in hit_paths
        file_rank = (hit_paths.index(gold_path) + 1
                     if file_hit else None)

        # 二级通道：主召回前 2 位内找表
        sup = channel.supplement(query, hits)
        # 合并过的证据：主身份 + 被合并进来的身份，**都要算命中**。
        # 只认主身份的话，"内容逐字相同、只是来源标了另一份"会被判成没找到 ——
        # 实测这一条让完整率从 73.5% 掉到 44.1%，全是假失败。
        unit_locs = [i for u in sup['units'] for i in _all_ids(u)]
        # 保留集里一条题可能对应**多个可接受来源**（同一问法、不同文件、同一答案）。
        # 命中任意一个都算命中；`hit_via` 记下是靠哪个命中的，方便复核。
        acceptable = it.get('acceptable_locators') or [gold_loc]
        hit_via = ('gold' if gold_loc in unit_locs
                   else next((a for a in acceptable if a in unit_locs), ''))
        evidence_hit = bool(hit_via)

        # 拿到 gold 那行对应的单元再判完整性；
        # 没命中就看最接近的（同表任意行 / 同标题但另一份文件）
        target = None
        for u in sup['units']:
            if u.unique_chunk_id == gold_loc:
                target = u
                break

        # 表身份 = sha + 页 + 区域。先判来源再判表和行。
        gold_key = (gold_ident or {}).get('table_key') or ''
        same_table = None
        same_title_other_doc = None
        for u in sup['units']:
            if gold_key and any(_table_key_from_uid(i) == gold_key
                                for i in _all_ids(u)):
                same_table = u
                break
        if same_table is None and gold_key:
            gp = gold_key.split(':')
            for u in sup['units']:
                up = _table_key_from_uid(u.unique_chunk_id).split(':')
                # 同页、同区域号、但源 hash 不同 —— 典型就是"两份指南各有一张表N"
                if (len(up) == 3 and len(gp) == 3
                        and up[1] == gp[1] and up[2] == gp[2]
                        and up[0] != gp[0]):
                    same_title_other_doc = u
                    break

        judged = target or same_table
        req = it.get('required') or {}
        cond = ({'checks': {}, 'missing': [], 'ok': False}
                if judged is None
                else _check_required(req, judged.render(),
                                     list(judged.footnote_markers)))

        # 失败分类要分开统计，不能全算"错表"。
        reason = sup.get('reason') or ''
        # `channel_blocked` 只适用于**一条都没补进来**的情况。
        # 有单元却没命中 gold，那是"补到了别的行/别的表"，不是"通道拦截" ——
        # 原来把两者混在一起，`通道拦截` 虚高、`错行` 被低估。
        blocked = reason in ('budget_exceeded', 'footnote_text_missing') \
            and not sup['units']
        if evidence_hit and cond['ok']:
            verdict = 'complete'
        elif evidence_hit:
            verdict = 'partial'
        elif reason == 'no_table_in_source':
            verdict = 'no_source_routed'      # 前 N 位里没有带表的文件
        elif blocked:
            verdict = 'channel_blocked'       # 找到了但预算/正文不足，主动不注入
        elif reason == 'no_relevant_row':
            verdict = 'no_candidates'         # 表有了，但没有正分候选
        elif same_table is not None:
            verdict = 'wrong_row'             # 表对了，行选错
        elif same_title_other_doc is not None:
            verdict = 'wrong_doc'             # 同名表在另一份文件里
        elif sup['units']:
            verdict = 'wrong_table'           # 文件对了，表选错
        else:
            verdict = 'no_candidates'

        rows.append({
            'id': it['id'], 'type': it['type'],
            'question': it['question'], 'query': query,
            'gold_locator': gold_loc, 'gold_answer': it['gold_answer_text'],
            'required': req,
            'file_hit': file_hit, 'file_rank': file_rank,
            'evidence_hit': evidence_hit,
            'hit_via': hit_via or '',
            'acceptable_locators': acceptable,
            'same_table_unit': same_table is not None,
            'same_title_other_doc': same_title_other_doc is not None,
            'unit_source_paths': sorted(
                {u.source_path for u in sup['units']}
                | {a.get('path') for u in sup['units'] for a in (u.also_in or [])
                   if a.get('path')}),
            # 补到了证据，但**没有任何一条**来自 gold 文件 —— 这是"放宽来源排名"
            # 的代价，必须单独计数，否则"覆盖率上升"会掩盖"补错文件"。
            # 合并过的证据要把 also_in 的 path 算进来，否则"gold 被并进别名"
            # 会被误判成补错文件（实测假报 10 题）。
            'unit_from_wrong_file': bool(sup['units']) and bool(gold_path)
                                    and gold_path not in _unit_paths(sup['units']),
            'supplement_reason': reason,
            # 因为"内容完全一致"被合并掉的来源数（同名表）
            'merged': sup.get('merged') or 0,
            # 有序主召回 + 每份文件有没有表 —— 归因"为什么没补上"要用
            'routing': {
                'main_hits': [{'path': h['path'],
                               'has_tables': h['path'] in channel.by_path}
                              for h in hits],
                'considered_paths': sup.get('considered_paths') or [],
                'source_rank': sup.get('source_rank'),
                'source_ranks': sup.get('source_ranks') or [],
                'gold_path': gold_path,
            },
            'source_rank': sup.get('source_rank'),
            # **不能截断**：`render()` 末尾挂着脚注提示和同名表提示，
            # 截到 120 字会把这两句切掉，核对时以为提示没生效（踩过）。
            'units': [u.render() for u in sup['units']],
            # 旧产物只有文本，无法独立确认某段条件属于哪一行。
            # 保留逐单元身份及标记，后续可离线重评分，不必重跑检索。
            'unit_records': [
                {'id': u.unique_chunk_id, 'source_path': u.source_path,
                 'table_id': u.table_id, 'rendered_text': u.render(),
                 'footnote_markers': list(u.footnote_markers),
                 'tokens': u.tokens,
                 # 被合并进来的同名表身份（内容逐字相同，只是来源不同）
                 'also_ids': [a.get('unique_chunk_id') for a in (u.also_in or [])],
                 'also_paths': [a.get('path') for a in (u.also_in or [])]}
                for u in sup['units']],
            'unit_ambiguous_title': [u.ambiguous_title for u in sup['units']],
            'unit_doc_labels': [u.doc_label for u in sup['units']],
            'unit_markers': (list(judged.footnote_markers) if judged else []),
            'condition': cond,
            'verdict': verdict,
        })

    def rate(pred) -> float:
        return round(sum(1 for r in rows if pred(r)) / max(1, len(rows)), 4)

    summary = {
        'items': len(rows),
        'file_recall': rate(lambda r: r['file_hit']),
        'evidence_hit': rate(lambda r: r['evidence_hit']),
        'complete': rate(lambda r: r['verdict'] == 'complete'),
        'partial': rate(lambda r: r['verdict'] == 'partial'),
        'wrong_row': rate(lambda r: r['verdict'] == 'wrong_row'),
        'wrong_table': rate(lambda r: r['verdict'] == 'wrong_table'),
        'wrong_doc': rate(lambda r: r['verdict'] == 'wrong_doc'),
        'no_source_routed': rate(lambda r: r['verdict'] == 'no_source_routed'),
        'channel_blocked': rate(lambda r: r['verdict'] == 'channel_blocked'),
        'no_candidates': rate(lambda r: r['verdict'] == 'no_candidates'),
        'unit_from_wrong_file': rate(lambda r: r['unit_from_wrong_file']),
        'merged_items': sum(1 for r in rows if r.get('merged')),
        'merged_units': sum(r.get('merged') or 0 for r in rows),
        'by_type': {},
    }
    for t in ('unit', 'range', 'footnote', 'group'):
        sub = [r for r in rows if r['type'] == t]
        if not sub:
            continue
        summary['by_type'][t] = {
            'n': len(sub),
            'file_recall': round(sum(1 for r in sub if r['file_hit']) / len(sub), 4),
            'evidence_hit': round(sum(1 for r in sub if r['evidence_hit']) / len(sub), 4),
            'complete': round(sum(1 for r in sub if r['verdict'] == 'complete') / len(sub), 4),
        }

    return {
        'schema': 'table-eval-run-v1',
        'focus_single_table': focus_single_table,
        'query_field': query_field,
        'split': split,
        'anchor_boost': anchor_boost,
        'max_source_rank': max_source_rank,
        'strict_after_rank': strict_after_rank,
        'max_sources': max_sources,
        'token_budget': token_budget,
        'label_boost': label_boost,
        'tokenizer': 'bge-base-zh-v1.5' if tok is not None else 'estimated',
        'strict_map': strict_map,
        'pdf_md_map': {k: {'method': v['method'],
                           'ambiguous': v['ambiguous'],
                           'md': v['md'],
                           'candidates': len(v['candidates'])}
                       for k, v in map_detail.items()},
        'eval_set': eval_path,
        'fragments': frag_path,
        'top_k': TOP_K,
        'caveat': ('题集为草稿（review_status=draft），gold 由片段自动绑定，'
                   '未人工复核。指标只能说明"证据链是否走得通"，不能当对外结论。'),
        'summary': summary,
        'rows': rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='表格专项评测（证据相关性/条件完整性）')
    ap.add_argument('--eval-set', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--mapping')
    ap.add_argument('--dataset', required=True,
                    help='仅用于取语料路径集合，不参与评分')
    ap.add_argument('--src-dir', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--split', default='all', choices=['all', 'dev', 'test'],
                    help='dev = 按 id 哈希取一半（调参用），test = 另一半（只报数）')
    ap.add_argument('--strict-map', action='store_true',
                    help='丢掉多候选的 PDF→MD 映射（歧义不猜）')
    ap.add_argument('--no-tokenizer', action='store_true',
                    help='用字符比例估算 token（默认加载真实分词器）')
    ap.add_argument('--strict-after-rank', type=int, default=2,
                    help='超过这个排名的来源，要求行标签在问题里出现')
    ap.add_argument('--max-source-rank', type=int, default=2,
                    help='只在主召回前 N 位里找有表的文件（默认 2）')
    ap.add_argument('--max-sources', type=int, default=1,
                    help='从几个来源文件补证据（默认 1；>1 用于同名表跨文件）')
    ap.add_argument('--token-budget', type=int, default=None,
                    help='补充证据的 token 预算（默认 300）')
    ap.add_argument('--label-boost', type=float, default=0.0,
                    help='行标签与查询重合度的加权系数（0 = 不改排序）')
    ap.add_argument('--anchor-boost', type=float, default=0.0,
                    help='表标题命中查询时的加分系数（0 = 不加权）')
    ap.add_argument('--query-field', default='question',
                    help='用哪个字段当查询（question / question_no_doc）')
    ap.add_argument('--focus-table', action='store_true',
                    help='只取一张表（对照组）。默认允许跨表，因为实测更优')
    args = ap.parse_args()

    out = Path(args.out)
    if out.exists():
        print(f'输出已存在，拒绝覆盖：{out}', file=sys.stderr)
        return 2

    r = run(args.eval_set, args.fragments, args.audit, args.md_dir,
            args.mapping, args.dataset, args.src_dir,
            focus_single_table=args.focus_table,
            query_field=args.query_field,
            split=args.split,
            anchor_boost=args.anchor_boost,
            max_source_rank=args.max_source_rank,
            strict_after_rank=args.strict_after_rank,
            use_tokenizer=not args.no_tokenizer,
            strict_map=args.strict_map,
            max_sources=args.max_sources,
            token_budget=args.token_budget,
            label_boost=args.label_boost)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding='utf-8')

    s = r['summary']
    print(f"题数 {s['items']}")
    print(f"  文件命中 {s['file_recall']:.1%}  证据命中 {s['evidence_hit']:.1%}  "
          f"完整 {s['complete']:.1%}  部分 {s['partial']:.1%}")
    print(f"  错行 {s['wrong_row']:.1%}  错表 {s['wrong_table']:.1%}  "
          f"错文档 {s['wrong_doc']:.1%}")
    print(f"  未路由到带表文件 {s['no_source_routed']:.1%}  "
          f"通道主动拦截 {s['channel_blocked']:.1%}  "
          f"无候选 {s['no_candidates']:.1%}")
    print(f"  补错文件 {s['unit_from_wrong_file']:.1%}（有证据但全部来自非 gold 文件）")
    for t, v in s['by_type'].items():
        print(f"  [{t:8s}] n={v['n']:2d}  文件 {v['file_recall']:.0%}  "
              f"证据 {v['evidence_hit']:.0%}  完整 {v['complete']:.0%}")
    print(f'已写入：{out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
