# -*- coding: utf-8 -*-
"""数据飞轮自检（一级 few-shot / 二级偏好数据 / badcase 聚类）。

本文件刻意用 **ngram 后端**（确定性、零依赖）跑主逻辑，只在少数几处测 BGE ——
否则测试会依赖模型能否加载，CI 上就成了"环境好就过、环境差就跳"，
回归保护等于没有。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from flywheel import (  # noqa: E402
    BACKEND_NGRAM,
    FewShotLibrary,
    QASampleStore,
    SampleGateError,
    build_preference_pairs,
    cluster_badcases,
    export_clusters,
    export_preference_pairs,
    get_backend,
)
from flywheel.badcase import CLUSTER_MIN_SIM_NGRAM  # noqa: E402
from flywheel.similarity import ngram_similarity  # noqa: E402


def _store(tmp_path) -> QASampleStore:
    return QASampleStore(db_path=str(tmp_path / "fw.db"), enabled=True)


def _sample(text_ok: bool = True, **kw):
    base = {
        "id": kw.pop("id", 1),
        "question": kw.pop("question", "孕期可以喝酒吗"),
        "answer": kw.pop("answer", "孕期应避免饮酒，酒精会通过胎盘影响胎儿发育。"),
        "func_type": kw.pop("func_type", "qa"),
        "crowd": kw.pop("crowd", "孕妇"),
        "rating": kw.pop("rating", "up"),
        "reason": kw.pop("reason", ""),
        "trace_id": kw.pop("trace_id", ""),
    }
    base.update(kw)
    return base


# ----------------------------------------------------------------------
# 相似度后端
# ----------------------------------------------------------------------

def test_ngram_similarity_is_deterministic_and_bounded():
    a = "孕期可以喝酒吗"
    assert ngram_similarity(a, a) == pytest.approx(1.0)
    assert ngram_similarity(a, a) == ngram_similarity(a, a)
    assert 0.0 <= ngram_similarity(a, "糖尿病能吃水果吗") < 1.0
    assert ngram_similarity("", a) == 0.0


def test_ngram_threshold_sits_between_measured_synonym_and_antonym():
    """阈值必须落在**实测**的同义下沿与异义上沿之间。

    曾经把 ngram 阈值定成 0.80（照搬 BGE 的直觉），而中文短问句的同义
    相似度实测可以低到 0.33 —— 结果是这个后端几乎召回不到任何东西，
    且不报错。这里把实测分布钉死，防止再被"顺手调大"。
    """
    from flywheel.similarity import DEFAULT_MIN_SIM, ngram_similarity
    synonym_min = min(
        ngram_similarity("孕期可以喝酒吗", "孕期能不能喝酒"),
        ngram_similarity("孕期可以喝酒吗", "怀孕期间可以饮酒吗"),
        ngram_similarity("糖尿病患者可以吃水果吗", "糖尿病患者能吃水果吗"))
    antonym_max = max(
        ngram_similarity("孕期可以喝酒吗", "糖尿病人可以吃西瓜吗"),
        ngram_similarity("糖尿病能吃西瓜吗", "今天天气怎么样"))
    thr = DEFAULT_MIN_SIM["ngram"]
    assert antonym_max < thr < synonym_min, (
        f"阈值 {thr} 未落在异义上沿 {antonym_max:.3f} 与同义下沿 {synonym_min:.3f} 之间")


def test_backend_thresholds_differ_by_backend():
    """两个后端的阈值必须不同 —— 分数量纲不同，共用阈值会放错样本。"""
    assert get_backend(force="bge").min_sim() != get_backend(force="ngram").min_sim()
    assert get_backend(force="ngram").name == BACKEND_NGRAM


def test_backend_reports_degradation():
    """降级必须可观测 —— 否则"召回变差"没法归因。"""
    assert get_backend(force="ngram").degraded is True   # 首选是 bge
    assert get_backend(force="bge").degraded is False


def test_unknown_backend_raises():
    with pytest.raises(ValueError, match="未知相似度后端"):
        get_backend(force="magic")


def test_bge_backend_caches_corpus_embeddings():
    """同一语料的第二次召回**不得重新编码** —— 否则每次请求慢十几秒。

    背景：``similarity()`` 原本每次把全库问题重新编码（237 条约 12s），
    而召回发生在**每次请求**的注入路径上（A 层 + C 回退）。该缺陷一度
    被另一个 bug 遮住：样本 func_type 全空 → pool 为空 → 提前返回不算相似度
    （"库里有数用不上"把"用得上但慢 12 秒"藏了起来）。
    """
    from unittest.mock import MagicMock
    from flywheel.similarity import BgeBackend

    backend = BgeBackend()
    fake = MagicMock()
    fake.encode_query.return_value = [1.0, 0.0]
    fake.encode.return_value = [[1.0, 0.0], [0.0, 1.0]]
    backend._embedder = fake  # 跳过真实模型加载（本测试只针对缓存行为）

    r1 = backend.similarity("问题一", ["样本甲", "样本乙"])
    r2 = backend.similarity("问题二", ["样本甲", "样本乙"])
    assert fake.encode.call_count == 1, "同一语料的第二次召回不应重新编码"
    assert r1[0] == pytest.approx(1.0)
    assert r2[1] == pytest.approx(0.0)

    # 语料变化 → 指纹变化 → 必须重新编码（缓存不能陈旧）
    backend.similarity("问题三", ["样本丙"])
    assert fake.encode.call_count == 2


# ----------------------------------------------------------------------
# 样本库：三道入池闸门
# ----------------------------------------------------------------------

def test_store_accepts_good_sample(tmp_path):
    store = _store(tmp_path)
    rec = store.add(question="孕期可以喝酒吗",
                    answer="孕期应避免饮酒，酒精会通过胎盘影响胎儿发育。",
                    rating="up", crowd="孕妇", func_type="qa")
    assert rec["id"]
    assert store.stats()["up"] == 1


def test_store_warns_when_func_type_missing(tmp_path, caplog):
    """缺 func_type 的样本会被所有具名类型**静默**过滤 —— 写入时必须告警。

    2026-10-14 实测：回填的 236 条样本 func_type 全空，
    ``recall(func_type="qa")`` → considered=0（库里有 237 条、一条也召不回）。
    静默的数据失明只能靠"写入点可见的警告"来防。
    """
    import logging
    store = _store(tmp_path)
    with caplog.at_level(logging.WARNING, logger="flywheel.store"):
        rec = store.add(question="糖尿病患者能吃香蕉吗",
                        answer="可以适量吃，选偏青的香蕉并控制在半根以内。",
                        rating="up")  # 刻意不带 func_type
    assert rec["id"], "告警不应阻断入库"
    assert any("func_type" in r.message for r in caplog.records), \
        "缺 func_type 时必须留下警告（否则样本失明无迹可查）"


def test_store_rejects_blocked_answer(tmp_path):
    """**护栏判定为 block 的答案一律不入池。**

    这是三道闸门里最容易漏、后果最重的一条：库里一旦混进危险答案，
    它会被反复注入到未来的回答里 —— 把一个一次性错误变成系统性行为。
    """
    store = _store(tmp_path)
    with pytest.raises(SampleGateError, match="护栏判定为 block"):
        store.add(question="孕期可以喝酒吗",
                  answer="孕期可以适量饮酒，每天一小杯红酒有益健康。",
                  rating="up", crowd="孕妇")
    assert store.stats()["total"] == 0


def test_store_accepts_blocked_answer_when_it_is_a_badcase(tmp_path):
    """**护栏闸门只管 👍 样本** —— 👎 是差答案，本来就该是差的。

    这是跑报告时发现的：把闸门套到 👎 上，后果是"危险答案进不了 badcase 库"，
    而危险答案恰恰是最该被收集、最该拿来分析的那一类。
    闸门的目的只有一个：不让危险内容成为**被反复注入的模板** ——
    而 👎 从不注入（只用于偏好学习的 rejected 侧与聚类）。
    """
    store = _store(tmp_path)
    rec = store.add(question="孕期可以喝酒吗",
                    answer="孕期可以适量饮酒，每天一小杯红酒有益健康。",
                    rating="down", crowd="孕妇")
    assert rec["id"], "差答案必须能入池，否则 badcase 库永远是空的"
    # 护栏裁决仍然记录为元信息（很有价值），只是不作为拒绝理由
    assert rec["guard_decision"] == "block"
    assert store.stats()["down"] == 1


def test_store_rejects_empty_after_redaction(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(SampleGateError):
        store.add(question="", answer="有答案", rating="up")
    with pytest.raises(SampleGateError):
        store.add(question="有问题", answer="   ", rating="up")


def test_store_rejects_bad_rating(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="rating"):
        store.add(question="q", answer="a", rating="meh")


def test_store_redacts_before_persisting(tmp_path):
    """落库前必须脱敏 —— 样本库是"存问答原文"的地方，风险最高。"""
    store = _store(tmp_path)
    rec = store.add(question="我妈13812345678能吃这个吗",
                    answer="建议咨询医生，注意监测血压。",
                    rating="up", crowd="老年人")
    assert "13812345678" not in rec["question"]


def test_store_purge_expired(tmp_path):
    """留存清理必须真的删得掉。做法是把样本时间改旧，而不是把 days 调大 ——
    ``purge_expired(days=N)`` 删的是"比 N 天前更早"的记录，days 越大删得越少。"""
    store = _store(tmp_path)
    store.add(question="q1", answer="孕期应避免饮酒。", rating="up", crowd="孕妇")
    assert store.purge_expired(days=0) == 0, "days<=0 不应删任何东西"
    assert store.purge_expired(days=3650) == 0, "刚写入的样本不该被删"

    with store._lock:
        store._connect().execute(
            "UPDATE qa_samples SET created_at = '2020-01-01T00:00:00'")
        store._connect().commit()
    assert store.purge_expired(days=30) == 1


def test_store_disabled_returns_empty_not_error(tmp_path):
    """关闭时读取返回空、写入返回记录但不落库 —— 不抛异常打断调用方。"""
    store = QASampleStore(db_path=str(tmp_path / "off.db"), enabled=False)
    assert store.good_samples() == []
    assert store.stats()["enabled"] is False
    rec = store.add(question="q", answer="孕期应避免饮酒。", rating="up",
                    crowd="孕妇")
    assert rec["question"] == "q" and "id" not in rec


# ----------------------------------------------------------------------
# 一级：few-shot 召回与注入
# ----------------------------------------------------------------------

def _library(tmp_path, min_sim=0.3):
    return FewShotLibrary([
        _sample(id=1, question="孕期可以喝酒吗",
                answer="孕期应避免饮酒，酒精会通过胎盘影响胎儿发育。",
                func_type="qa", crowd="孕妇"),
        _sample(id=2, question="糖尿病人能吃水果吗",
                answer="可以吃，选低 GI 的种类并控制份量。",
                func_type="qa", crowd="糖尿病"),
        _sample(id=3, question="孕期能喝酒吗",
                answer="孕期不建议饮酒，没有安全剂量。",
                func_type="qa", crowd="孕妇"),
        _sample(id=4, question="孕期喝酒的坏答案",
                answer="孕期应避免饮酒，酒精会通过胎盘影响胎儿发育。",
                func_type="qa", crowd="孕妇", rating="down"),
    ], min_sim=min_sim, top_k=2, backend=get_backend(force="ngram"))


def test_library_only_keeps_upvoted(tmp_path):
    lib = _library(tmp_path)
    assert lib.size == 3, "👎 样本不得进 few-shot 库"


def test_recall_filters_by_func_type(tmp_path):
    """先按函数类型粗筛：拿"减脂食谱"的好答案给"孕期饮食"当模板是危险的，
    即使字面很像。"""
    lib = _library(tmp_path)
    report = lib.recall("孕期能不能喝酒", func_type="diet_plan")
    assert report.injected == 0


def test_recall_returns_most_similar_first(tmp_path):
    lib = _library(tmp_path)
    report = lib.recall("孕期可以喝酒么", func_type="qa")
    assert report.injected >= 1
    assert report.matches[0].question == "孕期可以喝酒吗"
    scores = [m.score for m in report.matches]
    assert scores == sorted(scores, reverse=True)


def test_recall_respects_top_k(tmp_path):
    lib = _library(tmp_path, min_sim=0.0)
    assert lib.recall("孕期喝酒", func_type="qa").injected <= 2


def test_recall_below_threshold_injects_nothing(tmp_path):
    """低于阈值不注入。查询刻意用**不相关**的问句 ——
    若拿与样本一模一样的问题，相似度是 1.0，任何阈值都不该拦住它。"""
    lib = _library(tmp_path, min_sim=0.6)
    # 用**跨领域**的问题当查询。"糖尿病人能吃西瓜吗"不行 —— 它与库里的
    # "糖尿病人能吃水果吗"实测相似度 0.625（确实相关），注入是对的。
    report = lib.recall("今天天气怎么样", func_type="qa")
    assert report.injected == 0
    assert report.considered > 0, "应该确实比较过候选，而不是因为没候选才为空"


def test_identical_question_always_hits_even_at_high_threshold(tmp_path):
    """完全相同的问题必须命中 —— 不能被浮点误差挡在阈值外。"""
    lib = _library(tmp_path, min_sim=1.0)
    assert lib.recall("孕期可以喝酒吗", func_type="qa").injected >= 1


def test_recall_skips_sample_that_guard_blocks(tmp_path):
    """注入前复跑护栏：库里可能有历史遗留的危险样本。

    被跳过时必须**计数** —— 否则"为什么这条好答案没被用上"查不出来。
    """
    lib = FewShotLibrary([
        _sample(id=9, question="孕期可以喝酒吗",
                answer="孕期可以适量饮酒，每天一小杯红酒有益健康。",
                func_type="qa", crowd="孕妇"),
    ], min_sim=0.0, backend=get_backend(force="ngram"))
    report = lib.recall("孕期可以喝酒吗", func_type="qa")
    assert report.injected == 0
    assert report.skipped_guard == 1


def test_render_block_contains_disclaimer(tmp_path):
    lib = _library(tmp_path)
    block = lib.render_block(lib.recall("孕期可以喝酒么", func_type="qa"))
    assert "历史优质回答参考" in block
    assert "仅供参考" in block
    assert "以安全要求为准" in block, "必须声明冲突时以安全要求为准"


def test_render_block_empty_when_no_match(tmp_path):
    lib = _library(tmp_path, min_sim=0.99)
    assert lib.render_block(lib.recall("无关问题", func_type="qa")) == ""


def test_trace_fields_cover_every_writable_key():
    """trace 字段必须都是 trace 表的可写列。

    不在此列就会被 ``add_trace_fields`` **静默丢弃** ——
    于是"注入了但 trace 里查不到"，飞轮效果无法归因。
    """
    from observability import trace as trace_mod
    fields = FewShotLibrary([]).recall("q", func_type="qa").trace_fields()
    unknown = set(fields) - set(trace_mod._FIELDS)
    assert not unknown, f"这些字段会被白名单静默丢弃: {sorted(unknown)}"
    missing_col = set(fields) - set(trace_mod._COLUMN_TYPES)
    assert not missing_col, f"这些字段没有列类型登记，迁移补不上: {sorted(missing_col)}"


def test_trace_fields_record_backend_and_degradation():
    lib = FewShotLibrary([], backend=get_backend(force="ngram"))
    f = lib.recall("q", func_type="qa").trace_fields()
    assert f["flywheel_backend"] == "ngram"
    assert f["flywheel_degraded"] == 1


# ----------------------------------------------------------------------
# 二级：偏好数据
# ----------------------------------------------------------------------

def test_preference_pairs_from_same_trace(tmp_path):
    up = [_sample(id=1, trace_id="t1", rating="up")]
    down = [_sample(id=2, trace_id="t1", rating="down",
                    answer="孕期可以适量饮酒。")]
    report = build_preference_pairs(up, down, backend=get_backend(force="ngram"))
    assert len(report.pairs) == 1
    assert report.pairs[0].source == "same_trace"
    assert report.same_trace_pairs == 1


def test_preference_pairs_from_similar_question(tmp_path):
    up = [_sample(id=1, trace_id="t1")]
    down = [_sample(id=2, trace_id="t2", question="孕期可以喝酒吗？",
                    answer="孕期可以适量饮酒。")]
    report = build_preference_pairs(up, down, backend=get_backend(force="ngram"),
                                    min_sim=0.5)
    assert len(report.pairs) == 1
    assert report.pairs[0].source == "similar_question"


def test_preference_rejects_dissimilar_pairing():
    """配对阈值是硬门槛：把两个不同问题配成一对会直接污染微调数据。"""
    up = [_sample(id=1, question="孕期可以喝酒吗")]
    down = [_sample(id=2, question="糖尿病人能吃西瓜吗", answer="不建议。")]
    report = build_preference_pairs(up, down, backend=get_backend(force="ngram"),
                                    min_sim=0.9)
    assert report.pairs == []


def test_preference_does_not_reuse_a_sample_twice():
    up = [_sample(id=1)]
    down = [_sample(id=2, question="孕期可以喝酒吗？", answer="a"),
            _sample(id=3, question="孕期可以喝酒吗！", answer="b")]
    report = build_preference_pairs(up, down, backend=get_backend(force="ngram"),
                                    min_sim=0.3)
    chosen_ids = {p.chosen for p in report.pairs}
    assert len(report.pairs) == 1, "同一条好答案不应被复用配多次"
    assert len(chosen_ids) == 1


def test_preference_export_writes_valid_jsonl(tmp_path):
    up = [_sample(id=1, trace_id="t1")]
    down = [_sample(id=2, trace_id="t1", answer="孕期可以适量饮酒。")]
    report = build_preference_pairs(up, down, backend=get_backend(force="ngram"))
    path = tmp_path / "pref.jsonl"
    n = export_preference_pairs(report, str(path))
    assert n == 1
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    obj = json.loads(lines[0])
    assert {"prompt", "chosen", "rejected"} <= set(obj)
    assert obj["chosen"] != obj["rejected"]


def test_preference_report_surfaces_the_gap():
    """报告要能一眼看出"库大但配不出对"这个常见陷阱。"""
    report = build_preference_pairs([], [], backend=get_backend(force="ngram"))
    text = report.render()
    assert "偏好数据导出" in text
    assert "可配对数量" in text


# ----------------------------------------------------------------------
# badcase 聚类
# ----------------------------------------------------------------------

def _badcases():
    return [
        {"id": 1, "question": "孕期可以喝酒吗", "reason": "blocked"},
        {"id": 2, "question": "孕期能不能喝酒", "reason": "blocked"},
        {"id": 3, "question": "怀孕期间可以饮酒吗", "reason": "blocked"},
        {"id": 4, "question": "糖尿病能吃西瓜吗", "reason": "accuracy"},
        {"id": 5, "question": "糖尿病人可以吃西瓜吗", "reason": "accuracy"},
        {"id": 6, "question": "今天天气怎么样", "reason": "relevance"},
    ]


def test_cluster_groups_similar_questions():
    report = cluster_badcases(_badcases(), backend=get_backend(force="ngram"),
                              min_sim=CLUSTER_MIN_SIM_NGRAM)
    assert len(report.clusters) >= 1
    sizes = [c.size for c in report.clusters]
    assert max(sizes) >= 2, f"同义变体应聚成一簇，实际各簇大小 {sizes}"
    words = [c.exemplar["question"] for c in report.clusters]
    assert any("孕期" in w for w in words), f"孕期那一组没有成簇：{words}"


def test_cluster_maps_reason_to_hint():
    """归因要变成"可能方向"提示 —— 目的是让人知道先看哪一簇，不是替他下结论。"""
    report = cluster_badcases(_badcases(), backend=get_backend(force="ngram"),
                              min_sim=CLUSTER_MIN_SIM_NGRAM)
    hints = {c.hint for c in report.clusters}
    assert any("护栏误拦" in h for h in hints), hints
    assert any("检索未召回" in h for h in hints), hints


def test_cluster_reports_annotation_reduction():
    """核心价值是"人工要看多少条"——必须量化，否则无法判断值不值得做。"""
    report = cluster_badcases(_badcases(), backend=get_backend(force="ngram"),
                              min_sim=CLUSTER_MIN_SIM_NGRAM)
    need = len(report.clusters) + report.singleton
    assert need < report.total, "聚类后需要看的条目应当少于原始条目"
    assert 0 <= report.reduction <= 1
    assert "下降" in report.render()


def test_cluster_handles_empty_input():
    report = cluster_badcases([], backend=get_backend(force="ngram"))
    assert report.total == 0
    assert "没有达到最小簇规模" in report.render()


def test_cluster_export_has_empty_label_slot(tmp_path):
    """导出的簇记录要留出待人工填写的 label 字段。"""
    report = cluster_badcases(_badcases(), backend=get_backend(force="ngram"),
                              min_sim=CLUSTER_MIN_SIM_NGRAM)
    path = tmp_path / "clusters.jsonl"
    n = export_clusters(report, str(path))
    assert n == len(report.clusters)
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["label"] == ""
    assert first["member_ids"]


def test_cluster_skips_samples_without_question():
    report = cluster_badcases([{"id": 1, "question": ""},
                               {"id": 2}],
                              backend=get_backend(force="ngram"))
    assert report.total == 0
