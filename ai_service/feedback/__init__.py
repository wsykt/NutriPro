# -*- coding: utf-8 -*-
"""反馈层（Feedback）：数据飞轮的入口。

位置
----
::

    guardrails/     裁决「这次返回能不能给用户」
    observability/  记录「这次请求发生了什么」
    feedback/       记录「用户认为这次回答好不好」 ← 本层

前三层都是**系统自言自语**，本层是**外部信号**。没有外部信号，系统只能
按自己的标准优化（也就是"按自己想象的问题优化"），这正是评测集长期停在
16 条人工构想样本的根本原因。

设计约束
--------
1. 反馈**必须带 trace_id**：孤立的"点踩"无法归因，等于噪声；
2. 写入即归因：自动从 trace 回溯 route / prompt_version / 护栏裁决；
3. 不阻断业务：归因失败照常保存，只是 ``enriched=0``；
4. 评论先脱敏再落库：用户常在补充说明里写出手机号等个人信息。
"""

from feedback.store import (
    RATING_DOWN,
    RATING_UP,
    REASON_ACCURACY,
    REASON_BLOCKED,
    REASON_OTHER,
    REASON_RELEVANCE,
    REASON_SLOW,
    REASON_VAGUE,
    VALID_RATINGS,
    VALID_REASONS,
    FeedbackStore,
    feedback_store,
)

__all__ = [
    "feedback_store",
    "FeedbackStore",
    "VALID_RATINGS",
    "VALID_REASONS",
    "RATING_UP",
    "RATING_DOWN",
    "REASON_ACCURACY",
    "REASON_RELEVANCE",
    "REASON_VAGUE",
    "REASON_BLOCKED",
    "REASON_SLOW",
    "REASON_OTHER",
]
