import pipeline_v32 as pipeline
from services.article_evidence import unsupported_percentages
from services.chart_lint import lint_spec


def test_time_chart_cannot_masquerade_as_per_serving():
    errors, _ = lint_spec({'type': 'range', 'title': '时间窗', 'source': '说明',
                          'unit': '小时', 'basis': '每份',
                          'rows': [{'label': 'A', 'value': 0, 'max': 1},
                                   {'label': 'B', 'value': 0, 'max': 4}]})
    assert any('时间单位' in error for error in errors)


def test_daily_exercise_minutes_are_a_valid_daily_basis():
    errors, _ = lint_spec({'type': 'bar', 'title': '每日运动时长', 'source': '审核记录',
                          'unit': '分钟', 'basis': '每日',
                          'rows': [{'label': 'A', 'value': 20}, {'label': 'B', 'value': 30}]})
    assert not any('时间单位' in error for error in errors)


def test_invented_statistics_are_not_grounded_by_the_draft():
    assert unsupported_percentages('约70%的健身者', ['蛋白质摄入指南']) == ['70%']
    assert unsupported_percentages('约70%的健身者', ['本次调查70％']) == []


def test_percentage_range_lower_bound_counts_as_supported():
    """2026-11-13 实测：证据写「果汁饮料含糖量普遍8-12%」，正文写「8%—12%」。
    只认「数字紧跟 %」会把下界 8 漏掉，误判正文无依据。"""
    assert unsupported_percentages('果汁饮料含糖量普遍在8%—12%', ['果汁饮料含糖量普遍8-12%']) == []
    assert unsupported_percentages('含糖量约8%', ['含糖量8～12%']) == []
    assert unsupported_percentages('含糖量约8%', ['含糖量8至12%']) == []


def test_percentage_range_does_not_support_unrelated_values():
    """区间补的是两端，不能把别的数字也一起放行"""
    assert unsupported_percentages('含糖量约9%', ['含糖量8-12%']) == ['9%']
    assert unsupported_percentages('含糖量约8%的儿童', ['儿童肥胖率5倍']) == ['8%']


def test_fitness_audience_uses_sports_evidence():
    for audience in ['健身人群', '运动人群', '健身用户', '增肌人群']:
        keywords, _ = pipeline.resolve_pubmed_keywords(audience, [])
        assert keywords == pipeline.DEFAULT_KEYWORDS_BY_GROUP['健身用户']


def test_review_feedback_is_sent_as_review_not_evidence(monkeypatch):
    captured = {}
    def fake_cloud(prompt, *args, **kwargs):
        captured['prompt'] = prompt
        return 'candidate'
    monkeypatch.setattr(pipeline, 'call_cloud', fake_cloud)
    result = pipeline.stage2_expand('draft', [], '健身人群', '蛋白质', {},
                                    correction_feedback='补充摄入量适用边界')
    assert result == 'candidate'
    assert '补充摄入量适用边界' in captured['prompt']
    assert '不作为事实来源' in captured['prompt']
