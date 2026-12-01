# -*- coding: utf-8 -*-
"""function-calling 试点（WP-06，出厂关闭）。

要解决的问题
------------
``agent/dispatcher.py`` 的能力判定目前是「规则 → 本地模型（能力清单 prompt）→
回退问答」。第二级让模型输出 ``{"capability", "confidence", "goal"}``，本质是
"在散文清单里挑一个名字"。WP-06 试点在**第二级明确判 none 之后**再问一次
**工具调用协议**：给模型一份带参数 schema 的工具目录，模型回
``{"tool": ..., "arguments": {...}}``，服务端按白名单校验后才采用。

之所以是"补位"而不是"替换"：实测（docs/189）里模型会把「安排这周的饭菜」
判成 ``weekly``（二级判定判 ``diet``），放在前面就会把现网判对的改错。
放在②之后则规则与②的结论一条都动不了，试点只填真正的空白。

刻意只做决策、不做执行
----------------------
执行仍由 ``orchestrator.process()`` 走完整治理链（校验 / 护栏 / 缓存 / 降级），
本模块**不执行任何工具**、**不写任何数据**。写回（``add_diet_record`` /
``add_exercise_record``）永远不在目录里，AI 帮记仍是"提议 → 用户确认 → 落库"
两段式（docs/184），function-calling 不能成为模型直接写库的通道。

三个安全闸门
------------
1. **目录白名单**：只导出 ``dispatcher.DISPATCHABLE`` 里的能力，且只暴露
   ``goal`` 一个参数。``user_id`` / ``user_profile`` / ``health_snapshot``
   等执行参数一律由服务端用已核实的快照填，模型无从伪造。
2. **结果白名单**：模型返回的工具名不在目录内 → 丢弃并记 warning，
   不"就近猜一个"；置信度低于 ``FUNCTION_CALLING_MIN_CONFIDENCE`` → 丢弃。
3. **失败即回退**：超时 / 非 JSON / 空结论 / 任何异常 → 返回 ``None``，
   dispatch 保持②的原判定（qa），用户看不到异常。

开关关闭时的零影响
------------------
``dispatch()`` 在构造目录之前先问 ``pilot_enabled()``（每次现读 settings），
关闭时直接跳过整段：不建目录、不拼 prompt、不发请求、不写 trace。
``settings.FUNCTION_CALLING_PILOT_ENABLED`` 出厂为 ``false``。

开启后也**只补位**：dispatcher 在规则层与二级判定都给出结论时直接返回，
试点只在二级判定明确判 ``none`` 之后问一次模型。因此试点不可能覆盖任何
既有判定，"开启后不比起改造前更差"是结构性的，而不是靠 prompt 兜出来的。
实测中确实出现过模型把「安排这周的饭菜」判成 ``weekly``（二级判定判
``diet``）——正因如此才把试点放在②之后，见 docs/189 的实测记录。

协议说明（诚实口径）
--------------------
试点走的是 **schema 约束的 JSON 工具调用**，不是 OpenAI ``tools=`` 原生通道：
``llm/router.py`` 没有 tools 透传，改它会影响所有链路（超出本包范围）。
两者在决策层语义等价（模型选工具 + 填参数，服务端校验后执行）；
原生通道列为后续缺口，见 docs/189。
"""

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

# 试点判定的来源标记（写进 DispatchResult.source / trace 的 dispatch_source）
PILOT_SOURCE = "function_calling"

# 模型只允许填这一个参数（见 registry.selection_schemas 的说明）
_GOAL_FIELD = "goal"
_MAX_GOAL_CHARS = 80


@dataclass(frozen=True)
class ToolPlan:
    """一次"选工具"的结果。只含决策，不含执行参数。"""

    capability: str
    goal: str = ""
    confidence: float = 0.0
    elapsed_ms: int = 0


def pilot_enabled() -> bool:
    """开关（每次现读 settings，便于测试 monkeypatch 与运行期回滚）。"""
    try:
        from config.settings import settings
        return bool(getattr(settings, "FUNCTION_CALLING_PILOT_ENABLED", False))
    except Exception:  # 配置层异常按关闭处理（fail-closed）
        return False


def build_tool_catalog(registry: Any, allowed: Sequence[str]) -> List[Dict[str, Any]]:
    """从能力注册表导出**选择型**工具目录（只含白名单能力）。

    registry 缺少 ``selection_schemas`` 时返回空目录 —— 没有目录就不发请求，
    宁可退回既有判定，也不拿一份不明来源的清单去问模型。
    """
    builder = getattr(registry, "selection_schemas", None)
    if not callable(builder):
        logger.debug("function-calling 试点：注册表无 selection_schemas，跳过")
        return []
    try:
        return list(builder(list(allowed)))
    except Exception as exc:
        logger.info("function-calling 试点：工具目录构造失败，跳过: %s", exc)
        return []


def _build_messages(message: str, catalog: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """组装工具选择 prompt（工具目录 + 用户原话，两段分离）。"""
    catalog_text = json.dumps(catalog, ensure_ascii=False, indent=1)
    system = (
        "你是健康助手的功能调度器。根据用户这句话，从【工具目录】里选择是否需要调用"
        "某个功能；只是问知识、闲聊、陈述记录时不要调用。\n\n"
        f"【工具目录】\n{catalog_text}\n\n"
        "【输出严格 JSON（不要代码块、不要解释）】\n"
        '{"tool": "工具名", "arguments": {"goal": "从用户原话提取的健康目标"}, '
        '"confidence": 0.0-1.0}\n'
        '不需要调用任何功能时输出：{"tool": "none", "arguments": {}, "confidence": 0.0}\n\n'
        "【纪律】\n"
        "1. tool 只能取工具目录里出现过的名字，目录外的一律输出 none；\n"
        "2. arguments 只填 goal，不要编造用户档案、日期、数量等执行参数；\n"
        "3. 用户没说的目标就留空字符串，不要猜；\n"
        "4. 拿不准就输出 none（宁走普通问答，不做错事）。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": (message or "").strip()},
    ]


def _parse_json(raw: Any) -> Dict[str, Any]:
    """解析模型输出；坏 JSON 返回空 dict（不抛错）。"""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    text = str(raw)
    try:
        from llm.router import llm
        parsed = llm.safe_parse_json(text)
    except Exception:
        parsed = None
    if not isinstance(parsed, dict):
        try:
            parsed = json.loads(text)
        except Exception:
            return {}
    return parsed if isinstance(parsed, dict) else {}


def extract_tool_call(parsed: Dict[str, Any]) -> tuple:
    """从模型输出里取 ``(tool, arguments)``，兼容原生 tool_calls 形态。

    同时接受 ``{"tool": ...}`` 与 ``{"function": {"name": ..., "arguments": "..."}}``，
    这样将来接原生 ``tools=`` 通道时解析层不用重写。
    """
    tool = parsed.get("tool") or parsed.get("name")
    arguments = parsed.get("arguments")
    fn = parsed.get("function")
    if isinstance(fn, dict):
        tool = tool or fn.get("name")
        arguments = arguments if arguments is not None else fn.get("arguments")
    return tool, arguments


def parse_plan(raw: Any, allowed: Sequence[str],
               *, min_confidence: Optional[float] = None) -> Optional[ToolPlan]:
    """把模型输出校验成 ``ToolPlan``；任何不合规都返回 ``None``。

    校验顺序：JSON → 工具有名 → 在白名单内 → 置信度达标。
    ``arguments`` 只取 ``goal``，其余字段（含 user_id 之类）直接丢弃。
    """
    parsed = _parse_json(raw)
    if not parsed:
        return None

    tool, arguments = extract_tool_call(parsed)
    name = str(tool or "").strip()
    if not name or name.lower() in ("none", "null", "qa"):
        return None
    if name not in set(allowed):
        logger.warning("function-calling 试点：拒绝目录外工具 %r", name[:60])
        return None

    try:
        confidence = float(parsed.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    threshold = min_confidence if min_confidence is not None else _min_confidence()
    if confidence < threshold:
        logger.info("function-calling 试点：置信度不足（%s < %s），交回规则/本地判定",
                    confidence, threshold)
        return None

    if isinstance(arguments, str):
        arguments = _parse_json(arguments)
    if not isinstance(arguments, dict):
        arguments = {}
    extra = sorted(set(arguments) - {_GOAL_FIELD})
    if extra:
        logger.debug("function-calling 试点：丢弃执行参数 %s", extra)
    goal = str(arguments.get(_GOAL_FIELD) or "").strip()[:_MAX_GOAL_CHARS]

    return ToolPlan(capability=name, goal=goal, confidence=confidence)


def _min_confidence() -> float:
    try:
        from config.settings import settings
        return float(getattr(settings, "FUNCTION_CALLING_MIN_CONFIDENCE", 0.6))
    except Exception:
        return 0.6


def _timeout(caller_timeout: Optional[float] = None) -> float:
    """试点超时：取"配置上限"与"调用方剩余预算"的较小值。

    调用方（语音等）可能只给 2~3s，试点不能把整条请求拖到 6s 以上。
    """
    try:
        from config.settings import settings
        configured = float(getattr(settings, "FUNCTION_CALLING_TIMEOUT", 6))
    except Exception:
        configured = 6.0
    if caller_timeout is None:
        return configured
    try:
        return max(0.5, min(configured, float(caller_timeout)))
    except (TypeError, ValueError):
        return configured


def _default_llm_call(messages: list, timeout: float) -> str:
    """真实模型调用（本地/云端由 ``FUNCTION_CALLING_MODE`` 决定）。

    ``max_retries=0``：试点是增益路径，超时快速失败回退既有判定，
    不能用重试把一次 6s 变成 18s。
    """
    from config.settings import settings
    from llm.router import llm
    return llm.chat(messages, max_retries=0, timeout=timeout,
                    mode=getattr(settings, "FUNCTION_CALLING_MODE", "local"),
                    temperature=0.0)


def plan_tool_call(message: str, *, registry: Any, allowed: Sequence[str],
                   llm_call: Optional[Callable[[list, float], str]] = None,
                   timeout: Optional[float] = None
                   ) -> Optional[ToolPlan]:
    """一次工具选择；未开启或任何异常返回 ``None``（调用方继续既有判定）。

    ``llm_call`` 可注入（测试/离线评估用），签名 ``(messages, timeout) -> str``。
    ``timeout`` 是调用方给的剩余预算，实际超时取它与配置上限的较小值。
    """
    if not pilot_enabled():
        return None
    text = (message or "").strip()
    if not text:
        return None

    started = time.time()
    catalog = build_tool_catalog(registry, allowed)
    if not catalog:
        return None

    try:
        raw = (llm_call or _default_llm_call)(
            _build_messages(text, catalog), _timeout(timeout))
    except Exception as exc:  # 超时/无密钥/网络/额度 —— 一律静默回退
        logger.info("function-calling 试点调用失败，回退规则/本地判定: %s: %s",
                    type(exc).__name__, str(exc)[:150])
        return None

    plan = parse_plan(raw, allowed)
    if plan is None:
        return None
    return ToolPlan(
        capability=plan.capability,
        goal=plan.goal,
        confidence=plan.confidence,
        elapsed_ms=round((time.time() - started) * 1000),
    )
