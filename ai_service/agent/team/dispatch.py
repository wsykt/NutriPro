# -*- coding: utf-8 -*-
"""任务分派入口：先鉴权 → 幂等认领 → 开预算 → 落任务台账 → 执行。

顺序不是随意的
--------------
1. **鉴权在最前**：越权请求不能留下任何任务行、预算行、幂等行或阶段产物；
2. **task_id 由服务端生成**（2026-11-15，docs/265 C01）：调用方不能指定主键，
   否则拿到别人的 task_id 就能通过 replay/status 读取结果；
3. **幂等靠 client_token + 内容指纹**（同一``(actor_id, client_token)``作用域）：
   同 token 同内容复用同一任务，换内容冲突，不静默回放；
4. **开预算在任务行之前**：没有上限的任务不允许被领取；
5. **领取任务再执行**：真正的状态机在 ``services/generation_tasks.py``，
   这里不复制状态、不自己判终态。

查询与归属
----------
``status(task_id, actor_id)`` 只对"本人或按 docs/203 矩阵有读权限的代管人"返回
任务视图；不存在与无权访问返回**同一个**结构，避免用状态码探测任务是否存在。
判定复用 ``AccessGate``（与分派前判定同一套），不另造一套。

恢复
----
``submit`` 以 ``(actor_id, client_token)`` 幂等：上一次被判定 interrupted/failed
时，同一 token 会拿回**同一个 task_id**，走 ``attempt+1`` 继续跑，而不是另起
一条任务。**每次提交都重新鉴权**——关系被撤销后，恢复请求必须在领取任务之前被拒。
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.settings import settings
from agent.team.access_gate import AccessGate, RelationGateway
from agent.team.budget_ledger import TaskBudgetLedger
from agent.team.contracts import (
    ERR_TASK_NOT_FOUND,
    AccessAction,
    AccessDecision,
    AccessDenialReason,
    AccessDenied,
    TaskRequest,
    TeamTaskOutcome,
)
from agent.team.idempotency import (
    IdempotencyBusy,
    IdempotencyClaim,
    IdempotencyConflict,
    TaskIdempotencyStore,
)
from agent.team.team_policy import (
    ADAPTER_NOT_REGISTERED,
    ROLE_UNKNOWN,
    RUN_POLICY_INVALID,
    STEP_INVALID,
    PolicyError,
    RoleBinding,
    RoleCatalog,
    TeamRunPolicy,
    resolve_runner_group,
    steps_digest,
    workflow_payload,
)
from utils.log_config import get_logger

logger = get_logger("team_dispatch")


class TaskNotFound(RuntimeError):
    """任务不存在，或调用方无权访问。对外统一用这个码，不区分两者。"""

    code = ERR_TASK_NOT_FOUND

    def __init__(self) -> None:
        super().__init__("任务不存在或无权访问")
        self.code = ERR_TASK_NOT_FOUND


class TeamRunDenied(AccessDenied):
    """运行策略拒绝：团队关闭 / 角色未放行 / 注册目录不认。

    沿用 ``AccessDenied`` 是为了让 HTTP 层仍然返回 403 与稳定错误码；
    与关系鉴权不同，这里的 ``code`` 是运行策略自己的码（如 ``TEAM_DISABLED``）。
    """

    def __init__(self, code: str, message: str) -> None:
        decision = AccessDecision(
            actor_id=None, subject_id=None, action=AccessAction.READ,
            allowed=False, reason=AccessDenialReason.ACTION_NOT_IN_SCOPE,
        )
        super().__init__(decision)
        self.code = code
        self.args = (message,)


class TeamDispatcher:
    """多 Agent 底座的分派器（同步）。"""

    def __init__(self, task_service, ledger: TaskBudgetLedger,
                 gate: Optional[AccessGate] = None,
                 checkpoint_db: Optional[str] = None,
                 idem: Optional[TaskIdempotencyStore] = None,
                 run_policy: Optional[TeamRunPolicy] = None,
                 role_catalog: Optional[RoleCatalog] = None) -> None:
        self.service = task_service
        self.ledger = ledger
        self.gate = gate or AccessGate()
        # 运行开关默认从服务端配置解析（默认关闭）；隔离测试必须显式注入。
        self.run_policy = run_policy
        self.role_catalog = role_catalog
        data_dir = Path(getattr(settings, "DATA_DIR", "./data"))
        if not data_dir.is_absolute():
            data_dir = (Path(__file__).resolve().parents[2] / data_dir).resolve()
        self.checkpoint_db = str(checkpoint_db or (data_dir / "background_tasks.db"))
        # 幂等库默认与预算账本同目录：测试只注入临时 data_dir，不会写到开发机。
        self.idem = idem or TaskIdempotencyStore(
            db_path=str(Path(ledger.db_path).with_name("team_idempotency.db")))
        # 上一个进程被 kill 时留下的预扣单：标记 unknown，不假装没花钱。
        self.ledger.abandon_dead_owners()

    def _policy(self) -> TeamRunPolicy:
        return self.run_policy or TeamRunPolicy.from_env()

    def _catalog(self) -> RoleCatalog:
        return self.role_catalog or RoleCatalog.from_registry()

    def _group(self) -> str:
        return resolve_runner_group(getattr(self.service, "runner_cmd", None))

    # ---------------- 分派 ----------------

    def submit(self, request: TaskRequest) -> TeamTaskOutcome:
        policy = self._policy()
        # 1) 运行开关：关闭时不鉴权外呼、不认领幂等、不写任务/预算
        team_decision = policy.check_team()
        if not team_decision.allowed:
            raise TeamRunDenied(team_decision.code, team_decision.message)
        group = self._group()
        if not group:
            raise TeamRunDenied(
                "RUNNER_NOT_REGISTERED", "无法从服务端配置解析执行组")
        try:
            self._resolve_bindings(request, group, policy)
        except PolicyError as exc:
            raise TeamRunDenied(RUN_POLICY_INVALID, str(exc)) from exc

        # 2) 分派前鉴权：失败就到此为止，不落任何任务/预算/幂等/产物
        decision = self.gate.require(request.actor_id, request.subject_id,
                                     request.action)
        actor_id = int(request.actor_id)

        # 2) 幂等认领（可选）：token 只在本人作用域内有效
        token = str(request.client_token or "").strip()
        claim = None
        if token:
            claim = self.idem.claim(
                actor_id, token, _fingerprint_of(request), uuid.uuid4().hex,
                # 认领租约跟随任务租约：任务被判中断后 token 不能被继续锁住
                lease_seconds=self.service.lease_seconds,
            )
            if claim.kind == "conflict":
                raise IdempotencyConflict(token)
            if claim.kind == "busy":
                claim = self._takeover_finished(actor_id, token, request)
            if claim.kind == "conflict":
                raise IdempotencyConflict(token)
            if claim.kind == "busy":
                raise IdempotencyBusy(token)
            task_id = claim.task_id or uuid.uuid4().hex
            if claim.kind == "done":
                return self._replay(task_id, request)
        else:
            task_id = uuid.uuid4().hex

        # 3) 任务预算登记（幂等，不重置已用额度）
        limits = request.resolved_limits()
        existing = self.service.store.get(task_id)
        if isinstance(existing, dict) and existing.get("owner_actor_id") is not None \
                and int(existing["owner_actor_id"]) != actor_id:
            # 防御性校验：task_id 只能来自本人作用域内的 token，一旦归属不符
            # 就按"不存在"处理，不给出"这任务属于别人"的信号。
            logger.warning("拒绝跨 actor 接管 task=%s actor=%s owner=%s",
                           task_id, actor_id, existing.get("owner_actor_id"))
            raise TaskNotFound()
        self.ledger.open_task(
            task_id, request.task_type, limits,
            account_group=request.account_group,
            actor_id=request.actor_id, subject_id=request.subject_id,
        )
        # 链预算行绑定版本戳：只在首次创建或旧行版本为空时写入，
        # 不重算上限、不改已用额度。
        self.ledger.ensure_chain(
            request.trace_id or "", request.task_type,
            account_group=request.account_group,
            versions=request.versions,
            budget_snapshot=request.budget_snapshot,
        )

        # 4) 组装 job 并交给既有任务台账执行
        payload = self._build_payload(request, task_id, decision, group, policy)
        try:
            run = self.service.run_task(
                task_id, request.task_type, payload,
                trace_id=request.trace_id,
                owner_actor_id=request.actor_id,
                owner_subject_id=request.subject_id,
            )
        except Exception as exc:  # noqa: BLE001 - 终态失败要转成带 code 的结果
            from services.generation_tasks import GenerationFailed, TaskAlreadyRunning
            if claim is not None and claim.kind == "acquired" \
                    and self.service.store.get(task_id) is None:
                # 任务行还没建立就失败：释放认领，允许同 token 重新提交
                self.idem.release(actor_id, token, claim.claim_id or "")
            if isinstance(exc, GenerationFailed):
                row = self.service.store.get(task_id) or {}
                # 任务已落终态 failed：保留认领并复用同一 task_id，
                # 同一 token 重试走 attempt+1，不会产生第二条同内容任务。
                self._apply_sub_status(task_id)
                return TeamTaskOutcome(
                    task_id=task_id, status=str(row.get("status") or "failed"),
                    attempt=int(row.get("attempt") or 1),
                    error_code=str(row.get("error_code") or exc.code),
                    error_message=str(row.get("error_message") or str(exc)),
                    result=exc.payload or None,
                )
            if isinstance(exc, TaskAlreadyRunning):
                row = exc.row or {}
                return TeamTaskOutcome(
                    task_id=task_id, status=str(row.get("status") or "running"),
                    attempt=int(row.get("attempt") or 1),
                    error_code=exc.code,
                    error_message=str(exc),
                )
            raise

        if claim is not None and claim.kind == "acquired":
            self.idem.mark_success(actor_id, token, claim.claim_id or "", task_id)

        row = self.service.store.get(task_id) or {}
        result = None
        if row.get("status") == "succeeded":
            result = run.get("result") or self._result_of(row)
        self._apply_sub_status(task_id)
        return TeamTaskOutcome(
            task_id=task_id,
            status=str(row.get("status") or "unknown"),
            attempt=int(row.get("attempt") or 1),
            replayed=bool(run.get("replayed")),
            recovered=bool(run.get("recovered") or row.get("recovered")),
            error_code=str(row.get("error_code") or ""),
            error_message=str(row.get("error_message") or ""),
            result=result,
        )

    # ---------------- 查询 ----------------

    def status(self, task_id: str, actor_id: Optional[int]) -> Dict[str, Any]:
        """任务 + 预算 + 台账三方视图。

        **不存在与无权访问返回同一结构**（``found=False`` + ``TASK_NOT_FOUND``），
        调用方无法通过响应差异探测某个 task_id 是否存在。
        """
        tid = str(task_id or "").strip()
        row = self.service.store.get(tid) if tid else None
        if not row:
            # 对内可区分（日志）：查询未命中
            logger.info("任务查询未命中 task=%s actor=%s", tid, actor_id)
            return self._not_found()
        if not self._may_read(row, actor_id):
            # 对内可区分（日志）：越权访问；对外与"不存在"完全同构
            logger.warning("任务查询越权 task=%s actor=%s owner=%s subject=%s",
                           tid, actor_id, row.get("owner_actor_id"),
                           row.get("owner_subject_id"))
            return self._not_found()
        return {
            "task_id": tid,
            "found": True,
            "task": self.service.status(tid),
            "budget": self.ledger.snapshot(tid),
        }

    def recover(self) -> list:
        """显式触发一次租约恢复（服务启动时已自动执行，这里供运维/验收调用）。

        团队运行开关关闭时恢复也必须拒绝：恢复会重新入队执行，不能借恢复
        绕过运行策略。
        """
        team_decision = self._policy().check_team()
        if not team_decision.allowed:
            logger.warning("恢复被拒绝：%s", team_decision.code)
            return {
                "tasks": [], "abandoned_reservations": 0,
                "error_code": team_decision.code,
                "message": team_decision.message,
            }
        recovered = self.service.recover_stale()
        abandoned = self.ledger.abandon_dead_owners()
        return {"tasks": recovered, "abandoned_reservations": abandoned}

    # ---------------- 内部 ----------------

    @staticmethod
    def _not_found() -> Dict[str, Any]:
        # 不回填 task_id：不存在与无权访问的响应逐字节相同，
        # 调用方无法构造两次请求比较差异来探测任务是否存在。
        return {
            "found": False,
            "error_code": ERR_TASK_NOT_FOUND,
            "message": "任务不存在或无权访问",
        }

    def _may_read(self, row: Dict[str, Any], actor_id: Optional[int]) -> bool:
        """本人可读；代管人按 docs/203 矩阵（READ）判定，与分派前同一套网关。"""
        if actor_id is None:
            return False
        owner = row.get("owner_actor_id")
        if owner is not None and int(owner) == int(actor_id):
            return True
        subject = row.get("owner_subject_id")
        if subject is None:
            # 历史任务没有归属记录：无法证明是本人，只能拒绝（fail-closed）。
            return False
        return self.gate.check(int(actor_id), int(subject), AccessAction.READ).allowed

    def _takeover_finished(self, actor_id: int, token: str,
                           request: TaskRequest) -> IdempotencyClaim:
        """token 还挂在 IN_PROGRESS，但对应任务已经落终态 → 允许立刻接管重试。"""
        stored = self.idem.peek(actor_id, token) or {}
        task_id = stored.get("task_id")
        row = self.service.store.get(task_id) if task_id else None
        if not row or row.get("status") not in ("interrupted", "failed", "cancelled"):
            return IdempotencyClaim("busy")
        claim = self.idem.takeover(
            actor_id, token, _fingerprint_of(request), uuid.uuid4().hex,
            lease_seconds=self.service.lease_seconds,
        )
        return claim or IdempotencyClaim("busy")

    def _replay(self, task_id: str, request: TaskRequest) -> TeamTaskOutcome:
        """同 token + 同内容：复用已完成的任务，不重新生成、不重复扣费。"""
        row = self.service.store.get(task_id)
        if not row or not self._may_read(row, request.actor_id):
            # 幂等行指向的任务不存在或不属于该 actor：按"不存在"处理，不泄露。
            raise TaskNotFound()
        limits = request.resolved_limits()
        self.ledger.open_task(
            task_id, request.task_type, limits,
            account_group=request.account_group,
            actor_id=request.actor_id, subject_id=request.subject_id,
        )
        return TeamTaskOutcome(
            task_id=task_id,
            status=str(row.get("status") or "unknown"),
            attempt=int(row.get("attempt") or 1),
            replayed=True,
            recovered=bool(row.get("recovered")),
            error_code=str(row.get("error_code") or ""),
            error_message=str(row.get("error_message") or ""),
            result=self._result_of(row) if row.get("status") == "succeeded" else None,
        )

    def _resolve_bindings(self, request: TaskRequest, group: str,
                          policy: TeamRunPolicy) -> Dict[str, RoleBinding]:
        """在落任何数据之前，用服务端注册目录核对角色与适配器。

        请求体（或模型）自报的 ``role_id`` / ``adapter`` 只用来定位与比对，
        绝不作为 import 目标；比对不上直接拒绝。
        """

        payload = dict(request.payload or {})
        steps: List[Dict[str, Any]] = [
            step for step in (payload.get("steps") or []) if isinstance(step, dict)
        ]
        root_role = str(payload.get("role_id") or "")
        if group == "base":
            # 底座执行器只做模拟步骤，不接受任何自报适配器
            for step in steps:
                declared = step.get("adapter")
                if isinstance(declared, dict) and declared.get("module"):
                    raise TeamRunDenied(
                        ADAPTER_NOT_REGISTERED, "模拟执行器不接受步骤自报适配器")
            return {}

        catalog = self._catalog()
        if not steps and root_role:
            steps = [{"step_id": root_role, "role_id": root_role}]
        if not steps:
            raise TeamRunDenied(ROLE_UNKNOWN, "任务没有可解析的角色步骤")

        bindings: Dict[str, RoleBinding] = {}
        for step in steps:
            step_id = str(step.get("step_id") or "")
            if not step_id:
                raise TeamRunDenied(STEP_INVALID, "步骤缺少 step_id")
            role_id = str(step.get("role_id") or root_role or step_id)
            binding = catalog.get(group, role_id)
            if binding is None:
                raise TeamRunDenied(
                    ROLE_UNKNOWN, f"角色 {role_id} 不在 {group} 组注册目录中")
            declared = step.get("adapter")
            if isinstance(declared, dict) and declared:
                declared_ref = (
                    str(declared.get("module") or ""),
                    str(declared.get("entry") or "run"),
                )
                if declared_ref != (binding.adapter_module, binding.adapter_entry):
                    raise TeamRunDenied(
                        ADAPTER_NOT_REGISTERED,
                        f"步骤 {step_id} 自报适配器与注册目录不一致",
                    )
            role_decision = policy.check_role(binding)
            if not role_decision.allowed:
                raise TeamRunDenied(role_decision.code, role_decision.message)
            bindings[step_id] = binding
        return bindings

    def _build_payload(self, request: TaskRequest, task_id: str, decision,
                       group: str, policy: TeamRunPolicy) -> Dict[str, Any]:
        payload = dict(request.payload or {})
        # task_type 必须进 payload：输入指纹算的是全部字段，恢复时类型被换掉
        # 会得到 TASK_INPUT_CONFLICT，而不是拿旧结果冒充新任务。
        payload["task_type"] = request.task_type
        payload.setdefault("steps", [])
        payload["account_group"] = request.account_group
        payload["ledger_db"] = self.ledger.db_path
        payload["checkpoint_db"] = self.checkpoint_db
        payload["daily_token_limit"] = self.ledger.daily_token_limit
        payload["execution_log"] = str(
            Path(self.service.result_root) / task_id / "execution.jsonl")
        # 鉴权凭据（不含时间戳：同一任务重试时指纹必须稳定）
        payload["access"] = decision.to_stamp()
        # 运行策略与工作流全部由服务端写入；执行器只按这份权威副本运行。
        payload["run_policy"] = policy.stamp()
        steps = [step for step in (payload.get("steps") or []) if isinstance(step, dict)]
        workflow = workflow_payload(
            group, [str(step.get("step_id") or "") for step in steps])
        payload["workflow"] = workflow
        # 跨任务依赖只认服务端台账：链路里每个角色是独立任务，步骤声明的
        # depends_on 指向同链前序角色；执行器不能凭请求体自报"依赖已满足"。
        payload["satisfied_dependencies"] = self._satisfied_dependencies(
            request, workflow, steps, group)
        payload["resume_guard"] = self._build_resume_guard(
            request, decision, workflow, steps)
        logger.info(
            f"分派任务 task={task_id} actor={decision.actor_id} "
            f"subject={decision.subject_id} action={decision.action.value} group={group}")
        return payload

    def _build_resume_guard(self, request: TaskRequest, decision,
                            workflow: Dict[str, Any],
                            steps: List[Dict[str, Any]]) -> Dict[str, Any]:
        """恢复时要重新核对的凭据：权限、输入版本、证据撤回、确认有效期。"""

        source = dict(request.payload or {})
        # 这里不能放时间戳：payload 会参与任务输入指纹，恢复重提必须与
        # 首次提交逐字节一致，否则会被判成 TASK_INPUT_CONFLICT。
        guard: Dict[str, Any] = {
            "workflow_id": workflow.get("workflow_id") or "",
            "input_digest": steps_digest(steps),
            "reauthorized": bool(decision.allowed),
            "required_evidence_refs": _string_list(
                source.get("required_evidence_refs")),
            "revoked_evidence_refs": _string_list(
                source.get("revoked_evidence_refs")),
        }
        confirmation = source.get("confirmation")
        if isinstance(confirmation, dict):
            guard["confirmation"] = {
                "required": bool(confirmation.get("required")),
                "confirmed_at": confirmation.get("confirmed_at"),
                "ttl_seconds": confirmation.get("ttl_seconds"),
                "confirmed_by": str(confirmation.get("confirmed_by") or ""),
            }
        return guard

    def _satisfied_dependencies(self, request: TaskRequest, workflow: Dict[str, Any],
                                steps: List[Dict[str, Any]], group: str) -> List[str]:
        """解析同链前序角色是否真的执行成功。

        链路里每个角色都是**独立任务**，步骤声明的 ``depends_on`` 指向同链的
        前序角色（如 writing → research）。这些前序角色不在当前任务的步骤集合
        里，执行器无法自行判定；请求体自报"依赖已满足"同样不可信。

        因此由分派入口查服务端台账后写入权威副本：同 chain、同 actor/subject、
        前序任务主状态 ``succeeded`` 才算满足。查不到什么都不写，下游步骤会被
        如实阻断，而不是被当作成功放行。
        """

        if group == "base":
            return []
        source = dict(request.payload or {})
        chain_id = str(source.get("chain_id") or source.get("flow_id") or "").strip()
        token = str(request.client_token or "").strip()
        if not chain_id or ":" not in token:
            return []
        prefix = token.rsplit(":", 1)[0]
        declared = workflow.get("steps") or {}
        satisfied: set = set()
        for step in steps:
            entry = declared.get(str(step.get("step_id") or "")) or {}
            for dep in entry.get("depends_on") or []:
                dep = str(dep)
                if dep and dep not in satisfied and self._dependency_succeeded(
                        request, dep, chain_id, prefix):
                    satisfied.add(dep)
        return sorted(satisfied)

    def _dependency_succeeded(self, request: TaskRequest, dep: str,
                              chain_id: str, prefix: str) -> bool:
        actor = int(request.actor_id)
        subject = int(request.subject_id)
        claim = self.idem.peek(actor, f"{prefix}:{dep}") or {}
        task_id = claim.get("task_id")
        row = self.service.store.get(task_id) if task_id else None
        if not row:
            row = self._find_chain_task(actor, subject, chain_id, dep)
        if not row or str(row.get("status") or "") != "succeeded":
            return False
        owner = row.get("owner_actor_id")
        if owner is not None and int(owner) != actor:
            return False
        owner_subject = row.get("owner_subject_id")
        if owner_subject is not None and int(owner_subject) != subject:
            return False
        return True

    def _find_chain_task(self, actor: int, subject: int, chain_id: str,
                         dep: str) -> Optional[Dict[str, Any]]:
        """幂等行过期时的兜底：按 chain + 步骤归属回查台账（只读扫描近期行）。"""

        for row in self.service.store.list_recent(limit=100):
            if str(row.get("trace_id") or "") != chain_id:
                continue
            if row.get("owner_actor_id") is not None and int(row["owner_actor_id"]) != actor:
                continue
            if row.get("owner_subject_id") is not None \
                    and int(row["owner_subject_id"]) != subject:
                continue
            if str(row.get("status") or "") != "succeeded":
                continue
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError):
                continue
            step_ids = {
                str(step.get("step_id") or "")
                for step in (payload.get("steps") or []) if isinstance(step, dict)
            }
            if dep in step_ids or str(payload.get("role_id") or "") == dep:
                return row
        return None

    def _apply_sub_status(self, task_id: str) -> None:
        """把"部分交付 / 等待人工"落成子态，不碰主状态。"""

        row = self.service.store.get(task_id) or {}
        if row.get("status") != "succeeded":
            self.service.store.set_sub_status(task_id, None)
            return
        result = self._result_of(row) or {}
        state = str(result.get("task_state") or "succeeded")
        if state == "partial":
            self.service.store.set_sub_status(task_id, "partial")
        elif state == "waiting_review":
            self.service.store.set_sub_status(task_id, "waiting_review")
        elif state == "waiting_user":
            self.service.store.set_sub_status(task_id, "waiting_user")
        else:
            self.service.store.set_sub_status(task_id, None)

    @staticmethod
    def _result_of(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from services.generation_tasks import _read_result, _required_result_key
        if not row.get("result_path"):
            return None
        return _read_result(Path(row["result_path"]),
                            _required_result_key(row.get("task_type")))


def _string_list(value: Any, limit: int = 200) -> List[str]:
    """只接受字符串列表；其它形态一律忽略（不采信结构化自报）。"""

    if not isinstance(value, (list, tuple)):
        return []
    items: List[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            items.append(text)
        if len(items) >= limit:
            break
    return items


def _fingerprint_of(request: TaskRequest) -> str:
    """内容指纹：复用任务台账的规范化 JSON + SHA-256（与写回幂等同一算法）。"""
    from services.generation_tasks import fingerprint
    return fingerprint(request.content_canonical())


def build_dispatcher(data_dir: Optional[str] = None,
                     relation_gateway: Optional[RelationGateway] = None,
                     daily_token_limit: Optional[int] = None,
                     run_policy: Optional[TeamRunPolicy] = None,
                     role_catalog: Optional[RoleCatalog] = None) -> TeamDispatcher:
    """按生产约定组装一个分派器（测试可自行注入临时目录与网关）。

    未注入网关时使用 ``HttpRelationGateway``：向 Java 内部端点查询真实关系。
    查询失败一律 fail-closed（``decide`` 转成 LOOKUP_UNAVAILABLE），不会因为
    "没配网关"或"后端连不上"而放行跨主体任务。
    """
    from services.generation_tasks import (
        GenerationTaskService, GenerationTaskStore,
    )
    if relation_gateway is None:
        from agent.team.relation_gateway import HttpRelationGateway
        relation_gateway = HttpRelationGateway()

    data = Path(data_dir or getattr(settings, "DATA_DIR", "./data"))
    if not data.is_absolute():
        data = (Path(__file__).resolve().parents[2] / data).resolve()
    data.mkdir(parents=True, exist_ok=True)

    ledger = TaskBudgetLedger(db_path=str(data / "team_budget.db"),
                              daily_token_limit=daily_token_limit)
    store = GenerationTaskStore(db_path=str(data / "generation_tasks.db"))
    service = GenerationTaskService(
        store=store,
        runner_cmd=[sys.executable, "-m", "tasks.team_runner"],
        result_root=str(data / "generation-tasks"),
    )
    return TeamDispatcher(
        service, ledger, AccessGate(relation_gateway),
        checkpoint_db=str(data / "background_tasks.db"),
        idem=TaskIdempotencyStore(db_path=str(data / "team_idempotency.db")),
        run_policy=run_policy,
        role_catalog=role_catalog,
    )
