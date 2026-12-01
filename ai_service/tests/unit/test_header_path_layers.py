# -*- coding: utf-8 -*-
"""分层表头匹配的反例（docs/91 §三）。

为什么单独一个文件
------------------
`_header_path` 原来只有一句 `covering if covering else centering`，
**全局**二选一。父表头覆盖整个值格时，下一层只"中心落入"的叶子表头被整层丢掉。
实测语料上 34 处 / 10 张表是这个形态。

这个 bug 之所以能活这么久，是因为它在"正常的简单表"上完全看不出问题 ——
只有"父覆盖 + 子只中心匹配"这种组合才暴露。所以反例必须逐个钉住，
不能只留一个"跑通了"的集成测试。
"""

from __future__ import annotations

import pytest

from kb_forge.shadow_fragments import _header_path, _header_path_detail


def _cell(row: int, column: int, text: str, x0: float, x1: float,
          role: str = 'header') -> dict:
    """造一个能被 cell_text_without_markers 读的格。

    那个函数按 token 重建文本（要剔除水印字），所以 tokens 必须给。
    size 统一 10，不会被判成水印。
    """
    return {
        'row': row, 'column': column, 'role': role,
        'bbox': (x0, 0.0, x1, 10.0),
        'presented_text': text,
        'tokens': [{'char': ch, 'size': 10.0} for ch in text],
    }


class TestParentCoverChildCenter:
    """反例 1：父表头完全覆盖，叶子表头只覆盖中心 —— 叶子不能丢。"""

    def test_both_layers_kept(self):
        headers = [
            _cell(0, 0, '提供能量和营养成分', 0, 100),
            _cell(1, 1, '蛋白质(g)', 20, 40),
        ]
        target = _cell(2, 1, '5.5', 25, 45, role='data')
        path, refs, amb = _header_path_detail(headers, target)
        assert path == ['提供能量和营养成分', '蛋白质(g)'], path
        assert refs == ['r0c0', 'r1c1']
        assert amb == []

    def test_old_behaviour_would_drop_leaf(self):
        """把"全局覆盖优先"的旧判据写出来，确认它确实会丢掉叶子。

        这条断言的价值：如果哪天有人把逻辑改回全局二选一，这里会先红。
        """
        headers = [
            _cell(0, 0, '提供能量和营养成分', 0, 100),
            _cell(1, 1, '蛋白质(g)', 20, 40),
        ]
        target = _cell(2, 1, '5.5', 25, 45, role='data')
        b = target['bbox']
        covering = [h for h in headers
                    if h['bbox'][0] <= b[0] and h['bbox'][2] >= b[2]]
        old = [h['presented_text'] for h in covering]
        assert old == ['提供能量和营养成分'], '旧判据应该只剩父表头'
        assert _header_path(headers, target) != old, '新判据必须比旧判据多一层'


class TestCrossColumnValue:
    """反例 2：值格横跨男女两列 —— 不能硬归给某一列。"""

    def test_not_assigned_to_either_leaf(self):
        headers = [
            _cell(0, 0, '配餐目标', 0, 100),
            _cell(1, 1, '男性', 10, 50),
            _cell(1, 2, '女性', 50, 90),
        ]
        target = _cell(2, 1, '9450(2250)', 10, 90, role='data')
        path, refs, amb = _header_path_detail(headers, target)
        # 叶层两个不同候选 → 这一层留空；父层照常
        assert path == ['配餐目标'], path
        assert refs == ['r0c0']
        assert amb and 'row1' in amb[0], amb

    def test_single_side_still_works(self):
        """值格只落在一侧时，正常归到那一侧。"""
        headers = [
            _cell(0, 0, '配餐目标', 0, 100),
            _cell(1, 1, '男性', 10, 50),
            _cell(1, 2, '女性', 50, 90),
        ]
        target = _cell(2, 1, '65', 12, 48, role='data')
        path, _refs, amb = _header_path_detail(headers, target)
        assert path == ['配餐目标', '男性'], path
        assert amb == []


class TestDuplicateTextCandidates:
    """反例 3：同一层多个候选但文本相同 —— 不是歧义。"""

    def test_same_text_is_not_ambiguous(self):
        headers = [
            _cell(0, 0, '蛋白质(g)', 0, 40),
            _cell(0, 1, '蛋白质(g)', 40, 80),
        ]
        target = _cell(1, 0, '5.5', 5, 35, role='data')
        path, _refs, amb = _header_path_detail(headers, target)
        assert path == ['蛋白质(g)']
        assert amb == []


class TestHeaderOrder:
    """反例 4：表头必须在数据行上方，不能反向绑定。"""

    def test_header_below_data_is_ignored(self):
        headers = [
            _cell(0, 0, '上层', 0, 100),
            _cell(5, 0, '下方子表头', 0, 100),   # 在数据行下面
        ]
        target = _cell(2, 1, '3', 10, 30, role='data')
        path, _refs, _amb = _header_path_detail(headers, target)
        assert '下方子表头' not in path, path
        assert path == ['上层']

    def test_require_above_can_be_turned_off(self):
        """开关存在是为了排查，不是给生产用的默认。"""
        headers = [
            _cell(0, 0, '上层', 0, 100),
            _cell(5, 0, '下方子表头', 0, 100),
        ]
        target = _cell(2, 1, '3', 10, 30, role='data')
        path, _refs, _amb = _header_path_detail(headers, target,
                                                require_above=False)
        assert '下方子表头' in path, path


class TestLegitShapes:
    """反例 5/6/7：只有父标题、同名叶子分属不同组、合法不同深度。"""

    def test_only_parent_title(self):
        headers = [_cell(0, 0, '食物举例', 0, 100)]
        target = _cell(1, 1, '奶酪、干酪', 10, 90, role='data')
        path, refs, amb = _header_path_detail(headers, target)
        assert path == ['食物举例']
        assert refs == ['r0c0']
        assert amb == []

    def test_same_leaf_in_two_groups(self):
        """两组各有一个「蛋白质(g)」，值格落在左组 —— 只取左组那条路径。"""
        headers = [
            _cell(0, 0, '生重', 0, 50),
            _cell(0, 1, '熟重', 50, 100),
            _cell(1, 0, '蛋白质(g)', 0, 50),
            _cell(1, 1, '蛋白质(g)', 50, 100),
        ]
        target = _cell(2, 0, '5.5', 5, 45, role='data')
        path, refs, amb = _header_path_detail(headers, target)
        assert path == ['生重', '蛋白质(g)'], path
        assert refs == ['r0c0', 'r1c0']
        assert amb == []

    def test_different_depth_is_legal(self):
        """两列深度不同（1 级 vs 2 级）都是合法的，不该被当成缺陷。

        「质量(g)」本来就在合并表头之外，只有一层；
        「蛋白质(g)」挂在「提供能量和营养成分」下面，有两层。
        """
        headers = [
            _cell(0, 0, '提供能量和营养成分', 20, 100),
            _cell(1, 1, '蛋白质(g)', 20, 60),
            _cell(1, 2, '脂肪(g)', 60, 100),
        ]
        q = _cell(2, 1, '25(g)', 0, 20, role='data')     # 质量列
        p = _cell(2, 2, '5.5', 20, 60, role='data')      # 蛋白质列
        assert _header_path(headers, q) == []
        assert _header_path(headers, p) == ['提供能量和营养成分', '蛋白质(g)']


# ---------------------------------------------------------------- 叶子审核

class TestHeaderLeafAudit:
    """审核项要能**真的抓到**缺叶子，否则又是一次"100% 通过"。

    旧审核只要求 `header_path` 非空 —— 一行挂着分组名就算过。
    这里逐条钉住"什么算过、什么算不过"。
    """

    def _frag(self, values, amb_cols=None):
        return {'values': values, 'header_ambiguous_columns': amb_cols or []}

    def _cells(self, mapping):
        return {ref: {'role': 'header', 'row': r} for ref, r in mapping.items()}

    def test_group_name_only_fails(self):
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 3, 'header_path': ['提供能量和营养成分'],
                         'header_cell_refs': ['r0c1']}])
        r = check_header_leaf(f, self._cells({'r0c1': 0}),
                              {'提供能量和营养成分'})
        assert r['ok'] is False
        assert '缺叶子' in r['note']

    def test_cross_column_is_allowed(self):
        """跨列值格只有分组名是**合法**的（p8 配餐目标就长这样）。"""
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 1, 'header_path': ['配餐目标'],
                         'header_cell_refs': ['r0c1']}], amb_cols=[1])
        r = check_header_leaf(f, self._cells({'r0c1': 0}), {'配餐目标'})
        assert r['ok'] is True, r

    def test_two_level_path_passes(self):
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 3,
                         'header_path': ['提供能量和营养成分', '蛋白质(g)'],
                         'header_cell_refs': ['r0c1', 'r1c3']}])
        r = check_header_leaf(f, self._cells({'r0c1': 0, 'r1c3': 1}),
                              {'提供能量和营养成分'})
        assert r['ok'] is True, r

    def test_ref_count_mismatch_fails(self):
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 3,
                         'header_path': ['提供能量和营养成分', '蛋白质(g)'],
                         'header_cell_refs': ['r0c1']}])
        r = check_header_leaf(f, self._cells({'r0c1': 0}),
                              {'提供能量和营养成分'})
        assert r['ok'] is False
        assert '引用' in r['note']

    def test_ref_to_data_cell_fails(self):
        """引用必须指向 header 格。指向数据格说明路径是拼出来的。"""
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 3, 'header_path': ['蛋白质(g)'],
                         'header_cell_refs': ['r2c3']}])
        cells = {'r2c3': {'role': 'data', 'row': 2}}
        r = check_header_leaf(f, cells, set())
        assert r['ok'] is False
        assert '不是表头格' in r['note']

    def test_row_order_reversed_fails(self):
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([{'column': 3,
                         'header_path': ['提供能量和营养成分', '蛋白质(g)'],
                         'header_cell_refs': ['r1c3', 'r0c1']}])
        r = check_header_leaf(f, self._cells({'r1c3': 1, 'r0c1': 0}),
                              {'提供能量和营养成分'})
        assert r['ok'] is False
        assert '行序倒置' in r['note']

    def test_different_depth_between_columns_passes(self):
        """不同列深度不同是合法的，审核不能要求"深度一致"。"""
        from scripts.audit_fragments_v2 import check_header_leaf

        f = self._frag([
            {'column': 1, 'header_path': ['质量(g)'], 'header_cell_refs': ['r1c1']},
            {'column': 2, 'header_path': ['提供能量和营养成分', '蛋白质(g)'],
             'header_cell_refs': ['r0c2', 'r1c2']},
        ])
        r = check_header_leaf(f, self._cells({'r1c1': 1, 'r0c2': 0, 'r1c2': 1}),
                              {'提供能量和营养成分'})
        assert r['ok'] is True, r


# ---------------------------------------------------------------- 序列化

class TestEvidenceFieldsPlumbing:
    """结构化证据要能从片段一路走到渲染。

    这条链路上每一站都可能"静默丢字段"：dataclass 加了但 `to_dict` 手写
    列表没跟上、`_frag_chunks` 只挑部分键、通道构造时忘了传。
    任何一处漏掉，下游都只是回退到紧凑检索串 —— 看起来跑完了，其实没生效。
    """

    def _frag(self):
        return {
            'locator': 'abc12345:p20:p20_grid_1:r11', 'row': 11,
            'text': '乳酪：能量(kcal) 90（kcal）',
            'label': '乳酪',
            'quality_flags': [],
            'footnote_refs': [],
            'evidence_fields': {
                'row_label': '乳酪',
                'values': [
                    {'header_path': ['提供能量和营养成分', '能量(kcal)'],
                     'header_cell_refs': ['r0c2', 'r1c2'],
                     'value_text': '90（kcal）', 'value_cell_ref': 'r11c2',
                     'unit': 'kcal', 'basis': None, 'basis_source': 'unresolved'},
                ],
                'footnotes': [],
            },
        }

    def test_identity_serializes_evidence_fields(self):
        from kb_forge.evidence_ids import build_identity

        ident = build_identity(self._frag(), source_path='a.md',
                               table_id='表2.6', audit_ok=True)
        d = ident.to_dict()
        assert d['evidence_fields'], 'to_dict 漏了 evidence_fields'
        assert d['evidence_fields']['values'][0]['header_path'] == [
            '提供能量和营养成分', '能量(kcal)']

    def test_render_uses_full_header_path(self):
        """渲染必须带上层分组名 —— 否则 group 类判分永远缺条件。"""
        from kb_forge.table_channel import build_channel

        f = self._frag()
        ch = build_channel([{'unique_chunk_id': f['locator'],
                             'source_path': 'a.md', 'table_id': '表2.6',
                             'text': f['text'], 'quality': 'valid',
                             'label': f['label'],
                             'evidence_fields': f['evidence_fields']}],
                           tokenizer=None)
        r = ch.supplement('乳酪 能量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '应该补到单元'
        text = r['units'][0].render()
        assert '提供能量和营养成分' in text, text
        assert '能量(kcal)' in text, text

    def test_render_falls_back_without_fields(self):
        """旧片段没有 evidence_fields 时退回紧凑串，不能崩、不能空。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel([{'unique_chunk_id': 'a:p1:p1_grid_0:r1',
                             'source_path': 'a.md', 'table_id': '表1',
                             'text': '乳酪 能量 90', 'quality': 'valid',
                             'label': '乳酪'}], tokenizer=None)
        r = ch.supplement('乳酪 能量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units']
        assert '乳酪 能量 90' in r['units'][0].render()

    def test_group_once_then_leaves(self):
        """同组只写一次分组名，组内列叶子 + 值，顺序按源表列序。"""
        from kb_forge.table_channel import EvidenceUnit

        u = EvidenceUnit(
            unique_chunk_id='x', source_path='a.md', table_id='表2.1',
            text='', score=1.0, quality='valid', doc_label='指南',
            evidence_fields={'row_label': '杂豆类', 'values': [
                {'header_path': ['质量(g)'], 'value_text': '25（g）'},
                {'header_path': ['提供能量和营养成分', '能量(kcal)'],
                 'value_text': '90（kcal）'},
                {'header_path': ['提供能量和营养成分', '蛋白质(g)'],
                 'value_text': '5.5（g）'},
            ], 'footnotes': []})
        out = u.render()
        assert out.count('提供能量和营养成分') == 1, out
        assert '能量(kcal) 90（kcal），蛋白质(g) 5.5（g）' in out, out
        assert out.index('质量(g)') < out.index('提供能量和营养成分'), '列序被打乱'


# ---------------------------------------------------------------- 同名表合并

class TestDuplicateEvidenceMerge:
    """两份同名表内容**逐字相同**时合并，内容不同时标冲突。

    实测 17/34 题的第二条证据与第一条完全一样（两份食养指南同一套表）。
    合并省 token，但判据必须严格：只比数值不够，`25` 在 g 和 mg 下是两个答案。
    """

    def _frag(self, uid, path, value='25（g）', unit='g', label='乳酪',
              head=None):
        return {
            'unique_chunk_id': uid, 'source_path': path, 'table_id': '表2.6',
            'text': f'{label} 质量(g) {value}', 'quality': 'valid',
            'label': label,
            'evidence_fields': {
                'row_label': label,
                'values': [{'header_path': head or ['质量(g)'],
                            'header_cell_refs': ['r1c1'],
                            'value_text': value, 'value_cell_ref': 'r11c1',
                            'unit': unit}],
                'footnotes': [],
            },
        }

    def _hits(self):
        return [{'path': '儿童.md', 'id': 'x', 'score': 1.0},
                {'path': '成人.md', 'id': 'y', 'score': 0.5}]

    def test_identical_merged(self):
        from kb_forge.table_channel import build_channel

        frags = [self._frag('a:p1:p1_grid_0:r1', '儿童.md'),
                 self._frag('b:p1:p1_grid_0:r1', '成人.md')]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('乳酪 质量', self._hits())
        assert len(r['units']) == 1, [u.render() for u in r['units']]
        assert r['merged'] == 1
        assert r['units'][0].also_in, '合并后要记另一份来源'
        assert '另见同名表' in r['units'][0].render()

    def test_different_value_not_merged(self):
        from kb_forge.table_channel import build_channel

        frags = [self._frag('a:p1:p1_grid_0:r1', '儿童.md', value='25（g）'),
                 self._frag('b:p1:p1_grid_0:r1', '成人.md', value='30（g）')]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('乳酪 质量', self._hits())
        assert len(r['units']) == 2
        assert all(u.conflict for u in r['units']), '数值不同必须标冲突'
        assert '不一致' in r['units'][0].render()

    def test_different_unit_not_merged(self):
        """值一样但单位不同 —— 不能合并，这是量纲差异。"""
        from kb_forge.table_channel import build_channel

        frags = [self._frag('a:p1:p1_grid_0:r1', '儿童.md', value='25', unit='g'),
                 self._frag('b:p1:p1_grid_0:r1', '成人.md', value='25', unit='mg')]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('乳酪 质量', self._hits())
        assert len(r['units']) == 2
        assert all(u.conflict for u in r['units'])

    def test_different_header_not_merged(self):
        """值一样、单位一样，但挂在不同的表头下（不同人群/不同列）—— 不能合并。"""
        from kb_forge.table_channel import build_channel

        frags = [self._frag('a:p1:p1_grid_0:r1', '儿童.md', value='25（g）',
                            head=['质量(g)']),
                 self._frag('b:p1:p1_grid_0:r1', '成人.md', value='25（g）',
                            head=['提供能量和营养成分', '蛋白质(g)'])]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('乳酪 质量', self._hits())
        assert len(r['units']) == 2

    def test_legacy_fragments_merge_by_text(self):
        """旧片段没有 evidence_fields 时按 text 判，同样能合并。"""
        from kb_forge.table_channel import build_channel

        frags = [
            {'unique_chunk_id': 'a:p1:p1_grid_0:r1', 'source_path': '儿童.md',
             'table_id': '表2.6', 'text': '乳酪 质量 25', 'quality': 'valid',
             'label': '乳酪'},
            {'unique_chunk_id': 'b:p1:p1_grid_0:r1', 'source_path': '成人.md',
             'table_id': '表2.6', 'text': '乳酪 质量 25', 'quality': 'valid',
             'label': '乳酪'},
        ]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('乳酪 质量', self._hits())
        assert len(r['units']) == 1
        assert r['merged'] == 1


# ---------------------------------------------------------------- 计量基准

class TestBasisResolution:
    """基准只从原文抽，抽不到就**明说没声明**，不推断。

    `表2.2蔬菜类食物交换表` 标题没有 `（/份）`、脚注也没写每份，
    那个 `250（g）` 到底是每份还是每 100g 是两个答案。
    实测 13 张表里只有 2 张标题带基准。
    """

    def _fields(self, value='250（g）'):
        return {'row_label': '蔬菜类', 'values': [
            {'header_path': ['质量(g)'], 'value_text': value, 'unit': 'g'}]}

    def test_from_title(self):
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表2.1谷薯杂豆类食物交换表（/份）', [], self._fields())
        assert b == '每份'
        assert src == 'table_title'

    def test_from_footnote(self):
        from kb_forge.table_channel import _resolve_basis

        notes = [{'marker': 'a', 'text': '表中给出的每份食品质量均为可食部质量。'}]
        b, src = _resolve_basis('表2.2蔬菜类食物交换表', notes, self._fields())
        assert '每份' in b
        assert src == 'footnote:a'

    def test_title_wins_over_footnote(self):
        from kb_forge.table_channel import _resolve_basis

        notes = [{'marker': 'a', 'text': '每份食品质量均为可食部质量。'}]
        b, src = _resolve_basis('表2.6大豆、乳及其制品食物交换表（/份）',
                                notes, self._fields())
        assert b == '每份'
        assert src == 'table_title'

    def test_unresolved_flagged(self):
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表2.2蔬菜类食物交换表', [], self._fields())
        assert b == ''
        assert src == 'unresolved'

    def test_label_only_row_not_flagged(self):
        """没有数值的标签行谈不上基准，不该被标"未声明"。"""
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表2.2蔬菜类食物交换表', [],
                                self._fields(value='蔬菜类'))
        assert (b, src) == ('', '')

    def test_render_shows_basis(self):
        from kb_forge.table_channel import EvidenceUnit

        u = EvidenceUnit(unique_chunk_id='x', source_path='a.md',
                         table_id='表2.1（/份）', text='蔬菜类 250（g）',
                         score=1.0, quality='valid',
                         evidence_fields=self._fields())
        u.basis, u.basis_source = '每份', 'table_title'
        assert '（基准：每份）' in u.render()

    def test_render_flags_missing_basis(self):
        from kb_forge.table_channel import EvidenceUnit

        u = EvidenceUnit(unique_chunk_id='x', source_path='a.md',
                         table_id='表2.2蔬菜类食物交换表', text='蔬菜类 250（g）',
                         score=1.0, quality='valid',
                         evidence_fields=self._fields())
        u.basis, u.basis_source = '', 'unresolved'
        assert '基准未在原文声明' in u.render()

    def test_from_header_ratio(self):
        """表头 `mg/g蛋白质` → 基准是"每 g蛋白质"，不是"每 g"。"""
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表B.1常见食物PDCAAS值和DIAAS值', [], {
            'values': [{'header_path': ['含量', '赖氨酸', 'mg/g蛋白质'],
                        'value_text': '70'}]})
        assert b == '每 g蛋白质', b
        assert src == 'header_ratio'

    def test_column_separator_is_not_ratio(self):
        """`质量 / g` 里的斜杠是列名分隔，不能当成"每 g"。"""
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表A.2计算举例', [], {
            'values': [{'header_path': ['含量', '质量', 'g'],
                        'value_text': '100'}]})
        assert (b, src) == ('', 'unresolved')

    def test_from_row_label_per_day(self):
        from kb_forge.table_channel import _resolve_basis

        b, src = _resolve_basis('表3膳食食物量为基础的营养配餐目标', [], {
            'values': [{'header_path': ['奶类/g'], 'value_text': '300'}]},
            '1人1日配餐目标')
        assert b == '每人每日'
        assert src == 'row_label'


# ---------------------------------------------------------------- 唯一精确匹配

class TestUniqueExactLabel:
    """相邻标签混淆时，唯一精确匹配优先。

    `4 岁3 月` vs `2 岁3 月`、`15.0～` vs `6.0～` —— 同表相邻行，
    bigram 重叠高，软加权压不住；但用户问的是哪一个标签是硬信号。
    """

    def _ch(self):
        from kb_forge.table_channel import build_channel

        frags = [
            {'unique_chunk_id': 'a:p40:p40_grid_1:r3', 'source_path': 'a.md',
             'table_id': '表5.3BMI', 'quality': 'valid', 'label': '2 岁3 月',
             'text': '2 岁3 月 男童 17.2 女童 16.9'},
            {'unique_chunk_id': 'a:p40:p40_grid_1:r11', 'source_path': 'a.md',
             'table_id': '表5.3BMI', 'quality': 'valid', 'label': '4 岁3 月',
             'text': '4 岁3 月 男童 15.4 女童 15.2'},
        ]
        return build_channel(frags, tokenizer=None, max_units=1,
                             label_boost=3.0)

    def test_exact_label_wins(self):
        r = self._ch().supplement('「4 岁3 月」的「男童」是多少？',
                                  [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '应该补到单元'
        assert r['units'][0].unique_chunk_id == 'a:p40:p40_grid_1:r11', \
            r['units'][0].text

    def test_no_intervention_without_boost(self):
        """label_boost=0 时不做硬干预（保持基线排序）。"""
        from kb_forge.table_channel import build_channel

        frags = [
            {'unique_chunk_id': 'a:p40:p40_grid_1:r3', 'source_path': 'a.md',
             'table_id': '表5.3BMI', 'quality': 'valid', 'label': '2 岁3 月',
             'text': '2 岁3 月 男童 17.2 女童 16.9'},
            {'unique_chunk_id': 'a:p40:p40_grid_1:r11', 'source_path': 'a.md',
             'table_id': '表5.3BMI', 'quality': 'valid', 'label': '4 岁3 月',
             'text': '4 岁3 月 男童 15.4 女童 15.2'},
        ]
        ch = build_channel(frags, tokenizer=None, max_units=1)
        r = ch.supplement('「4 岁3 月」的「男童」是多少？',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        # 不保证是 r11，只要不崩、有结果
        assert r['units']

    def test_ambiguous_labels_not_forced(self):
        """多行都完整匹配时不猜（`3～` 这种标签没有区分度）。"""
        from kb_forge.table_channel import build_channel

        frags = [
            {'unique_chunk_id': 'a:p12:p12_grid_0:r11', 'source_path': 'a.md',
             'table_id': '表A.4', 'quality': 'valid', 'label': '3～',
             'text': '3～ 赖氨酸 69'},
            {'unique_chunk_id': 'a:p12:p12_grid_0:r13', 'source_path': 'a.md',
             'table_id': '表A.4', 'quality': 'valid', 'label': '3～4',
             'text': '3～4 赖氨酸 71'},
        ]
        ch = build_channel(frags, tokenizer=None, max_units=1, label_boost=3.0)
        r = ch.supplement('「3～」的「赖氨酸」是多少？',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '不该因为歧义就不给结果'


# ---------------------------------------------------------------- 适用人群

class TestPopulationResolution:
    """人群：表标题 > 来源文件 > 不标。

    通用标准（健康食堂、预包装食品标示）**没有人群限定是对的**，
    不该写"未限定人群"制造噪声 —— 这点和基准不一样。
    """

    def test_title_wins(self):
        from kb_forge.table_channel import _resolve_population

        p, src = _resolve_population(
            '表5.46～17岁儿童青少年性别年龄别BMI筛查超重与肥胖界值',
            '食养指南 成人肥胖（2024年版）', {})
        assert p == '儿童青少年', p
        assert src == 'table_title'

    def test_longest_word_first(self):
        """`儿童青少年` 不能被 `儿童` 截断。"""
        from kb_forge.table_channel import _resolve_population

        p, _ = _resolve_population('表X儿童青少年膳食', '', {})
        assert p == '儿童青少年', p

    def test_from_doc_label(self):
        from kb_forge.table_channel import _resolve_population

        p, src = _resolve_population('表2.2蔬菜类食物交换表',
                                     '食养指南 成人肥胖（2024年版）', {})
        assert p == '成人'
        assert src == 'doc_label'

    def test_general_standard_not_flagged(self):
        """通用标准不标人群，也不标"未限定"。"""
        from kb_forge.table_channel import _resolve_population

        p, src = _resolve_population('表3膳食食物量为基础的营养配餐目标',
                                     'TCNSS 012-2021 健康食堂建设管理规范', {})
        assert (p, src) == ('', '')

    def test_render_shows_population(self):
        from kb_forge.table_channel import EvidenceUnit

        u = EvidenceUnit(unique_chunk_id='x', source_path='a.md',
                         table_id='表5.4BMI', text='6.0～ 男生 超重 16.4',
                         score=1.0, quality='valid')
        u.population, u.population_source = '儿童青少年', 'table_title'
        assert '（适用：儿童青少年）' in u.render()

    def test_render_omits_when_general(self):
        from kb_forge.table_channel import EvidenceUnit

        u = EvidenceUnit(unique_chunk_id='x', source_path='a.md',
                         table_id='表3配餐目标', text='奶类 300',
                         score=1.0, quality='valid')
        assert '适用' not in u.render()
