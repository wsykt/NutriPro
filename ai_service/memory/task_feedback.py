# -*- coding: utf-8 -*-
"""任务结果回流（P3）：任务产物只产出记忆候选，绝不直接写记忆事实。

三条任务产物都走同一条通道
--------------------------
- 周报编辑后的明确陈述（``weekly_report_edit``）；
- 饮食建议被采纳后用户补充的明确陈述（``advice_adopted``）；
- 记录确认时用户原话里的长期信息（``diet_record``）。

它们都只调用 :meth:`MemoryStore.add_candidates`，不调用 ``add``。候选仍由用户
在记忆抽屉里确认后才成为事实，与 P1 的 ``memory_candidates`` 完全同一条链路。

四道闸门（任何一道不通过都不落候选）
----------------------------------
1. **身份**：``actor_id`` 与 ``subject_id`` 分开校验；跨主体必须过关系网关，
   查询失败或已撤权一律拒绝（fail-closed）。候选归属 ``subject_id``，绝不归属 actor。
2. **run 归属**：run 必须存在，且创建时的 ``actor_id`` / ``subject_id`` 与本次
   调用完全一致，否则按"不存在"拒绝，不泄漏他人任务。
3. **run 状态**：``cancelled`` 直接拒绝；``failed`` / ``blocked`` 也不产候选。
4. **迟到**：同一 ``(actor, subject, workflow)`` 已有更新的 run 时，旧 run 视为
   迟到，不再产候选。这条只管"迟到响应不得新增候选"。

用户主动确认**已存在**的候选是另一条判断，见
:func:`candidate_write_block_reason`：只有取消、失败/阻断、明确冲突或任务
记录已归档时才拒绝；更新任务存在但陈述并不冲突时，用户确认照常生效。

三种情况的规则
--------------
- **取消**：候选所属 run 已 ``cancelled`` → ``RUN_CANCELLED``，不得写入。
- **明确冲突**：更新的同类任务提出了与候选同 kind、同对象、极性相反的陈述
  （如"不吃香菜" vs "可以吃香菜"）→ ``RUN_CONFLICT``，先让用户处理新陈述。
- **任务归档**：run 记录已不可查（保留策略清理或记录缺失）→ ``RUN_ARCHIVED``，
  fail-closed；无法证明它未被取消时，不能把候选写成记忆。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

SOURCE_WEEKLY_EDIT = "weekly_report_edit"
SOURCE_ADVICE_ADOPT = "advice_adopted"
SOURCE_RECORD_CONFIRM = "diet_record"

ERR_ACTOR_REQUIRED = "TASK_ACTOR_REQUIRED"
ERR_SUBJECT_REQUIRED = "TASK_SUBJECT_REQUIRED"
ERR_RUN_REQUIRED = "TASK_RUN_REQUIRED"
ERR_RUN_NOT_FOUND = "RUN_NOT_FOUND"
ERR_RUN_FORBIDDEN = "RUN_FORBIDDEN"
ERR_RUN_CANCELLED = "RUN_CANCELLED"
ERR_RUN_NOT_ELIGIBLE = "RUN_NOT_ELIGIBLE"
ERR_RUN_LATE = "RUN_LATE"
ERR_RUN_CONFLICT = "RUN_CONFLICT"
ERR_RUN_ARCHIVED = "RUN_ARCHIVED"
ERR_ACCESS_DENIED = "TASK_ACCESS_DENIED"
ERR_NO_STATEMENTS = "NO_EXPLICIT_STATEMENTS"

# 只有这些状态允许继续产出候选。取消/失败/阻断一律拒绝。
_WRITABLE_STATUSES = frozenset({"running", "waiting_user", "succeeded", "partial"})
_TERMINAL_REFUSED = frozenset({"cancelled", "failed", "blocked"})

# 只有任务产物来源才需要复查 run。对话候选也可能带 ``origin_run_id``
# （仅作追溯），但那个 id 不一定存在于工作流 run 台账，不能按"归档"拒绝。
TASK_SOURCES = frozenset({SOURCE_WEEKLY_EDIT, SOURCE_ADVICE_ADOPT,
                          SOURCE_RECORD_CONFIRM})


# 路由层与测试共享的 run 存储；测试可替换，生产按默认路径懒加载。
_run_store: Any = None


def set_run_store(store: Any) -> None:
    global _run_store
    _run_store = store


def get_run_store() -> Any:
    global _run_store
    if _run_store is None:
        from agent.team.workflow_run_store import WorkflowRunStore
        _run_store = WorkflowRunStore()
    return _run_store


class TaskFeedbackError(RuntimeError):
    """带稳定机器码的业务拒绝（路由层直接映射状态码）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class FeedbackResult:
    offered: int = 0
    stored: int = 0
    candidate_ids: List[str] = field(default_factory=list)
    refused: str = ""
    message: str = ""
    auto_write: bool = False

    @property
    def ok(self) -> bool:
        return not self.refused

    def as_dict(self) -> Dict[str, Any]:
        return {
            "offered": self.offered,
            "stored": self.stored,
            "candidate_ids": list(self.candidate_ids),
            "refused": self.refused,
            "auto_write": False,
        }


def _positive(value: Any) -> Optional[int]:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _resolve_gateway(gateway: Any) -> Any:
    if gateway is not None:
        return gateway
    try:
        from agent.team.relation_gateway import build_relation_gateway
        return build_relation_gateway()
    except Exception:  # noqa: BLE001 - 没有数据源时按"查不了"拒绝
        return None


def _access_denied_reason(actor_id: int, subject_id: int, gateway: Any) -> str:
    """跨主体访问复查；本人直接放行，其余一律过关系网关（fail-closed）。"""

    from agent.team.access_gate import decide
    from agent.team.contracts import AccessAction

    decision = decide(actor_id, subject_id, AccessAction.WRITE,
                      _resolve_gateway(gateway))
    return "" if decision.allowed else decision.error_code or decision.reason.value


def _run_refusal(run: Dict[str, Any], actor_id: int, subject_id: int,
                 store: Any, *, require_latest: bool) -> str:
    """返回拒绝码；空字符串表示可以继续产候选。"""

    if int(run.get("actor_id") or -1) != int(actor_id) \
            or int(run.get("subject_id") or -1) != int(subject_id):
        # 与"不存在"同构：不告诉调用方这个 run 属于谁。
        return ERR_RUN_NOT_FOUND

    status = str(run.get("status") or "")
    if status == "cancelled":
        return ERR_RUN_CANCELLED
    if status in _TERMINAL_REFUSED or status not in _WRITABLE_STATUSES:
        return ERR_RUN_NOT_ELIGIBLE

    if require_latest and hasattr(store, "latest_for"):
        latest = store.latest_for(actor_id, subject_id, run.get("workflow_id"))
        if latest and str(latest.get("run_id")) != str(run.get("run_id")):
            return ERR_RUN_LATE
    return ""


def offer_task_candidates(
    *,
    actor_id: Any,
    subject_id: Any,
    run_id: str,
    text: str = "",
    items: Optional[Sequence[Dict[str, Any]]] = None,
    source: str,
    source_text: str = "",
    conversation_id: str = "",
    turn_seq: Any = None,
    trace_id: str = "",
    store: Any = None,
    gateway: Any = None,
    require_latest: bool = True,
    strict: bool = False,
) -> FeedbackResult:
    """把任务产出的明确陈述落成 pending 候选。

    ``items`` 可由调用方直接给出（已抽取）；为空时才用 ``text`` 走规则抽取。
    ``strict=True`` 时业务拒绝抛 :class:`TaskFeedbackError`；默认返回带
    ``refused`` 的结果，供"候选失败不影响主流程"的调用方使用。
    """

    actor = _positive(actor_id)
    subject = _positive(subject_id)
    if actor is None:
        return _refuse(ERR_ACTOR_REQUIRED, "缺少有效的操作人身份", strict, 400)
    if subject is None:
        return _refuse(ERR_SUBJECT_REQUIRED, "缺少有效的记忆归属主体", strict, 400)
    if not str(run_id or "").strip():
        return _refuse(ERR_RUN_REQUIRED, "缺少任务编号", strict, 400)

    denied = _access_denied_reason(actor, subject, gateway)
    if denied:
        return _refuse(ERR_ACCESS_DENIED, f"当前无权代表该用户写入记忆：{denied}",
                       strict, 403)

    if store is None:
        store = get_run_store()

    run = store.get(str(run_id))
    if not run:
        return _refuse(ERR_RUN_NOT_FOUND, "任务不存在", strict, 404)

    refusal = _run_refusal(run, actor, subject, store,
                           require_latest=require_latest)
    if refusal == ERR_RUN_NOT_FOUND:
        return _refuse(refusal, "任务不存在", strict, 404)
    if refusal == ERR_RUN_CANCELLED:
        return _refuse(refusal, "任务已取消，不能再产生记忆候选", strict, 409)
    if refusal == ERR_RUN_LATE:
        return _refuse(refusal, "任务已过期（有更新的同类任务），不再产生候选",
                       strict, 409)
    if refusal:
        return _refuse(refusal, "任务未成功完成，不能产生记忆候选", strict, 409)

    extracted: List[Dict[str, Any]] = [dict(item) for item in (items or [])
                                       if isinstance(item, dict)]
    if not extracted:
        raw_text = str(text or "").strip()
        if not raw_text:
            return _refuse(ERR_NO_STATEMENTS, "没有可回流的明确陈述", strict, 400)
        try:
            from memory.extractor import extract
            extracted = extract(raw_text)
        except Exception as exc:  # noqa: BLE001 - 抽取失败不写库
            logger.debug("任务记忆候选抽取失败：%s", exc)
            extracted = []
    if not extracted:
        return _refuse(ERR_NO_STATEMENTS, "没有识别到可回流的明确陈述", strict, 400)

    from memory import store as _store

    evidence = str(source_text or text or "").strip()[:120]
    added = _store.memory_store.add_candidates(
        subject, extracted, source=source, source_text=evidence,
        origin_conversation_id=str(conversation_id or ""),
        origin_turn_seq=turn_seq, origin_run_id=str(run_id),
        origin_trace_id=str(trace_id or ""), origin_actor_id=actor)

    result = FeedbackResult(offered=len(extracted), stored=added)
    if added:
        try:
            rows = _store.memory_store.list_candidates(subject, status="pending",
                                                       limit=200)
            ids = [row["id"] for row in rows
                   if str(row.get("origin_run_id") or "") == str(run_id)]
            result.candidate_ids = ids
        except Exception:  # noqa: BLE001 - 编号只用于回执，取不到不影响落库
            result.candidate_ids = []
    return result


def _explicit_conflict(candidate: Dict[str, Any], current_run: Dict[str, Any],
                       subject: int, store: Any, memory: Any = None) -> bool:
    """更新的同类任务是否提出了与候选**明确相反**的陈述。

    "明确冲突"限定为：同 kind、同对象、极性相反（复用记忆存储的冲突判定，
    宁可漏判也不把互补偏好误判成冲突）。只有仍有效的新陈述
    （pending / confirmed）才算数；用户已拒绝的新陈述不构成冲突。
    """

    kind = str(candidate.get("kind") or "")
    content = str(candidate.get("content") or "")
    if not kind or not content:
        return False
    try:
        from memory.store import MemoryStore
    except Exception:  # noqa: BLE001 - 判不了冲突时按"不冲突"处理
        return False

    old_subject, old_polarity = MemoryStore._subject_polarity(content, kind)
    if not old_subject or old_polarity == 0:
        return False

    current_run_id = str(current_run.get("run_id") or "")
    workflow = str(current_run.get("workflow_id") or "")
    try:
        current_created = float(current_run.get("created_at") or 0)
    except (TypeError, ValueError):
        current_created = 0.0

    if memory is None:
        try:
            from memory import store as _store
            memory = _store.memory_store
        except Exception:  # noqa: BLE001
            return False

    for status in ("pending", "confirmed"):
        try:
            rows = memory.list_candidates(subject, status=status, limit=200)
        except Exception:  # noqa: BLE001 - 读不到候选不算冲突
            rows = []
        for row in rows:
            if str(row.get("kind") or "") != kind:
                continue
            other_id = str(row.get("origin_run_id") or "")
            if not other_id or other_id == current_run_id:
                continue
            if not hasattr(store, "get"):
                continue
            other = store.get(other_id)
            if not other or str(other.get("workflow_id") or "") != workflow:
                continue
            try:
                if float(other.get("created_at") or 0) <= current_created:
                    continue
            except (TypeError, ValueError):
                continue
            new_subject, new_polarity = MemoryStore._subject_polarity(
                str(row.get("content") or ""), kind)
            if new_subject and new_subject == old_subject \
                    and new_polarity == -old_polarity:
                return True
    return False


def candidate_write_block_reason(candidate: Dict[str, Any],
                                 store: Any = None,
                                 memory: Any = None) -> str:
    """确认候选前复查（用户主动确认**已存在**的候选）。

    与"迟到响应不得新增候选"分开：有更新的同类任务本身**不**阻断确认，
    只有下面三种情况拒绝，返回稳定机器码；空字符串表示允许写。

    1. 取消：run 已 ``cancelled`` → :data:`ERR_RUN_CANCELLED`；
    2. 明确冲突：更新任务提出了同对象、极性相反的陈述 →
       :data:`ERR_RUN_CONFLICT`；
    3. 任务归档：run 记录不可查（保留策略清理/记录缺失）→
       :data:`ERR_RUN_ARCHIVED`（fail-closed，无法证明未被取消）。

    失败/阻断的 run 沿用产候选时的规则（``ERR_RUN_NOT_ELIGIBLE``）。
    非任务来源（对话抽取/手动添加，即使带 ``origin_run_id``）不受影响。
    """

    source = str((candidate or {}).get("source") or "").strip()
    if source not in TASK_SOURCES:
        return ""
    run_id = str((candidate or {}).get("origin_run_id") or "").strip()
    if not run_id:
        return ""
    if store is None:
        store = get_run_store()
    run = store.get(run_id)
    if not run:
        # 记录已被归档/清理：无法复查它是否被取消或与更新任务冲突，
        # 用户主动确认也不能凭空写成记忆（fail-closed）。
        return ERR_RUN_ARCHIVED

    subject = _positive(candidate.get("user_id"))
    actor = _positive(candidate.get("origin_actor_id")) or subject
    if subject is None:
        return ERR_SUBJECT_REQUIRED
    if int(run.get("actor_id") or -1) != int(actor) \
            or int(run.get("subject_id") or -1) != int(subject):
        # 与"不存在"同构：不告诉调用方这个 run 属于谁。
        return ERR_RUN_NOT_FOUND

    status = str(run.get("status") or "")
    if status == "cancelled":
        return ERR_RUN_CANCELLED
    if status in _TERMINAL_REFUSED or status not in _WRITABLE_STATUSES:
        return ERR_RUN_NOT_ELIGIBLE

    if _explicit_conflict(candidate, run, subject, store, memory):
        return ERR_RUN_CONFLICT
    return ""


def _refuse(code: str, message: str, strict: bool, status_code: int) -> FeedbackResult:
    if strict:
        raise TaskFeedbackError(code, message, status_code=status_code)
    return FeedbackResult(refused=code, message=message)
