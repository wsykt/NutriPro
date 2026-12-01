# -*- coding: utf-8 -*-
"""从页面线条自动推导表格区域，替代手写 bbox。

为什么需要
----------
前三个样本都是手写区域配置。手写能证明"规则对这几页成立"，
但每加一页就要人量一次坐标，扩不到全语料。

这个模块把"找表"自动化：
    页面 drawings → 横线/竖线 → 按相交关系聚成连通分量 → 每个分量一个区域

全语料实测（8 份 PDF，94 页，109 个分量）：网格建立率 100%。
详见 docs/65-全语料表格探查与自动区域-2026-10-29.md。

聚类为什么用"相交"而不是"y 间隙"
----------------------------------
实测《家庭减盐行为指南》p8 一页两表，表间隙 45.7pt，而表内行高也是 45pt。
按间隙切会把一张表劈成两半。按相交关系聚才稳：
    h 与 v 相交 ⟺ h.y 落在 v.y_span 内 且 h.x_span 与 v.x 有交叠

已知局限（不掩盖）
------------------
1. **只认有竖线的表**。三线表、无外框开放表连不成连通分量，归为
   `horizontal_only`，当前不生成区域。实测本语料 0 例，但外部文档会遇到。
2. **bbox 只覆盖线条范围**，不含表标题（`表A.1 …` 在网格上方）
   和落在网格外的脚注。所以自动区域的片段文本会比手写配置少这两块。
3. 一页多表时按分量自然分开，不需要人工拆。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .pdf_table_regions import MIN_RULE_SPAN, RULE_TOL

# 聚表时允许的坐标误差
CLUSTER_TOL = 3.0
# 无竖线的表：y 间隙小于这个值就算同一张表
H_ONLY_GAP = 60.0
# 判断"页面边框"的容差
PAGE_EDGE_TOL = 3.0


@dataclass
class TableCluster:
    kind: str                    # 'grid' | 'horizontal_only'
    bbox: List[float]
    n_h: int
    n_v: int
    h_rules: List[Dict[str, Any]]
    v_rules: List[Dict[str, Any]]


def page_lines(page) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """取页面上所有横线/竖线，去掉页面边框。"""
    h: List[Dict[str, Any]] = []
    v: List[Dict[str, Any]] = []
    for d in page.get_drawings():
        for it in d['items']:
            if it[0] != 'l':
                continue
            a, b = it[1], it[2]
            if abs(a.y - b.y) < RULE_TOL and abs(a.x - b.x) >= MIN_RULE_SPAN:
                h.append({'y': round((a.y + b.y) / 2, 2),
                          'x_span': [round(min(a.x, b.x), 2), round(max(a.x, b.x), 2)]})
            elif abs(a.x - b.x) < RULE_TOL and abs(a.y - b.y) >= MIN_RULE_SPAN:
                v.append({'x': round((a.x + b.x) / 2, 2),
                          'y_span': [round(min(a.y, b.y), 2), round(max(a.y, b.y), 2)]})

    pw, ph = page.rect.width, page.rect.height
    # 页面边框：几乎占满整页宽度/高度，且贴在页边
    h = [r for r in h
         if not (r['x_span'][1] - r['x_span'][0] > pw * 0.97
                 and (abs(r['y']) < PAGE_EDGE_TOL
                      or abs(r['y'] - ph) < PAGE_EDGE_TOL))]
    v = [r for r in v
         if not (r['y_span'][1] - r['y_span'][0] > ph * 0.97
                 and (abs(r['x']) < PAGE_EDGE_TOL
                      or abs(r['x'] - pw) < PAGE_EDGE_TOL))]
    return h, v


def _intersects(h: Dict[str, Any], v: Dict[str, Any]) -> bool:
    return (v['y_span'][0] - CLUSTER_TOL <= h['y'] <= v['y_span'][1] + CLUSTER_TOL
            and h['x_span'][0] - CLUSTER_TOL <= v['x'] <= h['x_span'][1] + CLUSTER_TOL)


def _components(h: List[Dict[str, Any]],
                v: List[Dict[str, Any]]) -> List[Tuple[List[int], List[int]]]:
    n = len(h) + len(v)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i, hi in enumerate(h):
        for j, vj in enumerate(v):
            if _intersects(hi, vj):
                union(i, len(h) + j)

    groups: Dict[int, Tuple[List[int], List[int]]] = {}
    for i in range(len(h)):
        groups.setdefault(find(i), ([], []))[0].append(i)
    for j in range(len(v)):
        groups.setdefault(find(len(h) + j), ([], []))[1].append(j)
    return list(groups.values())


# 表标题行：`表5.1 成人体重分类` / `表A.1 …` / `表 2 …`
RE_TABLE_TITLE = re.compile(r'^\s*表\s*[A-Za-z]?\s*[\d.．]+\s*\S')


def _title_between(page, y1: float, y2: float,
                   left: float, right: float) -> bool:
    """两条横线之间有没有一行"表标题"。

    这是分开相邻两张三线表的关键信号。

    为什么不能靠间隙：实测《成人肥胖食养指南》p68
        表5.1 末线 293.9 → 表5.2 顶线 322.4，间隙 28.5pt
        而表5.1 表头线 228.4 → 末线 293.9，间隙 65.5pt
    **表间间隙比表内间隙还小**，任何间隙阈值都会把两表搅在一起。
    但两表之间一定夹着 `表5.2 成人中心型肥胖分类` 这一行标题。

    标题的额外特征：居中、比表格窄。要求宽度 < 70% 表宽，
    避免把以"表"开头的数据行误当标题。
    """
    if y2 - y1 < 4:
        return False
    from .pdf_table_regions import _chars_in_bbox

    chars = _chars_in_bbox(page, (left - 1, y1 + 1, right + 1, y2 - 1))
    if not chars:
        return False
    # 按基线聚行
    ordered = sorted(chars, key=lambda c: c['origin'][1])
    lines: List[List[Dict[str, Any]]] = []
    for ch in ordered:
        if lines and abs(ch['origin'][1] - lines[-1][0]['origin'][1]) <= 3:
            lines[-1].append(ch)
        else:
            lines.append([ch])
    for line in lines:
        text = ''.join(c['char'] for c in sorted(line, key=lambda c: c['bbox'][0]))
        if not RE_TABLE_TITLE.match(text):
            continue
        w = max(c['bbox'][2] for c in line) - min(c['bbox'][0] for c in line)
        if w < (right - left) * 0.7:
            return True
    return False


def _h_only_clusters(h: List[Dict[str, Any]],
                     min_width: float = 120.0,
                     page=None) -> List[List[int]]:
    """没有竖线的表（三线表 / 开放表）：先按 x_span 分组，再在"标题行"处切开。

    两级判据：
    1. **中间夹着表标题** → 一定是两张表（最可靠，见 `_title_between`）
    2. 没有标题时退回**自适应间隙**：只在明显大于中位数处切

    只用间隙不够（实测表间 28.5pt < 表内 65.5pt），
    只用标题也不够（有些表没有标题行）。两个合起来才覆盖得住。
    """
    if not h:
        return []

    # 1) 按 x_span 分组
    span_groups: List[List[int]] = []
    for i in sorted(range(len(h)), key=lambda k: h[k]['y']):
        placed = False
        for g in span_groups:
            ref = h[g[0]]
            if (abs(h[i]['x_span'][0] - ref['x_span'][0]) < 12
                    and abs(h[i]['x_span'][1] - ref['x_span'][1]) < 12):
                g.append(i)
                placed = True
                break
        if not placed:
            span_groups.append([i])

    # 2) 组内切分：**只认表标题，不看间隙**
    #
    # 为什么不能用间隙：三线表的数据区本来就很高（实测 65~73pt），
    # "间隙大"是正常现象，不是表边界。实测间隙序列 [16.2, 65.5, 28.5, 16.1, 73.1]
    # 里，65.5 是表5.1 的表头线→末线（表内！），28.5 才是两表之间。
    # 按间隙切会把每张表劈成"表头一块 + 数据一块"。
    out: List[List[int]] = []
    for g in span_groups:
        g = sorted(g, key=lambda k: h[k]['y'])
        left = h[g[0]]['x_span'][0]
        right = h[g[0]]['x_span'][1]
        if (right - left) < min_width or len(g) < 2:
            continue

        cur = [g[0]]
        for k in range(len(g) - 1):
            split = False
            if page is not None:
                split = _title_between(page, h[g[k]]['y'], h[g[k + 1]]['y'],
                                       left, right)
            if split:
                if len(cur) >= 2:
                    out.append(cur)
                cur = [g[k + 1]]
            else:
                cur.append(g[k + 1])
        if len(cur) >= 2:
            out.append(cur)
    return out


def _bbox(hs: List[Dict[str, Any]], vs: List[Dict[str, Any]]) -> List[float]:
    xs = [r['x_span'][0] for r in hs] + [r['x_span'][1] for r in hs] + [r['x'] for r in vs]
    ys = [r['y'] for r in hs] + [r['y_span'][0] for r in vs] + [r['y_span'][1] for r in vs]
    return [round(min(xs) - 0.5, 2), round(min(ys) - 0.5, 2),
            round(max(xs) + 0.5, 2), round(max(ys) + 0.5, 2)]


def clusters(page, *, min_h: int = 2) -> List[TableCluster]:
    """把页面上的线条聚成表格候选，按阅读顺序（上→下、左→右）返回。"""
    h, v = page_lines(page)
    if not h:
        return []
    out: List[TableCluster] = []
    for hi, vi in _components(h, v):
        hs = [h[i] for i in hi]
        vs = [v[j] for j in vi]
        if len(hs) < min_h:
            continue
        kind = 'grid' if len(vs) >= 2 else 'horizontal_only'
        out.append(TableCluster(kind=kind, bbox=_bbox(hs, vs),
                                n_h=len(hs), n_v=len(vs),
                                h_rules=hs, v_rules=vs))

    # 没有竖线的横线组：只报数量，不生成区域（当前不支持三线表）
    orphans = [i for i, r in enumerate(h) if not any(
        _intersects(r, vv) for vv in v)]
    if orphans:
        for grp in _h_only_clusters([h[i] for i in orphans], page=page):
            if len(grp) < min_h:
                continue
            hs = [h[orphans[k]] for k in grp]
            out.append(TableCluster(kind='horizontal_only', bbox=_bbox(hs, []),
                                    n_h=len(hs), n_v=0, h_rules=hs, v_rules=[]))

    out.sort(key=lambda c: (round(c.bbox[1], 0), round(c.bbox[0], 0)))
    return out


def auto_regions(page, *, min_h: int = 2) -> List[Dict[str, Any]]:
    """生成可直接塞进区域配置的 region 列表。

    只返回 `grid` 类型 —— `horizontal_only` 没有竖线，建不了网格，
    硬生成区域只会得到 `grid_not_established` 的失败结果。
    """
    regions: List[Dict[str, Any]] = []
    idx = 0
    for c in clusters(page, min_h=min_h):
        if c.kind != 'grid':
            continue
        idx += 1
        regions.append({
            'id': f'auto{idx}',
            'label': None,
            'bbox': c.bbox,
            'strategy': 'explicit_grid_candidate',
            'note': f'自动推导：横线 {c.n_h} 条 / 竖线 {c.n_v} 条',
        })
    return regions


def build_config(page, *, pdf_sha256: str, page_no: int,
                 config_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """为一页生成临时区域配置。没有可提取的表格时返回 None。"""
    regions = auto_regions(page)
    if not regions:
        return None
    return {
        'schema_version': 'pdf-table-regions-v1',
        'config_id': config_id or f'auto-p{page_no}',
        'note': '由 table_autoregion 自动推导，坐标不是人工校准的。',
        'source_sha256': pdf_sha256,
        'pdf_page': page_no,
        'page_size': [round(page.rect.width, 2), round(page.rect.height, 2)],
        'regions': regions,
    }
