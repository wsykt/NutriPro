# -*- coding: utf-8 -*-
"""kb_dedup 四层去重服务边界专测（docs/06 §2 B8 尾巴之一）。

只钉"错了代价大"的边界与降级，不重复测主流程：
1. _is_same_topic：func_type / 人群 / BMI 硬过滤（任一不同即不合）；
2. check_and_ingest：空结果 / None retriever / 候选为空 —— 该新建的绝不能吞；
3. _find_candidates 分级：0.95 / 0.75 / 0.50 三阈值对应 REJECT / CLOUD_MERGE /
   MARK_VARIANT / INGEST_NEW。

不依赖 torch：retriever 由 FakeRetriever 注入，search 结果可控。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from services.kb_dedup_service import (  # noqa: E402
    KBDedupService,
    MergeStrategy,
)


class FakeRetriever:
    """记录入库调用 + 返回可控 search 结果。"""
    def __init__(self, hits=None):
        self._hits = hits if hits is not None else []
        self.added = []
        self.backups = []

    def search(self, query, top_k=5, target_crowd=None, **kw):
        return list(self._hits)

    def add(self, documents=None, metadatas=None, ids=None):
        self.added.append({"documents": documents, "metadatas": metadatas,
                           "ids": ids})

    def add_with_backup(self, display, full, meta, doc_id):
        self.backups.append({"display": display, "full": full,
                             "meta": meta, "id": doc_id})


def _service(hits=None):
    return KBDedupService(FakeRetriever(hits=hits))


def _hit(sim):
    # 空 meta：硬过滤所有字段缺失 → 视为同主题（不拦）
    return {"id": "h1", "content": "x" * 30, "metadata": {},
            "similarity": sim}


# ============================================================
# 1. _is_same_topic 硬过滤边界
# ============================================================

class TestIsSameTopic:
    def test_empty_meta_passes(self):
        s = _service()
        assert s._is_same_topic({}, "qa", "通用", "normal") is True

    def test_non_dict_meta_fails(self):
        s = _service()
        assert s._is_same_topic(None, "qa", "通用", "normal") is False
        assert s._is_same_topic("x", "qa", "通用", "normal") is False

    def test_func_type_mismatch(self):
        s = _service()
        meta = {"func_type": "diet_plan"}
        assert s._is_same_topic(meta, "qa", "通用", "normal") is False

    def test_crowd_mismatch(self):
        s = _service()
        meta = {"target_crowd": "孕妇"}
        assert s._is_same_topic(meta, "qa", "通用", "normal") is False

    def test_bmi_mismatch(self):
        s = _service()
        meta = {"bmi_id": "high"}
        assert s._is_same_topic(meta, "qa", "通用", "normal") is False

    def test_all_match(self):
        s = _service()
        meta = {"func_type": "qa", "target_crowd": "通用",
                "bmi_id": "normal"}
        assert s._is_same_topic(meta, "qa", "通用", "normal") is True


# ============================================================
# 2. check_and_ingest 空结果 / 无 retriever 守卫
# ============================================================

class TestCheckGuards:
    def test_no_retriever_skipped(self):
        s = KBDedupService(None)
        out = s.check_and_ingest(
            "qa", "一段足够长的回答内容用来测试", "route",
            lambda *a, **k: None, lambda *a, **k: None)
        assert out["action"] == "skipped"

    def test_none_result_skipped(self):
        s = _service()
        out = s.check_and_ingest(
            "qa", None, "route",
            lambda *a, **k: None, lambda *a, **k: None)
        assert out["action"] == "skipped"

    def test_short_string_skipped(self):
        s = _service()
        out = s.check_and_ingest(
            "qa", "太短", "route",
            lambda *a, **k: None, lambda *a, **k: None)
        assert out["action"] == "skipped"

    def test_empty_dict_skipped(self):
        s = _service()
        out = s.check_and_ingest(
            "qa", {}, "route",
            lambda *a, **k: None, lambda *a, **k: None)
        assert out["action"] == "skipped"


# ============================================================
# 3. 候选为空必须新建（不能吞掉入库）
# ============================================================

class TestEmptyCandidatesMustCreate:
    def test_no_hits_creates_new(self):
        fr = FakeRetriever(hits=[])
        s = KBDedupService(fr)

        def build(fn, result, **kw):
            return ("新文档内容" * 10, {"func_type": "qa"}, "cid_new")

        out = s.check_and_ingest(
            "qa", "这是一段足够长的有效回答内容用于测试去重",
            "C_cloud_qa", build, lambda *a, **k: "",
            question="早餐吃什么比较好")
        assert out["action"] == "new"
        assert out["id"] == "cid_new"
        assert len(fr.added) + len(fr.backups) == 1


# ============================================================
# 4. 分级阈值（_find_candidates）
# ============================================================

class TestMergeGrading:
    @pytest.mark.parametrize("sim,expected", [
        (0.96, MergeStrategy.REJECT),
        (0.95, MergeStrategy.REJECT),
        (0.80, MergeStrategy.CLOUD_MERGE),
        (0.75, MergeStrategy.CLOUD_MERGE),
        (0.60, MergeStrategy.MARK_VARIANT),
        (0.50, MergeStrategy.MARK_VARIANT),
        (0.49, MergeStrategy.INGEST_NEW),
        (0.10, MergeStrategy.INGEST_NEW),
    ])
    def test_threshold_grading(self, sim, expected):
        s = _service(hits=[_hit(sim)])
        d = s._find_candidates("qa", question="早餐吃什么比较好")
        assert d.strategy == expected

    def test_search_failure_treated_as_new(self):
        class BoomRetriever(FakeRetriever):
            def search(self, *a, **k):
                raise RuntimeError("vector down")
        s = KBDedupService(BoomRetriever())
        d = s._find_candidates("qa", question="早餐吃什么比较好")
        assert d.strategy == MergeStrategy.INGEST_NEW

    def test_reject_does_not_ingest(self):
        """完全重复：check_and_ingest 不得再 add。"""
        fr = FakeRetriever(hits=[_hit(0.99)])
        s = KBDedupService(fr)
        out = s.check_and_ingest(
            "qa", "这是一段足够长的有效回答内容用于测试去重",
            "C_cloud_qa",
            lambda *a, **k: ("d", {}, "c"),
            lambda *a, **k: "",
            question="早餐吃什么比较好")
        assert out["action"] == "rejected"
        assert not fr.added and not fr.backups
