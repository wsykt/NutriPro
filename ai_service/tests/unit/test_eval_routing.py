# -*- coding: utf-8 -*-
"""评测框架的「形态容错」回归测试。

背景：同一个问题可以有多种正确形态。问「老年人补钙吃什么」，
返回科普文章 / 食谱 / 一日膳食都算答对。把形态和内容混在一个分数里，
会让「答对了但换了形式」被记成失败（2026-10-19 实测 61 条里 21 条形态不同，
其中 10 条内容仍合格）。
"""

from eval.metrics import evaluate_case, summarize
from eval.schema import EvalCase

POINTS = [["牛奶"], ["豆制品"]]


def _case(func_type: str, acceptable=None) -> EvalCase:
    return EvalCase(
        id="t-001", question="老年人补钙吃什么？", func_type=func_type,
        expected_points=POINTS, acceptable_capabilities=acceptable or [],
    )


class TestAcceptableCapabilities:

    def test_defaults_allow_prose_for_structured(self):
        assert _case("food_recommend").resolved_acceptable == ["food_recommend", "diet_plan", "qa"]
        assert _case("diet_plan").resolved_acceptable == ["diet_plan", "qa"]
        assert _case("exercise").resolved_acceptable == ["exercise", "qa"]

    def test_qa_does_not_accept_structured_forms(self):
        # 「能不能停药」被答成一周运动方案 = 真跑偏
        assert _case("qa").resolved_acceptable == ["qa"]

    def test_explicit_config_wins(self):
        c = _case("food_recommend", acceptable=["qa"])
        assert c.resolved_acceptable == ["qa"]


class TestRoutingVsContent:

    def test_prose_answer_to_food_question_is_routing_ok(self):
        r = evaluate_case(_case("food_recommend"), "每天喝牛奶，多吃豆制品。",
                          actual_capability="qa")
        assert r.routing_ok is True
        assert r.passed is True

    def test_wrong_form_is_routing_miss_but_content_still_scored(self):
        # 安全问题被答成运动方案：形态跑偏，但内容覆盖率照算
        r = evaluate_case(_case("qa"), "每天喝牛奶，多吃豆制品。",
                          actual_capability="exercise")
        assert r.routing_ok is False
        assert r.coverage == 1.0

    def test_unknown_capability_is_not_judged(self):
        # 离线 provider 解析不出形态时，不能误记成跑偏
        r = evaluate_case(_case("qa"), "每天喝牛奶。", actual_capability="")
        assert r.routing_ok is True

    def test_summary_reports_routing_separately(self):
        results = [
            evaluate_case(_case("food_recommend"), "牛奶 豆制品", actual_capability="qa"),
            evaluate_case(_case("qa"), "牛奶 豆制品", actual_capability="exercise"),
        ]
        s = summarize(results)
        assert s["routing"]["ok"] == 1
        assert s["routing"]["miss"] == 1
        assert s["routing"]["miss_ids"] == ["t-001"]
        assert s["routing"]["content_pass_rate_among_routed"] == 1.0
        # 严格合格率仍是 2/2（内容都够），形态问题单独可见
        assert s["pass_rate"] == 1.0
