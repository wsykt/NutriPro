# -*- coding: utf-8 -*-
"""全语料影子片段导出 + 定位映射审核（不入库）。

为什么要一次导出全部
--------------------
前面每份标准都是单页验证。用户要的第 3 步是「影子片段带来源位置 → 审核定位映射 → 再评测」，
所以先把全语料一次跑完，拿到完整的片段集合和审核报告，再谈评测。

定位映射是什么、为什么要审
--------------------------
每个片段都要能回答"你这句话来自哪"。所以每个片段带一个 locator：

    原件sha256前8位:p页码:区域id:r行号

光有字符串不算数 —— 必须能**验证它指的位置真的放着这些字**。所以导出时顺带做三项检查：

    A. 页码在原件页数内
    B. 区域 bbox 落在页面内
    C. 片段的标签和值，确实出现在该行单元格 bbox 里的字符中

C 是最关键的一项：它证明"定位 → 文字"这条路是通的，而不是只记了个页码。
查不过的片段打 `locator_audit.ok = false`，仍然输出（不丢），但单独统计。

用法
----
    python scripts/export_corpus_shadow.py --src <官方原件目录> \
        --out-fragments frag.json --out-audit audit.json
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
    _chars_in_bbox,
    extract_region_candidates,
)
from kb_forge.pdf_three_line import extract_three_line  # noqa: E402
from kb_forge.shadow_fragments import build_shadow_fragments  # noqa: E402
from kb_forge.table_autoregion import clusters  # noqa: E402

RE_WS = re.compile(r'\s+')


def _norm(s: str) -> str:
    """比对用：去掉所有空白。

    片段文本里的换行/空格来自排版，和 PDF 字符流不一定一致，
    比字面会把本来对的判成错的。
    """
    return RE_WS.sub('', s or '')


def make_locator(doc_sha: str, page: int, region_id: str, row: int) -> str:
    return f'{doc_sha[:8]}:p{page}:{region_id}:r{row}'


def _cells_text_in(page, boxes: List[List[float]]) -> str:
    """把若干 bbox 里的字符按位置拼起来，用于核对片段文字。

    **必须复用 `_chars_in_bbox`，不能自己写一套判定。**
    第一版用的是字符 bbox 左上角，而模块内用的是**中心点** ——
    `/` `(` 这类高 bbox 的字符两者差很多，于是审核把所有行都判成"字找不到"，
    通过率 0%。口径不一致会让审核本身变成假警报。
    """
    got: List[Tuple[float, float, str]] = []
    for bx in boxes:
        # 把 bbox 收缩 1.01pt，抵消 `_chars_in_bbox` 内建的 ±1 容差。
        # 落格用的是严格不等号（`bounds[j] <= cx < bounds[j+1]`），
        # 带容差的取字会把"压线的字"算进相邻格，审核就会误报。
        shrunk = (bx[0] + 1.01, bx[1] + 1.01, bx[2] - 1.01, bx[3] - 1.01)
        if shrunk[0] >= shrunk[2] or shrunk[1] >= shrunk[3]:
            continue
        for ch in _chars_in_bbox(page, shrunk):
            got.append((round(ch['origin'][1], 1), ch['bbox'][0], ch['char']))
    got.sort()
    return ''.join(c for _y, _x, c in got)


def audit_region(doc, page_no: int, region: Dict[str, Any],
                 doc_sha: str) -> Dict[str, Any]:
    """对一张表的每个数据行做定位审核。返回 {row: 检查结果}。"""
    out: Dict[int, Dict[str, Any]] = {}
    if page_no < 1 or page_no > doc.page_count:
        return out
    page = doc[page_no - 1]
    pw, ph = page.rect.width, page.rect.height
    bx = region['bbox']
    bbox_in_page = (0 <= bx[0] < bx[2] <= pw + 1 and 0 <= bx[1] < bx[3] <= ph + 1)

    by_row: Dict[int, List[Dict[str, Any]]] = {}
    for c in region['cells']:
        by_row.setdefault(c['row'], []).append(c)

    for r, cells in by_row.items():
        checks = {'page_in_range': True, 'bbox_in_page': bbox_in_page}
        # 逐个 cell 做**多重集相等**核对：
        #   单元格声称的字 == 它 bbox 里实际存在的字（不多不少）
        #
        # 为什么不用"字在不在"那种弱检查：
        # 弱检查只要求每个字在整行文字里出现过，顺序/归属全不查 ——
        # 实测它 100% 通过，等于没验。多重集相等能抓住
        # "字符被分到相邻格"、"bbox 和文字错位"这类真问题。
        bad = []
        for c in cells:
            claimed = _norm(c.get('presented_text') or '')
            actual = _norm(_cells_text_in(page, [c['bbox']]))
            if sorted(claimed) != sorted(actual):
                bad.append({
                    'cell': f"r{c['row']}c{c['column']}",
                    'claimed': claimed[:40],
                    'actual': actual[:40],
                    'claimed_len': len(claimed),
                    'actual_len': len(actual),
                })
        checks['cells_text_exact'] = not bad
        out[r] = {'ok': all(checks.values()), 'checks': checks,
                  'mismatched_cells': bad[:3]}
    return out


def collect_document(pdf: Path) -> Dict[str, Any]:
    """跑一份 PDF，返回候选 + 片段 + 审核。"""
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    doc = pymupdf.open(str(pdf))
    regions: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for pno in range(doc.page_count):
        page = doc[pno]
        if page.rotation:
            skipped.append({'page': pno + 1, 'reason': 'rotation_not_supported'})
            continue
        cl = clusters(page)
        for ci, c in enumerate(cl):
            rid = f'p{pno + 1}_{c.kind}_{ci}'
            lbl = f'第{pno + 1}页 表{ci + 1}'
            try:
                if c.kind == 'grid':
                    cfg = {
                        'schema_version': 'pdf-table-regions-v1',
                        'config_id': f'auto-{pno + 1}-{ci}',
                        'source_sha256': sha,
                        'pdf_page': pno + 1,
                        'page_size': [round(page.rect.width, 2),
                                      round(page.rect.height, 2)],
                        'regions': [{'id': rid, 'label': lbl, 'bbox': c.bbox,
                                     'strategy': 'explicit_grid_candidate'}],
                    }
                    reg = extract_region_candidates(str(pdf), cfg)['regions'][0]
                else:
                    reg = extract_three_line(page, tuple(c.bbox), c.h_rules,
                                             region_id=rid, label=lbl)
            except Exception as exc:
                skipped.append({'page': pno + 1, 'region': rid,
                                'reason': 'extract_error', 'error': str(exc)[:120]})
                continue
            if not reg['grid']['established']:
                skipped.append({'page': pno + 1, 'region': rid,
                                'reason': 'grid_not_established',
                                'kind': c.kind, 'bbox': c.bbox})
                continue
            reg['source_page'] = pno + 1
            regions.append(reg)
    doc.close()

    candidates = {
        'schema_version': 'pdf-table-regions-v1',
        'config_id': f'auto-{pdf.stem}',
        'detector': 'auto_region',
        'note': '区域自动推导，坐标非人工校准。',
        'source_verification': {'sha256': sha, 'file': pdf.name},
        'pdf_page': None,
        'regions': regions,
        'skipped': skipped,
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
        'automatic_activation_allowed': False,
    }
    return {'sha256': sha, 'name': pdf.name, 'candidates': candidates,
            'regions': regions, 'skipped': skipped}


def run(src: str) -> Dict[str, Any]:
    root = Path(src)
    pdfs = sorted(root.glob('*.pdf'))

    fragments: List[Dict[str, Any]] = []
    audit_rows: List[Dict[str, Any]] = []
    per_file: List[Dict[str, Any]] = []
    skipped_all: List[Dict[str, Any]] = []

    for pdf in pdfs:
        got = collect_document(pdf)
        sha = got['sha256']
        doc = pymupdf.open(str(pdf))
        # 逐区域审核，把结果挂到片段上
        row_audit: Dict[Tuple[str, int], Dict[str, Any]] = {}
        for reg in got['regions']:
            a = audit_region(doc, reg['source_page'], reg, sha)
            for r, res in a.items():
                row_audit[(reg['id'], r)] = res
        doc.close()

        frag = build_shadow_fragments(got['candidates'], doc_id=sha[:12])
        for f in frag['fragments']:
            page = f['source_ref']['pdf_page']
            f['source_file'] = got['name']
            if f['kind'] == 'table_row':
                res = row_audit.get((f['region_id'], f['row']),
                                    {'ok': False,
                                     'checks': {'audit_missing': True}})
                f['locator'] = make_locator(sha, page, f['region_id'], f['row'])
                f['locator_audit'] = res
                audit_rows.append({
                    'locator': f['locator'], 'file': got['name'],
                    'page': page, 'region_id': f['region_id'],
                    'row': f['row'], 'text': f['text'][:60],
                    'ok': res['ok'], 'checks': res['checks'],
                    'mismatched_cells': res.get('mismatched_cells') or [],
                })
            else:
                # 概要片段的行号用 -1，表示"整表"而不是某一行
                f['locator'] = make_locator(sha, page, f['region_id'], -1)
            fragments.append(f)

        per_file.append({
            'file': got['name'], 'sha256': sha,
            'regions': len(got['regions']),
            'skipped': len(got['skipped']),
            'fragments': frag['fragment_count'],
            'rows': frag['by_kind']['table_row'],
            'summaries': frag['by_kind']['table_summary'],
        })
        for s in got['skipped']:
            skipped_all.append({'file': got['name'], **s})

    ok = sum(1 for a in audit_rows if a['ok'])
    return {
        'src': src,
        'generated_for': 'shadow-fragments（未入库，review_status=pending）',
        'files': len(pdfs),
        'per_file': per_file,
        'table_row_fragments': sum(1 for f in fragments if f['kind'] == 'table_row'),
        'table_summary_fragments': sum(1 for f in fragments
                                       if f['kind'] == 'table_summary'),
        'audit': {
            'checked': len(audit_rows),
            'ok': ok,
            'failed': len(audit_rows) - ok,
            'pass_rate': round(ok / len(audit_rows), 4) if audit_rows else 0.0,
            'rows': audit_rows,
        },
        'skipped': skipped_all,
        'fragments': fragments,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='全语料影子片段导出 + 定位审核')
    ap.add_argument('--src', required=True)
    ap.add_argument('--out-fragments', required=True)
    ap.add_argument('--out-audit', required=True)
    args = ap.parse_args()

    r = run(args.src)
    print(f"文件 {r['files']} 份")
    print(f"行片段 {r['table_row_fragments']} 条")
    a = r['audit']
    print(f"定位审核：{a['checked']} 条，通过 {a['ok']}，"
          f"失败 {a['failed']}（通过率 {a['pass_rate']:.1%}）")
    print(f"跳过区域 {len(r['skipped'])} 个")
    print()
    print('逐文件：')
    for f in r['per_file']:
        print(f"  {f['file'][:28]:30s} 区域 {f['regions']:3d} 跳过 {f['skipped']:2d} "
              f"行片段 {f['rows']:4d}")

    frag_path = Path(args.out_fragments)
    audit_path = Path(args.out_audit)
    for p in (frag_path, audit_path):
        if p.exists():
            print(f"输出已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
    frag_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    frag_path.write_text(json.dumps(
        {'schema_version': 'shadow-kb-fragments-v1',
         'note': '全语料自动区域派生，未人工复核，不得直接用于对外数字答复。',
         'ingested': False, 'activation_allowed': False,
         'fragment_count': len(r['fragments']),
         'fragments': r['fragments']},
        ensure_ascii=False, indent=2), encoding='utf-8')
    audit_path.write_text(json.dumps(
        {'audit': r['audit'], 'per_file': r['per_file'],
         'skipped': r['skipped']},
        ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"\n片段：{frag_path}")
    print(f"审核：{audit_path}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
