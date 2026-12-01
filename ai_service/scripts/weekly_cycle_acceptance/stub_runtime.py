# -*- coding: utf-8 -*-
"""周报周期验收用的替身运行时（仅验收进程使用，不改生产默认行为）。

三件事：
1. 替身"生成器"：不调模型、不访问 Java，返回确定性报告；按用户配置模拟
   连续失败（用于退避 / 死信）。
2. 替身"通道"：默认注册到 ``push``（生产里 push 未接通），把每次尝试写进
   JSONL，支持失败前 N 次、人为延时、开始/已接受标记（供杀进程用例）以及
   "在交接点退订"。
3. 小工具：JSONL 追加、标记文件、按用户计数的尝试次数。

所有状态都落在 ``WEEKLY_STUB_STATE_DIR``，跨进程可见。
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def state_dir() -> Path:
    path = Path(_env("WEEKLY_STUB_STATE_DIR", "./test_results/_stub"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def config() -> Dict[str, Any]:
    """读取替身配置；文件可能被验收编排进程随时重写。"""
    raw = _env("WEEKLY_STUB_CONFIG")
    if not raw:
        return {}
    try:
        return json.loads(Path(raw).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _user_cfg(section: str, user_id: Any) -> Dict[str, Any]:
    return ((config().get(section) or {}).get(str(user_id)) or {})


def append_jsonl(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, default=str)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def mark(name: str) -> Path:
    path = state_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    return path


def count_lines(path: Path) -> int:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def attempts_path(kind: str, user_id: Any) -> Path:
    return state_dir() / f"{kind}-{user_id}.jsonl"


def attempts_count(kind: str, user_id: Any) -> int:
    return count_lines(attempts_path(kind, user_id))


# ----------------------------------------------------------------------
# 替身生成器
# ----------------------------------------------------------------------
_GEN_LOCK = threading.Lock()


def stub_generator(subscription: Dict[str, Any], iso_week: str) -> Dict[str, Any]:
    """确定性周报；按配置模拟失败 / 慢生成 / 生成期间退订。"""
    uid = subscription.get("user_id")
    cfg = _user_cfg("generator", uid)
    with _GEN_LOCK:
        append_jsonl(attempts_path("generator", uid), {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "pid": os.getpid(),
            "iso_week": iso_week,
        })
        attempt = attempts_count("generator", uid)

    if cfg.get("marker"):
        mark(str(cfg["marker"]))
    if cfg.get("sleep_seconds"):
        time.sleep(float(cfg["sleep_seconds"]))
    if cfg.get("cancel_at_generation"):
        from proactive.store import ProactiveStore

        ProactiveStore().set_weekly_subscription_status(uid, "cancelled")

    fail_first = int(cfg.get("fail_first", 0) or 0)
    if cfg.get("fail_always") or attempt <= fail_first:
        raise RuntimeError(f"stub generator failure #{attempt}")

    return {
        "summary": f"[STUB] user={uid} week={iso_week}",
        "scope": "full_window",
        "data_quality": "complete",
        "health_score": None,
        "stub": True,
    }


# ----------------------------------------------------------------------
# 替身通道
# ----------------------------------------------------------------------
def make_stub_sender():
    def _send(user_id: Any, report: Dict[str, Any]) -> Dict[str, Any]:
        cfg = _user_cfg("channel", user_id)
        with _GEN_LOCK:
            append_jsonl(attempts_path("channel", user_id), {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "pid": os.getpid(),
                "summary": (report or {}).get("summary"),
            })
            attempt = attempts_count("channel", user_id)

        if cfg.get("started_marker"):
            mark(str(cfg["started_marker"]))
        if cfg.get("cancel_at_handover"):
            from proactive.store import ProactiveStore

            ProactiveStore().set_weekly_subscription_status(user_id, "cancelled")
        if cfg.get("delay_before_accept"):
            time.sleep(float(cfg["delay_before_accept"]))
        if cfg.get("accepted_marker"):
            mark(str(cfg["accepted_marker"]))
        if cfg.get("delay_after_accept"):
            time.sleep(float(cfg["delay_after_accept"]))

        if cfg.get("fail_always") or attempt <= int(cfg.get("fail_first", 0) or 0):
            raise ConnectionError(f"stub channel transient failure #{attempt}")
        if cfg.get("reject"):
            raise ValueError("stub channel rejected")
        return {"status": "delivered", "retryable": False, "reason": "stub_delivered"}

    return _send


def register_stub_channel() -> str:
    """把替身通道登记到一个与生产通道不重名的验收通道，返回通道名。"""
    from proactive import channels

    channel = _env("WEEKLY_STUB_CHANNEL", "acceptance_stub") or "acceptance_stub"
    sender = make_stub_sender()
    if channel not in channels.CHANNEL_LABELS:
        channels.CHANNEL_LABELS[channel] = "验收替身（不对外）"
    channels.register_adapter(channel, sender)
    return channel


def read_events(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out
