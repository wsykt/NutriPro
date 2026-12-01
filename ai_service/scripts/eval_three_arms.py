# -*- coding: utf-8 -*-
"""隔离评测：旧文本 / 新文本 / 新文本＋表格片段，三臂对比。

三臂定义
--------
| 臂 | 索引内容 |
|---|---|
| A 旧文本 | 旧切分（只切 page，3702 条，`cap_kinds={'page'}, strict=False`） |
| B 新文本 | 新切分（全类型限长 400，8768 条） |
| C 新文本＋表格片段 | B + 1323 条表格影子片段 |

用 BM25（纯 Python，不加载模型）：三臂索引不同但算法一致，
分数差异只来自**文本**，不来自排序器 —— 这才是"隔离"。

必须先解决的前提：PDF 片段怎么对上题库
--------------------------------------
题库的 `relevant_ids` 是 md 路径（`01_基础标准/…/TCNSS 046-2026 ….md#表1…`），
而片段来自 PDF。直接放进去路径对不上，永远不会命中 —— 那样评测就成了假阴性。

所以先做 PDF→md 映射：
1. 从 PDF 文件名取中文标题（`预包装食品蛋白质质量标示规范（TCNSS+046-2026）` → `预包装食品蛋白质质量标示规范`）
2. 在 md 路径里找包含该标题（去空格）的
3. 映射不上的 PDF 直接跳过，并在报告里列出 —— 不猜

片段作为 chunk 时：
- `path` = 映射到的 md 路径（这样文件级命中能对上）
- `anchor` = 表格标题（从区域上方取 `表X` 行）；取不到就用 `第N页 表M`

**片段全是 pending**，所以这一臂的结果只能说明"提升空间"，不能当正式指标。

用法
----
    python scripts/eval_three_arms.py --md-dir <md> --mapping <m.json> \
        --dataset <t7.json> --fragments <frag.json> --out result.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymupdf  # noqa: E402

from eval.knowledge_gate import ref_key, usable_evidence  # noqa: E402
from kb_forge.chunk_retriever import ChunkRetriever  # noqa: E402
from kb_forge.table_autoregion import clusters  # noqa: E402
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402

TOP_K = 5
RE_PAREN = re.compile(r'[（(].*?[)）]')
RE_NONWORD = re.compile(r'[\s\-—_·、,，.。:：;；/\\|]+')
RE_TABLE_TITLE = re.compile(r'^\s*表\s*[A-Za-z]?\s*[\d.．]+')


def _norm_title(s: str) -> str:
    s = Path(s).stem if s.lower().endswith('.pdf') else s
    s = RE_PAREN.sub('', s)
    return RE_NONWORD.sub('', s)


# 文件名里的通用词。去掉它们再比，否则词序不同就匹配不上：
#   PDF `儿童青少年肥胖食养指南`  vs  md `食养指南 儿童青少年肥胖`
# 直接判子串会失败，去掉 `食养指南` 后两边都是 `儿童青少年肥胖`。
COMMON_WORDS = ('食养指南', '技术规范', '管理规范', '标示规范', '分级和标示',
                '预包装食品', '建设', '规范', '指南', '标准', '原文')


def _core(s: str) -> str:
    for w in COMMON_WORDS:
        s = s.replace(w, '')
    return s


def map_candidates(pdf_names: List[str],
                   md_paths: List[str]) -> Dict[str, Dict[str, Any]]:
    """PDF → md 的**候选**映射，带置信度。

    复核 §8：现在的映射是"标题模糊匹配 + 多候选取最短路径"，
    这是**猜测**，不能当已确认映射用。这里把猜测过程摊开：
    - `exact`：全名子串命中且唯一
    - `core`：去掉通用词后核心词命中
    - `ambiguous`：多个候选（**选了最短的那个，需要人确认**）
    - `none`：没匹配上
    """
    out: Dict[str, Dict[str, Any]] = {}
    md_norm = {p: _norm_title(p.split('/')[-1]) for p in md_paths}
    for name in pdf_names:
        key = _norm_title(name)
        if len(key) < 4:
            out[name] = {'md': None, 'method': 'none', 'candidates': [],
                         'ambiguous': False}
            continue
        cands = [p for p, n in md_norm.items() if key in n]
        method = 'exact'
        if not cands:
            core = _core(key)
            if len(core) >= 4:
                cands = [p for p, n in md_norm.items()
                         if core in _core(n) or _core(n) in core]
                method = 'core' if cands else 'none'
            else:
                method = 'none'
        chosen = sorted(cands, key=len)[0] if cands else None
        out[name] = {'md': chosen, 'method': method,
                     'candidates': sorted(cands),
                     'ambiguous': len(cands) > 1}
    return out


def build_pdf_to_md_map(pdf_names: List[str], md_paths: List[str],
                        *, strict: bool = False) -> Dict[str, str]:
    """PDF 文件名 → md 路径。

    `strict=True` 时**丢掉多候选的映射**（歧义不猜）。
    默认 False 保持旧行为，但歧义条目会被 `map_candidates` 标出来供审核。
    """
    detail = map_candidates(pdf_names, md_paths)
    out: Dict[str, str] = {}
    for name, d in detail.items():
        if not d['md']:
            continue
        if strict and d['ambiguous']:
            continue
        out[name] = d['md']
    return out


def _build_pdf_to_md_map_legacy(pdf_names: List[str],
                                md_paths: List[str]) -> Dict[str, str]:
    """旧实现（保留作对照，不参与运行）。"""
    out: Dict[str, str] = {}
    md_norm = {p: _norm_title(p.split('/')[-1]) for p in md_paths}
    for name in pdf_names:
        key = _norm_title(name)
        if len(key) < 4:
            continue
        # 第一轮：全名子串
        cands = [p for p, n in md_norm.items() if key in n]
        if not cands:
            # 第二轮：去掉通用词后的核心词互相包含
            core = _core(key)
            if len(core) >= 4:
                cands = [p for p, n in md_norm.items()
                         if core in _core(n) or _core(n) in core]
        if not cands:
            continue
        out[name] = sorted(cands, key=len)[0]
    return out


def _table_title(page, bbox: Tuple[float, float, float, float]) -> Optional[str]:
    """取区域**上方**最近的 `表X` 标题，并把被拆行的标题拼回去。

    为什么必须拼行：实测《家庭减盐行为指南》p8 的标题在 PDF 里被拆成
        `表A.`  +  `1 家庭一周烹调用盐状况简表(早中晚餐合并记录)`
    只取匹配 `^表X` 的那一行，锚点就是 `表A.` —— 58 条片段都拿到这个废锚点，
    永远不可能和题库的 `表A.1家庭一周烹调用盐状况简表` 对上。
    """
    rd = page.get_text('rawdict')
    lines = []
    for b in rd['blocks']:
        for ln in b.get('lines', []):
            text = ''.join(c['c'] for sp in ln['spans'] for c in sp['chars'])
            if not text.strip():
                continue
            if not ln['spans'] or not ln['spans'][0]['chars']:
                continue
            ch0 = ln['spans'][0]['chars'][0]
            lines.append((ch0['origin'][1], ch0['origin'][0], text.strip()))
    lines.sort()

    # 找区域上方最近的一条 `表X` 行
    cand = [(y, x, t) for (y, x), t in
            [((yy, xx), tt) for yy, xx, tt in lines]
            if RE_TABLE_TITLE.match(t) and bbox[1] - 90 <= y <= bbox[1] + 2]
    if not cand:
        return None
    y0 = cand[-1][0]

    # **取"标题行 → 表格上边界"之间的所有行**，按 (y, x) 拼起来。
    #
    # 为什么不能只往下续接：实测 046 p4 的
    #     `表1`(y=494.8, x 左) 和 `优质蛋白质判定参考值`(y=494.8, x 右)
    # 是**同一基线上的两个 line**。只取 y 更大的行会漏掉右半截，
    # 锚点就只剩 `表1`。
    parts = [t for y, x, t in lines
             if y0 - 2 <= y <= bbox[1] + 0.5 and not t.endswith('。')]
    return ''.join(parts)


def fragments_as_chunks(frag_path: str, pdf_to_md: Dict[str, str],
                        src_dir: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    data = json.loads(Path(frag_path).read_text(encoding='utf-8'))
    frags = [f for f in data.get('fragments') or [] if f['kind'] == 'table_row']

    # 表格标题：按 (file, page, region) 缓存
    title_cache: Dict[Tuple[str, int, str], Optional[str]] = {}
    docs: Dict[str, Any] = {}
    out: List[Dict[str, Any]] = []
    unmapped = set()
    for f in frags:
        fname = f.get('source_file')
        md = pdf_to_md.get(fname or '')
        if not md:
            if fname:
                unmapped.add(fname)
            continue
        page_no = f['source_ref']['pdf_page']
        rid = f['region_id']
        key = (fname, page_no, rid)
        if key not in title_cache:
            if fname not in docs:
                p = Path(src_dir) / fname
                docs[fname] = pymupdf.open(str(p)) if p.exists() else None
            doc = docs[fname]
            title = None
            if doc is not None and 0 < page_no <= doc.page_count:
                page = doc[page_no - 1]
                # 用 locator 里的 bbox 无从取，直接按 region 名找集群
                for ci, c in enumerate(clusters(page)):
                    if f'p{page_no}_{c.kind}_{ci}' == rid:
                        title = _table_title(page, tuple(c.bbox))
                        break
            title_cache[key] = title
        # **anchor 去掉所有空白**：题库的 relevant_ids 写的是 `表1优质蛋白质判定参考值`
        # （无空格），而 PDF 标题是 `表1 优质蛋白质判定参考值`。
        # `ref_key` 只把连续空白压成一个空格，不会删空格 —— 不处理就永远对不上。
        raw_title = title_cache[key]
        anchor = re.sub(r'\s+', '', raw_title) if raw_title else f'第{page_no}页{rid}'
        out.append({
            # **id 必须是 `path#anchor`**，不能是 locator。
            # 用 locator 的话 `ref_key` 拼出来是 `sha:p8:...`，和 `path#anchor`
            # 永远不可能相等 —— chunk 级只会被挤掉、不可能命中。
            'id': f'{md}#{anchor}',
            'locator': f.get('locator'),
            'path': md,
            'anchor': anchor,
            'text': f['text'],
        })
    for d in docs.values():
        if d is not None:
            d.close()
    return out, {'fragments_total': len(frags), 'used': len(out),
                 'unmapped_files': sorted(unmapped)}


def evaluate(chunks: List[Dict[str, Any]], cases: List[Dict[str, Any]],
             label: str) -> Dict[str, Any]:
    r = ChunkRetriever(chunks)
    ev = usable_evidence(cases)
    by_id = {c['id']: c for c in chunks}
    rows = []
    hit_chunk = hit_file = 0
    for case in ev:
        res = r.search(case['query'], top_k=TOP_K, dedup='part')
        got = [x.id for x in res]
        rel = {ref_key(x) for x in (case.get('relevant_ids') or [])}
        rel_files = {x.partition('#')[0] for x in (case.get('relevant_ids') or [])}
        got_keys = {ref_key(i) for i in got}
        got_files = {by_id[i]['path'] for i in got if i in by_id}
        ok_c = bool(rel & got_keys)
        ok_f = bool(rel_files & got_files)
        hit_chunk += ok_c
        hit_file += ok_f
        rows.append({'id': case['id'], 'chunk': ok_c, 'file': ok_f,
                     'top1': got[0] if got else None})
    n = len(ev) or 1
    return {'arm': label, 'questions': len(ev),
            'hit5_chunk': round(hit_chunk / n, 4),
            'hit5_file': round(hit_file / n, 4), 'rows': rows}


def run(md_dir: str, mapping: Optional[str], dataset: str,
        frag_path: str, src_dir: str) -> Dict[str, Any]:
    cases = json.loads(Path(dataset).read_text(encoding='utf-8'))['items']
    mp = load_mapping(mapping)

    old_chunks = build(md_dir, mp, max_chunk_chars=600,
                       cap_kinds={'page'}, strict=False)
    new_chunks = build(md_dir, mp)

    def as_chunks(cs):
        return [{'id': c.id, 'path': c.path, 'anchor': c.anchor,
                 'text': f'{c.anchor} {c.text}'} for c in cs]

    arms: List[Dict[str, Any]] = []
    arms.append(evaluate(as_chunks(old_chunks), cases, 'A 旧文本'))
    arms.append(evaluate(as_chunks(new_chunks), cases, 'B 新文本'))

    md_paths = sorted({c.path for c in new_chunks})
    pdf_names = [p.name for p in Path(src_dir).glob('*.pdf')]
    pdf_to_md = build_pdf_to_md_map(pdf_names, md_paths)
    frag_chunks, frag_info = fragments_as_chunks(frag_path, pdf_to_md, src_dir)
    combined = as_chunks(new_chunks) + frag_chunks
    arms.append(evaluate(combined, cases, 'C 新文本＋表格片段'))

    # 逐题差异：C 相对 B
    diff = []
    b = {r['id']: r for r in arms[1]['rows']}
    c = {r['id']: r for r in arms[2]['rows']}
    for qid in b:
        if b[qid] == c[qid]:
            continue
        diff.append({'id': qid,
                     'B_chunk': b[qid]['chunk'], 'C_chunk': c[qid]['chunk'],
                     'B_file': b[qid]['file'], 'C_file': c[qid]['file'],
                     'C_top1': c[qid]['top1']})

    return {'arms': [{k: v for k, v in a.items() if k != 'rows'} for a in arms],
            'chunk_counts': {'A': len(old_chunks), 'B': len(new_chunks),
                             'C': len(combined)},
            'pdf_to_md': pdf_to_md,
            'fragment_usage': frag_info,
            'diff_B_vs_C': diff,
            'note': ('片段全是 review_status=pending，C 臂只说明提升空间，'
                     '不能当正式指标。')}


def main() -> int:
    ap = argparse.ArgumentParser(description='三臂隔离评测')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--mapping')
    ap.add_argument('--dataset', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--src-dir', required=True)
    ap.add_argument('--out')
    args = ap.parse_args()

    r = run(args.md_dir, args.mapping, args.dataset, args.fragments, args.src_dir)
    print(f"索引规模：A {r['chunk_counts']['A']} / B {r['chunk_counts']['B']} / "
          f"C {r['chunk_counts']['C']}")
    print(f"片段映射：{r['fragment_usage']['used']}/"
          f"{r['fragment_usage']['fragments_total']} 条可用")
    if r['fragment_usage']['unmapped_files']:
        print(f"  未映射的文件：{r['fragment_usage']['unmapped_files']}")
    print()
    for a in r['arms']:
        print(f"{a['arm']:16s} chunk hit@5 {a['hit5_chunk']:.1%}   "
              f"file hit@5 {a['hit5_file']:.1%}")
    print()
    d = r['diff_B_vs_C']
    print(f"B→C 逐题差异：{len(d)} 题")
    for x in d[:10]:
        print(f"  {x['id']}: chunk {x['B_chunk']}→{x['C_chunk']}  "
              f"file {x['B_file']}→{x['C_file']}")

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"\n已写入：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
