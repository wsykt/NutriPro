# -*- coding: utf-8 -*-
"""A 层 few-shot 注入测试：``mode_router._inject_fewshot`` + 收口 ``recall_for_injection``。

⚠️ 这组测试的初版 4/5 是坏的：mock 打在 ``services.mode_router.build_library``，
而实现用的是函数内 ``from flywheel import build_library``（局部导入）。
**patch 的目标必须与"名字实际被查找的位置"一致**，否则 mock 静默不生效：
- 局部导入 ``from flywheel import build_library`` → 查找点 ``flywheel.build_library``
- 收口函数在 ``flywheel.fewshot`` 内调用模块级 ``build_library``
  → 查找点 ``flywheel.fewshot.build_library``

坏 mock 的后果比"没有测试"更糟：它先给出虚假的绿灯，再把真实缺陷藏起来
（本组测试修复时，真实实现恰好还漏写了 trace —— 见最后一个测试）。
"""

import pytest
from unittest.mock import MagicMock, patch

from config.settings import settings  # 真实单例；Settings 是类属性，用 monkeypatch 钉住


class TestInjectFewshot:
    """mode_router 层：只负责拼装与兜底，召回逻辑已被收口出去。"""

    def _make_router(self):
        """构造一个最小可用的 ModeRouter 实例（不调 __init__）"""
        from services.mode_router import ModeRouter
        return ModeRouter.__new__(ModeRouter)

    def test_block_prepends_to_system_content(self):
        """有召回块 → 块在前、原 system 在后，两者都保留。"""
        r = self._make_router()
        original = "你是专业的健康专家。"
        block = "【历史优质回答参考】\n（1）问：孕期饮酒\n答：应完全避免…"
        with patch("flywheel.recall_for_injection", return_value=block):
            result = r._inject_fewshot(original, "孕期可以喝红酒吗", "qa")
        assert block in result
        assert original in result
        assert result.index(block) < result.index(original), "参考块应拼在系统提示之前"

    def test_empty_block_returns_original(self):
        """库为空/开关关闭/无命中 → 收口函数返回空串 → 原样返回。"""
        r = self._make_router()
        original = "你是专业的健康专家。"
        with patch("flywheel.recall_for_injection", return_value=""):
            assert r._inject_fewshot(original, "问题", "qa") == original

    def test_recall_exception_returns_original(self):
        """召回异常 → 不崩，返回原 system_content（飞轮是增益，不是依赖）。"""
        r = self._make_router()
        original = "你是专业的健康专家。"
        with patch("flywheel.recall_for_injection",
                   side_effect=RuntimeError("simulated error")):
            assert r._inject_fewshot(original, "问题", "qa") == original

    def test_passes_question_and_func_type_through(self):
        """question / func_type 必须透传给收口函数 —— 否则召回用错类型会串样本。"""
        r = self._make_router()
        with patch("flywheel.recall_for_injection", return_value="") as mock_recall:
            r._inject_fewshot("sys", "孕期可以喝红酒吗", "qa")
        mock_recall.assert_called_once_with("孕期可以喝红酒吗", func_type="qa")


class TestRecallForInjection:
    """收口层：开关 / 空库 / 召回 / trace 留痕 / 异常兜底。"""

    def test_disabled_short_circuits_before_build(self, monkeypatch):
        """开关关闭 → 空串，且**不得触碰样本库**（零成本短路）。"""
        from flywheel.fewshot import recall_for_injection
        monkeypatch.setattr(settings, "FLYWHEEL_ENABLED", False)
        with patch("flywheel.fewshot.build_library") as mock_build:
            assert recall_for_injection("问题", func_type="qa") == ""
            mock_build.assert_not_called()

    def test_empty_library_returns_empty(self):
        """build_library 返回 None（库空）→ 空串。"""
        from flywheel.fewshot import recall_for_injection
        with patch("flywheel.fewshot.build_library", return_value=None):
            assert recall_for_injection("问题", func_type="qa") == ""

    def test_injects_block_and_writes_trace(self):
        """召回成功 → 返回块，且把 RecallReport 留痕写进 trace。

        这是本组测试存在的核心理由：初版实现漏写 trace，
        flywheel_* 指标对 A 层（生产主路径）的注入完全无感知。
        """
        from flywheel.fewshot import recall_for_injection
        lib = MagicMock()
        lib.size = 5
        report = MagicMock()
        report.injected = 2
        report.trace_fields.return_value = {
            "flywheel_fewshot_injected": 2, "flywheel_considered": 5,
        }
        lib.recall_block.return_value = ("【历史优质回答参考】…", report)
        with patch("flywheel.fewshot.build_library", return_value=lib), \
                patch("observability.add_trace_fields") as mock_add:
            out = recall_for_injection("问题", func_type="qa")
        assert out == "【历史优质回答参考】…"
        mock_add.assert_called_once_with(
            flywheel_fewshot_injected=2, flywheel_considered=5)

    def test_no_match_does_not_write_trace(self):
        """无命中（injected=0）→ 不写 trace（与既有 orchestrator 口径一致）。"""
        from flywheel.fewshot import recall_for_injection
        lib = MagicMock()
        lib.size = 5
        report = MagicMock()
        report.injected = 0
        lib.recall_block.return_value = ("", report)
        with patch("flywheel.fewshot.build_library", return_value=lib), \
                patch("observability.add_trace_fields") as mock_add:
            assert recall_for_injection("问题", func_type="qa") == ""
        mock_add.assert_not_called()

    def test_exception_returns_empty(self):
        """库/召回任何异常 → 空串，绝不抛出。"""
        from flywheel.fewshot import recall_for_injection
        with patch("flywheel.fewshot.build_library",
                   side_effect=RuntimeError("boom")):
            assert recall_for_injection("问题", func_type="qa") == ""

    def test_trace_write_failure_does_not_break_recall(self):
        """写 trace 失败不得影响召回结果本身（观测不得影响业务）。"""
        from flywheel.fewshot import recall_for_injection
        lib = MagicMock()
        lib.size = 5
        report = MagicMock()
        report.injected = 1
        report.trace_fields.return_value = {"flywheel_fewshot_injected": 1}
        lib.recall_block.return_value = ("BLOCK", report)
        with patch("flywheel.fewshot.build_library", return_value=lib), \
                patch("observability.add_trace_fields",
                      side_effect=RuntimeError("trace down")):
            assert recall_for_injection("问题", func_type="qa") == "BLOCK"


class TestCloudPathFewshot:
    """C 路径注入开关：C_fallback 注入（与 A 层同口径），C_direct（高性能）不注入。

    背景：_run_cloud 被两个调用点共用 —— 高性能直连（C_direct）与 A 校验失败
    后的生产回退（C_fallback）。二者诉求相反（速度 vs 口径一致），
    所以开关放在参数上、由调用方声明，而不是写死在 _run_cloud 里。
    """

    def _make_router(self):
        from services.mode_router import ModeRouter
        r = ModeRouter.__new__(ModeRouter)
        r._llm = MagicMock()
        r._llm.chat.return_value = "云端回答"
        return r

    def _call(self, r, **extra):
        with patch("services.mode_router.get_prompt", return_value="问题：{question}"), \
                patch.object(r, "_compute_user_derived_context", return_value=""), \
                patch.object(r, "_inject_fewshot",
                             return_value="BLOCK\n\nSYS") as mock_inject:
            out = r._run_cloud("qa", question="晚餐吃什么", user_id=1, **extra)
        messages = r._llm.chat.call_args[0][0]
        return out, messages, mock_inject

    def test_c_fallback_injects_fewshot(self):
        """默认（C_fallback）→ 注入，且 system message 用的是注入后的内容。"""
        r = self._make_router()
        out, messages, mock_inject = self._call(r)
        assert mock_inject.called, "C 回退路径必须注入 few-shot"
        assert messages[0]["content"] == "BLOCK\n\nSYS"

    def test_c_direct_skips_fewshot(self):
        """use_fewshot=False（高性能 C_direct）→ 不注入，system message 保持原文。"""
        r = self._make_router()
        out, messages, mock_inject = self._call(r, use_fewshot=False)
        assert not mock_inject.called, "高性能演示模式不得注入（速度/token 优先）"
        assert messages[0]["content"] == "你是专业的健康/营养/运动专家。严格按照要求输出。"

    def test_route_high_performance_declares_no_fewshot(self):
        """接线断言：route(high_performance=True) 必须以 use_fewshot=False 调 _run_cloud。

        单测 _run_cloud 只能证明"开关有效"，证明不了"调用点接对了" ——
        开关写对、调用点忘传，行为就是错的且无人察觉（本项目已有先例）。
        """
        r = self._make_router()
        with patch.object(r, "_run_cloud", return_value="X") as mock_cloud, \
                patch("services.mode_router.async_task_service"):
            r.route("qa", high_performance=True, question="q")
        assert mock_cloud.call_args.kwargs.get("use_fewshot") is False
