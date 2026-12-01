# -*- coding: utf-8 -*-
"""应用与门禁（全自动优化的"选择"环节 —— 决定改动生死的地方）。

⚠️ 2026-11-14 起：本模块的自动应用通道**默认关闭**，见 ``evolution/gate.py``。
没有人工签发的一次性授权票据时，``apply_and_verify`` 直接返回
``blocked``，不写任何文件；生产环境永久拒绝。历史行为（提案→写入
``percent=100``→门禁→失败回滚）只有在非生产环境 + 显式双重开关 +
人工票据同时满足时才会走到。

流程（每一步失败都回滚，不给"半应用"留机会）：

1. **授权**：校验人工票据（缺失/过期/已用/生产环境 → blocked）；
2. **备份**：记录覆盖文件原状态（存在则备份内容，不存在则记"原本没有"）；
3. **写入**：``{func_type}.{mode}.json``，``percent=100``（全自动 = 全量生效）；
4. **校验**：覆盖文件自检（占位符/格式化）+ 运行时取用冒烟；
5. **门禁**：跑确定性测试子集（默认 guardrails + prompts + dispatcher + safety）；
6. **裁决**：全过 → 保留（kept）；任一失败 → 恢复备份（reverted）。

关键设计
--------
- **门禁是子进程**：测试崩了/超时了都只是"失败"，不会污染本进程；
- **回滚精确到文件**：只恢复本次写的那一个 json，不动别人的覆盖文件
  （踩过的坑：``git checkout`` 式整文件回滚会误伤同文件里别的改动）；
- **失败即撤销写入**，不留 ``percent=0`` 的残骸 —— 残骸会让后续审计误判。
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Sequence

from evolution import gate
from evolution.proposer import Proposal
from evolution.verify import runtime_smoke, verify_text

# 默认门禁：与提示词/护栏/路由最相关的一组快测（约 1~2 分钟）
DEFAULT_GATE_CMD = [
    sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
    "tests/unit/test_prompts_consistency.py",
    "tests/unit/test_prompt_registry.py",
    "tests/unit/test_guardrails.py",
    "tests/unit/test_safety_crowd_normalization.py",
    "tests/unit/test_dispatcher.py",
]
GATE_TIMEOUT = 900


@dataclass
class ApplyResult:
    status: str                 # kept | reverted | rejected | blocked
    reason: str = ""
    gate_output: str = ""
    file_path: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "kept"


def override_path(overrides_dir: str, proposal: Proposal) -> str:
    return os.path.join(overrides_dir, f"{proposal.func_type}.{proposal.mode}.json")


def _run_gate(cmd: Sequence[str], runner: Optional[Callable] = None) -> tuple:
    """跑门禁；返回 ``(passed, output)``。"""
    if runner is not None:
        return runner(cmd)
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True,
                              timeout=GATE_TIMEOUT)
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0, out[-4000:]
    except subprocess.TimeoutExpired:
        return False, f"门禁超时（>{GATE_TIMEOUT}s）"
    except Exception as e:
        return False, f"门禁执行失败：{type(e).__name__}: {e}"


def apply_and_verify(proposal: Proposal, *,
                     overrides_dir: str,
                     gate_cmd: Optional[Sequence[str]] = None,
                     runner: Optional[Callable] = None,
                     skip_gate: bool = False,
                     auto_apply_ticket: Optional[Mapping] = None) -> ApplyResult:
    """写入覆盖文件并跑门禁；不通过则精确回滚。

    ``auto_apply_ticket`` 是 ``evolution.gate.authorize_auto_apply`` 签发的
    一次性人工授权票据。缺失、过期、已用或生产环境时返回 ``blocked``，
    不创建目录、不写文件。这是结构性的默认关闭：没有"跳过参数"。
    """
    # 0) 写入前自检（毫秒级，先挡掉必然失败的提案）
    problems = verify_text(proposal.func_type, proposal.mode, proposal.text)
    if problems:
        return ApplyResult(status="rejected", reason="；".join(problems))

    # 0.5) 人工授权是硬前置：没有票据不写任何字节
    path = override_path(overrides_dir, proposal)
    try:
        gate.require_ticket(auto_apply_ticket, detail=path)
    except gate.AutoApplyDenied as exc:
        return ApplyResult(status="blocked", reason=str(exc), file_path=path)

    os.makedirs(overrides_dir, exist_ok=True)
    existed = os.path.exists(path)
    backup = None
    if existed:
        with open(path, encoding="utf-8") as f:
            backup = f.read()

    payload = {
        "version": proposal.version(),
        "text": proposal.text,
        "percent": 100,          # 全自动：门禁通过即全量生效
        "enabled": True,
        "rationale": proposal.rationale,
        "expected_effect": proposal.expected_effect,
    }
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

        # 1) 运行时冒烟：走真实 registry 取一次并格式化
        ok, msg = runtime_smoke(proposal.func_type, proposal.mode)
        if not ok:
            raise RuntimeError(f"运行时冒烟失败：{msg}")

        # 2) 确定性门禁
        if not skip_gate:
            passed, out = _run_gate(gate_cmd or DEFAULT_GATE_CMD, runner)
            if not passed:
                raise RuntimeError("门禁未通过\n" + out)
            gate_output = out
        else:
            gate_output = "（跳过门禁：dry-run）"

        return ApplyResult(status="kept", gate_output=gate_output, file_path=path)
    except Exception as e:
        # 精确回滚：有备份则恢复原文，没有则删除本文件
        if existed and backup is not None:
            with open(path, "w", encoding="utf-8") as f:
                f.write(backup)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
        return ApplyResult(status="reverted", reason=str(e)[:1000], file_path=path)
