# -*- coding: utf-8 -*-
"""渲染对照图（DS-01 验收项）。

为什么需要
----------
前几轮验证的都是"提取结果内部一致"：表3 是 10×2、食物行文本顺序对、单位在标题里。

但这**不能证明提取结果和原件一致**。可能整套格子整体偏移了一格，
内部看着很整齐，实际全错位。

这个脚本把网格画回原页渲染图，人一眼就能看出对不对。

只画不改
--------
在内存副本上画框，**不修改原件**。输出是 PNG，不是新的 PDF。

画什么
------
- 蓝色：区域 bbox（人工圈的范围）
- 红色：每个 cell 的 bbox
- 绿色：每条横线 / 竖线（网格依据）
- 橙色：**被脚注绑定的 cell**，右上角标出标记字母（如 `a`）
- 紫色：脚注格，左侧标出该脚注的绑定级别（`cell` / `table`）
- 角落标注 `r{row}c{col}`，方便对着 JSON 核

橙色/紫色只画"关系"，不表示结论 —— 绑定本身是启发式，仍是待审状态。

用法
----
    python scripts/render_table_overlay.py \
      --pdf <原件> --page 8 --config <配置> --region table3 --out overlay.png
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymupdf  # noqa: E402

from kb_forge.pdf_table_regions import (  # noqa: E402
    extract_region_candidates,
    load_region_config,
)


def render(pdf_path: str, page_no: int, config: dict, region_id: str,
           output: str, zoom: float = 2.5) -> dict:
    """渲染并画网格。**不修改原件**。"""
    result = extract_region_candidates(pdf_path, config, region_ids=[region_id])
    region = result["regions"][0]

    doc = pymupdf.open(pdf_path)
    page = doc[page_no - 1]

    # 区域 bbox（蓝）
    rx0, ry0, rx1, ry1 = region["bbox"]
    page.draw_rect(pymupdf.Rect(rx0, ry0, rx1, ry1),
                   color=(0, 0, 1), width=1.2, dashes="[3 2] 0")

    # 网格线（绿）：实际用来建格的横线/竖线
    for y in region["grid"]["horizontal_rules"]:
        page.draw_line((rx0, y), (rx1, y), color=(0, 0.6, 0), width=0.6)
    for v in region["grid"]["vertical_rule_spans"]:
        page.draw_line((v["x"], v["y_span"][0]), (v["x"], v["y_span"][1]),
                       color=(0, 0.6, 0), width=0.6)

    # 每个 cell（红）+ 编号
    for cell in region["cells"]:
        x0, y0, x1, y1 = cell["bbox"]
        bound = cell.get("footnote_bindings") or []
        color = (0.95, 0.45, 0) if bound else (0.85, 0, 0)
        page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), color=color,
                       width=1.4 if bound else 0.8)
        label = f"r{cell['row']}c{cell['column']}"
        # 编号放左上角，字号小一点，避免挡住原文
        page.insert_text((x0 + 1.5, y0 + 7), label, fontsize=5.5,
                         color=(0.85, 0, 0))
        if bound:
            # 右上角标出绑到这一格的脚注标记，复核时能直接对上原文上标
            marks = "/".join(b["marker"] for b in bound)
            page.insert_text((x1 - 6 - 4 * len(marks), y0 + 7), marks,
                             fontsize=5.5, color=(0.95, 0.45, 0))

    # 脚注格（紫）：标出每条脚注的绑定级别
    for f in region.get("footnote_bindings") or []:
        for cell in region["cells"]:
            if f"r{cell['row']}c{cell['column']}" != f["footnote_cell"]:
                continue
            x0, y0, x1, y1 = cell["bbox"]
            page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), color=(0.5, 0, 0.7), width=1.0)
            tag = f"{f['marker']}→{f['binding_level']}"
            page.insert_text((x0 + 1.5, y1 - 2), tag, fontsize=5.0,
                             color=(0.5, 0, 0.7))
            break

    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    pix.save(output)
    doc.close()

    return {
        "output": str(output),
        "region": region_id,
        "cells": len(region["cells"]),
        "rows": region["grid"]["row_count"],
        "size_px": [pix.width, pix.height],
        "zoom": zoom,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="渲染网格对照图（只读）")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--page", type=int, required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--region", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--zoom", type=float, default=2.5)
    args = ap.parse_args()

    cfg = load_region_config(args.config)
    info = render(args.pdf, args.page, cfg, args.region, args.out, args.zoom)
    print(f"已输出：{info['output']}")
    print(f"区域 {info['region']}：{info['rows']} 行 × {info['cells']} 格")
    print(f"图像尺寸：{info['size_px'][0]}×{info['size_px'][1]} px（{info['zoom']}x）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
