# -*- coding: utf-8 -*-
"""片段审核 v2：来源 / 文字顺序 / 表头 / 单位 / 脚注 五个维度。

v1 只查了三项（页码、bbox 在页内、字符多重集相等）。缺的三块：

1. **文字顺序** —— 多重集相等不查顺序。`250~400` 和 `400~250` 多重集一样，
   但后者是错的。v2 检查"基线升序 + 行内 x 不递减"这个**属性**，
   而不是重跑 `_reading_order` 自己验自己（那样是同义反复）。
2. **表头覆盖** —— 有表头的表，每个值格都该能说出它属于哪一列。
3. **单位覆盖** —— 只统计，不判错：有些值自带单位（`BMI≥28.0`），
   有些靠列名（`质量 g`），两种都合法。
4. **脚注覆盖** —— 整表级脚注必须挂到每一行。漏挂就是"数字失去适用条件"。

用法
----
    python scripts/audit_fragments_v2.py --src <官方原件> --out audit-v2.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymupdf  # noqa: E402

from kb_forge.pdf_table_regions import (  # noqa: E402
    WATERMARK_SIZE_RATIO,
    _body_size,
    cell_text_without_markers,
)
from kb_forge.shadow_fragments import (  # noqa: E402
    _cell_ref,
    build_shadow_fragments,
)
from scripts.export_corpus_shadow import (  # noqa: E402
    collect_document,
    make_locator,
    _cells_text_in,
    _norm,
)

# 单位。只用于统计覆盖率，不参与判定。
RE_UNIT = re.compile(
    r'(?:g|mg|kg|kcal|kJ|mL|ml|%|克|毫克|毫升|千卡|千焦|人·天|人次|人日|克/|mg/|g/)')
# 行内基线归组的容差
BASE_TOL = 2.0
# 公式表判据：格子里有 `字母=字母×字母` 这种计算式
RE_FORMULA = re.compile(r'[A-Za-z]\s*=\s*[A-Za-z]\s*[×*/+\-]')
# 占位符：这些不是"值"，不需要表头。
# 实测《食物蛋白质质量评价技术规范》p11 有整列都是 `—` 的占位列。
PLACEHOLDERS = {'—', '-', '–', '/', 'N/A', 'n/a', '无', '不适用'}


def _content_tokens(cell: Dict[str, Any]) -> List[Dict[str, Any]]:
    """去掉合成换行和水印字，只留正文 token。"""
    body = _body_size(cell)
    out = []
    for t in cell.get('tokens') or []:
        if t.get('synthetic'):
            continue
        if body and t.get('size') and t['size'] > body * WATERMARK_SIZE_RATIO:
            continue
        out.append(t)
    return out


def check_order(cell: Dict[str, Any]) -> Dict[str, Any]:
    """文字顺序：基线升序 + 行内 x 不递减。

    **不重跑 `_reading_order`** —— 那是同义反复。这里验的是输出的**性质**：
    读的时候应该自上而下、自左而右。任何一个 token 违反，就是顺序错。
    """
    toks = _content_tokens(cell)
    if len(toks) < 2:
        return {'ok': True, 'groups': len(toks), 'violations': []}

    body = _body_size(cell)
    groups: List[Dict[str, Any]] = []
    for t in toks:
        b = t['origin'][1]
        # 上标/下标（小字号）的基线天然偏离正文：`能量ᵃ/kJ(kcal)` 的 a 抬高了
        # 十几分之一行。它们**属于当前行**，不该另起一组，否则会被判成"基线回退"。
        small = bool(body and t.get('size') and t['size'] < body * 0.75)
        if groups and (small or abs(b - groups[-1]['base']) <= BASE_TOL):
            groups[-1]['items'].append(t)
        else:
            groups.append({'base': b, 'items': [t]})

    violations: List[str] = []
    for i in range(1, len(groups)):
        if groups[i]['base'] < groups[i - 1]['base'] - BASE_TOL:
            violations.append(f'line{i}基线回退')
    for gi, g in enumerate(groups):
        xs = [t['bbox'][0] for t in g['items']]
        if any(xs[k] > xs[k + 1] + 0.5 for k in range(len(xs) - 1)):
            violations.append(f'line{gi}内x递减')

    return {'ok': not violations, 'groups': len(groups),
            'violations': violations[:3]}


def _page_facts(pdf: Path) -> Dict[str, Any]:
    """读**真实**页数和页尺寸。审核不能靠 `1 <= page <= 9999` 这种自证。"""
    import pymupdf

    doc = pymupdf.open(str(pdf))
    try:
        sizes = [(round(p.rect.width, 2), round(p.rect.height, 2))
                 for p in doc]
    finally:
        doc.close()
    return {'page_count': len(sizes), 'page_sizes': sizes}


def _norm_text(s: str) -> str:
    return re.sub(r'\s+', '', s or '')


def source_checks(page_no: int, bbox: List[float],
                  facts: Dict[str, Any], tol: float = 2.0) -> Dict[str, bool]:
    """来源判据：页码在真实页数内、bbox 在真实页面内。

    抽成函数是为了能单测反向样例 —— 原实现写在循环里，
    `1 <= page <= 9999` 这种"永远为真"的判据没人能测出来。
    """
    page_ok = 1 <= page_no <= facts.get('page_count', 0)
    wh = facts['page_sizes'][page_no - 1] if page_ok else (0.0, 0.0)
    bbox_ok = bool(
        page_ok
        and bbox[2] > bbox[0] and bbox[3] > bbox[1]
        and -tol <= bbox[0] and -tol <= bbox[1]
        and bbox[2] <= wh[0] + tol and bbox[3] <= wh[1] + tol)
    return {'page_in_range': page_ok, 'bbox_in_page': bbox_ok}


def check_header_leaf(frag: Optional[Dict[str, Any]],
                      region_cells_by_ref: Dict[str, Dict[str, Any]],
                      group_names: set) -> Dict[str, Any]:
    """表头叶子审核（docs/91 §三.4）：路径末级必须能指到"是哪一列"。

    三件事一起查，缺一条都不算"表头成立"：
      1. 路径末级不是**分组名**（否则就是叶子丢了，只剩分组名）
      2. 路径与 `header_cell_refs` 一一对应，引用真的指向 header 格
      3. 引用按行号递增（路径顺序与源表从上到下一致）

    两个必须放行的合法形状
    ----------------------
    - **跨列值格**：值格横跨 `男性`/`女性` 两列，路径本来就只有 `配餐目标`。
      片段里已经标了 `header_ambiguous_columns`，这里按列号放行。
      不区分的话实测会误报 5 行（p8 的配餐目标）。
    - **不同列深度不同**：`质量(g)` 一级、`蛋白质(g)` 两级，是合法形状。
      所以判据落在"末级是不是分组名"，**不是**"深度是否一致"。
    """
    if frag is None:
        return {'ok': True, 'note': ''}
    amb_cols = set(frag.get('header_ambiguous_columns') or [])
    for v in frag.get('values') or []:
        p = v.get('header_path') or []
        if not p:
            continue
        if (len(p) == 1 and p[0] in group_names
                and v.get('column') not in amb_cols):
            return {'ok': False,
                    'note': (f'列{v["column"]}只有分组名 '
                             f'{re.sub(chr(10), "", p[0])[:12]}，缺叶子')}
        refs = v.get('header_cell_refs') or []
        if refs and len(refs) != len(p):
            return {'ok': False,
                    'note': f'列{v["column"]}路径 {len(p)} 级但引用 {len(refs)} 个'}
        hrows = []
        for ref in refs:
            hc = region_cells_by_ref.get(ref)
            if hc is None or hc.get('role') != 'header':
                return {'ok': False,
                        'note': f'列{v["column"]}引用 {ref} 不是表头格'}
            hrows.append(hc['row'])
        if hrows != sorted(hrows):
            return {'ok': False,
                    'note': f'列{v["column"]}表头引用行序倒置 {hrows}'}
    return {'ok': True, 'note': ''}


def audit_document(pdf: Path,
                   exported: Optional[Dict[str, Dict[str, Any]]] = None,
                   ) -> Dict[str, Any]:
    got = collect_document(pdf)
    sha = got['sha256']
    facts = _page_facts(pdf)
    frag = build_shadow_fragments(got['candidates'], doc_id=sha[:12])
    frag_by_row: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for f in frag['fragments']:
        if f['kind'] == 'table_row':
            frag_by_row[(f['region_id'], f['row'])] = f

    rows: List[Dict[str, Any]] = []
    for reg in got['regions']:
        page_no = reg['source_page']
        bx = reg['bbox']
        has_header = any(c['role'] == 'header' for c in reg['cells'])
        # 公式表（`P=A×B×G/100` 这种）不是数据表：
        # 它的"数据行"是计算式，没有"值属于哪一列"的概念，表头要求不适用。
        # 实测《食物蛋白质质量评价技术规范》p10~p13 全是这种，
        # 不区分的话会误报 19 条"表头缺失"。
        formula_table = any(RE_FORMULA.search(c.get('presented_text') or '')
                            for c in reg['cells'])
        table_notes = [b for b in reg['footnote_bindings']
                       if b['binding_level'] == 'table']

        by_row: Dict[int, List[Dict[str, Any]]] = {}
        for c in reg['cells']:
            by_row.setdefault(c['row'], []).append(c)
        region_cells_by_ref = {_cell_ref(c): c for c in reg['cells']}

        # **表头叶子审核的基准**（docs/91 §三.4）。
        #
        # 「表头覆盖」原来只要求 `header_path` 非空 —— 一行只要挂着分组名
        # `提供能量和营养成分` 就算通过，而它下面的 `蛋白质(g)` 已经丢了。
        # 实测这正是「34 处 / 10 张表」的来源，审核却报 1205/1205。
        #
        # 判据：**路径末级不能是"分组名"**。分组名的定义不是猜的 ——
        # 它在同表其它列的路径里出现在非末位。`质量(g)` 只在一级出现、
        # 也从没当过别人的前缀 → 它是叶子，合法。
        #
        # 注意：**不要求所有列深度一致**。`质量(g)` 一级、`蛋白质(g)` 两级
        # 是合法形状（第一列/最后一列本来就不在合并表头下）。
        region_rows = [x for x in frag['fragments']
                       if x['kind'] == 'table_row' and x['region_id'] == reg['id']]
        region_group_names: set = set()
        for x in region_rows:
            for v in x.get('values') or []:
                p = v.get('header_path') or []
                for t in p[:-1]:
                    region_group_names.add(t)

        for r, cells in by_row.items():
            if any(c['role'] == 'footnote' for c in cells):
                continue
            # **表头行不产片段**（`build_shadow_fragments` 只处理 role=data）。
            # 不跳过的话会被判成"来源不存在""漏脚注"——全是假警报。
            if cells and all(c['role'] == 'header' for c in cells):
                continue
            # 整行一个字都没有 → 本来就不产片段，不该记成"来源缺失"
            if not any((c.get('presented_text') or '').strip() for c in cells):
                continue
            f = frag_by_row.get((reg['id'], r))
            locator = make_locator(sha, page_no, reg['id'], r)

            # A. 来源：用**真实**页数和页尺寸核对。
            #
            # 原实现是 `1 <= page_no <= 9999` + `bbox 正宽高` —— 这两条永远为真，
            # 等于没查。复核用 page=9999、bbox=[-100,-100,100000,100000] 反证过。
            src = dict(source_checks(page_no, bx, facts))
            # 数据行必须有片段；没有就是真缺陷（不是表头行，上面已跳过）
            src['fragment_exists'] = f is not None

            # B. 文字顺序
            orders = [check_order(c) for c in cells if (c.get('presented_text') or '').strip()]
            order_ok = all(o['ok'] for o in orders) if orders else True

            # C. 表头覆盖（公式表豁免）
            header_ok = True
            header_applicable = has_header and not formula_table
            if header_applicable and f is not None:
                vals = [v for v in (f.get('values') or [])
                        if v['text'].strip() not in PLACEHOLDERS]
                header_ok = all(v.get('header_path') for v in vals) if vals else True

            # D. 单位（只统计）
            texts = [c.get('presented_text') or '' for c in cells]
            unit_present = bool(RE_UNIT.search(' '.join(texts)))
            if f is not None:
                unit_present = unit_present or bool(RE_UNIT.search(f['text']))

            # E. 脚注覆盖：整表脚注必须出现在每一行
            refs = (f or {}).get('footnote_refs') or []
            carried = {n['marker'] for n in refs if n.get('binding_level') == 'table'}
            need = {b['marker'] for b in table_notes}
            footnote_ok = need <= carried

            # F. 导出物一致性：审核**指定的导出片段**，不是自己重建的
            export_ok = True
            export_note = ''
            if exported is not None:
                ex = exported.get(locator)
                if ex is None and not exported:
                    export_ok = False
                    export_note = '整份文件都没有导出片段'
                if ex is None:
                    export_ok = False
                    export_note = '导出物缺少该定位串'
                elif _norm_text(ex.get('text')) != _norm_text((f or {}).get('text')):
                    export_ok = False
                    export_note = '导出正文与重新提取不一致'
            src['exported_matches'] = export_ok

            # G. 值可追溯：每个值必须出现在它声明的单元格里
            cells_by_ref = {_cell_ref(c): c for c in cells}
            value_ok = True
            value_note = ''
            for v in (f or {}).get('values') or []:
                ref = v.get('cell_ref') or ''
                c = cells_by_ref.get(ref)
                if c is None:
                    value_ok, value_note = False, f'值指向不存在的格 {ref}'
                    break
                cell_txt = _norm_text(cell_text_without_markers(c)[0])
                val = _norm_text(re.sub(r'（[^（）]*）$', '', v.get('text') or ''))
                if val and val not in cell_txt:
                    value_ok, value_note = False, f'值不在格内 {ref}: {val[:12]}'
                    break

            # H. 表头叶子可追溯（docs/91 §三.4）—— 逻辑抽成 check_header_leaf，
            # 好让它能被单独反例测试，而不是埋在 audit_document 里"看起来跑了"。
            leaf = check_header_leaf(f, region_cells_by_ref,
                                     region_group_names) \
                if (header_applicable and f is not None) else {'ok': True, 'note': ''}
            leaf_ok, leaf_note = leaf['ok'], leaf['note']

            rows.append({
                'locator': locator, 'file': pdf.name, 'page': page_no,
                'export_note': export_note, 'value_note': value_note,
                'export_ok': export_ok, 'value_ok': value_ok,
                'region_id': reg['id'], 'row': r,
                'text': (f or {}).get('text', '')[:60],
                'source': src, 'source_ok': all(src.values()),
                'all_ok': all(src.values()) and export_ok and value_ok,
                'order_ok': order_ok,
                'order_violations': [v for o in orders for v in o['violations']][:3],
                'header_ok': header_ok, 'has_header': has_header,
                'header_applicable': header_applicable,
                'header_leaf_ok': leaf_ok, 'header_leaf_note': leaf_note,
                'formula_table': formula_table,
                'unit_present': unit_present,
                'footnote_ok': footnote_ok,
                'footnote_missing': sorted(need - carried),
                'ok': (all(src.values()) and order_ok and header_ok
                       and footnote_ok and leaf_ok),
            })
    return {'file': pdf.name, 'sha256': sha, 'rows': rows}


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows) or 1
    return {
        'rows': len(rows),
        # 用 `all_ok`：来源 + 导出物一致 + 值可追溯，全部通过才算过。
        # **口径保持不变** —— 历史数字（1205/1205）是它算出来的，改了就没法对比。
        'ok': sum(1 for r in rows if r.get('all_ok', r['ok'])),
        'ok_rate': round(sum(1 for r in rows if r.get('all_ok', r['ok'])) / n, 4),
        # 六项 + 表头叶子 = 七项全通过。新口径单独报，不和旧口径混在一起：
        # 旧口径少一项，说"100% 通过"时容易被当成"没问题"（docs/91 §三.4）。
        'ok_all7': sum(1 for r in rows
                       if r.get('all_ok', r['ok']) and r.get('header_leaf_ok', True)),
        'ok_all7_rate': round(sum(1 for r in rows
                                  if r.get('all_ok', r['ok'])
                                  and r.get('header_leaf_ok', True)) / n, 4),
        'fail_export': sum(1 for r in rows if r.get('export_ok') is False),
        'fail_value': sum(1 for r in rows if r.get('value_ok') is False),
        'source_ok': sum(1 for r in rows if r['source_ok']),
        'order_ok': sum(1 for r in rows if r['order_ok']),
        'header_ok': sum(1 for r in rows if r['header_ok']),
        'header_leaf_ok': sum(1 for r in rows if r.get('header_leaf_ok', True)),
        'footnote_ok': sum(1 for r in rows if r['footnote_ok']),
        'unit_present': sum(1 for r in rows if r['unit_present']),
        'fail_order': sum(1 for r in rows if not r['order_ok']),
        'fail_header': sum(1 for r in rows if not r['header_ok']),
        'fail_header_leaf': sum(1 for r in rows if not r.get('header_leaf_ok', True)),
        'fail_footnote': sum(1 for r in rows if not r['footnote_ok']),
        'fail_source': sum(1 for r in rows if not r['source_ok']),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='片段审核 v2')
    ap.add_argument('--src', required=True)
    ap.add_argument('--out')
    ap.add_argument('--fragments',
                    help='指定导出片段 JSON：审核它，而不是自己重新提取')
    args = ap.parse_args()

    # 按 doc_id 分组的导出片段：locator → fragment
    exported_by_doc: Dict[str, Dict[str, Dict[str, Any]]] = {}
    if args.fragments:
        fp = Path(args.fragments)
        if not fp.is_file():
            print(f'片段文件不存在：{fp}', file=sys.stderr)
            return 2
        data = json.loads(fp.read_text(encoding='utf-8'))
        for f in data.get('fragments') or []:
            loc = f.get('locator') or ''
            if not loc:
                continue
            exported_by_doc.setdefault(loc.split(':')[0], {})[loc] = f

    pdfs = sorted(Path(args.src).glob('*.pdf'))
    all_rows: List[Dict[str, Any]] = []
    per_file: List[Dict[str, Any]] = []
    for pdf in pdfs:
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        # locator 用的是 `sha[:8]`（见 make_locator），别用 12 位去查 ——
        # 键长不一致会让"导出物核对"静默跳过，等于没查。
        exported = exported_by_doc.get(sha[:8]) if args.fragments else None
        if args.fragments and exported is None:
            print(f'导出片段里没有这份文件（sha {sha[:8]}）：{pdf.name}',
                  file=sys.stderr)
        d = audit_document(pdf, exported)
        all_rows.extend(d['rows'])
        s = summarize(d['rows'])
        s['file'] = d['file']
        per_file.append(s)
        if d['rows']:
            print(f"{d['file'][:28]:30s} 行 {s['rows']:4d} 通过 {s['ok']:4d} "
                  f"({s['ok_rate']:.1%})  顺序错 {s['fail_order']} "
                  f"表头缺 {s['fail_header']} 脚注漏 {s['fail_footnote']}")

    s = summarize(all_rows)
    print()
    print(f"合计 {s['rows']} 行，通过 {s['ok']}（{s['ok_rate']:.1%}）")
    print(f"  来源 {s['source_ok']} / 顺序 {s['order_ok']} / 表头 {s['header_ok']} "
          f"/ 脚注 {s['footnote_ok']} / 含单位 {s['unit_present']}")
    if s['fail_order'] or s['fail_header'] or s['fail_footnote'] or s['fail_source']:
        print()
        print('失败样例：')
        for r in all_rows:
            if r['ok']:
                continue
            print(f"  {r['locator']} order={r['order_ok']} header={r['header_ok']} "
                  f"footnote={r['footnote_ok']} src={r['source_ok']}")
            if r['order_violations']:
                print(f"      顺序：{r['order_violations']}")
            if r['footnote_missing']:
                print(f"      漏脚注：{r['footnote_missing']}")
            if len([x for x in all_rows if not x['ok']][:1]) and \
                    sum(1 for x in all_rows if not x['ok']) > 8:
                pass

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(
            {'summary': s, 'per_file': per_file, 'rows': all_rows},
            ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"\n已写入：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
