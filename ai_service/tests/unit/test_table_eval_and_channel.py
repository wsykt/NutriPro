# -*- coding: utf-8 -*-
"""表格专项评测与二级通道的单元测试。

三条要钉住的：
1. **必要条件判定**：缺单位/缺脚注必须判不完整，不能因为"命中行"就算通过。
2. **脚注跟着证据走**：`EvidenceUnit.footnote_markers` 不能是空壳。
   实测过这个 bug —— 身份字典里没带 `footnote_refs`，通道 render() 里
   「含脚注 X，须同时给出」永远不触发，评测里脚注完整性恒为 0%。
3. **单表聚焦开关**：开的时候不能跨表混取，关的时候允许（默认关，实测更优）。
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


# ---------------------------------------------------------------- 必要条件判定

class TestRequiredCheck:
    """`_check_required` 是评测的核心判据，判松了等于没评。"""

    @pytest.fixture(scope="class")
    def f(self):
        from scripts.eval_table_set import _check_required

        return _check_required

    def test_unit_present(self, f):
        r = f({'unit': 'g'}, '乳酪：质量 25（g）', [])
        assert r['ok'] is True

    def test_unit_missing_is_incomplete(self, f):
        """命中行但没单位 → 不完整。这正是"条件完整性"要抓的。"""
        r = f({'unit': 'mg/100g'}, '嘌呤含量≤50', [])
        assert r['ok'] is False
        assert r['missing'] == ['unit:mg/100g']

    def test_footnote_subset(self, f):
        assert f({'footnote_markers': ['*']}, 'x 20（g）', ['*', '1'])['ok'] is True

    def test_footnote_missing(self, f):
        r = f({'footnote_markers': ['*', '1']}, 'x 20（g）', ['1'])
        assert r['ok'] is False
        assert r['missing'] == ['footnote:*']

    def test_header_path_all_required(self, f):
        """表头链路每一层都要出现，缺一层就分不清分组。"""
        r = f({'header_path': ['配餐目标', '男性']}, '蛋白质/g 男性 65', [])
        assert r['ok'] is False
        assert 'header:配餐目标' in r['missing']

    def test_range_text(self, f):
        assert f({'range_text': '50<嘌呤'}, '豆类 50<嘌呤（mg/100g）', [])['ok'] is True

    def test_whitespace_normalized(self, f):
        """表头里的换行不能被当成"内容不同"。"""
        r = f({'header_path': ['能量 (kcal)']}, '能量\n(kcal) 90（kcal）', [])
        assert r['ok'] is True


# ---------------------------------------------------------------- 身份与脚注

class TestIdentityCarriesFootnote:
    def test_footnote_markers_from_fragment(self):
        from kb_forge.evidence_ids import build_identity

        frag = {
            'locator': 'abc12345:p8:p8_grid_0:r2',
            'row': 2, 'text': '早餐：鸡蛋饼',
            'quality_flags': [],
            'footnote_refs': [
                {'marker': '*', 'binding_level': 'cell', 'text': '食药物质'},
                {'marker': '*', 'binding_level': 'cell', 'text': '食药物质'},
                {'marker': '1', 'binding_level': 'table', 'text': '整表说明'},
            ],
        }
        ident = build_identity(frag, source_path='a.md', table_id='表1',
                              audit_ok=True)
        d = ident.to_dict()
        assert d['footnote_markers'] == ['*', '*', '1'], \
            '脚注标记必须带出来，否则通道没法提示"须同时给出"'

    def test_unique_id_is_locator(self):
        from kb_forge.evidence_ids import build_identity

        frag = {'locator': 'abc12345:p8:p8_grid_0:r2', 'row': 2, 'text': 'x'}
        ident = build_identity(frag, source_path='a.md', table_id='表1',
                              audit_ok=True)
        assert ident.unique_chunk_id == 'abc12345:p8:p8_grid_0:r2'

    def test_aliases_empty_by_default(self):
        """评分别名必须显式声明，不能从 id 猜。"""
        from kb_forge.evidence_ids import build_identity

        frag = {'locator': 'abc12345:p8:p8_grid_0:r2', 'row': 2, 'text': 'x'}
        ident = build_identity(frag, source_path='a.md', table_id='表1',
                              audit_ok=True)
        assert ident.eval_aliases == []


# ---------------------------------------------------------------- 通道开关

def _frag(uid, table, text, path='a.md', markers=None):
    return {
        'unique_chunk_id': uid, 'source_path': path, 'table_id': table,
        'text': text, 'quality': 'valid', 'footnote_markers': markers or [],
    }


class TestChannelTableFocus:
    """单表聚焦：开 → 单元同表；关 → 允许跨表。"""

    @pytest.fixture()
    def frags(self):
        return [
            _frag('a:p1:p1_grid_0:r0', '表1坚果', '中脂类坚果类 质量 20 能量 90'),
            _frag('a:p1:p1_grid_0:r1', '表1坚果', '高脂类坚果 质量 15 能量 90'),
            _frag('a:p2:p2_grid_0:r0', '表2食药', '坚果 食药物质 推荐 用量'),
        ]

    def test_focus_keeps_one_table(self, frags):
        from kb_forge.table_channel import build_channel

        ch = build_channel(frags, tokenizer=None, focus_single_table=True)
        r = ch.supplement('坚果 质量 能量 用量',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '应该有单元'
        assert len({u.table_id for u in r['units']}) == 1

    def test_no_focus_may_cross_tables(self, frags):
        from kb_forge.table_channel import build_channel

        ch = build_channel(frags, tokenizer=None, focus_single_table=False)
        r = ch.supplement('坚果 质量 能量 用量',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units']
        # 不强制跨表，只是"允许"；这里只验证不报错且表信息可追溯
        assert all(u.table_id for u in r['units'])

    def test_footnote_text_reaches_render(self, frags):
        """脚注**正文**必须进渲染，不能只给字母。

        只写「含脚注 a，须同时给出」是提醒模型，不是提供条件 ——
        复核复现过：源脚注 `a:仅适用于成年人`，注入文本里没有这句话，
        评分却因为 marker 在场判"完整"。
        """
        from kb_forge.table_channel import build_channel

        f = _frag('a:p3:p3_grid_0:r0', '表3', '油盐 全天用量 植物油 21 盐 5',
                  markers=['*'])
        f['footnotes'] = [{'marker': '*', 'text': '仅适用于成年人',
                           'binding_level': 'cell', 'applies_to': ''}]
        ch = build_channel(frags + [f], tokenizer=None)
        r = ch.supplement('油盐 全天用量 植物油',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        hit = [u for u in r['units'] if '油盐' in u.text]
        assert hit, f"没补到目标行：{[u.text[:20] for u in r['units']]}"
        assert '仅适用于成年人' in hit[0].render(), hit[0].render()

    def test_marker_without_text_is_not_injected(self, frags):
        """有标记但正文缺失 → 不注入（宁可没有，不能给半个条件）。

        只给这一行做候选：否则同文件的其它行会被补进来，
        `reason` 变成 `supplemented`，断言就测不到"这一行被拒"了。
        """
        from kb_forge.table_channel import build_channel

        f = _frag('a:p3:p3_grid_0:r0', '表3', '油盐 全天用量 植物油 21 盐 5',
                  markers=['*'])
        f['footnotes'] = [{'marker': '*', 'text': ''}]
        ch = build_channel([f], tokenizer=None)
        r = ch.supplement('油盐 全天用量 植物油',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'] == [], [u.text for u in r['units']]
        assert r['reason'] == 'footnote_text_missing'

    def test_budget_not_truncated(self, frags):
        """预算不够就整条不注入，不能截断（截断会丢脚注）。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel(frags, tokenizer=None, token_budget=1)
        r = ch.supplement('坚果 质量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'] == []
        assert r['reason'] == 'budget_exceeded'


# ---------------------------------------------------------------- 切分与加权

class TestSplitAndBoost:
    """切分必须确定性；锚点加权必须真的能改变排序。"""

    def test_split_is_deterministic(self):
        """同一个 id 每次落到同一边 —— 否则 dev/test 不可复现。"""
        import hashlib

        ids = ['te-unit-0ad0327c', 'te-unit-1b2c3d4e', 'te-footnote-9f8e7d6c']
        for _ in range(3):
            sides = [int(hashlib.sha256(i.encode()).hexdigest(), 16) % 2 == 0
                     for i in ids]
            assert sides == [int(hashlib.sha256(i.encode()).hexdigest(), 16) % 2 == 0
                             for i in ids]

    def test_anchor_boost_changes_order(self):
        """表标题命中查询时要能加分，否则表级先验等于没接。"""
        from kb_forge.chunk_retriever import ChunkRetriever

        recs = [
            {'id': 'a', 'path': 'a.md', 'anchor': '表2.5坚果类食物交换表',
             'text': '中脂类坚果类 质量 20 能量 90'},
            {'id': 'b', 'path': 'a.md', 'anchor': '表1.2食药物质推荐',
             'text': '坚果 食药物质 推荐 用量'},
        ]
        r = ChunkRetriever(recs)
        base = r.search('坚果类 质量', top_k=2, anchor_boost=0.0)
        boosted = r.search('坚果类 质量', top_k=2, anchor_boost=1.0)
        assert boosted[0].score > base[0].score, '锚点加权没有生效'

    def test_channel_accepts_boost(self):
        from kb_forge.table_channel import build_channel

        frags = [_frag('a:p1:p1_grid_0:r0', '表1坚果', '坚果 质量 20 能量 90')]
        ch = build_channel(frags, tokenizer=None, anchor_boost=0.5)
        r = ch.supplement('坚果 质量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '加权不应导致取不到单元'


# ---------------------------------------------------------------- 来源与歧义

class TestProvenanceInRender:
    """证据必须带来源文件名，同名表必须标出歧义。

    实测 `表2.5坚果类食物交换表` 在《成人肥胖》和《儿童青少年肥胖》里同名存在，
    行标签也一模一样。不带来源的话模型无法判断这条来自哪份指南，
    答案错了也无从发现。
    """

    def test_doc_label_from_path(self):
        from kb_forge.table_channel import _doc_label

        assert _doc_label('18_食养指南原文/食养指南 成人肥胖（2024年版）.md') \
            == '食养指南 成人肥胖（2024年版）'
        # 标准号前缀要去掉，只留人能读的部分
        assert _doc_label('06_团体标准原文/TCNSS 012-2021 健康食堂建设管理规范.md') \
            == '健康食堂建设管理规范'

    def test_title_key_ignores_spaces(self):
        """`表2.5坚果类…` 和 `表2.5 坚果类…` 必须视为同一张表。"""
        from kb_forge.table_channel import _title_key

        assert _title_key('表2.5 坚果类食物交换表') == _title_key('表2.5坚果类食物交换表')

    def test_render_contains_source(self):
        from kb_forge.table_channel import build_channel

        frags = [_frag('a:p1:p1_grid_0:r0', '表1坚果', '坚果 质量 20 能量 90')]
        ch = build_channel(frags, tokenizer=None)
        r = ch.supplement('坚果 质量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units']
        assert '｜a' in r['units'][0].render(), r['units'][0].render()

    def test_ambiguous_title_flagged_across_files(self):
        """同名表出现在两份文件里 → 两条都要带歧义提示。"""
        from kb_forge.table_channel import build_channel

        frags = [
            _frag('a:p1:p1_grid_0:r0', '表2.5 坚果类食物交换表',
                  '中脂类坚果 质量 20', path='a.md'),
            _frag('b:p1:p1_grid_0:r0', '表2.5坚果类食物交换表',
                  '中脂类坚果 质量 20', path='b.md'),
        ]
        ch = build_channel(frags, tokenizer=None)
        r = ch.supplement('中脂类坚果 质量',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units']
        assert r['units'][0].ambiguous_title is True
        assert '同名表' in r['units'][0].render()

    def test_unique_title_not_flagged(self):
        from kb_forge.table_channel import build_channel

        frags = [_frag('a:p1:p1_grid_0:r0', '表1唯一表', '坚果 质量 20')]
        ch = build_channel(frags, tokenizer=None)
        r = ch.supplement('坚果 质量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'][0].ambiguous_title is False
        assert '同名表' not in r['units'][0].render()


# ---------------------------------------------------------------- 多来源补证据

class TestMultiSource:
    """同名表跨文件：允不允许从第二个来源补。

    两份食养指南的表2.1~2.6 全套同名，行标签和值完全一样。
    主召回把另一份排前面时，单来源**必然**补错文件，而且无从发现。
    """

    def _frags(self):
        # 两份文件、同表标题、**行标签相同但数值不同**。
        # 数值相同的话会被 `_evidence_fingerprint` 判成"内容一致"而合并成一条
        # （见 TestDuplicateEvidenceMerge），这里要测的是"两个来源各补一条"，
        # 所以必须给不同值。
        return [
            _frag('aa:p20:p20_grid_0:r1', '表2.2 蔬菜类食物交换表',
                  '蔬菜类（综合） 质量 250 能量 90', path='儿童.md'),
            _frag('bb:p18:p18_grid_0:r1', '表2.2 蔬菜类食物交换表',
                  '蔬菜类（综合） 质量 260 能量 90', path='成人.md'),
        ]

    def _hits(self):
        return [{'path': '儿童.md', 'id': 'x', 'score': 1.0},
                {'path': '成人.md', 'id': 'y', 'score': 0.5}]

    def test_default_only_first_source(self):
        """默认 max_sources=1：行为与原实现一致，只从一个文件补。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel(self._frags(), tokenizer=None,
                           max_source_rank=5, max_units=2)
        r = ch.supplement('蔬菜类 质量', self._hits())
        assert r['units'], '应该有单元'
        assert {u.source_path for u in r['units']} == {'儿童.md'}

    def test_two_sources_each_one_unit(self):
        """max_sources=2 + max_units=2 → 每个来源各 1 条。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel(self._frags(), tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('蔬菜类 质量', self._hits())
        assert {u.source_path for u in r['units']} == {'儿童.md', '成人.md'}
        assert len(r['units']) == 2
        assert r['source_ranks'] == [1, 2]

    def test_same_locator_not_added_twice(self):
        """同一文件在 main_hits 里出现两次，不能补出重复单元。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel(self._frags(), tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000)
        r = ch.supplement('蔬菜类 质量',
                          [{'path': '儿童.md', 'id': 'x', 'score': 1.0},
                           {'path': '儿童.md', 'id': 'x2', 'score': 0.9}])
        ids = [u.unique_chunk_id for u in r['units']]
        assert len(ids) == len(set(ids))

    def test_rank_guard_applies_to_second_source(self):
        """靠后来源仍受 strict_after_rank 守卫：标签不在问题里就不补。

        守卫是"别把某处有张表当成找到了证据"的唯一闸门，
        多来源不能把它绕过 —— 否则放宽窗口就等于无条件补表。
        """
        from kb_forge.table_channel import build_channel

        frags = [
            _frag('aa:p20:p20_grid_0:r1', '表1甲', '胡萝卜 质量 100', path='a.md'),
            _frag('bb:p18:p18_grid_0:r1', '表2乙', '乳酪 质量 25', path='b.md'),
        ]
        ch = build_channel(frags, tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=2000,
                           strict_after_rank=1)
        # 查询里没有「乳酪」，第二来源（rank=2 > 1）应被守卫拦掉
        r = ch.supplement('胡萝卜 质量',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0},
                           {'path': 'b.md', 'id': 'y', 'score': 0.5}])
        assert {u.source_path for u in r['units']} == {'a.md'}

    def test_budget_stops_across_sources(self):
        """预算不够时跨来源也要停，不能为了凑两个来源而截断。"""
        from kb_forge.table_channel import build_channel

        ch = build_channel(self._frags(), tokenizer=None, max_source_rank=5,
                           max_units=2, max_sources=2, token_budget=1)
        r = ch.supplement('蔬菜类 质量', self._hits())
        assert r['units'] == []
        assert r['reason'] == 'budget_exceeded'

    def test_reason_is_supplemented_when_units_exist(self):
        """补到了东西就不该再报 footnote_text_missing。

        原来只要有任意一行因缺正文被跳过，`reason` 就一直是
        `footnote_text_missing`，评测把它归成"通道拦截"，
        掩盖了"补到了别的行"这个事实。
        """
        from kb_forge.table_channel import build_channel

        good = _frag('aa:p20:p20_grid_0:r1', '表1甲', '蔬菜类（综合） 质量 250',
                     path='a.md')
        bad = _frag('aa:p20:p20_grid_0:r9', '表1甲', '缺正文 质量 1',
                    path='a.md', markers=['*'])
        bad['footnotes'] = [{'marker': '*', 'text': ''}]
        ch = build_channel([good, bad], tokenizer=None, max_units=2)
        r = ch.supplement('蔬菜类 缺正文 质量',
                          [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'], '至少应补到一条'
        assert all('缺正文' not in u.text for u in r['units']), '缺正文的行不该进来'
        assert r['reason'] == 'supplemented', r['reason']
