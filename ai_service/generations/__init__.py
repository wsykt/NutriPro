# -*- coding: utf-8 -*-
"""P3-P0 回滚门：AI 生成物版本化 + 召回/替换 + Prompt 即时回滚。

对外暴露两个能力：
- ``store``：单条生成物（主动提醒/任务卡/回答）的创建/召回/替换/查询，
  是"已发出的内容错了可撤回"的数据层。
- ``prompt_rollback``：复用 prompts/registry 的覆盖目录机制，
  实现"模板改坏了免发版立即回滚"。
"""

from generations.store import (
    GenerationStore,
    generation_store,
    record_generation,
)
from generations.prompt_rollback import (
    list_overrides,
    remove_override,
    write_override,
)
from generations.article_claim_review import (
    build_review_packet,
    freeze_guard,
    load_profile,
    validate_profile,
)

__all__ = [
    "GenerationStore",
    "generation_store",
    "record_generation",
    "list_overrides",
    "remove_override",
    "write_override",
    "build_review_packet",
    "freeze_guard",
    "load_profile",
    "validate_profile",
]
