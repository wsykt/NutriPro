# -*- coding: utf-8 -*-
"""逐字段审核：把"数值对账"和"证据审核"分开（docs/161）。

为什么不能合成一个状态
----------------------
一条记录里不同字段的处境常常不一样：

- 蛋白质、脂肪、碳水可能**完全相等**
- 能量可能**换算后接近**（kJ→kcal，带舍入）
- 钙可能**来源间不一致，待查** —— 这不等于"库内值错"
- 纤维可能**原表为空，无法对账**
- 而来源版本、可食部基准**仍未核**

如果只给整条一个 `pending`，"四项已经对了"这个成果就丢了；
如果因为四项对了就整条放行，"钙不一致、版本未知"又被掩盖。

所以：**每个字段五个维度分别记状态，整条由字段汇总**，
既能不丢进展，也不会提前放行。

五个维度
--------
| 维度 | 取值 |
|---|---|
| 数值对账 | equal / approx_after_conversion / inconsistent / not_comparable / unknown |
| 食物身份 | pass / fail / unknown |
| 单位与基准 | pass / fail / unknown |
| 来源与版本 | not_located / version_unverified / located / **version_verified** |
| 使用决定 | pending / allowed_for_use / blocked |

来源与版本的四个档是一条**递进链**，终态是 `version_verified`：

- `not_located`：连条目/页面都没找到
- `version_unverified`：有线索，但版次明确未知
- `located`：找到页面或条目，**但版次/发布批次/原件 hash 未核** —— 这只是中间档
- `version_verified`：**终态**，四项证据齐备（见 `VERSION_VERIFIED_EVIDENCE`）

`pass` 要求的是 `version_verified`，不是 `located`。否则汇总规则永远无法通过，
"版本未核"就会被 `located` 这个词长期掩盖。

整条判定
--------
- `pass`：**所有**字段五个维度全部达到"通过"档，一个都不能缺
- `blocked`：任一字段身份/单位基准 fail，或使用决定 blocked
- `pending`：其余情况（含空审核、部分通过、审核失效）

空审核必须落在 `pending`，绝不能是 `pass`。

审核失效指纹
------------
指纹覆盖**审核所依据的全部事实**，不只是数值（docs/162）：

| 组成 | 为什么必须在里面 |
|---|---|
| `values` | 数值变了，结论当然要重算 |
| `foodIdentity` | 换成另一条食物记录，"相等"毫无意义 |
| `unitAndBasis` | 每 100g 与每份，同样的数字结论不同 |
| `componentDefinition` | "总膳食纤维"与"不溶性膳食纤维"是两个量 |
| `sourceVersion` | 换了版次等于换了证据 |
| `ruleVersion` | 审核规则改了，旧结论不自动继承 |

只含数值的指纹会放过"数值没变但身份/口径/定义变了"的情况 —— 那是更危险的一类失效。
"""

from __future__ import annotations

import hashlib
import json
from typing import Dict, Iterable, List, Optional

# ---- 五个维度的合法取值 ----
VALUE_STATUS = ("equal", "approx_after_conversion", "inconsistent",
                "not_comparable", "unknown")
IDENTITY_STATUS = ("pass", "fail", "unknown")
UNIT_BASIS_STATUS = ("pass", "fail", "unknown")
# 递进链：not_located → version_unverified → located → version_verified(终态)
SOURCE_VERSION_STATUS = ("not_located", "version_unverified", "located",
                         "version_verified")
USAGE_STATUS = ("pending", "allowed_for_use", "blocked")

# 只有这两档算"数值层面立得住"
VALUE_ACCEPTABLE = ("equal", "approx_after_conversion")

# 整条通过需要的档位。
# 来源维度要的是**终态** version_verified —— 用 located 会让规则永远差一口气。
_PASS_REQUIRED = {
    "foodIdentity": "pass",
    "unitAndBasis": "pass",
    "sourceVersion": "version_verified",
    "usageDecision": "allowed_for_use",
}

# `version_verified` 需要的证据。缺一项就只能是 located，不能升级。
# 这不是"填了就算过"的清单，而是"没有这些就不该说版本已核"的下限。
VERSION_VERIFIED_EVIDENCE = {
    "edition": "版次（如 2002版 / 2018植物册）",
    "releaseOrPublishDate": "发布日期或发布批次",
    "originalArtifactSha256": "原始件 hash（源站 HTML 或官方发布文件的字节 hash）",
    "originalRecordId": "原表食物编码（不是站点页面 ID，也不是本地 foodId）",
    "checkedAt": "核对时间",
    "checkedBy": "核对者类型（人工/机构），不记个人身份信息",
}

# 审核规则版本：规则一改，旧印章自动失效，不继承旧结论。
REVIEW_RULE_VERSION = "field-review/v2"

# 参与指纹的事实分组。顺序固定，便于比对。
FINGERPRINT_PARTS = ("values", "foodIdentity", "unitAndBasis",
                     "componentDefinition", "sourceVersion")


def version_evidence_complete(evidence: Optional[Dict]) -> Dict:
    """检查"版本已核"的证据是否齐备。

    返回 {complete, missing[], note}。**缺项一律不升级** ——
    宁可停在 `located`，也不要拿"页面能打开"冒充"版本已核"。
    """
    evidence = evidence or {}
    missing = [key for key in VERSION_VERIFIED_EVIDENCE
               if evidence.get(key) in (None, "", [], {})]
    return {
        "complete": not missing,
        "missing": missing,
        "note": ("" if not missing else
                 "缺少版本证据：" + "、".join(VERSION_VERIFIED_EVIDENCE[m] for m in missing)),
    }


def _normalize_context(context: Optional[Dict]) -> Dict:
    """把"只给数值的旧调用"和"给完整事实的新调用"统一成同一个结构。

    旧调用传的是 {"protein": 2.6, ...}，没有 FINGERPRINT_PARTS 里的任何键，
    就当作 `values`。这样接口不变，但**印章内容升级了**：
    以前只覆盖数值，现在覆盖身份/口径/定义/版本/规则版本。
    """
    context = dict(context or {})
    if not any(part in context for part in FINGERPRINT_PARTS):
        return {"values": context}
    return context


def review_fingerprint(context: Optional[Dict]) -> str:
    """审核失效指纹：覆盖审核所依据的全部事实 + 规则版本。

    只比数值是不够的 —— "数值没变、但换成另一条记录/换了基准/换了成分定义"
    同样让旧结论不再成立，而且这种失效更隐蔽。
    """
    ctx = _normalize_context(context)
    payload = {"ruleVersion": REVIEW_RULE_VERSION}
    for part in FINGERPRINT_PARTS:
        payload[part] = ctx.get(part)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def fingerprint_parts_present(context: Optional[Dict]) -> List[str]:
    """这条审核盖章时，实际提供了哪些事实分组。

    只提供 `values` 也能盖章，但要在记录里看得出"依据不全"。
    """
    ctx = _normalize_context(context)
    return [part for part in FINGERPRINT_PARTS if ctx.get(part) is not None]


def value_fingerprint(values: Dict[str, object]) -> str:
    """仅对数值取指纹（保留旧接口，供局部比对用）。

    判断"审核是否失效"请用 `review_fingerprint` —— 它覆盖的范围才够。
    """
    canonical = json.dumps(values, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def blank_field_review(field: str, current_value=None) -> Dict:
    """一个字段的空审核：全部 unknown / pending。

    空审核**不是通过**，只是"还没审"。
    """
    return {
        "field": field,
        "valueReconciliation": {
            "status": "unknown",
            "currentValue": current_value,
            "originalValue": None,
            "conversion": None,     # 如 {"from": "kJ", "to": "kcal", "factor": 4.184}
            "rounding": None,       # 如 {"decimals": 1, "rule": "round-half-up"}
            "note": None,
        },
        "foodIdentity": {"status": "unknown", "note": None},
        "unitAndBasis": {"status": "unknown", "note": None},
        "sourceVersion": {"status": "not_located", "note": None},
        "usageDecision": {"status": "pending", "note": None},
        "reviewer": None,
        "reviewedAt": None,
        "valueFingerprint": None,
        "fingerprintParts": [],
        "fingerprintRuleVersion": None,
    }


def seal_review(review: Dict, context: Dict[str, object]) -> Dict:
    """盖章：记录审核所依据的事实快照指纹，便于日后判断是否失效。

    `context` 可以是完整事实（推荐），也可以是只含数值的旧式字典 ——
    但只有数值时 `fingerprintParts` 会显示依据不全。
    """
    review["valueFingerprint"] = review_fingerprint(context)
    review["fingerprintParts"] = fingerprint_parts_present(context)
    review["fingerprintRuleVersion"] = REVIEW_RULE_VERSION
    return review


def is_stale(review: Dict, context: Dict[str, object]) -> bool:
    """审核依据的事实变了，旧审核就失效。

    比对范围含身份、单位基准、成分定义、来源版本与规则版本 ——
    不只看数值。数据换了、口径换了、规则换了，结论都没理由还成立。
    """
    fingerprint = review.get("valueFingerprint")
    if not fingerprint:
        # 从没盖过章，无法判断；按"未失效"处理，但整条本来就到不了 pass
        return False
    return fingerprint != review_fingerprint(context)


def evaluate_field(review: Dict, context: Optional[Dict] = None) -> Dict:
    """单个字段的结论。"""
    if context is not None and is_stale(review, context):
        return {"field": review["field"], "status": "pending",
                "reason": "stale_review（审核依据的事实已变，旧审核失效）"}

    value = review["valueReconciliation"]["status"]
    identity = review["foodIdentity"]["status"]
    unit = review["unitAndBasis"]["status"]
    version = review["sourceVersion"]["status"]
    usage = review["usageDecision"]["status"]

    if identity == "fail" or unit == "fail" or usage == "blocked":
        return {"field": review["field"], "status": "blocked",
                "reason": f"identity={identity}, unitBasis={unit}, usage={usage}"}

    if (value in VALUE_ACCEPTABLE and identity == "pass" and unit == "pass"
            and version == _PASS_REQUIRED["sourceVersion"]
            and usage == "allowed_for_use"):
        return {"field": review["field"], "status": "pass", "reason": ""}

    return {"field": review["field"], "status": "pending",
            "reason": (f"value={value}, identity={identity}, "
                       f"unitBasis={unit}, sourceVersion={version}, usage={usage}")}


def evaluate_record(reviews: Iterable[Dict],
                    context: Optional[Dict] = None,
                    context_by_field: Optional[Dict[str, Dict]] = None) -> Dict:
    """整条记录的结论：由字段汇总，不做加权平均。

    - 任一字段 blocked → 整条 blocked
    - 全部字段 pass → 整条 pass
    - 其余（含空审核）→ pending

    `context` 是审核依据的事实快照（见 `review_fingerprint`），用于判断失效。
    `context_by_field` 按字段给不同快照 —— **不同字段的成分定义本来就不同**
    （蛋白质的定义套到钙上，指纹必然对不上，会把没变的字段误判失效）。
    """
    reviews = list(reviews)
    if not reviews:
        return {"overall": "pending", "reason": "no_field_reviews",
                "fields": [], "counts": {}}

    per_field = context_by_field or {}
    fields = [evaluate_field(r, per_field.get(r["field"], context)) for r in reviews]
    counts: Dict[str, int] = {}
    for item in fields:
        counts[item["status"]] = counts.get(item["status"], 0) + 1

    # 数值层面的细分：整条 pending 时，仍要能看出"几项其实已经对上"
    value_breakdown: Dict[str, int] = {}
    for r in reviews:
        status = r["valueReconciliation"]["status"]
        value_breakdown[status] = value_breakdown.get(status, 0) + 1

    blocked = [f for f in fields if f["status"] == "blocked"]
    if blocked:
        return {"overall": "blocked",
                "reason": "有字段被阻断：" + "、".join(f["field"] for f in blocked),
                "fields": fields, "counts": counts,
                "valueBreakdown": value_breakdown,
                "needsToPass": needs_to_pass(reviews)}

    if all(f["status"] == "pass" for f in fields):
        return {"overall": "pass", "reason": "全部字段五维度达标",
                "fields": fields, "counts": counts,
                "valueBreakdown": value_breakdown, "needsToPass": []}

    not_pass = [f for f in fields if f["status"] != "pass"]
    return {"overall": "pending",
            "reason": (f"{len(not_pass)}/{len(fields)} 个字段未达通过档"
                       f"（数值层：{value_breakdown}）"),
            "fields": fields, "counts": counts,
            "valueBreakdown": value_breakdown,
            "needsToPass": needs_to_pass(reviews)}


def needs_to_pass(reviews: Iterable[Dict]) -> List[str]:
    """离 pass 还差什么 —— 把"永远通过不了"变成一张可执行的清单。

    按缺口聚合而不是按字段罗列：六个字段都缺"版本已核"时，
    说一次"6 个字段都缺版本证据"比重复六行有用得多。
    """
    grouped: Dict[str, List[str]] = {}
    order: List[str] = []

    def note(gap: str, field: str) -> None:
        if gap not in grouped:
            grouped[gap] = []
            order.append(gap)
        grouped[gap].append(field)

    for review in reviews:
        field = review["field"]
        value = review["valueReconciliation"]["status"]
        if value not in VALUE_ACCEPTABLE:
            note(f"数值对账={value}", field)
        if review["foodIdentity"]["status"] != "pass":
            note(f"食物身份={review['foodIdentity']['status']}", field)
        if review["unitAndBasis"]["status"] != "pass":
            note(f"单位与基准={review['unitAndBasis']['status']}", field)
        version = review["sourceVersion"]["status"]
        if version != _PASS_REQUIRED["sourceVersion"]:
            note(f"来源版本={version}（需 {_PASS_REQUIRED['sourceVersion']}）", field)
        if review["usageDecision"]["status"] != "allowed_for_use":
            note(f"使用决定={review['usageDecision']['status']}", field)

    gaps: List[str] = []
    for gap in order:
        fields = grouped[gap]
        if len(fields) == 1:
            gaps.append(f"{fields[0]}: {gap}")
        else:
            gaps.append(f"{len(fields)} 个字段（{'、'.join(fields)}）: {gap}")
    return gaps


def activation_allowed(result: Dict) -> bool:
    """只有整条 pass 才允许用于正式用途。"""
    return result.get("overall") == "pass"
