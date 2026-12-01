"""Agent 统一编排调度器

集中管理：
1. Agent 路由分发（自动匹配最合适的 Agent 处理请求）
2. 上下文组装（用户资料 + 记忆 + 知识库）
3. 缓存读取/写入
4. 超时控制 + 降级（LLM 失败切本地兜底）
5. 运行统计埋点

所有 API 接口统一通过 Orchestrator 调用，不再硬编码调用具体 Agent。
"""

from dataclasses import replace
import time
import json
import os
import re
import logging
from typing import Optional, Dict, Any, Callable, Tuple, List
from config.settings import settings
from context import build_knowledge_context
from utils.cache_utils import cache_agent_result, get_cached_agent_result
from services.disclaimer import STANDARD_DISCLAIMER

logger = logging.getLogger(__name__)


class AgentOrchestrator:
    """Agent 编排器"""

    def __init__(self):
        self._agents = {}
        self._fallback_handlers = {}  # agent_name -> fallback handler
        self._local_engine = None
        self._retriever = None
        self._store = None
        self._llm = None
        self._memory_extractor = None
        self._mode_router = None  # 新增：A/C方案模式路由器
        self._validator = None    # 新增：三组件校验流水线（事实/数值/安全）
        self._stats = {}  # agent_name -> {"calls": 0, "success": 0, "total_time": 0, "llm_fails": 0, "fallbacks": 0}
        self._detailed_logs = []  # 详细调用日志（用于导出）
        self._max_detailed_logs = 1000
        # 最近一次场景适用性门禁结果（供 chat 决定澄清/排除，不参与缓存键）
        self._last_scenario_gate: Optional[Dict[str, Any]] = None

    def init(self, llm, retriever, store, memory_extractor, local_engine):
        """注入依赖"""
        self._llm = llm
        self._retriever = retriever
        self._store = store
        self._memory_extractor = memory_extractor
        self._local_engine = local_engine
        # 初始化 A/C 方案模式路由器
        from services.mode_router import mode_router
        from config.settings import settings
        mode_router.init(
            llm=llm, retriever=retriever, local_engine=local_engine,
            auto_ingest=settings.KB_AUTO_INGEST_C_RESULTS,
        )
        # 同步覆盖相似度阈值（如果用户在 env 里调了）
        if hasattr(settings, "KB_DUP_SIMILARITY_THRESHOLD") and settings.KB_DUP_SIMILARITY_THRESHOLD > 0:
            mode_router.DUP_SIMILARITY_THRESHOLD = settings.KB_DUP_SIMILARITY_THRESHOLD
        self._mode_router = mode_router

        # 初始化三组件校验流水线（事实校验/数值检查/安全拦截）
        try:
            from agent.validators.validator import ValidatorPipeline
            self._validator = ValidatorPipeline(enabled=settings.VALIDATOR_ENABLED)
            logger.info(f"[orchestrator] 校验流水线已启用 enabled={settings.VALIDATOR_ENABLED}")
        except Exception as e:
            logger.warning(f"[orchestrator] 校验流水线初始化失败，降级跳过校验: {e}")
            self._validator = None

        self._init_agent_registry()

    def _init_agent_registry(self) -> None:
        """从**注册表**装配能力与兜底处理器（P2-1 编排注册表化）。

        改造前这里是两个硬编码 lambda 字典（12 个能力 × 2 份），
        新增一个能力要改 orchestrator 这个核心文件。现在：

        - 元信息与实现都在 ``agent/registry.py``；
        - **新增能力 = 加一条注册项**，本文件不必再改（有测试钉着）；
        - 入参名从函数签名推导，不会与真实签名漂移。

        路由方式**没有改变**：仍然是各 REST 端点显式指定 agent 名
        （``process("nutrition", ...)``）。这里抽的是元信息，不是路由策略 ——
        本项目的场景可枚举，显式路由比"让模型选"更快更稳。
        """
        from agent.registry import build_registry
        self._registry = build_registry(self._local_engine)
        self._agents = self._registry.callables()
        self._fallback_handlers = self._registry.fallbacks()
        logger.info("[orchestrator] 已从注册表装配 %d 个能力（含兜底 %d 个）",
                    len(self._registry), len(self._fallback_handlers))

    # 兼容保留：旧调用方可能直接调这两个方法
    def _register_agents(self) -> None:
        """（已由注册表取代）保留为薄封装，避免外部调用方断裂。"""
        self._init_agent_registry()

    def _register_fallback_handlers(self) -> None:
        """（已由注册表取代）兜底处理器随注册表一起装配，无需单独调用。"""
        if not self._fallback_handlers:
            self._init_agent_registry()

    def _record_stat(self, agent_name: str, success: bool, elapsed: float,
                     is_llm_fail: bool = False, is_fallback: bool = False):
        """记录运行统计"""
        if agent_name not in self._stats:
            self._stats[agent_name] = {"calls": 0, "success": 0, "total_time": 0, "llm_fails": 0, "fallbacks": 0, "router_fails": 0}
        self._stats[agent_name]["calls"] += 1
        self._stats[agent_name]["total_time"] += elapsed
        if success:
            self._stats[agent_name]["success"] += 1
        if is_llm_fail:
            self._stats[agent_name]["llm_fails"] = self._stats[agent_name].get("llm_fails", 0) + 1
        if is_fallback:
            self._stats[agent_name]["fallbacks"] = self._stats[agent_name].get("fallbacks", 0) + 1

        # 详细日志
        if len(self._detailed_logs) < self._max_detailed_logs:
            self._detailed_logs.append({
                "agent": agent_name,
                "success": success,
                "elapsed_ms": round(elapsed * 1000, 1),
                "is_llm_fail": is_llm_fail,
                "is_fallback": is_fallback,
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            })

    def get_stats(self) -> dict:
        """获取所有 Agent 运行统计"""
        result = {}
        for name, data in self._stats.items():
            result[name] = {
                "calls": data["calls"],
                "success_rate": round(data["success"] / max(data["calls"], 1) * 100, 1),
                "avg_time_ms": round(data["total_time"] / max(data["calls"], 1) * 1000, 1),
                "llm_fails": data.get("llm_fails", 0),
                "fallbacks": data.get("fallbacks", 0),
                "router_fails": data.get("router_fails", 0),
            }
        return result

    def get_full_stats(self) -> list:
        """获取完整调用日志（用于导出）"""
        return list(self._detailed_logs)

    def _build_context(self, user_id: int, health_snapshot: dict = None,
                       message: str = "", personal: dict = None,
                       applied_corrections: list = None,
                       inject_memory: bool = True) -> str:
        """组装分层上下文：A 用户陈述 / B 已确认记忆 / C 系统推导 / D 缺失。

        改造前这里把长期记忆、用户档案、健康推导直接拼成一锅粥，模型分不清
        哪些是用户亲口说的、哪些是系统推断的、哪些根本没取到。现在统一交给
        ``context/trust.py`` 的 ContextEnvelope：冲突按"更新且更明确"消解并留痕，
        缺失显式声明且不会被推断值填空。

        返回 ``ContextText``（``str`` 子类，带 ``.envelope`` 供观测），保持既有
        "上下文是字符串"的调用契约不变。
        """
        from context import crowd_of
        from context.trust import ContextText, build_envelope
        from observability import add_trace_fields

        snapshot = health_snapshot or {}
        # 人群标签：**同一处取**，供护栏与检索使用
        self._last_crowd = crowd_of(snapshot)

        legacy_memory = ""
        if self._memory_extractor and isinstance(user_id, int) and user_id > 0:
            legacy_memory = self._memory_extractor.to_context_string(user_id) or ""

        try:
            envelope = build_envelope(
                user_id=user_id,
                message=message or "",
                health_snapshot=snapshot,
                personal=personal,
                memory_block=legacy_memory or None,
                inject_memory=inject_memory and not legacy_memory,
                applied_corrections=applied_corrections,
            )
            try:
                add_trace_fields(**envelope.to_trace_fields())
            except Exception:
                pass
            return ContextText(envelope.render(), envelope)
        except Exception:
            logger.exception("上下文分层失败，回退旧拼装")
            return self._build_context_legacy(snapshot, legacy_memory)

    def _build_context_legacy(self, snapshot: dict, memory_text: str = "") -> str:
        """分层失败时的旧拼装（保证主流程不中断）。"""
        from context import build_profile_block, derive_health, render_health_block
        from observability import add_trace_fields

        context_parts = []
        if memory_text:
            context_parts.append(memory_text)
        profile = snapshot.get("profile") if isinstance(snapshot.get("profile"), dict) else snapshot
        profile_asm = build_profile_block(profile)
        if profile_asm.text:
            context_parts.append(profile_asm.text)
        try:
            add_trace_fields(**profile_asm.to_dict())
        except Exception:
            pass
        derivation = derive_health(profile_asm.used)
        health_text = render_health_block(derivation)
        if health_text:
            context_parts.append(health_text)
        try:
            add_trace_fields(**derivation.to_dict())
        except Exception:
            pass
        return "\n\n".join(context_parts)

    def _context_trust_meta(self) -> Optional[dict]:
        """返回本次请求的信封快照（含渲染文本），用于回答"模型当时看到了什么"。"""
        try:
            from context.trust import get_last_envelope
            envelope = get_last_envelope()
            return envelope.to_dict(include_render=True) if envelope else None
        except Exception:  # pragma: no cover - 观测不得影响返回
            return None

    def _get_knowledge_context(self, query: str, target_crowd: str = "",
                               health_snapshot: Optional[dict] = None,
                               user_id: Any = None,
                               gate_out: Optional[Dict[str, Any]] = None,
                               *, check_retrieval_need: bool = True,
                               ) -> Tuple[str, List[dict]]:
        """检索知识库并组装上下文（接入 KnowledgeRouter 多库并行 + qa ACL）

        返回: (context_str, raw_results)

        在检索结果交给 ``build_knowledge_context``（写作/问答生成）之前，
        先过场景适用性门禁，检查试点证据与已核旧副本的人群和主题条件。

        门禁结论既要写 ``self._last_scenario_gate``（观测），也要写调用方传入的
        ``gate_out``（本次请求）。`orchestrator` 是单例且 ``chat`` 在线程池里并发
        执行，只读实例字段会让 A 请求读到 B 请求的结论——最坏情况是"本该澄清"
        却读到别人的 allow，变成误放行。``gate_out`` 让结论随调用返回，避免串请求。
        """
        self._last_scenario_gate = None
        if gate_out is not None:
            gate_out.clear()
        if not self._retriever or self._retriever.count() == 0:
            return "", []

        try:
            if check_retrieval_need:
                from agent.retrieve_judge import agent as judge
                if not judge.judge(query).get("need_retrieve"):
                    return "", []

            # 多库并行检索：意图路由 + 人群库/食物库并行 + qa ACL
            from services.knowledge_router import knowledge_router
            kb_results = knowledge_router.parallel_retrieve(
                query,
                top_k=5,
                target_crowd=target_crowd,
                agent="qa",
                usage="assist_explanation",
            )

            # 检索之后、生成之前：场景适用性门禁（试点记录及已核旧副本）
            kb_results, gate_report = self._apply_scenario_gate(
                query, kb_results, health_snapshot=health_snapshot, user_id=user_id,
            )
            if gate_report and gate_out is not None:
                gate_out.update(gate_report)

            if kb_results:
                # 统一装配：受预算约束 + 句子级截断 + 用量留痕（context/budget.py）
                assembly = build_knowledge_context(
                    kb_results, budget_chars=settings.KB_CONTEXT_BUDGET_CHARS,
                )
                try:
                    # 把上下文用量写入 trace：让"模型读到了多少上下文"可审计
                    from observability import add_trace_fields
                    add_trace_fields(**assembly.to_dict())
                except Exception:
                    pass
                return assembly.text, kb_results
        except Exception as e:
            # 静默吞异常（原实现为 ``except Exception: pass``）会让"检索崩了"与
            # "库里没有相关资料"在线上表现完全一致：都返回空上下文、都看不到报错。
            # 于是"回答没引用知识库"既可能是正常未命中，也可能是检索服务已故障，
            # 排查只能靠猜。这里保留降级行为（检索是增益，失败不阻断主链路），
            # 但补 warning 日志 + trace 字段，让故障可观测、可归因。
            logger.warning("知识库检索失败，本次回答将不带引用: %s", e)
            try:
                from observability import add_trace_fields
                add_trace_fields(kb_retrieve_error=str(e)[:200])
            except Exception:
                pass

        return "", []

    def _apply_scenario_gate(self, query: str, hits: List[dict],
                             health_snapshot: Optional[dict] = None,
                             user_id: Any = None,
                             ) -> Tuple[List[dict], Dict[str, Any]]:
        """对检索结果执行场景适用性门禁；异常时对试点证据失败关闭。

        返回 ``(kept_hits, report)``。报告显式返回而不是只写实例字段，
        避免单例并发时请求之间互相覆盖门禁结论。
        """
        if not hits:
            return hits, {}
        try:
            from services.scenario_applicability import (
                apply_scenario_gate,
                resolve_population_context,
            )
            snapshot = health_snapshot if isinstance(health_snapshot, dict) else {}
            # 只接受服务端下发的 profile 与结构化 declared_scenario；
            # 不读取请求体顶层 crowd_type，也不从问句推断"我是谁"。
            profile = snapshot.get("profile") if isinstance(snapshot.get("profile"), dict) else {}
            declared = snapshot.get("declared_scenario") if isinstance(
                snapshot.get("declared_scenario"), dict) else None
            population = resolve_population_context(
                profile=profile,
                declared_scenario=declared,
                source="server_snapshot",
            )
            kept, report = apply_scenario_gate(
                hits, query=query, population_context=population,
            )
            self._last_scenario_gate = report
            try:
                from observability import add_trace_fields
                add_trace_fields(
                    scenario_gate_outcome=report.get("outcome", ""),
                    scenario_gate_code=report.get("code", ""),
                    scenario_gate_matched=report.get("matched_records", 0),
                    scenario_gate_population=",".join(
                        population.tags)[:200],
                    scenario_gate_topic=(report.get("topic") or {}).get("value", ""),
                )
            except Exception:
                pass
            return kept, report
        except Exception as exc:
            logger.exception("[场景门禁] 不可用，对试点证据失败关闭")
            try:
                from services.scenario_applicability import fail_closed_hits
                kept, report = fail_closed_hits(
                    hits, query=query, reason=f"gate_error:{type(exc).__name__}",
                )
                self._last_scenario_gate = report
                return kept, report
            except Exception:
                # 判定模块无法工作时，使用独立的已核证据身份表。
                from services.scenario_identity import is_obesity_meals_record
                kept = []
                dropped = 0
                for hit in hits:
                    if is_obesity_meals_record(hit):
                        dropped += 1
                    else:
                        kept.append(hit)
                report = {
                    "enabled": True,
                    "outcome": "clarify" if dropped else "allow",
                    "code": "scenario_gate_unavailable" if dropped else "allowed",
                    "fail_closed": True,
                    "gate_applied": bool(dropped),
                    "matched_records": dropped,
                    "reason": f"gate_error:{type(exc).__name__}",
                }
                self._last_scenario_gate = report
                return kept, report


    # ============================================================
    # 数据飞轮一级：few-shot 历史优质回答注入
    # ============================================================

    def _get_fewshot_context(self, query: str, func_type: str = "qa",
                            crowd: str = "") -> str:
        """从飞轮样本库召回相似的历史优质回答，作为参考注入 prompt。

        设计要点：

        1. **只在一级开启时工作**，库为空时零成本返回空串 —— 不影响现状。
        2. **召回留痕**：注入了几条、最高相似度、用的哪个相似度后端，
           全部写进 trace。否则"某天回答变好/变差"无法归因到飞轮，
           尤其无法区分是模型问题还是**相似度后端静默降级**。
        3. **任何异常都不影响主链路** —— 飞轮是增益，不是依赖。

        实现已收口到 ``flywheel.recall_for_injection`` —— 与 A 层
        （``mode_router._inject_fewshot``）共用同一入口：开关判断 / 空库短路 /
        召回 / trace 写入只维护一处，避免两条路径的口径与指标漂移。
        """
        from flywheel import recall_for_injection
        return recall_for_injection(query, func_type=func_type, crowd=crowd)

    # ============================================================
    # 公开调度方法
    # ============================================================

    def chat(self, user_id: int, message: str, health_snapshot: dict = None,
             conversation_id: str = "", force_fallback: bool = False,
             high_performance: bool = False,
             capability_dispatch: bool = True,
             capability_hint: Optional[dict] = None) -> dict:
        """聊天对话调度 — 支持双模式：

        - high_performance=true:  高性能模式，直接 C 方案云端生成，跳过本地校验（演示用，速度快）
        - high_performance=false: 正常模式，模板召回→本地改写(A)→校验失败回退 C 方案

        capability_dispatch（P0 能力路由）：默认开启 —— 先判定"该用哪个功能"
        （规则→本地模型→回退），命中能力直接执行（膳食/运动/周报/营养/菜谱）。
        带图片的请求由调用方传 False（视觉识别文本不适合再走能力路由）。

        capability_hint（P3-P3 语音贯通）：语音预览给用户的承诺
        ``{"capability": "diet", "slots": {...}, "goal": "..."}``。闸门通过时
        能力路由直接采纳（所见即所得）；被否决时按普通判定走，见
        ``_try_capability`` 的闸门规则。
        """
        start = time.time()

        # Pipeline Stage 1: 记忆提取
        self._stage_extract_memory(user_id, message)

        # Pipeline Stage 1.5: 用户本轮更正（体重/身高/年龄）先落到档案副本，
        # 再参与推导 —— 避免"正文说 62kg、TDEE 仍按 70kg 算"的自相矛盾。
        # 过敏/疾病不在此静默修改，交给上下文层标记"需确认"。
        from context.trust import apply_user_corrections, reset_last_envelope
        reset_last_envelope()
        health_snapshot, applied_corrections = apply_user_corrections(
            health_snapshot, message)

        # Pipeline Stage 2: 上下文组装（在个人数据取数之后，见下方）
        target_crowd = (health_snapshot or {}).get("profile", {}).get("crowdType", "")
        user_profile = (health_snapshot or {}).get("profile", {}) or {}

        # Pipeline Stage 3: 知识库检索
        retrieval_start = time.time()
        # 门禁结论放在本次调用的局部容器里：orchestrator 是单例、chat 在线程池
        # 并发执行，读实例字段可能读到别的请求的结论（最坏是误放行）。
        gate_box: Dict[str, Any] = {}
        kb_context, kb_raw_results = self._get_knowledge_context(
            message, target_crowd, health_snapshot=health_snapshot, user_id=user_id,
            gate_out=gate_box,
        )
        retrieval_time_ms = round((time.time() - retrieval_start) * 1000)

        retrieve_info = self._build_retrieve_info(kb_raw_results)

        terminal = self._scenario_terminal_response(
            gate_box, user_id=user_id, message=message, conversation_id=conversation_id,
            health_snapshot=health_snapshot, high_performance=high_performance, start=start,
            retrieve_info=retrieve_info, retrieval_time_ms=retrieval_time_ms,
        )
        if terminal is not None:
            return terminal

        # Pipeline Stage 4: NLU 饮食解析
        nlu_context = self._stage_nlu_parse(message)

        # Pipeline Stage 5: 对话管理
        conversation_id = self._stage_conversation(user_id, message, conversation_id, health_snapshot)

        # Pipeline Stage 5.5: 用户本轮明确更正的持久化（docs/228）。
        # 只写"用户说过 + 明确 + 未换算"的体重/身高/年龄；失败只降级
        # （本轮仍按 new 值回答），绝不能把回答带崩。
        from context.profile_persistence import persist_user_corrections
        correction_meta = persist_user_corrections(
            user_id, applied_corrections, message=message,
            conversation_id=conversation_id)
        # 一处决定留多少：取够原始量，由 context.trim_history 按轮裁剪并留痕
        from context import trim_history
        _raw_history = self._store.get_context(conversation_id, max_messages=20)
        _history_asm = trim_history(_raw_history)
        context_messages = _history_asm.messages
        try:
            from observability import add_trace_fields
            add_trace_fields(**_history_asm.to_dict())
        except Exception:
            pass

        chronic_diseases = user_profile.get("chronic_diseases", []) if isinstance(user_profile, dict) else []

        # ========== 个人数据即时取数（WP-04）==========
        # health_snapshot 只含今天的数据，问"昨天吃了什么/这周运动几次/最近
        # 记录坚持得怎么样"时快照里根本没有事实。这里按【问句意图+时间窗】
        # 现取：纯取数问句直接确定性作答（数字必须可核对）；其余问句把事实
        # 块注入 prompt，交给模型基于事实组织语言。
        personal = self._stage_personal_data(message, user_id, health_snapshot)
        if personal is not None and personal.get("deterministic"):
            response = self._stage_post_process(str(personal["response"]), "data_tools")
            response = self._guard_qa_response(
                response,
                target_crowd=user_profile.get("crowd_type", "") if isinstance(user_profile, dict) else "",
                chronic=chronic_diseases, user_id=user_id,
                user_profile=user_profile)
            if response and str(response).strip():
                self._store.add_message(conversation_id, "assistant", response)
                elapsed = time.time() - start
                self._record_stat("chat", False, elapsed)
                try:
                    from observability import add_trace_fields
                    add_trace_fields(provider="data_tools", mode="personal_data",
                                     route=f"personal_data_{personal['meta']['kind']}")
                except Exception:  # pragma: no cover - 观测不得影响返回
                    pass
                total_ms = round(elapsed * 1000)
                return {
                    "conversation_id": conversation_id,
                    "response": response,
                    "provider": "data_tools",
                    "mode": "personal_data",
                    "route": f"personal_data_{personal['meta']['kind']}",
                    "high_performance": False,
                    "validation": {"skipped": True, "reason": "个人数据即时取数"},
                    "elapsed_seconds": round(elapsed, 2),
                    "retrieve_info": retrieve_info,
                    "timing_breakdown": {
                        "retrieval_ms": retrieval_time_ms,
                        "llm_ms": 0,
                        "validation_ms": 0,
                        "total_ms": total_ms,
                    },
                    "_meta": {
                        "personal_data": personal["meta"],
                        "route": f"personal_data_{personal['meta']['kind']}",
                        "profile_correction": correction_meta,
                    },
                }
            # 安全拦截把回答清空了 → 不返回空串，继续走普通问答

        personal_block = personal["context_text"] if personal else ""

        # Pipeline Stage 2（续）：上下文在个人数据取数之后组装，才能把
        # "取到的事实 / 没取到的失败"一起分层；否则上下文只能看见快照。
        context = self._build_context(
            user_id, health_snapshot, message=message, personal=personal,
            applied_corrections=applied_corrections,
            inject_memory=bool(force_fallback or not self._mode_router))

        # ========== 能力路由（P0）：先判定"该用哪个功能"，命中则直接执行 ==========
        # 顺序纪律：能力选择（本块）→ agent 执行 → 任务卡挂载（chat.py 的
        # _attach_task_card 在返回后跑）。三者职责不重叠：选能力 / 出产物 / 管状态。
        if capability_dispatch and not force_fallback and not high_performance:
            capability_hit = self._try_capability(
                message, user_id=user_id, conversation_id=conversation_id,
                user_profile=user_profile, health_snapshot=health_snapshot or {},
                capability_hint=capability_hint)
            if capability_hit is not None:
                cap_text, cap_name, cap_meta = capability_hit
                response = self._stage_post_process(str(cap_text), "capability")
                response = self._guard_qa_response(
                    response,
                    target_crowd=user_profile.get("crowd_type", "") if isinstance(user_profile, dict) else "",
                    chronic=chronic_diseases, user_id=user_id,
                    user_profile=user_profile)
                if response and str(response).strip():
                    self._store.add_message(conversation_id, "assistant", response)
                    elapsed = time.time() - start
                    self._record_stat("chat", False, elapsed)
                    try:
                        from observability import add_trace_fields
                        add_trace_fields(provider="capability", mode="capability",
                                         route=f"capability_{cap_name}")
                    except Exception:  # pragma: no cover - 观测不得影响返回
                        pass
                    total_ms = round(elapsed * 1000)
                    timing_breakdown = {
                        "retrieval_ms": retrieval_time_ms,
                        "llm_ms": cap_meta.get("exec_ms", 0),
                        "validation_ms": 0,
                        "total_ms": total_ms,
                    }
                    return {
                        "conversation_id": conversation_id,
                        "response": response,
                        "provider": "capability",
                        "mode": "capability",
                        "route": f"capability_{cap_name}",
                        "high_performance": False,
                        "validation": {},
                        "elapsed_seconds": round(elapsed, 2),
                        "retrieve_info": retrieve_info,
                        "timing_breakdown": timing_breakdown,
                        "_meta": {
                            "capability": cap_name,
                            "dispatch": cap_meta,
                            "route": f"capability_{cap_name}",
                            "profile_correction": correction_meta,
                        },
                    }
        elif not capability_dispatch:
            # 调用方显式关闭（如带图片请求）—— 留痕，便于回答"这次为什么没路由"
            try:
                from observability import add_trace_fields
                add_trace_fields(dispatch_mode="off", dispatch_source="caller")
            except Exception:  # pragma: no cover
                pass

        # ========== 双模式分流 ==========

        if not force_fallback and self._mode_router:
            # --- 使用 ModeRouter 双模式调度 ---
            router_params = dict(
                func_type="qa",
                high_performance=high_performance,
                question=message,
                user_profile=user_profile,
                health_snapshot=health_snapshot or {},
                chronic_diseases=chronic_diseases,
                # user_id 必须透传：长期记忆注入与按用户 prompt 覆盖都以它取数
                # （修复前此处缺传，聊天 QA 路径的记忆/覆盖静默失效）
                user_id=user_id,
                # 上下文可信度分层：当前原话（不是拼了历史/个人块的 question）
                # 用于识别"用户本轮更正"，personal 用于区分取到/没取到。
                current_message=message,
                personal=personal,
                applied_corrections=applied_corrections,
            )
            # 把历史上下文也塞进 prompt（拼接进 question 上下文）
            # 个人数据事实块放在当前问题之前：它不是"对话历史"，是本次取到的事实，
            # 必须比历史更靠近问题，否则模型容易用历史里的旧数字作答。
            question_text = message
            if personal_block:
                question_text = (
                    f"[个人数据（即时取数，事实以此为准）]\n{personal_block}\n\n"
                    f"[当前问题]\n{message}"
                )
            if context_messages:
                hist = "\n".join(
                    f"{'用户' if m['role']=='user' else '助手'}: {m['content']}"
                    for m in context_messages[-4:]
                )
                router_params["question"] = f"[历史对话]\n{hist}\n\n{question_text}"
            elif personal_block:
                router_params["question"] = question_text

            router_start = time.time()
            router_result = self._mode_router.route(**router_params)
            response = router_result.get("result", "")
            route = router_result.get("route", "")
            mode = router_result.get("mode", "")
            router_timing = router_result.get("timing_ms", {})

            # provider 判定
            if mode == "high_performance" or route == "C_direct" or route == "C_fallback":
                provider = "deepseek"
            else:
                provider = "local_fallback" if route == "A_template_local" else "deepseek"

            llm_time_ms = router_timing.get("cloud_ms", 0) + router_timing.get("local_rewrite_ms", 0)
            total_ms = round((time.time() - start) * 1000)
            validation_ms = router_timing.get("validate_a_ms", 0) + router_timing.get("validate_c_ms", 0)

            # 后处理 + 存储
            response = self._stage_post_process(str(response), provider)
            # qa 安全拦截（高风险内容替换为安全响应）
            response = self._guard_qa_response(response, target_crowd=user_profile.get("crowd_type", "") if isinstance(user_profile, dict) else "", chronic=chronic_diseases, user_id=user_id, user_profile=user_profile)
            response = self._append_diet_evidence(response, personal)
            self._store.add_message(conversation_id, "assistant", response)
            self._record_stat("chat", provider == "deepseek", time.time() - start)

            # provider 落 trace（P0-2「模型使用分布」指标的数据源）。
            # 曾经没有任何地方写它 —— provider 在返回体里有、在 trace 里恒为 NULL，
            # 于是"这次回答是云端还是本地兜底"只能靠读代码推断，指标上看不出来。
            try:
                from observability import add_trace_fields
                add_trace_fields(provider=provider, mode=mode)
            except Exception:  # pragma: no cover - 观测不得影响返回
                pass

            timing_breakdown = {
                "retrieval_ms": retrieval_time_ms,
                "llm_ms": llm_time_ms,
                "validation_ms": validation_ms,
                "router_ms": round((time.time() - router_start) * 1000),
                "total_ms": total_ms,
            }
            timing_breakdown.update(router_timing)

            return {
                "conversation_id": conversation_id,
                "response": response,
                "provider": provider,
                "mode": mode,
                "route": route,
                "high_performance": high_performance,
                "validation": router_result.get("validation", {}),
                "elapsed_seconds": round((time.time() - start), 2),
                "retrieve_info": retrieve_info,
                "timing_breakdown": timing_breakdown,
                # 透传 mode_router 真实决策链断点（供管理员流程演示逐块展示：模板命中/本地A/校验/云端C/入库）
                "_meta": {
                    "high_performance": high_performance,
                    "mode": mode,
                    "route": route,
                    "timing_ms": router_timing,
                    "validation": router_result.get("validation", {}),
                    "trace": router_result.get("trace", []),
                    "personal_data": personal["meta"] if personal else None,
                    # 上下文可信度分层：事后可核对"模型当时到底看到了什么"
                    "context_trust": self._context_trust_meta(),
                    "profile_correction": correction_meta,
                    "scenario_gate": gate_box,
                },
            }

        # --- 原有流水线（force_fallback 或 mode_router 未初始化时走这里）---
        # Pipeline Stage 3.5（只在此路径需要）: 数据飞轮一级 —— few-shot 历史优质回答。
        # 刻意放在分支内部而不是前面统一计算：mode_router 路径的注入发生在 A 层
        # （``mode_router._inject_fewshot``），在分支外预计算会白付一次
        # 建库 + 相似度计算（含 embedding）的成本，且 trace 会被写两遍。
        fewshot_context = self._get_fewshot_context(
            message, func_type="qa", crowd=target_crowd)
        # 即时取数的事实块并进 context（legacy 路径的 system prompt）。
        # 分层上下文已把 personal 作为"用户记录"纳入 A 层，不再重复拼接。
        if personal_block and getattr(context, "envelope", None) is None:
            context = f"{context}\n\n[个人数据（即时取数，事实以此为准）]\n{personal_block}"
        # Pipeline Stage 6: Prompt 组装 + LLM 调用
        messages = self._build_messages(context, kb_context, nlu_context,
                                        context_messages, message, fewshot_context)
        response, provider, llm_time_ms = self._stage_llm_call(messages, message, health_snapshot, force_fallback)

        # Pipeline Stage 7: 后处理（免责声明 + 存储）
        response = self._stage_post_process(response, provider)
        # qa 安全拦截（高风险内容替换为安全响应）
        response = self._guard_qa_response(response, target_crowd=user_profile.get("crowd_type", "") if isinstance(user_profile, dict) else "", chronic=chronic_diseases, user_id=user_id, user_profile=user_profile)
        response = self._append_diet_evidence(response, personal)
        self._store.add_message(conversation_id, "assistant", response)

        elapsed = time.time() - start
        total_ms = round(elapsed * 1000)
        validation_ms = max(0, total_ms - retrieval_time_ms - llm_time_ms)
        self._record_stat("chat", provider == "deepseek", elapsed)

        # 与 mode_router 路径同样补 provider 落 trace（两条路径口径必须一致）
        try:
            from observability import add_trace_fields
            add_trace_fields(provider=provider, mode="legacy")
        except Exception:  # pragma: no cover - 观测不得影响返回
            pass

        return {
            "conversation_id": conversation_id,
            "response": response,
            "provider": provider,
            "mode": "legacy" if high_performance else "normal_legacy",
            "route": "legacy_pipeline",
            "high_performance": high_performance,
            "elapsed_seconds": round(elapsed, 2),
            "retrieve_info": retrieve_info,
            "timing_breakdown": {
                "retrieval_ms": retrieval_time_ms,
                "llm_ms": llm_time_ms,
                "validation_ms": validation_ms,
                "total_ms": total_ms,
            },
            "_meta": {
                "personal_data": personal["meta"] if personal else None,
                "context_trust": self._context_trust_meta(),
                "profile_correction": correction_meta,
                "scenario_gate": gate_box,
            },
        }

    # ---------- 能力路由（P0） ----------

    def _try_capability(self, message: str, *, user_id: int, conversation_id: str,
                        user_profile: dict, health_snapshot: dict,
                        capability_hint: Optional[dict] = None):
        """能力判定 + 执行 + 格式化；命中返回 ``(文本, 能力名, meta)``，否则 ``None``。

        设计要点：
        - **任务修改/取消消息**（"周二换成蒸鱼"）优先交给 planner 与 QA：
          这类消息在改现有计划，不是要新产物，重建内容只会和任务卡打架。
        - **语音 hint（P3-P3 语音贯通）**：``capability_hint`` 是语音预览给用户的
          承诺（"将执行：膳食计划"）。闸门通过时直接采纳——所见即所得，
          且省一次本地模型判定；闸门不过（规则冲突/被改成问句/能力越界）
          照样按普通三级判定走——**服务端保留否决权**，误识别不放大。
        - 判定与执行全程留痕（dispatch_* + hint_used）—— 要能回答"这次为什么
          走了/没走能力、hint 是被采纳还是被否决"。
        - 任何失败静默回退 QA（旁路不影响主链路）。
        """
        def _trace(**fields):
            try:
                from observability import add_trace_fields
                add_trace_fields(**fields)
            except Exception:  # pragma: no cover - 观测不得影响主链路
                pass

        try:
            # 0) 配置级一键回滚（CAPABILITY_DISPATCH_ENABLED=false 即回到纯 QA）
            try:
                from config.settings import settings as _settings
                if not getattr(_settings, "CAPABILITY_DISPATCH_ENABLED", True):
                    _trace(dispatch_mode="skip", dispatch_source="config_off",
                           dispatch_capability="", dispatch_ms=0)
                    return None
            except Exception:
                logger.debug("能力分发：任务卡活跃性检查异常，按无活跃任务处理")
                pass

            # 1) 任务修改/取消优先（职责边界：planner 管任务状态，不重复出产物）
            try:
                from tasks.store import task_card_store
                from agent import planner
                active = (task_card_store.active_for_conversation(conversation_id)
                          if conversation_id else None)
                ti = planner.detect_intent(message, has_active_task=bool(active))
                if ti and ti.get("action") in ("modify", "cancel"):
                    _trace(dispatch_mode="skip", dispatch_source="task_edit",
                           dispatch_capability="", dispatch_ms=0)
                    return None
            except Exception:
                logger.debug("能力分发：任务卡编辑判定异常，按无活跃任务处理")
                pass  # 检查失败不阻断（按无活跃任务处理）

            # 2) 三级判定（规则 → 本地模型 → 回退）；语音 hint 通过闸门则直接采纳
            from agent.dispatcher import (DISPATCHABLE, DispatchResult,
                                          build_capability_call, capability_arg_index,
                                          capability_text, dispatch, question_form,
                                          rule_route, goal_grounded_in_message,
                                          is_sensitive_crowd)
            d = None
            hint = capability_hint if isinstance(capability_hint, dict) else None
            hint_cap = str((hint or {}).get("capability") or "").strip()
            if hint_cap:
                if hint_cap == "qa" and (hint or {}).get("force"):
                    # 用户显式要"科普形态"：跳过能力分发，直接走问答链路
                    _trace(dispatch_mode="qa", dispatch_source="form_force",
                           dispatch_capability="qa", hint_used=1)
                    return None
                if hint_cap not in DISPATCHABLE:
                    _trace(hint_used=0, hint_vetoed="invalid_capability")
                    logger.info("语音 hint 能力越界(%s)，按普通判定走", hint_cap)
                elif (hint or {}).get("force"):
                    # 显式换形态：不做"承诺 vs 文本"闸门（那是给语音预览用的），
                    # 但仍受能力白名单约束。
                    _trace(dispatch_mode="capability", dispatch_source="form_force",
                           dispatch_capability=hint_cap, hint_used=1)
                    slots = (hint or {}).get("slots")
                    goal = str((hint or {}).get("goal") or "").strip()
                    if not goal and isinstance(slots, dict):
                        goal = str(slots.get("主题") or slots.get("时间范围") or "").strip()
                    d = DispatchResult(
                        mode="capability", capability=hint_cap, goal=goal,
                        confidence=1.0, source="form_force",
                        reason="用户显式选择产出形态")
                else:
                    # 安全闸门：规则层（毫秒级、不调模型）核对承诺与当前文本
                    rule_hit = rule_route(message)
                    veto = None
                    if rule_hit and rule_hit != hint_cap:
                        veto = f"rule_conflict({rule_hit})"
                    elif not rule_hit and question_form(message):
                        # 无规则证据且已是问句形态 —— 用户确认前多半改成了提问
                        veto = "edited_to_question"
                    if veto:
                        _trace(hint_used=0, hint_vetoed=veto)
                        logger.info("语音 hint 被否决(%s)，按普通判定走", veto)
                    else:
                        _trace(dispatch_mode="capability",
                               dispatch_source="voice_hint",
                               dispatch_capability=hint_cap, hint_used=1)
                        slots = (hint or {}).get("slots")
                        goal = str((hint or {}).get("goal") or "").strip()
                        if not goal and isinstance(slots, dict):
                            goal = str(slots.get("主题") or slots.get("时间范围") or "").strip()
                        d = DispatchResult(
                            mode="capability", capability=hint_cap, goal=goal,
                            confidence=1.0, source="voice_hint",
                            reason="语音预览承诺（规则闸门通过）")
            if d is None:
                d = dispatch(message)
                # 敏感人群做一次"目标溯源"：模型编出来的目标（如给「老年人应该吃什么」
                # 判成 goal=减肥）在这里清空，让 build_capability_call 回落人群默认目标。
                # 只在知道人群时生效 —— 通用路径仍尊重模型的判断（既有契约）。
                if d.goal and d.mode == "capability":
                    crowd_now = str((user_profile or {}).get("crowd_type")
                                    or (user_profile or {}).get("crowdType") or "")
                    if (is_sensitive_crowd(crowd_now)
                            and not goal_grounded_in_message(d.goal, message)):
                        logger.info("[目标溯源] 敏感人群 %s，丢弃无依据目标 %r", crowd_now, d.goal)
                        d = replace(d, goal="")
            if d.mode != "capability" or not d.capability:
                _trace(dispatch_mode="qa", dispatch_source=d.source,
                       dispatch_capability="", dispatch_ms=d.elapsed_ms)
                return None

            # 3) 执行（复用 process：校验/护栏/缓存/降级链一条不缺席）
            args, kwargs = build_capability_call(
                d.capability, message=message, goal=d.goal,
                user_profile=user_profile, snapshot=health_snapshot, user_id=user_id,
                # 语音槽位（thread_id 通过了闸门才带槽位，见上面的 hint 分支）
                slots=(hint or {}).get("slots") if d.source == "voice_hint" else None)
            # P1 工具回拉：快照缺数据时经内部工具补拉（只填空白、绝不覆盖）。
            # weekly/nutrition 的数据烘在位置参数里，args 也要一起传进去焊。
            kwargs = self._fill_missing_capability_data(
                kwargs, args, d.capability, user_id=user_id)
            t0 = time.time()
            result = self.process(d.capability, *args, **kwargs)
            exec_ms = round((time.time() - t0) * 1000)
            text = capability_text(d.capability, result)
            if not text:
                _trace(dispatch_mode="fallback_qa", dispatch_source="empty_result",
                       dispatch_capability=d.capability, dispatch_ms=d.elapsed_ms)
                logger.info(f"能力 {d.capability} 产物为空，回退问答")
                return None

            _trace(dispatch_mode="capability", dispatch_source=d.source,
                   dispatch_capability=d.capability, dispatch_ms=d.elapsed_ms)
            logger.info(f"[能力路由] {d.capability} <- {d.source} "
                        f"(dispatch {d.elapsed_ms}ms, exec {exec_ms}ms)")
            return text, d.capability, {
                "source": d.source, "reason": d.reason,
                "dispatch_ms": d.elapsed_ms, "exec_ms": exec_ms,
                "goal": d.goal, "confidence": d.confidence,
            }
        except Exception as e:
            logger.warning(f"能力路由失败，回退问答: {type(e).__name__}: {str(e)[:150]}")
            _trace(dispatch_mode="error", dispatch_source=type(e).__name__,
                   dispatch_capability="", dispatch_ms=0)
            return None

    # ---------- P1 工具回拉：能力执行前按需补数 ----------

    FILL_TRIGGER_FIELDS = ("today_diet_total", "recent_exercise")

    # weekly/nutrition 的数据焊在**位置参数**里（build_capability_call 烘死的
    # weekly_stats / daily_nutrition / daily_exercise），只填 kwargs 帮不了它们。
    # 计划语义分两种：
    # - 容器键（weekly 的 weekly_stats）：目标 dict 里的某个键空了才补；
    # - 整体替换（nutrition 的 daily_nutrition）：位置参数本身就是目标形状，
    #   整个 dict 空了才补（update 进去）。
    # 槽位名 → (目标 dict 里的容器键 或 None(整体替换), 数据源)
    # 位置参数下标不再写死在这里，而是运行时向 dispatcher 查询
    # （见 dispatcher.capability_arg_index）—— 参数顺序调整不会让补数写偏。
    _ARGS_FILL_PLAN = {
        "weekly": [("weekly_stats", "recent_exercise", "exercise"),
                   ("weekly_stats", "today_diet_total", "diet"),
                   ("weekly_stats", "body_metrics_trend", "body_trend")],
        "nutrition": [("daily_nutrition", None, "diet"),
                      ("daily_exercise", None, "exercise")],
    }

    def _fill_missing_capability_data(self, kwargs: dict, args: tuple = (),
                                      capability: str = "", *, user_id) -> dict:
        """快照缺数据时经内部工具补拉（只填空白、绝不覆盖；失败静默）。

        背景：改造前能力执行完全依赖 Java 推来的快照——快照缺了就缺了。
        P1 起 AI 可以自己补。注意两个层次：

        1. **kwargs 层**（diet/exercise/food_recommend）：today_diet_total /
           recent_exercise 是透明字段，走 mode_router 的 prompt 上下文；
        2. **位置参数层**（weekly/nutrition）：数据被 build_capability_call
           烘进 weekly_stats / daily_nutrition / daily_exercise，补数必须
           改 args 本身——这也是 B5 实锤的坑：改造前 weekly/nutrition 的能力
           路径连 LLM agent 都走不到（注册 lambda 是严格位置参数，见 registry
           的 **_kw 注释），数据补数更无从谈起。

        形状映射纪律：工具返回的是 Java 原始聚合（kcal / approved_*），
        这里转成快照同款键名（total_calories_kcal / total_calories_burned）——
        不对齐字段名的话数据"拉到了但没用上"，是静默失败。
        """
        from agent.dispatcher import capability_arg_index

        plan = self._ARGS_FILL_PLAN.get(capability) or []
        # 汇总"到底缺什么"：kwargs 透明字段 + 各能力位置参数里的空键/空 dict
        need_diet = not kwargs.get("today_diet_total")
        need_exercise = not kwargs.get("recent_exercise")
        need_body = False
        arg_targets = []  # (下标, 目标dict, 容器键或None(整体替换), 数据源)
        for slot, key, source in plan:
            idx = capability_arg_index(capability, slot)
            if idx is None:
                # 配置漂移的硬信号：宁可留痕，也不要静默跳过
                logger.warning("能力补数计划槽位未登记: capability=%s slot=%s",
                               capability, slot)
                continue
            if idx >= len(args) or not isinstance(args[idx], dict):
                continue
            target = args[idx]
            if key is None:
                if target:  # 非空即已有数据
                    continue
            elif target.get(key):
                continue
            arg_targets.append((idx, target, key, source))
            if source == "diet":
                need_diet = True
            elif source == "exercise":
                need_exercise = True
            else:
                need_body = True
        if not (need_diet or need_exercise or need_body):
            return kwargs
        filled = []
        try:
            from agent import data_tools
            source_map = self._fetch_health_summaries(
                user_id, need_diet=need_diet, need_exercise=need_exercise,
                need_body=need_body, data_tools=data_tools)
            # 1) 位置参数层（weekly/nutrition）
            for idx, target, key, source in arg_targets:
                value = source_map.get(source)
                if not value:
                    continue
                if key is None:
                    target.update(value)  # 整体替换：daily_* 本身就是目标形状
                    filled.append(f"{capability}:args[{idx}]")
                else:
                    target[key] = value
                    filled.append(f"{capability}:args[{idx}].{key}")
            # 2) kwargs 透明字段层（diet/exercise/food_recommend；同样只填空白）
            diet_total = source_map.get("diet")
            exercise_summary = source_map.get("exercise")
            if diet_total and not kwargs.get("today_diet_total"):
                kwargs["today_diet_total"] = diet_total
                filled.append("kwargs.today_diet_total")
            if exercise_summary and not kwargs.get("recent_exercise"):
                kwargs["recent_exercise"] = exercise_summary
                filled.append("kwargs.recent_exercise")
        except Exception as e:  # 补数是增益：失败按缺数据继续
            logger.debug("能力补充取数跳过：%s", e)
        if filled:
            logger.info("[能力补数] user_id=%s 补齐 %s", user_id, ", ".join(filled))
            try:
                from observability import add_trace_fields
                add_trace_fields(data_fill=",".join(filled)[:200])
            except Exception:  # pragma: no cover - 观测不得影响主链路
                logger.debug("能力补数 trace 留痕失败（不影响补数）")
        return kwargs

    def _fetch_health_summaries(self, user_id: int, *, need_diet: bool,
                                need_exercise: bool, need_body: bool,
                                data_tools=None) -> Dict[str, Optional[dict]]:
        """经内部工具拉三份健康汇总，转成**快照同款键名**。

        抽成独立方法是因为有两条消费路径：
          - 能力调度路径（``_fill_missing_capability_data``）；
          - 周报 agent 路径（``fill_weekly_stats``）。
        两条看到的键名必须一致，否则会出现"能力路径有数、周报路径没数"。

        形状映射纪律：工具返回的是 Java 原始聚合（kcal / approved_*），
        这里转成快照键名（total_calories_kcal / total_calories_burned）——
        不对齐字段名的话数据"拉到了但没用上"，是静默失败。
        """
        if data_tools is None:
            from agent import data_tools
        diet_total = exercise_summary = body_trend = None
        if need_diet:
            d = data_tools.diet_recent(user_id, days=1)
            totals = (d or {}).get("totals") or {}
            # 只有真吃到东西才填：0 值填进去会在派生文本里渲染成
            # "今日合计：0.0kcal"（含义是"没记录"，不是"没吃"）。
            if totals and self._num_or_zero(totals.get("kcal")) > 0:
                diet_total = {
                    "total_calories_kcal": totals.get("kcal"),
                    "total_protein_g": totals.get("protein_g"),
                    "total_fat_g": totals.get("fat_g"),
                    "total_carb_g": totals.get("carb_g"),
                }
        if need_exercise:
            e = data_tools.exercise_recent(user_id, days=7)
            summary = (e or {}).get("summary") or {}
            if summary:
                # 键名必须与 Java 快照对齐（total_calories_burned 而非
                # total_calories —— 错一个词，派生文本就会显示"约消耗 0kcal"）。
                exercise_summary = {
                    "total_sessions": summary.get("approved_sessions"),
                    "total_duration_min": summary.get("approved_duration_min"),
                    "total_calories_burned": summary.get("approved_calories_burned"),
                }
        if need_body:
            bt = data_tools.body_trend(user_id, days=7)
            series = (bt or {}).get("series") or []
            smy = (bt or {}).get("summary") or {}
            if series:
                # 对齐 Java 快照 buildBodyMetricsTrend 的形状
                # （trend_points / weight_change_kg / weight_trend），
                # 周报 prompt 与快照路径看到同一套键。
                delta = smy.get("delta_weight_kg")
                trend = "平稳"
                if isinstance(delta, (int, float)):
                    trend = "上升" if delta > 0.2 else ("下降" if delta < -0.2 else "平稳")
                body_trend = {
                    "trend_points": series,
                    "record_count": smy.get("points"),
                    "weight_change_kg": delta,
                    "weight_trend": trend,
                }
        return {"diet": diet_total, "exercise": exercise_summary,
                "body_trend": body_trend}

    def fill_weekly_stats(self, user_id: int, weekly_stats: dict) -> dict:
        """周报 agent 路径的补数：weekly_stats 空了就经内部工具拉。

        为什么需要它
        ------------
        ``/api/v1/report/weekly-summary`` 走的是 **agent 路径**而不是能力调度
        路径，所以 ``_fill_missing_capability_data`` 根本不会被调用。而 Java 侧
        （``AiContentService.generateWeeklyReport``）发过来的 ``weekly_stats``
        是一个**空 map**——结果是 AI 拿到"用户信息 + 空统计"生成周报，
        报告里的数字全是编的，而接口返回 200、看不出异常。

        只填空白，绝不覆盖（与能力路径同一条纪律）。
        """
        if not isinstance(weekly_stats, dict):
            return {}
        need_exercise = not weekly_stats.get("recent_exercise")
        need_diet = not weekly_stats.get("today_diet_total")
        need_body = not weekly_stats.get("body_metrics_trend")
        need_coverage = not weekly_stats.get("week_coverage")
        if not (need_diet or need_exercise or need_body or need_coverage):
            return weekly_stats
        try:
            summaries = self._fetch_health_summaries(
                user_id, need_diet=need_diet, need_exercise=need_exercise,
                need_body=need_body)
        except Exception as e:  # 补数是增益：失败按缺数据继续
            logger.debug("周报补数跳过：%s", e)
            return weekly_stats
        filled = []
        if summaries.get("exercise") and need_exercise:
            weekly_stats["recent_exercise"] = summaries["exercise"]
            filled.append("recent_exercise")
        if summaries.get("diet") and need_diet:
            weekly_stats["today_diet_total"] = summaries["diet"]
            filled.append("today_diet_total")
        if summaries.get("body_trend") and need_body:
            weekly_stats["body_metrics_trend"] = summaries["body_trend"]
            filled.append("body_metrics_trend")
        if need_coverage:
            # 覆盖范围快照：记录了多少天、哪天没记、每个营养素周维度覆盖率。
            # 没有它，模型只能拿"今天"或空统计代表整周。
            try:
                from agent.weekly_stats import build_weekly_stats
                coverage_stats = build_weekly_stats(user_id)
                if coverage_stats.get("data_quality") != "fetch_failed":
                    for key, value in coverage_stats.items():
                        if key not in weekly_stats or weekly_stats[key] in (None, {}, []):
                            weekly_stats[key] = value
                    filled.append("week_coverage")
            except Exception as e:  # 覆盖统计失败不阻断周报，但周报会标记数据不足
                logger.debug("周报覆盖范围统计失败：%s", e)
        if filled:
            logger.info("[周报补数] user_id=%s 补齐 %s", user_id, ", ".join(filled))
            try:
                from observability import add_trace_fields
                add_trace_fields(data_fill="weekly:" + ",".join(filled)[:200])
            except Exception:  # pragma: no cover - 观测不得影响主链路
                logger.debug("周报补数 trace 留痕失败（不影响补数）")
        return weekly_stats

    @staticmethod
    def _num_or_zero(v) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    # --- Pipeline 阶段方法 ---

    def _scenario_terminal_response(self, gate, *, user_id, message, conversation_id,
                                    health_snapshot, high_performance, start,
                                    retrieve_info, retrieval_time_ms):
        if not (gate.get("gate_applied") and gate.get("outcome") in ("clarify", "exclude")):
            return None
        _gate = gate
        conversation_id = self._stage_conversation(
            user_id, message, conversation_id, health_snapshot)
        outcome = _gate.get("outcome")
        code = _gate.get("code") or ""
        if outcome == "clarify":
            response = (
                "要判断这条建议是否适用于你，我还需要确认几项信息："
                "年龄、身高和体重（或 BMI），是否有糖尿病、痛风、高血压等合并症，"
                "以及是否处于孕期或哺乳期。补充后我再给出针对性的三餐建议。"
            )
            mode = "needs_clarification"
            route = "scenario_gate_clarify"
        else:
            if code == "out_of_scope_topic":
                response = (
                    "这个问题超出当前证据覆盖的主题范围，"
                    "因此本轮不引用这条证据。建议咨询医生或注册营养师。"
                )
            else:
                response = (
                    "这条证据只适用于「减重期、无合并症和并发症的成人肥胖人群」的三餐调整。"
                    "你提到的人群（或合并症/孕期/年龄）不在其适用范围内，"
                    "因此本轮不引用这条证据。建议咨询专科医生或查看对应人群的指南。"
                )
            mode = "out_of_scope"
            route = "scenario_gate_exclude"
        try:
            self._store.add_message(conversation_id, "assistant", response)
        except Exception:
            pass
        elapsed = time.time() - start
        total_ms = round(elapsed * 1000)
        self._record_stat("chat", True, elapsed)
        try:
            from observability import add_trace_fields
            add_trace_fields(
                scenario_gate_enforced=1,
                scenario_gate_outcome=outcome,
                scenario_gate_code=code,
            )
        except Exception:
            pass
        return {
            "conversation_id": conversation_id,
            "response": response,
            "provider": "scenario_gate",
            "mode": mode,
            "route": route,
            "high_performance": high_performance,
            "elapsed_seconds": round(elapsed, 2),
            "retrieve_info": retrieve_info,
            "timing_breakdown": {
                "retrieval_ms": retrieval_time_ms,
                "llm_ms": 0,
                "validation_ms": 0,
                "total_ms": total_ms,
            },
            "_meta": {
                "scenario_gate": _gate,
                "error_code": code,
                "context_trust": self._context_trust_meta(),
                "profile_correction": None,
            },
        }

    def chat_stream_setup(self, user_id: int, message: str, health_snapshot: dict = None,
                          conversation_id: str = "", high_performance: bool = False):
        """SSE 真流式前置准备（高性能模式专用）

        与 chat() 保持一致的状态流转（记忆提取/对话管理/历史上下文），
        但把 LLM 调用替换为云端流式生成（mode_router.stream_qa）。

        返回: (conversation_id, stream_gen)，或场景门禁的终止响应；
        非高性能模式或 mode_router 未初始化时返回 None（调用方回退完整链路）。
        """
        if not high_performance or not self._mode_router:
            return None

        # Stage 3.6（WP-04）：纯取数问句不流式 —— 直接交回完整链路，
        # 由 chat() 的确定性分支一次把数字答对（流式复述数字没有收益）。
        # 放在 Stage 1/5 之前：此处返回 None 不能留下"用户消息已入库"的副作用。
        personal = self._stage_personal_data(message, user_id, health_snapshot)
        if personal is not None and personal.get("deterministic"):
            return None
        personal_block = personal["context_text"] if personal else ""

        # Stage 1: 记忆提取
        self._stage_extract_memory(user_id, message)

        # Stage 1.5: 本轮更正先落到档案副本（与 chat() 口径一致）
        from context.trust import apply_user_corrections, reset_last_envelope
        reset_last_envelope()
        health_snapshot, applied_corrections = apply_user_corrections(
            health_snapshot, message)

        # 在创建生成器前完成检索和适用性检查。流式路径直接用确定性路由，
        # 无需额外的模型调用来判断是否检索。
        retrieval_start = time.time()
        profile = (health_snapshot or {}).get("profile") or {}
        gate_box: Dict[str, Any] = {}
        kb_context, kb_results = self._get_knowledge_context(
            message, profile.get("crowdType", ""), health_snapshot=health_snapshot,
            user_id=user_id, gate_out=gate_box, check_retrieval_need=False,
        )
        terminal = self._scenario_terminal_response(
            gate_box, user_id=user_id, message=message, conversation_id=conversation_id,
            health_snapshot=health_snapshot, high_performance=True, start=retrieval_start,
            retrieve_info=self._build_retrieve_info(kb_results),
            retrieval_time_ms=round((time.time() - retrieval_start) * 1000),
        )
        if terminal is not None:
            return terminal

        # Stage 5: 对话管理
        conversation_id = self._stage_conversation(user_id, message, conversation_id, health_snapshot)

        # Stage 5.5: 本轮明确更正落库（与 chat() 口径一致；失败只降级）
        from context.profile_persistence import persist_user_corrections
        persist_user_corrections(
            user_id, applied_corrections, message=message,
            conversation_id=conversation_id)
        # 一处决定留多少：取够原始量，由 context.trim_history 按轮裁剪并留痕
        from context import trim_history
        _raw_history = self._store.get_context(conversation_id, max_messages=20)
        _history_asm = trim_history(_raw_history)
        context_messages = _history_asm.messages
        try:
            from observability import add_trace_fields
            add_trace_fields(**_history_asm.to_dict())
        except Exception:
            pass

        user_profile = (health_snapshot or {}).get("profile", {}) or {}
        chronic_diseases = user_profile.get("chronic_diseases", []) if isinstance(user_profile, dict) else []
        router_kwargs = dict(
            func_type="qa",
            high_performance=True,
            question=message,
            user_profile=user_profile,
            health_snapshot=health_snapshot or {},
            chronic_diseases=chronic_diseases,
            user_id=user_id,
            current_message=message,
            personal=personal,
            applied_corrections=applied_corrections,
        )
        # 历史上下文拼进 question（与 chat() 高性能分支一致）
        question_text = message
        if personal_block:
            question_text = (
                f"[个人数据（即时取数，事实以此为准）]\n{personal_block}\n\n"
                f"[当前问题]\n{message}"
            )
        if kb_context and gate_box.get("gate_applied"):
            question_text = f"{kb_context}\n\n{question_text}"
        if context_messages:
            hist = "\n".join(
                f"{'用户' if m['role']=='user' else '助手'}: {m['content']}"
                for m in context_messages[-4:]
            )
            router_kwargs["question"] = f"[历史对话]\n{hist}\n\n{question_text}"
        else:
            router_kwargs["question"] = question_text

        stream_gen = self._mode_router.stream_qa(**router_kwargs)
        return conversation_id, stream_gen

    def finalize_chat_stream(self, conversation_id: str, full_text: str,
                             health_snapshot: dict = None,
                             user_id: Any = None) -> str:
        """SSE 真流式收尾：后处理（免责声明去重/安全拦截）+ 写入对话记录

        与 chat() 的后处理保持一致，返回最终文本（供 done 事件回传）。
        """
        provider = "deepseek"
        text = self._stage_post_process(str(full_text), provider)
        user_profile = (health_snapshot or {}).get("profile", {}) or {}
        if not user_id and isinstance(user_profile, dict):
            user_id = user_profile.get("user_id") or user_profile.get("id")
        text = self._guard_qa_response(
            text,
            target_crowd=user_profile.get("crowd_type", "") if isinstance(user_profile, dict) else "",
            chronic=user_profile.get("chronic_diseases", []) if isinstance(user_profile, dict) else [],
            user_id=user_id, user_profile=user_profile,
        )
        if conversation_id:
            self._store.add_message(conversation_id, "assistant", text)
        return text


    def _stage_extract_memory(self, user_id: int, message: str):
        """Stage 1: 提取长期记忆（v1.0 旧系统）

        ⚠️ user_id 契约是 int：Java 网关传 int，但外部/测试可能传字符串，
        旧实现 `user_id > 0` 遇 str 直接 TypeError 500（2026-10-15 踩过）。
        """
        if isinstance(user_id, int) and user_id > 0 and self._memory_extractor:
            self._memory_extractor.extract_from_dialogue(user_id, [
                {"role": "user", "content": message}
            ])

    def _append_diet_evidence(self, response: str, personal: Optional[dict]) -> str:
        """在饮食类模型回答末尾补一张服务端实算数据卡（docs/209）。

        模型可能把数字说错或漏掉覆盖率/计算版本。这里用本次取数（与落库同源）
        的 payload 再拼一段确定性证据卡，保证最终回答里一定出现真实值与口径；
        取数降级、多日区间或非饮食问句一律不追加，避免拿不完整数据下结论。
        """
        if not response or not personal:
            return response
        meta = personal.get("meta") or {}
        if meta.get("kind") != "diet" or meta.get("degraded"):
            return response
        try:
            from agent import data_tools
            card = data_tools.render_diet_evidence({
                "kind": meta.get("kind"),
                "window": meta.get("window") or {},
                "degraded": meta.get("degraded"),
                "data": personal.get("data") or {},
            })
        except Exception as exc:  # 证据卡失败不得影响回答
            logger.warning("饮食实算数据卡渲染失败，按原回答返回: %s", exc)
            return response
        if not card or "本次实算数据（服务端）" in response:
            return response
        return f"{response}\n\n{card}"

    def _stage_personal_data(self, message: str, user_id: int,
                             health_snapshot: dict = None) -> Optional[dict]:
        """Stage 3.6（WP-04）: 个人数据即时取数。

        返回 ``None``（非取数问句）或::

            {"context_text": "...", "deterministic": bool,
             "response": "...", "meta": {...}}

        - ``deterministic=True``：纯取数问句，调用方直接返回 ``response``；
        - 其余情况只用 ``context_text`` 注入 prompt。

        失败/关闭一律返回 None 或降级文本，**不允许**阻断回答主链路。
        """
        try:
            from agent import data_tools
            ctx = data_tools.build_personal_data_context(
                user_id, message, snapshot=health_snapshot)
            if ctx is None:
                return None
            deterministic = bool(ctx["pure_lookup"])
            return {
                "context_text": ctx["text"],
                "deterministic": deterministic,
                "response": data_tools.render_answer(ctx) if deterministic else "",
                # 非确定性回答的后置"实算数据卡"需要原始 payload（不进入 _meta 返回体）
                "data": ctx.get("data") or {},
                "meta": {
                    "kind": ctx["kind"],
                    "kinds": ctx["kinds"],
                    "window": {
                        "start": str(ctx["window"]["start"]),
                        "end": str(ctx["window"]["end"]),
                        "days": ctx["window"]["days"],
                        "label": ctx["window"]["label"],
                    },
                    "degraded": ctx["degraded"],
                    "failed": ctx["failed"],
                    "pure_lookup": ctx["pure_lookup"],
                },
            }
        except Exception as exc:  # 取数失败不得影响问答
            logger.warning("个人数据即时取数阶段失败，按原链路继续: %s", exc)
            return None

    def _stage_nlu_parse(self, message: str) -> str:
        """Stage 4: NLU 饮食解析（检测到饮食相关内容时自动触发）"""
        # 仅对短饮食记录触发：长文本（如食谱生成请求，含"克/蛋白质克数"等词）会误命中关键词
        # 却无法解析出有效餐次，白白消耗一次本地 LLM 调用
        if len(message) > 200:
            return ""
        diet_keywords = ["吃了", "早餐", "午餐", "晚餐", "加餐", "喝了", "个", "碗", "杯", "g", "克"]
        if not any(kw in message for kw in diet_keywords):
            return ""
        try:
            from agent.nlu_parser import NLUParser
            nlu_result = NLUParser.parse(message)
            if not nlu_result.get("meals") or not any(m.get("foods") for m in nlu_result.get("meals", {}).values() if m):
                return ""
            daily_totals = nlu_result.get("daily_totals", {})
            nlu_context = "\n---饮食解析结果（自动识别）---\n"
            for meal_type, meal_data in nlu_result.get("meals", {}).items():
                foods_str = "、".join(
                    f"{f['food_name_matched']}({f['amount_description']})"
                    for f in meal_data.get("foods", [])
                )
                if foods_str:
                    nlu_context += f"{meal_type}: {foods_str}\n"
            if daily_totals:
                nlu_context += f"总计热量: {daily_totals.get('calorie', 0)}kcal | "
                nlu_context += f"蛋白质: {daily_totals.get('protein', 0)}g | "
                nlu_context += f"碳水: {daily_totals.get('carb', 0)}g | "
                nlu_context += f"脂肪: {daily_totals.get('fat', 0)}g\n"
            return nlu_context
        except Exception:
            logger.debug("NLU 上下文构造失败，按无上下文继续")
            return ""

    def _stage_conversation(self, user_id: int, message: str, conversation_id: str, health_snapshot: dict) -> str:
        """Stage 5: 对话管理"""
        if not conversation_id:
            conversation_id = self._store.create_conversation(user_id)
        else:
            self._store.create_conversation(user_id, conversation_id)
        self._store.add_message(conversation_id, "user", message,
                                json.dumps(health_snapshot, ensure_ascii=False))
        return conversation_id

    def _build_messages(self, context: str, kb_context: str, nlu_context: str,
                        context_messages: list, message: str,
                        fewshot_context: str = "") -> list:
        """Stage 6a: 构建 Prompt

        few-shot 历史优质回答（数据飞轮一级）排在知识库之后、NLU 之前：
        先给"权威依据"，再给"本院过去怎么答的"，最后才是当前用户的结构化数据。
        """
        system_prompt = "你是一个专业的健康咨询助手，用中文给出实用的健康建议。\n\n"
        if context:
            system_prompt += f"{context}\n\n"
        if kb_context:
            system_prompt += f"{kb_context}\n\n"
        if fewshot_context:
            system_prompt += f"{fewshot_context}\n\n"
        if nlu_context:
            system_prompt += f"{nlu_context}\n\n"
        # 第 4 条是"数值 grounding"约束：没有它，LLM 会拿自己训练知识里的
        # 数值回答（2026-10-18 审计发现）。实测后果——库里"藕"已修成 47kcal，
        # 但模型可能凭记忆答"约 73kcal"，前面几轮的数据修复到用户眼前就断了。
        # 所以明确要求：有资料必须用资料值，没资料要给范围并标注是通用参考。
        system_prompt += (
            "输出要求：\n"
            "1. 基于上述数据给出具体建议\n"
            "2. 不提供疾病诊断，仅膳食科普\n"
            "3. 用中文回答，条理清晰\n"
            "4. 涉及具体营养数值（热量、蛋白质、碳水化合物、脂肪、GI 等）时，"
            "必须使用上方资料中给出的数值；资料未提供时可给出常见范围，"
            "但须注明'约'并说明是通用参考，不得把记忆中的数值当作权威数据"
        )

        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(context_messages)
        messages.append({"role": "user", "content": message})
        return messages

    def _stage_llm_call(self, messages: list, message: str, health_snapshot: dict, force_fallback: bool) -> Tuple[str, str, int]:
        """Stage 6b: LLM 调用（带降级）"""
        provider = "deepseek"
        force_fallback = force_fallback or os.environ.get("FORCE_FALLBACK", "").lower() in ("true", "1", "yes")
        llm_start = time.time()
        try:
            if force_fallback:
                raise Exception("FORCE_FALLBACK enabled - simulating LLM failure")
            if self._llm:
                response = self._llm.chat(messages)
            else:
                raise ValueError("LLM not initialized")
            llm_time_ms = round((time.time() - llm_start) * 1000)
        except Exception as e:
            llm_time_ms = round((time.time() - llm_start) * 1000)
            provider = "local_fallback"
            # 留痕：本地兜底 = 一次真实降级。route=legacy_pipeline 不是降级
            # marker（is_degraded_route 判 False），所以必须显式标记，
            # 否则 trace 上这次失败与一次正常回答毫无区别。
            try:
                from observability import add_trace_fields
                add_trace_fields(provider="local_fallback",
                                 local_llm_degraded=1)
            except Exception:  # pragma: no cover - 观测不得影响兜底
                pass
            error_msg = str(e).lower()
            if "timeout" in error_msg:
                response = "⚠️ AI 服务响应超时，已切换至本地知识库回答。\n\n"
            elif "auth" in error_msg or "key" in error_msg:
                response = "⚠️ AI 服务认证失败，已切换至本地知识库回答。\n\n"
            elif "rate" in error_msg or "limit" in error_msg:
                response = "⚠️ AI 服务繁忙，已切换至本地知识库回答。\n\n"
            else:
                response = "⚠️ AI 服务暂时不可用，已切换至本地知识库回答。\n\n"
            if self._local_engine:
                response += self._local_engine.answer_health_query(message, health_snapshot)
            else:
                response += "请稍后重试。"
        return response, provider, llm_time_ms

    def _stage_post_process(self, response: str, provider: str) -> str:
        """Stage 7: 后处理（免责声明去重 + 统一添加）"""
        # 注意这里的 `(?:...)` 必须是**分组**，不能写成 `[...]` 字符类。
        # 曾写成 `[免责声明|温馨提示|Disclaimer]` —— 字符类只匹配其中「一个字」，
        # 于是 `【温馨提示：本内容…不构成医疗建议…】` 会从「提」开始匹配、
        # 把「示：…」整段删掉，用户看到半截话「【温馨提」（2026-10-23 实测，
        # 所有回答结尾都受影响）。顺带把包裹的 `【】`/`**` 一起清掉。
        response = re.sub(
            r'\n*[*]{0,2}[【\[]?[*]{0,2}(?:免责声明|温馨提示|Disclaimer)[：:][^\n]*'
            r'(?:不构成医疗建议|仅供参考|慢性病请遵从)[^\n]*\n*',
            '', response, flags=re.IGNORECASE
        )
        response = re.sub(r'\n{3,}', '\n\n', response).strip()
        if provider == "deepseek" and STANDARD_DISCLAIMER not in response:
            response += "\n\n" + STANDARD_DISCLAIMER
        return response

    def _build_retrieve_info(self, kb_raw_results: list) -> list:
        """构建检索信息（用于前端「依据」面板展示）。

        分数键有三种可能，量纲互不相同，不能只看一个：
        - ``similarity``　纯向量余弦（0~1）
        - ``rerank_score``　交叉编码精排分
        - ``score``　　hybrid/rrf 融合分

        **只读 ``similarity`` 会让后两条链路的分数全是 0**（2026-10-18 实测：
        hybrid 路径 5 条命中的相似度全为 0），用户看到「相似度 0.0000」会以为
        检索坏了。因此按顺序回退，并把 ``score_kind`` 一起带出去，
        前端据此决定标「相似度」还是「相关度」。
        """
        if not kb_raw_results:
            return None
        retrieve_info = []
        for r in kb_raw_results:
            score, score_kind = 0.0, "none"
            for key, kind in (("similarity", "similarity"),
                              ("rerank_score", "rerank"),
                              ("score", "rrf")):
                val = r.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    score, score_kind = round(float(val), 4), kind
                    break
            retrieve_info.append({
                "content": r.get("content", "")[:200],
                "similarity": score,
                "score_kind": score_kind,
                "source": r.get("metadata", {}).get("source", ""),
                "category": r.get("metadata", {}).get("category", ""),
            })
        return retrieve_info

    def _build_cache_key(self, agent_name: str, args: tuple, kwargs: dict) -> str:
        """构建缓存键（支持 dict/list 等复杂类型）"""
        cache_key_parts = [agent_name]
        if agent_name == "voice":
            cache_key_parts.append("portion_source_v2")
        # 硬约束指纹进入缓存键：新增/更正/失效/删除记忆后，旧推荐结果不能复用。
        if agent_name in ("diet", "food_recommend"):
            profile = kwargs.get("user_profile") or kwargs.get("profile")
            if profile is None:
                for arg in args:
                    if isinstance(arg, dict):
                        profile = arg
                        break
            uid = kwargs.get("user_id")
            if not uid and isinstance(profile, dict):
                uid = profile.get("user_id") or profile.get("id")
            try:
                from guardrails.hard_constraints import constraint_fingerprint
                fp = constraint_fingerprint(uid, profile)
            except Exception:
                fp = "unavailable"
            cache_key_parts.append(f"hard_constraint={fp}")
        for arg in args:
            if isinstance(arg, (str, int, float)):
                cache_key_parts.append(str(arg))
            elif isinstance(arg, (dict, list, tuple)):
                cache_key_parts.append(json.dumps(arg, sort_keys=True, ensure_ascii=False))
        for k, v in sorted(kwargs.items()):
            if isinstance(v, (str, int, float)):
                cache_key_parts.append(f"{k}={v}")
            elif isinstance(v, (dict, list, tuple)):
                cache_key_parts.append(f"{k}={json.dumps(v, sort_keys=True, ensure_ascii=False)}")
        return str(hash("|".join(cache_key_parts)))

    def process(self, agent_name: str, *args, **kwargs) -> Any:
        """通用 Agent 调用入口（含缓存 + 统计 + 降级 + A/C双模式调度）

        新增支持：从 kwargs 中提取 high_performance 参数，走 ModeRouter 双模式：
          - True:  高性能模式，直接 C 方案云端生成，跳过校验（演示用快）
          - False: 正常模式，模板召回→本地改写(A)→失败回退C方案

        支持的 agent_name（4个结构化功能）：
          - diet           → func_type: diet_plan
          - food_recommend → func_type: food_recommend
          - exercise       → func_type: exercise
          - nutrition      → 保留原有 Agent（无ModeRouter，走旧逻辑）
        """
        start = time.time()

        # 提取 high_performance 开关（不参与缓存键，避免相同输入不同模式都查缓存）
        high_performance = bool(kwargs.pop("high_performance", False))

        # 缓存键提取（支持 dict/list 等复杂类型）
        params_hash = self._build_cache_key(agent_name, args, kwargs)

        # 读缓存
        user_id = kwargs.get("user_id", 0) or (args[0] if args and isinstance(args[0], int) else 0)
        cached = get_cached_agent_result(agent_name, user_id, params_hash)
        if cached is not None and not high_performance:
            # 高性能模式不读缓存，保证速度演示新鲜结果
            return cached

        # ============== 4 个结构化功能走 ModeRouter 双模式 ==============
        ROUTER_MAP = {
            "diet":           "diet_plan",
            "food_recommend": "food_recommend",
            "exercise":       "exercise",
        }
        func_type = ROUTER_MAP.get(agent_name)

        if func_type and self._mode_router and not kwargs.get("_force_old_pipeline", False):
            # --- 参数解包 & 路由分发 ---
            router_kwargs = self._extract_router_kwargs(agent_name, args, kwargs)
            router_kwargs["func_type"] = func_type
            router_kwargs["high_performance"] = high_performance

            router_start = time.time()
            try:
                router_result = self._mode_router.route(**router_kwargs)
                result = router_result.get("result")
                route = router_result.get("route", "")
                mode = router_result.get("mode", "")
                success = True
                is_llm_fail = False
                is_fallback = route == "C_fallback" or route == "A_template_local" and not router_result.get("validation", {}).get("passed", True)

                # 包装 result，注入模式元信息（前端可展示但不影响数据）
                if isinstance(result, dict):
                    result["_meta"] = {
                        "high_performance": high_performance,
                        "mode": mode,
                        "route": route,
                        "timing_ms": router_result.get("timing_ms", {}),
                        "validation": router_result.get("validation", {}),
                        "trace": router_result.get("trace", []),
                    }
                elapsed = time.time() - start
                self._record_stat(agent_name, success, elapsed, is_llm_fail, is_fallback)

                # 三组件校验（安全拦截→数值检查→事实校验）；BLOCK 时替换为安全响应
                result = self._validate_and_guard(agent_name, func_type, result,
                                                  high_performance, router_result,
                                                  kwargs, args)

                # 写缓存（正常模式读缓存；高性能模式也写，供后续正常模式复用，保证演示新鲜结果）
                # 硬约束拦截结果不写缓存：约束被更正/删除后必须能立即重新生成。
                if success and not (isinstance(result, dict)
                                    and result.get("hard_constraint_blocked")):
                    cache_agent_result(agent_name, user_id, params_hash, result)

                return result
            except Exception as e:
                # Router 执行失败，走旧逻辑兜底。
                # 2026-10-16 起不再静默：A/C 双模式、模板召回、能力判定全在
                # ModeRouter 内，这里一旦长期静默抛错，系统会悄悄退化成
                # "纯 legacy 流水线"而指标/日志毫无痕迹（此前裸 pass）。
                # 补 warning 日志 + router_fails 计数（/health 可见）+ router_error trace 列。
                logger.warning(
                    "ModeRouter 路由失败，回退旧流水线: agent=%s func_type=%s err=%s",
                    agent_name, func_type, e)
                self._stats.setdefault(agent_name, {
                    "calls": 0, "success": 0, "total_time": 0,
                    "llm_fails": 0, "fallbacks": 0, "router_fails": 0,
                })
                self._stats[agent_name]["router_fails"] = \
                    self._stats[agent_name].get("router_fails", 0) + 1
                try:
                    from observability import add_trace_fields
                    add_trace_fields(router_error=str(e)[:300])
                except Exception:
                    pass

        # ============== 原有流水线（其他 Agent / Router 失败时回退） ==============
        agent = self._agents.get(agent_name)
        if not agent:
            raise ValueError(f"Unknown agent: {agent_name}")

        try:
            result = agent(*args, **kwargs)
            success = True
            is_llm_fail = False
            is_fallback = False
        except Exception as e:
            # 降级：尝试本地引擎
            success = False
            is_llm_fail = True
            is_fallback = True
            if self._local_engine:
                result = self._unified_fallback(agent_name, kwargs, args)
            else:
                raise e

        elapsed = time.time() - start
        self._record_stat(agent_name, success, elapsed, is_llm_fail, is_fallback)

        # 三组件校验（qa 文本类结果走安全拦截+数值+事实；其他 agent 仅安全拦截）
        result = self._validate_and_guard(agent_name, func_type, result,
                                          high_performance, None, kwargs, args)

        # 写缓存（正常模式读缓存；高性能模式也写，供后续正常模式复用）
        if success and not (isinstance(result, dict)
                            and result.get("hard_constraint_blocked")):
            cache_agent_result(agent_name, user_id, params_hash, result)

        return result

    # ---------- 三组件校验（安全拦截→数值检查→事实校验） ----------
    def _validate_and_guard(self, agent_name: str, func_type: Optional[str],
                            result: Any, high_performance: bool,
                            router_result: Optional[dict], kwargs: dict,
                            args: tuple = ()) -> Any:
        """在返回结果前执行校验流水线：
        - 个人硬约束 BLOCK → 替换为可解释的拦截说明（不依赖模型校验器）
        - 安全风险 BLOCK → 替换为安全响应
        - 数值/事实问题 → 附加到 _meta.validation（不阻断）
        - 仅对 4 个健康功能做完整校验；其他 agent 只做安全拦截
        """
        # 判断是否为核心健康功能
        func = func_type or ("qa" if agent_name in ("judge", "chat", "qa") else agent_name)

        # 个人硬约束必须先于任何内容返回判定，且不得因为校验器缺失而跳过。
        try:
            from guardrails.hard_constraints import (
                CHECKED_FUNCS as _HC_FUNCS,
                enforce_hard_constraints as _enforce_hc,
            )
            if func in _HC_FUNCS:
                profile = kwargs.get("user_profile") or kwargs.get("profile")
                if profile is None:
                    for arg in args:
                        if isinstance(arg, dict):
                            profile = arg
                            break
                uid = kwargs.get("user_id")
                if not uid and isinstance(profile, dict):
                    uid = profile.get("user_id") or profile.get("id")
                constraint = _enforce_hc(result, user_id=uid,
                                         user_profile=profile, func_type=func)
                if constraint.blocked:
                    logger.warning(
                        "[硬约束] agent=%s func=%s reason=%s 命中=%d",
                        agent_name, func, constraint.reason,
                        len(constraint.violations))
                    return {
                        "blocked": True,
                        "hard_constraint_blocked": True,
                        "reason": "hard_constraint_violation",
                        "message": constraint.message,
                        "violations": [v.__dict__ for v in constraint.violations],
                        "_meta": {"hard_constraint": constraint.as_dict()},
                    }
        except Exception as e:
            # 约束检查本身异常时也不放行：宁可拒绝，不可当作无约束。
            logger.warning("[硬约束] 检查异常，保守拒绝：%s", e)
            return {
                "blocked": True,
                "hard_constraint_blocked": True,
                "reason": "constraint_unavailable",
                "message": "已保守拒绝：暂时无法读取您的过敏与疾病禁忌信息，"
                           "为避免冲突，本次不生成具体饮食推荐。请稍后重试。",
                "violations": [],
            }

        if not self._validator:
            return result
        # 需要人群/慢病信息
        target_crowd, chronic = self._extract_validation_context(agent_name, kwargs)
        if func not in ("qa", "diet_plan", "food_recommend", "exercise"):
            # 其他 agent 仅安全拦截
            try:
                safety = self._validator.safety.check_json(result, target_crowd, chronic)
                issues = safety.get("issues") or []
                blocked = (safety.get("level") == "block"
                           and bool(settings.VALIDATOR_BLOCK_SAFETY))
                # 同样要留痕：article / weekly 等 agent 的拦截也是护栏 block 率的一部分
                self._publish_guard_trace(
                    source="agent_json", func_type=func,
                    decision="block" if blocked else "allow",
                    blocked=blocked, issue_count=len(issues),
                    masked_count=sum(
                        1 for i in issues
                        if isinstance(i, dict) and i.get("severity") == "masked"),
                )
                if blocked:
                    logger.warning(f"[校验-安全拦截] agent={agent_name} 检测到高风险内容，已替换响应")
                    return self._validator.safety.build_safe_response("qa", result, issues)
            except Exception as e:
                logger.debug(f"[校验异常] {e}")
            return result

        # 核心功能：完整校验链
        kb_context = ""
        try:
            # 注意括号：原写法 `a and b or c` 等价于 `(a and b) or c`，
            # 会让"有 goal 但 retriever 为空"时仍进入检索分支。
            if self._retriever and (kwargs.get("question") or kwargs.get("goal")):
                q = kwargs.get("question") or kwargs.get("goal") or ""
                hits = self._retriever.search(q, top_k=3, target_crowd=target_crowd or None)
                # 与注入 prompt 的上下文使用**同一个装配器**，
                # 保证"模型读到的 == 事实校验看到的"（改造前是两份不同格式的拼接）。
                kb_context = build_knowledge_context(hits, header="").text
        except Exception:
            logger.debug("知识上下文构造失败，按无知识继续")
            pass

        try:
            v = self._validator.validate(func, result, target_crowd, chronic, kb_context)
        except Exception as e:
            logger.debug(f"[校验流水线异常] {e}")
            return result

        # BLOCK → 替换为安全响应
        if v.get("blocked") and settings.VALIDATOR_BLOCK_SAFETY:
            logger.warning(f"[校验-拦截] {agent_name} 高风险内容已替换响应 | issues={len(v.get('issues', []))}")
            self._publish_guard_trace(
                source="agent_validate", func_type=func,
                decision="block", blocked=True,
                issue_count=len(v.get("issues", [])),
                masked_count=sum(
                    1 for i in (v.get("issues") or [])
                    if isinstance(i, dict) and i.get("severity") == "masked"),
                validation_level=str(v.get("level") or ""),
            )
            return self._validator.safety.build_safe_response(func, result, v.get("issues", []))

        # 校验通过也要留痕：allow 的记录与 block 同样重要 ——
        # 「护栏 block 率」的分母是全部请求，只记 block 会让指标无法解读。
        self._publish_guard_trace(
            source="agent_validate", func_type=func,
            decision="allow", blocked=False,
            issue_count=len(v.get("issues", [])),
            masked_count=sum(
                1 for i in (v.get("issues") or [])
                if isinstance(i, dict) and i.get("severity") == "masked"),
            validation_level=str(v.get("level") or ""),
        )

        # 非阻断 → 附加校验信息到 _meta
        if isinstance(result, dict):
            if "_meta" not in result:
                result["_meta"] = {}
            result["_meta"]["validation"] = {
                **(result["_meta"].get("validation", {}) if isinstance(result["_meta"].get("validation"), dict) else {}),
                "validator": {
                    "level": v.get("level"),
                    "passed": v.get("passed"),
                    "safety": {"level": v.get("safety", {}).get("level")},
                    "numeric": {"severity": v.get("numeric", {}).get("severity")},
                    "fact": {"severity": v.get("fact", {}).get("severity")},
                    "issues": [i.get("message", "") for i in v.get("issues", [])][:5],
                },
            }
        return result

    def _extract_validation_context(self, agent_name: str, kwargs: dict) -> tuple:
        """从 kwargs 提取人群与慢病信息（用于校验）"""
        user_profile = kwargs.get("user_profile") or {}
        if not isinstance(user_profile, dict):
            user_profile = {}
        crowd = user_profile.get("crowd_type") or user_profile.get("crowdType") or ""
        if not crowd:
            crowd = kwargs.get("crowd_type", "") or kwargs.get("target_crowd", "")
        chronic = kwargs.get("chronic_diseases") or user_profile.get("chronic_diseases") or []
        if isinstance(chronic, str):
            chronic = [chronic]
        return crowd, chronic

    @staticmethod
    def _publish_guard_trace(*, source: str, func_type: str, decision: str,
                             blocked: bool, issue_count: int,
                             masked_count: int = 0,
                             validation_level: Optional[str] = None) -> None:
        """把护栏裁决写进请求级 trace（字段口径与 guardrails.pipeline 对齐）。

        **为什么需要它**：服务里有两条护栏路径，端点层
        ``guardrails.guard_output()`` 自带留痕，但 agent 侧
        （``_guard_qa_response`` / ``_validate_and_guard``）没有。
        后果是 P0-2 的「护栏 block 率」只覆盖边缘分支，
        **流量最大的 QA / 各健康 agent 主链路一次都没计入**。
        这里统一收口，``guard_source`` 区分路径，便于指标分组排查。

        观测失败一律静默 —— 埋点不能影响裁决与返回。
        """
        try:
            from observability import add_trace_fields
            fields: Dict[str, Any] = {
                "guard_source": source,
                "guard_func_type": func_type,
                "guard_decision": decision,
                "guard_blocked": 1 if blocked else 0,
                "guard_issue_count": issue_count,
                "guard_masked_count": masked_count,
            }
            if validation_level is not None:
                fields["validation_level"] = validation_level
            add_trace_fields(**fields)
        except Exception:  # pragma: no cover - 观测不得影响裁决
            pass

    def _guard_qa_response(self, response: str, target_crowd: str = "",
                           chronic: list = None, user_id: Any = None,
                           user_profile: Any = None) -> str:
        """qa 文本结果安全拦截：检测到高风险内容时替换为安全响应（不阻断正常回答）

        **留痕必须在这里补**（曾经缺失，导致最大流量路径没有护栏指标）
        -----------------------------------------------------
        服务里有**两条**护栏路径，字段口径必须一致，否则指标是偏的：

        1. 端点层 ``guardrails.guard_output()`` —— 统一出口，
           内部 ``_publish_trace`` 写 ``guard_*`` 字段；
        2. **本条**（QA 主链路）—— 直接调 ``safety.check()``。

        改造前本条路径**不写任何留痕**，于是：
        P0-2 的「护栏 block 率」指标只覆盖透传母稿 / 食谱 / SSE 等边缘分支，
        **流量最大的 QA 主链路一次都没计入** —— 指标看起来在采集，
        实际上采的是小样本。这与 trace contextvar 断链是两类不同的坑：
        那个是"写了但丢了"，这个是"根本没写"。

        字段与 ``guardrails.pipeline._publish_trace`` 对齐，
        ``guard_source`` 用 ``qa_inline`` 区分路径（便于指标分组排查）。
        """
        if not response or not isinstance(response, str):
            return response
        # 个人硬约束：问答里的饮食建议同样必须在返回前检查；
        # 读取失败时保守拒绝，而不是继续返回可能冲突的内容。
        try:
            from guardrails.hard_constraints import (
                enforce_hard_constraints as _enforce_hc,
            )
            constraint = _enforce_hc(response, user_id=user_id,
                                     user_profile=user_profile, func_type="qa")
            if constraint.blocked:
                logger.warning(
                    "[硬约束] qa 拦截 reason=%s 命中=%d",
                    constraint.reason, len(constraint.violations))
                self._publish_guard_trace(
                    source="qa_inline", func_type="qa", decision="block",
                    blocked=True, issue_count=len(constraint.violations),
                    masked_count=0)
                return constraint.message
        except Exception as e:
            logger.warning("[硬约束] qa 检查异常，保守拒绝：%s", e)
            return ("已保守拒绝：暂时无法读取您的过敏与疾病禁忌信息，"
                    "为避免冲突，本次不生成具体饮食建议。请稍后重试。")
        if not self._validator:
            return response
        try:
            safety = self._validator.safety.check(response, target_crowd, chronic or [])
            issues = safety.get("issues") or []
            blocked = (safety.get("level") == "block"
                       and bool(settings.VALIDATOR_BLOCK_SAFETY))
            self._publish_guard_trace(
                source="qa_inline", func_type="qa",
                decision="block" if blocked else "allow",
                blocked=blocked, issue_count=len(issues),
                masked_count=sum(
                    1 for i in issues
                    if isinstance(i, dict) and i.get("severity") == "masked"),
            )
            if blocked:
                logger.warning(f"[校验-安全拦截] qa 检测到高风险内容，已替换响应")
                return self._validator.safety.build_safe_response("qa", response, issues)
        except Exception as e:
            logger.debug(f"[qa安全拦截异常] {e}")
        return response

    # ---------- ModeRouter 参数解包（从 args/kwargs 还原为命名参数） ----------
    def _extract_router_kwargs(self, agent_name: str, args: tuple, kwargs: dict) -> dict:
        """把 orchestrator.process 的位置参数按 agent 映射成 ModeRouter 需要的命名参数。

        A1（2026-10-15）：本方法曾自己维护一份映射，与 dispatcher
        ``build_capability_call`` 双份并行——orchestrator 侧漏传 user_id
        导致记忆注入/按用户 prompt 覆盖静默失效。现已委托
        ``dispatcher.route_kwargs_from_args``（唯一事实源），此处只转发。
        """
        from agent.dispatcher import route_kwargs_from_args
        return route_kwargs_from_args(agent_name, args, kwargs)

    def parse_meal(self, text: str, meal_type: str = "") -> dict:
        """解析自然语言饮食描述，返回结构化营养数据

        参数:
            text: 自然语言描述，如 "早餐吃了2个鸡蛋和1碗燕麦"
            meal_type: 可选，指定餐次类型（"早餐"/"午餐"/"晚餐"）

        返回:
            包含结构化食物项、营养总计、警告信息的 JSON
        """
        return self.process("nlu_parse", text, meal_type)

    def _unified_fallback(self, agent_name: str, kwargs: dict, args: tuple) -> Any:
        """统一离线兜底 — 通过注册表分发，新增 Agent 只需注册对应 handler"""
        handler = self._fallback_handlers.get(agent_name)
        if handler:
            return handler(args, kwargs)

        if not self._local_engine:
            return {
                "error": f"Agent {agent_name} 调用失败，无可用兜底引擎",
                "fallback": True,
                "template_type": "none",
            }

        return {
            "error": f"Agent {agent_name} 调用失败，本地兜底暂不支持此场景",
            "fallback": True,
            "template_type": "generic_fallback",
        }

    def extract_memory(self, user_id: int, messages: list) -> dict:
        """提取用户长期记忆（v1.0 旧系统对外入口）"""
        if self._memory_extractor and isinstance(user_id, int) and user_id > 0:
            return self._memory_extractor.extract_from_dialogue(user_id, messages)
        return {}


# 全局单例
orchestrator = AgentOrchestrator()
