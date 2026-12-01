# -*- coding: utf-8 -*-
"""第二阶段：饮食建议协调器（知衡 → 按需读档案 → 膳计出候选 → 服务端安全判定）。

与记录链的边界
--------------
- 本模块**没有任何写库调用**：不保存餐次、不写饮食记录、不替换用户已选食物。
- 候选生成后即终态（通过/部分/阻断），采纳与写入仍走第一阶段既有记录链。
- 安全判定由 ``services.diet_safety`` 完成，档案由协调器自己通过内部工具读取；
  角色输出与请求体都不能作为过敏/禁忌依据。

"按需读档案"
------------
请求不构成饮食建议时不派发任何角色（``advice_not_applicable``）；构成建议时
只派发 ``context``（只读档案）与 ``diet_plan``（模型替身出候选）。安全判定是
服务端函数，不占角色数量、不产生模型调用。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from agent.team.roles.personal.group import (
    build_personal_dispatcher, load_personal_specs, submit_role,
)
from agent.team.team_policy import RoleCatalog
from agent.team.workflow_catalog import (
    PERSONAL_DIET_ADVICE_WORKFLOW_ID, SCOPE_USER, WorkflowCatalog,
)
from agent.team.workflow_run_store import WorkflowRunStore, loads
from services import diet_safety

ROLE_CONTEXT = "context"
ROLE_DIET_PLAN = "diet_plan"
STEP_CONTEXT = "context"
STEP_DIET_PLAN = "diet_plan"
FACTS_PURPOSE = "diet_advice"

ST_RUNNING = "running"
ST_SUCCEEDED = "succeeded"
ST_PARTIAL = "partial"
ST_BLOCKED = "blocked"
ST_FAILED = "failed"
ST_CANCELLED = "cancelled"

DS_PROCESSING = "advice_processing"
DS_CANDIDATES = "advice_candidates"
DS_CANDIDATES_PARTIAL = "advice_candidates_partial"
DS_BLOCKED = "advice_blocked"
DS_PROFILE_UNAVAILABLE = "advice_profile_unavailable"
DS_NOT_APPLICABLE = "advice_not_applicable"
DS_CANCELLED = "advice_cancelled"
DS_FAILED = "advice_failed"

ERR_RUN_NOT_FOUND = "RUN_NOT_FOUND"
ERR_RUN_FORBIDDEN = "RUN_FORBIDDEN"
ERR_RUN_CANCELLED = "RUN_CANCELLED"
ERR_RUN_FINISHED = "RUN_ALREADY_FINISHED"
ERR_RUN_NOT_ADOPTABLE = "RUN_NOT_ADOPTABLE"
ERR_CLIENT_TOKEN_REUSED = "CLIENT_TOKEN_REUSED"
ERR_INTENT_REQUIRED = "ADVICE_INTENT_REQUIRED"
ERR_CONTEXT_FAILED = "ADVICE_CONTEXT_FAILED"
ERR_PLAN_FAILED = "ADVICE_PLAN_FAILED"
ERR_NO_CANDIDATES = "ADVICE_NO_CANDIDATES"
ERR_PROFILE_UNAVAILABLE = "PROFILE_UNAVAILABLE"

_ADVICE_WORDS = (
    "推荐", "建议", "吃什么", "吃点什么", "怎么吃", "配餐", "食谱", "菜单",
    "搭配", "早餐", "午餐", "晚餐", "加餐", "夜宵", "减脂", "减重", "增肌",
    "控糖", "低糖", "低盐", "素食", "过敏", "忌口", "营养", "饮食",
)
_DUPLICATE_WINDOW_SEC = 300


class PersonalAdviceError(RuntimeError):
    """带稳定错误码的业务拒绝（路由层直接映射状态码）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _digest(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _default_profile_reader(subject_id: int) -> Optional[Dict[str, Any]]:
    """服务端权威档案读取（内部工具，不走模型、不读请求体）。"""

    from agent.data_tools import user_profile

    return user_profile(subject_id)


_DISPATCHER_LOCK = threading.Lock()
_DISPATCHER: Any = None


def _default_model_stub() -> bool:
    """只有"云端模式 + 已配置 Key"才走真实模型，其余一律替身。

    替身是明确的服务端固定模板（``model_stub=True``），不会被误当成模型质量；
    云端凭据缺失时继续走替身，避免把"没配好"静默变成一次真实调用。
    """

    from config.settings import settings

    mode = str(getattr(settings, "LLM_MODE", "") or "").strip().lower()
    key = str(getattr(settings, "DEEPSEEK_API_KEY", "") or "").strip()
    return not (mode == "cloud" and bool(key))


def _default_dispatcher_factory() -> Any:
    global _DISPATCHER
    with _DISPATCHER_LOCK:
        if _DISPATCHER is None:
            _DISPATCHER = build_personal_dispatcher()
        return _DISPATCHER


class PersonalAdviceCoordinator:
    """饮食建议的真实执行入口（HTTP 层只做鉴权与投影）。"""

    def __init__(
        self,
        *,
        store: Optional[WorkflowRunStore] = None,
        catalog: Optional[WorkflowCatalog] = None,
        role_catalog: Optional[RoleCatalog] = None,
        specs: Optional[Dict[str, Any]] = None,
        dispatcher_factory: Optional[Callable[[], Any]] = None,
        profile_reader: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
        model_stub: Optional[bool] = None,
        gateway: Any = None,
    ) -> None:
        self.store = store or WorkflowRunStore()
        self.catalog = catalog or WorkflowCatalog.from_env()
        self.role_catalog = role_catalog or RoleCatalog.from_registry()
        self.specs = specs if specs is not None else load_personal_specs()
        self.dispatcher_factory = dispatcher_factory or _default_dispatcher_factory
        self.profile_reader = profile_reader or _default_profile_reader
        # 代管关系复查网关（采纳写候选前重新判定，撤权即拒绝）。
        self.gateway = gateway
        # 显式传入优先（测试/隔离验收）；否则按当前 LLM 配置决定真实或替身。
        self.model_stub = (_default_model_stub() if model_stub is None
                           else bool(model_stub))

    # ---------------- 对外：发起 ----------------

    def submit(self, *, message: str, goal: str = "", actor_id: int,
               subject_id: int, client_token: Optional[str] = None,
               scope: str = SCOPE_USER) -> Dict[str, Any]:
        text = str(message or "").strip()
        if not text:
            raise PersonalAdviceError("MESSAGE_REQUIRED", "建议需求不能为空",
                                      status_code=400)
        workflow = self.catalog.require(PERSONAL_DIET_ADVICE_WORKFLOW_ID,
                                        scope=scope)
        self._ensure_roles(workflow.role_ids)

        token = str(client_token or "").strip() or uuid.uuid4().hex
        existing = self.store.find_by_token(actor_id, token)
        if existing:
            if existing.get("workflow_id") != workflow.workflow_id:
                raise PersonalAdviceError(
                    ERR_CLIENT_TOKEN_REUSED, "该 client_token 已用于其它工作流")
            return self.view(existing, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)

        duplicate = self._active_duplicate(actor_id, subject_id,
                                           workflow.workflow_id, text)
        if duplicate:
            view = self.view(duplicate, actor_id=actor_id,
                             subject_id=subject_id, replayed=True)
            view["deduplicated"] = "same_message_in_flight"
            return view

        run_id = uuid.uuid4().hex
        plan = self._plan(text, goal)
        self.store.create({
            "run_id": run_id,
            "workflow_id": workflow.workflow_id,
            "entry": scope,
            "actor_id": int(actor_id),
            "subject_id": int(subject_id),
            "status": ST_RUNNING,
            "display_state": DS_PROCESSING,
            "stage": "intent",
            "plan_json": json.dumps(plan, ensure_ascii=False, sort_keys=True),
            "plan_digest": _digest(plan),
            "client_token": token,
            "workflow_version": f"{workflow.workflow_id}:{_digest(workflow.as_dict())}",
        })

        if not self._is_advice_request(text, goal):
            self.store.finish(
                run_id, status=ST_BLOCKED, display_state=DS_NOT_APPLICABLE,
                stage="intent", error_code=ERR_INTENT_REQUIRED,
                message="该请求不构成饮食建议需求，未读取档案、未生成候选",
                summary={"dispatched_roles": [], "intent": "not_advice"},
                result={
                    "coordinator": self._coordinator_block(ST_BLOCKED),
                    "candidates": [],
                    "safety": None,
                    "layers": self._layers(False),
                    "notes": ["非建议请求：没有派发任何角色，也没有产生模型调用"],
                })
            return self.view(self._require(run_id), actor_id=actor_id,
                             subject_id=subject_id)

        try:
            profile, profile_error = self._read_profile(subject_id)
            context_output = self._run_context(run_id, text, actor_id,
                                               subject_id, attempt=1)
            plan_output = self._run_plan(
                run_id, goal, actor_id, subject_id, attempt=1,
                subject_facts=self._facts_of(context_output))
            if plan_output is None:
                return self.view(self._require(run_id), actor_id=actor_id,
                                 subject_id=subject_id)
            return self._finalize(run_id, plan_output, profile, profile_error,
                                  actor_id, subject_id)
        except Exception as exc:
            # 未预期异常也必须收口：否则 run 会永久停在 running，用户无法恢复。
            self.store.finish(
                run_id, status=ST_FAILED, display_state=DS_FAILED,
                stage="internal", error_code="ADVICE_INTERNAL_ERROR",
                message=f"建议任务异常：{exc}",
                summary={"error": type(exc).__name__})
            raise

    # ---------------- 对外：读取 / 取消 / 恢复 ----------------

    def latest(self, *, actor_id: int, subject_id: int) -> Optional[Dict[str, Any]]:
        run = self.store.latest_for(actor_id, subject_id,
                                    PERSONAL_DIET_ADVICE_WORKFLOW_ID)
        if not run:
            return None
        return self.view(run, actor_id=actor_id, subject_id=subject_id)

    def get(self, *, run_id: str, actor_id: int,
            subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        return self.view(run, actor_id=actor_id, subject_id=subject_id)

    def step_context(self, *, run_id: str, step_id: str, actor_id: int,
                     subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if step_id not in (STEP_CONTEXT, STEP_DIET_PLAN):
            raise PersonalAdviceError("STEP_UNKNOWN", f"未登记的步骤：{step_id}",
                                      status_code=404)
        step = self.store.get_step(run_id, 0, step_id)
        if not step:
            return {
                "run_id": run_id, "step_id": step_id, "role_id": None,
                "status": "not_participated", "attempt": 0,
                "inputs": {}, "output": {}, "missing": [],
                "error_code": None, "message": "本步骤未参与本次任务",
            }
        payload = loads(step.get("payload_json")) or {}
        output = loads(step.get("output_json")) or {}
        return {
            "run_id": run_id,
            "step_id": step_id,
            "role_id": step.get("role_id"),
            "status": step.get("status"),
            "state": step.get("state"),
            "attempt": int(step.get("attempt") or 1),
            "task_id": step.get("task_id"),
            "inputs": self._context_inputs(step_id, payload),
            "output": self._context_output(step_id, output),
            "missing": output.get("missing") or [],
            "error_code": step.get("error_code"),
            "message": step.get("error_message"),
        }

    def cancel(self, *, run_id: str, actor_id: int,
               subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] == ST_CANCELLED:
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)
        if run["status"] in (ST_SUCCEEDED, ST_PARTIAL, ST_BLOCKED, ST_FAILED):
            raise PersonalAdviceError(ERR_RUN_FINISHED, "任务已经结束，无法取消")
        # 建议链从未写库：取消只终止协调任务，不存在"取消后迟到写入"。
        self.store.update_run(
            run_id, status=ST_CANCELLED, display_state=DS_CANCELLED,
            error_code=ERR_RUN_CANCELLED, message="用户取消",
            finished_at=time.time())
        return self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)

    def adopt(self, *, run_id: str, actor_id: int, subject_id: int,
              text: str, conversation_id: str = "", turn_seq: Any = None
              ) -> Dict[str, Any]:
        """用户采纳建议后的明确陈述 → 记忆候选（不写记忆事实）。

        采纳本身不改任务状态；候选归属 run 的 ``subject_id``，并带
        run/conversation/turn 来源。已取消/失败/迟到（有更新任务）时拒绝。
        """
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] == ST_CANCELLED:
            raise PersonalAdviceError(ERR_RUN_CANCELLED,
                                      "任务已取消，不能采纳", status_code=409)
        if run["status"] not in (ST_SUCCEEDED, ST_PARTIAL):
            raise PersonalAdviceError(ERR_RUN_NOT_ADOPTABLE,
                                      "建议尚未生成候选，不能采纳", status_code=409)

        from memory.task_feedback import (
            SOURCE_ADVICE_ADOPT, TaskFeedbackError, offer_task_candidates,
        )
        try:
            feedback = offer_task_candidates(
                actor_id=actor_id, subject_id=subject_id, run_id=run_id,
                text=text, source=SOURCE_ADVICE_ADOPT,
                conversation_id=conversation_id, turn_seq=turn_seq,
                store=self.store, gateway=self.gateway, strict=True)
        except TaskFeedbackError as exc:
            raise PersonalAdviceError(exc.code, exc.message,
                                      status_code=exc.status_code) from exc
        return {
            "run_id": run_id,
            "workflow_id": run.get("workflow_id"),
            "subject_id": int(run.get("subject_id") or 0),
            "adopted": True,
            "idempotent": feedback.stored == 0,
            "source": SOURCE_ADVICE_ADOPT,
            "memory_candidates": feedback.as_dict(),
        }

    def recover(self, *, run_id: str, actor_id: int,
                subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        result = loads(run.get("result_json")) or {}
        if run["status"] == ST_CANCELLED:
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)
        if run["status"] in (ST_SUCCEEDED, ST_BLOCKED, ST_PARTIAL) and result.get("safety"):
            view = self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)
            view["recovery"] = {"reused": [STEP_CONTEXT, STEP_DIET_PLAN],
                                "rerun": [], "note": "已持久化的有效产物直接复用"}
            return view

        plan_inputs = self._plan_inputs(run)
        # 旧 run 只认创建时绑定的主体：代管撤权后即使调用方宣称了新的 subject，
        # 也不会被用来读档案/记忆（_authorize 已先拒绝不匹配的 subject）。
        run_subject = int(run.get("subject_id") or 0)
        reused: List[str] = []
        rerun: List[str] = []

        context_step = self.store.get_step(run_id, 0, STEP_CONTEXT)
        if context_step and context_step.get("output_json"):
            reused.append(STEP_CONTEXT)
            context_output = loads(context_step.get("output_json")) or {}
        else:
            context_output = self._run_context(
                run_id, plan_inputs.get("message", ""), actor_id, run_subject,
                attempt=int((context_step or {}).get("attempt") or 1) + 1)
            rerun.append(STEP_CONTEXT)

        plan_step = self.store.get_step(run_id, 0, STEP_DIET_PLAN)
        if plan_step and plan_step.get("output_json"):
            reused.append(STEP_DIET_PLAN)
            plan_output = loads(plan_step.get("output_json")) or {}
        else:
            plan_output = self._run_plan(
                run_id, plan_inputs.get("goal", ""), actor_id, run_subject,
                attempt=int((plan_step or {}).get("attempt") or 1) + 1,
                subject_facts=self._facts_of(context_output))
            rerun.append(STEP_DIET_PLAN)
            if plan_output is None:
                return self.view(self._require(run_id), actor_id=actor_id,
                                 subject_id=subject_id)

        profile, profile_error = self._read_profile(run_subject)
        view = self._finalize(run_id, plan_output, profile, profile_error,
                              actor_id, subject_id)
        view["recovery"] = {"reused": reused, "rerun": rerun}
        return view

    # ---------------- 内部：步骤 ----------------

    def _run_context(self, run_id: str, message: str, actor_id: int,
                     subject_id: int, *, attempt: int) -> Optional[Dict[str, Any]]:
        payload = {
            "question": message,
            "scope": "profile_only",
            "usage": "diet_advice_safety",
            "facts_purpose": FACTS_PURPOSE,
            "handoff": self._handoff(run_id, STEP_CONTEXT, attempt,
                                     actor_id, subject_id),
        }
        self.store.upsert_step(
            run_id, 0, STEP_CONTEXT, role_id="personal.context",
            status="running", state="reading", attempt=attempt,
            payload_json=payload)
        result = self._dispatch_guarded(ROLE_CONTEXT, run_id, STEP_CONTEXT, attempt,
                                        actor_id, subject_id,
                                        {"question": message, "scope": "profile_only",
                                         "usage": "diet_advice_safety",
                                         "facts_purpose": FACTS_PURPOSE})
        if not result["ok"]:
            self.store.upsert_step(
                run_id, 0, STEP_CONTEXT, role_id="personal.context",
                status="failed", state="failed",
                task_id=result["step"].get("task_id"),
                error_code=result["step"].get("error_code"),
                error_message=result["step"].get("error_message"),
                attempt=attempt)
            return None
        output = result["output"]
        self.store.upsert_step(
            run_id, 0, STEP_CONTEXT, role_id="personal.context",
            status="completed" if output.get("status") == "complete" else "partial",
            state="completed", task_id=result["step"].get("task_id"),
            output_json=output, artifact_valid=True, attempt=attempt,
            error_code=None, error_message=None)
        return output

    def _run_plan(self, run_id: str, goal: str, actor_id: int,
                  subject_id: int, *, attempt: int,
                  subject_facts: Optional[Dict[str, Any]]
                  ) -> Optional[Dict[str, Any]]:
        inputs = {
            "goal": goal,
            "usage": "diet_advice",
            "model_stub": self.model_stub,
            # 上游 context 的结构化事实（档案白名单字段 + 已确认记忆）。
            # 替换此前只传 profile_digest 的指纹级交接。
            "subject_facts": subject_facts,
        }
        self.store.upsert_step(
            run_id, 0, STEP_DIET_PLAN, role_id="personal.diet_plan",
            status="running", state="candidates", attempt=attempt,
            payload_json={**inputs, "handoff": self._handoff(
                run_id, STEP_DIET_PLAN, attempt, actor_id, subject_id)})
        result = self._dispatch_guarded(ROLE_DIET_PLAN, run_id, STEP_DIET_PLAN, attempt,
                                        actor_id, subject_id, inputs)
        if not result["ok"]:
            self.store.upsert_step(
                run_id, 0, STEP_DIET_PLAN, role_id="personal.diet_plan",
                status="failed", state="failed",
                task_id=result["step"].get("task_id"),
                error_code=result["step"].get("error_code"),
                error_message=result["step"].get("error_message"),
                attempt=attempt)
            self.store.finish(
                run_id, status=ST_FAILED, display_state=DS_FAILED,
                stage=STEP_DIET_PLAN,
                error_code=result["step"].get("error_code") or ERR_PLAN_FAILED,
                message=result["step"].get("error_message") or "膳计候选生成失败",
                summary={"failed_step": STEP_DIET_PLAN},
                result={"coordinator": self._coordinator_block(ST_FAILED),
                        "candidates": [], "safety": None,
                        "layers": self._layers(False)})
            return None
        output = result["output"]
        if not output.get("candidates"):
            self.store.upsert_step(
                run_id, 0, STEP_DIET_PLAN, role_id="personal.diet_plan",
                status="failed", state="no_candidates",
                task_id=result["step"].get("task_id"),
                error_code=ERR_NO_CANDIDATES,
                error_message="膳计未产出任何候选", attempt=attempt)
            self.store.finish(
                run_id, status=ST_FAILED, display_state=DS_FAILED,
                stage=STEP_DIET_PLAN, error_code=ERR_NO_CANDIDATES,
                message="膳计未产出任何候选，未做安全判定",
                summary={"failed_step": STEP_DIET_PLAN},
                result={"coordinator": self._coordinator_block(ST_FAILED),
                        "candidates": [], "safety": None,
                        "layers": self._layers(False)})
            return None
        self.store.upsert_step(
            run_id, 0, STEP_DIET_PLAN, role_id="personal.diet_plan",
            status="completed", state="candidates_ready",
            task_id=result["step"].get("task_id"),
            output_json=output, artifact_valid=True, attempt=attempt,
            error_code=None, error_message=None)
        return output

    def _finalize(self, run_id: str, plan_output: Dict[str, Any],
                  profile: Optional[Dict[str, Any]], profile_error: str,
                  actor_id: int, subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        # 安全判定只用 run 绑定的主体，避免"旧 run 读新 subject 的记忆"。
        facts_subject = int(run.get("subject_id") or 0)
        raw = [item for item in (plan_output.get("candidates") or [])
               if isinstance(item, dict)]
        safety = diet_safety.evaluate(
            profile, raw,
            profile_error=profile_error,
            candidate_basis=str(plan_output.get("candidate_basis") or ""),
            subject_id=facts_subject)
        candidates = self._merge_candidates(raw, safety)

        if safety["verdict"] == "conflict":
            status, display = ST_BLOCKED, DS_BLOCKED
            message = "存在明确过敏/禁忌冲突：服务端规则已拦下，未做自动替换"
        elif safety["verdict"] == "unavailable":
            status, display = ST_PARTIAL, DS_PROFILE_UNAVAILABLE
            message = "档案不可用：候选只能作为通用参考，无法确认安全或个性化"
        elif safety["verdict"] == "unverified" or \
                safety["high_risk"]["level"] == "high":
            status, display = ST_PARTIAL, DS_CANDIDATES_PARTIAL
            message = "候选已生成，但档案不完整或属高风险情形：请阅读限制与边界"
        else:
            status, display = ST_SUCCEEDED, DS_CANDIDATES
            message = "候选已生成；采纳与写入记录仍走既有记录链路"

        result = {
            "coordinator": self._coordinator_block(status),
            "candidates": candidates,
            "safety": safety,
            "high_risk": safety["high_risk"],
            "limitations": safety["limitations"],
            "profile": self._profile_projection(profile, profile_error),
            "layers": self._layers(bool(candidates)),
            "notes": self._notes(safety),
            "evidence": {
                "profile": safety["profile_evidence"],
                "constraints": safety["constraint_evidence"],
                "candidates": {
                    "role_id": "personal.diet_plan",
                    "source": plan_output.get("source"),
                    "basis": plan_output.get("candidate_basis"),
                    "model_usage": plan_output.get("model_usage"),
                    "subject_facts": plan_output.get("subject_facts"),
                },
                "safety": {"rule_version": safety["rule_version"]},
            },
        }
        summary = {
            "goal": plan_output.get("goal"),
            "candidate_count": len(candidates),
            "safety_verdict": safety["verdict"],
            "personalized": safety["personalized"],
            "high_risk_level": safety["high_risk"]["level"],
            "conflict_count": len(safety["conflicts"]),
            "dispatched_roles": [ROLE_CONTEXT, ROLE_DIET_PLAN],
        }
        self.store.finish(
            run_id, status=status, display_state=display, stage="safety",
            summary=summary, result=result, error_code="", message=message)
        return self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)

    def _merge_candidates(self, raw: List[Dict[str, Any]],
                          safety: Dict[str, Any]) -> List[Dict[str, Any]]:
        # 候选侧的"依据来源"直接从冲突里收：档案还是记忆，一眼可查。
        basis_by_candidate: Dict[str, List[Dict[str, Any]]] = {}
        for conflict in safety.get("conflicts") or []:
            candidate_id = str(conflict.get("candidate_id") or "")
            basis_by_candidate.setdefault(candidate_id, []).append({
                "kind": conflict.get("kind"),
                "constraint": conflict.get("constraint"),
                "ingredient": conflict.get("ingredient"),
                "source": conflict.get("source"),
                "source_text": conflict.get("source_text"),
            })

        out: List[Dict[str, Any]] = []
        status = safety.get("candidate_status") or {}
        for candidate in raw:
            item = dict(candidate)
            candidate_id = str(candidate.get("candidate_id") or "")
            entry = status.get(candidate_id) or {}
            item["blocked"] = bool(entry.get("blocked"))
            item["conflict_ids"] = list(entry.get("conflict_ids") or [])
            item["safety_basis"] = basis_by_candidate.get(candidate_id, [])
            out.append(item)
        return out

    # ---------------- 内部：投影 ----------------

    def view(self, run: Dict[str, Any], *, actor_id: int, subject_id: int,
             replayed: bool = False) -> Dict[str, Any]:
        self._authorize(run, actor_id, subject_id)
        steps = self.store.steps(run["run_id"])
        summary = loads(run.get("summary_json")) or {}
        result = loads(run.get("result_json")) or {}
        context = next((s for s in steps if s["step_id"] == STEP_CONTEXT), None)
        plan = next((s for s in steps if s["step_id"] == STEP_DIET_PLAN), None)

        return {
            "run_id": run["run_id"],
            "workflow_id": run["workflow_id"],
            "status": run["status"],
            "display_state": run["display_state"],
            "stage": run.get("stage"),
            "entry": run.get("entry"),
            "subject_id": run.get("subject_id"),
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"),
            "message": run.get("message"),
            "error_code": run.get("error_code"),
            "replayed": replayed,
            "coordinator": result.get("coordinator")
            or self._coordinator_block(run["status"]),
            "steps": [self._step_projection(step) for step in steps],
            "agent_states": self._agent_states(context, plan, run["status"]),
            "candidates": result.get("candidates") or [],
            "safety": result.get("safety"),
            "high_risk": result.get("high_risk"),
            "limitations": result.get("limitations") or [],
            "profile": result.get("profile") or {},
            "layers": result.get("layers") or self._layers(False),
            "notes": result.get("notes") or [],
            "evidence": result.get("evidence") or {},
            "goal": summary.get("goal"),
            "candidate_count": summary.get("candidate_count") or 0,
            "dispatched_roles": summary.get("dispatched_roles") or [],
        }

    def _step_projection(self, step: Dict[str, Any]) -> Dict[str, Any]:
        output = loads(step.get("output_json")) or {}
        summary = {}
        if step["step_id"] == STEP_CONTEXT:
            summary = {"scope": output.get("scope"),
                       "profile_present": output.get("profile_present")}
        elif step["step_id"] == STEP_DIET_PLAN:
            summary = {"goal": output.get("goal"),
                       "candidate_count": output.get("candidate_count"),
                       "source": output.get("source")}
        return {
            "step_id": step["step_id"],
            "role_id": step.get("role_id"),
            "status": step.get("status"),
            "state": step.get("state"),
            "attempt": int(step.get("attempt") or 1),
            "task_id": step.get("task_id"),
            "error_code": step.get("error_code"),
            "error_message": step.get("error_message"),
            "summary": summary,
            "has_output": bool(step.get("output_json")),
        }

    @staticmethod
    def _facts_of(context_output: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(context_output, dict):
            return None
        facts = context_output.get("subject_facts")
        return facts if isinstance(facts, dict) else None

    @staticmethod
    def _facts_projection(facts: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """事实摘要（供步骤上下文与审计，不重复整份记忆原文）。"""

        if not isinstance(facts, dict):
            return {}
        fields = facts.get("fields") or {}
        return {
            "subject_id": facts.get("subject_id"),
            "purpose": facts.get("purpose"),
            "read_ok": facts.get("read_ok"),
            "profile_read_ok": facts.get("profile_read_ok"),
            "memory_read_ok": facts.get("memory_read_ok"),
            "fields": {key: (item or {}).get("state")
                       for key, item in fields.items() if isinstance(item, dict)},
            "memory_count": len(facts.get("memory_facts") or []),
            "missing": list(facts.get("missing") or []),
        }

    @staticmethod
    def _context_inputs(step_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """步骤上下文只投影"实际输入摘要"，不复制请求体里的未用字段。"""

        if step_id == STEP_CONTEXT:
            return {
                "question": payload.get("question"),
                "scope": payload.get("scope"),
                "usage": payload.get("usage"),
                "facts_purpose": payload.get("facts_purpose"),
            }
        return {
            "goal": payload.get("goal"),
            "usage": payload.get("usage"),
            "model_stub": payload.get("model_stub"),
            "subject_facts": PersonalAdviceCoordinator._facts_projection(
                payload.get("subject_facts")),
        }

    @staticmethod
    def _context_output(step_id: str, output: Dict[str, Any]) -> Dict[str, Any]:
        if not output:
            return {}
        if step_id == STEP_CONTEXT:
            return {
                "status": output.get("status"),
                "scope": output.get("scope"),
                "profile_present": output.get("profile_present"),
                "subject_facts": PersonalAdviceCoordinator._facts_projection(
                    output.get("subject_facts")),
                "missing": output.get("missing") or [],
            }
        return {
            "status": output.get("status"),
            "goal": output.get("goal"),
            "candidate_count": output.get("candidate_count"),
            "source": output.get("source"),
            "candidate_basis": output.get("candidate_basis"),
            "subject_facts": output.get("subject_facts") or {},
            "missing": output.get("missing") or [],
        }

    def _agent_states(self, context: Optional[Dict[str, Any]],
                      plan: Optional[Dict[str, Any]],
                      run_status: str) -> Dict[str, Any]:
        return {
            "chief": {"state": self._chief_state(run_status), "label": "知衡"},
            "personal.context": {
                "state": self._role_state(context, "not_participated"),
                "label": "档案",
            },
            "personal.diet_plan": {
                "state": self._role_state(plan, "not_participated"),
                "label": "膳计",
            },
        }

    @staticmethod
    def _chief_state(run_status: str) -> str:
        return {
            ST_RUNNING: "working",
            ST_SUCCEEDED: "done",
            ST_PARTIAL: "partial",
            ST_BLOCKED: "blocked",
            ST_FAILED: "failed",
            ST_CANCELLED: "cancelled",
        }.get(run_status, "idle")

    @staticmethod
    def _role_state(step: Optional[Dict[str, Any]],
                    not_started: str = "idle") -> str:
        if not step:
            return not_started
        status = step.get("status")
        if status == "running":
            return "working"
        if status == "failed":
            return "failed"
        if status == "partial":
            return "partial"
        if status == "completed":
            return "done"
        return "idle"

    @staticmethod
    def _coordinator_block(status: str) -> Dict[str, Any]:
        mapping = {
            ST_RUNNING: ("working", "正在协调本次饮食建议"),
            ST_SUCCEEDED: ("done", "候选已生成，安全规则已检查"),
            ST_PARTIAL: ("partial", "候选已生成，但存在限制或高风险边界"),
            ST_BLOCKED: ("blocked", "服务端安全规则拦下候选，未进入采纳"),
            ST_FAILED: ("failed", "本次建议失败"),
            ST_CANCELLED: ("cancelled", "本次建议已取消"),
        }
        state, label = mapping.get(status, ("unknown", "状态未知"))
        return {"agent": "知衡", "state": state, "label": label}

    @staticmethod
    def _layers(candidate_generated: bool) -> Dict[str, Any]:
        return {
            "candidate_generated": bool(candidate_generated),
            "user_adopted": False,
            "record_written": False,
            "validated": False,
            "note": "候选生成≠用户采纳≠写入记录≠判定有效；采纳后走既有记录链",
        }

    def _notes(self, safety: Dict[str, Any]) -> List[str]:
        notes = [
            "建议链路没有写库：候选不会自动记成已吃，也不会替换用户已选食物",
            "过敏/禁忌由服务端按档案 + 已确认记忆判定，不采信模型自述与请求体自报",
            "候选营养按服务端固定表确定性汇总，缺失不补零",
        ]
        if safety["verdict"] == "unverified":
            notes.append("档案字段为空：未填写不等于没有，不能解释成没有过敏或没有忌口")
        if safety["verdict"] == "unavailable":
            notes.append("档案读取失败：本结果不声称安全，也不声称个性化")
        if safety["high_risk"]["level"] == "high":
            notes.append("高风险情形只给适用边界与就医建议，未生成处方或药物剂量")
        if safety["professional_signoff"]["required"]:
            notes.append("该情形需要专业方签字确认；程序只标记 required，不代替签字")
        return notes

    # ---------------- 内部：基础 ----------------

    def _dispatch(self, role: str, run_id: str, step_id: str, attempt: int,
                  actor_id: int, subject_id: int,
                  inputs: Dict[str, Any]) -> Dict[str, Any]:
        spec = self.specs.get(role)
        if spec is None:
            raise PersonalAdviceError("ROLE_NOT_REGISTERED",
                                      f"缺少角色配置：{role}", status_code=500)
        dispatcher = self.dispatcher_factory()
        flow_id = f"{run_id}:{step_id}:{attempt}"
        return submit_role(dispatcher, spec, actor_id=actor_id,
                           subject_id=subject_id, inputs=inputs,
                           flow_id=flow_id)

    def _dispatch_guarded(self, role: str, run_id: str, step_id: str, attempt: int,
                          actor_id: int, subject_id: int,
                          inputs: Dict[str, Any]) -> Dict[str, Any]:
        """策略拒绝或派发异常都收敛成步骤失败，不让 run 停在 running。"""
        try:
            return self._dispatch(role, run_id, step_id, attempt,
                                  actor_id, subject_id, inputs)
        except Exception as exc:
            return {
                "ok": False,
                "step": {
                    "error_code": getattr(exc, "code", None) or "DISPATCH_ERROR",
                    "error_message": str(exc),
                },
                "output": None,
            }

    def _read_profile(self, subject_id: int) -> tuple:
        try:
            profile = self.profile_reader(subject_id)
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {str(exc)[:160]}"
        if profile is None:
            return None, ERR_PROFILE_UNAVAILABLE
        if not isinstance(profile, dict):
            return None, "profile_not_dict"
        return profile, ""

    @staticmethod
    def _is_advice_request(message: str, goal: str) -> bool:
        if str(goal or "").strip():
            return True
        return any(word in message for word in _ADVICE_WORDS)

    @staticmethod
    def _profile_projection(profile: Optional[Dict[str, Any]],
                            error: str) -> Dict[str, Any]:
        if not profile:
            return {"present": False, "error": error or ERR_PROFILE_UNAVAILABLE,
                    "crowd_type": None, "allergic_foods": None,
                    "dietary_restrictions": None}
        return {
            "present": True,
            "error": "",
            "crowd_type": profile.get("crowd_type"),
            "allergic_foods": profile.get("allergic_foods"),
            "dietary_restrictions": profile.get("dietary_restrictions"),
            "taste_preference": profile.get("taste_preference"),
        }

    @staticmethod
    def _handoff(run_id: str, step_id: str, attempt: int, actor_id: int,
                 subject_id: int) -> Dict[str, Any]:
        return {
            "run_id": run_id,
            "step_id": step_id,
            "attempt": attempt,
            "actor_id": actor_id,
            "subject_id": subject_id,
            "request_intent": "diet_advice",
            "write_performed": False,
        }

    def _plan(self, message: str, goal: str) -> Dict[str, Any]:
        return {
            "workflow_id": PERSONAL_DIET_ADVICE_WORKFLOW_ID,
            "group": "personal",
            "scope": SCOPE_USER,
            "steps": [
                {"step_id": STEP_CONTEXT, "role_id": ROLE_CONTEXT,
                 "depends_on": [],
                 "inputs": {"question": message, "scope": "profile_only",
                            "usage": "diet_advice_safety"}},
                {"step_id": STEP_DIET_PLAN, "role_id": ROLE_DIET_PLAN,
                 "depends_on": [STEP_CONTEXT],
                 "inputs": {"goal": goal, "usage": "diet_advice",
                            "model_stub": self.model_stub}},
            ],
            "limits": {"max_tokens": 28000, "max_calls": 3},
        }

    def _ensure_roles(self, role_ids: tuple) -> None:
        for role_id in role_ids:
            if self.role_catalog.get("personal", role_id) is None:
                raise PersonalAdviceError(
                    "ROLE_NOT_REGISTERED",
                    f"角色 personal.{role_id} 未在注册目录中", status_code=500)
            if role_id not in self.specs:
                raise PersonalAdviceError(
                    "ROLE_SPEC_MISSING", f"角色 personal.{role_id} 缺少配置",
                    status_code=500)

    def _active_duplicate(self, actor_id: int, subject_id: int,
                          workflow_id: str, text: str
                          ) -> Optional[Dict[str, Any]]:
        recent = self.store.latest_for(actor_id, subject_id, workflow_id)
        if not recent or recent.get("status") != ST_RUNNING:
            return None
        try:
            age = time.time() - float(recent.get("created_at") or 0)
        except (TypeError, ValueError):
            return None
        if age > _DUPLICATE_WINDOW_SEC:
            return None
        for step in self._plan_inputs(recent, raw=True).get("steps") or []:
            if step.get("step_id") != STEP_CONTEXT:
                continue
            previous = str((step.get("inputs") or {}).get("question") or "").strip()
            if previous and previous == text:
                return recent
        return None

    @staticmethod
    def _plan_inputs(run: Dict[str, Any], raw: bool = False) -> Dict[str, Any]:
        plan = loads(run.get("plan_json")) or {}
        if raw:
            return plan
        out: Dict[str, Any] = {}
        for step in plan.get("steps") or []:
            inputs = step.get("inputs") or {}
            if step.get("step_id") == STEP_CONTEXT:
                out["message"] = inputs.get("question") or ""
            elif step.get("step_id") == STEP_DIET_PLAN:
                out["goal"] = inputs.get("goal") or ""
        return out

    def _require(self, run_id: str) -> Dict[str, Any]:
        run = self.store.get(run_id)
        if not run:
            raise PersonalAdviceError(ERR_RUN_NOT_FOUND, "任务不存在",
                                      status_code=404)
        return run

    @staticmethod
    def _authorize(run: Dict[str, Any], actor_id: int, subject_id: int) -> None:
        if int(run.get("actor_id") or -1) != int(actor_id) \
                or int(run.get("subject_id") or -1) != int(subject_id):
            raise PersonalAdviceError(ERR_RUN_FORBIDDEN, "无权访问该任务",
                                      status_code=403)
