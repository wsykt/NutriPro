# -*- coding: utf-8 -*-
"""上下文可信度分层（docs/204）。

问题
----
改造前进入模型上下文的是一锅粥：用户亲口说的事实、历史沉淀记忆、系统推导
（BMI/TDEE/活动水平）以及"根本没取到的数据"混在同一段文本里。模型无法区分
轻重，最坏的结果是**旧画像/旧记忆覆盖用户刚做的更正**，而且事后无法回答
"模型当时到底看到了什么"。

本模块引入 ``ContextEnvelope``，把上下文按可信度分四层：

- ``user_stated``：用户明确陈述/记录（本轮对话、用户档案、App 内记录）；
- ``confirmed_memory``：已确认记忆（历史对话沉淀）；
- ``derived``：系统按公式/规则推导，**不是用户事实**；
- ``missing``：没取到或没记录（``no_records`` / ``fetch_failed`` /
  ``not_collected``），以及"已观测到 0"（``observed_zero``，属于观测事实，
  不放进缺失层）。

冲突消解
--------
优先级固定为 ``user_stated > confirmed_memory > derived``；同层内
**更明确（explicit）> 更新（observed_at）**。若同层同优先级仍无法判定，
不采用"后写覆盖先写"，而是标记 ``needs_confirmation`` 并保留双方。
健康限制（过敏/疾病）冲突**不静默覆盖**，必须由人或业务确认（docs/198 §5.4）。

缺失纪律
--------
缺失层永远显式出现在 prompt 里，且推导值**不能**清除缺失标记：运动数据没取到
时，TDEE 仍可基于默认活动系数推导，但必须标注"默认值、输入不完整"，不得写成
"用户没有运动"或"0 次"。

可观测
------
``to_dict()`` 记录分层条目、冲突裁决、缺失原因与渲染指纹；
``to_trace_fields()`` 只写计数/指纹，不写健康正文。
"""

import copy
import hashlib
import logging
import re
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 当前请求最近一次装配的信封（异步/线程安全）。只用于把"模型看到了什么"
# 放进响应 _meta 与 trace，不参与任何业务判断。
_LAST_ENVELOPE: ContextVar[Optional["ContextEnvelope"]] = ContextVar(
    "ctx_last_envelope", default=None)


def reset_last_envelope() -> None:
    _LAST_ENVELOPE.set(None)


def get_last_envelope() -> Optional["ContextEnvelope"]:
    return _LAST_ENVELOPE.get()

# ---------------------------------------------------------------- 四层与状态
TIER_USER_STATED = "user_stated"
TIER_CONFIRMED_MEMORY = "confirmed_memory"
TIER_DERIVED = "derived"
TIER_MISSING = "missing"

TIER_LABELS = {
    TIER_USER_STATED: "A 用户明确陈述/记录",
    TIER_CONFIRMED_MEMORY: "B 已确认记忆",
    TIER_DERIVED: "C 系统推导（不是用户事实）",
    TIER_MISSING: "D 缺失（未记录/未取到）",
}
TIER_RANK = {
    TIER_USER_STATED: 3,
    TIER_CONFIRMED_MEMORY: 2,
    TIER_DERIVED: 1,
    TIER_MISSING: 0,
}

# 缺失原因（与 docs/198 的四态口径一致）
MISSING_NO_RECORDS = "no_records"
MISSING_FETCH_FAILED = "fetch_failed"
MISSING_NOT_COLLECTED = "not_collected"
MISSING_OBSERVED_ZERO = "observed_zero"

REASON_LABELS = {
    MISSING_NO_RECORDS: "无记录（查询成功，但窗口内没有记录）",
    MISSING_FETCH_FAILED: "未取到（工具/网络失败，不代表没有）",
    MISSING_NOT_COLLECTED: "未采集（没有查询或缺少输入）",
    MISSING_OBSERVED_ZERO: "已观测为 0（是观测事实，不是缺失）",
}

# 这些键一旦冲突，不允许静默覆盖（医学/安全）
_CONFIRM_REQUIRED_PREFIXES = ("health.allergy.", "health.condition.")

_RECORD_LABELS = {
    "diet": "饮食记录",
    "exercise": "运动记录",
    "body": "体重/身体记录",
    "report": "报告",
}


@dataclass
class TrustItem:
    """一条进入上下文的事实/推导/缺失声明。"""

    key: str
    tier: str
    value: Any = None
    text: str = ""
    source: str = ""
    detail: str = ""
    observed_at: str = ""
    state: str = ""
    explicit: bool = False
    scope: str = "profile"
    seq: int = 0
    render: bool = True
    requires_confirmation: bool = False
    incomplete: bool = False

    def display(self) -> str:
        text = (self.text or "").strip()
        if text:
            return text
        return "" if self.value is None else str(self.value)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "tier": self.tier,
            "value": self.value,
            "source": self.source,
            "state": self.state,
            "detail": self.detail,
            "observed_at": self.observed_at,
            "explicit": self.explicit,
            "incomplete": self.incomplete,
        }


@dataclass
class Conflict:
    """一次冲突裁决（有据可查）。"""

    key: str
    scope: str
    winner: TrustItem
    loser: TrustItem
    rule: str
    decision: str = "override"  # override / needs_confirmation

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "scope": self.scope,
            "rule": self.rule,
            "decision": self.decision,
            "winner": self.winner.to_dict(),
            "loser": self.loser.to_dict(),
        }

    def render_line(self) -> str:
        w = self.winner.display()
        l = self.loser.display()
        if self.decision == "needs_confirmation":
            return (f"- {self.key}：保留「{w}」；本轮出现相反表述「{l}」；"
                    f"规则：健康限制冲突不静默覆盖，需人工确认")
        return (f"- {self.key}：采用「{w}」（{TIER_LABELS[self.winner.tier]}，"
                f"{self.winner.source or '未知来源'}）；覆盖「{l}」"
                f"（{TIER_LABELS[self.loser.tier]}，{self.loser.source or '未知来源'}）；"
                f"规则：{self.rule}")


class ContextEnvelope:
    """四层上下文容器：装配 → 冲突消解 → 渲染 → 留痕。"""

    def __init__(self, subject_id: Any = None, period: Optional[Dict[str, str]] = None,
                 input_revision: str = "", revision: str = "ctx-r1"):
        self.subject_id = subject_id
        self.period = period or {}
        self.input_revision = input_revision
        self.revision = revision
        self._items: List[TrustItem] = []
        self._seq = 0
        self.conflicts: List[Conflict] = []
        self._resolved = False

    # ------------------------------------------------------------ 装配
    def add(self, tier: str, key: str, *, value: Any = None, text: str = "",
            source: str = "", detail: str = "", observed_at: str = "",
            state: str = "", explicit: bool = False, scope: str = "profile",
            render: bool = True) -> TrustItem:
        if tier not in TIER_RANK:
            raise ValueError(f"未知可信度层: {tier}")
        self._seq += 1
        item = TrustItem(
            key=key, tier=tier, value=value, text=text, source=source,
            detail=detail, observed_at=observed_at, state=state,
            explicit=explicit, scope=scope, seq=self._seq, render=render)
        self._items.append(item)
        self._resolved = False
        return item

    def add_missing(self, key: str, reason: str, *, text: str = "",
                    source: str = "", detail: str = "",
                    scope: str = "profile") -> TrustItem:
        """缺失必须显式声明；``reason`` 用四态之一。"""
        if reason not in REASON_LABELS:
            reason = MISSING_NOT_COLLECTED
        line = text or f"{key}：{REASON_LABELS[reason]}"
        return self.add(
            TIER_MISSING, key, text=line, source=source or "missing",
            detail=detail, state=reason, scope=scope)

    @property
    def items(self) -> List[TrustItem]:
        return list(self._items)

    def is_empty(self) -> bool:
        return not self._items

    # ------------------------------------------------------------ 冲突消解
    def resolve(self) -> List[Conflict]:
        """固定优先级消解；不依赖"后写覆盖先写"。"""
        if self._resolved:
            return self.conflicts

        active = {id(it) for it in self._items}
        conflicts: List[Conflict] = []
        groups: Dict[Tuple[str, str], List[TrustItem]] = defaultdict(list)
        for item in self._items:
            groups[(item.scope, item.key)].append(item)

        for (scope, key), group in groups.items():
            facts = [it for it in group if it.tier != TIER_MISSING]
            missings = [it for it in group if it.tier == TIER_MISSING]
            if not facts:
                continue

            ordered = sorted(facts, key=_rank, reverse=True)
            top = ordered[0]
            tied = [it for it in ordered[1:] if _rank(it) == _rank(top)
                    and not _same_value(it, top)]
            if tied:
                # 同层、同明确度、同时间：不猜，保留双方并要求确认。
                for other in tied:
                    conflicts.append(Conflict(
                        key=key, scope=scope, winner=top, loser=other,
                        rule="ambiguous_same_priority", decision="needs_confirmation"))
                continue

            for loser in ordered[1:]:
                if _same_value(top, loser):
                    # 同值重复（例如本轮陈述与刚沉淀的记忆）：去掉低层重复项。
                    if loser.tier != top.tier:
                        active.discard(id(loser))
                    continue

                if (_requires_confirmation(key) and top.tier == TIER_USER_STATED
                        and top.source == "chat"):
                    # 只有**本轮用户陈述**与健康限制冲突时才要求确认。
                    # 档案与记忆表述同一过敏原（"花生" vs "对花生过敏"）不是
                    # 冲突，否则会写出"本轮出现相反表述"这种假记录。
                    top.requires_confirmation = True
                    conflicts.append(Conflict(
                        key=key, scope=scope, winner=top, loser=loser,
                        rule="health_restriction_conflict_requires_confirmation",
                        decision="needs_confirmation"))
                    continue  # 保留双方，避免静默解除过敏/疾病限制

                rule = _conflict_rule(top, loser)
                if rule == "ambiguous_same_priority":
                    conflicts.append(Conflict(
                        key=key, scope=scope, winner=top, loser=loser,
                        rule=rule, decision="needs_confirmation"))
                    continue
                active.discard(id(loser))
                conflicts.append(Conflict(
                    key=key, scope=scope, winner=top, loser=loser,
                    rule=rule, decision="override"))

            # 缺失：只有用户陈述/已确认记忆才能解除；推导值不能填空。
            if top.tier in (TIER_USER_STATED, TIER_CONFIRMED_MEMORY):
                for missing in missings:
                    active.discard(id(missing))
            elif missings:
                top.incomplete = True
                top.detail = (top.detail + "；" if top.detail else "") + \
                    "输入不完整，缺失项见 D 层"

        self._items = [it for it in self._items if id(it) in active]
        self.conflicts = conflicts
        self._resolved = True
        return self.conflicts

    # ------------------------------------------------------------ 渲染
    def render(self) -> str:
        self.resolve()
        lines: List[str] = [
            "【上下文可信度分层（A > B > C；D = 缺失）】",
            "判定规则：A/B 是事实，C 是系统按公式/规则推导（不是用户事实），"
            "D 表示没有取到或没有记录。D 不得当作 0，也不得推断成“没有”；"
            "冲突按“更新且更明确”优先，健康限制冲突不自动覆盖、需确认。",
        ]
        if self.period:
            lines.append(f"查询时段：{self.period.get('start', '')} ~ "
                         f"{self.period.get('end', '')}"
                         f"（{self.period.get('timezone', 'Asia/Shanghai')}）")
        if self.input_revision:
            lines.append(f"输入版本：{self.input_revision}")

        for tier in (TIER_USER_STATED, TIER_CONFIRMED_MEMORY,
                     TIER_DERIVED, TIER_MISSING):
            section = [it for it in self._items
                       if it.tier == tier and it.render]
            if not section:
                continue
            lines.append("")
            lines.append(f"【{TIER_LABELS[tier]}】")
            for item in section:
                text = item.display()
                if not text:
                    continue
                if item.detail:
                    text = f"{text}（依据：{item.detail}）"
                lines.append(text if text.startswith("- ") else f"- {text}")

        if self.conflicts:
            lines.append("")
            lines.append("【冲突裁决（有据可查）】")
            grouped: Dict[Tuple[str, str], List[Conflict]] = {}
            order: List[Tuple[str, str]] = []
            for conflict in self.conflicts:
                group_key = (conflict.key, conflict.decision)
                if group_key not in grouped:
                    grouped[group_key] = []
                    order.append(group_key)
                grouped[group_key].append(conflict)
            for group_key in order:
                group = grouped[group_key]
                if group[0].decision != "needs_confirmation":
                    lines.append(group[0].render_line())
                    continue
                winner = group[0].winner.display()
                losers = "；".join(dict.fromkeys(c.loser.display() for c in group))
                lines.append(
                    f"- {group_key[0]}：保留「{winner}」；本轮出现相反表述「{losers}」；"
                    "规则：健康限制/同优先级歧义不静默覆盖，需人工确认")

        return "\n".join(lines).strip()

    # ------------------------------------------------------------ 观测
    def fingerprint(self) -> str:
        return hashlib.sha256(self.render().encode("utf-8")).hexdigest()[:16]

    def to_dict(self, include_render: bool = False) -> Dict[str, Any]:
        self.resolve()
        tiers = {tier: 0 for tier in TIER_RANK}
        for item in self._items:
            tiers[item.tier] = tiers.get(item.tier, 0) + 1
        data = {
            "revision": self.revision,
            "subject_id": self.subject_id,
            "period": self.period,
            "input_revision": self.input_revision,
            "tiers": tiers,
            "items": [it.to_dict() for it in self._items],
            "missing": [{"key": it.key, "reason": it.state}
                        for it in self._items if it.tier == TIER_MISSING],
            "conflicts": [c.to_dict() for c in self.conflicts],
            "fingerprint": self.fingerprint(),
        }
        if include_render:
            data["rendered"] = self.render()
        else:
            data["rendered_chars"] = len(self.render())
        return data

    def to_trace_fields(self) -> Dict[str, Any]:
        self.resolve()
        tiers = {tier: 0 for tier in TIER_RANK}
        for item in self._items:
            tiers[item.tier] = tiers.get(item.tier, 0) + 1
        return {
            "ctx_trust_revision": self.revision,
            "ctx_trust_input_revision": self.input_revision,
            "ctx_trust_user_stated": tiers.get(TIER_USER_STATED, 0),
            "ctx_trust_memory": tiers.get(TIER_CONFIRMED_MEMORY, 0),
            "ctx_trust_derived": tiers.get(TIER_DERIVED, 0),
            "ctx_trust_missing": tiers.get(TIER_MISSING, 0),
            "ctx_trust_conflicts": len(self.conflicts),
            "ctx_trust_conflict_rules": ",".join(
                sorted({c.rule for c in self.conflicts}))[:200],
            "ctx_trust_fingerprint": self.fingerprint(),
        }


class ContextText(str):
    """带信封的上下文文本（保持 ``str`` 兼容，避免改动既有调用契约）。"""

    def __new__(cls, text: str, envelope: Optional[ContextEnvelope] = None):
        obj = super().__new__(cls, text)
        obj.envelope = envelope
        return obj


def _rank(item: TrustItem) -> Tuple[int, int, str]:
    return (TIER_RANK.get(item.tier, 0), 1 if item.explicit else 0,
            item.observed_at or "")


def _same_value(a: TrustItem, b: TrustItem) -> bool:
    if a.value is not None and b.value is not None:
        return str(a.value).strip() == str(b.value).strip()
    return (a.display().strip() == b.display().strip())


def _requires_confirmation(key: str) -> bool:
    return any(key.startswith(prefix) for prefix in _CONFIRM_REQUIRED_PREFIXES)


def _conflict_rule(winner: TrustItem, loser: TrustItem) -> str:
    if winner.tier == TIER_USER_STATED and loser.tier == TIER_CONFIRMED_MEMORY:
        return ("user_correction_over_memory" if winner.explicit
                else "user_statement_over_memory")
    if winner.tier == TIER_USER_STATED and loser.tier == TIER_USER_STATED:
        if winner.explicit and not loser.explicit:
            return "explicit_over_implicit"
        if (winner.observed_at or "") > (loser.observed_at or ""):
            return "newer_over_older"
        return "ambiguous_same_priority"
    if winner.tier == TIER_USER_STATED and loser.tier == TIER_DERIVED:
        return "user_statement_over_derived"
    if winner.tier == TIER_CONFIRMED_MEMORY and loser.tier == TIER_DERIVED:
        return "confirmed_memory_over_derived"
    if winner.tier == TIER_CONFIRMED_MEMORY and loser.tier == TIER_CONFIRMED_MEMORY:
        if (winner.observed_at or "") > (loser.observed_at or ""):
            return "newer_over_older"
        return "ambiguous_same_priority"
    return "priority_order"


# ---------------------------------------------------------------- 用户陈述抽取
_WEIGHT_VALUE = r"(\d{2,3}(?:\.\d+)?)\s*(kg|公斤|千克|斤)"
_HEIGHT_VALUE = r"(\d{2,3}(?:\.\d+)?)\s*(cm|厘米|公分|米|m)"
# 只认第一人称陈述（"我体重62kg"/"我的体重是62kg"），
# 避免把"体重70kg的人需要多少热量"这种假设句写进用户档案。
_WEIGHT_RE = re.compile(
    r"我(?:的)?[^，。！？\n]{0,6}?体重(?:现在|目前|已经|是|为|有)?"
    r"\s*[:：]?\s*" + _WEIGHT_VALUE, re.I)
_HEIGHT_RE = re.compile(
    r"我(?:的)?[^，。！？\n]{0,6}?身高(?:现在|目前|已经|是|为|有)?"
    r"\s*[:：]?\s*" + _HEIGHT_VALUE, re.I)
# 明确的自我更正可以不带"我"（"体重改成62kg了"）
_WEIGHT_CORRECTION_RE = re.compile(
    r"体重(?:现在|目前|已经)?(?:改成|变成|降到|增到|更正为|修正为|改为)"
    r"\s*[:：]?\s*" + _WEIGHT_VALUE, re.I)
_HEIGHT_CORRECTION_RE = re.compile(
    r"身高(?:现在|目前|已经)?(?:改成|变成|更正为|修正为|改为)"
    r"\s*[:：]?\s*" + _HEIGHT_VALUE, re.I)
_AGE_RE = re.compile(r"我(?:今年)?\s*(\d{1,3})\s*(?:岁|周岁)")
_CORRECTION_MARK = re.compile(r"改|更正|记错|不是|其实|现在|目前|已经|变成")
# 过去/假设语境：即使命中了第一人称句式，也不是"当前生效的事实"，
# 不能写进档案（"我体重70kg的时候…"、"如果我身高180"）。
_PAST_OR_HYPOTHETICAL = re.compile(
    r"的时候|那时|当时|以前|之前|曾经|去年|前年|小时候|假如|如果|要是|假设|目标")
# 估算/不确定表述：同样不能当事实写库（"大概62kg"、"62kg左右"）。
_APPROXIMATE = re.compile(r"大概|大约|差不多|左右|估计|可能|应该|好像")

# 过敏对象：对(花生)过敏
_ALLERGY_TOKEN = re.compile(r"对([\u4e00-\u9fa5A-Za-z0-9]{1,8}?)过敏")


def _plausible_weight(value: float) -> bool:
    return 20 <= value <= 300


def _plausible_height_cm(value: float) -> bool:
    return 80 <= value <= 250


def _to_cm(value: float, unit: str) -> float:
    if unit.lower() in ("米", "m"):
        return round(value * 100, 1)
    return value


def _to_kg(value: float, unit: str) -> float:
    if unit in ("斤",):
        return round(value / 2, 1)
    return value


def _last_match(pattern: re.Pattern, text: str):
    """取最后一次表述（"我先说 70，哦不，62" 时以 62 为准）。"""
    matches = list(pattern.finditer(text))
    return matches[-1] if matches else None


def _statement_is_current(text: str, match) -> bool:
    """判断这条数值陈述是否可作为"当前生效的事实"写库。

    过去/假设语境看匹配前后文；估算词只看匹配到的句子本身，避免
    "我体重改成62kg了，应该可以吧"这类顺带语气把正常更正误杀。
    """
    window = text[max(0, match.start() - 12): match.end() + 6]
    if _PAST_OR_HYPOTHETICAL.search(window):
        return False
    tail = text[match.end(): match.end() + 2]
    if _APPROXIMATE.search(match.group(0)) or _APPROXIMATE.search(tail):
        return False
    return True


def extract_current_statements(message: str) -> List[Dict[str, Any]]:
    """从**本轮用户消息**中抽取"用户明确陈述"（高置信、保守规则）。

    只抽取能明确绑定到档案字段/记忆类型的陈述；抽不到就返回空 —— 宁缺毋滥。
    """
    text = (message or "").strip()
    if not text:
        return []
    explicit = bool(_CORRECTION_MARK.search(text))
    found: List[Dict[str, Any]] = []
    seen = set()

    def _push(field: str, value: Any, text_line: str, *, key: str = None,
              scope: str = "profile", requires_confirm: bool = False,
              persistable: bool = False, converted: bool = False,
              unit: str = "", raw_value: Any = None):
        k = key or f"profile.{field}"
        if k in seen:
            return
        seen.add(k)
        found.append({
            "key": k, "value": value, "text": text_line,
            "scope": scope, "explicit": explicit,
            "requires_confirmation": requires_confirm,
            # 是否允许落库：只有"本轮明确陈述 + 非过去/假设 + 未做单位换算"才是 True。
            # 记忆类陈述（过敏/疾病/目标/习惯）一律 False —— 它们进记忆，不改档案。
            "persistable": bool(persistable),
            "converted": bool(converted),
            "unit": unit,
            "raw_value": raw_value,
        })

    m = _last_match(_WEIGHT_RE, text)
    if not m and explicit:
        m = _last_match(_WEIGHT_CORRECTION_RE, text)
    if m:
        try:
            raw = float(m.group(1))
            unit = m.group(2)
            kg = _to_kg(raw, unit)
            if _plausible_weight(kg):
                _push("weight_kg", kg,
                      f"本轮陈述：体重={kg:g}kg" +
                      ("（用户更正）" if explicit else ""),
                      persistable=_statement_is_current(text, m),
                      converted=unit in ("斤",),
                      unit=unit, raw_value=raw)
        except ValueError:
            pass
    m = _last_match(_HEIGHT_RE, text)
    if not m and explicit:
        m = _last_match(_HEIGHT_CORRECTION_RE, text)
    if m:
        try:
            raw = float(m.group(1))
            unit = m.group(2)
            cm = _to_cm(raw, unit)
            if _plausible_height_cm(cm):
                _push("height_cm", cm,
                      f"本轮陈述：身高={cm:g}cm" +
                      ("（用户更正）" if explicit else ""),
                      persistable=_statement_is_current(text, m),
                      converted=unit.lower() in ("米", "m"),
                      unit=unit, raw_value=raw)
        except ValueError:
            pass

    m = _last_match(_AGE_RE, text)
    if m:
        try:
            age = int(m.group(1))
            if 1 <= age <= 120:
                _push("age", age,
                      f"本轮陈述：年龄={age}岁" +
                      ("（用户更正）" if explicit else ""),
                      persistable=_statement_is_current(text, m))
        except ValueError:
            pass

    # 复用记忆抽取的规则（禁忌/健康/目标/习惯），避免两套正则漂移。
    try:
        from memory.extractor import detect_revocations, extract
        for item in extract(text):
            content = str(item.get("content") or "").strip()
            kind = item.get("kind") or ""
            if not content:
                continue
            key, scope, line, need_confirm = _memory_statement_key(kind, content)
            _push("", content, line, key=key, scope=scope,
                  requires_confirm=need_confirm)
        tokens, retire_all = detect_revocations(text)
        if retire_all:
            _push("", "__revoked_all__", "本轮陈述：不再忌口（过敏类不随口味撤销）",
                  key="diet.avoid.*", scope="diet")
        for token in tokens:
            _push("", "__revoked__", f"本轮陈述：现在可以吃{token}",
                  key=f"diet.avoid.{token}", scope="diet")
    except Exception:
        logger.debug("用户陈述的规则抽取跳过（不影响主流程）")

    return found


def _memory_statement_key(kind: str, content: str) -> Tuple[str, str, str, bool]:
    """把记忆类型映射为冲突键，并给出可读文本。"""
    if kind == "constraint":
        m = _ALLERGY_TOKEN.search(content)
        if m:
            token = m.group(1)
            return (f"health.allergy.{token}", "health",
                    f"本轮陈述：对{token}过敏", True)
        if content.startswith("素食者"):
            return "diet.veg", "diet", "本轮陈述：素食者", False
        for prefix in ("不吃", "不喜欢"):
            if content.startswith(prefix):
                token = content[len(prefix):].strip()
                if token:
                    return (f"diet.avoid.{token}", "diet",
                            f"本轮陈述：{content}", False)
        return f"memory.constraint.{content}", "memory", f"本轮陈述：{content}", False
    if kind == "health":
        return (f"health.condition.{content}", "health",
                f"本轮陈述：{content}", True)
    if kind == "goal":
        return f"goal.{content}", "goal", f"本轮陈述：{content}", False
    if kind == "habit":
        return f"habit.{content}", "habit", f"本轮陈述：{content}", False
    return (f"preference.{content}", "preference",
            f"本轮陈述：{content}", False)


def apply_user_corrections(health_snapshot: Optional[Dict[str, Any]],
                           message: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """把本轮明确的体重/身高/年龄陈述写入档案副本（过敏/疾病不静默改）。

    返回 ``(修正后的快照, 修正记录)``。没有修正时原样返回，避免无谓复制。
    修正记录用于冲突裁决留痕（old/new/field/source）。
    """
    statements = [s for s in extract_current_statements(message)
                  if s["scope"] == "profile"]
    if not statements:
        return health_snapshot, []

    snapshot = copy.deepcopy(health_snapshot) if isinstance(health_snapshot, dict) else {}
    profile = snapshot.get("profile")
    if not isinstance(profile, dict):
        profile = {}
        snapshot["profile"] = profile

    corrections: List[Dict[str, Any]] = []
    alias_map = {
        "weight_kg": ("weight_kg", "weight"),
        "height_cm": ("height_cm", "height"),
        "age": ("age",),
    }
    for stmt in statements:
        field = stmt["key"].split(".", 1)[-1]
        aliases = alias_map.get(field)
        if not aliases:
            continue
        old = None
        for alias in aliases:
            if alias in profile and profile.get(alias) not in (None, ""):
                old = profile.get(alias)
                break
        new = stmt["value"]
        if old is not None:
            try:
                if float(old) == float(new):
                    continue
            except (TypeError, ValueError):
                pass
        touched = False
        for alias in aliases:
            if alias in profile:
                profile[alias] = new
                touched = True
        if not touched:
            profile[aliases[0]] = new
        corrections.append({
            "field": field, "old": old, "new": new,
            "source": "user_message", "explicit": bool(stmt["explicit"]),
            # 落库判定只看这几项：是否明确、是否当前事实、是否做过单位换算。
            "persistable": bool(stmt.get("persistable")),
            "converted": bool(stmt.get("converted")),
            "unit": stmt.get("unit", ""),
            "raw_value": stmt.get("raw_value"),
        })
    return snapshot, corrections


# ---------------------------------------------------------------- 记忆块解析
_MEMORY_KIND_LABEL = {
    "禁忌": "constraint", "健康": "health", "目标": "goal",
    "偏好": "preference", "习惯": "habit",
}


def parse_memory_block(block: str) -> Tuple[List[Dict[str, Any]], bool]:
    """把 ``【用户长期记忆】`` 文本块解析为条目；返回 (条目, 是否解析成功)。"""
    items: List[Dict[str, Any]] = []
    if not block:
        return items, False
    ok = False
    for raw in block.splitlines():
        line = raw.strip()
        if not line or line.startswith("【"):
            continue
        if not line.startswith("- ") or "：" not in line:
            continue
        ok = True
        body = line[2:]
        label, content = body.split("：", 1)
        kind = _MEMORY_KIND_LABEL.get(label.strip(), label.strip())
        key, scope, need_confirm = _memory_item_key(kind, content.strip())
        items.append({
            "kind": kind, "label": label.strip(), "content": content.strip(),
            "key": key, "scope": scope, "requires_confirmation": need_confirm,
            "line": f"- {label.strip()}：{content.strip()}",
        })
    return items, ok


def _memory_item_key(kind: str, content: str) -> Tuple[str, str, bool]:
    if kind == "constraint":
        m = _ALLERGY_TOKEN.search(content)
        if m:
            return f"health.allergy.{m.group(1)}", "health", True
        if content.startswith("素食者"):
            return "diet.veg", "diet", False
        for prefix in ("不吃", "不喜欢"):
            if content.startswith(prefix):
                token = content[len(prefix):].strip()
                if token:
                    return f"diet.avoid.{token}", "diet", False
        return f"memory.constraint.{content}", "memory", False
    if kind == "health":
        return f"health.condition.{content}", "health", True
    if kind == "goal":
        return f"goal.{content}", "goal", False
    if kind == "habit":
        return f"habit.{content}", "habit", False
    return f"preference.{content}", "preference", False


def _split_tokens(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [t.strip() for t in re.split(r"[、,，;；/]", str(value)) if t.strip()]


# ---------------------------------------------------------------- 信封装配
def _now_iso() -> str:
    return datetime.now(_SHANGHAI_TZ).isoformat(timespec="seconds")


# 业务时区固定为东八区（无夏令时）。不能直接用 datetime.now()：容器
# 常以 UTC 运行，跨零点时会写成"昨天"，把昨天的记录当成今天。
_SHANGHAI_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def _today_period(snapshot: Dict[str, Any]) -> Dict[str, str]:
    period = snapshot.get("period") if isinstance(snapshot, dict) else None
    if isinstance(period, dict) and period.get("start") and period.get("end"):
        return {
            "start": str(period.get("start"))[:10],
            "end": str(period.get("end"))[:10],
            "timezone": str(period.get("timezone") or "Asia/Shanghai"),
        }
    today = datetime.now(_SHANGHAI_TZ).strftime("%Y-%m-%d")
    return {"start": today, "end": today, "timezone": "Asia/Shanghai"}


def _input_revision(snapshot: Dict[str, Any]) -> str:
    if isinstance(snapshot, dict):
        for key in ("input_revision", "revision", "context_revision"):
            value = snapshot.get(key)
            if value not in (None, ""):
                return str(value)
    profile = snapshot.get("profile") if isinstance(snapshot, dict) else None
    if isinstance(profile, dict) and profile:
        raw = "|".join(f"{k}={profile.get(k)}" for k in sorted(profile))
        return "ctx-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return ""


def build_envelope(*, user_id: Any = None, message: str = "",
                   health_snapshot: Optional[Dict[str, Any]] = None,
                   user_profile: Optional[Dict[str, Any]] = None,
                   personal: Optional[Dict[str, Any]] = None,
                   memory_block: Optional[str] = None,
                   inject_memory: bool = False,
                   applied_corrections: Optional[List[Dict[str, Any]]] = None,
                   period: Optional[Dict[str, str]] = None) -> ContextEnvelope:
    """装配一次模型上下文信封（四层 + 冲突裁决 + 缺失声明）。"""
    from context.profile import FIELD_LABELS, build_profile_block
    from context.user_context import (
        DIET_RECORDS, EXERCISE_NO_RECORDS, EXERCISE_NOT_COLLECTED,
        EXERCISE_OBSERVED_ZERO, build_user_context_facts,
    )

    snapshot = health_snapshot if isinstance(health_snapshot, dict) else {}
    profile = snapshot.get("profile")
    if not isinstance(profile, dict) or not profile:
        profile = user_profile if isinstance(user_profile, dict) else {}

    # 档案里的旧值用于冲突留痕；推导必须基于"已应用本轮更正"的副本，
    # 否则会出现"档案写 70kg、TDEE 按 70kg 算、正文却说 62kg"的自相矛盾。
    old_profile = profile if isinstance(profile, dict) else {}
    effective_snapshot, internal_corrections = apply_user_corrections(snapshot, message)
    corrections = applied_corrections or internal_corrections
    effective_profile = (
        (effective_snapshot or {}).get("profile")
        if isinstance(effective_snapshot, dict) else None)
    if not isinstance(effective_profile, dict) or not effective_profile:
        effective_profile = old_profile
    facts = build_user_context_facts(
        health_snapshot=effective_snapshot, user_profile=effective_profile)
    asm = build_profile_block(effective_profile)
    correction_old = {
        c["field"]: c.get("old") for c in corrections
        if c.get("field") and c.get("old") not in (None, "")
    }

    env = ContextEnvelope(
        subject_id=user_id,
        period=period or _today_period(snapshot),
        input_revision=_input_revision(snapshot),
    )

    # ---- A：档案 / 本轮陈述 / 记录 ----
    gender_txt = facts.gender or "未知"
    age_txt = f"{facts.age}岁" if facts.age is not None else "未知"
    hw_txt = (f"身高{facts.height}cm，体重{facts.weight}kg"
              if facts.height and facts.weight else "身高/体重未记录")
    env.add(TIER_USER_STATED, "profile.summary", source="profile", scope="profile",
            text=f"基本信息：{gender_txt}，{age_txt}，{hw_txt}")

    profile_values = (
        ("gender", facts.gender, "性别：{}"),
        ("age", correction_old.get("age", facts.age), "年龄：{}岁"),
        ("height_cm", correction_old.get("height_cm", facts.height), "身高：{}cm"),
        ("weight_kg", correction_old.get("weight_kg", facts.weight), "体重：{}kg"),
    )
    for field_name, value, template in profile_values:
        if value is not None and value != "":
            env.add(TIER_USER_STATED, f"profile.{field_name}", value=value,
                    source="profile", scope="profile",
                    text=template.format(value), render=False)

    # 过敏/禁忌在下面按对象拆分渲染；这里不再整串重复注入一遍。
    extra_fields = ("crowd_type", "taste_preference", "activity_level")
    for field_name in extra_fields:
        if field_name not in asm.used:
            continue
        value = asm.used[field_name]
        label = FIELD_LABELS.get(field_name, field_name)
        display = "、".join(_split_tokens(value)) if isinstance(
            value, (list, tuple, set)) else str(value)
        env.add(TIER_USER_STATED, f"profile.{field_name}", value=display,
                source="profile", scope="profile",
                text=f"{label}：{display}")

    # 档案里的过敏/禁忌按对象拆分，便于与"用户改口"精确比对
    for token in _split_tokens(asm.used.get("allergic_foods")):
        env.add(TIER_USER_STATED, f"health.allergy.{token}", value=token,
                source="profile", scope="health",
                text=f"过敏食物：{token}（档案）")
    for token in _split_tokens(asm.used.get("dietary_restrictions")):
        env.add(TIER_USER_STATED, f"diet.avoid.{token}", value=token,
                source="profile", scope="diet",
                text=f"饮食禁忌：{token}（档案）")

    now = _now_iso()
    for stmt in extract_current_statements(message):
        env.add(TIER_USER_STATED, stmt["key"], value=stmt["value"],
                source="chat", scope=stmt["scope"], text=stmt["text"],
                observed_at=now, explicit=bool(stmt["explicit"]))

    # ---- B：已确认记忆 ----
    if inject_memory and memory_block is None:
        try:
            from memory import injection_block
            memory_block = injection_block(user_id, question=message)
        except Exception:
            logger.debug("记忆注入跳过（不影响上下文分层）")
            memory_block = ""
    memory_items: List[Dict[str, Any]] = []
    parsed_ok = False
    if memory_block:
        memory_items, parsed_ok = parse_memory_block(memory_block)
        env.add(TIER_CONFIRMED_MEMORY, "memory.block", source="memory",
                scope="memory",
                text="【用户长期记忆】（历史对话沉淀；与本轮陈述冲突时以本轮为准）")
        for mem in memory_items:
            env.add(TIER_CONFIRMED_MEMORY, mem["key"], value=mem["content"],
                    source="memory", scope=mem["scope"], text=mem["line"])
        if not parsed_ok:
            # 解析不了就原样保留（宁可多给，不静默丢记忆）
            env.add(TIER_CONFIRMED_MEMORY, "memory.raw", source="memory",
                    scope="memory", text=memory_block)

    # 用户说"现在能吃 X 了"：若档案/记忆里有 X 过敏，映射为健康冲突（需确认），
    # 不能只当成普通口味撤销而静默解除过敏限制。
    known_allergens = {
        item.key.split(".", 2)[-1] for item in env.items
        if item.key.startswith("health.allergy.")}
    for item in list(env.items):
        if not item.key.startswith("diet.avoid.") or item.value != "__revoked__":
            continue
        token = item.key.split(".", 2)[-1]
        if token in known_allergens:
            item.render = False  # 避免与下面的健康冲突表述重复
            env.add(TIER_USER_STATED, f"health.allergy.{token}",
                    value="__revoked__", source="chat", scope="health",
                    text=f"本轮陈述：现在可以吃{token}（与过敏记录冲突，需确认）",
                    observed_at=now, explicit=True)

    # ---- C：系统推导（与事实分开展示） ----
    activity_basis = "活动系数按近7日运动分级（activity-v1）"
    if facts.exercise_state == EXERCISE_OBSERVED_ZERO:
        activity_basis = "已观测到近7日 0 次运动，活动系数按 activity-v1 取 1.2"
    elif facts.exercise_state in (EXERCISE_NO_RECORDS, EXERCISE_NOT_COLLECTED):
        activity_basis = ("运动数据缺失，活动系数取默认 1.2（默认值，不是观测结果）")

    if facts.bmi:
        env.add(TIER_DERIVED, "derived.bmi", value=facts.bmi, source="derived",
                scope="derived",
                text=f"BMI={facts.bmi}（{facts.bmi_cn}）",
                detail="公式：BMI=体重kg/(身高m)^2；规则版本：bmi-v1")
    if facts.tdee:
        tdee_item = env.add(
            TIER_DERIVED, "derived.tdee", value=facts.tdee, source="derived",
            scope="derived",
            text=(f"每日热量需求（推导）：BMR≈{facts.bmr}kcal，"
                  f"活动水平「{facts.activity_level}」（系数{facts.activity_factor}），"
                  f"维持热量TDEE≈{facts.tdee}kcal"),
            detail=("公式：Mifflin-St Jeor（mifflin-1）× 活动系数；"
                    f"{activity_basis}；假设：成人、无疾病代谢修正"))
        # 运动数据缺失时活动系数是默认值：TDEE 可给，但必须标记"输入不完整"。
        if facts.exercise_state in (EXERCISE_NO_RECORDS, EXERCISE_NOT_COLLECTED):
            tdee_item.incomplete = True
    try:
        from context.health import derive_health
        health = derive_health(asm.used)
        if "special_crowd" in health.values:
            env.add(TIER_DERIVED, "derived.special_crowd",
                    value=health.values["special_crowd"], source="derived",
                    scope="derived",
                    text=(f"特殊人群：{health.values['special_crowd']}"
                          "（不适用成人 BMI 分级，需按人群标准单独判断）"),
                    detail="规则版本：special-crowd-v1")
    except Exception:
        logger.debug("健康推导补充跳过（不影响上下文分层）")

    # ---- 记录（A）与缺失（D） ----
    if facts.diet_state == DIET_RECORDS:
        env.add(TIER_USER_STATED, "record.today_diet", source="record",
                scope="record", text=f"今日饮食记录：\n    {facts.diet_text}")
    else:
        env.add_missing("record.today_diet", MISSING_NO_RECORDS,
                        source="record", scope="record",
                        text="今日饮食：无记录（空记录不等于 0 摄入，不得推断为没吃）")

    if facts.exercise_state == EXERCISE_OBSERVED_ZERO:
        env.add(TIER_USER_STATED, "record.exercise", source="record",
                scope="record",
                text=f"{facts.exercise_line}（已观测为 0，不是缺失）")
    elif facts.exercise_state == EXERCISE_NO_RECORDS:
        env.add_missing("record.exercise", MISSING_NO_RECORDS,
                        source="record", scope="record",
                        text="近7日运动：无记录（空记录不等于 0 次运动）")
    elif facts.exercise_state == EXERCISE_NOT_COLLECTED:
        env.add_missing("record.exercise", MISSING_NOT_COLLECTED,
                        source="record", scope="record",
                        text="近7日运动：未采集（没有取到运动数据，不代表 0 次运动）")

    missing_map = {
        "height_cm": ("profile.height_cm", "profile", "身高未填写"),
        "weight_kg": ("profile.weight_kg", "profile", "体重未填写"),
        "age": ("profile.age", "profile", "年龄未填写"),
        "gender": ("profile.gender", "profile", "性别未填写"),
        "bmi": ("derived.bmi", "derived", "缺少身高/体重，未推导 BMI"),
        "bmr": ("derived.bmr", "derived", "缺少年龄/身高/体重/性别，未推导 BMR"),
        "tdee": ("derived.tdee", "derived", "缺少推导输入，未推导 TDEE"),
    }
    for field_name in facts.missing:
        key, scope, text = missing_map.get(
            field_name, (f"profile.{field_name}", "profile", f"{field_name} 未填写"))
        env.add_missing(key, MISSING_NOT_COLLECTED, source="profile",
                        scope=scope, text=text)

    if personal:
        meta = personal.get("meta") or {}
        context_text = str(personal.get("context_text") or "").strip()
        window = (meta.get("window") or {}).get("label", "")
        if context_text:
            env.add(TIER_USER_STATED, "record.personal", source="record_tool",
                    scope="record",
                    text=(f"个人数据（即时取数，事实以此为准"
                          + (f"，{window}" if window else "") + "）：\n"
                          + context_text))
        for kind in meta.get("failed") or []:
            label = _RECORD_LABELS.get(kind, kind)
            env.add_missing(f"personal.{kind}", MISSING_FETCH_FAILED,
                            source="record_tool", scope="record",
                            text=f"{label}：本次未取到（工具失败，不等于没有）")

    # 修正记录补进冲突裁决（即使档案里没有旧值，也有据可查）
    for corr in applied_corrections or []:
        if corr.get("old") in (None, ""):
            continue
        env.add(TIER_USER_STATED, f"correction.{corr['field']}",
                value=corr.get("new"), source="correction_log", scope="profile",
                text=(f"本轮更正：{FIELD_LABELS.get(corr['field'], corr['field'])} "
                      f"{corr.get('old')} → {corr.get('new')}"),
                observed_at=now, explicit=True, render=False)

    env.resolve()
    _LAST_ENVELOPE.set(env)
    return env


def build_router_context(**kwargs) -> ContextText:
    """mode_router 的统一上下文入口：分层渲染 + 记忆注入 + trace 留痕。

    返回 ``ContextText``（``str`` 子类，带 ``.envelope``），空上下文时返回空串。
    """
    message = kwargs.get("current_message") or kwargs.get("question") or ""
    env = build_envelope(
        user_id=kwargs.get("user_id"),
        message=message,
        health_snapshot=kwargs.get("health_snapshot") or {},
        user_profile=kwargs.get("user_profile") or {},
        personal=kwargs.get("personal"),
        inject_memory=True,
        applied_corrections=kwargs.get("applied_corrections"),
    )
    if env.is_empty():
        return ContextText("", env)
    text = env.render()
    try:
        from observability import add_trace_fields
        add_trace_fields(**env.to_trace_fields())
    except Exception:
        logger.debug("上下文分层 trace 留痕失败（不影响主流程）")
    return ContextText(text, env)
