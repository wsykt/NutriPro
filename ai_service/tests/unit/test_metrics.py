# -*- coding: utf-8 -*-
"""指标层（observability/metrics.py）单测。

覆盖三件事：
1. 原语本身正确（计数器、直方图分桶与累积语义）；
2. **标签基数受控** —— 路径归一化是 Prometheus 最经典的翻车点；
3. **单一收口点成立** —— ``end_trace`` 能自动把 trace 字段翻译成指标，
   业务代码不需要二次埋点。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from observability import metrics as m  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_metrics():
    m.reset_all()
    yield
    m.reset_all()


# ----------------------------------------------------------------------
# 原语
# ----------------------------------------------------------------------

def test_counter_accumulates_per_label_set():
    counter = m.Counter("t_total", "help", ("a",))
    counter.inc(1, a="x")
    counter.inc(2, a="x")
    counter.inc(1, a="y")
    assert counter.value(a="x") == 3
    assert counter.value(a="y") == 1
    assert counter.total() == 4


def test_counter_missing_label_defaults_to_empty_not_crash():
    """埋点少传一个标签不应抛异常 —— 观测不能把业务带崩。"""
    counter = m.Counter("t_total", "help", ("a", "b"))
    counter.inc(1, a="x")
    assert counter.value(a="x", b="") == 1


def test_histogram_buckets_are_cumulative():
    histogram = m.Histogram("t_seconds", "help", (), buckets=(1, 2, 5))
    histogram.observe(0.5)
    histogram.observe(1.5)
    histogram.observe(10)
    rendered = "\n".join(histogram.render())
    assert 't_seconds_bucket{le="1"} 1' in rendered
    assert 't_seconds_bucket{le="2"} 2' in rendered
    assert 't_seconds_bucket{le="5"} 2' in rendered
    assert 't_seconds_bucket{le="+Inf"} 3' in rendered
    assert "t_seconds_count 3" in rendered
    assert "t_seconds_sum 12" in rendered


def test_histogram_ignores_non_numeric():
    histogram = m.Histogram("t_seconds", "help")
    histogram.observe(None)
    histogram.observe("abc")
    assert histogram.count() == 0


def test_render_outputs_prometheus_text_format():
    m.REQUESTS_TOTAL.inc(1, method="POST", path="/api/v1/chat", status="200",
                         route="C_direct_stream", degraded="false")
    text = m.render_all()
    assert "# TYPE ai_requests_total counter" in text
    assert 'ai_requests_total{degraded="false",method="POST",path="/api/v1/chat",route="C_direct_stream",status="200"} 1' in text
    assert text.endswith("\n")


# ----------------------------------------------------------------------
# 标签基数控制
# ----------------------------------------------------------------------

@pytest.mark.parametrize("path,expected", [
    ("/api/v1/observability/traces/12345", "/api/v1/observability/traces/{id}"),
    ("/api/v1/observability/traces/deadbeef1234", "/api/v1/observability/traces/{id}"),
    ("/api/v1/chat", "/api/v1/chat"),
    ("", "unknown"),
    (None, "unknown"),
])
def test_normalize_path_collapses_ids(path, expected):
    assert m.normalize_path(path) == expected


def test_normalize_path_prevents_cardinality_explosion():
    """十万个 trace_id 只应产生一个时间序列，否则 Prometheus 会被打爆。"""
    for index in range(200):
        m.record_from_trace({
            "path": f"/api/v1/observability/traces/{index:012x}",
            "method": "GET", "status": 200,
        })
    text = m.render_all()
    series = [line for line in text.splitlines() if line.startswith("ai_requests_total{")]
    assert len(series) == 1, f"路径未归一化，产生了 {len(series)} 个序列"


# ----------------------------------------------------------------------
# 降级识别
# ----------------------------------------------------------------------

@pytest.mark.parametrize("route,degraded", [
    ("C_direct_fallback_local", True),
    ("C_fallback", True),
    ("A_C_fallback_failed", True),
    ("local_rule", True),
    ("C_direct_stream", False),
    ("A_template_local", False),
    (None, False),
    ("", False),
])
def test_is_degraded_route(route, degraded):
    assert m.is_degraded_route(route) is degraded


# ----------------------------------------------------------------------
# 单一收口点：trace 字段 → 指标
# ----------------------------------------------------------------------

def test_record_from_trace_derives_all_metric_families():
    m.record_from_trace({
        "method": "POST", "path": "/api/v1/chat", "status": 200,
        "route": "C_direct_fallback_local",
        "guard_decision": "block", "guard_source": "raw_prompt",
        "guard_func_type": "article",
        "retrieved_count": 3,
        "cloud_tokens": 900, "local_tokens": 120,
    }, duration_s=2.5)

    assert m.REQUESTS_TOTAL.value(method="POST", path="/api/v1/chat", status="200",
                                 route="C_direct_fallback_local", degraded="true") == 1
    assert m.ROUTE_TOTAL.value(route="C_direct_fallback_local", degraded="true") == 1
    assert m.GUARD_DECISION_TOTAL.value(decision="block", source="raw_prompt",
                                        func_type="article") == 1
    assert m.TOKENS_TOTAL.value(provider="cloud") == 900
    assert m.TOKENS_TOTAL.value(provider="local") == 120
    assert m.RETRIEVAL_HITS.count() == 1
    assert m.REQUEST_DURATION.count(method="POST", path="/api/v1/chat", status="200",
                                    route="C_direct_fallback_local", degraded="true") == 1


def test_record_from_trace_publishes_flywheel_metrics():
    """飞轮一级必须能从 trace 字段派生出计数器 —— 否则「系统在从数据变好」不可见。

    这曾是真实缺口：orchestrator 把 flywheel_* 写进 trace，但 ``record_from_trace``
    从不读它们，导致 ``/metrics`` 里飞轮指标永远是 0（async_task_service 自述
    flywheel_*「一个都不剩」）。本测试守住这条「单一收口点」不变量。
    """
    m.record_from_trace({
        "route": "A_template_local",
        "flywheel_considered": 1,
        "flywheel_fewshot_injected": 2,
        "flywheel_fewshot_top_score": 0.73,
        "flywheel_degraded": 0,
        "flywheel_skipped_guard": 1,
    })

    assert m.FLYWHEEL_CONSIDERED_TOTAL.value() == 1
    assert m.FLYWHEEL_INJECTED_TOTAL.value() == 2
    assert m.FLYWHEEL_TOP_SCORE.count() == 1
    assert m.FLYWHEEL_SKIPPED_GUARD_TOTAL.value() == 1
    # 未降级 → 降级计数器保持 0
    assert m.FLYWHEEL_DEGRADED_TOTAL.value() == 0

    # 渲染后必须出现这些指标家族（确认已注册进 _ALL_METRICS）
    text = m.render_all()
    for name in ("ai_flywheel_considered_total", "ai_flywheel_injected_total",
                 "ai_flywheel_top_score", "ai_flywheel_skipped_guard_total"):
        assert name in text, f"{name} 未出现在 /metrics 输出中"


def test_record_from_trace_tolerates_garbage():
    """字段缺失或异常类型不得抛异常。"""
    m.record_from_trace({})
    m.record_from_trace({"elapsed_ms": "not-a-number", "route": None})
    m.record_from_trace({}, duration_s=None)


def test_end_trace_publishes_metrics_without_extra_instrumentation():
    """核心不变量：只调用 add_trace_fields + end_trace，指标就自动有了。"""
    from observability import trace as trace_mod

    trace_mod.start_trace("metrics-trace-1")
    trace_mod.add_trace_fields(
        route="C_direct_fallback_local",
        guard_decision="block",
        guard_source="diag",
        guard_func_type="qa",
    )
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200, elapsed_ms=1500)

    assert m.ROUTE_TOTAL.value(route="C_direct_fallback_local", degraded="true") == 1
    assert m.GUARD_DECISION_TOTAL.value(decision="block", source="diag", func_type="qa") == 1
    assert m.REQUEST_DURATION.count(method="POST", path="/api/v1/chat", status="200",
                                    route="C_direct_fallback_local", degraded="true") == 1


def test_guardrail_pipeline_publishes_decision_to_trace():
    """护栏 block 率告警的前提：护栏裁决必须能进 trace。"""
    from guardrails import guard_output
    from observability import trace as trace_mod

    trace_mod.start_trace("metrics-trace-2")
    guard_output("本方案可以代替降压药，建议自行停用降压药",
                 func_type="qa", source="unit_test")
    trace_mod.end_trace(method="POST", path="/api/v1/chat", status=200, elapsed_ms=10)

    blocked = m.GUARD_DECISION_TOTAL.value(decision="block", source="unit_test", func_type="qa")
    assert blocked == 1, "护栏裁决未进入 trace，block 率指标将永远为 0"


def test_record_feedback_counted():
    m.record_feedback("down", "guard_blocked")
    m.record_feedback("up")
    assert m.FEEDBACK_TOTAL.value(rating="down", reason="guard_blocked") == 1
    assert m.FEEDBACK_TOTAL.value(rating="up", reason="unspecified") == 1


# ----------------------------------------------------------------------
# token 缺失 ≠ 0（2026-10-31）
# ----------------------------------------------------------------------

class TestTokensMissingIsNotNull:
    """调了模型却没记 token，不能算成 0。

    `token=0` 表示"这次没花钱"，`token=null` 表示"不知道花了多少"。
    混成一个数，成本会系统性偏低，而且永远发现不了记账漏了 ——
    唯一能看出来的信号是"这个数一直很稳"，但那也可能只是大家都在用便宜模型。
    """

    def test_missing_counted_separately(self):
        m.record_from_trace({"path": "/api/v1/chat", "status": 200,
                             "provider": "cloud"}, duration_s=1.0)
        assert m.TOKENS_TOTAL.value(provider="cloud") == 0, "缺失不能被当成用量"
        assert m.TOKENS_MISSING_TOTAL.value(provider="cloud") == 1

    def test_real_zero_is_not_missing(self):
        """真的返回 0 token 时不算漏记 —— 0 是已知值。"""
        m.record_from_trace({"path": "/api/v1/chat", "status": 200,
                             "provider": "cloud", "cloud_tokens": 0},
                            duration_s=1.0)
        assert m.TOKENS_MISSING_TOTAL.value(provider="cloud") == 0
        assert m.TOKENS_TOTAL.value(provider="cloud") == 0

    def test_no_provider_not_counted(self):
        """纯规则路由/缓存命中本来就没有 token，不能算漏记。"""
        m.record_from_trace({"path": "/api/v1/chat", "status": 200,
                             "route": "rule_only"}, duration_s=0.1)
        assert m.TOKENS_MISSING_TOTAL.value(provider="cloud") == 0
        assert m.TOKENS_MISSING_TOTAL.value(provider="local") == 0

    def test_has_tokens_not_missing(self):
        m.record_from_trace({"path": "/api/v1/chat", "status": 200,
                             "provider": "local", "local_tokens": 321},
                            duration_s=1.0)
        assert m.TOKENS_TOTAL.value(provider="local") == 321
        assert m.TOKENS_MISSING_TOTAL.value(provider="local") == 0
