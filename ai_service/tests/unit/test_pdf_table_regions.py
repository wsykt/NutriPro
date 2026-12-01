# -*- coding: utf-8 -*-
"""显式区域表格候选（DS-01）。

这组用例钉住五条硬约束：

1. **原件 hash 不符就拒绝** —— 区域坐标是照着特定版本量的，换版本套用会错位
2. **裁剪越界拒绝** —— 页码超出原件页数不能"尽力而为"
3. **两个表互不串格** —— 别的表的竖线/横线不能算进本区域
4. **跨格字符保留疑点** —— 压线的字符要标记，不能硬分到某一边
5. **空格不填成 0** —— 空单元格是 `empty_cell_not_zero`，不是数字 0

以及一条元规则：**候选永远不是已审数据**（`eligible_for_numeric_use` 恒 False）。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kb_forge.pdf_table_regions import (  # noqa: E402
    ConfigInvalid,
    UnsupportedRotation,
    PageOutOfRange,
    REGION_SCHEMA,
    RegionOutOfPage,
    SourceMismatch,
    UnknownRegion,
    extract_region_candidates,
    load_region_config,
    validate_region_config,
    verify_source,
)

CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "kb_forge", "region_configs", "tcnss012_2021_p8.json",
)
REAL_PDF = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "..", "..", "知识库工作包", "01-原始资料", "官方原件",
    "健康食堂建设管理规范（TCNSS+012-2021）.pdf",
)


# ---------------------------------------------------------------- 配置校验

class TestConfigValidation:
    def test_real_config_loads(self):
        cfg = load_region_config(CONFIG_PATH)
        assert cfg["schema_version"] == REGION_SCHEMA
        assert cfg["pdf_page"] == 8
        assert {r["id"] for r in cfg["regions"]} == {"table2", "table3"}

    def _write(self, tmp_path, mutate):
        cfg = json.loads(open(CONFIG_PATH, encoding="utf-8").read())
        mutate(cfg)
        p = tmp_path / "cfg.json"
        p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        return str(p)

    def test_wrong_schema_rejected(self, tmp_path):
        path = self._write(tmp_path, lambda c: c.update(schema_version="v0"))
        with pytest.raises(ConfigInvalid, match="schema_version"):
            load_region_config(path)

    def test_bad_sha_rejected(self, tmp_path):
        path = self._write(tmp_path, lambda c: c.update(source_sha256="abc"))
        with pytest.raises(ConfigInvalid, match="source_sha256"):
            load_region_config(path)

    def test_bbox_not_four_numbers_rejected(self, tmp_path):
        def mutate(c):
            c["regions"][0]["bbox"] = [1, 2, 3]
        path = self._write(tmp_path, mutate)
        with pytest.raises(ConfigInvalid, match="bbox"):
            load_region_config(path)

    def test_inverted_bbox_rejected(self, tmp_path):
        def mutate(c):
            c["regions"][0]["bbox"] = [100, 100, 50, 50]
        path = self._write(tmp_path, mutate)
        with pytest.raises(ConfigInvalid, match="宽高"):
            load_region_config(path)

    def test_duplicate_region_id_rejected(self, tmp_path):
        def mutate(c):
            c["regions"][1]["id"] = c["regions"][0]["id"]
        path = self._write(tmp_path, mutate)
        with pytest.raises(ConfigInvalid, match="重复"):
            load_region_config(path)


# ---------------------------------------------------------------- 源校验

class TestSourceVerification:
    def test_real_pdf_matches(self):
        cfg = load_region_config(CONFIG_PATH)
        ev = verify_source(cfg, REAL_PDF)
        assert ev["sha256_matches"] is True
        assert ev["pdf_page"] == 8
        assert ev["page_count"] == 20

    def test_hash_mismatch_rejected(self, tmp_path):
        """**核心**：原件换了就拒绝套用坐标，不"尽力而为"。"""
        cfg = load_region_config(CONFIG_PATH)
        cfg["source_sha256"] = "0" * 64
        with pytest.raises(SourceMismatch, match="SHA256"):
            verify_source(cfg, REAL_PDF)

    def test_page_out_of_range_rejected(self):
        cfg = load_region_config(CONFIG_PATH)
        cfg["pdf_page"] = 999
        with pytest.raises(PageOutOfRange):
            verify_source(cfg, REAL_PDF)


# ---------------------------------------------------------------- 提取

@pytest.fixture(scope="module")
def table3_result():
    cfg = load_region_config(CONFIG_PATH)
    return extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])


class TestTable3:
    """表3 是简单两列，任务要求先做这个。"""

    def test_grid_established(self, table3_result):
        reg = table3_result["regions"][0]
        assert reg["grid"]["established"] is True
        # 列数改成按行记录：每行可能有不同的列边界（合并格）
        counts = {d["column_count"] for d in reg["grid"]["row_column_bounds"]}
        # 表3 主体两列；**最后一行是脚注**（跨两列，没有中间竖线），
        # 按行建网格会正确识别为 1 列 —— 这不是错列，是合并格。
        assert max(counts) == 2, f"表3 最多两列，实际 {counts}"
        assert min(counts) >= 1

    def test_header_cells(self, table3_result):
        reg = table3_result["regions"][0]
        row0 = {c["column"]: c["presented_text"] for c in reg["cells"] if c["row"] == 0}
        assert "食物种类" in row0.get(0, "")
        assert "配餐目标" in row0.get(1, "")

    def test_food_rows_present(self, table3_result):
        """8 条食物行都要在，且单位 /g 在标题里。"""
        reg = table3_result["regions"][0]
        col0 = [c["presented_text"] for c in reg["cells"] if c["column"] == 0]
        joined = "".join(col0)
        for food in ("谷薯类", "蔬菜类", "水果类", "畜禽肉", "水产品", "蛋类", "奶类"):
            assert food in joined, f"缺少食物行：{food}"
        assert "谷薯类/g" in joined, "单位应在标题里，顺序不能乱"

    def test_no_numeric_values(self, table3_result):
        """**所有** cell 的 numeric_value 必须是 None —— 候选不是已审数据。"""
        reg = table3_result["regions"][0]
        assert all(c["numeric_value"] is None for c in reg["cells"])

    def test_not_eligible_for_numeric_use(self, table3_result):
        reg = table3_result["regions"][0]
        assert reg["eligible_for_numeric_use"] is False
        assert reg["review_status"] == "pending"
        assert all(c["eligible_for_numeric_use"] is False for c in reg["cells"])

    def test_every_cell_keeps_tokens_with_coords(self, table3_result):
        """每个 cell 都要保留原始字符坐标，便于回溯。"""
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            for tok in cell["tokens"]:
                assert len(tok["bbox"]) == 4
                assert len(tok["origin"]) == 2


class TestTable2:
    """表2 是双层表头 + 合并行 + 脚注，问题更多，只断言"不假装成功"。"""

    @pytest.fixture(scope="class")
    def result(self):
        cfg = load_region_config(CONFIG_PATH)
        return extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])

    def test_grid_established_but_flagged(self, result):
        reg = result["regions"][0]
        assert reg["grid"]["established"] is True
        # 结构上有问题，必须有 flag
        assert reg["quality_flags"], "表2 有跨列/脚注问题，不能没有任何 flag"

    def test_cross_cell_characters_flagged(self, result):
        """`20~30`、`800` 这类被列边界切开的，必须标疑点。"""
        reg = result["regions"][0]
        flagged = [c for c in reg["cells"] if "cross_cell_character" in c["quality_flags"]]
        assert flagged, "表2 存在跨列字符，应该被标记"

    def test_row_gap_irregular_detected(self, result):
        """脚注区没有横线，行距会异常 —— 要能检测出来。"""
        reg = result["regions"][0]
        assert reg["row_gap_flags"], "脚注区行距异常应被检出"

    def test_text_outside_grid_preserved(self, result):
        """表题、脚注落在网格外，要保留不丢。"""
        reg = result["regions"][0]
        assert reg["text_outside_grid"] is not None


class TestCrossTableIsolation:
    def test_table3_rules_not_contain_table2_lines(self):
        """两个区域各自建网格，横线范围不能重叠。"""
        cfg = load_region_config(CONFIG_PATH)
        r3 = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        r2 = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])
        h3 = set(r3["regions"][0]["grid"]["horizontal_rules"])
        h2 = set(r2["regions"][0]["grid"]["horizontal_rules"])
        assert not (h3 & h2), f"两张表共用了横线：{h3 & h2}"

    def test_both_regions_extracted(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg)
        assert len(r["regions"]) == 2
        ids = {x["id"] for x in r["regions"]}
        assert ids == {"table2", "table3"}


class TestEmptyCell:
    def test_empty_cell_flagged_not_zero(self, table3_result):
        """空单元格是 `empty_cell_not_zero`，numeric_value 仍是 None。"""
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            if cell["state"] == "empty":
                assert "empty_cell_not_zero" in cell["quality_flags"]
                assert cell["numeric_value"] is None


# ---------------------------------------------------------------- 复核修正（2026-10-28）

class TestStrictConfig:
    """复核 P2-3：配置校验不能放过 NaN/Inf/布尔/非法策略/非十六进制 SHA。"""

    def _cfg(self):
        return json.loads(open(CONFIG_PATH, encoding="utf-8").read())

    def _expect(self, mutate, match):
        from kb_forge.pdf_table_regions import validate_region_config
        cfg = self._cfg()
        mutate(cfg)
        with pytest.raises(ConfigInvalid, match=match):
            validate_region_config(cfg)

    def test_nan_bbox_rejected(self):
        self._expect(lambda c: c["regions"][0].update(bbox=[0, 0, float("nan"), 100]), "非有限")

    def test_inf_bbox_rejected(self):
        self._expect(lambda c: c["regions"][0].update(bbox=[0, 0, float("inf"), 100]), "非有限")

    def test_bool_in_bbox_rejected(self):
        self._expect(lambda c: c["regions"][0].update(bbox=[0, 0, True, 100]), "非有限")

    def test_bool_page_rejected(self):
        self._expect(lambda c: c.update(pdf_page=True), "布尔")

    def test_unknown_strategy_rejected(self):
        self._expect(lambda c: c["regions"][0].update(strategy="magic"), "strategy")

    def test_non_hex_sha_rejected(self):
        self._expect(lambda c: c.update(source_sha256="z" * 64), "十六进制")

    def test_direct_dict_also_validated(self):
        """复核 P2-3：直接传 dict 也要走同一套校验，不能有旁路。"""
        from kb_forge.pdf_table_regions import validate_region_config
        cfg = self._cfg()
        cfg["pdf_page"] = True
        with pytest.raises(ConfigInvalid):
            validate_region_config(cfg)


class TestRegionBounds:
    """复核 P1-1：区域越出页面必须拒绝，不能"提取成功"。"""

    def test_region_outside_page_rejected(self):
        cfg = load_region_config(CONFIG_PATH)
        cfg = dict(cfg)
        cfg["regions"] = [dict(cfg["regions"][0])]
        cfg["regions"][0]["bbox"] = [-100, -100, 700, 900]
        with pytest.raises(RegionOutOfPage):
            verify_source(cfg, REAL_PDF)

    def test_extract_entry_also_rejects(self):
        """不只是 verify_source —— 提取入口也要挡。"""
        cfg = load_region_config(CONFIG_PATH)
        cfg = dict(cfg)
        cfg["regions"] = [dict(cfg["regions"][0])]
        cfg["regions"][0]["bbox"] = [-100, -100, 700, 900]
        with pytest.raises(RegionOutOfPage):
            extract_region_candidates(REAL_PDF, cfg)


class TestUnknownRegion:
    """复核 P2-4：混合未知 id 不能静默返回部分结果。"""

    def test_unknown_id_raises(self):
        cfg = load_region_config(CONFIG_PATH)
        with pytest.raises(UnknownRegion, match="不存在"):
            extract_region_candidates(REAL_PDF, cfg, region_ids=["table3", "does-not-exist"])

    def test_no_partial_extraction(self):
        """报错时不能已经把 table3 提取出来（调用方拿不到半成品）。"""
        cfg = load_region_config(CONFIG_PATH)
        try:
            extract_region_candidates(REAL_PDF, cfg, region_ids=["table3", "nope"])
        except UnknownRegion:
            pass
        # 函数是抛异常而不是返回部分结果，所以这里只要确认抛出即可
        with pytest.raises(UnknownRegion):
            extract_region_candidates(REAL_PDF, cfg, region_ids=["nope"])


class TestFullGridTraversal:
    """复核 P2-5：遍历整个网格，空格也要出现。"""

    def test_cell_count_equals_grid_area(self, table3_result):
        reg = table3_result["regions"][0]
        expected = sum(d["column_count"] for d in reg["grid"]["row_column_bounds"])
        assert len(reg["cells"]) == expected, (
            f"格数应等于网格面积 {expected}，实际 {len(reg['cells'])}")

    def test_empty_cells_have_state_and_flag(self, table3_result):
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            if not cell["presented_text"]:
                assert cell["state"] == "empty"
                assert "empty_cell_not_zero" in cell["quality_flags"]
                assert cell["numeric_value"] is None


class TestRowBasedGrid:
    """复核 P1-2：按行线段覆盖建网格 —— 合并格不能被硬切开。"""

    def test_row_bounds_recorded(self, table3_result):
        reg = table3_result["regions"][0]
        for d in reg["grid"]["row_column_bounds"]:
            assert len(d["column_bounds"]) >= 2
            assert d["column_count"] == len(d["column_bounds"]) - 1

    def test_table2_has_merged_rows(self):
        """表2 存在合并格，各行列数应该不一致（这正说明没有被硬切）。"""
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])
        reg = r["regions"][0]
        counts = {d["column_count"] for d in reg["grid"]["row_column_bounds"]}
        # 如果全部行都是 3 列，说明合并格仍被硬切开
        assert len(counts) > 1 or "merged_cells_present_row_column_counts_differ" in reg["quality_flags"]


# ---------------------------------------------------------------- 合成 PDF

def _make_synthetic_pdf(tmp_path):
    """造一个含两表 + 空格 + 局部竖线的 PDF。

    为什么需要：真实 PDF 只能证明"这一个版本"的提取结果。
    合成 PDF 能固定结构（已知每格内容），用来验证网格逻辑本身。
    """
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)

    def rect(x0, y0, x1, y1):
        page.draw_line((x0, y0), (x1, y0))
        page.draw_line((x0, y1), (x1, y1))

    # 表A：y=100~200，3 列 2 行（竖线贯穿）
    x0, x1 = 50, 350
    rows = [100, 150, 200]
    cols = [50, 150, 250, 350]
    for y in rows:
        page.draw_line((x0, y), (x1, y))
    for x in cols:
        page.draw_line((x, rows[0]), (x, rows[-1]))
    page.insert_text((60, 130), "A1", fontsize=10)
    page.insert_text((160, 130), "A2", fontsize=10)
    page.insert_text((260, 130), "A3", fontsize=10)
    page.insert_text((60, 180), "B1", fontsize=10)
    page.insert_text((160, 180), "B2", fontsize=10)
    # 第三格**故意留空**，用来验证全网格遍历会把空格也输出

    # 表B：y=400~500，第一行合并（无竖线），第二行 2 列
    x0b, x1b = 50, 350
    rows_b = [400, 450, 500]
    for y in rows_b:
        page.draw_line((x0b, y), (x1b, y))
    page.draw_line((x0b, rows_b[0]), (x0b, rows_b[-1]))
    page.draw_line((x1b, rows_b[0]), (x1b, rows_b[-1]))
    # 只在第二行加中间竖线 → 第一行是合并格
    page.draw_line((200, rows_b[1]), (200, rows_b[2]))
    page.insert_text((60, 430), "MERGED", fontsize=10)
    page.insert_text((60, 480), "L", fontsize=10)
    page.insert_text((210, 480), "R", fontsize=10)

    path = tmp_path / "synthetic.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


@pytest.fixture(scope="module")
def synthetic_setup(tmp_path_factory):
    import hashlib
    tmp = tmp_path_factory.mktemp("synthetic")
    pdf = _make_synthetic_pdf(tmp)
    sha = hashlib.sha256(open(pdf, "rb").read()).hexdigest()
    cfg = {
        "schema_version": REGION_SCHEMA,
        "config_id": "synthetic-test",
        "source_sha256": sha,
        "pdf_page": 1,
        "regions": [
            {"id": "tableA", "bbox": [45, 95, 355, 205],
             "strategy": "explicit_grid_candidate", "expected_columns": 3},
            {"id": "tableB", "bbox": [45, 395, 355, 505],
             "strategy": "explicit_grid_candidate", "expected_columns": 2},
        ],
    }
    return pdf, cfg


class TestSynthetic:
    """合成 PDF：结构已知，能验证网格逻辑本身。"""

    def test_two_tables_do_not_cross(self, synthetic_setup):
        pdf, cfg = synthetic_setup
        r = extract_region_candidates(pdf, cfg)
        assert len(r["regions"]) == 2
        hA = set(r["regions"][0]["grid"]["horizontal_rules"])
        hB = set(r["regions"][1]["grid"]["horizontal_rules"])
        assert not (hA & hB), f"两表共用横线: {hA & hB}"

    def test_tableA_three_columns(self, synthetic_setup):
        pdf, cfg = synthetic_setup
        r = extract_region_candidates(pdf, cfg, region_ids=["tableA"])
        reg = r["regions"][0]
        counts = {d["column_count"] for d in reg["grid"]["row_column_bounds"]}
        assert counts == {3}, f"表A 每行 3 列，实际 {counts}"

    def test_tableB_merged_row_detected(self, synthetic_setup):
        """表B 第一行没有中间竖线 → 该行只有 1 列（合并格），不是 2 列。"""
        pdf, cfg = synthetic_setup
        r = extract_region_candidates(pdf, cfg, region_ids=["tableB"])
        reg = r["regions"][0]
        counts = [d["column_count"] for d in reg["grid"]["row_column_bounds"]]
        assert 1 in counts, f"合并行应识别为 1 列，实际 {counts}"
        assert max(counts) == 2, f"另一行应是 2 列，实际 {counts}"
        assert "merged_cells_present_row_column_counts_differ" in reg["quality_flags"]

    def test_merged_row_text_not_split(self, synthetic_setup):
        """合并行的文字不能被拆到两格。"""
        pdf, cfg = synthetic_setup
        r = extract_region_candidates(pdf, cfg, region_ids=["tableB"])
        reg = r["regions"][0]
        texts = [c["presented_text"] for c in reg["cells"]]
        assert any("MERGED" in t for t in texts), f"合并格文字被拆开：{texts}"

    def test_empty_cells_present(self, synthetic_setup):
        pdf, cfg = synthetic_setup
        r = extract_region_candidates(pdf, cfg, region_ids=["tableA"])
        reg = r["regions"][0]
        empties = [c for c in reg["cells"] if c["state"] == "empty"]
        assert empties, "表A 的空白格应出现在结果里（全网格遍历）"
        assert all(c["numeric_value"] is None for c in empties)

    def test_hash_binding(self, synthetic_setup, tmp_path):
        pdf, cfg = synthetic_setup
        bad = json.loads(json.dumps(cfg))
        bad["source_sha256"] = "a" * 64
        with pytest.raises(SourceMismatch):
            extract_region_candidates(pdf, bad)


class TestWatermark:
    """渲染对照时发现的问题：水印字被当成单元格内容。

    实测 p8 的水印 `T` 是 120pt，正文 8.25pt（14.5 倍）。
    图上它是淡色水印、肉眼几乎看不见，但文字层存在，
    所以 `食物种类` 被拼成了 `食物种类T`。

    **不自动剔除**（可能是真内容），但必须标出来并给一份 clean_text。
    """

    def test_watermark_detected(self, table3_result):
        reg = table3_result["regions"][0]
        wm = [c for c in reg["cells"] if "watermark_candidate" in c["quality_flags"]]
        assert wm, "应检出 p8 的水印字符"

    def test_clean_text_differs(self, table3_result):
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            if "watermark_candidate" in cell["quality_flags"]:
                assert cell["presented_text"] != cell["text_excluding_watermark"]
                assert cell["watermark_chars"], "标记了水印却没给出字符"

    def test_watermark_size_is_anomalous(self, table3_result):
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            for w in cell["watermark_chars"]:
                assert w["size"] > 50, f"水印字号应远大于正文，实际 {w['size']}"

    def test_normal_cells_unchanged(self, table3_result):
        """没有水印的格，clean_text 必须等于 presented_text。"""
        reg = table3_result["regions"][0]
        for cell in reg["cells"]:
            if "watermark_candidate" not in cell["quality_flags"]:
                assert cell["text_excluding_watermark"] == cell["presented_text"]


# ---------------------------------------------------------------- 复核 v2（2026-10-28）

class TestRotation:
    """P1：旋转页的坐标系。

    实测 600x800 的页设 rotation=90 后：
        page.rect    = 800x600（旋转后）
        mediabox     = 600x800（未旋转，文字/线条坐标用的这套）

    用 page.rect 做边界检查，等于拿两套坐标比 —— 会错误接受越界区域。
    现在非零旋转直接拒绝（坐标系语义没验证过，猜比报错危险）。
    """

    @staticmethod
    def _make_rotated(tmp_path, rotation):
        import hashlib
        import pymupdf
        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        page.set_rotation(rotation)
        page.insert_text((50, 100), "x", fontsize=10)
        path = tmp_path / f"rot{rotation}.pdf"
        doc.save(str(path))
        doc.close()
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        cfg = {
            "schema_version": REGION_SCHEMA,
            "config_id": f"rot{rotation}",
            "source_sha256": sha,
            "pdf_page": 1,
            "regions": [{"id": "r", "bbox": [10, 10, 300, 300],
                         "strategy": "explicit_grid_candidate"}],
        }
        return str(path), cfg

    @pytest.mark.parametrize("rotation", [90, 180, 270])
    def test_rotated_page_rejected(self, tmp_path, rotation):
        pdf, cfg = self._make_rotated(tmp_path, rotation)
        with pytest.raises(UnsupportedRotation):
            verify_source(cfg, pdf)

    def test_rotation_zero_ok(self, tmp_path):
        pdf, cfg = self._make_rotated(tmp_path, 0)
        ev = verify_source(cfg, pdf)
        assert ev["rotation_supported"] is True
        assert ev["coordinate_basis"] == "unrotated_mediabox_points"

    def test_real_pdf_has_no_rotation(self):
        cfg = load_region_config(CONFIG_PATH)
        ev = verify_source(cfg, REAL_PDF)
        assert ev["page_rotation"] == 0
        assert ev["rotation_supported"] is True


class TestExpectedColumns:
    """P2：expected_columns 必须真正参与检查，不能只是"存着"。

    之前填 99 也能提取成功、没有任何提示 —— 等于没校验。
    现在定义为**最大结构列数**，并和实际结果比对。
    """

    def _with(self, n):
        import copy
        cfg = copy.deepcopy(load_region_config(CONFIG_PATH))
        cfg["regions"][0]["expected_columns"] = n
        return cfg

    def test_correct_value_matches(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        check = r["regions"][0]["column_check"]
        assert check["matched"] is True
        assert check["observed_max_columns"] == 2
        assert check["semantics"] == "max_structural_columns"

    def test_wrong_value_flagged(self):
        r = extract_region_candidates(REAL_PDF, self._with(99), region_ids=["table3"])
        reg = r["regions"][0]
        assert reg["column_check"]["matched"] is False
        assert "column_count_mismatch" in reg["quality_flags"]

    def test_zero_rejected(self):
        cfg = self._with(0)
        with pytest.raises(ConfigInvalid, match=">= 1"):
            validate_region_config(cfg)

    def test_negative_rejected(self):
        with pytest.raises(ConfigInvalid, match=">= 1"):
            validate_region_config(self._with(-3))

    def test_merged_rows_not_false_positive(self):
        """表3 有 1 行合并（脚注跨两列），各行列数是 {2,1}。
        expected=2 应该匹配 —— 判据是**最大**列数，不是"每行都要 2"。"""
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        reg = r["regions"][0]
        counts = {d["column_count"] for d in reg["grid"]["row_column_bounds"]}
        assert counts == {2, 1}
        assert reg["column_check"]["matched"] is True


class TestVerticalMerge:
    """P2：跨行合并要基于横线实际覆盖给证据。

    表2 的"能量及营养素"跨 r0+r1：r0c0 空、r1c0 有字，
    而两行之间的横线只从 x=216 画起，左边半截没有线。
    """

    def test_table2_row_span_candidate(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])
        reg = r["regions"][0]
        cands = reg["vertical_merge_candidates"]
        assert cands, "应检出跨行合并候选"
        pair = {(tuple(c["empty_cell"]), tuple(c["text_cell"])) for c in cands}
        assert ((0, 0), (1, 0)) in pair, f"缺 r0c0+r1c0，实际 {pair}"

    def test_evidence_is_geometric(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])
        for c in r["regions"][0]["vertical_merge_candidates"]:
            assert c["evidence"] == "no_full_hline_between"
            assert c["suggested_rowspan"] >= 2

    def test_table3_no_row_span(self):
        """表3 每行都有完整横线，不该报跨行合并。"""
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        assert r["regions"][0]["vertical_merge_candidates"] == []


class TestSemanticRole:
    """P2：语义角色按**行**判，不能固定"前两行是表头"。

    表3 只有 1 行表头 —— 固定两行会把 `谷薯类/g | 250~400` 标成表头，
    下游按 header/data 拆分就丢两条数据。
    """

    def test_table3_single_header_row(self, table3_result):
        reg = table3_result["regions"][0]
        header_rows = {c["row"] for c in reg["cells"] if c.get("role") == "header"}
        assert header_rows == {0}, f"表3 只有 r0 是表头，实际 {header_rows}"

    def test_table3_data_rows_kept(self, table3_result):
        reg = table3_result["regions"][0]
        data = [c for c in reg["cells"] if c.get("role") == "data"]
        assert len(data) >= 14, f"表3 应有 14+ 个数据格，实际 {len(data)}"
        assert any("谷薯类" in c["presented_text"] for c in data)

    def test_table3_footnote(self, table3_result):
        reg = table3_result["regions"][0]
        fn = [c for c in reg["cells"] if c.get("role") == "footnote"]
        assert fn, "表3 末行脚注应标 footnote"
        assert "注" in fn[0]["presented_text"]

    def test_table2_two_header_rows(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])
        reg = r["regions"][0]
        header_rows = {c["row"] for c in reg["cells"] if c.get("role") == "header"}
        assert header_rows == {0, 1}, f"表2 是双层表头，实际 {header_rows}"

    def test_role_source_recorded(self, table3_result):
        """每个角色都要带 role_source —— 复核者要知道这是规则推的。"""
        reg = table3_result["regions"][0]
        for c in reg["cells"]:
            assert c.get("role"), f"r{c['row']}c{c['column']} 缺 role"
            assert c.get("role_source"), "缺 role_source"


class TestRegionIdsSemantics:
    """region_ids 的三种语义必须分开。

    之前 `if region_ids:` 把空列表当成 falsy → **静默返回全部区域**。
    调用方传 `[]` 多半是算错了筛选条件，拿到全量却以为筛过了 —— 最危险的那种静默。
    """

    def test_none_means_all(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=None)
        assert {x["id"] for x in r["regions"]} == {"table2", "table3"}

    def test_empty_list_rejected(self):
        cfg = load_region_config(CONFIG_PATH)
        with pytest.raises(ConfigInvalid, match="空列表"):
            extract_region_candidates(REAL_PDF, cfg, region_ids=[])

    def test_string_rejected(self):
        """传字符串是最常见的误用（以为能当单个 id）。"""
        cfg = load_region_config(CONFIG_PATH)
        with pytest.raises(ConfigInvalid, match="必须是列表"):
            extract_region_candidates(REAL_PDF, cfg, region_ids="table3")

    def test_unknown_rejected(self):
        cfg = load_region_config(CONFIG_PATH)
        with pytest.raises(UnknownRegion):
            extract_region_candidates(REAL_PDF, cfg, region_ids=["nope"])

    def test_single_region(self):
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        assert [x["id"] for x in r["regions"]] == ["table3"]


class TestSingleReadSnapshot:
    """校验和提取必须用同一份不可变 bytes。

    之前 verify_source 读一次文件、extract 再读一次 ——
    两次之间文件被替换，就会"校验的是 A 版、提取的是 B 版"。
    """

    def test_verify_accepts_bytes(self):
        """给了 pdf_bytes 就不该再碰文件路径。"""
        cfg = load_region_config(CONFIG_PATH)
        data = open(REAL_PDF, "rb").read()
        # 传一个不存在的路径 + 正确的 bytes：只要不读文件就能过
        ev = verify_source(cfg, "不存在的路径.pdf", pdf_bytes=data)
        assert ev["sha256_matches"] is True

    def test_bytes_hash_mismatch_rejected(self):
        """bytes 和配置不符时照样拒绝。"""
        cfg = load_region_config(CONFIG_PATH)
        with pytest.raises(SourceMismatch):
            verify_source(cfg, REAL_PDF, pdf_bytes=b"not a pdf")

    def test_extract_uses_one_snapshot(self):
        """extract 走的是同一条路 —— 结果里的 sha256 应和文件一致。"""
        cfg = load_region_config(CONFIG_PATH)
        r = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        import hashlib
        actual = hashlib.sha256(open(REAL_PDF, "rb").read()).hexdigest()
        assert r["source_verification"]["source_sha256"] == actual


class TestFootnoteRecognition:
    """脚注识别要覆盖真实形态，不能只认 `注:` 一种。

    实测 p8 表2 的两种脚注此前都被标成 data：
        '  注1:为轻度身体活动水平...'    ← 前导空格 + 注1
        'a   能量供给量应达到...'        ← 字母 + 多空格 + 正文
    而数据行的 `a能量/kJ(kcal)` 里 a 后面**紧跟中文**，不能误判。
    """

    @pytest.fixture(scope="class")
    def table2(self):
        cfg = load_region_config(CONFIG_PATH)
        return extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])["regions"][0]

    def test_注N_recognized(self, table2):
        fn = [c for c in table2["cells"] if c["role"] == "footnote"]
        assert any("注1" in c["presented_text"] for c in fn), "注1 应标 footnote"

    def test_letter_marker_recognized(self, table2):
        fn = [c for c in table2["cells"] if c["role"] == "footnote"]
        assert any(c["presented_text"].strip().startswith("a") for c in fn)

    def test_data_row_not_misjudged(self, table2):
        """`能量ᵃ/kJ(kcal)` 是数据，不是脚注。

        标记位置按**原件实际排布**：上标 a 在「能量」之后（渲染核对图
        对照-table2-p8.png 里就是 `能量ᵃ/kJ(kcal)`），不是写在名称前面。
        所以这里用 `kJ(kcal)` 定位这一格，不假设标记在首。
        """
        data = [c for c in table2["cells"] if "kJ(kcal)" in c["presented_text"]]
        assert len(data) == 1, f"应只有一格含 kJ(kcal)，实际 {len(data)}"
        assert data[0]["role"] == "data", "上标 a 后紧跟中文应判 data"
        assert data[0]["presented_text"] == "能量a/kJ(kcal)"

    def test_multiple_footnotes_flagged(self, table2):
        """一行塞了两个脚注要标出来（注1+注2 / a+b）。"""
        multi = [c for c in table2["cells"]
                 if "multiple_footnotes_in_one_cell" in c["quality_flags"]]
        assert len(multi) >= 2, f"应有至少 2 格多脚注，实际 {len(multi)}"

    def test_table3_footnote(self, table3_result):
        reg = table3_result["regions"][0]
        fn = [c for c in reg["cells"] if c["role"] == "footnote"]
        assert fn and "注" in fn[0]["presented_text"]


class TestRowSpanSpanCheck:
    """rowspan 候选必须核对左右边界，不能只按列序号。

    合并格会让不同行的列边界不同 —— 同一个列序号在两行里可能覆盖
    完全不同的横向范围。只按序号匹配会建议出不存在的跨行合并。
    """

    def test_real_merge_same_span(self):
        """表2 的 r0c0 + r1c0 确实同宽（都是 63.07~216.48）。"""
        cfg = load_region_config(CONFIG_PATH)
        reg = extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])["regions"][0]
        cands = reg["vertical_merge_candidates"]
        assert cands, "应检出 r0c0+r1c0"
        by_key = {(c["row"], c["column"]): c for c in reg["cells"]}
        for cand in cands:
            a = by_key[tuple(cand["empty_cell"])]
            b = by_key[tuple(cand["text_cell"])]
            assert abs(a["bbox"][0] - b["bbox"][0]) < 2.0
            assert abs(a["bbox"][2] - b["bbox"][2]) < 2.0

    def test_different_width_not_merged(self, tmp_path):
        """合成：上一行 2 列（中间线在 x=300），下一行 3 列（x=200/300）。
        列序号 0 的宽度不同（150 vs 200）→ 不该建议合并。"""
        import hashlib
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        # 三行：y=100/200/300
        for y in (100, 200, 300):
            page.draw_line((50, y), (400, y))
        page.draw_line((50, 100), (50, 300))
        page.draw_line((400, 100), (400, 300))
        # 第一行中间线在 300
        page.draw_line((300, 100), (300, 200))
        # 第二行中间线在 200 和 300
        page.draw_line((200, 200), (200, 300))
        page.draw_line((300, 200), (300, 300))
        # 第一行左格留空，第二行左格写字
        page.insert_text((210, 250), "text", fontsize=10)

        path = tmp_path / "span.pdf"
        doc.save(str(path))
        doc.close()
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        cfg = {
            "schema_version": REGION_SCHEMA,
            "config_id": "span-test",
            "source_sha256": sha,
            "pdf_page": 1,
            "regions": [{"id": "t", "bbox": [45, 95, 405, 305],
                         "strategy": "explicit_grid_candidate"}],
        }
        reg = extract_region_candidates(str(path), cfg)["regions"][0]
        cands = reg["vertical_merge_candidates"]
        # 左格宽度不同（50~300 vs 50~200），不应建议合并
        bad = [c for c in cands if c["empty_cell"] == [0, 0] and c["text_cell"] == [1, 0]]
        assert not bad, f"不同宽度的格子不该建议合并，实际 {bad}"

    def test_evidence_always_geometric(self):
        cfg = load_region_config(CONFIG_PATH)
        for rid in ("table2", "table3"):
            reg = extract_region_candidates(REAL_PDF, cfg, region_ids=[rid])["regions"][0]
            for c in reg["vertical_merge_candidates"]:
                assert c["evidence"] == "no_full_hline_between"


# ---------------------------------------------------------------- 阅读顺序

class TestReadingOrderOverlap:
    """阅读顺序的两个判据（基线接近 / bbox 纵向重叠）都要覆盖。

    实测 p8 的 `维生素A/μgRE`：`μ` 的基线比正文低 2.5pt，超过基线容差，
    单靠基线判据会被当成第二行、甩到整串末尾 → 输出 `维生素A/gREμ`。
    但它和正文行的纵向重叠是 85%，明显同一行。
    """

    @pytest.fixture(scope="class")
    def table2(self):
        cfg = load_region_config(CONFIG_PATH)
        return extract_region_candidates(REAL_PDF, cfg, region_ids=["table2"])["regions"][0]

    def test_mu_stays_inline(self, table2):
        """μ 不能被甩到末尾。"""
        texts = [c["presented_text"] for c in table2["cells"]]
        assert any("μgRE" in t for t in texts), f"μgRE 顺序错乱，实际 {texts[:6]}"
        assert not any("gREμ" in t for t in texts), "μ 被排到了行尾"

    def test_watermark_appended_not_inline(self, table2):
        """120pt 水印字不能被并进正文行中间。

        水印 bbox 高 120pt，纵向覆盖整格，用重叠判据一定会命中；
        所以它必须走"离群字号"分支，排在正文之后。
        """
        for c in table2["cells"]:
            if "watermark_candidate" not in c["quality_flags"]:
                continue
            # 水印字只出现在首尾，不能夹在正文中间
            assert not any(ch in c["presented_text"][1:-1] for ch in "NSC"), \
                f"水印字混进正文中间：{c['presented_text']!r}"

    def test_superscript_marker_kept_next_to_name(self, table2):
        """上标 a 在原件里写在「能量」之后，顺序要跟着原件。"""
        texts = [c["presented_text"] for c in table2["cells"]]
        assert "能量a/kJ(kcal)" in texts, f"上标位置不对，实际 {texts[:4]}"


# ---------------------------------------------------------------- 脚注绑定

class TestFootnoteBinding:
    """脚注绑定：只给关系，不改文本，全部待审。

    实测 p8 四种情况：
        table2 `a` / `b`    → 绑到 r2c0（能量）/ r3c0（蛋白质）  ← cell
        table2 `注1` / `注2` → 表内无 1/2 上标 → 整表            ← table
        table3 `注:`        → 表内无标记 → 整表                  ← table
    """

    @pytest.fixture(scope="class")
    def tables(self):
        cfg = load_region_config(CONFIG_PATH)
        res = extract_region_candidates(REAL_PDF, cfg)
        return {r["id"]: r for r in res["regions"]}

    def test_letter_marker_bound_to_cell(self, tables):
        b = {x["marker"]: x for x in tables["table2"]["footnote_bindings"]}
        assert b["a"]["binding_level"] == "cell"
        assert b["a"]["targets"] == ["r2c0"], f"a 应绑能量行，实际 {b['a']['targets']}"
        assert b["b"]["targets"] == ["r3c0"], f"b 应绑蛋白质行，实际 {b['b']['targets']}"
        assert b["a"]["confidence"] == "high"

    def test_numbered_note_falls_back_to_table(self, tables):
        b = {x["marker"]: x for x in tables["table2"]["footnote_bindings"]}
        assert b["注1"]["binding_level"] == "table"
        assert b["注2"]["binding_level"] == "table"
        assert b["注1"]["applies_to"] == "all_cells_in_region"
        assert b["注1"]["confidence"] == "low", "整表兜底必须是低置信度"

    def test_table3_footnote_bound_to_table(self, tables):
        fns = tables["table3"]["footnote_bindings"]
        assert len(fns) == 1
        assert fns[0]["binding_level"] == "table"
        assert fns[0]["text"].startswith("参考《中国居民膳食指南》")

    def test_multiple_footnotes_split(self, tables):
        """一个格里两条脚注要切成两条，各自带 char_span。"""
        fns = tables["table2"]["footnote_bindings"]
        assert len(fns) == 4, f"表2 应有 4 条脚注，实际 {len(fns)}"
        for f in fns:
            assert f["text"], f"{f['marker']} 切出空文本"
            assert f["char_span"][1] > f["char_span"][0]
        a, b = [x for x in fns if x["marker"] == "a"][0], [x for x in fns if x["marker"] == "b"][0]
        assert "能量供给量" in a["text"]
        assert "蛋白质应达到" in b["text"]

    def test_watermark_stripped_from_footnote_text(self, tables):
        """脚注文本尾部的水印字要剔除并留痕，不能静默丢。"""
        fns = {x["marker"]: x for x in tables["table2"]["footnote_bindings"]}
        assert fns["注2"]["text"].endswith("。"), f"实际 {fns['注2']['text']!r}"
        assert fns["注2"].get("stripped_watermark_chars") == ["N"]
        assert fns["b"]["text"].endswith("。")
        assert fns["b"].get("stripped_watermark_chars") == ["C"]

    def test_no_orphan_inline_markers(self, tables):
        """p8 两个上标标记都有对应脚注，不该有孤儿。"""
        assert tables["table2"]["orphan_inline_markers"] == []
        assert tables["table2"]["footnote_binding_summary"]["orphan_inline_markers"] == 0

    def test_subscript_not_treated_as_marker(self, tables):
        """`维生素B₁/mg` 的 1 是小字号但**下标**，不能当脚注标记。

        判据是"前一个字符是 ASCII 字母 → 属于单词"，
        不是"小字号就是标记"。否则 B1/B2 会各多出一个假标记。
        """
        markers = {(m["marker"], m["cell_ref"])
                   for m in tables["table2"]["inline_footnote_markers"]}
        assert markers == {("a", "r2c0"), ("b", "r3c0")}, f"实际 {markers}"

    def test_marker_position_is_measured(self, tables):
        """`is_superscript` 必须是量出来的，不是"小字号即上标"的假定。"""
        from kb_forge.pdf_table_regions import _vertical_position

        for m in tables["table2"]["inline_footnote_markers"]:
            assert m["position"] == "superscript"
            assert m["is_superscript"] is True

        cells = {(c["row"], c["column"]): c for c in tables["table2"]["cells"]}
        b1 = cells[(10, 0)]  # 维生素B1/mg
        small = [t for t in b1["tokens"] if t["size"] < 8.25]
        assert small, "维生素B1 应有小字号 token"
        assert _vertical_position(b1, small[0]) == "subscript", "B1 的 1 是下标"

    def test_summary_counts_consistent(self, tables):
        for rid in ("table2", "table3"):
            s = tables[rid]["footnote_binding_summary"]
            assert s["bound_to_cell"] + s["bound_to_table"] == s["footnote_entries"]
            assert s["footnote_entries"] == len(tables[rid]["footnote_bindings"])

    def test_bindings_never_modify_cell_text(self, tables):
        """绑定只加字段，presented_text 必须保持原样（含水印字）。"""
        cells = {(c["row"], c["column"]): c for c in tables["table2"]["cells"]}
        assert cells[(2, 0)]["presented_text"] == "能量a/kJ(kcal)"
        assert "a" in cells[(15, 0)]["presented_text"]
        assert "C" in cells[(15, 0)]["presented_text"], "水印字不能被从原文里删掉"

    def test_all_bindings_pending(self, tables):
        for rid in ("table2", "table3"):
            for f in tables[rid]["footnote_bindings"]:
                assert f["review_status"] == "pending"


# ---------------------------------------------------------------- 影子片段

class TestShadowFragments:
    """影子片段：可检索、但不参与正式答复。"""

    @pytest.fixture(scope="class")
    def shadow(self):
        from kb_forge.shadow_fragments import build_shadow_fragments

        cfg = load_region_config(CONFIG_PATH)
        cand = extract_region_candidates(REAL_PDF, cfg)
        return build_shadow_fragments(cand)

    def test_fragment_count(self, shadow):
        assert shadow["fragment_count"] == 22, f"实际 {shadow['fragment_count']}"
        assert shadow["by_kind"] == {"table_row": 20, "table_summary": 2}

    def test_never_activated(self, shadow):
        assert shadow["review_status"] == "pending"
        assert shadow["activation_allowed"] is False
        assert shadow["ingested"] is False, "影子片段不得自动入库"
        for f in shadow["fragments"]:
            assert f["review_status"] == "pending"
            assert f["eligible_for_numeric_use"] is False
            assert f["activation_allowed"] is False

    def test_fragment_traceable(self, shadow):
        """每个片段都要能回到 原件/页码/区域/行列。"""
        for f in shadow["fragments"]:
            ref = f["source_ref"]
            assert ref["doc_id"] and ref["pdf_page"] == 8
            assert ref["region_id"] in ("table2", "table3")
            assert len(ref["region_bbox"]) == 4
            assert f["provenance"]["detector"] == "explicit_region_grid_candidate"

    def test_row_text_readable(self, shadow):
        by_id = {f["fragment_id"]: f for f in shadow["fragments"]}
        r2 = by_id["tcnss012-2021-p8#p8#table2#r2"]
        # 标记从标签里去掉，但记在 stripped 里
        assert r2["label"] == "能量/kJ(kcal)"
        assert r2["stripped"] == {"r2c0": ["a"]}
        assert "9450(2250)" in r2["text"] and "7560(1800)" in r2["text"]

    def test_single_value_row_no_header_noise(self, shadow):
        """单值行不该塞表头名（`谷薯类/g：1人1日配餐目标 250~400` 太啰嗦）。"""
        by_id = {f["fragment_id"]: f for f in shadow["fragments"]}
        r1 = by_id["tcnss012-2021-p8#p8#table3#r1"]
        assert r1["text"] == "谷薯类/g：250~400", f"实际 {r1['text']!r}"
        assert r1["values"][0]["header_path"] == ["1人1日配餐目标"]

    def test_merged_cell_uses_covering_header(self, shadow):
        """跨两列的合并值格只取**覆盖它**的表头，不能把「男性/女性」都贴上。"""
        by_id = {f["fragment_id"]: f for f in shadow["fragments"]}
        r4 = by_id["tcnss012-2021-p8#p8#table2#r4"]
        assert r4["text"] == "脂肪供能比/%：20~30", f"实际 {r4['text']!r}"

    def test_merged_row_is_two_columns(self, shadow):
        """维生素C 行原件里没有中间竖线，是合并格 —— 所以不带性别标签是对的。

        这条钉住"合并"和"某一列为空"的区分：前者是 2 列，后者是 3 列。
        """
        by_id = {f["fragment_id"]: f for f in shadow["fragments"]}
        r12 = by_id["tcnss012-2021-p8#p8#table2#r12"]
        assert r12["text"] == "维生素C/mg：100", f"实际 {r12['text']!r}"
        assert len(r12["cell_refs"]) == 2, "维生素C 行应是合并格（2 列）"

    def test_empty_column_keeps_label(self, tmp_path):
        """3 列但某一列为空时**必须**保留列标签，否则分不清值属于谁。"""
        import hashlib

        import pymupdf
        from kb_forge.shadow_fragments import build_shadow_fragments

        doc = pymupdf.open()
        page = doc.new_page(width=600, height=400)
        for y in (100, 140, 180, 220):
            page.draw_line((50, y), (450, y))
        for x in (50, 200, 325, 450):
            page.draw_line((x, 100), (x, 220))
        page.insert_text((55, 130), "item", fontsize=10)
        page.insert_text((205, 130), "male", fontsize=10)
        page.insert_text((330, 130), "female", fontsize=10)
        page.insert_text((55, 170), "vitC", fontsize=10)
        page.insert_text((205, 170), "100", fontsize=10)
        # 女性格故意留空
        page.insert_text((55, 210), "fiber", fontsize=10)
        page.insert_text((205, 210), "25", fontsize=10)
        page.insert_text((330, 210), "30", fontsize=10)

        path = tmp_path / "cols.pdf"
        doc.save(str(path))
        doc.close()
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        cfg = {
            "schema_version": REGION_SCHEMA,
            "config_id": "cols-test",
            "source_sha256": sha,
            "pdf_page": 1,
            "regions": [{"id": "t", "bbox": [45, 95, 455, 225],
                         "strategy": "explicit_grid_candidate"}],
        }
        cand = extract_region_candidates(str(path), cfg)
        out = build_shadow_fragments(cand)
        rows = {f["label"]: f["text"] for f in out["fragments"] if f["kind"] == "table_row"}
        assert rows["vitC"] == "vitC：male 100", f"实际 {rows['vitC']!r}"
        assert rows["fiber"] == "fiber：male 25，female 30", f"实际 {rows['fiber']!r}"

    def test_cell_bound_footnote_attached(self, shadow):
        by_id = {f["fragment_id"]: f for f in shadow["fragments"]}
        r2 = by_id["tcnss012-2021-p8#p8#table2#r2"]
        markers = {n["marker"] for n in r2["footnote_refs"]}
        assert "a" in markers, "能量行应带 a 脚注"
        a = [n for n in r2["footnote_refs"] if n["marker"] == "a"][0]
        assert a["binding_level"] == "cell" and "能量供给量" in a["text"]

    def test_table_note_reaches_every_row(self, shadow):
        """整表脚注（注1/注2）要出现在每一行 —— 它们是数字的适用前提。"""
        rows = [f for f in shadow["fragments"]
                if f["kind"] == "table_row" and f["region_id"] == "table2"]
        assert rows
        for f in rows:
            markers = {n["marker"] for n in f["footnote_refs"]}
            assert {"注1", "注2"} <= markers, f"{f['fragment_id']} 缺整表脚注"

    def test_summary_has_table_title(self, shadow):
        s = [f for f in shadow["fragments"]
             if f["kind"] == "table_summary" and f["region_id"] == "table3"][0]
        assert "膳食食物量为基础的营养配餐目标" in s["text"]
        assert "谷薯类/g" in s["text"]

    def test_skipped_when_grid_missing(self):
        """网格没建立就跳过，不能把"检测失败"伪装成"有内容"。"""
        from kb_forge.shadow_fragments import build_shadow_fragments

        fake = {
            "config_id": "x", "pdf_page": 1,
            "regions": [{"id": "bad", "label": "坏表", "bbox": [0, 0, 10, 10],
                         "cells": [], "grid": {"established": False}}],
        }
        out = build_shadow_fragments(fake)
        assert out["fragment_count"] == 0
        assert out["skipped_regions"][0]["reason"] == "grid_not_established"

    def test_write_refuses_overwrite(self, tmp_path, shadow):
        from kb_forge.shadow_fragments import write_shadow_fragments

        cfg = load_region_config(CONFIG_PATH)
        cand = extract_region_candidates(REAL_PDF, cfg, region_ids=["table3"])
        out = tmp_path / "f.json"
        write_shadow_fragments(cand, out)
        with pytest.raises(FileExistsError):
            write_shadow_fragments(cand, out)


# ---------------------------------------------------------------- 表头判定

class TestNumericValueHeuristic:
    """「这一格有没有数值」的三档判据。

    这是表头/数据分行的基础。判错一个，下游就丢一行数据。
    """

    @pytest.fixture(scope="class")
    def f(self):
        from kb_forge.pdf_table_regions import _has_numeric_value

        return _has_numeric_value

    def test_unit_value(self, f):
        assert f("鸡蛋饼（面粉60g，鸡蛋50g）")
        assert f("250~400")
        assert f("300mL")

    def test_range_without_unit(self, f):
        assert f("20~30")

    def test_bare_number(self, f):
        assert f("9450(2250)")
        assert f("1.2")

    def test_label_with_digit_is_not_value(self, f):
        """`1人1日配餐目标` 有数字但是表头标签 —— 数字后面紧跟汉字，不算数值。"""
        assert not f("1人1日配餐目标")

    def test_pure_label(self, f):
        assert not f("配餐目标")
        assert not f("能量及营养素")
        assert not f("男性")
        assert not f("早餐")
        assert not f("")


class TestHeaderRowDetection:
    """表头行数可以是 0、1、2，不能固定。"""

    def _rows(self, texts_per_row):
        rows = {}
        for r, texts in enumerate(texts_per_row):
            rows[r] = [{"row": r, "column": c, "presented_text": t}
                       for c, t in enumerate(texts)]
        return rows

    def test_no_header_table(self):
        """食谱表根本没有表头 —— 第 0 行是数据。"""
        from kb_forge.pdf_table_regions import _detect_header_rows

        rows = self._rows([["早餐", "鸡蛋饼（面粉60g）"],
                           ["中餐", "杂粮饭（粳米60g）"]])
        assert _detect_header_rows(rows) == set()

    def test_single_header_row(self):
        from kb_forge.pdf_table_regions import _detect_header_rows

        rows = self._rows([["食物种类", "1人1日配餐目标"],
                           ["谷薯类/g", "250~400"]])
        assert _detect_header_rows(rows) == {0}

    def test_two_header_rows(self):
        from kb_forge.pdf_table_regions import _detect_header_rows

        rows = self._rows([["", "配餐目标"],
                           ["能量及营养素", "男性", "女性"],
                           ["能量/kJ(kcal)", "9450(2250)", "7560(1800)"]])
        assert _detect_header_rows(rows) == {0, 1}

    def test_all_text_table_has_no_header(self):
        """全表没有数值 → 没有证据能确定表头 → 不设表头。

        宁可把可能的表头当数据（多一行噪声），也不能把数据当表头（整行丢失）。
        实测《家庭减盐行为指南》p8 的空白填报表就是这种情况：
        `使用量 | 克`、`人次数 | 人次` —— 数值是给人手填的。
        """
        from kb_forge.pdf_table_regions import _detect_header_rows

        rows = self._rows([["项目", "说明"], ["甲", "乙"], ["丙", "丁"]])
        assert _detect_header_rows(rows) == set()

    def test_blank_form_keeps_all_rows(self):
        """空白填报表：每行都是数据，一行都不能少。"""
        from kb_forge.pdf_table_regions import _detect_header_rows

        rows = self._rows([["家庭日常一周烹调用盐使用量", "克"],
                           ["家庭日常一周就餐总人次数", "人次"],
                           ["家庭人均每日烹调用盐摄入量", "克/(人·天)"]])
        assert _detect_header_rows(rows) == set()

    def test_header_cap(self):
        """表头最多 MAX_HEADER_ROWS 行，防呆。"""
        from kb_forge.pdf_table_regions import MAX_HEADER_ROWS, _detect_header_rows

        rows = self._rows([["a"], ["b"], ["c"], ["d"], ["e"]])
        assert len(_detect_header_rows(rows)) <= MAX_HEADER_ROWS


# ---------------------------------------------------------------- 第二份标准

class TestSecondDocument:
    """交叉验证：《儿童青少年肥胖食养指南（2024年版）》p26 食谱表。

    这份和 p8 完全不同的地方：

    | | p8 食堂标准 | 本份 |
    |---|---|---|
    | 表头 | 1~2 行 | **没有表头** |
    | 脚注格式 | `注1:` / `a ` | `注：1.…2.*…` |
    | 标记 | 上标字母 | **`*` 正文字号** |

    三条都是通用性缺口，这组用例钉住修复后的行为。
    """

    CONFIG = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "kb_forge", "region_configs", "cnschildren_obesity_2024_p26.json",
    )
    PDF = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "..", "..", "知识库工作包", "01-原始资料", "官方原件",
        "儿童青少年肥胖食养指南（2024年版）.pdf",
    )

    @pytest.fixture(scope="class")
    def region(self):
        if not os.path.exists(self.PDF):
            pytest.skip("原件不存在")
        cfg = load_region_config(self.CONFIG)
        return extract_region_candidates(self.PDF, cfg)["regions"][0]

    def test_grid_established(self, region):
        assert region["grid"]["established"] is True
        assert region["grid"]["row_count"] == 6
        assert region["column_check"]["matched"] is True

    def test_no_header_row_detected(self, region):
        """表格没有表头：第 0 行 `早餐` 必须是 data。"""
        cells = {(c["row"], c["column"]): c for c in region["cells"]}
        assert cells[(0, 0)]["role"] == "data", \
            f"早餐行被判成 {cells[(0,0)]['role']}，下游会丢这一行"
        assert cells[(0, 1)]["role"] == "data"
        assert not any(c["role"] == "header" for c in region["cells"])

    def test_footnote_row_is_merged(self, region):
        """最后一行是跨列的脚注格（1 列）。"""
        counts = {d["row"]: d["column_count"] for d in region["grid"]["row_column_bounds"]}
        assert counts[5] == 1, f"脚注行应只有 1 列，实际 {counts[5]}"
        assert counts[0] == 2

    def test_subitems_split(self, region):
        """`注：1.…2.*…` 要切成两条，且第一条是 `1`、第二条提升为 `*`。"""
        b = {x["marker"]: x for x in region["footnote_bindings"]}
        assert len(region["footnote_bindings"]) == 2, \
            f"应切成 2 条，实际 {[x['marker'] for x in region['footnote_bindings']]}"
        assert "1" in b and b["1"]["marker_kind"] == "numbered_subitem"
        assert "本食谱可提供能量" in b["1"]["text"]
        assert "*" in b, "子项正文以 * 开头，marker 应提升为 *"

    def test_symbol_marker_detected(self, region):
        """`大枣*5g` 的 `*` 是 12pt 正文字号，靠字符类识别。"""
        marks = region["inline_footnote_markers"]
        assert len(marks) == 2, f"应检出 2 个 *，实际 {len(marks)}"
        assert all(m["marker"] == "*" and m["evidence"] == "symbol" for m in marks)
        assert all(m["cell_ref"] == "r0c1" for m in marks)

    def test_symbol_bound_to_cell(self, region):
        b = {x["marker"]: x for x in region["footnote_bindings"]}
        assert b["*"]["binding_level"] == "cell"
        assert b["*"]["targets"] == ["r0c1"], f"实际 {b['*']['targets']}"
        assert "食药物质" in b["*"]["text"]

    def test_targets_deduped(self, region):
        """同一格里两个 `*` 不能让 targets 出现重复。"""
        b = {x["marker"]: x for x in region["footnote_bindings"]}
        assert len(b["*"]["targets"]) == len(set(b["*"]["targets"]))

    def test_energy_note_is_table_scope(self, region):
        """`1.本食谱可提供能量…` 是整表说明，表内没有 `1` 标记。"""
        b = {x["marker"]: x for x in region["footnote_bindings"]}
        assert b["1"]["binding_level"] == "table"
        assert b["1"]["confidence"] == "low"

    def test_no_orphan_markers(self, region):
        assert region["orphan_inline_markers"] == []


class TestSecondDocumentFragments:
    """影子片段不能丢行 —— 这是表头误判最直接的后果。"""

    @pytest.fixture(scope="class")
    def shadow(self):
        cfg_path = TestSecondDocument.CONFIG
        pdf = TestSecondDocument.PDF
        if not os.path.exists(pdf):
            pytest.skip("原件不存在")
        from kb_forge.shadow_fragments import build_shadow_fragments

        cfg = load_region_config(cfg_path)
        return build_shadow_fragments(extract_region_candidates(pdf, cfg))

    def test_all_five_rows_present(self, shadow):
        rows = [f for f in shadow["fragments"] if f["kind"] == "table_row"]
        labels = [f["label"] for f in rows]
        assert labels == ["早餐", "中餐", "晚餐", "油、盐", "零食"], f"实际 {labels}"

    def test_breakfast_not_lost(self, shadow):
        """修复前早餐行被判成 header，这里会没有。"""
        rows = [f for f in shadow["fragments"] if f["kind"] == "table_row"]
        bf = [f for f in rows if f["label"] == "早餐"]
        assert bf, "早餐行丢了"
        assert "鸡蛋饼" in bf[0]["text"]

    def test_symbol_stripped_and_recorded(self, shadow):
        rows = {f["label"]: f for f in shadow["fragments"] if f["kind"] == "table_row"}
        bf = rows["早餐"]
        assert "大枣5g" in bf["text"], f"* 应从正文里去掉，实际 {bf['text'][:80]}"
        assert bf["stripped"] == {"r0c1": ["*", "*"]}

    def test_summary_without_header_section(self, shadow):
        s = [f for f in shadow["fragments"] if f["kind"] == "table_summary"][0]
        assert "表头：。" not in s["text"], f"没有表头就不该拼这一句：{s['text']}"
        assert "早餐" in s["text"]

    def test_cell_note_attached_to_breakfast(self, shadow):
        rows = {f["label"]: f for f in shadow["fragments"] if f["kind"] == "table_row"}
        markers = {n["marker"] for n in rows["早餐"]["footnote_refs"]}
        assert "*" in markers, "早餐行应带 * 脚注（食药物质说明）"


# ---------------------------------------------------------------- 填空下划线

class TestGridHLineEndpoint:
    """横线只有当**两个端点都落在竖线上**才算行边界。

    实测《家庭减盐行为指南》p8：每个数据格右侧有一条填空下划线
    （x 294.3~356.7，长 62pt）。它长度够、也是横的，但不是表格边框。
    旧逻辑把它当行边界，4 行的表被切成 7 行。
    """

    V = [
        {"x": 63.1, "y_span": [226.2, 379.6]},
        {"x": 288.7, "y_span": [226.2, 361.6]},
        {"x": 524.2, "y_span": [226.2, 379.6]},
    ]

    def test_full_width_is_grid_line(self):
        from kb_forge.pdf_table_regions import _is_grid_hline

        assert _is_grid_hline({"y": 271.34, "x_span": [63.1, 524.2]}, self.V)

    def test_underline_is_not_grid_line(self):
        from kb_forge.pdf_table_regions import _is_grid_hline

        assert not _is_grid_hline({"y": 253.29, "x_span": [294.3, 356.7]}, self.V)

    def test_one_endpoint_on_vertical_is_not_enough(self):
        """只贴住左边竖线、右边悬空 —— 也不是行边界。"""
        from kb_forge.pdf_table_regions import _is_grid_hline

        assert not _is_grid_hline({"y": 271.34, "x_span": [63.1, 400.0]}, self.V)

    def test_vertical_must_cover_the_y(self):
        """端点 x 对上了，但那根竖线不覆盖这条横线的 y —— 不算。"""
        from kb_forge.pdf_table_regions import _is_grid_hline

        v = [{"x": 63.1, "y_span": [400.0, 500.0]},
             {"x": 524.2, "y_span": [400.0, 500.0]}]
        assert not _is_grid_hline({"y": 271.34, "x_span": [63.1, 524.2]}, v)


class TestBlankFormDocument:
    """交叉验证：《家庭减盐行为指南（TCNSS 022-2023）》p8，一页两张表。

    和 p8/p26 都不同的三点：

    1. **一页两张表**（表A.1 / 表A.2）→ 配置里两个 region
    2. **填空下划线**：格内短横线不能当行边界
    3. **空白填报表**：全表没有数值（数值是手填的）→ 不能判成"全是表头"
    """

    CONFIG = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "kb_forge", "region_configs", "tcnss022_2023_p8.json",
    )
    PDF = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "..", "..", "知识库工作包", "01-原始资料", "官方原件",
        "家庭减盐行为指南（TCNSS+022-2023）.pdf",
    )

    @pytest.fixture(scope="class")
    def regions(self):
        if not os.path.exists(self.PDF):
            pytest.skip("原件不存在")
        cfg = load_region_config(self.CONFIG)
        return {r["id"]: r for r in extract_region_candidates(self.PDF, cfg)["regions"]}

    def test_two_regions_on_one_page(self, regions):
        assert set(regions) == {"tableA1", "tableA2"}

    def test_row_counts(self, regions):
        """下划线被误判时会变成 7 行和 11 行。"""
        assert regions["tableA1"]["grid"]["row_count"] == 4
        assert regions["tableA2"]["grid"]["row_count"] == 6

    def test_underlines_recorded_not_dropped(self, regions):
        """被忽略的短横线要留档，不能静默丢。"""
        a1 = regions["tableA1"]["grid"]
        assert [round(x["y"], 1) for x in a1["partial_horizontal_rules"]] == [253.3, 298.4, 343.5]
        assert "partial_horizontal_rules_ignored" in regions["tableA1"]["quality_flags"]

    def test_no_spurious_rows(self, regions):
        """不能出现整行全空的假行（下划线造成的）。"""
        for rid in ("tableA1", "tableA2"):
            reg = regions[rid]
            by_row = {}
            for c in reg["cells"]:
                by_row.setdefault(c["row"], []).append(c)
            for r, cells in by_row.items():
                texts = [c["presented_text"].strip() for c in cells]
                if any(c["role"] == "footnote" for c in cells):
                    continue
                assert any(texts), f"{rid} r{r} 整行全空，多半是下划线被当成行边界"

    def test_blank_form_has_no_header(self, regions):
        """空白填报表：没有证据能定表头 → 全部 data，一行都不能丢。"""
        for rid in ("tableA1", "tableA2"):
            assert not any(c["role"] == "header" for c in regions[rid]["cells"]), \
                f"{rid} 不该有 header 行"

    def test_footnote_is_merged_last_row(self, regions):
        for rid, expected in (("tableA1", 3), ("tableA2", 5)):
            fn = [c for c in regions[rid]["cells"] if c["role"] == "footnote"]
            assert len(fn) == 1
            assert fn[0]["row"] == expected
            assert "家庭人均每日烹调用盐摄入量" in fn[0]["presented_text"]

    def test_regions_do_not_bleed(self, regions):
        """两张表的格子不能互相串。"""
        a1_rows = max(c["row"] for c in regions["tableA1"]["cells"])
        assert a1_rows == 3
        assert min(c["row"] for c in regions["tableA2"]["cells"]) == 0

    def test_watermark_stripped_in_text(self, regions):
        """`人次S` 里的水印 S 不能进派生文本。"""
        from kb_forge.pdf_table_regions import cell_text_without_markers

        for c in regions["tableA2"]["cells"]:
            t, _ = cell_text_without_markers(c)
            assert "S" not in t, f"水印没剔掉：{t!r}"


class TestBlankFormFragments:
    """两张表都要出片段，且行不能少。"""

    @pytest.fixture(scope="class")
    def shadow(self):
        if not os.path.exists(TestBlankFormDocument.PDF):
            pytest.skip("原件不存在")
        from kb_forge.shadow_fragments import build_shadow_fragments

        cfg = load_region_config(TestBlankFormDocument.CONFIG)
        return build_shadow_fragments(
            extract_region_candidates(TestBlankFormDocument.PDF, cfg))

    def test_counts(self, shadow):
        assert shadow["by_kind"] == {"table_row": 8, "table_summary": 2}
        assert shadow["fragment_count"] == 10

    def test_a1_rows(self, shadow):
        rows = [f["label"] for f in shadow["fragments"]
                if f["kind"] == "table_row" and f["region_id"] == "tableA1"]
        assert rows == ["家庭日常一周烹调用盐使用量",
                        "家庭日常一周就餐总人次数",
                        "家庭人均每日烹调用盐摄入量"]

    def test_a2_rows(self, shadow):
        rows = [f["label"] for f in shadow["fragments"]
                if f["kind"] == "table_row" and f["region_id"] == "tableA2"]
        assert len(rows) == 5
        assert "家庭日常一周早餐就餐总人次数" in rows
        assert "家庭日常一周晚餐就餐总人次数" in rows

    def test_row_text_readable(self, shadow):
        by = {f["label"]: f["text"] for f in shadow["fragments"]
              if f["kind"] == "table_row"}
        assert by["家庭日常一周烹调用盐使用量"] == "家庭日常一周烹调用盐使用量：克"
        assert by["家庭人均每日烹调用盐摄入量"] == "家庭人均每日烹调用盐摄入量：克/(人·天)"

    def test_all_pending(self, shadow):
        assert shadow["ingested"] is False
        assert all(f["review_status"] == "pending" for f in shadow["fragments"])
