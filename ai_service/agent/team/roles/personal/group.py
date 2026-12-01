# -*- coding: utf-8 -*-
"""数据与个人组的分派入口。

没有第二套执行路径：任务仍由 ``GenerationTaskService`` 落库、由
``TeamDispatcher`` 做鉴权/幂等/预算，再拉起子进程执行；这里只把
``runner_cmd`` 换成组内执行器（底座 runner 只模拟步骤，且本轮不允许改共享文件）。

与内容组的差别：内容组是一条强依赖链（研究→写作→核查），个人组每个角色都是
**独立的只读任务**——context 取事实、consult 给回答、diet_plan 配餐、exercise
出运动建议、intake 出提议、nutrition 算营养、reminder 读订阅、report 出周报、
memory 管记忆，彼此不传半成品。所以这里提供的是"按意图分派一个或多个角色"的
入口，而不是串行链，避免为了像链而编造依赖。
"""

from __future__ import annotations

import sys
import uuid
from typing import Any, Dict, List, Optional

from agent.team.contracts import BudgetLimits, TaskRequest
from agent.team.dispatch import build_dispatcher
from agent.team.roles.personal.spec import (
    AgentSpec, AgentSpecError, load_spec, validate_spec,
)

ROLE_SEQUENCE = ("consult", "context", "diet_plan", "exercise", "intake",
                 "nutrition", "reminder", "report", "memory")
INTENT_ROLES: Dict[str, tuple] = {
    "answer": ("context", "consult"),   # 先取事实，再给回答（两次独立任务）
    "plan": ("diet_plan",),
    "exercise": ("exercise",),
    "record": ("intake",),
    "nutrition": ("nutrition",),
    "reminder": ("reminder",),
    "weekly": ("report",),
    "memory": ("memory",),
}
RUNNER_MODULE = "agent.team.roles.personal.runner"


def build_personal_dispatcher(data_dir: Optional[str] = None,
                              relation_gateway=None,
                              daily_token_limit: Optional[int] = None,
                              run_policy=None,
                              role_catalog=None):
    """在底座分派器上只替换执行器模块，出入口与根目录完全一致。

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


def load_personal_specs() -> Dict[str, AgentSpec]:
    specs = {role: load_spec(role) for role in ROLE_SEQUENCE}
    problems: List[str] = []
    for role, loaded in specs.items():
        issues = validate_spec(loaded)
        if issues:
            problems.append(f"{role}: {'；'.join(issues)}")
    if problems:
        raise AgentSpecError("personal", problems)
    return specs


def run_personal_flow(dispatcher, *, actor_id: int, subject_id: int,
                      intent: str, inputs: Dict[str, Any],
                      flow_id: Optional[str] = None,
                      limits_override: Optional[BudgetLimits] = None) -> Dict[str, Any]:
    """按意图分派角色；任一角色失败即停止后续（本组没有跨角色依赖）。"""
    if intent not in INTENT_ROLES:
        raise ValueError(f"未知意图：{intent}；可选 {sorted(INTENT_ROLES)}")
    specs = load_personal_specs()
    flow_id = flow_id or uuid.uuid4().hex

    report: Dict[str, Any] = {
        "flow_id": flow_id,
        "intent": intent,
        "actor_id": actor_id,
        "subject_id": subject_id,
        "status": "running",
        "steps": [],
        "outputs": {},
    }
    for role_id in INTENT_ROLES[intent]:
        result = submit_role(dispatcher, specs[role_id],
                             actor_id=actor_id, subject_id=subject_id,
                             inputs=inputs, flow_id=flow_id,
                             limits_override=limits_override)
        report["steps"].append(result["step"])
        if not result["ok"]:
            report["status"] = "failed"
            report["failed_role"] = role_id
            report["error_code"] = result["step"]["error_code"]
            report["error_message"] = result["step"]["error_message"]
            return report
        report["outputs"][role_id] = result["output"]
    report["status"] = "succeeded"
    return report


def submit_role(dispatcher, spec: AgentSpec, *, actor_id: int, subject_id: int,
                inputs: Dict[str, Any], flow_id: str,
                limits_override: Optional[BudgetLimits] = None) -> Dict[str, Any]:
    """提交单个角色任务，返回步骤报告与实际产物。"""
    limits = limits_override or BudgetLimits(
        max_tokens=spec.budget.max_tokens, max_calls=spec.budget.max_calls,
    )
    step = {
        "step_id": spec.role_id,
        "tokens": int(spec.budget.max_tokens),
        "adapter": spec.adapter_ref(),
        "inputs": dict(inputs),
        "model": "agent-adapter",
        "source": "cloud",
    }
    request = TaskRequest(
        actor_id=actor_id,
        subject_id=subject_id,
        action=spec.action,
        task_type="team_chain_v1",
        payload={"role_id": spec.role_id, "steps": [step], "flow_id": flow_id},
        limits=limits,
        account_group=f"personal:{actor_id}",
        trace_id=flow_id,
        client_token=f"{flow_id}:{spec.role_id}",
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
        return {"ok": False, "step": step_report, "output": {}}

    steps = ((outcome.result or {}).get("result") or {}).get("steps") or {}
    step_output = steps.get(spec.role_id) or {}
    step_report["tokens"] = step_output.get("tokens")
    step_report["calls"] = step_output.get("calls")
    step_report["agent_status"] = step_output.get("status")
    return {"ok": True, "step": step_report, "output": step_output.get("output") or {}}
