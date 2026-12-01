# -*- coding: utf-8 -*-
"""导出区域表格候选 + 影子知识片段（DS-01 / 影子片段）。

一次产出两份文件，因为它们是同一条链的上下游：

    区域配置 → 候选（网格/单元格/脚注绑定）→ 影子片段（可检索，待审）

两条硬规则
----------
1. **不覆盖已有文件**。旧产物是复核依据，重跑要换文件名。
2. **不入库**。影子片段只写 JSON，不碰 ChromaDB / kb_v5。
   片段上 `ingested=false`、`activation_allowed=false` 是恒定的。

用法
----
    python scripts/export_table_shadow.py \
      --pdf <原件> --config <区域配置> \
      --out-candidates cand.json --out-fragments frag.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.pdf_table_regions import (  # noqa: E402
    extract_region_candidates,
    load_region_config,
    write_candidates,
)
from kb_forge.shadow_fragments import write_shadow_fragments  # noqa: E402


def _export_auto(pdf: str, pages: Optional[List[int]], *,
                 out_candidates: Path, out_fragments: Path) -> int:
    """自动推导区域，不需要手写配置。

    只处理能建网格的区域：
      - `grid` 类型走竖线建格（pdf_table_regions）
      - `horizontal_only` 类型走空白推断列（pdf_three_line）
    """
    import hashlib

    import pymupdf

    from kb_forge.pdf_three_line import extract_three_line
    from kb_forge.table_autoregion import clusters

    src = Path(pdf)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    doc = pymupdf.open(str(src))

    regions_out: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for pno in range(doc.page_count):
        if pages and (pno + 1) not in pages:
            continue
        page = doc[pno]
        if page.rotation:
            skipped.append({'page': pno + 1, 'reason': 'rotation_not_supported'})
            continue
        cl = clusters(page)
        for ci, c in enumerate(cl):
            rid = f'p{pno + 1}_{c.kind}_{ci}'
            # 自动区域没有人工标题，用"第 N 页 表 M"占位，
            # 免得摘要片段以 `p8_horizontal_only_0。` 这种内部 id 开头
            lbl = f'第{pno + 1}页 表{ci + 1}'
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
                reg = extract_region_candidates(str(src), cfg)['regions'][0]
            else:
                reg = extract_three_line(page, tuple(c.bbox), c.h_rules,
                                         region_id=rid, label=lbl)
            if not reg['grid']['established']:
                skipped.append({'page': pno + 1, 'region': rid,
                                'reason': 'grid_not_established',
                                'kind': c.kind, 'bbox': c.bbox})
                continue
            reg['source_file'] = src.name
            regions_out.append(reg)
    doc.close()

    if out_candidates.exists():
        print(f"输出已存在，拒绝覆盖：{out_candidates}", file=sys.stderr)
        return 2
    cand = {
        'schema_version': 'pdf-table-regions-v1',
        'config_id': f'auto-{src.stem}',
        'detector': 'auto_region',
        'note': '区域由 table_autoregion 自动推导，坐标不是人工校准的。',
        'source_verification': {'sha256': sha, 'file': src.name},
        'pdf_page': None,
        'regions': regions_out,
        'skipped': skipped,
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
        'automatic_activation_allowed': False,
    }
    out_candidates.parent.mkdir(parents=True, exist_ok=True)
    out_candidates.write_text(json.dumps(cand, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    frag = write_shadow_fragments(cand, out_fragments)
    print(f"候选：{out_candidates}")
    print(f"  区域 {len(regions_out)} 个，跳过 {len(skipped)} 个")
    print(f"片段：{out_fragments}")
    print(f"  共 {frag['fragment_count']} 条"
          f"（行 {frag['by_kind']['table_row']} / 概要 {frag['by_kind']['table_summary']}）")
    print("  状态：pending，未入库（ingested=false）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="导出表格候选与影子片段（不入库）")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--config", help="区域配置；给了 --auto 时可省略")
    ap.add_argument("--auto", action="store_true",
                    help="自动推导区域（不需要手写配置）")
    ap.add_argument("--pages", help="只处理这些页，逗号分隔")
    ap.add_argument("--out-candidates", required=True)
    ap.add_argument("--out-fragments", required=True)
    ap.add_argument("--region", action="append", default=None,
                    help="只处理指定 region，可重复；不传则全部")
    args = ap.parse_args()

    cand_path = Path(args.out_candidates)
    frag_path = Path(args.out_fragments)
    for p in (cand_path, frag_path):
        if p.exists():
            print(f"输出已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2

    if args.auto:
        pages = [int(x) for x in args.pages.split(",")] if args.pages else None
        return _export_auto(args.pdf, pages,
                            out_candidates=cand_path,
                            out_fragments=frag_path)

    if not args.config:
        raise SystemExit("需要 --config，或者加 --auto 自动推导区域")

    cfg = load_region_config(args.config)
    cand = write_candidates(args.pdf, cfg, cand_path, region_ids=args.region)
    frag = write_shadow_fragments(cand, frag_path)

    print(f"候选：{cand_path}")
    for r in cand["regions"]:
        s = r["footnote_binding_summary"]
        print(f"  {r['id']}: {r['grid']['row_count']} 行 / {len(r['cells'])} 格，"
              f"脚注 {s['footnote_entries']} 条"
              f"（绑格 {s['bound_to_cell']} / 整表 {s['bound_to_table']}）")
    print(f"片段：{frag_path}")
    print(f"  共 {frag['fragment_count']} 条 "
          f"（行 {frag['by_kind']['table_row']} / 概要 {frag['by_kind']['table_summary']}）")
    print("  状态：pending，未入库（ingested=false）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
