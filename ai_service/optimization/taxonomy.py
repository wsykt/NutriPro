"""问题归类：把用户反馈 / 闸门失败归到固定问题类型，并强制携带证据。

设计要点：

- 问题类型是**封闭集合**，写错类型直接拒绝，避免自由文本标签散落；
- 每条问题**必须**至少一条证据引用（会话 / 文章 / 记录 / trace / 闸门），
  没有证据的"感觉不好"不入库；
- 映射是确定性的（同一 failure_code 永远同一类型），便于按类做历史分布统计。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

EVIDENCE_CONVERSATION = "conversation"
EVIDENCE_ARTICLE = "article"
EVIDENCE_RECORD = "record"
EVIDENCE_TRACE = "trace"
EVIDENCE_GATE = "gate"

EVIDENCE_KINDS = (
    EVIDENCE_CONVERSATION,
    EVIDENCE_ARTICLE,
    EVIDENCE_RECORD,
    EVIDENCE_TRACE,
    EVIDENCE_GATE,
)

PROBLEM_TYPES = (
    "evidence_support",          # 论断缺少证据支持 / 证据与结论不匹配
    "tag_format",                # 标签、编号、格式类问题
    "chart_shape",               # 图表形态不适用（如单行数据硬凑图表）
    "citation_range",            # 引用/编号越界
    "retrieval_mismatch",        # 检索结果与问题不相关
    "latency",                   # 性能与超时
    "guardrail_false_positive",  # 护栏误拦
    "unknown",                   # 暂无法归类，必须带证据
)

# 闸门 failure_code -> 问题类型（确定性映射）
GATE_FAILURE_MAP: Dict[str, str] = {
    "EVIDENCE_UNSUPPORTED": "evidence_support",
    "EVIDENCE_MISSING": "evidence_support",
    "CLAIM_UNSUPPORTED": "evidence_support",
    "TAG_FORMAT_INVALID": "tag_format",
    "TAG_MISMATCH": "tag_format",
    "CHART_SHAPE_INVALID": "chart_shape",
    "CHART_SINGLE_ROW": "chart_shape",
    "CITATION_OUT_OF_RANGE": "citation_range",
    "REFERENCE_INDEX_OOR": "citation_range",
    "RETRIEVAL_MISMATCH": "retrieval_mismatch",
    "RETRIEVAL_EMPTY": "retrieval_mismatch",
    "TIMEOUT": "latency",
    "LATENCY_BUDGET_EXCEEDED": "latency",
    "GUARDRAIL_BLOCK": "guardrail_false_positive",
    "GUARDRAIL_FALSE_BLOCK": "guardrail_false_positive",
}

# 反馈归因 reason -> 问题类型（对应 feedback/store.py 的 VALID_REASONS）
FEEDBACK_REASON_MAP: Dict[str, str] = {
    "accuracy": "evidence_support",
    "relevance": "retrieval_mismatch",
    "vague": "unknown",
    "blocked": "guardrail_false_positive",
    "slow": "latency",
    "other": "unknown",
}

MAX_EVIDENCE_PER_PROBLEM = 50


class ProblemValidationError(ValueError):
    """问题记录不合法（类型未知 / 缺证据 / 证据格式错）。"""


def classify_gate_failure(failure_code: str) -> str:
    return GATE_FAILURE_MAP.get(str(failure_code or "").strip().upper(), "unknown")


def classify_feedback_reason(reason: str) -> str:
    return FEEDBACK_REASON_MAP.get(str(reason or "").strip().lower(), "unknown")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_evidence(items: Optional[Iterable[Any]]) -> List[Dict[str, Any]]:
    """把证据规范化为 [{kind, ref, detail?}]；空引用与未知类型直接拒绝。

    支持两种输入：
    - 字符串 ``"gate:task-09"`` / ``"article:art-001"``；
    - 对象 ``{"kind": "gate", "ref": "task-09", "detail": {...}}``。
    """
    if not items:
        raise ProblemValidationError("问题必须至少提供一条证据（conversation/article/record/trace/gate）")
    list_items = list(items)
    if len(list_items) > MAX_EVIDENCE_PER_PROBLEM:
        raise ProblemValidationError(f"证据条数超过上限 {MAX_EVIDENCE_PER_PROBLEM}")
    normalized: List[Dict[str, Any]] = []
    for item in list_items:
        if isinstance(item, str):
            kind, sep, ref = item.partition(":")
            if not sep:
                raise ProblemValidationError(f"证据字符串需形如 'kind:ref'，收到: {item!r}")
            detail: Optional[Mapping[str, Any]] = None
        elif isinstance(item, Mapping):
            kind = _clean(item.get("kind"))
            ref = _clean(item.get("ref"))
            detail = item.get("detail")
            if detail is not None and not isinstance(detail, Mapping):
                raise ProblemValidationError("证据 detail 必须是对象")
        else:
            raise ProblemValidationError(f"不支持的证据格式: {type(item).__name__}")
        kind = _clean(kind).lower()
        ref = _clean(ref)
        if kind not in EVIDENCE_KINDS:
            raise ProblemValidationError(f"未知证据类型: {kind!r}，允许: {', '.join(EVIDENCE_KINDS)}")
        if not ref:
            raise ProblemValidationError("证据引用 ref 不能为空")
        entry: Dict[str, Any] = {"kind": kind, "ref": ref}
        if detail:
            entry["detail"] = dict(detail)
        normalized.append(entry)
    return normalized


def normalize_problem(
    *,
    problem_type: str,
    version: str,
    evidence: Optional[Sequence[Any]],
    failure_code: str = "",
    source: str = "",
    note: str = "",
) -> Dict[str, Any]:
    """校验并返回标准化问题记录（未去重、未入库）。"""
    problem_type = _clean(problem_type).lower()
    if problem_type not in PROBLEM_TYPES:
        raise ProblemValidationError(
            f"未知问题类型: {problem_type!r}，允许: {', '.join(PROBLEM_TYPES)}"
        )
    version = _clean(version)
    if not version:
        raise ProblemValidationError("必须记录问题所属版本 version（如 prompts.evidence.v3）")
    return {
        "problem_type": problem_type,
        "version": version,
        "failure_code": _clean(failure_code).upper(),
        "source": _clean(source) or "manual",
        "note": _clean(note),
        "evidence": normalize_evidence(evidence),
    }


def dedup_key(problem_type: str, version: str, failure_code: str) -> str:
    """去重键：同一类型 + 同一版本 + 同一 failure_code 视为同一问题。

    用哈希而不是拼接标题，避免"同一问题不同措辞"被当成多个问题。
    """
    import hashlib

    raw = "|".join(
        [_clean(problem_type).lower(), _clean(version), _clean(failure_code).upper()]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
