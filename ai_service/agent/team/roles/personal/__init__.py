# -*- coding: utf-8 -*-
"""数据与个人组（知衡多 Agent）。

覆盖：健康服务顾问（consult）、个人数据上下文（context）、记录与写回提议
（intake）、营养计算（nutrition）、周报（report）、事实与记忆管家（memory）。

本组只建"声明式配置 + 薄适配器"，不含任何业务实现；每个适配器 import 的
都是现有真实模块。共享底座（contracts / dispatch / access_gate /
budget_ledger / idempotency / team_runner / agent_registry.json）只引用不修改。
"""
