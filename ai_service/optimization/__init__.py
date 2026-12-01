"""受控自优化流程骨架。

流程：反馈 -> 问题归类 -> 候选修复 -> 独立评测 -> 人工批准 -> 可回退。

硬约束（结构保证，不依赖约定）：

- 候选只有声明式数据，不能携带补丁/脚本；
- 候选 ``affected_paths`` 只能落在 ``ai_service/optimization/runtime/``，
  评测集目录不可能被候选写入；
- 唯一生效入口 ``apply.apply_approved_candidate`` 内部强制读取人工审批台账，
  对外不提供 force/skip/auto 参数；
- 本包不 import 业务服务模块，导入无副作用。
"""

from __future__ import annotations

__all__ = [
    "taxonomy",
    "ledger",
    "feedback_intake",
    "candidates",
    "approval",
    "apply",
    "service",
]
