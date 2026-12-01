"""聊天与营养分析类 API 路由

由原 main.py 拆分而来，对应以下业务域：
- 聊天交互（/api/v1/chat）
- SSE 流式对话（/api/v1/chat/stream，含 _sse_event / _chunk_sse_text 辅助函数）
- NLU 饮食描述解析（/api/v1/meal/parse）
- 知识库检索（/api/v1/retrieve）
- Agent 调用路由（nutrition/analyze、food/audit、voice/parse、weekly-summary、
  article/generate、diet/plan、reflection、health/reflection）
- 食材菜谱推荐（/api/v1/food/recommend）
- 运动建议（/api/v1/exercise/advice）
"""

import asyncio
import json
import re
import time
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from utils.log_config import get_logger

# 全局编排器
from agent.orchestrator import orchestrator
from context.profile import crowd_of

# 统一检索服务入口（消除对 vector.retriever 的直接依赖）
from services.retrieval_service import retrieve_knowledge
from services.scenario_identity import is_obesity_meals_record
from services import retrieval_contract as rc

# 统一响应包装
from utils.response_utils import success_response, error_response

# 护栏统一出口：所有对外返回的 AI 内容（含透传分支）都必须经过它
from guardrails import guard_output

# 降级可见性：透传/流式分支不属于 mode_router，需各自声明实际路由，
# 否则这些路径的请求在 trace 里 route 为空，"降级率"统计会漏掉它们。
from observability import note_route, current_trace_id

# 异步任务服务：长任务线程池卸载
from services.async_task_service import run_in_thread

# 配置与 LLM 单例（透传通道使用）
from config.settings import settings
from llm.router import llm

router = APIRouter()


# ============================================================
# P3-P3 多模态：图片 → 云端视觉理解（deepseek-flash）
# ============================================================

_VISION_PROMPT = (
    "你是食物与健康图片识别专家。请客观描述这张图片中与健康相关的内容：\n"
    "1) 食物/餐食照片：识别菜品名称、主要食材、大致份量、烹调方式（如可判断）；\n"
    "2) 体检报告/化验单：读出关键指标名称与数值；\n"
    "3) 其他图片：只描述与健康相关的主要信息。\n"
    "要求：只做客观识别，不给建议（后续由健康顾问结合用户情况回答）；"
    "不确定的内容明确写「不确定」，禁止编造。输出 150 字以内中文要点。"
)


def _extract_capability_hint(data: dict) -> Optional[dict]:
    """取出并校验语音预览承诺的能力（P3-P3 语音贯通）。

    前端在语音预览条点"发送"时把 ``/api/v1/voice/intent`` 的结果原样带回：
    ``{"capability": "diet", "slots": {"主题": "...", "时间范围": "..."}}``。
    这里只做**低成本校验**（越界/非 dict 直接丢弃）—— 真正的采纳与否
    由 ``orchestrator._try_capability`` 的规则闸门裁决。
    """
    raw = data.get("capability_hint")
    if not isinstance(raw, dict):
        return None
    cap = str(raw.get("capability") or "").strip()
    if not cap or cap == "none":
        return None
    hint = {"capability": cap}
    # ``force``：用户**显式**选择了产出形态（如「换个形式：食谱」）。
    # 与语音预览的 hint 不同，显式选择是用户意志，不该被规则闸门否决。
    if raw.get("force"):
        hint["force"] = True
    slots = raw.get("slots")
    if isinstance(slots, dict) and slots:
        # 只留字符串标量，别把整个模型输出透传给下游
        hint["slots"] = {str(k)[:20]: str(v)[:60]
                         for k, v in slots.items() if v not in (None, "")}
    goal = str(raw.get("goal") or raw.get("normalized_query") or "").strip()
    if goal:
        hint["goal"] = goal[:100]
    return hint


async def _augment_with_vision(message: str, images: list) -> tuple:
    """图片 → 视觉理解 → 并入问题文本（P3-P3 多模态入口）。

    设计：视觉模型**只做识别、不做建议** —— 建议仍走主链路，
    知识库检索 / 护栏 / trace / 飞轮一条不缺席（这是"多模态"与
    "直接换一个多模态模型答一切"的关键区别）。

    识别失败**不阻断**：退回纯文本问题并在 trace 留痕（vision_used=0）。
    返回 (增强后的问题, meta 或 None)。
    """
    if not images:
        return message, None
    import time as _time
    t0 = _time.time()
    try:
        desc = await run_in_thread(llm.vision, list(images), _VISION_PROMPT)
        elapsed_ms = round((_time.time() - t0) * 1000)
        try:
            from observability import add_trace_fields
            add_trace_fields(vision_used=1 if (desc and desc.strip()) else 0,
                             vision_ms=elapsed_ms)
        except Exception:
            pass  # 观测不得影响主链路
        if desc and desc.strip():
            merged = (
                "【图片识别结果（视觉模型自动生成，仅供参考，请结合用户问题作答）】\n"
                f"{desc.strip()}\n\n{message}"
            )
            return merged, {"used": True, "chars": len(desc), "ms": elapsed_ms}
        return message, {"used": False, "reason": "empty_result", "ms": elapsed_ms}
    except Exception as e:
        get_logger("vision").warning(
            f"图片识别失败，按纯文本继续: {type(e).__name__}: {str(e)[:200]}")
        try:
            from observability import add_trace_fields
            add_trace_fields(vision_used=0, vision_ms=round((_time.time() - t0) * 1000))
        except Exception:
            pass
        return message, {"used": False, "reason": f"{type(e).__name__}: {str(e)[:150]}"}


# ============================================================
# P3-P1 多轮任务闭环：任务卡挂载
# ============================================================

def _attach_task_card(result: dict, *, user_id, message: str) -> dict:
    """识别多轮任务意图，把任务卡挂到本轮结果 ``result["task_card"]``。

    - 建卡（"订本周降糖饮食计划"）→ 卡片带回 done/响应体，前端渲染；
    - 改卡（"周二换蒸鱼"）→ 卡片版本 +1，并走 P3-P0 回滚门留版本；
    - 取消（"取消"）→ 卡片置终态。

    挂载失败**绝不打断对话**（任务功能是增益，不是依赖）。
    Java 层对 done 事件只做黑名单剥离（timing/route/tokens 等），
    ``task_card`` 属未知字段，自然透传到前端。
    """
    try:
        from agent.planner import handle_turn
        card = handle_turn(
            user_id=user_id,
            conversation_id=str(result.get("conversation_id") or ""),
            message=message,
            answer=str(result.get("response") or ""),
        )
        if card:
            result["task_card"] = card
    except Exception as e:  # 观测/任务功能不得影响主链路
        get_logger("task_card").debug(f"任务卡挂载跳过: {e}")
    return result


def _attach_write_proposal(result: dict, *, message: str) -> dict:
    """识别写回意图，把提议卡挂到本轮结果 ``result["write_proposal"]``（F-6）。

    第一段（提议）："帮我记一下今天跑步30分钟" → 提议卡（含连接器名与参数），
    用户点确认后前端才调 ``/api/v1/connector/write/confirm`` 落库 ——
    提议与执行之间隔着一次点击，AI 不能自己写。

    挂载失败绝不打断对话（写回功能是增益）。
    """
    try:
        from agent.write_intent import detect_write_intent
        proposal = detect_write_intent(message)
        if proposal:
            result["write_proposal"] = proposal
    except Exception as e:  # 观测/写回提议不得影响主链路
        get_logger("write_proposal").debug(f"写回提议挂载跳过: {e}")
    return result


# ============================================================
# P2 长期记忆：对话沉淀（偏好/禁忌/习惯/目标）
# ============================================================

def _ingest_memory(*, user_id, message: str, conversation_id: str = "",
                   turn_seq=None, run_id: str = "",
                   trace_id: str = "") -> None:
    """P1：抽取只落 pending 候选，用户确认后才进入记忆事实。

    - ``MEMORY_AUTO_WRITE`` 关闭（默认）：候选写 ``memory_candidates``
      （不写 ``memories``），``memory_extracted`` 恒为 0；
    - 打开：恢复旧行为（``extract_and_store`` 直接落已确认记忆），
      ``memory_extracted`` 记录实际新增条数；
    - 来源字段随候选/记忆落库，回答"这条记忆来自哪次对话/哪一轮"；
    - ``MEMORY_AUTO_CONSOLIDATE`` 关闭（默认）：归并只做 dry-run 统计。

    ``message`` 必须是**用户原话**（不含引用历史/视觉描述），否则会把旧内容
    重复抽成新记忆。任何异常都不打断对话（记忆是增益，不是依赖）。
    """
    auto_write = bool(getattr(settings, "MEMORY_AUTO_WRITE", False))
    proposed_items = []
    extracted = 0
    stored = 0
    try:
        from memory.extractor import extract
        proposed_items = extract(message)
    except Exception as e:
        get_logger("memory").debug(f"记忆候选抽取跳过: {e}")
    if auto_write and proposed_items:
        try:
            from memory.extractor import extract_and_store
            extracted = extract_and_store(message, user_id=user_id)
        except Exception as e:
            get_logger("memory").debug(f"记忆抽取跳过: {e}")
    elif proposed_items:
        try:
            from memory import store as _memory_store
            stored = _memory_store.memory_store.add_candidates(
                user_id, proposed_items, source="chat_statement",
                source_text=str(message or "").strip()[:120],
                origin_conversation_id=conversation_id,
                origin_turn_seq=turn_seq, origin_run_id=run_id,
                origin_trace_id=trace_id)
        except Exception as e:
            get_logger("memory").debug(f"记忆候选落库跳过: {e}")
    try:
        from observability import add_trace_fields
        add_trace_fields(
            memory_extracted=extracted,
            memory_pending_proposed=(0 if auto_write else len(proposed_items)),
            memory_candidates_stored=stored)
    except Exception:
        get_logger("memory").debug("记忆 trace 留痕失败（不影响对话）")
    _consolidate_memory(user_id)


def _consolidate_memory(user_id) -> None:
    """惰性归并：开关关闭时只做 dry-run 统计（零写入），打开才真正合并。"""
    try:
        from memory.consolidation import dry_run, maybe_consolidate
        if not bool(getattr(settings, "MEMORY_AUTO_CONSOLIDATE", False)):
            stats = dry_run(user_id)
            get_logger("memory").debug(f"记忆归并 dry-run: {stats}")
            return
        stats = maybe_consolidate(user_id)
        if stats and stats.get("clusters_merged"):
            from observability import add_trace_fields
            add_trace_fields(memory_consolidated=stats.get("clusters_merged"))
    except Exception as e:
        get_logger("memory").debug(f"记忆归并跳过: {e}")




def _done_event(result: dict) -> str:
    """统一的 done 事件出口。

    降级状态必须随 done 一起到前端 —— 流式路径没有 HTTP body 可看，
    done 是唯一能携带结构化状态的时刻。三处 yield 都走这里，
    避免"改了其中两处、漏了第三处"。
    """
    try:
        if isinstance(result, dict):
            result["execution"] = _execution_state()
            _trace_pipeline_meta(result)
    except Exception:
        pass
    return _sse_event("done", result)


def _execution_state() -> dict:
    """本次回答的执行状态（结构化，供前端与历史展示）。

    为什么要有这个字段：降级时正文里已经带了"⚠️ …已切换至本地知识库回答"的提示，
    但那是**文本**，前端只能整段展示，没法据此改变 UI（比如把"个性化分析"区块置灰）。
    而且历史里重新打开时，只能靠人眼从正文里找那句话。

    契约（Python→Java→前端统一）：
        {"mode": "normal" | "rule_fallback",
         "degraded": bool,
         "reason_code": "" | "MODEL_UNAVAILABLE" | "MODEL_TIMEOUT"}

    数据来源是 trace 的 `local_llm_degraded` 标记 —— 它是本进程内的请求级字段，
    不读日志、不猜，直接从观测层取。
    """
    degraded = False
    try:
        from observability import current_fields
        fields = current_fields() or {}
        degraded = bool(fields.get("local_llm_degraded"))
    except Exception:
        degraded = False
    return {
        "mode": "rule_fallback" if degraded else "normal",
        "degraded": degraded,
        "reason_code": "MODEL_UNAVAILABLE" if degraded else "",
    }


def _trace_user_id(user_id) -> None:
    """把 user_id 写进 trace。

    trace schema 早有 user_id 列但**全项目无人写入**（2026-10-15 发现，
    该列恒为 NULL）——排障时查不到"这条回答是给哪个用户的"。
    与 memory_* 字段同口径：失败静默（观测不得影响业务）。
    """
    try:
        if user_id in (None, "", 0):
            return
        from observability import add_trace_fields
        add_trace_fields(user_id=user_id)
    except Exception:
        pass


def _trace_pipeline_meta(result) -> None:
    """把 orchestrator 已算好的分段耗时/路由写进 trace。

    问题背景（2026-11-14）：``timing_breakdown`` 早就算出来了（检索/模型/校验/
    总耗时），但只放在响应体里 —— trace 表只有一个 ``elapsed_ms``，
    "这次为什么慢"仍然只能靠猜。这里做一次字段映射，不改业务流程。

    口径说明：
      - ``retrieval_ms`` ← timing_breakdown.retrieval_ms（检索）
      - ``model_ms``     ← llm_ms；真流式路径只有 stream_ms（模型直出）
      - ``persist_ms``   ← conversation store 写入时累加（另一个收口点）
      - ``pipeline_ms``  ← total_ms（业务链路总耗时，不含 HTTP 排队）
    """
    try:
        if not isinstance(result, dict):
            return
        tb = result.get("timing_breakdown") or {}
        fields = {}
        route = result.get("route")
        if route:
            fields["route"] = route
        provider = result.get("provider")
        if provider:
            fields["provider"] = provider
        mode = result.get("mode")
        if mode:
            fields["mode"] = mode
        if tb.get("retrieval_ms") is not None:
            fields["retrieval_ms"] = tb["retrieval_ms"]
        model_ms = tb.get("llm_ms")
        if model_ms is None:
            model_ms = tb.get("stream_ms")
        if model_ms is not None:
            fields["model_ms"] = model_ms
        if tb.get("validation_ms") is not None:
            fields["validation_ms"] = tb["validation_ms"]
        if tb.get("total_ms") is not None:
            fields["pipeline_ms"] = tb["total_ms"]
        from observability import add_trace_fields
        add_trace_fields(**fields)
    except Exception:  # pragma: no cover - 观测不得影响业务
        pass


# ============================================================
# 回答存档 + 标号 + 多分支（07 §5，2026-10-16 接线）
# ============================================================

def _archive_capability_goal(result: dict) -> tuple:
    """从 orchestrator 返回结构里抽取 capability / goal（最佳努力，缺则空串）。"""
    meta = result.get("meta") or {}
    cap = str(meta.get("capability") or "")
    if not cap:
        route = str(result.get("route") or "")
        if route.startswith("capability_"):
            cap = route[len("capability_"):]
    goal = str(meta.get("goal") or "")
    return cap, goal


def _archive_turn(conversation_id: str, user_message: str, assistant_reply: str,
                 *, capability: str = "", goal: str = "",
               execution: dict = None) -> Optional[int]:
    """把本轮 user/assistant 两节点挂进对话树（conversation/turn_store.py）。

    纯增量写入、失败静默（记 debug），**绝不阻断主链路**。设计见
    ``conversation/turn_store.py``：用户轮挂在「上一条回答」之下，回答轮挂在
    刚写入的用户轮之下，形成以回答为节点的树；同一父下出现 ≥2 条支线即分叉。

    返回本轮用户轮的 ``seq``（记忆来源字段 origin_turn_seq 用）；跳过时返回 None。

    跳过条件（不产生噪音存档）：
    - ``conversation_id`` 为空（前端未传会话 id）；
    - 以 ``report_`` 开头（报表专属临时会话，一次性）；
    - ``settings.TURN_ARCHIVE_ENABLED=False``（一键回滚开关）。
    """
    if not conversation_id or conversation_id.startswith("report_"):
        return None
    if not getattr(settings, "TURN_ARCHIVE_ENABLED", True):
        return None
    try:
        from conversation.turn_store import store as _ts
        prev = _ts.list_all(conversation_id)
        parent_user = max((t["seq"] for t in prev), default=0) or None
        user_seq = _ts.append(conversation_id, "user", user_message,
                             parent_seq=parent_user)
        _ts.append(conversation_id, "assistant", assistant_reply,
                   capability=capability, goal=goal, parent_seq=user_seq,
                   execution=execution)
        return user_seq
    except Exception as e:  # 存档失败不得影响对话
        get_logger("chat.archive").debug("对话存档失败（已忽略）: %s", e)
        return None


def _resolve_ref_message(message: str, conversation_id: str, ref_seq) -> tuple:
    """把用户引用的历史回答（#编号）并入待发消息，使 AI 真正「看到」所引内容。

    召回不是装饰：被引用的回答原文会作为上下文块拼到待发消息前，
    模型据此做「基于 #3 调整 / 续写」。

    返回 ``(effective_message, ref_info)``；无有效引用时返回 ``(message, None)``。
    任何异常都视为「无引用」——召回是增益，绝不阻断主链路。
    """
    if not ref_seq or not conversation_id:
        return message, None
    try:
        seq = int(ref_seq)
    except (TypeError, ValueError):
        return message, None
    try:
        from conversation.turn_store import store as _ts
        turn = _ts.get(conversation_id, seq)
    except Exception:
        return message, None
    content = (turn or {}).get("content") or ""
    if not content.strip():
        return message, None
    cap = (turn or {}).get("capability") or ""
    label = f"#{seq}" + (f"({cap})" if cap else "")
    effective = (
        f"【用户引用了历史回答 {label}，内容如下，请基于它作答 / 调整：】\n"
        f"{content.strip()}\n\n"
        f"【用户本次问题】{message}"
    )
    return effective, {"seq": seq, "capability": cap}


# ============================================================
# 聊天交互
# ============================================================

@router.post("/api/v1/chat")
async def chat(data: dict, request: Request):
    message = data.get("message", "")
    # 存档用原始用户消息（不含视觉识别/引用块等增强内容，避免历史面板被噪音污染）
    user_message_raw = message
    user_id = data.get("user_id", 0)
    _trace_user_id(user_id)
    conversation_id = data.get("conversation_id", "")
    # 续写授权：拿别人的 conversation_id 继续对话，等于读到了别人的上下文，
    # 还能往别人会话里追加。所以**入口就要校验**，不能只在"查看历史"时拦。
    # 会话尚未入库（新建）时不拦 —— 那是正常的新会话。
    # 凭证来源：header 优先（避免 token 进 URL/body 日志）
    _anon_token_in = (request.headers.get("X-Anon-Token")
                      or data.get("anon_token") or None)
    _anon_token_out = None
    if conversation_id:
        try:
            from conversation.store import store as _cs
            if _cs.exists(conversation_id):
                _ok, _why = _cs.authorize(conversation_id, user_id, _anon_token_in)
                if not _ok:
                    return error_response(message=_why, code=403,
                                          detail="CONVERSATION_FORBIDDEN")
        except Exception as _e:
            get_logger("chat").warning("会话续写授权检查失败: %s", _e)
            return error_response(message="会话授权检查失败", code=500,
                                  detail="CONVERSATION_AUTH_ERROR")
    else:
        # 匿名新会话：**在这里预创建**，好把凭证随响应下发。
        # 交给 orchestrator 建的话，token 传不出来（它只返回 conversation_id）。
        if not user_id or int(user_id) <= 0:
            try:
                from conversation.store import store as _cs
                conversation_id, _anon_token_out = _cs.create_conversation_ex(0)
            except Exception as _e:
                get_logger("chat").warning("匿名会话预创建失败: %s", _e)
    health_snapshot = data.get("health_snapshot", {})
    # 新增：高性能模式开关（true=直接云端C方案，演示用速度快）
    high_performance = bool(data.get("high_performance", False))

    if not message:
        return error_response(message="缺少 message 参数", code=400, detail="MISSING_MESSAGE")

    # 透传通道：文章母稿等带标记的完整 prompt 直接交 LLM，不经健康咨询管线
    # （qa 管线会用 CLOUD_PROMPTS 重新包装 message，导致标记格式丢失）
    if data.get("_raw_prompt", False):
        _lp = get_logger("raw_prompt")
        # 隐私：不再整段落盘用户 prompt，仅记录长度与摘要
        _lp.info(f"[透传] prompt_len={len(message)}")
        messages = [
            {"role": "system", "content": "你是营养学科普写作专家，严格按用户要求输出文章母稿。必须完整保留并遵循用户给出的全部【#标记#】与格式要求，直接输出正文，不要添加额外说明。"},
            {"role": "user", "content": message},
        ]
        try:
            text = await run_in_thread(
                llm.chat, messages, max_retries=1,
                timeout=settings.LLM_TIMEOUT_HIGH_PERF,
                temperature=0.5,
            )
        except Exception as e:
            return error_response(message=f"LLM 调用失败: {e}", code=502, detail="RAW_PROMPT_LLM_ERROR")
        # 母稿标记完整性诊断：只记长度与缺失标记，不记正文内容
        _logger = get_logger("raw_prompt")
        _missing = [t for t in ("META", "ALL_INTRO", "SUMMARY_FAST", "SUMMARY_DEEP", "SUMMARY_ALL",
                                "COMMON_BEGIN", "COMMON_END", "DEEP_PLUS_BEGIN", "DEEP_PLUS_END",
                                "DEBATE_ZONE_BEGIN", "DEBATE_ZONE_END", "CONCLUDE_FAST",
                                "CONCLUDE_DEEP", "CONCLUDE_ALL") if ("【#%s#】" % t) not in text]
        _logger.info(f"[透传母稿] len={len(text)} missing={_missing}")
        # 护栏统一出口：透传分支此前绕过全部校验，此处必须过同一道门
        guarded = guard_output(
            text,
            func_type="article",
            target_crowd=data.get("crowd_type", "") or (data.get("user_profile") or {}).get("crowd_type", ""),
            source="raw_prompt",
        )
        note_route("raw_prompt")
        return success_response(data={
            "response": guarded.payload,
            "provider": "raw",
            "mode": "raw",
            "route": "raw_prompt",
            "high_performance": False,
            "guardrail": {"decision": guarded.decision, "modified": guarded.modified},
        })
    # 食谱生成透传：后端已携带完整系统提示词+JSON schema（message 内含"请严格按以下JSON格式输出"）。
    # 若走通用 qa 管线，CLOUD_PROMPTS["qa"] 会强制 Markdown 输出（"不要代码块包裹"），
    # 导致模型返回 Markdown 食谱而非 JSON，前端解析失败 → 生成结果为空。
    # 这里直接交 LLM JSON 模式生成（chat_json 自动启用 json_object 约束），保证可被前端解析。
    if data.get("_recipe", False):
        _lr = get_logger("recipe")
        messages = [
            {"role": "system", "content": "你是专业注册营养师。严格按照用户要求的 JSON 结构输出一份完整食谱，只输出合法 JSON，不要包含 markdown 代码块标记、解释文字或任何额外内容。"},
            {"role": "user", "content": message},
        ]
        try:
            recipe_obj = await run_in_thread(
                llm.chat_json, messages, max_retries=2,
                timeout=settings.LLM_TIMEOUT_HIGH_PERF,
            )
        except Exception as e:
            _lr.error(f"食谱JSON生成异常: {e}")
            return error_response(message=f"LLM 调用失败: {e}", code=502, detail="RECIPE_LLM_ERROR")
        if not recipe_obj or not isinstance(recipe_obj, dict):
            _lr.warning("食谱JSON生成返回空对象")
            return error_response(message="食谱生成失败，模型未返回合法 JSON", code=502, detail="RECIPE_INVALID_JSON")
        _lr.info(f"食谱JSON生成成功 keys={list(recipe_obj.keys())} len={len(json.dumps(recipe_obj, ensure_ascii=False))}")
        # 护栏统一出口：食谱透传同样不得绕过校验（此前 _recipe 分支完全裸奔）
        guarded = guard_output(
            recipe_obj,
            func_type="recipe",
            target_crowd=data.get("crowd_type", "") or (data.get("user_profile") or {}).get("crowd_type", ""),
            source="recipe_direct",
            user_id=data.get("user_id") or user_id,
            user_profile=data.get("user_profile") or {},
        )
        if guarded.blocked:
            _lr.warning(f"[护栏拦截] 食谱命中安全红线，已拒绝返回 | {guarded.audit}")
            hc = (guarded.audit or {}).get("hard_constraint") or {}
            if hc.get("reason") in ("violation", "constraint_unavailable"):
                # 硬约束拦截必须把"哪条约束 + 命中哪个食材"原样告诉用户
                return error_response(
                    message=str(guarded.payload),
                    code=422,
                    detail="RECIPE_BLOCKED_BY_HARD_CONSTRAINT",
                )
            return error_response(
                message="食谱内容未通过安全校验，请调整需求后重试",
                code=422,
                detail="RECIPE_BLOCKED_BY_GUARDRAIL",
            )
        note_route("recipe_direct")
        return success_response(data={
            "response": json.dumps(guarded.payload, ensure_ascii=False),
            "provider": "deepseek",
            "mode": "recipe_direct",
            "route": "recipe_direct",
            "high_performance": False,
            "guardrail": {"decision": guarded.decision, "modified": guarded.modified},
        })

    # P3-P3：有图片时先走云端视觉理解，把识别结果并入问题（失败退回纯文本）
    message, vision_meta = await _augment_with_vision(message, data.get("images") or [])
    # 07 §5 多分支回溯：解析用户引用的历史回答（#编号）并入待发消息
    message, ref_info = _resolve_ref_message(message, conversation_id, data.get("ref_seq"))
    if ref_info:
        try:
            from observability import add_trace_fields
            add_trace_fields(ref_seq=ref_info["seq"])
        except Exception:
            pass

    try:
        result = await run_in_thread(
            orchestrator.chat,
            user_id=user_id,
            message=message,
            health_snapshot=health_snapshot,
            conversation_id=conversation_id,
            force_fallback=data.get("_force_fallback", False),
            high_performance=high_performance,
            # P0 能力路由：带图片时关闭（视觉识别文本不适合再做能力判定）
            capability_dispatch=not bool(data.get("images")),
            # P3-P3 语音贯通：语音预览承诺的能力（{"capability","slots","goal"}）
            capability_hint=_extract_capability_hint(data),
        )
    except Exception:
        # 预创建的匿名会话没交付出去（凭证还在这次响应里，用户没拿到）
        # → 删掉，别在库里留一个谁也打不开的孤儿
        if _anon_token_out:
            try:
                from conversation.store import store as _cs
                # 带上本次签发的 token：只有"确实是我建的那个"才删得掉；
                # 是否有内容由 store 查库判断（不信调用方传参）
                _cs.discard_conversation(conversation_id, _anon_token_out)
            except Exception as _e:
                get_logger("chat").warning("清理未交付的匿名会话失败: %s", _e)
        raise
    if vision_meta:
        result["vision"] = vision_meta
    # 场景适用性门禁：明确超范围 → 稳定错误码（不外泄试点证据）
    _gate_meta = (result.get("_meta") or {}).get("scenario_gate") or {}
    if _gate_meta.get("outcome") == "exclude":
        if _anon_token_out:
            try:
                from conversation.store import store as _cs
                _cs.discard_conversation(conversation_id, _anon_token_out)
            except Exception as _e:
                get_logger("chat").warning("清理被门禁排除的匿名会话失败: %s", _e)
        return error_response(
            message=result.get("response") or "该问题超出当前证据适用范围",
            code=422,
            detail=_gate_meta.get("code") or "out_of_scope",
        )
    # P3-P1：多轮任务闭环 —— 识别任务意图并挂任务卡（失败不影响对话）
    result = _attach_task_card(result, user_id=user_id, message=message)
    _attach_write_proposal(result, message=message)
    # 07 §5：回答存档 + 标号 + 多分支（失败不影响对话）
    _cap, _goal = _archive_capability_goal(result)
    # 登录用户的会话是 orchestrator 内部创建的，路由层变量可能还是空 ——
    # 优先用 result 里回填的 conversation_id，否则归档会被"空 id 直接 return"吞掉
    _conv_id = conversation_id or result.get("conversation_id") or ""
    _turn_seq = _archive_turn(
        _conv_id, user_message_raw, result.get("response") or "",
        capability=_cap, goal=_goal, execution=_execution_state())
    # P2 长期记忆：只抽取**用户原话**落 pending 候选（effective message 含
    # 引用历史/视觉描述，用它会把旧内容重复抽成新记忆）。
    _ingest_memory(user_id=user_id, message=user_message_raw,
                   conversation_id=_conv_id, turn_seq=_turn_seq,
                   run_id=str(data.get("run_id") or ""),
                   trace_id=current_trace_id() or "")
    if _anon_token_out:
        # 只在此刻下发一次；后续请求请放 X-Anon-Token header
        result["anon_token"] = _anon_token_out
    # 执行状态：降级回答必须能被前端和历史识别（不只是正文里那句话）
    result["execution"] = _execution_state()
    # 非流式主路径同样要把 route/分段耗时落 trace（原实现只有流式路径做了）
    _trace_pipeline_meta(result)
    return success_response(data=result)


# ============================================================
# SSE 流式对话（阶段一·举措8）
# ============================================================

def _sse_event(event_type: str, payload: dict) -> str:
    """构造单条 SSE 事件（event: 类型 + data: JSON + 空行）

    标准 SSE 格式，前端可通过事件名区分 thinking / delta / done / error。
    """
    data_str = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_type}\ndata: {data_str}\n\n"


def _chunk_sse_text(text: str, max_chunk: int = 30) -> list:
    """将回答文本切分为 SSE 分块（优先按句子边界，兼顾打字机节奏）"""
    if not text:
        return []
    # 按句号/感叹号/问号/换行切分（保留标点）
    parts = re.split(r"(?<=[。！？!?\n])", text)
    chunks = []
    buf = ""
    for p in parts:
        if not p:
            continue
        buf += p
        if len(buf) >= max_chunk or p.endswith("\n"):
            chunks.append(buf)
            buf = ""
    if buf:
        chunks.append(buf)
    return chunks or [text]


_STREAM_SENTINEL = object()


async def _iter_sync_stream(gen):
    """把同步生成器逐项桥接到事件循环（线程池执行 next，避免阻塞）

    LLM 流式生成器每次 next() 会阻塞等待网络分块返回；
    放到线程池执行可保证事件循环持续响应其他请求。

    注意：不能依赖 `except StopIteration` 捕获生成器耗尽——Python 3.7+
    会把线程内（to_thread）抛出的 StopIteration 包装成 RuntimeError，
    因此改用 `next(gen, _STREAM_SENTINEL)` 哨兵默认值来识别流结束。
    """
    while True:
        item = await asyncio.to_thread(next, gen, _STREAM_SENTINEL)
        if item is _STREAM_SENTINEL:
            break
        yield item


@router.post("/api/v1/chat/stream")
async def chat_stream(data: dict, request: Request):
    """SSE 流式对话（打字机效果）

    事件序列：
    - thinking: 立即反馈（"正在检索知识库并生成回答..."），前端展示加载态
    - delta:    回答分块逐段推送（每块 10~30 字）
    - done:     完成，携带完整结果 meta（conversation_id/provider/mode/route/timing）
    - error:    执行失败

    双路径：
    - high_performance=true:  真流式。复用 orchestrator 高性能 QA prompt，直接调用
      LLM 云端流式接口逐字/逐句推送（C_direct 流式版），打字机体验最真实。
    - high_performance=false: 完整业务链路（模板召回/模式路由/校验/存储），
      完成后分块推送实现流式观感，不破坏既有链路，离线演示同样可用。
    """
    _raw_uid = data.get("user_id", 0)
    try:
        user_id = int(_raw_uid)
    except (TypeError, ValueError):
        user_id = _raw_uid   # 外部/测试可能传字符串 id（记忆库不 FK 用户表）
    _trace_user_id(user_id)
    message = data.get("message", "")
    health_snapshot = data.get("health_snapshot", {}) or {}
    conversation_id = data.get("conversation_id", "")
    # 流式续写同样要授权 —— 否则"非流式拦住了、流式还能拿别人的上下文"。
    _anon_token_in = (request.headers.get("X-Anon-Token")
                      or data.get("anon_token") or None)
    _anon_token_out = None
    if conversation_id:
        try:
            from conversation.store import store as _cs
            if _cs.exists(conversation_id):
                _ok, _why = _cs.authorize(conversation_id, user_id, _anon_token_in)
                if not _ok:
                    return error_response(message=_why, code=403,
                                          detail="CONVERSATION_FORBIDDEN")
        except Exception as _e:
            get_logger("chat").warning("流式会话续写授权检查失败: %s", _e)
            return error_response(message="会话授权检查失败", code=500,
                                  detail="CONVERSATION_AUTH_ERROR")
    # 匿名新会话：预创建以便把凭证随 done 事件下发（同非流式）
    if not conversation_id and (not user_id or int(user_id) <= 0):
        try:
            from conversation.store import store as _cs
            conversation_id, _anon_token_out = _cs.create_conversation_ex(0)
        except Exception as _e:
            get_logger("chat").warning("流式匿名会话预创建失败: %s", _e)
    high_performance = bool(data.get("high_performance", False))
    # report 透传：前端把结构化报告数据（基本信息/体重/运动/饮食/issueTable/知识库卡片）
    # 直接通过 _report_context 传过来，不走 orchestrator 的 qa 包装（避免双层 prompt + 重复知识库检索）。
    # 直接用 CLOUD_PROMPTS["report"] 模板拼云端流式，prompt 最短。
    report_ctx = data.get("_report_context") or None

    if not message:
        return error_response(message="缺少 message 参数", code=400, detail="MISSING_MESSAGE")

    async def event_stream():
        yield _sse_event("thinking", {"message": "正在生成"+(report_ctx.get("period_label") if isinstance(report_ctx, dict) else "")+"健康分析报告..."})
        try:
            # P3-P3：有图片时先视觉识别（放在分支前 —— 三条流式路径共用增强后的问题）
            effective_message = message
            vision_meta = None
            _images = data.get("images") or []
            if _images:
                yield _sse_event("thinking", {"message": "正在识别图片内容..."})
                effective_message, vision_meta = await _augment_with_vision(message, _images)
            # 07 §5 多分支回溯：解析用户引用的历史回答（#编号）并入待发消息
            effective_message, ref_info = _resolve_ref_message(
                effective_message, conversation_id, data.get("ref_seq"))
            if ref_info:
                try:
                    from observability import add_trace_fields
                    add_trace_fields(ref_seq=ref_info["seq"])
                except Exception:
                    pass
            # ========== report 专属透传分支：最短 prompt，直接云端 report 模板 ==========
            if isinstance(report_ctx, dict):
                # 经 registry 取模板：report 是云端专有模板（本地小模型不承担长报告），
                # 走 registry 才能让本次使用的 prompt 版本落进 trace。
                from prompts import get_prompt
                tmpl = get_prompt("report", "cloud", user_id=user_id)
                if tmpl:
                    # 1. 取字段（空值兜底）
                    period_label = str(report_ctx.get("period_label") or "本期")
                    report_body = str(report_ctx.get("report_body") or "（数据为空）").strip()
                    kb_snippets = str(report_ctx.get("kb_snippets") or "（无本地知识库参考）").strip()
                    issue_table = str(report_ctx.get("issue_table") or "|（暂无明显营养问题）| - | - | - |").strip()

                    # 2. 与问答/生成共用同一可信上下文装配（docs/204 / T03）：
                    #    四层（用户事实/记忆/推导/缺失）+ 本轮更正 + 冲突留痕，
                    #    避免周报把旧画像当事实、把缺失当 0。
                    try:
                        from services.mode_router import mode_router
                        from context.trust import apply_user_corrections
                        corrected_snapshot, applied = apply_user_corrections(
                            health_snapshot or {}, message)
                        ctx = mode_router._build_trusted_user_context(
                            user_id=user_id,
                            current_message=message,
                            user_profile=(corrected_snapshot or {}).get("profile", {}) or {},
                            health_snapshot=corrected_snapshot or {},
                            applied_corrections=applied,
                        )
                    except Exception:
                        applied = []
                        get_logger("report").debug("周报上下文构造失败，按无上下文继续")
                        ctx = "（无）"
                    # 周报路径也要把本轮明确更正落库（docs/228），否则周报说新值、
                    # 下一轮问答又回到旧值。失败只降级，不影响本次报告。
                    try:
                        from context.profile_persistence import persist_user_corrections
                        persist_user_corrections(
                            user_id, applied, message=message,
                            conversation_id=conversation_id)
                    except Exception:
                        get_logger("report").debug("档案更正落库跳过（不影响报告生成）")

                    # 3. 拼 prompt
                    prompt = tmpl.format(
                        period_label=period_label,
                        user_derived_context=ctx,
                        report_body=report_body,
                        kb_snippets=kb_snippets,
                        issue_table=issue_table,
                    )

                    # 4. 对话记录（同 orchestrator.chat_stream_setup 行为一致）
                    try:
                        conv_id = orchestrator._stage_conversation(
                            user_id, message, conversation_id, health_snapshot,
                        )
                    except Exception:
                        get_logger("report").debug("会话 id 获取失败，用临时 id")
                        conv_id = conversation_id or f"report_{int(time.time())}"

                    # 5. 云端流式
                    start_ts = time.time()
                    messages = [
                        {"role": "system", "content": "你是专业注册营养师与运动医学顾问。严格按用户要求的 Markdown 结构输出报告，不要添加任何额外引导语。"},
                        {"role": "user", "content": prompt},
                    ]
                    gen = llm.chat_stream(
                        messages,
                        timeout=settings.LLM_TIMEOUT_HIGH_PERF,
                    )
                    parts = []
                    async for delta in _iter_sync_stream(gen):
                        if delta:
                            parts.append(delta)
                            yield _sse_event("delta", {"content": delta})
                    full_text = "".join(parts)
                    # 流式的「最后一公里」护栏：token 已推送无法撤回，因此在 done 事件中给出裁决，
                    # 命中红线时用安全话术覆盖全文（落库与回传一致），前端据 guardrail.blocked 替换展示。
                    guarded = guard_output(
                        full_text, func_type="qa", apply_disclaimer=False,
                        target_crowd=crowd_of(health_snapshot),
                        source="C_report_direct_stream",
                        user_id=user_id,
                        user_profile=(health_snapshot or {}).get("profile") or {},
                    )
                    if guarded.blocked:
                        full_text = guarded.payload
                    response_text = orchestrator.finalize_chat_stream(
                        conv_id, full_text, health_snapshot, user_id=user_id)
                    elapsed = round(time.time() - start_ts, 2)
                    result = {
                        "conversation_id": conv_id,
                        **({"anon_token": _anon_token_out} if _anon_token_out else {}),
                        # 降级状态也要随 done 事件到达前端，否则流式路径看不出降级
                        "execution": _execution_state(),
                        "response": response_text,
                        "provider": "deepseek",
                        "mode": "high_performance",
                        "route": "C_report_direct_stream",
                        "high_performance": True,
                        "validation": {"skipped": True, "reason": "report专属真流式"},
                        "guardrail": {"decision": guarded.decision, "blocked": guarded.blocked},
                        "elapsed_seconds": elapsed,
                        "retrieve_info": [],
                        "timing_breakdown": {"stream_ms": round(elapsed * 1000)},
                    }
                    # 周报同样留痕"模型看到了哪些事实/假设/缺失"
                    _trust_meta = orchestrator._context_trust_meta()
                    if _trust_meta:
                        result["context_trust"] = _trust_meta
                    note_route("C_report_direct_stream")
                    yield _done_event(result)
                    return

            if high_performance:
                # ---- 真流式路径（高性能模式）----
                setup = await run_in_thread(
                    orchestrator.chat_stream_setup,
                    user_id=user_id,
                    message=effective_message,
                    health_snapshot=health_snapshot,
                    conversation_id=conversation_id,
                    high_performance=True,
                )
                if isinstance(setup, dict):
                    if _anon_token_out:
                        setup["anon_token"] = _anon_token_out
                    if vision_meta:
                        setup["vision"] = vision_meta
                    note_route(setup["route"])
                    yield _sse_event("delta", {"content": setup["response"]})
                    yield _done_event(setup)
                    return
                if setup is not None:
                    start_ts = time.time()
                    conv_id, gen = setup
                    parts = []
                    async for delta in _iter_sync_stream(gen):
                        if delta:
                            parts.append(delta)
                            yield _sse_event("delta", {"content": delta})
                    full_text = "".join(parts)
                    # 同 report 分支：流式输出的护栏在 done 事件中裁决
                    guarded = guard_output(
                        full_text, func_type="qa", apply_disclaimer=False,
                        target_crowd=crowd_of(health_snapshot),
                        source="C_direct_stream",
                        user_id=user_id,
                        user_profile=(health_snapshot or {}).get("profile") or {},
                    )
                    if guarded.blocked:
                        full_text = guarded.payload
                    response_text = orchestrator.finalize_chat_stream(
                        conv_id, full_text, health_snapshot, user_id=user_id)
                    elapsed = round(time.time() - start_ts, 2)
                    result = {
                        "conversation_id": conv_id,
                        **({"anon_token": _anon_token_out} if _anon_token_out else {}),
                        # 降级状态也要随 done 事件到达前端，否则流式路径看不出降级
                        "execution": _execution_state(),
                        "response": response_text,
                        "provider": "deepseek",
                        "mode": "high_performance",
                        "route": "C_direct_stream",
                        "high_performance": True,
                        "validation": {"skipped": True, "reason": "high_performance真流式"},
                        "guardrail": {"decision": guarded.decision, "blocked": guarded.blocked},
                        "elapsed_seconds": elapsed,
                        "retrieve_info": [],
                        "timing_breakdown": {"stream_ms": round(elapsed * 1000)},
                    }
                    if vision_meta:
                        result["vision"] = vision_meta
                    # P3-P1：任务卡（高性能流式同样支持多轮任务）
                    result = _attach_task_card(result, user_id=user_id, message=effective_message)
                    # 写回意图只认**用户原话**：effective_message 含历史召回与视觉描述，
                    # 用它检测会把"模型推断的时长"变成写回数据（违反"数据必须用户明说"）
                    _attach_write_proposal(result, message=message)
                    _cap, _goal = _archive_capability_goal(result)
                    _conv_id = conversation_id or result.get("conversation_id") or ""
                    _turn_seq = _archive_turn(
                        _conv_id, message, result.get("response") or "",
                        capability=_cap, goal=_goal,
                        execution=_execution_state())
                    # 记忆只吃用户原话（effective_message 含引用/视觉描述）
                    _ingest_memory(
                        user_id=user_id, message=message,
                        conversation_id=_conv_id, turn_seq=_turn_seq,
                        run_id=str(data.get("run_id") or ""),
                        trace_id=current_trace_id() or "")
                    note_route("C_direct_stream")
                    yield _done_event(result)
                    return

            # ---- 完整业务链路（正常模式 / 流式不可用）----
            result = await run_in_thread(
                orchestrator.chat,
                user_id=user_id,
                message=effective_message,
                health_snapshot=health_snapshot,
                conversation_id=conversation_id,
                force_fallback=data.get("_force_fallback", False),
                high_performance=high_performance,
                # P0 能力路由：带图片时关闭（视觉识别文本不适合再做能力判定）
                capability_dispatch=not bool(_images),
                capability_hint=_extract_capability_hint(data),
            )
            if vision_meta:
                result["vision"] = vision_meta
            # P3-P1：多轮任务闭环 —— 任务卡随 done 事件下发
            result = _attach_task_card(result, user_id=user_id, message=effective_message)
            _attach_write_proposal(result, message=message)  # 只认用户原话（见上方说明）
            _cap, _goal = _archive_capability_goal(result)
            _conv_id = conversation_id or result.get("conversation_id") or ""
            _turn_seq = _archive_turn(
                _conv_id, message, result.get("response") or "",
                capability=_cap, goal=_goal,
                execution=_execution_state())
            # 记忆只吃用户原话（effective_message 含引用/历史/视觉描述）
            _ingest_memory(
                user_id=user_id, message=message,
                conversation_id=_conv_id, turn_seq=_turn_seq,
                run_id=str(data.get("run_id") or ""),
                trace_id=current_trace_id() or "")
            response_text = str(result.get("response", ""))
            # 分块推送（打字机效果），期间事件循环保持响应
            for chunk in _chunk_sse_text(response_text):
                yield _sse_event("delta", {"content": chunk})
                await asyncio.sleep(0.01)
            yield _done_event(result)
        except Exception as e:
            logger = get_logger("chat_stream")
            logger.exception(f"SSE 流式对话失败: {e}")
            # 流内失败时 HTTP 已是 200，若不写这里，trace 会显示"成功"。
            try:
                from observability import add_trace_fields
                add_trace_fields(error=f"{type(e).__name__}: {e}"[:500])
            except Exception:
                pass
            yield _sse_event("error", {"message": str(e)})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============================================================
# NLU 饮食描述解析（语音/OCR/文字→结构化营养数据）
# ============================================================

@router.post("/api/v1/meal/parse")
async def meal_parse(data: dict):
    """将自然语言饮食描述解析为结构化营养数据

    支持:
    - 语音录入结果解析
    - OCR 文本解析
    - 自由文本饮食描述解析

    输入示例:
    {"text": "早餐吃了2个鸡蛋和1碗燕麦，午餐200g鸡胸肉配西兰花"}

    输出: {
        "raw_text": "...",
        "meals": { "早餐": { "foods": [...], "totals": {...} }, ... },
        "daily_totals": {...},
        "warnings": [...]
    }
    """
    text = data.get("text", "")
    meal_type = data.get("meal_type", "")

    if not text:
        return error_response(message="缺少 text 参数", code=400, detail="MISSING_TEXT")

    result = await run_in_thread(orchestrator.parse_meal, text, meal_type)
    return result


# ============================================================
# 知识库检索
# ============================================================

@router.post("/api/v1/retrieve")
async def retrieve(data: dict):
    query = data.get("query", "")
    top_k = data.get("top_k", 3)
    target_crowd = data.get("target_crowd", "")
    doc_level = data.get("doc_level", "")  # document/paragraph/fact 三级检索粒度

    if not query:
        status = rc.STATUS_NOT_ROUTED
        return success_response(
            query=query, results=[], total=0,
            status=status, status_message=rc.status_message(status),
            degraded=True, diagnostics={"status": status, "route_reason": "empty_query"},
        )

    diagnostics = {}
    hits = await run_in_thread(
        retrieve_knowledge, query, persona=target_crowd, top_k=top_k,
        doc_level=doc_level, diagnostics=diagnostics,
    )

    # 场景适用性门禁（2026-11-22 补口）。
    #
    # 这个入口此前只有请求体自报的 ``target_crowd``，属"未验证的受众过滤"，
    # 因此对试点证据一律扣留（不问是否真的超范围）。但这会把"确实是成人肥胖
    # 用户、问的确实是三餐搭配"的检索也挡死 —— 健康报告页的按问题检索就是
    # 这条路径，等于试点证据在该入口永远不可用。
    #
    # 现在：Java 侧透传服务端快照 ``health_snapshot.profile`` 时，与问答链路
    # 共用同一套判据（``resolve_population_context`` + ``apply_scenario_gate``），
    # 明确命中放行、不明确澄清扣留、超范围排除；**没有快照则保持原口径**
    # （试点记录一律不下发），绝不因请求体自称是谁而放行。
    snapshot = data.get("health_snapshot") if isinstance(data.get("health_snapshot"), dict) else {}
    profile = snapshot.get("profile") if isinstance(snapshot.get("profile"), dict) else {}
    declared = snapshot.get("declared_scenario") if isinstance(
        snapshot.get("declared_scenario"), dict) else None

    gate_report = None
    if profile or declared:
        try:
            from services.scenario_applicability import (
                apply_scenario_gate,
                resolve_population_context,
            )
            population = resolve_population_context(
                profile=profile, declared_scenario=declared, source="server_snapshot",
            )
            results, gate_report = apply_scenario_gate(
                hits, query=query, population_context=population,
            )
            diagnostics["scenario_gate_source"] = "server_snapshot"
        except Exception as exc:  # 判定不可用 → 退回无快照口径，失败关闭
            get_logger("retrieve_gate").warning(
                "[检索门禁] 判定不可用，按无快照口径扣留试点证据: %s", exc)
            results = [hit for hit in hits if not is_obesity_meals_record(hit)]
            gate_report = None
    else:
        results = [hit for hit in hits if not is_obesity_meals_record(hit)]

    withheld = len(hits) - len(results)
    status = diagnostics.get("status") or (
        rc.STATUS_OK if results else rc.STATUS_NO_MATCHES
    )
    status_message = rc.status_message(status)
    if withheld:
        gate_code = (gate_report or {}).get("code") or "population_context_unclear"
        diagnostics["scenario_gate"] = {
            "withheld_count": withheld,
            "code": gate_code,
        }
        if not results and status in {rc.STATUS_OK, rc.STATUS_NO_MATCHES}:
            status = rc.STATUS_GOVERNANCE_BLOCKED
            if gate_code in ("population_out_of_scope", "out_of_scope_topic"):
                status_message = "检索命中的证据不适用于当前人群或主题"
            else:
                status_message = "检索命中受限证据，当前入口无法确认适用人群"
        diagnostics.update(
            status=status, status_message=status_message,
            kept_hits=len(results), degraded=rc.is_degraded(status),
        )

    # A6（2026-10-15）：检索召回留痕。schema 早有 retrieved_count/retrieved_ids
    # 两列但全项目无人写（死列体检发现）—— 排障"这个问题召回了什么"时
    # 现在可直接查 trace。检索结果层无稳定 id，用「集合:来源」标识
    # （metadata.source 缺省时退化为内容前 24 字；上限 10 条防字段膨胀）。
    try:
        from observability import add_trace_fields
        id_parts = []
        for r in results[:10]:
            meta = r.get("metadata") or {}
            src = meta.get("source") or str(r.get("content", ""))[:24]
            id_parts.append(f"{r.get('_collection', '')}:{src}")
        add_trace_fields(
            retrieved_count=len(results),
            retrieved_ids=",".join(id_parts),
            retrieval_status=status)
    except Exception:
        pass

    return success_response(
        query=query, results=results, total=len(results),
        status=status,
        status_message=status_message,
        degraded=rc.is_degraded(status),
        diagnostics=diagnostics,
    )


# ============================================================
# Agent 调用路由（全部通过编排器）
# ============================================================

@router.post("/api/v1/nutrition/analyze")
async def nutrition_analyze(data: dict):
    user_profile = data.get("user_profile", {})
    daily_nutrition = data.get("daily_nutrition", {})
    daily_exercise = data.get("daily_exercise", {})
    if not user_profile:
        return error_response(message="缺少 user_profile 参数", code=400, detail="MISSING_USER_PROFILE")
    return await run_in_thread(orchestrator.process, "nutrition", user_profile, daily_nutrition, daily_exercise)


@router.post("/api/v1/food/audit")
async def food_audit(data: dict):
    if not data.get("food_name"):
        return error_response(message="缺少 food_name 参数", code=400, detail="MISSING_FOOD_NAME")
    return await run_in_thread(orchestrator.process, "food_audit", data)


@router.post("/api/v1/voice/parse")
async def voice_parse(data: dict):
    text = data.get("text", "")
    if not text:
        return {"items": []}
    return await run_in_thread(orchestrator.process, "voice", text=text)


@router.post("/api/v1/report/weekly-summary")
async def weekly_summary(data: dict):
    user_profile = data.get("user_profile", {})
    weekly_stats = data.get("weekly_stats", {})
    if not user_profile:
        return error_response(message="缺少 user_profile 参数", code=400, detail="MISSING_USER_PROFILE")
    # 周报走 agent 路径（非能力调度），不会触发 _fill_missing_capability_data。
    # Java 侧发过来的 weekly_stats 长期是空 map —— 不在这里补，AI 就只能拿着
    # "用户信息 + 空统计" 编一份周报，而接口照常返回 200。
    user_id = data.get("user_id") or 0
    if user_id:
        weekly_stats = orchestrator.fill_weekly_stats(int(user_id), weekly_stats)
    return await run_in_thread(orchestrator.process, "weekly", user_profile, weekly_stats,
                               user_id=int(user_id))


@router.post("/api/v1/article/generate")
async def article_generate(data: dict):
    topic = data.get("topic", "")
    target_crowd = data.get("target_crowd", "")
    if not topic:
        return error_response(message="缺少 topic 参数", code=400, detail="MISSING_TOPIC")

    # 与母稿入口同一道人群门禁：这个单篇入口同样不允许"普遍成人参数 + 孕妇题目"。
    from services.article_audience_scope import (
        ArticleAudienceError,
        check_before_writing,
        diagnostics as audience_diagnostics,
    )
    try:
        check_before_writing(target_crowd, topic, stage="http_article_generate")
    except ArticleAudienceError as exc:
        decision = exc.decision_obj
        return error_response(
            message=decision.message,
            code=409 if decision.decision == "conflict" else 400,
            detail=decision.code,
            extra={"audience": audience_diagnostics(decision, topic)},
        )
    return await run_in_thread(orchestrator.process, "article", topic, target_crowd)


# ============================================================
# 科普文章母稿（B方案：本地Ollama框架 → 云端API外扩 → 本地格式校验）
# ============================================================

def _generate_mother_draft_v32(topic, group, persona, keywords, food_ids=None):
    """B方案双模型流水线（pipeline_v32）：Stage1 本地Ollama出框架 → Stage2 DeepSeek外扩 → Stage3 本地格式校验，
    外加五道质量闸门（知识库预处理/主题过滤/PMID校验/截断检测/引用自检）。
    """
    try:
        from pipeline_v32 import run_pipeline
        options = {}
        if food_ids:
            from services.food_evidence import fetch_catalog_dataset
            options['food_dataset'] = fetch_catalog_dataset(food_ids)
        result = run_pipeline(group, persona, topic, keywords or [], **options)
        if not result:
            return {"error": "流水线未返回结果（Stage 1 本地框架生成失败）"}
        article = (result.get("article") or "").strip()
        if not article:
            return {"error": "流水线返回空母稿"}
        return {
            "article": article,
            "validation": result.get("validation"),
            "tracker": result.get("tracker"),
            "output_file": result.get("output_file"),
            "food_dataset": options.get('food_dataset'),
            "pipeline_version": result.get('pipeline_version'),
            "checkpoint_id": result.get("checkpoint_id"),
            "input_sha256": result.get("input_sha256"),
            "retrieval_report": result.get("retrieval_report"),
            "article_topic_report": result.get("article_topic_report"),
            "evidence_pack_report": result.get("evidence_pack_report"),
            "evidence_gate_report": result.get("evidence_gate_report"),
            "claim_ledger": result.get("claim_ledger"),
            "claim_review": result.get("claim_review"),
            "medical_interpretation_review": result.get("medical_interpretation_review"),
            "paragraph_claim_report": result.get("paragraph_claim_report"),
            "article_plan": result.get("article_plan"),
            "plan_report": result.get("plan_report"),
            "generation_strategy": result.get("generation_strategy"),
            "scope_report": result.get("scope_report"),
            "chart_normalization_report": result.get("chart_normalization_report"),
        }
    except Exception as e:
        return {"error": "流水线异常: %s" % e, "retrieval_report": getattr(e,"retrieval_report",None),
                "checkpoint_id": getattr(e,"checkpoint_id",None)}


@router.post("/api/v1/articles/mother-draft")
async def article_mother_draft(data: dict, request: Request):
    """科普文章母稿生成（B方案）：本地出框架 → 云端外扩 → 本地校验。

    Body: {topic 必填, target_crowd/group 二选一(默认普通人), persona, keywords[]}
    keywords 为 PubMed 检索关键词列表，缺省按人群默认映射。
    """
    if not isinstance(data.get("topic"), str) or not data["topic"].strip():
        return error_response(message="topic须为非空文本", code=400, detail="INVALID_TOPIC")
    topic = data["topic"].strip()
    for field in ("target_crowd", "group", "persona"):
        if data.get(field) is not None and not isinstance(data[field], str):
            return error_response(message="人群参数须为文本", code=400, detail="INVALID_AUDIENCE")
    group = (data.get("target_crowd") or data.get("group") or data.get("persona") or "").strip()
    persona = (data.get("persona") or group).strip()
    keywords = data.get("keywords") if data.get("keywords") is not None else data.get("pubmed_keywords")
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split(",") if k.strip()]
    elif keywords is not None:
        if not isinstance(keywords, list) or any(not isinstance(k, str) for k in keywords):
            return error_response(message="keywords须为文本列表或逗号分隔文本", code=400, detail="INVALID_KEYWORDS")
        keywords = [k.strip() for k in keywords if k.strip()]

    food_ids = data.get('food_ids')
    if food_ids is not None and (not isinstance(food_ids, list) or len(food_ids) > 12
            or any(type(value) is not int or value <= 0 for value in food_ids)):
        return error_response(message="food_ids 需为最多12个正整数ID", code=400, detail="INVALID_FOOD_IDS")

    # 写作前人群门禁（docs/310 阶段 A）：冲突与"需要澄清"都在建任务、检索、
    # 调模型之前返回，因此不会留下半成品任务行，也不会产生模型计费。
    from services.article_audience_scope import (
        ArticleAudienceError,
        check_before_writing,
        diagnostics as audience_diagnostics,
    )
    try:
        check_before_writing(group, topic, persona=persona, stage="http_mother_draft")
    except ArticleAudienceError as exc:
        decision = exc.decision_obj
        return error_response(
            message=decision.message,
            code=409 if decision.decision == "conflict" else 400,
            detail=decision.code,
            extra={"audience": audience_diagnostics(decision, topic)},
        )
    # 长任务统一入口：task_id 由调用方（Java generationId）提供。
    # 给了 task_id 才能做到"重试回放已有结果 / 并发不重复生成 / 重启后可查询"；
    # 老调用方没给时生成一个服务端 task_id，至少保证本次执行有持久记录。
    task_id = str(data.get("task_id") or data.get("generation_id") or "").strip()
    if not task_id:
        import uuid
        task_id = f"md-{uuid.uuid4().hex}"

    # 文章归属（可选）：Java 注入 X-Article-Id 后，任务行会带上 article_id，
    # 后续查询/取消必须用同一个 scope，防止拿别人的 task_id 读结果。
    article_id = None
    raw_article = (request.headers.get("X-Article-Id") or "").strip()
    if raw_article:
        try:
            parsed = int(raw_article)
        except (TypeError, ValueError):
            parsed = 0
        article_id = parsed if parsed > 0 else None

    # 与 /tasks 入口保持一致：隔离前把 Java 透传的 traceId 写入任务底账。
    # 少了这一步，Java 产物 trace_id 与 Python task.trace_id 是两串无关的 ID，
    # 补偿回放时也对不上（docs/215 R04）。
    trace_id = (request.headers.get("X-Trace-Id")
                or request.headers.get("X-Trace-ID") or "").strip() or None

    import functools

    from services.async_task_service import TaskQueueFullError, TaskQueueTimeoutError
    from services.generation_tasks import (
        GenerationFailed,
        TaskAlreadyRunning,
        TaskCancelled,
        TaskExecutionTimeout,
        TaskInputConflict,
        TaskResultMissing,
        get_generation_task_service,
    )

    try:
        outcome = await asyncio.get_running_loop().run_in_executor(
            None,
            functools.partial(
                get_generation_task_service().run_mother_draft,
                task_id,
                topic=topic,
                group=group,
                persona=persona,
                keywords=keywords or [],
                food_ids=food_ids or [],
                trace_id=trace_id,
                article_id=article_id,
            ),
        )
    except TaskAlreadyRunning as exc:
        return error_response(message=str(exc), code=409, detail="TASK_ALREADY_RUNNING")
    except TaskInputConflict as exc:
        return error_response(message=str(exc), code=409, detail="TASK_INPUT_CONFLICT")
    except TaskCancelled as exc:
        return error_response(message=str(exc), code=409, detail="CANCELLED")
    except TaskExecutionTimeout as exc:
        return error_response(message=str(exc), code=504, detail="EXECUTION_TIMEOUT")
    except TaskResultMissing as exc:
        return error_response(message=str(exc), code=502, detail="RESULT_MISSING")
    except TaskQueueFullError as exc:
        return error_response(message=str(exc), code=503, detail="AI_QUEUE_FULL")
    except TaskQueueTimeoutError as exc:
        return error_response(message=str(exc), code=503, detail="AI_QUEUE_TIMEOUT")
    except GenerationFailed as exc:
        response = error_response(message=str(exc), code=502, detail=exc.code)
        extras = {k: exc.payload.get(k) for k in
                  ("retrieval_report", "checkpoint_id") if exc.payload.get(k) is not None}
        if extras:
            payload = json.loads(response.body)
            payload.update(extras)
            return type(response)(status_code=502, content=payload)
        return response
    except Exception as exc:  # noqa: BLE001
        return error_response(message="流水线异常: %s" % exc, code=502,
                              detail="MOTHER_DRAFT_PIPELINE_ERROR")

    result = outcome["result"]

    tracker = result.get("tracker") or {}
    data = {
        "response": result["article"],
        "provider": "pipeline_v32",
        "mode": "B方案（证据计划→单次成稿→确定性校验）" if result.get("generation_strategy")=="evidence_plan_then_single_draft" else "B方案（本地框架→云端外扩→本地校验）",
        "route": "pipeline_v32",
        "validation": result.get("validation"),
        "food_dataset": result.get('food_dataset'),
        "pipeline_version": result.get('pipeline_version'),
        "checkpoint_id": result.get("checkpoint_id"),
        "input_sha256": result.get("input_sha256"),
        "retrieval_report": result.get("retrieval_report"),
        "article_topic_report": result.get("article_topic_report"),
        "evidence_pack_report": result.get("evidence_pack_report"),
        "evidence_gate_report": result.get("evidence_gate_report"),
        "claim_ledger": result.get("claim_ledger"),
        "claim_review": result.get("claim_review"),
        "medical_interpretation_review": result.get("medical_interpretation_review"),
        "paragraph_claim_report": result.get("paragraph_claim_report"),
        "article_plan": result.get("article_plan"),
        "plan_report": result.get("plan_report"),
        "generation_strategy": result.get("generation_strategy"),
        "scope_report": result.get("scope_report"),
        "chart_normalization_report": result.get("chart_normalization_report"),
    }
    # B方案双模型流水线的 token 明细（区分本地 Ollama 框架/校验 与 云端 DeepSeek 扩写）
    data["tokens"] = {
        "local": {
            "total": tracker.get("local_total", 0),
            "input": 0, "output": tracker.get("local_total", 0),
            "calls": tracker.get("local_calls", 0),
            "model": "ollama(qwen2.5-7b)",
        },
        "cloud": {
            "total": tracker.get("cloud_total", 0),
            "input": 0, "output": tracker.get("cloud_total", 0),
            "calls": tracker.get("cloud_calls", 0),
            "cached": 0,
            "model": "deepseek(外扩)",
        },
        "total": tracker.get("total", 0),
        "estimated": True,  # 本地 token 为字符数估算
    }
    return success_response(
        data=data,
        task_id=task_id,
        task_status=outcome.get("status"),
        replayed=bool(outcome.get("replayed")),
        recovered=bool(outcome.get("recovered")),
    )


@router.post("/api/v1/diet/plan")
async def diet_plan(data: dict):
    user_profile = data.get("user_profile", {})
    goal = data.get("goal", "")
    # 新增：高性能模式开关
    high_performance = bool(data.get("high_performance", False))
    if not user_profile:
        return error_response(message="缺少 user_profile 参数", code=400, detail="MISSING_USER_PROFILE")
    return await run_in_thread(
        orchestrator.process,
        "diet", user_profile, goal, high_performance=high_performance,
        today_diet=data.get("today_diet", []),
        today_diet_total=data.get("today_diet_total", {}),
        recent_exercise=data.get("recent_exercise", {}),
        today_body_metrics=data.get("today_body_metrics", {}),
    )


# ⚠️ B7（2026-10-15 盘点）：以下两个 reflection 端点**无前端/Java 客户端**
# （全仓 grep 无调用方），属**内部调试入口** —— 保留是因为排障时可以直接
# 打一次看模型的自我评审输出，但不要在上层接业务，也不要承诺成对外能力。
# 真要产品化时再补鉴权、限流与评测门禁。
@router.post("/api/v1/reflection")
async def reflection(data: dict):
    question = data.get("question", "")
    resp = data.get("response", "")
    rating = data.get("rating", 3)
    reason = data.get("reason", "")
    return await run_in_thread(orchestrator.process, "reflect", question, resp, rating, reason)


@router.post("/api/v1/health/reflection")
async def health_reflection(data: dict):
    user_profile = data.get("user_profile", {})
    health_data = data.get("health_data", {})
    concerns = data.get("concerns", [])
    return await run_in_thread(orchestrator.process, "reflect_health", user_profile, health_data, concerns)


# ============================================================
# 新增：食材菜谱推荐
# ============================================================

@router.post("/api/v1/food/chart-suggest")
async def food_chart_suggest(data: dict):
    """为「每100克食物对比图」推荐候选食物（docs/143）。

    只给"建议"，不替人做决定：返回的是候选列表，前端要人工点选才会进入图表。

    模型只负责"挑哪些食物、为什么"，**数值一律从食物库读** ——
    让模型说营养数字，等于给它一个编造的机会，而编出来的数字会被画进图里。
    """
    from services.chart_food_suggest import suggest_chart_foods, llm_chat, catalog_search

    topic = str(data.get("topic") or "").strip()
    if not topic or len(topic) > 80:
        return error_response(message="topic 必填且不超过80字", code=400, detail="INVALID_TOPIC")
    persona = str(data.get("persona") or "").strip()[:40]
    try:
        limit = int(data.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 12))

    result = await run_in_thread(
        suggest_chart_foods, topic, persona, limit,
        chat=llm_chat, search=catalog_search,
    )
    # 食物库整个连不上时，返回"没有推荐"是误导（食物可能明明存在）。
    # 明确说"依赖不可用"，让调用方稍后重试。
    if (result.get("execution") or {}).get("reason_code") == "CATALOG_UNAVAILABLE":
        return error_response(message="食物库暂时不可用，请稍后重试或手动搜索",
                              code=503, detail="CATALOG_UNAVAILABLE")
    return success_response(data=result)


@router.post("/api/v1/food/recommend")
async def food_recommend(data: dict):
    ingredients = data.get("ingredients", [])
    crowd_type = data.get("crowd_type", "普通人")
    goal = data.get("goal", "健康饮食")
    # 新增：高性能模式开关
    high_performance = bool(data.get("high_performance", False))

    if not ingredients:
        return error_response(message="缺少 ingredients 参数", code=400, detail="MISSING_INGREDIENTS")

    return await run_in_thread(
        orchestrator.process,
        "food_recommend", ingredients, crowd_type, goal, high_performance=high_performance,
        user_profile=data.get("user_profile", {}),
        today_diet=data.get("today_diet", []),
        today_diet_total=data.get("today_diet_total", {}),
        recent_exercise=data.get("recent_exercise", {}),
        today_body_metrics=data.get("today_body_metrics", {}),
    )


# ============================================================
# 新增：运动建议
# ============================================================

@router.post("/api/v1/exercise/advice")
async def exercise_advice(data: dict):
    user_profile = data.get("user_profile", {})
    goal = data.get("goal", "保持健康")
    preferences = data.get("preferences", "")
    chronic_diseases = data.get("chronic_diseases", [])
    # 新增：高性能模式开关
    high_performance = bool(data.get("high_performance", False))

    if not user_profile:
        return error_response(message="缺少 user_profile 参数", code=400, detail="MISSING_USER_PROFILE")
    return await run_in_thread(
        orchestrator.process,
        "exercise", user_profile, goal, preferences, chronic_diseases, high_performance=high_performance,
        today_diet=data.get("today_diet", []),
        today_diet_total=data.get("today_diet_total", {}),
        recent_exercise=data.get("recent_exercise", {}),
        today_body_metrics=data.get("today_body_metrics", {}),
    )
