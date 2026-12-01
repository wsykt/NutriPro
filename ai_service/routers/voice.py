# -*- coding: utf-8 -*-
"""语音意图分析（P3-P3 多模态-语音；P0 升级为能力清单版）。

分工（用户指定，也是本项目的成本最优解）：
- **浏览器 Web Speech API** 负责"听得准"（STT，免费、离线友好）；
- **本地 Ollama（qwen2.5-7b）** 负责"听懂意图 + 选出能力"；
- **云端主链路** 负责最终回答（复杂生成才值得花钱）。

P0 升级（能力清单版）
--------------------
改造前：prompt 只让模型在 6 类**对话行为**里选，模型不知道系统有什么能力，
识别结果也只用于前端提示条，形同空转。
改造后：把 ``agent.registry`` 的真实能力清单喂进 prompt，模型输出
``capability``（diet/exercise/weekly/nutrition/food_recommend/none）——
与聊天侧能力路由（``agent/dispatcher``）同源同口径：
语音说"帮我订这周的午饭"识别为 diet，用户确认发送后，聊天侧同样
判定为 diet 并执行，前端提示"将执行：膳食计划"不再是空话。

降级不变：本地不可用/解析失败 → 原样透传（capability=none，local=false），
用户拿原始转写文本也能继续提问，功能不中断。
"""

import logging

from fastapi import APIRouter

from llm.router import llm
from services.async_task_service import run_in_thread
from utils.response_utils import error_response, success_response

router = APIRouter()
logger = logging.getLogger(__name__)

# 本地意图分析超时（秒）。热态 7B 只要 2~4s；冷加载可达 1 分钟+，
# 超时后直接降级透传，绝不让用户对着麦克风等模型加载。
_VOICE_INTENT_TIMEOUT = 25
_MAX_TRANSCRIPT = 500

_VALID_INTENTS = {"咨询", "订计划", "查记录", "反馈", "闲聊", "其他"}

_PROMPT_CACHE = None


def _manifest_lines() -> str:
    """可调度能力清单（与 agent.dispatcher.DISPATCHABLE 同源）。"""
    try:
        from agent.dispatcher import DISPATCHABLE
        from agent.registry import get_registry
        reg = get_registry()
        lines = []
        for spec in reg.all():
            if spec.name in DISPATCHABLE:
                sc = "、".join(spec.scenarios) if spec.scenarios else "-"
                lines.append(f"- {spec.name}：{spec.description}（适用：{sc}）")
        if lines:
            return "\n".join(lines)
    except Exception:  # pragma: no cover - 注册表故障用静态兜底清单
        logger.debug("能力清单注册表读取失败，用静态兜底清单")
        pass
    return ("- diet：生成个性化食谱（一日/一周）\n"
            "- exercise：按人群与目标给出运动建议\n"
            "- weekly：生成周报\n"
            "- nutrition：分析当日营养摄入\n"
            "- food_recommend：依据现有食材推荐菜谱")


def intent_prompt() -> str:
    """意图分析 prompt（懒构建 + 缓存：清单来自注册表，启动后不再变）。"""
    global _PROMPT_CACHE
    if _PROMPT_CACHE is None:
        _PROMPT_CACHE = (
            "你是健康助手的前置语音意图分析器。用户用语音说了一句话（已转写为文本）。\n"
            "请判断：① 是否需要调用系统功能；② 归一化问题。"
            "**只输出一个 JSON**（不要代码块、不要解释、不要多余文字）：\n\n"
            '{"capability": "功能名或 none", "intent": "咨询|订计划|查记录|反馈|闲聊|其他", '
            '"slots": {"主题": "", "时间范围": ""}, "normalized_query": "改写后直接用于提问的问题"}\n\n'
            "【可用功能】（capability 只能从这里选，或填 none）\n"
            f"{_manifest_lines()}\n\n"
            "规则：\n"
            "- 用户明确要\"做事\"（制定/安排/生成计划、食谱、建议、周报、分析）→ 选最匹配功能；"
            "问知识、问能不能、闲聊、陈述记录 → capability 填 none；\n"
            "- intent 保留对话行为分类：涉及制定/安排计划 → \"订计划\"；问知识要建议 → \"咨询\"；"
            "问自己的记录数据 → \"查记录\"；只打招呼/寒暄 → \"闲聊\"；其余 → \"其他\"；\n"
            "- normalized_query 保留全部关键信息（食物名/人群/数量/时间），"
            "去掉口语语气词（嗯、那个、帮我看看这种）；\n"
            "- 转写文本可能含谐音错字，按最可能的健康语境纠正（如\"血糖\"写成\"雪糖\"要纠正回血糖）；\n"
            "- 拿不准 capability → none（宁走普通问答，不做错事）。"
        )
    return _PROMPT_CACHE


@router.post("/api/v1/voice/intent")
async def voice_intent(data: dict):
    """转写文本 → 结构化意图 + 能力选择（本地大模型）。

    请求体::

        {"transcript": "帮我订一下这周的午饭"}

    返回::

        {"capability": "diet", "intent": "订计划", "slots": {...},
         "normalized_query": "安排本周午餐", "local": true}

    本地模型不可用/解析失败时**不报错**：降级为原样透传
    （capability=none，normalized_query=原始转写，local=false），前端流程不中断。
    """
    transcript = str(data.get("transcript") or "").strip()
    if not transcript:
        return error_response(message="缺少 transcript 参数", code=400, detail="MISSING_TRANSCRIPT")
    transcript = transcript[:_MAX_TRANSCRIPT]

    fallback = {
        "capability": "none", "intent": "其他", "slots": {},
        "normalized_query": transcript, "local": False,
    }
    try:
        raw = await run_in_thread(
            llm.chat,
            [{"role": "system", "content": intent_prompt()},
             {"role": "user", "content": transcript}],
            max_retries=0,
            timeout=_VOICE_INTENT_TIMEOUT,
            mode="local",
            temperature=0.1,
        )
        parsed = llm.safe_parse_json(raw) if raw else {}
        if not isinstance(parsed, dict):
            parsed = {}
        normalized = str(parsed.get("normalized_query") or "").strip()
        if not normalized:
            # 解析出 JSON 但缺关键字段 → 透传原文（比拿残缺结果去提问安全）
            logger.debug("语音意图缺少 normalized_query，降级透传")
            return success_response(data=fallback)
        intent = str(parsed.get("intent") or "").strip()
        slots = parsed.get("slots")
        # 能力校验：只接受调度子集内的名字，越界一律按 none（不硬猜）
        capability = str(parsed.get("capability") or "none").strip()
        try:
            from agent.dispatcher import DISPATCHABLE
            if capability not in DISPATCHABLE:
                capability = "none"
        except Exception:
            logger.debug("语音意图结构化失败，按 none 处理")
            capability = "none"
        return success_response(data={
            "capability": capability,
            "intent": intent if intent in _VALID_INTENTS else "其他",
            "slots": slots if isinstance(slots, dict) else {},
            "normalized_query": normalized[:200],
            "local": True,
        })
    except Exception as e:
        # 降级：本地不可用不阻断 —— 用户拿原文本也能提问
        logger.info("语音意图本地分析不可用，降级透传: %s: %s",
                    type(e).__name__, str(e)[:150])
        return success_response(data=fallback)
