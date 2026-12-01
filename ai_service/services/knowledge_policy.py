"""知识来源分级与用途授权。

分级落在两处数据上：

1. ``config/knowledge_source_policy.json``：分级标准、用途映射、按来源/路径匹配的规则；
2. 每条知识解析后的 ``source_tier`` / ``allowed_usages``（由
   ``scripts/classify_knowledge_sources.py`` 生成逐条清单，检索时实时重算）。

检索时按用途过滤，未分级来源默认 fail-closed：只能内部参考，不能进入对外引用链路。
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = ROOT / "config" / "knowledge_source_policy.json"

TIERS = (
    "A_official",
    "B_peer_reviewed",
    "C_secondary",
    "D_internal",
    "U_unclassified",
)
USAGES = (
    "public_citation",
    "assist_explanation",
    "numeric_basis",
    "individual_advice",
    "internal_reference",
    "template",
)
DEFAULT_TIER = "U_unclassified"

# 等级强弱：数字越小越权威。用于阻止记录元数据自我升权。
_TIER_RANK = {tier: index for index, tier in enumerate(TIERS)}

# 允许进入对外链路的记录状态。空状态视为历史记录（没有状态机字段）。
_PUBLIC_STATUSES = {"approved", "promoted", "active", "published", "official"}

# ``review_status`` 是片段/记录级审核状态（见 ``knowledge/schema-v2.json``）。
# 只有明确的 approved 才算通过；其余显式值一律按未批准处理。
_REVIEW_APPROVED = {"approved"}
# 明确未通过/未完成审核的值：不能被另一个字段的 approved 或缺字段放行。
_REVIEW_BLOCKING = {
    "pending",
    "pending_review",
    "pending_repair",
    "pending_scope",
    "draft",
    "draft_candidate",
    "rejected",
    "retired",
    "retracted",
    "withdrawn",
    "revoked",
    "has_failures",
    "not_reviewed_at_source_level",
}
# 未识别的 review_status 只允许内部参考，不能进入对外用途。
_INTERNAL_ONLY_USAGE = "internal_reference"

# ``review_status`` 缺失（历史记录）时按用途区分处理（D-026，2026-11-15）：
# - ``public_citation``：等同 ``pending_review``，拒绝对外引用，理由可审计；
# - ``assist_explanation``：维持放行，但在命中上标记 ``review_state_absent``；
# - 其他用途：保持原有分级政策，不因本条改动而收紧或放宽。
_ABSENT_PUBLIC_CITATION_REASON = "review_status_absent_treated_as_pending"

# ``verification_status=unverifiable`` 表示原始出处未核到，不是普通备注。
# 一旦标了这个值，对外引用、数值依据、个体化建议一律 fail-closed，
# 即使来源等级是 A_official 也不例外；只有改为 verified 才恢复。
_UNVERIFIED_VALUES = {"unverifiable", "unverified", "not_verified", "待核原件"}
_UNVERIFIED_BLOCKED_USAGES = ("public_citation", "numeric_basis", "individual_advice")

# ``public_citation_eligible`` 名字即承诺：该字段是明确的对外引用开关，
# 与 ``verification_status=unverifiable`` 同层 fail-closed。只要值为 false
# （或不是明确 true），``public_citation`` 一律拒绝，即便来源等级是 A。
_PUBLIC_CITATION_FIELD = "public_citation_eligible"
_TRUE_VALUES = {"true", "1", "yes", "y", "on", "是", "可", "允许"}
_FALSE_VALUES = {"false", "0", "no", "n", "off", "否", "不可", "禁止"}

# 这些字段只用于审计/展示，**不参与任何用途判定**。
# 配置里的 ``audit_only_fields`` 与测试会共同守住这一点。
_AUDIT_ONLY_FIELDS = (
    "approval_state",
    "usage_review",
    "verified_source_tier",
    "is_official_guide",
)

# 结构化来源层级：字符串 ``source`` 只用于展示，不再驱动等级。
# 记录声明只能下调等级，不能自我升权（与 source_tier 同一规则）。
_DEFAULT_PROVENANCE_TIERS: Dict[str, str] = {
    "official_primary": "A_official",
    "peer_reviewed": "B_peer_reviewed",
    "secondary_transcription": "C_secondary",
    "internal_draft": "D_internal",
    "unknown": "U_unclassified",
}

# 能**声明**来源性质（而不仅是定位方式）的字段。任一字段出现即不再算“未声明”；
# 多个字段同时声明时取权威最弱的一个（就低不就高）。
_PROVENANCE_DECLARING_FIELDS = (
    "provenance_type",
    "source_provenance",
    "source_tier",
    "knowledge_tier",
    "locator_document_tier",
)

# 定位方式里只有这两个同时是对来源性质的声明；``pdf_page``/``bibliographic_pmid``
# 只说明“怎么定位”，不说明“来源是哪一档”，不能拿来推导等级。
_LOCATOR_KIND_TIERS: Dict[str, str] = {
    "secondary_transcription": "C_secondary",
    "generated_template": "D_internal",
}

# 来源声明缺失/无法识别时按 D-026 的思路按用途区分：
# 对外引用、数值依据、个体化建议 fail-closed；辅助解释/内部参考放行但打标。
_PROVENANCE_BLOCKED_USAGES = ("public_citation", "numeric_basis", "individual_advice")
_PROVENANCE_ABSENT_REASON = "provenance_type_absent"
_PROVENANCE_UNRECOGNIZED_REASON = "provenance_type_unrecognized"


def policy_path() -> Path:
    return Path(os.getenv("KNOWLEDGE_SOURCE_POLICY_PATH", str(DEFAULT_POLICY_PATH)))


@lru_cache(maxsize=8)
def _load_policy_cached(path_str: str, mtime_ns: int, size: int) -> Dict[str, Any]:
    with open(path_str, "r", encoding="utf-8") as f:
        return json.load(f)


def load_policy(path: Optional[str | Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else policy_path()
    st = p.stat()
    return _load_policy_cached(str(p.resolve()), st.st_mtime_ns, st.st_size)


def clear_cache() -> None:
    _load_policy_cached.cache_clear()


def _split_source(source: Any) -> List[str]:
    text = str(source or "").strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[;；]", text) if part.strip()]


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value]
    return [str(value)]


def _normalize_tier(value: Any) -> str:
    text = str(value or "").strip()
    if text in TIERS:
        return text
    # 容忍外部只写 A/B/C/D 或中文等级
    mapping = {
        "A": "A_official",
        "B": "B_peer_reviewed",
        "C": "C_secondary",
        "D": "D_internal",
        "U": "U_unclassified",
        "官方": "A_official",
        "同行评议": "B_peer_reviewed",
        "二手": "C_secondary",
        "内部": "D_internal",
        "未分级": "U_unclassified",
    }
    return mapping.get(text.upper(), mapping.get(text, DEFAULT_TIER))


def _normalize_state(value: Any) -> str:
    """状态字段规范化：忽略大小写，空格/连字符统一成下划线。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip().lower()
    return re.sub(r"[\s\-]+", "_", text).strip("_")


def _review_state_name(value: str) -> str:
    if value in ("retracted", "withdrawn", "revoked"):
        return "retracted"
    if value in ("rejected", "has_failures"):
        return "rejected"
    if value == "retired":
        return "retired"
    if value in _REVIEW_BLOCKING:
        return "pending"
    return "unknown"


def resolve_review_state(metadata: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """统一解析 ``status``（生命周期）与 ``review_status``（审核状态）。

    两个字段语义不同，不能用模糊优先级互相覆盖：

    - 显式待审/拒绝/退休/撤回：任何用途都拦截（``block_all_usages``）；
    - 未识别的 ``review_status``：只允许 ``internal_reference``，
      对外用途 fail-closed（``block_public_usages``）；
    - 两个字段都缺：按历史记录兼容，保持既有分级政策；
    - 冲突（一个字段 approved、另一个字段明确未通过）：按未通过处理并标记。

    返回值保留原始值，供审计与报告使用。
    """
    meta: Mapping[str, Any] = metadata or {}
    raw_status = meta.get("status")
    raw_review = meta.get("review_status")
    status = _normalize_state(raw_status)
    review = _normalize_state(raw_review)

    state: Dict[str, Any] = {
        "status": status,
        "review_status": review,
        "raw_status": raw_status,
        "raw_review_status": raw_review,
        "state": "absent",
        "reason": "no_state_fields",
        "block_all_usages": False,
        "block_public_usages": False,
        "conflict": False,
    }

    status_blocked = bool(status) and status not in _PUBLIC_STATUSES
    review_blocked = bool(review) and review in _REVIEW_BLOCKING
    review_unknown = (
        bool(review) and review not in _REVIEW_APPROVED and not review_blocked
    )

    if status_blocked:
        state.update(
            state=_review_state_name(status),
            reason="status_not_public",
            block_all_usages=True,
            conflict=review in _REVIEW_APPROVED,
        )
        return state
    if review_blocked:
        state.update(
            state=_review_state_name(review),
            reason=(
                "review_status_conflict"
                if status in _PUBLIC_STATUSES
                else "review_status_not_public"
            ),
            block_all_usages=True,
            conflict=status in _PUBLIC_STATUSES,
        )
        return state
    if review_unknown:
        state.update(
            state="unknown",
            reason="review_status_unknown",
            block_public_usages=True,
        )
        return state
    if review in _REVIEW_APPROVED:
        state.update(
            state="approved",
            reason=(
                "review_and_lifecycle_approved"
                if status in _PUBLIC_STATUSES
                else "review_status_approved"
            ),
        )
        return state
    if status in _PUBLIC_STATUSES:
        state.update(state="lifecycle_public", reason="lifecycle_status_public")
        return state
    return state


def _usages_for_tier(tier: str, policy: Mapping[str, Any]) -> List[str]:
    result = []
    for usage, spec in (policy.get("usages") or {}).items():
        if tier in set(_as_list(spec.get("allowed_tiers"))):
            result.append(usage)
    return result


def _capped_usages(
    explicit_usages: Any, tier: str, policy: Mapping[str, Any]
) -> List[str]:
    """记录元数据只能收窄用途，不能超出该等级政策允许的范围。"""
    tier_usages = _usages_for_tier(tier, policy)
    if explicit_usages is None:
        return tier_usages
    allowed = set(tier_usages)
    return [str(usage) for usage in _as_list(explicit_usages) if str(usage) in allowed]


def _metadata_equals(meta: Mapping[str, Any], expected: Any) -> bool:
    if not isinstance(expected, Mapping):
        return False
    for key, value in expected.items():
        if str(meta.get(key, "")) != str(value):
            return False
    return True


def _match_rule(
    when: Mapping[str, Any],
    meta: Mapping[str, Any],
    collection: str,
    record_id: str,
) -> bool:
    if not when:
        return True

    if "collection" in when:
        allowed = set(_as_list(when["collection"]))
        if collection not in allowed and str(meta.get("collection", "")) not in allowed:
            return False

    if "collections" in when:
        allowed = set(_as_list(when["collections"]))
        if collection not in allowed:
            return False

    if "path_prefix" in when:
        path = str(meta.get("path") or meta.get("source_path") or "")
        prefixes = _as_list(when["path_prefix"])
        if not any(path.startswith(prefix) for prefix in prefixes):
            return False

    source = str(meta.get("source") or "")
    if "source_contains" in when:
        tokens = _as_list(when["source_contains"])
        if not any(token in source for token in tokens):
            return False

    if "source_contains_all" in when:
        tokens = _as_list(when["source_contains_all"])
        if not all(token in source for token in tokens):
            return False

    if "source_exact" in when:
        values = set(_as_list(when["source_exact"]))
        if source not in values:
            return False

    if "source_regex" in when:
        try:
            if not re.search(str(when["source_regex"]), source):
                return False
        except re.error:
            return False

    if "source_channel_contains" in when:
        channel = str(meta.get("source_channel") or "")
        if not any(token in channel for token in _as_list(when["source_channel_contains"])):
            return False

    if "template_type" in when:
        if str(meta.get("template_type") or "") not in set(_as_list(when["template_type"])):
            return False

    if "kind" in when:
        if str(meta.get("kind") or "") not in set(_as_list(when["kind"])):
            return False

    if "record_id_prefix" in when:
        prefixes = _as_list(when["record_id_prefix"])
        if not any(record_id.startswith(prefix) for prefix in prefixes):
            return False

    if "metadata_equals" in when and not _metadata_equals(meta, when["metadata_equals"]):
        return False

    if "metadata_in" in when:
        if not isinstance(when["metadata_in"], Mapping):
            return False
        for key, values in when["metadata_in"].items():
            actual = str(meta.get(key) or "").strip().lower()
            allowed = {str(v).strip().lower() for v in _as_list(values)}
            if actual not in allowed:
                return False

    if "source_present" in when:
        present = bool(str(source).strip())
        if present is not bool(when["source_present"]):
            return False

    if "metadata_present" in when:
        if not any(
            str(meta.get(key) or "").strip() for key in _as_list(when["metadata_present"])
        ):
            return False

    return True


def _record_override(
    policy: Mapping[str, Any],
    collection: str,
    record_id: str,
    meta: Mapping[str, Any],
) -> Optional[Dict[str, Any]]:
    for item in policy.get("record_overrides") or []:
        if not isinstance(item, Mapping):
            continue
        if item.get("collection") and collection != str(item["collection"]):
            continue
        if item.get("document_id") and record_id != str(item["document_id"]):
            continue
        if item.get("source") and str(meta.get("source") or "") != str(item["source"]):
            continue
        return dict(item)
    return None


def _apply_verification_gate(
    decision: Dict[str, Any], meta: Mapping[str, Any]
) -> Dict[str, Any]:
    """未核原件的记录不得进入对外/数值/个体化用途。

    这是策略层门禁，不依赖 ``review_status``；即使来源等级是 A，
    只要 ``verification_status=unverifiable`` 就拒绝上述三类用途。
    """
    status = _normalize_state(meta.get("verification_status"))
    decision["verification_status"] = status or None
    if status not in _UNVERIFIED_VALUES:
        return decision

    blocked = [u for u in decision["allowed_usages"] if u in _UNVERIFIED_BLOCKED_USAGES]
    if not blocked:
        return decision

    decision["allowed_usages"] = [
        u for u in decision["allowed_usages"] if u not in _UNVERIFIED_BLOCKED_USAGES
    ]
    decision["rule"] = f"{decision['rule']}+unverifiable_gate"
    decision["reason"] = (
        "verification_status=unverifiable：对外引用、数值依据、个体化建议一律拒绝"
        f"（待核原件）；原判定：{decision['reason']}"
    )
    decision["basis"] = "fail_closed_unverified"
    decision["blocked_usages"] = blocked
    return decision


def _public_citation_flag(meta: Mapping[str, Any]) -> Tuple[Optional[bool], str]:
    """解析 ``public_citation_eligible``。

    缺字段返回 ``(None, "absent")``，保持历史记录兼容；
    明确 true 返回 ``(True, "true")``；false 或无法识别的值一律返回
    ``(False, ...)``，即 fail-closed。
    """
    if _PUBLIC_CITATION_FIELD not in meta:
        return None, "absent"
    raw = meta.get(_PUBLIC_CITATION_FIELD)
    if isinstance(raw, bool):
        return raw, "true" if raw else "false"
    text = _normalize_state(raw)
    if text in _TRUE_VALUES:
        return True, "true"
    if text in _FALSE_VALUES:
        return False, "false"
    return False, f"unrecognized:{text or 'empty'}"


def _apply_public_citation_gate(
    decision: Dict[str, Any], meta: Mapping[str, Any]
) -> Dict[str, Any]:
    """``public_citation_eligible`` 为 false 时拒绝对外引用。

    与 ``verification_status=unverifiable`` 同层：只删除 ``public_citation``，
    不会反向放行任何已被其他门禁拒绝的用途。
    """
    flag, state = _public_citation_flag(meta)
    decision["public_citation_eligible"] = flag
    if flag is not False:
        return decision
    if "public_citation" not in decision["allowed_usages"]:
        return decision

    decision["allowed_usages"] = [
        u for u in decision["allowed_usages"] if u != "public_citation"
    ]
    decision["rule"] = f"{decision['rule']}+public_citation_ineligible"
    label = "false" if state == "false" else state
    decision["reason"] = (
        f"public_citation_eligible={label}：该条明确不可对外引用；"
        f"原判定：{decision['reason']}"
    )
    decision["basis"] = "fail_closed_public_citation_ineligible"
    blocked = list(decision.get("blocked_usages") or [])
    if "public_citation" not in blocked:
        blocked.append("public_citation")
    decision["blocked_usages"] = blocked
    return decision


def _apply_usage_gates(
    decision: Dict[str, Any], meta: Mapping[str, Any],
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """所有用途门禁的唯一入口，避免某条返回路径漏接。"""
    decision = _apply_verification_gate(decision, meta)
    decision = _apply_public_citation_gate(decision, meta)
    return _apply_provenance_gate(decision, meta, policy or {})


_TIER_ALIASES: Dict[str, str] = {
    "A": "A_official",
    "B": "B_peer_reviewed",
    "C": "C_secondary",
    "D": "D_internal",
    "U": "U_unclassified",
}


def _strict_tier(value: Any) -> Optional[str]:
    """只接受可识别的等级写法；无法识别的值返回 ``None``（不落成 U）。

    与 ``_normalize_tier`` 的区别：后者把未知值收敛为 U，适合展示；
    这里需要区分“写错了”与“写了 U”，因为两者的打标/理由不同。
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text in TIERS:
        return text
    return _TIER_ALIASES.get(text.upper())


def resolve_provenance_state(
    metadata: Optional[Mapping[str, Any]],
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """解析记录的来源性质声明，并区分声明/推断/缺失/无法识别。

    - ``declared``：``provenance_type``/``source_provenance``/``source_tier``/
      ``knowledge_tier`` 中有可识别值；
    - ``inferred``：只从定位字段（``locator_document_tier``、
      ``locator_kind=secondary_transcription``、``transcribed_primary``）推出；
    - ``absent``：没有任何来源性质字段；
    - ``unrecognized``：有来源性质字段，但值无法识别。

    多个字段同时声明时取权威最弱的一个（就低不就高）：一个字段说 C、
    另一个字段暗示 A 时，最终按 C 处理，因为“这是二手转述”是直接声明，
    而“标题像官方指南”只是间接指纹；宁可少放行，不可把转述当原件。
    """
    meta: Mapping[str, Any] = metadata or {}
    if policy is None:
        try:
            policy = load_policy()
        except Exception:
            policy = {}
    table = policy.get("provenance_tiers")
    if not isinstance(table, Mapping):
        table = _DEFAULT_PROVENANCE_TIERS

    declarations: List[Tuple[str, str]] = []
    declaring_fields_present: List[str] = []

    for field in ("provenance_type", "source_provenance"):
        raw = meta.get(field)
        if str(raw or "").strip():
            declaring_fields_present.append(field)
            tier = table.get(_normalize_state(raw))
            if tier:
                declarations.append((field, _normalize_tier(tier)))

    for field in ("source_tier", "knowledge_tier", "locator_document_tier"):
        raw = meta.get(field)
        if str(raw or "").strip():
            declaring_fields_present.append(field)
            tier = _strict_tier(raw)
            if tier:
                declarations.append((field, tier))

    locator_kind = _normalize_state(meta.get("locator_kind"))
    if locator_kind in _LOCATOR_KIND_TIERS:
        declarations.append(("locator_kind", _LOCATOR_KIND_TIERS[locator_kind]))

    if str(meta.get("transcribed_primary") or "").strip():
        declarations.append(("transcribed_primary", "C_secondary"))

    strong_fields = {"provenance_type", "source_provenance", "source_tier", "knowledge_tier"}
    if declarations:
        weakest = max(declarations, key=lambda item: _TIER_RANK.get(item[1], 99))[1]
        state = "declared" if any(field in strong_fields for field, _ in declarations) else "inferred"
    elif declaring_fields_present:
        weakest = None
        state = "unrecognized"
    else:
        weakest = None
        state = "absent"

    return {
        "state": state,
        "tier": weakest,
        "sources": [field for field, _ in declarations],
        "declaring_fields_present": declaring_fields_present,
    }


def _apply_provenance_gate(
    decision: Dict[str, Any],
    meta: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> Dict[str, Any]:
    """来源声明缺失/无法识别时，对外用途 fail-closed，其余用途打标放行。

    等级仍保留规则判定结果（便于审计“它看起来像什么”），但该等级不再
    自动授予对外用途：``public_citation``/``numeric_basis``/``individual_advice``
    一律拒绝，``assist_explanation``/``internal_reference`` 保留。
    """
    prov = resolve_provenance_state(meta, policy)
    decision["provenance_state"] = prov["state"]
    decision["provenance_tier"] = prov["tier"]
    decision["provenance_sources"] = prov["sources"]
    decision.setdefault("reason_codes", [])

    if prov["state"] in ("declared", "inferred"):
        return decision

    blocked = [u for u in decision["allowed_usages"] if u in _PROVENANCE_BLOCKED_USAGES]
    if not blocked:
        return decision

    code = (
        _PROVENANCE_ABSENT_REASON
        if prov["state"] == "absent"
        else _PROVENANCE_UNRECOGNIZED_REASON
    )
    decision["allowed_usages"] = [
        u for u in decision["allowed_usages"] if u not in _PROVENANCE_BLOCKED_USAGES
    ]
    decision["rule"] = f"{decision['rule']}+{code}_fail_closed"
    decision["reason"] = (
        f"{code}：来源性质未声明或无法识别，对外引用/数值依据/个体化建议按"
        f"未分级处理；原判定：{decision['reason']}"
    )
    decision["basis"] = f"fail_closed_{code}"
    if code not in decision["reason_codes"]:
        decision["reason_codes"].append(code)
    existing = list(decision.get("blocked_usages") or [])
    decision["blocked_usages"] = existing + [u for u in blocked if u not in existing]
    return decision


def resolve_record(
    metadata: Optional[Mapping[str, Any]],
    *,
    collection: str = "",
    record_id: str = "",
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """把一条知识解析成 ``{tier, allowed_usages, rule, reason, basis}``。

    顺序：受控 ``record_overrides``（人工审核台账）> 规则匹配 > 记录元数据下调 > default_tier。

    安全边界：
    - 记录自带的 ``source_tier`` 只能把等级**下调**，不能自我升权；
    - 记录自带的 ``allowed_usages`` 会与政策用途取交集，不能超出该等级范围；
    - 政策文件不可用时 fail-closed 到未分级，只允许内部参考。
    """
    meta: Mapping[str, Any] = metadata or {}
    collection = collection or str(meta.get("_collection") or meta.get("collection") or "")
    record_id = record_id or str(
        meta.get("_document_id") or meta.get("document_id") or meta.get("id") or ""
    )

    try:
        resolved_policy = policy if policy is not None else load_policy()
    except Exception as exc:  # 政策文件损坏/缺失时不能放行对外使用
        return _apply_usage_gates({
            "tier": DEFAULT_TIER,
            "allowed_usages": ["internal_reference"],
            "rule": "policy_unavailable",
            "reason": f"分级政策不可用：{type(exc).__name__}: {exc}",
            "basis": "fail_closed",
        }, meta)

    explicit_tier_raw = meta.get("source_tier") or meta.get("knowledge_tier")
    explicit_tier = _normalize_tier(explicit_tier_raw) if explicit_tier_raw else None
    provenance = resolve_provenance_state(meta, resolved_policy)
    provenance_tier = provenance["tier"]
    # 两个结构化声明都只能下调。取权威最弱（rank 最大）的那个作为最终声明。
    declared_candidates = [t for t in (explicit_tier, provenance_tier) if t]
    declared_tier = (
        max(declared_candidates, key=lambda t: _TIER_RANK.get(t, 99))
        if declared_candidates else None
    )
    explicit_usages = meta.get("allowed_usages")

    # 受控审核台账优先于记录元数据：批准/扩大用途只能来自这里。
    override = _record_override(resolved_policy, collection, record_id, meta)
    if override:
        tier = _normalize_tier(override.get("tier"))
        if override.get("allowed_usages") is not None:
            allowed = [
                str(usage)
                for usage in _as_list(override.get("allowed_usages"))
                if str(usage) in USAGES
            ]
        else:
            allowed = _usages_for_tier(tier, resolved_policy)
        return _apply_usage_gates({
            "tier": tier,
            "allowed_usages": allowed,
            "rule": f"record_override:{override.get('reason', '')}",
            "reason": str(override.get("reason") or "记录级人工覆写"),
            "basis": f"reviewed_by={override.get('reviewed_by', '')}",
            "declared_tier": declared_tier,
        }, meta, resolved_policy)

    rule_tier: Optional[str] = None
    rule_id = "default_tier"
    rule_reason = "未命中任何来源规则，按未分级处理"
    basis = "fail_closed"
    for rule in resolved_policy.get("rules") or []:
        if not isinstance(rule, Mapping):
            continue
        if _match_rule(rule.get("when") or {}, meta, collection, record_id):
            rule_tier = _normalize_tier(rule.get("tier"))
            rule_id = str(rule.get("id") or "unnamed_rule")
            rule_reason = str(rule.get("note") or "")
            basis = "policy_rule"
            break

    if rule_tier is None:
        rule_tier = _normalize_tier(resolved_policy.get("default_tier", DEFAULT_TIER))

    tier = rule_tier
    if declared_tier is not None:
        if _TIER_RANK.get(declared_tier, 99) < _TIER_RANK.get(rule_tier, 99):
            # 记录想把自己抬得比规则更高：忽略升权，保留规则判定。
            rule_id = f"{rule_id}+escalation_ignored"
            rule_reason = (
                f"记录元数据声明 {declared_tier} 高于规则判定 {rule_tier}，已忽略；"
                f"{rule_reason}"
            )
            basis = "explicit_metadata_ignored_escalation"
        else:
            tier = declared_tier
            if _TIER_RANK.get(declared_tier, 99) > _TIER_RANK.get(rule_tier, 99):
                rule_id = "record_metadata_demotion"
                rule_reason = f"记录元数据将 {rule_tier} 下调为 {declared_tier}；{rule_reason}"
                basis = "explicit_metadata"

    decision = {
        "tier": tier,
        "allowed_usages": _capped_usages(explicit_usages, tier, resolved_policy),
        "rule": rule_id,
        "reason": rule_reason,
        "basis": basis,
        "provenance_type": meta.get("provenance_type") or meta.get("source_provenance"),
        "rule_tier": rule_tier,
        "declared_tier": declared_tier,
        "reason_codes": [],
    }
    return _apply_usage_gates(decision, meta, resolved_policy)


def _apply_absent_review_gate(
    decision: Dict[str, Any],
    review_state: Mapping[str, Any],
    usage: Optional[str],
) -> Dict[str, Any]:
    """``review_status`` 缺失时按用途区分处理（D-026）。

    只处理 ``state == "absent"``：
    - ``public_citation``：等同 ``pending_review``，移除该用途并给出可审计理由；
    - ``assist_explanation``：不动用途列表，仅打 ``review_state_absent`` 标记；
    - 其他用途：原样返回，保持历史兼容。
    """
    if review_state.get("state") != "absent":
        return decision
    decision["review_state_absent"] = True
    if usage != "public_citation":
        return decision

    decision["allowed_usages"] = [
        u for u in decision["allowed_usages"] if u != "public_citation"
    ]
    decision["rule"] = f"{decision['rule']}+absent_treated_as_pending"
    decision["reason"] = (
        "review_status 缺失：按 pending_review 处理，拒绝对外引用；"
        f"原判定：{decision['reason']}"
    )
    decision["basis"] = "absent_treated_as_pending"
    blocked = list(decision.get("blocked_usages") or [])
    if "public_citation" not in blocked:
        blocked.append("public_citation")
    decision["blocked_usages"] = blocked
    return decision


def is_usage_allowed(
    metadata: Optional[Mapping[str, Any]],
    usage: str,
    *,
    collection: str = "",
    record_id: str = "",
    policy: Optional[Mapping[str, Any]] = None,
) -> Tuple[bool, Dict[str, Any]]:
    if usage not in USAGES:
        raise ValueError(f"未知用途: {usage}")
    decision = resolve_record(
        metadata, collection=collection, record_id=record_id, policy=policy
    )
    decision = _apply_absent_review_gate(decision, resolve_review_state(metadata), usage)
    return usage in set(decision["allowed_usages"]), decision


def filter_hits(
    hits: Iterable[Mapping[str, Any]],
    *,
    usage: Optional[str] = None,
    lifecycle: Any = None,
    policy: Optional[Mapping[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """按用途与撤回状态过滤检索结果，并返回可审计的拦截报告。

    - ``lifecycle`` 为空时使用默认台账；
    - ``usage`` 为空时只执行撤回过滤，但仍会标注来源等级。
    """
    if usage is not None and usage not in USAGES:
        raise ValueError(f"未知用途: {usage}")

    if lifecycle is None:
        from services.knowledge_lifecycle import get_lifecycle

        lifecycle = get_lifecycle()

    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    by_reason: Dict[str, int] = {}
    by_tier: Dict[str, int] = {}
    absent_tagged = 0
    provenance_tagged = 0

    for raw in hits:
        hit = dict(raw)
        meta = dict(hit.get("metadata") or {})
        collection = str(
            hit.get("_collection") or meta.get("_collection") or meta.get("collection") or ""
        )
        record_id = str(
            hit.get("_id")
            or meta.get("_document_id")
            or meta.get("document_id")
            or meta.get("id")
            or ""
        )

        retraction = lifecycle.decision(
            metadata=meta, collection=collection, document_id=record_id
        )
        if retraction:
            by_reason["retracted"] = by_reason.get("retracted", 0) + 1
            dropped.append(
                {
                    "document_id": record_id,
                    "collection": collection,
                    "reason": "retracted",
                    "retraction_event_id": retraction.get("event_id"),
                    "retracted_at": retraction.get("at"),
                    "retracted_by": retraction.get("actor"),
                }
            )
            continue

        # 状态门禁必须覆盖所有检索路径（含 BM25-only 融合命中）。
        # status（生命周期）与 review_status（审核）分别解析：显式待审/拒绝/
        # 退休/撤回任何用途都不能放行；未识别的 review_status 只允许内部参考。
        review_state = resolve_review_state(meta)
        if review_state["block_all_usages"]:
            reason = review_state["reason"]
            by_reason[reason] = by_reason.get(reason, 0) + 1
            dropped.append(
                {
                    "document_id": record_id,
                    "collection": collection,
                    "reason": reason,
                    "status": review_state["status"] or None,
                    "review_status": review_state["review_status"] or None,
                    "review_state": review_state["state"],
                    "conflict": review_state["conflict"],
                }
            )
            continue
        if review_state["block_public_usages"] and usage != _INTERNAL_ONLY_USAGE:
            by_reason["review_status_unknown"] = (
                by_reason.get("review_status_unknown", 0) + 1
            )
            dropped.append(
                {
                    "document_id": record_id,
                    "collection": collection,
                    "reason": "review_status_unknown",
                    "status": review_state["status"] or None,
                    "review_status": review_state["review_status"] or None,
                    "review_state": review_state["state"],
                    "usage": usage,
                }
            )
            continue
        if str(meta.get("retracted", "")).strip().lower() in ("true", "1", "yes"):
            by_reason["retracted_flag"] = by_reason.get("retracted_flag", 0) + 1
            dropped.append(
                {
                    "document_id": record_id,
                    "collection": collection,
                    "reason": "retracted_flag",
                }
            )
            continue

        decision = resolve_record(
            meta, collection=collection, record_id=record_id, policy=policy
        )
        hit["source_tier"] = decision["tier"]
        hit["allowed_usages"] = list(decision["allowed_usages"])
        hit["_governance"] = {
            "tier": decision["tier"],
            "allowed_usages": list(decision["allowed_usages"]),
            "rule": decision["rule"],
            "reason": decision["reason"],
            "reason_codes": list(decision.get("reason_codes") or []),
            "provenance_state": decision.get("provenance_state"),
            "provenance_tier": decision.get("provenance_tier"),
            "provenance_sources": list(decision.get("provenance_sources") or []),
            "declared_tier": decision.get("declared_tier"),
            "verification_status": decision.get("verification_status"),
            "public_citation_eligible": decision.get("public_citation_eligible"),
            "review_state": review_state["state"],
            "review_status": review_state["review_status"] or None,
            "review_basis": review_state["reason"],
            "review_state_absent": review_state["state"] == "absent",
        }

        if usage is not None and usage not in set(decision["allowed_usages"]):
            by_reason["usage_not_allowed"] = by_reason.get("usage_not_allowed", 0) + 1
            by_tier[decision["tier"]] = by_tier.get(decision["tier"], 0) + 1
            dropped.append(
                {
                    "document_id": record_id,
                    "collection": collection,
                    "reason": "usage_not_allowed",
                    "usage": usage,
                    "tier": decision["tier"],
                    "allowed_usages": list(decision["allowed_usages"]),
                    "rule": decision["rule"],
                    "reason_codes": list(decision.get("reason_codes") or []),
                    "provenance_state": decision.get("provenance_state"),
                    "provenance_tier": decision.get("provenance_tier"),
                    "policy_reason": decision["reason"],
                    "verification_status": decision.get("verification_status"),
                    "public_citation_eligible": decision.get("public_citation_eligible"),
                }
            )
            continue

        # 来源声明缺失/无法识别：对外用途已在 resolve_record 拒绝；这里对
        # 仍放行的辅助解释/内部参考打标，便于下游区分“能读”与“能引用”。
        if (
            usage in ("assist_explanation", "internal_reference")
            and decision.get("provenance_state") in ("absent", "unrecognized")
        ):
            state = decision["provenance_state"]
            hit["provenance_state"] = state
            hit[f"provenance_state_{state}"] = 1
            provenance_tagged += 1

        # D-026：review_status 缺失时按用途区分。放在用途判定之后，
        # 已因等级/用途被拒的命中保持原拦截理由，不改变既有诊断口径。
        if review_state["state"] == "absent":
            if usage == "public_citation":
                by_reason[_ABSENT_PUBLIC_CITATION_REASON] = (
                    by_reason.get(_ABSENT_PUBLIC_CITATION_REASON, 0) + 1
                )
                dropped.append(
                    {
                        "document_id": record_id,
                        "collection": collection,
                        "reason": _ABSENT_PUBLIC_CITATION_REASON,
                        "usage": usage,
                        "review_state": "absent",
                        "treated_as": "pending_review",
                        "basis": "absent_treated_as_pending",
                    }
                )
                continue
            if usage == "assist_explanation":
                absent_tagged += 1
                hit["review_state_absent"] = 1

        kept.append(hit)

    report = {
        "usage": usage,
        "input": len(kept) + len(dropped),
        "kept": len(kept),
        "dropped": len(dropped),
        "by_reason": by_reason,
        "by_tier": by_tier,
        "review_state_absent_tagged": absent_tagged,
        "provenance_state_tagged": provenance_tagged,
        "dropped_items": dropped[:100],
    }
    return kept, report
