"""旧全自动提示词应用通道的闸门（2026-11-14）。

背景
----
``evolution/applier.py`` 历史上的行为是：提案 → 写入覆盖文件（``percent=100``）
→ 跑门禁 → 失败才回滚。这与新的受控自优化流程并存，等于留了一条
"没有人工批准也能让提示词全量生效"的旁路。

本模块把它关掉，规则如下：

1. **默认关闭**：没有人工授权票据时，``apply_and_verify`` 直接返回
   ``blocked``，一个字节都不写。
2. **生产永久禁止**：环境标识为 ``prod/production/prd`` 时，无论开关怎么设、
   票据长什么样，一律拒绝。
3. **开启需要显式双重确认 + 人工授权**：``EVOLUTION_ENABLED=true``、
   ``EVOLUTION_AUTO_APPLY_ACK=1``，并且由 ``human:<name>`` 通过
   ``authorize_auto_apply`` 签发一次性票据，签发/使用都写入
   ``legacy_auto_apply.jsonl``。
4. **票据一次性**：每次应用消耗一张，重复使用直接拒绝。

注意：这是"关闭旧旁路"的闸门，不是新的优化通道。需要长期改进时走
``optimization/`` 的受控流程（候选 → 独立评测 → 人工批准 → 生效 → 回退）。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUDIT_DIR = ROOT / "data" / "self_optimization"
AUDIT_FILE = "legacy_auto_apply.jsonl"
SCHEMA = "legacy-auto-apply-audit-v1"

PRODUCTION_ENV_VALUES = {"prod", "production", "prd"}
TRUTHY = {"1", "true", "yes", "on"}
TICKET_TTL_SECONDS = 3600


class AutoApplyDenied(RuntimeError):
    """旧自动应用通道被拒绝（默认关闭 / 缺授权 / 票据失效）。"""


class ProductionAutoApplyForbidden(AutoApplyDenied):
    """生产环境禁止自动应用提示词改动。"""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def app_env() -> str:
    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "DEPLOY_ENV"):
        value = str(os.getenv(key) or "").strip().lower()
        if value:
            return value
    return "development"


def is_production() -> bool:
    return app_env() in PRODUCTION_ENV_VALUES


def config_flags() -> Dict[str, bool]:
    return {
        "evolution_enabled": str(os.getenv("EVOLUTION_ENABLED", "false")).strip().lower()
        in TRUTHY,
        "explicit_ack": str(os.getenv("EVOLUTION_AUTO_APPLY_ACK", "false")).strip().lower()
        in TRUTHY,
        "production": is_production(),
    }


def status() -> Dict[str, Any]:
    """当前通道是否可用（只读，不签发任何东西）。"""
    flags = config_flags()
    usable = flags["evolution_enabled"] and flags["explicit_ack"] and not flags["production"]
    return {
        "usable": usable,
        "production": flags["production"],
        "evolution_enabled": flags["evolution_enabled"],
        "explicit_ack": flags["explicit_ack"],
        "env": app_env(),
        "audit_file": str(audit_path()),
        "reason": "" if usable else denial_reason(None),
    }


def audit_path(data_dir: Optional[str | Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / AUDIT_FILE
    base = os.getenv("SELF_OPT_DATA_DIR")
    directory = Path(base) if base else DEFAULT_AUDIT_DIR
    return directory / AUDIT_FILE


def _append(record: Mapping[str, Any], data_dir: Optional[str | Path] = None) -> Dict[str, Any]:
    payload = {
        "schema": SCHEMA,
        "at": now_iso(),
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "env": app_env(),
    }
    payload.update(record)
    path = audit_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return payload


def _read_records(data_dir: Optional[str | Path] = None) -> list:
    path = audit_path(data_dir)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, Mapping):
            records.append(dict(item))
    return records


def ticket_hash(ticket: Mapping[str, Any]) -> str:
    body = {
        "ticket_id": ticket.get("ticket_id"),
        "actor": ticket.get("actor"),
        "reason": ticket.get("reason"),
        "issued_at": ticket.get("issued_at"),
        "expires_at": ticket.get("expires_at"),
        "env": ticket.get("env"),
    }
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def denial_reason(
    ticket: Optional[Mapping[str, Any]], data_dir: Optional[str | Path] = None
) -> str:
    """给出拒绝原因（不消耗票据）。空字符串表示可以通过。"""
    if is_production():
        return (
            "PRODUCTION_FORBIDDEN: 生产环境禁止自动应用提示词改动；"
            "请走受控流程（候选→独立评测→人工批准）"
        )
    flags = config_flags()
    if not flags["evolution_enabled"]:
        return "EVOLUTION_AUTO_APPLY_DISABLED: 旧自动应用通道默认关闭（EVOLUTION_ENABLED=false）"
    if not flags["explicit_ack"]:
        return (
            "EXPLICIT_ACK_REQUIRED: 需显式设置 EVOLUTION_AUTO_APPLY_ACK=1，"
            "并由人工签发授权票据"
        )
    if not ticket:
        return (
            "HUMAN_APPROVAL_REQUIRED: 缺少人工授权票据；"
            "运行 scripts/evolve_once.py --approver human:<name> --reason <原因>"
        )
    if str(ticket.get("ticket_hash") or "") != ticket_hash(ticket):
        return "TICKET_INVALID: 票据内容与签名不一致"
    records = _read_records(data_dir)
    ticket_id = str(ticket.get("ticket_id") or "")
    authorized = [
        r for r in records
        if r.get("event") == "authorized" and r.get("ticket_id") == ticket_id
    ]
    if not authorized:
        return "TICKET_NOT_FOUND: 审计台账里没有该票据的授权记录"
    if authorized[0].get("ticket_hash") != ticket.get("ticket_hash"):
        return "TICKET_INVALID: 票据哈希与授权记录不一致"
    if any(
        r.get("event") == "consumed" and r.get("ticket_id") == ticket_id
        for r in records
    ):
        return "TICKET_ALREADY_CONSUMED: 票据是一次性的，已使用"
    try:
        expires = datetime.fromisoformat(str(ticket.get("expires_at")))
    except ValueError:
        return "TICKET_INVALID: 票据缺少合法的 expires_at"
    if datetime.now().astimezone() >= expires:
        return "TICKET_EXPIRED: 票据已过期"
    if not str(ticket.get("actor") or "").startswith("human:"):
        return "HUMAN_APPROVAL_REQUIRED: 授权人必须是 human:<name>"
    return ""


def authorize_auto_apply(
    *,
    actor: str,
    reason: str,
    data_dir: Optional[str | Path] = None,
    ttl_seconds: int = TICKET_TTL_SECONDS,
) -> Dict[str, Any]:
    """由人工签发一张一次性授权票据，并把授权事实写入审计台账。"""
    if is_production():
        raise ProductionAutoApplyForbidden(
            "PRODUCTION_FORBIDDEN: 生产环境禁止开启旧自动应用通道"
        )
    actor = str(actor or "").strip()
    if not actor.startswith("human:"):
        raise PermissionError("授权人必须是 human:<name>；AI 不能授权自动应用")
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("授权必须记录原因 reason")
    flags = config_flags()
    if not flags["evolution_enabled"]:
        raise AutoApplyDenied(
            "EVOLUTION_AUTO_APPLY_DISABLED: 旧自动应用通道默认关闭（EVOLUTION_ENABLED=false）"
        )
    if not flags["explicit_ack"]:
        raise AutoApplyDenied(
            "EXPLICIT_ACK_REQUIRED: 需显式设置 EVOLUTION_AUTO_APPLY_ACK=1"
        )

    issued = datetime.now().astimezone()
    ticket = {
        "ticket_id": new_ticket_id(),
        "actor": actor,
        "reason": reason,
        "issued_at": issued.isoformat(timespec="seconds"),
        "expires_at": (issued + timedelta(seconds=max(1, int(ttl_seconds)))).isoformat(
            timespec="seconds"
        ),
        "env": app_env(),
        "single_use": True,
    }
    ticket["ticket_hash"] = ticket_hash(ticket)
    _append(
        {
            "event": "authorized",
            "ticket_id": ticket["ticket_id"],
            "ticket_hash": ticket["ticket_hash"],
            "actor": actor,
            "reason": reason,
            "expires_at": ticket["expires_at"],
            "single_use": True,
            "production": False,
        },
        data_dir,
    )
    return ticket


def new_ticket_id() -> str:
    return f"gat-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"


def require_ticket(
    ticket: Optional[Mapping[str, Any]],
    *,
    data_dir: Optional[str | Path] = None,
    detail: str = "",
) -> Dict[str, Any]:
    """校验并消耗票据；不通过抛 ``AutoApplyDenied``。"""
    reason = denial_reason(ticket, data_dir)
    if reason:
        if is_production():
            raise ProductionAutoApplyForbidden(reason)
        raise AutoApplyDenied(reason)
    assert ticket is not None  # denial_reason 已保证
    record = _append(
        {
            "event": "consumed",
            "ticket_id": ticket["ticket_id"],
            "ticket_hash": ticket["ticket_hash"],
            "actor": ticket["actor"],
            "reason": ticket["reason"],
            "detail": str(detail or "")[:500],
        },
        data_dir,
    )
    return record
