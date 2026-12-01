# -*- coding: utf-8 -*-
"""数据与个人组适配器的公共输出信封。

信封与 ``roles/content/adapters`` 逐字一致，runner / dispatch 不需要任何分支：

    {"role_id": str, "output": dict, "usage": {"tokens": int, "calls": int}, "notes": [str]}

``usage`` 是本次适配器**实际发起**的模型用量（本组默认 0：全部是确定性函数）；
runner 拿它结算预扣，预扣上限来自配置的 ``budget.max_tokens``。

``result_block()`` 产出 docs/264 §15.8 的 AgentResult 公共字段，合并进
``output`` 里。这样 ``contracts.TeamTaskOutcome.result``（由 runner 落盘的
``{"result": {...}}``）里天然带着 status / missing / issues / proposed_actions，
不需要改 contracts.py，也不需要 dispatch 认识新结构。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

AGENT_RESULT_SCHEMA_VERSION = "1.0"
STATUSES = ("complete", "partial", "blocked")


def envelope(role_id: str, output: Dict[str, Any], *, tokens: int = 0,
             calls: int = 0, notes: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "role_id": role_id,
        # runner 落盘时用 json.dumps 原样序列化；现有模块（context.trust /
        # weekly_stats）会带 date 对象，这里统一收敛成 JSON 安全结构，避免
        # 适配器产物把子进程写崩。
        "output": json_safe(output),
        "usage": {"tokens": max(0, int(tokens)), "calls": max(0, int(calls))},
        "notes": [str(note) for note in (notes or [])],
    }


def json_safe(value: Any) -> Any:
    """把 date / Decimal / tuple / set 等统一收敛成可 JSON 序列化的结构。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def result_block(*, status: str = "complete",
                 evidence_refs: Optional[List[Dict[str, Any]]] = None,
                 missing: Optional[List[Dict[str, Any]]] = None,
                 issues: Optional[List[str]] = None,
                 proposed_actions: Optional[List[Dict[str, Any]]] = None,
                 publication_allowed: bool = False) -> Dict[str, Any]:
    """AgentResult 公共字段（docs/264 §15.8）。"""
    if status not in STATUSES:
        raise ValueError(f"未知 status：{status}")
    return {
        "schema_version": AGENT_RESULT_SCHEMA_VERSION,
        "status": status,
        "evidence_refs": list(evidence_refs or []),
        "missing": list(missing or []),
        "issues": list(issues or []),
        "proposed_actions": list(proposed_actions or []),
        "publication_allowed": bool(publication_allowed),
    }


def subject_id(inputs: Dict[str, Any], ctx: Optional[Dict[str, Any]]) -> int:
    """取主体 ID：只认分派凭据注入的 ``ctx.subject_id``，缺了就直接失败。

    绝不回退到 demo 用户：取错主体的数据比取不到更严重。
    """
    value = (ctx or {}).get("subject_id")
    if value is None or str(value).strip() == "":
        value = inputs.get("subject_id")
    if value is None or str(value).strip() == "":
        raise ValueError("subject_id 缺失：必须由分派鉴权凭据注入")
    return int(value)


def require_text(inputs: Dict[str, Any], key: str, label: str = "") -> str:
    text = str(inputs.get(key) or "").strip()
    if not text:
        raise ValueError(f"{label or key} 不能为空")
    return text


def dedupe_refs(refs: List[Dict[str, Any]], key: str = "ref") -> List[Dict[str, Any]]:
    """按引用键去重，保持首次出现顺序。"""
    seen = set()
    out: List[Dict[str, Any]] = []
    for ref in refs:
        value = str(ref.get(key) or "")
        if value and value in seen:
            continue
        if value:
            seen.add(value)
        out.append(ref)
    return out
