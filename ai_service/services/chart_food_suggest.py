"""为「每100克食物对比图」推荐候选食物。

设计原则（2026-11-01 修订，docs/144）
------------------------------------
图表是文章里唯一带**具体数值**的部分。数值错了读者会照着买、照着吃，
所以这块的规则比正文更硬：

1. **模型只给"名字 + 理由"，绝不给数值。**
   营养数据一律从食物库读。让模型说"燕麦含膳食纤维 10.6g"，
   就是给它一个编数字的机会，而编出来的数字会被画进图里。

2. **不替用户选生熟/加工变体。**
   `黑豆` 和 `黑豆(生)` 是**两条不同的数据记录**，不是"数值更差的版本"。
   上一版按营养素最高值自动择高 —— 那是错的：它会让系统主动挑更大的数字，
   还可能让一张图里混进不同生熟口径。现在改成**把变体全列出来，等人选**。

3. **括号里的内容是身份条件，不是注释。**
   `(生)` `(煮)` `(干)` `(无糖)` `(去皮,生)` 决定这条记录是什么。
   去括号只用于**召回**（搜到候选），展示和确认必须用完整名称 + 显式条件。

4. **理由里的数字也要核验。**
   "模型写 999 克但结构化数值是 6.0"不够 —— 如果 999 克还显示在理由里，
   用户照样被误导。理由里的数字必须能对上所选记录的营养值，否则整条理由丢弃。

返回结构
--------
```
{"items": [{"foodId"|null, "foodName", "foodCategory", "nutrients"|null,
            "reason", "reasonRemoved", "matchType",
            "conditions": ["生"], "needsChoice": bool,
            "variants": [{...}]}],
 "unmatched": ["..."],
 "notes": ["..."],
 "execution": {"mode", "degraded", "reason_code"}}
```
"""

from __future__ import annotations

import json
import re
from typing import Callable, Dict, List, Optional

# 输出给前端的营养字段（顺序即展示顺序）。**只做搬运，不做换算。**
_NUTRIENT_FIELDS = [
    ("calorie", "热量", "kcal"),
    ("protein", "蛋白质", "g"),
    ("fat", "脂肪", "g"),
    ("carb", "碳水", "g"),
    ("dietFiber", "膳食纤维", "g"),
    ("calcium", "钙", "mg"),
]

# 规则表：主题关键词 → 常见食物名。只用于"模型不可用"时的兜底。
# 这些名字同样要走真实目录解析，解析不到就不出现。
_FALLBACK_RULES: List[tuple] = [
    (("纤维", "便秘", "肠道", "粗粮", "全谷"), ["燕麦", "糙米", "黑豆", "西兰花", "红薯", "苹果"]),
    (("钙", "骨", "骨质疏松", "牛奶"), ["牛奶", "豆腐", "芥蓝", "芝麻", "虾皮", "酸奶"]),
    (("蛋白", "增肌", "肌肉", "健身"), ["鸡胸肉", "鸡蛋", "豆腐", "牛奶", "三文鱼", "牛肉"]),
    (("铁", "贫血", "补血"), ["猪肝", "牛肉", "菠菜", "黑木耳", "红豆"]),
    (("维生素d", "维d", "vd", "日照"), ["三文鱼", "蛋黄", "牛奶", "香菇"]),
    (("血糖", "控糖", "糖尿病", "gi"), ["燕麦", "荞麦", "鹰嘴豆", "西兰花", "豆腐"]),
    (("减脂", "减肥", "热量", "体重"), ["鸡胸肉", "西兰花", "魔芋", "黄瓜", "鸡蛋"]),
    (("叶酸", "孕期", "孕妇"), ["菠菜", "芦笋", "猪肝", "黄豆", "西兰花"]),
]

_DEFAULT_NAMES = ["牛奶", "鸡蛋", "燕麦", "西兰花", "苹果", "豆腐"]

# 检索窗口。**不能太小**：评估时发现"苹果"能匹配到 15 条（倭锦苹果/红元帅苹果…），
# 窗口 8 会把 苹果(均值)、苹果(去皮,生) 挤出结果 —— 变体被静默漏列。
# 触顶时会在 notes 里明确提示"可能漏列"，不假装取全了。
_SEARCH_WINDOW = 64

_JSON_BLOCK = re.compile(r"\[[\s\S]*\]")

# 名称里的括号内容：身份条件（生/煮/去皮,生/均值）
_PAREN = re.compile(r"[（(【\[]([^）)】\]]*)[）)】\]]")

# 理由里的数字：必须带单位才算"数值断言"，否则"3 个要点"这种不算
_NUMBER_UNIT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(千卡|大卡|kcal|毫克|mg|微克|μg|ug|IU|克|g)",
    re.IGNORECASE,
)

_UNIT_ALIAS = {
    "千卡": "kcal", "大卡": "kcal", "kcal": "kcal",
    "克": "g", "g": "g",
    "毫克": "mg", "mg": "mg",
    "微克": "μg", "μg": "μg", "ug": "μg",
    "iu": "IU",
}


# ---------------- 名称与身份条件 ----------------

def _split_name(food_name: str):
    """拆成 (基础名, 括号里的条件文本)。

    `黑豆(生)` → ("黑豆", "生")
    `苹果(去皮,生)` → ("苹果", "去皮,生")
    """
    name = (food_name or "").strip()
    match = _PAREN.search(name)
    if not match:
        return name, ""
    base = _PAREN.sub("", name).strip()
    return base, match.group(1).strip()


def _conditions(row: Dict) -> List[str]:
    """这条记录的身份条件。

    优先用结构化字段（foodState / preparationMethod）；**它们当前是空的**
    （库里 1149 行全为 NULL）时才回退到解析名称括号 ——
    这一步只是"读出现有信息"，不是"把括号当注释丢掉"。
    """
    parts: List[str] = []
    state = str(row.get("foodState") or "").strip()
    method = str(row.get("preparationMethod") or "").strip()
    if state:
        parts.append(state)
    if method and method not in parts:
        parts.append(method)
    if parts:
        return parts
    _base, paren = _split_name(row.get("foodName") or "")
    if not paren:
        return []
    return [p.strip() for p in re.split(r"[,，、/]", paren) if p.strip()]


def _fallback_names(topic: str) -> List[Dict[str, str]]:
    text = (topic or "").lower()
    for keywords, names in _FALLBACK_RULES:
        if any(k.lower() in text for k in keywords):
            return [{"name": n, "reason": ""} for n in names]
    return [{"name": n, "reason": ""} for n in _DEFAULT_NAMES]


def _parse_names(raw: str) -> Optional[List[Dict[str, str]]]:
    """从模型输出里抠出 [{name, reason}]。抠不出来返回 None（转规则表）。"""
    if not raw:
        return None
    block = _JSON_BLOCK.search(raw)
    if not block:
        return None
    try:
        data = json.loads(block.group(0))
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    out = []
    for row in data:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name or len(name) > 20:
            continue
        out.append({"name": name, "reason": str(row.get("reason") or "").strip()[:60]})
    return out or None


# ---------------- 召回与分组 ----------------

def _group_by_base(rows: List[Dict]) -> List[Dict]:
    """把搜索结果按"基础名"分组，组内是同一食物的不同变体。

    分组的目的是**不要替用户挑**：`黑豆` 和 `黑豆(生)` 归到一组，
    由人决定用哪条。
    """
    groups: Dict[str, List[Dict]] = {}
    order: List[str] = []
    for row in rows:
        base, _paren = _split_name(row.get("foodName") or "")
        if not base:
            continue
        if base not in groups:
            groups[base] = []
            order.append(base)
        groups[base].append(row)
    return [{"base": base, "rows": groups[base]} for base in order]


def _pick_group(name: str, rows: List[Dict]) -> Optional[Dict]:
    """按名字找一组候选。返回 {"base","rows","matchType"} 或 None。

    匹配只用于**召回**：
    - 完全同名 / 去括号同名 → exact
    - 名称互相包含且基础名长度差 ≤ 2 → contains
    长度差只是召回阈值，**不证明两条食物等价**，所以界面上要标"近似"。
    """
    if not rows:
        return None
    target = name.strip()
    groups = _group_by_base(rows)

    for group in groups:
        if group["base"] == target:
            return {**group, "matchType": "exact"}

    contains = [g for g in groups
                if target in g["base"] or g["base"] in target]
    if not contains:
        return None
    shortest = min(len(g["base"]) for g in contains)
    near = [g for g in contains if len(g["base"]) == shortest]
    if abs(shortest - len(target)) > 2:
        return None
    # 多个候选并列时**不猜**。
    # 例："芝麻"在库里只有 芝麻油 / 芝麻籽 / 芝麻酱，三个都是 3 个字。
    # 挑第一个等于替用户把"芝麻"当成"芝麻油"——那是另一种食物（油脂类）。
    if len(near) > 1:
        return {"ambiguous": sorted({g["base"] for g in near})}
    return {**near[0], "matchType": "contains"}


# ---------------- 数值与理由 ----------------

def _nutrients(row: Dict) -> Dict[str, Dict]:
    out = {}
    for key, label, unit in _NUTRIENT_FIELDS:
        value = row.get(key)
        if value is None:
            continue
        out[label] = {"value": value, "unit": unit}
    return out


# 理由里可能点名的营养素（长词优先，"蛋白质"要先于"蛋白"匹配）
_NUTRIENT_WORDS = [
    ("膳食纤维", "dietFiber"), ("纤维", "dietFiber"),
    ("蛋白质", "protein"), ("蛋白", "protein"),
    ("碳水化合物", "carb"), ("碳水", "carb"),
    ("脂肪", "fat"),
    ("热量", "calorie"), ("能量", "calorie"), ("卡路里", "calorie"),
    ("钙", "calcium"),
]

# 定性判断：数字对得上也不能算"理由得到支持"，需要独立依据
_QUALITATIVE = re.compile(r"高纤维|低纤维|高蛋白|低脂|低糖|无糖|富含|含量高|含量低|优质|丰富")


def _unit_of(key: str) -> str:
    for field, _label, unit in _NUTRIENT_FIELDS:
        if field == key:
            return unit
    return ""


def _named_nutrient(text: str):
    """理由里点名的营养素字段（长词优先）。"""
    for word, field in _NUTRIENT_WORDS:
        if word in text:
            return field
    return None


def _depends_on_variant(reason: str) -> bool:
    """这条理由会不会随变体不同而改变？

    为什么必须单独判
    ----------------
    "标为未审核"不等于"可以无条件展示"。多变体还没选时：

    - "常见早餐食材""冲泡方便"这类**介绍性描述**，对哪条记录都成立，可以留着；
    - "高蛋白""低糖""适合补钙""纤维含量高"这类**判断**，换个变体就可能不成立
      （生/熟、加糖/无糖、去皮/带皮都会变），即使标了 `qualitative_unverified`
      也不该当作已成立的说明摆在那里。

    所以判据不是状态名，而是**这句话是否依赖具体记录的身份或营养值**：
    有数字、点名了营养素、或含定性断言，都算依赖。
    """
    if not reason:
        return False
    if _NUMBER_UNIT.search(reason):
        return True
    if _named_nutrient(reason) is not None:
        return True
    return bool(_QUALITATIVE.search(reason))


def _verify_reason(reason: str, rows: List[Dict], single: bool = True,
                   basis_verified: bool = False) -> Dict:
    """核验理由。返回 {status, reason, bindings, qualitative}。

    为什么"数字对上"不等于"整句被支持"
    ----------------------------------
    完整判为 `verified` 需要四件事同时成立：

    1. 数值绑定到**具体记录**（多变体未选就不成立）
    2. 绑定到**具体营养素**（说"蛋白质 10 克"而记录里是纤维 10 克 → 错）
    3. **单位**一致
    4. **计量基准**已核 —— "每份 10g" 和 "每 100g 含 10g" 数字相同，结论不同

    当前 `basis_review_status` 全为空，所以第 4 条永远不成立。
    这时最多只能给 `numeric_match_basis_unverified`：
    **数值字段匹配，计量基准未核，不能确认整句支持。**

    另外，"没有数字也没有定性关键词"的理由**不能自动判为已验证** ——
    系统没做过语义审核，只能说 `no_semantic_review`。
    """
    result = {"status": "", "reason": "", "pending": "", "bindings": [], "qualitative": []}
    if not reason:
        return result

    numbers = _NUMBER_UNIT.findall(reason)
    qualitative = _QUALITATIVE.findall(reason)

    # 变体未选时的两种处理，顺序有讲究：
    #   ① 有数字 → 连"属于哪条记录"都不确定，报 unverifiable_multi_variant（更具体）
    #   ② 无数字但依赖变体（如"高蛋白"）→ 转为待确认，不当成已成立
    if not single:
        if numbers:
            result["status"] = "unverifiable_multi_variant"
            return result
        if _depends_on_variant(reason):
            result["status"] = "pending_variant_selection"
            result["pending"] = reason
            return result

    # 没有数字：谈不上"数值支持"，只能区分有没有定性判断
    if not numbers:
        result["reason"] = reason
        result["qualitative"] = qualitative
        # 无数字、无定性关键词 → 系统根本没审过这句话的意思
        result["status"] = "qualitative_unverified" if qualitative else "no_semantic_review"
        return result

    # 多变体还没选，数字属于哪条记录都不确定 —— 不能宣布已核验
    if not single or not rows:
        result["status"] = "unverifiable_multi_variant"
        return result

    row = rows[0]
    named = _named_nutrient(reason)
    for raw_value, raw_unit in numbers:
        unit = _UNIT_ALIAS.get(raw_unit.lower(), raw_unit)
        try:
            value = round(float(raw_value), 2)
        except ValueError:
            result["status"] = "numbers_rejected"
            return result

        if named is not None:
            actual = row.get(named)
            if actual is None or _unit_of(named) != unit or round(float(actual), 2) != value:
                result["status"] = "numbers_rejected"
                return result
            result["bindings"].append({"nutrient": named, "value": value, "unit": unit})
            continue

        # 没点名营养素：必须**恰好一个**字段能对上，否则无法确定说的是哪个
        matches = [
            field for field, _label, field_unit in _NUTRIENT_FIELDS
            if row.get(field) is not None and field_unit == unit
            and round(float(row[field]), 2) == value
        ]
        if len(matches) != 1:
            result["status"] = "numbers_rejected"
            return result
        result["bindings"].append({"nutrient": matches[0], "value": value, "unit": unit})

    result["reason"] = reason
    result["qualitative"] = qualitative
    if not basis_verified:
        # 数字对上了，但基准没核 —— 只能说"字段匹配"，不能说"整句被支持"
        result["status"] = "numeric_match_basis_unverified"
    elif qualitative:
        result["status"] = "qualitative_unverified"
    else:
        result["status"] = "verified"
    return result


def _variant(row: Dict) -> Dict:
    nutrients = _nutrients(row)
    # 缺失的营养素**如实列为缺失**，绝不当成 0 —— 0 是一个断言，缺失是不知道
    missing = [label for field, label, _unit in _NUTRIENT_FIELDS
               if row.get(field) is None]
    return {
        "foodId": row.get("foodId"),
        "foodName": row.get("foodName"),
        "conditions": _conditions(row),
        "nutrients": nutrients,
        "missingNutrients": missing,
        # 不兜底默认值：接口没给就是没给，猜一个"每100克可食部"等于伪造确定性
        "basis": row.get("basis"),
        # 库里有 basis_review_status 字段但当前全为空 —— 如实返回 null，不假装已审
        "basisReviewStatus": row.get("basisReviewStatus"),
        "sourceVersion": row.get("sourceVersion"),
    }


def _comparison(variants: List[Dict]) -> Dict:
    """这组变体能不能做同口径定量比较。

    三态，**"信息不足"不能当成"一致"**：

    - `known_different`：口径明确不同（如"每100克可食部" vs "每100克干重"）
    - `verified_same`：口径相同**且**复核状态为已核
    - `insufficient`：口径缺失，或复核状态为空/待审 —— 不知道，不等于一致
    """
    bases = {v.get("basis") for v in variants if v.get("basis")}
    statuses = {v.get("basisReviewStatus") for v in variants}
    if len(bases) > 1:
        return {
            "status": "known_different",
            "bases": sorted(bases),
            "note": "变体计量口径不同，不能在同一张图里做定量比较",
        }
    reviewed = bool(statuses) and all(
        str(s or "").lower() in ("approved", "verified", "reviewed") for s in statuses)
    if len(bases) == 1 and reviewed:
        return {"status": "verified_same", "bases": sorted(bases), "note": ""}
    return {
        "status": "insufficient",
        "bases": sorted(bases),
        "note": "口径复核状态为空或未审，不能视为同口径",
    }


# ---------------- 主流程 ----------------

def suggest_chart_foods(topic: str, persona: str = "", limit: int = 8, *,
                        chat: Optional[Callable[[str], str]] = None,
                        search: Optional[Callable[[str, int], List[Dict]]] = None) -> Dict:
    """推荐候选食物。chat / search 可注入，测试时不必起服务、不必调模型。"""
    topic = (topic or "").strip()
    limit = max(1, min(int(limit or 8), 12))

    names: Optional[List[Dict[str, str]]] = None
    mode, reason_code = "normal", ""
    if chat is not None:
        try:
            names = _parse_names(chat(_build_prompt(topic, persona, limit)))
        except Exception:
            names = None
    if names is None:
        names = _fallback_names(topic)
        mode = "rule_fallback"
        reason_code = "MODEL_UNAVAILABLE" if chat is not None else "MODEL_NOT_CONFIGURED"

    items: List[Dict] = []
    unmatched: List[str] = []
    ambiguous: List[Dict] = []
    notes: List[str] = []
    seen_bases = set()
    catalog_error = False
    reason_removed = 0
    truncated_names: List[str] = []

    for entry in names:
        if len(items) >= limit:
            break
        name = entry["name"]
        was_truncated = False
        try:
            rows = search(name, _SEARCH_WINDOW) if search else []
            if len(rows) >= _SEARCH_WINDOW:
                # 窗口触顶 = 候选**不完整**，不能同时声称"变体已全部列出"
                was_truncated = True
                truncated_names.append(name)
        except Exception:
            catalog_error = True
            rows = []
        group = _pick_group(name, rows)
        if group is None:
            if name not in unmatched:
                unmatched.append(name)
            continue
        if "ambiguous" in group:
            ambiguous.append({"name": name, "candidates": group["ambiguous"]})
            notes.append(f"「{name}」有多个同样接近的候选（{'、'.join(group['ambiguous'])}），"
                         "系统不替你选，请手动搜索")
            continue
        if group["base"] in seen_bases:
            continue
        seen_bases.add(group["base"])

        variants = [_variant(row) for row in group["rows"]]
        # **不按数值排序**：保持稳定顺序，避免"数字大的排前面"变成隐性推荐
        variants.sort(key=lambda v: (v["foodId"] is None, v["foodId"] or 0))

        needs_choice = len(variants) > 1
        comparison = _comparison(variants)

        # 多变体还没选时，理由里的数字属于哪条记录都不确定 → 不能宣布已核验
        # 基准未核时，即使数字对上也只能到 numeric_match_basis_unverified
        verdict = _verify_reason(entry.get("reason") or "", group["rows"],
                                 single=not needs_choice,
                                 basis_verified=(comparison["status"] == "verified_same"))
        if verdict["status"] in ("numbers_rejected", "unverifiable_multi_variant"):
            reason_removed += 1

        single = variants[0] if not needs_choice else None
        items.append({
            "foodId": single["foodId"] if single else None,
            "foodName": group["base"] if needs_choice else single["foodName"],
            "foodCategory": (group["rows"][0].get("foodCategory") if group["rows"] else None),
            "nutrients": single["nutrients"] if single else None,
            "conditions": single["conditions"] if single else [],
            "reason": verdict["reason"],
            # 变体未选时，依赖变体的判断放在这里等确认，不当成已成立
            "pendingReason": verdict.get("pending", ""),
            "reasonStatus": verdict["status"],
            "reasonBindings": verdict["bindings"],
            "qualitativeClaims": verdict["qualitative"],
            "reasonRemoved": verdict["status"] in ("numbers_rejected",
                                                   "unverifiable_multi_variant",
                                                   "pending_variant_selection"),
            "matchType": group["matchType"],
            "needsChoice": needs_choice,
            # 候选是否可能不全（检索窗口触顶）：true 时不得声称变体完整
            "candidatesIncomplete": was_truncated,
            "comparison": comparison,
            "basisMismatch": comparison["status"] == "known_different",
            "variants": variants,
        })
        if comparison["status"] == "known_different":
            notes.append(f"「{group['base']}」的变体计量口径不一致"
                         f"（{'、'.join(comparison['bases'])}），同一张图里不能混用")
        elif comparison["status"] == "insufficient":
            notes.append(f"「{group['base']}」的计量口径无法确认（复核状态为空），"
                         "不能当作同口径做定量比较")

    # ---- 提示（只列真实存在的问题，不写套话）----
    if any(item["needsChoice"] for item in items):
        notes.append("有食物在库中存在多个变体（生/熟/加工等），已全部列出，需人工选择")
    if truncated_names:
        notes.append(f"这些名字的目录检索达到窗口上限（{_SEARCH_WINDOW}），"
                     f"**候选不完整，不能视为变体已全部列出**：{'、'.join(truncated_names)}")
    if reason_removed:
        notes.append(f"有 {reason_removed} 条推荐理由无法核验（数字对不上记录或变体未选），已移除该理由")
    missing = sorted({label for item in items for v in item["variants"]
                      for label in v["missingNutrients"]})
    if missing:
        notes.append(f"部分记录缺少这些营养素数据：{'、'.join(missing)} —— "
                     "缺失不等于 0，不能当作零值参与定量比较")
    if any((v.get("basisReviewStatus") in (None, "", "pending"))
           for item in items for v in item["variants"]):
        notes.append("食物库的计量口径复核状态为空，图表口径需人工确认")
    if any(v.get("sourceVersion") in (None, "") for item in items for v in item["variants"]):
        notes.append("食物记录缺少来源版本信息，无法展示数据出处")

    if catalog_error:
        reason_code = "CATALOG_UNAVAILABLE" if not items else "CATALOG_PARTIAL"

    # 去重：同一个提示只出现一次
    deduped: List[str] = []
    for note in notes:
        if note not in deduped:
            deduped.append(note)

    return {
        "items": items,
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        # 检索触顶的名字：这些条目的 variants 可能不全
        "truncated": truncated_names,
        "notes": deduped,
        "execution": {
            "mode": mode,
            "degraded": mode != "normal" or catalog_error,
            "reason_code": reason_code,
        },
    }


def _build_prompt(topic: str, persona: str, limit: int) -> str:
    who = f"，面向{persona}" if persona else ""
    return (
        f"主题：{topic}{who}\n"
        f"请挑出 {limit} 种最能代表这个主题的常见食物，用于「每100克营养成分对比图」。\n"
        "要求：\n"
        "1. 只输出 JSON 数组，不要任何解释文字；\n"
        "2. 每项形如 {\"name\": \"食物通用名\", \"reason\": \"为什么选它，不超过30字\"}；\n"
        "3. name 用中国大陆常见叫法（如\"燕麦\"\"西兰花\"），不要品牌、不要菜名；\n"
        "4. **不要写任何营养数值**（不要出现克、毫克、千卡等）——"
        "数值由系统从食物库读取，你写的数字会被丢弃。"
    )


# ---------------- 默认实现（生产用） ----------------

def catalog_search(keyword: str, size: int = 8) -> List[Dict]:
    """在 Java 公开食物表里按关键词搜已审核食物（只返回 approved）。"""
    from urllib.parse import urlparse
    import requests
    from config.settings import settings

    base = (settings.BACKEND_BASE_URL or "").rstrip("/")
    if urlparse(base).scheme not in ("http", "https"):
        return []
    session = requests.Session()
    session.trust_env = urlparse(base).hostname not in ("localhost", "127.0.0.1", "::1")
    with session:
        response = session.get(base + "/api/food/catalog",
                               params={"keyword": keyword, "page": 0, "size": size},
                               timeout=(3, 10))
        response.raise_for_status()
        body = response.json()
        if body.get("code") != 200:
            return []
        data = body.get("data") or {}
        items = data.get("items")
        if not isinstance(items, list):
            return []
        # 响应级的 basis 是接口对整批数据的声明，带到每条记录上；
        # 但 basisReviewStatus 仍可能为空 —— 声明 ≠ 已复核，两者不能混为一谈。
        basis = data.get("basis")
        if basis:
            for row in items:
                if isinstance(row, dict) and not row.get("basis"):
                    row["basis"] = basis
        return items


def llm_chat(prompt: str) -> str:
    """单轮调用模型。失败由上层捕获并转规则表。"""
    from llm.router import llm
    return llm.chat([{"role": "user", "content": prompt}])
