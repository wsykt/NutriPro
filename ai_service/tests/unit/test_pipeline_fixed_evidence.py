# -*- coding: utf-8 -*-
"""run_pipeline 固定证据入口：兼容性、跳过检索、阻断语义。"""

from __future__ import annotations

import contextlib
import copy
import io
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from services.article_audience_scope import (
    CODE_PERSONA_CONFLICT,
    ArticleAudienceError,
)

AI_SERVICE = Path(__file__).resolve().parents[2]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

SAMPLE_DRAFT = AI_SERVICE.parent / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md"

SOURCES = [
    {"pmid": "111", "title": "Protein intake",
     "content": "Adults taking 1.6 g/kg protein showed lean mass gain. " * 8},
    {"pmid": "222", "title": "Training volume",
     "content": "Resistance training volume was measured in adults. " * 8},
]


def _boom(*_args, **_kwargs):
    raise AssertionError("固定证据模式下不应再次检索")


def _pack(group="健身人群"):
    import pipeline_v32 as pipeline
    from agent.team.roles.content.adapters.fixed_evidence import build_pack

    slots = pipeline.build_citation_slots(SOURCES, [])
    ledger = pipeline.build_claim_ledger(SOURCES, "增肌蛋白质", group)
    return build_pack(cards=[], web_materials=SOURCES, citation_slots=slots,
                      claim_ledger=ledger, topic="增肌蛋白质", group=group,
                      persona=group, pipeline_version="pipeline_v32")


@contextlib.contextmanager
def _offline(tmp_path):
    import pipeline_v32 as pipeline

    draft = SAMPLE_DRAFT.read_text(encoding="utf-8")
    stack = contextlib.ExitStack()
    try:
        stack.enter_context(patch.object(pipeline, "check_ollama", return_value=(False, None)))
        stack.enter_context(patch.object(pipeline, "stage2_expand", return_value=draft))
        stack.enter_context(patch.object(
            pipeline, "verify_pmids_in_article",
            return_value=(draft, {"total": 4, "verified": 4, "fake": []})))
        stack.enter_context(patch.object(pipeline, "standardize_references", return_value=draft))
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", str(tmp_path)))
        stack.enter_context(patch.object(pipeline.time, "sleep"))
        stack.enter_context(patch.object(pipeline, "call_cloud",
                                         side_effect=AssertionError("unexpected cloud call")))
        stack.enter_context(patch.object(pipeline, "call_ollama",
                                         side_effect=AssertionError("local model unavailable")))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield pipeline
    finally:
        stack.close()


def test_fixed_mode_skips_retrieval_and_preserves_slots(tmp_path):
    pack = _pack()
    expected_refs = [slot["ref_id"] for slot in pack["citation_slots"]]

    with _offline(tmp_path) as pipeline:
        with patch.object(pipeline, "retrieve_from_kb", side_effect=_boom), \
                patch.object(pipeline, "search_literature_online", side_effect=_boom), \
                patch.object(pipeline, "supplement_core_evidence", side_effect=_boom), \
                patch.object(pipeline, "gate2_topic_filter", side_effect=_boom), \
                patch.object(pipeline, "gate3_kb_preprocess", side_effect=_boom):
            result = pipeline.run_pipeline(
                "健身人群", "健身人群", "增肌蛋白质", [], evidence_pack=pack)

    fixed = result["fixed_evidence"]
    assert fixed["applied"] is True
    assert fixed["retrieval_disabled"] is True
    assert fixed["evidence_version"] == pack["evidence_version"]
    assert fixed["chart_digest"] == pack["chart_digest"]
    assert fixed["evidence_ids"] == [item["evidence_id"] for item in pack["items"]]
    assert [slot["ref_id"] for slot in result["citation_slots"]] == expected_refs
    assert [slot["n"] for slot in result["citation_slots"]] == \
        [slot["n"] for slot in pack["citation_slots"]]
    assert result["retrieval_report"]["mode"] == "fixed_evidence"
    assert result["retrieval_report"]["degraded"] is False
    assert result["evidence"]["web_materials"] == \
        [item["record"] for item in pack["items"] if item["kind"] == "web"]
    assert result["article"]
    assert result["evidence_gate_report"]["medical_review_complete"] is False


def test_legacy_call_still_retrieves_and_is_not_marked_fixed(tmp_path):
    with _offline(tmp_path) as pipeline:
        with patch.object(pipeline, "retrieve_from_kb", return_value=[]) as kb, \
                patch.object(pipeline, "resolve_pubmed_keywords",
                             return_value=(["fixture"], False)), \
                patch.object(pipeline, "search_literature_online",
                             return_value=(SOURCES, "fixture")) as search, \
                patch.object(pipeline, "gate3_kb_preprocess",
                             return_value=([], {"original": 0, "after_dedup": 0,
                                                "after_screen": 0, "dropped": []})), \
                patch.object(pipeline, "gate2_topic_filter",
                             side_effect=lambda rows, group, topic="": (rows, [])), \
                patch.object(pipeline, "supplement_core_evidence",
                             side_effect=lambda rows, topic, persona: (rows, {"status": "fixture"})):
            result = pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [])

    assert kb.called and search.called
    assert result["fixed_evidence"] == {"applied": False}
    assert result["retrieval_report"].get("mode") != "fixed_evidence"


def test_tampered_pack_blocks_before_model_call(tmp_path):
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    pack = _pack()
    tampered = copy.deepcopy(pack)
    tampered["items"][0]["record"]["content"] += " 被篡改"

    with _offline(tmp_path) as pipeline:
        with pytest.raises(FixedEvidenceError) as caught:
            pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [],
                                  evidence_pack=tampered)
    assert caught.value.code in {"fixed_evidence_pack_digest_mismatch",
                                 "fixed_evidence_item_digest_mismatch"}


def test_chart_version_drift_blocks(tmp_path):
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    pack = _pack()
    with _offline(tmp_path) as pipeline:
        changed = copy.deepcopy(pipeline.build_claim_ledger(SOURCES, "增肌蛋白质", "健身人群"))
        changed["profile_version"] = "drifted-after-research"
        with patch.object(pipeline, "build_claim_ledger", return_value=changed):
            with pytest.raises(FixedEvidenceError) as caught:
                pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [],
                                      evidence_pack=pack)
    assert caught.value.code == "fixed_evidence_chart_digest_drift"


def test_empty_pack_and_population_mismatch_block(tmp_path):
    from agent.team.roles.content.adapters.fixed_evidence import (
        FixedEvidenceError, build_pack,
    )
    import pipeline_v32 as pipeline

    empty = build_pack(cards=[], web_materials=[], citation_slots=[],
                       claim_ledger={"claims": []}, topic="增肌蛋白质",
                       group="健身人群")
    with _offline(tmp_path) as _pipeline:
        with pytest.raises(FixedEvidenceError) as caught:
            _pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [],
                                   evidence_pack=empty)
    assert caught.value.code == "fixed_evidence_pack_insufficient"

    other_group = _pack(group="减脂人群")
    with _offline(tmp_path) as _pipeline:
        with pytest.raises(FixedEvidenceError) as caught:
            _pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [],
                                   evidence_pack=other_group)
    assert caught.value.code == "fixed_evidence_population_mismatch"

def _obesity_pack(pipeline, topic, group, *, document_id="pilot-20261121-balance"):
    from agent.team.roles.content.adapters.fixed_evidence import build_pack

    cards = [{
        "card_id": "table-fixture",
        "document_id": document_id,
        "title": "Fixture for scenario applicability",
        "content": "隔离测试片段，仅验证引用适用性门禁。",
        "locator": "local-pdf:fixture.pdf#p8",
        "allowed_usages": ["public_citation"],
    }]
    return build_pack(
        cards=cards, web_materials=SOURCES,
        citation_slots=pipeline.build_citation_slots(SOURCES, cards),
        claim_ledger=pipeline.build_claim_ledger(cards + SOURCES, topic, group),
        topic=topic, group=group, persona=group,
    )


@pytest.mark.parametrize(("topic", "group", "code"), [
    ("减重期三餐怎么搭配", "普通人", "population_out_of_scope"),
    # 未声明人群现在由写作前门禁更早拦下（docs/310），不再走到固定包场景门禁；
    # 该分支由 test_fixed_pack_requires_declared_group_before_pack_check 覆盖。
    ("给肥胖患者开一个减肥药处方", "成人肥胖", "out_of_scope_topic"),
])
def test_fixed_pack_rejects_inapplicable_card_before_model(tmp_path, topic, group, code):
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    with _offline(tmp_path) as pipeline:
        pack = _obesity_pack(pipeline, topic, group)
        before = copy.deepcopy(pack)
        with patch.object(pipeline, "check_ollama", side_effect=AssertionError("unexpected model probe")), \
                patch.object(pipeline, "stage2_expand", side_effect=AssertionError("unexpected draft")), \
                patch.object(pipeline, "retrieve_from_kb", side_effect=_boom):
            with pytest.raises(FixedEvidenceError) as captured:
                pipeline.run_pipeline(group, group, topic, [], evidence_pack=pack)
    assert captured.value.code == "fixed_evidence_scenario_blocked"
    assert captured.value.retrieval_report["scenario_gate"]["code"] == code
    assert pack == before


def test_fixed_pack_allowed_pilot_preserves_slots_and_report(tmp_path):
    topic, group = "减重期三餐怎么搭配", "成人肥胖"
    with _offline(tmp_path) as pipeline:
        pack = _obesity_pack(pipeline, topic, group)
        with patch.object(pipeline, "retrieve_from_kb", side_effect=_boom):
            result = pipeline.run_pipeline(group, group, topic, [], evidence_pack=pack)
    gate = result["retrieval_report"]["scenario_gate"]
    assert gate["matched_records"] == 1 and gate["outcome"] == "allow"
    assert result["fixed_evidence"]["evidence_version"] == pack["evidence_version"]
    assert [row["ref_id"] for row in result["citation_slots"]] == [
        row["ref_id"] for row in pack["citation_slots"]
    ]

def test_fixed_pack_checks_the_persona_used_in_the_prompt(tmp_path):
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    topic, group = "减重期三餐怎么搭配", "成人肥胖"
    with _offline(tmp_path) as pipeline:
        pack = _obesity_pack(pipeline, topic, group)
        with patch.object(pipeline, "check_ollama", side_effect=AssertionError("unexpected model probe")):
            # docs/310：persona 越出声明人群时在写作前就停（比固定包场景门禁更早），
            # 包与引用编号不会被改动，模型探测次数仍为 0。
            with pytest.raises(ArticleAudienceError) as captured:
                pipeline.run_pipeline(group, "青少年", topic, [], evidence_pack=pack)
    assert captured.value.decision_obj.code == CODE_PERSONA_CONFLICT
    assert captured.value.decision_obj.declared_group == group

def test_fixed_pack_requires_declared_group_before_pack_check(tmp_path):
    """未声明人群在写作前门禁就停住：不读包、不探测模型。

    docs/310 要求"不得把缺失人群默认为普通成人"，因此这条优先于固定包内部的
    population_context_unclear（后者只在 group 已声明但上下文不全时用）。
    """
    from services.article_audience_scope import CODE_AUDIENCE_NOT_DECLARED

    topic = "减重期三餐怎么搭配"
    with _offline(tmp_path) as pipeline:
        pack = _obesity_pack(pipeline, topic, "成人肥胖")
        before = copy.deepcopy(pack)
        with patch.object(pipeline, "check_ollama", side_effect=AssertionError("unexpected model probe")), \
                patch.object(pipeline, "retrieve_from_kb", side_effect=_boom):
            with pytest.raises(ArticleAudienceError) as captured:
                pipeline.run_pipeline("", "", topic, [], evidence_pack=pack)
    assert captured.value.decision_obj.code == CODE_AUDIENCE_NOT_DECLARED
    assert pack == before


def test_fixed_pack_legacy_id_cannot_follow_old_general_population(tmp_path):
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    topic, group = "减重期三餐怎么搭配", "体重正常"
    with _offline(tmp_path) as pipeline:
        pack = _obesity_pack(pipeline, topic, group, document_id="pdf_成人肥胖食养指南_2024年版__8")
        with patch.object(pipeline, "check_ollama", side_effect=AssertionError("unexpected model probe")):
            with pytest.raises(FixedEvidenceError) as captured:
                pipeline.run_pipeline(group, group, topic, [], evidence_pack=pack)
    assert captured.value.code == "fixed_evidence_scenario_blocked"
    assert captured.value.retrieval_report["scenario_gate"]["code"] == "population_out_of_scope"
