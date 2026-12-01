# -*- coding: utf-8 -*-
"""内容生产组的执行器（研究 / 写作 / 核查）。

执行路径、预算口径与检查点语义统一收敛到 ``roles/runner_core``：
运行策略、角色目录、blocked/partial 状态与恢复守卫都在那里实现。
本模块只声明"我属于哪个组"，并透传隔离测试用的显式依赖注入。

预算口径
--------
预扣上限 = 步骤声明的 ``tokens``（由角色配置 ``budget.max_tokens`` 生成）。
适配器返回 ``usage.tokens`` 后按实际值结算；适配器抛异常时按预扣值结算，
宁可贵记也不漏记。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from agent.team.roles import runner_core
from agent.team.team_policy import RoleCatalog, TeamRunPolicy

GROUP = "content"


def main(
    argv: Optional[List[str]] = None,
    *,
    policy: Optional[TeamRunPolicy] = None,
    catalog: Optional[RoleCatalog] = None,
    loader=None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m agent.team.roles.content.runner <job.json>", file=sys.stderr)
        return 64
    return runner_core.run_job(
        Path(argv[0]), group=GROUP, policy=policy, catalog=catalog, loader=loader,
    )


if __name__ == "__main__":
    sys.exit(main())
