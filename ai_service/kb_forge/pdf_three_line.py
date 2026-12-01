# -*- coding: utf-8 -*-
"""三线表提取：没有竖线时，用文字空白推断列、用基线聚行。

为什么单独一个模块
------------------
`pdf_table_regions` 建网格靠竖线。三线表（国标/学术论文最常见）只有三条横线
（上粗线、表头下细线、末行下粗线），**一条竖线都没有**，那条路径必然失败。

实测《成人肥胖食养指南（2024年版）》p68 的表5.1/表5.2 就是这种：
    212.24 上粗线 ────────────────
           分类 │ BMI 值/（kg/m²）      ← 表头
    228.44 表头线 ────────────────
           肥胖 │ BMI≥28.0
           超重 │ 24.0≤BMI＜28.0
           ...
    293.94 末线   ────────────────

两条关键判据
------------
1. **列**：某一 x 位置在所有行里都没有文字 → 是列间隙。
   用"跨行取交集"而不是"整页投影"，否则单元格内 `24. 0≤BMI` 这种
   数字间空隙会被误判成列边界。
2. **行**：三线表**没有行分隔线**，行只能从文字基线聚出来。
   难点是一个单元格里可能有两行文字（实测表5.2 的右格 `85≤男性腰围＜90`
   和 `80≤女性腰围＜85` 是同一行）。所以不能简单按基线切。

   做法：每列各自聚行，取**行数最少的那一列**作为行基准
   （通常是左侧标签列，一行一个标签），其余列的字按 y 就近归入。
   表5.2 左列 2 行、右列 4 行 → 以 2 行为准，右列两行文字都归到同一行。

边界
----
- 只处理 `len(h_ys) >= 2` 的区域。第 1、2 条横线之间是表头，其余是数据区。
- 不处理跨页续表（表头在上一页）。
- 列推断失败（推断出 1 列或超过 12 列）时返回 `grid_not_established`，
  不硬凑。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .pdf_table_regions import (
    _assign_semantic_roles,
    _bind_footnotes,
    _cell_candidate,
    _chars_in_bbox,
    _row_gap_flags,
)

# 列间隙的最小宽度。小于这个值不切开 —— 数字/标点间的空隙会误判。
MIN_COLUMN_GAP = 12.0
# 推断出的列太窄就并到邻列（防止把 `24. 0` 里的空格当列边界）
MIN_COLUMN_WIDTH = 24.0
# 最多几列。超过多半是推断失败。
MAX_COLUMNS = 12
# 聚行时判定"同一视觉行"的基线容差（相对字号的倍数）
LINE_TOL_RATIO = 0.6


def _median_size(chars: List[Dict[str, Any]]) -> float:
    sizes = sorted(c['size'] for c in chars if c.get('size'))
    return sizes[len(sizes) // 2] if sizes else 10.0


def _line_bands(chars: List[Dict[str, Any]], tol: float) -> List[Dict[str, Any]]:
    """按基线把字聚成视觉行，返回 [{top, bottom, chars}]，按 y 排序。"""
    if not chars:
        return []
    ordered = sorted(chars, key=lambda c: c['origin'][1])
    groups: List[List[Dict[str, Any]]] = []
    for ch in ordered:
        if groups and abs(ch['origin'][1] - groups[-1][0]['origin'][1]) <= tol:
            groups[-1].append(ch)
        else:
            groups.append([ch])
    bands = []
    for g in groups:
        bands.append({
            'top': min(c['bbox'][1] for c in g),
            'bottom': max(c['bbox'][3] for c in g),
            'baseline': sum(c['origin'][1] for c in g) / len(g),
            'chars': g,
        })
    bands.sort(key=lambda b: b['top'])
    return bands


def infer_columns(chars: List[Dict[str, Any]], left: float, right: float
                  ) -> Tuple[List[float], Dict[str, Any]]:
    """推断列边界。

    判据：某个 x 位置在**每一行**都没有文字 → 是列间隙。

    为什么必须逐行算再取交集：
    整页投影时，`24. 0≤BMI＜28.0` 里 `24.` 和 `0` 之间有一段空隙，
    但别的行那个位置有字 —— 交集一算就知道那不是列边界。
    """
    info: Dict[str, Any] = {'method': 'whitespace_intersection'}
    if not chars:
        return [left, right], {**info, 'ok': False, 'reason': 'no_chars'}

    tol = _median_size(chars) * LINE_TOL_RATIO
    bands = _line_bands(chars, tol)
    if not bands:
        return [left, right], {**info, 'ok': False, 'reason': 'no_lines'}

    # 1pt 粒度的占用位图，跨行取交集
    w = int(right - left) + 2
    if w <= 2:
        return [left, right], {**info, 'ok': False, 'reason': 'too_narrow'}
    occupied = [False] * w
    for i, band in enumerate(bands):
        row = [False] * w
        for ch in band['chars']:
            x0 = max(0, int(ch['bbox'][0] - left))
            x1 = min(w - 1, int(ch['bbox'][2] - left))
            for k in range(x0, x1 + 1):
                row[k] = True
        if i == 0:
            occupied = row
        else:
            occupied = [a or b for a, b in zip(occupied, row)]

    # 找占用为 False 的连续段（列间隙）
    bounds: List[float] = [left]
    i = 0
    while i < w:
        if not occupied[i]:
            j = i
            while j < w and not occupied[j]:
                j += 1
            if (j - i) >= MIN_COLUMN_GAP and 0 < i and j < w:
                bounds.append(round(left + (i + j) / 2, 2))
            i = j
        else:
            i += 1
    bounds.append(right)

    # 合并过窄的列
    merged: List[float] = [bounds[0]]
    for b in bounds[1:]:
        if b - merged[-1] < MIN_COLUMN_WIDTH and b != bounds[-1]:
            continue
        merged.append(b)

    ok = 2 <= len(merged) - 1 <= MAX_COLUMNS
    info.update({'ok': ok, 'lines': len(bands), 'columns': len(merged) - 1})
    if not ok:
        info['reason'] = 'column_count_out_of_range'
    return merged, info


def _assign_row(band: Dict[str, Any], rows: List[Dict[str, Any]]) -> Optional[int]:
    """把一行文字归到最近的 row（按中心距）。"""
    c = (band['top'] + band['bottom']) / 2
    best, bestd = None, None
    for i, r in enumerate(rows):
        rc = (r['top'] + r['bottom']) / 2
        d = abs(c - rc)
        if bestd is None or d < bestd:
            best, bestd = i, d
    return best


def extract_three_line(page, bbox: Tuple[float, float, float, float],
                       h_rules: List[Dict[str, Any]], *,
                       region_id: str = 'three_line',
                       label: Optional[str] = None) -> Dict[str, Any]:
    """从三线表区域重建网格。返回和 `extract_region_candidates` 同构的 region。"""
    h_ys = sorted({r['y'] for r in h_rules})
    left = min(r['x_span'][0] for r in h_rules)
    right = max(r['x_span'][1] for r in h_rules)
    chars = _chars_in_bbox(page, (left, min(h_ys), right, max(h_ys)))

    col_bounds, col_info = infer_columns(chars, left, right)
    base: Dict[str, Any] = {
        'id': region_id,
        'label': label,
        'strategy': 'three_line_whitespace_columns',
        'bbox': [round(left, 2), round(min(h_ys), 2), round(right, 2), round(max(h_ys), 2)],
        'expected_columns': None,
        'column_check': None,
        'char_count': len(chars),
        'vertical_merge_candidates': [],
        'footnote_bindings': [],
        'footnote_binding_summary': {'footnote_entries': 0, 'bound_to_cell': 0,
                                     'bound_to_table': 0, 'inline_markers': 0,
                                     'orphan_inline_markers': 0},
        'inline_footnote_markers': [],
        'orphan_inline_markers': [],
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
    }

    if not col_info['ok'] or len(h_ys) < 2:
        return {**base,
                'grid': {'horizontal_rules': h_ys, 'vertical_rules': [],
                         'vertical_rule_spans': [], 'row_count': 0,
                         'established': False, 'row_column_bounds': [],
                         'partial_horizontal_rules': [], 'open_table_fallback': False,
                         'columns_inferred': col_info},
                'cells': [], 'text_outside_grid': [],
                'row_gap_flags': [],
                'quality_flags': ['grid_not_established_manual_review_required',
                                  f"columns_inferred_{col_info.get('reason', 'failed')}"]}

    tol = _median_size(chars) * LINE_TOL_RATIO
    all_bands = _line_bands(chars, tol)

    # 有 3 条线 = 三线表（顶线 + 表头线 + 末线）；只有 2 条 = 开放表（顶线 + 末线）
    has_header_rule = len(h_ys) >= 3
    rows: List[Dict[str, Any]] = []
    if has_header_rule:
        header_bands = [b for b in all_bands if b['bottom'] <= h_ys[1] + 2]
        data_bands = [b for b in all_bands if b['top'] >= h_ys[1] - 2]
        if header_bands:
            rows.append({'top': h_ys[0], 'bottom': h_ys[1], 'kind': 'header'})
        data_top, data_bottom = h_ys[1], h_ys[2]
    else:
        data_bands = all_bands
        data_top, data_bottom = h_ys[0], h_ys[-1]

    if data_bands:
        if has_header_rule:
            # 三线表：一个格子里可能有多行文字（实测表5.2 右格两行），
            # 按"行数最少的那一列"定行 —— 通常是最左标签列，一行一个标签。
            per_col: List[List[Dict[str, Any]]] = []
            for ci in range(len(col_bounds) - 1):
                c0, c1 = col_bounds[ci], col_bounds[ci + 1]
                sub = [b for b in data_bands
                       if any(c0 - 1 <= (ch['bbox'][0] + ch['bbox'][2]) / 2 <= c1 + 1
                              for ch in b['chars'])]
                if sub:
                    per_col.append(sub)
            anchor = min(per_col, key=len) if per_col else data_bands
            starts = [b['top'] for b in anchor]
            ends = [b['bottom'] for b in anchor]
        else:
            # 开放表：没有表头分隔线，一行文字就是一行
            starts = [b['top'] for b in data_bands]
            ends = [b['bottom'] for b in data_bands]

        n = len(starts)
        for i in range(n):
            top = data_top if i == 0 else (ends[i - 1] + starts[i]) / 2
            bottom = data_bottom if i == n - 1 else (ends[i] + starts[i + 1]) / 2
            rows.append({'top': top, 'bottom': bottom, 'kind': 'data'})

    # 建格
    cells: List[Dict[str, Any]] = []
    placed: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    outside: List[Dict[str, Any]] = []
    for ch in chars:
        cx = (ch['bbox'][0] + ch['bbox'][2]) / 2
        cy = (ch['bbox'][1] + ch['bbox'][3]) / 2
        r = None
        for i, row in enumerate(rows):
            if row['top'] - 1 <= cy < row['bottom'] + 1:
                r = i
                break
        if r is None:
            outside.append({**ch, 'reason': 'row_not_found'})
            continue
        c = None
        for j in range(len(col_bounds) - 1):
            if col_bounds[j] - 1 <= cx < col_bounds[j + 1] + 1:
                c = j
                break
        if c is None:
            outside.append({**ch, 'reason': 'column_not_found'})
            continue
        placed.setdefault((r, c), []).append(ch)

    row_bounds_detail: List[Dict[str, Any]] = []
    for i, row in enumerate(rows):
        row_bounds_detail.append({'row': i, 'y_range': [round(row['top'], 2), round(row['bottom'], 2)],
                                  'column_bounds': col_bounds,
                                  'column_count': len(col_bounds) - 1})
        for j in range(len(col_bounds) - 1):
            cell_bbox = [col_bounds[j], row['top'], col_bounds[j + 1], row['bottom']]
            cells.append(_cell_candidate(i, j, placed.get((i, j), []),
                                         cell_bbox, col_bounds))

    _assign_semantic_roles(cells)
    footnote = _bind_footnotes(cells)

    flags = ['three_line_table', 'columns_inferred_from_whitespace']
    if outside:
        flags.append('text_outside_grid')
    if footnote['entries']:
        flags.append('footnote_bindings_present')

    return {**base,
            'grid': {
                'horizontal_rules': h_ys,
                'vertical_rules': [],
                'vertical_rule_spans': [],
                'row_count': len(rows),
                'established': True,
                'row_column_bounds': row_bounds_detail,
                'partial_horizontal_rules': [],
                'open_table_fallback': False,
                'columns_inferred': col_info,
                'column_bounds': col_bounds,
            },
            'cells': cells,
            'text_outside_grid': [{'char': c['char'], 'bbox': c['bbox'],
                                   'size': c['size'], 'reason': c.get('reason')}
                                  for c in outside],
            'footnote_bindings': footnote['entries'],
            'footnote_binding_summary': footnote['summary'],
            'inline_footnote_markers': footnote['inline_markers'],
            'orphan_inline_markers': footnote['orphan_inline_markers'],
            'row_gap_flags': _row_gap_flags(h_ys),
            'quality_flags': sorted(set(flags))}
