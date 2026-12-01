# -*- coding: utf-8 -*-
"""组内执行器的共享执行核心。

四个组的执行器（content / personal / retrieval / governance）此前是四份
近似复制的循环，各自都只做"预扣 → 调用 → 记检查点"，没有任何运行开关与
状态语义。这里把容易分叉的部分收敛到一处：

1. **真实调用前**检查有效运行策略（团队开关 + 角色放行 + 注册表规格）。
2. 角色与适配器只从服务端注册目录解析；步骤自报的 ``adapter`` 只用于
   一致性校验，不参与 import。
3. ``blocked`` / ``partial`` 按工作流定义处置；依赖未满足的步骤不调用。
4. 检查点保存"执行状态 + 产物有效性"，``blocked`` 不会被当成 ``completed``。
5. 恢复时重新检查权限凭据、输入版本、证据撤回与确认有效期。

任何拒绝都发生在预算预扣与适配器调用之前，因此不会产生模型调用或业务副作用。
"""

from __future__ import annotations

import importlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from agent.team import team_policy
from agent.team.budget_ledger import BudgetLedgerError, TaskBudgetLedger
from agent.team.team_policy import (
    BLOCKED_REPORT_WITH_BLOCKERS,
    PARTIAL_CONTINUE,
    PARTIAL_DELIVER,
    PARTIAL_STOP,
    PARTIAL_WAIT,
    STATE_BLOCKED,
    STEP_BLOCKED,
    STEP_COMPLETED,
    STEP_COMPLETED_WITH_BLOCKERS,
    STEP_FAILED,
    STEP_PARTIAL,
    STEP_SKIPPED,
    STEP_WAITING,
    PolicyError,
    RoleBinding,
    RoleCatalog,
    TeamRunPolicy,
)
from tasks.checkpoint_store import CheckpointStore
from tasks.team_runner import _append_log, _fail, _validate_access, _write_json

AdapterLoader = Callable[[str, str], Callable[[Dict[str, Any], Dict[str, Any]], Any]]

# 步骤级结果里需要长期保存、供上层判定的字段
_RECORD_KEYS = (
    "step_id", "role_id", "status", "result", "output", "notes",
    "tokens", "calls", "reserved_tokens", "state", "artifact_valid",
    "publishable", "input_digest",
)


def run_job(
    job_path: Path,
    *,
    group: str,
    policy: Optional[TeamRunPolicy] = None,
    catalog: Optional[RoleCatalog] = None,
    loader: Optional[AdapterLoader] = None,
    pre_step: Optional[Callable[[Dict[str, Any], RoleBinding, Dict[str, Any]], Optional[str]]] = None,
    envelope_check: Optional[Callable[[Any, RoleBinding], None]] = None,
    extra_result: Optional[Mapping[str, Any]] = None,
) -> int:
    """执行一个 job；返回值即进程退出码（0=成功/部分交付，2/3=失败）。"""

    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    result_path = Path(job["result_path"])
    task_id = str(job["task_id"])
    attempt = int(job.get("attempt") or 1)
    steps: List[Dict[str, Any]] = list(job.get("steps") or [])
    log_path = Path(job.get("execution_log") or (Path(job_path).parent / "execution.jsonl"))

    access_error = _validate_access(job)
    if access_error:
        return _fail(result_path, access_error, "任务缺少有效的鉴权凭据")
    stamp = job["access"]

    # ---- 1. 运行策略（在任何预算/适配器副作用之前） ------------------
    try:
        effective = policy or TeamRunPolicy.from_stamp(job.get("run_policy")) \
            or TeamRunPolicy.from_env()
    except PolicyError as exc:
        return _fail(result_path, team_policy.RUN_POLICY_INVALID, str(exc))
    team_decision = effective.check_team()
    if not team_decision.allowed:
        _append_log(log_path, {
            "event": "run_denied", "task_id": task_id, "attempt": attempt,
            "error_code": team_decision.code, "scope": effective.scope,
            "pid": os.getpid(), "ts": time.time(),
        })
        return _fail(result_path, team_decision.code, team_decision.message,
                     completed_steps=[])

    # ---- 2. 角色/适配器解析（服务端目录，拒绝伪造 module） ----------
    try:
        role_catalog = catalog or RoleCatalog.from_registry()
    except PolicyError as exc:
        return _fail(result_path, team_policy.RUN_POLICY_INVALID, str(exc))

    bindings: Dict[str, RoleBinding] = {}
    for step in steps:
        step_id = str(step.get("step_id") or "")
        if not step_id:
            return _fail(result_path, "STEP_INVALID", "步骤缺少 step_id")
        if group == "base":
            continue
        binding = _binding_for(step, group, role_catalog)
        if binding is None:
            return _fail(
                result_path, team_policy.ROLE_UNKNOWN,
                f"角色 {step.get('role_id') or step_id} 不在 {group} 组注册目录中",
                step_id=step_id,
            )
        declared = step.get("adapter")
        if isinstance(declared, dict) and declared:
            declared_ref = (
                str(declared.get("module") or ""),
                str(declared.get("entry") or "run"),
            )
            if declared_ref != (binding.adapter_module, binding.adapter_entry):
                return _fail(
                    result_path, team_policy.ADAPTER_NOT_REGISTERED,
                    f"步骤 {step_id} 自报适配器 {declared_ref[0]}.{declared_ref[1]} "
                    f"与注册目录 {binding.adapter_module}.{binding.adapter_entry} 不一致",
                    step_id=step_id,
                )
        decision = effective.check_role(binding)
        if not decision.allowed:
            _append_log(log_path, {
                "event": "run_denied", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "role_id": binding.qualified,
                "error_code": decision.code, "scope": effective.scope,
                "pid": os.getpid(), "ts": time.time(),
            })
            return _fail(result_path, decision.code, decision.message,
                         completed_steps=[])
        bindings[step_id] = binding

    # ---- 3. 检查点与恢复守卫 ----------------------------------------
    checkpoint = CheckpointStore(db_path=job.get("checkpoint_db"))
    ledger = TaskBudgetLedger(
        db_path=job.get("ledger_db"),
        daily_token_limit=job.get("daily_token_limit"),
    )
    prior = checkpoint.all_stages(task_id)
    input_digest = team_policy.steps_digest(steps)
    resume_error = _resume_guard(job, attempt, prior, input_digest)
    if resume_error:
        code, message = resume_error
        _append_log(log_path, {
            "event": "resume_denied", "task_id": task_id, "attempt": attempt,
            "error_code": code, "pid": os.getpid(), "ts": time.time(),
        })
        return _fail(result_path, code, message,
                     blocked_steps=sorted(
                         sid for sid, rec in prior.items()
                         if isinstance(rec, dict) and rec.get("state") == STATE_BLOCKED
                     ))

    workflow_steps = _workflow_steps(job, group, steps)
    _append_log(log_path, {
        "event": "attempt_start", "task_id": task_id, "attempt": attempt,
        "pid": os.getpid(), "resume_completed": sorted(prior),
        "run_scope": effective.scope, "workflow": job.get("workflow", {}).get("workflow_id"),
        "actor_id": stamp.get("actor_id"), "subject_id": stamp.get("subject_id"),
        "action": stamp.get("action"), "ts": time.time(),
    })

    outputs: Dict[str, Any] = {}
    # 跨任务依赖的满足证明只来自服务端分派入口（同链前序任务已 succeeded）。
    # 步骤自报一律不采纳：查不到就当作未满足，下游步骤被阻断。
    satisfied: set = {
        str(item) for item in (job.get("satisfied_dependencies") or []) if str(item)
    }
    blocked_steps: List[str] = []
    terminal = ""

    for step in steps:
        step_id = str(step.get("step_id") or "")
        record = prior.get(step_id)
        if isinstance(record, dict) and record.get("state") == STEP_COMPLETED \
                and record.get("artifact_valid", True):
            outputs[step_id] = _public_record(record)
            satisfied.add(step_id)
            _append_log(log_path, {
                "event": "step_skipped", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "reason": "checkpoint_completed",
                "pid": os.getpid(), "ts": time.time(),
            })
            continue

        policy_for_step = workflow_steps.get(
            step_id, team_policy.step_policy(group, step_id).as_payload()
        )
        missing_deps = [
            dep for dep in (policy_for_step.get("depends_on") or [])
            if dep not in satisfied
        ]
        if missing_deps:
            blocked_steps.append(step_id)
            skipped = {
                "step_id": step_id,
                "role_id": policy_for_step.get("role_id") or step_id,
                "status": "blocked",
                "state": STEP_SKIPPED,
                "artifact_valid": False,
                "publishable": False,
                "skipped_reason": f"dependency_blocked:{','.join(missing_deps)}",
                "input_digest": input_digest,
            }
            checkpoint.save(task_id, step_id, skipped)
            outputs[step_id] = skipped
            _append_log(log_path, {
                "event": "step_skipped", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "reason": "dependency_blocked",
                "missing": missing_deps, "pid": os.getpid(), "ts": time.time(),
            })
            continue

        binding = bindings.get(step_id)
        # 先看上次尝试是否已经把产物暂存下来（适配器已成功、检查点没写成）。
        # 命中则直接复用：不再预扣、不再调用模型，产物与首次逐字节一致。
        spool_path = _spool_path(job_path, job, task_id, step_id)
        spooled = _read_spool(spool_path, input_digest, policy_for_step)
        if spooled.get("error"):
            return _fail(
                result_path, team_policy.STEP_SPOOL_INVALID,
                f"暂存产物不可安全复用：{spooled['error']}",
                step_id=step_id, spool=str(spool_path),
                completed_steps=sorted(outputs),
            )

        if spooled.get("record"):
            record = dict(spooled["record"])
            transition = str(spooled.get("transition") or "")
            outputs[step_id] = record
            _append_log(log_path, {
                "event": "step_reused", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "state": record.get("state"),
                "spool": str(spool_path), "pid": os.getpid(), "ts": time.time(),
            })
        else:
            if pre_step and binding is not None:
                error_code = pre_step(step, binding, job)
                if error_code:
                    return _fail(result_path, error_code,
                                 f"步骤 {step_id} 未通过执行前检查",
                                 step_id=step_id, completed_steps=sorted(outputs))

            tokens = max(0, int(step.get("tokens") or 0))
            try:
                reservation = ledger.reserve(
                    task_id, run_id=f"attempt-{attempt}", step_id=step_id,
                    tokens=tokens, model=str(step.get("model") or "agent-adapter"),
                    source=str(step.get("source") or "cloud"),
                    account_group=job.get("account_group"),
                )
            except BudgetLedgerError as exc:
                return _fail(result_path, "BUDGET_LEDGER_ERROR", str(exc))
            except Exception as exc:  # noqa: BLE001 - BudgetExhausted 带 code/dimension
                return _fail(
                    result_path, str(getattr(exc, "code", "") or "BUDGET_REJECTED"), str(exc),
                    dimension=getattr(exc, "dimension", ""),
                    used=getattr(exc, "used", None), limit=getattr(exc, "limit", None),
                    rejected_step=step_id, completed_steps=sorted(outputs),
                )

            _append_log(log_path, {
                "event": "step_start", "task_id": task_id, "attempt": attempt,
                "step_id": step_id,
                "role_id": binding.qualified if binding else None,
                "reserved_tokens": tokens, "pid": os.getpid(), "ts": time.time(),
            })
            context = {
                "task_id": task_id, "attempt": attempt, "step_id": step_id,
                "role_id": binding.role_id if binding else str(step.get("role_id") or step_id),
                "job_dir": str(Path(job_path).parent),
                "work_dir": str(job.get("work_dir") or Path(job_path).parent),
                "actor_id": stamp.get("actor_id"), "subject_id": stamp.get("subject_id"),
                "action": stamp.get("action"),
                # 组内适配器的隔离路径（治理组 path_of()/data_dir_of() 依赖它）。
                # 只来自服务端拼装的 job，不采信步骤 inputs。
                "paths": job.get("governance_paths") or job.get("paths") or {},
            }
            model_name = str(step.get("model") or "agent-adapter")
            try:
                envelope = _call_registered_adapter(binding, step, context, loader)
            except Exception as exc:  # noqa: BLE001 - 适配器失败必须落成可审计结果
                code = str(getattr(exc, "code", "") or "STEP_ADAPTER_FAILED")
                ledger.settle(reservation.ledger_id, actual_tokens=tokens, model=model_name)
                _append_log(log_path, {
                    "event": "step_failed", "task_id": task_id, "attempt": attempt,
                    "step_id": step_id, "error_code": code, "error": str(exc),
                    "pid": os.getpid(), "ts": time.time(),
                })
                return _fail(result_path, code, str(exc),
                             failed_step=step_id, completed_steps=sorted(outputs))

            if envelope_check and binding is not None:
                try:
                    envelope_check(envelope, binding)
                except ValueError as exc:
                    ledger.settle(reservation.ledger_id, actual_tokens=0, model=model_name)
                    return _fail(result_path, "ADAPTER_CONTRACT_INVALID", str(exc),
                                 step_id=step_id, completed_steps=sorted(outputs))

            usage = (envelope or {}).get("usage") or {}
            actual = max(0, int(usage.get("tokens") or 0))
            settled = ledger.settle(reservation.ledger_id, actual_tokens=actual,
                                    model=model_name)

            record, transition = _classify(
                step_id, binding, envelope, policy_for_step, tokens,
                int(settled["actual_tokens"] or 0), int(usage.get("calls") or 0),
                input_digest,
            )
            outputs[step_id] = record

            # 产物先落临时文件，再写检查点：即使检查点写失败（磁盘/锁/进程被杀），
            # 重试也能复用这份产物，而不是重新调用模型、重复计费。
            try:
                _write_json(spool_path, {
                    "version": 1, "task_id": task_id, "step_id": step_id,
                    "input_digest": input_digest,
                    "policy": dict(policy_for_step),
                    "record": record, "transition": transition,
                    "spooled_at": time.time(),
                })
            except Exception as exc:  # noqa: BLE001 - 暂存失败要单独可辨
                _append_log(log_path, {
                    "event": "spool_failed", "task_id": task_id, "attempt": attempt,
                    "step_id": step_id, "error": str(exc),
                    "pid": os.getpid(), "ts": time.time(),
                })
                return _fail(
                    result_path, team_policy.STEP_SPOOL_WRITE_FAILED,
                    f"步骤 {step_id} 产物暂存失败：{exc}",
                    step_id=step_id, completed_steps=sorted(outputs),
                )

        try:
            checkpoint.save(task_id, step_id, record)
        except Exception as exc:  # noqa: BLE001 - 与适配器失败必须区分
            _append_log(log_path, {
                "event": "checkpoint_failed", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "reused": bool(spooled.get("record")),
                "spool": str(spool_path), "error": str(exc),
                "pid": os.getpid(), "ts": time.time(),
            })
            return _fail(
                result_path, team_policy.CHECKPOINT_WRITE_FAILED,
                f"步骤 {step_id} 检查点写入失败（产物已暂存，重试可复用）：{exc}",
                step_id=step_id, recycled=bool(spooled.get("record")),
                artifact_spooled=True, spool=str(spool_path),
                completed_steps=sorted(outputs),
            )

        _append_log(log_path, {
            "event": "step_done", "task_id": task_id, "attempt": attempt,
            "step_id": step_id, "state": record["state"],
            "role_status": record.get("status"),
            "publishable": record.get("publishable"),
            "tokens": record["tokens"], "pid": os.getpid(),
            "reused": bool(spooled.get("record")), "ts": time.time(),
        })

        if step.get("fail"):
            return _fail(result_path, "STEP_FAILED", f"步骤 {step_id} 按计划失败",
                         completed_steps=sorted(outputs))

        if transition == "stop":
            blocked_steps.append(step_id)
            return _fail(
                result_path, team_policy.STEP_BLOCKED,
                f"步骤 {step_id} 报告 blocked，且工作流要求阻断下游",
                blocked_steps=blocked_steps, completed_steps=sorted(outputs),
                steps=outputs,
            )
        if transition == "partial_stop":
            return _fail(
                result_path, team_policy.STEP_PARTIAL_STOPPED,
                f"步骤 {step_id} 仅部分完成，且工作流要求阻断下游",
                failed_step=step_id, completed_steps=sorted(outputs), steps=outputs,
            )
        if transition == "unknown":
            return _fail(
                result_path, team_policy.STEP_ADAPTER_UNKNOWN,
                f"步骤 {step_id} 返回无法识别的状态，按失败处理",
                failed_step=step_id, completed_steps=sorted(outputs), steps=outputs,
            )
        if transition in (STEP_PARTIAL, STEP_WAITING):
            if record["state"] == STEP_COMPLETED_WITH_BLOCKERS \
                    or record.get("dependency_satisfied"):
                satisfied.add(step_id)
            terminal = transition
            break
        satisfied.add(step_id)

    # 有计划内步骤因依赖未满足而没真正执行：任务不能按 succeeded 收口。
    # 否则台账会留下"成功但没有产物"的矛盾记录，链路也会拿空产物继续下游。
    if blocked_steps:
        return _fail(
            result_path, team_policy.STEP_BLOCKED,
            "依赖未满足，任务不能按成功收口",
            blocked_steps=sorted(set(blocked_steps)),
            completed_steps=sorted(outputs), steps=outputs,
        )

    total_tokens = sum(int(value.get("tokens") or 0) for value in outputs.values() if value)
    task_state = "succeeded"
    if terminal == STEP_PARTIAL:
        task_state = "partial"
    elif terminal == STEP_WAITING:
        task_state = "waiting_review"
    publication_allowed = bool(outputs) and all(
        bool(value.get("publishable", False)) for value in outputs.values() if value
    ) and not blocked_steps
    payload = {
        "result": {
            "task_id": task_id,
            "attempt": attempt,
            "group": group,
            "workflow_id": job.get("workflow", {}).get("workflow_id"),
            "steps": outputs,
            "total_tokens": total_tokens,
            "task_state": task_state,
            "publication_allowed": publication_allowed,
            "blocked_steps": sorted(blocked_steps),
        }
    }
    if extra_result:
        payload["result"].update(dict(extra_result))
    _write_json(result_path, payload)
    _append_log(log_path, {
        "event": "attempt_success", "task_id": task_id, "attempt": attempt,
        "task_state": task_state, "publication_allowed": publication_allowed,
        "pid": os.getpid(), "total_tokens": total_tokens, "ts": time.time(),
    })
    return 0


# ----------------------------------------------------------------------
# 内部 helper
# ----------------------------------------------------------------------


def _spool_path(job_path: Path, job: Mapping[str, Any],
                task_id: str, step_id: str) -> Path:
    """步骤产物的暂存位置。

    服务端每次重试都会换 ``<task>/attempt-N`` 目录，暂存必须放在**任务级**，
    否则换了 attempt 目录就找不到上次产物，重试仍会重新调用模型。
    """

    base = job.get("spool_dir")
    if base:
        root = Path(str(base))
    else:
        raw_result = str(job.get("result_path") or "")
        parent = Path(raw_result).parent if raw_result else None
        if parent is not None and parent.parent != parent \
                and parent.name.startswith("attempt-"):
            root = parent.parent / "spool"
        else:
            root = Path(job_path).parent / "spool"
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in step_id)
    return root / f"{task_id}.{safe}.json"


def _read_spool(path: Path, input_digest: str,
                policy_for_step: Mapping[str, Any]) -> Dict[str, Any]:
    """读取上次暂存的产物。

    返回带 ``record``/``transition`` 的字典表示可复用；返回 ``{"error": ...}``
    表示"暂存存在但不可安全复用"——这种情况必须失败关闭，不能重新调用模型，
    否则又会造成重复计费。
    """

    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        return {"error": f"暂存文件不可读：{exc}"}
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        return {"error": f"暂存文件不是合法 JSON：{exc}"}
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return {"error": "暂存文件版本不受支持"}
    record = payload.get("record")
    if not isinstance(record, dict):
        return {"error": "暂存文件缺少步骤产物"}
    if str(payload.get("input_digest") or "") != input_digest:
        return {"error": "暂存产物的输入版本与本次不一致"}
    if payload.get("policy") != dict(policy_for_step):
        return {"error": "暂存产物的工作流策略与本次不一致"}
    return payload


def _binding_for(step: Mapping[str, Any], group: str,
                 catalog: RoleCatalog) -> Optional[RoleBinding]:
    role_id = str(step.get("role_id") or step.get("step_id") or "")
    if not role_id:
        return None
    binding = catalog.get(group, role_id)
    if binding is not None:
        return binding
    # 兼容旧 job：adapter 里带 role_id 时也只用于定位注册项，不用于 import
    adapter = step.get("adapter") or {}
    if isinstance(adapter, dict):
        declared_role = str(adapter.get("role_id") or "")
        if declared_role:
            return catalog.get(group, declared_role)
    return None


def _call_registered_adapter(
    binding: Optional[RoleBinding],
    step: Mapping[str, Any],
    context: Dict[str, Any],
    loader: Optional[AdapterLoader],
) -> Any:
    if binding is None:
        raise ValueError("步骤缺少可解析的注册角色")
    module_name = binding.adapter_module
    entry = binding.adapter_entry
    if not module_name:
        raise ValueError(f"角色 {binding.qualified} 在注册目录中没有适配器绑定")
    resolve = loader or _default_loader
    func = resolve(module_name, entry)
    return func(step.get("inputs") or {}, context)


def _default_loader(module_name: str, entry: str):
    module = importlib.import_module(module_name)
    func = getattr(module, entry, None)
    if not callable(func):
        raise ValueError(f"适配器入口不可调用：{module_name}.{entry}")
    return func


def _classify(
    step_id: str,
    binding: Optional[RoleBinding],
    envelope: Any,
    policy_for_step: Mapping[str, Any],
    reserved_tokens: int,
    actual_tokens: int,
    calls: int,
    input_digest: str,
) -> Tuple[Dict[str, Any], str]:
    """把适配器信封归一成"步骤状态 + 产物有效性 + 可发布性"。

    返回 ``(记录, 迁移)``；迁移取值：
    ``continue`` / ``stop`` / ``partial_stop`` / ``partial`` / ``wait`` / ``unknown``。
    """

    env = envelope or {}
    result = env.get("result") if isinstance(env.get("result"), dict) else {}
    output = env.get("output") if isinstance(env.get("output"), dict) else {}
    # 角色状态可能在三处：治理组放在 result.status，个人组（以及只回 AgentResult
    # 的适配器）放在 output.status，内容组两处都没有。只认这三个来源里的合法
    # 取值，避免把业务字段（如检索报告里的 status）误当角色状态。
    status = _status_text(result.get("status")) or _status_text(env.get("status")) \
        or _status_text(output.get("status"))
    if not status:
        # 内容组适配器信封没有 status 字段：视为"已运行完成"，
        # 具体业务缺口由 output 里的 blockers/hard_fail 表达。
        status = "complete"
    artifact_valid = bool(output)
    blockers = result.get("issues") or output.get("blockers") or []
    try:
        hard_fail = int(output.get("hard_fail") or 0)
    except (TypeError, ValueError):
        hard_fail = 0
    publishable = bool(result.get("publication_allowed", True)) \
        and not blockers and hard_fail <= 0

    record: Dict[str, Any] = {
        "step_id": step_id,
        "role_id": binding.role_id if binding else str(env.get("role_id") or step_id),
        "status": status if status in ("complete", "partial", "blocked", "unknown") else "unknown",
        "result": result,
        "output": output,
        "notes": env.get("notes") or [],
        "tokens": actual_tokens,
        "calls": calls,
        "reserved_tokens": reserved_tokens,
        "input_digest": input_digest,
    }

    if record["status"] == "complete":
        record.update(state=STEP_COMPLETED, artifact_valid=artifact_valid,
                      publishable=publishable, dependency_satisfied=True)
        return record, "continue"

    if record["status"] == "partial":
        on_partial = str(policy_for_step.get("on_partial") or team_policy.PARTIAL_STOP)
        record.update(state=STEP_PARTIAL, artifact_valid=artifact_valid,
                      publishable=False,
                      dependency_satisfied=on_partial != team_policy.PARTIAL_STOP)
        if on_partial == PARTIAL_STOP:
            return record, "partial_stop"
        if on_partial == PARTIAL_WAIT:
            record["state"] = STEP_WAITING
            return record, "wait"
        if on_partial == PARTIAL_DELIVER:
            return record, STEP_PARTIAL
        return record, "continue"  # PARTIAL_CONTINUE

    if record["status"] == "blocked":
        on_blocked = str(policy_for_step.get("on_blocked") or team_policy.BLOCKED_STOP)
        if on_blocked == BLOCKED_REPORT_WITH_BLOCKERS and artifact_valid:
            record.update(state=STEP_COMPLETED_WITH_BLOCKERS, artifact_valid=True,
                          publishable=False, dependency_satisfied=True)
            return record, "continue"
        record.update(state=STATE_BLOCKED, artifact_valid=False,
                      publishable=False, dependency_satisfied=False)
        return record, "stop"

    record.update(state=STEP_FAILED, artifact_valid=False,
                  publishable=False, dependency_satisfied=False)
    return record, "unknown"


def _workflow_steps(job: Mapping[str, Any], group: str,
                    steps: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    declared = (job.get("workflow") or {}).get("steps") or {}
    resolved: Dict[str, Dict[str, Any]] = {}
    for step in steps:
        step_id = str(step.get("step_id") or "")
        entry = declared.get(step_id)
        if isinstance(entry, dict):
            resolved[step_id] = dict(entry)
        else:
            resolved[step_id] = team_policy.step_policy(group, step_id).as_payload()
    return resolved


def _resume_guard(
    job: Mapping[str, Any], attempt: int, prior: Mapping[str, Any], input_digest: str,
) -> Optional[Tuple[str, str]]:
    """恢复前的重新检查。返回 ``(code, message)``；空表示放行。"""

    if attempt <= 1 and not prior:
        return None
    guard = job.get("resume_guard")
    if not isinstance(guard, dict) or guard.get("reauthorized") is not True:
        return (team_policy.RESUME_UNAUTHORIZED, "恢复执行缺少服务端重新鉴权凭据")

    for record in prior.values():
        if not isinstance(record, dict):
            continue
        previous_digest = record.get("input_digest")
        if previous_digest and previous_digest != input_digest:
            return (team_policy.INPUT_VERSION_CHANGED,
                    "恢复时输入版本与上次执行不一致")

    blocked = sorted(
        stage for stage, record in prior.items()
        if isinstance(record, dict) and record.get("state") == STATE_BLOCKED
    )
    if blocked:
        return (team_policy.RESUME_BLOCKED,
                f"上次执行存在 blocked 步骤：{','.join(blocked)}")

    required = {str(item) for item in (guard.get("required_evidence_refs") or [])}
    revoked = {str(item) for item in (guard.get("revoked_evidence_refs") or [])}
    if required & revoked:
        return (team_policy.EVIDENCE_REVOKED,
                f"恢复时证据已被撤回：{','.join(sorted(required & revoked))}")

    confirmation = guard.get("confirmation")
    if isinstance(confirmation, dict) and confirmation.get("required"):
        confirmed_at = _as_float(confirmation.get("confirmed_at"))
        ttl = _as_float(confirmation.get("ttl_seconds"))
        if confirmed_at is None or ttl is None:
            return (team_policy.CONFIRMATION_EXPIRED, "恢复时缺少有效的人工确认记录")
        if time.time() > confirmed_at + ttl:
            return (team_policy.CONFIRMATION_EXPIRED, "恢复时人工确认已过期")
    return None


def _status_text(value: Any) -> str:
    """只接受契约内的四种角色状态，其余（业务字段）一律忽略。"""
    text = str(value or "").strip().lower()
    return text if text in ("complete", "partial", "blocked", "unknown") else ""


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _public_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: record[key] for key in _RECORD_KEYS if key in record}
