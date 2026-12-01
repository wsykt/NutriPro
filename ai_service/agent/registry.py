# -*- coding: utf-8 -*-
"""Agent 注册表：把 12 个能力的**元信息**从 orchestrator 里抽出来。

当前的路由方式（先说清楚，避免为了"更 AI 原生"而改坏它）
----------------------------------------------------------
现在**没有**"让模型挑 agent"这一步 —— 每个 REST 端点**显式**指定 agent
（``orchestrator.process("nutrition", ...)``）。这在本项目的场景下是**对的选择**：

- 场景（问答 / 食谱 / 运动 / 报告 / 解析）是**可枚举的**；
- 显式路由快、稳、便宜、可预测，出错时一眼能看出是哪一步；
- 让模型选 agent 更贵、更慢、更不稳，还要再为"选错了"设计一套兜底。

所以本模块的定位不是"把路由交给模型"，而是：

1. **元信息集中**：能力描述 / 入参 / 适用场景 / 成本等级 / 函数类型，
   从散落在 orchestrator 的两个 lambda 字典变成一处声明；
2. **加能力不改核心**：新增 agent = 加一条注册项（P2-1 验收标准①）；
3. **为"真模糊"的请求留一条可选路径**：``route()`` 先用规则匹配，
   规则不确定时返回 ``None``（**不硬猜**），由调用方决定是追问还是走模型。

一条防漂移的设计
----------------
``params`` / ``required`` **从函数签名推导**，不单独声明。手工维护"参数名列表"
迟早会和真实签名对不上，而对不上的后果是**按位置传错参数** ——
不报类型错误，只是结果悄悄不对。推导出来就不可能漂移，也有测试钉着。
"""

import inspect
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# 成本等级：决定"能不能放在关键路径上"，也是未来做预算分配的依据
COST_LOW = "low"        # 纯本地/规则，毫秒级
COST_MID = "mid"        # 单次本地模型调用
COST_HIGH = "high"      # 云端长文生成

# 规则路由的最低命中分。
#
# 曾设为 2（要求命中两个关键词）以防误判，实测下来**几乎全部返回 None** ——
# "给我一份孕期食谱""我想运动一下"都只命中一个词，本该路由成功。
# 真正的防误判机制是**并列就返回 None**（见 route()），不是抬高分数门槛：
# 门槛抬高只会让路由能力整体失效，而并列检查是精确的。
MIN_RULE_SCORE = 1


@dataclass(frozen=True)
class AgentSpec:
    """一个能力的全部元信息。``func`` 就是可直接调用的实现。"""

    name: str
    func: Callable[..., Any]
    description: str
    scenarios: Tuple[str, ...] = ()       # 适用场景关键词（规则路由用）
    # 评测网格归属（``eval.schema.FUNC_TYPES`` 里的值）。
    # **只在评测集真覆盖了该能力时才填** —— 填一个网格里不存在的类型名，
    # 后果是评测时该能力的样本落进不存在的格子，报告显示"没有样本"，
    # 看起来像"还没补样本"，实际是类型名写错了。
    # 目前评测网格覆盖 4 个能力：diet_plan / food_recommend / exercise / qa。
    func_type: str = ""
    cost: str = COST_LOW
    fallback: Optional[Callable[..., Any]] = None
    tags: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def params(self) -> Tuple[str, ...]:
        """位置参数名，**从函数签名推导**（不手工维护，杜绝漂移）。"""
        try:
            sig = inspect.signature(self.func)
        except (TypeError, ValueError):  # pragma: no cover - C 实现等
            return ()
        return tuple(
            p.name for p in sig.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        )

    @property
    def required(self) -> Tuple[str, ...]:
        """无默认值的位置参数 —— 缺了就不该路由到这个能力。"""
        try:
            sig = inspect.signature(self.func)
        except (TypeError, ValueError):  # pragma: no cover
            return ()
        return tuple(
            p.name for p in sig.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            and p.default is inspect.Parameter.empty
        )

    def tool_schema(self) -> Dict[str, Any]:
        """导出为 function-calling 的工具描述（给可选的模型规划用）。"""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "properties": {p: {"type": "string"} for p in self.params},
                "required": list(self.required),
            },
        }


class AgentRegistry:
    """能力注册表。"""

    def __init__(self) -> None:
        self._specs: Dict[str, AgentSpec] = {}

    # ---- 注册 ----
    def register(self, spec: AgentSpec, *, replace: bool = False) -> AgentSpec:
        if spec.name in self._specs and not replace:
            raise ValueError(f"Agent 已注册：{spec.name}（要覆盖请传 replace=True）")
        self._specs[spec.name] = spec
        return spec

    def unregister(self, name: str) -> None:
        self._specs.pop(name, None)

    # ---- 查询 ----
    def spec(self, name: str) -> Optional[AgentSpec]:
        return self._specs.get(name)

    def names(self) -> List[str]:
        return sorted(self._specs)

    def __contains__(self, name: object) -> bool:
        return name in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    def all(self) -> List[AgentSpec]:
        return [self._specs[n] for n in self.names()]

    def callables(self) -> Dict[str, Callable[..., Any]]:
        """``{name: 可调用}`` —— orchestrator 直接把它当 ``self._agents``。"""
        return {s.name: s.func for s in self.all()}

    def fallbacks(self) -> Dict[str, Callable[..., Any]]:
        return {s.name: s.fallback for s in self.all() if s.fallback}

    def by_cost(self, cost: str) -> List[AgentSpec]:
        return [s for s in self.all() if s.cost == cost]

    def describe(self) -> str:
        """人类可读清单（也可作为模型规划的上下文）。"""
        lines = []
        for s in self.all():
            params = ", ".join(s.params) or "（无参数）"
            lines.append(f"- {s.name}（{s.cost}）: {s.description}")
            lines.append(f"    入参: {params}")
            if s.scenarios:
                lines.append(f"    适用: {'、'.join(s.scenarios)}")
        return "\n".join(lines)

    # ---- 规则路由（默认路径）----
    def route_by_rules(self, query: str, *, exclude: Sequence[str] = ()
                       ) -> List[Tuple[str, int]]:
        """按场景关键词打分排序，返回 ``[(name, score)]`` 降序。

        进入打分前先做**最小归一化**（07 §6 缺口修复）：把"跑了五公里"
        "练练腿"等无字面场景词的明确意图补上锚点，避免漏路由。
        归一化不改喂给模型/生成的原文，也不动场景词表。
        """
        from agent.normalize import normalize_for_routing
        text = normalize_for_routing(query or "")
        scores: List[Tuple[str, int]] = []
        for spec in self.all():
            if spec.name in exclude:
                continue
            score = 0
            for kw in spec.scenarios:
                if not kw:
                    continue
                # 拉丁字母/数字关键词按词边界匹配，避免 "qa" 命中 "quality"
                if re.fullmatch(r"[A-Za-z0-9_]+", kw):
                    if re.search(
                            rf"(?<![A-Za-z0-9_]){re.escape(kw)}(?![A-Za-z0-9_])",
                            text, re.I):
                        score += 1
                elif kw in text:
                    score += 1
            if score:
                scores.append((spec.name, score))
        scores.sort(key=lambda p: (-p[1], p[0]))
        return scores

    def route(self, query: str, *, exclude: Sequence[str] = ()) -> Optional[str]:
        """规则路由的单一结果；不确定时返回 ``None``（**不硬猜**）。

        两种情况返回 None：
        - 最高分低于 ``MIN_RULE_SCORE``（证据不足）；
        - 最高分并列（无法区分）。

        "猜一个"在这里是最差的选择：路由错了用户看到的是**答非所问**，
        而不是一个明确的错误。
        """
        ranked = self.route_by_rules(query, exclude=exclude)
        if not ranked or ranked[0][1] < MIN_RULE_SCORE:
            return None
        if len(ranked) > 1 and ranked[1][1] == ranked[0][1]:
            return None
        return ranked[0][0]

    def tool_schemas(self) -> List[Dict[str, Any]]:
        return [s.tool_schema() for s in self.all()]

    def selection_schemas(self, names: Sequence[str],
                          *, goal_field: str = "goal") -> List[Dict[str, Any]]:
        """试点用：只含"选哪个能力 + 目标"的**选择型**工具描述（WP-06）。

        与 ``tool_schema()`` 的区别是**刻意不放执行参数**（user_profile /
        snapshot / user_id 等）：模型只负责选能力，执行参数一律由
        ``dispatcher.build_capability_call`` 在服务端用已核实的快照填。
        把参数暴露给模型只会制造"模型编一份档案去执行"的越权面。

        ``names`` 之外的注册项（内部流水线能力、写回工具）一概不导出。
        未注册的名字直接忽略 —— 目录宁少不多。
        """
        allowed = set(names)
        schemas: List[Dict[str, Any]] = []
        for spec in self.all():
            if spec.name not in allowed:
                continue
            scenarios = "、".join(spec.scenarios) if spec.scenarios else "-"
            schemas.append({
                "name": spec.name,
                "description": f"{spec.description}（适用：{scenarios}）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        goal_field: {
                            "type": "string",
                            "description": "从用户原话提取的健康目标；没有就留空，不要猜",
                        },
                    },
                    "required": [],
                },
            })
        return schemas


# ---------------------------------------------------------------------------
# 默认注册表：12 个能力
# ---------------------------------------------------------------------------
# 这里就是原来散落在 orchestrator 里的两个 lambda 字典。抽出来的意义：
# **新增能力只需要加一条注册项**，orchestrator 不必再改。

def build_registry(local_engine: Any = None) -> AgentRegistry:
    """构建注册表。``local_engine`` 提供离线兜底实现（可为 None）。"""
    from agent.article_generate import agent as article
    from agent.diet_plan import agent as diet
    from agent.exercise_advice import agent as exercise
    from agent.food_audit import agent as food_audit
    from agent.food_recommend import agent as food_rec
    from agent.health_reflection import agent as reflect
    from agent.nlu_parser import agent as nlu_parser
    from agent.nutrition_analysis import agent as nutrition
    from agent.retrieve_judge import agent as judge
    from agent.voice_text_parse import agent as voice
    from agent.weekly_report import agent as weekly

    LE = local_engine
    reg = AgentRegistry()

    # ⚠️ 所有 func lambda 必须带 **_kw：能力路径（_try_capability）会传
    # user_id/today_diet_total 等 kwargs，严格位置参数会 TypeError →
    # 被 process() 捕获后静默走本地兜底，LLM agent 永远走不到（B5 实锤）。
    # 数据补数在 orchestrator._fill_missing_capability_data 焊进位置参数。
    def arg(args, kw, i, key, default):
        """兜底 handler 的取参：先按位置，再按关键字，最后用默认值。"""
        if len(args) > i:
            return args[i]
        return kw.get(key, default)

    reg.register(AgentSpec(
        name="judge", func=lambda q, **_kw: judge.judge(q),
        description="判断问题是否需要检索知识库",
        scenarios=("检索", "知识库", "查资料"), cost=COST_MID))

    reg.register(AgentSpec(
        name="voice",
        func=lambda text=None, **_kw: voice.parse(text) if text else {"items": []},
        description="把口语化的饮食描述解析成结构化条目",
        scenarios=("语音", "口述"),
        cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_voice_parse(arg(a, k, 0, "text", "")))
        if LE else None))

    reg.register(AgentSpec(
        name="nutrition",
        func=lambda up, dn, de, **_kw: nutrition.analyze(up, dn, de),
        description="分析当日营养摄入与目标的差距",
        scenarios=("营养", "摄入", "热量"), cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_nutrition_analysis(
            arg(a, k, 0, "user_profile", {}),
            arg(a, k, 1, "daily_nutrition", {}),
            arg(a, k, 2, "daily_exercise", {}))) if LE else None))

    reg.register(AgentSpec(
        name="food_audit",
        func=lambda fd, **_kw: food_audit.audit(fd),
        description="审核单条食物记录的合理性与风险",
        scenarios=("审核", "这条记录"), cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_food_audit(arg(a, k, 0, "food_data", {})))
        if LE else None))

    reg.register(AgentSpec(
        name="diet",
        func=lambda up, g, **_kw: diet.generate(up, g),
        description="生成个性化食谱（一日/一周）",
        scenarios=("食谱", "菜单", "一日三餐", "怎么吃"),
        func_type="diet_plan", cost=COST_HIGH,
        fallback=(lambda a, k: LE.fallback_diet_plan(
            arg(a, k, 0, "user_profile", {}),
            arg(a, k, 1, "goal", ""))) if LE else None))

    reg.register(AgentSpec(
        name="weekly",
        func=lambda up, ws, **_kw: weekly.generate(up, ws),
        description="生成周报：本周饮食运动总结与建议",
        # ⚠️ 场景词刻意不含裸"本周"："帮我订本周降糖午餐计划"里也有"本周"，
        # 会把膳食请求抢成周报。总结类词汇（周报/XX总结）才是可靠信号。
        scenarios=("周报", "本周总结", "一周总结", "这周总结"),
        cost=COST_HIGH,
        fallback=(lambda a, k: LE.fallback_weekly_report(
            arg(a, k, 0, "user_profile", {}),
            arg(a, k, 1, "weekly_stats", {}))) if LE else None))

    reg.register(AgentSpec(
        name="article",
        func=lambda tp, tc, **_kw: article.generate(tp, tc),
        description="生成科普文章（云端专有，本地小模型不承担）",
        scenarios=("文章", "科普", "写一篇"), cost=COST_HIGH,
        fallback=(lambda a, k: LE.fallback_article_generate(
            arg(a, k, 0, "topic", ""),
            arg(a, k, 1, "target_crowd", ""))) if LE else None))

    reg.register(AgentSpec(
        name="food_recommend",
        func=lambda ings, ct, g, **_kw: food_rec.recommend(ings, ct, g),
        description="依据现有食材推荐可做的菜",
        scenarios=("食材", "做什么菜"), func_type="food_recommend", cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_food_recommend(
            arg(a, k, 0, "ingredients", []),
            arg(a, k, 1, "crowd_type", "普通人"),
            arg(a, k, 2, "goal", "健康饮食"))) if LE else None))

    reg.register(AgentSpec(
        name="exercise",
        func=lambda up, g, pref, cd, **_kw: exercise.advise(up, g, pref, cd),
        description="按人群与目标给出运动建议",
        scenarios=("运动", "锻炼", "训练", "健身"),
        func_type="exercise", cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_exercise_advice(
            arg(a, k, 0, "user_profile", {}),
            arg(a, k, 1, "goal", "保持健康"),
            arg(a, k, 2, "preferences", ""),
            arg(a, k, 3, "chronic_diseases", []))) if LE else None))

    reg.register(AgentSpec(
        name="reflect",
        func=lambda q, r, rating, reason, **_kw: reflect.reflect(q, r, rating, reason),
        description="对一次问答做质量反思（用于反馈归因）",
        scenarios=("反思", "复盘"), cost=COST_MID,
        # 反思没有本地兜底实现 —— 返回一个明确标注的占位结果，
        # 而不是 None（None 会让调用方拿到空的"分析结论"还以为成功了）
        fallback=lambda a, k: {
            "issue_type": "other",
            "analysis": "AI服务暂不可用，无法进行回答质量分析",
            "suggested_action": "等待AI服务恢复后重新分析",
            "fallback": True, "template_type": "reflect_fallback"}))

    reg.register(AgentSpec(
        name="reflect_health",
        func=lambda up, hd, c, **_kw: reflect.health_reflection(up, hd, c),
        description="对一段时间内的健康数据做反思",
        scenarios=("健康数据反思",), cost=COST_MID,
        fallback=(lambda a, k: LE.fallback_health_reflection(
            arg(a, k, 0, "user_profile", {}),
            arg(a, k, 1, "health_data", {}),
            arg(a, k, 2, "concerns", []))) if LE else None))

    reg.register(AgentSpec(
        name="nlu_parse",
        func=lambda text, meal_type=None, **_kw: (
            nlu_parser.parse_meal(text, meal_type) if meal_type
            else nlu_parser.parse(text)),
        description="解析饮食文本为结构化条目（可指定餐次）",
        scenarios=("早餐", "午餐", "晚餐", "加餐", "吃了"),
        cost=COST_LOW,
        fallback=lambda a, k: {
            "error": "AI服务暂不可用，无法解析饮食描述",
            "fallback": True}))

    return reg


_global: Optional[AgentRegistry] = None


def get_registry() -> AgentRegistry:
    """全局注册表（无本地兜底版本），供自省、报告与测试使用。

    orchestrator 用自己的 ``local_engine`` 调 ``build_registry(LE)`` —— 
    兜底实现依赖那个引擎，不能共用一个全局实例。
    """
    global _global
    if _global is None:
        _global = build_registry(None)
    return _global
