# -*- coding: utf-8 -*-
"""关系查询的生产实现：调用 Java 内部端点 ``GET /api/internal/tools/relation``。

为什么单独一个模块
------------------
``access_gate`` 是纯判定（无 I/O、可单测）；关系数据在 Java。把 HTTP 调用放进
判定模块会让"判定顺序"和"网络失败"两件事纠缠在一起。这里只做一件事：把
``(actor, subject)`` 翻译成 ``confirmed / pending / rejected / none``。

失败语义：fail-closed
--------------------
权限是**前置门禁**，不是增益数据。因此与 ``connectors`` 的"失败返回 None"
不同，本模块任何异常（未配置令牌、超时、连接失败、非 200、坏 JSON、未知状态）
都抛 ``RelationLookupError``，由 ``decide`` 统一转成
``AccessDenialReason.LOOKUP_UNAVAILABLE`` —— 拒绝，而不是放行。

调用方身份
----------
请求必须带 ``X-Internal-Token``（服务身份，不是终端用户身份）。令牌未配置时
不发请求、直接失败：避免"空令牌+空校验"变成开放端点。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from config.settings import settings
from utils.log_config import get_logger

logger = get_logger("team_relation_gateway")

RELATION_PATH = "/api/internal/tools/relation"
_VALID_RELATIONS = ("self", "confirmed", "pending", "rejected", "none")


class RelationLookupError(RuntimeError):
    """关系查询失败（配置/网络/协议）。调用方必须按"查不了"拒绝。"""


class HttpRelationGateway:
    """通过 Java 内部端点查询单对关系（只读，无缓存）。"""

    def __init__(self,
                 base_url: Optional[str] = None,
                 token: Optional[str] = None,
                 timeout: Optional[float] = None,
                 http_get=None) -> None:
        self.base_url = (base_url or getattr(
            settings, "BACKEND_BASE_URL", "http://127.0.0.1:8082")).rstrip("/")
        self.token = (token if token is not None
                      else getattr(settings, "INTERNAL_API_TOKEN", "")) or ""
        self.timeout = float(timeout if timeout is not None
                             else getattr(settings, "RELATION_LOOKUP_TIMEOUT", 3))
        # 测试可注入；生产默认 requests.get
        self._http_get = http_get

    # ---------------- RelationGateway 协议 ----------------

    def is_confirmed_guardian(self, actor_id: int, subject_id: int) -> bool:
        return self._status(actor_id, subject_id) == "confirmed"

    def is_pending_relation(self, actor_id: int, subject_id: int) -> bool:
        return self._status(actor_id, subject_id) == "pending"

    def is_revoked_relation(self, actor_id: int, subject_id: int) -> bool:
        # Java 侧把"拒绝/解除"统一写成 rejected（见 FamilyRelationService），
        # 与 Python 的 RELATION_REVOKED 语义对应。
        return self._status(actor_id, subject_id) == "rejected"

    # ---------------- 内部 ----------------

    def _status(self, actor_id: int, subject_id: int) -> str:
        actor = self._positive_id("actor_id", actor_id)
        subject = self._positive_id("subject_id", subject_id)

        if not self.token.strip():
            # 不发明"无令牌就直连数据库"的旁路；配置缺失按不可用处理。
            raise RelationLookupError("内部令牌未配置（AI_INTERNAL_TOKEN 为空），关系查询不可用")

        headers: Dict[str, str] = {"X-Internal-Token": self.token}
        try:  # trace 透传：Java 侧日志与本次请求同 ID（失败不影响鉴权）
            from observability import current_trace_id
            trace_id = current_trace_id()
            if trace_id:
                headers["X-Trace-Id"] = trace_id
        except Exception as exc:  # pragma: no cover - 观测不得影响鉴权
            logger.debug("关系查询 trace 头构造失败: %s", exc)

        url = self.base_url + RELATION_PATH
        params = {"actorId": actor, "subjectId": subject}
        try:
            if self._http_get is not None:
                resp = self._http_get(url, params=params, headers=headers,
                                      timeout=self.timeout)
            else:
                import requests
                resp = requests.get(url, params=params, headers=headers,
                                    timeout=self.timeout)
        except Exception as exc:  # 超时/连接失败/DNS 全部按不可用
            raise RelationLookupError(
                f"关系查询请求失败: {type(exc).__name__}: {str(exc)[:150]}") from exc

        if resp.status_code != 200:
            raise RelationLookupError(
                f"关系查询返回 HTTP {resp.status_code}: {str(resp.text)[:150]}")

        try:
            payload = resp.json()
        except Exception as exc:
            raise RelationLookupError("关系查询响应不是合法 JSON") from exc

        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RelationLookupError(f"关系查询业务失败: {str(payload)[:150]}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise RelationLookupError("关系查询响应缺少 data")

        relation = data.get("relation")
        if relation not in _VALID_RELATIONS:
            raise RelationLookupError(f"关系查询返回未知状态: {relation!r}")

        # 防串对：端点若回显了 id，必须与请求一致，否则视为不可用（不猜）。
        for key, expected in (("actor_id", actor), ("subject_id", subject)):
            if key in data and data.get(key) is not None and int(data[key]) != expected:
                raise RelationLookupError(
                    f"关系查询响应 id 不匹配: {key}={data.get(key)} expected={expected}")

        if relation == "self" and actor != subject:
            raise RelationLookupError("关系查询把不同主体判成 self，口径异常")
        return relation

    @staticmethod
    def _positive_id(name: str, value: Any) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            raise RelationLookupError(f"{name} 非法: {value!r}")
        if parsed <= 0:
            raise RelationLookupError(f"{name} 必须为正整数: {value!r}")
        return parsed


def build_relation_gateway() -> HttpRelationGateway:
    """按生产配置组装网关（dispatch 默认使用）。"""
    return HttpRelationGateway()
