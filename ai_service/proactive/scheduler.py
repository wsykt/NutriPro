"""周报进程内常驻调度（P10）。

背景：``weekly_dispatch.dispatch_due`` 原本只能靠外部 cron 打 HTTP 端点。
仓库内没有 cron/Compose/scheduler 配置，且该端点是"当前登录用户"语义，
服务侧无法自己枚举全部用户。这里补一个**进程内**调度器作为可选能力，
默认关闭（``WEEKLY_DISPATCH_SCHEDULE_ENABLED``），开启后：

* 每 ``WEEKLY_DISPATCH_INTERVAL_SECONDS`` 秒扫描一次到期订阅；
* 多实例安全：真正的互斥在 ``weekly_dispatch_job`` 的租约认领上，多个
  scheduler 同时跑也只有一个实例能拿到同一周的任务；
* 崩溃恢复：每轮先 ``reclaim_expired_leases``，把上一进程遗留的租约放回；
* 单个 tick 抛异常只记录日志，线程不退出（否则一次数据库抖动就永久停摆）。

注意：这是"尽力而为"的调度，不是分布式精确调度。开启前请确认部署只有
一个 ai_service 进程组（或接受多实例靠租约去重）。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from config.settings import Settings
from proactive import weekly_dispatch

logger = logging.getLogger(__name__)

_INTERVAL = max(5, int(getattr(Settings, "WEEKLY_DISPATCH_INTERVAL_SECONDS", 300)))


class WeeklyDispatchScheduler:
    """进程内调度线程：同一线程按开关分别跑周报与用户提醒。

    提醒复用本调度器的线程与间隔，不新建第二套调度器；周报/提醒各自
    受 ``WEEKLY_DISPATCH_SCHEDULE_ENABLED`` / ``REMINDER_SCHEDULE_ENABLED``
    控制，开启提醒不会顺带把周报也打开。
    """

    def __init__(
        self,
        store: Any,
        interval_seconds: Optional[float] = None,
        owner: Optional[str] = None,
        report_generator=None,
        authorizer=None,
        clock: Optional[Callable[[], datetime]] = None,
        reminder_dispatcher=None,
        weekly_enabled: bool = True,
    ):
        self.store = store
        # 默认仍是 ``WEEKLY_DISPATCH_INTERVAL_SECONDS``（秒）；允许注入更小的
        # 间隔与时钟，仅用于隔离验收把"一周"压缩到秒级，不影响默认行为。
        self.interval_seconds = max(
            0.05, float(_INTERVAL if interval_seconds is None else interval_seconds))
        self.owner = owner or weekly_dispatch.default_owner()
        self.clock = clock
        self.report_generator = report_generator
        self.authorizer = authorizer
        self.reminder_dispatcher = reminder_dispatcher
        self.weekly_enabled = bool(weekly_enabled)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.last_tick_at: Optional[str] = None
        self.last_tick_result: Optional[Dict[str, Any]] = None
        self.last_error: Optional[str] = None
        self.ticks = 0

    # ---- 生命周期 ----
    def start(self) -> bool:
        """幂等启动；已运行返回 False。"""
        if self._thread and self._thread.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="proactive-dispatch-scheduler", daemon=True)
        self._thread.start()
        logger.info("主动式调度器已启动 owner=%s interval=%ss weekly=%s reminders=%s",
                    self.owner, self.interval_seconds, self.weekly_enabled,
                    self.reminder_dispatcher is not None)
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        """幂等停止；未运行返回 False。"""
        if not self._thread:
            return False
        self._stop.set()
        self._thread.join(timeout=timeout)
        alive = self._thread.is_alive()
        if not alive:
            self._thread = None
        logger.info("周报调度器已停止 alive=%s", alive)
        return not alive

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            # 用 wait 而不是 sleep：停止时能立刻退出，不等满一个周期。
            self._stop.wait(self.interval_seconds)

    def _now(self) -> datetime:
        """当前调度时刻：注入了时钟就用注入的，否则系统 UTC 时间。"""
        if self.clock is not None:
            return self.clock()
        return datetime.now(timezone.utc)

    # ---- 单轮 ----
    def run_once(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """执行一轮扫描；异常只记录，不让线程退出。"""
        started = now or self._now()
        try:
            results = []
            if self.weekly_enabled:
                results = weekly_dispatch.dispatch_due(
                    self.store,
                    report_generator=self.report_generator,
                    authorizer=self.authorizer,
                    now=started,
                    owner=self.owner,
                )
            summary = _summarize(results)
            summary["weekly_enabled"] = self.weekly_enabled
            if self.reminder_dispatcher is not None:
                reminder_summary = self.reminder_dispatcher.run_once(now=started)
                summary["reminders"] = reminder_summary
                summary["total"] = (summary.get("total", 0)
                                    + len(reminder_summary.get("results") or []))
            else:
                summary["reminders"] = None
            summary["owner"] = self.owner
            summary["finished_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds")
            self.last_tick_at = summary["finished_at"]
            self.last_tick_result = summary
            self.last_error = None
            self.ticks += 1
            if summary["errors"]:
                logger.warning("周报调度完成但有失败: %s", summary)
            else:
                logger.info("周报调度完成: %s", summary)
            return summary
        except Exception as exc:  # noqa: BLE001 - 单轮失败不能拖垮常驻线程
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_tick_at = datetime.now(timezone.utc).isoformat(
                timespec="seconds")
            logger.exception("周报调度单轮失败: %s", exc)
            return {"error": self.last_error, "owner": self.owner}

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "running": self.running,
            "owner": self.owner,
            "interval_seconds": self.interval_seconds,
            "ticks": self.ticks,
            "last_tick_at": self.last_tick_at,
            "last_tick": self.last_tick_result,
            "last_error": self.last_error,
        }


def _summarize(results) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    errors = []
    for item in results or []:
        status = item.get("status") or "unknown"
        counts[status] = counts.get(status, 0) + 1
        if status in ("failed", "dead_letter", "denied"):
            errors.append({
                "user_id": item.get("user_id"),
                "iso_week": item.get("iso_week"),
                "status": status,
                "reason": item.get("reason"),
            })
    return {"total": len(results or []), "counts": counts, "errors": errors}


# 进程级单例（由 main.lifespan 管理），避免重复启动多个线程。
_scheduler: Optional[WeeklyDispatchScheduler] = None


def get_scheduler() -> Optional[WeeklyDispatchScheduler]:
    return _scheduler


def start_default_scheduler(store: Any) -> Optional[WeeklyDispatchScheduler]:
    """按配置启动默认调度器；两个开关都关闭时返回 None。"""
    global _scheduler
    weekly_on = bool(getattr(Settings, "WEEKLY_DISPATCH_SCHEDULE_ENABLED", False))
    reminder_on = bool(getattr(Settings, "REMINDER_SCHEDULE_ENABLED", False))
    if not weekly_on and not reminder_on:
        return None
    if _scheduler and _scheduler.running:
        return _scheduler
    reminder_dispatcher = None
    if reminder_on:
        from proactive.reminders import ReminderDispatcher
        reminder_dispatcher = ReminderDispatcher(store)
    _scheduler = WeeklyDispatchScheduler(
        store,
        weekly_enabled=weekly_on,
        reminder_dispatcher=reminder_dispatcher,
    )
    _scheduler.start()
    return _scheduler


def stop_default_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.stop()
        _scheduler = None
