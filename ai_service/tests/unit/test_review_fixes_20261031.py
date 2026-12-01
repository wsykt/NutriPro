# -*- coding: utf-8 -*-
"""复核（docs/80-知识库最新实现独立复核）六条问题的**反向样例**。

每个用例都对应一条"原实现会误判通过"的输入。修复后必须按预期失败。
如果哪天有人把判据改回去，这些用例会红 —— 这是它们的唯一作用。

对应的 P1/P2：
    P1-1 审核未接线、缺审核默认 valid      → TestAuditGate
    P1-2 脚注只传标记、正文丢失仍判完整    → TestFootnoteText
    P1-3 单位子串匹配（mg 通过 g）         → TestUnitMatch
    P1-4 来源审核判据永远为真              → TestSourceChecks
    P2-5 跨文件同区域号被当成同表          → TestTableIdentity
    P2-6 dev/test 共享表                   → TestSplitByTable
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

PDF_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "..", "..", "知识库工作包", "01-原始资料", "官方原件")


# ---------------------------------------------------------------- P1-1 审核门禁

class TestAuditGate:
    """没审过 ≠ 审核通过。"""

    def test_missing_audit_file_raises(self):
        from scripts.eval_v2 import load_audit

        with pytest.raises(FileNotFoundError):
            load_audit('/definitely/not/here/audit.json')

    def test_bad_json_raises(self):
        from scripts.eval_v2 import load_audit

        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False,
                                         encoding='utf-8') as fh:
            fh.write('{not json')
            path = fh.name
        try:
            with pytest.raises(ValueError):
                load_audit(path)
        finally:
            os.unlink(path)

    def test_empty_rows_raises(self):
        """空审核文件不能当"全部通过"。"""
        from scripts.eval_v2 import load_audit

        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False,
                                         encoding='utf-8') as fh:
            json.dump({'rows': []}, fh)
            path = fh.name
        try:
            with pytest.raises(ValueError):
                load_audit(path)
        finally:
            os.unlink(path)

    def test_no_audit_record_is_unknown_not_valid(self):
        """原实现 `classify_quality({}, None)` 返回 valid，理由写"审核通过"。"""
        from kb_forge.evidence_ids import QUALITY_UNKNOWN, classify_quality

        q = classify_quality({}, None)
        assert q['quality'] == QUALITY_UNKNOWN
        assert '审核通过' not in q['reason']

    def test_unknown_row_excluded_from_channel(self):
        """unknown 不能被当成可用证据注入。"""
        from kb_forge.table_channel import build_channel

        frags = [{'unique_chunk_id': 'a:p1:p1_grid_0:r0', 'source_path': 'a.md',
                  'table_id': '表1', 'text': '坚果 质量 20', 'quality': 'unknown',
                  'footnote_markers': []}]
        ch = build_channel(frags, tokenizer=None)
        r = ch.supplement('坚果 质量', [{'path': 'a.md', 'id': 'x', 'score': 1.0}])
        assert r['units'] == [], 'unknown 质量的片段被注入了'


# ---------------------------------------------------------------- P1-2 脚注正文

class TestFootnoteText:
    """标记在场 ≠ 条件给了。"""

    def test_marker_only_is_not_complete(self):
        """证据里只有「含脚注 a」，没有「仅适用于成年人」→ 不能判完整。"""
        from scripts.eval_table_set import _check_required

        r = _check_required(
            {'footnote_markers': ['a'],
             'footnote_texts': [{'marker': 'a', 'text': '仅适用于成年人'}]},
            '能量：200（kcal）（含脚注 a，正文缺失）', ['a'])
        assert r['ok'] is False
        assert any(x.startswith('footnote_text') for x in r['missing'])

    def test_text_present_is_complete(self):
        from scripts.eval_table_set import _check_required

        r = _check_required(
            {'footnote_texts': [{'marker': 'a', 'text': '仅适用于成年人'}]},
            '能量：200（kcal）（脚注：a：仅适用于成年人）', ['a'])
        assert r['ok'] is True

    def test_wrong_text_same_marker_fails(self):
        """同标记但正文不对 → 也要失败（防止"有 a 就算过"）。"""
        from scripts.eval_table_set import _check_required

        r = _check_required(
            {'footnote_texts': [{'marker': 'a', 'text': '仅适用于老年人'}]},
            '能量：200（kcal）（脚注：a：仅适用于成年人）', ['a'])
        assert r['ok'] is False


# ---------------------------------------------------------------- P1-3 单位

class TestUnitMatch:
    """`mg` 不能通过 `g` 的要求。"""

    @pytest.mark.parametrize('required,text,expect', [
        ('g', '质量 25（mg）', False),          # 核心反例
        ('g', '质量 25（mg/100g）', False),      # 分母里的 g 也不算
        ('g', '质量 25（g）', True),
        ('mg', '质量 25（mg）', True),
        ('mg/100g', '嘌呤 50（mg/100g）', True),
        ('g', '能量 90（kcal）', False),
        ('kcal', '能量 90（kcal）', True),
    ])
    def test_unit_structured(self, required, text, expect):
        from scripts.eval_table_set import _unit_ok

        assert _unit_ok(required, text) is expect

    def test_unit_tokens_keep_denominator(self):
        from scripts.eval_table_set import _unit_tokens

        assert 'mg/100g' in _unit_tokens('嘌呤（mg/100g）')
        assert 'mg' not in _unit_tokens('嘌呤（mg/100g）')


# ---------------------------------------------------------------- P1-4 来源审核

class TestSourceChecks:
    """来源判据必须用真实页数和页尺寸。"""

    FACTS = {'page_count': 12,
             'page_sizes': [(595.3, 842.0)] * 12}

    def test_page_beyond_count_fails(self):
        from scripts.audit_fragments_v2 import source_checks

        r = source_checks(9999, [10, 10, 100, 100], self.FACTS)
        assert r['page_in_range'] is False

    def test_bbox_outside_page_fails(self):
        from scripts.audit_fragments_v2 import source_checks

        r = source_checks(3, [-100, -100, 100000, 100000], self.FACTS)
        assert r['bbox_in_page'] is False

    def test_normal_bbox_passes(self):
        from scripts.audit_fragments_v2 import source_checks

        r = source_checks(3, [60, 200, 520, 400], self.FACTS)
        assert all(r.values())

    def test_export_mismatch_detected(self):
        """指定了导出物但文件里没有 → 必须判失败，不能默认通过。"""
        from pathlib import Path

        from scripts.audit_fragments_v2 import audit_document

        pdfs = sorted(Path(PDF_DIR).glob('*.pdf')) if os.path.isdir(PDF_DIR) else []
        if not pdfs:
            pytest.skip('原件不存在')
        # 用最小的一份（蛋白质质量标示规范，2 行）
        target = next((p for p in pdfs if '蛋白质质量标示' in p.name), pdfs[0])
        d = audit_document(target, exported={})
        assert d['rows'], '这份 PDF 应该产出数据行'
        assert all(r['export_ok'] is False for r in d['rows'])
        assert all(r['all_ok'] is False for r in d['rows'])


# ---------------------------------------------------------------- P2-5 表身份

class TestTableIdentity:
    """不同文件的相同区域号不是同一张表。"""

    def test_key_includes_source_hash(self):
        from scripts.eval_table_set import _table_key_from_uid

        a = _table_key_from_uid('aaaaaaaa:p1:p1_grid_0:r0')
        b = _table_key_from_uid('bbbbbbbb:p1:p1_grid_0:r0')
        assert a != b, '两个不同文件被当成同一张表'
        assert a == 'aaaaaaaa:p1:p1_grid_0'

    def test_row_not_part_of_key(self):
        from scripts.eval_table_set import _table_key_from_uid

        assert (_table_key_from_uid('aa:p1:p1_grid_0:r0')
                == _table_key_from_uid('aa:p1:p1_grid_0:r9'))


# ---------------------------------------------------------------- P2-6 切分

class TestSplitByTable:
    """dev/test 不能共享同一张表。"""

    def _items(self):
        items = []
        for t, key in enumerate(['s1:p1:r0', 's2:p3:r1', 's3:p5:r2', 's4:p7:r3']):
            for typ in ('unit', 'footnote', 'group'):
                items.append({'id': f'te-{typ}-{t}', 'table_key': key,
                              'type': typ})
        return items

    def test_no_table_in_both_folds(self):
        from scripts.eval_table_set import split_items

        items = self._items()
        dev = {i['table_key'] for i in split_items(items, 'dev')}
        test = {i['table_key'] for i in split_items(items, 'test')}
        assert dev and test, '两折都不应为空'
        assert not (dev & test), f'共享表：{dev & test}'

    def test_all_items_covered(self):
        from scripts.eval_table_set import split_items

        items = self._items()
        assert len(split_items(items, 'dev')) + len(split_items(items, 'test')) \
            == len(items)

    def test_same_table_same_fold(self):
        """同一张表的多类型题必须**全部**落在同一折（不是只出现一次）。"""
        from scripts.eval_table_set import split_items

        items = self._items()
        by_table: dict = {}
        for split in ('dev', 'test'):
            for it in split_items(items, split):
                by_table.setdefault(it['table_key'], set()).add(split)
        split_sets = {k: v for k, v in by_table.items() if len(v) > 1}
        assert not split_sets, f'这些表跨了两折：{split_sets}'


# ---------------------------------------------------------------- 核图抽样与整表判定

class TestReviewSampling:
    """`_pick` 要真的挑"行数最大"的那张。

    原实现返回 `{0, n-1, h%n}` —— n-1 只是排序后的最后一张，
    文档写"第一、最大、随机"，实际从没按行数挑过。
    """

    def _regions(self, counts):
        return [{'id': f'p{i}_grid_0', 'grid': {'row_count': c}}
                for i, c in enumerate(counts)]

    def test_picks_max_row_region(self):
        from scripts.stratified_review import _pick

        regions = self._regions([3, 4, 5, 6, 30, 7, 8])
        picked = _pick(regions, 'seed')
        assert 4 in picked, f'行数最大的没被选中：{picked}'

    def test_picks_first_region(self):
        from scripts.stratified_review import _pick

        picked = _pick(self._regions([3, 4, 5, 6, 30, 7, 8]), 'seed')
        assert 0 in picked

    def test_deterministic(self):
        from scripts.stratified_review import _pick

        regions = self._regions([3, 4, 5, 6, 30, 7, 8])
        assert _pick(regions, 's') == _pick(regions, 's')

    def test_small_input_returns_all(self):
        from scripts.stratified_review import _pick

        assert _pick(self._regions([2, 3]), 's') == [0, 1]


class TestWholeTableVerdict:
    """判定要看整张表，不能只看第一行。"""

    def _rows(self, n, flagged=(), start=0):
        return [{'row': start + i,
                 'quality_flags': list(flagged) if i in flagged else []}
                for i in range(n)]

    def _loc(self, f):
        return f'a:p1:p1_grid_0:r{f["row"]}'

    def _audit(self, rows, bad=()):
        return {self._loc(f): {'ok': i not in bad} for i, f in enumerate(rows)}

    def test_all_ok_is_accept(self):
        from scripts.stratified_review import _verdict

        rows = self._rows(5)
        v = _verdict(rows, self._audit(rows), self._loc)
        assert v['verdict'] == 'accept'
        assert v['rows_total'] == 5 and v['rows_audited'] == 5

    def test_one_bad_row_among_many_is_reject(self):
        """第 4 行坏了、第 0 行正常 → 不能判 accept（原实现只看第 0 行）。"""
        from scripts.stratified_review import _verdict

        rows = self._rows(15)
        v = _verdict(rows, self._audit(rows, bad={3}), self._loc)
        assert v['verdict'] == 'reject'
        assert v['rows_failed'] == 1
        assert v['worst_locator'].endswith(':r3')

    def test_missing_audit_is_ambiguous_not_accept(self):
        """缺审核记录不能默认通过。"""
        from scripts.stratified_review import _verdict

        rows = self._rows(4)
        audit = self._audit(rows)
        del audit[self._loc(rows[2])]
        v = _verdict(rows, audit, self._loc)
        assert v['verdict'] == 'ambiguous'
        assert '无审核记录' in v['reason']

    def test_hard_flag_is_reject(self):
        """merged_rows_suspected 是数据错，不是"存疑"。"""
        from scripts.stratified_review import _verdict

        rows = self._rows(6, flagged={2})
        rows[2]['quality_flags'] = ['merged_rows_suspected']
        v = _verdict(rows, self._audit(rows), self._loc)
        assert v['verdict'] == 'reject'

    def test_soft_flag_is_ambiguous(self):
        from scripts.stratified_review import _verdict

        rows = self._rows(6, flagged={1})
        v = _verdict(rows, self._audit(rows), self._loc)
        assert v['verdict'] == 'ambiguous'

    def test_empty_table(self):
        from scripts.stratified_review import _verdict

        v = _verdict([], {}, self._loc)
        assert v['verdict'] == 'no_rows'


# ---------------------------------------------------------------- PDF→MD 映射

class TestPdfMdMap:
    """模糊匹配只能产候选，歧义要标出来、严格模式要丢掉。"""

    PDFS = ['预包装食品蛋白质质量标示规范（TCNSS+046-2026）.pdf']
    MDS = ['06_团体标准原文/TCNSS 046-2026 预包装食品蛋白质质量标示规范.md',
           '06_团体标准原文/TCNSS 046-2026 预包装食品蛋白质质量标示规范（副本）.md']

    def test_ambiguous_marked(self):
        from scripts.eval_three_arms import map_candidates

        d = map_candidates(self.PDFS, self.MDS)[self.PDFS[0]]
        assert d['ambiguous'] is True
        assert len(d['candidates']) == 2

    def test_strict_drops_ambiguous(self):
        from scripts.eval_three_arms import build_pdf_to_md_map

        assert build_pdf_to_md_map(self.PDFS, self.MDS) != {}
        assert build_pdf_to_md_map(self.PDFS, self.MDS, strict=True) == {}

    def test_unique_map_kept_under_strict(self):
        from scripts.eval_three_arms import build_pdf_to_md_map

        pdfs = ['家庭减盐行为指南（TCNSS+022-2023）.pdf']
        mds = ['06_团体标准原文/TCNSS 022-2023 家庭减盐行为指南.md']
        assert build_pdf_to_md_map(pdfs, mds, strict=True) != {}

    def test_no_match_is_none(self):
        from scripts.eval_three_arms import map_candidates

        d = map_candidates(['完全无关的文件名.pdf'], self.MDS)
        assert d['完全无关的文件名.pdf']['md'] is None


# ---------------------------------------------------------------- 路由归因

class TestRoutingAttribution:
    """未路由的四种原因必须分开 —— 修法完全不同。"""

    def _row(self, gold, hits):
        return {'id': 'x', 'type': 'unit', 'query': 'q',
                'verdict': 'no_source_routed',
                'routing': {'gold_path': gold,
                            'main_hits': [{'path': p, 'has_tables': t}
                                          for p, t in hits]}}

    def test_gold_not_recalled(self):
        from scripts.analyze_routing import classify

        r = self._row('g.md', [('a.md', True), ('b.md', False)])
        assert classify(r, 2)['sub'] == 'gold_not_recalled'
        assert classify(r, 2)['gold_rank'] is None

    def test_gold_outside_window(self):
        from scripts.analyze_routing import classify

        r = self._row('g.md', [('a.md', False), ('b.md', False),
                               ('c.md', False), ('g.md', True)])
        c = classify(r, 2)
        assert c['sub'] == 'gold_outside_window'
        assert c['gold_rank'] == 4

    def test_gold_in_window_without_table(self):
        from scripts.analyze_routing import classify

        r = self._row('g.md', [('a.md', False), ('g.md', False)])
        assert classify(r, 2)['sub'] == 'gold_has_no_table'

    def test_gold_in_window_with_table_is_flagged(self):
        """gold 在窗口内且有表，却记成 no_source_routed —— 说明有别的 bug。"""
        from scripts.analyze_routing import classify

        r = self._row('g.md', [('g.md', True), ('a.md', False)])
        assert classify(r, 2)['sub'] == 'gold_in_window_but_unmapped'

    def test_earlier_tabled_file_listed(self):
        from scripts.analyze_routing import classify

        r = self._row('g.md', [('a.md', True), ('b.md', False), ('g.md', True)])
        c = classify(r, 2)
        assert c['earlier_tabled_files'] == ['a.md']
        assert c['first_tabled_rank'] == 1

    def test_counterfactual_monotonic(self):
        from scripts.analyze_routing import counterfactual

        rows = [{'gold_rank': 1, 'gold_has_table': True},
                {'gold_rank': 3, 'gold_has_table': True},
                {'gold_rank': 6, 'gold_has_table': True},
                {'gold_rank': None, 'gold_has_table': None}]
        cf = counterfactual(rows, windows=(2, 3, 5))
        assert cf['window=2']['reachable'] == 1
        assert cf['window=3']['reachable'] == 2
        assert cf['window=5']['reachable'] == 2
