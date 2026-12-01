# -*- coding: utf-8 -*-
"""知识库扩充流水线测试（覆盖分析 / 入库守卫 / 入库流程）。

守卫的第一性目标是**挡住编造的数字**：健康知识里一个错误的剂量会被 AI
当权威事实转述给用户。所以核心断言是"来源里没有的数字必须被拒"。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from kb_forge.coverage import TOPIC_KEYWORDS, analyze  # noqa: E402
from kb_forge.guard import (  # noqa: E402
    check_numbers,
    check_shape,
    check_source,
    extract_facts,
    validate,
)
from kb_forge.ingest import (  # noqa: E402
    _meta,
    ingest,
    missing_policy_fields,
    validate_entries,
)


# ============================================================
# 1. 数字溯源（守卫的核心）
# ============================================================

class TestNumberProvenance:
    def test_sourced_number_passes(self):
        doc = "每日食盐不超过 5g，钠不超过 2000mg。"
        src = "中国居民膳食指南2022建议成人每日食盐不超过5g（钠不超过2000mg）。"
        assert check_numbers(doc, src) == []

    def test_invented_number_rejected(self):
        doc = "每日食盐不超过 3g。"
        src = "中国居民膳食指南2022建议成人每日食盐不超过5g。"
        problems = check_numbers(doc, src)
        assert problems and "3g" in problems[0]

    def test_decimal_normalization(self):
        """1.0g 与 1g 视为同一事实，不能因写法差异误拒。"""
        assert check_numbers("蛋白 1.0g/kg", "建议 1g/kg") == []

    def test_multiple_invented_numbers_all_reported(self):
        doc = "补钙 1200mg，补铁 30mg。"
        src = "成人钙推荐摄入量800mg/天。"
        problems = check_numbers(doc, src)
        assert len(problems) == 2

    def test_extract_facts_ignores_bare_numbers(self):
        """序号/年份等无单位数字不应被当成事实（否则误拒率极高）。"""
        facts = extract_facts("①第一步 ②第二步，2026年")
        assert facts == set()


# ============================================================
# 2. 来源与形态
# ============================================================

class TestSourceAndShape:
    def test_authoritative_source_passes(self):
        assert check_source("中国居民膳食指南2022; WHO") == []

    def test_unknown_source_rejected(self):
        problems = check_source("某研究显示")
        assert problems and "白名单" in problems[0]

    def test_empty_source_rejected(self):
        assert check_source("") == ["缺少来源标注"]

    def test_shape_bounds(self):
        assert check_shape("短", "x", "y"), "过短应被拒"
        assert check_shape("长" * 900, "x", "y"), "过长应被拒"
        assert check_shape("正" * 200, "x", "y") == []
        assert check_shape("正" * 200, "x", ""), "缺 category 应被拒"


# ============================================================
# 3. 整条校验
# ============================================================

def _entry(**over):
    long_doc = (
        "每日食盐不超过 5g，注意酱油腌菜等隐形盐。\n"
        "烹调时用醋、柠檬、葱姜蒜、香辛料提味，可以在少放盐的情况下不寡淡。\n"
        "外食要求少盐少油，汤尽量少喝，蘸料分开用蘸不用浇。\n"
        "买包装食品先看营养成分表，钠的 NRV% 偏高的尽量少买。\n"
        "控盐要循序渐进，两周左右味觉会适应，不必一步到位吃到难以下咽。"
    )
    e = {
        "id": "kb_test_1",
        "collection": "kb_guide",
        "category": "health_standard",
        "doc": long_doc,
        "source": "中国居民膳食指南2022",
        "source_text": "中国居民膳食指南2022建议成人每日食盐不超过5g。",
        # 写入必填策略字段：不写就会被 ingest 拒绝（见 TestPolicyFieldGuard）
        "public_citation_eligible": False,
        "provenance_type": "secondary_transcription",
    }
    e.update(over)
    return e


class TestValidate:
    def test_valid_entry_passes(self):
        assert validate(_entry()) == []

    def test_invented_dose_rejected(self):
        problems = validate(_entry(doc=_entry()["doc"].replace("5g", "2g")))
        assert any("2g" in p for p in problems)

    def test_batch_split(self):
        ok, rejected = validate_entries([
            _entry(id="a"), _entry(id="b", source="某公众号"),
        ])
        assert [e["id"] for e in ok] == ["a"]
        assert rejected[0][0] == "b"


# ============================================================
# 4. 暂存元数据（promote 依赖它放回正确集合）
# ============================================================

class TestStagedMeta:
    def test_staged_meta_remembers_collection(self):
        m = _meta(_entry(), staged=True)
        assert m["collection"] == "kb_guide"
        assert m["status"] == "draft"

    def test_direct_meta_has_no_draft_flag(self):
        m = _meta(_entry(), staged=False)
        assert "status" not in m and "collection" not in m


# ============================================================
# 4.5 写入必填策略字段（禁止“缺字段默认放行”）
# ============================================================

class TestPolicyFieldGuard:
    def test_helper_reports_each_missing_field(self):
        assert missing_policy_fields({}) == ["public_citation_eligible", "provenance_type"]
        assert missing_policy_fields({"public_citation_eligible": False}) == ["provenance_type"]
        assert missing_policy_fields({"provenance_type": "unknown"}) == [
            "public_citation_eligible"]
        # False 是显式声明，不算缺失
        assert missing_policy_fields(
            {"public_citation_eligible": False, "provenance_type": "unknown"}) == []

    def test_meta_carries_policy_fields(self):
        m = _meta(_entry(), staged=False)
        assert m["public_citation_eligible"] is False
        assert m["provenance_type"] == "secondary_transcription"

    def test_meta_refuses_missing_policy_fields(self):
        entry = _entry()
        entry.pop("provenance_type")
        with pytest.raises(ValueError, match="missing_policy_fields:provenance_type"):
            _meta(entry, staged=False)

    def test_ingest_rejects_entry_without_policy_fields(self):
        """dry_run 也必须先过守卫：否则"试跑通过"会误导调用方。"""
        entry = _entry()
        entry.pop("public_citation_eligible")
        entry.pop("provenance_type")
        out = ingest([entry], dry_run=True)
        assert out["written"] == 0
        assert out["rejected"] == 1
        assert out["by_collection"] == {}
        assert out["rejected_detail"][0][0] == entry["id"]
        assert "missing_policy_fields:" in out["rejected_detail"][0][1]
        assert "public_citation_eligible" in out["rejected_detail"][0][1]
        assert "provenance_type" in out["rejected_detail"][0][1]

    def test_ingest_accepts_entry_with_policy_fields(self):
        out = ingest([_entry()], dry_run=True)
        assert out["rejected"] == 0
        assert out["validated"] == 1
        assert out["by_collection"] == {"kb_guide": 1}


# ============================================================
# 5. 覆盖分析
# ============================================================

class TestCoverage:
    def test_analyze_sorted_with_blanks_first(self):
        docs = ["每日食盐不超过5g，注意血压", "控制体重与热量缺口"]
        out = analyze(docs, [])
        topics = out["topics"]
        counts = [n for _, n in topics]
        assert counts == sorted(counts), "必须升序（缺口在前）"
        assert topics[0][1] == 0, "第一项应是空白主题"

    def test_comorbidity_keywords_cover_real_phrasing(self):
        """'合并/共存'是真实说法，词表必须覆盖（否则误报空白）。"""
        kws = TOPIC_KEYWORDS["慢病共病"]
        text = "糖尿病合并高血压的膳食要点"
        assert any(k in text for k in kws)
