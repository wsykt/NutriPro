# -*- coding: utf-8 -*-
"""护栏统一出口（Guardrails）。

对外只暴露三样东西：

    from guardrails import guardrails, guard_output, guard_input
    from guardrails import GuardOutcome, DECISION_ALLOW, DECISION_WARN, DECISION_BLOCK

架构分工
--------
::

    agent/validators/          判断「内容本身有没有问题」
      ├─ safety_interceptor    安全红线（人群禁忌 / 高危动作 / 医疗越界）
      ├─ numeric_checker       数值合理性（热量、宏量配比）
      └─ fact_checker          事实一致性（与知识库比对）

    guardrails/                裁决「这次返回该放行还是拦截」+ 留痕
      ├─ polarity.py           文本极性（区分"劝阻/危害描述"与"推荐"）
      ├─ rules.py              确定性规则（零依赖：注入标记 / 绝对化承诺）
      └─ pipeline.py           统一出口，串联规则层与校验层，产出审计信息

设计原则
--------
1. **单一出口**：所有对外返回的 AI 内容都必须经过 ``guard_output()``，
   包括此前可绕过的透传分支（``_raw_prompt`` / ``_recipe`` / ``_report_context``）。
2. **分层不重复**：确定性规则永远生效；模型相关的语义校验可降级。
3. **fail-open 但留痕**：护栏自身异常不阻断业务，但必须写审计与日志。
4. **阻断不可协商**：医疗健康场景的运动/营养建议一旦命中安全红线，直接替换。
5. **只拦推荐，不拦提及**：命中关键词不等于违规 —— 必须先做极性判定
   （见 ``polarity.py``）。否则"应避免饮酒""不可自行停药"这类**正确答案**
   会被误拦，护栏反而在答得最好的时候惩罚产品。
"""

from guardrails.pipeline import GuardrailPipeline, guard_input, guard_output, guardrails
from guardrails.polarity import (
    PROHIBITIVE_MARKERS,
    explain as explain_polarity,
    is_avoided,
    is_harm_warning,
    is_warning_mention,
)
from guardrails.result import (
    DECISION_ALLOW,
    DECISION_BLOCK,
    DECISION_WARN,
    SEVERITY_BLOCK,
    SEVERITY_INFO,
    SEVERITY_WARN,
    GuardOutcome,
)
from guardrails.rules import (
    DEFAULT_DISCLAIMER,
    scan_absolute_claims,
    scan_prompt_injection,
)

__all__ = [
    "guardrails",
    "guard_output",
    "guard_input",
    "GuardrailPipeline",
    "GuardOutcome",
    "DECISION_ALLOW",
    "DECISION_WARN",
    "DECISION_BLOCK",
    "SEVERITY_BLOCK",
    "SEVERITY_WARN",
    "SEVERITY_INFO",
    "DEFAULT_DISCLAIMER",
    "scan_prompt_injection",
    "scan_absolute_claims",
    # 极性判定（护栏 / 校验组件 / 评测共用）
    "is_avoided",
    "is_harm_warning",
    "is_warning_mention",
    "explain_polarity",
    "PROHIBITIVE_MARKERS",
]
