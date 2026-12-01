# -*- coding: utf-8 -*-
"""知衡总协调的最小闭环：受限计划 → 校验 → 服务端选执行器 → 执行 → 可读状态。

职责边界
--------
1. **只执行已注册工作流**（``WorkflowCatalog``），计划必须通过
   ``validate_plan``；不合法或越权在执行前拒绝，零出站、零 run 落库。
2. **执行器由服务端选**：协调器只从计划取 ``step_id/role_id/inputs``；
   adapter/module/entry 来自注册目录与角色规格，计划里出现就拒绝。
3. **状态只有一个推导点**：``_derive_state``。接口层只读它的结果，
   不各自判断"这是候选还是待审"。
4. **人工确认只写 review 行**：``confirm`` 永不修改 ``publication_allowed``，
   ``ready_for_publish`` 是读取时按双门禁现算的展示字段：程序门禁通过 +
   有效整篇采用 + 全部论断采用 + 专业审核记录，缺一不可；它不等于"已发布"。
5. **模板 planner 是可替换点**：换成模型 planner 时，校验器、执行器选择、
   run 存储都不改；本轮不得表述为"协调层已能自主规划"。

修订上限由计划声明（当前 1 次），复核仍不过就停在待人工复核，不循环生成。
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from agent.team.access_gate import AccessGate
from agent.team.evidence_visibility import (
    DEFAULT_USAGE,
    EvidenceVisibility,
    EvidenceVisibilityError,
    RegistryEvidenceVisibility,
)
from agent.team.contracts import (
    AccessAction,
    BudgetExhausted,
    BudgetLimits,
    TaskRequest,
    TeamTaskOutcome,
)
from agent.team.roles.content.chain import (
    _records_for_binding,
    _slim_research,
    load_content_specs,
)
from agent.team.step_context import (
    build_step_context,
    latest_step_row,
    ledger_usage,
)
from agent.team.team_policy import (
    ROLE_NOT_ENABLED,
    RUNNER_NOT_REGISTERED,
    RoleCatalog,
    TeamRunPolicy,
    resolve_runner_group,
)
from agent.team.workflow_catalog import (
    SCOPE_ADMIN,
    SCOPE_USER,
    WorkflowCatalog,
    WorkflowDefinition,
)
from agent.team.version_stamp import build_version_stamp
from agent.team.workflow_plan import plan_digest, validate_plan
from agent.team.workflow_run_store import (
    ERR_RUN_STORE_WRITE_FAILED,
    RunStoreError,
    WorkflowRunStore,
    _dump,
    loads,
)
from services.article_review import (
    ACTIVE as APPROVAL_ACTIVE,
    INVALIDATED as APPROVAL_INVALIDATED,
    SUPPORTED_DECISIONS as CLAIM_DECISIONS,
    build_claim_packet,
    claim_snapshot,
    content_identity,
    evaluate_approval,
    publication_gate,
)
from config.settings import settings
from services.generation_tasks import fingerprint
from utils.log_config import get_logger

logger = get_logger("team_workflow_coordinator")

ADMIN_ACTORS_ENV = "NUTRIPRO_WORKFLOW_ADMIN_ACTORS"

# 稳定错误码（协调层）
ERR_RUN_NOT_FOUND = "RUN_NOT_FOUND"
ERR_RUN_INPUT_DRIFT = "RUN_INPUT_DRIFT"
ERR_ADMIN_ENTRY_DISABLED = "ADMIN_ENTRY_DISABLED"
ERR_ADMIN_FORBIDDEN = "ADMIN_FORBIDDEN"
ERR_REVIEW_INVALID = "RUN_REVIEW_INVALID"
ERR_REVIEW_NOT_ALLOWED = "RUN_NOT_REVIEWABLE"
ERR_CLAIM_NOT_FOUND = "CLAIM_NOT_FOUND"
ERR_CLAIM_REVIEW_INVALID = "CLAIM_REVIEW_INVALID"
ERR_PROFESSIONAL_REVIEW_NOT_SUPPORTED = "PROFESSIONAL_REVIEW_NOT_SUPPORTED"
ERR_STEP_ARTIFACT_MISSING = "STEP_ARTIFACT_MISSING"
ERR_STEP_BLOCKED = "STEP_BLOCKED"

REVIEW_DECISIONS = ("approve", "reject", "needs_changes")


class CoordinatorError(RuntimeError):
    """协调层拒绝。``http_status`` 由入口层直接映射，文案不参与判定。"""

    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class RunNotFound(CoordinatorError):
    """run 不存在或调用方无权读取。两者对外完全同构。"""

    def __init__(self) -> None:
        super().__init__(ERR_RUN_NOT_FOUND, "工作流不存在或无权访问", 404)


class RunStoreWriteFailed(CoordinatorError):
    def __init__(self, operation: str, detail: str = "") -> None:
        message = "工作流状态保存失败"
        if detail:
            message = f"{message}：{detail}"
        super().__init__(ERR_RUN_STORE_WRITE_FAILED, message, 503)
        self.operation = operation


class ArticleCoordinator:
    """文章候选工作流的协调器（同步）。"""

    def __init__(self, dispatcher, store: WorkflowRunStore, *,
                 catalog: Optional[WorkflowCatalog] = None,
                 role_catalog: Optional[RoleCatalog] = None,
                 run_policy: Optional[TeamRunPolicy] = None,
                 specs: Optional[Mapping[str, Any]] = None,
                 gate: Optional[AccessGate] = None,
                 admin_actors: Optional[Iterable[int]] = None,
                 allowed_workflows: Optional[Iterable[str]] = None,
                 evidence_visibility: Optional[EvidenceVisibility] = None) -> None:
        self.dispatcher = dispatcher
        self.store = store
        self._catalog = catalog
        self._roles = role_catalog
        self._policy = run_policy
        self._specs = specs
        self.gate = gate or AccessGate()
        self._evidence_visibility = evidence_visibility
        self.admin_actors = frozenset(
            int(item) for item in (admin_actors or ())
        )
        self.allowed_workflows = (
            tuple(allowed_workflows) if allowed_workflows is not None else None)

    # ---------------- 延迟解析（避免 import 期读环境/文件） ----------------

    @property
    def catalog(self) -> WorkflowCatalog:
        if self._catalog is None:
            self._catalog = WorkflowCatalog.from_env()
        return self._catalog

    @property
    def role_catalog(self) -> RoleCatalog:
        if self._roles is None:
            self._roles = RoleCatalog.from_registry()
        return self._roles

    @property
    def run_policy(self) -> TeamRunPolicy:
        if self._policy is None:
            self._policy = TeamRunPolicy.from_env()
        return self._policy

    @property
    def specs(self) -> Dict[str, Any]:
        if self._specs is None:
            self._specs = load_content_specs()
        return self._specs

    @property
    def evidence_visibility(self) -> EvidenceVisibility:
        """生产默认从知识治理台账解析；测试可注入固定实现。"""
        if self._evidence_visibility is None:
            self._evidence_visibility = RegistryEvidenceVisibility()
        return self._evidence_visibility

    # ================================================================
    # 提交
    # ================================================================

    def submit(self, plan: Any, *, actor_id: int, subject_id: int,
               entry: str = SCOPE_ADMIN,
               client_token: Optional[str] = None) -> Dict[str, Any]:
        """校验并执行一份受限计划。

        证据可见集**只由服务端解析**（actor/subject/用途），不接受调用方传入；
        解析失败即拒绝，不会退化成"空集放行"。

        拒绝顺序：管理入口 → 证据可见集 → 计划校验（含工作流闸/角色目录/
        引用/预算）→ 角色运行闸 → 执行器组 → （重复提交复用）→ run 落库 →
        逐步分派。前面任何一步失败都不会产生出站调用或 run 行。
        """

        self._require_admin(actor_id)

        visible = self._visible_refs_for(
            plan, actor_id=actor_id, subject_id=subject_id)
        normalized = validate_plan(
            plan, catalog=self.catalog, role_catalog=self.role_catalog,
            specs=self.specs, visible_refs=visible, scope=entry,
            allowed=self.allowed_workflows,
        )
        workflow = self.catalog.get(normalized["workflow_id"])
        assert workflow is not None
        self._ensure_executor(workflow)
        self._check_roles(normalized, workflow)

        digest = plan_digest(normalized)
        token = str(client_token or "").strip() or None
        if token:
            existing = self.store.find_by_token(int(actor_id), token)
            if existing is not None:
                if str(existing.get("plan_digest") or "") != digest:
                    raise CoordinatorError(
                        ERR_RUN_INPUT_DRIFT,
                        "同一 client_token 提交了不同的计划", 409)
                return self._view(existing, self.store.steps(existing["run_id"]),
                                  actor_id=actor_id, subject_id=subject_id,
                                  scope=entry, replayed=True)

        run_id = uuid.uuid4().hex
        stamp = build_version_stamp(workflow, self.specs)
        versions = stamp["versions"]
        run = {
            "run_id": run_id,
            "workflow_id": normalized["workflow_id"],
            "entry": entry,
            "actor_id": int(actor_id),
            "subject_id": int(subject_id),
            "status": "running",
            "display_state": "running",
            "stage": "executing",
            "chain_id": run_id,
            "plan_json": _dump(normalized),
            "plan_digest": digest,
            "revision_count": 0,
            "client_token": token,
            # 版本戳只由服务端计算；重启后从库里读回，不按当前配置重算。
            "workflow_version": versions["workflow_version"],
            "profile_version": versions["profile_version"],
            "rule_version": versions["rule_version"],
            "budget_snapshot_json": _dump(stamp["budget_snapshot"]),
        }
        try:
            self.store.create(run)
        except RunStoreError as exc:
            # 不返回 run_id、不派发任何步骤：调用方可以安全重试。
            raise RunStoreWriteFailed("create", str(exc)) from exc

        run["_resume"] = False
        control = self._execute(run, normalized, workflow)
        return self._view(self.store.get(run_id) or run,
                          self.store.steps(run_id), actor_id=actor_id,
                          subject_id=subject_id, scope=entry,
                          control=control)

    def _visible_refs_for(self, plan: Any, *, actor_id: int,
                          subject_id: int) -> frozenset[str]:
        """按服务端台账解析可见证据；失败一律拒绝，不返回空集放行。"""

        raw = plan if isinstance(plan, Mapping) else {}
        workflow = self.catalog.get(str(raw.get("workflow_id") or ""))
        usage = (workflow.evidence_usage if workflow is not None
                 else DEFAULT_USAGE)
        try:
            return self.evidence_visibility.visible_refs(
                actor_id=int(actor_id), subject_id=int(subject_id),
                usage=usage, gate=self.gate)
        except EvidenceVisibilityError as exc:
            raise CoordinatorError(exc.code, exc.message,
                                   exc.http_status) from exc

    # ================================================================
    # 执行
    # ================================================================

    def _execute(self, run: Dict[str, Any], plan: Dict[str, Any],
                 workflow: WorkflowDefinition) -> Dict[str, Any]:
        run_id = run["run_id"]
        revision = int(run.get("revision_count") or 0)
        revision_max = int((plan.get("revision") or {}).get("max") or 0)
        resume = bool(run.get("_resume"))
        feedback = ""
        control: Dict[str, Any] = {"kind": "done"}

        while True:
            control = self._run_revision(run, plan, workflow, revision,
                                         feedback=feedback, resume=resume)
            if control["kind"] != "retry_revision":
                break
            if revision >= revision_max:
                break
            revision += 1
            feedback = str(control.get("feedback") or "")
            resume = True
            try:
                self.store.update_run(run_id, revision_count=revision,
                                      stage=f"revision-{revision}")
            except RunStoreError as exc:
                raise RunStoreWriteFailed("update_run", str(exc)) from exc

        self._finalize(run, plan, workflow, revision)
        return control

    def _run_revision(self, run: Dict[str, Any], plan: Dict[str, Any],
                      workflow: WorkflowDefinition, revision: int, *,
                      feedback: str, resume: bool) -> Dict[str, Any]:
        """跑一轮步骤；返回 ``done`` / ``failed`` / ``retry_revision``。"""

        run_id = run["run_id"]
        actor_id = int(run["actor_id"])
        subject_id = int(run["subject_id"])
        chain_id = str(run.get("chain_id") or run_id)
        rows = {(int(row["revision"]), str(row["step_id"])): row
                for row in self.store.steps(run_id)}
        outputs: Dict[str, Dict[str, Any]] = {}

        for step in plan["steps"]:
            step_id = str(step["step_id"])
            role_id = str(step["role_id"])
            spec = self.specs.get(role_id)
            if spec is None:
                return self._record_failure(
                    run, revision, step, ROLE_NOT_ENABLED,
                    f"角色 {role_id} 缺少服务端执行规格")

            # 修订轮只重跑工作流声明的 revision_steps，其余复用上一轮产物。
            if revision > 0 and step_id not in workflow.revision_steps:
                reused = _latest_success(rows, step_id)
                if reused is None:
                    return {"kind": "interrupted"}
                outputs[step_id] = loads(reused.get("output_json")) or {}
                continue

            token = self._token_for(chain_id, step_id, revision)
            inputs = self._inputs_for(step, outputs, feedback)
            payload = self._step_payload(step, spec, chain_id, inputs)
            payload_fingerprint = fingerprint({
                "role_id": role_id,
                "inputs": inputs,
                "token": token,
            })

            existing = rows.get((revision, step_id))
            if resume and existing and existing.get("status") == "succeeded":
                if self._task_still_succeeded(existing, actor_id):
                    outputs[step_id] = loads(existing.get("output_json")) or {}
                    continue
            if resume and existing and existing.get("payload_fingerprint") \
                    and str(existing["payload_fingerprint"]) != payload_fingerprint:
                raise CoordinatorError(
                    ERR_RUN_INPUT_DRIFT,
                    f"步骤 {step_id} 的输入与服务端记录不一致", 409)

            # 先落 pending（token + 指纹），再派发：进程被杀后可用同 token 取回。
            try:
                self.store.upsert_step(
                    run_id, revision, step_id,
                    role_id=role_id, status="pending", state=None,
                    token=token, payload_json=payload,
                    payload_fingerprint=payload_fingerprint,
                )
            except RunStoreError as exc:
                raise RunStoreWriteFailed("upsert_step", str(exc)) from exc

            request = TaskRequest(
                actor_id=actor_id,
                subject_id=subject_id,
                action=spec.action,
                task_type="team_chain_v1",
                payload=payload,
                limits=BudgetLimits(max_tokens=spec.budget.max_tokens,
                                    max_calls=spec.budget.max_calls),
                account_group=f"content:{actor_id}",
                trace_id=chain_id,
                client_token=token,
                versions=_versions_of(run),
                budget_snapshot=_budget_snapshot_of(run),
            )
            outcome = self._dispatch(request, run, revision, step)
            if outcome is None:
                return {"kind": "failed"}
            outputs[step_id] = outcome

        # 一轮跑完：只有"核查有产物但被阻断"才触发一次修订，且不循环。
        rows = {(int(row["revision"]), str(row["step_id"])): row
                for row in self.store.steps(run_id)}
        ver = rows.get((revision, "verification"))
        revision_max = int((plan.get("revision") or {}).get("max") or 0)
        if ver is not None and str(ver.get("state") or "") == "completed_with_blockers" \
                and int(ver.get("artifact_valid") or 0) and revision < revision_max:
            return {"kind": "retry_revision",
                    "feedback": self._feedback_of(ver)}
        return {"kind": "done" if not _failed_row(rows, revision) else "failed"}

    def _dispatch(self, request: TaskRequest, run: Dict[str, Any],
                  revision: int, step: Dict[str, Any]
                  ) -> Optional[Dict[str, Any]]:
        """派发一个步骤并落结果；成功返回步骤产物，失败返回 None。"""

        step_id = str(step["step_id"])
        try:
            outcome = self.dispatcher.submit(request)
        except BudgetExhausted as exc:
            self._record_failure(run, revision, step, exc.code, str(exc))
            return None
        except CoordinatorError:
            raise
        except Exception as exc:  # noqa: BLE001 - 带 code 的拒绝也要如实落库
            code = str(getattr(exc, "code", "") or "")
            if not code:
                logger.exception("步骤派发失败 run=%s step=%s", run["run_id"], step_id)
                code = "STEP_DISPATCH_FAILED"
            self._record_failure(run, revision, step, code, str(exc))
            return None

        if not outcome.ok:
            self._record_outcome(run, revision, step, request, outcome,
                                 error_code=outcome.error_code or "STEP_FAILED",
                                 error_message=outcome.error_message)
            return None

        step_output = self._output_of_step(outcome, step_id)
        if step_output is None:
            self._record_outcome(run, revision, step, request, outcome,
                                 error_code=ERR_STEP_ARTIFACT_MISSING,
                                 error_message="任务成功但没有步骤产物")
            return None
        state = str(step_output.get("state") or "completed")
        if state in ("skipped", "blocked", "failed"):
            self._record_outcome(
                run, revision, step, request, outcome,
                step_output=step_output,
                error_code=str(step_output.get("skipped_reason") or ERR_STEP_BLOCKED),
                error_message=f"{step_id} 未实际执行：{state}",
            )
            return None
        self._record_outcome(run, revision, step, request, outcome,
                             step_output=step_output)
        return step_output.get("output") or {}

    def _record_outcome(self, run: Dict[str, Any], revision: int,
                        step: Dict[str, Any], request: TaskRequest,
                        outcome: TeamTaskOutcome,
                        step_output: Optional[Dict[str, Any]] = None,
                        error_code: str = "", error_message: str = "") -> None:
        output = (step_output or {}).get("output") if step_output else None
        if str(outcome.status or "") == "interrupted":
            status = "interrupted"          # 中断是可恢复结局，不降级成 failed
        elif error_code:
            status = "failed"
        else:
            status = outcome.status
        record = {
            "status": status,
            "state": str((step_output or {}).get("state") or "") or None,
            "task_id": outcome.task_id,
            "token": request.client_token,
            "output_json": output if step_output else None,
            "blockers_json": _blockers_of(step_output),
            "artifact_valid": int(bool((step_output or {}).get("artifact_valid"))),
            "publishable": int(bool((step_output or {}).get("publishable"))),
            "error_code": error_code or None,
            "error_message": error_message or None,
            "attempt": int(outcome.attempt or 1),
        }
        try:
            self.store.upsert_step(run["run_id"], revision,
                                   str(step["step_id"]),
                                   role_id=str(step["role_id"]), **record)
        except RunStoreError as exc:
            raise RunStoreWriteFailed("upsert_step", str(exc)) from exc

    def _record_failure(self, run: Dict[str, Any], revision: int,
                        step: Dict[str, Any], code: str,
                        message: str) -> Dict[str, Any]:
        try:
            self.store.upsert_step(
                run["run_id"], revision, str(step["step_id"]),
                role_id=str(step["role_id"]), status="failed",
                state="failed", error_code=code, error_message=message,
            )
        except RunStoreError as exc:
            raise RunStoreWriteFailed("upsert_step", str(exc)) from exc
        return {"kind": "failed"}

    def _finalize(self, run: Dict[str, Any], plan: Dict[str, Any],
                  workflow: WorkflowDefinition, revision: int) -> None:
        run_id = run["run_id"]
        records = self.store.steps(run_id)
        derived = self._derive_state(
            workflow, records,
            revision_max=int((plan.get("revision") or {}).get("max") or 0))
        summary = self._summary(records, derived)
        try:
            self.store.finish(
                run_id,
                status=derived["status"],
                display_state=derived["display_state"],
                result={"steps": _result_refs(records),
                        "publication_allowed": derived["publication_allowed"]},
                summary=summary,
                error_code=derived.get("error_code") or "",
                message=derived.get("message") or "",
                revision_count=int(revision),
            )
        except RunStoreError as exc:
            # run 行留 running：status 只读推导仍能给出一致结论，recover 可再收口。
            raise RunStoreWriteFailed("finish", str(exc)) from exc

    # ================================================================
    # 状态推导（唯一处）
    # ================================================================

    @staticmethod
    def _derive_state(workflow: WorkflowDefinition, records: Sequence[Mapping[str, Any]],
                      *, revision_max: int = 1) -> Dict[str, Any]:
        """把持久化步骤记录映射成四态。**接口层不得另行推导。**

        映射口径：
        - 研究/写作未成功，或核查失败 → ``failed``
        - 核查有产物但被阻断（completed_with_blockers）→ ``waiting_review``
        - 核查完成且产物有效 → ``succeeded``（候选资格，不等于可发布）
        - 核查 partial → ``partial``
        - 有步骤没跑完 → ``interrupted``
        """

        latest: Dict[str, Mapping[str, Any]] = {}
        for row in records or []:
            sid = str(row.get("step_id") or "")
            if not sid:
                continue
            current = latest.get(sid)
            if current is None or int(row.get("revision") or 0) >= int(
                    current.get("revision") or 0):
                latest[sid] = row

        # 按工作流顺序检查：先碰到"已失败"就判 failed；只有"该跑的还没跑"
        # 才是 interrupted（失败步骤的下游本来就不会有记录）。
        for sid in workflow.step_ids:
            row = latest.get(sid)
            if row is None:
                return _state("interrupted", "interrupted")
            if sid == "verification":
                break
            if str(row.get("status") or "") == "interrupted":
                return _state("interrupted", "interrupted")
            if str(row.get("status") or "") != "succeeded" \
                    or str(row.get("state") or "") != "completed":
                return _state("failed", "failed",
                              error_code=str(row.get("error_code") or ""),
                              message=str(row.get("error_message") or "") or
                              f"{sid} 未成功完成")

        ver = latest["verification"]
        status = str(ver.get("status") or "")
        state = str(ver.get("state") or "")
        if status == "interrupted":
            return _state("interrupted", "interrupted")
        if status != "succeeded":
            return _state("failed", "failed",
                          error_code=str(ver.get("error_code") or ""),
                          message=str(ver.get("error_message") or ""))
        if state == "completed_with_blockers":
            return _state(
                "waiting_review", "pending_review",
                revision_exhausted=int(ver.get("revision") or 0) >= revision_max,
                error_code=str(ver.get("error_code") or ""),
            )
        if state == "partial":
            return _state("partial", "partial")
        if state == "waiting":
            return _state("waiting_review", "pending_review")
        if state == "completed" and int(ver.get("artifact_valid") or 0):
            return _state("succeeded", "candidate",
                          publication_allowed=bool(ver.get("publishable")))
        return _state("failed", "failed",
                      error_code=str(ver.get("error_code") or "") or ERR_STEP_ARTIFACT_MISSING,
                      message="核查完成但产物无效")

    # ================================================================
    # 查询 / 确认 / 恢复
    # ================================================================

    def status(self, run_id: str, *, actor_id: int,
               subject_id: Optional[int] = None,
               scope: str = SCOPE_ADMIN) -> Dict[str, Any]:
        if scope == SCOPE_ADMIN:
            # 管理视图带计划、内部错误与完整步骤记录，只给管理身份。
            self._require_admin(actor_id)
        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        return self._view(run, self.store.steps(run_id), actor_id=actor_id,
                          subject_id=subject_id, scope=scope)

    def step_context(self, run_id: str, step_id: str, *, actor_id: int,
                     subject_id: Optional[int] = None,
                     scope: str = SCOPE_USER,
                     usage_reader: Optional[Callable[[Optional[str]],
                                                     Dict[str, Any]]] = None,
                     ) -> Dict[str, Any]:
        """单个步骤的真实上下文：只读投影。

        越权与不存在都抛 ``RunNotFound``；未知 step_id 也走同一 404，
        避免"多一个上下文接口就多一处可枚举的返回差异"。
        """

        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        records = self.store.steps(run_id)
        row = latest_step_row(records, step_id)
        if row is None:
            raise RunNotFound()
        plan = loads(run.get("plan_json")) or {}
        visible = None
        try:
            visible = self._visible_refs_for(
                plan, actor_id=actor_id,
                subject_id=int(run.get("subject_id") or subject_id or actor_id))
        except CoordinatorError:
            # 台账不可读时仍可看输入与缺口，但只把可见集标成 unavailable，
            # 不谎报"证据已被撤回"。
            logger.warning("步骤上下文解析证据可见集失败 run=%s step=%s",
                           run_id, step_id)
        reader = usage_reader or ledger_usage
        context = build_step_context(
            run=run, records=records, step_id=step_id, visible_refs=visible,
            usage=reader(row.get("task_id")),
            projected_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        if context is None:
            raise RunNotFound()
        return context

    def confirm(self, run_id: str, *, actor_id: int, decision: str,
                note: str = "", subject_id: Optional[int] = None,
                scope: str = SCOPE_ADMIN) -> Dict[str, Any]:
        """记录人工复核决定。**只写 review 行，绝不改 publication_allowed。**"""

        self._require_admin(actor_id)
        if decision not in REVIEW_DECISIONS:
            raise CoordinatorError(
                ERR_REVIEW_INVALID,
                f"decision 只能是 {', '.join(REVIEW_DECISIONS)}", 400)
        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        records = self.store.steps(run_id)
        effective = self._effective_state(run, records)
        if effective["status"] not in ("succeeded", "waiting_review", "partial"):
            raise CoordinatorError(
                ERR_REVIEW_NOT_ALLOWED, "当前状态不接受人工复核", 409)

        # P07：复核前先取当前正文/证据身份，把旧批准中已失效的持久化。
        identity = content_identity(run, records)
        active_claims = self.store.active_claim_reviews(run_id)
        packet = build_claim_packet(identity, active_claims)
        plan = loads(run.get("plan_json")) or {}
        visible, visibility_error = self._current_visible_refs(
            plan, run, actor_id=actor_id, subject_id=subject_id)
        previous = self.store.active_review(run_id)
        previous_state = evaluate_approval(
            previous, identity, visible, visibility_error)
        if previous is not None and previous_state["status"] == APPROVAL_INVALIDATED:
            try:
                self.store.invalidate_reviews(
                    run_id, ",".join(previous_state["reasons"]))
            except RunStoreError as exc:
                raise RunStoreWriteFailed("invalidate_reviews", str(exc)) from exc

        provisional = {"status": APPROVAL_ACTIVE, "decision": decision,
                       "reasons": []}
        verification_row = _latest_rows(records).get("verification") or {}
        gate = publication_gate(
            program_allowed=bool(effective.get("publication_allowed")),
            artifact_valid=bool(int(verification_row.get("artifact_valid") or 0)),
            hard_blockers=len(loads(verification_row.get("blockers_json")) or []),
            approval=provisional, claim_packet=packet,
            professional_reviews=self.store.reviews(run_id), identity=identity)

        binding = {
            "content_sha256": str(identity.get("article_sha256") or ""),
            "content_version": str(identity.get("content_version") or ""),
            "evidence_version": str(identity.get("evidence_version") or ""),
            "evidence_pack_id": str(identity.get("evidence_pack_id") or ""),
            "evidence_digest": str(identity.get("evidence_digest") or ""),
            "source_status_digest": str(identity.get("source_status_digest") or ""),
            "claim_snapshot": claim_snapshot(identity),
            "gate_snapshot": gate,
            "review_scope": "coordinator_adoption",
        }
        try:
            review = self.store.add_review(
                run_id, actor_id=int(actor_id), decision=decision,
                note=str(note or ""), **binding)
        except RunStoreError as exc:
            raise RunStoreWriteFailed("add_review", str(exc)) from exc
        view = self._view(self.store.get(run_id) or run,
                          self.store.steps(run_id), actor_id=actor_id,
                          subject_id=subject_id, scope=scope)
        view["review_written"] = review
        return view

    def recover(self, run_id: str, *, actor_id: int,
                subject_id: Optional[int] = None) -> Dict[str, Any]:
        """重启/中断后重新收口：重新鉴权、重新校验计划、复用已成功步骤。"""

        self._require_admin(actor_id)
        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        plan = loads(run.get("plan_json")) or {}
        # 证据可能在中断期间被撤回：恢复前必须按当前台账重新解析，
        # 不能沿用提交时的可见集，也不能因为"库里已有 run"就跳过。
        visible = self._visible_refs_for(
            plan, actor_id=actor_id,
            subject_id=int(run.get("subject_id") or subject_id or actor_id))
        normalized = validate_plan(
            plan, catalog=self.catalog, role_catalog=self.role_catalog,
            specs=self.specs, visible_refs=visible,
            scope=str(run.get("entry") or SCOPE_ADMIN),
            allowed=self.allowed_workflows,
        )
        workflow = self.catalog.get(normalized["workflow_id"])
        assert workflow is not None
        self._ensure_executor(workflow)
        self._check_roles(normalized, workflow)
        if plan_digest(normalized) != str(run.get("plan_digest") or ""):
            raise CoordinatorError(ERR_RUN_INPUT_DRIFT, "计划与服务端记录不一致", 409)

        run["_resume"] = True
        self._execute(run, normalized, workflow)
        fresh = self.store.get(run_id) or run
        return self._view(fresh, self.store.steps(run_id), actor_id=actor_id,
                          subject_id=subject_id,
                          scope=str(run.get("entry") or SCOPE_ADMIN),
                          recovered=True)

    def claim_review_packet(self, run_id: str, *, actor_id: int,
                            subject_id: Optional[int] = None
                            ) -> Dict[str, Any]:
        """管理端逐论断审核视图（只读）。

        与 ``status`` 共用同一身份快照与批准有效性判定，避免页面看到的
        支持状态和 run 视图里的结论不一致。
        """

        self._require_admin(actor_id)
        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        records = self.store.steps(run_id)
        identity = content_identity(run, records)
        packet = build_claim_packet(
            identity, self.store.active_claim_reviews(run_id))
        plan = loads(run.get("plan_json")) or {}
        visible, visibility_error = self._current_visible_refs(
            plan, run, actor_id=actor_id, subject_id=subject_id)
        approval_state = evaluate_approval(
            self.store.active_review(run_id), identity, visible,
            visibility_error)
        verification = _latest_rows(records).get("verification") or {}
        effective = self._effective_state(run, records)
        blockers = loads(verification.get("blockers_json")) or []
        gate = publication_gate(
            program_allowed=bool(effective.get("publication_allowed")),
            artifact_valid=bool(int(verification.get("artifact_valid") or 0)),
            hard_blockers=len(blockers),
            approval=approval_state, claim_packet=packet,
            professional_reviews=self.store.reviews(run_id), identity=identity)
        return {
            "run_id": str(run.get("run_id") or ""),
            "workflow_id": str(run.get("workflow_id") or ""),
            "status": effective["status"],
            "display_state": effective["display_state"],
            "schema": packet.get("schema"),
            "identity": packet.get("identity"),
            "claims": packet.get("claims") or [],
            "counts": packet.get("counts") or {},
            "all_claims_adopted": bool(packet.get("all_claims_adopted")),
            "approval": {
                "status": approval_state["status"],
                "reasons": list(approval_state.get("reasons") or []),
                "review": _approval_view(approval_state.get("review")),
            },
            "review_status": _review_status(approval_state),
            "publication_gate": gate,
            "publication_status": gate["publication_status"],
            "ready_for_publish": bool(gate["ready_for_publish"]),
            "published": False,
            "capability_boundary": packet.get("capability_boundary"),
        }

    def record_claim_review(self, run_id: str, claim_id: str, *,
                            actor_id: int, decision: str,
                            reason: str = "",
                            subject_id: Optional[int] = None
                            ) -> Dict[str, Any]:
        """记录单个论断的采用/驳回；同一 claim 重复决定只保留一条 active。"""

        self._require_admin(actor_id)
        decision = str(decision or "").strip()
        if decision not in CLAIM_DECISIONS:
            raise CoordinatorError(
                ERR_CLAIM_REVIEW_INVALID,
                f"decision 只能是 {', '.join(CLAIM_DECISIONS)}", 400)
        run = self.store.get(run_id)
        if run is None or not self._may_read(run, actor_id, subject_id):
            raise RunNotFound()
        records = self.store.steps(run_id)
        effective = self._effective_state(run, records)
        if effective["status"] not in ("succeeded", "waiting_review", "partial"):
            raise CoordinatorError(
                ERR_REVIEW_NOT_ALLOWED, "当前状态不接受逐论断审核", 409)
        identity = content_identity(run, records)
        claim = None
        for item in identity.get("claims") or []:
            if str(item.get("claim_id") or "") == str(claim_id):
                claim = item
                break
        if claim is None:
            raise CoordinatorError(ERR_CLAIM_NOT_FOUND, "论断不存在", 404)

        # 内容或证据已经变化时，旧批准先持久化失效，再记录新的论断决定。
        plan = loads(run.get("plan_json")) or {}
        visible, visibility_error = self._current_visible_refs(
            plan, run, actor_id=actor_id, subject_id=subject_id)
        previous = self.store.active_review(run_id)
        previous_state = evaluate_approval(
            previous, identity, visible, visibility_error)
        if previous is not None and previous_state["status"] == APPROVAL_INVALIDATED:
            try:
                self.store.invalidate_reviews(
                    run_id, ",".join(previous_state["reasons"]))
            except RunStoreError as exc:
                raise RunStoreWriteFailed("invalidate_reviews", str(exc)) from exc

        from services.article_review import claim_fingerprint
        try:
            written = self.store.add_claim_review(
                run_id, claim_id=str(claim_id), actor_id=int(actor_id),
                decision=decision, reason=str(reason or ""),
                content_sha256=str(identity.get("article_sha256") or ""),
                content_version=str(identity.get("content_version") or ""),
                evidence_version=str(identity.get("evidence_version") or ""),
                claim_fingerprint=claim_fingerprint(claim),
            )
        except RunStoreError as exc:
            raise RunStoreWriteFailed("add_claim_review", str(exc)) from exc
        view = self.claim_review_packet(
            run_id, actor_id=actor_id, subject_id=subject_id)
        view["claim_review_written"] = written
        return view

    def _current_visible_refs(self, plan: Mapping[str, Any],
                              run: Mapping[str, Any], *, actor_id: int,
                              subject_id: Optional[int]
                              ) -> tuple[Optional[Iterable[str]], str]:
        """当前可见来源；不可读时返回错误码，调用方必须 fail-closed。"""

        effective_subject = int(
            run.get("subject_id") or subject_id or actor_id)
        try:
            visible = self._visible_refs_for(
                plan, actor_id=actor_id, subject_id=effective_subject)
            return visible, ""
        except CoordinatorError as exc:
            logger.warning("审核视图解析证据可见集失败 run=%s code=%s",
                           run.get("run_id"), exc.code)
            return None, exc.code

    # ================================================================
    # 视图
    # ================================================================

    def _effective_state(self, run: Mapping[str, Any],
                         records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """终态以落库为准；run 行仍 running 时用记录在内存推导（不写库）。"""

        plan = loads(run.get("plan_json")) or {}
        revision_max = int((plan.get("revision") or {}).get("max") or 0)
        workflow = self.catalog.get(str(run.get("workflow_id") or ""))
        derived = self._derive_state(workflow, records, revision_max=revision_max) \
            if workflow is not None else _state("failed", "failed")
        if str(run.get("status") or "") == "running":
            return derived
        if derived["status"] == "interrupted":
            return _state(str(run.get("status") or "failed"),
                          str(run.get("display_state") or "failed"))
        return derived

    def _view(self, run: Mapping[str, Any], records: Sequence[Mapping[str, Any]], *,
              actor_id: int, subject_id: Optional[int], scope: str,
              replayed: bool = False, recovered: bool = False,
              control: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        effective = self._effective_state(run, records)
        stale = str(run.get("status") or "") == "running" \
            and effective["status"] != "interrupted"
        run_id = str(run.get("run_id") or "")
        review = self.store.latest_review(run_id)
        plan = loads(run.get("plan_json")) or {}
        workflow = self.catalog.get(str(run.get("workflow_id") or ""))
        latest = _latest_rows(records)
        writing = latest.get("writing") or {}
        verification = latest.get("verification") or {}
        writing_output = loads(writing.get("output_json")) or {}
        verification_output = loads(verification.get("output_json")) or {}
        blockers = loads(verification.get("blockers_json")) or []
        publication_allowed = bool(effective.get("publication_allowed"))

        # P07：逐论断视图 + 批准版本绑定。读取时按当前身份快照判定旧批准
        # 是否失效；不修改 publication_allowed，也不产生发布动作。
        identity = content_identity(run, records)
        packet = build_claim_packet(
            identity, self.store.active_claim_reviews(run_id))
        visible: Optional[Iterable[str]] = None
        visibility_error = ""
        if scope == SCOPE_ADMIN:
            visible, visibility_error = self._current_visible_refs(
                plan, run, actor_id=actor_id, subject_id=subject_id)
        approval_state = evaluate_approval(
            self.store.active_review(run_id), identity, visible,
            visibility_error)
        gate = publication_gate(
            program_allowed=publication_allowed,
            artifact_valid=bool(int(verification.get("artifact_valid") or 0)),
            hard_blockers=len(blockers),
            approval=approval_state, claim_packet=packet,
            professional_reviews=self.store.reviews(run_id), identity=identity)
        ready = bool(gate["ready_for_publish"])
        review_status = _review_status(approval_state)

        data: Dict[str, Any] = {
            "run_id": run_id,
            "workflow_id": str(run.get("workflow_id") or ""),
            "status": effective["status"],
            "display_state": effective["display_state"],
            "stage": str(run.get("stage") or ""),
            "revision_count": int(run.get("revision_count") or 0),
            "revision_exhausted": bool(effective.get("revision_exhausted")),
            "publication_allowed": publication_allowed,
            "ready_for_publish": ready,
            "published": False,
            "publication_status": gate["publication_status"],
            "review_status": review_status,
            "professional_review": {
                "status": gate["professional_review_status"],
                "reviewer": gate["professional_reviewer"],
                "complete": gate["professional_review_complete"],
            },
            "publication_gate": gate,
            "claim_summary": dict(packet.get("counts") or {}),
            "evidence_refs": list(plan.get("evidence_refs") or []),
            "steps": [
                {
                    "step_id": sid,
                    "role_id": str(latest[sid].get("role_id") or ""),
                    "revision": int(latest[sid].get("revision") or 0),
                    "status": str(latest[sid].get("status") or ""),
                    "state": latest[sid].get("state"),
                    "task_id": latest[sid].get("task_id"),
                    "error_code": latest[sid].get("error_code"),
                }
                for sid in (workflow.step_ids if workflow is not None
                            else tuple(sorted(latest)))
                if sid in latest
            ],
            "blockers": blockers,
            "candidate": {
                "article": writing_output.get("article") or "",
                "chars": len(writing_output.get("article") or ""),
                "writing_task_id": writing.get("task_id"),
                "verification_task_id": verification.get("task_id"),
                "verification": {
                    "state": verification.get("state"),
                    "artifact_valid": bool(int(verification.get("artifact_valid") or 0)),
                    "summary": verification_output.get("summary")
                    or verification_output.get("verification"),
                },
            },
            "review": _review_view(review),
            "replayed": bool(replayed),
            "stale": stale,
            "recovered": bool(recovered or stale),
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"),
        }
        if scope == SCOPE_ADMIN:
            data["identity"] = {
                "article_sha256": identity.get("article_sha256"),
                "article_chars": identity.get("article_chars"),
                "content_version": identity.get("content_version"),
                "evidence_version": identity.get("evidence_version"),
                "evidence_pack_id": identity.get("evidence_pack_id"),
                "records_sha256": identity.get("records_sha256"),
                "chart_digest": identity.get("chart_digest"),
                "evidence_digest": identity.get("evidence_digest"),
                "source_refs": list(identity.get("source_refs") or []),
                "source_status_digest": identity.get("source_status_digest"),
                "pack": identity.get("pack") or {"available": False},
                "available": bool(identity.get("available")),
                "error_code": identity.get("error_code"),
                "binding_error": identity.get("binding_error") or "",
            }
            data["approval"] = {
                "status": approval_state["status"],
                "reasons": list(approval_state.get("reasons") or []),
                "review": _approval_view(approval_state.get("review")),
            }
            data["claim_packet"] = packet
            data["admin"] = {
                "plan": plan,
                "plan_digest": str(run.get("plan_digest") or ""),
                "chain_id": str(run.get("chain_id") or ""),
                "entry": str(run.get("entry") or ""),
                "actor_id": run.get("actor_id"),
                "subject_id": run.get("subject_id"),
                "error_code": str(run.get("error_code") or ""),
                "error_message": str(run.get("message") or ""),
                "summary": loads(run.get("summary_json")) or {},
                "steps": [dict(row) for row in records],
                "reviews": self.store.reviews(str(run.get("run_id") or "")),
                "control": dict(control or {}),
            }
        return data

    # ================================================================
    # 内部
    # ================================================================

    def _require_admin(self, actor_id: Any) -> None:
        if not self.admin_actors:
            raise CoordinatorError(
                ERR_ADMIN_ENTRY_DISABLED,
                f"工作流管理入口未开启（需配置 {ADMIN_ACTORS_ENV}）", 403)
        try:
            actor = int(actor_id)
        except (TypeError, ValueError):
            raise CoordinatorError(ERR_ADMIN_FORBIDDEN, "管理身份无效", 403) from None
        if actor not in self.admin_actors:
            raise CoordinatorError(ERR_ADMIN_FORBIDDEN, "当前身份不是工作流管理员", 403)

    def _may_read(self, run: Mapping[str, Any], actor_id: Optional[int],
                  subject_id: Optional[int]) -> bool:
        if actor_id is None:
            return False
        try:
            actor = int(actor_id)
        except (TypeError, ValueError):
            return False
        owner = run.get("actor_id")
        if owner is not None and int(owner) == actor:
            return True
        run_subject = run.get("subject_id")
        if run_subject is None:
            return False
        if subject_id is not None and int(subject_id) == int(run_subject):
            return True
        return self.gate.check(actor, int(run_subject), AccessAction.READ).allowed

    def _ensure_executor(self, workflow: WorkflowDefinition) -> None:
        """执行器由服务端配置决定；与工作流组不一致就拒绝（不换执行器凑通）。"""

        group = resolve_runner_group(getattr(self.dispatcher.service, "runner_cmd", None))
        if group != workflow.group or group == "base":
            raise CoordinatorError(
                RUNNER_NOT_REGISTERED,
                f"服务端执行器组为 {group or '未登记'}，与工作流要求的 "
                f"{workflow.group} 不一致", 503)

    def _check_roles(self, plan: Mapping[str, Any],
                     workflow: WorkflowDefinition) -> None:
        decision = self.run_policy.check_team()
        if not decision.allowed:
            raise CoordinatorError(decision.code, decision.message, 403)
        for step in plan["steps"]:
            binding = self.role_catalog.get(workflow.group, str(step["role_id"]))
            role_decision = self.run_policy.check_role(binding)
            if not role_decision.allowed:
                raise CoordinatorError(role_decision.code, role_decision.message, 403)

    def _task_still_succeeded(self, record: Mapping[str, Any], actor_id: int) -> bool:
        task_id = str(record.get("task_id") or "")
        if not task_id:
            return False
        try:
            view = self.dispatcher.status(task_id, actor_id)
        except Exception:  # noqa: BLE001 - 查询失败就按"未确认"处理，用同 token 幂等重提
            logger.warning("恢复复核子任务失败 task=%s", task_id)
            return False
        task = (view or {}).get("task") or {}
        return bool((view or {}).get("found")) and str(task.get("status") or "") == "succeeded"

    @staticmethod
    def _output_of_step(outcome: TeamTaskOutcome, step_id: str
                        ) -> Optional[Dict[str, Any]]:
        result = (outcome.result or {}).get("result") or {}
        steps = result.get("steps") or {}
        record = steps.get(step_id)
        return record if isinstance(record, dict) else None

    @staticmethod
    def _feedback_of(record: Mapping[str, Any]) -> str:
        blockers = loads(record.get("blockers_json")) or []
        parts: List[str] = []
        for blocker in blockers[:10]:
            if isinstance(blocker, dict):
                parts.append(str(blocker.get("message") or blocker.get("summary")
                                 or blocker.get("code") or blocker))
            elif blocker:
                parts.append(str(blocker))
        detail = "；".join(parts) or "核查发现未通过的硬阻断"
        return f"上一轮核查未通过，请据以修正：{detail}"

    def _inputs_for(self, step: Mapping[str, Any],
                    outputs: Mapping[str, Dict[str, Any]],
                    feedback: str) -> Dict[str, Any]:
        """按服务端链路规则组装步骤输入（研究→写作→核查各自裁剪）。"""

        step_id = str(step["step_id"])
        base = dict(step.get("inputs") or {})
        if step_id == "research":
            return base
        research_output = outputs.get("research") or {}
        research_ref = research_output.get("evidence_pack_ref") or {}
        if step_id == "writing":
            writing = {
                "topic": base.get("topic"),
                "group": base.get("group"),
                "persona": base.get("persona"),
                "keywords": list(base.get("keywords") or []),
                "correction_feedback": feedback,
                "food_dataset": None,
                "planning": True,
                "research": _slim_research(research_output),
            }
            if research_ref:
                writing["evidence_pack_ref"] = research_ref
                writing["expected_evidence_version"] = research_ref.get("evidence_version")
            return writing
        # verification
        writing_output = outputs.get("writing") or {}
        verification = {
            "topic": base.get("topic"),
            "group": base.get("group"),
            "article": writing_output.get("article") or "",
            "evidence_records": _records_for_binding(writing_output),
            "claim_ledger": writing_output.get("claim_ledger") or None,
            "research": _slim_research(research_output),
        }
        if research_ref:
            verification["evidence_pack_ref"] = research_ref
            verification["expected_evidence_version"] = (
                writing_output.get("evidence_version")
                or research_ref.get("evidence_version"))
            verification["writing"] = {
                "evidence_version": writing_output.get("evidence_version"),
                "fixed_evidence": {
                    "evidence_version": (writing_output.get("fixed_evidence") or {})
                    .get("evidence_version"),
                },
            }
        return verification

    @staticmethod
    def _step_payload(step: Mapping[str, Any], spec: Any, chain_id: str,
                      inputs: Dict[str, Any]) -> Dict[str, Any]:
        declared = {
            "step_id": str(step["step_id"]),
            "tokens": int(spec.budget.max_tokens),
            "adapter": spec.adapter_ref(),
            "inputs": inputs,
            "model": "agent-adapter",
            "source": "cloud",
        }
        return {
            "role_id": str(step["role_id"]),
            "steps": [declared],
            "chain_id": chain_id,
        }

    @staticmethod
    def _token_for(chain_id: str, step_id: str, revision: int) -> str:
        suffix = f"-r{revision}" if revision > 0 else ""
        return f"{chain_id}:{step_id}{suffix}"

    @staticmethod
    def _summary(records: Sequence[Mapping[str, Any]],
                 derived: Mapping[str, Any]) -> Dict[str, Any]:
        """终态摘要：模板拼接持久化记录，不额外调用模型。"""

        latest = _latest_rows(records)
        return {
            "headline": _headline(str(derived["display_state"])),
            "display_state": derived["display_state"],
            "publication_allowed": bool(derived.get("publication_allowed")),
            "revision_exhausted": bool(derived.get("revision_exhausted")),
            "steps": [
                {
                    "step_id": sid,
                    "status": str(row.get("status") or ""),
                    "state": row.get("state"),
                    "task_id": row.get("task_id"),
                    "error_code": row.get("error_code"),
                }
                for sid, row in latest.items()
            ],
            "blockers": loads((latest.get("verification") or {}).get("blockers_json")) or [],
            "source": "template",
        }


# ----------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------

def _state(status: str, display_state: str, *, publication_allowed: bool = False,
           revision_exhausted: bool = False, error_code: str = "",
           message: str = "") -> Dict[str, Any]:
    return {
        "status": status,
        "display_state": display_state,
        "publication_allowed": bool(publication_allowed),
        "revision_exhausted": bool(revision_exhausted),
        "error_code": error_code,
        "message": message,
    }


def _headline(display_state: str) -> str:
    return {
        "candidate": "文章候选已生成，等待人工复核后才能发布",
        "pending_review": "核查存在硬阻断，已保留候选并转人工复核",
        "partial": "部分内容已交付，存在未补齐的缺口",
        "failed": "工作流执行失败，未产出可交付候选",
        "interrupted": "工作流执行中断，可恢复后继续",
    }.get(display_state, "工作流状态未知")


def _latest_rows(records: Sequence[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    latest: Dict[str, Mapping[str, Any]] = {}
    for row in records or []:
        sid = str(row.get("step_id") or "")
        if not sid:
            continue
        current = latest.get(sid)
        if current is None or int(row.get("revision") or 0) >= int(
                current.get("revision") or 0):
            latest[sid] = row
    return latest


def _latest_success(rows: Mapping[Any, Mapping[str, Any]],
                    step_id: str) -> Optional[Mapping[str, Any]]:
    best: Optional[Mapping[str, Any]] = None
    for (_, sid), row in rows.items():
        if sid != step_id or str(row.get("status") or "") != "succeeded":
            continue
        if best is None or int(row.get("revision") or 0) > int(best.get("revision") or 0):
            best = row
    return best


def _failed_row(rows: Mapping[Any, Mapping[str, Any]], revision: int) -> bool:
    return any(
        int(row.get("revision") or 0) == revision
        and str(row.get("status") or "") in ("failed", "interrupted")
        for row in rows.values()
    )


def _versions_of(run: Mapping[str, Any]) -> Dict[str, str]:
    """从 run 行读回版本戳；旧行没有就是空，不按当前配置补齐。"""

    return {
        key: str(run.get(key))
        for key in ("workflow_version", "profile_version", "rule_version")
        if run.get(key)
    }


def _budget_snapshot_of(run: Mapping[str, Any]) -> Dict[str, Any]:
    raw = run.get("budget_snapshot_json")
    if isinstance(raw, Mapping):
        return dict(raw)
    parsed = loads(raw) if isinstance(raw, str) else None
    return parsed if isinstance(parsed, dict) else {}


def _ordered_rows(records: Sequence[Mapping[str, Any]],
                  workflow: Optional[WorkflowDefinition]
                  ) -> List[Mapping[str, Any]]:
    order = {sid: index for index, sid in enumerate(workflow.step_ids)} \
        if workflow is not None else {}
    return sorted(
        records or [],
        key=lambda row: (int(row.get("revision") or 0),
                         order.get(str(row.get("step_id") or ""), 99)),
    )


def _blockers_of(step_output: Optional[Mapping[str, Any]]) -> List[Any]:
    if not step_output:
        return []
    result = step_output.get("result") if isinstance(step_output.get("result"), dict) else {}
    output = step_output.get("output") if isinstance(step_output.get("output"), dict) else {}
    blockers = result.get("issues") or output.get("blockers") or []
    return list(blockers) if isinstance(blockers, (list, tuple)) else []


def _result_refs(records: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "step_id": str(row.get("step_id") or ""),
            "revision": int(row.get("revision") or 0),
            "task_id": row.get("task_id"),
            "status": str(row.get("status") or ""),
            "state": row.get("state"),
        }
        for row in _ordered_rows(records, None)
    ]


def _review_view(review: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not review:
        return None
    return {
        "review_id": review.get("review_id"),
        "decision": review.get("decision"),
        "note": review.get("note"),
        "actor_id": review.get("actor_id"),
        "created_at": review.get("created_at"),
        "status": review.get("status"),
        "review_scope": review.get("review_scope"),
        "content_sha256": review.get("content_sha256"),
        "content_version": review.get("content_version"),
        "evidence_version": review.get("evidence_version"),
        "evidence_pack_id": review.get("evidence_pack_id"),
        "evidence_digest": review.get("evidence_digest"),
        "source_status_digest": review.get("source_status_digest"),
        "professional_reviewer": review.get("professional_reviewer"),
        "invalidated_reason": review.get("invalidated_reason"),
        "invalidated_at": review.get("invalidated_at"),
    }


def _approval_view(review: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """批准记录视图：保留版本绑定与失效原因，供页面追溯。"""

    return _review_view(review)


def _review_status(approval_state: Mapping[str, Any]) -> str:
    status = str(approval_state.get("status") or "none")
    if status == "none":
        return "not_reviewed"
    if status in ("invalidated", "superseded"):
        return status
    review = approval_state.get("review") or {}
    decision = str(review.get("decision") or "")
    return {
        "approve": "approved",
        "reject": "rejected",
        "needs_changes": "needs_changes",
    }.get(decision, "reviewed")


def admin_actors_from_env(environ: Optional[Mapping[str, str]] = None
                          ) -> frozenset:
    env = os.environ if environ is None else environ
    raw = str(env.get(ADMIN_ACTORS_ENV, "") or "")
    actors = set()
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            actors.add(int(text))
        except ValueError:
            continue
    return frozenset(actors)


def build_article_coordinator(data_dir: Optional[str] = None,
                              relation_gateway=None,
                              run_policy: Optional[TeamRunPolicy] = None,
                              catalog: Optional[WorkflowCatalog] = None,
                              store: Optional[WorkflowRunStore] = None,
                              dispatcher=None,
                              admin_actors: Optional[Iterable[int]] = None,
                              gate: Optional[AccessGate] = None,
                              allowed_workflows: Optional[Iterable[str]] = None,
                              evidence_visibility: Optional[EvidenceVisibility] = None
                              ) -> ArticleCoordinator:
    """生产装配：内容组真实执行器 + 工作流 run 库 + 管理身份从环境读取。

    这里复用 ``content.chain.build_content_dispatcher``（runner 为
    ``agent.team.roles.content.runner``），**不**使用 ``routers.team_tasks``
    的 base 模拟分派器。
    """

    from agent.team.roles.content.chain import build_content_dispatcher

    if dispatcher is None:
        dispatcher = build_content_dispatcher(
            data_dir=data_dir, relation_gateway=relation_gateway,
            run_policy=run_policy)
    group = resolve_runner_group(getattr(dispatcher.service, "runner_cmd", None))
    if group != "content":
        raise CoordinatorError(
            RUNNER_NOT_REGISTERED,
            f"文章工作流需要 content 组执行器，实际为 {group or '未登记'}", 503)

    data = Path(data_dir or getattr(settings, "DATA_DIR", "./data"))
    if not data.is_absolute():
        data = (Path(__file__).resolve().parents[2] / data).resolve()
    if store is None:
        store = WorkflowRunStore(db_path=str(data / "team_workflows.db"))
    if gate is None:
        gate = getattr(dispatcher, "gate", None) or AccessGate()
    return ArticleCoordinator(
        dispatcher, store,
        catalog=catalog or WorkflowCatalog.from_env(),
        role_catalog=getattr(dispatcher, "role_catalog", None),
        run_policy=run_policy,
        gate=gate,
        admin_actors=(admin_actors if admin_actors is not None
                      else admin_actors_from_env()),
        allowed_workflows=allowed_workflows,
        evidence_visibility=evidence_visibility,
    )
