"""Internal endpoints for an owned personal weekly report run."""

from datetime import date
from functools import lru_cache
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from agent.team.personal_weekly import (
    PersonalWeeklyRuns, WeeklyPeriodError, WeeklyRunConflict, WeeklyRunNotFound,
)
from agent.team.workflow_run_store import RunStoreError, WorkflowRunStore
from config.settings import settings
from routers.personal_advice import _auth, _run_sync
from utils.response_utils import error_response, success_response

router = APIRouter(prefix="/api/v1/team/personal/weekly/runs")
logger = logging.getLogger(__name__)


class WeeklyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    timezone: str | None = Field(default=None, min_length=1, max_length=100)
    end_date: date | None = None


class WeeklyNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=500)
    conversation_id: str | None = Field(default=None, max_length=64)
    turn_seq: int | None = Field(default=None, ge=0)


@lru_cache(maxsize=1)
def get_weekly_runs() -> PersonalWeeklyRuns:
    return PersonalWeeklyRuns(WorkflowRunStore())


async def _execute(request, operation, **kwargs):
    assertion, denied = _auth(request)
    if denied is not None:
        return denied
    try:
        view = await _run_sync(operation, actor_id=assertion["actor_id"],
                               subject_id=assertion["subject_id"], **kwargs)
    except WeeklyPeriodError as exc:
        return error_response(str(exc), 400, "WEEKLY_PERIOD_INVALID")
    except WeeklyRunConflict as exc:
        return error_response(exc.message, exc.status_code, exc.code)
    except WeeklyRunNotFound as exc:
        return error_response(str(exc), 404, "RUN_NOT_FOUND")
    except RunStoreError as exc:
        logger.exception("保存周报任务失败")
        return error_response("任务持久化失败", 500, exc.code)
    except Exception:
        logger.exception("执行周报任务失败")
        return error_response("周报任务执行失败，可稍后恢复", 500, "WEEKLY_RUN_FAILED")
    return success_response(data=view)


@router.post("")
async def submit(request: Request, body: WeeklyRequest, service=Depends(get_weekly_runs)):
    return await _execute(request, service.submit,
                          timezone=body.timezone or settings.WEEKLY_REPORT_TIMEZONE,
                          end_date=body.end_date)


@router.get("/{run_id}")
async def read(request: Request, run_id: str, service=Depends(get_weekly_runs)):
    return await _execute(request, service.get, run_id=run_id)


@router.post("/{run_id}/recover")
async def recover(request: Request, run_id: str, service=Depends(get_weekly_runs)):
    return await _execute(request, service.recover, run_id=run_id)


@router.post("/{run_id}/notes")
async def add_note(request: Request, run_id: str, body: WeeklyNoteRequest,
                   service=Depends(get_weekly_runs)):
    """周报编辑后的明确陈述只落记忆候选（需用户在记忆抽屉再确认）。"""
    return await _execute(request, service.add_note, run_id=run_id,
                          text=body.text,
                          conversation_id=body.conversation_id or "",
                          turn_seq=body.turn_seq)
