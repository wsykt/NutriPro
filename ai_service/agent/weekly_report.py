"""周报 Agent

依赖统一服务层：知识库检索走 services/retrieval_service.py
降级走 local_fallback_engine.py（由 orchestrator 统一处理）
免责声明走 services/disclaimer.py

2026-11-14（docs/213）：周报先看「记录覆盖范围」，再决定能不能下结论。
模型只在**整周 7 天都有记录且核心营养数据完整**时参与解释；否则用确定性
模板只描述已记录部分，并明确写"数据不足"。未记录日不插值、不补 0。
"""

import json

from agent.base import BaseAgent
from services.disclaimer import STANDARD_DISCLAIMER

WEEKLY_REPORT_PROMPT = """你是健康周报文案生成Agent。

输入：用户信息、固定 7 天窗口的记录覆盖范围、逐日营养事实、运动与体征汇总。
任务：只对**已记录且数据完整**的部分写总结，并给出下周可执行建议。

输出JSON：
{
  "report_type": "weekly_health_report",
  "health_score": 85,
  "summary": "周报正文总结，第一句必须原样包含 coverage.statement",
  "highlights": ["本周亮点1", "本周亮点2"],
  "tips": ["小贴士1", "小贴士2"],
  "suggestions": ["建议1", "建议2"]
}

硬性规则：
1. 未记录日不是 0，禁止把未记录日计入日均，也禁止据此说"你没吃/没运动"。
2. 只有 coverage.scope=full_window 且核心营养素覆盖率=1 时，才可以用"本周平均"。
3. coverage.nutrients 里 coverage<1 的营养素，禁止判断"不足/超标/达标"。
4. 所有数字只能来自事实块；不得把 today_diet_total 当作周数据。
5. 文末附带膳食免责声明。

Few-Shot 示例：
输入：覆盖范围 {"window_days":7,"recorded_days":7,"scope":"full_window","nutrients":{"calorie":{"coverage":1},"protein":{"coverage":1}}}，已记录日均 {"calorie":2100,"protein":85}。
输出：{"report_type":"weekly_health_report","health_score":82,"summary":"本周 7 天均有记录，结论覆盖完整周期。热量与蛋白质摄入整体平稳，建议继续保持。","highlights":["7 天记录完整","蛋白质日均 85g"],"tips":["每餐搭配一份蔬菜"],"suggestions":["保持当前饮食结构"]}"""

# 能支撑"整周摄入高低"判断的核心营养素。
CORE_NUTRIENTS = ("calorie", "protein", "fat", "carb")

# 长期记忆里可以进入周报提示词的两类（只取已确认记忆，条数由调用方限制）。
MEMORY_KIND_LABELS = {"constraint": "禁忌", "goal": "目标"}


def _memory_prompt_block(memory_summary: dict | None) -> str:
    """长期目标与禁忌摘要（单独一节）。

    只做措辞与建议方向的个性化，**不改覆盖口径**：未记录日仍不是 0，
    ``coverage.statement/scope`` 的结论优先于本节任何信息。
    """
    items = (memory_summary or {}).get("items") or []
    if not items:
        return ""
    lines = [
        f"- {MEMORY_KIND_LABELS.get(str(item.get('kind') or ''), '记忆')}："
        f"{item.get('content')}"
        for item in items
        if item.get("content")
    ]
    if not lines:
        return ""
    return (
        "\n【长期目标与禁忌】（仅来自用户已确认的长期记忆，只用于措辞与建议方向）\n"
        + "\n".join(lines)
        + "\n本节优先级低于覆盖规则：不得把未记录日当作 0，不得改变 "
        "coverage.statement / coverage.scope 的结论，也不得据此判断某营养素"
        "达标或超标。\n"
    )


def _coverage(weekly_stats: dict) -> dict:
    cov = weekly_stats.get("week_coverage")
    return cov if isinstance(cov, dict) else {}


def _nutrient_coverage(cov: dict, key: str):
    node = (cov.get("nutrients") or {}).get(key) or {}
    return node.get("coverage")


def _core_complete(cov: dict) -> bool:
    if cov.get("scope") != "full_window":
        return False
    if cov.get("window_days") != 7 or cov.get("recorded_days") != 7:
        return False
    return all(_nutrient_coverage(cov, key) == 1 for key in CORE_NUTRIENTS)


def _facts(weekly_stats: dict) -> dict:
    """交给模型的事实块：只含有出处、可核对的字段。"""
    return {
        "period": weekly_stats.get("period"),
        "coverage": weekly_stats.get("week_coverage"),
        "diet_week": weekly_stats.get("diet_week"),
        "exercise_week": weekly_stats.get("exercise_week"),
        "body_week": weekly_stats.get("body_week"),
        "calculation": weekly_stats.get("calculation"),
        "data_quality": weekly_stats.get("data_quality"),
        "data_sufficient": weekly_stats.get("data_sufficient"),
        "limitations": weekly_stats.get("limitations"),
    }


def _avg_line(diet_week: dict, key: str, label: str, unit: str, window):
    avg = (diet_week.get("avg_per_recorded_day") or {}).get(key)
    basis = (diet_week.get("avg_basis_days") or {}).get(key) or 0
    if avg is None or not basis:
        return None
    if basis == window:
        return f"本期 {basis} 天已记录的{label}日均 {avg}{unit}"
    return f"已记录的 {basis} 天里，{label}日均 {avg}{unit}（仅这 {basis} 天，不代表整周）"


def _deterministic_report(weekly_stats: dict, cov: dict) -> dict:
    statement = cov.get("statement") or (
        "未取到本周记录覆盖范围，数据不足，不做整周摄入高低判断。"
    )
    recorded = cov.get("recorded_days")
    window = cov.get("window_days")
    diet_week = weekly_stats.get("diet_week") or {}
    exercise = weekly_stats.get("exercise_week") or {}
    body = weekly_stats.get("body_week") or {}
    limitations = weekly_stats.get("limitations") or []
    core_complete = _core_complete(cov)

    highlights = []
    if recorded:
        highlights.append(f"本周有饮食记录 {recorded}/{window} 天")
    for key, label, unit in (
        ("calorie", "热量", "kcal"),
        ("protein", "蛋白质", "g"),
        ("fat", "脂肪", "g"),
        ("carb", "碳水", "g"),
    ):
        line = _avg_line(diet_week, key, label, unit, window)
        if line:
            highlights.append(line)
    if exercise.get("recorded_days"):
        line = f"运动记录 {exercise['recorded_days']} 天"
        if exercise.get("approved_sessions") is not None:
            line += f"，已通过 {exercise['approved_sessions']} 次"
        highlights.append(line)
    if body.get("points"):
        highlights.append(f"体重/身体指标记录 {body['points']} 次")

    summary_parts = [statement]
    if recorded and window and recorded < window:
        summary_parts.append(
            f"以下只描述已记录的 {recorded} 天，未记录日未按 0 计入，"
            "也不据此判断没吃或没运动。"
        )
    if core_complete:
        summary_parts.append("本期汇总已记录的营养数据，供回顾饮食记录。")
    else:
        summary_parts.append("数据不足，本周不对摄入高低或达标情况做整周结论。")
    if limitations:
        summary_parts.append("限制：" + "；".join(limitations))
    summary = WeeklyReportSummaryAgent.add_disclaimer("\n".join(summary_parts))

    return {
        "report_type": "weekly_health_report",
        "period": weekly_stats.get("period"),
        "health_score": None,
        "summary": summary,
        "highlights": highlights,
        "tips": [] if not recorded or recorded == window else [
            "未记录日不代表未进食；补齐记录后再看整周趋势会更可靠。",
        ],
        "suggestions": [] if core_complete or recorded is None else [
            "核对已记录食物的营养数据，再比较整周摄入。" if recorded == window else
            "先补齐每日饮食记录，再生成覆盖完整周期的周报。",
        ],
        "coverage": cov,
        "calculation": weekly_stats.get("calculation"),
        "data_quality": weekly_stats.get("data_quality") or "insufficient",
        "scope": cov.get("scope") or "insufficient",
        "limitations": limitations,
    }


class WeeklyReportSummaryAgent(BaseAgent):

    @staticmethod
    def summarize_facts(weekly_stats: dict) -> dict:
        return _deterministic_report(weekly_stats, _coverage(weekly_stats))

    @staticmethod
    def generate(user_profile: dict, weekly_stats: dict,
                 memory_summary: dict | None = None) -> dict:
        cov = _coverage(weekly_stats)
        # 覆盖范围不明 / 不足 / 核心数据不完整 → 不让模型下整周结论。
        # 长期记忆不能把这条挡住：覆盖规则永远优先于个性化记忆。
        if not cov or not _core_complete(cov):
            return WeeklyReportSummaryAgent.summarize_facts(weekly_stats)

        crowd_type = user_profile.get("crowd_type", "")
        kb_context = WeeklyReportSummaryAgent.get_kb_context(f"{crowd_type} 健康周报建议", top_k=2)
        facts = json.dumps(_facts(weekly_stats), ensure_ascii=False)

        prompt = WEEKLY_REPORT_PROMPT + "\n\n"
        prompt += f"用户信息：{user_profile}\n"
        prompt += f"事实块（唯一数据来源）：{facts}\n"
        prompt += _memory_prompt_block(memory_summary)
        prompt += (
            "\n本周期覆盖完整（7/7 天），可以使用\"本周平均\"；"
            "但 coverage.nutrients 中 coverage<1 的营养素仍不得判断不足或超标。\n"
        )
        prompt += f"summary 第一句必须原样包含：{cov.get('statement')}\n"
        prompt += kb_context

        messages = [
            {"role": "system", "content": "你是一个健康周报生成专家。只输出JSON。"},
            {"role": "user", "content": prompt},
        ]

        parsed = WeeklyReportSummaryAgent.chat_json(messages)

        statement = cov.get("statement") or ""
        summary = parsed.get("summary", "")
        if statement and statement not in summary:
            summary = f"{statement}\n{summary}"
        summary = WeeklyReportSummaryAgent.add_disclaimer(summary)

        # 全周期且核心营养素完整时才允许模型给分；否则分数会变成"看起来正常"。
        health_score = parsed.get("health_score")
        if not isinstance(health_score, (int, float)):
            health_score = None

        return {
            "report_type": parsed.get("report_type", "weekly_health_report"),
            "period": weekly_stats.get("period"),
            "health_score": health_score,
            "summary": summary,
            "highlights": parsed.get("highlights", []),
            "tips": parsed.get("tips", []),
            "suggestions": parsed.get("suggestions", []),
            "coverage": cov,
            "calculation": weekly_stats.get("calculation"),
            "data_quality": weekly_stats.get("data_quality") or "complete",
            "scope": cov.get("scope") or "full_window",
            "limitations": weekly_stats.get("limitations") or [],
        }


agent = WeeklyReportSummaryAgent()
