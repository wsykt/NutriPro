"""影子知识片段：把表格候选转成可检索片段，**全部保留待审状态**。

设计边界（和 DS-01 一致，一条都不放松）：

1. **不自动入库**。输出是独立 JSON，不写 ChromaDB、不进 `kb_v5`。
2. **不自动启用**。每个片段都带 `review_status: pending`、
   `eligible_for_numeric_use: false`、`activation_allowed: false`。
3. **可追溯**。每个片段都能回到「原件 + 页码 + 区域 + 行列」，
   数字永远不是凭空出现的。
4. **不修补原文**。单元格文本来自 `cell_text_without_markers()`，
   被剔除的字符（水印、上标标记）逐字记录在 `stripped` 里。

为什么要影子片段：
`pdf_tables.extract_tables` 的默认检测在 p8 漏了表、错列，所以不能直接用它的结果
去喂检索。区域配置的候选更准，但还没人工复核。影子片段是"先让它可被检索、
但明确标注未审核"的中间态 —— 复核通过后才允许提升为正式知识片段。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .pdf_table_regions import cell_text_without_markers

SHADOW_SCHEMA = 'shadow-kb-fragments-v1'

# 单位行判据（只用于打标记，不影响输出）
_UNIT_RE = re.compile(r'(?:g|mg|kg|kcal|kJ|mL|ml|%|克|毫克|毫升|千卡|千焦)')
# 数值
_NUM_RE = re.compile(r'\d')
# 从表头文本里抽单位：`嘌呤含量及分级/(mg/100g)` → `mg/100g`
#
# 注意这里**贪婪**匹配 `[^()（）\s]+`：
# 用懒惰匹配时 `\(mg/100g\)` 只会拿到 `mg` —— 因为后面的 `[)）]?` 是可选的，
# 懒惰在第一个能收尾的位置就停了。贪婪匹配到括号为止，再去掉尾部标点。
_UNIT_IN_HEADER = re.compile(r'[/(（]\s*[（(]?\s*([^()（）\s]+)\s*[)）]?')
_TRAIL_PUNCT = re.compile(r'[：:，,。.；;、]+$')


# 整串就是单位的形态：`mg/g蛋白质`、`g/100g`、`%`、`kcal`
_FULL_UNIT = re.compile(r'^[A-Za-z%][\w%/·（）()]*$')


def _unit_of(text: str) -> Optional[str]:
    """从一段文本里取单位，取不到或不像单位就返回 None。"""
    s = (text or '').strip()
    # **先看整串是不是单位**。
    #
    # 实测表头 `mg/g蛋白质`：只按"斜杠后取一段"会拿到 `g蛋白质` ——
    # 那是分母，不是单位。值上就会补成 `70（g蛋白质）`，量纲错了。
    if 0 < len(s) <= 12 and _FULL_UNIT.match(s) and _UNIT_RE.search(s):
        return s
    m = _UNIT_IN_HEADER.search(s)
    if not m:
        return None
    u = _TRAIL_PUNCT.sub('', m.group(1))
    return u if u and _UNIT_RE.search(u) else None


def _unit_from_headers(header_path: List[str]) -> Optional[str]:
    """从表头链路里找单位。**取最后一个命中的** —— 越靠下越具体。"""
    found = None
    for h in header_path:
        u = _unit_of(h)
        if u:
            found = u
    return found


def region_unit(region: Dict[str, Any]) -> Optional[str]:
    """整张表的单位。**只有全表只出现一种单位时才返回**。

    为什么要表级兜底：实测《预包装食品嘌呤含量分级和标示》的表头是
    `嘌呤含量及分级/(mg/100g)`，它是一格**跨 3 列**的合并表头。
    `_header_path` 按 x 范围匹配，合并格的 x 范围不覆盖第 3、4 列，
    所以逐值查表头查不到单位 —— `嘌呤含量≤50` 就丢了量纲。

    表级兜底能覆盖这种"全表一个单位"的情况。多单位表（如同时有 g 和 kcal）
    不做兜底：宁可不补，也不能补错单位。
    """
    units = set()
    for c in region.get('cells') or []:
        if c.get('role') != 'header':
            continue
        u = _unit_of(c.get('presented_text') or '')
        if u:
            units.add(u)
    return units.pop() if len(units) == 1 else None


# 一个单元格里超过这么多视觉行 → 怀疑"行没被切开"
#
# 实测《成人肥胖食养指南》p70 的"身体活动能量消耗"表：内部**没有行分隔线**，
# 19 个活动名被并进一格、19 个 MET 值并进另一格 ——
# 活动和 MET 的对应关系就丢了。这不是排版噪声，是数据错。
MERGED_ROW_LINE_THRESHOLD = 5


def _visual_lines(cell: Dict[str, Any]) -> int:
    """数一格里有几个视觉行（按基线归组，忽略水印字）。"""
    body = sorted(t['size'] for t in (cell.get('tokens') or [])
                  if t.get('size'))
    med = body[len(body) // 2] if body else None
    bases = []
    for t in cell.get('tokens') or []:
        if t.get('synthetic'):
            continue
        if med and t.get('size') and t['size'] > med * 3.0:
            continue
        bases.append(t['origin'][1])
    if not bases:
        return 0
    bases.sort()
    n = 1
    for i in range(1, len(bases)):
        if bases[i] - bases[i - 1] > 3.0:
            n += 1
    return n


# ---------------------------------------------------------------- 表头对齐

def _cell_ref(cell: Dict[str, Any]) -> str:
    return f"r{cell['row']}c{cell['column']}"


def _x_center(cell: Dict[str, Any]) -> float:
    b = cell['bbox']
    return (b[0] + b[2]) / 2


def _header_path_detail(header_cells: List[Dict[str, Any]],
                        target: Dict[str, Any], *,
                        require_above: bool = True,
                        amb_columns: Optional[List[int]] = None
                        ) -> Tuple[List[str], List[str], List[str]]:
    """找某一格对应的表头路径，并留下"凭什么这么判"的痕迹。

    返回 `(path, cell_refs, ambiguous)`。

    为什么不能全局二选一（docs/91 §三 的反例）
    ------------------------------------------
    旧实现是 `chosen = covering if covering else centering` —— **全局**二选一。
    父表头 x 范围 [0,100] 完全覆盖值格 [25,45]，于是 `covering` 非空，
    下一层只"中心落入"的叶子表头 [20,40] 被**整层舍弃**：
    路径只剩 `提供能量和营养成分`，`蛋白质(g)` 丢了。
    实测语料上这就是「34 处 / 10 张表」的来源。

    现在改成**按层（表头行）独立判定**：
    每一行先看有没有格覆盖值格，没有再退回"值格中心落入"。
    父行取父名、叶行取叶名，路径自然分层。

    跨列值格不能硬归到某个叶子
    --------------------------
    某一行有多个**文本不同**的候选（值格横跨 `男性`/`女性` 两列）时，
    这一层**留空**并记 ambiguous —— 硬取最近或按列序取第一个，
    等于替原文编一个归属，比缺一层更危险。这保证了「脂肪供能比跨男女列」
    这种既有正确行为不被新逻辑破坏（旧逻辑靠 covering 非空来达到同样效果）。

    表头必须在数据行上方
    --------------------
    `require_above=True` 时忽略 row 号不小于目标格的表头 ——
    续表里重复的表头、误判成 header 的子标题，否则会反向绑定上面的行。
    """
    b = target['bbox']
    cx = (b[0] + b[2]) / 2
    by_row: Dict[int, List[Dict[str, Any]]] = {}
    for h in header_cells:
        if require_above and h['row'] >= target['row']:
            continue
        by_row.setdefault(h['row'], []).append(h)

    path: List[str] = []
    refs: List[str] = []
    ambiguous: List[str] = []

    for row in sorted(by_row):
        covering: List[Tuple[Dict[str, Any], str]] = []
        centering: List[Tuple[Dict[str, Any], str]] = []
        for h in by_row[row]:
            text, _ = cell_text_without_markers(h)
            if not text:
                continue
            hb = h['bbox']
            if hb[0] - 0.5 <= b[0] and hb[2] + 0.5 >= b[2]:
                covering.append((h, text))
            elif hb[0] - 0.5 <= cx <= hb[2] + 0.5:
                centering.append((h, text))
        pick = covering or centering
        if not pick:
            continue
        if len(pick) > 1:
            texts = {re.sub(r'\s+', '', t) for _h, t in pick}
            if len(texts) > 1:
                # 同一层多个不同的格都能解释这一列 → 不猜，这一层留空
                ambiguous.append(
                    f'row{row}:{len(pick)}候选({"/".join(sorted(texts))[:40]})')
                # 记下**是哪一列**留下的空。审核要靠它区分
                # "跨列值格（合法）"和"叶子丢了（缺陷）" ——
                # 两者的表现都是"路径只有分组名"。
                if amb_columns is not None:
                    amb_columns.append(target['column'])
                continue
            pick = pick[:1]
        h, text = pick[0]
        path.append(text)
        refs.append(_cell_ref(h))

    return path, refs, ambiguous


def _header_path(header_cells: List[Dict[str, Any]],
                 target: Dict[str, Any]) -> List[str]:
    """兼容入口：只要路径，不要痕迹（旧调用方与测试用）。"""
    return _header_path_detail(header_cells, target)[0]


def _column_label(path: List[str], dup: bool) -> str:
    """列标签：默认只取最深一层，重名时退回完整路径。

    `配餐目标 / 男性` 只取 `男性` —— 上层的「配餐目标」在表标题和概要片段里
    已经有了，逐行重复只会稀释检索信号。
    但同一行里出现两个同名叶子（不同分组下的同名列）时，必须退回完整路径，
    否则两列长得一样，分不清。
    """
    if not path:
        return ''
    if len(path) == 1:
        return path[0]
    return ' / '.join(path) if dup else path[-1]


def _rows_of(cells: List[Dict[str, Any]], role: str) -> List[List[Dict[str, Any]]]:
    """按行号聚合并排序。"""
    buckets: Dict[int, List[Dict[str, Any]]] = {}
    for c in cells:
        if c.get('role') == role:
            buckets.setdefault(c['row'], []).append(c)
    return [sorted(buckets[r], key=lambda c: c['column']) for r in sorted(buckets)]


# ---------------------------------------------------------------- 片段构造

def _footnote_refs_for(cells: List[Dict[str, Any]],
                       bindings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """这一行涉及的脚注：绑到本行某格的 + 整表级的。"""
    refs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    local = {_cell_ref(c) for c in cells}
    for b in bindings:
        applies = (b['binding_level'] == 'table') or bool(local & set(b['targets']))
        if not applies:
            continue
        key = (b['footnote_cell'], b['marker'])
        if key in refs:
            continue
        refs[key] = {
            'marker': b['marker'],
            'text': b['text'],
            'binding_level': b['binding_level'],
            # 整表脚注的 targets 是空列表，光看它会被误读成"没目标"，
            # 所以把适用范围一并带上：listed_cells / all_cells_in_region
            'applies_to': b.get('applies_to'),
            'confidence': b['confidence'],
            'footnote_cell': b['footnote_cell'],
            'targets': b['targets'],
        }
    return list(refs.values())


def _evidence_unit_of(v: Dict[str, Any]) -> Optional[str]:
    """值自带的单位：优先括号里那一段，其次表头路径里的单位表达式。"""
    t = v.get('text') or ''
    m = re.search(r'[（(]\s*([^（）()]{1,12})\s*[)）]\s*$', t)
    if m and _UNIT_RE.search(m.group(1)):
        return re.sub(r'\s+', '', m.group(1))
    return _unit_from_headers(v.get('header_path') or [])


def _evidence_fields(label: str, values: List[Dict[str, Any]],
                     footnotes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """证据的**结构化表示**：回答"这个数字是什么量、属于谁、依据哪一格"。

    为什么不能只靠 `text`
    ----------------------
    `text` 是给检索用的紧凑串（叶子列名 + 值），刻意省略上层分组
    （docs/81 证明把表头写进检索正文会稀释信号）。
    但**证据**不能省：`提供能量和营养成分 / 蛋白质(g)` 少了上面那层，
    就看不出 5.5 是蛋白质；`男性 / 65` 少了"男性"就不知道是谁的量。
    两种文本分开之后，检索和证据可以各自独立验证。

    `basis` 一律留 None：基准（每 100g / 每份 / 每交换份）必须从原文核定，
    这里**不猜**。`basis_source` 标成 `unresolved`，审核时按这个清单去补。
    """
    out = []
    for v in values:
        out.append({
            'header_path': list(v.get('header_path') or []),
            'header_cell_refs': list(v.get('header_cell_refs') or []),
            'value_text': v.get('text') or '',
            'value_cell_ref': v.get('cell_ref') or '',
            'unit': _evidence_unit_of(v),
            'basis': None,
            'basis_source': 'unresolved',
        })
    return {
        'row_label': label,
        'values': out,
        'footnotes': [
            {'marker': n.get('marker') or '', 'text': n.get('text') or '',
             'binding_level': n.get('binding_level') or '',
             'applies_to': n.get('applies_to') or ''}
            for n in footnotes],
    }


def _row_fragment(region: Dict[str, Any], row_cells: List[Dict[str, Any]],
                  header_cells: List[Dict[str, Any]],
                  doc_id: str, page: int) -> Dict[str, Any]:
    """一行数据 → 一个片段。

    格式：`{首格标签}：{列标签} {值}，{列标签} {值}`
    - 首格当行标签（表3 `谷薯类/g`、表2 `能量/kJ(kcal)`）
    - 其余格用表头叶子标签标注，避免"9450(2250)"这种裸数字无法检索
    - **只有一个值格时不贴列标签**：`谷薯类/g：1人1日配餐目标 250~400`
      读起来像两个字段，其实表头只是范围说明。完整路径留在 `values[].header_path`。
    """
    # 表级单位兜底（全表只一种单位时才有值）
    _tbl_unit = region_unit(region)

    stripped: Dict[str, List[str]] = {}
    texts: List[str] = []
    for c in row_cells:
        t, removed = cell_text_without_markers(c)
        texts.append(t)
        if removed:
            stripped[_cell_ref(c)] = removed

    label = texts[0] if texts else ''
    values: List[Dict[str, Any]] = []
    parts: List[str] = []
    header_ambiguous: List[str] = []
    header_amb_columns: List[int] = []

    non_empty = [(c, t) for c, t in zip(row_cells[1:], texts[1:]) if t]
    # 按**结构列数**判，不按非空值数：
    # 维生素C 行是 3 列、女性格为空，丢掉列标签就分不清 100 是男性还是女性；
    # 而 钙 行是合并格（2 列），值本来就不分性别，贴「男性」反而是错的。
    structural_values = len(row_cells) - 1
    if structural_values <= 1:
        for c, t in non_empty:
            amb_cols: List[int] = []
            path, refs, amb = _header_path_detail(header_cells, c,
                                                  amb_columns=amb_cols)
            header_ambiguous.extend(amb)
            header_amb_columns.extend(amb_cols)
            values.append({'column': c['column'], 'text': t,
                           'header_path': path, 'header_cell_refs': refs,
                           'cell_ref': _cell_ref(c)})
        if non_empty:
            # 标签为空时同样不要留冒号
            body_text = (f'{label}：{non_empty[0][1]}' if label
                         else non_empty[0][1])
        else:
            body_text = label
    else:
        detail = []
        for c, t in non_empty:
            amb_cols = []
            p_, r_, a_ = _header_path_detail(header_cells, c,
                                             amb_columns=amb_cols)
            header_ambiguous.extend(a_)
            header_amb_columns.extend(amb_cols)
            detail.append((c, t, p_, r_, a_))
        paths = [(c, t, p) for c, t, p, _r, _a in detail]
        refs_of = {(_cell_ref(c)): r for c, _t, _p, r, _a in detail}
        leaves = [_column_label(p, False) for _c, _t, p in paths]
        dup = len(set(leaves)) != len(leaves)
        for (c, t, path), leaf in zip(paths, leaves):
            col_label = _column_label(path, dup)
            # **单位传播**：值里有数字但没单位时，从表头补；表头补不到就用表级单位。
            #
            # 实测《预包装食品嘌呤含量分级和标示》的 `嘌呤含量≤50` ——
            # 单位 `mg/100g` 只写在跨列合并表头里，逐值查表头查不到（x 范围不覆盖），
            # 必须靠表级兜底。不补的话 `≤50` 无法判断量纲。
            t_out = t
            if _NUM_RE.search(t) and not _UNIT_RE.search(t):
                u = _unit_from_headers(path) or _tbl_unit
                if u:
                    t_out = f'{t}（{u}）'
            values.append({'column': c['column'], 'text': t_out,
                           'header_path': path,
                           'header_cell_refs': refs_of.get(_cell_ref(c), []),
                           'cell_ref': _cell_ref(c)})
            parts.append(f'{col_label} {t_out}'.strip() if col_label else t_out)
        # 标签为空时不要留一个孤零零的冒号（实测 `：食物名称 黄瓜，数量 75`）
        body_text = (f'{label}：' + '，'.join(parts)) if label else '，'.join(parts)
        if not body_text:
            body_text = label

    if not body_text.strip():
        body_text = label

    # 区域自己带页码时优先用它 —— 自动区域是一份 PDF 多个 page，
    # candidates['pdf_page'] 是 None，不能直接用。
    page = region.get('source_page') or page
    # 只有标签、没有任何值 —— 信息量太低，标出来但不丢（丢了就是静默丢数据）
    flags: List[str] = []
    if label and not values:
        flags.append('label_only_no_value')
    # 单位行：所有值都是短单位（`g/100g`、`mg/g蛋白质`、`%`），没有实际数值。
    # 这种行对检索价值低，标出来但不丢。
    if values and all(len(v['text']) <= 8 and _UNIT_RE.search(v['text'])
                      for v in values):
        flags.append('unit_row')
    # 某一格塞了太多视觉行 —— 多半是"行没被切开"，对应关系已丢失
    if any(_visual_lines(c) > MERGED_ROW_LINE_THRESHOLD for c in row_cells):
        flags.append('merged_rows_suspected')
    if not label:
        flags.append('empty_row_label')
    # 表头路径有一层"多个不同候选"（值格横跨两列）→ 这一层留空，标出来待审。
    # 不标的话，看片段的人分不出"本来就没有这层"和"有但没敢认"。
    if header_ambiguous:
        flags.append('header_ambiguous')

    frag_id = f"{doc_id}#p{page}#{region['id']}#r{row_cells[0]['row']}"
    footnotes = _footnote_refs_for(row_cells,
                                   region.get('footnote_bindings') or [])
    return {
        'fragment_id': frag_id,
        'kind': 'table_row',
        'region_id': region['id'],
        'region_label': region.get('label'),
        'row': row_cells[0]['row'],
        'label': label,
        'values': values,
        # `text` 与 `search_text` 现在是同一个东西（检索用紧凑串）。
        # 保留 `text` 是因为下游（通道/审核/评测）都在用它；
        # `search_text` 是给"检索输入"一个明确的名字，将来改检索串不必动 `text`。
        'text': body_text,
        'search_text': body_text,
        # **证据**用完整上下文，不含取舍：选中这一行之后才用它渲染。
        'evidence_fields': _evidence_fields(label, values, footnotes),
        'header_ambiguous': header_ambiguous,
        # 哪几列因为"跨多个叶子"而留空（列级，供审核区分合法/缺陷）
        'header_ambiguous_columns': sorted(set(header_amb_columns)),
        'footnote_refs': footnotes,
        'cell_refs': [_cell_ref(c) for c in row_cells],
        'source_ref': {
            'doc_id': doc_id,
            'pdf_page': page,
            'region_id': region['id'],
            'region_bbox': region['bbox'],
        },
        'stripped': stripped,
        'quality_flags': flags,
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
        'activation_allowed': False,
        'provenance': {
            'detector': 'explicit_region_grid_candidate',
            'generator': 'shadow_fragments_v1',
            'note': '由区域配置候选派生，未人工复核，不得直接用于对外数字答复。',
        },
    }


def _summary_fragment(region: Dict[str, Any], header_rows: List[List[Dict[str, Any]]],
                      data_rows: List[List[Dict[str, Any]]],
                      doc_id: str, page: int) -> Optional[Dict[str, Any]]:
    """整表概要片段：表标题 + 表头 + 行标签清单。

    用来回答"这张表讲什么""食堂配餐目标有哪些项"这类问题 ——
    单个数据行片段回答不了这种概览型问题。
    """
    header_texts: List[str] = []
    for row in header_rows:
        cells = [cell_text_without_markers(c)[0] for c in row]
        cells = [t for t in cells if t]
        if cells:
            header_texts.append(' | '.join(cells))

    labels = []
    for row in data_rows:
        t = cell_text_without_markers(row[0])[0]
        if t:
            labels.append(t)
    if not header_texts and not labels:
        return None

    label = region.get('label') or region['id']
    # 没有表头行的表（实测《儿童青少年肥胖食养指南》p26 的食谱表）——
    # 硬拼一句"表头：。"是噪声，直接不提表头。
    parts = [f'{label}。']
    if header_texts:
        parts.append(f"表头：{' / '.join(header_texts)}。")
    if labels:
        parts.append(f"项目：{'、'.join(labels)}。")
    text = ''.join(parts)

    page = region.get('source_page') or page
    frag_id = f"{doc_id}#p{page}#{region['id']}#summary"
    return {
        'fragment_id': frag_id,
        'kind': 'table_summary',
        'region_id': region['id'],
        'region_label': region.get('label'),
        'text': text,
        'row_labels': labels,
        'header_texts': header_texts,
        'footnote_refs': _footnote_refs_for(
            [c for row in data_rows for c in row], region.get('footnote_bindings') or []),
        'source_ref': {
            'doc_id': doc_id,
            'pdf_page': page,
            'region_id': region['id'],
            'region_bbox': region['bbox'],
        },
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
        'activation_allowed': False,
        'provenance': {
            'detector': 'explicit_region_grid_candidate',
            'generator': 'shadow_fragments_v1',
            'note': '整表概要，未人工复核。',
        },
    }


# ---------------------------------------------------------------- 入口

def build_shadow_fragments(candidates: Dict[str, Any], *,
                           doc_id: Optional[str] = None) -> Dict[str, Any]:
    """从 `extract_region_candidates()` 的输出派生影子片段。

    @param candidates 候选结果（含 regions[].cells / footnote_bindings）
    @param doc_id     文档标识，默认取 config_id

    只处理 `grid.established == True` 的区域 —— 网格没建立的区域连行列都不成立，
    硬造片段等于把"检测失败"伪装成"有内容"。
    """
    cfg_id = candidates.get('config_id')
    doc = doc_id or cfg_id or 'unknown-doc'
    page = candidates.get('pdf_page')

    fragments: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for region in candidates.get('regions') or []:
        if not (region.get('grid') or {}).get('established'):
            skipped.append({
                'region_id': region['id'],
                'reason': 'grid_not_established',
                'note': '网格未建立，不派生片段。',
            })
            continue

        cells = region.get('cells') or []
        header_rows = _rows_of(cells, 'header')
        data_rows = _rows_of(cells, 'data')
        header_cells = [c for row in header_rows for c in row]

        summary = _summary_fragment(region, header_rows, data_rows, doc, page)
        if summary:
            fragments.append(summary)

        for row in data_rows:
            fragments.append(_row_fragment(region, row, header_cells, doc, page))

    return {
        'schema_version': SHADOW_SCHEMA,
        'doc_id': doc,
        'config_id': cfg_id,
        'pdf_page': page,
        'note': ('影子知识片段：可被检索但不参与正式答复。'
                 '复核通过前 eligible_for_numeric_use 恒为 false。'),
        'fragment_count': len(fragments),
        'by_kind': {
            'table_row': sum(1 for f in fragments if f['kind'] == 'table_row'),
            'table_summary': sum(1 for f in fragments if f['kind'] == 'table_summary'),
        },
        'skipped_regions': skipped,
        'fragments': fragments,
        'review_status': 'pending',
        'activation_allowed': False,
        'ingested': False,
    }


def write_shadow_fragments(candidates: Dict[str, Any], output: str | Path, *,
                           doc_id: Optional[str] = None) -> Dict[str, Any]:
    """写出片段。**不覆盖已有文件** —— 旧文件是复核依据。"""
    output = Path(output)
    if output.exists():
        raise FileExistsError(f'输出已存在，拒绝覆盖: {output}')
    result = build_shadow_fragments(candidates, doc_id=doc_id)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    return result
