# -*- coding: utf-8 -*-
"""膳食/菜谱人群营养提示补齐（services.nutrition_tips）的回归测试。

与 ``test_safety_precautions.py`` 同一套纪律：缺什么补什么、已有的不重复、
异常输入安全跳过、总量有上限。
"""

from services.nutrition_tips import ensure_nutrition_tips


class TestEnsureNutritionTips:

    def test_hypertension_diet_gets_salt_limit(self):
        out = ensure_nutrition_tips({"tips": []}, "diet_plan", "高血压", [])
        text = " ".join(out)
        assert "5g" in text
        assert "钾" in text

    def test_pregnancy_diet_covers_folate_iron_dha_calcium(self):
        out = ensure_nutrition_tips({"tips": []}, "diet_plan", "孕妇", [])
        text = " ".join(out)
        for kw in ("叶酸", "铁", "DHA", "钙"):
            assert kw in text, f"孕期膳食缺 {kw}"

    def test_diabetes_food_gets_gi_and_order(self):
        out = ensure_nutrition_tips({"tips": []}, "food_recommend", "糖尿病", [])
        text = " ".join(out)
        for kw in ("低GI", "两餐之间", "粗粮", "进食顺序"):
            assert kw in text, f"糖尿病菜谱缺 {kw}"

    def test_existing_keywords_not_duplicated(self):
        out = ensure_nutrition_tips({"tips": ["每天食盐不超过 5g"]}, "diet_plan", "高血压", [])
        text = " ".join(out)
        assert text.count("5g") == 1

    def test_idempotent(self):
        parsed = {"tips": ["多喝水"]}
        first = ensure_nutrition_tips(parsed, "diet_plan", "老年人", [])
        second = ensure_nutrition_tips(parsed, "diet_plan", "老年人", [])
        assert first == second

    def test_chronic_disease_triggers_without_crowd(self):
        out = ensure_nutrition_tips({"tips": []}, "diet_plan", "普通成人", ["糖尿病"])
        assert any("低GI" in t for t in out)

    def test_unknown_crowd_is_noop(self):
        parsed = {"tips": ["按时吃饭"]}
        assert ensure_nutrition_tips(parsed, "diet_plan", "外星人", []) == ["按时吃饭"]

    def test_non_dict_is_safe(self):
        assert ensure_nutrition_tips(None, "diet_plan", "高血压", []) == []
        assert ensure_nutrition_tips("文本", "diet_plan", "高血压", []) == []

    def test_unknown_func_type_is_noop(self):
        parsed = {"tips": ["x"]}
        assert ensure_nutrition_tips(parsed, "qa", "高血压", []) == ["x"]

    def test_model_tips_are_preserved_and_additions_bounded(self):
        # max_items 是「新增上限」而非总条数：模型原有提示一律保留
        originals = [f"已有{i}" for i in range(7)]
        parsed = {"tips": list(originals)}
        out = ensure_nutrition_tips(parsed, "diet_plan", "高血压", ["糖尿病"], max_items=8)
        assert out[:7] == originals, "模型原有提示不能被挤掉"
        assert len(out) > len(originals), "仍应补进关键要点"
        assert len(out) - len(originals) <= 8

    def test_string_tips_input(self):
        parsed = {"tips": "清淡饮食"}
        out = ensure_nutrition_tips(parsed, "food_recommend", "孕妇", [])
        assert out[0] == "清淡饮食"
        assert any("叶酸" in t or "红肉" in t for t in out)
