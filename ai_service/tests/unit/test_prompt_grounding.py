# -*- coding: utf-8 -*-
"""数值 grounding 约束的守护测试。

背景（2026-10-18 审计）
--------------------------------------------------------------------------
`AgentOrchestrator._build_messages` 原本只要求"基于上述数据给出具体建议"，
**没有约束数值来源**。后果：用户问"藕的热量是多少"时，即使知识库已给出
修正值 47kcal，模型也可能凭训练记忆答"约 73kcal"——前几轮的数据修复成果
到用户眼前这一步就断了。

所以 prompt 里必须有一条明确的 grounding 约束。这个测试防止它被删掉。

实现细节：用 ``__new__`` 绕过 ``__init__``，避免触发注册表/LLM 初始化
（本项目踩过单例被 patch 污染的坑，见 MEMORY.md）。
"""

import os
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.orchestrator import AgentOrchestrator  # noqa: E402


def _build_system_prompt(kb_context: str = "") -> str:
    """拿到 _build_messages 产出的 system prompt。"""
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    msgs = orch._build_messages(
        context="【健康档案】", kb_context=kb_context, nlu_context="",
        context_messages=[], message="藕的热量是多少？",
    )
    assert msgs and msgs[0]["role"] == "system"
    return msgs[0]["content"]


class TestGroundingConstraint:
    def test_prompt_requires_citing_provided_values(self):
        """核心：必须要求"使用资料中的数值"。"""
        sp = _build_system_prompt()
        assert "必须使用" in sp, "缺少数值来源约束"
        assert "资料" in sp

    def test_constraint_covers_macro_nutrients(self):
        """约束要覆盖热量与三大宏量（用户最常问的数值）。"""
        sp = _build_system_prompt()
        for kw in ("热量", "蛋白质", "碳水化合物", "脂肪"):
            assert kw in sp, f"约束未覆盖 {kw}"

    def test_constraint_present_even_without_kb(self):
        """★ 没有检索到知识库时约束也要在——否则模型更容易凭记忆答。"""
        sp = _build_system_prompt(kb_context="")
        assert "必须使用" in sp

    def test_constraint_present_with_kb(self):
        sp = _build_system_prompt(
            kb_context="【食物成分】藕：每100克含能量47千卡。")
        assert "必须使用" in sp

    def test_original_requirements_kept(self):
        """原有 3 条输出要求不能被替换掉。"""
        sp = _build_system_prompt()
        assert "不提供疾病诊断" in sp
        assert "条理清晰" in sp

    def test_forbids_presenting_memory_as_authority(self):
        """明确禁止"把记忆中的数值当作权威数据"。"""
        sp = _build_system_prompt()
        assert "记忆" in sp
