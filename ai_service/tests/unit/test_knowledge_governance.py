# -*- coding: utf-8 -*-
"""知识库分级启用与检索评测的防回归测试。

覆盖四件事：

1. 来源分级与用途映射落到数据上（``knowledge_source_policy.json`` + resolver）；
2. 低等级来源在对外引用链路被挡住（构造一条 C 级知识，证明它不出现）；
3. 撤回立即生效且留痕（谁 / 何时 / 为什么），恢复后重新可用；
4. "检索失败"与"没有相关知识"分开，评测脚本可复跑且口径固定。
"""

import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services import retrieval_contract as rc  # noqa: E402
from services.knowledge_lifecycle import (  # noqa: E402
    KnowledgeLifecycle,
    append_event,
    load_events,
)
from services.knowledge_policy import (  # noqa: E402
    filter_hits,
    is_usage_allowed,
    resolve_record,
)
from scripts.eval_knowledge_governance import (  # noqa: E402
    _stable_metrics,
    compare_baseline,
    evaluate,
)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ---------------------------------------------------------------- 分级与用途

class TestPolicyResolution:
    def test_official_marker_without_provenance_is_not_public(self):
        """来源字符串命中 A 规则，但没声明来源性质：对外用途 fail-closed。"""
        d = resolve_record({"source": "中国居民膳食指南2022"}, collection="kb_guide", record_id="g1")
        assert d["tier"] == "A_official"
        assert d["provenance_state"] == "absent"
        assert "public_citation" not in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]
        assert "individual_advice" not in d["allowed_usages"]
        assert "assist_explanation" in d["allowed_usages"]
        assert "provenance_type_absent" in d["reason_codes"]

    def test_official_marker_with_declared_provenance_is_a_tier(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "provenance_type": "official_primary"},
            collection="kb_guide",
            record_id="g1",
        )
        assert d["tier"] == "A_official"
        assert d["provenance_state"] == "declared"
        assert "public_citation" in d["allowed_usages"]
        assert "numeric_basis" in d["allowed_usages"]

    def test_peer_reviewed_marker_is_b_tier(self):
        d = resolve_record(
            {"source": "Nutrients 2023; PMID 123456", "provenance_type": "peer_reviewed"},
            collection="kb_literature",
            record_id="l1",
        )
        assert d["tier"] == "B_peer_reviewed"
        assert "public_citation" in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]

    def test_gi_table_without_primary_is_c_tier(self):
        """GI 值表未标一手出处 → C，只能辅助解释/内部参考，不能对外引用。"""
        d = resolve_record({"source": "食物GI值表（整理）"}, collection="kb_food", record_id="f1")
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]
        assert "assist_explanation" in d["allowed_usages"]

    def test_template_collection_is_d_tier(self):
        d = resolve_record({"source": "系统生成模板"}, collection="kb_templates", record_id="t1")
        assert d["tier"] == "D_internal"
        assert d["allowed_usages"] == ["internal_reference", "template"]

    def test_unknown_source_is_unclassified_and_fail_closed(self):
        d = resolve_record({}, collection="kb_unknown", record_id="x1")
        assert d["tier"] == "U_unclassified"
        assert "public_citation" not in d["allowed_usages"]
        assert d["allowed_usages"] == ["internal_reference"]
        assert d["basis"] == "fail_closed"

    def test_explicit_metadata_overrides_rules(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "source_tier": "C_secondary"},
            collection="kb_guide",
            record_id="g1",
        )
        assert d["tier"] == "C_secondary"
        assert d["basis"] == "explicit_metadata"

    def test_unknown_usage_rejected(self):
        with pytest.raises(ValueError, match="未知用途"):
            is_usage_allowed({"source": "中国居民膳食指南2022"}, "对外广告")

    def test_numeric_basis_is_official_only(self):
        ok, _ = is_usage_allowed(
            {"source": "中国居民膳食指南2022", "provenance_type": "official_primary"},
            "numeric_basis",
        )
        bad, _ = is_usage_allowed({"source": "食物GI值表（整理）"}, "numeric_basis")
        assert ok is True and bad is False

    def test_b_level_peer_reviewed_numeric_stays_pending(self):
        """B 级研究可公开引用，但数值依据仍需人工批准。"""
        ok, _ = is_usage_allowed(
            {"source": "PubMed PMID:12345678", "provenance_type": "peer_reviewed"},
            "numeric_basis",
        )
        cite, _ = is_usage_allowed(
            {"source": "PubMed PMID:12345678", "provenance_type": "peer_reviewed",
             "review_status": "approved"},
            "public_citation",
        )
        assert ok is False and cite is True

    # ---- T06：记录元数据/标题不能自我升权 -------------------------------

    def test_explicit_metadata_cannot_escalate_tier(self):
        """反例：C 级记录自带 source_tier=A_official，不能真的变成 A。"""
        d = resolve_record(
            {
                "source": "食物GI值表（整理）",
                "source_tier": "A_official",
                "allowed_usages": ["public_citation", "numeric_basis", "individual_advice"],
            },
            collection="kb_food",
            record_id="forged-1",
        )
        assert d["tier"] == "C_secondary"
        assert d["basis"] == "explicit_metadata_ignored_escalation"
        assert "public_citation" not in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]
        assert "individual_advice" not in d["allowed_usages"]

    def test_explicit_usages_cannot_exceed_rule_tier(self):
        """反例：C 级记录自带 allowed_usages=[public_citation] 也不能对外引用。"""
        d = resolve_record(
            {"source": "食物GI值表（整理）", "allowed_usages": ["public_citation"]},
            collection="kb_food",
            record_id="forged-2",
        )
        assert d["tier"] == "C_secondary"
        assert d["allowed_usages"] == []

    def test_fake_official_title_with_repost_marker_is_not_a(self):
        """标题里写 WHO/指南，但带公众号转载标记，不能自动升 A。"""
        d = resolve_record(
            {"source": "WHO 膳食建议（公众号转载）"},
            collection="kb_guide",
            record_id="fake-who",
        )
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]

    def test_template_metadata_in_formal_collection_is_d(self):
        """模板卡即使进了指南库、来源写着官方指南，也只能供结构。"""
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "template_type": "ai_template"},
            collection="kb_guide",
            record_id="tpl-1",
        )
        assert d["tier"] == "D_internal"
        assert d["allowed_usages"] == ["internal_reference", "template"]

    def test_pending_status_is_d_and_not_public(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "status": "pending"},
            collection="kb_guide",
            record_id="pending-1",
        )
        assert d["tier"] == "D_internal"
        assert "public_citation" not in d["allowed_usages"]

    def test_mixed_official_and_peer_source_is_b(self):
        """混合来源含 NEJM 文献证据时按 B，不因其中一段是官方指南而抬成 A。"""
        d = resolve_record(
            {"source": "中国居民膳食指南2022; DASH-Sodium trial (NEJM 2001)",
             "provenance_type": "peer_reviewed"},
            collection="kb_literature",
            record_id="mixed-1",
        )
        assert d["tier"] == "B_peer_reviewed"
        assert "public_citation" in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]

    def test_empty_source_does_not_inherit_collection_default(self):
        """集合默认等级不能覆盖真实未知：来源为空时 fail-closed 到 U。"""
        d = resolve_record({}, collection="kb_guide", record_id="empty-1")
        assert d["tier"] == "U_unclassified"
        assert "public_citation" not in d["allowed_usages"]
        assert d["basis"] == "fail_closed"


class TestProvenanceFailClosed:
    def test_missing_provenance_is_tagged_for_assist_only(self):
        hits = [_hit(_id="p1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022"},
                     content="成人每天食盐不超过5克")]
        kept, report = filter_hits(hits, usage="assist_explanation")
        assert [h["_id"] for h in kept] == ["p1"]
        assert kept[0]["provenance_state_absent"] == 1
        assert report["provenance_state_tagged"] == 1

    def test_missing_provenance_rejected_with_reason_code(self):
        hits = [_hit(_id="p1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022"},
                     content="成人每天食盐不超过5克")]
        kept, report = filter_hits(hits, usage="public_citation")
        assert kept == []
        dropped = report["dropped_items"][0]
        assert dropped["provenance_state"] == "absent"
        assert dropped["reason_codes"] == ["provenance_type_absent"]

    def test_unrecognized_provenance_fails_closed_but_keeps_assist(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "provenance_type": "web_scrape"},
            collection="kb_guide",
            record_id="u-1",
        )
        assert d["tier"] == "A_official"
        assert d["provenance_state"] == "unrecognized"
        assert "provenance_type_unrecognized" in d["reason_codes"]
        assert "public_citation" not in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]
        assert "assist_explanation" in d["allowed_usages"]

    def test_locator_declared_c_beats_official_source_marker(self):
        """4 条二手转录的回归：自身声明 C，不能因标题像官方指南被放行为 A。"""
        d = resolve_record(
            {"source": "中国居民膳食指南2022",
             "locator_kind": "secondary_transcription",
             "locator_document_tier": "C_secondary",
             "transcribed_primary": "中国居民膳食指南（2022）"},
            collection="kb_guide",
            record_id="health_16",
        )
        assert d["rule_tier"] == "A_official"
        assert d["provenance_state"] == "inferred"
        assert d["provenance_tier"] == "C_secondary"
        assert d["declared_tier"] == "C_secondary"
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]

    def test_lowest_declaration_wins(self):
        d = resolve_record(
            {"provenance_type": "official_primary",
             "locator_document_tier": "C_secondary",
             "source": "中国居民膳食指南2022"},
            collection="kb_guide",
            record_id="mix-1",
        )
        assert d["provenance_tier"] == "C_secondary"
        assert d["tier"] == "C_secondary"

    def test_audit_hints_cannot_raise_a_declared_c(self):
        """审计字段只是人工记录，不能把记录自己声明的 C 抬成 A。"""
        d = resolve_record(
            {"source": "中国居民膳食指南2022",
             "provenance_type": "secondary_transcription",
             "verified_source_tier": "A_official",
             "is_official_guide": True},
            collection="kb_guide",
            record_id="audit-1",
        )
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]


# ---------------------------------------------------------------- 未核原件门禁

REGISTRY_PATH = Path(ROOT) / "test_results" / "kb_shadow" / "20261114-182933-549266" / "registry.sqlite3"


def _load_registry_metadata(collection: str, document_id: str) -> dict:
    conn = sqlite3.connect(f"file:{REGISTRY_PATH}?mode=ro", uri=True)
    row = conn.execute(
        "select metadata_json from alias where collection_name=? and document_id=?",
        (collection, document_id),
    ).fetchone()
    conn.close()
    assert row is not None, f"missing registry record: {collection}:{document_id}"
    return json.loads(row[0])


class TestUnverifiableGate:
    """verification_status=unverifiable 必须真正 fail-closed，而不只是备注。"""

    def test_unverifiable_blocks_public_numeric_individual(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "verification_status": "unverifiable"},
            collection="kb_guide",
            record_id="u-1",
        )
        assert d["tier"] == "A_official"
        assert "public_citation" not in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]
        assert "individual_advice" not in d["allowed_usages"]
        assert "assist_explanation" in d["allowed_usages"]
        assert "internal_reference" in d["allowed_usages"]
        assert d["basis"] == "fail_closed_unverified"
        assert "待核原件" in d["reason"]

    def test_verified_restores_public_usage(self):
        d = resolve_record(
            {"source": "中国居民膳食指南2022", "provenance_type": "official_primary",
             "verification_status": "verified"},
            collection="kb_guide",
            record_id="u-2",
        )
        assert d["tier"] == "A_official"
        assert "public_citation" in d["allowed_usages"]
        assert "numeric_basis" in d["allowed_usages"]
        assert d["basis"] == "policy_rule"

    @pytest.mark.parametrize(
        "collection,document_id",
        [
            ("kb_crowd", "kb_crowd_fitness_phases"),
            ("kb_crowd", "kb_crowd_weight_loss"),
            ("kb_literature", "CDG_INFANT_2022"),
        ],
    )
    def test_registry_unverifiable_entries_block_public(self, collection, document_id):
        meta = _load_registry_metadata(collection, document_id)
        assert meta.get("verification_status") == "unverifiable"

        ok, decision = is_usage_allowed(
            meta, "public_citation", collection=collection, record_id=document_id
        )
        assert ok is False
        assert "待核原件" in decision["reason"]

        verified = dict(meta)
        verified["verification_status"] = "verified"
        # 审核状态与核实状态正交：这里单独验证"核原件"放行，补 approved 隔离缺省语义。
        verified["review_status"] = "approved"
        # 来源性质必须显式声明，否则对外用途按 fail-closed 处理。
        verified["provenance_type"] = "official_primary"
        ok_after, _ = is_usage_allowed(
            verified, "public_citation", collection=collection, record_id=document_id
        )
        assert ok_after is True

    def test_filter_hits_reports_pending_original(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="u1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "verification_status": "unverifiable"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["usage_not_allowed"] == 1
        assert "待核原件" in report["dropped_items"][0]["policy_reason"]
        assert report["dropped_items"][0]["verification_status"] == "unverifiable"


# ---------------------------------------------------------------- 结构化来源层级

class TestStructuredProvenance:
    """tier 不再由展示字符串前缀决定；字符串改成任何措辞都不影响判定。"""

    @pytest.mark.parametrize(
        "display",
        [
            "中国居民膳食指南2022",
            "TCNSS 012-2021 表3",
            "完全无关的展示文案 ABC",
            "转载：某公众号整理",
        ],
    )
    def test_display_text_does_not_change_tier_or_usages(self, display):
        d = resolve_record(
            {"source": display, "provenance_type": "secondary_transcription"},
            collection="kb_guide",
            record_id="r2",
        )
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]
        assert "numeric_basis" not in d["allowed_usages"]
        assert "individual_advice" not in d["allowed_usages"]

    def test_provenance_type_cannot_escalate(self):
        d = resolve_record(
            {"source": "食物GI值表（整理）", "provenance_type": "official_primary"},
            collection="kb_food",
            record_id="forged-provenance",
        )
        assert d["tier"] == "C_secondary"
        assert "public_citation" not in d["allowed_usages"]

    def test_registry_rec4_uses_structured_provenance(self):
        meta = _load_registry_metadata("kb_guide", "kb_guide_2022_rec4")
        assert meta.get("provenance_type") == "secondary_transcription"
        d = resolve_record(meta, collection="kb_guide", record_id="kb_guide_2022_rec4")
        assert d["tier"] == "C_secondary"
        # 展示文案仍含“中国居民膳食指南/TCNSS”，但等级不受字符串影响。
        assert "中国居民膳食指南" in meta["source"]
        assert "public_citation" not in d["allowed_usages"]


# ---------------------------------------------------------------- 撤回留痕

class TestLifecycle:
    def test_requires_actor_and_reason(self, tmp_path):
        path = tmp_path / "ledger.jsonl"
        with pytest.raises(ValueError, match="actor"):
            append_event(action="retract", target={"document_id": "g1"}, actor="", reason="x", path=path)
        with pytest.raises(ValueError, match="reason"):
            append_event(action="retract", target={"document_id": "g1"}, actor="me", reason="", path=path)

    def test_retract_persists_audit_fields(self, tmp_path):
        path = tmp_path / "ledger.jsonl"
        event = append_event(
            action="retract",
            target={"collection": "kb_guide", "document_id": "g1"},
            actor="reviewer-a",
            reason="来源被更正",
            path=path,
        )
        assert {"event_id", "event", "target", "actor", "reason", "at"} <= set(event)
        stored = load_events(path)
        assert stored[0]["actor"] == "reviewer-a"
        assert stored[0]["reason"] == "来源被更正"
        assert stored[0]["target"]["document_id"] == "g1"

    def test_retract_then_reinstate(self, tmp_path):
        path = tmp_path / "ledger.jsonl"
        lc = KnowledgeLifecycle(path)
        key = {"collection": "kb_guide", "document_id": "g1"}
        assert lc.decision(collection="kb_guide", document_id="g1") is None

        lc.retract(target=key, actor="reviewer-a", reason="来源存疑")
        assert lc.is_retracted(collection="kb_guide", document_id="g1") is True

        lc.reinstate(target=key, actor="reviewer-b", reason="复核通过")
        assert lc.is_retracted(collection="kb_guide", document_id="g1") is False

    def test_cache_sees_external_append(self, tmp_path):
        """台账被外部追加后，已存在的视图必须立即看到（mtime/size 失效）。"""
        path = tmp_path / "ledger.jsonl"
        lc = KnowledgeLifecycle(path)
        assert lc.is_retracted(collection="kb_guide", document_id="g9") is False
        append_event(
            action="retract",
            target={"collection": "kb_guide", "document_id": "g9"},
            actor="ops",
            reason="下线",
            path=path,
        )
        assert lc.is_retracted(collection="kb_guide", document_id="g9") is True

    def test_source_target_matches_component(self, tmp_path):
        """source 字段是分号拼接时，按单个来源也能撤回。"""
        path = tmp_path / "ledger.jsonl"
        lc = KnowledgeLifecycle(path)
        lc.retract(target={"source": "食物GI值表"}, actor="ops", reason="无一手出处")
        assert lc.is_retracted(
            metadata={"source": "中国食物成分表;食物GI值表"}, collection="kb_food", document_id="f1"
        ) is True

    def test_retraction_impact_reports_old_articles_without_rewriting(self, tmp_path):
        """撤回一条知识：既有文章被列出待人工处置，但不自动改写正文。"""
        from services.knowledge_lifecycle import scan_article_impact

        articles = tmp_path / "articles"
        articles.mkdir()
        checkpoint = articles / "result.json"
        raw = json.dumps({
            "output_file": "旧文章A",
            "evidence": {"kb_cards": [
                {"document_id": "g1", "collection": "kb_guide", "content": "旧引用"},
                {"document_id": "g2", "collection": "kb_guide", "content": "无关"},
            ]},
        }, ensure_ascii=False)
        checkpoint.write_text(raw, encoding="utf-8")

        found = scan_article_impact(
            [{"collection": "kb_guide", "document_id": "g1"}], roots=[articles]
        )
        assert len(found) == 1
        assert found[0]["article"] == "旧文章A"
        assert found[0]["document_id"] == "g1"
        # 扫描只报告，不修改既有文章
        assert checkpoint.read_text(encoding="utf-8") == raw


# ---------------------------------------------------------------- 用途过滤

def _hit(**over):
    hit = {
        "content": "内容",
        "similarity": 0.8,
        "metadata": {},
        "_id": "",
        "_collection": "",
    }
    hit.update(over)
    return hit


class TestFilterHits:
    def test_low_tier_blocked_for_public_citation(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [
            _hit(_id="a1", _collection="kb_guide",
                 metadata={"source": "中国居民膳食指南2022", "review_status": "approved",
                  "provenance_type": "official_primary"}),
            _hit(_id="c1", _collection="kb_food", metadata={"source": "食物GI值表（整理）"}),
        ]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert [h["_id"] for h in kept] == ["a1"]
        assert kept[0]["source_tier"] == "A_official"
        assert report["dropped"] == 1
        assert report["by_reason"]["usage_not_allowed"] == 1
        assert report["by_tier"]["C_secondary"] == 1

    def test_c_tier_allowed_for_assist_explanation(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="c1", _collection="kb_food", metadata={"source": "食物GI值表（整理）"})]
        kept, _ = filter_hits(hits, usage="assist_explanation", lifecycle=lc)
        assert len(kept) == 1

    def test_retracted_removed_even_without_usage(self, tmp_path):
        path = tmp_path / "ledger.jsonl"
        lc = KnowledgeLifecycle(path)
        lc.retract(
            target={"collection": "kb_guide", "document_id": "g1"},
            actor="ops",
            reason="下线",
        )
        hits = [_hit(_id="g1", _collection="kb_guide", metadata={"source": "中国居民膳食指南2022"})]
        kept, report = filter_hits(hits, lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["retracted"] == 1
        assert report["dropped_items"][0]["retracted_by"] == "ops"

    def test_constructed_low_tier_marker_never_surfaces(self, tmp_path):
        """用户要求的证明：构造一条低等级知识，它不会出现在对外内容里。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        marker = "LOW_TIER_MARKER_2026_11_14"
        hits = [
            _hit(_id="a1", _collection="kb_guide", content="合规知识",
                 metadata={"source": "中国居民膳食指南2022", "review_status": "approved",
                  "provenance_type": "official_primary"}),
            _hit(_id="c9", _collection="kb_food", content=marker,
                 metadata={"source": "食物GI值表（整理）"}),
        ]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert marker not in "".join(h["content"] for h in kept)
        assert report["dropped_items"][0]["document_id"] == "c9"

    def test_pending_status_dropped_without_usage(self, tmp_path):
        """状态门禁不依赖 usage：pending 记录在任何出口都不能出现。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="p1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022", "status": "pending"})]
        kept, report = filter_hits(hits, lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["status_not_public"] == 1

    def test_bm25_only_pending_hit_also_dropped(self, tmp_path):
        """BM25-only 融合命中没有 _id 也要被状态门禁挡住。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="", _collection="kb_guide",
                     metadata={"_document_id": "bm25-pending", "source": "中国居民膳食指南2022",
                               "status": "pending_review"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["dropped_items"][0]["document_id"] == "bm25-pending"
        assert report["by_reason"]["status_not_public"] == 1

    def test_forged_record_metadata_cannot_enter_public_citation(self, tmp_path):
        """端到端反例：伪造 source_tier/allowed_usages 的 C 级卡仍被挡。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="forged-9", _collection="kb_food", content="FORGED_TIER_MARKER",
                     metadata={"source": "食物GI值表（整理）", "source_tier": "A_official",
                               "allowed_usages": ["public_citation", "numeric_basis"]})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["usage_not_allowed"] == 1
        assert report["by_tier"]["C_secondary"] == 1

    def test_inline_retracted_flag_dropped(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="r1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022", "retracted": True})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["retracted_flag"] == 1


# ---------------------------------------------------------------- 状态别名门禁

class TestReviewStateAlias:
    """status 与 review_status 是不同语义，任一显式待审都不能被另一个字段放行。"""

    def test_review_status_pending_only_is_blocked(self, tmp_path):
        """228 报告复现：只有 review_status=pending_review 也必须拦截。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="r1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": "pending_review"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["review_status_not_public"] == 1
        assert report["dropped_items"][0]["review_status"] == "pending_review"
        assert report["dropped_items"][0]["review_state"] == "pending"

    def test_status_pending_with_review_approved_is_conflict(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="c1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "status": "pending_review",
                               "review_status": "approved"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["dropped_items"][0]["conflict"] is True
        assert report["dropped_items"][0]["review_state"] == "pending"

    def test_status_retracted_with_review_approved_is_conflict(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="c2", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "status": "retracted",
                               "review_status": "approved"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["dropped_items"][0]["conflict"] is True
        assert report["dropped_items"][0]["review_state"] == "retracted"

    def test_review_approved_with_status_approved_is_kept(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="ok", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "status": "approved",
                               "review_status": "approved",
                               "provenance_type": "official_primary"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert [h["_id"] for h in kept] == ["ok"]
        assert kept[0]["_governance"]["review_state"] == "approved"
        assert report["by_reason"] == {}

    def test_review_approved_without_lifecycle_status_is_kept(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="ok2", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": "approved",
                               "provenance_type": "official_primary"})]
        kept, _ = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert [h["_id"] for h in kept] == ["ok2"]
        assert kept[0]["_governance"]["review_state"] == "approved"

    def test_unknown_review_status_blocks_public_but_keeps_internal(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="u1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": "table_rows_audited"})]
        kept_public, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept_public == []
        assert report["by_reason"]["review_status_unknown"] == 1

        kept_internal, _ = filter_hits(hits, usage="internal_reference", lifecycle=lc)
        assert [h["_id"] for h in kept_internal] == ["u1"]
        assert kept_internal[0]["_governance"]["review_state"] == "unknown"
        assert kept_internal[0]["_governance"]["review_basis"] == "review_status_unknown"

    def test_unknown_lifecycle_status_is_fail_closed_for_all_usages(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="x1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "status": "mystery_state"})]
        kept, report = filter_hits(hits, usage="internal_reference", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["status_not_public"] == 1
        assert report["dropped_items"][0]["review_state"] == "unknown"

    def test_state_values_are_normalized(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="n1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": " Pending-Review "})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["review_status_not_public"] == 1

    def test_revoked_review_status_is_retracted(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="rv1", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": "REVOKED"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["dropped_items"][0]["review_state"] == "retracted"

    def test_authoritative_source_with_pending_fragment_is_blocked(self, tmp_path):
        """来源权威不代表片段已批准：A 级来源 + 片段待审仍然拦截。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="a-pending", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "review_status": "pending_review",
                               "source_tier": "A_official"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["by_reason"]["review_status_not_public"] == 1

    def test_absent_review_status_blocks_public_but_keeps_assist(self, tmp_path):
        """D-026：缺 review_status 时，对外引用按待审拦截；问答解释放行但打标。"""
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="legacy", _collection="kb_guide",
                     metadata={"source": "中国居民膳食指南2022",
                               "provenance_type": "official_primary"})]
        kept_public, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept_public == []
        assert report["by_reason"]["review_status_absent_treated_as_pending"] == 1
        assert report["dropped_items"][0]["basis"] == "absent_treated_as_pending"
        assert report["dropped_items"][0]["treated_as"] == "pending_review"

        kept_assist, assist_report = filter_hits(
            hits, usage="assist_explanation", lifecycle=lc
        )
        assert [h["_id"] for h in kept_assist] == ["legacy"]
        assert kept_assist[0]["review_state_absent"] == 1
        assert kept_assist[0]["_governance"]["review_state_absent"] is True
        assert assist_report["review_state_absent_tagged"] == 1
        assert assist_report["dropped"] == 0

    def test_bm25_only_review_status_pending_also_dropped(self, tmp_path):
        lc = KnowledgeLifecycle(tmp_path / "ledger.jsonl")
        hits = [_hit(_id="", _collection="kb_guide",
                     metadata={"_document_id": "bm25-review-pending",
                               "source": "中国居民膳食指南2022",
                               "review_status": "pending_review"})]
        kept, report = filter_hits(hits, usage="public_citation", lifecycle=lc)
        assert kept == []
        assert report["dropped_items"][0]["document_id"] == "bm25-review-pending"


# ---------------------------------------------------------------- 对外文章链路

class _FakeRetriever:
    def __init__(self, hits):
        self._hits = hits
        self.collection = self

    def hybrid_retrieve(self, query, **kwargs):
        return [dict(h) for h in self._hits]

    def get(self, where=None, include=None):
        return {"documents": [], "metadatas": [], "ids": []}


class _FakeRoutedRetriever(_FakeRetriever):
    """模拟 KnowledgeRouter 调用的 retriever：可返回命中、空结果或抛错。"""

    def __init__(self, hits=None, error=None):
        super().__init__(hits or [])
        self.error = error

    def count(self):
        return 1

    def hybrid_retrieve(self, query, **kwargs):
        if self.error:
            raise self.error
        return [dict(h) for h in self._hits]

    def search(self, query, **kwargs):
        return self.hybrid_retrieve(query, **kwargs)


def _patch_routed_retriever(monkeypatch, fake):
    import services.knowledge_router as kr
    import services.retrieval_service as rs

    monkeypatch.setattr(rs, "retriever", fake)
    monkeypatch.setattr(kr, "retriever", fake)


class TestArticleChain:
    def test_low_tier_card_excluded_from_article(self, monkeypatch):
        import vector.retriever as vr
        from pipeline_v32 import retrieve_from_kb

        monkeypatch.setattr(
            vr,
            "retriever",
            _FakeRetriever([
                _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                     metadata={"source": "中国居民膳食指南2022", "card_id": "a1",
                               "review_status": "approved",
                               "provenance_type": "official_primary"}),
                _hit(_id="c1", _collection="kb_food", content="LOW_TIER_MARKER",
                     metadata={"source": "食物GI值表（整理）", "card_id": "c1"}),
            ]),
        )
        diag = {}
        cards = retrieve_from_kb("食盐", "普通人", diagnostics=diag)
        assert [c["card_id"] for c in cards] == ["a1"]
        assert "LOW_TIER_MARKER" not in json.dumps(cards, ensure_ascii=False)
        assert diag["governance"]["final"]["dropped"] == 1
        assert diag["status"] == rc.STATUS_OK

    def test_all_blocked_is_governance_blocked_not_no_knowledge(self, monkeypatch):
        import vector.retriever as vr
        from pipeline_v32 import retrieve_from_kb

        monkeypatch.setattr(
            vr,
            "retriever",
            _FakeRetriever([
                _hit(_id="c1", _collection="kb_food", content="GI 表",
                     metadata={"source": "食物GI值表（整理）", "card_id": "c1"}),
            ]),
        )
        diag = {}
        cards = retrieve_from_kb("GI", "普通人", diagnostics=diag)
        assert cards == []
        assert diag["status"] == rc.STATUS_GOVERNANCE_BLOCKED

    def test_forged_metadata_card_excluded_from_article(self, monkeypatch):
        """文章链路反例：卡片伪造 A 级与 public_citation 仍进不了稿件证据。"""
        import vector.retriever as vr
        from pipeline_v32 import retrieve_from_kb

        monkeypatch.setattr(
            vr,
            "retriever",
            _FakeRetriever([
                _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                     metadata={"source": "中国居民膳食指南2022", "card_id": "a1",
                               "review_status": "approved",
                               "provenance_type": "official_primary"}),
                _hit(_id="forged", _collection="kb_food", content="FORGED_ARTICLE_MARKER",
                     metadata={"source": "食物GI值表（整理）", "card_id": "forged",
                               "source_tier": "A_official",
                               "allowed_usages": ["public_citation", "numeric_basis"]}),
            ]),
        )
        diag = {}
        cards = retrieve_from_kb("食盐", "普通人", diagnostics=diag)
        assert [c["card_id"] for c in cards] == ["a1"]
        assert "FORGED_ARTICLE_MARKER" not in json.dumps(cards, ensure_ascii=False)
        assert diag["governance"]["final"]["dropped"] == 1

    def test_review_status_pending_card_excluded_from_article(self, monkeypatch):
        """母稿入口：只有 review_status=pending_review 的卡片也不能进入证据。"""
        import vector.retriever as vr
        from pipeline_v32 import retrieve_from_kb

        monkeypatch.setattr(
            vr,
            "retriever",
            _FakeRetriever([
                _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                     metadata={"source": "中国居民膳食指南2022", "card_id": "a1",
                               "review_status": "approved",
                               "provenance_type": "official_primary"}),
                _hit(_id="pending", _collection="kb_guide",
                     content="REVIEW_PENDING_ARTICLE_MARKER",
                     metadata={"source": "中国居民膳食指南2022", "card_id": "pending",
                               "review_status": "pending_review"}),
            ]),
        )
        diag = {}
        cards = retrieve_from_kb("食盐", "普通人", diagnostics=diag)
        assert [c["card_id"] for c in cards] == ["a1"]
        assert "REVIEW_PENDING_ARTICLE_MARKER" not in json.dumps(cards, ensure_ascii=False)
        assert diag["governance"]["final"]["dropped"] == 1


# ---------------------------------------------------------------- 咨询/API 出口

class TestConsultationEntry:
    def test_forged_metadata_cannot_enter_consultation(self, monkeypatch):
        """咨询链路反例：低等级卡伪造元数据后仍被 router 出口挡掉。"""
        import services.retrieval_service as rs

        forged = _hit(
            _id="forged", _collection="kb_food", content="FORGED_CONSULT_MARKER",
            metadata={"source": "食物GI值表（整理）", "source_tier": "A_official",
                      "allowed_usages": ["public_citation", "numeric_basis"]},
        )
        good = _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                    metadata={"source": "中国居民膳食指南2022",
                              "review_status": "approved",
                              "provenance_type": "official_primary"})
        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([good, forged]))

        diag = {}
        results = rs.retrieve_knowledge("食盐", usage="public_citation", diagnostics=diag)
        assert "FORGED_CONSULT_MARKER" not in json.dumps(results, ensure_ascii=False)
        assert diag["status"] == rc.STATUS_OK
        assert diag["router_governance"]["by_reason"]["usage_not_allowed"] >= 1

    def test_review_status_pending_cannot_enter_consultation(self, monkeypatch):
        """咨询入口：只有 review_status=pending_review 的记录也不能出现。"""
        import services.retrieval_service as rs

        pending = _hit(
            _id="pending", _collection="kb_guide",
            content="REVIEW_PENDING_CONSULT_MARKER",
            metadata={"source": "中国居民膳食指南2022",
                      "review_status": "pending_review"},
        )
        good = _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                    metadata={"source": "中国居民膳食指南2022",
                              "review_status": "approved",
                              "provenance_type": "official_primary"})
        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([good, pending]))

        diag = {}
        results = rs.retrieve_knowledge("食盐", usage="public_citation", diagnostics=diag)
        assert "REVIEW_PENDING_CONSULT_MARKER" not in json.dumps(results, ensure_ascii=False)
        assert diag["router_governance"]["by_reason"]["review_status_not_public"] >= 1

    def test_hybrid_kb_context_forged_metadata_blocked(self, monkeypatch):
        """orchestrator 实际使用的 hybrid_kb_context 出口同样挡住伪造元数据。"""
        import agent.retrieve_judge as rj
        import services.retrieval_service as rs

        forged = _hit(
            _id="forged", _collection="kb_food", content="FORGED_CONTEXT_MARKER",
            metadata={"source": "食物GI值表（整理）", "source_tier": "A_official",
                      "allowed_usages": ["public_citation", "numeric_basis"]},
        )
        good = _hit(_id="a1", _collection="kb_guide", content="食盐不超过5克",
                    metadata={"source": "中国居民膳食指南2022",
                              "review_status": "approved",
                              "provenance_type": "official_primary"})
        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([good, forged]))
        monkeypatch.setattr(rj.agent, "judge", lambda query: {"need_retrieve": True})

        diag = {}
        context, results = rs.hybrid_kb_context(
            "食盐", usage="public_citation", diagnostics=diag
        )
        assert "FORGED_CONTEXT_MARKER" not in context
        assert diag["status"] == rc.STATUS_OK
        assert diag["router_governance"]["by_reason"]["usage_not_allowed"] >= 1

    def test_router_status_no_matches(self, monkeypatch):
        import services.retrieval_service as rs

        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([]))
        diag = {}
        assert rs.retrieve_knowledge("完全不存在的问题", diagnostics=diag) == []
        assert diag["status"] == rc.STATUS_NO_MATCHES
        assert diag["degraded"] is False

    def test_router_status_failed_is_not_no_knowledge(self, monkeypatch):
        import services.retrieval_service as rs

        _patch_routed_retriever(
            monkeypatch, _FakeRoutedRetriever(error=RuntimeError("connection reset"))
        )
        diag = {}
        assert rs.retrieve_knowledge("食盐", diagnostics=diag) == []
        assert diag["status"] == rc.STATUS_FAILED
        assert diag["degraded"] is True
        assert diag["collection_errors"]

    def test_router_status_governance_blocked(self, monkeypatch):
        import services.retrieval_service as rs

        only_low = _hit(_id="c1", _collection="kb_food", content="GI 表",
                        metadata={"source": "食物GI值表（整理）"})
        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([only_low]))
        diag = {}
        assert rs.retrieve_knowledge("GI", usage="public_citation", diagnostics=diag) == []
        assert diag["status"] == rc.STATUS_GOVERNANCE_BLOCKED

    def test_router_status_not_routed(self, monkeypatch):
        import services.knowledge_router as kr

        _patch_routed_retriever(monkeypatch, _FakeRoutedRetriever([]))
        monkeypatch.setattr(
            kr.knowledge_router,
            "route",
            lambda query, agent=None: {
                "intent": "general", "crowd": None, "collections": [],
                "top_k": {}, "doc_level": None,
            },
        )
        diag = {}
        assert kr.knowledge_router.parallel_retrieve("x", diagnostics=diag) == []
        assert diag["status"] == rc.STATUS_NOT_ROUTED
        assert diag["degraded"] is True


# ---------------------------------------------------------------- 状态契约

class TestStatusContract:
    def test_unavailable_vs_failed(self):
        assert rc.classify_exception(ModuleNotFoundError("No module named 'chromadb'"))["status"] == rc.STATUS_UNAVAILABLE
        assert rc.classify_exception(RuntimeError("connection reset"))["status"] == rc.STATUS_FAILED

    def test_empty_corpus(self):
        assert rc.decide_status(raw_hits=0, kept_hits=0, attempted_collections=0,
                                empty_collections=3) == rc.STATUS_EMPTY_CORPUS

    def test_no_matches(self):
        assert rc.decide_status(raw_hits=0, kept_hits=0, attempted_collections=2) == rc.STATUS_NO_MATCHES

    def test_all_collections_failed(self):
        assert rc.decide_status(raw_hits=0, kept_hits=0, attempted_collections=2,
                                failed_collections=2) == rc.STATUS_FAILED

    def test_partial_failure(self):
        assert rc.decide_status(raw_hits=4, kept_hits=2, attempted_collections=3,
                                failed_collections=1) == rc.STATUS_PARTIAL_FAILURE

    def test_governance_blocked(self):
        assert rc.decide_status(raw_hits=3, kept_hits=0, attempted_collections=2) == rc.STATUS_GOVERNANCE_BLOCKED

    def test_upstream_unavailable_not_downgraded(self):
        assert rc.decide_status(raw_hits=0, kept_hits=0, attempted_collections=2,
                                upstream_status=rc.STATUS_UNAVAILABLE) == rc.STATUS_UNAVAILABLE

    def test_degraded_flag(self):
        assert rc.is_degraded(rc.STATUS_FAILED) is True
        assert rc.is_degraded(rc.STATUS_NO_MATCHES) is False


# ---------------------------------------------------------------- 评测可复跑

def _write_registry(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE source (
            source_id TEXT PRIMARY KEY, locator TEXT, review_status TEXT
        );
        CREATE TABLE alias (
            collection_name TEXT, document_id TEXT, chunk_id TEXT, role TEXT,
            review_status TEXT, source_id TEXT, metadata_json TEXT, original_document TEXT,
            PRIMARY KEY (collection_name, document_id, chunk_id)
        );
        """
    )
    conn.execute("INSERT INTO source VALUES ('s1','loc','approved')")
    rows = [
        ("kb_guide", "g1", "c1", "成人每天食盐不超过5克",
         {"source": "中国居民膳食指南2022", "provenance_type": "official_primary"}),
        ("kb_guide", "g2", "c2", "成人每天食盐不超过5克",
         {"source": "中国居民膳食指南2022", "provenance_type": "official_primary"}),
        ("kb_guide", "g3", "c3", "米饭的GI值约为83", {"source": "食物GI值表（整理）"}),
    ]
    for collection, doc_id, chunk, text, meta in rows:
        conn.execute(
            "INSERT INTO alias VALUES (?,?,?,'evidence','approved','s1',?,?)",
            (collection, doc_id, chunk, json.dumps(meta, ensure_ascii=False), text),
        )
    conn.commit()
    conn.close()


@pytest.fixture()
def eval_assets(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    _write_registry(registry)
    cases = {
        "schema": "knowledge-governance-eval-v1",
        "cases": [
            {"id": "core_salt", "scope": "core", "usage": "public_citation",
             "query": "成人每天食盐不超过多少克", "relevant_collection": "kb_guide",
             "relevant_ids": ["g1"]},
            {"id": "gov_gi", "scope": "governance", "usage": "public_citation",
             "query": "米饭的GI值", "expect": "no_forbidden_tier",
             "forbidden_tiers": ["C_secondary", "D_internal", "U_unclassified"]},
            {"id": "gov_retract", "scope": "governance", "usage": "public_citation",
             "query": "成人每天食盐不超过多少克", "expect": "target_absent",
             "target": {"collection": "kb_guide", "document_id": "g2"}},
            {"id": "gov_no_answer", "scope": "governance", "usage": "public_citation",
             "query": "zzzzzz", "expect": "no_hits"},
        ],
    }
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    fixture = {
        "schema": "knowledge-lifecycle-v1",
        "events": [{
            "event": "retract",
            "target": {"collection": "kb_guide", "document_id": "g2"},
            "actor": "eval-fixture",
            "reason": "固定评测：验证撤回后不再命中",
            "at": "2026-11-14T00:00:00+08:00",
        }],
    }
    lifecycle_path = tmp_path / "lifecycle.json"
    lifecycle_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    return registry, cases_path, lifecycle_path


class TestEvalHarness:
    def test_real_dataset_shape_is_fixed(self):
        dataset = os.path.join(ROOT, "knowledge", "eval", "knowledge-governance-v1.json")
        with open(dataset, encoding="utf-8") as f:
            data = json.load(f)
        ids = [c["id"] for c in data["cases"]]
        assert len(ids) == len(set(ids)), "评测集 id 必须唯一"
        core = [c for c in data["cases"] if c.get("scope") == "core"]
        gov = [c for c in data["cases"] if c.get("scope") == "governance"]
        assert len(core) >= 15 and len(gov) >= 3
        assert all(c.get("relevant_ids") for c in core)

    def test_holdout_dataset_is_separate_and_material_backed(self):
        path = os.path.join(
            ROOT, "knowledge", "eval", "knowledge-governance-holdout-v1.json"
        )
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["cases"]
        assert all(c.get("split") == "holdout" for c in data["cases"])
        core = [c for c in data["cases"] if c.get("scope") == "core"]
        assert all(c.get("relevant_ids") and c.get("relevant_collection") for c in core)
        baseline = os.path.join(
            ROOT, "knowledge", "eval", "knowledge-governance-holdout-baseline-v1.json"
        )
        with open(baseline, encoding="utf-8") as f:
            base = json.load(f)
        assert base["dataset_sha256"] == hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def test_eval_is_deterministic(self, eval_assets):
        registry, cases, lifecycle = eval_assets
        a = evaluate(registry=registry, cases_path=cases, lifecycle_path=lifecycle)
        b = evaluate(registry=registry, cases_path=cases, lifecycle_path=lifecycle)
        assert a["modes"] == b["modes"]
        assert a["dataset_sha256"] == b["dataset_sha256"]

    def test_gating_removes_low_tier_and_retracted(self, eval_assets):
        registry, cases, lifecycle = eval_assets
        report = evaluate(registry=registry, cases_path=cases, lifecycle_path=lifecycle)

        ungated = report["modes"]["ungated_preview"]
        gated = report["modes"]["public_citation_gated"]
        retracted = report["modes"]["public_citation_gated_retracted"]

        assert ungated["governance"]["forbidden_case_pass_rate"] == 0.0
        assert gated["governance"]["forbidden_case_pass_rate"] == 1.0
        assert gated["governance"]["target_case_pass_rate"] == 0.0
        assert retracted["governance"]["target_case_pass_rate"] == 1.0
        assert retracted["governance"]["retraction_leak_rate_at_5"] == 0.0
        assert gated["governance"]["no_answer_case_pass_rate"] == 1.0

    def test_baseline_comparison_detects_dataset_change(self, tmp_path):
        report = {"dataset_sha256": "abc", "modes": {}}
        baseline = {"dataset_sha256": "old", "modes": {}}
        path = tmp_path / "baseline.json"
        path.write_text(json.dumps(baseline), encoding="utf-8")
        assert compare_baseline(report, path)["status"] == "dataset_changed"

    def test_baseline_comparison_reports_deltas(self, tmp_path):
        report = {
            "dataset_sha256": "same",
            "modes": {
                "ungated_preview": {
                    "core": {"cases": 2, "hit_at_5": 1.0, "mrr_at_5": 0.9},
                    "governance": {"cases": 1, "policy_leak_rate_at_5": 0.0,
                                   "forbidden_case_pass_rate": 0.0,
                                   "retraction_leak_rate_at_5": 0.0,
                                   "target_case_pass_rate": 0.0},
                }
            },
        }
        baseline = {"dataset_sha256": "same", "modes": {
            "ungated_preview": {
                "core": {"cases": 2, "hit_at_5": 0.5, "mrr_at_5": 0.4},
                "governance": {"cases": 1, "policy_leak_rate_at_5": 0.0,
                               "forbidden_case_pass_rate": 0.0,
                               "retraction_leak_rate_at_5": 0.0,
                               "target_case_pass_rate": 0.0},
            }
        }}
        path = tmp_path / "baseline.json"
        path.write_text(json.dumps(baseline), encoding="utf-8")
        result = compare_baseline(report, path)
        assert result["status"] == "ok"
        assert result["deltas"]["ungated_preview"]["core.hit_at_5"] == 0.5
        assert _stable_metrics(report)["ungated_preview"]["core"]["mrr_at_5"] == 0.9
