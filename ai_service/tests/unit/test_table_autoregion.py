# -*- coding: utf-8 -*-
"""自动区域推导与三线表提取。

两组用例：
1. **合成 PDF** —— 不依赖外部文件，钉住算法行为本身
2. **真实样本** —— 钉住"这两份国标的这两页确实提对了"，缺文件时 skip

为什么三线表要单独一套
----------------------
三线表（上粗线 + 表头线 + 末线，**无竖线**）在国标/学术文献里最常见，
但 `pdf_table_regions` 靠竖线建格，一条竖线都没有时必然失败。
`pdf_three_line` 换成"空白推断列 + 基线聚行"，是另一条路径，必须单独验。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kb_forge.pdf_three_line import (  # noqa: E402
    MAX_COLUMNS,
    extract_three_line,
    infer_columns,
    _line_bands,
)

OFFICIAL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "..", "..", "知识库工作包", "01-原始资料", "官方原件")


def _char(ch, x, y, size=10.0):
    return {"char": ch, "size": size,
            "bbox": [x, y - size * 0.8, x + size * 0.9, y + size * 0.2],
            "origin": [x, y], "line_dir": [1.0, 0.0]}


def _text_at(s, x, y, size=10.0):
    return [_char(c, x + i * size * 0.9, y, size) for i, c in enumerate(s)]


# ---------------------------------------------------------------- 列推断

class TestInferColumns:
    def test_two_columns(self):
        """两列之间有明显空白 → 断在空白中间。"""
        chars = _text_at("名称", 100, 120) + _text_at("数值", 300, 120)
        bounds, info = infer_columns(chars, 80, 400)
        assert info["ok"] is True
        assert len(bounds) == 3, f"应是 2 列，实际边界 {bounds}"
        assert 150 < bounds[1] < 300

    def test_internal_space_not_a_boundary(self):
        """某一列内部有空格，但别的行那个位置有字 → 不是列边界。

        实测 `24. 0≤BMI＜28.0` 里数字间有空隙，
        整页投影会误判成列边界，逐行取交集才不会。
        """
        chars = (_text_at("24. 0", 300, 120) + _text_at("18. 5", 300, 150)
                 + _text_at("名称", 100, 120) + _text_at("名称", 100, 150))
        bounds, info = infer_columns(chars, 80, 400)
        assert info["ok"] is True
        assert len(bounds) == 3, f"内部空格被误判成列边界：{bounds}"

    def test_single_column_not_ok(self):
        """推断出 1 列 → 判定失败，不硬凑。"""
        chars = _text_at("一二三四五六七八九十", 100, 120)
        _bounds, info = infer_columns(chars, 80, 400)
        assert info["ok"] is False
        assert info["reason"] == "column_count_out_of_range"

    def test_too_many_columns_not_ok(self):
        """超过 MAX_COLUMNS → 判定失败（多半是推断崩了）。"""
        chars = []
        for i in range(MAX_COLUMNS + 4):
            chars += _text_at("甲", 100 + i * 40, 120)
        _bounds, info = infer_columns(chars, 80, 700)
        assert info["ok"] is False

    def test_no_chars(self):
        _b, info = infer_columns([], 80, 400)
        assert info["ok"] is False
        assert info["reason"] == "no_chars"


class TestLineBands:
    def test_separate_lines(self):
        chars = _text_at("甲", 100, 120) + _text_at("乙", 100, 150)
        bands = _line_bands(chars, 6.0)
        assert len(bands) == 2

    def test_same_baseline_merged(self):
        chars = _text_at("甲", 100, 120) + _text_at("乙", 300, 120)
        bands = _line_bands(chars, 6.0)
        assert len(bands) == 1
        assert len(bands[0]["chars"]) == 2


# ---------------------------------------------------------------- 合成三线表

class TestSyntheticThreeLine:
    """画一张最小三线表：3 条横线、0 条竖线、2 列 3 行。"""

    @pytest.fixture()
    def page(self):
        import pymupdf

        doc = pymupdf.open()
        pg = doc.new_page(width=600, height=400)
        for y in (100, 130, 220):
            pg.draw_line((80, y), (500, y))
        # 用 ASCII —— PyMuPDF 内置字体不含中文字形，写中文会变成 `··`
        pg.insert_text((100, 122), "name", fontsize=11)
        pg.insert_text((330, 122), "value", fontsize=11)
        pg.insert_text((100, 160), "A", fontsize=11)
        pg.insert_text((330, 160), "10", fontsize=11)
        pg.insert_text((100, 195), "B", fontsize=11)
        pg.insert_text((330, 195), "20", fontsize=11)
        yield pg
        doc.close()

    def test_grid_established(self, page):
        from kb_forge.table_autoregion import clusters

        cl = clusters(page)
        assert len(cl) == 1
        assert cl[0].kind == "horizontal_only"
        r = extract_three_line(page, tuple(cl[0].bbox), cl[0].h_rules)
        assert r["grid"]["established"] is True
        assert r["grid"]["row_count"] == 3
        assert len(r["grid"]["column_bounds"]) == 3

    def test_cells(self, page):
        from kb_forge.table_autoregion import clusters

        cl = clusters(page)
        r = extract_three_line(page, tuple(cl[0].bbox), cl[0].h_rules)
        cells = {(c["row"], c["column"]): c["presented_text"] for c in r["cells"]}
        assert cells[(0, 0)] == "name"
        assert cells[(0, 1)] == "value"
        assert cells[(1, 0)] == "A"
        assert cells[(1, 1)] == "10"
        assert cells[(2, 0)] == "B"
        assert cells[(2, 1)] == "20"

    def test_roles(self, page):
        """表头行没有数值，数据行有 → 自动分对。"""
        from kb_forge.table_autoregion import clusters

        cl = clusters(page)
        r = extract_three_line(page, tuple(cl[0].bbox), cl[0].h_rules)
        roles = {(c["row"], c["column"]): c["role"] for c in r["cells"]}
        assert roles[(0, 0)] == "header"
        assert roles[(1, 1)] == "data"
        assert roles[(2, 1)] == "data"

    def test_no_vertical_lines_needed(self, page):
        """全程没有一条竖线 —— 这是三线表的核心特征。"""
        r_grid = extract_three_line(
            page, (80, 100, 500, 220),
            [{"y": 100, "x_span": [80, 500]},
             {"y": 130, "x_span": [80, 500]},
             {"y": 220, "x_span": [80, 500]}])
        assert r_grid["grid"]["vertical_rules"] == []
        assert r_grid["grid"]["established"] is True


# ---------------------------------------------------------------- 真实样本

class TestRealThreeLine:
    """《成人肥胖食养指南（2024年版）》p68 的表5.1/表5.2。"""

    PDF = os.path.join(OFFICIAL, "成人肥胖食养指南（2024年版）.pdf")

    @pytest.fixture(scope="class")
    def tables(self):
        if not os.path.exists(self.PDF):
            pytest.skip("原件不存在")
        import pymupdf

        from kb_forge.table_autoregion import clusters

        doc = pymupdf.open(self.PDF)
        page = doc[67]
        out = []
        for c in clusters(page):
            if c.kind != "horizontal_only":
                continue
            out.append(extract_three_line(page, tuple(c.bbox), c.h_rules))
        doc.close()
        return out

    def test_two_tables_split(self, tables):
        """两表之间夹着 `表5.2 …` 标题行，必须切成两张。

        不能靠间隙：表间 28.5pt 比表内数据区 65.5pt 还小。
        """
        assert len(tables) == 2, f"应切成 2 张，实际 {len(tables)}"

    def test_table_5_1(self, tables):
        r = tables[0]
        assert r["grid"]["row_count"] == 5
        cells = {(c["row"], c["column"]): c["presented_text"] for c in r["cells"]}
        assert cells[(0, 0)] == "分类"
        assert "BMI" in cells[(0, 1)]
        assert cells[(1, 0)] == "肥胖"
        assert cells[(1, 1)] == "BMI≥28.0"
        assert cells[(4, 0)] == "体重过低"
        assert cells[(4, 1)] == "BMI＜18.5"

    def test_table_5_2_multiline_cell(self, tables):
        """右格两行文字，必须用换行分开。

        不分的话 `…＜90` 和 `80≤…` 会黏成 `…＜9080≤…` —— `9080` 是错数。
        """
        r = tables[1]
        assert r["grid"]["row_count"] == 3
        cells = {(c["row"], c["column"]): c["presented_text"] for c in r["cells"]}
        v = cells[(1, 1)]
        assert "\n" in v, f"多行单元格没有换行：{v!r}"
        assert "9080" not in v, f"两个数黏在一起了：{v!r}"
        assert v.split("\n")[0].endswith("90")
        assert v.split("\n")[1].startswith("80")


class TestRealOpenTable:
    """《成人肥胖食养指南》p8：只有上下两条线的开放表（无表头分隔线）。"""

    PDF = os.path.join(OFFICIAL, "成人肥胖食养指南（2024年版）.pdf")

    @pytest.fixture(scope="class")
    def region(self):
        if not os.path.exists(self.PDF):
            pytest.skip("原件不存在")
        import pymupdf

        from kb_forge.table_autoregion import clusters

        doc = pymupdf.open(self.PDF)
        page = doc[7]
        cl = [c for c in clusters(page) if c.kind == "horizontal_only"]
        assert cl, "没找到开放表"
        r = extract_three_line(page, tuple(cl[0].bbox), cl[0].h_rules)
        doc.close()
        return r

    def test_rows_and_columns(self, region):
        """2 条横线也要能出 3 行（表头 + 2 数据行）。"""
        assert region["grid"]["established"] is True
        assert region["grid"]["row_count"] == 3
        assert len(region["grid"]["column_bounds"]) - 1 == 4

    def test_values(self, region):
        cells = {(c["row"], c["column"]): c["presented_text"] for c in region["cells"]}
        assert cells[(0, 1)] == "低强度身体活动水平"
        assert cells[(1, 0)] == "成年男性"
        assert "1950" in cells[(1, 1)]
        assert cells[(2, 0)] == "成年女性"

    def test_roles(self, region):
        roles = {(c["row"], c["column"]): c["role"] for c in region["cells"]}
        assert roles[(0, 1)] == "header"
        assert roles[(1, 1)] == "data"


# ---------------------------------------------------------------- 自动区域

class TestAutoRegion:
    """`table_autoregion` 在真实页面上找到的表格数量与类型。"""

    def _clusters(self, name, pno):
        if not os.path.exists(os.path.join(OFFICIAL, name)):
            pytest.skip("原件不存在")
        import pymupdf

        from kb_forge.table_autoregion import clusters

        doc = pymupdf.open(os.path.join(OFFICIAL, name))
        out = clusters(doc[pno - 1])
        doc.close()
        return out

    def test_two_tables_one_page(self):
        """《家庭减盐行为指南》p8：一页两张有竖线的表。"""
        cl = self._clusters("家庭减盐行为指南（TCNSS+022-2023）.pdf", 8)
        grids = [c for c in cl if c.kind == "grid"]
        assert len(grids) == 2, f"应找到 2 张网格表，实际 {len(grids)}"

    def test_underline_stacks_not_counted(self):
        """填空下划线堆叠宽度只有 63pt，不该被当成表格。"""
        cl = self._clusters("家庭减盐行为指南（TCNSS+022-2023）.pdf", 8)
        for c in cl:
            if c.kind == "horizontal_only":
                w = c.bbox[2] - c.bbox[0]
                assert w >= 120, f"窄横线堆叠被当成表格：{c.bbox}"

    def test_three_line_page(self):
        cl = self._clusters("成人肥胖食养指南（2024年版）.pdf", 68)
        h_only = [c for c in cl if c.kind == "horizontal_only"]
        assert len(h_only) == 2

    def test_cover_frame_rejected(self):
        """封面装饰框（只有上下两条长线、无竖线）不能被当成表。

        它会被聚成 `horizontal_only`，但列推断必然失败 —— 因为框里
        要么没字，要么字横跨整幅，推不出 2 列。
        """
        cl = self._clusters("健康食堂建设管理规范（TCNSS+012-2021）.pdf", 1)
        # grid 需要 >= 2 条竖线；封面框没有，所以最多是 horizontal_only
        assert all(c.kind != "grid" for c in cl), "封面框被当成网格表"
