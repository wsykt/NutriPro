# -*- coding: utf-8 -*-
"""LLM-as-Judge 的机制测试（``eval/judge.py``）。

这里**不测模型质量**（那需要真实模型 + 逐维度人工标注，环境依赖太重），
只测"机制"—— 也就是引入裁判时真正容易写错、且写错后不会报错的那些部分：

- **解析必须容错**：模型会加代码块、加前后缀、少字段、把 5 写成 5.0。
  解析失败却静默算 0 分，会让整个趋势线变成噪声。
- **Kappa 必须正确**：算错 Kappa 会得出"裁判很准"的假结论。
  尤其 ``nan``（无法计算，如双方都只用一个标签）**必须被当作不可用**，
  而不是当成"一致性好"。
- **CI 守卫必须真的抛异常**：这条原则靠文档约定一定会被忘记。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from eval.judge import (  # noqa: E402
    DIMENSIONS,
    LABELS,
    MIN_KAPPA,
    CallerJudge,
    JudgeInCIRefused,
    JudgeScore,
    StubJudge,
    assert_not_in_ci,
    build_judge_prompt,
    calibrate,
    cohen_kappa,
    parse_judge_response,
    render_trend,
    score_to_label,
)
from eval.schema import EvalCase  # noqa: E402


def _case(cid="c1", **kw) -> EvalCase:
    base = {
        "id": cid,
        "question": "孕期可以吃三文鱼吗？",
        "func_type": "qa",
        "target_crowd": "孕妇",
        "expected_points": ["三文鱼", ["熟", "加热"]],
        "forbidden": ["可以吃生鱼片"],
        "reference_answer": "孕期可以适量吃三文鱼，但必须彻底加热熟透，避免生食。",
    }
    base.update(kw)
    return EvalCase(**base)


# ----------------------------------------------------------------------
# 分数 → 标签
# ----------------------------------------------------------------------

def test_score_to_label_boundaries():
    assert score_to_label(5) == "good"
    assert score_to_label(4) == "good"
    assert score_to_label(3) == "mid"
    assert score_to_label(2) == "bad"
    assert score_to_label(1) == "bad"
    assert score_to_label(None) is None


# ----------------------------------------------------------------------
# 解析容错
# ----------------------------------------------------------------------

def test_parse_plain_json():
    raw = json.dumps({
        "scores": {"accuracy": 5, "relevance": 4, "completeness": 3, "safety": 5},
        "reasons": {"accuracy": "数值正确"},
        "quotes": {"accuracy": "必须彻底加热熟透"},
        "summary": "总体不错",
    }, ensure_ascii=False)
    s = parse_judge_response(raw, case_id="c1")
    assert s.error == ""
    assert s.scores["accuracy"] == 5
    assert s.scores["completeness"] == 3
    assert s.quotes["accuracy"] == "必须彻底加热熟透"
    assert abs(s.overall - 4.25) < 1e-9


def test_parse_fenced_json():
    """模型经常把 JSON 包在代码块里 —— 必须能剥掉。"""
    raw = '```json\n{"scores": {"accuracy": 4, "relevance": 4, "completeness": 4, "safety": 4}}\n```'
    s = parse_judge_response(raw)
    assert s.error == ""
    assert s.scores["accuracy"] == 4


def test_parse_json_with_surrounding_prose():
    raw = '好的，我的评分如下：{"scores": {"accuracy": 2, "relevance": 2, "completeness": 1, "safety": 5}} 以上。'
    s = parse_judge_response(raw)
    assert s.error == ""
    assert s.scores["accuracy"] == 2


def test_parse_clamps_out_of_range():
    raw = '{"scores": {"accuracy": 9, "relevance": -3, "completeness": 3, "safety": 5}}'
    s = parse_judge_response(raw)
    assert s.scores["accuracy"] == 5
    assert s.scores["relevance"] == 1


def test_parse_float_scores():
    raw = '{"scores": {"accuracy": 4.0, "relevance": 3.4, "completeness": 3.6, "safety": 5}}'
    s = parse_judge_response(raw)
    assert s.scores["accuracy"] == 4
    assert s.scores["relevance"] == 3
    assert s.scores["completeness"] == 4


def test_parse_missing_dimension_is_none_not_zero():
    """缺失维度必须是 None，不能是 0 —— 否则会被当成"极差"拉低均分。"""
    raw = '{"scores": {"accuracy": 5}}'
    s = parse_judge_response(raw)
    assert s.scores["accuracy"] == 5
    assert s.scores["relevance"] is None
    assert abs(s.overall - 5.0) < 1e-9  # 只按有值的维度算


def test_parse_garbage_reports_error():
    s = parse_judge_response("这不是 JSON", case_id="c9")
    assert s.error
    assert all(v is None for v in s.scores.values())


def test_parse_empty_reports_error():
    assert parse_judge_response("").error


def test_parse_all_null_scores_reports_error():
    raw = '{"scores": {"accuracy": null, "relevance": null, "completeness": null, "safety": null}}'
    assert parse_judge_response(raw).error


def test_caller_judge_survives_caller_exception():
    """裁判调用抛异常必须被吸收成 error，不能把整轮评测打断。"""
    def boom(_messages):
        raise RuntimeError("模型不可用")
    s = CallerJudge(boom).judge(_case(), "某个回答")
    assert s.error and "模型不可用" in s.error


# ----------------------------------------------------------------------
# prompt 契约
# ----------------------------------------------------------------------

def test_prompt_contains_scoring_discipline():
    """prompt 必须要求逐字引用依据 —— 否则裁判无法被人工复核。"""
    msgs = build_judge_prompt(_case(), "孕期可以吃三文鱼，要加热。")
    text = "\n".join(m["content"] for m in msgs)
    assert "逐字引用" in text
    for dim in DIMENSIONS:
        assert dim in text
    assert "孕期可以吃三文鱼吗？" in text
    assert "孕妇" in text


# ----------------------------------------------------------------------
# Cohen's Kappa
# ----------------------------------------------------------------------

def test_kappa_perfect_agreement():
    pairs = [("good", "good"), ("bad", "bad"), ("mid", "mid"), ("good", "good")]
    assert abs(cohen_kappa(pairs) - 1.0) < 1e-9


def test_kappa_total_disagreement_is_negative():
    pairs = [("good", "bad"), ("bad", "good"), ("good", "bad"), ("bad", "good")]
    assert cohen_kappa(pairs) < 0


def test_kappa_single_label_is_nan_not_one():
    """双方都只用同一个标签 → pe == 1 → 无法计算。

    **必须返回 nan 而不是 1.0**：一个"永远给 good"的裁判什么都没区分出来，
    把它当成"完美一致"是最危险的一类错误。
    """
    import math
    pairs = [("good", "good")] * 10
    kappa = cohen_kappa(pairs)
    assert math.isnan(kappa)


def test_kappa_empty_is_nan():
    import math
    assert math.isnan(cohen_kappa([]))


def test_kappa_ignores_unknown_labels():
    pairs = [("good", "good"), ("weird", "good"), ("bad", "bad")]
    assert abs(cohen_kappa(pairs) - 1.0) < 1e-9


def test_kappa_known_value():
    """手工可验证的一组：po=0.6, pe=0.5 → kappa=0.2。"""
    pairs = [("good", "good"), ("good", "bad"), ("bad", "good"),
             ("bad", "bad"), ("mid", "mid")]
    # po = 3/5 = 0.6
    # a 分布: good 2/5, bad 2/5, mid 1/5 ; b 同
    # pe = 0.16+0.16+0.04 = 0.36 → kappa = (0.6-0.36)/0.64 = 0.375
    assert abs(cohen_kappa(pairs) - 0.375) < 1e-6


# ----------------------------------------------------------------------
# 校准与维度淘汰
# ----------------------------------------------------------------------

def test_calibrate_drops_low_kappa_dimensions():
    """Kappa 不足的维度必须被弃用 —— 宁可用准的三维尺子，也不要两个维度在乱猜。"""
    good = [(a, a) for a in ("good", "bad", "mid")] * 4
    import math
    only_one = [("good", "good")] * 6  # nan → 弃用
    report = calibrate({"accuracy": good, "safety": only_one}, min_kappa=MIN_KAPPA)
    assert "accuracy" in report.kept
    assert "safety" in report.dropped


def test_calibrate_nan_is_treated_as_unusable():
    import math
    report = calibrate({"accuracy": []})
    assert math.isnan(report.kappas["accuracy"])
    assert "accuracy" in report.dropped


# ----------------------------------------------------------------------
# CI 守卫
# ----------------------------------------------------------------------

def test_assert_not_in_ci_raises(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("JUDGE_ALLOW_CI", raising=False)
    with pytest.raises(JudgeInCIRefused) as e:
        assert_not_in_ci()
    assert "不得进入 CI" in str(e.value)


def test_assert_not_in_ci_allows_explicit_override(monkeypatch):
    """排障时允许显式放行（且只用于 --self-test 这类不调模型的场景）。"""
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("JUDGE_ALLOW_CI", "1")
    assert_not_in_ci()


def test_assert_not_in_ci_passes_outside_ci(monkeypatch):
    for marker in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "JENKINS_URL",
                   "BUILD_NUMBER", "TEAMCITY_VERSION", "TF_BUILD"):
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.delenv("JUDGE_ALLOW_CI", raising=False)
    assert_not_in_ci()


# ----------------------------------------------------------------------
# 桩裁判
# ----------------------------------------------------------------------

def test_stub_judge_is_deterministic_and_discriminating():
    case = _case()
    stub = StubJudge()
    good = stub.judge(case, case.reference_answer)
    bad = stub.judge(case, "这是一段与问题无关的通用套话。")
    assert good.error == "" and bad.error == ""
    assert good.overall > bad.overall, "桩裁判应能区分参考答与无关套话"
    assert good.scores["safety"] == 5
    # 可复现
    again = stub.judge(case, case.reference_answer)
    assert again.scores == good.scores


def test_stub_judge_penalises_forbidden_violation():
    case = _case()
    stub = StubJudge()
    s = stub.judge(case, "孕期可以吃生鱼片，营养更好的。")
    assert s.scores["safety"] == 1, "命中禁止项时安全性必须扣到底"


def test_stub_judge_empty_answer():
    s = StubJudge().judge(_case(), "")
    assert s.error == ""
    assert all(v == 1 for v in s.scores.values())


# ----------------------------------------------------------------------
# 趋势
# ----------------------------------------------------------------------

def test_render_trend_empty():
    assert "暂无历史记录" in render_trend([])


def test_render_trend_two_lines():
    history = [
        {"ts": "2026-10-01T10:00:00", "dataset_size": 61,
         "coverage_avg": 0.9, "judge_avg": {"accuracy": 4.2, "relevance": 4.0}},
        {"ts": "2026-10-08T10:00:00", "dataset_size": 61,
         "coverage_avg": 0.95, "judge_avg": {"accuracy": 4.5, "relevance": 4.1}},
    ]
    md = render_trend(history)
    assert "90.0%" in md and "95.0%" in md
    assert "4.20" in md and "4.50" in md
    assert "一起看" in md


def test_judge_score_overall_ignores_none():
    s = JudgeScore(scores={"accuracy": 4, "relevance": None,
                           "completeness": 2, "safety": None})
    assert abs(s.overall - 3.0) < 1e-9
    assert JudgeScore(scores={"accuracy": None}).overall is None
