# -*- coding: utf-8 -*-
"""档案更正持久化闭环测试（docs/228）。

覆盖四件事：
1. 只有"用户本轮明确陈述 + 非过去/假设 + 未单位换算"才写；
2. 没有陈述时一次 HTTP 都不会发；
3. 写库失败不抛错，降级信息可读；
4. 第一轮更正落库后，第二轮新快照读到的是新值（闭环）。
"""

import pytest

from context.profile_persistence import (
    build_turn_ref,
    persist_user_corrections,
    select_persistable,
)
from context.trust import apply_user_corrections


def _applied(message, snapshot=None):
    """模拟一轮对话：返回 apply_user_corrections 的更正记录。"""
    _, corrections = apply_user_corrections(
        snapshot if snapshot is not None else {"profile": {"weight": 70}}, message)
    return corrections


def test_no_statement_sends_nothing(monkeypatch):
    calls = []

    def fake_invoke(spec, payload, **kwargs):
        calls.append((spec, payload))
        return {}

    import connectors.client as client

    monkeypatch.setattr(client, "invoke", fake_invoke)

    result = persist_user_corrections(7, [], message="今天中午吃什么")

    assert result["status"] == "skipped"
    assert result["reason"] == "no_persistable_correction"
    assert calls == []


def test_explicit_weight_correction_is_written_with_source_and_turn(monkeypatch):
    calls = []

    def fake_invoke(spec, payload, **kwargs):
        calls.append(payload)
        return {"changed": [{"field": "weight_kg", "old": "70", "new": "62"}],
                "rejected": [], "unchanged": [], "deduplicated": []}

    import connectors.client as client

    monkeypatch.setattr(client, "invoke", fake_invoke)

    corrections = _applied("我体重改成62kg了")
    assert corrections and corrections[0]["persistable"] is True
    assert corrections[0]["converted"] is False

    result = persist_user_corrections(
        7, corrections, message="我体重改成62kg了",
        conversation_id="conv-1", trace_id="trace-1")

    assert result["status"] == "written"
    assert result["written"] == 1
    assert result["degraded"] is False
    assert len(calls) == 1

    payload = calls[0]
    assert payload["userId"] == 7
    assert payload["actorId"] == 7
    assert payload["corrections"] == [{"field": "weight_kg", "value": 62.0}]
    assert payload["sourceText"] == "我体重改成62kg了"
    assert payload["conversationId"] == "conv-1"
    assert payload["turnRef"] == "conv-1#trace-1"


def test_plain_current_statement_is_written(monkeypatch):
    """不要求"改"字："我体重62kg"也是对当前事实的明确陈述。"""
    calls = []
    import connectors.client as client

    monkeypatch.setattr(client, "invoke",
                        lambda spec, payload, **kwargs: calls.append(payload) or {
                            "changed": payload["corrections"], "rejected": [],
                            "unchanged": [], "deduplicated": []})

    corrections = _applied("我体重62kg", {"profile": {"weight": 70}})
    result = persist_user_corrections(
        7, corrections, message="我体重62kg", conversation_id="conv-1")

    assert result["status"] == "written"
    assert calls[0]["corrections"] == [{"field": "weight_kg", "value": 62.0}]


def test_unit_converted_value_is_never_written(monkeypatch):
    calls = []
    import connectors.client as client

    monkeypatch.setattr(client, "invoke",
                        lambda spec, payload, **kwargs: calls.append(payload) or {})

    corrections = _applied("我体重改成124斤了")
    assert corrections and corrections[0]["converted"] is True
    assert select_persistable(corrections) == []

    result = persist_user_corrections(
        7, corrections, message="我体重改成124斤了", conversation_id="conv-1")

    assert result["status"] == "skipped"
    assert calls == []


def test_historical_or_approximate_statement_is_not_persistable():
    past = _applied("我体重70kg的时候总是很累", {"profile": {"weight": 65}})
    assert past and past[0]["persistable"] is False

    approx = _applied("我体重62kg左右", {"profile": {"weight": 70}})
    assert approx and approx[0]["persistable"] is False

    assert select_persistable(past) == []
    assert select_persistable(approx) == []


def test_write_failure_degrades_without_raising(monkeypatch):
    import connectors.client as client

    def boom(spec, payload, **kwargs):
        raise ConnectionError("backend down")

    monkeypatch.setattr(client, "invoke", boom)

    result = persist_user_corrections(
        7, _applied("我体重改成62kg了"), message="我体重改成62kg了",
        conversation_id="conv-1", trace_id="trace-1")

    assert result["status"] == "failed"
    assert result["degraded"] is True
    assert result["written"] == 0
    assert "backend down" in result["error"]


def test_round_trip_second_session_reads_new_value(monkeypatch):
    """第一轮更正 → 落库 → 第二轮新快照读到新值。"""
    store = {"profile": {"weight": 70}}

    def fake_invoke(spec, payload, **kwargs):
        assert spec.name == "profile_correction"
        for item in payload["corrections"]:
            store["profile"]["weight"] = item["value"]
        return {"changed": payload["corrections"], "rejected": [],
                "unchanged": [], "deduplicated": []}

    import connectors.client as client

    monkeypatch.setattr(client, "invoke", fake_invoke)

    # 第一轮：档案旧值 70，用户说改成 62
    corrections = _applied("我体重改成62kg了", {"profile": {"weight": 70}})
    first = persist_user_corrections(
        7, corrections, message="我体重改成62kg了",
        conversation_id="conv-1", trace_id="trace-1")
    assert first["status"] == "written"

    # 第二轮新会话：后端按落库后的档案重新下发快照
    snapshot2 = {"profile": dict(store["profile"])}
    corrected2, applied2 = apply_user_corrections(snapshot2, "帮我算一下今天的热量")

    assert corrected2["profile"]["weight"] == 62.0
    assert applied2 == []


def test_build_turn_ref_is_stable_and_bounded():
    ref = build_turn_ref("conv-1", "trace-1")
    assert ref == "conv-1#trace-1"
    assert build_turn_ref("", "").startswith("adhoc#")
    assert len(build_turn_ref("x" * 200, "y" * 200)) <= 96


def test_trace_fields_are_registered():
    """trace 白名单/列类型/建表语句三处一致，否则观测字段会被静默丢弃。"""
    from observability import trace

    fields = (
        "profile_correction_status",
        "profile_correction_written",
        "profile_correction_turn",
        "profile_correction_degraded",
    )
    for field in fields:
        assert field in trace._FIELDS
        assert field in trace._COLUMN_TYPES
        assert field in trace._SCHEMA
