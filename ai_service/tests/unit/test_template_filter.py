# -*- coding: utf-8 -*-
"""空壳模板过滤的回归测试。

背景（2026-10-19 实测）：知识库 1431 条模板里，抽样 130 条有 21% 只有标题、
没有正文（``【标题】问答模板｜老年人｜BMI正常｜均衡饮食｜`` 后面是空的）。
空模板比没有模板更糟 —— 模型会照着标题复读，并自行编正文。
"""

from services.mode_router import ModeRouter, _template_body_len

SHELL = "【标题】问答模板｜老年人｜BMI正常｜均衡饮食｜\n【用户问题】\n\n【专业回答】\n"
REAL = ("【标题】问答模板｜老年人｜均衡饮食｜\n【专业回答】\n"
        "早餐：燕麦 50g、鸡蛋 1 个、牛奶 250ml；午餐：糙米饭 100g、清蒸鲈鱼 100g、"
        "炒菠菜 150g；晚餐：小米粥、豆腐、凉拌黄瓜。全天食盐不超过 5g。")


class _FakeRetriever:
    def __init__(self, items):
        self._items = items

    def count(self):
        return len(self._items)

    def search(self, query, top_k=5, target_crowd=None, collections=None):
        return list(self._items)


class TestTemplateBodyLen:

    def test_shell_has_no_body(self):
        assert _template_body_len(SHELL) < 20

    def test_real_template_has_body(self):
        assert _template_body_len(REAL) >= 20

    def test_none_is_zero(self):
        assert _template_body_len(None) == 0


class TestRetrieveTemplateFiltersShells:

    def _router(self, items):
        r = ModeRouter()
        r._retriever = _FakeRetriever(items)
        return r

    def test_shell_is_treated_as_no_match(self):
        r = self._router([{"content": SHELL, "similarity": 0.99,
                           "metadata": {"crowd": "老年人"}}])
        text, skip_llm, info = r._retrieve_template(
            "diet_plan", user_profile={"crowd_type": "老年人"}, goal="均衡饮食")
        assert text == "", "空壳模板不应被当作命中"
        assert skip_llm is False
        assert info["matched"] is False

    def test_real_template_still_matches(self):
        r = self._router([{"content": REAL, "similarity": 0.99,
                           "metadata": {"crowd": "老年人"}}])
        text, skip_llm, info = r._retrieve_template(
            "diet_plan", user_profile={"crowd_type": "老年人"}, goal="均衡饮食")
        assert "燕麦" in text
        assert info["matched"] is True

    def test_shell_does_not_block_real_template(self):
        r = self._router([
            {"content": SHELL, "similarity": 0.99, "metadata": {"crowd": "老年人"}},
            {"content": REAL, "similarity": 0.80, "metadata": {"crowd": "老年人"}},
        ])
        text, _, info = r._retrieve_template(
            "diet_plan", user_profile={"crowd_type": "老年人"}, goal="均衡饮食")
        assert "燕麦" in text, "空壳被过滤后，次优的真实模板仍应可用"
        assert info["filtered"] == 1
