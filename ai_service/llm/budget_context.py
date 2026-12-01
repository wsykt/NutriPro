# -*- coding: utf-8 -*-
"""模型出站预算上下文（把真实 HTTP 尝试挂到任务/链路/角色上）。

为什么需要这一层
----------------
``TaskBudgetLedger`` 只知道"某个任务预扣了一步"，而真正花钱的是
``LLMRouter`` 里的每一次**出站尝试**。两者之间原来没有任何绑定，
于是账本记的是"步骤"，不是"调用"（docs/267 的 7 次只落 2 步）。

这里用 ``contextvars`` 把"当前步骤"传给调用栈里的 LLMRouter：

- 执行器（runner）预扣步骤时由账本 ``bind_scope`` 写入；
- LLMRouter 在每次真正发 HTTP 之前读 ``current_scope()``；
- 读到 → 预扣本次尝试并把 usage 结算回同一条账；
- 读不到（普通聊天接口等无任务场景）→ 不写任务账本，日额度仍由
  ``TokenTracker`` 兜底。

并发安全：``contextvars`` 按线程/协程隔离，两个并行任务不会互相覆盖。
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Optional

# 每次尝试的 prompt token 估计：中文场景按 1 字符≈1 token 保守计，
# 图片按固定上限计（宁可多扣一点，也不要在上游计费后才发现超限）。
TOKENS_PER_IMAGE = 1200


@dataclass(frozen=True)
class AttemptScope:
    """一次步骤执行的作用域：真实出站调用按它归因。"""

    ledger: Any                 # TaskBudgetLedger（不做类型导入，避免循环依赖）
    task_id: str
    run_id: str
    step_id: str
    chain_id: Optional[str] = None
    account_group: str = "default"
    envelope_id: str = ""       # 步骤预扣单 id（排查用）


_SCOPE: ContextVar[Optional[AttemptScope]] = ContextVar(
    "llm_budget_scope", default=None)


def bind_scope(scope: AttemptScope) -> None:
    _SCOPE.set(scope)


def current_scope() -> Optional[AttemptScope]:
    return _SCOPE.get()


def clear_scope() -> None:
    _SCOPE.set(None)


def estimate_prompt_tokens(messages) -> int:
    """保守估算 prompt token（不含输出上限）。"""
    chars = 0
    images = 0
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else message
        if isinstance(content, str):
            chars += len(content)
            continue
        if isinstance(content, (list, tuple)):
            for part in content:
                if not isinstance(part, dict):
                    chars += len(str(part))
                    continue
                if part.get("type") in ("image_url", "input_image"):
                    images += 1
                else:
                    chars += len(str(part.get("text") or ""))
            continue
        if content:
            chars += len(str(content))
    return max(1, chars) + images * TOKENS_PER_IMAGE
