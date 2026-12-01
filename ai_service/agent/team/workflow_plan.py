# -*- coding: utf-8 -*-
"""受限计划：知衡（或模型）只能提出"注册工作流范围内"的计划。

边界先说清楚
------------
本模块的模板 planner（``build_article_plan``）是**确定性**的：按注册工作流的
步骤顺序拼装计划，不调用任何模型。它替换的是"计划由谁提出"，不是"由谁校验"、
"执行器怎么选"、"run 怎么存"——后三件事分别在 ``validate_plan``、
``coordinator``、``workflow_run_store``，换 planner 时**不应改动**。

因此本轮结论不能写成"协调层已能自主规划"：当前是"模板提出 + 程序强校验"。

计划里绝不能出现的东西
----------------------
执行器（adapter/module/entry/runner/executor）、任务归属（actor/subject）、
发布结论（publication_allowed/publishable）。这些只由服务端决定，出现即拒绝，
且拒绝发生在任何出站调用与落库之前。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from agent.team.team_policy import ADAPTER_NOT_REGISTERED, ROLE_UNKNOWN, RoleCatalog
from agent.team.workflow_catalog import (
    ARTICLE_WORKFLOW_ID,
    SCOPE_ADMIN,
    WorkflowCatalog,
    WorkflowDefinition,
    WorkflowGateError,
)

# ---- 计划自身的稳定错误码 ----
ERR_PLAN_SCHEMA_INVALID = "PLAN_SCHEMA_INVALID"
ERR_PLAN_EXECUTOR_FORBIDDEN = "PLAN_EXECUTOR_FORBIDDEN"
ERR_PLAN_SUBJECT_IN_PLAN = "PLAN_SUBJECT_IN_PLAN"
ERR_PLAN_PUBLICATION_FORBIDDEN = "PLAN_PUBLICATION_FORBIDDEN"
ERR_PLAN_STEP_UNKNOWN = "PLAN_STEP_UNKNOWN"
ERR_PLAN_DAG_INVALID = "PLAN_DAG_INVALID"
ERR_PLAN_ROLE_NOT_IN_WORKFLOW = "PLAN_ROLE_NOT_IN_WORKFLOW"
ERR_PLAN_REFERENCE_NOT_VISIBLE = "PLAN_REFERENCE_NOT_VISIBLE"
ERR_PLAN_BUDGET_EXCEEDED = "PLAN_BUDGET_EXCEEDED"
ERR_PLAN_GATE_UNSATISFIED = "PLAN_GATE_UNSATISFIED"

_TOP_LEVEL_KEYS = {"workflow_id", "steps", "evidence_refs", "limits", "revision"}
_STEP_KEYS = {"step_id", "role_id", "depends_on", "inputs"}
_EXECUTOR_KEYS = {"adapter", "module", "entry", "runner", "runner_cmd",
                  "executor", "executor_id", "command", "cmd", "tool_target"}
_SUBJECT_KEYS = {"actor_id", "actorId", "subject_id", "subjectId",
                 "owner_actor_id", "owner_subject_id"}
_PUBLICATION_KEYS = {"publication_allowed", "publishable", "publish",
                     "ready_for_publish", "release"}


class PlanError(RuntimeError):
    """计划不合法或越权。``code`` 稳定，``field`` 指向出问题的位置。"""

    def __init__(self, code: str, message: str, field: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def plan_digest(plan: Mapping[str, Any]) -> str:
    """计划指纹：恢复时判断"还是不是同一份计划"。"""

    return hashlib.sha256(_canonical(plan).encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------------
# 校验
# ----------------------------------------------------------------------

def validate_plan(plan: Any, *, catalog: WorkflowCatalog,
                  role_catalog: RoleCatalog,
                  specs: Optional[Mapping[str, Any]] = None,
                  visible_refs: Optional[Iterable[str]] = None,
                  scope: str = SCOPE_ADMIN,
                  allowed: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """校验并归一化计划。不合法即抛 ``PlanError``，无副作用。

    这个函数**不**做鉴权、不选执行器、不碰存储——它只回答"这份计划能否进入
    执行阶段"。传进来的 ``role_catalog`` / ``specs`` 是服务端可信来源。
    """

    if not isinstance(plan, dict):
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "计划必须是 JSON 对象", "plan")

    _reject_forbidden(plan, "")

    unknown = sorted(set(plan) - _TOP_LEVEL_KEYS)
    if unknown:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        f"计划含未知字段：{', '.join(unknown)}", unknown[0])

    workflow_id = plan.get("workflow_id")
    if not isinstance(workflow_id, str) or not workflow_id.strip():
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "workflow_id 必须是非空字符串",
                        "workflow_id")

    # 工作流闸：未注册 / 未开启 / 不在允许列表 / 入口不允许，全部在此拒绝。
    try:
        wf = catalog.require(workflow_id, scope=scope, allowed=allowed)
    except WorkflowGateError as exc:
        raise PlanError(exc.code, exc.message, "workflow_id") from exc

    steps = _normalize_steps(plan.get("steps"), wf)
    evidence_refs = _normalize_refs(plan.get("evidence_refs"))
    limits = _normalize_limits(plan.get("limits"), wf)
    revision = _normalize_revision(plan.get("revision"), wf)

    # 步骤集合必须与工作流定义一致（不能少跑门禁步骤、不能多带未知步骤）。
    declared = {step["step_id"] for step in steps}
    missing_gates = [sid for sid in wf.gate_steps if sid not in declared]
    if missing_gates:
        raise PlanError(ERR_PLAN_GATE_UNSATISFIED,
                        f"计划缺少门禁步骤：{', '.join(missing_gates)}", "steps")
    missing = [sid for sid in wf.step_ids if sid not in declared]
    if missing:
        raise PlanError(ERR_PLAN_DAG_INVALID,
                        f"计划缺少工作流必需步骤：{', '.join(missing)}", "steps")

    _check_roles(steps, wf, role_catalog, specs)
    _check_references(evidence_refs, visible_refs)

    normalized = {
        "workflow_id": wf.workflow_id,
        "steps": steps,
        "evidence_refs": evidence_refs,
        "limits": limits,
        "revision": revision,
    }
    return normalized


def _reject_forbidden(container: Mapping[str, Any], path: str) -> None:
    executor = sorted(set(container) & _EXECUTOR_KEYS)
    if executor:
        raise PlanError(ERR_PLAN_EXECUTOR_FORBIDDEN,
                        f"计划不得指定执行器：{', '.join(executor)}",
                        f"{path}{executor[0]}")
    subject = sorted(set(container) & _SUBJECT_KEYS)
    if subject:
        raise PlanError(ERR_PLAN_SUBJECT_IN_PLAN,
                        f"计划不得携带任务归属：{', '.join(subject)}",
                        f"{path}{subject[0]}")
    publication = sorted(set(container) & _PUBLICATION_KEYS)
    if publication:
        raise PlanError(ERR_PLAN_PUBLICATION_FORBIDDEN,
                        f"计划不得声明发布结论：{', '.join(publication)}",
                        f"{path}{publication[0]}")


def _normalize_steps(raw: Any, wf: WorkflowDefinition) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "steps 必须是非空数组", "steps")
    by_id: Dict[str, Dict[str, Any]] = {}
    for index, item in enumerate(raw):
        field = f"steps[{index}]"
        if not isinstance(item, dict):
            raise PlanError(ERR_PLAN_SCHEMA_INVALID, "步骤必须是 JSON 对象", field)
        _reject_forbidden(item, f"{field}.")
        unknown = sorted(set(item) - _STEP_KEYS)
        if unknown:
            raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                            f"步骤含未知字段：{', '.join(unknown)}", f"{field}.{unknown[0]}")
        step_id = item.get("step_id")
        role_id = item.get("role_id")
        if not isinstance(step_id, str) or not step_id.strip():
            raise PlanError(ERR_PLAN_SCHEMA_INVALID, "step_id 必须是非空字符串", field)
        if not isinstance(role_id, str) or not role_id.strip():
            raise PlanError(ERR_PLAN_SCHEMA_INVALID, "role_id 必须是非空字符串", field)
        if step_id in by_id:
            raise PlanError(ERR_PLAN_SCHEMA_INVALID, f"步骤 {step_id} 重复", field)
        if wf.step(step_id) is None:
            raise PlanError(ERR_PLAN_STEP_UNKNOWN,
                            f"步骤 {step_id} 不在工作流 {wf.workflow_id} 中", field)

        depends_on = item.get("depends_on")
        if depends_on is None:
            depends_on = []
        if not isinstance(depends_on, list) or any(
                not isinstance(dep, str) or not dep.strip() for dep in depends_on):
            raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                            "depends_on 必须是字符串数组", f"{field}.depends_on")
        inputs = item.get("inputs")
        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            raise PlanError(ERR_PLAN_SCHEMA_INVALID, "inputs 必须是 JSON 对象",
                            f"{field}.inputs")
        _reject_forbidden(inputs, f"{field}.inputs.")

        expected = wf.step(step_id)
        assert expected is not None
        if role_id != expected.role_id:
            raise PlanError(
                ERR_PLAN_ROLE_NOT_IN_WORKFLOW,
                f"步骤 {step_id} 的角色应为 {expected.role_id}，实际 {role_id}",
                f"{field}.role_id")
        if set(depends_on) != set(expected.depends_on):
            raise PlanError(
                ERR_PLAN_DAG_INVALID,
                f"步骤 {step_id} 的依赖应为 {sorted(expected.depends_on)}，"
                f"实际 {sorted(set(depends_on))}",
                f"{field}.depends_on")
        by_id[step_id] = {
            "step_id": step_id,
            "role_id": role_id,
            "depends_on": sorted(set(depends_on)),
            "inputs": dict(inputs),
        }

    # 依赖必须指向计划内步骤，且 DAG 无环。顺序由工作流定义决定，不采信请求方。
    for step in by_id.values():
        for dep in step["depends_on"]:
            if dep not in by_id:
                raise PlanError(ERR_PLAN_DAG_INVALID,
                                f"步骤 {step['step_id']} 依赖未声明步骤 {dep}",
                                f"steps.{step['step_id']}.depends_on")
    _check_acyclic(by_id)
    # 缺步骤不在这里报错：由 validate_plan 区分为"缺门禁"或"缺必需步骤"。
    return [by_id[sid] for sid in wf.step_ids if sid in by_id]


def _check_acyclic(by_id: Mapping[str, Mapping[str, Any]]) -> None:
    visiting: Set[str] = set()
    done: Set[str] = set()

    def visit(node: str) -> None:
        if node in done:
            return
        if node in visiting:
            raise PlanError(ERR_PLAN_DAG_INVALID, f"步骤依赖成环：{node}", "steps")
        visiting.add(node)
        for dep in by_id[node]["depends_on"]:
            visit(dep)
        visiting.discard(node)
        done.add(node)

    for node in by_id:
        visit(node)


def _check_roles(steps: Sequence[Mapping[str, Any]], wf: WorkflowDefinition,
                 role_catalog: RoleCatalog,
                 specs: Optional[Mapping[str, Any]]) -> None:
    for step in steps:
        role_id = str(step["role_id"])
        if role_id not in wf.role_ids:
            raise PlanError(ERR_PLAN_ROLE_NOT_IN_WORKFLOW,
                            f"角色 {role_id} 不在工作流 {wf.workflow_id} 中",
                            f"steps.{step['step_id']}.role_id")
        binding = role_catalog.get(wf.group, role_id)
        if binding is None:
            raise PlanError(ROLE_UNKNOWN,
                            f"角色 {role_id} 不在 {wf.group} 组注册目录中",
                            f"steps.{step['step_id']}.role_id")
        if not binding.adapter_module:
            raise PlanError(ADAPTER_NOT_REGISTERED,
                            f"角色 {role_id} 的适配器未登记",
                            f"steps.{step['step_id']}.role_id")
        if specs is not None:
            spec = specs.get(role_id)
            if spec is None:
                raise PlanError(ERR_PLAN_ROLE_NOT_IN_WORKFLOW,
                                f"角色 {role_id} 缺少服务端执行规格",
                                f"steps.{step['step_id']}.role_id")
            # 注册目录与角色规格必须指向同一个适配器；不一致说明服务端配置漂移。
            if (binding.adapter_module, binding.adapter_entry) != (
                    spec.adapter_module, spec.adapter_entry):
                raise PlanError(ADAPTER_NOT_REGISTERED,
                                f"角色 {role_id} 的注册表适配器与执行规格不一致",
                                f"steps.{step['step_id']}.role_id")


def _normalize_refs(raw: Any) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(item, str) or not item.strip()
                                        for item in raw):
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        "evidence_refs 必须是字符串数组", "evidence_refs")
    return sorted({item.strip() for item in raw})


def _check_references(refs: Sequence[str], visible_refs: Optional[Iterable[str]]) -> None:
    """计划引用的证据必须在服务端可见集内（默认空集 = 不接受任何引用）。"""

    visible = {str(item) for item in (visible_refs or [])}
    missing = [ref for ref in refs if ref not in visible]
    if missing:
        raise PlanError(ERR_PLAN_REFERENCE_NOT_VISIBLE,
                        f"计划引用了不可见证据：{', '.join(missing)}",
                        "evidence_refs")


def _normalize_limits(raw: Any, wf: WorkflowDefinition) -> Dict[str, int]:
    if raw is None:
        return {"max_tokens": int(wf.limits["max_tokens"]),
                "max_calls": int(wf.limits["max_calls"])}
    if not isinstance(raw, dict):
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "limits 必须是 JSON 对象", "limits")
    unknown = sorted(set(raw) - {"max_tokens", "max_calls"})
    if unknown:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        f"limits 含未知字段：{', '.join(unknown)}", "limits")
    limits: Dict[str, int] = {}
    for key in ("max_tokens", "max_calls"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                            f"limits.{key} 必须是正整数", f"limits.{key}")
        if value > int(wf.limits[key]):
            raise PlanError(ERR_PLAN_BUDGET_EXCEEDED,
                            f"limits.{key}={value} 超过工作流上限 {wf.limits[key]}",
                            f"limits.{key}")
        limits[key] = value
    return limits


def _normalize_revision(raw: Any, wf: WorkflowDefinition) -> Dict[str, int]:
    if raw is None:
        return {"max": int(wf.max_revision)}
    if not isinstance(raw, dict):
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "revision 必须是 JSON 对象", "revision")
    unknown = sorted(set(raw) - {"max"})
    if unknown:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        f"revision 含未知字段：{', '.join(unknown)}", "revision")
    value = raw.get("max")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        "revision.max 必须是非负整数", "revision.max")
    if value > int(wf.max_revision):
        raise PlanError(ERR_PLAN_SCHEMA_INVALID,
                        f"revision.max={value} 超过工作流上限 {wf.max_revision}",
                        "revision.max")
    return {"max": value}


# ----------------------------------------------------------------------
# 模板 planner（可替换点）
# ----------------------------------------------------------------------

def build_article_plan(*, topic: str, group: str = "content",
                       persona: Optional[str] = None,
                       keywords: Optional[Iterable[str]] = None,
                       top_n: Optional[int] = None,
                       evidence_refs: Optional[Iterable[str]] = None,
                       limits: Optional[Mapping[str, int]] = None,
                       max_revision: Optional[int] = None) -> Dict[str, Any]:
    """按注册工作流拼一份确定性计划（不调模型）。

    **替换点**：将来换成模型 planner 时，只需保证输出满足同一份 schema；
    ``validate_plan``、执行器选择（协调器内 ``_ensure_executor``）、run 存储
    都不应因 planner 更换而修改。
    """

    topic = str(topic or "").strip()
    if not topic:
        raise PlanError(ERR_PLAN_SCHEMA_INVALID, "topic 不能为空", "inputs.topic")
    group = str(group or "content").strip() or "content"
    keyword_list = [str(item).strip() for item in (keywords or []) if str(item).strip()]
    base_inputs = {"topic": topic, "group": group,
                   "persona": str(persona or group), "keywords": keyword_list}
    research_inputs = dict(base_inputs)
    if top_n:
        research_inputs["top_n"] = int(top_n)

    plan_limits = dict(limits or {"max_tokens": 216000, "max_calls": 20})
    plan = {
        "workflow_id": ARTICLE_WORKFLOW_ID,
        "steps": [
            {"step_id": "research", "role_id": "research",
             "depends_on": [], "inputs": research_inputs},
            {"step_id": "writing", "role_id": "writing",
             "depends_on": ["research"], "inputs": dict(base_inputs)},
            {"step_id": "verification", "role_id": "verification",
             "depends_on": ["writing"],
             "inputs": {"topic": topic, "group": group}},
        ],
        "evidence_refs": sorted({str(item) for item in (evidence_refs or [])}),
        "limits": plan_limits,
        "revision": {"max": 1 if max_revision is None else int(max_revision)},
    }
    return plan
