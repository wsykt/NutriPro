"""Read-only personal weekly report with resumable source snapshots."""

from datetime import date, timedelta
from hashlib import sha256
import json
import threading
from uuid import uuid4

from agent.weekly_report import WeeklyReportSummaryAgent
from agent.weekly_stats import WINDOW_DAYS, build_weekly_stats, fetch_weekly_source
from agent.team.workflow_run_store import RunStoreError, WorkflowRunStore, loads
from proactive.weekly_dispatch import TimezoneUnavailable, local_now

WORKFLOW_ID = "personal_weekly_report"
SOURCE_STEPS = ("diet_recent", "exercise_recent", "body_trend")

# 同一 run 的推进串行化：并发重复提交时只有一个请求真正取数/生成摘要，
# 其余请求等待后直接读回已完成结果。
_RUN_LOCKS = {}
_RUN_LOCKS_GUARD = threading.Lock()


def _run_lock(run_id):
    with _RUN_LOCKS_GUARD:
        return _RUN_LOCKS.setdefault(run_id, threading.Lock())



class WeeklyPeriodError(ValueError):
    pass


class WeeklyRunNotFound(LookupError):
    pass


class WeeklyRunConflict(RuntimeError):
    """周报任务状态不允许该操作（已取消/未完成/已过期）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class PersonalWeeklyRuns:
    def __init__(self, store: WorkflowRunStore, gateway=None):
        self.store = store
        # 代管场景的关系复查网关；None 时由 task_feedback 按生产配置解析。
        self.gateway = gateway

    def submit(self, actor_id: int, subject_id: int, timezone: str, end_date: date | None):
        try:
            today = local_now(timezone).date()
        except TimezoneUnavailable as exc:
            raise WeeklyPeriodError("请输入有效的 IANA 时区") from exc
        end_date = end_date or today - timedelta(days=today.weekday() + 1)
        if end_date >= today or end_date.toordinal() < WINDOW_DAYS:
            raise WeeklyPeriodError("统计截止日必须是过去的日期，并能覆盖完整七天")
        period = {
            "since": (end_date - timedelta(days=WINDOW_DAYS - 1)).isoformat(),
            "until": end_date.isoformat(), "window_days": WINDOW_DAYS, "timezone": timezone,
        }
        plan = json.dumps({"period": period}, sort_keys=True, ensure_ascii=False)
        digest = sha256(plan.encode("utf-8")).hexdigest()
        token = f"{WORKFLOW_ID}:{subject_id}:{digest}"
        run = self.store.find_by_token(actor_id, token)
        if run is None:
            run_id = uuid4().hex
            try:
                self.store.create({
                    "run_id": run_id, "workflow_id": WORKFLOW_ID, "entry": "user",
                    "actor_id": actor_id, "subject_id": subject_id, "stage": "fetch_sources",
                    "plan_json": plan, "plan_digest": digest, "client_token": token,
                })
            except RunStoreError:
                run = self.store.find_by_token(actor_id, token)
                if run is None:
                    raise
            else:
                run = self._owned(run_id, actor_id, subject_id)
        self._check_owner(run, actor_id, subject_id)
        return self._advance(run)

    def get(self, run_id: str, actor_id: int, subject_id: int):
        return self._view(self._owned(run_id, actor_id, subject_id))

    def recover(self, run_id: str, actor_id: int, subject_id: int):
        return self._advance(self._owned(run_id, actor_id, subject_id))

    def add_note(self, run_id: str, actor_id: int, subject_id: int, text: str,
                 conversation_id: str = "", turn_seq=None):
        """周报编辑后的明确陈述 → 记忆候选（不写记忆事实）。

        只允许对已成功/部分完成的 run 补充说明；已取消、失败或已被更新的
        周报任务取代（迟到）时拒绝，避免旧任务继续产生候选。
        """
        run = self._owned(run_id, actor_id, subject_id)
        if run.get("status") == "cancelled":
            raise WeeklyRunConflict("RUN_CANCELLED", "任务已取消，不能再补充说明")
        if run.get("status") not in ("succeeded", "partial"):
            raise WeeklyRunConflict("RUN_NOT_READY",
                                    "周报尚未完成，暂不能补充说明")

        from memory.task_feedback import (
            SOURCE_WEEKLY_EDIT, TaskFeedbackError, offer_task_candidates,
        )
        try:
            feedback = offer_task_candidates(
                actor_id=actor_id, subject_id=subject_id, run_id=run_id,
                text=text, source=SOURCE_WEEKLY_EDIT,
                conversation_id=conversation_id, turn_seq=turn_seq,
                store=self.store, gateway=self.gateway, strict=True)
        except TaskFeedbackError as exc:
            raise WeeklyRunConflict(exc.code, exc.message,
                                    status_code=exc.status_code) from exc
        return {
            "run_id": run_id,
            "workflow_id": WORKFLOW_ID,
            "memory_candidates": feedback.as_dict(),
        }

    def _owned(self, run_id, actor_id, subject_id):
        run = self.store.get(run_id)
        self._check_owner(run, actor_id, subject_id)
        return run

    @staticmethod
    def _check_owner(run, actor_id, subject_id):
        if (run is None or run["workflow_id"] != WORKFLOW_ID
                or run["actor_id"] != actor_id or run["subject_id"] != subject_id):
            raise WeeklyRunNotFound("周报任务不存在")

    def _advance(self, run):
        run_id = run["run_id"]
        with _run_lock(run_id):
            current = self.store.get(run_id) or run
            if current["status"] == "succeeded":
                return self._view(current)
            return self._advance_locked(current)

    def _advance_locked(self, run):
        run_id = run["run_id"]
        period = loads(run["plan_json"])["period"]

        def read_source(tools, name, user_id, days, end_date):
            existing = self.store.get_step(run_id, 0, name)
            if existing and existing["artifact_valid"]:
                return loads(existing["output_json"]), None
            data, error = fetch_weekly_source(tools, name, user_id, days, end_date)
            if name == "diet_recent" and not error and not isinstance(data.get("meals"), list):
                error = "invalid_response"
            error_code = "window_mismatch" if error == "window_mismatch" else "fetch_failed"
            self.store.upsert_step(
                run_id, 0, name, preserve_valid=True, status="failed" if error else "succeeded",
                error_code=error_code if error else None, artifact_valid=not error,
                output_json=None if error else data,
            )
            saved = self.store.get_step(run_id, 0, name)
            if saved["artifact_valid"]:
                return loads(saved["output_json"]), None
            return None, saved["error_code"]

        stats = build_weekly_stats(
            run["subject_id"], end_date=date.fromisoformat(period["until"]),
            timezone=period["timezone"], source_reader=read_source,
        )
        if any(source["status"] != "ok" for source in stats["sources"]):
            return self._view(self.store.get(run_id))

        self.store.upsert_step(run_id, 0, "verify_period", preserve_valid=True,
                               status="succeeded", artifact_valid=True, output_json=period)
        summary = self.store.get_step(run_id, 0, "summarize")
        if not summary:
            result = {"report": WeeklyReportSummaryAgent.summarize_facts(stats),
                      "coverage": stats["week_coverage"], "data_quality": stats["data_quality"]}
            self.store.upsert_step(run_id, 0, "summarize", preserve_valid=True,
                                   status="succeeded", artifact_valid=True, output_json=result)
            summary = self.store.get_step(run_id, 0, "summarize")
        result = loads(summary["output_json"])
        self.store.finish(run_id, status="succeeded", display_state="succeeded", result=result)
        return self._view(self.store.get(run_id))

    def _view(self, run):
        rows = {step["step_id"]: step for step in self.store.steps(run["run_id"])}
        status = run["status"]
        if status != "succeeded" and any(row["status"] == "failed" for row in rows.values()):
            status = "needs_retry"
        return {"run_id": run["run_id"], "workflow_id": WORKFLOW_ID, "status": status,
                "period": loads(run["plan_json"])["period"],
                "steps": [{"step_id": key, "status": rows.get(key, {}).get("status", "pending"),
                           "error_code": rows.get(key, {}).get("error_code")}
                          for key in (*SOURCE_STEPS, "verify_period", "summarize")],
                "result": loads(run["result_json"])}
