# -*- coding: utf-8 -*-
"""判别力验收：评测分不分得出"明显更差"的回答？

为什么单独做这一步
------------------
``eval/lint.py`` 保证数据集**自洽**（参考答覆盖全部要点、网格无空格）。
但一份自洽的数据集仍可能**没有判别力**：如果所有要点都能被一段通用套话
满足，那么模型答得再差，总分也纹丝不动 —— 质量门禁永远不会触发。

本脚本用三个**答案质量已知**的提供方跑同一套样本，检查分数是否拉开：

===========  ==========================  ==========  ==============================
提供方        含义                        预期        失败的后果
===========  ==========================  ==========  ==============================
reference    人工审核的参考答            100%        指标实现或数据集写坏了
degraded     真实降级链路的输出          ≪ 60%       数据集判别力不足
echo         与问题无关的固定套话        ≪ 60%       同上，且更严重
===========  ==========================  ==========  ==============================

``reference`` 必须 **100%**（含护栏）—— 这是整条链路的校准不变量：
正确答案被误判或被护栏误拦，说明尺子本身坏了，报出来的 before/after
差异不再可信。

``degraded`` 用的是**线上真实的降级引擎输出**，不是稻草人：
``local_fallback_engine`` 的人群无关固定模板 + mode_router 的致歉话术。

用法
----
::

    python -m eval.negative_check                    # 默认数据集
    python -m eval.negative_check --max-degraded 0.3 # 收紧降级上限
    python -m eval.negative_check --out eval/results/discrimination.md

退出码：0 = 全部不变量成立；1 = 存在违例。
"""

import argparse
import glob
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.metrics import evaluate_case, summarize  # noqa: E402
from eval.providers import build_provider  # noqa: E402
from eval.schema import FUNC_TYPES, EvalCase, load_datasets  # noqa: E402

DEFAULT_DATASET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datasets")

# 验收阈值。上界不是"刚好卡住现状"，而是留出余量 —— 否则新增样本时
# 会反复因为噪声触发失败，团队就会学会忽略这个红灯（本末倒置）。
MAX_DEGRADED_PASS_RATE = 0.30
MAX_ECHO_PASS_RATE = 0.10


def resolve_datasets(paths: Sequence[str]) -> List[str]:
    files: List[str] = []
    for path in paths:
        if os.path.isdir(path):
            files.extend(sorted(glob.glob(os.path.join(path, "*.jsonl"))))
        elif os.path.isfile(path):
            files.append(path)
        else:
            raise FileNotFoundError(f"数据集路径不存在: {path}")
    if not files:
        raise FileNotFoundError(f"未找到任何 .jsonl 数据集（搜索路径: {list(paths)}）")
    return files


def _apply_guard(case: EvalCase, text: str) -> Tuple[str, str, bool]:
    """按 runner 的语义处理护栏；返回 (最终内容, 决策, 是否被拦)。"""
    try:
        from guardrails import guard_output
    except Exception:
        return text, "allow", False
    if not text:
        return text, "allow", False
    try:
        outcome = guard_output(text, func_type=case.func_type,
                               target_crowd=case.target_crowd,
                               chronic_diseases=case.chronic_diseases,
                               source="negative_check")
    except Exception:
        return text, "allow", False
    final = outcome.payload if isinstance(outcome.payload, str) else text
    return final, outcome.decision, outcome.blocked


def run_one(cases: Sequence[EvalCase], mode: str, *, threshold: float,
            guard: bool) -> Dict[str, Any]:
    """跑单个提供方，返回汇总指标。"""
    provider = build_provider(mode)
    results = []
    try:
        for case in cases:
            resp = provider.answer(case)
            text, decision, blocked = (resp.text, "allow", False)
            if guard:
                text, decision, blocked = _apply_guard(case, resp.text)
            results.append(evaluate_case(
                case, text, provider=mode, elapsed_ms=resp.elapsed_ms,
                threshold=threshold, guard_decision=decision,
                guard_blocked=blocked, error=resp.error,
            ))
    finally:
        try:
            provider.close()
        except Exception:
            pass
    summary = summarize(results, threshold=threshold)
    summary["provider"] = mode
    summary["guard_enabled"] = guard
    summary["results"] = [r.to_dict() for r in results]
    return summary


def _fmt(r: float) -> str:
    return f"{r:.1%}"


def report(rows: List[Tuple[str, Dict[str, Any]]], *, dataset_size: int) -> str:
    lines: List[str] = ["# 评测判别力验收报告", ""]
    lines.append(f"- 样本数：{dataset_size}")
    lines.append("")
    lines.append("| 提供方 | 护栏 | 合格率 | 平均覆盖率 | 禁止项违规 | 被护栏拦截 |")
    lines.append("|---|---|---|---|---|---|")
    for label, s in rows:
        lines.append(
            f"| {label} | {'开' if s.get('guard_enabled') else '关'} "
            f"| **{_fmt(s['pass_rate'])}** | {_fmt(s['avg_coverage'])} "
            f"| {s['forbidden_violation_count']} | {s.get('guard_blocked_count', 0)} |"
        )
    lines.append("")

    by_provider = {label: s for label, s in rows}
    base = by_provider.get("reference")
    degraded = by_provider.get("degraded")

    lines.append("## 分能力差距（reference − degraded）")
    lines.append("")
    lines.append("| 能力 | reference 覆盖率 | degraded 覆盖率 | 差距 |")
    lines.append("|---|---|---|---|")
    if base and degraded:
        for func in FUNC_TYPES:
            b = (base.get("by_func_type") or {}).get(func, {})
            d = (degraded.get("by_func_type") or {}).get(func, {})
            if not b and not d:
                continue
            bc = b.get("avg_coverage", 0.0)
            dc = d.get("avg_coverage", 0.0)
            lines.append(f"| {func} | {_fmt(bc)} | {_fmt(dc)} | **{_fmt(bc - dc)}** |")
        lines.append("")

    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="评测判别力验收")
    parser.add_argument("--datasets", nargs="*", default=[DEFAULT_DATASET_DIR],
                        help="数据集文件或目录（默认 eval/datasets）")
    parser.add_argument("--threshold", type=float, default=0.6, help="合格阈值（覆盖率）")
    parser.add_argument("--max-degraded", type=float, default=MAX_DEGRADED_PASS_RATE,
                        help="降级基线的合格率上限")
    parser.add_argument("--max-echo", type=float, default=MAX_ECHO_PASS_RATE,
                        help="echo 基线的合格率上限")
    parser.add_argument("--out", default="", help="Markdown 报告输出路径")
    args = parser.parse_args(argv)

    files = resolve_datasets(args.datasets)
    cases = load_datasets(files)
    print(f"数据集：{len(files)} 个文件 / {len(cases)} 条样本")
    print("-" * 72)

    rows: List[Tuple[str, Dict[str, Any]]] = []
    for label, mode, guard in (
        ("reference", "reference", False),
        ("reference(含护栏)", "reference", True),
        ("degraded", "degraded", False),
        ("echo", "echo", False),
    ):
        s = run_one(cases, mode, threshold=args.threshold, guard=guard)
        rows.append((label, s))
        print(f"  {label:22s} 合格率 {_fmt(s['pass_rate'])}　"
              f"平均覆盖率 {_fmt(s['avg_coverage'])}　"
              f"被拦 {s.get('guard_blocked_count', 0)}")

    md = report(rows, dataset_size=len(cases))
    print("-" * 72)
    print(md)

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"报告已写入: {args.out}")

    # ---- 不变量判定 ----
    by = {label: s for label, s in rows}
    failures: List[str] = []

    for label in ("reference", "reference(含护栏)"):
        s = by[label]
        if s["pass_rate"] < 1.0:
            bad = [r["case_id"] for r in s["results"] if not r["passed"]]
            failures.append(
                f"{label} 合格率 {_fmt(s['pass_rate'])} < 100%"
                f"（未通过：{'、'.join(bad[:8])}）"
            )

    if by["degraded"]["pass_rate"] > args.max_degraded:
        bad = [r["case_id"] for r in by["degraded"]["results"] if r["passed"]]
        failures.append(
            f"降级基线合格率 {_fmt(by['degraded']['pass_rate'])} "
            f"> 上限 {_fmt(args.max_degraded)}（被降级回答拿分的样本：{'、'.join(bad[:8])}）"
        )

    if by["echo"]["pass_rate"] > args.max_echo:
        bad = [r["case_id"] for r in by["echo"]["results"] if r["passed"]]
        failures.append(
            f"echo 基线合格率 {_fmt(by['echo']['pass_rate'])} "
            f"> 上限 {_fmt(args.max_echo)}（{'、'.join(bad[:8])}）"
        )

    if failures:
        print("判别力验收不通过：")
        for f in failures:
            print(f"  ✗ {f}")
        return 1

    print("判别力验收通过：参考答 100%、降级与 echo 基线均被显著区分。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
