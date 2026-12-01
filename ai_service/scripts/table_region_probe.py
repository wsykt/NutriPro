# -*- coding: utf-8 -*-
"""表格区域分段探测（只读分析，不改数据、不入库）。

背景
----
`page.find_tables()` 在 TCNSS 012-2021 第 8 页把**两张表 + 脚注**框成了一个：

    bbox=(61, 137, 476, 696)  13 行 3 列

实际版面是：

    y=106~386   表2「能量及营养素为基础的营养配餐目标」
    y=386~402   脚注 注1、注2
    y=422~440   脚注 a、b      ← 被当成表格数据行
    y=495~696   表3「膳食食物量为基础的营养配餐目标」

所以"漏表"其实是"合并"：第二张表被并进第一张，脚注被当成数据行。

这个脚本做三件事
----------------
1. **保留原始检测结果** —— 原样记录 `find_tables()` 输出，不覆盖
2. **按横线分段** —— 用横向线 y 坐标聚类，间隔过大就断开
3. **按网格边界分配文字** —— 每个 word 用 bbox 中心点落格，**保留原字符坐标**

不做的事
--------
- 不写数据库
- 不替换任何已有文件
- **不用补空格拼出"看起来完整"的表** —— 落不进网格的字符单独列出来

最后一条很重要：把缺失的单元格用空格填满，会让表看起来完整，
但读的人不知道哪些格子原本是空的、哪些是我们猜的。
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pymupdf

# 横线聚类阈值：正常行高约 18pt，跨段间隔 36pt+
ROW_GAP_SPLIT = 26.0
# 横线最短跨度（过滤掉短装饰线）
MIN_HLINE_SPAN = 40.0
# 竖线判定
VLINE_TOL = 1.5


def collect_rules(page) -> Tuple[List[float], List[float], List[Tuple[float, float, float, float]]]:
    """提取横线、竖线的坐标。

    @return (横向 y 列表, 竖向 x 列表, 原始线对象列表)
    """
    h_ys: List[float] = []
    v_xs: List[float] = []
    raw: List[Tuple[float, float, float, float]] = []
    v_raw: List[Tuple[float, float, float]] = []

    for d in page.get_drawings():
        for it in d["items"]:
            if it[0] != "l":
                continue
            a, b = it[1], it[2]
            if abs(a.y - b.y) < VLINE_TOL and abs(a.x - b.x) >= MIN_HLINE_SPAN:
                h_ys.append(round((a.y + b.y) / 2, 1))
                raw.append((round(min(a.x, b.x), 1), round((a.y + b.y) / 2, 1),
                            round(max(a.x, b.x), 1), round((a.y + b.y) / 2, 1)))
            elif abs(a.x - b.x) < VLINE_TOL and abs(a.y - b.y) >= 8:
                vx = round((a.x + b.x) / 2, 1)
                v_xs.append(vx)
                v_raw.append((vx, round(min(a.y, b.y), 1), round(max(a.y, b.y), 1)))

    # 竖线去重：粗边框有时被画成两条相距 15-20pt 的线（实测 198.4 / 216.5）。
    # 不去重的话，一列会被切成两列，整表错位。
    v_sorted = sorted(set(v_xs))
    v_merged: List[float] = []
    for x in v_sorted:
        if v_merged and x - v_merged[-1] < 5.0:
            continue          # 视为同一条，保留前一条
        v_merged.append(x)

    return sorted(set(h_ys)), v_merged, raw, v_raw


def segment_by_hline(h_ys: List[float]) -> List[Tuple[float, float]]:
    """按横向线聚类分段。

    间距 <= ROW_GAP_SPLIT 视为同一张表的行线；超过就断开。

    为什么用 26：实测这张表的行高是 18.0-18.1，
    而表2 的脚注到表3 表头之间是 36.1。取中间值能稳定分开。
    """
    if not h_ys:
        return []
    segs: List[Tuple[float, float]] = []
    start = h_ys[0]
    prev = h_ys[0]
    for y in h_ys[1:]:
        if y - prev > ROW_GAP_SPLIT:
            segs.append((start, prev))
            start = y
        prev = y
    segs.append((start, prev))
    return segs


def assign_words(page, segs: List[Tuple[float, float]], v_xs: List[float]) -> List[Dict[str, Any]]:
    """把文字按 bbox 中心点分配到分段。

    **保留原字符坐标**（x0/y0/x1/y1），不重新排版。
    """
    words = page.get_text("words")  # (x0,y0,x1,y1,text,block,line,word_no)
    out: List[Dict[str, Any]] = []

    for x0, y0, x1, y1, text, bno, lno, wno in words:
        cy = (y0 + y1) / 2
        cx = (x0 + x1) / 2
        idx = None
        for i, (top, bottom) in enumerate(segs):
            if top - 2 <= cy <= bottom + 2:
                idx = i
                break
        # 落在网格之外的文字也记录，标 unassigned
        out.append({
            "text": text,
            "bbox": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
            "center": [round(cx, 1), round(cy, 1)],
            "segment": idx,
            "block": bno, "line": lno, "word_no": wno,
        })
    return out


ROW_Y_TOL = 3.0


def group_rows(items: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """段内按 y 聚成行。

    **用容差而不是 round**：实测同一行的标签和数值 y 会差 0.7pt
    （`碳水化合物供能比/%` y=232.8，`50~65` y=233.5）。
    round 会把它们分到两行，看起来就像"少了半行"。

    容差取 3.0：相邻行间距是 18pt，不会误合。
    """
    if not items:
        return []
    items = sorted(items, key=lambda w: w["center"][1])
    rows: List[List[Dict[str, Any]]] = []
    cur = [items[0]]
    for it in items[1:]:
        if it["center"][1] - cur[-1]["center"][1] <= ROW_Y_TOL:
            cur.append(it)
        else:
            rows.append(sorted(cur, key=lambda w: w["center"][0]))
            cur = [it]
    rows.append(sorted(cur, key=lambda w: w["center"][0]))
    return rows


def merge_cell_words(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把同一单元格内被拆开的 word 合回去。

    实测：`12.5` 被 PDF 拆成 `12.` 和 `5` 两个 word，
    `1.4` 拆成 `1.` 和 `4`。不合并的话，一格会变成两格，整行就错列了。

    判定依据是**几何**：前一个 word 的右边界和后一个的左边界几乎相接（<= 2pt）。
    不做"按内容猜"（比如看到 `12.` 就补 `5`）—— 那是猜，不是提取。
    """
    if not words:
        return []
    out = [dict(words[0])]
    for w in words[1:]:
        prev = out[-1]
        gap = w["bbox"][0] - prev["bbox"][2]
        if gap <= 2.0:
            prev["text"] = prev["text"] + w["text"]
            prev["bbox"] = [prev["bbox"][0], min(prev["bbox"][1], w["bbox"][1]),
                            w["bbox"][2], max(prev["bbox"][3], w["bbox"][3])]
            prev["center"] = [round((prev["bbox"][0] + prev["bbox"][2]) / 2, 1),
                              round((prev["bbox"][1] + prev["bbox"][3]) / 2, 1)]
            prev.setdefault("merged_from", []).append(w["text"])
        else:
            out.append(dict(w))
    return out


def assign_columns(cells: List[Dict[str, Any]], v_xs: List[float],
                   left: float, right: float) -> List[Dict[str, Any]]:
    """按竖线把单元格分配到列。

    只用落在 [left, right] 范围内的竖线做边界。
    没有竖线时退化为"按 x 排序"，但会标记 `col_source=order`
    —— 让人知道这一列的位置不是几何确定的。
    """
    bounds = [x for x in v_xs if left - 2 <= x <= right + 2]
    if len(bounds) >= 2:
        def col_of(x: float) -> int:
            for i in range(len(bounds) - 1):
                if bounds[i] <= x < bounds[i + 1]:
                    return i
            return len(bounds) - 2 if x >= bounds[-1] else 0

        for c in cells:
            c0 = col_of(c["bbox"][0])
            c1 = col_of(c["bbox"][2])
            c["col"] = col_of(c["x"])
            # **跨列检测**：表头常常是合并单元格（`配餐目标` 跨 3 列，
            # `能量及营养素` 跨 2 列）。按中心点硬塞进某一列会让表头错位，
            # 看起来像"列标题对不上数据"。
            #
            # 这里只**标记**它跨了几列，不猜它该放哪 ——
            # 合并单元格的位置需要人看原图确认。
            if c1 > c0:
                c["col"] = c0
                c["span"] = c1 - c0 + 1
                c["merged_cell"] = True
        return cells
    for i, c in enumerate(cells):
        c["col"] = i
        c["col_source"] = "order"
    return cells


def probe(pdf_path: str, page_no: int) -> Dict[str, Any]:
    """探测一页。page_no 从 1 开始。"""
    doc = pymupdf.open(pdf_path)
    page = doc[page_no - 1]

    # 1) 原始检测结果 —— **原样保留**
    original: Dict[str, Any] = {"page": page_no, "size": [round(page.rect.width), round(page.rect.height)]}
    try:
        tabs = page.find_tables()
        original["find_tables"] = [
            {"bbox": [round(v, 1) for v in t.bbox],
             "rows": t.row_count, "cols": t.col_count,
             "data": t.extract()}
            for t in tabs.tables
        ]
    except Exception as e:  # noqa: BLE001
        original["find_tables_error"] = str(e)

    # 2) 规则线
    h_ys, v_xs, raw_h, raw_v = collect_rules(page)
    segs = segment_by_hline(h_ys)

    # 3) 文字分配
    assigned = assign_words(page, segs, v_xs)

    # 每段的左右边界用**横线端点**确定，不用文字 bbox。
    # 文字的 bbox 只覆盖到有字的地方，表格边框线可能比文字宽
    # （实测表2 边框到 x=524.2，但最右的字只到 476.3）。
    seg_bounds: Dict[int, Tuple[float, float]] = {}
    seg_vlines: Dict[int, List[float]] = {}
    for i, (top, bottom) in enumerate(segs):
        xs = [(r[0], r[2]) for r in raw_h if top - 2 <= r[1] <= bottom + 2]
        if xs:
            seg_bounds[i] = (min(a for a, _ in xs), max(b for _, b in xs))
        # 只保留 y 范围和本段重叠的竖线。
        # 实测 `198.4` 属于表3 的左边界，但它落在表2 的 x 范围内，
        # 不过滤的话表2 会多出一列，整表错位。
        seg_vlines[i] = sorted({
            vx for vx, y0, y1 in raw_v
            if y0 <= bottom + 2 and y1 >= top - 2
        })
    by_seg: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    unassigned = []
    for a in assigned:
        if a["segment"] is None:
            unassigned.append(a)
        else:
            by_seg[a["segment"]].append(a)

    segments_out = []
    for i, (top, bottom) in enumerate(segs):
        items = by_seg.get(i, [])
        rows_raw = group_rows(items)
        rows = [merge_cell_words(r) for r in rows_raw]
        hc = len([y for y in h_ys if top <= y <= bottom])
        # 单条横线构成不了表格 —— 它更可能是脚注下划线、分隔线或页眉残留。
        # 这类段单独标出来，不要当成"表 0 行"塞进结果里。
        is_table = hc >= 2 and len(items) > 0
        segments_out.append({
            "index": i,
            "y_range": [top, bottom],
            "is_table": is_table,
            "kind": "table" if is_table else "rule_only",
            "hline_count": hc,
            "word_count": len(items),
            "row_count": len(rows),
            "max_cols": max((len(r) for r in rows), default=0),
            # 每行的文字 + 原始坐标，**不做列对齐**
            "rows": [{
                "y": round(r[0]["center"][1], 1),
                "is_footnote": bool(r) and bool(re.match(r"^注\s*[:：]", r[0]["text"])),
                "cells": assign_columns(
                    [{"text": w["text"], "x": w["center"][0], "bbox": w["bbox"],
                      **({"merged_from": w["merged_from"]} if w.get("merged_from") else {})}
                     for w in r],
                    seg_vlines.get(i, v_xs),
                    seg_bounds.get(i, (min((w["bbox"][0] for w in items), default=0),
                                       max((w["bbox"][2] for w in items), default=0)))[0],
                    seg_bounds.get(i, (0, 0))[1],
                ),
            } for r in rows],
        })

    # 未分配的字符分两类：表题/脚注（本来就不在网格内）vs 其他（可能真漏了）
    def classify(t: str) -> str:
        if re.match(r"^(表|附录|附表)\s*\d*", t):
            return "table_title"
        if re.match(r"^(注\s*\d|注[:：])", t):
            return "footnote"
        if len(t) == 1 and t.isascii() and t.isalpha():
            return "footnote_marker"     # a / b / c 这类脚注标记
        return "other"

    for u in unassigned:
        u["kind"] = classify(u["text"])

    doc.close()
    return {
        "pdf": str(pdf_path),
        "page": page_no,
        "original_detection": original,
        "hline_ys": h_ys,
        "vline_xs": v_xs,
        "segment_count": len(segs),
        "segments": segments_out,
        "unassigned_words": unassigned,
        "notes": [
            "original_detection 是 find_tables 的原始输出，未做任何修改",
            "segments 是按横线间隔分段的独立区域",
            "每行的 cells 保留原字符坐标，未做列对齐",
            "unassigned_words 是落在所有网格之外的文字，单独列出不塞进表里",
        ],
    }


def summarize(r: Dict[str, Any]) -> str:
    lines = [
        f"PDF: {Path(r['pdf']).name}  第 {r['page']} 页  "
        f"尺寸 {r['size'][0]}x{r['size'][1]}" if "size" in r else "",
        "",
        "【原始检测 find_tables】",
    ]
    for t in r["original_detection"].get("find_tables", []):
        lines.append(f"  bbox={t['bbox']}  {t['rows']}行 x {t['cols']}列")
    lines.append("")
    lines.append(f"【按横线分段】共 {r['segment_count']} 段")
    for s in r["segments"]:
        tag = "表格" if s["is_table"] else "非表格(孤线)"
        lines.append(f"  段{s['index']} [{tag}]: y={s['y_range'][0]}~{s['y_range'][1]}  "
                     f"横线 {s['hline_count']} 条, 文字 {s['word_count']} 个, "
                     f"{s['row_count']} 行, 最多 {s['max_cols']} 列")
    if r["unassigned_words"]:
        from collections import Counter
        kinds = Counter(u["kind"] for u in r["unassigned_words"])
        lines.append(f"\n【网格外文字】{len(r['unassigned_words'])} 个  分类：{dict(kinds)}")
        for u in r["unassigned_words"][:10]:
            lines.append(f"  [{u['kind']}] {u['text'][:40]} @ {u['center']}")
    return "\n".join(x for x in lines if x is not None)


def main() -> int:
    ap = argparse.ArgumentParser(description="表格区域分段探测（只读）")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--page", type=int, required=True, help="页码，从 1 开始")
    ap.add_argument("--out", help="JSON 输出路径")
    args = ap.parse_args()

    r = probe(args.pdf, args.page)
    print(summarize(r))
    if args.out:
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n完整结果：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
