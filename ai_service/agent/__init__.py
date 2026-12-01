"""Agent 模块

所有 Agent 通过 orchestrator 调度，不要直接调用。
"""

# ⚠️ 命名纪律（B6，2026-10-15）：包级**不要**再写 `nlu_parser = NLUParser()`。
# 那行会把子模块属性 `agent.nlu_parser` 覆盖成实例——`from agent import nlu_parser`
# 拿到的是实例而非模块，想用模块函数（_convert_amount 等）只能 importlib 绕开，
# 这个坑本项目真实踩过。需要实例请显式 `from agent.nlu_parser import agent`。
from agent.nlu_parser import NLUParser  # noqa: F401  仅导出类，不绑同名实例
