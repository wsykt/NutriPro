# -*- coding: utf-8 -*-
"""多 Agent 底座的执行子进程（离线可复现，不调用真实付费模型）。

职责边界
--------
这里只做"执行"，不做"判定"：

- 权限结论由父进程 ``TeamDispatcher`` 在分派前给出，本进程只校验携带的凭据
  结构完整（防止伪造/半截 job），**不重新解释关系数据**；
- 预算由 ``TaskBudgetLedger`` 预扣，本进程在每次"模型调用"前 reserve、
  调用后 settle；reserve 失败立刻停，不降级、不截断；
- 阶段产物写检查点，重启后只补未完成的阶段。

为什么用子进程
--------------
任务台账的恢复语义（租约、杀进程树、结果文件）是围绕子进程设计的。底座复用
同一套，不另造执行模型。

模型调用是**桩**：``steps[].tokens`` 代表上游返回的 usage。这样做是为了让
预算/权限/恢复三条链路可以在不产生真实费用的情况下被反复验证；接真实模型时
只需把 ``_simulate_call`` 换成实际调用，reserve/settle 的位置不变。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict

# 允许以 `python -m tasks.team_runner` 从 ai_service 根目录启动
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agent.team.budget_ledger import BudgetLedgerError, TaskBudgetLedger  # noqa: E402
from agent.team.contracts import (  # noqa: E402
    ERR_ACCESS_DECISION_MISSING,
    ERR_ACCESS_STAMP_INVALID,
    AccessAction,
)
from agent.team.team_policy import (  # noqa: E402
    RUN_POLICY_INVALID,
    STEP_BLOCKED,
    PolicyError,
    TeamRunPolicy,
)
from tasks.checkpoint_store import CheckpointStore  # noqa: E402


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    """原子写结果（与 tasks/generation_tasks 相同的 tmp+replace 语义）。"""
    from services.generation_tasks import _atomic_write_json
    _atomic_write_json(path, payload)


def _fail(result_path: Path, code: str, message: str, **extra) -> int:
    payload = {"error": message, "error_code": code}
    payload.update(extra)
    _write_json(result_path, payload)
    return 2 if code.startswith("BUDGET_") else 3


def _append_log(path: Path, record: Dict[str, Any]) -> None:
    """逐条落盘并 fsync：进程被 kill 时已完成阶段仍有可审计的证据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _validate_access(job: Dict[str, Any]) -> str:
    """校验父进程留下的鉴权凭据（只校验结构，不重判关系）。"""
    stamp = job.get("access")
    if not isinstance(stamp, dict):
        return ERR_ACCESS_DECISION_MISSING
    if stamp.get("allowed") is not True:
        return ERR_ACCESS_STAMP_INVALID
    try:
        AccessAction(str(stamp.get("action")))
    except ValueError:
        return ERR_ACCESS_STAMP_INVALID
    if not str(stamp.get("policy_version") or "").strip():
        return ERR_ACCESS_STAMP_INVALID
    return ""


def _simulate_call(step: Dict[str, Any]) -> None:
    """模拟一次模型调用（只消耗时间，不产生费用）。"""
    sleep_ms = int(step.get("sleep_ms") or 0)
    if sleep_ms > 0:
        time.sleep(sleep_ms / 1000.0)


def main(argv=None, *, policy=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m tasks.team_runner <job.json>", file=sys.stderr)
        return 64
    job_path = Path(argv[0])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    result_path = Path(job["result_path"])
    task_id = str(job["task_id"])
    attempt = int(job.get("attempt") or 1)
    steps = list(job.get("steps") or [])
    log_path = Path(job.get("execution_log") or (job_path.parent / "execution.jsonl"))

    # 1) 执行边界：没有合法鉴权凭据就不跑（防止伪造 job 绕过分派）
    access_error = _validate_access(job)
    if access_error:
        return _fail(result_path, access_error, "任务缺少有效的鉴权凭据")
    stamp = job["access"]

    # 2) 运行开关：必须在预算预扣之前判定，关闭时不产生任何账本副作用
    try:
        effective = policy or TeamRunPolicy.from_stamp(job.get("run_policy")) \
            or TeamRunPolicy.from_env()
    except PolicyError as exc:
        return _fail(result_path, RUN_POLICY_INVALID, str(exc))
    team_decision = effective.check_team()
    if not team_decision.allowed:
        _append_log(log_path, {
            "event": "run_denied", "task_id": task_id, "attempt": attempt,
            "error_code": team_decision.code, "scope": effective.scope,
            "pid": os.getpid(), "ts": time.time(),
        })
        return _fail(result_path, team_decision.code, team_decision.message,
                     completed_steps=[])

    checkpoint = CheckpointStore(db_path=job.get("checkpoint_db"))
    ledger = TaskBudgetLedger(
        db_path=job.get("ledger_db"),
        daily_token_limit=job.get("daily_token_limit"),
    )
    prior = checkpoint.all_stages(task_id)
    # 只有"执行完成且产物有效"的阶段才能跳过；blocked 不能冒充 completed
    completed = {
        stage for stage, record in prior.items()
        if not isinstance(record, dict)
        or (record.get("state") in (None, "completed") and record.get("artifact_valid", True))
    }

    _append_log(log_path, {
        "event": "attempt_start", "task_id": task_id, "attempt": attempt,
        "pid": os.getpid(), "resume_completed": sorted(completed),
        "actor_id": stamp.get("actor_id"), "subject_id": stamp.get("subject_id"),
        "action": stamp.get("action"), "ts": time.time(),
    })

    outputs = {}
    for step in steps:
        step_id = str(step.get("step_id") or "")
        if not step_id:
            return _fail(result_path, "STEP_INVALID", "步骤缺少 step_id")
        if step_id in completed:
            # 已提交的阶段不重跑：恢复时直接复用检查点产物
            outputs[step_id] = checkpoint.get(task_id, step_id)
            _append_log(log_path, {
                "event": "step_skipped", "task_id": task_id, "attempt": attempt,
                "step_id": step_id, "pid": os.getpid(), "ts": time.time(),
            })
            continue

        tokens = max(0, int(step.get("tokens") or 0))
        try:
            reservation = ledger.reserve(
                task_id, run_id=f"attempt-{attempt}", step_id=step_id,
                tokens=tokens, model=str(step.get("model") or "stub"),
                source=str(step.get("source") or "cloud"),
                account_group=job.get("account_group"),
            )
        except BudgetLedgerError as exc:  # 账本自身异常：当作不可执行
            return _fail(result_path, "BUDGET_LEDGER_ERROR", str(exc))
        except Exception as exc:  # noqa: BLE001 - BudgetExhausted 带 code
            code = str(getattr(exc, "code", "") or "BUDGET_REJECTED")
            return _fail(
                result_path, code, str(exc),
                dimension=getattr(exc, "dimension", ""),
                used=getattr(exc, "used", None),
                limit=getattr(exc, "limit", None),
                rejected_step=step_id,
                completed_steps=sorted(outputs),
            )

        # 预扣成功才允许真正发起调用
        _simulate_call(step)
        settled = ledger.settle(
            reservation.ledger_id, actual_tokens=tokens,
            model=str(step.get("model") or "stub"),
        )
        step_status = str(step.get("status") or "complete").strip().lower()
        output = {
            "step_id": step_id,
            "tokens": int(settled["actual_tokens"] or 0),
            "status": step_status,
            "state": "completed" if step_status == "complete" else step_status,
            "artifact_valid": step_status in ("complete", "partial"),
            "publishable": step_status == "complete",
        }
        outputs[step_id] = output
        checkpoint.save(task_id, step_id, output)
        _append_log(log_path, {
            "event": "step_done", "task_id": task_id, "attempt": attempt,
            "step_id": step_id, "state": output["state"],
            "tokens": output["tokens"], "pid": os.getpid(),
            "ledger_id": reservation.ledger_id, "ts": time.time(),
        })

        if step.get("fail"):
            return _fail(result_path, "STEP_FAILED", f"步骤 {step_id} 按计划失败",
                         completed_steps=sorted(outputs))

        # blocked 必须阻断依赖它的下游步骤：不继续循环，且任务按失败上报
        if step_status == "blocked":
            return _fail(
                result_path, STEP_BLOCKED,
                f"步骤 {step_id} 报告 blocked，下游不再执行",
                blocked_steps=[step_id], completed_steps=sorted(outputs),
                steps=outputs,
            )

        # 仅用于验证"进程被 kill"的窗口：写完检查点之后再停
        if job.get("pause_after_step") == step_id and job.get("pause_ms"):
            time.sleep(float(job["pause_ms"]) / 1000.0)

    total_tokens = sum(int(v.get("tokens") or 0) for v in outputs.values() if v)
    _write_json(result_path, {
        "result": {
            "task_id": task_id,
            "attempt": attempt,
            "steps": outputs,
            "total_tokens": total_tokens,
        }
    })
    _append_log(log_path, {
        "event": "attempt_success", "task_id": task_id, "attempt": attempt,
        "pid": os.getpid(), "total_tokens": total_tokens, "ts": time.time(),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
