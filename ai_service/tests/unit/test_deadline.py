# -*- coding: utf-8 -*-
"""端到端 deadline 预算（runtime/deadline.py）单测。

最关键的一条不变量：**无预算上下文时行为必须完全不变**。
否则本模块无法安全接入既有链路（离线评测、单测、直接调用都会受影响）。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from runtime.deadline import (  # noqa: E402
    DeadlineBudget,
    clamp_timeout,
    current_deadline,
    deadline_expired,
    end_deadline,
    remaining_seconds,
    start_deadline,
)


@pytest.fixture(autouse=True)
def _clean_deadline():
    end_deadline()
    yield
    end_deadline()


# ----------------------------------------------------------------------
# 退化为原行为（接入安全的前提）
# ----------------------------------------------------------------------

def test_clamp_timeout_without_budget_returns_default():
    """没有预算上下文时必须原样返回 —— 这是可以零风险接入的基础。"""
    assert clamp_timeout("cloud", 30) == 30
    assert clamp_timeout("local", 300) == 300.0


def test_remaining_seconds_none_without_budget():
    assert remaining_seconds() is None
    assert current_deadline() is None
    assert deadline_expired() is False


def test_start_deadline_zero_disables_budget():
    """总预算配 0 表示不限时，此时钳制也应退化为原值。"""
    assert start_deadline(0) is None
    assert clamp_timeout("cloud", 30) == 30


# ----------------------------------------------------------------------
# 预算语义
# ----------------------------------------------------------------------

def test_budget_counts_down():
    start_deadline(10)
    first = remaining_seconds()
    time.sleep(0.05)
    second = remaining_seconds()
    assert first > second
    assert not deadline_expired()


def test_stage_timeout_takes_min_of_cap_remaining_and_default():
    """三重取小：阶段上限 / 剩余预算 / 调用方默认值。"""
    budget = DeadlineBudget(total_s=100, stage_caps={"cloud": 8})
    # 默认 30，阶段上限 8，剩余 100 → 取 8
    assert budget.stage_timeout("cloud", 30) == 8
    # 默认 5 更小 → 尊重调用方意图
    assert budget.stage_timeout("cloud", 5) == 5
    # 未知阶段无上限 → 取剩余
    assert budget.stage_timeout("unknown", 999) == pytest.approx(100, abs=1)


def test_total_budget_dominates_stage_cap():
    """剩余预算才是硬约束：阶段上限再大也不能超过总预算。"""
    budget = DeadlineBudget(total_s=3, stage_caps={"local": 300})
    assert budget.stage_timeout("local", 300) == pytest.approx(3, abs=0.1)


def test_expired_budget_returns_min_floor_not_zero():
    """预算耗尽后应返回一个极小的正数，而不是 0。

    timeout=0 会被部分 HTTP 库解释为"非阻塞"或直接抛参数错误，
    行为不可预期；给一个小正值既能快速失败，又保持语义明确。
    """
    budget = DeadlineBudget(total_s=0.01, stage_caps={})
    time.sleep(0.05)
    assert budget.expired() is True
    assert budget.stage_timeout("cloud", 30) == 0.5


def test_clamp_timeout_uses_active_budget():
    start_deadline(5)
    clamped = clamp_timeout("cloud", 30)
    assert clamped <= 5
    # 阶段上限（默认配置 20s）与剩余 5s 取小 → 5s 附近
    assert clamped == pytest.approx(5, abs=0.2)


def test_local_stage_capped_by_settings():
    """本地模型名义 300s，但在预算下应被压到阶段上限内。

    上限值从 12 调到 30 是**实测驱动**的：本地 7B 生成一段完整 QA 回答
    需要 15~25s，12s 的 cap 让每次本地调用都被掐断在超时上，
    LLM 阶段持续失败退兜底 —— 预算系统在主动制造失败。
    （详见 settings.py 里 STAGE_DEADLINE_LOCAL 的注释。）
    """
    start_deadline(60)
    # STAGE_DEADLINE_LOCAL 默认 30
    assert clamp_timeout("local", 300) <= 30.5


def test_end_deadline_clears_context():
    start_deadline(10)
    assert current_deadline() is not None
    end_deadline()
    assert current_deadline() is None
    assert clamp_timeout("cloud", 30) == 30


def test_to_dict_shape():
    budget = DeadlineBudget(total_s=10)
    payload = budget.to_dict()
    assert set(payload) == {"total_s", "elapsed_s", "remaining_s"}
    assert payload["total_s"] == 10
