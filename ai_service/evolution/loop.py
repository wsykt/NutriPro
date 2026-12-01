# -*- coding: utf-8 -*-
"""演化循环编排（全自动优化的一次完整回合）。

一次回合 = 采集 → 归因提案（LLM）→ 应用 → 门禁 → 留/撤 → 记账。

三个开关（都可注入，便于测试与灰度）：
- ``llm_call``：LLM 调用函数，默认走 ``llm.router``；
- ``runner``：门禁执行函数，默认起子进程跑 pytest；
- ``dry_run``：只提案不改文件（用于观察模型会怎么改）。

失败语义：**任何一步失败都不抛给调用方**，而是落一条 ``status`` 记录 ——
全自动系统的顶层任务是"每轮都给出结论"，不是"每轮都成功"。
"""

import logging
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from config.settings import settings
from evolution.applier import ApplyResult, apply_and_verify
from evolution.collector import collect_from_stores
from evolution.proposer import (
    ProposalRejected,
    baseline_text,
    build_messages,
    parse_proposal,
)
from evolution.store import get_store

logger = logging.getLogger(__name__)


class OptimizerUnavailable(Exception):
    """优化模型不可用（云端失败且不允许本地模型）。"""


def _default_llm_call(messages):
    """默认用**云端**大模型做优化（改写质量直接决定提案质量）。

    ⚠️ 实测结论（2026-10-17）：本地 qwen2.5-7b 会把差评样例里的**具体问题**
    硬写进系统模板（"高血压患者能否食用鸡蛋？"），占位符校验和测试全绿，
    门禁抓不到 —— 这是语义过拟合。弱模型不该自动改写生产提示词，
    所以云端失败时**默认拒绝本轮**（fail-closed），而不是回落到本地模型。
    需要本地模型时显式开 ``EVOLUTION_ALLOW_LOCAL_MODEL=true``（仅限调试）。
    """
    from llm.router import llm
    allow_local = bool(getattr(settings, "EVOLUTION_ALLOW_LOCAL_MODEL", False))
    try:
        return llm.chat(messages, json_mode=True, temperature=0.3, mode="cloud")
    except Exception as e:
        if not allow_local:
            raise OptimizerUnavailable(
                f"云端优化模型不可用（{type(e).__name__}: {str(e)[:120]}），"
                f"按 fail-closed 跳过本轮（不拿本地弱模型改生产提示词）") from e
        logger.warning("云端优化调用失败，按显式配置回落到本地模型：%s", e)
        return llm.chat(messages, json_mode=True, temperature=0.3)


def pick_target(signals: Dict[str, Any], *, min_bad: int = 1,
                only: Optional[str] = None):
    """选本轮要优化的功能：差评最多且达到阈值。"""
    candidates = []
    for func, sig in signals.items():
        if sig.bad_count < min_bad:
            continue
        if only and func != only:
            continue
        candidates.append(sig)
    if not candidates:
        return None
    candidates.sort(key=lambda s: (-s.bad_count, s.func_type))
    return candidates[0]


def run_once(*, limit: int = 200, min_bad: int = 1,
             mode: str = "cloud",
             only: Optional[str] = None,
             llm_call: Optional[Callable] = None,
             runner: Optional[Callable] = None,
             gate_cmd: Optional[Sequence[str]] = None,
             overrides_dir: Optional[str] = None,
             dry_run: bool = False,
             skip_gate: bool = False,
             auto_apply_ticket: Optional[Mapping[str, Any]] = None,
             store=None) -> Dict[str, Any]:
    """跑一轮全自动优化，返回本轮结论（同时落库）。

    ``store`` 可注入（测试用临时库，绝不污染真实 ``data/evolution.db``）。
    ``auto_apply_ticket`` 为人工授权票据；缺省时应用环节会返回 ``blocked``
    （旧自动应用通道默认关闭），本轮不会写任何覆盖文件。
    """
    llm_call = llm_call or _default_llm_call
    store = store or get_store()
    overrides_dir = overrides_dir or getattr(
        settings, "PROMPT_OVERRIDES_DIR", "./prompts/overrides")

    signals = collect_from_stores(limit=limit)
    sig = pick_target(signals, min_bad=min_bad, only=only)
    if sig is None:
        return {"status": "no_signal",
                "detail": f"无达到阈值（min_bad={min_bad}）的失败信号，本轮跳过"}

    func_type = sig.func_type
    try:
        baseline = baseline_text(func_type, mode)
    except ProposalRejected as e:
        # 信号指向的功能没有对应模板（如 capability 名与 prompt 名不同）→ 本轮跳过
        detail = f"目标无模板：{e}"
        store.record(func_type=func_type, mode=mode, version="",
                               status="skipped", bad_count=sig.bad_count,
                               reason=detail)
        return {"status": "skipped", "detail": detail}

    messages = build_messages(sig, func_type, mode, baseline)
    try:
        raw = llm_call(messages)
    except OptimizerUnavailable as e:
        detail = str(e)
        store.record(func_type=func_type, mode=mode, version="",
                               status="llm_unavailable", bad_count=sig.bad_count,
                               reason=detail)
        return {"status": "llm_unavailable", "detail": detail}
    except Exception as e:
        detail = f"LLM 调用失败：{type(e).__name__}: {e}"
        store.record(func_type=func_type, mode=mode, version="",
                               status="llm_failed", bad_count=sig.bad_count,
                               reason=detail)
        return {"status": "llm_failed", "detail": detail}

    try:
        proposal = parse_proposal(raw, func_type=func_type, mode=mode,
                                  baseline=baseline)
    except ProposalRejected as e:
        detail = f"提案被拒：{e}"
        store.record(func_type=func_type, mode=mode, version="",
                               status="rejected", bad_count=sig.bad_count,
                               reason=detail)
        return {"status": "rejected", "detail": detail}

    # 质量守卫（确定性）：照抄样例 / 整篇重写 —— 门禁抓不到的语义问题在这拦
    from evolution.guards import check_proposal_quality
    quality_problems = check_proposal_quality(
        proposal.text, baseline, sig.examples)
    if quality_problems:
        detail = "质量守卫拒绝：" + "；".join(quality_problems)
        store.record(func_type=func_type, mode=mode,
                               version=proposal.version(), status="rejected",
                               bad_count=sig.bad_count,
                               rationale=proposal.rationale, reason=detail)
        return {"status": "rejected", "detail": detail}

    if dry_run:
        store.record(func_type=func_type, mode=mode,
                               version=proposal.version(), status="proposed",
                               bad_count=sig.bad_count,
                               rationale=proposal.rationale,
                               expected_effect=proposal.expected_effect,
                               reason="dry-run：仅提案，未写入")
        return {"status": "proposed", "version": proposal.version(),
                "rationale": proposal.rationale,
                "chars": len(proposal.text)}

    result: ApplyResult = apply_and_verify(
        proposal, overrides_dir=overrides_dir,
        gate_cmd=gate_cmd, runner=runner, skip_gate=skip_gate,
        auto_apply_ticket=auto_apply_ticket)

    store.record(
        func_type=func_type, mode=mode, version=proposal.version(),
        status=result.status, bad_count=sig.bad_count,
        rationale=proposal.rationale, expected_effect=proposal.expected_effect,
        reason=result.reason, gate_tail=result.gate_output)

    logger.info("演化回合：%s.%s %s（差评 %d）", func_type, mode,
                result.status, sig.bad_count)
    return {"status": result.status, "version": proposal.version(),
            "file": result.file_path, "reason": result.reason,
            "rationale": proposal.rationale}
