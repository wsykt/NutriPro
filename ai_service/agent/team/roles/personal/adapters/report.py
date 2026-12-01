# -*- coding: utf-8 -*-
"""周报事实适配器（report）。

复用落点（全部真实存在，本文件不含任何统计或免责声明逻辑）：
- ``agent.weekly_stats.build_weekly_stats``              纯统计事实块（不调模型）
- ``agent.weekly_report.WeeklyReportSummaryAgent.generate`` 周报正文（可能调模型）
- ``agent.data_tools.user_profile``                       人群信息

模型开关默认关闭（``allow_model=false``）：
``WeeklyReportSummaryAgent.generate`` 在覆盖完整时会走共享 LLM 路由，而该路由
目前**不携带任务上下文**（docs/265 M08），token 用量无法计入本次任务的账本，
硬记 0 会漏记、记预算上限会虚增。因此默认只产出确定性事实与覆盖边界，正文
交回既有周报链路；显式 ``allow_model=true`` 时才调用，并在输出里标注
``model_usage.unattributed=true``，不把 0 当成"没花钱"。

本适配器不写库、不写记忆。

长期记忆边界（本批）：只把**已确认**的长期目标与禁忌（限条数）作为提示词的
单独一节交给正文生成；统计事实块 ``weekly_stats`` 完全不受记忆影响，覆盖规则
（未记录日不是 0、coverage<1 不得判断达标）优先级高于记忆。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, result_block, subject_id,
)

ROLE_ID = "report"
WEEKLY_SOURCE_KEYS = {"diet_recent": "diet", "exercise_recent": "exercise", "body_trend": "body"}

# 只取这两类已确认记忆：长期目标与禁忌。偏好/习惯不进周报，避免提示词膨胀。
MEMORY_KINDS = ("constraint", "goal")
DEFAULT_MEMORY_LIMIT = 5
MAX_MEMORY_LIMIT = 10


def _memory_summary(uid: int, limit: int) -> Dict[str, Any]:
    """长期目标与禁忌摘要（只读、只取已确认、限条数）。

    读不到就如实标注 ``read_ok=false`` 并返回空列表，不阻断周报统计；
    记忆是个性化增益，不是周报数据源。
    """
    summary: Dict[str, Any] = {
        "confirmed_only": True,
        "kinds": list(MEMORY_KINDS),
        "limit": int(limit),
        "read_ok": False,
        "items": [],
        "count": 0,
        "error": "",
    }
    try:
        from memory import store as _store

        rows: List[Dict[str, Any]] = []
        for kind in MEMORY_KINDS:
            rows.extend(_store.memory_store.list(
                uid, kind=kind, status="active", limit=limit, strict=True,
                confirmation=_store.CONFIRM_CONFIRMED))
        # 安全相关先行：禁忌排在目标前；同类型按时间倒序（list 已保证）。
        rows.sort(key=lambda row: (0 if row.get("kind") == "constraint" else 1))
        items = [
            {"id": row.get("id"), "kind": row.get("kind"),
             "content": row.get("content")}
            for row in rows[:limit]
        ]
        summary.update(read_ok=True, items=items, count=len(items))
    except Exception as exc:  # noqa: BLE001 - 读不到记忆不能拖垮统计
        summary["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return summary


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from agent.data_tools import user_profile
    from agent.weekly_report import WeeklyReportSummaryAgent
    from agent.weekly_stats import build_weekly_stats

    uid = subject_id(inputs, ctx)
    days = max(1, min(int(inputs.get("days") or 7), 31))
    allow_model = bool(inputs.get("allow_model", False))
    memory_limit = max(1, min(int(inputs.get("memory_limit") or DEFAULT_MEMORY_LIMIT),
                              MAX_MEMORY_LIMIT))

    stats = build_weekly_stats(uid, days=days)
    profile = user_profile(uid) or {}
    memory_summary = _memory_summary(uid, memory_limit)
    # build_weekly_stats 的覆盖块键名是 week_coverage（含 statement 与 nutrients）
    coverage = stats.get("week_coverage") or stats.get("coverage") or {}
    data_quality = str(stats.get("data_quality") or "unknown")

    report: Dict[str, Any] | None = None
    usage = {"tokens": 0, "calls": 0, "unattributed": False}
    notes: List[str] = ["report 默认只产出确定性事实（allow_model=false）"]

    if allow_model:
        report = WeeklyReportSummaryAgent.generate(profile, stats,
                                                   memory_summary=memory_summary)
        usage = {"tokens": 0, "calls": 1, "unattributed": True}
        notes.append("已调用周报模型；token 用量无法归到本任务（共享路由不带任务上下文）")
    if memory_summary["items"]:
        notes.append("并入长期目标与禁忌摘要 "
                     f"{memory_summary['count']} 条（仅已确认记忆，上限 {memory_limit} 条）")
    elif not memory_summary["read_ok"]:
        notes.append("已确认记忆读取失败：周报不使用任何记忆推断")

    missing = [
        {"kind": "weekly_source", "key": WEEKLY_SOURCE_KEYS[source["name"]], "reason": "fetch_failed"}
        for source in stats["sources"]
        if source["status"] == "error" and source["name"] in WEEKLY_SOURCE_KEYS
    ]
    if not coverage:
        missing.append({"kind": "coverage", "key": "window",
                        "reason": "coverage_unavailable"})

    status = "complete" if not missing and data_quality in ("complete", "partial") else "partial"
    output = {
        **result_block(
            status=status,
            missing=missing,
            issues=[] if coverage else ["覆盖范围未知：不得输出整周结论"],
            publication_allowed=False,
        ),
        "weekly_stats": stats,
        "coverage": coverage,
        "data_quality": data_quality,
        "memory_summary": memory_summary,
        "report": report,
        "narrative_skipped": report is None,
        "model_usage": usage,
        "calculation": stats.get("calculation"),
        "used_purpose": str(inputs.get("usage") or "user_self_review"),
    }
    return envelope(ROLE_ID, output, tokens=usage["tokens"],
                    calls=usage["calls"], notes=notes)
