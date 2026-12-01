# -*- coding: utf-8 -*-
"""团队任务的 actor 断言（短时签名凭证）。

为什么不接受裸 header
--------------------
``X-Actor-Id`` 这类头是客户端可任意填写的，把它当身份等于"自称即认证"。
Java 用户入口用 JWT principal 生成一份**短时签名断言**，Python 侧只接受
签名有效、未过期、subject 与请求一致的断言，从断言里取 actor。

算法（与 Java ``TeamActorAssertion`` 一致）
------------------------------------------
::

    body = base64url(payload_json)          # 不带 padding
    sig  = HMAC-SHA256(secret, "team-actor-v1:" + body)
    token = body + "." + base64url(sig)     # 不带 padding

payload: ``{actor_id, subject_id, iat, exp, nonce, trace_id}``。
密钥复用 ``settings.INTERNAL_API_TOKEN``（域分离字符串 ``team-actor-v1:``），
不新增配置。只用标准库，便于 Java/Python 交叉验证。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import uuid
from typing import Any, Dict, Optional

ACTOR_ASSERTION_MISSING = "ACTOR_ASSERTION_MISSING"
ACTOR_ASSERTION_INVALID = "ACTOR_ASSERTION_INVALID"
ACTOR_ASSERTION_EXPIRED = "ACTOR_ASSERTION_EXPIRED"
ACTOR_ASSERTION_MISMATCH = "ACTOR_ASSERTION_MISMATCH"

# 域分离前缀：与 Java 侧完全一致，避免同一密钥在其它用途上被复用。
_DOMAIN = "team-actor-v1:"

# iat 允许的最大"时钟超前"（秒）：客户端/服务端时间轻微漂移不误伤。
_MAX_CLOCK_SKEW = 30.0

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class ActorAssertionError(Exception):
    """断言校验失败。``code`` 是稳定错误码，调用方按它分支。"""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(segment: str) -> bytes:
    """严格解码 base64url：非法字符/非法长度直接视为格式错误。"""
    if not segment or not _B64URL_RE.match(segment) or len(segment) % 4 == 1:
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言格式错误")
    padded = segment + "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, TypeError) as exc:  # pragma: no cover - 上面已挡大多情况
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言格式错误") from exc


def _is_positive_int(value: Any) -> bool:
    # bool 是 int 子类，必须先排除，否则 True 会被当成 1。
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sign(secret: str, payload_b64: str) -> bytes:
    return hmac.new(
        secret.encode("utf-8"),
        (_DOMAIN + payload_b64).encode("utf-8"),
        hashlib.sha256,
    ).digest()


def verify_actor_assertion(token: str, secret: str,
                           now: Optional[float] = None) -> Dict[str, Any]:
    """校验断言并返回 payload。

    失败一律抛 ``ActorAssertionError``，不返回"半可信"的默认值。
    """
    if not str(secret or "").strip():
        # 没有密钥就无法验证签名，按无效处理（调用方应先确保内部令牌已配置）。
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言签名密钥未配置")
    raw_token = str(token or "").strip()
    if not raw_token:
        raise ActorAssertionError(ACTOR_ASSERTION_MISSING, "缺少 actor 断言")

    if raw_token.count(".") != 1:
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言格式错误")
    payload_b64, sig_b64 = raw_token.split(".", 1)

    payload_bytes = _b64url_decode(payload_b64)
    signature = _b64url_decode(sig_b64)

    expected = _sign(secret, payload_b64)
    if not hmac.compare_digest(signature, expected):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言签名无效")

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言内容不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言内容必须是对象")

    if not _is_positive_int(payload.get("actor_id")) \
            or not _is_positive_int(payload.get("subject_id")):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言缺少合法的 actor/subject")

    exp = payload.get("exp")
    if not _is_number(exp):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言缺少有效期")
    current = time.time() if now is None else float(now)
    if current > float(exp):
        raise ActorAssertionError(ACTOR_ASSERTION_EXPIRED, "断言已过期")

    iat = payload.get("iat")
    if not _is_number(iat):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言缺少签发时间")
    if float(iat) > current + _MAX_CLOCK_SKEW:
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言签发时间异常")

    return payload


def mint_actor_assertion(actor_id: int, subject_id: int, secret: str,
                         ttl: int = 60, trace_id: str = "",
                         now: Optional[float] = None) -> str:
    """生成断言（测试/联调用，算法与 Java 侧一致）。"""
    if not str(secret or "").strip():
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "断言签名密钥未配置")
    if not _is_positive_int(actor_id) or not _is_positive_int(subject_id):
        raise ActorAssertionError(ACTOR_ASSERTION_INVALID, "actor/subject 必须是正整数")

    issued = time.time() if now is None else float(now)
    payload = {
        "actor_id": int(actor_id),
        "subject_id": int(subject_id),
        "iat": int(issued),
        "exp": int(issued) + int(ttl),
        "nonce": uuid.uuid4().hex,
        "trace_id": str(trace_id or ""),
    }
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return payload_b64 + "." + _b64url_encode(_sign(secret, payload_b64))
