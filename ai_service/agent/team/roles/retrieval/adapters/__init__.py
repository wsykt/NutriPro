# -*- coding: utf-8 -*-
"""适配器公共件：统一信封 + 证据卡字段搬运。

信封结构必须与 ``tasks/team_runner.py`` 消费的形状一致：
``{"role_id": str, "output": dict, "usage": {"tokens": int, "calls": int}, "notes": [str]}``。

``usage`` 是本次适配器**实际发起**的模型用量。本组三个适配器都不发起模型调用
（检索、策略、评测全部是确定性模块），所以 ``tokens`` 恒为 0；预扣上限仍由
配置里的 ``budget.max_tokens`` 决定，runner 按此 reserve、再按实际值 settle。

关于 ``evidence_card``：字段名对齐 docs/264 §16.8「每张证据卡至少含……」。
这里只做**字段搬运**，不判断真伪、不重排、不合并：
- 缺失的定位/版本/来源如实写进 ``unverified``（不猜页码，不补定位）；
- ``cannot_conclude`` 直接由来源分级政策算出的 ``allowed_usages`` 反推，
  不是模型生成的结论。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

MAX_EXCERPT_CHARS = 2000

# 政策用途 → 该用途被禁止时"不能推出什么"的固定表述。
_USAGE_BLOCK_NOTES = (
    ("public_citation", "不能作为对外独立来源引用"),
    ("numeric_basis", "不能作为数值计算依据"),
    ("individual_advice", "不能直接作为个体化建议依据"),
)


def envelope(role_id: str, output: Dict[str, Any], *, tokens: int = 0,
             calls: int = 0, notes: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "role_id": role_id,
        "output": output,
        "usage": {"tokens": max(0, int(tokens)), "calls": max(0, int(calls))},
        "notes": list(notes or []),
    }


def require_text(inputs: Dict[str, Any], key: str) -> str:
    value = str((inputs or {}).get(key) or "").strip()
    if not value:
        raise ValueError(f"缺少必填输入：{key}")
    return value


def as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def locator_of(meta: Dict[str, Any]) -> str:
    """把元数据里的定位字段拼成可审计字符串；一个都没有就返回空串。

    只读已存在的字段，不由本模块推算页码或偏移（docs/265 I04：跨库无事务，
    定位只能来自抽取阶段）。
    """
    for key in ("locator", "page_locator", "section_locator"):
        text = str(meta.get(key) or "").strip()
        if text:
            return text
    parts: List[str] = []
    for key in ("source_file", "page", "page_no", "section", "chunk_index"):
        value = meta.get(key)
        if value not in (None, ""):
            parts.append(f"{key}={value}")
    return "；".join(parts)


def evidence_card(hit: Dict[str, Any], *, index: int, usage: str) -> Dict[str, Any]:
    """把一条检索命中搬成证据卡（字段搬运 + 政策解析，不做事实判断）。"""
    from services.knowledge_policy import resolve_record

    meta = dict(hit.get("metadata") or {})
    collection = str(hit.get("_collection") or meta.get("collection") or "")
    record_id = str(
        hit.get("id") or meta.get("_document_id") or meta.get("document_id")
        or meta.get("id") or "")
    decision = resolve_record(meta, collection=collection, record_id=record_id)

    text = str(hit.get("content") or hit.get("document") or "")
    truncated = len(text) > MAX_EXCERPT_CHARS
    source_ref = str(meta.get("source") or meta.get("source_url") or "").strip()
    locator = locator_of(meta)
    version = str(
        meta.get("version") or meta.get("ingest_time") or meta.get("fetched_at") or "").strip()

    unverified: List[str] = []
    if not source_ref:
        unverified.append("source_ref_missing")
    if not locator:
        unverified.append("locator_missing")
    if not version:
        unverified.append("version_missing")
    verification_status = str(meta.get("verification_status") or "").strip()
    if verification_status and verification_status != "verified":
        unverified.append(f"verification_status={verification_status}")

    allowed = list(decision.get("allowed_usages") or [])
    cannot_conclude = [
        note for blocked_usage, note in _USAGE_BLOCK_NOTES if blocked_usage not in allowed
    ]

    score = hit.get("similarity")
    if not isinstance(score, (int, float)):
        score = hit.get("score")

    return {
        "card_id": f"{collection}:{record_id}" if collection else record_id,
        "record_id": record_id,
        "collection": collection,
        "rank": index,
        "source_ref": source_ref,
        "locator": locator,
        "version": version,
        "excerpt": text[:MAX_EXCERPT_CHARS],
        "excerpt_truncated": truncated,
        "supports": _as_list(meta.get("claims") or meta.get("claim")),
        "applies_to": str(meta.get("target_crowd") or ""),
        "cannot_conclude": cannot_conclude,
        "unverified": unverified,
        "tier": decision.get("tier"),
        "approved_usages": allowed,
        "policy_rule": decision.get("rule"),
        "policy_reason": decision.get("reason"),
        "usage_checked": usage,
        "retrieval_score": score,
    }


def card_gaps(cards: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把证据卡里未核到的字段单列成缺口清单，交给人工/核查角色。"""
    gaps: List[Dict[str, Any]] = []
    for card in cards:
        for item in card.get("unverified") or []:
            gaps.append({"kind": item, "ref": card.get("card_id")})
    return gaps


def merge_gate_reports(*reports: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """合并"路由层门禁"与"适配器层门禁"的报告。

    为什么需要合并：``KnowledgeRouter.parallel_retrieve`` 在出口已经用同一套
    ``filter_hits`` 过滤过一次，被拦的条目记在 ``diagnostics['router_governance']``；
    适配器再过滤一次时输入已经干净，拿不到被拦条目。不合并就会把"被策略拦掉
    多少条"报成 0，审计上等于隐瞒。
    """
    merged: Dict[str, Any] = {"usage": "", "input": 0, "kept": 0, "dropped": 0,
                              "by_reason": {}, "by_tier": {}, "dropped_items": []}
    seen: set = set()
    for report in reports:
        if not report:
            continue
        merged["usage"] = merged["usage"] or report.get("usage") or ""
        merged["input"] = max(merged["input"], int(report.get("input") or 0))
        merged["kept"] += int(report.get("kept") or 0)
        merged["dropped"] += int(report.get("dropped") or 0)
        for bucket in ("by_reason", "by_tier"):
            for key, value in (report.get(bucket) or {}).items():
                merged[bucket][key] = merged[bucket].get(key, 0) + int(value or 0)
        for item in report.get("dropped_items") or []:
            key = (item.get("collection"), item.get("document_id"), item.get("reason"))
            if key in seen:
                continue
            seen.add(key)
            merged["dropped_items"].append(item)
    return merged


def dropped_sources(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把策略拦截报告里的条目转成 ``excluded_sources``（只搬运原因）。"""
    return [
        {
            "id": item.get("document_id"),
            "collection": item.get("collection"),
            "reason": item.get("reason"),
            "tier": item.get("tier"),
            "usage": item.get("usage"),
        }
        for item in (report or {}).get("dropped_items") or []
    ]


def _as_list(value: Any) -> List[str]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item)]
    return [str(value)]
