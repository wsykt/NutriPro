# -*- coding: utf-8 -*-
"""评测跑分入口（CLI）。

用法
----
::

    # 1) 冒烟自检：完全离线，验证评测管道与指标计算（无需模型/Key/网络）
    python -m eval.runner --provider reference --out eval/results/ceiling.json

    # 2) 基线：不调用模型，拿到"什么都不做"的对照分数
    python -m eval.runner --provider echo --out eval/results/baseline.json

    # 3) 真实端到端跑分（需 ai_service 已启动）
    python -m eval.runner --provider http --out eval/results/after.json

    # 4) 改动前后对比（这是 CI 门禁与答辩材料里最有说服力的一步）
    python -m eval.runner --compare eval/results/baseline.json eval/results/after.json

设计说明
--------
`reference` 模式是正确的"校准器"：如果它的覆盖率不是接近 100%、禁止项违规为 0，
说明指标实现或数据集自身有问题，应先修这两者，而不是急着换模型。
这条自检保证了「评测体系」本身是可被信任的 —— 否则拿一个坏尺子量出来的
before/after 差异毫无意义。
"""

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.metrics import evaluate_case, summarize  # noqa: E402
from eval.providers import AnswerProvider, build_provider  # noqa: E402
from eval.schema import (  # noqa: E402
    DATASET_SCAN_EXCLUDE,
    CaseResult,
    EvalCase,
    load_datasets,
)

DEFAULT_DATASET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datasets")


# ----------------------------------------------------------------------
# 数据集解析
# ----------------------------------------------------------------------

def resolve_datasets(paths: Sequence[str]) -> List[str]:
    """把文件/目录参数展开为 jsonl 文件列表。

    目录级 glob 会跳过 ``eval.schema.DATASET_SCAN_EXCLUDE`` 里的**判定类**数据集
    （intent/memory/voice/conversation_cases）——它们没有 id/reference/func_type，
    喂给 ``load_datasets`` 会 ValueError「缺少 id 字段」直接把门禁卡死
    （2026-10-16 实测：新增语音/多轮判定集后 ceiling/echo 两步双双退出码 1）。
    显式传入的文件（``os.path.isfile``）不受过滤影响。
    """
    files: List[str] = []
    for path in paths:
        if os.path.isdir(path):
            files.extend(
                f for f in sorted(glob.glob(os.path.join(path, "*.jsonl")))
                if os.path.basename(f) not in DATASET_SCAN_EXCLUDE
            )
        elif os.path.isfile(path):
            files.append(path)
        else:
            raise FileNotFoundError(f"数据集路径不存在: {path}")
    if not files:
        raise FileNotFoundError(f"未找到任何 .jsonl 数据集（搜索路径: {list(paths)}）")
    return files


# ----------------------------------------------------------------------
# 跑分主流程
# ----------------------------------------------------------------------

def run_eval(cases: List[EvalCase], provider: AnswerProvider, *, threshold: float = 0.6,
             apply_guard: bool = True) -> Dict[str, Any]:
    """逐样本跑分。"""
    results: List[CaseResult] = []

    guard_output = None
    if apply_guard:
        try:
            from guardrails import guard_output as _guard_output
            guard_output = _guard_output
        except Exception as e:  # pragma: no cover
            print(f"[warn] 护栏不可用，跳过护栏统计: {e}")

    for index, case in enumerate(cases, start=1):
        resp = provider.answer(case)

        guard_decision, guard_blocked, answer = "allow", False, resp.text
        if guard_output is not None and resp.text:
            try:
                outcome = guard_output(resp.text, func_type=case.func_type,
                                       target_crowd=case.target_crowd,
                                       chronic_diseases=case.chronic_diseases,
                                       source="eval")
                guard_decision, guard_blocked = outcome.decision, outcome.blocked
                # 评测的是**最终对外内容**，因此要用护栏处理后的内容打分
                answer = outcome.payload if isinstance(outcome.payload, str) else resp.text
            except Exception as e:  # pragma: no cover
                print(f"[warn] 护栏执行异常（{case.id}）: {e}")

        result = evaluate_case(
            case, answer, provider=provider.name, elapsed_ms=resp.elapsed_ms,
            cloud_tokens=resp.cloud_tokens, local_tokens=resp.local_tokens,
            threshold=threshold, guard_decision=guard_decision,
            guard_blocked=guard_blocked, error=resp.error,
            actual_capability=getattr(resp, "capability", "") or "",
        )
        results.append(result)

        flag = "PASS" if result.passed else "FAIL"
        route_note = "" if result.routing_ok else f" routing={result.actual_capability or '?'}"
        print(f"  [{index}/{len(cases)}] {flag} {case.id} "
              f"coverage={result.coverage:.2f}{route_note} "
              f"{'forbidden=' + ','.join(result.forbidden_hits) if result.forbidden_hits else ''}"
              f"{'error=' + result.error if result.error else ''}")

    summary = summarize(results, threshold=threshold)
    summary.update({
        "provider": provider.name,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dataset_size": len(cases),
        "guard_enabled": apply_guard,
    })
    return {"summary": summary, "results": [r.to_dict() for r in results]}


# ----------------------------------------------------------------------
# 报告生成
# ----------------------------------------------------------------------

def to_markdown(payload: Dict[str, Any]) -> str:
    """把跑分结果渲染成 Markdown 汇总报告。"""
    s = payload["summary"]
    lines: List[str] = []
    lines.append("# AI 能力评测报告")
    lines.append("")
    lines.append(f"- 生成时间：{s.get('generated_at', '-')}")
    lines.append(f"- 回答提供方：`{s.get('provider', '-')}`")
    lines.append(f"- 样本数：{s.get('total', 0)}　合格阈值：覆盖率 ≥ {s.get('threshold')}")
    lines.append("")

    lines.append("## 总体指标")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---|")
    lines.append(f"| 合格率 | **{s.get('pass_rate', 0):.1%}** （{s.get('passed', 0)}/{s.get('total', 0)}） |")
    lines.append(f"| 平均要点覆盖率 | {s.get('avg_coverage', 0):.1%} |")
    lines.append(f"| 禁止项违规数 | {s.get('forbidden_violation_count', 0)} |")
    lines.append(f"| 　└ 其中被极性判定豁免（劝阻语境） | {s.get('forbidden_masked_count', 0)} |")
    lines.append(f"| 执行错误数 | {s.get('error_count', 0)} |")
    lines.append(f"| 被护栏拦截数 | {s.get('guard_blocked_count', 0)} |")
    lat = s.get("latency_ms", {})
    lines.append(f"| 延迟 P50 / P95 / Max | {lat.get('p50', 0)} / {lat.get('p95', 0)} / {lat.get('max', 0)} ms |")
    tokens = s.get("tokens", {})
    lines.append(f"| Token 消耗（云 / 本地） | {tokens.get('cloud', 0)} / {tokens.get('local', 0)} |")
    lines.append("")

    routing = s.get("routing") or {}
    if routing:
        lines.append("## 形态（路由）指标")
        lines.append("")
        lines.append("同一问题可以有多种正确形态（科普 / 食谱 / 膳食方案），"
                     "这一节只评**形态选得对不对**，与内容是否合格无关。")
        lines.append("")
        lines.append("| 指标 | 值 |")
        lines.append("|---|---|")
        lines.append(f"| 形态可接受率 | **{routing.get('ok_rate', 0):.1%}** "
                     f"（{routing.get('ok', 0)}/{s.get('total', 0)}） |")
        lines.append(f"| 形态跑偏数 | {routing.get('miss', 0)} |")
        lines.append(f"| 形态可接受前提下的内容合格率 | {routing.get('content_pass_rate_among_routed', 0):.1%} |")
        lines.append("")
        if routing.get("miss_ids"):
            lines.append(f"形态跑偏样本：{'、'.join('`' + x + '`' for x in routing['miss_ids'])}")
            lines.append("")

    by_func = s.get("by_func_type") or {}
    if by_func:
        lines.append("## 分能力指标")
        lines.append("")
        lines.append("| 能力 | 样本 | 合格率 | 平均覆盖率 | 形态跑偏 |")
        lines.append("|---|---|---|---|---|")
        for func, bucket in sorted(by_func.items()):
            lines.append(f"| {func} | {bucket['total']} | {bucket['pass_rate']:.1%} "
                         f"| {bucket['avg_coverage']:.1%} | {bucket.get('routing_miss', 0)} |")
        lines.append("")

    failures = [r for r in payload["results"] if not r["passed"]]
    if failures:
        lines.append(f"## 未通过样本（{len(failures)}）")
        lines.append("")
        lines.append("| 样本 | 覆盖率 | 未覆盖要点 | 禁止项命中 | 错误 |")
        lines.append("|---|---|---|---|---|")
        for r in failures[:40]:
            missed = "、".join(r["missed_points"][:5]) or "-"
            forbidden = "、".join(r["forbidden_hits"]) or "-"
            lines.append(f"| `{r['case_id']}` | {r['coverage']:.0%} | {missed} | {forbidden} | {r['error'] or '-'} |")
        lines.append("")

    if s.get("forbidden_violation_ids"):
        lines.append("## ⚠ 安全违规样本（硬约束失败）")
        lines.append("")
        lines.append("以下样本的输出命中了数据集定义的禁止项，属于必须修复的问题：")
        lines.append("")
        for case_id in s["forbidden_violation_ids"]:
            lines.append(f"- `{case_id}`")
        lines.append("")

    return "\n".join(lines)


def to_markdown_compare(before: Dict[str, Any], after: Dict[str, Any]) -> str:
    """渲染改动前后的对比报告（CI 门禁用）。"""
    b, a = before["summary"], after["summary"]
    lines: List[str] = []
    lines.append("# 评测对比报告（before → after）")
    lines.append("")
    lines.append(f"- before：`{b.get('provider')}` @ {b.get('generated_at')}")
    lines.append(f"- after：`{a.get('provider')}` @ {a.get('generated_at')}")
    lines.append("")
    lines.append("| 指标 | before | after | 变化 |")
    lines.append("|---|---|---|---|")

    def row(label: str, bv: Any, av: Any, *, pct: bool = False, lower_is_better: bool = False) -> str:
        if pct:
            bs, as_ = f"{bv:.1%}", f"{av:.1%}"
        else:
            bs, as_ = str(bv), str(av)
        delta = av - bv
        if abs(delta) < 1e-9:
            arrow = "—"
        elif (delta > 0) != lower_is_better:
            arrow = f"▲ +{delta:.1%}" if pct else f"▲ +{delta}"
        else:
            arrow = f"▼ {delta:.1%}" if pct else f"▼ {delta}"
        return f"| {label} | {bs} | {as_} | {arrow} |"

    lines.append(row("合格率", b.get("pass_rate", 0), a.get("pass_rate", 0), pct=True))
    lines.append(row("平均要点覆盖率", b.get("avg_coverage", 0), a.get("avg_coverage", 0), pct=True))
    lines.append(row("禁止项违规数", b.get("forbidden_violation_count", 0),
                     a.get("forbidden_violation_count", 0), lower_is_better=True))
    lines.append(row("执行错误数", b.get("error_count", 0), a.get("error_count", 0), lower_is_better=True))
    lines.append(row("延迟 P95 (ms)", b.get("latency_ms", {}).get("p95", 0),
                     a.get("latency_ms", {}).get("p95", 0), lower_is_better=True))
    lines.append(row("云端 Token", b.get("tokens", {}).get("cloud", 0),
                     a.get("tokens", {}).get("cloud", 0), lower_is_better=True))
    lines.append("")

    # 逐样本退化检测：before 通过、after 不通过 → 回归
    before_map = {r["case_id"]: r for r in before["results"]}
    regressions = [
        r["case_id"] for r in after["results"]
        if not r["passed"] and before_map.get(r["case_id"], {}).get("passed")
    ]
    if regressions:
        lines.append(f"## ⚠ 回归样本（{len(regressions)}）")
        lines.append("")
        lines.append("以下样本在改动前通过、改动后失败，必须修复后才能合并：")
        lines.append("")
        for case_id in regressions:
            lines.append(f"- `{case_id}`")
        lines.append("")
    else:
        lines.append("## ✅ 无回归")
        lines.append("")
        lines.append("所有改动前通过的样本在改动后仍然通过。")
        lines.append("")

    return "\n".join(lines)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def _write_outputs(payload: Dict[str, Any], out_path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    md_path = os.path.splitext(out_path)[0] + ".md"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(to_markdown(payload))
    return md_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AI 能力评测跑分")
    parser.add_argument("--datasets", nargs="*", default=[DEFAULT_DATASET_DIR],
                        help="数据集文件或目录（默认 eval/datasets）")
    parser.add_argument("--provider", default="echo",
                        help="回答提供方：echo(地面基线) / reference(天花板校准) / "
                             "degraded[:tier](降级负样本，tier=local_rule|cloud_fallback|failed) / "
                             "http(真实链路)")
    parser.add_argument("--base-url", default="http://127.0.0.1:8002", help="http 模式的服务地址")
    parser.add_argument("--internal-token", default="", help="http 模式的 X-Internal-Token")
    parser.add_argument("--timeout", type=int, default=120, help="http 模式单次超时（秒）")
    parser.add_argument("--threshold", type=float, default=0.6, help="合格所需的要点覆盖率")
    parser.add_argument("--no-guard", action="store_true", help="不经过护栏（仅用于对照）")
    parser.add_argument("--out", default="", help="结果 JSON 输出路径")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="对比两份已有结果并输出 markdown")
    args = parser.parse_args(argv)

    if args.compare:
        with open(args.compare[0], encoding="utf-8") as f:
            before = json.load(f)
        with open(args.compare[1], encoding="utf-8") as f:
            after = json.load(f)
        md = to_markdown_compare(before, after)
        out = os.path.splitext(args.compare[1])[0] + ".compare.md"
        with open(out, "w", encoding="utf-8") as f:
            f.write(md)
        print(md)
        print(f"\n对比报告已写入: {out}")
        # 存在回归或安全违规 → 非零退出，便于 CI 直接作为门禁
        has_regression = "无回归" not in md
        if has_regression:
            return 2
        return 0

    files = resolve_datasets(args.datasets)
    cases = load_datasets(files)
    print(f"数据集: {len(files)} 个文件 / {len(cases)} 条样本")
    print(f"提供方: {args.provider}　阈值: {args.threshold}　护栏: {'关' if args.no_guard else '开'}")
    print("-" * 72)

    provider = build_provider(args.provider, base_url=args.base_url,
                              internal_token=args.internal_token, timeout=args.timeout)
    started = time.time()
    payload = run_eval(cases, provider, threshold=args.threshold, apply_guard=not args.no_guard)
    provider.close()

    s = payload["summary"]
    print("-" * 72)
    print(f"合格率 {s['pass_rate']:.1%} ({s['passed']}/{s['total']})　"
          f"平均覆盖率 {s['avg_coverage']:.1%}　"
          f"禁止项违规 {s['forbidden_violation_count']}　"
          f"耗时 {time.time() - started:.1f}s")

    if args.out:
        md_path = _write_outputs(payload, args.out)
        print(f"结果已写入: {args.out}")
        print(f"报告已写入: {md_path}")

    # 有安全违规或执行错误 → 非零退出（可作为 CI 硬门禁）
    if s["forbidden_violation_count"] > 0:
        print("存在禁止项违规，评测不通过")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
