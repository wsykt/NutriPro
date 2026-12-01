# -*- coding: utf-8 -*-
"""护栏统一出口（GuardrailPipeline）。

为什么需要这一层
----------------
改造前，安全校验散落在多处，且**存在可绕过的出口**：

- ``agent/orchestrator.py`` 的 ``_validate_and_guard`` / ``_guard_qa_response``：
  只覆盖走 orchestrator 的常规链路；
- ``routers/chat.py`` 的 ``_raw_prompt``（文章母稿）与 ``_recipe``（食谱 JSON）
  两个透传分支**直接调用 LLM 后即返回**，完全跳过了校验流水线；
- ``routers/chat.py`` 中 ``_report_context`` 同样绕开 orchestrator 的 qa 包装。

于是"护栏"变成了一道只覆盖部分入口的门。本模块把出口收敛为**唯一函数**：

    所有对外返回的 AI 生成内容 —— 无论来自哪个分支 —— 都必须经过
    ``guard_output()``。

决策语义
--------
========  =========================================================
allow     内容安全，原样返回
warn      内容可用但需提示：追加免责声明 / 记录问题（不阻断业务）
block     命中安全红线：内容被替换为安全话术（医疗健康场景下不可协商）
========  =========================================================

失败策略
--------
护栏内部的**模型相关校验**（事实/数值/安全三组件）异常时采取 **fail-open**：
继续返回内容，但把异常写入 ``audit["error"]`` 与日志。
原因：护栏本身不应成为可用性单点；但确定性规则层（``rules.py``，
零依赖）永远生效，因此"医疗红线"不会因为组件异常而失守。
"""

import logging
from typing import Any, Dict, List, Optional

from guardrails.result import (
    DECISION_ALLOW,
    DECISION_BLOCK,
    DECISION_WARN,
    GuardOutcome,
)
from guardrails.rules import (
    DEFAULT_DISCLAIMER,
    needs_disclaimer,
    scan_absolute_claims,
    scan_prompt_injection,
)
from guardrails.hard_constraints import (
    CHECKED_FUNCS as HARD_CONSTRAINT_FUNCS,
    enforce_hard_constraints,
)

logger = logging.getLogger(__name__)

# 走完整三组件校验（事实/数值/安全）的功能类型
_FULL_VALIDATION_FUNCS = ("qa", "diet_plan", "food_recommend", "exercise")

# 从结构化结果中抽取"用户可见文本"的字段名
_TEXT_FIELDS = (
    "response", "answer", "content", "text", "article", "summary",
    "tips", "precautions", "progression_plan", "warm_up", "cool_down",
    "description", "advice",
)


class GuardrailPipeline:
    """统一护栏出口。"""

    def __init__(
        self,
        validator: Any = None,
        *,
        block_on_safety: bool = True,
        apply_disclaimer: bool = True,
        enabled: bool = True,
    ):
        """
        Args:
            validator: 三组件校验流水线（ValidatorPipeline）。为 None 时惰性加载。
            block_on_safety: 命中安全红线时是否阻断（关闭则只告警，不建议生产使用）
            apply_disclaimer: 文本输出缺免责声明时是否自动补齐
            enabled: 总开关；关闭时全部放行（仅用于排障）
        """
        self._validator = validator
        self._validator_resolved = validator is not None
        self._block_on_safety = block_on_safety
        self._apply_disclaimer = apply_disclaimer
        self._enabled = enabled

    # ------------------------------------------------------------------
    # 内部：校验器惰性加载
    # ------------------------------------------------------------------
    def _resolve_validator(self) -> Any:
        """惰性加载三组件校验流水线；不可用时返回 None（不影响确定性规则）。"""
        if self._validator_resolved:
            return self._validator
        self._validator_resolved = True
        try:
            from config.settings import settings
            if not settings.VALIDATOR_ENABLED:
                logger.info("[guardrails] 三组件校验未启用（VALIDATOR_ENABLED=false）")
                self._validator = None
                return None
            from agent.validators.validator import validator_pipeline
            self._validator = validator_pipeline
        except Exception as e:  # pragma: no cover - 依赖缺失时的降级路径
            logger.warning("[guardrails] 校验组件加载失败，仅保留确定性规则: %s", e)
            self._validator = None
        return self._validator

    # ------------------------------------------------------------------
    # 输入侧：标记不可信输入
    # ------------------------------------------------------------------
    def guard_input(self, text: str, *, source: str = "user") -> GuardOutcome:
        """扫描输入端（用户输入 / 待入库知识库内容）的提示词注入。

        注意：默认**不修改**输入内容，只做标记与留痕。
        原因是被检索的知识库内容与用户原文都可能被下游依赖，
        直接改写会破坏既有行为；调用方可依据 ``outcome.issues`` 决定
        是否对内容做隔离（如放入定界符、降权处理）。
        """
        outcome = GuardOutcome(text=text, payload=text)
        if not self._enabled:
            return outcome

        issues = scan_prompt_injection(text)
        if issues:
            outcome.issues = issues
            outcome.decision = DECISION_WARN
            outcome.audit = {"input_source": source, "input_len": len(text or "")}
            logger.warning(
                "[guardrails] 输入侧检出提示词注入 source=%s hits=%d",
                source, len(issues),
            )
        return outcome

    # ------------------------------------------------------------------
    # 输出侧：统一裁决
    # ------------------------------------------------------------------
    def guard_output(
        self,
        payload: Any,
        *,
        func_type: str = "qa",
        target_crowd: str = "",
        chronic_diseases: Optional[List[str]] = None,
        kb_context: str = "",
        source: str = "",
        apply_disclaimer: Optional[bool] = None,
        user_id: Any = None,
        user_profile: Any = None,
    ) -> GuardOutcome:
        """对即将返回给调用方的 AI 内容做统一裁决。

        Args:
            payload: AI 生成结果（str 或 dict）
            func_type: qa / diet_plan / food_recommend / exercise / article / recipe ...
            target_crowd: 目标人群（孕妇/老年人/糖尿病 等）
            chronic_diseases: 慢性病列表
            kb_context: 知识库召回内容（供事实校验）
            source: 调用来源标识，写入审计（如 "raw_prompt" / "recipe_direct"）
            apply_disclaimer: 覆盖实例级的免责声明补齐策略

        Returns:
            GuardOutcome；``payload``/``text`` 为处理后的内容。
            阻断时 ``payload`` 为安全话术，调用方应直接使用它。
        """
        is_text = isinstance(payload, str)
        outcome = GuardOutcome(text=payload if is_text else None, payload=payload)

        chronic = chronic_diseases or []
        joined = "\n".join(self._extract_texts(payload))
        issues: List[Dict[str, Any]] = []

        # ---- 第零层：个人硬约束（过敏/疾病禁忌） ----
        # 必须在任何内容返回前判定；读取失败时保守拒绝，不当作"无约束"。
        if func_type in HARD_CONSTRAINT_FUNCS:
            constraint = enforce_hard_constraints(
                payload, user_id=user_id, user_profile=user_profile,
                func_type=func_type,
            )
            if constraint.blocked:
                outcome.decision = DECISION_BLOCK
                outcome.modified = True
                outcome.payload = constraint.message
                outcome.text = outcome.payload if is_text else None
                outcome.issues = [{
                    "type": "hard_constraint",
                    "severity": "block",
                    "message": constraint.message,
                    "matched": ", ".join(
                        f"{v.constraint}→{v.ingredient}"
                        for v in constraint.violations),
                }]
                outcome.audit = self._build_audit(
                    source, func_type, None, blocked=True, masked=[])
                outcome.audit["hard_constraint"] = constraint.as_dict()
                logger.warning(
                    "[guardrails] 硬约束拦截 source=%s func=%s reason=%s 命中=%d",
                    source, func_type, constraint.reason,
                    len(constraint.violations),
                )
                self._publish_trace(outcome, func_type, source)
                return outcome

        # 硬约束不受"通用护栏开关"影响；其余规则可按配置降级。
        if not self._enabled:
            return outcome

        # ---- 第一层：确定性规则（永远生效，零依赖） ----
        issues.extend(scan_absolute_claims(joined))

        # ---- 第二层：三组件校验（模型相关，异常时 fail-open） ----
        validator = self._resolve_validator()
        validation_error = None
        masked: List[Dict[str, Any]] = []
        if validator is not None and joined:
            validation_error, masked = self._run_validator(
                validator, issues, func_type, payload, target_crowd, chronic, kb_context
            )

        outcome.issues = issues

        # ---- 裁决 ----
        blocking = [i for i in issues if i.get("severity") == "block"]
        if blocking and self._block_on_safety:
            outcome.decision = DECISION_BLOCK
            outcome.modified = True
            outcome.payload = self._safe_replacement(func_type, payload, blocking)
            outcome.text = outcome.payload if is_text else None
            outcome.audit = self._build_audit(source, func_type, validation_error,
                                              blocked=True, masked=masked)
            logger.warning(
                "[guardrails] 内容已阻断 source=%s func=%s 命中=%d",
                source, func_type, len(blocking),
            )
            self._publish_trace(outcome, func_type, source)
            return outcome

        # ---- 非阻断：按需补齐免责声明 ----
        warning = [i for i in issues if i.get("severity") == "warn"]
        do_disclaimer = self._apply_disclaimer if apply_disclaimer is None else apply_disclaimer

        if is_text and do_disclaimer and needs_disclaimer(payload):
            outcome.payload = self._append_disclaimer(payload)
            outcome.text = outcome.payload
            outcome.modified = True
            issues.append({
                "type": "missing_disclaimer",
                "severity": "info",
                "message": "回答含建议性内容，已自动补齐免责声明",
                "matched": "",
            })

        outcome.decision = DECISION_WARN if warning else DECISION_ALLOW
        outcome.audit = self._build_audit(source, func_type, validation_error,
                                          blocked=False, masked=masked)
        self._publish_trace(outcome, func_type, source)
        return outcome

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _run_validator(
        self, validator: Any, issues: List[Dict[str, Any]], func_type: str,
        payload: Any, target_crowd: str, chronic: List[str], kb_context: str,
    ) -> tuple:
        """调用三组件校验并把问题并入 issues。

        Returns:
            ``(error, masked)``：error 为异常信息（无异常为 None）；
            masked 为"命中关键词但被极性判定为劝阻/危害语境而放行"的条目，
            用于审计（护栏放行了什么也必须可追溯）。
        """
        try:
            if func_type in _FULL_VALIDATION_FUNCS:
                result = validator.validate(func_type, payload, target_crowd, chronic, kb_context)
                issues.extend(result.get("issues") or [])
                masked = list((result.get("safety") or {}).get("masked") or [])
            else:
                safety = validator.safety.check_json(payload, target_crowd, chronic)
                issues.extend(safety.get("issues") or [])
                masked = list(safety.get("masked") or [])
            return None, masked
        except Exception as e:
            # fail-open：护栏异常不阻断业务，但必须留痕
            logger.warning("[guardrails] 校验组件异常，已降级为仅规则层: %s", e)
            return str(e), []

    @staticmethod
    def _extract_texts(payload: Any) -> List[str]:
        """从 str / dict 结果中抽取用户可见文本。"""
        if isinstance(payload, str):
            return [payload]
        if not isinstance(payload, dict):
            return []
        texts: List[str] = []
        for key in _TEXT_FIELDS:
            value = payload.get(key)
            if isinstance(value, str) and value:
                texts.append(value)
            elif isinstance(value, list):
                texts.extend(str(x) for x in value if isinstance(x, (str, int, float)))
        # 结构化产物（如每日方案）整体序列化后一并扫描
        for key in ("daily_plan", "meals", "plan"):
            value = payload.get(key)
            if value:
                import json
                texts.append(json.dumps(value, ensure_ascii=False))
        return texts

    @staticmethod
    def _safe_replacement(func_type: str, original: Any, blocking: List[Dict[str, Any]]) -> Any:
        """构造阻断后的安全内容（沿用既有话术，保持前端兼容）。"""
        detail = [i.get("message", "") for i in blocking][:3]
        if isinstance(original, str):
            return (
                "非常抱歉，检测到本次回答中存在可能对您不安全的建议内容，已为您拦截。"
                "如您有具体健康问题，建议咨询执业医师或营养师获取个性化指导。"
                f"\n\n{DEFAULT_DISCLAIMER}"
            )
        return {
            "blocked": True,
            "reason": "检测到高风险或不适合当前人群的内容",
            "detail": detail,
            "data": {} if isinstance(original, dict) else [],
        }

    @staticmethod
    def _append_disclaimer(text: str) -> str:
        return f"{text.rstrip()}\n\n{DEFAULT_DISCLAIMER}"

    @staticmethod
    def _publish_trace(outcome: GuardOutcome, func_type: str, source: str) -> None:
        """把裁决结果写入请求级 trace。

        护栏是**唯一**知道"这次到底拦没拦"的地方，所以埋点必须落在这里 ——
        下游（``/metrics``）据此派生「护栏 block 率」，而该指标是同时监控
        「模型行为漂移」与「规则误伤」的公共探针。

        若当前不在请求上下文中（如离线评测、单测直接调用），
        ``add_trace_fields`` 是空操作，不会报错。
        """
        try:
            from observability import add_trace_fields
            audit = outcome.audit or {}
            add_trace_fields(
                guard_source=source or "unknown",
                guard_func_type=func_type,
                guard_decision=outcome.decision,
                guard_blocked=outcome.blocked,
                guard_issue_count=len(outcome.issues or []),
                guard_masked_count=audit.get("guard_masked_count") or 0,
            )
        except Exception as e:  # pragma: no cover - 观测不得影响裁决
            logger.debug("[guardrails] trace 埋点失败（已忽略）: %s", e)

    @staticmethod
    def _build_audit(source: str, func_type: str, error: Optional[str], blocked: bool,
                     masked: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        audit: Dict[str, Any] = {
            "guard_source": source or "unknown",
            "guard_func_type": func_type,
            "guard_blocked": blocked,
        }
        if error:
            audit["guard_error"] = error
        if masked:
            # 放行 ≠ 没看见：把"命中但判定为劝阻/危害语境"的条目一并留痕，
            # 便于事后回答"护栏为什么放过了这条"。
            audit["guard_masked_count"] = len(masked)
            audit["guard_masked"] = masked[:5]
        return audit


# 单例：全服务共用一条护栏流水线
guardrails = GuardrailPipeline()


def guard_output(payload: Any, **kwargs) -> GuardOutcome:
    """模块级便捷入口，等价于 ``guardrails.guard_output(...)``。"""
    return guardrails.guard_output(payload, **kwargs)


def guard_input(text: str, **kwargs) -> GuardOutcome:
    """模块级便捷入口，等价于 ``guardrails.guard_input(...)``。"""
    return guardrails.guard_input(text, **kwargs)
