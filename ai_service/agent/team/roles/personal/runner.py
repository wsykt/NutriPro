# -*- coding: utf-8 -*-
"""个人健康组的执行器（情境 / 咨询 / 方案 / 记录 / 报告 / 记忆）。

执行细节见 ``roles/runner_core``；本模块只声明组别并透传隔离测试注入。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from agent.team.roles import runner_core
from agent.team.team_policy import RoleCatalog, TeamRunPolicy

GROUP = "personal"


def main(
    argv: Optional[List[str]] = None,
    *,
    policy: Optional[TeamRunPolicy] = None,
    catalog: Optional[RoleCatalog] = None,
    loader=None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m agent.team.roles.personal.runner <job.json>", file=sys.stderr)
        return 64
    return runner_core.run_job(
        Path(argv[0]), group=GROUP, policy=policy, catalog=catalog, loader=loader,
    )


if __name__ == "__main__":
    sys.exit(main())
