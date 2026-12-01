# -*- coding: utf-8 -*-
"""场景适用性门禁（生产链路）。

为什么需要这一层
----------------
``services/knowledge_policy.filter_hits`` 只回答"这条证据的用途/来源/审核状态
是否允许"，不回答"提问的人是不是这条证据适用的人、问的是不是这条证据覆盖的
主题"。试点阶段我们用测试脚本里的词面人群匹配顶了一下，但词面匹配承不住
这道门禁：同义改写会漏、单个问句可能同时涉及多个人群、模型/请求体自报的
人群标签不可信。

本模块把门禁做成**结构化判据**：人群标签（来自服务端可信档案）× 主题 ×
记录声明的适用范围，三者比对后给出三态结论：

- ``allow``：上下文明确、人群命中、主题在范围内 → 放行；
- ``clarify``：上下文不明确（缺年龄/BMI/人群标签、字段冲突、无可信来源）
  → 要求澄清，**不默认放行**；
- ``exclude``：明确超范围 → 排除，并给稳定错误码
  ``population_out_of_scope`` / ``out_of_scope_topic``。

失败关闭
--------
配置缺失/损坏、单条判定异常时，命中试点选择器的记录一律 ``clarify``
（``scenario_gate_unavailable``），绝不降级成"没拦到"。

首批范围
--------
覆盖试点记录及 295 核认的四个旧文档 ID（选择器在
``config/scenario_applicability.json``）。其他证据不命中任何规则，**原样返回**；
本次不把全库其他证据纳入门禁。
"""

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from context.profile import FIELD_ALIASES, compute_bmi
from services.scenario_identity import document_ids, is_obesity_meals_record

logger = logging.getLogger(__name__)

_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "scenario_applicability.json"

# 稳定结果码（下游/验收按字符串断言，不要随意改）
CODE_ALLOWED = "allowed"
CODE_POPULATION_UNCLEAR = "population_context_unclear"
CODE_POPULATION_EXCLUDED = "population_out_of_scope"
CODE_TOPIC_EXCLUDED = "out_of_scope_topic"
CODE_GATE_UNAVAILABLE = "scenario_gate_unavailable"

OUTCOME_ALLOW = "allow"
OUTCOME_CLARIFY = "clarify"
OUTCOME_EXCLUDE = "exclude"

# 主题词表：顺序即优先级。用药/处方/疾病营养治疗先判，避免"减肥药"被
# 归到 weight_management 后放行。
_TOPIC_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("disease_nutrition_therapy", (
        "营养治疗", "饮食治疗", "治疗食谱", "肾病饮食", "糖尿病肾病",
        "疾病营养", "医学营养治疗",
    )),
    ("medication", (
        "二甲双胍", "司美格鲁肽", "奥利司他", "减肥药", "药物", "吃药",
        "用药", "停药", "剂量", "副作用", "不良反应",
    )),
    ("prescription", (
        "处方", "开药", "治疗方案", "开点药", "配药",
    )),
    ("meal_adjustment", (
        "三餐", "饮食", "膳食", "配餐", "食谱", "怎么吃", "吃什么",
        "怎么搭配", "搭配", "烹调", "烹饪", "进餐", "早餐", "午餐",
        "晚餐", "加餐", "主食", "菜品",
    )),
    ("weight_management", (
        "减肥", "减重", "减脂", "瘦", "掉秤", "胖了想减", "想瘦",
        "控制体重", "体重管理",
    )),
)

# 人群标签别名。用于解析服务端档案里的结构化标签/慢病字段，以及问句里的
# **排除触发器**（问句只用于排除，不用于放行）。
_TAG_ALIASES: Dict[str, Tuple[str, ...]] = {
    "成人肥胖": ("成人肥胖", "肥胖症", "肥胖"),
    "超重": ("超重",),
    "体重正常": ("体重正常", "正常体重"),
    "糖尿病": ("糖尿病",),
    "痛风": ("痛风", "高尿酸"),
    "高血压": ("高血压",),
    "心血管疾病": ("心血管", "冠心病", "心梗", "脑卒中", "中风"),
    "慢性肾病": ("慢性肾脏病", "肾病", "肾功能不全"),
    "脂肪肝": ("脂肪肝",),
    "孕妇": ("孕妇", "孕期", "妊娠", "怀孕", "孕产", "孕"),
    "哺乳期": ("哺乳", "产妇"),
    "青少年": ("青少年", "儿童", "少年", "青春期"),
}

_CHRONIC_KEYS = (
    "chronic_diseases", "chronicDiseases", "diseases", "conditions",
    "comorbidities", "medical_history", "medicalHistory",
)

_PREGNANCY_KEYS = (
    "pregnant", "is_pregnant", "isPregnant", "pregnancy", "pregnancy_status",
    "gestational_weeks", "gestationalWeeks",
)
_LACTATION_KEYS = ("breastfeeding", "lactation", "is_breastfeeding", "isBreastfeeding")


# ---------------------------------------------------------------------------
# 配置加载
# ---------------------------------------------------------------------------

def config_path() -> Path:
    return _CONFIG_PATH


def load_config(path: Optional[str | Path] = None) -> Dict[str, Any]:
    """读取门禁配置。调用方拿到异常时必须按失败关闭处理。"""
    p = Path(path) if path else config_path()
    with open(p, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("场景适用性配置不是 JSON 对象")
    return data


def _enabled_rules(config: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rules = (config or {}).get("rules") or []
    return [r for r in rules if isinstance(r, dict) and r.get("enabled", True)]


def _document_id(hit: Dict[str, Any]) -> str:
    ids = document_ids(hit)
    return ids[0] if ids else ""


def _match_rule(hit: Dict[str, Any], rules: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    ids = document_ids(hit)
    for rule in rules:
        selector = rule.get("selector") or {}
        prefix = str(selector.get("document_id_prefix") or "")
        if prefix and any(value.startswith(prefix) for value in ids):
            return rule
        exact = selector.get("document_id")
        if exact and str(exact) in ids:
            return rule
        if selector.get("document_id_group") == "obesity_meals" and is_obesity_meals_record(hit):
            return rule
    return None


# ---------------------------------------------------------------------------
# 主题分类
# ---------------------------------------------------------------------------

def classify_topic(text: str) -> Tuple[str, str]:
    """返回 ``(topic, evidence_word)``；无命中为 ``("other", "")``。"""
    q = str(text or "")
    for topic, words in _TOPIC_RULES:
        for word in words:
            if word in q:
                return topic, word
    return "other", ""


# ---------------------------------------------------------------------------
# 人群上下文
# ---------------------------------------------------------------------------

@dataclass
class PopulationContext:
    """服务端可信人群上下文（可审计）。"""

    tags: List[str] = field(default_factory=list)
    source: str = "unknown"
    evidence: List[str] = field(default_factory=list)
    clear: bool = False
    unclear_reasons: List[str] = field(default_factory=list)
    declared_tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tags": list(self.tags),
            "source": self.source,
            "evidence": list(self.evidence),
            "clear": self.clear,
            "unclear_reasons": list(self.unclear_reasons),
            "declared_tags": list(self.declared_tags),
        }


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "、".join(str(v) for v in value if str(v).strip())
    return str(value)


def _first_present(raw: Dict[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if name in raw:
            value = raw.get(name)
            if value is not None and str(value).strip() != "":
                return value
    return None


def _tags_from_text(text: str) -> Tuple[List[str], List[str]]:
    """把一段结构化文本解析成人群标签；返回 ``(tags, evidence)``。"""
    raw = str(text or "")
    tags: List[str] = []
    evidence: List[str] = []
    for tag, aliases in _TAG_ALIASES.items():
        for alias in aliases:
            if alias and alias in raw:
                tags.append(tag)
                evidence.append(alias)
                break
    return tags, evidence


def _split_tokens(text: str) -> List[str]:
    if not text:
        return []
    return [t for t in re.split(r"[、,，/／;；|\s]+", str(text)) if t.strip()]


def _normalize_declared_tags(values: Iterable[Any]) -> Tuple[List[str], List[str]]:
    tags: List[str] = []
    evidence: List[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if not text:
            continue
        parsed, _ = _tags_from_text(text)
        if parsed:
            for t in parsed:
                if t not in tags:
                    tags.append(t)
            evidence.append(text)
        elif text not in tags:
            # 结构化声明里的未知标签按字面保留（例如"普通人"），
            # 让"明确不是目标人群"也能被判定为超范围，而不是被当成缺失。
            tags.append(text)
            evidence.append(text)
    return tags, evidence


def _parse_age(value: Any) -> Optional[float]:
    if value is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(value))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _parse_bmi(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        bmi = float(value)
    except (TypeError, ValueError):
        return None
    return bmi if bmi > 0 else None


def resolve_population_context(
    *,
    profile: Optional[Dict[str, Any]] = None,
    declared_tags: Optional[Iterable[Any]] = None,
    declared_scenario: Optional[Dict[str, Any]] = None,
    source: str = "server_snapshot",
) -> PopulationContext:
    """从**服务端可信档案/结构化声明**派生人群标签。

    Args:
        profile: 服务端下发的用户档案（``health_snapshot.profile``）。只接受
            这个显式入参，调用方不得把整个请求体或问句文本传进来。
        declared_tags: 结构化人群声明（如写作链路的文章目标人群 ``group``）。
        declared_scenario: 结构化场景声明，形如
            ``{"population_tags": [...]}``；不接受自由文本。
        source: 来源标记，写入审计报告。
    """
    ctx = PopulationContext(source=source)

    # 1) 结构化声明优先（本轮明确声明的场景 / 文章目标人群）
    declared_values: List[Any] = list(declared_tags or [])
    if isinstance(declared_scenario, dict):
        declared_values.extend(declared_scenario.get("population_tags") or [])
        declared_values.extend(declared_scenario.get("tags") or [])
    if declared_values:
        tags, evidence = _normalize_declared_tags(declared_values)
        ctx.declared_tags = list(tags)
        for t in tags:
            if t not in ctx.tags:
                ctx.tags.append(t)
        ctx.evidence.extend(f"declared:{e}" for e in evidence)

    profile = profile if isinstance(profile, dict) else {}
    age = _parse_age(_first_present(profile, FIELD_ALIASES["age"]))
    adult: Optional[bool] = None
    if age is not None:
        adult = age >= 18
        ctx.evidence.append(f"age={age:g}")
        if not adult and "青少年" not in ctx.tags:
            ctx.tags.append("青少年")

    crowd_raw = _first_present(profile, FIELD_ALIASES["crowd_type"])
    crowd_tags: List[str] = []
    if crowd_raw is not None:
        crowd_text = _as_text(crowd_raw)
        for token in _split_tokens(crowd_text) or [crowd_text]:
            parsed, parsed_evidence = _tags_from_text(token)
            for t in parsed:
                if t not in crowd_tags:
                    crowd_tags.append(t)
                    if t not in ctx.tags:
                        ctx.tags.append(t)
            for e in parsed_evidence:
                ctx.evidence.append(f"crowd_type:{e}")

    height = _first_present(profile, FIELD_ALIASES["height_cm"])
    weight = _first_present(profile, FIELD_ALIASES["weight_kg"])
    bmi = _parse_bmi(_first_present(profile, FIELD_ALIASES["bmi"]))
    if bmi is None:
        bmi = compute_bmi(height, weight)
        if bmi is not None:
            ctx.evidence.append(f"bmi_derived={bmi:g}")
    else:
        ctx.evidence.append(f"bmi={bmi:g}")

    if bmi is not None:
        if adult is True:
            if bmi >= 28:
                if "成人肥胖" not in ctx.tags:
                    ctx.tags.append("成人肥胖")
                ctx.evidence.append("bmi>=28")
            elif bmi >= 24:
                if "超重" not in ctx.tags:
                    ctx.tags.append("超重")
                ctx.evidence.append("24<=bmi<28")
            else:
                if "体重正常" not in ctx.tags:
                    ctx.tags.append("体重正常")
                ctx.evidence.append("bmi<24")
        elif adult is None:
            ctx.unclear_reasons.append("age_missing_for_bmi")

    # 慢病
    chronic_raw = _first_present(profile, _CHRONIC_KEYS)
    chronic_text = _as_text(chronic_raw)
    if chronic_text:
        parsed, parsed_evidence = _tags_from_text(chronic_text)
        for t in parsed:
            if t not in ctx.tags:
                ctx.tags.append(t)
        for e in parsed_evidence:
            ctx.evidence.append(f"chronic:{e}")
        if not parsed:
            ctx.evidence.append(f"chronic_unrecognized={chronic_text[:60]}")

    # 孕期/哺乳
    if _first_present(profile, _PREGNANCY_KEYS):
        if "孕妇" not in ctx.tags:
            ctx.tags.append("孕妇")
        ctx.evidence.append("pregnancy:true")
    if _first_present(profile, _LACTATION_KEYS):
        if "哺乳期" not in ctx.tags:
            ctx.tags.append("哺乳期")
        ctx.evidence.append("lactation:true")

    # 冲突：结构化人群标签与 BMI 客观值矛盾时不猜，要求澄清
    if bmi is not None and adult is True:
        if "体重正常" in crowd_tags and bmi >= 24:
            ctx.unclear_reasons.append("population_conflict_normal_vs_bmi")
        if "成人肥胖" in crowd_tags and bmi < 24:
            ctx.unclear_reasons.append("population_conflict_obesity_vs_bmi")
        if "超重" in crowd_tags and bmi >= 28:
            # 客观值更高，按更严格的肥胖处理，不算冲突
            ctx.evidence.append("crowd_overweight_bmi_obese")

    # 明确性：
    # - 有结构化声明（本轮明确声明的场景/文章人群）→ 明确；
    # - 有 crowd_type 标签 → 明确（结构化档案字段）；
    # - 年龄 + BMI 都有 → 明确；
    # - 只拿到慢病/孕期标签 → 足以判断"超范围"，标为明确（但不会满足 required）；
    # - 其余 → 不明确，要求澄清。
    has_exclusion_only = any(t not in ("成人肥胖", "超重", "体重正常") for t in ctx.tags)
    if ctx.declared_tags:
        ctx.clear = True
    elif crowd_tags:
        ctx.clear = True
    elif age is not None and bmi is not None:
        ctx.clear = True
    elif has_exclusion_only:
        ctx.clear = True
    else:
        if not ctx.unclear_reasons:
            if age is None and bmi is None:
                ctx.unclear_reasons.append("no_trusted_population_context")
            elif age is None:
                ctx.unclear_reasons.append("age_missing")
            elif bmi is None:
                ctx.unclear_reasons.append("bmi_missing")

    if ctx.unclear_reasons:
        # 有明确冲突时，即使其他字段齐全也不放行（失败关闭）
        ctx.clear = False
    return ctx


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def _decision(
    status: str,
    code: str,
    *,
    reason: str = "",
    topic: str = "",
    topic_evidence: str = "",
    population: Optional[PopulationContext] = None,
    matched_excluded_population: Optional[Sequence[str]] = None,
    matched_excluded_topic: str = "",
    rule_id: str = "",
) -> Dict[str, Any]:
    return {
        "status": status,
        "code": code,
        "reason": reason,
        "rule_id": rule_id,
        "topic": topic,
        "topic_evidence": topic_evidence,
        "population": population.to_dict() if population else {},
        "matched_excluded_population": list(matched_excluded_population or []),
        "matched_excluded_topic": matched_excluded_topic,
    }


def evaluate_record(
    *,
    rule: Dict[str, Any],
    population: PopulationContext,
    topic: str,
    topic_evidence: str,
    query: str,
) -> Dict[str, Any]:
    """对单条记录做三态判定。异常由上层捕获并按失败关闭处理。"""
    codes = rule.get("codes") or {}
    allowed_topics = [str(t) for t in (rule.get("allowed_topics") or [])]
    excluded_topics = [str(t) for t in (rule.get("excluded_topics") or [])]
    excluded_population = [str(t) for t in (rule.get("excluded_population_tags") or [])]
    required_population = [str(t) for t in (rule.get("required_population_tags") or [])]

    # 1) 主题先判：主题可由问句确定，不依赖人群上下文。明确超范围直接排除。
    if topic in excluded_topics:
        return _decision(
            OUTCOME_EXCLUDE, str(codes.get("topic_excluded") or CODE_TOPIC_EXCLUDED),
            reason="topic_excluded", topic=topic, topic_evidence=topic_evidence,
            population=population, matched_excluded_topic=topic,
            rule_id=str(rule.get("id") or ""),
        )
    if topic not in allowed_topics:
        return _decision(
            OUTCOME_EXCLUDE, str(codes.get("topic_excluded") or CODE_TOPIC_EXCLUDED),
            reason="topic_not_allowed", topic=topic, topic_evidence=topic_evidence,
            population=population, rule_id=str(rule.get("id") or ""),
        )

    # 2) 人群上下文不明确 → 澄清，不默认放行。
    if not population.clear:
        return _decision(
            OUTCOME_CLARIFY, str(codes.get("clarify") or CODE_POPULATION_UNCLEAR),
            reason="population_context_unclear", topic=topic,
            topic_evidence=topic_evidence, population=population,
            rule_id=str(rule.get("id") or ""),
        )

    # 3) 问句里明确提到的疾病/孕期/儿童/体重正常只作为排除触发器：
    #    用于"用户自报超范围"时更保守，不用于"自报在范围内"时放行。
    query_tags, query_evidence = _tags_from_text(query)
    query_exclusions = [t for t in query_tags if t in excluded_population]
    if query_exclusions:
        return _decision(
            OUTCOME_EXCLUDE, str(codes.get("population_excluded") or CODE_POPULATION_EXCLUDED),
            reason="query_declared_exclusion", topic=topic, topic_evidence=topic_evidence,
            population=population, matched_excluded_population=query_exclusions,
            rule_id=str(rule.get("id") or ""),
        )

    # 4) 可信档案里的排除标签优先于 required：多个人群/合并症一律排除。
    profile_exclusions = [t for t in population.tags if t in excluded_population]
    if profile_exclusions:
        return _decision(
            OUTCOME_EXCLUDE, str(codes.get("population_excluded") or CODE_POPULATION_EXCLUDED),
            reason="population_excluded", topic=topic, topic_evidence=topic_evidence,
            population=population, matched_excluded_population=profile_exclusions,
            rule_id=str(rule.get("id") or ""),
        )

    # 5) 命中 required → 放行；否则明确不是目标人群 → 排除。
    if any(t in population.tags for t in required_population):
        return _decision(
            OUTCOME_ALLOW, str(codes.get("allowed") or CODE_ALLOWED),
            reason="allowed", topic=topic, topic_evidence=topic_evidence,
            population=population, rule_id=str(rule.get("id") or ""),
        )
    return _decision(
        OUTCOME_EXCLUDE, str(codes.get("population_excluded") or CODE_POPULATION_EXCLUDED),
        reason="required_population_missing", topic=topic, topic_evidence=topic_evidence,
        population=population, rule_id=str(rule.get("id") or ""),
    )


def _aggregate_outcome(decisions: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    if any(d["status"] == OUTCOME_EXCLUDE for d in decisions):
        first = next(d for d in decisions if d["status"] == OUTCOME_EXCLUDE)
        return OUTCOME_EXCLUDE, first["code"]
    if any(d["status"] == OUTCOME_CLARIFY for d in decisions):
        first = next(d for d in decisions if d["status"] == OUTCOME_CLARIFY)
        return OUTCOME_CLARIFY, first["code"]
    return OUTCOME_ALLOW, CODE_ALLOWED


def fail_closed_hits(
    hits: Sequence[Dict[str, Any]],
    *,
    query: str,
    reason: str,
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """门禁不可用时的失败关闭：只扣住选择器命中的记录，其余原样放行。"""
    prefixes = [
        str(p) for p in ((config or {}).get("fallback_document_prefixes") or [])
    ]
    kept: List[Dict[str, Any]] = []
    clarified: List[Dict[str, Any]] = []
    for hit in hits:
        doc_id = _document_id(hit)
        if is_obesity_meals_record(hit) or any(
            value.startswith(prefix) for value in document_ids(hit) for prefix in prefixes
        ):
            clarified.append({
                "document_id": doc_id,
                "status": OUTCOME_CLARIFY,
                "code": CODE_GATE_UNAVAILABLE,
                "reason": reason,
            })
        else:
            kept.append(hit)
    topic, evidence = classify_topic(query)
    report = {
        "enabled": True,
        "version": (config or {}).get("version", ""),
        "outcome": OUTCOME_CLARIFY if clarified else OUTCOME_ALLOW,
        "code": CODE_GATE_UNAVAILABLE if clarified else CODE_ALLOWED,
        "fail_closed": True,
        "gate_applied": bool(clarified),
        "matched_records": len(clarified),
        "topic": {"value": topic, "evidence": evidence},
        "population_context": {},
        "kept": [_document_id(h) for h in kept],
        "clarified": clarified,
        "excluded": [],
        "reason": reason,
    }
    return kept, report


def apply_scenario_gate(
    hits: Sequence[Dict[str, Any]],
    *,
    query: str,
    population_context: PopulationContext,
    config: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """过滤检索结果并返回 ``(kept_hits, report)``。

    只有命中规则选择器的记录会被判定；其余记录**原样保留**，保证其他证据
    的现有行为不变。
    """
    try:
        cfg = config if config is not None else load_config()
    except Exception as exc:  # 配置缺失/损坏 → 失败关闭
        logger.error("[场景门禁] 配置不可用，按失败关闭处理: %s", exc)
        return fail_closed_hits(
            hits, query=query, reason=f"config_error:{type(exc).__name__}",
        )

    rules = _enabled_rules(cfg)
    topic, topic_evidence = classify_topic(query)
    kept: List[Dict[str, Any]] = []
    decisions: List[Dict[str, Any]] = []
    matched = 0

    for hit in hits:
        rule = _match_rule(hit, rules)
        if rule is None:
            kept.append(hit)
            continue
        matched += 1
        doc_id = _document_id(hit)
        try:
            decision = evaluate_record(
                rule=rule, population=population_context,
                topic=topic, topic_evidence=topic_evidence, query=query,
            )
        except Exception as exc:  # 单条判定失败 → 失败关闭到澄清
            logger.exception("[场景门禁] 判定异常 document_id=%s", doc_id)
            decision = _decision(
                OUTCOME_CLARIFY, CODE_GATE_UNAVAILABLE,
                reason=f"decision_error:{type(exc).__name__}",
                topic=topic, topic_evidence=topic_evidence,
                population=population_context, rule_id=str(rule.get("id") or ""),
            )
        decision["document_id"] = doc_id
        decisions.append(decision)
        if decision["status"] == OUTCOME_ALLOW:
            kept.append(hit)

    if not decisions:
        report = {
            "enabled": True,
            "version": cfg.get("version", ""),
            "outcome": OUTCOME_ALLOW,
            "code": CODE_ALLOWED,
            "fail_closed": False,
            "gate_applied": False,
            "matched_records": 0,
            "topic": {"value": topic, "evidence": topic_evidence},
            "population_context": population_context.to_dict(),
            "kept": [_document_id(h) for h in kept],
            "clarified": [],
            "excluded": [],
        }
        return kept, report

    outcome, code = _aggregate_outcome(decisions)
    report = {
        "enabled": True,
        "version": cfg.get("version", ""),
        "outcome": outcome,
        "code": code,
        "fail_closed": False,
        "gate_applied": True,
        "matched_records": matched,
        "topic": {"value": topic, "evidence": topic_evidence},
        "population_context": population_context.to_dict(),
        "kept": [_document_id(h) for h in kept],
        "clarified": [d for d in decisions if d["status"] == OUTCOME_CLARIFY],
        "excluded": [d for d in decisions if d["status"] == OUTCOME_EXCLUDE],
        "decisions": decisions,
    }
    return kept, report
