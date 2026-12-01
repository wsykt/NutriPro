# -*- coding: utf-8 -*-
"""全语料表格探查：自动找表格区域并跑提取，量出真实成功率。

为什么需要这个
--------------
前面几份标准都是**手写区域配置**验证的。手写能证明"规则对这几页成立"，
但不能回答"换一页还行不行"。

这个脚本换一个做法：
    自动聚出表格区域 → 合成临时配置 → 直接跑提取 → 统计

于是能拿到全语料的分母：多少页能建网格、建不起来的属于哪种版式。

聚类逻辑在 `kb_forge/table_autoregion.py`，和批量导出共用同一份实现。

用法
----
    python scripts/survey_tables.py --src <官方原件目录> --out result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymupdf  # noqa: E402

from kb_forge.table_autoregion import clusters  # noqa: E402
from kb_forge.pdf_table_regions import extract_region_candidates  # noqa: E402
from kb_forge.pdf_three_line import extract_three_line  # noqa: E402


def _empty_rows(reg: Dict[str, Any]) -> int:
    by_row: Dict[int, List[Dict[str, Any]]] = {}
    for c in reg['cells']:
        by_row.setdefault(c['row'], []).append(c)
    n = 0
    for cells in by_row.values():
        if any(c['role'] == 'footnote' for c in cells):
            continue
        if not any((c['presented_text'] or '').strip() for c in cells):
            n += 1
    return n


def survey(src: str, *, limit_files: Optional[int] = None) -> Dict[str, Any]:
    root = Path(src)
    pdfs = sorted(root.glob('*.pdf'))
    if limit_files:
        pdfs = pdfs[:limit_files]

    pages: List[Dict[str, Any]] = []
    for pdf in pdfs:
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        doc = pymupdf.open(str(pdf))
        for pno in range(doc.page_count):
            page = doc[pno]
            if page.rotation:
                pages.append({'file': pdf.name, 'page': pno + 1,
                              'status': 'skipped_rotation'})
                continue
            cl = clusters(page)
            if not cl:
                continue
            for ci, c in enumerate(cl):
                entry: Dict[str, Any] = {
                    'file': pdf.name, 'page': pno + 1, 'cluster': ci,
                    'kind': c.kind, 'n_h': c.n_h, 'n_v': c.n_v, 'bbox': c.bbox,
                }
                if c.kind == 'grid':
                    cfg = {
                        'schema_version': 'pdf-table-regions-v1',
                        'config_id': f'auto-{pno + 1}-{ci}',
                        'source_sha256': sha,
                        'pdf_page': pno + 1,
                        'page_size': [round(page.rect.width, 2),
                                      round(page.rect.height, 2)],
                        'regions': [{'id': 'auto', 'bbox': c.bbox,
                                     'strategy': 'explicit_grid_candidate'}],
                    }
                    try:
                        reg = extract_region_candidates(str(pdf), cfg)['regions'][0]
                        counts = {d['column_count']
                                  for d in reg['grid']['row_column_bounds']}
                        entry.update({
                            'status': 'ok' if reg['grid']['established'] else 'grid_not_established',
                            'rows': reg['grid']['row_count'],
                            'cells': len(reg['cells']),
                            'max_cols': max(counts) if counts else 0,
                            'min_cols': min(counts) if counts else 0,
                            'has_footnote': bool(reg['footnote_bindings']),
                            'footnote_entries': reg['footnote_binding_summary']['footnote_entries'],
                            'partial_h': len(reg['grid']['partial_horizontal_rules']),
                            'empty_rows': _empty_rows(reg),
                            'flags': reg['quality_flags'],
                        })
                    except Exception as exc:
                        entry.update({'status': 'error', 'error': str(exc)[:120]})
                else:
                    # 三线表 / 开放表：没有竖线，走空白推断列那条路径
                    try:
                        reg = extract_three_line(page, tuple(c.bbox), c.h_rules)
                        cols = reg['grid'].get('column_bounds') or []
                        entry.update({
                            'status': 'ok' if reg['grid']['established'] else 'grid_not_established',
                            'rows': reg['grid']['row_count'],
                            'cells': len(reg['cells']),
                            'max_cols': max(len(cols) - 1, 0),
                            'min_cols': max(len(cols) - 1, 0),
                            'has_footnote': bool(reg['footnote_bindings']),
                            'footnote_entries': reg['footnote_binding_summary']['footnote_entries'],
                            'partial_h': 0,
                            'empty_rows': _empty_rows(reg),
                            'columns_inferred': reg['grid'].get('columns_inferred'),
                            'flags': reg['quality_flags'],
                        })
                    except Exception as exc:
                        entry.update({'status': 'error', 'error': str(exc)[:120]})
                pages.append(entry)
        doc.close()

    return {'src': src, 'pages': pages, 'summary': _summary(pages)}


def _summary(pages: List[Dict[str, Any]]) -> Dict[str, Any]:
    grids = [p for p in pages if p.get('kind') == 'grid']
    ok = [p for p in grids if p.get('status') == 'ok']
    h_only = [p for p in pages if p.get('kind') == 'horizontal_only']
    return {
        'grid_clusters': len(grids),
        'grid_ok': len(ok),
        'grid_failed': len(grids) - len(ok),
        'grid_ok_rate': round(len(ok) / len(grids), 4) if grids else 0.0,
        'horizontal_only_clusters': len(h_only),
        'horizontal_only_ok': sum(1 for p in h_only if p.get('status') == 'ok'),
        'pages_with_tables': len({(p['file'], p['page']) for p in pages}),
        'files': len({p['file'] for p in pages}),
        'with_footnote': sum(1 for p in ok if p.get('has_footnote')),
        'with_empty_rows': sum(1 for p in ok if p.get('empty_rows')),
        'with_partial_h': sum(1 for p in ok if p.get('partial_h')),
        'merged_cell_tables': sum(1 for p in ok
                                  if p.get('min_cols') != p.get('max_cols')),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='全语料表格探查')
    ap.add_argument('--src', required=True)
    ap.add_argument('--out')
    ap.add_argument('--limit-files', type=int)
    args = ap.parse_args()

    r = survey(args.src, limit_files=args.limit_files)
    s = r['summary']
    print(f"文件 {s['files']} 份，含表格的页 {s['pages_with_tables']} 页")
    print(f"网格类表格 {s['grid_clusters']} 个：成功 {s['grid_ok']}，"
          f"失败 {s['grid_failed']}（成功率 {s['grid_ok_rate']:.1%}）")
    print(f"无竖线表格（三线表/开放表）{s['horizontal_only_clusters']} 个："
          f"成功 {s['horizontal_only_ok']}")
    print(f"含脚注 {s['with_footnote']} / 有空行 {s['with_empty_rows']} / "
          f"有非网格横线 {s['with_partial_h']} / 有合并格 {s['merged_cell_tables']}")
    print()
    bad = [p for p in r['pages'] if p.get('kind') == 'grid' and p.get('status') != 'ok']
    if bad:
        print('失败明细：')
        for p in bad[:20]:
            print(f"  {p['file']} p{p['page']}#{p['cluster']} "
                  f"h={p['n_h']} v={p['n_v']} status={p['status']}")
    weird = [p for p in r['pages'] if p.get('kind') == 'grid' and p.get('status') == 'ok'
             and (p.get('empty_rows') or p.get('min_cols', 0) < 1)]
    if weird:
        print()
        print('可疑（有空行 / 列数为 0）：')
        for p in weird[:20]:
            print(f"  {p['file']} p{p['page']}#{p['cluster']} "
                  f"rows={p['rows']} cols={p['min_cols']}~{p['max_cols']} "
                  f"empty_rows={p['empty_rows']}")

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
        print(f"\n已写入：{args.out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
