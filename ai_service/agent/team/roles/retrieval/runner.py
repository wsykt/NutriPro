# -*- coding: utf-8 -*-
"""检索组的执行入口。

与其它组共用 ``roles/runner_core`` 的运行策略、目录解析与状态语义，
另外保留两条本组特有约束：

1. 凭据里的 ``action`` 必须与角色配置一致（本组全部是 READ）；
2. 每步预扣上限不得超过该角色配置的 ``budget.max_tokens``。

适配器仍只从服务端注册目录解析，步骤里自报的 ``adapter`` 不参与 import。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agent.team.roles import runner_core  # noqa: E402
from agent.team.roles.retrieval import spec as retrieval_spec  # noqa: E402
from agent.team.team_policy import RoleBinding, RoleCatalog, TeamRunPolicy

GROUP = "retrieval"

ERR_ADAPTER_CONTRACT = "ADAPTER_CONTRACT_INVALID"
ERR_BUDGET_OVER_CAP = "BUDGET_OVER_CONFIG_CAP"


def main(
    argv: Optional[List[str]] = None,
    *,
    policy: Optional[TeamRunPolicy] = None,
    catalog: Optional[RoleCatalog] = None,
    loader=None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m agent.team.roles.retrieval.runner <job.json>", file=sys.stderr)
        return 64
    return runner_core.run_job(
        Path(argv[0]), group=GROUP, policy=policy, catalog=catalog, loader=loader,
        pre_step=_pre_step, envelope_check=_check_envelope,
        extra_result={"group": GROUP},
    )


def _pre_step(step: Dict[str, Any], binding: RoleBinding, job: Dict[str, Any]) -> Optional[str]:
    try:
        role_spec = retrieval_spec.load_spec(binding.role_id)
    except retrieval_spec.AgentSpecError:
        return "ROLE_SPEC_INVALID"
    stamp = job.get("access") or {}
    if str(stamp.get("action")) != role_spec.action.value:
        return "ACCESS_STAMP_INVALID"
    tokens = max(0, int(step.get("tokens") or 0))
    if tokens > role_spec.budget.max_tokens:
        return ERR_BUDGET_OVER_CAP
    return None


def _check_envelope(envelope: Any, binding: RoleBinding) -> None:
    if not isinstance(envelope, dict):
        raise ValueError("适配器必须返回 dict")
    for key in ("role_id", "output", "usage"):
        if key not in envelope:
            raise ValueError(f"适配器返回值缺少字段：{key}")
    if envelope["role_id"] != binding.role_id:
        raise ValueError(
            f"适配器回报 role_id={envelope['role_id']} 与配置 {binding.role_id} 不一致")
    if not isinstance(envelope["output"], dict):
        raise ValueError("output 必须是 dict")
    usage = envelope["usage"]
    if not isinstance(usage, dict) or "tokens" not in usage or "calls" not in usage:
        raise ValueError("usage 必须含 tokens 与 calls")
    for key in ("tokens", "calls"):
        value = usage[key]
        if not isinstance(value, int) or value < 0:
            raise ValueError(f"usage.{key} 必须是非负整数")


if __name__ == "__main__":
    sys.exit(main())
