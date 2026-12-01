# -*- coding: utf-8 -*-
"""任务预算（T6 / 契约 C07）。

C07 的纠正
----------
我原来建议"统一 10 分钟 / 20 次调用"。42 号明确否了：

> 按任务配置多维上限，保留现有约束，**不统一 10 分钟/20 次**

理由很实在：写一篇长文的合理成本，和查一次食物热量完全不是一个量级。
统一阈值要么把短文卡死，要么让长文无节制烧钱。

所以这里：
- **按任务类型配置**，每种任务有自己的上限
- **多维**：时间、模型调用次数、token 数，任一超了就停
- **配置优先**：`settings` 里有值就用配置的，没有才用这里的默认值

为什么要有预算
--------------
长任务最怕的不是失败，是**停不下来**。一次死循环的模型调用能在几十分钟里
烧掉大量额度，而调用方还以为它在正常干活。
"""

import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from config.settings import settings


@dataclass
class Budget:
    """一个任务类型的预算上限。任一维度耗尽即中止。"""
    max_seconds: float
    max_model_calls: int
    max_tokens: int

    def describe(self) -> str:
        return (f"{int(self.max_seconds)}s / {self.max_model_calls} 次调用 / "
                f"{self.max_tokens} tokens")


# 默认预算（可按任务类型覆盖）。
# 数值是工程起点，不是成本结论 —— 上线后应按实际分布调整。
DEFAULT_BUDGETS: Dict[str, Budget] = {
    # 写一篇长文：多轮生成 + 校验，最贵
    "article_generate": Budget(max_seconds=600, max_model_calls=12, max_tokens=60000),
    # 单日饮食分析：一次结构化抽取即可
    "diet_analysis": Budget(max_seconds=90, max_model_calls=3, max_tokens=8000),
    # 菜谱推荐：检索 + 一次生成
    "recipe_recommend": Budget(max_seconds=120, max_model_calls=4, max_tokens=12000),
    # 知识入库：批量处理，时间长但单条调用少
    "knowledge_ingest": Budget(max_seconds=900, max_model_calls=20, max_tokens=50000),
    # 知衡多 Agent 业务链（角色任务由各自 spec 再收紧）。
    # 6 次调用来自 docs/264 §9.1「同一 chain 的 6 次硬上限」；
    # token 上限是兜底值（= 文章链三角色声明上限之和），真正的约束是调用次数。
    "team_chain_v1": Budget(max_seconds=900, max_model_calls=6, max_tokens=200000),
    # 兜底：未知任务类型走保守值
    "_default": Budget(max_seconds=180, max_model_calls=5, max_tokens=15000),
}


def budget_for(task_type: str) -> Budget:
    """取某任务类型的预算。

    优先级：settings 里的覆盖值 → DEFAULT_BUDGETS → _default。
    settings 里用 `TASK_BUDGET_<TYPE>_SECONDS` 这类键覆盖，
    便于不改代码调阈值。
    """
    base = DEFAULT_BUDGETS.get(task_type, DEFAULT_BUDGETS["_default"])

    def override(name: str, fallback):
        key = f"TASK_BUDGET_{task_type.upper()}_{name}"
        value = getattr(settings, key, None)
        return value if value is not None else fallback

    return Budget(
        max_seconds=float(override("SECONDS", base.max_seconds)),
        max_model_calls=int(override("CALLS", base.max_model_calls)),
        max_tokens=int(override("TOKENS", base.max_tokens)),
    )


def chain_budget_for(task_type: str) -> Budget:
    """整条业务链的预算（跨该链下所有 task）。

    与 ``budget_for`` 的区别：``budget_for`` 是单个任务的预算，角色可以
    各自申请；这里限制的是**同一条链**的合计，防止把同一业务拆成多个
    task 绕过总上限（docs/264 §9.1）。

    覆盖键使用 ``TEAM_CHAIN_BUDGET_<TYPE>_*``，与任务级
    ``TASK_BUDGET_<TYPE>_*`` 分开，避免两条口径互相污染。
    """
    base = budget_for(task_type)

    def override(name: str, fallback):
        key = f"TEAM_CHAIN_BUDGET_{task_type.upper()}_{name}"
        value = getattr(settings, key, None)
        return value if value is not None else fallback

    return Budget(
        max_seconds=float(override("SECONDS", base.max_seconds)),
        max_model_calls=int(override("CALLS", base.max_model_calls)),
        max_tokens=int(override("TOKENS", base.max_tokens)),
    )


class BudgetExceeded(Exception):
    """预算耗尽。带上具体是哪个维度，便于日志和用户提示。"""

    def __init__(self, dimension: str, used, limit):
        self.dimension = dimension
        self.used = used
        self.limit = limit
        super().__init__(f"任务超出预算：{dimension} 已用 {used}，上限 {limit}")


@dataclass
class BudgetTracker:
    """执行期的预算跟踪器。

    用法：
        tracker = BudgetTracker(budget_for("article_generate"))
        tracker.check()                    # 每步开始前检查
        tracker.consume_call(tokens=1200)  # 每次模型调用后记账
    """
    budget: Budget
    started_at: float = field(default_factory=time.time)
    model_calls: int = 0
    tokens: int = 0

    def elapsed(self) -> float:
        return time.time() - self.started_at

    def check(self) -> None:
        """检查是否还有预算。超了抛 BudgetExceeded。

        **在每步开始前调用**，而不是结束后 —— 结束后检查等于钱已经花掉了。
        """
        if self.elapsed() > self.budget.max_seconds:
            raise BudgetExceeded("耗时", f"{self.elapsed():.0f}s", f"{self.budget.max_seconds:.0f}s")
        if self.model_calls > self.budget.max_model_calls:
            raise BudgetExceeded("模型调用", self.model_calls, self.budget.max_model_calls)
        if self.tokens > self.budget.max_tokens:
            raise BudgetExceeded("token", self.tokens, self.budget.max_tokens)

    def consume_call(self, tokens: int = 0) -> None:
        self.model_calls += 1
        self.tokens += max(0, int(tokens))

    def remaining_seconds(self) -> float:
        return max(0.0, self.budget.max_seconds - self.elapsed())

    def snapshot(self) -> Dict[str, object]:
        """用于写检查点 / 报告的成本记录（C08 要求"及成本"）。"""
        return {
            "elapsed_seconds": round(self.elapsed(), 1),
            "model_calls": self.model_calls,
            "tokens": self.tokens,
            "budget": self.budget.describe(),
        }
