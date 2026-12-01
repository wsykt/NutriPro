# -*- coding: utf-8 -*-
"""运行时预算层（Runtime）。

与 ``context/``（内容层：模型"看到"什么）和 ``observability/``（观测层：
事后能看到什么）不同，本层管的是**时间**：一次请求允许花多久。

::

    请求进入
      └─ runtime.start_deadline()            开启总预算
           ├─ llm/router 内 clamp_timeout()  各阶段从剩余预算里取超时
           └─ runtime.end_deadline()         清除上下文（防泄漏）

配套：``observability/metrics`` 会记录端到端耗时，可据此校准预算是否合理。
"""

from runtime.deadline import (
    DeadlineBudget,
    clamp_timeout,
    current_deadline,
    deadline_expired,
    end_deadline,
    remaining_seconds,
    start_deadline,
)

__all__ = [
    "DeadlineBudget",
    "start_deadline",
    "end_deadline",
    "current_deadline",
    "remaining_seconds",
    "deadline_expired",
    "clamp_timeout",
]
