# -*- coding: utf-8 -*-
"""饮食多 Agent 协调器（知衡 → 食记 → 用户确认 → 膳衡）。

为什么不改 ``coordinator.py``
--------------------------
``ArticleCoordinator`` 与文章链路强耦合（证据可见集、发布门禁、正文修订、
逐论断复核）。饮食链路没有这些语义，硬塞进去只会让两边的状态都变模糊。
本模块复用**同一批底座组件**，而不是另建一套系统：

- ``WorkflowRunStore``            同一个 run/step 持久化（恢复、切账号隔离都靠它）
- ``WorkflowCatalog``             同一道"注册 → 开启 → 入口"闸
- ``load_personal_specs/``
  ``submit_role``                 同一个个人组执行器与任务台账
- ``TeamRunPolicy / RoleCatalog`` 同一套角色闸与注册表闸

只有"状态语义与投影"是新的：一餐记录要先等用户确认，确认后才有 ``meal_id``，
营养角色只能读已保存快照，不能自己再猜一遍食物。

写库边界
--------
本模块**没有任何写库调用**。真正落库仍是用户在既有确认卡上触发的
``routers.connector_write.confirm_write`` → Java ``diet_add_batch``（事务 +
``client_token`` 幂等）。因此"未确认不能保存""重复确认只写一餐"由既有写端保证，
这里保证的是"没有确认就不往下游走""取消后不再派发任何步骤"。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.team.roles.personal.group import (
    build_personal_dispatcher, load_personal_specs, submit_role,
)
from agent.team.team_policy import RoleCatalog
from agent.team.workflow_catalog import (
    PERSONAL_DIET_WORKFLOW_ID, SCOPE_USER, WorkflowCatalog,
)
from agent.team.workflow_run_store import WorkflowRunStore, loads

ROLE_INTAKE = "intake"
ROLE_NUTRITION = "nutrition"
STEP_INTAKE = "intake"
STEP_NUTRITION = "nutrition"

# run.status：与既有工作流同一套粗粒度终态
ST_RUNNING = "running"
ST_WAITING_USER = "waiting_user"
ST_SUCCEEDED = "succeeded"
ST_PARTIAL = "partial"
ST_BLOCKED = "blocked"
ST_FAILED = "failed"
ST_CANCELLED = "cancelled"

# run.display_state：办公室气泡与详情面板的稳定契约
DS_PROCESSING = "processing"
DS_WAITING_CONFIRM = "waiting_user_confirm"
DS_SAVING = "saving"
DS_SAVED_PENDING_NUTRITION = "saved_pending_nutrition"
DS_NUTRITION_READY = "nutrition_ready"
DS_PARTIAL = "partial"
DS_BLOCKED = "blocked"
DS_FAILED = "failed"
DS_CANCELLED = "cancelled"
DS_NO_INTENT = "no_write_intent"

ERR_RUN_NOT_FOUND = "RUN_NOT_FOUND"
ERR_RUN_FORBIDDEN = "RUN_FORBIDDEN"
ERR_RUN_CANCELLED = "RUN_CANCELLED"
ERR_RUN_FINISHED = "RUN_ALREADY_FINISHED"
ERR_MEAL_CONFLICT = "MEAL_CONFLICT"
ERR_MEAL_REQUIRED = "MEAL_REQUIRED"
ERR_INTAKE_FAILED = "INTAKE_FAILED"
ERR_NUTRITION_SNAPSHOT_UNAVAILABLE = "NUTRITION_SNAPSHOT_UNAVAILABLE"

_DIET_WORDS = ("吃", "喝", "早餐", "午餐", "晚餐", "加餐", "夜宵", "饭", "菜")

# 重复发送合并窗口：同一原文、上一条仍在执行/等待确认时视为重复，
# 回放同一条任务而不是再建一条（客户端双击、自动化重试都会命中）。
_DUPLICATE_WINDOW_SEC = 300

# 确认卡"已知禁忌"提示：只读已确认记忆，限条数；仅展示，不参与解析/写入。
KNOWN_CONSTRAINT_LIMIT = 5
MEMORY_CANDIDATE_SOURCE = "diet_record"


class PersonalDietError(RuntimeError):
    """带稳定错误码的业务拒绝（路由层直接映射状态码）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class SnapshotReadError(RuntimeError):
    """营养快照读取失败：可重试，但绝不允许因此重新保存一餐。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _digest(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _default_snapshot_reader(subject_id: int, actor_id: int,
                             meal_id: int) -> Dict[str, Any]:
    """按 meal_id 回读 Java 已保存餐次的营养快照（只读连接器）。"""

    from connectors import call

    try:
        data = call("diet_meal_analysis", subject_id=subject_id,
                    actor_id=actor_id, meal_id=meal_id)
    except Exception as exc:  # 连接器错误/网关拒绝都归为"读不到"
        raise SnapshotReadError(
            ERR_NUTRITION_SNAPSHOT_UNAVAILABLE, str(exc)[:200]) from exc
    if not isinstance(data, dict) or data.get("meal_id") is None:
        raise SnapshotReadError(
            ERR_NUTRITION_SNAPSHOT_UNAVAILABLE, "快照缺少 meal_id")
    return data


def _default_constraint_reader(subject_id: int) -> List[Dict[str, Any]]:
    """确认卡"已知禁忌"：只读已确认的 constraint 记忆（不参与解析）。"""

    from memory import store as _store

    return _store.memory_store.list(
        subject_id, kind=_store.KIND_CONSTRAINT, status=_store.STATUS_ACTIVE,
        limit=KNOWN_CONSTRAINT_LIMIT, strict=True,
        confirmation=_store.CONFIRM_CONFIRMED)


_DISPATCHER_LOCK = threading.Lock()
_DISPATCHER: Any = None


def _default_dispatcher_factory() -> Any:
    global _DISPATCHER
    with _DISPATCHER_LOCK:
        if _DISPATCHER is None:
            _DISPATCHER = build_personal_dispatcher()
        return _DISPATCHER


class PersonalDietCoordinator:
    """一餐记录与分析的真实执行入口（HTTP 层只做鉴权与投影）。"""

    def __init__(
        self,
        *,
        store: Optional[WorkflowRunStore] = None,
        catalog: Optional[WorkflowCatalog] = None,
        role_catalog: Optional[RoleCatalog] = None,
        specs: Optional[Dict[str, Any]] = None,
        dispatcher_factory: Optional[Callable[[], Any]] = None,
        snapshot_reader: Optional[Callable[[int, int, int], Dict[str, Any]]] = None,
        constraint_reader: Optional[Callable[[int], List[Dict[str, Any]]]] = None,
        gateway: Any = None,
    ) -> None:
        self.store = store or WorkflowRunStore()
        self.catalog = catalog or WorkflowCatalog.from_env()
        self.role_catalog = role_catalog or RoleCatalog.from_registry()
        self.specs = specs if specs is not None else load_personal_specs()
        self.dispatcher_factory = dispatcher_factory or _default_dispatcher_factory
        self.snapshot_reader = snapshot_reader or _default_snapshot_reader
        self.constraint_reader = constraint_reader or _default_constraint_reader
        # 代管场景的关系复查网关；None 时由 task_feedback 按生产配置解析。
        self.gateway = gateway

    # ---------------- 对外：发起 ----------------

    def submit(self, *, message: str, actor_id: int, subject_id: int,
               client_token: Optional[str] = None,
               scope: str = SCOPE_USER) -> Dict[str, Any]:
        text = str(message or "").strip()
        if not text:
            raise PersonalDietError("MESSAGE_REQUIRED", "饮食描述不能为空",
                                    status_code=400)
        workflow = self.catalog.require(PERSONAL_DIET_WORKFLOW_ID, scope=scope)
        self._ensure_roles(workflow.role_ids)

        token = str(client_token or "").strip() or uuid.uuid4().hex
        existing = self.store.find_by_token(actor_id, token)
        if existing:
            if existing.get("workflow_id") != workflow.workflow_id:
                raise PersonalDietError(
                    "CLIENT_TOKEN_REUSED", "该 client_token 已用于其它工作流",
                    status_code=409)
            return self.view(existing, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)

        # 同一句话在短时间内重复发送（双击、自动化重试、两处入口）只保留一条任务：
        # 上一次仍停在 running/waiting_user 且原文相同 → 回放那一条，不再新建。
        duplicate = self._active_duplicate(actor_id, subject_id,
                                           workflow.workflow_id, text)
        if duplicate:
            view = self.view(duplicate, actor_id=actor_id,
                             subject_id=subject_id, replayed=True)
            view["deduplicated"] = "same_message_in_flight"
            return view

        run_id = uuid.uuid4().hex
        plan = self._plan(text)
        self.store.create({
            "run_id": run_id,
            "workflow_id": workflow.workflow_id,
            "entry": scope,
            "actor_id": int(actor_id),
            "subject_id": int(subject_id),
            "status": ST_RUNNING,
            "display_state": DS_PROCESSING,
            "stage": STEP_INTAKE,
            "plan_json": json.dumps(plan, ensure_ascii=False, sort_keys=True),
            "plan_digest": _digest(plan),
            "client_token": token,
            "workflow_version": f"{workflow.workflow_id}:{_digest(workflow.as_dict())}",
        })

        self._run_intake(run_id, text, actor_id, subject_id, attempt=1)
        return self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)

    # ---------------- 对外：确认保存后续跑 ----------------

    def confirm_meal(self, *, run_id: str, actor_id: int, subject_id: int,
                     meal_id: int,
                     items: Optional[List[Dict[str, Any]]] = None,
                     conversation_id: str = "", turn_seq: Any = None
                     ) -> Dict[str, Any]:
        """用户已在既有确认卡保存成功后调用：只读快照 + 跑营养角色。

        ``items`` 是用户在卡上最终确认的明细（含克重与来源）。它只进任务审计，
        不参与写库：真正落库的是 Java 已保存的餐次，快照也以那份数据为准。
        """

        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] == ST_CANCELLED:
            raise PersonalDietError(ERR_RUN_CANCELLED,
                                    "任务已取消，不再继续后续步骤")
        if not meal_id or int(meal_id) <= 0:
            raise PersonalDietError(ERR_MEAL_REQUIRED, "缺少 meal_id",
                                    status_code=400)

        summary = loads(run.get("summary_json")) or {}
        saved = summary.get("meal_id")
        if saved is not None:
            if int(saved) == int(meal_id):
                return self.view(run, actor_id=actor_id, subject_id=subject_id,
                                 replayed=True)
            raise PersonalDietError(
                ERR_MEAL_CONFLICT,
                f"本任务已绑定餐次 {saved}，不能再接入 {meal_id}")

        nutrition_step = self.store.get_step(run_id, 0, STEP_NUTRITION)
        if nutrition_step and nutrition_step.get("status") in ("completed", "partial"):
            # 营养结果已存在：同一餐次的重复确认直接回放，不重跑。
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)

        confirmed_items = self._confirmed_items(items)
        # 写入已由确认卡走 Java 完成；这里只把用户原话里的长期信息落成
        # **pending 候选**，绝不自动写 memories（MEMORY_AUTO_WRITE 也不影响）。
        memory_candidates = self._generate_memory_candidates(
            run["run_id"], int(run["actor_id"]), int(run["subject_id"]),
            self._message_of(run), conversation_id=conversation_id,
            turn_seq=turn_seq)
        self.store.update_run(
            run_id, status=ST_RUNNING, display_state=DS_SAVING,
            stage=STEP_NUTRITION,
            summary_json=json.dumps(
                {**summary, "meal_id": int(meal_id), "missing": [],
                 "memory_candidates": memory_candidates,
                 **({"confirmed_items": confirmed_items}
                    if confirmed_items else {})},
                ensure_ascii=False))
        # 用户已确认并保存：清掉解析阶段的待确认项，避免上游上下文继续显示"待选择"。
        # 同时把最终确认值写进 handoff，审计能区分"估算"与"用户指定"。
        intake_step = self.store.get_step(run_id, 0, STEP_INTAKE)
        if intake_step:
            intake_payload = loads(intake_step.get("payload_json")) or {}
            handoff = dict(intake_payload.get("handoff") or {})
            handoff["pending"] = []
            if confirmed_items:
                handoff["confirmed"] = confirmed_items
            intake_payload["handoff"] = handoff
            self.store.upsert_step(run_id, 0, STEP_INTAKE,
                                   payload_json=intake_payload)
        self.store.upsert_step(
            run_id, 0, STEP_INTAKE, role_id="personal.intake",
            status="completed", state="confirmed",
            error_code=None, error_message=None)

        return self._run_nutrition(run_id, actor_id, subject_id, int(meal_id),
                                   attempt=1)

    def retry_nutrition(self, *, run_id: str, actor_id: int,
                        subject_id: int) -> Dict[str, Any]:
        """保存成功但营养读取失败：只重读快照，不重新保存。"""

        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] == ST_CANCELLED:
            raise PersonalDietError(ERR_RUN_CANCELLED, "任务已取消，不再重试")
        summary = loads(run.get("summary_json")) or {}
        meal_id = summary.get("meal_id")
        if meal_id is None:
            raise PersonalDietError(ERR_MEAL_REQUIRED,
                                    "尚未保存任何餐次，不能只重读营养",
                                    status_code=409)
        step = self.store.get_step(run_id, 0, STEP_NUTRITION)
        if step and step.get("output_json") and step.get("status") in (
                "completed", "partial"):
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)
        attempt = int((step or {}).get("attempt") or 0) + 1
        self.store.update_run(run_id, status=ST_RUNNING,
                              display_state=DS_SAVING, stage=STEP_NUTRITION)
        return self._run_nutrition(run_id, actor_id, subject_id, int(meal_id),
                                   attempt=attempt)

    # ---------------- 对外：取消 / 恢复 / 读取 ----------------

    def cancel(self, *, run_id: str, actor_id: int,
               subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] == ST_CANCELLED:
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)
        if run["status"] in (ST_SUCCEEDED, ST_PARTIAL, ST_BLOCKED, ST_FAILED) \
                and run["display_state"] != DS_SAVED_PENDING_NUTRITION:
            raise PersonalDietError(ERR_RUN_FINISHED, "任务已经结束，无法取消")
        # 取消只终止协调任务：本链路从未写过库，因此不存在"取消后迟到写入"。
        self.store.update_run(
            run_id, status=ST_CANCELLED, display_state=DS_CANCELLED,
            error_code=ERR_RUN_CANCELLED, message="用户取消",
            finished_at=time.time())
        return self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)

    def recover(self, *, run_id: str, actor_id: int,
                subject_id: int) -> Dict[str, Any]:
        """重启后恢复：复用有效产物，不无条件从第一步重跑。"""

        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if run["status"] in (ST_CANCELLED, ST_SUCCEEDED):
            return self.view(run, actor_id=actor_id, subject_id=subject_id,
                             replayed=True)

        reused: List[str] = []
        rerun: List[str] = []
        intake = self.store.get_step(run_id, 0, STEP_INTAKE)
        intake_ok = bool(intake and intake.get("output_json")
                         and intake.get("status") in ("completed", "partial",
                                                      "completed_with_blockers"))
        if intake_ok:
            reused.append(STEP_INTAKE)
        else:
            plan = loads(run.get("plan_json")) or {}
            message = ""
            for step in plan.get("steps") or []:
                if step.get("step_id") == STEP_INTAKE:
                    message = str((step.get("inputs") or {}).get("message") or "")
            if not message:
                raise PersonalDietError(
                    "RUN_PLAN_INCOMPLETE", "恢复所需的上游输入已丢失",
                    status_code=409)
            self._run_intake(run_id, message, actor_id, subject_id,
                             attempt=int((intake or {}).get("attempt") or 1) + 1)
            rerun.append(STEP_INTAKE)
            return self._view_with_recovery(run_id, actor_id, subject_id,
                                            reused, rerun)

        summary = loads(run.get("summary_json")) or {}
        meal_id = summary.get("meal_id")
        if meal_id is not None and not summary.get("memory_candidates"):
            # 旧 run/中断 run：保存已完成但候选还没落，恢复时补齐（仍只落候选）。
            summary = self._ensure_memory_candidates(run, summary)
        step = self.store.get_step(run_id, 0, STEP_NUTRITION)
        nutrition_ok = bool(step and step.get("output_json")
                            and step.get("status") in ("completed", "partial"))
        if nutrition_ok:
            reused.append(STEP_NUTRITION)
        elif meal_id is not None:
            self._run_nutrition(run_id, actor_id, subject_id, int(meal_id),
                                attempt=int((step or {}).get("attempt") or 1))
            rerun.append(STEP_NUTRITION)
        # 没有 meal_id 时不自动前进：仍停在等待用户确认。
        return self._view_with_recovery(run_id, actor_id, subject_id,
                                        reused, rerun)

    def latest(self, *, actor_id: int, subject_id: int) -> Optional[Dict[str, Any]]:
        run = self.store.latest_for(actor_id, subject_id, PERSONAL_DIET_WORKFLOW_ID)
        if not run:
            return None
        return self.view(run, actor_id=actor_id, subject_id=subject_id)

    def get(self, *, run_id: str, actor_id: int,
            subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        return self.view(run, actor_id=actor_id, subject_id=subject_id)

    def run_for_meal(self, *, meal_id: int, actor_id: int,
                     subject_id: int) -> Dict[str, Any]:
        """从已保存餐次定位对应任务；找不到与越权返回同一个 404。

        查询本身按 actor+subject 过滤，不额外放宽可见性；页面因此无法区分
        “餐次不存在”与“餐次属于别人”。
        """

        run = self.store.find_by_meal(actor_id, subject_id,
                                      PERSONAL_DIET_WORKFLOW_ID, meal_id)
        if not run:
            raise PersonalDietError(ERR_RUN_NOT_FOUND, "任务不存在",
                                    status_code=404)
        return self.view(run, actor_id=actor_id, subject_id=subject_id)

    def step_context(self, *, run_id: str, step_id: str, actor_id: int,
                     subject_id: int) -> Dict[str, Any]:
        run = self._require(run_id)
        self._authorize(run, actor_id, subject_id)
        if step_id not in (STEP_INTAKE, STEP_NUTRITION):
            raise PersonalDietError("STEP_UNKNOWN", f"未登记的步骤：{step_id}",
                                    status_code=404)
        step = self.store.get_step(run_id, 0, step_id)
        if not step:
            return {
                "run_id": run_id, "step_id": step_id, "role_id": None,
                "status": "not_participated", "attempt": 0,
                "inputs": {}, "upstream": [], "output": {},
                "missing": [], "blockers": [], "degraded": False,
                "error_code": None, "message": "本步骤未参与本次任务",
            }
        payload = loads(step.get("payload_json")) or {}
        output = loads(step.get("output_json")) or {}
        handoff = payload.get("handoff") or {}
        return {
            "run_id": run_id,
            "step_id": step_id,
            "role_id": step.get("role_id"),
            "status": step.get("status"),
            "state": step.get("state"),
            "attempt": int(step.get("attempt") or 1),
            "task_id": step.get("task_id"),
            "inputs": self._context_inputs(step_id, payload),
            "upstream": handoff.get("upstream") or [],
            "confirmed": handoff.get("confirmed") or [],
            "pending": handoff.get("pending") or [],
            "output": self._context_output(step_id, output),
            "missing": output.get("missing") or handoff.get("missing") or [],
            "blockers": handoff.get("blockers") or output.get("blocked") or [],
            "degraded": bool(handoff.get("degraded")),
            "error_code": step.get("error_code"),
            "message": step.get("error_message"),
        }

    # ---------------- 内部：执行步骤 ----------------

    def _run_intake(self, run_id: str, message: str, actor_id: int,
                    subject_id: int, *, attempt: int) -> None:
        self.store.upsert_step(
            run_id, 0, STEP_INTAKE, role_id="personal.intake",
            status="running", state="processing", attempt=attempt,
            payload_json={"message": message,
                          "usage": "record_write",
                          "preview_validate": True,
                          "handoff": self._handoff(
                              run_id, STEP_INTAKE, attempt, actor_id, subject_id,
                              intent="diet_record", upstream=[], confirmed=[],
                              pending=[], meal_id=None, snapshot=None,
                              missing=[], blockers=[])})
        result = self._dispatch(ROLE_INTAKE, run_id, STEP_INTAKE, attempt,
                                actor_id, subject_id,
                                {"message": message, "usage": "record_write",
                                 "preview_validate": True})
        self.store.upsert_step(
            run_id, 0, STEP_INTAKE, role_id="personal.intake",
            status="failed" if not result["ok"] else "completed",
            state="blocked" if not result["ok"] else "proposed",
            task_id=result["step"].get("task_id"),
            token=(result["step"].get("client_token") or ""),
            output_json=result["output"] if result["ok"] else None,
            error_code=result["step"].get("error_code"),
            error_message=result["step"].get("error_message"),
            artifact_valid=bool(result["ok"]),
            attempt=attempt)
        if not result["ok"]:
            self.store.finish(
                run_id, status=ST_FAILED, display_state=DS_FAILED,
                error_code=result["step"].get("error_code") or ERR_INTAKE_FAILED,
                message=result["step"].get("error_message") or "食记执行失败",
                summary={"failed_step": STEP_INTAKE})
            return

        state, display, pending, blockers = self._classify_intake(
            result["output"], message)
        summary = {
            "proposal": self._proposal_projection(result["output"]),
            "missing": pending,
            "blockers": blockers,
            "intake_task_id": result["step"].get("task_id"),
        }
        if state == ST_WAITING_USER:
            self.store.upsert_step(
                run_id, 0, STEP_INTAKE, role_id="personal.intake",
                status="completed", state="waiting_confirm")
            self.store.update_run(
                run_id, status=ST_WAITING_USER, display_state=display,
                stage=STEP_INTAKE,
                summary_json=json.dumps(summary, ensure_ascii=False),
                message=self._waiting_message(pending))
            return
        self.store.finish(
            run_id, status=state, display_state=display,
            summary=summary, result={"coordinator": self._coordinator_block(state)},
            error_code="", message="")

    def _run_nutrition(self, run_id: str, actor_id: int, subject_id: int,
                       meal_id: int, *, attempt: int) -> Dict[str, Any]:
        run = self._require(run_id)
        summary = loads(run.get("summary_json")) or {}
        intake = self.store.get_step(run_id, 0, STEP_INTAKE)
        intake_output = (loads((intake or {}).get("output_json")) or {})
        pending = summary.get("missing") or []

        try:
            snapshot = self.snapshot_reader(subject_id, actor_id, meal_id)
        except SnapshotReadError as exc:
            self.store.upsert_step(
                run_id, 0, STEP_NUTRITION, role_id="personal.nutrition",
                status="failed", state="read_failed", attempt=attempt,
                error_code=exc.code, error_message=exc.message)
            self.store.update_run(
                run_id, status=ST_PARTIAL,
                display_state=DS_SAVED_PENDING_NUTRITION,
                stage=STEP_NUTRITION,
                summary_json=json.dumps(
                    {**summary, "meal_id": int(meal_id)}, ensure_ascii=False),
                error_code=exc.code,
                message="餐次已保存，但营养快照读取失败；可只重读快照，不会再次保存")
            return self.view(self._require(run_id), actor_id=actor_id,
                             subject_id=subject_id)

        snapshot_ref = {
            "meal_id": snapshot.get("meal_id"),
            "eat_date": snapshot.get("eat_date"),
            "meal_type": snapshot.get("meal_type"),
            "revision": snapshot.get("revision"),
            "snapshot_digest": snapshot.get("snapshot_digest"),
            "item_count": len(snapshot.get("items") or []),
        }
        upstream = [{
            "step_id": STEP_INTAKE,
            "role_id": "personal.intake",
            "task_id": (intake or {}).get("task_id"),
            "status": (intake or {}).get("status"),
            "artifact_digest": _digest(intake_output) if intake_output else None,
            "summary": self._intake_summary(intake_output),
        }]
        confirmed = [{
            "food_id": item.get("food_id"),
            "food_name": item.get("food_name"),
            "eat_weight_g": item.get("eat_weight_g"),
        } for item in (snapshot.get("items") or []) if isinstance(item, dict)]

        inputs = {
            "meal_snapshot": snapshot,
            "scope": "meal",
            "snapshot_source_note": f"meal_id={meal_id} revision={snapshot.get('revision')}",
        }
        handoff = self._handoff(
            run_id, STEP_NUTRITION, attempt, actor_id, subject_id,
            intent="diet_record", upstream=upstream, confirmed=confirmed,
            pending=pending, meal_id=int(meal_id), snapshot=snapshot_ref,
            missing=[], blockers=[])
        self.store.upsert_step(
            run_id, 0, STEP_NUTRITION, role_id="personal.nutrition",
            status="running", state="reading", attempt=attempt,
            payload_json={**inputs, "handoff": handoff})

        result = self._dispatch(ROLE_NUTRITION, run_id, STEP_NUTRITION, attempt,
                                actor_id, subject_id, inputs)
        if not result["ok"]:
            self.store.upsert_step(
                run_id, 0, STEP_NUTRITION, role_id="personal.nutrition",
                status="failed", state="failed",
                task_id=result["step"].get("task_id"),
                error_code=result["step"].get("error_code"),
                error_message=result["step"].get("error_message"),
                attempt=attempt)
            self.store.finish(
                run_id, status=ST_PARTIAL,
                display_state=DS_SAVED_PENDING_NUTRITION,
                stage=STEP_NUTRITION,
                summary={**summary, "meal_id": int(meal_id)},
                error_code=result["step"].get("error_code") or ERR_NUTRITION_SNAPSHOT_UNAVAILABLE,
                message="餐次已保存，但营养分析执行失败；可重试分析，不会再次保存")
            return self.view(self._require(run_id), actor_id=actor_id,
                             subject_id=subject_id)

        output = result["output"]
        self.store.upsert_step(
            run_id, 0, STEP_NUTRITION, role_id="personal.nutrition",
            status="completed" if output.get("status") == "complete" else "partial",
            state="completed",
            task_id=result["step"].get("task_id"),
            output_json=output,
            artifact_valid=True, attempt=attempt,
            error_code=None, error_message=None)

        missing = list(output.get("missing") or [])
        overall = ST_SUCCEEDED if output.get("status") == "complete" else ST_PARTIAL
        display = DS_NUTRITION_READY if overall == ST_SUCCEEDED else DS_PARTIAL
        final = {
            "coordinator": self._coordinator_block(overall),
            "meal": snapshot_ref,
            "nutrition": {
                "headline": output.get("headline") or {},
                "nutrient_sum": output.get("nutrient_sum") or {},
                "scope": "meal",
                "daily_comparison_performed": False,
                "rule": output.get("rule"),
            },
            "missing": missing,
            "notes": [
                "本结果只解释这一餐，不判断全天是否摄入不足",
                "缺失营养素不补零；快照由 Java 饮食分析接口提供",
            ],
        }
        self.store.finish(
            run_id, status=overall, display_state=display, stage=STEP_NUTRITION,
            summary={**summary, "meal_id": int(meal_id)},
            result=final, error_code="", message="")
        return self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)

    def _dispatch(self, role: str, run_id: str, step_id: str, attempt: int,
                  actor_id: int, subject_id: int,
                  inputs: Dict[str, Any]) -> Dict[str, Any]:
        spec = self.specs.get(role)
        if spec is None:
            raise PersonalDietError("ROLE_NOT_REGISTERED",
                                    f"缺少角色配置：{role}", status_code=500)
        dispatcher = self.dispatcher_factory()
        flow_id = f"{run_id}:{step_id}:{attempt}"
        return submit_role(dispatcher, spec, actor_id=actor_id,
                           subject_id=subject_id, inputs=inputs,
                           flow_id=flow_id)

    # ---------------- 内部：状态判定 ----------------

    def _classify_intake(self, output: Dict[str, Any], message: str
                         ) -> Tuple[str, str, List[Dict[str, Any]],
                                    List[Dict[str, Any]]]:
        missing = list(output.get("missing") or [])
        blocked = list(output.get("blocked") or [])
        intent = output.get("intent") or {}
        proposal = (output.get("proposed_actions") or [{}])[0] or {}

        pending: List[Dict[str, Any]] = []
        if output.get("requires_selection"):
            pending.extend(missing or [{"kind": "food_choice",
                                        "reason": "variant_not_selected"}])
        if output.get("requires_quantity_review"):
            for review in output.get("quantity_review") or []:
                pending.append({
                    "kind": "quantity_review",
                    "food_name": review.get("food_name"),
                    "eat_weight_g": review.get("eat_weight"),
                    "unit": review.get("unit"),
                    "amount_text": review.get("amount_text"),
                    "weight_basis": review.get("weight_basis"),
                    "variants": review.get("variants") or [],
                    "reason": review.get("reason") or "按常见份量折算，请确认重量",
                })
        if output.get("requires_portion_confirm"):
            # 面包/牛奶等有多种常见规格：停在确认步骤由用户选口径或填克重，
            # 不用通用 1片=15g 之类的兜底替用户拍。
            for review in output.get("portion_review") or []:
                pending.append({
                    "kind": "portion_choice",
                    "food_name": review.get("food_name"),
                    "unit": review.get("unit"),
                    "amount_text": review.get("amount_text"),
                    "weight_basis": review.get("weight_basis"),
                    "portion_options": review.get("portion_options") or [],
                    "reason": review.get("reason") or "份量无法可靠折算，请选择口径或填写克重",
                })
        for item in blocked:
            pending.append({
                "kind": "unresolved_food",
                "food_name": item.get("food_name"),
                "reason": item.get("message") or "未能确认是哪种食物",
            })
        if not intent or not intent.get("connector"):
            if any(word in message for word in _DIET_WORDS):
                pending.append({
                    "kind": "quantity",
                    "reason": "没有识别到明确份量，请补充克重或可换算的单位",
                })
            else:
                return (ST_PARTIAL, DS_NO_INTENT, [],
                        [{"message": "未识别到饮食记录意图"}])

        if not pending and output.get("requires_confirmation"):
            pending.append({"kind": "confirmation",
                            "reason": "需要你确认食物、数量与生熟后才能保存"})
        if not pending:
            # 食记只能出提议；没有任何待确认项也说明提议不可用。
            pending.append({"kind": "confirmation",
                            "reason": "请确认记录内容"})
        return (ST_WAITING_USER, DS_WAITING_CONFIRM, pending, blocked)

    @staticmethod
    def _waiting_message(pending: List[Dict[str, Any]]) -> str:
        kinds = {item.get("kind") for item in pending}
        if "quantity" in kinds:
            return "等待补充份量"
        if "food_choice" in kinds or "unresolved_food" in kinds:
            return "等待确认食物或生熟变体"
        if "portion_choice" in kinds:
            return "等待确认份量口径"
        if "quantity_review" in kinds:
            return "等待确认折算后的重量"
        return "等待用户确认后保存"

    # ---------------- 内部：投影 ----------------

    def view(self, run: Dict[str, Any], *, actor_id: int, subject_id: int,
             replayed: bool = False) -> Dict[str, Any]:
        self._authorize(run, actor_id, subject_id)
        steps = self.store.steps(run["run_id"])
        summary = loads(run.get("summary_json")) or {}
        result = loads(run.get("result_json")) or {}
        intake = next((s for s in steps if s["step_id"] == STEP_INTAKE), None)
        nutrition = next((s for s in steps if s["step_id"] == STEP_NUTRITION), None)
        intake_output = loads((intake or {}).get("output_json")) or {}

        proposal = summary.get("proposal") or self._proposal_projection(intake_output)
        known = self._known_constraints(run["subject_id"]) \
            if run.get("status") == ST_WAITING_USER else None
        if proposal and known is not None:
            # 确认卡专用的「已知禁忌」提示：只展示，不参与解析与写入。
            proposal = {**proposal, "known_constraints": known}

        return {
            "run_id": run["run_id"],
            "workflow_id": run["workflow_id"],
            "status": run["status"],
            "display_state": run["display_state"],
            "stage": run.get("stage"),
            "entry": run.get("entry"),
            "actor_id": run.get("actor_id"),
            "subject_id": run.get("subject_id"),
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"),
            "message": run.get("message"),
            "error_code": run.get("error_code"),
            "replayed": replayed,
            "coordinator": result.get("coordinator")
            or self._coordinator_block(run["status"]),
            "steps": [self._step_projection(s) for s in steps],
            "agent_states": self._agent_states(intake, nutrition, run["status"]),
            "proposal": proposal,
            "known_constraints": known,
            "memory_candidates": summary.get("memory_candidates"),
            "pending": summary.get("missing") or [],
            "blockers": summary.get("blockers") or [],
            "meal": result.get("meal") or (
                {"meal_id": summary.get("meal_id")}
                if summary.get("meal_id") is not None else None),
            "nutrition": result.get("nutrition"),
            "missing": result.get("missing") or summary.get("missing") or [],
            "confirmed_items": summary.get("confirmed_items") or [],
            "notes": result.get("notes") or [],
        }

    def _step_projection(self, step: Dict[str, Any]) -> Dict[str, Any]:
        output = loads(step.get("output_json")) or {}
        return {
            "step_id": step["step_id"],
            "role_id": step.get("role_id"),
            "status": step.get("status"),
            "state": step.get("state"),
            "attempt": int(step.get("attempt") or 1),
            "task_id": step.get("task_id"),
            "error_code": step.get("error_code"),
            "error_message": step.get("error_message"),
            "summary": self._intake_summary(output)
            if step["step_id"] == STEP_INTAKE else self._nutrition_summary(output),
            "has_output": bool(step.get("output_json")),
        }

    @staticmethod
    def _intake_summary(output: Dict[str, Any]) -> Dict[str, Any]:
        intent = output.get("intent") or {}
        proposal = (output.get("proposed_actions") or [{}])[0] or {}
        return {
            "summary": intent.get("summary"),
            "item_count": len(proposal.get("items") or []),
            "requires_confirmation": bool(output.get("requires_confirmation")),
            "requires_selection": bool(output.get("requires_selection")),
        }

    @staticmethod
    def _nutrition_summary(output: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "headline": output.get("headline") or {},
            "scope": output.get("scope"),
            "complete": (output.get("nutrient_sum") or {}).get("complete"),
            "missing_count": len(output.get("missing") or []),
        }

    @staticmethod
    def _proposal_projection(output: Dict[str, Any]) -> Dict[str, Any]:
        proposal = (output.get("proposed_actions") or [{}])[0] or {}
        intent = output.get("intent") or {}
        return {
            "summary": intent.get("summary"),
            "impact": intent.get("impact"),
            "items": [
                {"food_name": item.get("food_name"),
                 "eat_weight": item.get("eat_weight"),
                 "food_id": item.get("food_id"),
                 "match": item.get("match"),
                 "match_label": item.get("match_label"),
                 "candidates": item.get("candidates"),
                 # 估算来源与可选变体随提议下发：卡片据此显示"2个≈100g（估算）"，
                 # 并允许在确认前改重量/改生熟变体。
                 "amount_text": item.get("amount_text"),
                 "unit": item.get("unit"),
                 "weight_source": item.get("weight_source") or "unspecified",
                 "weight_basis": item.get("weight_basis"),
                 "variants": item.get("variants"),
                 # 份量口径不可唯一确定时，卡片据此显示选项并禁用保存，
                 # 直到用户选择或改填克重。
                 "needs_portion_confirm": bool(item.get("needs_portion_confirm")),
                 "portion_options": item.get("portion_options") or []}
                for item in (proposal.get("items") or []) if isinstance(item, dict)
            ],
            "params": proposal.get("params") or {},
            "client_token": proposal.get("client_token"),
            "requires_user_confirm": True,
        }

    def _agent_states(self, intake: Optional[Dict[str, Any]],
                      nutrition: Optional[Dict[str, Any]],
                      run_status: str) -> Dict[str, Any]:
        return {
            "chief": {"state": self._chief_state(run_status), "label": "知衡"},
            "personal.intake": {
                "state": self._role_state(intake),
                "label": "食记",
            },
            "personal.nutrition": {
                "state": self._role_state(nutrition,
                                          not_started="not_participated"),
                "label": "量衡",
            },
        }

    @staticmethod
    def _chief_state(run_status: str) -> str:
        return {
            ST_RUNNING: "working",
            ST_WAITING_USER: "waiting",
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
        if step.get("state") == "waiting_confirm":
            return "waiting"
        status = step.get("status")
        if status == "running":
            return "working"
        if status == "failed":
            return "failed"
        # partial 不能被折叠成 done：步骤/整单都说"部分完成"时，角色气泡也必须是
        # 部分完成，否则同一状态在三处给出不同结论（本轮回归点）。
        if status == "partial":
            return "partial"
        if status == "completed":
            return "done"
        if status == "waiting":
            return "waiting"
        return "idle"

    @staticmethod
    def _coordinator_block(status: str) -> Dict[str, Any]:
        mapping = {
            ST_RUNNING: ("working", "正在协调本次饮食任务"),
            ST_WAITING_USER: ("waiting", "等待你确认食物、数量或生熟"),
            ST_SUCCEEDED: ("done", "本餐已记录，营养结果已读取"),
            ST_PARTIAL: ("partial", "已完成部分步骤，缺口已如实列出"),
            ST_BLOCKED: ("blocked", "步骤被阻断，未继续下游"),
            ST_FAILED: ("failed", "本次任务失败"),
            ST_CANCELLED: ("cancelled", "本次任务已取消"),
        }
        state, label = mapping.get(status, ("unknown", "状态未知"))
        return {"agent": "知衡", "state": state, "label": label}

    @staticmethod
    def _context_inputs(step_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if step_id == STEP_INTAKE:
            return {"message": payload.get("message"),
                    "usage": payload.get("usage"),
                    "preview_validate": payload.get("preview_validate")}
        snapshot = payload.get("meal_snapshot") or {}
        return {
            "scope": payload.get("scope"),
            "meal": {
                "meal_id": snapshot.get("meal_id"),
                "eat_date": snapshot.get("eat_date"),
                "meal_type": snapshot.get("meal_type"),
                "revision": snapshot.get("revision"),
                "snapshot_digest": snapshot.get("snapshot_digest"),
                "item_count": len(snapshot.get("items") or []),
            },
        }

    @staticmethod
    def _context_output(step_id: str, output: Dict[str, Any]) -> Dict[str, Any]:
        if not output:
            return {}
        if step_id == STEP_INTAKE:
            proposal = (output.get("proposed_actions") or [{}])[0] or {}
            return {
                "status": output.get("status"),
                "intent": output.get("intent"),
                "items": proposal.get("items") or [],
                "client_token": proposal.get("client_token"),
                "requires_confirmation": output.get("requires_confirmation"),
                "requires_selection": output.get("requires_selection"),
                "blocked": output.get("blocked") or [],
            }
        return {
            "status": output.get("status"),
            "headline": output.get("headline") or {},
            "snapshot_ref": output.get("snapshot_ref") or {},
            "reference_scope": output.get("reference_scope") or {},
            "missing": output.get("missing") or [],
        }

    # ---------------- 内部：基础 ----------------

    def _known_constraints(self, subject_id: Any) -> Dict[str, Any]:
        """确认卡的「已知禁忌」提示（只读已确认记忆，限条数）。

        只做展示：解析阶段从不读记忆，这里也不改写任何 items / pending。
        """
        try:
            rows = self.constraint_reader(int(subject_id)) or []
            read_ok, error = True, ""
        except Exception as exc:  # noqa: BLE001 - 提示读不到不能挡住确认流程
            rows, read_ok = [], False
            error = f"{type(exc).__name__}: {str(exc)[:120]}"
        items = [
            {"id": row.get("id"), "content": row.get("content")}
            for row in rows[:KNOWN_CONSTRAINT_LIMIT]
            if isinstance(row, dict) and row.get("content")
        ]
        return {
            "items": items,
            "count": len(items),
            "source": "memory_confirmed",
            "read_ok": read_ok,
            "error": error,
            "display_only": True,
            "note": "仅作确认卡提示：记录实际已吃食物，不据此阻断或改写解析结果",
        }

    def _generate_memory_candidates(self, run_id: str, actor_id: int,
                                    subject_id: int, message: str, *,
                                    conversation_id: str = "",
                                    turn_seq: Any = None) -> Dict[str, Any]:
        """写入完成后只落**候选**：不写 memories，也不受自动写入开关影响。

        P3：统一走 ``memory.task_feedback``，由它校验身份、run 归属与状态
        （取消/失败/迟到一律不产候选），候选归属 ``subject_id``。
        """
        result: Dict[str, Any] = {
            "proposed": 0, "stored": 0, "auto_write": False, "error": "",
        }
        text = str(message or "").strip()
        if not text:
            return result
        try:
            from memory.task_feedback import offer_task_candidates

            feedback = offer_task_candidates(
                actor_id=actor_id, subject_id=subject_id, run_id=run_id,
                text=text, source=MEMORY_CANDIDATE_SOURCE,
                conversation_id=conversation_id, turn_seq=turn_seq,
                store=self.store, gateway=self.gateway)
            result["proposed"] = feedback.offered
            result["stored"] = feedback.stored
            if feedback.refused and feedback.refused != "NO_EXPLICIT_STATEMENTS":
                result["error"] = feedback.refused
        except Exception as exc:  # noqa: BLE001 - 候选失败不打断营养读取
            result["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return result

    def _ensure_memory_candidates(self, run: Dict[str, Any],
                                  summary: Dict[str, Any]) -> Dict[str, Any]:
        """恢复路径补齐候选（已有候选则不重复抽取）。"""
        record = self._generate_memory_candidates(
            run["run_id"], int(run["actor_id"]), int(run["subject_id"]),
            self._message_of(run))
        updated = {**summary, "memory_candidates": record}
        self.store.update_run(run["run_id"], summary_json=json.dumps(
            updated, ensure_ascii=False))
        return updated

    @staticmethod
    def _message_of(run: Dict[str, Any]) -> str:
        plan = loads(run.get("plan_json")) or {}
        for step in plan.get("steps") or []:
            if step.get("step_id") == STEP_INTAKE:
                return str((step.get("inputs") or {}).get("message") or "")
        return ""

    @staticmethod
    def _handoff(run_id: str, step_id: str, attempt: int, actor_id: int,
                 subject_id: int, *, intent: str, upstream: List[Dict[str, Any]],
                 confirmed: List[Dict[str, Any]], pending: List[Dict[str, Any]],
                 meal_id: Optional[int], snapshot: Optional[Dict[str, Any]],
                 missing: List[Dict[str, Any]],
                 blockers: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "run_id": run_id,
            "step_id": step_id,
            "attempt": attempt,
            "actor_id": actor_id,
            "subject_id": subject_id,
            "request_intent": intent,
            "upstream": upstream,
            "confirmed": confirmed,
            "pending": pending,
            "meal_id": meal_id,
            "snapshot": snapshot,
            "missing": missing,
            "blockers": blockers,
            "degraded": False,
        }

    def _plan(self, message: str) -> Dict[str, Any]:
        return {
            "workflow_id": PERSONAL_DIET_WORKFLOW_ID,
            "group": "personal",
            "scope": SCOPE_USER,
            "steps": [
                {"step_id": STEP_INTAKE, "role_id": "intake",
                 "depends_on": [], "inputs": {"message": message,
                                              "usage": "record_write",
                                              "preview_validate": True}},
                {"step_id": STEP_NUTRITION, "role_id": "nutrition",
                 "depends_on": [STEP_INTAKE],
                 "inputs": {"scope": "meal", "source": "java_meal_analysis"}},
            ],
            "limits": {"max_tokens": 28000, "max_calls": 8},
        }

    def _ensure_roles(self, role_ids: Tuple[str, ...]) -> None:
        for role_id in role_ids:
            if self.role_catalog.get("personal", role_id) is None:
                raise PersonalDietError(
                    "ROLE_NOT_REGISTERED",
                    f"角色 personal.{role_id} 未在注册目录中", status_code=500)
            if role_id not in self.specs:
                raise PersonalDietError(
                    "ROLE_SPEC_MISSING",
                    f"角色 personal.{role_id} 缺少配置", status_code=500)

    @staticmethod
    def _confirmed_items(items: Optional[List[Dict[str, Any]]]
                         ) -> List[Dict[str, Any]]:
        """把卡片最终确认值收敛成审计字段（克重 + 来源），非法项直接丢弃。"""

        out: List[Dict[str, Any]] = []
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            try:
                weight = int(round(float(raw.get("eat_weight")
                                        or raw.get("eat_weight_g") or 0)))
            except (TypeError, ValueError):
                continue
            if weight <= 0:
                continue
            source = str(raw.get("weight_source") or "").strip()
            if source not in ("estimated", "stated", "user", "unspecified"):
                source = "unspecified"
            out.append({
                "food_id": raw.get("food_id"),
                # 名称以用户最终选定的食物为准（候选/生熟变体），与 diet_item、
                # 营养快照保持同一个名字；没选过才退回基础食物名。
                "food_name": raw.get("matched_name") or raw.get("food_name"),
                "eat_weight_g": weight,
                "weight_source": source,
            })
        return out

    def _active_duplicate(self, actor_id: int, subject_id: int,
                          workflow_id: str, text: str
                          ) -> Optional[Dict[str, Any]]:
        """短窗口内同一原文、且上一条仍在执行/等待确认的任务 → 视为重复发送。"""

        recent = self.store.latest_for(actor_id, subject_id, workflow_id)
        if not recent or recent.get("status") not in (ST_RUNNING,
                                                      ST_WAITING_USER):
            return None
        try:
            age = time.time() - float(recent.get("created_at") or 0)
        except (TypeError, ValueError):
            return None
        if age > _DUPLICATE_WINDOW_SEC:
            return None
        plan = loads(recent.get("plan_json")) or {}
        for step in plan.get("steps") or []:
            if step.get("step_id") != STEP_INTAKE:
                continue
            previous = str((step.get("inputs") or {}).get("message") or "").strip()
            if previous and previous == text:
                return recent
        return None

    def _require(self, run_id: str) -> Dict[str, Any]:
        run = self.store.get(run_id)
        if not run:
            raise PersonalDietError(ERR_RUN_NOT_FOUND, "任务不存在",
                                    status_code=404)
        return run

    @staticmethod
    def _authorize(run: Dict[str, Any], actor_id: int, subject_id: int) -> None:
        """只认创建时的那一对 (actor, subject)：切账号后不能读到别人的任务。"""

        if int(run.get("actor_id") or -1) != int(actor_id) \
                or int(run.get("subject_id") or -1) != int(subject_id):
            raise PersonalDietError(ERR_RUN_FORBIDDEN,
                                    "无权访问该任务", status_code=403)

    def _view_with_recovery(self, run_id: str, actor_id: int, subject_id: int,
                            reused: List[str], rerun: List[str]) -> Dict[str, Any]:
        view = self.view(self._require(run_id), actor_id=actor_id,
                         subject_id=subject_id)
        view["recovery"] = {"reused": reused, "rerun": rerun}
        return view
