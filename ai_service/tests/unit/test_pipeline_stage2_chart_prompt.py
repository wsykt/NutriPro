# -*- coding: utf-8 -*-
"""Stage 1 / Stage 2 提示词的图表规则回归测试。

两阶段均须包含共享图表规则；有证据才画图，无数据允许零图。
历史上曾强制三图，现改为验证真实请求不含凑图或猜比例指令。
"""
import pipeline_v32


def _run_stage1(monkeypatch):
    captured = {}

    def fake_call_ollama(prompt, system, model_name, tracker, label,
                         temp=0.3, max_tokens=1200):
        captured["prompt"] = prompt
        captured["system"] = system
        return "【#META#】\n标题：x"

    monkeypatch.setattr(pipeline_v32, "call_ollama", fake_call_ollama)
    tracker = {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
               "local_total": 0, "cloud_total": 0}
    pipeline_v32.stage1_build_framework([], "老年人", "测试主题", True,
                                        "qwen2.5-7b-local", tracker)
    return captured


def _run_stage2(monkeypatch):
    captured = {}

    def fake_call_cloud(prompt, system, tracker, label, temp=0.7, max_tokens=3000):
        captured["prompt"] = prompt
        captured["system"] = system
        captured["max_tokens"] = max_tokens
        return "【#META#】\n标题：x"

    monkeypatch.setattr(pipeline_v32, "call_cloud", fake_call_cloud)
    tracker = {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
               "local_total": 0, "cloud_total": 0}
    pipeline_v32.stage2_expand("【#META#】\n标题：x", [], "老年人", "测试主题", tracker)
    return captured


class TestStage1ChartRequirement:
    """Stage 1（本地7B）：【生成要求】里必须包含证据与图表位置约束"""

    def test_requirements_list_chart_placement(self, monkeypatch):
        cap = _run_stage1(monkeypatch)
        assert "图表" in cap["prompt"], "Stage 1 提示词缺少图表硬要求"
        # 保留板块归属，移除固定数量要求
        assert "【#DEEP_PLUS_BEGIN#】" in cap["prompt"]
        assert "【#DEBATE_ZONE_BEGIN#】" in cap["prompt"]

    def test_prompt_contains_basis_rules(self, monkeypatch):
        cap = _run_stage1(monkeypatch)
        assert "basis" in cap["prompt"], "Stage 1 提示词缺少图表口径（basis）规则"


class TestStage2ChartRules:
    """Stage 2（DeepSeek）：共享规则 + 无数据允许零图"""

    def test_prompt_contains_chart_rules(self, monkeypatch):
        cap = _run_stage2(monkeypatch)
        assert "chart" in cap["prompt"], "Stage 2 提示词没有纳入图表规则"
        assert "basis" in cap["prompt"], "Stage 2 提示词缺少口径（basis）规则"

    def test_prompt_requires_verified_data(self, monkeypatch):
        cap = _run_stage2(monkeypatch)
        assert "允许0张" in cap["prompt"]
        assert "不足3张" not in cap["prompt"]
        # 初稿不能证明图表来源，要求逐一核对后删除无依据图
        assert "无依据的删除，有依据的保留" in cap["prompt"]

    def test_system_prompt_preserves_existing_charts(self, monkeypatch):
        cap = _run_stage2(monkeypatch)
        assert "chart" in cap["system"], "Stage 2 系统提示没有要求保留已有图表"

    def test_max_tokens_leaves_room_for_charts(self, monkeypatch):
        cap = _run_stage2(monkeypatch)
        assert cap["max_tokens"] >= 4000, "Stage 2 max_tokens 需为完整母稿留出空间"

    def test_prompt_fixes_numbering_conflict(self, monkeypatch):
        """2026-10-23 实证：本地 7B 在 DEEP_PLUS 用一级编号与共识区冲突，
        Stage 2 继承导致 structure_errors——外扩提示词必须含编号规范。"""
        cap = _run_stage2(monkeypatch)
        assert "编号规范" in cap["prompt"]
        assert "（一）（二）" in cap["prompt"]

    def test_chart_rule_requires_two_rows(self, monkeypatch):
        """2026-11-13 实测：模型给出单行 range 图，前端解析不了退化成代码块。
        共享图表规则必须写清"至少 2 行"，否则闸门只能事后拦。"""
        cap = _run_stage2(monkeypatch)
        assert "至少 2 行数据" in cap["prompt"]

    def test_citation_numbers_are_bounded_by_web_material_count(self, monkeypatch):
        """2026-11-13 实测：只有 2 篇联网文献，正文却引用 [6]，gate5 判缺引用。
        提示词必须给出可用编号区间；本地来源与联网素材共用同一序列。"""
        sources = [
            {"pmid": "28642676", "title": "Protein and exercise",
             "content": "Position stand on protein intake for exercising adults. " * 4},
            {"pmid": "28698222", "title": "Protein supplementation meta-analysis",
             "content": "Meta-regression of resistance training gains in healthy adults. " * 4},
        ]
        local = [{"document_id": "pdf__local__1", "card_id": "本地标准", "title": "蛋白质质量评价",
                  "source_file": "蛋白质质量评价.pdf", "page": "3",
                  "locator": "local-pdf:蛋白质质量评价.pdf#p3",
                  "allowed_usages": ["public_citation"],
                  "content": "PDCAAS 以氨基酸评分为基础，经真消化率校正后用于评价食物蛋白质质量，"
                             "并以 1.00 为参考蛋白上限。当氨基酸评分高于 100 时按 100 计，"
                             "因此该指标的最大值为 1.00；本片段只说明计算方法与上限，"
                             "不提供任何具体食物的推荐摄入量，也不能替代个体化营养建议。"}]
        captured = {}

        def fake_call_cloud(prompt, system, tracker, label, temp=0.7, max_tokens=3000):
            captured["prompt"] = prompt
            return "【#META#】\n标题：x"

        monkeypatch.setattr(pipeline_v32, "call_cloud", fake_call_cloud)
        tracker = {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
                   "local_total": 0, "cloud_total": 0}
        slots = pipeline_v32.build_citation_slots(sources, local)
        pipeline_v32.stage2_expand("【#META#】\n标题：x", sources, "老年人", "测试主题", tracker,
                                  citation_slots=slots)
        assert "引用编号契约" in captured["prompt"]
        assert "[1]–[3]" in captured["prompt"]
        assert "[3] LOCAL:pdf__local__1（本地官方来源）" in captured["prompt"]
        assert "同一编号序列" in captured["prompt"]
