# -*- coding: utf-8 -*-
"""P03：WRITE 工具的性质判定（产物落盘 vs 业务发布）。

直接用校验器的纯函数与 Report，不读真实注册表、不触碰数据库。
"""

from __future__ import annotations

from agent.team.validate_agent_registry import Report, _check_write_effect


def _agent(*, required=None, declared=None):
    gate = {}
    if required is not None:
        gate["required"] = required
    if declared is not None:
        gate["write_effect"] = declared
    return {"human_gate": gate} if gate else {}


def _tool(*, effect=None, evidence=None):
    tool = {"tool_id": "mother_draft_generate", "access": "WRITE"}
    if effect is not None:
        tool["effect"] = effect
    if evidence is not None:
        tool["effect_evidence"] = evidence
    return tool


def test_artifact_with_evidence_is_registered_not_warned():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="artifact", evidence="只写 checkpoint"),
        "built", _agent(required=False, declared="artifact"), report)

    assert not report.errors
    assert not report.warnings
    assert len(report.registered) == 1
    assert "产物落盘" in report.registered[0]["message"]


def test_artifact_without_evidence_is_error():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="artifact", evidence="  "),
        "built", _agent(required=False, declared="artifact"), report)

    assert len(report.errors) == 1
    assert not report.warnings


def test_publication_requires_human_gate():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="publication", evidence="发到正式站"),
        "built", _agent(required=False, declared="publication"), report)

    assert len(report.errors) == 1
    assert "human_gate.required=true" in report.errors[0]["message"]


def test_publication_with_gate_is_registered():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="publication", evidence="发到正式站"),
        "built", _agent(required=True, declared="publication"), report)

    assert not report.errors
    assert not report.warnings
    assert len(report.registered) == 1


def test_undeclared_write_keeps_warning():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(), "built", _agent(), report)

    assert not report.errors
    assert len(report.warnings) == 1
    assert "未声明" in report.warnings[0]["message"]


def test_invalid_effect_is_error():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="maybe"), "built", _agent(), report)

    assert len(report.errors) == 1


def test_conflicting_declarations_are_error():
    report = Report()
    _check_write_effect(
        "content.writing", _tool(effect="artifact", evidence="只写 checkpoint"),
        "built", _agent(required=False, declared="publication"), report)

    assert len(report.errors) == 1
    assert "不一致" in report.errors[0]["message"]
