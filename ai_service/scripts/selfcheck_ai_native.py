# -*- coding: utf-8 -*-
"""AI 原生改造自检（Quality Gate）。

一条命令回答："这次改动有没有让质量变差？"

::

    python scripts/selfcheck_ai_native.py

依次执行五步，任何一步不满足硬性不变量即整体失败（退出码 1）：

==========================  ============================================
步骤                        不变量
==========================  ============================================
1. 单元测试                 全部通过
2. 数据集体检               0 error（黄金集满足 ceiling 校准不变量）
3. 天花板校准（reference）   合格率 = 100% 且 禁止项违规 = 0
4. 地板基线（echo）          合格率 < 100%（否则说明指标没有区分度）
5. 意图/记忆评测集           意图 100%、记忆 ≥95%（规则判定回归门禁）
==========================  ============================================

第 3 步是整套评测体系的**可信度前提**：参考回答是人工认可的正确典范，
用同一把尺子量它必须满分。若不满分，说明尺子（指标实现）或卷子
（数据集）有毛病 —— 此时任何 before/after 对比都不可信，必须先修这两者。

之所以把三步固化成脚本而不是写在文档里，是因为**门禁必须可执行**：
写在文档里的检查项会腐烂，能跑的门禁才会被执行。
"""

import json
import os
import subprocess
import sys
from typing import List, Optional, Sequence, Tuple

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SERVICE_ROOT)


class Step:
    def __init__(self, name: str, cmd: Sequence[str], check=None,
                 judge_by_check: bool = False):
        self.name = name
        self.cmd = list(cmd)
        self.check = check  # Callable[[], Tuple[bool, str]] | None
        # True 时以 check() 结果判定成败，**忽略命令退出码**。用于退出码
        # 会被环境钩子（如 pytest 收尾触发 safe-delete 批量确认而翻成 1）
        # 污染、但真实结果另有权威读数（junit）的步骤。
        self.judge_by_check = judge_by_check
        self.passed = False
        self.detail = ""


def _unit_junit_ok() -> Tuple[bool, str]:
    """单元测试以 junit-xml 读数判定。

    pytest 退出码在当前环境会被 safe-delete 钩子污染（收尾清理临时目录时
    触发 ``SAFE_DELETE_BULK_CONFIRM_REQUIRED``，把退出码翻成 1，而测试其实
    100% 通过）。junit 由 pytest 自身写出、不受该钩子影响，是权威读数；
    真实失败/错误仍会体现在 failures/errors 上，门禁不会漏判。
    """
    path = os.path.join(SERVICE_ROOT, "eval", "results", "unit_junit.xml")
    if not os.path.isfile(path):
        return False, f"未生成 junit 报告：{path}"
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
        suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        # Aggregate leaf suites so nested reports are not counted twice.
        suites = [suite for suite in suites if suite.find("testsuite") is None]
        tests = sum(int(suite.get("tests") or 0) for suite in suites)
        fails = sum(int(suite.get("failures") or 0) for suite in suites)
        errs = sum(int(suite.get("errors") or 0) for suite in suites)
    except (ET.ParseError, ValueError, OSError) as exc:
        return False, f"无效 junit 报告：{exc}"
    return (tests > 0 and fails == 0 and errs == 0), f"{tests} 项，失败 {fails}，错误 {errs}"


def _reference_invariants() -> Tuple[bool, str]:
    """天花板必须满分且零违规。"""
    path = os.path.join(SERVICE_ROOT, "eval", "results", "ceiling.json")
    with open(path, encoding="utf-8") as f:
        summary = json.load(f)["summary"]
    ok = summary["pass_rate"] >= 1.0 and summary["forbidden_violation_count"] == 0
    return ok, (f"合格率 {summary['pass_rate']:.1%}，平均覆盖率 {summary['avg_coverage']:.1%}，"
                f"禁止项违规 {summary['forbidden_violation_count']}")


def _echo_invariants() -> Tuple[bool, str]:
    """地板必须有明显差距，否则指标没有区分度。"""
    path = os.path.join(SERVICE_ROOT, "eval", "results", "baseline.json")
    with open(path, encoding="utf-8") as f:
        summary = json.load(f)["summary"]
    ok = summary["pass_rate"] < 1.0 and summary["forbidden_violation_count"] == 0
    return ok, (f"合格率 {summary['pass_rate']:.1%}，平均覆盖率 {summary['avg_coverage']:.1%}")


def build_steps(python: str) -> List[Step]:
    return [
        Step("单元测试", [
            python, "-m", "pytest", "tests/unit", "-q",
            # 需要 sentence_transformers/torch 的重型用例不纳入常规门禁
            "--ignore=tests/unit/test_arch_services.py",
            f"--junit-xml={os.path.join(SERVICE_ROOT, 'eval', 'results', 'unit_junit.xml')}",
        ], check=_unit_junit_ok, judge_by_check=True),
        Step("数据集体检", [python, "-m", "eval.lint"]),
        Step("天花板校准（reference）", [
            python, "-m", "eval.runner", "--provider", "reference",
            "--out", "eval/results/ceiling.json",
        ], check=_reference_invariants),
        Step("地板基线（echo）", [
            python, "-m", "eval.runner", "--provider", "echo",
            "--out", "eval/results/baseline.json",
        ], check=_echo_invariants),
        # 第 5 步：意图/记忆评测集 —— 前面四步量"回答好不好"，
        # 这一步量"该走哪个能力 / 该记什么记忆"。规则层判定是确定性的，
        # 改一个场景词就可能改变一批真实句子的走向（weekly 抢注事故即此类）。
        Step("意图/记忆评测集", [
            python, "-m", "eval.intent_runner",
        ]),
    ]


# 门禁强依赖的重型依赖：routers.chat → retrieval_service → vector.embedder
# 顶层 import sentence_transformers → torch。任一缺失，步骤①里只想测纯函数的
# TestTraceUserId / test_attach_task_card 就会因 import 链拉起整条 ML 栈而报
# ModuleNotFoundError —— 看起来像代码 bug，实为**环境不完整**。
# 提前给出可执行诊断，避免为"假红"浪费一轮排查（2026-10-16 实测踩过）。
_REQUIRED_MODULES = ("torch", "sentence_transformers", "chromadb")


def _preflight() -> Optional[str]:
    """环境预检：返回可读的诊断串，全部齐备则返回 None。"""
    import importlib.util
    missing = [m for m in _REQUIRED_MODULES
               if importlib.util.find_spec(m) is None]
    if not missing:
        return None
    return (f"当前解释器缺少门禁依赖：{'、'.join(missing)}"
            f"（解释器 {sys.executable}）。"
            "请改用完整环境（venv default，已装齐）运行 selfcheck；"
            "否则步骤①会因 import 链拉起 ML 栈而产生假红。")


def main(argv: Optional[Sequence[str]] = None) -> int:
    python = sys.executable

    problem = _preflight()
    if problem:
        print("=" * 72)
        print("AI 原生改造自检 —— 环境预检未通过")
        print("=" * 72)
        print("  ✗ " + problem)
        print("=" * 72)
        return 2

    steps = build_steps(python)

    print("=" * 72)
    print("AI 原生改造自检")
    print("=" * 72)

    failures: List[Step] = []
    for index, step in enumerate(steps, start=1):
        print(f"\n[{index}/{len(steps)}] {step.name}")
        print("-" * 72)
        proc = subprocess.run(step.cmd, cwd=SERVICE_ROOT)

        # 默认以退出码判成败；但 judge_by_check 的步骤改由 check()（权威读数）
        # 判定，忽略可能被环境钩子污染的退出码。
        if not (step.judge_by_check and step.check is not None):
            if proc.returncode != 0:
                step.detail = f"命令退出码 {proc.returncode}"
                failures.append(step)
                print(f"  ✗ 失败：{step.detail}")
                continue

        if step.check is not None:
            ok, detail = step.check()
            step.detail = detail
            if not ok:
                failures.append(step)
                print(f"  ✗ 不变量不满足：{detail}")
                continue
        step.passed = True
        print(f"  ✓ 通过{'：' + step.detail if step.detail else ''}")

    print("\n" + "=" * 72)
    passed = len(steps) - len(failures)
    if failures:
        print(f"自检未通过：{passed}/{len(steps)} 项通过")
        for step in failures:
            print(f"  ✗ {step.name} —— {step.detail}")
        print("=" * 72)
        return 1
    print(f"自检全部通过：{passed}/{len(steps)}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
