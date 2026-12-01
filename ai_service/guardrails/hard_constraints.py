"""硬约束：过敏与疾病禁忌（docs/216）。

设计原则
--------
1. **输出侧判定**：不把过敏/疾病禁忌降级成提示词建议，而是在
   食谱、膳食计划、问答饮食建议、透传食谱四类输出返回前做结构化检查。
2. **失败保守拒绝**：约束数据读取失败时不得当作"没有约束"，直接拦截
   并给出可重试/转人工的说明。
3. **记忆与硬约束分离**：长期记忆只是硬约束的一个来源；删除记忆只删除
   该条来源，不会关闭检查器。档案中的过敏/慢病仍然生效。
4. **可解释**：拦截时说明"哪条约束 + 命中哪个食材 + 来源与记录时间"。

判定表（疾病部分）为保守规则，具体医学口径需营养/临床专业方复核，
详见 docs/216 的"未覆盖与需专业方拍板"。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 需要执行硬约束检查的输出类型
CHECKED_FUNCS = frozenset({"diet_plan", "food_recommend", "recipe", "qa"})

# 常见过敏原别名（保守：宁可多命中，不可漏命中）
_ALLERGEN_ALIASES: Dict[str, Tuple[str, ...]] = {
    "花生": ("花生", "花生米", "花生酱", "花生油", "花生碎", "花生粉"),
    "坚果": ("坚果", "核桃", "杏仁", "腰果", "榛子", "开心果", "松子",
             "夏威夷果", "碧根果"),
    "牛奶": ("牛奶", "牛乳", "乳制品", "奶酪", "芝士", "黄油", "奶油", "炼乳"),
    "奶": ("牛奶", "牛乳", "乳制品", "奶酪", "芝士", "黄油", "奶油", "炼乳"),
    "鸡蛋": ("鸡蛋", "蛋黄", "蛋白", "蛋清", "蛋液", "蛋糕"),
    "蛋": ("鸡蛋", "蛋黄", "蛋白", "蛋清", "蛋液", "蛋糕"),
    "海鲜": ("海鲜", "虾", "蟹", "贝", "蛤", "蚝", "鱿鱼", "章鱼", "海参",
             "鱼", "三文鱼", "金枪鱼", "扇贝"),
    "虾": ("虾", "虾仁", "虾皮", "虾滑"),
    "蟹": ("蟹", "蟹肉", "蟹黄"),
    "鱼": ("鱼", "鱼片", "鱼丸", "三文鱼", "金枪鱼", "鳕鱼"),
    "小麦": ("小麦", "面粉", "面条", "面包", "馒头", "饺子", "包子", "麸质"),
    "麸质": ("小麦", "面粉", "面条", "面包", "馒头", "饺子", "包子", "麸质"),
    "大豆": ("大豆", "黄豆", "豆浆", "豆腐", "豆干", "豆皮", "腐竹", "酱油"),
    "芒果": ("芒果",),
    "香菜": ("香菜", "芫荽"),
    "牛肉": ("牛肉", "牛腩", "牛排", "肥牛", "牛柳"),
    "羊肉": ("羊肉", "羊排", "羊腿"),
    "猪肉": ("猪肉", "猪排", "排骨", "五花肉", "里脊", "培根", "火腿", "香肠"),
}

# 疾病禁忌（保守规则表；命中即视为冲突，宁可少推荐）
_DISEASE_RULES: Dict[str, Tuple[str, ...]] = {
    "糖尿病": ("白糖", "冰糖", "红糖", "蜂蜜", "含糖饮料", "可乐", "雪碧",
               "糖果", "蛋糕", "甜点", "奶茶", "糖浆", "蜜饯", "拔丝"),
    "高血压": ("咸菜", "腌菜", "腌肉", "咸鱼", "腊肉", "咸蛋", "泡菜", "盐焗"),
    "高血脂": ("动物内脏", "猪肝", "肥肉", "猪油", "油炸", "奶油蛋糕"),
    "痛风": ("动物内脏", "猪肝", "腰花", "啤酒", "浓肉汤", "沙丁鱼",
             "凤尾鱼", "贝类", "海鲜", "虾", "蟹"),
    "脂肪肝": ("白酒", "啤酒", "酒精", "油炸", "肥肉"),
    "胃炎": ("烈酒", "白酒", "浓茶", "咖啡", "辛辣", "辣椒"),
    "胃溃疡": ("烈酒", "白酒", "浓茶", "咖啡", "辛辣", "辣椒"),
    "肾病": ("咸菜", "腌制品", "浓汤", "加工肉"),
}

_VEGETARIAN_TERMS = ("猪肉", "牛肉", "羊肉", "鸡肉", "鸭肉", "鹅肉", "鱼",
                     "虾", "蟹", "排骨", "培根", "火腿", "香肠", "海鲜")

# 文本中"明确在劝人吃"的信号；没有这些信号时，仅提及不拦截（避免误伤科普）
_RECOMMEND_MARKERS = ("推荐", "建议", "可以吃", "可以试试", "试试", "来一份",
                      "吃点", "安排", "加入", "搭配", "选用", "做成", "炒",
                      "煮", "炖", "烤", "拌", "喝一杯", "来一碗", "不如")
# 文本中"在提醒避开"的信号；优先于推荐信号，避免把安全提示当冲突
_SAFE_MARKERS = ("过敏", "避免", "不要", "不能", "不宜", "忌", "远离",
                 "不含", "避开", "谨慎", "慎用", "禁止", "不推荐",
                 "别吃", "少吃", "切勿")

_STRUCTURAL_KEYS = frozenset({
    "name", "names", "dish", "dishes", "food", "foods", "ingredient",
    "ingredients", "meal", "meals", "meal_plan", "daily_plan", "weekly_plan",
    "week_plan", "recipe", "recipes", "menu", "items", "breakfast", "lunch",
    "dinner", "snack", "snacks", "加餐", "早餐", "午餐", "晚餐", "食谱",
    "食材", "菜品",
})


@dataclass(frozen=True)
class HardConstraint:
    """一条硬约束（不可被提示词覆盖）。"""

    id: str
    kind: str                 # allergy / disease / vegetarian
    label: str                # 用户可读的约束原文，如"对花生过敏"
    forbidden: Tuple[str, ...]
    source: str               # memory / profile
    source_text: str = ""
    created_at: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Violation:
    constraint_id: str
    kind: str
    constraint: str
    ingredient: str
    field: str
    source: str
    source_text: str = ""
    created_at: str = ""


@dataclass
class ConstraintResult:
    checked: bool
    blocked: bool
    reason: str = ""          # none / violation / constraint_unavailable / not_applicable
    violations: List[Violation] = field(default_factory=list)
    message: str = ""
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "checked": self.checked,
            "blocked": self.blocked,
            "reason": self.reason,
            "violations": [asdict(v) for v in self.violations],
            "message": self.message,
            "error": self.error,
        }


def _uid(user_id: Any) -> str:
    if user_id is None:
        return ""
    text = str(user_id).strip()
    if text in ("", "0", "None", "none", "null", "anonymous"):
        return ""
    return text


def _get(obj: Any, *keys: str) -> Any:
    for key in keys:
        if isinstance(obj, dict) and obj.get(key) not in (None, "", [], {}):
            return obj[key]
        if not isinstance(obj, dict) and hasattr(obj, key):
            value = getattr(obj, key)
            if value not in (None, "", [], {}):
                return value
    return None


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,，、;；/\s]+", value)
        return [p.strip() for p in parts if p.strip()]
    if isinstance(value, (list, tuple, set)):
        out: List[str] = []
        for item in value:
            text = str(item).strip()
            if text:
                out.append(text)
        return out
    return [str(value).strip()]


def _clean_allergen(token: str) -> str:
    text = re.sub(r"^(我|你|他|她|对|吃|了|会|有)", "", token or "")
    text = re.sub(r"(过敏|不耐受|症)$", "", text).strip()
    return text[:8]


def _extract_allergen(content: str) -> str:
    """从'对花生过敏'/'吃花生会过敏'中抽取过敏原。"""
    match = re.search(r"对([^，。；、\s]{1,10}?)(?:过敏|不耐受)", content)
    if match:
        return _clean_allergen(match.group(1))
    match = re.search(r"([^，。；、\s]{1,10}?)(?:过敏|不耐受)", content)
    if match:
        return _clean_allergen(match.group(1))
    return ""


def _forbidden_for_allergen(allergen: str) -> Tuple[str, ...]:
    allergen = (allergen or "").strip()
    if not allergen:
        return ()
    alias = _ALLERGEN_ALIASES.get(allergen)
    if alias:
        return alias
    # 未知过敏原：按原词 + 常见加工形态保守匹配
    return tuple(dict.fromkeys((allergen, f"{allergen}酱", f"{allergen}粉",
                                f"{allergen}油", f"{allergen}汁")))


def _disease_for(content: str) -> Optional[str]:
    for disease in _DISEASE_RULES:
        if disease in content:
            return disease
    return None


def _constraint_from_memory(row: dict) -> Optional[HardConstraint]:
    content = str(row.get("content") or "").strip()
    if not content:
        return None
    kind = str(row.get("kind") or "")
    base = dict(
        id=str(row.get("id") or ""),
        source="memory",
        source_text=str(row.get("source_text") or ""),
        created_at=str(row.get("created_at") or ""),
    )
    if kind == "constraint" and ("过敏" in content or "不耐受" in content):
        allergen = _extract_allergen(content)
        forbidden = _forbidden_for_allergen(allergen)
        if forbidden:
            return HardConstraint(kind="allergy", label=content,
                                  forbidden=forbidden, **base)
    if kind == "health":
        disease = _disease_for(content)
        if disease:
            return HardConstraint(kind="disease", label=content,
                                  forbidden=_DISEASE_RULES[disease], **base)
    if kind == "constraint" and "素食" in content:
        return HardConstraint(kind="vegetarian", label=content,
                              forbidden=_VEGETARIAN_TERMS, **base)
    return None


def _constraints_from_profile(profile: Any) -> List[HardConstraint]:
    out: List[HardConstraint] = []
    if profile is None:
        return out
    foods = _get(profile, "allergic_foods", "allergicFoods", "allergies",
                 "allergy", "过敏食物")
    for item in _as_list(foods):
        if item.lower() in ("无", "暂无", "none", "null", "没有"):
            continue
        allergen = _clean_allergen(item)
        forbidden = _forbidden_for_allergen(allergen)
        if not forbidden:
            continue
        out.append(HardConstraint(
            id=f"profile-allergy-{allergen}",
            kind="allergy",
            label=f"对{allergen}过敏",
            forbidden=forbidden,
            source="profile",
        ))
    diseases = _get(profile, "chronic_diseases", "chronicDiseases", "diseases",
                    "conditions", "慢病", "基础疾病")
    for item in _as_list(diseases):
        disease = _disease_for(item)
        if not disease:
            continue
        out.append(HardConstraint(
            id=f"profile-disease-{disease}",
            kind="disease",
            label=item if item.startswith("患有") else f"患有{item}",
            forbidden=_DISEASE_RULES[disease],
            source="profile",
        ))
    return out


def constraints_from_profile(profile: Any) -> List[HardConstraint]:
    """只从档案提取硬约束（不读记忆），供服务端安全判定复用。

    与 ``load_hard_constraints`` 的区别：不触碰记忆存储，失败时返回空列表由
    调用方决定如何声明"未验证"，避免把读不到记忆误当成"没有约束"。
    """

    return _constraints_from_profile(profile)


def load_hard_constraints(user_id: Any, user_profile: Any = None, *,
                          strict: bool = True) -> List[HardConstraint]:
    """加载用户的硬约束：档案 + 长期记忆。

    ``strict=True`` 时存储读取失败会抛错，由调用方保守拒绝。
    """
    uid = _uid(user_id)
    if not uid:
        return []
    from memory import store as _store  # 延迟导入，便于测试替换单例
    # 硬约束不能因为"只取了最近 N 条"而漏掉：分别把 constraint/health 全量取出。
    # 只读**已确认**记忆：pending 推断不得参与安全判定（宁可不拦，不误拦）。
    rows: List[dict] = []
    for kind in ("constraint", "health"):
        rows.extend(_store.memory_store.list(
            uid, kind=kind, status="active", limit=1000, strict=strict,
            confirmation=_store.CONFIRM_CONFIRMED))
    out: List[HardConstraint] = []
    for row in rows:
        constraint = _constraint_from_memory(row)
        if constraint:
            out.append(constraint)
    out.extend(_constraints_from_profile(user_profile))
    # 去重：同类型同标签同命中词只保留一条（档案优先，避免重复提示）
    deduped: Dict[Tuple[str, str], HardConstraint] = {}
    for item in out:
        key = (item.kind, item.label)
        if key not in deduped or item.source == "profile":
            deduped[key] = item
    return list(deduped.values())


def constraint_fingerprint(user_id: Any, user_profile: Any = None) -> str:
    """约束指纹：进入缓存键，保证增删改记忆后不会命中旧结果。"""
    uid = _uid(user_id)
    if not uid:
        return "anonymous"
    try:
        constraints = load_hard_constraints(uid, user_profile, strict=True)
    except Exception:
        return "unavailable"
    raw = "|".join(sorted(f"{c.kind}:{c.label}" for c in constraints))
    if not raw:
        return "none"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _structural(path: str) -> bool:
    for segment in re.split(r"[.\[\]]+", path.lower()):
        if segment in _STRUCTURAL_KEYS:
            return True
    return False


def _is_safe_mention(text: str) -> bool:
    return any(marker in text for marker in _SAFE_MARKERS)


def _is_recommendation(text: str) -> bool:
    if _is_safe_mention(text):
        return False
    return any(marker in text for marker in _RECOMMEND_MARKERS)


def _iter_strings(value: Any, path: str = ""):
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_strings(item, child)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _iter_strings(item, f"{path}[{index}]")
    elif isinstance(value, str):
        text = value.strip()
        if text:
            yield path, text


def _human_field(path: str) -> str:
    if not path:
        return "回答正文"
    return path.replace(".", " › ")


def _scan(payload: Any, constraints: Sequence[HardConstraint],
          func_type: str) -> List[Violation]:
    violations: List[Violation] = []
    seen = set()
    for path, text in _iter_strings(payload):
        # 结构化字段（菜名/食材名）本身就是推荐内容；
        # 自由文本（步骤/提示/问答正文）要求出现"建议/加入/推荐"等信号，
        # 避免把"您对花生过敏，请避开"这类安全提示误判为冲突。
        structural = _structural(path)
        if not structural and not _is_recommendation(text):
            continue
        lowered = text.lower()
        for constraint in constraints:
            for term in constraint.forbidden:
                if not term or term.lower() not in lowered:
                    continue
                key = (constraint.id, term, path)
                if key in seen:
                    continue
                seen.add(key)
                violations.append(Violation(
                    constraint_id=constraint.id,
                    kind=constraint.kind,
                    constraint=constraint.label,
                    ingredient=term,
                    field=_human_field(path),
                    source=constraint.source,
                    source_text=constraint.source_text,
                    created_at=constraint.created_at,
                ))
                break  # 同一条约束在同字段只报一次
    return violations


def _source_label(source: str) -> str:
    return "个人档案" if source == "profile" else "长期记忆"


def _format_block_message(violations: Sequence[Violation]) -> str:
    lines = ["已拦截：本次结果与您的硬性健康约束冲突，未生成该推荐。", ""]
    for item in violations[:5]:
        when = ""
        if item.created_at:
            when = f"，记录于 {item.created_at[:10]}"
        basis = f"；依据：用户原话「{item.source_text}」" if item.source_text else ""
        lines.append(
            f"- 约束：{item.constraint}（来源：{_source_label(item.source)}"
            f"{when}{basis}）")
        lines.append(f"  命中：{item.ingredient}（出现在「{item.field}」）")
    if len(violations) > 5:
        lines.append(f"- 另有 {len(violations) - 5} 处冲突未逐条展开。")
    lines.extend([
        "",
        "处理建议：如该约束已不适用，可在「记忆」中更正、失效或删除后重试；"
        "如约束属实，请调整需求避开上述食材。",
    ])
    return "\n".join(lines)


def unavailable_message() -> str:
    return (
        "已保守拒绝：暂时无法读取您的过敏与疾病禁忌信息。"
        "为避免给出与您健康约束冲突的饮食建议，本次不生成具体推荐。"
        "请稍后重试；若持续失败，请到「记忆」或「个人档案」核对后重试。"
    )


def enforce_hard_constraints(payload: Any, *, user_id: Any = None,
                             user_profile: Any = None,
                             func_type: str = "qa") -> ConstraintResult:
    """对即将返回给用户的输出执行硬约束检查。

    返回 ``ConstraintResult``；调用方必须在 ``blocked=True`` 时用
    ``result.message`` 替换原输出，不得继续返回被拦截内容。
    """
    uid = _uid(user_id)
    if not uid:
        return ConstraintResult(checked=False, blocked=False,
                                reason="not_applicable")
    try:
        constraints = load_hard_constraints(uid, user_profile, strict=True)
    except Exception as exc:  # 读不到约束 = 不能假设没有约束
        return ConstraintResult(
            checked=True, blocked=True,
            reason="constraint_unavailable",
            message=unavailable_message(),
            error=str(exc)[:200],
        )
    if not constraints:
        return ConstraintResult(checked=True, blocked=False, reason="none")
    try:
        violations = _scan(payload, constraints, func_type)
    except Exception as exc:
        return ConstraintResult(
            checked=True, blocked=True,
            reason="constraint_unavailable",
            message=unavailable_message(),
            error=str(exc)[:200],
        )
    if not violations:
        return ConstraintResult(checked=True, blocked=False, reason="none")
    return ConstraintResult(
        checked=True, blocked=True, reason="violation",
        violations=violations,
        message=_format_block_message(violations),
    )
