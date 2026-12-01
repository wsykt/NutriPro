"""检索结果状态契约。

把"没有相关知识"与"检索失败"分开：

- ``ok``: 检索成功且有结果
- ``no_matches``: 检索链路正常，但确实没有相关知识
- ``not_routed``: 查询没有路由到任何知识集合（配置/权限问题，不是"没有知识"）
- ``empty_corpus``: 知识库为空（没有可检索记录）
- ``governance_blocked``: 有原始命中，但全部被用途/撤回规则挡掉
- ``partial_failure``: 部分集合检索失败，返回结果不完整
- ``failed``: 检索失败（未知错误）
- ``unavailable``: 嵌入模型/依赖不可用，无法检索
"""

from __future__ import annotations

from typing import Any, Dict

STATUS_OK = "ok"
STATUS_NO_MATCHES = "no_matches"
STATUS_NOT_ROUTED = "not_routed"
STATUS_EMPTY_CORPUS = "empty_corpus"
STATUS_GOVERNANCE_BLOCKED = "governance_blocked"
STATUS_PARTIAL_FAILURE = "partial_failure"
STATUS_FAILED = "failed"
STATUS_UNAVAILABLE = "unavailable"

ALL_STATUSES = (
    STATUS_OK,
    STATUS_NO_MATCHES,
    STATUS_NOT_ROUTED,
    STATUS_EMPTY_CORPUS,
    STATUS_GOVERNANCE_BLOCKED,
    STATUS_PARTIAL_FAILURE,
    STATUS_FAILED,
    STATUS_UNAVAILABLE,
)

_MESSAGES = {
    STATUS_OK: "检索成功",
    STATUS_NO_MATCHES: "没有相关知识",
    STATUS_NOT_ROUTED: "查询未路由到任何知识集合",
    STATUS_EMPTY_CORPUS: "知识库为空",
    STATUS_GOVERNANCE_BLOCKED: "检索到内容，但均不满足当前用途的授权条件",
    STATUS_PARTIAL_FAILURE: "部分知识集合检索失败，结果不完整",
    STATUS_FAILED: "检索失败",
    STATUS_UNAVAILABLE: "嵌入模型或检索依赖不可用",
}

_UNAVAILABLE_MARKERS = (
    "无法加载嵌入模型",
    "sentence_transformers",
    "sentence-transformers",
    "No module named 'chromadb'",
    "No module named \"chromadb\"",
)


def status_message(status: str) -> str:
    return _MESSAGES.get(status, status)


def is_degraded(status: str) -> bool:
    """是否需要向上游显式告警（而不是当成"没有知识"）。"""
    return status in {
        STATUS_NOT_ROUTED,
        STATUS_PARTIAL_FAILURE,
        STATUS_FAILED,
        STATUS_UNAVAILABLE,
    }


def classify_exception(exc: BaseException) -> Dict[str, Any]:
    """把异常归类成 failed / unavailable，并保留可诊断字段。"""
    text = f"{type(exc).__name__}: {exc}"
    unavailable = isinstance(exc, (ImportError, ModuleNotFoundError)) or any(
        marker in text for marker in _UNAVAILABLE_MARKERS
    )
    return {
        "status": STATUS_UNAVAILABLE if unavailable else STATUS_FAILED,
        "error_type": type(exc).__name__,
        "error": str(exc)[:500],
    }


def decide_status(
    *,
    raw_hits: int,
    kept_hits: int,
    attempted_collections: int = 0,
    failed_collections: int = 0,
    empty_collections: int = 0,
    upstream_status: str | None = None,
) -> str:
    """根据检索规模和上游诊断给出最终状态。

    优先级：失败/不可用 > 空库 > 部分失败 > 治理全挡 > 无命中 > 成功。
    """
    if upstream_status in {STATUS_FAILED, STATUS_UNAVAILABLE}:
        return upstream_status
    if upstream_status == STATUS_GOVERNANCE_BLOCKED and kept_hits == 0:
        return STATUS_GOVERNANCE_BLOCKED
    if attempted_collections == 0 and empty_collections > 0 and raw_hits == 0:
        return STATUS_EMPTY_CORPUS
    if attempted_collections > 0 and failed_collections >= attempted_collections:
        return STATUS_FAILED
    if kept_hits > 0:
        return STATUS_PARTIAL_FAILURE if failed_collections > 0 else STATUS_OK
    if failed_collections > 0:
        return STATUS_PARTIAL_FAILURE
    if raw_hits > 0:
        return STATUS_GOVERNANCE_BLOCKED
    if upstream_status == STATUS_EMPTY_CORPUS:
        return STATUS_EMPTY_CORPUS
    return STATUS_NO_MATCHES
