# -*- coding: utf-8 -*-
"""写作前人群门禁验收（docs/310 阶段 A/B）。

覆盖四类结论（pass/conflict/clarify/multi_target）与四条入口
（HTTP 母稿、HTTP 单篇、内容 Agent 研究/写作、pipeline 直跑），
并断言**冲突与澄清都不产生模型调用**、诊断不落盘题目全文。
"""
from importlib import import_module

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.article_audience_scope import (
    CODE_AUDIENCE_CONFLICT,
    CODE_AUDIENCE_MULTI_TARGET,
    CODE_AUDIENCE_NOT_DECLARED,
    CODE_AUDIENCE_UNCLEAR_TARGET,
    CODE_PERSONA_CONFLICT,
    DECISION_CLARIFY,
    DECISION_CONFLICT,
    DECISION_PASS,
    ArticleAudienceError,
    check_before_writing,
    diagnostics,
    judge_audience,
    judge_persona,
)


# ---------------------------------------------------------------------------
# 判据层
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("group", "topic", "decision"), [
    # 1) 一致 → 通过
    ("普通成人", "普通成年人怎么调整三餐", DECISION_PASS),
    # 2) 声明普通成人、题目要写孕妇 → 冲突
    ("普通成人", "孕妇怎么安排三餐", DECISION_CONFLICT),
    # 4) 提到但明确排除 → 通过（"不覆盖孕妇"不是孕妇稿）
    ("普通成人", "普通成年人怎么吃？本文不覆盖孕妇", DECISION_PASS),
    # 5) 比较两类人群 → 澄清（不允许用一份证据覆盖两组）
    ("普通成人", "比较普通成人与糖尿病患者的建议", DECISION_CLARIFY),
    # 6) 未声明人群 → 澄清，绝不默认普通成人
    ("", "三餐怎么搭", DECISION_CLARIFY),
])
def test_audience_decisions(group, topic, decision):
    assert judge_audience(group, topic).decision == decision


def test_third_party_question_is_not_silently_allowed():
    """代问 + 慢病人群：既不直接放行，也不硬判冲突，走澄清（模型 0 次）。"""
    d = judge_audience("普通成人", "给我妈妈写一份建议，她有糖尿病")
    assert d.decision == DECISION_CLARIFY
    assert d.code == CODE_AUDIENCE_UNCLEAR_TARGET
    assert d.third_party is True
    assert "糖尿病" in d.matched_terms


def test_multi_target_keeps_comparison_semantics():
    d = judge_audience("普通成人", "比较普通成人与糖尿病患者的建议")
    assert d.code == CODE_AUDIENCE_MULTI_TARGET
    assert d.compared is True
    assert set(d.matched_families) == {"general", "disease"}


def test_missing_group_is_not_defaulted_to_general():
    """空 group 必须澄清：canonical_crowd 的"空值→普通人"兜底不能在这里生效。"""
    d = judge_audience("", "三餐怎么搭")
    assert d.code == CODE_AUDIENCE_NOT_DECLARED
    assert d.declared_group == ""


def test_topic_without_population_reuses_declared_group():
    d = judge_audience("老年", "三餐怎么搭配")
    assert d.decision == DECISION_PASS
    assert d.reasons == ["topic_no_population_mention"]


def test_exclusion_marker_only_applies_to_preceding_window():
    """前置窗口判排除；后置描述不被当成"排除整个人群"。"""
    assert judge_audience("普通成人", "普通成年人怎么吃，不覆盖孕妇").decision == DECISION_PASS
    d = judge_audience("孕妇", "孕妇不适合的方案有哪些")
    assert d.decision == DECISION_PASS


def test_persona_may_refine_but_not_switch_family():
    assert judge_persona("老年", "老年糖尿病").decision == DECISION_PASS
    assert judge_persona("孕妇", "孕期").decision == DECISION_PASS
    conflict = judge_persona("普通成人", "孕妇")
    assert conflict.decision == DECISION_CONFLICT
    assert conflict.code == CODE_PERSONA_CONFLICT


def test_diagnostics_do_not_store_topic_text():
    topic = "普通成年人怎么吃？本文不覆盖孕妇"
    d = judge_audience("普通成人", topic)
    payload = diagnostics(d, topic)
    assert "普通成年人" not in str(payload)
    assert "孕妇" not in str(payload)
    assert payload["topic_chars"] == len(topic)
    assert len(payload["topic_sha256"]) == 32


def test_enforce_raises_carries_decision():
    with pytest.raises(ArticleAudienceError) as exc:
        check_before_writing("普通成人", "孕妇怎么安排三餐")
    assert exc.value.decision_obj.code == CODE_AUDIENCE_CONFLICT
    assert exc.value.to_dict()["decision"] == DECISION_CONFLICT


# ---------------------------------------------------------------------------
# HTTP 入口：模型调用数必须为 0
# ---------------------------------------------------------------------------

@pytest.fixture
def endpoint():
    module = import_module("routers.chat")
    app = FastAPI()
    app.include_router(module.router)
    with TestClient(app) as client:
        yield client, module


@pytest.fixture
def forbid_model_calls(monkeypatch):
    """任何模型/检索调用都算失败：这道门禁必须在它们之前返回。"""
    calls = []

    def _boom(*args, **kwargs):
        calls.append("called")
        raise AssertionError("人群门禁之后不应有模型或检索调用")

    for target in (
        "pipeline_v32.call_cloud",
        "pipeline_v32.call_ollama",
        "pipeline_v32.search_literature_online",
        "services.retrieval_service.retrieve_knowledge",
    ):
        monkeypatch.setattr(target, _boom, raising=False)
    return calls


def test_mother_draft_conflict_returns_409_before_any_model(endpoint, forbid_model_calls):
    client, _ = endpoint
    resp = client.post("/api/v1/articles/mother-draft", json={
        "topic": "孕妇怎么安排三餐", "target_crowd": "普通成人",
    })
    assert resp.status_code == 409
    body = resp.json()
    assert body["detail"] == CODE_AUDIENCE_CONFLICT
    assert body["audience"]["decision"] == DECISION_CONFLICT
    assert body["audience"]["matched_families"] == ["pregnancy"]
    assert forbid_model_calls == []


def test_mother_draft_missing_group_returns_400(endpoint, forbid_model_calls):
    client, _ = endpoint
    resp = client.post("/api/v1/articles/mother-draft", json={"topic": "三餐怎么搭"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == CODE_AUDIENCE_NOT_DECLARED
    assert forbid_model_calls == []


def test_mother_draft_comparison_returns_400_clarify(endpoint, forbid_model_calls):
    client, _ = endpoint
    resp = client.post("/api/v1/articles/mother-draft", json={
        "topic": "比较普通成人与糖尿病患者的建议", "target_crowd": "普通成人",
    })
    assert resp.status_code == 400
    assert resp.json()["detail"] == CODE_AUDIENCE_MULTI_TARGET
    assert forbid_model_calls == []


def test_article_generate_conflict_blocked(endpoint, forbid_model_calls, monkeypatch):
    client, module = endpoint

    def _should_not_run(*args, **kwargs):
        raise AssertionError("orchestrator 不应被调用")

    monkeypatch.setattr(
        getattr(module, "orchestrator"), "process", _should_not_run, raising=False,
    )
    resp = client.post("/api/v1/article/generate", json={
        "topic": "孕妇怎么安排三餐", "target_crowd": "普通成人",
    })
    assert resp.status_code == 409
    assert resp.json()["detail"] == CODE_AUDIENCE_CONFLICT


# ---------------------------------------------------------------------------
# pipeline 直跑与内容 Agent 适配器
# ---------------------------------------------------------------------------

def test_run_pipeline_stops_before_retrieval_and_models(monkeypatch):
    import pipeline_v32 as pipeline

    touched = []

    def _boom(*args, **kwargs):
        touched.append("called")
        raise AssertionError("不应发生")

    for name in ("retrieve_from_kb", "call_ollama", "call_cloud",
                 "search_literature_online", "supplement_core_evidence"):
        monkeypatch.setattr(pipeline, name, _boom, raising=False)

    with pytest.raises(ArticleAudienceError) as exc:
        pipeline.run_pipeline("普通成人", "普通成人", "孕妇怎么安排三餐", [], planning=False)
    assert exc.value.decision_obj.code == CODE_AUDIENCE_CONFLICT
    assert touched == []


def test_research_adapter_checks_before_reading_fixed_pack(monkeypatch):
    """固定包换 persona 时，适配器在解析包之前就停住（包与引用编号保持可查）。"""
    from agent.team.roles.content.adapters import research

    def _boom(*args, **kwargs):
        raise AssertionError("不应读取固定证据包")

    monkeypatch.setattr(research, "resolve_pack", _boom, raising=False)
    with pytest.raises(ArticleAudienceError) as exc:
        research.run({
            "topic": "普通成年人怎么吃", "group": "普通成人", "persona": "孕妇",
            "fixed_evidence_pack_ref": "pack-should-not-be-opened.json",
        })
    assert exc.value.decision_obj.code == CODE_PERSONA_CONFLICT


def test_writing_adapter_checks_before_resolving_pack(monkeypatch):
    from agent.team.roles.content.adapters import writing

    monkeypatch.setattr(
        writing, "_resolve_evidence",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应解析证据包")),
    )
    with pytest.raises(ArticleAudienceError) as exc:
        writing.run({
            "topic": "普通成年人怎么吃", "group": "普通成人", "persona": "孕妇",
            "fixed_evidence_pack_ref": "pack-should-not-be-opened.json",
        })
    assert exc.value.decision_obj.code == CODE_PERSONA_CONFLICT


def test_same_family_persona_still_reaches_pack(monkeypatch):
    """对照组：同族 persona 应继续走正常流程（证明上面的拦截不是"永远抛错"）。"""
    from agent.team.roles.content.adapters import writing

    marker = {"resolved": False}

    def _resolve(inputs, topic, group):
        marker["resolved"] = True
        raise RuntimeError("stub-after-gate")

    monkeypatch.setattr(writing, "_resolve_evidence", _resolve)
    with pytest.raises(RuntimeError, match="stub-after-gate"):
        writing.run({"topic": "普通成年人怎么吃", "group": "普通成人", "persona": "普通成人"})
    assert marker["resolved"] is True
