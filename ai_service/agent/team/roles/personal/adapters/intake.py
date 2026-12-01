# -*- coding: utf-8 -*-
"""饮食/运动写回提议适配器（intake）。

复用落点（全部真实存在，本文件不含意图识别、食物匹配、校验、写库逻辑）：
- ``agent.write_intent.detect_write_intent``   文本 → 写回提议（含 client_token）
- ``agent.write_intent.validate_diet_items``   确认阶段的逐条校验（提前预演）
- ``agent.data_tools.foods``                   食物库（仅用于确认数据源可用）
- 记录已吃食物，不调用推荐侧过敏/忌口阻断；建议能力另行校验。

写回闸门（本适配器**只做提议**，一步都不越过）：
1. 先确认后写：真正落库只有 ``routers.connector_write.confirm_write`` 一条路，
   且 ``confirm=True`` 是写死在那份代码里的，客户端与 Agent 都传不进来；
2. 幂等：``client_token`` 由 ``detect_write_intent`` 生成，确认/重试复用同一个值；
   内容指纹由 ``connector_write._content_fingerprint`` 在确认时计算，本文件不算；
3. revision 乐观并发：现有实现里只有删除（``DietMealWriteService.deleteMeal``）
   带 ``expectedRevision``，新增饮食没有 revision 字段。本适配器不发起删除，
   因此 ``revision.required`` 如实写 false，不伪造版本号。

本适配器不写库、不写记忆、不发起模型调用。**解析阶段不读取长期记忆**：
过敏/忌口不参与"这餐吃了什么"的识别，避免记忆污染解析结果；记忆只在写入
完成后由协调器落成候选（pending），并在确认卡上以只读提示展示。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, require_text, result_block, subject_id,
)

ROLE_ID = "intake"

CONFIRM_OWNER = "routers.connector_write.confirm_write"


def _quantity_review(message: str, items: List[Dict[str, Any]]
                     ) -> List[Dict[str, Any]]:
    """只有"按生活量词折算成克"的条目才需要确认重量。

    用户在句子里直接说了克重的条目不算估算，不再要求二次确认；每条带出
    原始数量与折算依据，卡片能显示"2个≈100g（估算）"而不是只给一个克数。
    """
    reviews: List[Dict[str, Any]] = []
    for index, item in enumerate(items):
        if not item.get("eat_weight"):
            continue
        if item.get("weight_source") != "estimated":
            continue
        reviews.append({
            "item": index,
            "food_name": item.get("food_name"),
            "eat_weight": item.get("eat_weight"),
            "unit": item.get("unit"),
            "amount_text": item.get("amount_text"),
            "weight_basis": item.get("weight_basis"),
            "variants": item.get("variants") or [],
            "reason": item.get("weight_basis") or "按常见份量折算为克，请确认重量",
        })
    return reviews


def _portion_review(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """自然份量无法唯一折算的条目：把依据与候选口径交给用户在卡上选。

    这类条目 ``eat_weight`` 为空，必须停在确认步骤；不允许用通用兜底
    （如 1片=15g）静默补一个克重。
    """
    reviews: List[Dict[str, Any]] = []
    for index, item in enumerate(items):
        if not item.get("needs_portion_confirm"):
            continue
        reviews.append({
            "item": index,
            "food_name": item.get("food_name"),
            "unit": item.get("unit"),
            "amount_text": item.get("amount_text"),
            "weight_basis": item.get("weight_basis"),
            "portion_options": item.get("portion_options") or [],
            "reason": item.get("weight_basis") or "份量无法可靠折算，请选择口径或填写克重",
        })
    return reviews


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    from agent.data_tools import foods
    from agent.write_intent import detect_write_intent, validate_diet_items

    message = require_text(inputs, "message", "message")
    uid = subject_id(inputs, ctx)
    preview_validate = bool(inputs.get("preview_validate", True))

    proposal = detect_write_intent(message)
    if not proposal:
        return envelope(
            ROLE_ID,
            {
                **result_block(status="complete"),
                "intent": None,
                "requires_confirmation": False,
                "write_performed": False,
                "reason": "no_write_intent",
                "confirmation_owner": CONFIRM_OWNER,
            },
            notes=["未识别到写回意图，不产生提议"],
        )

    connector = str(proposal.get("connector") or "")
    items: List[Dict[str, Any]] = list(proposal.get("items") or [])
    blocked: List[Dict[str, Any]] = list(proposal.get("blocked") or [])
    issues: List[str] = []

    # Existing intake is a record of what was eaten, not a recommendation.
    # Ambiguous variants remain choices, not permanent validation blockers.
    pending_choices = [i for i, item in enumerate(items)
                       if item.get("candidates") and not item.get("food_id")]
    pending_portions = [i for i, item in enumerate(items)
                        if item.get("needs_portion_confirm")]
    normalized = items
    if (preview_validate and connector == "diet_add"
            and not pending_choices and not pending_portions):
        normalized, errors = validate_diet_items(items)
        if errors:
            blocked.extend({"message": err} for err in errors)
            issues.extend(errors)
            normalized = []
    constraints: Dict[str, Any] = {
        "checked": False, "blocked": False,
        "reason": "recording_not_recommendation",
        "message": "记录实际已吃食物；过敏/禁忌限制用于建议，不阻止如实记录。",
    }

    catalog_ok = True
    if connector == "diet_add" and bool(inputs.get("check_catalog", False)):
        catalog_ok = bool(foods())
        if not catalog_ok:
            issues.append("食物库不可用：确认阶段的 food_id 补全会失败")

    hard_blocked = bool(blocked)
    params = dict(proposal.get("params") or {})
    client_token = str(params.get("client_token") or "")
    quantity_review = _quantity_review(message, normalized or items)
    portion_review = _portion_review(normalized or items)
    waiting = bool(pending_choices or pending_portions)

    output = {
        **result_block(
            status="blocked" if hard_blocked else ("partial" if waiting else "complete"),
            missing=(
                [{"kind": "food_choice", "item": i, "reason": "variant_not_selected"}
                 for i in pending_choices]
                + [{"kind": "portion_choice", "item": i,
                    "reason": "portion_not_selected"} for i in pending_portions]
            ),
            issues=issues,
            proposed_actions=[{
                "action": connector,
                "kind": "write_proposal",
                "params": params,
                "items": normalized or items,
                "requires_user_confirm": True,
                "client_token": client_token,
                "reason": proposal.get("impact"),
            }],
            publication_allowed=False,
        ),
        "intent": {
            "connector": connector,
            "params": params,
            "summary": proposal.get("summary"),
            "impact": proposal.get("impact"),
        },
        "blocked": blocked,
        "requires_confirmation": not hard_blocked and not waiting,
        "requires_selection": bool(pending_choices),
        "requires_portion_confirm": bool(pending_portions),
        "requires_quantity_review": bool(quantity_review),
        "quantity_review": quantity_review,
        "portion_review": portion_review,
        "write_performed": False,
        "confirmation_owner": CONFIRM_OWNER,
        "idempotency": {
            "client_token": client_token,
            "reused_on_retry": True,
            "fingerprint_owner": CONFIRM_OWNER,
            "note": "内容指纹在确认时由写端计算，适配器不重复实现",
        },
        "revision": {
            "required": False,
            "note": "新增饮食无 revision 字段；删除走 deleteMeal(expectedRevision)，本组不发起删除",
        },
        "constraints": constraints,
        "catalog_available": catalog_ok,
        "used_purpose": str(inputs.get("usage") or "record_write"),
    }
    notes = ["intake 只产出提议：未调用任何写接口，未生成确认动作",
             "解析阶段不读取长期记忆：过敏/忌口不参与食物识别",
             "实际饮食记录不套用推荐的过敏/禁忌阻断规则"]
    if hard_blocked:
        notes.append("提议被阻断，不进入确认流程")
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)
