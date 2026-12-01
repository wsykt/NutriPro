# -*- coding: utf-8 -*-
"""步骤真实上下文：只读、确定性投影。

边界
----
1. **只读**：本模块只读 run/step 快照、证据包文件与预算账本，不派发、不写库。
2. **确定性**：同一份持久化状态投影出同一结果（``projected_at`` 是唯一的读取时字段）。
3. **不补齐**：字段缺失就返回 ``null`` 并给出 ``missing`` 条目；
   拿不到用量时 ``usage.status = "unavailable"``，不填 0 冒充实测。
4. **不展示推理**：只投影"输入了什么、证据是什么版本、缺什么、用了多少"，
   不含模型思维链、系统提示词、内部路径与原始健康档案正文。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from agent.team.workflow_run_store import loads

SCHEMA = "team_step_context_v1"

_MAX_EVIDENCE_ITEMS = 30
_MAX_MISSING = 20
_MAX_REFS = 20

# 证据条目里允许外露的字段；其余（原始记录正文、内部路径）一律不投影。
_EVIDENCE_ITEM_FIELDS = (
    "evidence_id", "ref_id", "kind", "source", "version", "locator",
    "record_digest", "citation_slot",
)


def _ledger_path() -> Optional[Path]:
    """与派发侧同一口径解析账本路径；只用于读取，不存在就不打开。"""

    try:
        from config.settings import settings
    except Exception:  # noqa: BLE001
        return None
    data_dir = Path(getattr(settings, "DATA_DIR", "./data") or "./data")
    if not data_dir.is_absolute():
        data_dir = (Path(__file__).resolve().parents[2] / data_dir).resolve()
    return data_dir / "team_budget.db"


def _as_list(value: Any) -> List[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _as_dict(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def latest_step_row(records: Sequence[Mapping[str, Any]],
                    step_id: str) -> Optional[Mapping[str, Any]]:
    """同一步骤取最新 revision；同 revision 取最后写入的一行。"""

    picked: Optional[Mapping[str, Any]] = None
    for row in records or []:
        if str(row.get("step_id") or "") != step_id:
            continue
        if picked is None or int(row.get("revision") or 0) >= int(picked.get("revision") or 0):
            picked = row
    return picked


def _pack_items(pack_ref: Mapping[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """按 pack_id 读取已落盘的证据包清单；读不到返回 ``None``（不伪造条目）。"""

    raw_path = pack_ref.get("pack_path")
    pack_id = _text(pack_ref.get("pack_id"))
    if not raw_path or not pack_id:
        return None
    try:
        path = Path(str(raw_path))
        # 只接受 <pack_root>/<pack_id>/pack.json，避免把任意路径当数据源。
        if path.name != "pack.json" or path.parent.name != pack_id:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = payload.get("items")
    if not isinstance(items, list):
        return None
    projected: List[Dict[str, Any]] = []
    for item in items[:_MAX_EVIDENCE_ITEMS]:
        if not isinstance(item, Mapping):
            continue
        entry = {key: item.get(key) for key in _EVIDENCE_ITEM_FIELDS}
        if any(value is not None for value in entry.values()):
            projected.append(entry)
    return projected


def _missing_entries(*, output: Mapping[str, Any], inputs: Mapping[str, Any],
                     blockers: Sequence[Any], error_code: Optional[str],
                     error_message: Optional[str]) -> List[Dict[str, Any]]:
    """把阻断、研究缺口、被排除来源收敛成可解释的缺失项。"""

    entries: List[Dict[str, Any]] = []

    def add(code: Optional[str], message: Optional[str], stage: Optional[str],
            detail: Any = None) -> None:
        if not code and not message:
            return
        item = {
            "code": code or "UNSPECIFIED",
            "message": message or code,
            "stage": stage,
        }
        if detail is not None:
            item["detail"] = detail
        if item not in entries:
            entries.append(item)

    for blocker in blockers:
        if isinstance(blocker, Mapping):
            # 阻断自带的定位信息（section / severity / paragraph_id 等）
            # 原样保留，页面才能说明"缺在哪、为什么缺"。
            extra = {key: value for key, value in blocker.items()
                     if key not in ("code", "message", "summary", "stage",
                                    "detail")}
            add(_text(blocker.get("code")), _text(blocker.get("message")
                                                or blocker.get("summary")),
                _text(blocker.get("stage")) or "verification",
                blocker.get("detail") if blocker.get("detail") is not None
                else (extra or None))
        elif blocker:
            add("BLOCKER", str(blocker), "verification")
    if error_code:
        add(error_code, error_message or error_code, None)

    research = _as_dict(inputs.get("research"))
    gaps = _as_list(output.get("gaps")) or _as_list(research.get("gaps")) \
        or _as_list(output.get("evidence_gaps"))
    for gap in gaps:
        if isinstance(gap, Mapping):
            add(_text(gap.get("code")) or _text(gap.get("kind")),
                _text(gap.get("message")) or _text(gap.get("reason")) or _text(gap.get("kind")),
                "research", gap.get("ref") or gap.get("ref_id"))

    excluded = _as_list(output.get("excluded_sources")) or \
        _as_list(research.get("excluded_sources"))
    for item in excluded:
        if isinstance(item, Mapping):
            add("EXCLUDED_SOURCE",
                _text(item.get("reason")) or _text(item.get("source")) or "来源被排除",
                "research", item.get("source") or item.get("ref_id"))
        elif item:
            add("EXCLUDED_SOURCE", str(item), "research")

    return entries[:_MAX_MISSING]


def _evidence_block(*, step_id: str, output: Mapping[str, Any],
                    inputs: Mapping[str, Any],
                    plan_refs: Sequence[str],
                    visible_refs: Optional[Iterable[str]]) -> Dict[str, Any]:
    pack_ref = _as_dict(output.get("evidence_pack_ref")) \
        or _as_dict(inputs.get("evidence_pack_ref"))
    research = _as_dict(inputs.get("research"))
    expected = _text(inputs.get("expected_evidence_version")) \
        or _text(research.get("evidence_version"))
    actual = _text(output.get("evidence_version"))

    counts = _as_dict(output.get("counts")) or _as_dict(research.get("counts")) \
        or _as_dict(output.get("evidence_counts")) or {}
    slots = _as_list(output.get("citation_slots"))

    revoked: List[str] = []
    if visible_refs is not None:
        visible = {str(ref) for ref in visible_refs}
        revoked = [str(ref) for ref in plan_refs if str(ref) not in visible]

    items = _pack_items(pack_ref) if pack_ref else None
    if pack_ref:
        source = "pack_file" if items is not None else "step_output"
    else:
        source = "none"

    return {
        "schema": _text(pack_ref.get("schema")),
        "pack_id": _text(pack_ref.get("pack_id")),
        "evidence_version": _text(pack_ref.get("evidence_version")) or actual,
        "chart_digest": _text(pack_ref.get("chart_digest")),
        "status": _text(pack_ref.get("status")),
        "expected_version": expected,
        # 版本对照：研究声明的版本与写入/核查记录的版本不一致时置 True。
        "version_mismatch": bool(expected and actual and expected != actual),
        "counts": counts,
        "citation_slots": [
            {"n": slot.get("n"), "kind": slot.get("kind"), "ref_id": slot.get("ref_id")}
            for slot in slots[:_MAX_REFS] if isinstance(slot, Mapping)
        ],
        "items": items,
        "items_available": items is not None,
        "plan_refs": [str(ref) for ref in plan_refs[:_MAX_REFS]],
        "revoked_refs": revoked,
        # None 表示服务端当前无法解析可见集：此时不能断言"已撤回"。
        "visibility": "resolved" if visible_refs is not None else "unavailable",
        "source": source,
        "step_id": step_id,
    }


def _dependency_block(records: Sequence[Mapping[str, Any]],
                      step_id: str) -> List[Dict[str, Any]]:
    """依赖产物摘要：只取前序步骤已落库的状态与产出摘要。"""

    order = ("research", "writing", "verification")
    if step_id not in order:
        return []
    deps: List[Dict[str, Any]] = []
    for sid in order[:order.index(step_id)]:
        row = latest_step_row(records, sid)
        if row is None:
            deps.append({"step_id": sid, "status": "missing", "state": None,
                         "revision": None, "task_id": None, "summary": None})
            continue
        output = _as_dict(loads(row.get("output_json")))
        summary: Dict[str, Any] = {}
        if sid == "research":
            summary = {
                "evidence_version": output.get("evidence_version"),
                "counts": output.get("counts"),
                "gaps": len(_as_list(output.get("gaps"))),
            }
        elif sid == "writing":
            summary = {
                "article_chars": len(str(output.get("article") or "")),
                "evidence_version": output.get("evidence_version"),
                "evidence_status": output.get("evidence_status"),
            }
        deps.append({
            "step_id": sid,
            "status": row.get("status"),
            "state": row.get("state"),
            "revision": row.get("revision"),
            "task_id": row.get("task_id"),
            "summary": {k: v for k, v in summary.items() if v is not None},
        })
    return deps


def build_step_context(*, run: Mapping[str, Any],
                       records: Sequence[Mapping[str, Any]],
                       step_id: str,
                       visible_refs: Optional[Iterable[str]] = None,
                       usage: Optional[Mapping[str, Any]] = None,
                       projected_at: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """投影单个步骤的真实上下文；步骤不存在返回 ``None``（由入口层统一成 404）。"""

    row = latest_step_row(records, step_id)
    if row is None:
        return None

    payload = _as_dict(loads(row.get("payload_json")))
    declared = _as_dict(_as_list(payload.get("steps"))[0] if _as_list(payload.get("steps"))
                        else {})
    inputs = _as_dict(declared.get("inputs"))
    output = _as_dict(loads(row.get("output_json")))
    blockers = _as_list(loads(row.get("blockers_json")))
    plan = _as_dict(loads(run.get("plan_json")))
    plan_refs = [str(ref) for ref in _as_list(plan.get("evidence_refs"))]
    snapshot = _as_dict(loads(run.get("budget_snapshot_json")))
    role_id = _text(declared.get("role_id")) or _text(payload.get("role_id")) \
        or _text(row.get("role_id")) or step_id
    role_limits = _as_dict(_as_dict(snapshot.get("roles")).get(str(role_id)))

    error_code = _text(row.get("error_code"))
    usage_block = dict(usage) if usage else {
        "status": "unavailable",
        "reason": "服务端未返回该步骤用量",
    }
    run_subject = run.get("subject_id")
    if run_subject is None:
        access = "unknown"
    elif str(run.get("actor_id")) == str(run_subject):
        access = "owner"
    else:
        access = "granted"

    return {
        "schema": SCHEMA,
        "run_id": run.get("run_id"),
        "workflow_id": run.get("workflow_id"),
        "step_id": step_id,
        "role_id": role_id,
        "revision": row.get("revision"),
        "revision_count": run.get("revision_count"),
        "status": row.get("status"),
        "state": row.get("state"),
        "error_code": error_code,
        "input": {
            # 输入快照 hash：与服务端派发时用的 payload_fingerprint 同一口径。
            "fingerprint": _text(row.get("payload_fingerprint")),
            "goal": {
                "topic": _text(inputs.get("topic")),
                "group": _text(inputs.get("group")),
                "persona": _text(inputs.get("persona")),
            },
            "subject": {
                "subject_id": run.get("subject_id"),
                "profile_version": _text(run.get("profile_version")),
                "access": access,
            },
            "versions": {
                "workflow_version": _text(run.get("workflow_version")),
                "profile_version": _text(run.get("profile_version")),
                "rule_version": _text(run.get("rule_version")),
                "plan_digest": _text(run.get("plan_digest")),
            },
        },
        "evidence": _evidence_block(step_id=step_id, output=output, inputs=inputs,
                                    plan_refs=plan_refs, visible_refs=visible_refs),
        "missing": _missing_entries(output=output, inputs=inputs, blockers=blockers,
                                    error_code=error_code,
                                    error_message=_text(row.get("error_message"))),
        "dependencies": _dependency_block(records, step_id),
        "budget": {
            "limits": {
                "max_tokens": role_limits.get("max_tokens"),
                "max_calls": role_limits.get("max_calls"),
            },
            "declared_step_tokens": declared.get("tokens"),
            "chain": _as_dict(snapshot.get("effective")),
            "usage": usage_block,
        },
        "projected_at": projected_at,
    }


def ledger_usage(task_id: Optional[str]) -> Dict[str, Any]:
    """按 task_id 读预算账本用量；账本不可用时明确标注 unknown。"""

    if not task_id:
        return {"status": "unavailable", "reason": "该步骤没有 task_id，无法关联账本"}
    db_path = _ledger_path()
    if db_path is None or not db_path.exists():
        return {"status": "unavailable", "reason": "预算账本不存在，无法给出用量"}
    try:
        from agent.team.budget_ledger import TaskBudgetLedger

        ledger = TaskBudgetLedger(db_path=str(db_path))
        snapshot = ledger.snapshot(str(task_id))
    except Exception:  # noqa: BLE001 - 账本缺失/读失败都不影响上下文读取
        return {"status": "unavailable", "reason": "预算账本不可读"}

    calls = int(snapshot.get("calls") or 0)
    tokens = snapshot.get("used_tokens")
    unknown_cost = bool(snapshot.get("unknown_cost"))
    if calls == 0 and not tokens:
        status = "unavailable"
        tokens = None
    elif unknown_cost:
        status = "partial"
    else:
        status = "known"
    # 账本没有出站记录时，0 只是"没有测量值"，不能当成实测 token/费用回给页面。
    cost_cents = snapshot.get("used_cents") if status != "unavailable" else None
    return {
        "status": status,
        "task_id": task_id,
        "tokens": tokens,
        "calls": calls,
        "step_tokens": snapshot.get("step_tokens"),
        "steps": snapshot.get("steps"),
        "cost_cents": cost_cents,
        "cost_known": cost_cents is not None,
        "unknown_cost": unknown_cost,
        "overrun_calls": snapshot.get("overrun_calls"),
        "reason": None if status != "unavailable" else "账本中该任务没有出站记录",
    }
