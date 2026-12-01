# -*- coding: utf-8 -*-
"""分层核图：跨文件抽样，出对照图 + 审核判定表。

为什么叫"分层"
--------------
不是随机抽 20 张表，而是**每份文件都抽**。因为不同文件的版式差异很大
（三线表、填空单、并排多表、公式表），随机抽可能整份文件都没抽到。

抽样规则（确定性，可复现）
--------------------------
每份文件最多抽 3 张表，按优先级取：
    1. 第一张（覆盖"最常见的版式"）
    2. 行数最多的（覆盖"最复杂的情况"）
    3. 其余里按 sha 派生序号取一张（覆盖"随机情况"）

判定怎么给
----------
我**不能替人看图**。所以判定分两类：

- **客观判定**（脚本给）：依据审核结果和片段质量标记
    - `reject`：审核硬失败（顺序错 / 表头缺 / 脚注漏 / 来源错）
    - `ambiguous`：有质量标记（`label_only_no_value` / `empty_row_label` /
      `unit_row` / 公式表 / 疑似子表头）—— 内容可能对，但价值存疑
    - `accept`：审核通过且无质量标记
- **人工复核**（留空）：`human_verdict` 字段，等看图的���填
    `accept` / `reject` / `ambiguous` + 一句理由

输出
----
1. `核图-YYYYMMDD/` 目录下的 PNG
2. 一份 markdown 复核表（可直接打印或贴到评审记录里）
3. 一份 JSON（机器可读，便于统计"接受/拒绝/歧义"比例）

用法
----
    python scripts/stratified_review.py --src <官方原件> --fragments <json> --out-dir <目录>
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

from kb_forge.pdf_table_regions import extract_region_candidates  # noqa: E402
from kb_forge.pdf_three_line import extract_three_line  # noqa: E402
from kb_forge.shadow_fragments import build_shadow_fragments  # noqa: E402
from kb_forge.table_autoregion import clusters  # noqa: E402

PER_FILE = 3
ZOOM = 2.5


def _pick(regions: List[Dict[str, Any]], seed: str) -> List[int]:
    """确定性抽 3 张：第一张、**行数最大**、随机。

    原实现返回 `{0, n-1, h%n}` —— `n-1` 只是排序后的最后一张，
    和"行数最大"毫无关系。文档写着"第一、最大、随机"，
    实际从没按行数挑过，最大的表可能一次都没被看过。
    """
    n = len(regions)
    if n <= PER_FILE:
        return list(range(n))
    h = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    by_rows = max(range(n),
                  key=lambda i: (regions[i]['grid'].get('row_count') or 0, -i))
    return sorted({0, by_rows, h % n})


def _render(page, region: Dict[str, Any], out: Path) -> None:
    """在内存副本上画框，不修改原件。"""
    x0, y0, x1, y1 = region['bbox']
    page.draw_rect(pymupdf.Rect(x0, y0, x1, y1),
                   color=(0, 0, 1), width=1.2, dashes="[3 2] 0")
    for y in region['grid']['horizontal_rules']:
        page.draw_line((x0, y), (x1, y), color=(0, 0.6, 0), width=0.6)
    for v in region['grid'].get('vertical_rule_spans') or []:
        page.draw_line((v['x'], v['y_span'][0]), (v['x'], v['y_span'][1]),
                       color=(0, 0.6, 0), width=0.6)
    for v in region['grid'].get('column_bounds') or []:
        page.draw_line((v, y0), (v, y1), color=(0, 0.6, 0), width=0.6)
    for c in region['cells']:
        b = c['bbox']
        bound = c.get('footnote_bindings') or []
        color = (0.95, 0.45, 0) if bound else (0.85, 0, 0)
        page.draw_rect(pymupdf.Rect(*b), color=color, width=1.3 if bound else 0.7)
        page.insert_text((b[0] + 1.2, b[1] + 6), f"r{c['row']}c{c['column']}",
                         fontsize=4.8, color=(0.85, 0, 0))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM))
    out.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(out))


# 这些标记不是"价值存疑"，是**数据错**：对应关系已经丢了，必须 reject
HARD_FLAGS = {'merged_rows_suspected'}


def _verdict(rows: List[Dict[str, Any]], audit_by_loc: Dict[str, Dict[str, Any]],
             locator_of) -> Dict[str, Any]:
    """按**整张表的所有行**判定，不是只看第一行。

    原实现只取 `rows[0]` 的审核结果代表整表 —— 一张 15 行的表里
    14 行有问题、第 1 行正常，就会判 accept。复核 §8 指出过这点。
    """
    total = len(rows)
    if total == 0:
        return {'verdict': 'no_rows', 'reason': '整表不产数据行',
                'rows_total': 0, 'rows_audited': 0,
                'rows_failed': 0, 'rows_flagged': 0,
                'worst_locator': None}

    failed: List[str] = []
    unaudited: List[str] = []
    flagged: List[tuple] = []
    for f in rows:
        loc = locator_of(f)
        a = audit_by_loc.get(loc)
        if a is None:
            unaudited.append(loc)
            continue
        if not a.get('ok'):
            failed.append(loc)
        elif f.get('quality_flags'):
            flagged.append((loc, f['quality_flags']))

    audited = total - len(unaudited)
    # 缺审核不能默认通过（和 P1-1 同一条原则）
    hard = [(loc, fl) for loc, fl in flagged if set(fl) & HARD_FLAGS]
    if failed:
        v, reason = 'reject', f'{len(failed)}/{total} 行审核硬失败'
    elif hard:
        # 内容错（如行没切开导致对应关系丢失）→ reject，不是"存疑"
        v, reason = 'reject', f'{len(hard)}/{total} 行数据错：{sorted(set().union(*[set(f) for _l, f in hard]))}'
    elif unaudited:
        v, reason = 'ambiguous', f'{len(unaudited)}/{total} 行无审核记录'
    elif flagged:
        v, reason = 'ambiguous', f'{len(flagged)}/{total} 行有质量标记'
    else:
        v, reason = 'accept', f'{total} 行全部审核通过且无标记'

    worst = (failed or unaudited or [x[0] for x in flagged] or [locator_of(rows[0])])[0]
    return {'verdict': v, 'reason': reason,
            'rows_total': total, 'rows_audited': audited,
            'rows_failed': len(failed), 'rows_flagged': len(flagged),
            'worst_locator': worst}


def run(src: str, fragments: str, out_dir: str,
        audit_path: Optional[str] = None) -> Dict[str, Any]:
    frag_data = json.loads(Path(fragments).read_text(encoding='utf-8'))
    frag_by_loc: Dict[str, Dict[str, Any]] = {}
    for f in frag_data.get('fragments') or []:
        loc = f.get('locator')
        if loc and f['kind'] == 'table_row':
            frag_by_loc[loc] = f

    # 审核结果（v2）：显式传入优先，否则自动发现最新一份。
    #
    # 原实现硬编码 `片段审核v2-20261029.json` —— 文件改名后路径失效，
    # `audit_by_loc` 静默变空，于是全部判成"未审核"。
    # 不报错的空审核 = 又一个"检查没执行却看起来跑完了"。
    if audit_path:
        ap = Path(audit_path)
        if not ap.is_file():
            raise FileNotFoundError(f'审核文件不存在：{ap}')
    else:
        found = sorted(Path(fragments).parent.glob('片段审核v2-*.json'))
        if not found:
            raise FileNotFoundError(
                '找不到片段审核v2-*.json，无法判定；请用 --audit 指定')
        ap = found[-1]
    audit_by_loc: Dict[str, Dict[str, Any]] = {}
    a = json.loads(ap.read_text(encoding='utf-8'))
    for r in a.get('rows') or []:
        audit_by_loc[r['locator']] = r
    if not audit_by_loc:
        raise ValueError(f'审核文件里没有 rows：{ap}')

    out_root = Path(out_dir)
    samples: List[Dict[str, Any]] = []
    counts = {'accept': 0, 'reject': 0, 'ambiguous': 0}

    for pdf in sorted(Path(src).glob('*.pdf')):
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        doc = pymupdf.open(str(pdf))
        # 先收集本文件所有区域
        regions: List[Dict[str, Any]] = []
        for pno in range(doc.page_count):
            page = doc[pno]
            if page.rotation:
                continue
            for ci, c in enumerate(clusters(page)):
                rid = f'p{pno + 1}_{c.kind}_{ci}'
                try:
                    if c.kind == 'grid':
                        cfg = {
                            'schema_version': 'pdf-table-regions-v1',
                            'config_id': 'rev', 'source_sha256': sha,
                            'pdf_page': pno + 1,
                            'page_size': [round(page.rect.width, 2),
                                          round(page.rect.height, 2)],
                            'regions': [{'id': rid,
                                         'label': f'第{pno + 1}页 表{ci + 1}',
                                         'bbox': c.bbox,
                                         'strategy': 'explicit_grid_candidate'}],
                        }
                        reg = extract_region_candidates(str(pdf), cfg)['regions'][0]
                    else:
                        reg = extract_three_line(page, tuple(c.bbox), c.h_rules,
                                                 region_id=rid,
                                                 label=f'第{pno + 1}页 表{ci + 1}')
                except Exception:
                    continue
                if not reg['grid']['established']:
                    continue
                reg['source_page'] = pno + 1
                regions.append(reg)
        if not regions:
            doc.close()
            continue

        regions.sort(key=lambda r: (r['source_page'], r['id']))
        for idx in _pick(regions, f'{pdf.name}:{len(regions)}'):
            reg = regions[idx]
            pno = reg['source_page']
            page = doc[pno - 1]
            # 重新打开一份干净页面画框（避免多次渲染叠加）
            doc2 = pymupdf.open(str(pdf))
            page2 = doc2[pno - 1]
            img = out_root / f"{sha[:8]}-p{pno}-{reg['id']}.png"
            _render(page2, reg, img)
            doc2.close()

            cand = {'schema_version': 'pdf-table-regions-v1', 'config_id': 'rev',
                    'pdf_page': pno, 'regions': [reg]}
            fr = build_shadow_fragments(cand, doc_id=sha[:12])
            rows = [f for f in fr['fragments'] if f['kind'] == 'table_row']

            def _loc(f, _pno=pno, _rid=reg['id']):
                return f'{sha[:8]}:p{_pno}:{_rid}:r{f["row"]}'

            v = _verdict(rows, audit_by_loc, _loc)
            # 展示用：取"最差的那一行"（失败/未审/有标记），不是第一行。
            # 只贴第一行会让复核人以为整表都长这样。
            worst = v['worst_locator']
            frag = frag_by_loc.get(worst or '', rows[0] if rows else {})
            row_audit = audit_by_loc.get(worst or '', {})
            first_loc = worst
            counts[v['verdict']] += 1
            samples.append({
                'file': pdf.name, 'page': pno, 'region_id': reg['id'],
                'kind': reg['strategy'],
                'rows': reg['grid']['row_count'],
                'cols': max((d['column_count'] for d in
                             reg['grid']['row_column_bounds']), default=0),
                'image': img.name,
                'sample_locator': first_loc,
                'sample_text': (frag.get('text') or '')[:80],
                'quality_flags': frag.get('quality_flags') or [],
                'audit_ok': row_audit.get('ok'),
                'rows_total': v['rows_total'],
                'rows_audited': v['rows_audited'],
                'rows_failed': v['rows_failed'],
                'rows_flagged': v['rows_flagged'],
                'verdict': v['verdict'], 'reason': v['reason'],
                'human_verdict': '', 'human_note': '',
            })
        doc.close()

    # markdown 复核表
    lines = ['# 分层核图复核表', '',
             f'抽样：每份文件最多 {PER_FILE} 张（第一张 / **行数最大** / 随机各一）',
             f'样本数：{len(samples)}', '',
             '## 客观判定统计', '',
             f'| 接受 | 拒绝 | 歧义 |', '|---|---|---|',
             f"| {counts['accept']} | {counts['reject']} | {counts['ambiguous']} |", '',
             '## 逐条', '',
             '| # | 文件 | 页 | 区域 | 行×列 | 图 | 客观判定 | 依据 | 最差行片段 | 人工复核 |',
             '|---|---|---|---|---|---|---|---|---|---|']
    for i, s in enumerate(samples, 1):
        lines.append(
            f"| {i} | {s['file'][:16]} | {s['page']} | {s['region_id']} | "
            f"{s['rows']}×{s['cols']} | `{s['image']}` | **{s['verdict']}** | "
            f"{s['reason']}（{s['rows_audited']}/{s['rows_total']} 行有审核） | "
            f"{s['sample_text'][:40]} | （待填） |")
    lines += ['', '## 人工复核怎么填', '',
              '看 `image` 对应的 PNG，对照片段样例，在「人工复核」列写：',
              '- `accept` —— 格子边界、文字归属都对',
              '- `reject` —— 有错（写明哪一格错在哪）',
              '- `ambiguous` —— 内容对但价值存疑（如单位行、占位符行）', '',
              '**客观判定只是筛子，不能替代人眼。**']
    md = out_root / '复核表.md'
    out_root.mkdir(parents=True, exist_ok=True)
    md.write_text('\n'.join(lines), encoding='utf-8')

    return {'samples': len(samples), 'counts': counts,
            'markdown': str(md), 'rows': samples}


def main() -> int:
    ap = argparse.ArgumentParser(description='分层核图')
    ap.add_argument('--src', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--audit', help='片段审核 v2 JSON（不传则自动找最新一份）')
    ap.add_argument('--out')
    args = ap.parse_args()

    r = run(args.src, args.fragments, args.out_dir, args.audit)
    print(f"抽样 {r['samples']} 张表")
    c = r['counts']
    print(f"客观判定：接受 {c['accept']} / 拒绝 {c['reject']} / 歧义 {c['ambiguous']}")
    print(f"复核表：{r['markdown']}")
    print(f"图片目录：{args.out_dir}")

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"已写入：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
