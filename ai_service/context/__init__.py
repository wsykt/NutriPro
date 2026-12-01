# -*- coding: utf-8 -*-
"""上下文层（Context）。

为什么单独成层
--------------
"上下文处理"是 AI 原生服务的核心能力之一。改造前它是**散落的字符串拼接**：

- ``agent/orchestrator.py`` 里拼一次知识库上下文（无长度上限）；
- 同一个文件里又用 ``[:800]`` 硬截断拼一次，**格式还不同** —— 供校验组件使用；
- ``agent/validators/fact_checker.py`` 用 ``kb_context[:600]`` 再截一次；
- ``services/kb_dedup_service.py`` 用 ``kb_context[:300]`` 又截一次；
- 格式串 ``"\\n---知识库参考---\\n"`` 在 3 个文件里重复实现。

这带来三个可观察的问题：

1. **预算不可控**：注入 prompt 的上下文没有长度上限，成本与溢出风险随
   检索结果长度漂移；而有上限的几处又是各自拍脑袋的魔数。
2. **装配不一致**：模型看到的上下文与校验组件看到的上下文由**两份不同代码**
   生成、格式不同 —— 于是"事实校验"校验的并不是模型真正读到的内容。
   这是治理闭环里的一个静默漏洞。
3. **裸截断**：``text[:800]`` 会从句中切断，产生断句碎片，既损失可读性
   也更容易诱发模型幻觉（"半句话"最容易被补完）。

本层先把**知识库上下文**这一块收进来（最常被截断、最影响事实性的部分）：

::

    context/
      └─ budget.py   上下文预算：统一装配 + 句子级截断 + 来源与用量留痕

设计原则
--------
- **单一装配**：模型看到的和校验看到的必须是同一份文本（同一函数产出）；
- **预算显式**：长度上限来自配置而非散落的魔数，且**超限行为可解释**
  （截到句子边界并标注，而不是静默丢弃半句话）；
- **可留痕**：返回装配元信息（用量、丢弃数、截断数），让"模型读到了什么"
  成为可审计的数据，而不是只能靠猜。

本层同时是**健康公式的唯一事实源**：BMI 分级档位（``BMI_BANDS`` /
``bmi_band`` / ``bmi_band_id``）、基础代谢率（``mifflin_st_jeor``）、
性别归一化（``normalize_gender``）都只在这里定义一次。
``services.nutrition_calc``、``services.mode_router``、
``services.kb_dedup_service`` 一律委托到此处 —— 它们各自内联一份的
时代已结束（那正是 4 档 vs 5 档、``<=24`` vs ``<24`` 并存的根源）。
"""

from context.budget import (
    ContextAssembly,
    KnowledgeBlock,
    build_knowledge_context,
    truncate_at_sentence,
)
from context.health import (
    BMI_BANDS,
    HealthDerivation,
    bmi_band,
    bmi_band_id,
    bmi_band_pair,
    derive_health,
    mifflin_st_jeor,
    normalize_gender,
    render_health_block,
)
from context.history import (
    HistoryAssembly,
    trim_history,
)
from context.profile import (
    FIELD_ALIASES,
    ProfileAssembly,
    build_profile_block,
    compute_bmi,
    crowd_of,
    render_profile,
)

__all__ = [
    "ContextAssembly",
    "KnowledgeBlock",
    "build_knowledge_context",
    "truncate_at_sentence",
    "BMI_BANDS",
    "HealthDerivation",
    "bmi_band",
    "bmi_band_id",
    "bmi_band_pair",
    "derive_health",
    "mifflin_st_jeor",
    "normalize_gender",
    "render_health_block",
    "HistoryAssembly",
    "trim_history",
    "FIELD_ALIASES",
    "ProfileAssembly",
    "build_profile_block",
    "compute_bmi",
    "crowd_of",
    "render_profile",
]
