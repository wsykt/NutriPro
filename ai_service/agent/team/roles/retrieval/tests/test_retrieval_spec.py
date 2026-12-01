# -*- coding: utf-8 -*-
"""检索组配置的结构/权限/预算/工具白名单校验。"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[4]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.contracts import AccessAction  # noqa: E402
from agent.team.roles.retrieval import spec as retrieval_spec  # noqa: E402

EXPECTED_BUDGETS = {
    "consult": (8000, 1),
    "research": (24000, 4),
    "knowledge": (12000, 2),
}


def test_all_roles_validate_clean():
    report = retrieval_spec.validate_all()
    assert report["ok"] is True, report
    assert set(report["roles"]) == set(retrieval_spec.ROLE_ORDER)


def test_roles_are_exactly_the_retrieval_line():
    # docs/264 §16.2/§16.8/§16.9：咨询、证据研究、知识资产
    assert retrieval_spec.list_roles() == ["consult", "research", "knowledge"]


def test_every_role_is_read_only_with_pinned_budget():
    for role in retrieval_spec.list_roles():
        spec = retrieval_spec.load_spec(role)
        assert spec.action == AccessAction.READ
        assert (spec.budget.max_tokens, spec.budget.max_calls) == EXPECTED_BUDGETS[role]
        assert spec.on_failure in ("stop", "handoff")
        assert spec.department == "retrieval"


def test_tool_targets_are_real_modules_and_callables():
    for role in retrieval_spec.list_roles():
        spec = retrieval_spec.load_spec(role)
        assert len(spec.tools) >= 3, f"{role} 工具太少，无法覆盖其职责"
        for tool in spec.tools:
            module_name, _, attr = tool.target.rpartition(".")
            module = __import__(module_name, fromlist=[attr])
            assert callable(getattr(module, attr)), tool.target
            assert tool.purpose in retrieval_spec.ALLOWED_PURPOSES
            assert tool.mode == "read"


def test_adapter_entry_is_importable_and_callable():
    for role in retrieval_spec.list_roles():
        spec = retrieval_spec.load_spec(role)
        module = __import__(spec.adapter_module, fromlist=[spec.adapter_entry])
        assert callable(getattr(module, spec.adapter_entry))


def test_write_action_is_rejected():
    spec = retrieval_spec.load_spec("consult")
    broken = dataclasses.replace(spec, action=AccessAction.WRITE)
    problems = retrieval_spec.validate_spec(broken)
    assert any("只读岗位" in item for item in problems), problems


def test_unknown_tool_target_is_reported():
    spec = retrieval_spec.load_spec("research")
    fake_tool = retrieval_spec.ToolBinding(
        tool_id="ghost", purpose="source_artifact_read",
        target="services.not_a_real_module.not_a_function")
    problems = retrieval_spec.validate_spec(dataclasses.replace(spec, tools=[fake_tool]))
    assert any("无法 import" in item for item in problems), problems


def test_unknown_purpose_and_write_mode_are_reported():
    spec = retrieval_spec.load_spec("knowledge")
    tool = spec.tools[0]
    bad_purpose = dataclasses.replace(tool, purpose="sql_write")
    bad_mode = dataclasses.replace(tool, mode="write")
    for broken_tool in (bad_purpose, bad_mode):
        problems = retrieval_spec.validate_spec(dataclasses.replace(spec, tools=[broken_tool]))
        assert problems, broken_tool


def test_unknown_role_id_cannot_be_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(retrieval_spec, "CONFIG_DIR", tmp_path)
    (tmp_path / "ghost.json").write_text("{}", encoding="utf-8")
    with pytest.raises(retrieval_spec.AgentSpecError):
        retrieval_spec.load_spec("ghost")
