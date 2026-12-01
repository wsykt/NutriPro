# -*- coding: utf-8 -*-
"""服务端证据可见集解析。

为什么不能由请求方给
--------------------
计划里的 ``evidence_refs`` 是对"这篇正文只允许引用哪些证据"的收窄声明。
如果可见集也由请求体传入，调用方只要传空集就能让校验器认为"没有引用"，
或者伪造一个白名单把未批准来源放进来——两者都是拿校验器当授权器。

本模块把可见集固定在服务端：

1. **先鉴权**：``AccessGate.check(actor, subject, READ)`` 不通过就拒绝，
   不使用"空集"作为失败返回值；
2. **再取台账**：只读 ``knowledge/governance/registry.sqlite3``，
   来源必须 ``review_status=approved``；
3. **最后按用途**：用 ``services.knowledge_policy.is_usage_allowed`` 逐条判定，
   台账不可用、用途未知、来源未批准都 fail-closed。

HTTP 入口不接受 ``visible_refs``；协调器 ``submit`` / ``recover`` 都只调用
本模块。测试可注入 ``StaticEvidenceVisibility``，但生产装配不会使用它。
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Iterable, Optional, Protocol, Set

from agent.team.contracts import AccessAction

DEFAULT_USAGE = "public_citation"
ALLOWED_USAGES = frozenset({
    "public_citation",
    "assist_explanation",
    "internal_reference",
    "numeric_basis",
})
REGISTRY_ENV = "NUTRIPRO_EVIDENCE_REGISTRY"
_DEFAULT_REGISTRY = (
    Path(__file__).resolve().parents[2]
    / "knowledge" / "governance" / "registry.sqlite3"
)

ERR_USAGE_INVALID = "EVIDENCE_USAGE_INVALID"
ERR_VISIBILITY_DENIED = "EVIDENCE_VISIBILITY_DENIED"
ERR_VISIBILITY_UNAVAILABLE = "EVIDENCE_VISIBILITY_UNAVAILABLE"


class EvidenceVisibilityError(RuntimeError):
    """可见集解析拒绝。``http_status`` 由协调器映射到入口层。"""

    def __init__(self, code: str, message: str, http_status: int = 403) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class EvidenceVisibility(Protocol):
    def visible_refs(self, *, actor_id: int, subject_id: int,
                     usage: str, gate) -> frozenset[str]:
        ...


class StaticEvidenceVisibility:
    """固定可见集。**只用于测试/离线夹具**，生产装配不注入。"""

    def __init__(self, refs: Iterable[str] = ()) -> None:
        self._refs = frozenset(
            str(item).strip() for item in (refs or ()) if str(item).strip()
        )

    def visible_refs(self, *, actor_id: int, subject_id: int,
                     usage: str, gate) -> frozenset[str]:
        _require_usage(usage)
        return self._refs


class RegistryEvidenceVisibility:
    """从知识治理台账解析可见证据。

    只读打开 registry，不改任何记录。``source.review_status`` 与
    ``alias.metadata_json`` 的用途门禁同时满足才进入可见集；引用值同时接受
    canonical ``locator`` 与 ``source_id``（正文/计划两种写法都能对齐）。
    """

    def __init__(self, registry_path: Optional[str] = None) -> None:
        self._registry_path = (
            str(registry_path) if registry_path
            else os.environ.get(REGISTRY_ENV) or str(_DEFAULT_REGISTRY)
        )

    @property
    def registry_path(self) -> Path:
        return Path(self._registry_path)

    def visible_refs(self, *, actor_id: int, subject_id: int,
                     usage: str, gate) -> frozenset[str]:
        _require_usage(usage)
        if gate is None:
            raise EvidenceVisibilityError(
                ERR_VISIBILITY_UNAVAILABLE, "缺少服务端鉴权网关，拒绝解析证据可见集", 503)

        decision = gate.check(int(actor_id), int(subject_id), AccessAction.READ)
        if not getattr(decision, "allowed", False):
            raise EvidenceVisibilityError(
                ERR_VISIBILITY_DENIED, "调用方无权读取该主体的证据集", 403)

        path = self.registry_path
        if not path.is_file():
            raise EvidenceVisibilityError(
                ERR_VISIBILITY_UNAVAILABLE, "证据台账不可用，拒绝解析证据可见集", 503)

        from services import knowledge_policy  # 延迟 import，避免启动期加载策略

        refs: Set[str] = set()
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute(
                """
                SELECT s.source_id, s.locator, s.review_status, a.metadata_json
                  FROM alias a
                  JOIN source s ON s.source_id = a.source_id
                """
            )
            for source_id, locator, source_review, metadata_json in rows:
                if _norm(source_review) != "approved":
                    continue
                metadata = _metadata(metadata_json)
                metadata.setdefault("review_status", "approved")
                allowed, _ = knowledge_policy.is_usage_allowed(metadata, usage)
                if not allowed:
                    continue
                if locator:
                    refs.add(str(locator))
                if source_id:
                    refs.add(str(source_id))
        finally:
            conn.close()
        return frozenset(refs)


def _require_usage(usage: str) -> None:
    if str(usage or "") not in ALLOWED_USAGES:
        raise EvidenceVisibilityError(
            ERR_USAGE_INVALID, f"不支持的证据用途：{usage}", 400)


def _norm(value: object) -> str:
    return str(value or "").strip().lower()


def _metadata(raw: object) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}
