# -*- coding: utf-8 -*-
"""治理组的执行器（预算 / 审计 / 改进 / 运维 / 放行）。

执行细节见 ``roles/runner_core``；治理角色的"跑成功"与"可发布"必须分开：
``on_blocked=report_with_blockers`` 的报告可以生成，但 ``publication_allowed``
恒为 false，由放行门禁单独判定。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from agent.team.roles import runner_core
from agent.team.team_policy import RoleCatalog, TeamRunPolicy

GROUP = "governance"


def main(
    argv: Optional[List[str]] = None,
    *,
    policy: Optional[TeamRunPolicy] = None,
    catalog: Optional[RoleCatalog] = None,
    loader=None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m agent.team.roles.governance.runner <job.json>", file=sys.stderr)
        return 64
    return runner_core.run_job(
        Path(argv[0]), group=GROUP, policy=policy, catalog=catalog, loader=loader,
    )


if __name__ == "__main__":
    sys.exit(main())
