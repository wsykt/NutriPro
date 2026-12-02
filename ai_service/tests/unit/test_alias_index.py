# -*- coding: utf-8 -*-
from kb_forge.alias_index import (
    build_alias_documents,
    plan_merge,
    validate_alias_text,
)


def test_validate_rejects_numbers_not_in_source():
    r = validate_alias_text("菠菜每100克含铁2.7毫克", "菠菜每100克含铁 2.7 毫克")
    assert r["ok"], r
    bad = validate_alias_text("菠菜每100克含铁 99 毫克", "菠菜每100克含铁 2.7 毫克")
    assert not bad["ok"]
    assert any(x.startswith("numbers_not_in_source") for x in bad["reasons"])


def test_validate_rejects_query_copy():
    q = "高血压老人晚餐可以吃菠菜吗"
    r = validate_alias_text(q, "高血压老人晚餐可以吃菠菜吗？这是原文。", query=q)
    assert not r["ok"]
    assert "query_copied_verbatim" in r["reasons"]


def test_validate_rejects_overlap_and_empty():
    q = "高血压老人晚餐可以吃菠菜吗"
    r = validate_alias_text("高血压老人晚餐可以吃菠菜吗呀", "原文", query=q)
    assert not r["ok"]
    empty = validate_alias_text("", "原文")["reasons"]
    assert "empty_alias_text" in empty


def test_build_alias_documents_points_back_to_original():
    rows = [{"id": "doc-1", "collection": "kb_food",
             "text": "菠菜每100克含钙 66 毫克。", "metadata": {}}]
    out = build_alias_documents(rows, {
        "doc-1": {"alias_terms": ["菠菜", "赤根菜", "含钙 66 毫克"],
                  "alias_group": "spinach"}
    })
    assert out["accepted"] == 1 and out["rejected_count"] == 0
    doc = out["documents"][0]
    assert doc["metadata"]["_alias_target_collection"] == "kb_food"
    assert doc["metadata"]["_alias_target_id"] == "doc-1"
    assert doc["metadata"]["numeric_tokens"] == ["66"]


def test_plan_merge_requires_four_segments_and_eight_groups():
    ok = plan_merge(
        [{"name": f"seg{i}", "collection": f"kb_alias_{i}", "ids": [f"d{i}"]} for i in range(4)],
        [{"group": f"g{i}", "targets": [f"t{i}"]} for i in range(8)],
    )
    assert ok["ok"], ok["problems"]
    assert len(ok["rollback"]) >= 2
    bad = plan_merge([{"name": "seg", "collection": "kb_alias", "ids": []}], [])
    assert not bad["ok"]
    assert any("segment_count" in p for p in bad["problems"])
