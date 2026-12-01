"""周报发送通道适配（docs/213 / P10）。

真实邮件/短信/推送需要外部凭据与供应商，本仓库没有接通。这里的纪律：
* 只有 ``in_app`` 是真实可用的（落库 + 前端可查询），记为 delivered；
* 其余通道一律返回 ``not_connected``，不能伪造发送成功；
* 通道是可替换的注册表，接入真实供应商时只替换 ``deliver`` 的实现。

P10 补充：返回值必须带 ``retryable``。调用方据此区分"值得再试"
（网络抖动/上游 5xx）与"再试也没用"（没接通、参数非法、被供应商拒绝）。
``not_connected`` 永远是 ``retryable=False``——不能靠重试把未接入的通道
刷成已发送。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

IN_APP = "in_app"

CHANNEL_LABELS = {
    IN_APP: "站内消息",
    "email": "邮件",
    "sms": "短信",
    "push": "App 推送",
}

# 已接通真实发送能力的通道。新增供应商后在这里登记。
CONNECTED_CHANNELS = {IN_APP}

# 可选适配器注册表（默认空）。生产接入供应商时在此登记真实发送函数：
#   register_adapter("email", send_email)
# 适配器签名 ``(user_id, report) -> dict``，返回体至少含 ``status``。
# 未登记即视为未接入，与 CONNECTED_CHANNELS 的语义保持一致。
_ADAPTERS: Dict[str, Callable[[Any, Dict[str, Any]], Dict[str, Any]]] = {}


def register_adapter(channel: str, sender: Callable[[Any, Dict[str, Any]], Dict[str, Any]]) -> None:
    """登记一个真实通道适配器（进程内，仅用于已获授权的部署）。"""
    if not callable(sender):
        raise TypeError("sender 必须可调用")
    _ADAPTERS[channel] = sender
    CONNECTED_CHANNELS.add(channel)


def channel_status(channel: str) -> Dict[str, Any]:
    connected = channel in CONNECTED_CHANNELS
    return {
        "channel": channel,
        "label": CHANNEL_LABELS.get(channel, channel),
        "connected": connected,
        "notice": (
            "站内周报会写入站内记录，可在周报页查看。"
            if connected and channel == IN_APP else
            "已接入真实通道。" if connected else
            "未接通真实渠道：当前只记录订阅状态，不会伪造发送成功。"
        ),
    }


def all_channel_statuses() -> list:
    return [channel_status(c) for c in CHANNEL_LABELS]


def deliver(channel: str, user_id: Any, report: Dict[str, Any],
            sender: Optional[Callable[[Any, Dict[str, Any]], Dict[str, Any]]] = None
            ) -> Dict[str, Any]:
    """发送适配入口。

    返回值显式区分 ``delivered`` / ``not_connected`` / ``retryable``：
    调用方据此落库，不得把 ``not_connected`` 当成发送成功，也不得对
    ``retryable=False`` 的失败无限重试。

    ``in_app`` 的真实投递由 store 在同一个事务里完成（写入
    ``weekly_delivery``），这里只做能力声明——避免"先宣布成功、落库却失败"。
    """
    if channel == IN_APP:
        return {
            "status": "delivered",
            "channel": IN_APP,
            "connected": True,
            "retryable": False,
            "reason": "in_app_store",
        }

    adapter = sender or _ADAPTERS.get(channel)
    if adapter is None:
        return {
            "status": "not_connected",
            "channel": channel,
            "connected": False,
            "retryable": False,
            "reason": "未接通真实渠道：缺少供应商凭据/适配器",
        }

    try:
        outcome = adapter(user_id, report)
    except (TimeoutError, ConnectionError) as exc:
        # 网络类失败可重试；重试幂等由 store 的周级唯一约束保证。
        return {
            "status": "failed",
            "channel": channel,
            "connected": True,
            "retryable": True,
            "reason": f"channel_network_error:{type(exc).__name__}",
        }
    except Exception as exc:  # noqa: BLE001 - 供应商业务拒绝：不再重试
        return {
            "status": "failed",
            "channel": channel,
            "connected": True,
            "retryable": False,
            "reason": f"channel_rejected:{type(exc).__name__}",
        }

    if not isinstance(outcome, dict):
        return {
            "status": "failed",
            "channel": channel,
            "connected": True,
            "retryable": False,
            "reason": "channel_bad_response",
        }
    status = outcome.get("status") or "failed"
    return {
        "status": status,
        "channel": channel,
        "connected": True,
        # 适配器显式声明才可重试；未声明按不可重试处理（保守，避免重复打扰）。
        "retryable": bool(outcome.get("retryable", False)),
        "reason": str(outcome.get("reason") or ""),
    }
