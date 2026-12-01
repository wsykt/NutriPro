# -*- coding: utf-8 -*-
"""周报周期验收的隔离服务进程（只挂真实 proactive 路由）。

它不是生产入口，而是"隔离端口 + 隔离库 + 真调度线程"的验收壳：

* 复用真实 ``routers/proactive.py``（HTTP 契约不变）；
* 复用真实 ``WeeklyDispatchScheduler`` / ``dispatch_due`` / ``ProactiveStore``；
* 生成器与通道替换为替身（``stub_runtime``），不调模型、不发外部消息；
* ``ACCEPTANCE_SCHEDULER_MODE``：
    - ``production``：走 ``start_default_scheduler``（验证生产开关与装配）；
    - ``fast``：直接构造调度器并注入文件时钟，把一周压缩到秒级；
    - ``off``：不启动任何调度线程（验证默认关闭）。

每个 tick 的结果追加到 ``WEEKLY_EVENTS_FILE``，验收编排据此逐检查点断言。
"""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

_AI_SERVICE = Path(__file__).resolve().parents[2]
if str(_AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(_AI_SERVICE))

from fastapi import FastAPI  # noqa: E402

from proactive import weekly_dispatch  # noqa: E402
from proactive.engine import proactive_engine  # noqa: E402
from proactive.scheduler import (  # noqa: E402
    WeeklyDispatchScheduler,
    start_default_scheduler,
    stop_default_scheduler,
)
from routers import proactive as proactive_router  # noqa: E402
from stub_runtime import (  # noqa: E402
    append_jsonl,
    read_events,
    register_stub_channel,
    stub_generator,
)

EVENTS_FILE = Path(os.getenv("WEEKLY_EVENTS_FILE", "./test_results/_stub/events.jsonl"))
CLOCK_FILE = Path(os.getenv("WEEKLY_SIM_CLOCK_FILE", "./test_results/_stub/clock.txt"))

register_stub_channel()
weekly_dispatch._default_report_generator = stub_generator

_original_dispatch = weekly_dispatch.dispatch_due


def _tapped_dispatch(*args, **kwargs):
    results = _original_dispatch(*args, **kwargs)
    now = kwargs.get("now")
    append_jsonl(EVENTS_FILE, {
        "pid": os.getpid(),
        "now": now.isoformat() if isinstance(now, datetime) else None,
        "results": results,
    })
    return results


weekly_dispatch.dispatch_due = _tapped_dispatch


class FileClock:
    """从文件读取"业务当前时刻"，由验收编排推进。"""

    def __call__(self) -> datetime:
        try:
            text = CLOCK_FILE.read_text(encoding="utf-8").strip()
            if text:
                return datetime.fromisoformat(text)
        except (OSError, ValueError):
            pass
        return datetime.now(timezone.utc)


_scheduler = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler
    mode = os.getenv("ACCEPTANCE_SCHEDULER_MODE", "off").strip().lower()
    if mode == "production":
        _scheduler = start_default_scheduler(proactive_engine.store)
    elif mode == "fast":
        _scheduler = WeeklyDispatchScheduler(
            proactive_engine.store,
            interval_seconds=float(os.getenv("ACCEPTANCE_TICK_SECONDS", "0.1")),
            owner=os.getenv("ACCEPTANCE_OWNER", "acceptance-fast"),
            clock=FileClock(),
        )
        _scheduler.start()
        # 让真实的状态端点也能看到这个调度器（仅验收进程内）。
        import proactive.scheduler as scheduler_module

        scheduler_module._scheduler = _scheduler
    else:
        # off：仍然走生产启动入口，验证开关关闭时它确实返回 None。
        _scheduler = start_default_scheduler(proactive_engine.store)
    yield
    if _scheduler is not None:
        _scheduler.stop()
    stop_default_scheduler()


app = FastAPI(title="Weekly Cycle Acceptance", lifespan=lifespan)
app.include_router(proactive_router.router)


@app.get("/acceptance/health")
async def acceptance_health():
    mode = os.getenv("ACCEPTANCE_SCHEDULER_MODE", "off").strip().lower()
    payload = {
        "pid": os.getpid(),
        "mode": mode,
        "scheduler": _scheduler.status() if _scheduler else None,
        "clock_file": str(CLOCK_FILE),
        "events_file": str(EVENTS_FILE),
    }
    if CLOCK_FILE.exists():
        payload["clock"] = CLOCK_FILE.read_text(encoding="utf-8").strip()
    return payload


@app.get("/acceptance/events")
async def acceptance_events():
    return {"events": read_events(EVENTS_FILE)}


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port,
                log_level="warning", access_log=False)
