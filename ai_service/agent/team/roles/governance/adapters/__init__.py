# -*- coding: utf-8 -*-
"""治理与运维组适配器的公共输出信封。

runner 只认这个结构，并且额外携带 docs/264 §8 的结果字段：

``{"role_id", "output", "usage": {"tokens", "calls"}, "notes", "result": {...}}``

``result`` 字段与 ``contracts.py`` 的任务结果口径对齐（status / artifact_refs /
evidence_refs / coverage / issues / proposed_actions / publication_allowed）。

硬约束：``publication_allowed`` 在本组**永远为 False**。发布是人工动作，
Agent 只能给出"是否已具备人工动作条件"的证据，不能替人放行。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

RESULT_SCHEMA = "agent-result/1"
AI_SERVICE_ROOT = Path(__file__).resolve().parents[5]


def path_of(ctx: Optional[Dict[str, Any]], name: str,
            default: Optional[str] = None) -> Optional[str]:
    """从 runner 注入的 ``ctx["paths"]`` 取真实路径，其次取平铺键。"""
    paths = (ctx or {}).get("paths") or {}
    value = paths.get(name)
    if value in (None, ""):
        value = (ctx or {}).get(name)
    if value in (None, ""):
        return default
    return str(value)


def data_dir_of(ctx: Optional[Dict[str, Any]] = None) -> Path:
    """数据目录：优先 runner 注入，其次 settings.DATA_DIR（补成绝对路径）。"""
    injected = path_of(ctx, "data_dir")
    if injected:
        return Path(injected)
    from config.settings import settings
    raw = Path(getattr(settings, "DATA_DIR", "./data"))
    return raw if raw.is_absolute() else (AI_SERVICE_ROOT / raw).resolve()


def envelope(role_id: str, output: Dict[str, Any], *, tokens: int = 0,
             calls: int = 0, notes: Optional[List[str]] = None,
             status: str = "complete", evidence_refs: Optional[List[str]] = None,
             missing: Optional[List[str]] = None,
             issues: Optional[List[str]] = None,
             proposed_actions: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    missing_list = [str(item) for item in (missing or [])]
    return {
        "role_id": role_id,
        "output": output,
        "usage": {"tokens": max(0, int(tokens)), "calls": max(0, int(calls))},
        "notes": list(notes or []),
        "result": {
            "schema": RESULT_SCHEMA,
            "role_id": role_id,
            "status": status,
            "artifact_refs": [],
            "evidence_refs": [str(item) for item in (evidence_refs or [])],
            "coverage": {
                "complete": status == "complete",
                "missing": missing_list,
            },
            "issues": [str(item) for item in (issues or [])],
            "proposed_actions": list(proposed_actions or []),
            "publication_allowed": False,
        },
    }


def blocked(role_id: str, output: Dict[str, Any], *, missing: List[str],
            notes: Optional[List[str]] = None,
            evidence_refs: Optional[List[str]] = None,
            issues: Optional[List[str]] = None) -> Dict[str, Any]:
    """输入不足或前置条件无法核实：如实返回 blocked，不猜、不补默认值。"""
    return envelope(
        role_id, output, status="blocked", missing=missing, notes=notes,
        evidence_refs=evidence_refs, issues=issues,
    )
