# -*- coding: utf-8 -*-
"""旧知识库迁移测试（去重 / 轻校验 / Jaccard）。

迁移是"把 1600 条存量资产搬进来"的动作，最大的风险不是格式，
而是**把重复与错误一起搬进来**——所以核心断言是去重与拒绝。
"""

import os
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from kb_forge.migrate import (  # noqa: E402
    dedupe,
    jaccard,
    text_signature,
    validate_legacy,
)


def _e(id_, doc, col="kb_crowd", source="中国居民膳食指南2022", crowd="普通人"):
    return {"id": id_, "doc": doc, "collection": col,
            "source": source, "crowd": crowd}


class TestSignature:
    def test_punctuation_and_digits_ignored(self):
        a = text_signature("糖尿病患者的膳食建议：少油少盐。")
        b = text_signature("糖尿病患者 的膳食建议 少油少盐")
        assert jaccard(a, b) > 0.99

    def test_unrelated_texts_low_overlap(self):
        a = text_signature("高血压患者应限制食盐摄入")
        b = text_signature("健身人群需要充足蛋白质")
        assert jaccard(a, b) < 0.3


class TestValidateLegacy:
    def test_short_doc_rejected_per_collection(self):
        # kb_food 下限 30，kb_crowd 下限 60
        food_card = "牛奶（奶类）：热量61kcal，蛋白质3.0g，脂肪3.2g，碳水4.8g，钙104mg"
        assert len(food_card) >= 30
        assert validate_legacy(_e("a", food_card, col="kb_food")) == []
        assert validate_legacy(_e("b", food_card, col="kb_crowd")), "人群库下限更高"

    def test_missing_source_rejected(self):
        problems = validate_legacy(_e("c", "糖尿病" * 20, source=""))
        assert any("来源" in p for p in problems)

    def test_normal_entry_passes(self):
        doc = "高血压膳食原则：严格限盐，每日食盐不超过5g，警惕酱油腌菜等隐形盐。" * 2
        assert validate_legacy(_e("d", doc, col="kb_crowd")) == []


class TestDedupe:
    def test_exact_duplicate_dropped(self):
        docs = [_e("1", "同样的内容" * 20), _e("2", "同样的内容" * 20)]
        kept, stats = dedupe(docs)
        assert len(kept) == 1 and stats["exact_dup"] == 1

    def test_near_duplicate_dropped(self):
        """近似重复（改几个字）应被拦；**追加一句新内容算不同条目**（保守策略）。"""
        base = ("高血压患者每日食盐不超过5g，注意酱油、腌菜、加工肉中的隐形盐；"
                "同时增加蔬菜水果与低脂奶摄入，限制饮酒，保持规律运动与体重稳定。")
        near = base.replace("隐形盐", "隐藏盐")      # 改 2 字 → 签名几乎相同
        kept, stats = dedupe([_e("1", base), _e("2", near)])
        assert len(kept) == 1 and stats["near_dup_in_batch"] == 1

    def test_appended_sentence_is_a_new_entry(self):
        """追加一句 = 新增信息，不应被判为重复（0.92 阈值刻意保守）。"""
        base = "高血压患者每日食盐不超过5g，注意酱油、腌菜、加工肉中的隐形盐。"
        extended = base + "另外建议每周至少两次鱼，补充优质蛋白与不饱和脂肪酸。"
        kept, _ = dedupe([_e("1", base), _e("2", extended)])
        assert len(kept) == 2

    def test_different_topics_kept(self):
        a = "高血压患者每日食盐不超过5g，注意隐形盐。"
        b = "健身人群训练后30分钟内补充20-40g优质蛋白，促进肌肉恢复。"
        kept, stats = dedupe([_e("1", a), _e("2", b)])
        assert len(kept) == 2 and stats["near_dup_in_batch"] == 0

    def test_existing_library_duplicate_dropped(self):
        doc = "糖尿病患者的膳食建议：选择低GI食物，控制碳水总量，粗细搭配。"
        kept, stats = dedupe([_e("1", doc)],
                             existing_sigs=[text_signature(doc + "。")])
        assert kept == [] and stats["near_dup_existing"] == 1
