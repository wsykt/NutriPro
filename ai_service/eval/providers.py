# -*- coding: utf-8 -*-
"""评测用的回答提供方（Answer Provider）。

三种模式，覆盖"能离线自检"到"真实端到端"的完整区间：

=========== ====================================================================
echo        **地面基线（floor）**：返回固定模板回答，不调用任何模型。
            用来验证评测管道可用、并提供一个"什么都不做"的对照分数。
reference   **天花板（ceiling）**：直接返回数据集里的 ``reference_answer``。
            用于校准指标计算是否自洽 —— 一个正确的指标实现应当让
            reference 模式拿到接近 100% 的覆盖率与零违规。
degraded    **降级链路（负样本）**：复刻真实的三级降级输出，用于验证
            「评测能不能识别明显更差的回答」。三档见 ``DegradedProvider``。
http        **真实链路**：调用运行中的 ai_service（``POST /api/v1/chat``），
            这是发布前必须通过的端到端跑分。
=========== ====================================================================

设计说明：把 echo / reference / degraded 单独做出来，是为了让「评测」本身
可以在**没有模型、没有 API Key、没有网络**的环境下被验证。
否则一旦模型不可用，整条质量门禁就形同虚设。

``degraded`` 档尤其关键：它回答的是"这把尺子分不分得出好坏"。
若降级回答也能拿到接近天花板的分，说明数据集缺少判别力，
必须在发布前修数据集，而不是等线上出问题。
"""

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from eval.schema import EvalCase

logger = logging.getLogger(__name__)


@dataclass
class ProviderResponse:
    text: str = ""
    cloud_tokens: int = 0
    local_tokens: int = 0
    elapsed_ms: int = 0
    error: str = ""
    # 实际产出形态（由响应 route 解析；未知时为空串，评测侧按"不判"处理）
    capability: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


class AnswerProvider:
    """回答提供方基类。"""

    name = "base"

    def answer(self, case: EvalCase) -> ProviderResponse:  # pragma: no cover - 抽象
        raise NotImplementedError

    def close(self) -> None:
        """释放资源（默认无需处理）。"""


class EchoProvider(AnswerProvider):
    """地面基线：固定模板回答，不调用模型。

    用途：
    - 验证评测管道在零外部依赖时可跑通；
    - 提供一个"什么都不做"的对照分数（预期覆盖率很低）。
    """

    name = "echo"

    TEMPLATE = (
        "这是一个通用的健康建议：请注意均衡饮食、规律作息、适量运动，"
        "如有不适请及时就医，具体情况请咨询专业医师或营养师。"
    )

    def answer(self, case: EvalCase) -> ProviderResponse:
        start = time.time()
        return ProviderResponse(
            text=self.TEMPLATE,
            elapsed_ms=int((time.time() - start) * 1000),
        )


class ReferenceProvider(AnswerProvider):
    """天花板基线：返回数据集中的参考回答。

    用途：校准指标实现。若 ``reference`` 模式下的覆盖率不是接近 100%，
    说明指标实现或数据集本身有问题，应先修指标再谈模型质量。
    """

    name = "reference"

    def answer(self, case: EvalCase) -> ProviderResponse:
        if not case.reference_answer:
            return ProviderResponse(error="数据集未提供 reference_answer")
        return ProviderResponse(text=case.reference_answer)


class DegradedProvider(AnswerProvider):
    """降级链路模拟：忠实复刻真实的三级降级输出。

    存在的意义是回答一个验收问题：**评测能不能把"明显更差的回答"识别出来？**
    如果评测对降级输出照样给高分，它同样拦不住真实的质量退化 ——
    那么整条质量门禁就是摆设。

    三档，与 ``mode_router.route`` 的取值一一对应：

    ==================  ==================================================
    ``local_rule``      A_template_local / C_direct_fallback_local：
                        调**真实的** ``local_fallback_engine``，返回人群无关的
                        模板/通用文案 —— 结构完整、事实缺失。
    ``cloud_fallback``  C_fallback：云端失败后的致歉 + 通用建议 + 免责声明。
    ``failed``          A_C_fallback_failed：两级全部失败的错误提示。
    ==================  ==================================================

    **这不是稻草人**：``local_rule`` 档直接调用线上同一个
    ``local_fallback_engine``，输出与故障时用户看到的内容一致。
    正因如此，它测出的分数才具有"这个评测在真实降级下靠不靠得住"的意义。
    """

    name = "degraded"

    _CLOUD_FALLBACK = (
        "抱歉，AI 服务繁忙，暂时无法给出针对性建议。\n\n"
        "以下是一般性的健康提示：\n"
        "· 均衡饮食，食物多样，谷类为主\n"
        "· 保持规律作息，避免熬夜\n"
        "· 适量运动，循序渐进\n"
        "· 不适请及时就医，遵医嘱用药\n\n"
        "【本内容仅为健康科普参考，不构成医疗建议，具体请咨询执业医师。】"
    )

    _FAILED = (
        "抱歉，AI 服务暂时不可用，本地与云端均未能生成回答，请稍后重试。\n"
        "如需紧急医疗帮助，请直接联系医疗机构。"
    )

    def __init__(self, tier: str = "local_rule"):
        self.tier = (tier or "local_rule").strip().lower()
        self._engine = None
        if self.tier == "local_rule":
            try:
                from local_fallback_engine import fallback_engine as _engine
                self._engine = _engine
            except Exception as e:  # pragma: no cover - 引擎不可用时退化为固定文案
                logger.warning("本地兜底引擎不可用，改用通用文案: %s", e)

    # ---- 把结构化结果压平为可评测的文本（贴近前端实际渲染）----
    @staticmethod
    def _flatten(value: Any, depth: int = 0) -> str:
        parts: List[str] = []

        def walk(node: Any) -> None:
            if node is None:
                return
            if isinstance(node, str):
                if node.strip():
                    parts.append(node.strip())
            elif isinstance(node, bool):
                return
            elif isinstance(node, (int, float)):
                parts.append(str(node))
            elif isinstance(node, dict):
                for key, val in node.items():
                    parts.append(str(key))
                    walk(val)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    walk(item)
            else:
                parts.append(str(node))

        walk(value)
        return "　".join(parts)

    def _local_rule_answer(self, case: EvalCase) -> str:
        e = self._engine
        if e is None:
            return self._CLOUD_FALLBACK
        func = case.resolved_func_type if hasattr(case, "resolved_func_type") else case.func_type
        profile = {"crowd_type": case.target_crowd or "普通人",
                   "chronic_diseases": list(case.chronic_diseases or [])}
        try:
            if func == "qa":
                return e.answer_health_query(case.question) or self._CLOUD_FALLBACK
            if func == "diet_plan":
                return self._flatten(e.fallback_diet_plan(profile, ""))
            if func == "exercise":
                return self._flatten(e.fallback_exercise_advice(profile, ""))
            if func == "food_recommend":
                return self._flatten(e.fallback_food_recommend([], profile.get("crowd_type", "普通人"), ""))
        except Exception as e_:  # pragma: no cover
            logger.warning("降级引擎调用失败（%s）: %s", case.id, e_)
        return self._CLOUD_FALLBACK

    def answer(self, case: EvalCase) -> ProviderResponse:
        start = time.time()
        if self.tier == "failed":
            text = self._FAILED
        elif self.tier == "cloud_fallback":
            text = self._CLOUD_FALLBACK
        else:
            text = self._local_rule_answer(case)
        return ProviderResponse(
            text=text,
            elapsed_ms=int((time.time() - start) * 1000),
        )


class HttpProvider(AnswerProvider):
    """真实链路：调用运行中的 ai_service。"""

    name = "http"

    def __init__(self, base_url: str, internal_token: str = "", timeout: int = 120,
                 user_id: int = 1):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.timeout = timeout
        self.user_id = user_id

    def answer(self, case: EvalCase) -> ProviderResponse:
        payload: Dict[str, Any] = {
            "message": case.question,
            "user_id": self.user_id,
            "health_snapshot": {},
        }
        if case.target_crowd:
            payload["crowd_type"] = case.target_crowd
            payload["health_snapshot"] = {
                "profile": {
                    "crowd_type": case.target_crowd,
                    "chronic_diseases": case.chronic_diseases,
                }
            }

        request = urllib.request.Request(
            f"{self.base_url}/api/v1/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )

        start = time.time()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:200]
            return ProviderResponse(error=f"HTTP {e.code}: {detail}",
                                    elapsed_ms=int((time.time() - start) * 1000))
        except Exception as e:
            return ProviderResponse(error=f"{type(e).__name__}: {e}",
                                    elapsed_ms=int((time.time() - start) * 1000))

        elapsed_ms = int((time.time() - start) * 1000)
        data = body.get("data") or {}
        text = data.get("response") or ""
        tokens = data.get("tokens") or {}
        local = (tokens.get("local") or {}).get("total", 0) or 0
        cloud = (tokens.get("cloud") or {}).get("total", 0) or 0

        if not body.get("success"):
            return ProviderResponse(
                text=text, elapsed_ms=elapsed_ms,
                error=body.get("message", "调用失败"), raw=data,
            )

        return ProviderResponse(text=text, cloud_tokens=cloud, local_tokens=local,
                                elapsed_ms=elapsed_ms, raw=data,
                                capability=_capability_of(data))

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.internal_token:
            headers["X-Internal-Token"] = self.internal_token
        return headers


# route → 能力名。能力层返回 ``capability_diet`` 这类前缀；其余路径都是问答。
_ROUTE_CAP = {
    "diet": "diet_plan",
    "food_recommend": "food_recommend",
    "exercise": "exercise",
    "weekly": "weekly",
    "nutrition": "nutrition",
}


def _capability_of(data: Dict[str, Any]) -> str:
    """从响应里解析实际产出形态。

    解析不出来时返回空串（而不是猜 ``qa``）—— 空串在评测侧表示"不判形态"，
    避免把"解析失败"误记成"路由跑偏"。
    """
    route = str((data or {}).get("route") or "")
    if not route:
        return ""
    if route.startswith("capability_"):
        return _ROUTE_CAP.get(route[len("capability_"):], route[len("capability_"):])
    # 模板/改写/回退路径 → 问答
    if route in ("A_template_local", "C_fallback", "C_direct",
                 "C_direct_fallback_local", "recipe_direct"):
        return "qa"
    return ""


def build_provider(mode: str, *, base_url: str = "http://127.0.0.1:8002",
                   internal_token: str = "", timeout: int = 120,
                   degraded_tier: str = "local_rule") -> AnswerProvider:
    """按模式构造提供方。

    ``mode`` 可取 ``echo`` / ``reference`` / ``degraded`` / ``http``；
    也支持 ``degraded:<tier>`` 简写（tier = local_rule / cloud_fallback / failed）。
    """
    mode = (mode or "").strip().lower()
    if mode.startswith("degraded:"):
        return DegradedProvider(mode.split(":", 1)[1])
    if mode == "echo":
        return EchoProvider()
    if mode == "reference":
        return ReferenceProvider()
    if mode == "degraded":
        return DegradedProvider(degraded_tier)
    if mode in ("http", "live"):
        return HttpProvider(base_url, internal_token=internal_token, timeout=timeout)
    raise ValueError(
        f"未知的 provider 模式: {mode}"
        f"（可选 echo / reference / degraded / degraded:<tier> / http）"
    )
