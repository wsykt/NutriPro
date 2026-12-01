# -*- coding: utf-8 -*-
"""端到端 deadline 预算（Runtime Budget）。

解决什么问题
------------
改造前，一次 AI 请求的各阶段**各自设超时**，彼此不知道对方花了多久：

===========================  ==========================
位置                          超时
===========================  ==========================
云端 LLM（``LLM_TIMEOUT``）    30s
本地模型（``OLLAMA_TIMEOUT``） 300s
向量检索                      无显式上限
===========================  ==========================

最坏情况下这些超时会**叠加**：云端等 30s 超时 → 本地再等 300s → 用户对着转圈
等 5 分半。而前端的等待阈值远小于此，于是请求早已被用户放弃，后端却还在跑完整条链路。

现在改为**一条总预算**：

::

    请求进入（REQUEST_DEADLINE_SECONDS = 25s）
      ├─ 检索    ≤ STAGE_DEADLINE_RETRIEVAL 且 ≤ 剩余
      ├─ 云端    ≤ STAGE_DEADLINE_CLOUD     且 ≤ 剩余
      ├─ 本地兜底 ≤ STAGE_DEADLINE_LOCAL     且 ≤ 剩余
      └─ 护栏    ≤ STAGE_DEADLINE_GUARD     且 ≤ 剩余

任一级超时**直接进下一级降级，不再重试** —— 快速失败优于让用户干等。

设计要点
--------
1. **无预算时行为完全不变**：``clamp_timeout`` 在上下文缺失时返回原值。
   这让本模块可以零风险接入，也不影响离线评测与单测。
2. **单点钳制**：接入点选在 ``llm/router.py`` —— 所有模型调用都经过那里，
   改一处即覆盖 ``mode_router`` / ``routers/chat.py`` 的全部调用。
3. **请求级隔离**：用 ``contextvars`` 承载，并发请求互不影响。
"""

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Dict, Optional

logger = logging.getLogger(__name__)

# 即使剩余预算已耗尽，也留一点余量给"最后一搏"，
# 避免超时被钳到 0 导致底层库把 timeout=0 解释为"非阻塞"而行为异常。
_MIN_TIMEOUT_S = 0.5

# 请求级预算（contextvars：并发安全）
_current_budget: ContextVar[Optional["DeadlineBudget"]] = ContextVar(
    "current_deadline_budget", default=None
)


@dataclass
class DeadlineBudget:
    """一次请求的时间预算。"""

    total_s: float
    stage_caps: Dict[str, float] = field(default_factory=dict)
    started_at: float = field(default_factory=time.monotonic)

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def remaining(self) -> float:
        """剩余预算（秒）。可能为负，表示已超支。"""
        return self.total_s - self.elapsed()

    def expired(self) -> bool:
        return self.remaining() <= 0

    def stage_timeout(self, stage: str, default: float) -> float:
        """计算某阶段可用的超时：``min(该阶段上限, 剩余预算, 调用方默认值)``。

        三重取小的含义：
        - 该阶段上限 —— 防止单一阶段吃光整条预算；
        - 剩余预算 —— 保证端到端不超总预算（本模块存在的根本目的）；
        - 调用方默认值 —— 尊重调用方的显式意图（如高性能模式放宽）。
        """
        remaining = self.remaining()
        if remaining <= 0:
            return _MIN_TIMEOUT_S
        cap = self.stage_caps.get(stage)
        candidates = [remaining, float(default)]
        if cap is not None:
            candidates.append(float(cap))
        return max(_MIN_TIMEOUT_S, min(candidates))

    def to_dict(self) -> Dict[str, float]:
        return {
            "total_s": round(self.total_s, 3),
            "elapsed_s": round(self.elapsed(), 3),
            "remaining_s": round(self.remaining(), 3),
        }


def _stage_caps_from_settings() -> Dict[str, float]:
    """从配置读取各阶段上限。配置缺失时返回空表（退化为"只看剩余预算"）。"""
    try:
        from config.settings import settings
        return {
            "retrieval": float(getattr(settings, "STAGE_DEADLINE_RETRIEVAL", 3)),
            "cloud": float(getattr(settings, "STAGE_DEADLINE_CLOUD", 20)),
            "local": float(getattr(settings, "STAGE_DEADLINE_LOCAL", 12)),
            "guard": float(getattr(settings, "STAGE_DEADLINE_GUARD", 2)),
        }
    except Exception:  # pragma: no cover - 配置不可用时退化为无阶段上限
        return {}


def start_deadline(total_s: Optional[float] = None) -> Optional[DeadlineBudget]:
    """为当前请求开启预算；返回预算对象（配置为 0 或负时返回 None，表示不限时）。"""
    if total_s is None:
        try:
            from config.settings import settings
            total_s = float(getattr(settings, "REQUEST_DEADLINE_SECONDS", 25))
        except Exception:  # pragma: no cover
            total_s = 25.0
    if not total_s or total_s <= 0:
        _current_budget.set(None)
        return None
    budget = DeadlineBudget(total_s=float(total_s), stage_caps=_stage_caps_from_settings())
    _current_budget.set(budget)
    return budget


def end_deadline() -> None:
    """清除当前请求的预算（避免上下文泄漏到复用线程的下一个请求）。"""
    _current_budget.set(None)


def current_deadline() -> Optional[DeadlineBudget]:
    return _current_budget.get()


def remaining_seconds() -> Optional[float]:
    """剩余预算；无预算时返回 None（调用方据此判断"是否在受控链路中"）。"""
    budget = _current_budget.get()
    return None if budget is None else budget.remaining()


def deadline_expired() -> bool:
    """当前是否已超预算。无预算时恒为 False（不限制）。"""
    budget = _current_budget.get()
    return bool(budget and budget.expired())


def clamp_timeout(stage: str, default: float) -> float:
    """**接入点**：把某阶段的超时钳制到剩余预算内。

    无预算上下文时**原样返回 default** —— 因此本函数可以安全地加在
    任何调用路径上，不会改变离线评测、单测、或未开启预算时的行为。
    """
    budget = _current_budget.get()
    if budget is None:
        return float(default)
    return budget.stage_timeout(stage, default)
