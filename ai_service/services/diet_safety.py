# -*- coding: utf-8 -*-
"""饮食建议的服务端安全规则（确定性，无模型、无写库）。

边界
----
- 过敏/禁忌认**档案 + 已确认长期记忆**（由协调器通过内部工具读取），不认
  模型自述，也不认请求体自报；记忆读不到时保守标未验证，不当作"没有约束"。
- 档案读不到 → ``unavailable``；字段为空 → ``unverified``。两者都**不得**
  被表述成"没有过敏/没有疾病"。
- 命中冲突只标记，不删除、不替换候选：用户在建议阶段没有"已选食物"，
  服务端也不替用户做替换决定。
- 高风险（孕妇/糖尿病）返回适用边界与就医建议；固定不生成处方、不给剂量。
- 专业签字不由程序代替：需要人签的情形只标 ``required``，不伪造签字。
- 数值汇总交给 ``services.nutrition_calc``，缺失不补零。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from agent.diet_plan import DIETARY_RESTRICTIONS
from guardrails.hard_constraints import (
    HardConstraint, constraints_from_profile, load_hard_constraints,
)
from services.nutrition_calc import sum_nutrients_with_coverage

RULE_VERSION = "diet_safety_rules_v2"
NUTRIENT_KEYS = ["calorie", "protein", "fat", "carb"]

HIGH_RISK_CROWD = ("孕妇", "孕期", "妊娠", "糖尿病")
CAUTION_CROWD = ("老年", "青少年")

_DECLARED_NONE = {"无", "暂无", "没有", "否", "none", "null", "no", "-", "—"}
_ALLERGY_FIELDS = ("allergic_foods", "过敏食物")
_RESTRICTION_FIELDS = ("dietary_restrictions", "饮食禁忌", "忌口")
_CROWD_FIELDS = ("crowd_type", "人群标签")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _value(profile: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for key in keys:
        if key in profile and profile.get(key) not in (None, "", [], {}):
            return _text(profile.get(key))
    return ""


def _field_state(value: str) -> str:
    if not value:
        return "missing"
    if value.lower() in _DECLARED_NONE:
        return "declared_none"
    return "present"


def _split_terms(value: str) -> List[str]:
    import re

    return [part.strip() for part in re.split(r"[,，、;；/\s]+", value or "")
            if part.strip()]


def assess_profile(profile: Optional[Dict[str, Any]], *,
                   profile_error: str = "") -> Dict[str, Any]:
    """评估档案完整度；缺失项逐条说明，不把空值当"没有"。"""

    if profile_error:
        return {
            "read_ok": False,
            "error": profile_error,
            "fields": {},
            "missing_fields": [{
                "key": "user_profile",
                "label": "用户档案",
                "state": "missing",
                "note": "档案读取失败，不能推断用户没有过敏或没有疾病",
            }],
            "personalized": False,
            "personalized_reason": ["档案读取失败：只能给出通用参考，不构成个性化方案"],
            "high_risk": _high_risk(""),
            "professional_signoff": _signoff(False, "档案缺失，未形成个性化方案"),
        }

    if not profile:
        return assess_profile(None, profile_error="profile_unavailable")

    values = {
        "allergic_foods": _value(profile, _ALLERGY_FIELDS),
        "dietary_restrictions": _value(profile, _RESTRICTION_FIELDS),
        "crowd_type": _value(profile, _CROWD_FIELDS),
    }
    fields = {key: _field_state(value) for key, value in values.items()}
    labels = {"allergic_foods": "过敏食物", "dietary_restrictions": "饮食禁忌",
              "crowd_type": "人群标签"}
    missing_fields = []
    for key in ("allergic_foods", "dietary_restrictions", "crowd_type"):
        if fields[key] == "missing":
            missing_fields.append({
                "key": key,
                "label": labels[key],
                "state": "missing",
                "note": "未填写不等于没有，不能据此声称安全或个性化",
            })

    personalized = not missing_fields
    reasons: List[str] = []
    if not personalized:
        reasons = [
            f"{item['label']}未填写" for item in missing_fields
        ] + ["资料不足：以下候选只能作为通用参考，不是个性化方案"]

    high_risk = _high_risk(values["crowd_type"])
    return {
        "read_ok": True,
        "error": "",
        "fields": fields,
        "missing_fields": missing_fields,
        "personalized": personalized,
        "personalized_reason": reasons,
        "high_risk": high_risk,
        "professional_signoff": _signoff(
            high_risk["level"] == "high",
            "高风险人群的个体化建议需专业方签字，程序不代替签字"
            if high_risk["level"] == "high" else "当前未形成需专业签字的个体化方案"),
    }


def _high_risk(crowd: str) -> Dict[str, Any]:
    flags = []
    if any(word in crowd for word in ("孕妇", "孕期", "妊娠")):
        flags.append({"code": "pregnancy", "label": "孕期", "level": "high"})
    if "糖尿病" in crowd:
        flags.append({"code": "diabetes", "label": "糖尿病", "level": "high"})
    if "老年" in crowd:
        flags.append({"code": "elderly", "label": "老年", "level": "caution"})
    if "青少年" in crowd:
        flags.append({"code": "teen", "label": "青少年", "level": "caution"})

    level = "high" if any(f["level"] == "high" for f in flags) else (
        "caution" if flags else "none")
    boundaries: List[str] = []
    seek_care: List[str] = []
    if level != "none":
        boundaries = [
            "本建议仅为日常饮食参考，不能替代医生或注册营养师的诊疗方案。",
            "人群差异较大，食物种类与总量需结合个体情况与医嘱调整。",
        ]
        seek_care = [
            "建议与主诊医生或注册营养师确认个体化方案。",
            "如出现急性不适或指标异常，请及时就医。",
        ]
    if level == "high":
        boundaries.append("孕期/糖尿病等高风险情形不得按通用模板自行执行。")
    return {
        "level": level,
        "flags": flags,
        "crowd_type": crowd,
        "boundaries": boundaries,
        "seek_care": seek_care,
        "prescription_generated": False,
        "medication_dosage": None,
        "treatment_advice": None,
    }


def _signoff(required: bool, note: str) -> Dict[str, Any]:
    return {
        "required": bool(required),
        "status": "not_signed",
        "signed_by": None,
        "note": note,
        "program_can_sign": False,
    }


def _restriction_constraints(profile: Dict[str, Any]) -> List[HardConstraint]:
    text = _value(profile, _RESTRICTION_FIELDS)
    if not text or _field_state(text) == "declared_none":
        return []
    out: List[HardConstraint] = []
    for label, rule in DIETARY_RESTRICTIONS.items():
        if label in text:
            out.append(HardConstraint(
                id=f"profile-restriction-{label}",
                kind="restriction",
                label=label,
                forbidden=tuple(rule.get("avoid") or ()),
                source="profile",
                source_text=text,
            ))
    return out


def _build_constraints(profile: Dict[str, Any], subject_id: Any
                       ) -> Tuple[List[HardConstraint], bool, str]:
    """档案 + 已确认记忆的硬约束；记忆读不到时保守标未验证。"""

    constraint_error = ""
    if subject_id in (None, "", 0, "0"):
        base = list(constraints_from_profile(profile))
    else:
        try:
            base = list(load_hard_constraints(subject_id, profile, strict=True))
        except Exception as exc:  # noqa: BLE001 - 读不到记忆不能当作没有约束
            base = list(constraints_from_profile(profile))
            constraint_error = f"{type(exc).__name__}: {str(exc)[:160]}"
    constraints = base + _restriction_constraints(profile)
    # 档案与记忆可能给出同一条约束：同类型同标签只保留一条，避免重复冲突。
    deduped: List[HardConstraint] = []
    seen = set()
    for item in constraints:
        key = (item.kind, item.label)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped, not constraint_error, constraint_error


def _conflicts(constraints: List[HardConstraint],
               candidates: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]],
                                                          Dict[str, List[str]]]:
    if not candidates or not constraints:
        return [], {}

    conflicts: List[Dict[str, Any]] = []
    status: Dict[str, List[str]] = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        candidate_id = str(candidate.get("candidate_id") or "")
        food = _text(candidate.get("food"))
        if not food:
            continue
        for constraint in constraints:
            hit = next((term for term in constraint.forbidden if term and term in food), "")
            if not hit:
                continue
            conflict_id = f"{candidate_id}:{constraint.id}"
            conflicts.append({
                "conflict_id": conflict_id,
                "candidate_id": candidate_id,
                "food": food,
                "kind": constraint.kind,
                "constraint": constraint.label,
                "ingredient": hit,
                "source": constraint.source,
                "source_text": constraint.source_text or constraint.label,
            })
            status.setdefault(candidate_id, []).append(conflict_id)
    return conflicts, status


def _nutrition(candidates: List[Dict[str, Any]],
               basis: str) -> Dict[str, Any]:
    rows = [dict(item.get("nutrients") or {}) for item in candidates
            if isinstance(item, dict) and isinstance(item.get("nutrients"), dict)]
    summary = sum_nutrients_with_coverage(rows, NUTRIENT_KEYS)
    # 没有任何可计算行时，覆盖率函数对空集合返回 complete=True；
    # 但"一条营养都没拿到"不能表述成"营养数据完整"。这里显式收紧。
    complete = bool(summary.get("complete")) and bool(rows)
    return {
        "totals": summary.get("totals") or {},
        "coverage": summary.get("coverage") or {},
        "complete": complete,
        "computable_items": len(rows),
        "rule": "missing_not_counted_as_zero",
        "basis": basis,
        "calculated_by": "services.nutrition_calc.sum_nutrients_with_coverage",
        "scope": "advice_candidates_not_eaten",
    }


def evaluate(profile: Optional[Dict[str, Any]],
             candidates: List[Dict[str, Any]], *,
             profile_error: str = "",
             candidate_basis: str = "",
             subject_id: Any = None) -> Dict[str, Any]:
    """对候选做服务端安全判定；只标记冲突，不删改候选。

    约束来源是**档案 + 已确认长期记忆**（``load_hard_constraints``），不再只看
    档案字段。每条冲突都带 ``source``（profile / memory），候选侧另有
    ``safety_basis`` 标注依据来源。
    """

    assessment = assess_profile(profile, profile_error=profile_error)
    allergies = _value(profile or {}, _ALLERGY_FIELDS)
    restrictions = _value(profile or {}, _RESTRICTION_FIELDS)

    constraints: List[HardConstraint] = []
    constraints_ok = True
    constraint_error = ""
    if assessment["read_ok"]:
        constraints, constraints_ok, constraint_error = _build_constraints(
            profile or {}, subject_id)

    conflicts: List[Dict[str, Any]] = []
    candidate_status: Dict[str, List[str]] = {}
    if assessment["read_ok"]:
        conflicts, candidate_status = _conflicts(constraints, candidates)

    unverified: List[Dict[str, Any]] = []
    if assessment["read_ok"]:
        if _field_state(allergies) == "missing":
            unverified.append({
                "key": "allergic_foods", "reason": "empty_in_profile",
                "note": "过敏信息未填写：不能确认候选是否与过敏冲突",
            })
        if _field_state(restrictions) == "missing":
            unverified.append({
                "key": "dietary_restrictions", "reason": "empty_in_profile",
                "note": "饮食禁忌未填写：不能确认候选是否与忌口冲突",
            })
        if not constraints_ok:
            unverified.append({
                "key": "hard_constraints", "reason": "constraint_store_unavailable",
                "note": "已确认记忆读取失败：不能假设没有长期约束",
            })

    if not assessment["read_ok"]:
        verdict = "unavailable"
    elif conflicts:
        verdict = "conflict"
    elif unverified:
        verdict = "unverified"
    else:
        verdict = "pass"

    limitations = list(assessment["personalized_reason"])
    if verdict == "unverified":
        limitations.append("过敏/忌口信息不完整：本结果不能声称安全")
    if not constraints_ok:
        limitations.append("已确认记忆读取失败：本结果不能声称已排除长期约束")
    if verdict == "conflict":
        limitations.append("存在明确冲突：候选被服务端规则拦下，未做自动替换")
    if verdict == "unavailable":
        limitations.append("档案不可用：本结果只作通用参考，不能声称个性化或安全")
    if assessment["high_risk"]["level"] != "none":
        limitations.append("高风险人群：仅给适用边界与就医建议，不给处方或药物剂量")

    source_counts = {"profile": 0, "memory": 0}
    for item in constraints:
        source_counts[item.source] = source_counts.get(item.source, 0) + 1

    return {
        "rule_version": RULE_VERSION,
        "checked": assessment["read_ok"],
        "verdict": verdict,
        "blocked": verdict == "conflict",
        "conflicts": conflicts,
        "candidate_status": {
            candidate_id: {"blocked": True, "conflict_ids": ids}
            for candidate_id, ids in candidate_status.items()
        },
        "constraint_evidence": {
            "read_ok": constraints_ok,
            "error": constraint_error,
            "source": "guardrails.hard_constraints.load_hard_constraints",
            "counts": source_counts,
            "items": [{
                "id": item.id,
                "kind": item.kind,
                "label": item.label,
                "source": item.source,
                "source_text": item.source_text,
                "created_at": item.created_at,
            } for item in constraints],
        },
        "unverified_reasons": unverified,
        "missing_fields": assessment["missing_fields"],
        "personalized": assessment["personalized"],
        "personalized_reason": assessment["personalized_reason"],
        "profile_evidence": {
            "source": "java:/api/internal/tools/user-profile",
            "read_ok": assessment["read_ok"],
            "error": assessment.get("error") or "",
            "fields": assessment["fields"],
            "rules": ("guardrails.hard_constraints.load_hard_constraints"
                      "（档案 + 已确认记忆）+ DIETARY_RESTRICTIONS"),
        },
        "high_risk": assessment["high_risk"],
        "professional_signoff": assessment["professional_signoff"],
        "limitations": limitations,
        "nutrition": _nutrition(candidates, candidate_basis),
    }
