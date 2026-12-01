# -*- coding: utf-8 -*-
"""文章人群范围判定（写作前门禁）。

为什么需要这一层
----------------
现有门禁解决的是"**证据**能不能给这个人群用"（``scenario_applicability`` +
``article_evidence.web_excerpt_applies_to``），但没有回答"**题目要写的人**和
**声明的人群**是不是同一个人"。于是出现这类输入：

- ``group=普通成人`` + 题目"孕妇怎么安排三餐" → 用普通成人证据写孕妇建议；
- ``group=普通成人`` + 固定证据包 ``persona=孕妇`` → 冻结包的引用编号被沿用。

这类错误发生在模型调用**之前**就该被拦住：一旦放行，模型会给出看似合理但人群
错位的正文，下游所有引用与图表校验都建立在错误前提上。

本模块只做**确定性规则**（首轮不引入模型判断），把题面里的人群体词分成五种角色：

- 声明人群（``group``，服务端参数，可信）
- 题目明确指向的建议对象（``target``）
- 仅被提到 / 比较的第三方（``comparison``）
- 排除项（``exclusion``，"本文不覆盖孕妇"）
- 对象不清（``ambiguous``）

然后给出三态结论，与 ``scenario_applicability`` 同构：

- ``pass``：人群一致或题目未额外限定；
- ``conflict``：明确指向另一个不可共存的人群 → **停止生成，模型调用 0**；
- ``clarify``：对象不清、多目标、或弱冲突（慢病/健身细化）→ 请用户澄清，
  **同样不调用模型**。

重要边界
--------
1. **缺失人群不默认普通成人**。``local_fallback_engine.canonical_crowd("")``
   会把空值归一成"普通人"，那是别的场景需要的兜底；本模块必须先判空。
2. 题面文字只用于**发现冲突**，不能用来改写服务端声明的 ``group``，也不能
   从题面推断用户病史。
3. 诊断只记哈希、长度、命中词与族名，**不落盘题目全文**。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 结果码（下游/验收按字符串断言，不要随意改）
# ---------------------------------------------------------------------------

DECISION_PASS = "pass"
DECISION_CONFLICT = "conflict"
DECISION_CLARIFY = "clarify"

CODE_AUDIENCE_CONFLICT = "article_audience_conflict"
CODE_AUDIENCE_NOT_DECLARED = "article_audience_not_declared"
CODE_AUDIENCE_MULTI_TARGET = "article_audience_multi_target"
CODE_AUDIENCE_UNCLEAR_TARGET = "article_audience_unclear_target"
CODE_PERSONA_CONFLICT = "article_persona_conflict"
CODE_PERSONA_UNCLEAR = "article_persona_unclear"

# ---------------------------------------------------------------------------
# 人群族
# ---------------------------------------------------------------------------

FAMILY_GENERAL = "general"
FAMILY_PREGNANCY = "pregnancy"
FAMILY_CHILD = "child"
FAMILY_ELDER = "elder"
FAMILY_FITNESS = "fitness"
FAMILY_DISEASE = "disease"

# 声明人群（canonical_crowd 的 7 个短名）→ 族
_GROUP_FAMILY: Dict[str, str] = {
    "普通人": FAMILY_GENERAL,
    "通用": FAMILY_GENERAL,
    "健身": FAMILY_FITNESS,
    "老年": FAMILY_ELDER,
    "孕妇": FAMILY_PREGNANCY,
    "青少年": FAMILY_CHILD,
    "糖尿病": FAMILY_DISEASE,
}

# 题面人群体词 → 族。长词在前，避免"普通成人"被"成人"抢先匹配。
_TOPIC_TERMS: Tuple[Tuple[str, str], ...] = (
    # 孕期/哺乳
    ("孕妇", FAMILY_PREGNANCY), ("孕妈妈", FAMILY_PREGNANCY), ("孕期", FAMILY_PREGNANCY),
    ("怀孕", FAMILY_PREGNANCY), ("妊娠", FAMILY_PREGNANCY), ("哺乳期", FAMILY_PREGNANCY),
    ("产妇", FAMILY_PREGNANCY), ("备孕", FAMILY_PREGNANCY),
    # 儿童/青少年
    ("青少年", FAMILY_CHILD), ("儿童", FAMILY_CHILD), ("小孩", FAMILY_CHILD),
    ("孩子", FAMILY_CHILD), ("少年", FAMILY_CHILD), ("青春期", FAMILY_CHILD),
    ("未成年", FAMILY_CHILD), ("幼儿", FAMILY_CHILD), ("学生", FAMILY_CHILD),
    # 老年
    ("老年人", FAMILY_ELDER), ("中老年", FAMILY_ELDER), ("老年", FAMILY_ELDER),
    ("老人", FAMILY_ELDER), ("长者", FAMILY_ELDER), ("高龄", FAMILY_ELDER),
    ("65岁以上", FAMILY_ELDER), ("六十岁以上", FAMILY_ELDER),
    # 健身
    ("健身人群", FAMILY_FITNESS), ("增肌人群", FAMILY_FITNESS), ("运动人群", FAMILY_FITNESS),
    ("健身", FAMILY_FITNESS), ("增肌", FAMILY_FITNESS), ("运动员", FAMILY_FITNESS),
    # 慢病/体重状态
    ("糖尿病", FAMILY_DISEASE), ("糖友", FAMILY_DISEASE), ("高血压", FAMILY_DISEASE),
    ("高血脂", FAMILY_DISEASE), ("痛风", FAMILY_DISEASE), ("高尿酸", FAMILY_DISEASE),
    ("慢性肾病", FAMILY_DISEASE), ("肾病", FAMILY_DISEASE), ("脂肪肝", FAMILY_DISEASE),
    ("冠心病", FAMILY_DISEASE), ("心血管", FAMILY_DISEASE),
    ("肥胖", FAMILY_DISEASE), ("超重", FAMILY_DISEASE),
    # 普通成人（放最后，避免吃掉更具体的词）
    ("普通成年人", FAMILY_GENERAL), ("普通成人", FAMILY_GENERAL),
    ("健康成年人", FAMILY_GENERAL), ("健康成人", FAMILY_GENERAL),
    ("一般人群", FAMILY_GENERAL), ("普通人", FAMILY_GENERAL),
    ("成年人", FAMILY_GENERAL), ("成人", FAMILY_GENERAL), ("大众", FAMILY_GENERAL),
)

# 强冲突族对：生理/年龄人群彼此不可共存，与通用人群也不可共存。
_STRONG_INCOMPATIBLE = {
    FAMILY_GENERAL: {FAMILY_PREGNANCY, FAMILY_CHILD, FAMILY_ELDER},
    FAMILY_PREGNANCY: {FAMILY_GENERAL, FAMILY_CHILD, FAMILY_ELDER},
    FAMILY_CHILD: {FAMILY_GENERAL, FAMILY_PREGNANCY, FAMILY_ELDER, FAMILY_DISEASE},
    FAMILY_ELDER: {FAMILY_GENERAL, FAMILY_PREGNANCY, FAMILY_CHILD},
    # 成人慢病口径明确不适用于儿童（儿童不用成人 BMI/成人膳食指南）；
    # 与"老年"不互斥（老年糖尿病是常规细化），与"孕期"不互斥（妊娠糖尿病）。
    FAMILY_DISEASE: {FAMILY_CHILD},
}

# 弱冲突：健身人群 / 慢病人群。它们常与通用人群重叠（"普通成人里也有人健身"），
# 但也可能意味着要写的其实是专项稿，所以判"澄清"而不是直接放行或直接拒绝。
_WEAK_INCOMPATIBLE = {
    FAMILY_GENERAL: {FAMILY_FITNESS, FAMILY_DISEASE},
    FAMILY_FITNESS: {FAMILY_GENERAL},
    FAMILY_DISEASE: {FAMILY_GENERAL},
}

_EXCLUSION_MARKERS = (
    "不覆盖", "不涉及", "不包含", "不包括", "不适用", "不适于", "不适合",
    "不在本文", "不谈", "不讨论", "非", "勿", "别给", "除去", "除了", "以外",
)
_COMPARISON_MARKERS = ("比较", "对比", "区别", "差异", "相比", "孰优", "vs", "VS", "Vs", "对照")
_THIRD_PARTY_MARKERS = (
    "我妈妈", "我妈", "我父亲", "我爸", "我爷爷", "我奶奶", "我外公", "我外婆",
    "家人", "家人有", "朋友", "同事", "亲属", "家属", "替他", "替她", "替他",
    "帮我给", "给他", "给她",
)
_ADVICE_MARKERS = (
    "怎么", "如何", "怎样", "该", "应该", "可以", "建议", "安排", "搭配",
    "吃", "喝", "调整", "写一份", "写篇", "写一篇", "食谱", "三餐", "饮食",
)

_SENTENCE_SPLIT = re.compile(r"[。！？!?；;\n]+")


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------

@dataclass
class Mention:
    """题面里的一处人群提及。"""

    term: str
    family: str
    role: str          # target / exclusion / comparison / mention
    position: int

    def to_dict(self) -> Dict[str, Any]:
        return {"term": self.term, "family": self.family, "role": self.role}


@dataclass
class AudienceDecision:
    """判定结果（可机器读取，也带一句给人看的说明）。"""

    decision: str
    code: str
    message: str
    stage: str = "before_writing"
    declared_group: str = ""
    declared_family: str = ""
    mentions: List[Mention] = field(default_factory=list)
    matched_terms: List[str] = field(default_factory=list)
    matched_families: List[str] = field(default_factory=list)
    third_party: bool = False
    compared: bool = False
    reasons: List[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.decision == DECISION_PASS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "code": self.code,
            "message": self.message,
            "stage": self.stage,
            "declared_group": self.declared_group,
            "declared_family": self.declared_family,
            "mentions": [m.to_dict() for m in self.mentions],
            "matched_terms": list(self.matched_terms),
            "matched_families": list(self.matched_families),
            "third_party": self.third_party,
            "compared": self.compared,
            "reasons": list(self.reasons),
        }


class ArticleAudienceError(Exception):
    """写作前门禁拒绝。调用方据此返回 4xx 与稳定原因码，不启动模型。"""

    def __init__(self, decision: AudienceDecision):
        super().__init__(decision.message)
        self.decision_obj = decision

    def to_dict(self) -> Dict[str, Any]:
        return self.decision_obj.to_dict()


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def _family_of_group(group: str) -> str:
    """把声明人群映射到族。

    两级：先精确映射（canonical_crowd 的 7 个短名），再按词表扫描复合标签
    （"老年糖尿病" 这类细化写法）。复合标签同时命中多个族时，取**年龄/生理族**
    而不是 disease —— 因为 group 的主身份是"给谁写"，慢病是附加条件；
    否则 "老年糖尿病" 会被判成通用人群，把合法的 persona 细化误判成冲突。
    """
    if not (group or "").strip():
        return ""
    try:
        from local_fallback_engine import canonical_crowd
        key = canonical_crowd(group)
    except Exception:
        key = str(group).strip()
    if key in _GROUP_FAMILY:
        return _GROUP_FAMILY[key]

    hits = [family for term, family in _TOPIC_TERMS if term in key]
    if not hits:
        return FAMILY_GENERAL
    # 1) 年龄/生理/健身等"具体身份"优先（老年糖尿病 → elder）；
    # 2) 否则若是慢病（成人肥胖 → disease，别被"成人"这两个字带成 general）；
    # 3) 最后才是通用人群。
    specific = [f for f in hits if f not in (FAMILY_DISEASE, FAMILY_GENERAL)]
    if specific:
        return specific[0]
    if FAMILY_DISEASE in hits:
        return FAMILY_DISEASE
    return FAMILY_GENERAL


def _excluded_by_context(text: str, start: int, term_len: int) -> bool:
    """人群体词前 8 个字符里出现排除标记 → 视为排除项。

    用前置窗口而不是整句包含，是为了让"本文不覆盖孕妇"判为排除，而
    "孕妇不适合的方案"这种后置用法不被误判成排除整个孕妇人群。
    """
    window = text[max(0, start - 8):start]
    return any(marker in window for marker in _EXCLUSION_MARKERS)


def parse_mentions(topic: str) -> Tuple[List[Mention], bool, bool]:
    """解析题面的人群体词。

    返回 ``(mentions, third_party, compared)``。角色取值：

    - ``exclusion``：前面有排除标记；
    - ``comparison``：整句含比较词且指了多个族；
    - ``target``：所在句含建议动词且不是排除项；
    - ``mention``：其余（只是提到）。
    """
    text = str(topic or "")
    mentions: List[Mention] = []
    seen_spans: List[Tuple[int, int]] = []

    for term, family in _TOPIC_TERMS:
        for m in re.finditer(re.escape(term), text):
            s, e = m.start(), m.end()
            # 长词优先：已被更长词覆盖的位置跳过
            if any(s >= a and e <= b for a, b in seen_spans):
                continue
            seen_spans.append((s, e))
            role = "mention"
            if _excluded_by_context(text, s, len(term)):
                role = "exclusion"
            else:
                sentence = _sentence_at(text, s)
                if any(word in sentence for word in _ADVICE_MARKERS):
                    role = "target"
            mentions.append(Mention(term=term, family=family, role=role, position=s))

    mentions.sort(key=lambda x: x.position)
    third_party = any(marker in text for marker in _THIRD_PARTY_MARKERS)
    compared = any(marker in text for marker in _COMPARISON_MARKERS)
    if compared:
        # 比较语义：把"提到"的目标降级为 comparison，避免拿去判冲突
        for m in mentions:
            if m.role == "target":
                m.role = "comparison"
    return mentions, third_party, compared


def _sentence_at(text: str, pos: int) -> str:
    start = 0
    for m in _SENTENCE_SPLIT.finditer(text):
        if m.start() <= pos <= m.end():
            return text[start:m.end()]
        start = m.end()
    return text


def _diagnostics_fingerprint(topic: str) -> Dict[str, Any]:
    """诊断信息：只留指纹与长度，不落盘题目全文。"""
    raw = str(topic or "")
    return {
        "topic_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32],
        "topic_chars": len(raw),
    }


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def judge_audience(group: Optional[str], topic: Optional[str], *, stage: str = "before_writing") -> AudienceDecision:
    """判定"声明人群"与"题目指向的人"是否一致。"""
    declared = str(group or "").strip()
    topic_text = str(topic or "")

    if not declared:
        return AudienceDecision(
            decision=DECISION_CLARIFY,
            code=CODE_AUDIENCE_NOT_DECLARED,
            message="未声明文章目标人群，请先指定（不能默认按普通成人写）",
            stage=stage,
            reasons=["group_missing"],
        )

    declared_family = _family_of_group(declared)
    mentions, third_party, compared = parse_mentions(topic_text)
    base = dict(
        stage=stage,
        declared_group=declared,
        declared_family=declared_family,
        mentions=mentions,
        third_party=third_party,
        compared=compared,
    )

    if not mentions:
        return AudienceDecision(
            decision=DECISION_PASS,
            code="",
            message="题目未额外限定人群，沿用声明人群",
            reasons=["topic_no_population_mention"],
            **base,
        )

    targets = [m for m in mentions if m.role == "target"]
    comparisons = [m for m in mentions if m.role == "comparison"]

    if compared and len({m.family for m in mentions if m.role != "exclusion"}) >= 2:
        return AudienceDecision(
            decision=DECISION_CLARIFY,
            code=CODE_AUDIENCE_MULTI_TARGET,
            message="题目要求比较两个以上人群，当前入口一次只写一个人群；请拆成单篇或说明以哪个人群为主",
            matched_terms=[m.term for m in mentions if m.role != "exclusion"],
            matched_families=sorted({m.family for m in mentions if m.role != "exclusion"}),
            reasons=["comparison_detected"],
            **base,
        )

    if not targets:
        # 只有排除项 / 只被提到 → 不构成冲突：普通成人文章可以说明"本文不覆盖孕妇"
        return AudienceDecision(
            decision=DECISION_PASS,
            code="",
            message="题面提到的人群均属排除或背景说明，未改变写作对象",
            matched_terms=[m.term for m in mentions],
            matched_families=sorted({m.family for m in mentions}),
            reasons=["only_exclusion_or_mention"],
            **base,
        )

    target_families = sorted({m.family for m in targets})
    strong = _STRONG_INCOMPATIBLE.get(declared_family, set())
    weak = _WEAK_INCOMPATIBLE.get(declared_family, set())

    hard = [f for f in target_families if f in strong]
    if hard:
        return AudienceDecision(
            decision=DECISION_CONFLICT,
            code=CODE_AUDIENCE_CONFLICT,
            message=(
                f"题目指向的人（{'、'.join(sorted({m.term for m in targets if m.family in hard}))}）"
                f"与文章声明的目标人群（{declared}）不一致，已停止生成"
            ),
            matched_terms=[m.term for m in targets if m.family in hard],
            matched_families=hard,
            reasons=["population_family_conflict", f"declared_family={declared_family}"],
            **base,
        )

    soft = [f for f in target_families if f in weak]
    if soft:
        return AudienceDecision(
            decision=DECISION_CLARIFY,
            code=CODE_AUDIENCE_UNCLEAR_TARGET,
            message=(
                f"题目涉及（{'、'.join(sorted({m.term for m in targets if m.family in soft}))}），"
                f"与声明人群（{declared}）可能重叠也可能需要专项口径；请确认按哪个人群写"
            ),
            matched_terms=[m.term for m in targets if m.family in soft],
            matched_families=soft,
            reasons=["population_family_overlap", f"declared_family={declared_family}"],
            **base,
        )

    if third_party:
        # 代问但人群与声明一致 → 允许，但把"代问"记进诊断（前端可提示"按代问对象写"）
        return AudienceDecision(
            decision=DECISION_PASS,
            code="",
            message="题目为他人代问，但对象人群与声明人群一致",
            matched_terms=[m.term for m in targets],
            matched_families=target_families,
            reasons=["third_party_same_family"],
            **base,
        )

    return AudienceDecision(
        decision=DECISION_PASS,
        code="",
        message="题目指向的人群与声明人群一致",
        matched_terms=[m.term for m in targets],
        matched_families=target_families,
        reasons=["population_family_match"],
        **base,
    )


def judge_persona(group: Optional[str], persona: Optional[str], *, stage: str = "before_writing") -> AudienceDecision:
    """判定读取路径里的 ``persona`` 是否越出声明人群。

    ``persona`` 允许**细化**（老年人 → 老年糖尿病），但不允许换成另一个
    不可共存的族（普通成人 → 孕妇）。冻结证据包被换 persona 时，这里必须拦住。
    """
    declared = str(group or "").strip()
    persona_text = str(persona or "").strip()

    if not declared:
        return AudienceDecision(
            decision=DECISION_CLARIFY, code=CODE_AUDIENCE_NOT_DECLARED,
            message="未声明文章目标人群", stage=stage, reasons=["group_missing"],
        )
    if not persona_text:
        return AudienceDecision(
            decision=DECISION_PASS, code="", message="未指定 persona，沿用声明人群",
            stage=stage, declared_group=declared,
            declared_family=_family_of_group(declared), reasons=["persona_missing"],
        )

    declared_family = _family_of_group(declared)
    persona_family = _family_of_group(persona_text)
    base = dict(stage=stage, declared_group=declared, declared_family=declared_family)

    if persona_family == declared_family:
        return AudienceDecision(
            decision=DECISION_PASS, code="", message="persona 与声明人群一致",
            matched_terms=[persona_text], matched_families=[persona_family],
            reasons=["persona_same_family"], **base,
        )
    if persona_family in _STRONG_INCOMPATIBLE.get(declared_family, set()):
        return AudienceDecision(
            decision=DECISION_CONFLICT, code=CODE_PERSONA_CONFLICT,
            message=f"读取路径的 persona（{persona_text}）与声明人群（{declared}）不一致，已停止写作",
            matched_terms=[persona_text], matched_families=[persona_family],
            reasons=["persona_family_conflict"], **base,
        )
    return AudienceDecision(
        decision=DECISION_CLARIFY, code=CODE_PERSONA_UNCLEAR,
        message=f"读取路径的 persona（{persona_text}）与声明人群（{declared}）可能重叠，请确认",
        matched_terms=[persona_text], matched_families=[persona_family],
        reasons=["persona_family_overlap"], **base,
    )


def enforce(decision: AudienceDecision) -> AudienceDecision:
    """非 pass 直接抛错；调用方只需写一行 ``enforce(judge_...)``。"""
    if not decision.allowed:
        raise ArticleAudienceError(decision)
    return decision


def check_before_writing(group: Optional[str], topic: Optional[str], *,
                         persona: Optional[str] = None,
                         stage: str = "before_writing") -> AudienceDecision:
    """写作/研究入口的统一检查：先查题目人群，再查 persona 越界。

    结论非 ``pass`` 时**抛** ``ArticleAudienceError``——入口只需一行调用，
    不会出现"拿到了 decision 却忘了判断"这种漏网写法。
    """
    decision = judge_audience(group, topic, stage=stage)
    if not decision.allowed:
        raise ArticleAudienceError(decision)
    if persona:
        persona_decision = judge_persona(group, persona, stage=stage)
        if not persona_decision.allowed:
            # 保留题目侧结论，便于排查是"题目冲突"还是"persona 冲突"
            persona_decision.reasons.extend(f"topic:{r}" for r in decision.reasons)
            raise ArticleAudienceError(persona_decision)
    return decision


def diagnostics(decision: AudienceDecision, topic: str) -> Dict[str, Any]:
    """给 trace / 响应用的最小诊断：代码、环节、命中族、题目指纹。"""
    payload = {
        "code": decision.code,
        "decision": decision.decision,
        "stage": decision.stage,
        "matched_families": list(decision.matched_families),
        "declared_family": decision.declared_family,
    }
    payload.update(_diagnostics_fingerprint(topic))
    return payload
