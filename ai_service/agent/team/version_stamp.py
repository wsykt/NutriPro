# -*- coding: utf-8 -*-
"""预算与权限规格的版本戳。

为什么要版本戳
--------------
run 落库后，如果配置文件、角色预算或链规则被改过，重启再查"这条 run 当时
按什么上限算的"就无从回答。这里把三件事各自算成稳定摘要：

- ``workflow_version``：工作流定义（步骤、门禁、声明上限、修订规则）；
- ``profile_version``：参与角色配置（动作、预算、适配器、工具白名单）；
- ``rule_version``：真正执行的预算规则（chain 上限、SDK 重试、云端重试上限）。

三者只由服务端对象计算，不进入计划、不接受模型或前端自报。同时生成一份
``budget_snapshot``，把"声明上限"与"实际生效上限"分列，避免把 20 次/216000
tokens 的声明值误当成真实施加上限。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from config.settings import settings
from tasks.budget import chain_budget_for

REGISTRY_PATH = Path(__file__).with_name("agent_registry.json")
TASK_TYPE = "team_chain_v1"

# 与 pipeline_v32 / router 的控制流对应；改这些常量时同步改代码与文档。
_LOCAL_NUM_CTX_TIERS = 4
_LOCAL_ATTEMPTS_PER_TIER = 2
_CLOUD_ATTEMPTS_MAX = 3
_ROUTER_CHAT_MAX_ATTEMPTS = 3
# chat_json 在 chat 抛异常时立即返回 {}，不会再进入外层下一轮；只有"成功但
# JSON 不合法"才会外层重试。因此当前代码的真实上限是 3，而不是理论上限 9。
_ROUTER_CHAT_JSON_MAX_ATTEMPTS = 3
_SDK_RETRIES = 0


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)


def _digest(payload: Any) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()[:16]


def registry_version(path: Optional[Path] = None) -> str:
    data = json.loads((path or REGISTRY_PATH).read_text(encoding="utf-8"))
    return str(data.get("registry_version") or data.get("schema_version") or "unknown")


def _profile_of(workflow: Any, specs: Mapping[str, Any]) -> Dict[str, Any]:
    profiles: Dict[str, Any] = {}
    for role_id in workflow.role_ids:
        spec = specs.get(role_id)
        if spec is None:
            continue
        profiles[role_id] = {
            "action": getattr(spec.action, "value", str(spec.action)),
            "schema_version": spec.schema_version,
            "budget": spec.budget.as_dict(),
            "adapter": spec.adapter_ref(),
            "tools": [
                {"tool_id": str(tool.get("tool_id") or ""),
                 "target": str(tool.get("target") or "")}
                for tool in (spec.tools or [])
            ],
        }
    return profiles


def build_version_stamp(workflow: Any, specs: Mapping[str, Any], *,
                        task_type: str = TASK_TYPE) -> Dict[str, Dict[str, Any]]:
    """返回 ``{"versions": {...}, "budget_snapshot": {...}}``，可直接落库。"""

    reg = registry_version()
    chain = chain_budget_for(task_type)
    profile = _profile_of(workflow, specs)
    rules = {
        "task_type": task_type,
        "chain_budget": {
            "max_seconds": chain.max_seconds,
            "max_calls": chain.max_model_calls,
            "max_tokens": chain.max_tokens,
        },
        "workflow_limits": dict(workflow.limits),
        "max_revision": workflow.max_revision,
        "gate_steps": list(workflow.gate_steps),
        "revision_steps": list(workflow.revision_steps),
        "sdk_retries": _SDK_RETRIES,
        "cloud_attempts_max": _CLOUD_ATTEMPTS_MAX,
        "local_num_ctx_tiers": _LOCAL_NUM_CTX_TIERS,
        "local_attempts_per_tier": _LOCAL_ATTEMPTS_PER_TIER,
    }
    versions = {
        "workflow_version": f"{reg}:{_digest(workflow.as_dict())}",
        "profile_version": f"{reg}:{_digest(profile)}",
        "rule_version": _digest(rules),
    }
    snapshot = {
        "task_type": task_type,
        "versions": dict(versions),
        # declared 是工作流声明值；effective 是 ledger 真正执行的值。
        "declared": dict(workflow.limits),
        "effective": {
            "max_seconds": chain.max_seconds,
            "max_calls": chain.max_model_calls,
            "max_tokens": chain.max_tokens,
        },
        "roles": {role_id: item["budget"] for role_id, item in profile.items()},
        "max_http_attempts": {
            "local_per_call": _LOCAL_NUM_CTX_TIERS * _LOCAL_ATTEMPTS_PER_TIER,
            "cloud_per_call": _CLOUD_ATTEMPTS_MAX,
            "router_chat": _ROUTER_CHAT_MAX_ATTEMPTS,
            "router_chat_json": _ROUTER_CHAT_JSON_MAX_ATTEMPTS,
            "sdk_retries": _SDK_RETRIES,
        },
        "prompt_budget": {
            "llm_max_tokens": int(getattr(settings, "LLM_MAX_TOKENS", 0) or 0),
        },
    }
    return {"versions": versions, "budget_snapshot": snapshot}
