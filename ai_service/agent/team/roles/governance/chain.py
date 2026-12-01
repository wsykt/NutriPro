# -*- coding: utf-8 -*-
"""治理与运维组的链路调度。

与内容组链路的差别：治理检查彼此**独立**，不存在上下游产物依赖，因此每个角色
各提交一个任务、失败不阻断其它角色，最终报告区分 ``failed``（任务没跑成）与
``blocked``（跑成了但证据不足以让人工放行）。这对应 docs/266 里 ops 的
"失败写 unreadable，不能沿用旧值"。

任务仍走 ``TeamDispatcher.submit``，复用底座鉴权、幂等、预算与台账；只把
``runner_cmd`` 换成组内执行器。没有第二套执行路径。
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.team.contracts import BudgetLimits, TaskRequest
from agent.team.dispatch import build_dispatcher
from agent.team.roles.governance.spec import (
    ROLE_ORDER, AgentSpec, AgentSpecError, load_spec, validate_spec,
)

RUNNER_MODULE = "agent.team.roles.governance.runner"
TASK_TYPE = "team_chain_v1"
DEFAULT_INPUTS: Dict[str, Dict[str, Any]] = {
    "budget_ledger": {},
    "audit_trace": {"window_hours": 24},
    "release_gate": {},
    "improvement": {},
    "ops": {"window_hours": 24},
}


def build_governance_dispatcher(data_dir: Optional[str] = None,
                                relation_gateway=None,
                                daily_token_limit: Optional[int] = None,
                                run_policy=None,
                                role_catalog=None):
    """在底座分派器上只替换执行器模块，其余出入口与内容组完全一致。

    运行开关默认关闭；隔离测试必须显式传入 ``run_policy``。
    """
    dispatcher = build_dispatcher(
        data_dir=data_dir,
        relation_gateway=relation_gateway,
        daily_token_limit=daily_token_limit,
        run_policy=run_policy,
        role_catalog=role_catalog,
    )
    dispatcher.service.runner_cmd = [sys.executable, "-m", RUNNER_MODULE]
    return dispatcher


def load_governance_specs() -> Dict[str, AgentSpec]:
    specs = {role: load_spec(role) for role in ROLE_ORDER}
    problems: List[str] = []
    for role, spec in specs.items():
        issues = validate_spec(spec)
        if issues:
            problems.append(f"{role}: {'；'.join(issues)}")
    if problems:
        raise AgentSpecError("governance", problems)
    return specs


def run_governance_chain(dispatcher, *, actor_id: int, subject_id: int,
                         roles: Optional[List[str]] = None,
                         inputs: Optional[Dict[str, Dict[str, Any]]] = None,
                         chain_id: Optional[str] = None,
                         limits_override: Optional[BudgetLimits] = None,
                         governance_paths: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """按治理组角色分派只读检查；返回可审计的链路报告。"""
    specs = load_governance_specs()
    selected = list(roles or ROLE_ORDER)
    unknown = [role for role in selected if role not in specs]
    if unknown:
        raise AgentSpecError("governance", [f"未知角色：{unknown}"])

    chain_id = chain_id or uuid.uuid4().hex
    paths = governance_paths or _default_paths(dispatcher)
    report: Dict[str, Any] = {
        "chain_id": chain_id,
        "actor_id": actor_id,
        "subject_id": subject_id,
        "status": "running",
        "roles": selected,
        "steps": [],
        "outputs": {},
        "blocked": [],
        "failed": [],
        "governance_paths": paths,
    }

    for role in selected:
        role_inputs = dict(DEFAULT_INPUTS.get(role) or {})
        role_inputs.update((inputs or {}).get(role) or {})
        outcome = _submit(dispatcher, specs[role], actor_id, subject_id,
                          chain_id, role_inputs, limits_override, paths)
        report["steps"].append(outcome["step"])
        if not outcome["ok"]:
            report["failed"].append(role)
            continue
        report["outputs"][role] = outcome["output"]
        if (outcome.get("result") or {}).get("status") == "blocked":
            report["blocked"].append(role)

    if report["failed"] and len(report["failed"]) == len(selected):
        report["status"] = "failed"
    elif report["failed"]:
        report["status"] = "partial"
    else:
        report["status"] = "succeeded"
    return report


# ---------------------------------------------------------------- 内部

def _default_paths(dispatcher) -> Dict[str, str]:
    """从底座账本位置推导隔离数据目录，避免治理检查误读生产库。"""
    ledger_path = Path(str(getattr(dispatcher.ledger, "db_path", "") or ""))
    data_dir = ledger_path.parent if ledger_path.name else Path("./data").resolve()
    checkpoint = str(getattr(dispatcher, "checkpoint_db", "") or data_dir / "background_tasks.db")
    return {
        "data_dir": str(data_dir),
        "ledger_db": str(ledger_path),
        "checkpoint_db": checkpoint,
        "trace_db": str(data_dir / "trace.db"),
        "feedback_db": str(data_dir / "feedback.db"),
        "background_db": checkpoint,
        "task_db": str(data_dir / "generation_tasks.db"),
        "self_opt_data_dir": str(data_dir / "self_optimization"),
    }


def _submit(dispatcher, spec: AgentSpec, actor_id: int, subject_id: int,
            chain_id: str, inputs: Dict[str, Any],
            limits_override: Optional[BudgetLimits],
            governance_paths: Dict[str, str]) -> Dict[str, Any]:
    limits = limits_override or BudgetLimits(
        max_tokens=spec.budget.max_tokens,
        max_calls=spec.budget.max_calls,
    )
    step = {
        "step_id": spec.role_id,
        "tokens": int(spec.budget.max_tokens),
        "adapter": spec.adapter_ref(),
        "inputs": inputs,
        "model": "agent-adapter",
        "source": "cloud",
    }
    request = TaskRequest(
        actor_id=actor_id,
        subject_id=subject_id,
        action=spec.action,
        task_type=TASK_TYPE,
        payload={
            "role_id": spec.role_id,
            "steps": [step],
            "chain_id": chain_id,
            "governance_paths": governance_paths,
        },
        limits=limits,
        account_group=f"governance:{actor_id}",
        trace_id=chain_id,
        client_token=f"{chain_id}:{spec.role_id}",
    )
    outcome = dispatcher.submit(request)
    step_report = {
        "role_id": spec.role_id,
        "task_id": outcome.task_id,
        "status": outcome.status,
        "attempt": outcome.attempt,
        "error_code": outcome.error_code,
        "error_message": outcome.error_message,
        "replayed": outcome.replayed,
        "action": spec.action.value,
        "budget": {"max_tokens": limits.max_tokens, "max_calls": limits.max_calls},
        "declared_step_tokens": spec.budget.max_tokens,
    }
    if not outcome.ok:
        return {"ok": False, "step": step_report, "outcome": outcome,
                "output": {}, "result": {}}
    step_output = ((outcome.result or {}).get("result") or {}).get("steps", {}).get(spec.role_id)
    step_report["total_tokens"] = (((outcome.result or {}).get("result") or {})
                                   .get("total_tokens"))
    return {
        "ok": True,
        "step": step_report,
        "outcome": outcome,
        "output": (step_output or {}).get("output") or {},
        "result": (step_output or {}).get("result") or {},
    }
