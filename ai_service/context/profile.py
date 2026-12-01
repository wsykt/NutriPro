# -*- coding: utf-8 -*-
"""用户档案装配：**字段别名归一 + 派生 + 缺失留痕**。

为什么需要这一层（以及它修掉的那个 bug）
----------------------------------------
改造前档案是在 orchestrator 里用一堆 ``if profile.get(...)`` 内联拼字符串的，
而 Java 侧实际下发的是**规范化后的 snake_case**（``profileToAi``）：

================  ====================  ==================
Java 实际下发       orchestrator 读的      结果
================  ====================  ==================
``height``         ``height_cm``          读不到 → 静默丢失
``weight``         ``weight_kg``          读不到 → 静默丢失
``crowd_type``     ``crowdType``          读不到 → 静默丢失
（不下发 bmi）      ``bmi``                本来就拿不到
================  ====================  ==================

于是模型看到的"今日健康数据"里**只剩姓名 / 性别 / 年龄** ——
而身高、体重、人群标签恰恰是个性化营养建议最依赖的字段。
整条链路不报错、不告警，只是答得越来越泛。

三层防御
--------
1. **别名归一**：两种命名（``height`` / ``height_cm``）都接受，
   调用方不必猜对方用的是哪套；
2. **能算的就算**：只给身高体重时自行推 BMI，不依赖上游一定算好；
3. **缺失与未知字段留痕**：``missing`` / ``unknown_keys`` 会被写进 trace ——
   这样"上游改了字段名"下一次会**看得见**，而不是继续静默丢数据。
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# 别名表：统一名 → 该字段所有可接受的来源键（按优先级）
FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "username": ("username", "name", "user_name"),
    "gender": ("gender", "sex"),
    "age": ("age",),
    "height_cm": ("height_cm", "height"),
    "weight_kg": ("weight_kg", "weight"),
    "bmi": ("bmi",),
    "bmr": ("bmr",),
    "crowd_type": ("crowd_type", "crowdType", "crowd"),
    "taste_preference": ("taste_preference", "tastePreference"),
    "allergic_foods": ("allergic_foods", "allergicFoods", "allergies"),
    "dietary_restrictions": ("dietary_restrictions", "dietaryRestrictions"),
    "activity_level": ("activity_level", "activityLevel"),
}

# 期望一定存在的字段（缺了要记进 missing —— 这几项直接影响建议质量）
EXPECTED = ("age", "height_cm", "weight_kg", "crowd_type")

FIELD_LABELS = {
    "username": "姓名", "gender": "性别", "age": "年龄",
    "height_cm": "身高", "weight_kg": "体重", "bmi": "BMI",
    "bmr": "基础代谢", "crowd_type": "人群标签",
    "taste_preference": "口味偏好", "allergic_foods": "过敏食物",
    "dietary_restrictions": "饮食禁忌", "activity_level": "活动水平",
}

_KNOWN_KEYS = {k for aliases in FIELD_ALIASES.values() for k in aliases}


@dataclass
class ProfileAssembly:
    """档案装配结果（文本 + 可审计的元信息）。"""

    text: str = ""
    used: Dict[str, Any] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)
    derived: List[str] = field(default_factory=list)
    unknown_keys: List[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()

    def to_dict(self) -> Dict[str, Any]:
        """写入 trace 的元信息（字段值本身不入库）。"""
        return {
            "ctx_profile_fields": len(self.used),
            "ctx_profile_missing": ",".join(self.missing)[:200],
            "ctx_profile_derived": ",".join(self.derived)[:200],
            "ctx_profile_unknown": ",".join(self.unknown_keys)[:200],
        }


def _first_present(raw: Dict[str, Any], names: Sequence[str]) -> Tuple[Any, str]:
    """按优先级取第一个非空值，返回 ``(值, 命中的键名)``。"""
    for name in names:
        if name in raw:
            value = raw.get(name)
            if value is not None and str(value).strip() != "":
                return value, name
    return None, ""


def _format(key: str, value: Any) -> str:
    label = FIELD_LABELS.get(key, key)
    if key == "height_cm":
        return f"身高：{value}cm"
    if key == "weight_kg":
        return f"体重：{value}kg"
    if key == "bmi":
        return f"BMI：{value}"
    if key == "bmr":
        return f"基础代谢：{value} kcal"
    if key in ("allergic_foods", "dietary_restrictions"):
        if isinstance(value, (list, tuple, set)):
            value = "、".join(str(v) for v in value)
        return f"{label}：{value}"
    return f"{label}：{value}"


def compute_bmi(height_cm: Any, weight_kg: Any) -> Optional[float]:
    """由身高体重推 BMI。输入不合法时返回 None（不猜）。"""
    try:
        h = float(height_cm) / 100.0
        w = float(weight_kg)
    except (TypeError, ValueError):
        return None
    if h <= 0 or w <= 0:
        return None
    return round(w / (h * h), 1)


def build_profile_block(profile: Optional[Dict[str, Any]]) -> ProfileAssembly:
    """把用户档案装配成可注入的文本块。

    Args:
        profile: 原始档案字典（键名两套命名都接受）。
    """
    asm = ProfileAssembly()
    if not profile or not isinstance(profile, dict):
        asm.missing = list(EXPECTED)
        return asm

    # 未知键留痕：上游加了新字段但这里没登记，会在 trace 里显形，
    # 而不是"悄悄用不上"。忽略下划线开头的内部键。
    asm.unknown_keys = sorted(
        k for k in profile
        if k not in _KNOWN_KEYS and not str(k).startswith("_"))

    for key, aliases in FIELD_ALIASES.items():
        value, _hit = _first_present(profile, aliases)
        if value is not None:
            asm.used[key] = value

    # 派生：只给身高体重时自行算 BMI（上游不保证一定算好）
    if "bmi" not in asm.used:
        bmi = compute_bmi(asm.used.get("height_cm"), asm.used.get("weight_kg"))
        if bmi is not None:
            asm.used["bmi"] = bmi
            asm.derived.append("bmi")

    asm.missing = [k for k in EXPECTED if k not in asm.used]

    lines = [_format(k, asm.used[k]) for k in FIELD_LABELS if k in asm.used]
    if lines:
        asm.text = "【用户档案】\n" + "\n".join(lines)
    return asm


def render_profile(profile: Optional[Dict[str, Any]]) -> str:
    """便捷入口：只要文本。"""
    return build_profile_block(profile).text


# ---------------------------------------------------------------------------
# 跨形状取人群标签（修掉的那个真实 bug）
# ---------------------------------------------------------------------------
# 上游有**两个** health_snapshot 生产者，字段名不同：
#
#   AiChatContextBuilder（聊天路径）  profile.height_cm / weight_kg / **crowdType**
#   AiPipelineController.profileToAi   profile.height / weight / **crowd_type**
#
# 而消费侧只按一种写死了。实测聊天路径下 ``profile.get("crowd_type")``
# 取到**空字符串** —— 后果不是"少一条上下文"，而是
# ``CROWD_BANS.get("")`` 查不到任何规则 → **孕妇 / 糖尿病等特殊人群禁忌
# 在聊天路径上完全不生效**。护栏少了一层，而且链路不报错。
#
# 所以人群标签的读取必须容忍两种形状与嵌套/扁平两种布局。

def crowd_of(snapshot: Optional[Dict[str, Any]], default: str = "") -> str:
    """从 health_snapshot（或 profile 本身）里取出人群标签，跨形状兼容。

    接受三种布局：``{"profile": {...}}``（嵌套）、``{...}``（扁平）、
    以及直接给 profile 字典。
    """
    if not snapshot or not isinstance(snapshot, dict):
        return default
    candidates = []
    nested = snapshot.get("profile")
    if isinstance(nested, dict):
        candidates.append(nested)
    candidates.append(snapshot)
    for candidate in candidates:
        value, _hit = _first_present(candidate, FIELD_ALIASES["crowd_type"])
        if value is not None:
            return str(value).strip()
    return default
