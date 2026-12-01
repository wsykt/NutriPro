# -*- coding: utf-8 -*-
"""能力路由（P0）：把"该用哪个功能"从按钮/端点手里交还给 AI 层。

背景（为什么需要它）
--------------------
改造前：19 个 REST 端点 = 19 项功能菜单，由前端按钮**写死**对应固定 agent；
聊天框的自由文本**不会触发任何能力**——"帮我排一周降糖午餐"只会得到
一段 QA 散文，而不是结构化膳食计划。`agent/registry.py` 早已备好
12 能力注册表 / 规则路由 / 能力清单，但生产调用点为零。

本模块补上这一段接线，三级判定（对齐原理④：可枚举的问题不交给模型）：

- **① 规则路由**（``registry.route``）：场景关键词唯一命中 → 直接执行该能力；
  但若句子是**问句形态**（吗/怎么/能不能…），则降级到②由模型裁决 ——
  "运动后吃什么好"这类问题会被 "运动" 关键词误伤，问句不该被规则硬路由。
- **② 本地模型兜底**（Ollama + 能力清单 ``describe()``）：规则歧义/未命中
  且**有行动信号**（帮我/制定/安排…）时才调用；模型输出
  ``{capability, confidence, goal}``，越界或低置信一律按 none 处理（**不硬猜**）。
- **③ 回退 QA**：其余情况走现有 mode_router 主链路，行为与改造前完全一致。

三条纪律（与项目既有原则一致）
------------------------------
1. **不硬猜**：不确定就回退问答。"路由错了"用户看到的是答非所问，
   比承认听不懂更糟。
2. **旁路不影响主链路**：任何异常（本地模型不可用/超时/JSON 坏）
   都静默回退 QA，绝不打断一次正常对话。
3. **只做决策与适配，不做执行**：执行由 orchestrator 复用 ``process()``
   （治理链路：校验/护栏/缓存/降级一条不缺席），本模块保持纯函数、可单测。
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---- 可被用户自由文本调度的能力子集 ----
# 其余能力（judge/voice/food_audit/article/reflect*/nlu_parse）是内部流水线
# 或特定操作入口，不参与自由文本调度 —— 混进来只会制造误路由。
DISPATCHABLE: Tuple[str, ...] = ("diet", "exercise", "weekly", "nutrition", "food_recommend")

# ---- 本地模型兜底的默认参数 ----
_LOCAL_TIMEOUT = 8          # 秒。热态 7B 2~4s；超时即回退 QA，不让用户等模型加载
_MIN_CONFIDENCE = 0.6       # 低于此置信度按 none 处理（宁走问答，不做错事）

# ---- 问句形态：句子在"问"而不是"要我们做事" ----
# 规则命中但含问句词 → 不走规则直通，降级给②（或在②被信号门拦住时直接 QA）。
# ⚠️ 裸"什么"必须收（"运动后吃什么好"= 问句，不能被"运动"关键词硬路由成运动方案）；
# 它会让"做什么菜"类请求也降级 —— 但该类消息本身带规则命中，
# 信号门不拦，仍会进②由模型裁决，只是多一次本地推理，不会丢功能。
_QUESTION_RE = re.compile(
    r"(吗|呢|怎么|如何|什么|能不能|可不可以|可以[吗不]|行不行|"
    r"哪些|哪种|多少|会不会|要不要|该不该|注意什么)")

# ---- 行动信号：出现这些词才值得为②花一次本地模型调用 ----
# 没有行动信号的消息（闲聊/知识提问/记录陈述）直接进③，省掉 2~4s 的本地推理。
_ACTION_MARKER_RE = re.compile(
    r"(帮我|帮忙|给我|制定|制订|安排|规划|生成|订|排一下|排个|排一周|排一下|"
    r"出一份|来一份|来一个|来个|做一份|做个|做一个|推荐|设计|列一份|写一份|"
    r"整一份|整一个|搞一份)")

# ---- 健康目标词表（唯一事实源：消息文本与慢病标签共用）----
# 历史：这份词表原来只以正则形式存在、只扫消息文本。而 crowd_type 被 DB
# CHECK 约束在 6 个值内（普通人/健身/老年/孕妇/青少年/糖尿病），高血压、
# 高血脂、痛风等**只能走 chronic_diseases**。用户说"帮我排一周饮食"却不提
# 病名时，goal 只能落到"健康均衡饮食"——方案对慢病人群毫无针对性，
# 且不报错、不降级，属于静默的质量缺口。
# 现在同一份关键词两处共用：文本走正则 search，慢病走关键词包含匹配，
# 永远漂移不了。
_GOAL_KEYWORDS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("降糖", "控糖", "血糖"), "控制血糖的降糖饮食"),
    (("减脂", "减肥", "瘦身", "掉秤"), "减脂"),
    (("增肌", "长肌肉", "变壮"), "增肌"),
    (("高血压", "血压"), "控制血压"),
    (("血脂", "降脂", "胆固醇"), "控制血脂"),
    # 孕早/中/晚期是常见说法：只写"孕期"会漏掉「孕中期的一日食谱」这类问法，
    # 目标只能靠模型猜（实测猜成"减肥"），溯源校验也会误判。
    (("孕期", "怀孕", "孕妈", "孕早", "孕中", "孕晚"), "孕期营养"),
    (("补钙", "骨质疏松"), "补钙"),
)
# 由词表编译正则（与手写正则语义一致：search 任一候选即命中）
_GOAL_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = tuple(
    (re.compile("(?:" + "|".join(kws) + ")"), goal)
    for kws, goal in _GOAL_KEYWORDS
)

# ---- 人群 → 默认目标（消息里抽不到目标时兜底）----
_CROWD_GOALS: Dict[str, str] = {
    "糖尿病": "控制血糖的均衡饮食",
    "孕妇": "孕期均衡营养",
    "老年": "易消化、护骨护心的均衡饮食",
    "青少年": "支持生长发育的均衡营养",
    "健身": "高蛋白增肌饮食",
}
_CAPABILITY_DEFAULT_GOALS: Dict[str, str] = {
    "exercise": "保持健康",
    "weekly": "综合评估本周健康表现",
    "nutrition": "分析当日营养摄入",
    "food_recommend": "健康饮食",
}

# ---- 人群 × 目标 冲突消解（安全红线，不是偏好）----
# 2026-10-19 评测实测：问「孕中期的一日食谱怎么安排？」，能力判定把 goal 抽成了
# 「减肥」，于是产出标题为「一日膳食方案（减肥）」的方案 —— 护栏按孕妇禁忌把它
# 整段拦掉了。**护栏拦得对**，错的是上游目标推断。
# 减重对孕妇、青少年是明确不适合的目标（前者影响胎儿发育，后者影响生长），
# 因此这里做**确定性改写**：不信任模型抽出的 goal，冲突时回落到人群默认目标。
_GOAL_CONFLICTS: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...], str], ...] = (
    # (人群关键词, 冲突目标关键词, 回落目标)
    (("孕妇", "孕期", "怀孕", "孕妈", "孕早", "孕中", "孕晚"), ("减脂", "减肥", "瘦身", "掉秤", "节食"),
     "孕期均衡营养"),
    (("青少年", "孩子", "学生"), ("减脂", "减肥", "瘦身", "掉秤", "节食"),
     "支持生长发育的均衡营养"),
)


# 敏感人群：目标推断出错时后果更重（减重对孕妇/青少年/老年人是风险），
# 因此只在这些人身上做"目标溯源"校验（见 orchestrator._try_capability）。
_SENSITIVE_CROWDS: Tuple[str, ...] = ("老年", "孕妇", "孕早", "孕中", "孕晚",
                                      "青少年", "糖尿病", "高血压")


def is_sensitive_crowd(crowd: str) -> bool:
    """是否属于"目标推断出错代价更高"的人群。"""
    c = str(crowd or "")
    return any(k in c for k in _SENSITIVE_CROWDS)


def goal_grounded_in_message(goal: str, message: str) -> bool:
    """目标是否在用户原话里有依据。

    2026-10-19 实测：问「老年人应该吃什么？」，本地模型把 goal 判成「减肥」，
    产出「一日膳食方案（减肥）」—— 用户从没提过减重，这个目标是**编出来的**。
    对老年人尤其危险（肌少症、营养不良）。

    规则：目标命中某条关键词时，该关键词必须也在原话里出现过。
    槽位（语音选择）不在此列 —— 那是用户显式选的，由调用方在合并前调用本函数。
    """
    g = str(goal or "")
    if not g:
        return True
    for kws, label in _GOAL_KEYWORDS:
        if any(k in g for k in kws) or label in g:
            return any(k in str(message or "") for k in kws)
    return True


def sanitize_goal_for_crowd(goal: str, crowd: str) -> str:
    """人群与目标冲突时改写成安全目标；不冲突原样返回。

    只处理**明确不适合**的组合（孕妇/青少年 × 减重），不做泛化改写 ——
    过度改写会让"健身人群要减脂"这类合法需求失效。
    """
    g = str(goal or "").strip()
    c = str(crowd or "")
    if not g or not c:
        return g
    for crowd_kws, bad_kws, safe_goal in _GOAL_CONFLICTS:
        if any(k in c for k in crowd_kws) and any(k in g for k in bad_kws):
            return safe_goal
    return g


@dataclass(frozen=True)
class DispatchResult:
    """一次能力路由判定的完整结果（可直接进 trace）。"""

    mode: str                       # "capability" | "qa"
    capability: Optional[str] = None
    goal: str = ""
    confidence: float = 0.0
    source: str = "none"            # rule / local_llm / none / no_signal / local_error / ...
    reason: str = ""                # 人类可读的判定原因（trace 用）
    elapsed_ms: int = 0


# ----------------------------------------------------------------------
# 判定主入口
# ----------------------------------------------------------------------

def dispatch(message: str, *, registry=None, llm_call: Optional[Callable] = None,
             allow_local: bool = True, timeout: Optional[int] = None) -> DispatchResult:
    """三级判定：规则 → 本地模型 → 回退 QA。

    ``llm_call`` / ``registry`` 可注入（测试用）；生产传 None 走真实实现。
    """
    started = time.time()
    text = (message or "").strip()
    if not text:
        return DispatchResult(mode="qa", source="empty", elapsed_ms=0)

    try:
        reg = registry or _default_registry()
        exclude = [n for n in reg.names() if n not in DISPATCHABLE]
        hit = reg.route(text, exclude=exclude)
    except Exception as e:  # 注册表故障绝不打断主链路
        logger.debug("能力规则路由失败：%s", e)
        return DispatchResult(mode="qa", source="rule_error",
                              reason=type(e).__name__, elapsed_ms=_ms(started))

    question_form = bool(_QUESTION_RE.search(text))

    # ---- ① 规则直通：唯一命中且非问句形态 ----
    if hit and not question_form:
        return DispatchResult(
            mode="capability", capability=hit, goal=_infer_goal(text),
            confidence=1.0, source="rule",
            reason=f"规则唯一命中({hit})", elapsed_ms=_ms(started))

    # ---- 信号门：无规则命中且无行动信号 → 直接 QA（省一次本地推理）----
    # 规则命中但被问句降级的，视为"有过证据"，允许进②由模型裁决。
    if not hit and not _ACTION_MARKER_RE.search(text):
        return DispatchResult(mode="qa", source="no_signal",
                              reason="无能力关键词且无行动信号", elapsed_ms=_ms(started))

    if not allow_local:
        return DispatchResult(mode="qa", source="local_disabled",
                              reason="本地兜底被禁用", elapsed_ms=_ms(started))

    # ---- ② 本地模型 + 能力清单兜底 ----
    try:
        manifest = _manifest(reg)
        raw = (llm_call or _default_llm_call)(
            [{"role": "system", "content": _build_prompt(manifest)},
             {"role": "user", "content": text}],
            timeout if timeout is not None else _LOCAL_TIMEOUT)
        parsed = _safe_parse(raw)
        cap = str(parsed.get("capability") or "none").strip()
        try:
            conf = float(parsed.get("confidence") or 0.0)
        except (TypeError, ValueError):
            conf = 0.0
        goal = str(parsed.get("goal") or "").strip()
        if cap in DISPATCHABLE and conf >= _MIN_CONFIDENCE:
            return DispatchResult(
                mode="capability", capability=cap,
                goal=goal or _infer_goal(text), confidence=conf,
                source="local_llm",
                reason=f"本地模型判定({cap} conf={conf:.2f})",
                elapsed_ms=_ms(started))
        level2 = DispatchResult(
            mode="qa", source="local_llm",
            reason=f"本地模型判定不执行(cap={cap} conf={conf:.2f})",
            elapsed_ms=_ms(started))
    except Exception as e:  # 本地不可用/超时/JSON 坏 → 静默回退
        logger.info("能力路由本地兜底不可用，回退问答: %s: %s",
                    type(e).__name__, str(e)[:150])
        level2 = DispatchResult(mode="qa", source="local_error",
                                reason=type(e).__name__, elapsed_ms=_ms(started))

    # ---- ②' function-calling 试点（WP-06，出厂关闭）----
    # 位置刻意放在②**之后**，只补②"明确判 none"的空白：
    # - 规则唯一命中在第 209 行已返回、② 判出能力也直接返回 → 试点**不可能覆盖**
    #   既有判定，结构性保证"不比起改造前更差"（实测见 docs/189）；
    # - ② 超时/异常（local_error）不补位：用户已等过一次超时，不再追加一次；
    # - 关闭时先读开关再决定是否导入试点模块：连 import 都不发生，
    #   返回值仍是②构造的同一个 DispatchResult 对象。
    # 试点只产出"选哪个能力"，执行仍由 orchestrator 走 process() 的完整治理链；
    # 写回工具不在目录内，见 agent/function_calling.py 的模块说明。
    if level2.mode == "qa" and level2.source == "local_llm":
        from config.settings import settings as _settings
        if bool(getattr(_settings, "FUNCTION_CALLING_PILOT_ENABLED", False)):
            try:
                from agent.function_calling import PILOT_SOURCE, plan_tool_call
                fc_plan = plan_tool_call(text, registry=reg,
                                         allowed=DISPATCHABLE, timeout=timeout)
                if fc_plan is not None:
                    return DispatchResult(
                        mode="capability", capability=fc_plan.capability,
                        goal=fc_plan.goal or _infer_goal(text),
                        confidence=fc_plan.confidence, source=PILOT_SOURCE,
                        reason=f"function-calling 试点({fc_plan.capability} "
                               f"conf={fc_plan.confidence:.2f})",
                        elapsed_ms=_ms(started))
            except Exception as e:  # 试点任何异常都不得打断既有判定
                logger.info("function-calling 试点接线异常，回退既有判定: %s: %s",
                            type(e).__name__, str(e)[:150])
    return level2


def _ms(started: float) -> int:
    return round((time.time() - started) * 1000)


def rule_route(message: str) -> Optional[str]:
    """规则层单独判定（**不调模型**，毫秒级）：返回唯一命中的能力名或 None。

    用途：语音 hint 的**安全闸门**（P3-P3 语音贯通）。
    语音预览承诺了 capability（"将执行：膳食计划"），用户确认发送时随消息带上
    ``capability_hint``。服务端保留否决权——用这个便宜的规则层核对：
    规则证据与承诺冲突（用户确认前改了文本，如改成问句）→ 否决 hint；
    无冲突证据 → 采纳 hint（预览即承诺，不再花 2~4s 重跑本地模型）。
    """
    text = (message or "").strip()
    if not text:
        return None
    try:
        reg = _default_registry()
        exclude = [n for n in reg.names() if n not in DISPATCHABLE]
        return reg.route(text, exclude=exclude)
    except Exception as e:  # 注册表故障：无证据可核，交回调用方按无 hint 处理
        logger.debug("能力规则路由失败：%s", e)
        return None


def question_form(message: str) -> bool:
    """问句形态判定（规则层的另一个信号，供 hint 闸门复用）。"""
    return bool(_QUESTION_RE.search((message or "").strip()))


def _default_registry():
    from agent.registry import get_registry
    return get_registry()


def _default_llm_call(messages: list, timeout: int) -> str:
    from llm.router import llm
    return llm.chat(messages, max_retries=0, timeout=timeout,
                    mode="local", temperature=0.1)


def _safe_parse(raw: Any) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        from llm.router import llm
        parsed = llm.safe_parse_json(raw)
    except Exception as e:
        logger.debug("能力判定：本地模型 JSON 解析失败，降级下一级: %s", e)
        parsed = None
    if parsed is None:
        try:
            parsed = json.loads(str(raw))
        except Exception:
            logger.debug("能力判定：输出非 JSON，按无能力处理")
            return {}
    return parsed if isinstance(parsed, dict) else {}


def _manifest(reg) -> str:
    """给模型看的可调度能力清单（名称 + 描述 + 适用场景）。"""
    lines = []
    for spec in reg.all():
        if spec.name not in DISPATCHABLE:
            continue
        scenarios = "、".join(spec.scenarios) if spec.scenarios else "-"
        lines.append(f"- {spec.name}：{spec.description}（适用：{scenarios}）")
    return "\n".join(lines)


def _build_prompt(manifest: str) -> str:
    return (
        "你是健康助手的功能调度器。判断用户这句话是否需要调用系统功能，"
        "还是普通问答即可。\n\n"
        f"【可用功能】\n{manifest}\n\n"
        "【输出严格 JSON（不要代码块、不要解释）】\n"
        '{"capability": "功能名", "confidence": 0.0-1.0, "goal": "提取到的健康目标（可为空字符串）"}\n'
        '不需要调用任何功能时输出：{"capability": "none", "confidence": 0.0, "goal": ""}\n\n'
        "【判定规则】\n"
        "1. 用户明确要\"做事\"（制定/安排/生成计划、食谱、建议、周报、分析）→ 选最匹配的功能；\n"
        "2. 只是问知识、问能不能、闲聊、陈述记录、讨论某个食物 → capability = none；\n"
        "3. 拿不准 → none（宁走普通问答，不做错事）。"
    )


def _infer_goal(text: str) -> str:
    """从消息里抽健康目标（抽不到返回空串，由默认目标兜底）。"""
    for pattern, goal in _GOAL_PATTERNS:
        if pattern.search(text or ""):
            return goal
    return ""


def _normalize_chronic(chronic) -> list:
    """慢病标签归一为字符串列表（容忍逗号串 / None / 单值）。"""
    if not chronic:
        return []
    if isinstance(chronic, str):
        return [c.strip() for c in chronic.split(",") if c.strip()]
    if isinstance(chronic, (list, tuple, set)):
        return [str(c).strip() for c in chronic if str(c).strip()]
    return [str(chronic).strip()]


def _goal_from_chronic(chronic) -> str:
    """慢病标签 → 目标（抽不到返回空串）。

    与 ``_infer_goal`` 共用 ``_GOAL_KEYWORDS`` 同一份词表：用户不说病名、
    但档案里写着"高血压"时，方案目标必须带上控血压，而不是
    "健康均衡饮食"这种对慢病人群没有针对性的兜底。
    """
    for kws, goal in _GOAL_KEYWORDS:
        for c in _normalize_chronic(chronic):
            if any(kw in c for kw in kws):
                return goal
    return ""


def default_goal(capability: str, crowd: str = "", chronic=None) -> str:
    """消息里抽不到目标时的兜底目标（按能力 + 人群 + 慢病）。

    取值顺序（行为保持）：人群表命中 > 慢病推断 > 能力默认。
    人群表没命中时才看慢病 —— 已登记人群（如糖尿病）的既有结论一律不变，
    慢病只填补"普通人 + 慢病档案"这个此前的静默缺口。

    人群先归一（``canonical_crowd``）：表键是短名，而档案/前端可能传
    "糖尿病患者"这类长名写法 —— 不归一就会漏命中，静默落到"健康均衡饮食"。
    """
    if capability == "diet":
        try:
            from local_fallback_engine import canonical_crowd
            crowd_short = canonical_crowd((crowd or "").strip())
        except Exception:  # 词表模块异常时退化为原文直查（旧行为）
            crowd_short = (crowd or "").strip()
        crowd_goal = _CROWD_GOALS.get(crowd_short)
        if crowd_goal:
            return crowd_goal
    chronic_goal = _goal_from_chronic(chronic)
    if chronic_goal:
        return chronic_goal
    return _CAPABILITY_DEFAULT_GOALS.get(capability, "健康均衡饮食")


# ----------------------------------------------------------------------
# 能力执行参数适配（纯函数，供 orchestrator 直接展开调用 process()）
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# 能力参数规格（A1：唯一事实源，消除两份会漂移的映射）
# ----------------------------------------------------------------------
# 历史：``orchestrator._extract_router_kwargs`` 与 ``build_capability_call``
# 各自维护一份"能力名 → 参数"映射，曾因 orchestrator 侧漏传 user_id 导致
# 记忆注入/按用户 prompt 覆盖**静默失效**（2026-10-15）。现在：
# - 本表是 process() 位置参数顺序 ↔ mode_router 命名参数的唯一口径；
# - ``build_capability_call`` 按本表组装调用，``route_kwargs_from_args``
#   按本表解包——两边永远一致，加新能力只改这一处。
_POSITIONAL_SPECS: Dict[str, tuple] = {
    "diet": (("user_profile", {}), ("goal", "")),
    "exercise": (("user_profile", {}), ("goal", ""),
                 ("preferences", ""), ("chronic_diseases", [])),
    "food_recommend": (("ingredients", []), ("crowd_type", "普通人"),
                       ("goal", "健康饮食")),
}
# 透传字段：kwargs 里有就带给 mode_router（user_id 是记忆注入/prompt 覆盖的取数键）
_TRANSPARENT_FIELDS = ("health_snapshot", "today_diet", "today_diet_total",
                       "recent_exercise", "today_body_metrics",
                       "activity_level", "user_id")
# 可选命名参数：位置参数没给、kwargs 给了就补上（兼容旧直调风格）
_OPTIONAL_KWARGS = ("user_profile", "goal", "preferences",
                    "chronic_diseases", "ingredients", "crowd_type")

# ----------------------------------------------------------------------
# 能力位置参数的**语义槽位**表（补数用）
# ----------------------------------------------------------------------
# 背景：``orchestrator._fill_missing_capability_data`` 要在快照缺数据时，
# 把补来的数据焊回 ``build_capability_call`` 烘焙出的**位置参数**里
# （weekly 的 weekly_stats / nutrition 的 daily_nutrition、daily_exercise）。
#
# 改造前它直接写裸下标 ``(1, "recent_exercise", "exercise")`` —— 一旦有人
# 调整 ``build_capability_call`` 的返回顺序，补数就会**静默写进错误的 dict**：
# 不报错、不告警，只是那份数据永远到不了模型手里。这正是本项目反复踩到的
# 「静默故障」模式，必须靠"一处定义、按名取用"来根治。
#
# 因此：本表与 ``_POSITIONAL_SPECS`` 同处一室，是"能力 → 参数顺序"的延伸，
# 加新能力/调参数顺序时**只需改这一处**。
_CAPABILITY_ARG_SLOTS: Dict[str, Dict[str, int]] = {
    # 能力名: {语义槽位名: 在 args 中的下标}
    "diet": {"user_profile": 0, "goal": 1},
    "exercise": {"user_profile": 0, "goal": 1, "preferences": 2,
                 "chronic_diseases": 3},
    "food_recommend": {"ingredients": 0, "crowd_type": 1, "goal": 2},
    "weekly": {"user_profile": 0, "weekly_stats": 1},
    "nutrition": {"user_profile": 0, "daily_nutrition": 1,
                  "daily_exercise": 2},
}


def capability_arg_index(capability: str, slot: str) -> Optional[int]:
    """按语义槽位名取位置参数下标；未登记的能力/槽位返回 ``None``（不猜）。

    orchestrator 的补数计划通过本函数解析下标，从而与
    ``build_capability_call`` 的实际返回顺序保持单一口径。
    """
    return (_CAPABILITY_ARG_SLOTS.get(capability) or {}).get(slot)


def route_kwargs_from_args(agent_name: str, args: tuple, kwargs: dict) -> dict:
    """把 ``process(agent_name, *args, **kwargs)`` 解成 ``mode_router.route(**rk)``。

    与 ``build_capability_call`` 共用 ``_POSITIONAL_SPECS``（见上）。
    orchestrator._extract_router_kwargs 已委托本函数——能力映射只有这一份。
    """
    rk: Dict[str, Any] = {}
    spec = _POSITIONAL_SPECS.get(agent_name)
    if spec:
        for i, (key, default) in enumerate(spec):
            if i < len(args):
                rk[key] = args[i]
            else:
                rk[key] = kwargs.get(key, default)
    else:
        # 未登记能力：原样透传命名参数（防御未知 agent，不猜）
        for key, value in kwargs.items():
            if key not in ("high_performance", "_force_old_pipeline"):
                rk[key] = value
    for key in _OPTIONAL_KWARGS:
        if key not in rk and kwargs.get(key) not in (None, "", [], {}):
            rk[key] = kwargs[key]
    for field in _TRANSPARENT_FIELDS:
        if kwargs.get(field):
            rk.setdefault(field, kwargs[field])
    return rk


def build_capability_call(
    capability: str, *, message: str, goal: str = "",
    user_profile: Optional[Dict[str, Any]] = None,
    snapshot: Optional[Dict[str, Any]] = None,
    user_id: Any = 0, high_performance: bool = False,
    slots: Optional[Dict[str, Any]] = None,
) -> Tuple[tuple, dict]:
    """把一次能力判定适配成 ``orchestrator.process(capability, *args, **kwargs)``。

    - ``user_profile`` 兼容 camelCase（快照的 ``crowdType``）与 snake_case
      （agent 读取的 ``crowd_type``），缺什么补什么 —— 不补的话膳食方案会
      丢失人群信息（这是一个实际发生过的口径缺口）。
    - 健康数据字段与 Java ``/nutrition/analyze``、``/diet/plan`` 的传参口径
      保持一致（today_diet_total / recent_exercise / today_body_metrics）。
    """
    snap = snapshot or {}
    up = dict(user_profile or {})
    crowd = str(up.get("crowd_type") or up.get("crowdType") or "").strip()
    if crowd and not up.get("crowd_type"):
        up["crowd_type"] = crowd
    # 慢病归一一次，goal 兜底与 exercise 参数复用（避免两份解析逻辑漂移）
    chronic = _normalize_chronic(up.get("chronic_diseases"))

    # 显式传入的 goal 一律信任（调用方/语音槽位已经确认过）；
    # 模型编目标的问题在 dispatch() 里就拦掉了，不在这里做二次猜测。
    g = (goal or "").strip() or default_goal(capability, crowd, chronic)
    if slots:
        g = _merge_goal_slots(g, slots)
    # 最后一道：人群与目标冲突时改写（孕妇/青少年 × 减重），见 _GOAL_CONFLICTS
    g = sanitize_goal_for_crowd(g, crowd)

    common: Dict[str, Any] = {"user_id": user_id, "high_performance": high_performance}
    for field_name in ("today_diet", "today_diet_total",
                       "recent_exercise", "today_body_metrics"):
        value = snap.get(field_name)
        if value:
            common[field_name] = value

    if capability == "diet":
        return (up, g), common
    if capability == "exercise":
        return (up, g, "", chronic), common
    if capability == "weekly":
        # MVP：周报数据取快照（含近期运动/当日饮食/体重趋势）；
        # 完整 7 日聚合待 P1「工具回拉」后改进。
        ws = {k: snap.get(k) for k in
              ("recent_exercise", "today_diet_total", "body_metrics_trend") if snap.get(k)}
        return (up, ws), common
    if capability == "nutrition":
        return (up, snap.get("today_diet_total") or {},
                snap.get("recent_exercise") or {}), common
    if capability == "food_recommend":
        # 食材不单独抽取 —— 把原话整体交给菜谱 agent（LLM 能理解"冰箱里有鸡蛋"）。
        return ([message], crowd or "普通人", g), common
    return (), common


def _merge_goal_slots(goal: str, slots: Dict[str, Any]) -> str:
    """把语音/前端给的结构化槽位并进目标文本（P3-P3 语音贯通的下半段）。

    槽位只有写进 goal 才会到达 agent（周报要知道"本周"、食谱要知道"减脂"）；
    不并的话语音侧抽好的结构在聊天侧全丢，仍然只有"选对了能力"这半截。
    去重：目标里已出现的内容不再重复拼。
    """
    pieces = []
    for key in ("主题", "时间范围", "人群", "天数"):
        value = str(slots.get(key) or "").strip()
        if not value or value in goal:
            continue
        pieces.append(value if key != "天数" else f"{value}天")
    # 其余自定义键：只收简短标量，避免把模型输出整包糊进 prompt
    for key, value in slots.items():
        if key in ("主题", "时间范围", "人群", "天数") or len(pieces) >= 4:
            continue
        text = str(value or "").strip()
        if not text or len(text) > 40 or text in goal:
            continue
        pieces.append(f"{key}：{text}")
    if not pieces:
        return goal
    extra = "、".join(pieces)
    return f"{goal}（{extra}）" if goal else extra


# ----------------------------------------------------------------------
# 能力结果 → 聊天文本（Markdown）
# ----------------------------------------------------------------------

def capability_text(capability: str, result: Any) -> Optional[str]:
    """把能力产物格式化为可直接进聊天的 Markdown；失败返回 None（回退 QA）。

    口径与前端 ``formatAgentResult`` 对齐（同一份数据在侧栏卡片与聊天里
    读起来应是同一种排版），但这里是后端实现 —— 因为能力路由的产物
    必须能作为一条普通 assistant 消息落库。
    """
    if result is None:
        return None
    if isinstance(result, str):
        return result.strip() or None
    if not isinstance(result, dict):
        return None
    # 硬约束拦截：直接把拦截说明作为聊天正文，不能回退成通用 QA。
    if result.get("hard_constraint_blocked"):
        return str(result.get("message") or "").strip() or None
    if result.get("error"):
        return None

    try:
        if capability == "diet":
            return _fmt_diet(result)
        if capability == "exercise":
            return _fmt_exercise(result)
        if capability == "weekly":
            return _fmt_weekly(result)
        if capability == "nutrition":
            return _fmt_nutrition(result)
        if capability == "food_recommend":
            return _fmt_food_recommend(result)
    except Exception as e:  # 格式化不得把主链路带崩
        logger.debug("能力文本格式化失败(%s)：%s", capability, e)
    return None


def _fmt_diet(r: Dict[str, Any]) -> Optional[str]:
    daily = r.get("daily_plan") or {}
    if not isinstance(daily, dict) or not daily:
        return None
    lines = [f"### 一日膳食方案（{r.get('goal') or '健康均衡'}）", ""]
    kcal = r.get("total_calories")
    nb = r.get("nutrition_breakdown") or {}
    if kcal:
        lines.append(
            f"**全天总热量约 {kcal} kcal**"
            f"（蛋白 {nb.get('protein', '-')}g · 碳水 {nb.get('carbohydrate', '-')}g"
            f" · 脂肪 {nb.get('fat', '-')}g）")
        lines.append("")
    for meal in ("早餐", "午餐", "晚餐", "加餐"):
        items = daily.get(meal) or []
        if not items:
            continue
        lines.append(f"**{meal}**")
        for it in items:
            if isinstance(it, dict):
                lines.append(f"- {it.get('food', '')} {it.get('portion', '')}".rstrip())
            else:
                lines.append(f"- {it}")
        lines.append("")
    tips = r.get("tips") or []
    if tips:
        lines.append("**贴心提示**")
        lines.extend(f"- {t}" for t in tips)
    avoided = r.get("avoided_foods") or []
    if avoided:
        lines.append("")
        lines.append(f"（已避开：{'、'.join(str(a) for a in avoided)}）")
    replaced = r.get("replaced_foods") or []
    if replaced:
        pairs = "；".join(f"{p.get('from','')}→{p.get('to','')}"
                         for p in replaced if isinstance(p, dict))
        if pairs:
            lines.append(f"（已替换：{pairs}）")
    return "\n".join(lines).strip() or None


def _fmt_exercise(r: Dict[str, Any]) -> Optional[str]:
    schedule = r.get("weekly_schedule") or []
    if not isinstance(schedule, list) or not schedule:
        return None
    lines = [f"### 一周运动方案（{r.get('goal') or '保持健康'}）", ""]
    minutes = r.get("weekly_total_minutes")
    kcal = r.get("weekly_total_calories")
    if minutes or kcal:
        parts = []
        if minutes:
            parts.append(f"本周总时长约 {minutes} 分钟")
        if kcal:
            parts.append(f"预计消耗 {kcal} kcal")
        lines.append(" · ".join(parts))
        lines.append("")
    lines.append("**日程安排**")
    for d in schedule:
        if not isinstance(d, dict):
            continue
        head = f"- {d.get('day','')}：{d.get('exercise_type','')} {d.get('duration','')}".rstrip()
        extra = []
        if d.get("intensity"):
            extra.append(f"{d.get('intensity')}强度")
        if d.get("description"):
            extra.append(str(d.get("description")))
        if extra:
            head += f"（{'，'.join(extra)}）"
        lines.append(head)
    if r.get("warm_up"):
        lines.append("")
        lines.append(f"**热身**：{r.get('warm_up')}")
    if r.get("cool_down"):
        lines.append(f"**拉伸**：{r.get('cool_down')}")
    precautions = [p for p in (r.get("precautions") or []) if p]
    if precautions:
        lines.append("")
        lines.append("**注意事项**")
        lines.extend(_bullet_lines(precautions))
    if r.get("progression_plan"):
        lines.append("")
        lines.append(f"**进阶计划**：{r.get('progression_plan')}")
    return "\n".join(lines).strip() or None


def _fmt_weekly(r: Dict[str, Any]) -> Optional[str]:
    summary = r.get("summary")
    if not summary and not r.get("health_score"):
        return None
    lines = [f"### 本周健康报告（健康分 {r.get('health_score', '-')}）", ""]
    if summary:
        lines.append(str(summary))
        lines.append("")
    highlights = [h for h in (r.get("highlights") or []) if h]
    if highlights:
        lines.append("**本周亮点**")
        lines.extend(_bullet_lines(highlights))
        lines.append("")
    tips = [t for t in (r.get("tips") or []) if t]
    if tips:
        lines.append("**小贴士**")
        lines.extend(_bullet_lines(tips))
        lines.append("")
    suggestions = [s for s in (r.get("suggestions") or []) if s]
    if suggestions:
        lines.append("**下周建议**")
        lines.extend(_bullet_lines(suggestions))
    return "\n".join(lines).strip() or None


def _bullet_lines(items) -> list:
    """把「建议/贴士」列表渲染成 Markdown 条目。

    为什么需要它：模型（以及 ``nutrition_analysis`` 的 JSON 契约）有时返回
    结构化 dict，如 ``{"suggestion": "...", "priority": "high"}``。直接
    ``f"- {x}"`` 会把 Python 的 dict 字面量漏进用户可见的 Markdown ——
    实测线上回复出现过::

        - {'suggestion': '保证每日基本热量和营养素的摄入', 'priority': 'high'}

    这里统一取值、丢掉空项，并把 priority 渲染成中文括注。
    """
    _PRIORITY_LABEL = {"high": "（高优先级）", "medium": "（中优先级）", "low": "（低优先级）"}
    out = []
    for x in items or []:
        if not x:
            continue
        if isinstance(x, dict):
            text = (x.get("suggestion") or x.get("text") or x.get("content")
                    or x.get("tip") or x.get("advice") or "")
            text = str(text).strip()
            if not text:
                continue
            label = _PRIORITY_LABEL.get(str(x.get("priority") or "").strip().lower(), "")
            out.append(f"- {text}{label}")
        else:
            out.append(f"- {x}")
    return out


def _fmt_nutrition(r: Dict[str, Any]) -> Optional[str]:
    summary = r.get("summary")
    score = r.get("nutrition_score")
    if not summary and not score:
        return None
    lines = [f"### 今日营养分析（评分 {score if score is not None else '-'}/100）", ""]
    if summary:
        lines.append(str(summary))
        lines.append("")
    scores = []
    for label, key in (("能量", "energy_score"), ("蛋白", "protein_score"),
                       ("脂肪", "fat_score"), ("碳水", "carbs_score")):
        if r.get(key) is not None:
            scores.append(f"{label} {r.get(key)}")
    if scores:
        lines.append("**细项评分**：" + " · ".join(scores))
        lines.append("")
    recs = [x for x in (r.get("recommendations") or []) if x]
    if recs:
        lines.append("**建议**")
        lines.extend(_bullet_lines(recs))
    risks = [x for x in (r.get("risk_items") or []) if x]
    if risks:
        lines.append("")
        lines.append(f"**风险项**：{'；'.join(str(x) for x in risks)}")
    tips = [x for x in (r.get("tips") or []) if x]
    if tips:
        lines.append("")
        lines.append("**小贴士**")
        lines.extend(_bullet_lines(tips))
    return "\n".join(lines).strip() or None


def _fmt_food_recommend(r: Dict[str, Any]) -> Optional[str]:
    plan = r.get("meal_plan") or []
    if not isinstance(plan, list) or not plan:
        return None
    lines = ["### 食材菜谱推荐", ""]
    for meal in plan:
        if not isinstance(meal, dict):
            continue
        name = meal.get("name") or "推荐菜"
        cal = meal.get("calories_estimate")
        protein = meal.get("protein_estimate")
        meta = []
        if cal:
            meta.append(f"约 {cal} kcal")
        if protein:
            meta.append(f"蛋白 {protein}g")
        suffix = f"（{'，'.join(meta)}）" if meta else ""
        lines.append(f"**{meal.get('meal_type','')}：{name}**{suffix}")
        ings = meal.get("ingredients") or []
        if ings:
            ings_txt = "、".join(
                f"{i.get('name','')} {i.get('amount','')}".strip()
                for i in ings if isinstance(i, dict))
            if ings_txt:
                lines.append(f"- 食材：{ings_txt}")
        if meal.get("cook_method"):
            lines.append(f"- 做法：{meal.get('cook_method')}")
        lines.append("")
    tips = [t for t in (r.get("tips") or []) if t]
    if tips:
        lines.append("**小贴士**")
        lines.extend(f"- {t}" for t in tips)
    missing = [m for m in (r.get("missing_ingredients") or []) if m]
    if missing:
        lines.append("")
        lines.append(f"**建议补充**：{'、'.join(str(m) for m in missing)}")
    return "\n".join(lines).strip() or None
