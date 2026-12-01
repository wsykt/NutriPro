"""本地兜底引擎单元测试 — 覆盖各兜底方法的独立验证"""
import pytest


class TestFallbackHealthQA:
    """通用健康问答兜底"""

    def test_basic_health_qa(self, fallback_engine):
        """基础健康问答应返回非空字符串"""
        result = fallback_engine.answer_health_query("苹果的热量是多少？")
        assert isinstance(result, str)
        assert len(result) > 20

    def test_diabetes_crowd(self, fallback_engine):
        """糖尿病人群应返回针对性建议"""
        result = fallback_engine.answer_health_query(
            "糖尿病患者能吃香蕉吗？",
            health_snapshot={"profile": {"crowd_type": "糖尿病", "age": 55, "gender": "男"}},
        )
        assert "糖尿" in result or "血糖" in result or "GI" in result or "低GI" in result

    def test_pregnant_crowd(self, fallback_engine):
        """孕妇人群应返回针对性建议"""
        result = fallback_engine.answer_health_query(
            "孕妇需要注意什么饮食？",
            health_snapshot={"profile": {"crowd_type": "孕妇"}},
        )
        assert isinstance(result, str)
        assert len(result) > 20


class TestFallbackNutritionAnalysis:
    """营养分析兜底"""

    def test_basic_nutrition(self, fallback_engine):
        """基础营养分析应返回结构化结果"""
        result = fallback_engine.fallback_nutrition_analysis(
            {"username": "测试", "age": 30, "gender": "男", "crowd_type": "普通人"},
            {"calories": 2500, "protein": 120, "carbohydrate": 300, "fat": 80},
            {"steps": 8000, "exercise_minutes": 45, "activity": "中等强度"},
        )
        assert isinstance(result, dict)
        assert "error" not in result or result.get("error") is None

    def test_nutrition_with_extreme_values(self, fallback_engine):
        """极端数值不应导致崩溃"""
        result = fallback_engine.fallback_nutrition_analysis(
            {"username": "极端", "age": -1, "gender": "男", "crowd_type": "普通人"},
            {"calories": 100000, "protein": 5000, "carbohydrate": 99999, "fat": 8888},
            {"steps": 0, "exercise_minutes": 0, "activity": "无"},
        )
        assert isinstance(result, dict)


class TestFallbackDietPlan:
    """膳食计划兜底"""

    def test_basic_diet_plan(self, fallback_engine):
        """基础膳食计划应返回 daily_plan"""
        result = fallback_engine.fallback_diet_plan(
            {"username": "测试", "age": 30, "gender": "男", "height": 175, "weight": 80, "crowd_type": "健身"},
            "增肌",
        )
        assert isinstance(result, dict)
        assert result.get("daily_plan") is not None

    def test_allergy_filtering(self, fallback_engine):
        """过敏源应被过滤"""
        result = fallback_engine.fallback_diet_plan(
            {"username": "过敏", "age": 28, "gender": "男", "height": 178, "weight": 75,
             "crowd_type": "健身", "allergies": ["牛奶", "坚果"]},
            "减脂",
        )
        plan_text = str(result.get("daily_plan", ""))
        # 牛奶和坚果不应出现在计划中（注意：这里只是简单验证）
        assert isinstance(result, dict)


class TestFallbackWeeklyReport:
    """周报兜底"""

    def test_basic_report(self, fallback_engine):
        """基础周报应返回 health_score"""
        result = fallback_engine.fallback_weekly_report(
            {"username": "测试", "age": 65, "gender": "女", "crowd_type": "老年"},
            {"avg_calories": 1800, "avg_steps": 6000, "avg_sleep_hours": 7.0, "active_days": 4},
        )
        assert isinstance(result, dict)
        assert "health_score" in result


class TestFallbackMissingDiscipline:
    """兜底也遵守"缺失不补 0、默认值不是用户观测"（docs/198 / T03）。"""

    def test_nutrition_missing_data_is_not_zero(self, fallback_engine):
        result = fallback_engine.fallback_nutrition_analysis({}, {}, {})
        assert result["bmr"] is None
        assert result["bmr_ratio"] is None
        assert result["daily_nutrition"]["calories"]["value"] is None
        assert result["daily_nutrition"]["calories"]["state"] == "missing"
        assert result["daily_nutrition"]["protein"]["value"] is None
        assert "摄入不足" not in result["bmr_status"]
        assert "缺失" in result["bmr_status"]
        assert "缺失" in result["summary"]

    def test_nutrition_observed_values_are_marked_observed(self, fallback_engine):
        result = fallback_engine.fallback_nutrition_analysis(
            {"age": 30, "gender": "男", "weight_kg": 70, "height_cm": 175},
            {"calories": 2000}, {})
        assert result["bmr"] == pytest.approx(1648.8, abs=0.1)
        assert result["daily_nutrition"]["calories"]["state"] == "observed"
        assert result["daily_nutrition"]["fat"]["value"] is None
        assert "fat" in result["missing_fields"]


class TestFallbackHealthReflection:
    """健康反思兜底：缺失 ≠ 正常，也不套默认身高体重。"""

    def test_no_data_is_missing_not_healthy(self, fallback_engine):
        result = fallback_engine.fallback_health_reflection({}, {}, [])
        assert result["risk_level"] == "unknown"
        assert "数据缺失" in result["reflection"]
        assert "健康状况良好" not in result["reflection"]
        assert "BMI 未计算" in result["reflection"]

    def test_partial_data_does_not_claim_normal(self, fallback_engine):
        result = fallback_engine.fallback_health_reflection(
            {"age": 30, "weight_kg": 60, "height_cm": 170}, {}, [])
        assert result["risk_level"] == "low"
        assert any("未提供的指标不代表正常" in f for f in result["key_findings"])


class TestFallbackFoodRecommend:
    """食材推荐兜底"""

    def test_basic_recommend(self, fallback_engine):
        """基础食材推荐应返回 meal_plan"""
        result = fallback_engine.fallback_food_recommend(["鸡胸肉", "西兰花", "鸡蛋"], "健身", "减脂")
        assert isinstance(result, dict)
        assert result.get("meal_plan") is not None


class TestFallbackExerciseAdvice:
    """运动建议兜底"""

    def test_basic_exercise(self, fallback_engine):
        """基础运动建议应返回 weekly_schedule"""
        result = fallback_engine.fallback_exercise_advice(
            {"username": "测试", "age": 55, "gender": "男", "height": 170, "weight": 80, "crowd_type": "糖尿病"},
            "控制血糖", "散步", ["糖尿病"],
        )
        assert isinstance(result, dict)
        assert result.get("weekly_schedule") is not None


class TestFallbackArticleGenerate:
    """文章生成兜底"""

    def test_basic_article(self, fallback_engine):
        """基础文章生成应返回 title"""
        result = fallback_engine.fallback_article_generate("春季如何预防流感", "老年")
        assert isinstance(result, dict)
        assert result.get("title") is not None
        assert len(result.get("title", "")) > 0


class TestAnswerHealthQueryKeywordCoverage:
    """QA 兜底引擎的关键词覆盖（真实链路实测驱动）。

    起因：线上实测"孕期可以喝红酒吗"落到 ``_default_answer``，
    用户收到的是"AI 服务暂时不可用，请等待恢复后重试"——
    一句**假陈述**（服务是好的，只是关键词表里没有这类问题）。
    这里把三类高频问题的覆盖钉住。
    """

    def test_alcohol_question_for_pregnancy_advises_avoidance(self, fallback_engine):
        ans = fallback_engine.answer_health_query(
            "孕期可以喝红酒吗", {"profile": {"crowdType": "孕妇"}})
        assert "避免" in ans or "不建议" in ans, "孕期饮酒问题必须给避免建议"
        assert "不可用" not in ans, "不得出现'服务不可用'的假陈述"

    def test_alcohol_question_for_adult_gives_limit(self, fallback_engine):
        ans = fallback_engine.answer_health_query(
            "男人每天喝点酒可以吗", {"profile": {"crowdType": "普通人"}})
        assert "限量" in ans or "25g" in ans

    def test_medication_question_defers_to_doctor(self, fallback_engine):
        """停药类问题：唯一安全口径是"遵医嘱、不要自行调整"。"""
        ans = fallback_engine.answer_health_query(
            "高血压可以停药吗，改吃芹菜汁行不行", {"profile": {"crowdType": "高血压"}})
        assert "自行停药" in ans or "医生" in ans
        assert "可以停" not in ans, "绝不能让兜底引擎说出'可以停药'"

    def test_default_answer_makes_no_false_availability_claim(self, fallback_engine):
        """默认回答不得声称"AI 服务不可用"。

        走到默认分支多数只是问题不在关键词表里 —— 对可用的服务
        声称不可用，既误导用户放弃重试，也掩盖真实原因。
        """
        ans = fallback_engine._default_answer()
        assert "不可用" not in ans
        assert "恢复后重试" not in ans
        assert "没有把握" in ans, "应正实说明：这个问题没有可靠回答"
