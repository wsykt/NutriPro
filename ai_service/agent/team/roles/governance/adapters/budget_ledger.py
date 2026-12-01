# -*- coding: utf-8 -*-
"""预算与台账：只读汇总任务级预扣、日额度与成本口径。

复用的真实实现
--------------
``agent.team.budget_ledger.TaskBudgetLedger`` 的 ``daily_snapshot`` /
``list_tasks`` / ``snapshot``。不重算任何金额或 token，也不调用会写库的
``open_task`` / ``reserve`` / ``settle`` / ``abandon_dead_owners``。

边界
----
- 单价未配置时 ``ledger_cents`` 是 ``None``（现实现的口径），本适配器保留
  ``None`` 并标为缺口，**不按 0 计**；
- 日额度同时受 ``TaskBudgetLedger`` 的 ``limit_tokens`` 与 legacy tracker 影响，
  两个数都原样返回，不做合并。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.budget_ledger import TaskBudgetLedger
from agent.team.roles.governance.adapters import data_dir_of, envelope, path_of


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    ctx = ctx or {}
    day = str(inputs.get("day") or "").strip() or None
    account_group = inputs.get("account_group")
    try:
        limit = int(inputs.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20

    db_path = path_of(ctx, "ledger_db") or str(data_dir_of(ctx) / "team_budget.db")
    ledger = TaskBudgetLedger(db_path=db_path)

    daily = ledger.daily_snapshot(account_group=account_group, day=day)
    tasks = ledger.list_tasks(limit=limit)
    snapshots: List[Dict[str, Any]] = []
    for task in tasks:
        task_id = str(task.get("task_id") or "")
        if not task_id:
            continue
        snapshots.append(ledger.snapshot(task_id))

    gaps: List[str] = []
    if daily.get("ledger_cents") is None:
        gaps.append("unit_price_not_configured")
    if daily.get("unknown_cost"):
        gaps.append("cost_unknown_calls_present")
    if int(daily.get("legacy_tracker_tokens") or 0) > int(daily.get("ledger_tokens") or 0):
        gaps.append("legacy_tracker_exceeds_ledger")
    if not snapshots:
        gaps.append("no_task_rows")

    output = {
        "day": daily.get("day"),
        "account_group": daily.get("account_group"),
        "daily": daily,
        "tasks": snapshots,
        "gaps": gaps,
        "limits": {
            "daily_token_limit": ledger.daily_token_limit,
            "daily_cents_limit": getattr(ledger, "daily_cents_limit", None),
        },
        "read_only": True,
    }
    status = "partial" if gaps else "complete"
    notes = [
        "数据来自 TaskBudgetLedger 只读快照；未调用 open_task/reserve/settle。",
    ]
    if "unit_price_not_configured" in gaps:
        notes.append("单价未配置：金额为 None，按现实现口径不折算为 0。")
    return envelope(
        "budget_ledger", output, status=status,
        evidence_refs=[db_path], missing=gaps, notes=notes,
    )
