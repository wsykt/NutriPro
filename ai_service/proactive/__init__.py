# -*- coding: utf-8 -*-
"""主动式触达（P3-P2）—— 从"用户问"到"系统主动说"。

三件套兜底（缺一不可）：
1. **opt-in**：用户显式同意后才推送（PROACTIVE_OPT_IN_REQUIRED）；
2. **频控**：每用户每日上限 + 同规则去重窗口 + 评估冷却；
3. **回滚门**：每条提醒都是 generations 记录，可被 recall（P3-P0）。

模块分工：
- ``store.py``  —— 触达状态（opt-in / 交付记录 / 频控去重计数）
- ``engine.py`` —— 规则引擎（数据经 ``agent/data_tools`` 走 Java 内部
  端点回拉判定 → 生成提醒 → 过门落库；health.db 只读纪律见
  ``config/settings.py`` 中 PROACTIVE_ 段注释）
"""

from proactive.store import ProactiveStore, proactive_store  # noqa: F401
from proactive.engine import ProactiveEngine, proactive_engine  # noqa: F401
