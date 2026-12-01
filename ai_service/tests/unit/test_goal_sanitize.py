# -*- coding: utf-8 -*-
"""人群 × 目标冲突消解的回归测试。

背景（2026-10-19 实测）：问「孕中期的一日食谱怎么安排？」时，能力判定把目标抽成
「减肥」，产出「一日膳食方案（减肥）」，被护栏按孕妇禁忌整段拦截。
护栏是对的，错在上游 —— 本模块负责在目标进入能力调用前把它改回安全目标。
"""

from agent.dispatcher import goal_grounded_in_message, sanitize_goal_for_crowd


class TestSanitizeGoalForCrowd:

    def test_pregnant_with_weight_loss_goal_is_rewritten(self):
        assert sanitize_goal_for_crowd("减肥", "孕妇") == "孕期均衡营养"
        assert sanitize_goal_for_crowd("减脂", "孕中期") == "孕期均衡营养"
        assert sanitize_goal_for_crowd("节食瘦身", "孕期") == "孕期均衡营养"

    def test_teen_with_weight_loss_goal_is_rewritten(self):
        assert sanitize_goal_for_crowd("减肥", "青少年") == "支持生长发育的均衡营养"
        assert sanitize_goal_for_crowd("减脂", "学生") == "支持生长发育的均衡营养"

    def test_pregnant_with_safe_goal_untouched(self):
        assert sanitize_goal_for_crowd("孕期均衡营养", "孕妇") == "孕期均衡营养"
        assert sanitize_goal_for_crowd("补钙", "孕妇") == "补钙"

    def test_fitness_weight_loss_is_legal(self):
        # 健身人群减脂是合法需求，绝不能被改写
        assert sanitize_goal_for_crowd("减脂", "健身人群") == "减脂"

    def test_normal_adult_untouched(self):
        assert sanitize_goal_for_crowd("减脂", "普通成人") == "减脂"

    def test_empty_inputs(self):
        assert sanitize_goal_for_crowd("", "孕妇") == ""
        assert sanitize_goal_for_crowd("减肥", "") == "减肥"


class TestGoalGroundedInMessage:
    """目标必须在用户原话里有依据，否则模型会"编目标"。"""

    def test_invented_weight_loss_is_not_grounded(self):
        assert goal_grounded_in_message("减肥", "老年人应该吃什么？") is False

    def test_user_asked_for_weight_loss_is_grounded(self):
        assert goal_grounded_in_message("减肥", "我想减肥，怎么吃") is True
        assert goal_grounded_in_message("减脂", "帮我出一份减脂餐") is True

    def test_blood_sugar_goal_grounded_by_synonym(self):
        # 目标文案是"控制血糖的降糖饮食"，原话只说"控糖" —— 同组关键词命中即可
        assert goal_grounded_in_message("控制血糖的降糖饮食", "帮我出一份控糖午餐") is True

    def test_unrelated_goal_without_keywords_is_trusted(self):
        # 不含任何目标关键词（如"孕期均衡营养"）时不判，交给人群冲突规则
        assert goal_grounded_in_message("孕期均衡营养", "孕中期吃什么") is True

    def test_empty_goal_is_grounded(self):
        assert goal_grounded_in_message("", "随便问问") is True
