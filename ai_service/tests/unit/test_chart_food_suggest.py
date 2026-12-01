# -*- coding: utf-8 -*-
"""图表食物推荐（docs/144 修订版）。

这块的规则比正文更硬：图表是文章里唯一带具体数值的部分，数值错了读者会照着买。

本文件钉的是**六条反例**（用户提出，逐条对应）：

1. `黑豆` 同时匹配生、熟 → 返回待确认变体，**不自动选最高值**
2. 不同计量口径进同图 → 提示差异
3. 同名同状态但来源/数值冲突 → 展示来源，不按数值大优先
4. 括号含加工状态（无糖/去皮）→ 匹配后仍保留这些条件
5. 模型理由带 999 克 → 界面和最终数据里都不出现未核验数字
6. 推荐入口未接入过敏限制 → **不宣称个性化推荐**
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.chart_food_suggest import (  # noqa: E402
    _conditions,
    _split_name,
    _verify_reason,
    suggest_chart_foods,
)


# ---------------- 测试用目录 ----------------

CATALOG = [
    # 黑豆：生 / 熟 两条不同记录
    {"foodId": 338, "foodName": "黑豆", "foodCategory": "豆类",
     "dietFiber": 1.6, "protein": 4.4, "calorie": 30, "basis": "每100克可食部"},
    {"foodId": 1108, "foodName": "黑豆(生)", "foodCategory": "豆类",
     "dietFiber": 10.0, "protein": 36.0, "calorie": 401, "basis": "每100克可食部"},
    # 燕麦：单条
    {"foodId": 1045, "foodName": "燕麦片(干生纯燕麦)", "foodCategory": "谷物",
     "dietFiber": 10.0, "calorie": 389, "basis": "每100克可食部"},
    # 苹果：两个变体，其中"苹果(去皮,生)"带两个条件
    {"foodId": 499, "foodName": "苹果", "foodCategory": "水果",
     "dietFiber": 1.9, "carb": 13.5, "basis": "每100克可食部"},
    {"foodId": 1097, "foodName": "苹果(去皮,生)", "foodCategory": "水果",
     "dietFiber": 2.4, "carb": 12.0, "basis": "每100克可食部"},
    # 牛奶：两条同名同状态，但来源版本不同、数值不同
    {"foodId": 1, "foodName": "牛奶", "foodCategory": "奶类", "calcium": 104,
     "basis": "每100克可食部", "sourceVersion": "cnfood-2018"},
    {"foodId": 2, "foodName": "牛奶", "foodCategory": "奶类", "calcium": 118,
     "basis": "每100克可食部", "sourceVersion": "cnfood-2023"},
    # 无糖酸奶：括号是身份条件
    {"foodId": 77, "foodName": "酸奶(无糖)", "foodCategory": "奶类",
     "calcium": 130, "carb": 4.5, "basis": "每100克可食部"},
    # 计量口径不同的同一食物
    {"foodId": 900, "foodName": "糙米", "foodCategory": "谷物",
     "dietFiber": 3.4, "basis": "每100克可食部"},
    {"foodId": 901, "foodName": "糙米(干重)", "foodCategory": "谷物",
     "dietFiber": 3.8, "basis": "每100克干重"},
]


def search(keyword, size=8):
    """模拟目录接口：按名称子串匹配。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    return [row for row in CATALOG if keyword in row["foodName"]][:size]


def chat_json(payload):
    return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"


def chat_of(*names, reason=""):
    def _chat(_prompt):
        return chat_json([{"name": n, "reason": reason} for n in names])
    return _chat


# ---------------- 1. 生熟变体：不自动选最高值 ----------------

def test_variants_are_returned_for_choice_not_auto_picked():
    """黑豆同时匹配生、熟：返回待确认变体，foodId 为 None。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("黑豆"), search=search)
    item = result["items"][0]
    assert item["needsChoice"] is True
    assert item["foodId"] is None, "不能替用户选一条"
    assert item["nutrients"] is None, "没选定时不该给出单条营养值"
    assert [v["foodId"] for v in item["variants"]] == [338, 1108]


def test_variants_not_sorted_by_nutrient_value():
    """变体按稳定顺序排列，不能"数字大的排前面"变成隐性推荐。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("黑豆"), search=search)
    ids = [v["foodId"] for v in result["items"][0]["variants"]]
    assert ids == sorted(ids), "应按 id 稳定排序，不是按纤维值 10 > 1.6"


def test_single_variant_is_selected_directly():
    """只有一条记录时不需要选，直接给 foodId。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦"), search=search)
    item = result["items"][0]
    assert item["needsChoice"] is False
    assert item["foodId"] == 1045
    assert item["nutrients"]["膳食纤维"]["value"] == 10.0


# ---------------- 2. 计量口径不一致要提示 ----------------

def test_basis_mismatch_is_flagged():
    """同一食物的变体口径不同（每100克可食部 vs 每100克干重）→ 必须提示。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("糙米"), search=search)
    item = result["items"][0]
    assert item["needsChoice"] is True
    assert item["basisMismatch"] is True
    assert any("口径" in note for note in result["notes"])


# ---------------- 3. 同名同状态但来源冲突 ----------------

def test_same_name_different_source_is_not_value_ranked():
    """同名同状态、来源版本不同 → 展示来源，不按数值大优先。"""
    result = suggest_chart_foods("补钙", "成人", 6,
                                 chat=chat_of("牛奶"), search=search)
    item = result["items"][0]
    assert item["needsChoice"] is True, "两条记录必须都列出来"
    versions = {v["sourceVersion"] for v in item["variants"]}
    assert versions == {"cnfood-2018", "cnfood-2023"}
    # 不能因为 118 > 104 就只留一条
    assert len(item["variants"]) == 2
    assert item["foodId"] is None


def test_missing_source_is_reported():
    """没有来源版本时如实说明，不假装能追溯出处。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("黑豆"), search=search)
    assert any("来源" in note for note in result["notes"])


# ---------------- 4. 括号是身份条件 ----------------

def test_paren_conditions_are_preserved():
    """`苹果(去皮,生)` 的条件要拆出来保留，不是当注释丢掉。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("苹果"), search=search)
    item = result["items"][0]
    assert item["needsChoice"] is True
    by_id = {v["foodId"]: v for v in item["variants"]}
    assert by_id[1097]["conditions"] == ["去皮", "生"]
    assert by_id[499]["conditions"] == []


def test_sugar_free_condition_survives():
    """`酸奶(无糖)` 的"无糖"必须保留 —— 它是身份，不是修饰。"""
    result = suggest_chart_foods("补钙", "成人", 6,
                                 chat=chat_of("酸奶"), search=search)
    item = result["items"][0]
    assert item["variants"][0]["conditions"] == ["无糖"]


def test_structured_state_takes_priority_over_name():
    """有结构化字段时以字段为准，不去猜名称括号。"""
    row = {"foodId": 1, "foodName": "黑豆(生)", "foodState": "熟",
           "preparationMethod": "蒸煮"}
    assert _conditions(row) == ["熟", "蒸煮"]


def test_split_name_keeps_full_name_for_display():
    base, paren = _split_name("苹果(去皮,生)")
    assert base == "苹果"
    assert paren == "去皮,生"


# ---------------- 5. 理由里的数字必须核验 ----------------

def test_reason_with_fabricated_number_is_removed():
    """模型理由写"纤维高达 999 克" → 整条理由丢弃，输出里不出现 999。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", reason="膳食纤维高达 999 克"),
                                 search=search)
    item = result["items"][0]
    assert item["reason"] == ""
    assert item["reasonStatus"] == "numbers_rejected"
    assert item["reasonRemoved"] is True
    assert "999" not in json.dumps(result, ensure_ascii=False)
    assert any("理由" in note for note in result["notes"])


def test_reason_on_multi_variant_is_removed_not_claimed_verified():
    """多变体时理由一律不可核验 —— 不能因为"数字碰巧对得上其中一条"就说核验通过。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("黑豆", reason="膳食纤维 10 克"),
                                 search=search)
    item = result["items"][0]
    assert item["needsChoice"] is True
    assert item["reasonStatus"] == "unverifiable_multi_variant"
    assert item["reason"] == ""


def test_reason_with_verified_number_is_kept():
    """理由里的数字能对上记录 → 保留。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", reason="膳食纤维约 10 克"),
                                 search=search)
    item = result["items"][0]
    assert item["reason"] == "膳食纤维约 10 克"
    assert item["reasonRemoved"] is False
    # 数字对上了，但基准未核 —— 不能判 verified
    assert item["reasonStatus"] == "numeric_match_basis_unverified"


def test_reason_without_numbers_is_kept():
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", reason="全谷物里纤维较高的选择"),
                                 search=search)
    assert result["items"][0]["reason"] == "全谷物里纤维较高的选择"


def test_verify_reason_rejects_unit_mismatch():
    """数值对得上但单位对不上，也算核验失败。"""
    rows = [{"dietFiber": 10.0}]
    verdict = _verify_reason("纤维 10 毫克", rows, single=True)
    assert verdict["status"] == "numbers_rejected" and verdict["reason"] == ""


def test_verify_reason_rejects_wrong_nutrient():
    """说错营养素：数字对上了，但说的是另一个营养素 —— 必须拒。"""
    rows = [{"dietFiber": 10.0, "protein": 36.0}]
    verdict = _verify_reason("蛋白质 10 克", rows, single=True)
    assert verdict["status"] == "numbers_rejected"


def test_verify_reason_binds_named_nutrient():
    """点名了营养素且数值单位都对 → 记录绑定关系。"""
    rows = [{"dietFiber": 10.0, "protein": 36.0}]
    verdict = _verify_reason("膳食纤维 10 克", rows, single=True)
    assert verdict["bindings"] == [{"nutrient": "dietFiber", "value": 10.0, "unit": "g"}]
    # 基准没核 → 最多到"数值字段匹配"
    assert verdict["status"] == "numeric_match_basis_unverified"


def test_basis_unverified_blocks_full_verification():
    """同样一句话，基准核了才能判 verified。"""
    rows = [{"dietFiber": 10.0}]
    loose = _verify_reason("膳食纤维 10 克", rows, single=True, basis_verified=False)
    strict = _verify_reason("膳食纤维 10 克", rows, single=True, basis_verified=True)
    assert loose["status"] == "numeric_match_basis_unverified"
    assert strict["status"] == "verified"


def test_reason_without_numbers_or_claims_is_not_verified():
    """没数字也没定性关键词 → 系统没审过语义，不能算已验证。"""
    rows = [{"dietFiber": 10.0}]
    verdict = _verify_reason("适合做早餐搭配", rows, single=True, basis_verified=True)
    assert verdict["status"] == "no_semantic_review"


def test_verify_reason_rejects_ambiguous_number():
    """没点名营养素、又有多个字段都能对上同一数值 → 无法确定，拒。"""
    rows = [{"dietFiber": 10.0, "protein": 10.0}]
    verdict = _verify_reason("含有 10 克", rows, single=True)
    assert verdict["status"] == "numbers_rejected"


def test_qualitative_claim_is_flagged_not_verified():
    """"高纤维"这种定性判断需要独立依据，不能因为数字对得上就算支持。

    状态只报**最严重的那一条**（这里是基准未核），定性判断单独列在
    `qualitative` 里 —— 不能因为状态显示"数值匹配"就把定性结论当成被支持。
    """
    rows = [{"dietFiber": 10.0}]
    verdict = _verify_reason("高纤维，膳食纤维 10 克", rows, single=True)
    assert verdict["status"] == "numeric_match_basis_unverified"
    assert "高纤维" in verdict["qualitative"]
    assert verdict["reason"] != ""   # 理由保留，但标记为未核验

    # 基准核了以后，定性判断仍是拦路的那一条
    strict = _verify_reason("高纤维，膳食纤维 10 克", rows, single=True, basis_verified=True)
    assert strict["status"] == "qualitative_unverified"
    assert "高纤维" in strict["qualitative"]


def test_multi_variant_reason_is_unverifiable():
    """多变体还没选，理由里的数字属于哪条记录都不确定 → 不可核验。"""
    rows = [{"foodId": 1, "dietFiber": 1.6}, {"foodId": 2, "dietFiber": 10.0}]
    verdict = _verify_reason("膳食纤维 10 克", rows, single=False)
    assert verdict["status"] == "unverifiable_multi_variant"
    assert verdict["reason"] == ""


# ---------------- 标为未审核 ≠ 可以展示 ----------------

def test_variant_dependent_reason_is_parked_not_shown():
    """"优质蛋白"会随变体变化，即使标未审核也不能当正文展示。

    反例：多变体未选 + 理由依赖变体 → 必须转 pendingReason，reason 为空。
    """
    rows = [{"foodId": 21, "foodName": "鸡蛋", "protein": 13},
            {"foodId": 1054, "foodName": "鸡蛋(生)", "protein": 12}]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("早餐搭配", "成人", 8,
                                 chat=chat_of("鸡蛋", reason="优质蛋白来源，做法快"),
                                 search=only)
    item = result["items"][0]
    assert item["needsChoice"] is True
    assert item["reasonStatus"] == "pending_variant_selection"
    assert item["reason"] == "", "依赖变体的判断不能当正文展示"
    assert item["pendingReason"] == "优质蛋白来源，做法快"
    assert item["reasonRemoved"] is True


def test_variant_independent_reason_is_kept():
    """"杂豆类代表"对哪条记录都成立，可以留着。"""
    rows = [{"foodId": 401, "foodName": "红豆"},
            {"foodId": 402, "foodName": "红豆(生)"}]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("早餐搭配", "成人", 8,
                                 chat=chat_of("红豆", reason="杂豆类代表，煮粥常用"),
                                 search=only)
    item = result["items"][0]
    assert item["needsChoice"] is True
    assert item["reason"] == "杂豆类代表，煮粥常用"
    assert item["reasonStatus"] == "no_semantic_review"
    assert item["pendingReason"] == ""


def test_nutrient_name_alone_makes_reason_variant_dependent():
    """只要点名了营养素（如"补钙"），就算依赖变体，即使没有数字。"""
    # 同基础名"牛奶"的两条记录才算变体（脱脂牛奶是另一个基础名）
    rows = [{"foodId": 1, "foodName": "牛奶", "calcium": 104},
            {"foodId": 1111, "foodName": "牛奶(脱脂)", "calcium": 125}]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("早餐搭配", "成人", 8,
                                 chat=chat_of("牛奶", reason="补钙，搭配主食方便"),
                                 search=only)
    item = result["items"][0]
    assert item["reasonStatus"] == "pending_variant_selection"
    assert item["reason"] == ""


# ---------------- 口径三态：信息不足 ≠ 一致 ----------------

def test_unknown_basis_is_insufficient_not_consistent():
    """口径复核状态为空时是"信息不足"，不能当成"一致"。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("黑豆"), search=search)
    comparison = result["items"][0]["comparison"]
    assert comparison["status"] == "insufficient"
    assert any("无法确认" in note for note in result["notes"])


def test_same_basis_but_unreviewed_is_still_insufficient():
    """两条口径都写着"每100克可食部"，但都没复核 → 仍然是信息不足。"""
    rows = [
        {"foodId": 1, "foodName": "牛奶", "calcium": 104, "basis": "每100克可食部",
         "basisReviewStatus": None},
        {"foodId": 2, "foodName": "牛奶(脱脂)", "calcium": 110, "basis": "每100克可食部",
         "basisReviewStatus": None},
    ]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("补钙", "成人", 6, chat=chat_of("牛奶"), search=only)
    assert result["items"][0]["comparison"]["status"] == "insufficient"


def test_reviewed_same_basis_is_verified():
    """口径相同且都复核过 → 才算"已核一致"。"""
    rows = [
        {"foodId": 1, "foodName": "牛奶", "calcium": 104, "basis": "每100克可食部",
         "basisReviewStatus": "approved"},
        {"foodId": 2, "foodName": "牛奶(脱脂)", "calcium": 110, "basis": "每100克可食部",
         "basisReviewStatus": "approved"},
    ]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("补钙", "成人", 6, chat=chat_of("牛奶"), search=only)
    assert result["items"][0]["comparison"]["status"] == "verified_same"


def test_missing_nutrient_is_listed_not_zero():
    """缺失营养素要如实列为缺失，不能当成 0 参与比较。"""
    rows = [{"foodId": 383, "foodName": "西兰花", "calorie": 27, "dietFiber": None}]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("膳食纤维", "成人", 6, chat=chat_of("西兰花"), search=only)
    variant = result["items"][0]["variants"][0]
    assert "膳食纤维" in variant["missingNutrients"]
    assert "膳食纤维" not in variant["nutrients"]
    assert any("缺失不等于 0" in note for note in result["notes"])


# ---------------- 歧义与检索窗口 ----------------

def test_ambiguous_contains_is_not_guessed():
    """并列候选时不许猜。

    "芝麻"在库里只有 芝麻油/芝麻籽/芝麻酱 —— 挑第一个等于把"芝麻"当成"芝麻油"。
    """
    rows = [
        {"foodId": 568, "foodName": "芝麻油", "foodCategory": "油脂类"},
        {"foodId": 779, "foodName": "芝麻籽(均值)", "foodCategory": "油脂类"},
        {"foodId": 780, "foodName": "芝麻酱(均值)", "foodCategory": "调味品"},
    ]

    def only(_keyword, _size=8):
        return rows

    result = suggest_chart_foods("补钙", "成人", 6, chat=chat_of("芝麻"), search=only)
    assert result["items"] == []
    assert len(result["ambiguous"]) == 1
    assert result["ambiguous"][0]["name"] == "芝麻"
    # 候选按字典序稳定排列（顺序不重要，重要的是三个都在、且没被挑一个）
    assert sorted(result["ambiguous"][0]["candidates"]) == sorted(["芝麻油", "芝麻籽", "芝麻酱"])
    assert any("不替你选" in note for note in result["notes"])


def test_search_window_keeps_all_variants():
    """检索窗口必须够大：15 个"苹果X"不能把 苹果(均值)/苹果(去皮,生) 挤掉。"""
    rows = [{"foodId": 692 + i, "foodName": f"某品种{i}苹果", "foodCategory": "水果"}
            for i in range(12)]
    rows.insert(0, {"foodId": 499, "foodName": "苹果", "foodCategory": "水果", "dietFiber": 1.9})
    rows.append({"foodId": 732, "foodName": "苹果(均值)", "foodCategory": "水果"})
    rows.append({"foodId": 1097, "foodName": "苹果(去皮,生)", "foodCategory": "水果"})

    def only(_keyword, size=64):
        return rows[:size]

    result = suggest_chart_foods("膳食纤维", "成人", 6, chat=chat_of("苹果"), search=only)
    item = result["items"][0]
    assert [v["foodId"] for v in item["variants"]] == [499, 732, 1097]


# ---------------- 6. 不宣称个性化 ----------------

def test_does_not_claim_personalization():
    """推荐入口没接入过敏/病史限制，就不能声称是个性化推荐。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦"), search=search)
    text = json.dumps(result, ensure_ascii=False)
    assert "个性化" not in text
    assert "personalized" not in text
    assert "allergy" not in text


# ---------------- 其它既有约束 ----------------

def test_model_numbers_are_never_used():
    """模型说数值也不采纳：营养数据只能来自记录。"""
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", reason="纤维 999 克"),
                                 search=search)
    assert result["items"][0]["nutrients"]["膳食纤维"]["value"] == 10.0


def test_unmatched_names_are_reported_not_guessed():
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", "藜麦"), search=search)
    assert [i["foodName"] for i in result["items"]] == ["燕麦片(干生纯燕麦)"]
    assert result["unmatched"] == ["藜麦"]


def test_non_json_output_falls_back_to_rules():
    def chat(_prompt):
        return "我觉得燕麦不错，你可以试试。"

    result = suggest_chart_foods("膳食纤维", "成人", 6, chat=chat, search=search)
    assert result["execution"]["mode"] == "rule_fallback"
    assert result["execution"]["reason_code"] == "MODEL_UNAVAILABLE"


def test_catalog_failure_is_reported_not_crashed():
    def boom(_keyword, _size=8):
        raise ConnectionError("食物库连不上")

    result = suggest_chart_foods("膳食纤维", "成人", 6, chat=chat_of("燕麦"), search=boom)
    assert result["items"] == []
    assert result["execution"]["reason_code"] == "CATALOG_UNAVAILABLE"


def test_limit_is_clamped():
    result = suggest_chart_foods("膳食纤维", "成人", 99, chat=chat_of("燕麦"), search=search)
    assert len(result["items"]) <= 12


def test_duplicate_names_do_not_duplicate_items():
    result = suggest_chart_foods("膳食纤维", "成人", 6,
                                 chat=chat_of("燕麦", "燕麦 "), search=search)
    assert len(result["items"]) == 1
