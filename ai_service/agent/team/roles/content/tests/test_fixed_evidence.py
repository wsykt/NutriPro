# -*- coding: utf-8 -*-
"""固定证据包：研究与写作/核查共用同一证据版本的验收测试。

桩边界沿用 ``test_content_agents``：只桩外部检索、模型与子进程边界；
证据包构建、版本校验、引用编号、论断绑定全部真跑。
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

AI_SERVICE = Path(__file__).resolve().parents[5]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

SAMPLE_DRAFT = AI_SERVICE.parent / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md"

SOURCE_A = [
    {"pmid": "111", "title": "Source A one",
     "content": "Adults taking 1.6 g/kg protein showed lean mass gain. " * 8},
    {"pmid": "222", "title": "Source A two",
     "content": "Resistance training volume was measured in adults. " * 8},
]
SOURCE_B = [
    {"pmid": "333", "title": "Source B only",
     "content": "Different retrieval result after research. " * 8},
]
LOCAL_CARD = {
    "document_id": "doc-001",
    "card_id": "card-001",
    "title": "中国居民膳食指南（2022）",
    "source": "中国居民膳食指南2022",
    "source_file": "中国居民膳食指南2022.pdf",
    "source_channel": "中国营养学会",
    "page": "12",
    "locator": "p12",
    "group": "健身人群",
    "sub_group": "抗阻训练",
    "content": (
        "建议抗阻训练人群将每日蛋白质摄入量提高到每公斤体重1.6克，并分散到每餐，"
        "以支持肌肉蛋白合成与训练后的恢复；同时保证总能量摄入充足，避免因能量不足"
        "影响蛋白质的利用效率，具体用量应结合个体体重与训练量调整。"
        "本段仅说明一般性建议，不构成个体医学处方，特殊人群应咨询医生或注册营养师后再调整。"
    ),
    "allowed_usages": ["public_citation", "numeric_basis"],
    "status": "approved",
    "verification_status": "verified",
    "public_citation_eligible": True,
    "authors": "中国营养学会",
    "pubdate": "2022",
}

REF_LIST = "【#REF_LIST#】"


def _draft() -> str:
    return SAMPLE_DRAFT.read_text(encoding="utf-8")


@contextlib.contextmanager
def offline_pipeline(tmp_dir: Path, sources, cards=None):
    """只桩外部检索与模型；证据包、闸门、绑定真跑。"""
    import pipeline_v32 as pipeline

    cards = list(cards or [])
    sources = list(sources)
    draft = _draft()
    stack = contextlib.ExitStack()
    try:
        patched = {
            "check_ollama": (False, None),
            "retrieve_from_kb": cards,
            "resolve_pubmed_keywords": (["fixture"], False),
            "search_literature_online": (sources, "fixture"),
            "gate3_kb_preprocess": (cards, {"original": len(cards),
                                            "after_dedup": len(cards),
                                            "after_screen": len(cards),
                                            "dropped": []}),
            "gate2_topic_filter": (sources, []),
            "supplement_core_evidence": (sources, {"status": "fixture"}),
            "stage2_expand": draft,
            "verify_pmids_in_article": (draft, {"total": 4, "verified": 4, "fake": []}),
            "standardize_references": draft,
        }
        for name, value in patched.items():
            stack.enter_context(patch.object(pipeline, name, return_value=value))
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", str(tmp_dir)))
        stack.enter_context(patch.object(pipeline.time, "sleep"))
        stack.enter_context(patch.object(pipeline, "call_cloud",
                                         side_effect=AssertionError("unexpected cloud call")))
        stack.enter_context(patch.object(pipeline, "call_ollama",
                                         side_effect=AssertionError("local model unavailable")))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield pipeline
    finally:
        stack.close()


def _boom(*_args, **_kwargs):
    raise AssertionError("固定证据模式下不应再次检索或补全")


def _article(full: str, refs: str) -> str:
    return (
        f"【#SUMMARY_FAST#】\n{full}\n"
        f"【#SUMMARY_DEEP#】\n{full}\n"
        f"【#SUMMARY_ALL#】\n{full}\n"
        f"{REF_LIST}\n{refs}\n"
    )


def _pack_for(cards, web, topic="增肌蛋白质", group="健身人群", persona="健身人群"):
    import pipeline_v32 as pipeline
    from agent.team.roles.content.adapters.fixed_evidence import build_pack

    slots = pipeline.build_citation_slots(web, cards)
    ledger = pipeline.build_claim_ledger(list(cards) + list(web), topic, persona)
    return build_pack(cards=list(cards), web_materials=list(web), citation_slots=slots,
                      claim_ledger=ledger, topic=topic, group=group, persona=persona)


def test_research_freezes_pack_with_required_fields(tmp_path):
    from agent.team.roles.content.adapters import research
    from agent.team.roles.content.adapters.fixed_evidence import validate_pack

    with offline_pipeline(tmp_path / "v32", SOURCE_A, cards=[LOCAL_CARD]):
        out = research.run({"topic": "增肌蛋白质", "group": "健身人群"})

    result = out["output"]
    ref = result["evidence_pack_ref"]
    assert ref["pack_id"].startswith("fep-")
    assert ref["evidence_version"]
    pack = json.loads(Path(ref["pack_path"]).read_text(encoding="utf-8"))
    validate_pack(pack)

    web_item = next(item for item in pack["items"] if item["kind"] == "web")
    local_item = next(item for item in pack["items"] if item["kind"] == "local")
    assert web_item["evidence_id"] == "PMID:111"
    assert web_item["citation_slot"] == 1
    assert web_item["locator"]["pmid"] == "111"
    assert web_item["allowed_usages"] == ["public_citation"]
    assert local_item["evidence_id"] == "CARD:card-001"
    assert "public_citation" in local_item["allowed_usages"]
    assert local_item["locator"]["locator"] == "p12"
    assert local_item["population"] == {"group": "健身人群", "sub_group": "抗阻训练"}
    assert local_item["citation_slot"] is not None
    assert pack["chart_digest"], "证据包必须固化图表 digest"
    assert pack["chart_bundle"]["schema"] == "fixed-evidence-chart-bundle-v1"
    assert pack["summary"]["citation_slots"] == len(result["citation_slots"])
    assert pack["capability_boundary"]["medical_review_complete"] is False
    assert pack["capability_boundary"]["independent_semantic_review"] is False
    assert result["capability_boundary"]["professional_approval"] is False


def test_writer_reuses_frozen_pack_when_external_retrieval_changes(tmp_path):
    from agent.team.roles.content.adapters import research, writing

    with offline_pipeline(tmp_path / "v32", SOURCE_A, cards=[LOCAL_CARD]):
        research_out = research.run({"topic": "增肌蛋白质", "group": "健身人群"})
    research_result = research_out["output"]
    ref = research_result["evidence_pack_ref"]
    research_ids = [slot["ref_id"] for slot in research_result["citation_slots"]]

    # 外部检索被换成 B，并且任何检索/补全调用都直接失败。
    with offline_pipeline(tmp_path / "v32", SOURCE_B):
        import pipeline_v32 as pipeline
        with patch.object(pipeline, "search_literature_online", side_effect=_boom), \
                patch.object(pipeline, "retrieve_from_kb", side_effect=_boom), \
                patch.object(pipeline, "supplement_core_evidence", side_effect=_boom), \
                patch.object(pipeline, "gate2_topic_filter", side_effect=_boom), \
                patch.object(pipeline, "gate3_kb_preprocess", side_effect=_boom):
            writing_out = writing.run({
                "topic": "增肌蛋白质", "group": "健身人群",
                "evidence_pack_ref": ref,
                "research": {"citation_slots": research_result["citation_slots"],
                             "evidence_version": research_result["evidence_version"]},
            })

    writing = writing_out["output"]
    writer_ids = [slot["ref_id"] for slot in writing["citation_slots"]]
    assert writer_ids == research_ids, (writer_ids, research_ids)
    assert writing["evidence_version"] == research_result["evidence_version"]
    assert writing["fixed_evidence"]["applied"] is True
    assert writing["fixed_evidence"]["retrieval_disabled"] is True
    assert writing["fixed_evidence"]["evidence_ids"] == \
        ref["summary"]["evidence_ids"]
    assert writing["evidence_alignment"]["evidence_version_match"] is True
    serialized = json.dumps(writing["evidence_records"], ensure_ascii=False)
    assert "Source B only" not in serialized
    assert "PMID:333" not in serialized
    assert writing["article"]


def test_revision_cannot_switch_evidence_version(tmp_path):
    from agent.team.roles.content.adapters import research, writing
    from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError

    with offline_pipeline(tmp_path / "v32", SOURCE_A):
        research_out = research.run({"topic": "增肌蛋白质", "group": "健身人群"})
    ref = research_out["output"]["evidence_pack_ref"]

    with offline_pipeline(tmp_path / "v32", SOURCE_A):
        with pytest.raises(FixedEvidenceError) as caught:
            writing.run({
                "topic": "增肌蛋白质", "group": "健身人群",
                "evidence_pack_ref": ref,
                "correction_feedback": "把第二段改短",
                "research": {"evidence_version": "sha256:another-version"},
            })
    assert caught.value.code == "fixed_evidence_version_changed"


def test_verification_uses_local_card_content_not_just_number(tmp_path):
    import pipeline_v32 as pipeline
    from agent.team.roles.content.adapters import verification

    pack = _pack_for([LOCAL_CARD], [])
    local_slot = pack["citation_slots"][0]
    assert local_slot["ref_id"] == "LOCAL:doc-001"

    good_article = _article(
        "抗阻训练人群蛋白质摄入量提高到每公斤体重1.6克[1]。",
        "[1] 中国营养学会. 中国居民膳食指南（2022）. 本地文件: 中国居民膳食指南2022.pdf "
        "第12页 LOCATOR:p12 [LOCAL:doc-001]",
    )
    out = verification.run({"article": good_article, "evidence_pack": pack})
    result = out["output"]
    assert result["evidence_identity"]["source"] == "fixed_pack"
    assert "CARD:card-001" in result["evidence_identity"]["local_evidence_ids"]
    assert "card-001" in result["evidence_identity"]["local_card_ids"]
    assert "claim_value_not_in_source" not in result["finding_codes"]

    # 只改本地证据正文（保持编号不变），核查必须报"数字不在来源里"。
    tampered_card = copy.deepcopy(LOCAL_CARD)
    tampered_card["content"] = (
        "本段只讨论一般性的饮食结构与作息安排，强调蔬菜水果、全谷物和规律睡眠的重要性，"
        "并建议根据个人情况逐步调整生活习惯，保持长期可持续的饮食模式，避免极端节食和"
        "过度训练带来的疲劳积累；同时提醒读者关注饮水量、餐次分配和训练后的恢复时间，"
        "在出现不适时及时就医，本段没有给出任何蛋白质摄入的克数或百分比数值。"
    )
    tampered_pack = _pack_for([tampered_card], [])
    out2 = verification.run({"article": good_article, "evidence_pack": tampered_pack})
    assert "claim_value_not_in_source" in out2["output"]["finding_codes"]
    assert out2["output"]["hard_fail"] is True


def test_citations_enough_but_claim_unsupported_is_flagged():
    from agent.team.roles.content.adapters import verification

    web = [
        {"pmid": "111", "title": "Protein intake",
         "content": "Protein intake was measured in adults across the trial. " * 8},
        {"pmid": "222", "title": "Training volume",
         "content": "Training volume was recorded across sessions. " * 8},
    ]
    pack = _pack_for([], web)
    article = _article(
        "训练后蛋白质摄入量提升了37%[1]。肌肉横截面积增加了42%[2]。",
        "[1] Protein intake. PMID: 111\n[2] Training volume. PMID: 222",
    )
    out = verification.run({"article": article, "evidence_pack": pack})
    result = out["output"]
    assert result["reference_count"] == 2
    assert "claim_value_not_in_source" in result["finding_codes"]
    assert result["hard_fail"] is True
    assert result["automatic_publication_allowed"] is False


def test_missing_revoked_tampered_and_chart_drift_are_blocked():
    from agent.team.roles.content.adapters.fixed_evidence import (
        FixedEvidenceError, validate_pack, verify_chart_digest,
    )
    import pipeline_v32 as pipeline

    empty_pack = _pack_for([], [])
    with pytest.raises(FixedEvidenceError) as missing:
        validate_pack(empty_pack)
    assert missing.value.code == "fixed_evidence_pack_insufficient"

    revoked = copy.deepcopy(LOCAL_CARD)
    revoked["status"] = "revoked"
    revoked_pack = _pack_for([revoked], [])
    with pytest.raises(FixedEvidenceError) as stopped:
        validate_pack(revoked_pack)
    assert stopped.value.code == "fixed_evidence_item_revoked"

    pack = _pack_for([LOCAL_CARD], SOURCE_A)
    tampered = copy.deepcopy(pack)
    tampered["items"][0]["record"]["content"] += " 被篡改的后加内容"
    with pytest.raises(FixedEvidenceError) as drifted:
        validate_pack(tampered)
    assert drifted.value.code in {"fixed_evidence_pack_digest_mismatch",
                                  "fixed_evidence_item_digest_mismatch"}

    chart_tampered = copy.deepcopy(pack)
    chart_tampered["chart_bundle"]["charts"].append({"chart_id": "injected"})
    with pytest.raises(FixedEvidenceError) as chart:
        validate_pack(chart_tampered)
    assert chart.value.code == "fixed_evidence_chart_digest_drift"

    ledger = pipeline.build_claim_ledger(
        [LOCAL_CARD] + SOURCE_A, "增肌蛋白质", "健身人群")
    verify_chart_digest(pack, ledger)  # 同版本可通过
    changed = copy.deepcopy(ledger)
    changed["profile_version"] = "changed-after-research"
    with pytest.raises(FixedEvidenceError) as drift:
        verify_chart_digest(pack, changed)
    assert drift.value.code == "fixed_evidence_chart_digest_drift"


def test_research_writing_verification_share_one_evidence_version(tmp_path):
    """三角色按同一固定证据包串行：证据 ID、版本、图表 digest 全部一致。

    直接调用三个适配器而非团队调度器：当前执行层的跨任务依赖判定会因
    "writing 依赖 research 而 research 不在同一任务"把 writing 置为
    dependency_blocked（属执行层/运行开关轨道，见 docs/267 P0-1/P0-3）。
    这里验证本轨道负责的证据共享语义，不掩盖调度层的阻断。
    """
    from agent.team.roles.content.adapters import research, verification, writing

    with offline_pipeline(tmp_path / "v32", SOURCE_A, cards=[LOCAL_CARD]):
        research_result = research.run(
            {"topic": "增肌蛋白质", "group": "健身人群"})["output"]
        ref = research_result["evidence_pack_ref"]

        # 研究之后外部检索换成 B，并让任何检索/补全调用直接失败。
        import pipeline_v32 as pipeline
        with patch.object(pipeline, "search_literature_online", side_effect=_boom), \
                patch.object(pipeline, "retrieve_from_kb", side_effect=_boom), \
                patch.object(pipeline, "supplement_core_evidence", side_effect=_boom):
            writing_result = writing.run({
                "topic": "增肌蛋白质", "group": "健身人群",
                "evidence_pack_ref": ref,
                "research": {"citation_slots": research_result["citation_slots"],
                             "evidence_version": research_result["evidence_version"]},
            })["output"]
            records = (writing_result["evidence_records"]["kb_cards"]
                       + writing_result["evidence_records"]["web_materials"])
            verification_result = verification.run({
                "topic": "增肌蛋白质", "group": "健身人群",
                "article": writing_result["article"],
                "evidence_records": records,
                "claim_ledger": writing_result["claim_ledger"],
                "evidence_pack_ref": ref,
                "expected_evidence_version": writing_result["evidence_version"],
                "writing": {"evidence_version": writing_result["evidence_version"]},
                "research": {"evidence_version": research_result["evidence_version"],
                             "citation_slots": research_result["citation_slots"]},
            })["output"]

    identity = verification_result["evidence_identity"]
    research_ids = ref["summary"]["evidence_ids"]
    assert writing_result["fixed_evidence"]["evidence_ids"] == research_ids
    assert identity["evidence_ids"] == research_ids
    assert writing_result["evidence_version"] == \
        verification_result["evidence_version"] == ref["evidence_version"]
    assert identity["chart_digest"] == ref["chart_digest"]
    assert "CARD:card-001" in identity["local_evidence_ids"]
    assert "PMID:333" not in json.dumps(records, ensure_ascii=False)
    assert research_result["evidence_version"] == ref["evidence_version"]
    assert verification_result["clinical_review_complete"] is False
    assert verification_result["automatic_publication_allowed"] is False
    assert verification_result["capability_boundary"]["medical_review_complete"] is False
    assert writing_result["validation_summary"]
