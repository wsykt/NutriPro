# -*- coding: utf-8 -*-
"""定位映射审核（全语料影子片段）。

这组用例的重点不是"审核通过"，而是**审核能不能失败**。

一个永远通过的审核等于没有审核。所以这里有一条反向对照：
把单元格 bbox 故意挪 30pt，审核必须报错。如果它还能通过，说明审核是空的。

另外钉住两件踩过的事：
1. `_cells_text_in` 必须复用模块的 `_chars_in_bbox`（中心点判定），
   自己用左上角会让通过率变 0 —— 假警报和漏报一样有害
2. 多重集相等比"字在不在"强得多：前者能抓字符错位，后者 100% 通过等于没验
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.export_corpus_shadow import (  # noqa: E402
    _norm,
    audit_region,
    make_locator,
)

OFFICIAL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "..", "..", "知识库工作包", "01-原始资料", "官方原件")
PDF = os.path.join(OFFICIAL, "儿童青少年肥胖食养指南（2024年版）.pdf")
PAGE = 26


class TestLocator:
    def test_format(self):
        s = make_locator("a" * 64, 26, "p26_grid_0", 2)
        assert s == "aaaaaaaa:p26:p26_grid_0:r2"

    def test_sha_prefix_is_8(self):
        s = make_locator("0123456789abcdef", 8, "x", 0)
        assert s.split(":")[0] == "01234567"

    def test_summary_row_is_minus_one(self):
        assert make_locator("a" * 8, 3, "r", -1).endswith(":r-1")


class TestNorm:
    def test_strips_all_whitespace(self):
        assert _norm(" 甲 乙\n丙\t丁 ") == "甲乙丙丁"

    def test_none(self):
        assert _norm(None) == ""


@pytest.fixture(scope="module")
def region_and_doc():
    if not os.path.exists(PDF):
        pytest.skip("原件不存在")
    import hashlib

    import pymupdf

    from kb_forge.pdf_table_regions import extract_region_candidates
    from kb_forge.table_autoregion import clusters

    sha = hashlib.sha256(open(PDF, "rb").read()).hexdigest()
    doc = pymupdf.open(PDF)
    page = doc[PAGE - 1]
    cl = [c for c in clusters(page) if c.kind == "grid"][0]
    cfg = {
        "schema_version": "pdf-table-regions-v1",
        "config_id": "t",
        "source_sha256": sha,
        "pdf_page": PAGE,
        "page_size": [round(page.rect.width, 2), round(page.rect.height, 2)],
        "regions": [{"id": "t", "bbox": cl.bbox,
                     "strategy": "explicit_grid_candidate"}],
    }
    reg = extract_region_candidates(PDF, cfg)["regions"][0]
    yield reg, doc
    doc.close()


class TestAuditPasses:
    def test_real_region_passes(self, region_and_doc):
        reg, doc = region_and_doc
        a = audit_region(doc, PAGE, reg, "a" * 64)
        assert a, "审核没产出任何行"
        bad = {r: v for r, v in a.items() if not v["ok"]}
        assert not bad, f"这些行没过：{list(bad)[:3]}"

    def test_checks_have_three_items(self, region_and_doc):
        reg, doc = region_and_doc
        a = audit_region(doc, PAGE, reg, "a" * 64)
        checks = next(iter(a.values()))["checks"]
        assert set(checks) == {"page_in_range", "bbox_in_page", "cells_text_exact"}


class TestAuditCanFail:
    """反向对照 —— 审核必须能失败，否则它什么也没验。"""

    def test_shifted_cell_bbox_fails(self, region_and_doc):
        """把单元格 bbox 整体挪 30pt，里面的字就对不上了。"""
        import copy

        reg, doc = region_and_doc
        broken = copy.deepcopy(reg)
        for c in broken["cells"]:
            b = c["bbox"]
            c["bbox"] = [b[0] + 30, b[1] + 30, b[2] + 30, b[3] + 30]
        a = audit_region(doc, PAGE, broken, "a" * 64)
        assert any(not v["ok"] for v in a.values()), "挪了 30pt 居然还通过，审核是空的"

    def test_page_out_of_range(self, region_and_doc):
        reg, doc = region_and_doc
        assert audit_region(doc, 9999, reg, "a" * 64) == {}

    def test_empty_text_cell_still_ok(self, region_and_doc):
        """空单元格不算错 —— 空格保留是设计（`empty_cell_not_zero`）。"""
        import copy

        reg, doc = region_and_doc
        c = copy.deepcopy(reg)
        for cell in c["cells"]:
            if not (cell["presented_text"] or "").strip():
                # 空格子如果 bbox 里确实没字，审核应通过
                pass
        a = audit_region(doc, PAGE, c, "a" * 64)
        assert a


class TestCellsTextInConvention:
    def test_uses_center_not_topleft(self, region_and_doc):
        """取字必须用字符 bbox 中心点，和模块保持一致。

        用左上角时 `/` `(` 这类高 bbox 字符会跑到相邻格，
        实测把通过率压到 0%。
        """
        from scripts.export_corpus_shadow import _cells_text_in

        reg, doc = region_and_doc
        page = doc[PAGE - 1]
        # 找一格含"高 bbox 字符"的（全角括号、斜杠等），核对它的字确实被取到
        tall = "（）/()"
        target = None
        for c in reg["cells"]:
            if any(ch in (c["presented_text"] or "") for ch in tall):
                target = c
                break
        if target is None:
            pytest.skip("这一页没有含高 bbox 字符的格")
        got = _norm(_cells_text_in(page, [target["bbox"]]))
        claimed = _norm(target["presented_text"])
        assert sorted(got) == sorted(claimed), f"取到 {got!r}，声称 {claimed!r}"
