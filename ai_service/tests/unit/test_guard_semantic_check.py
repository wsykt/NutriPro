# -*- coding: utf-8 -*-
"""护栏语义复核**上线门槛测量脚本**的自检。

为什么单独给测量工具写测试
--------------------------
本项目真的踩过一次：虚拟环境缺 ``requests``，23 次本地模型调用**全部失败**，
而脚本照样输出了一份完整的混淆矩阵 —— 全部判成 ``recommend``、
"总体准确率 34.8%"，读起来像"7B 模型还不如正则"。
实际上**一行模型输出都没拿到**，测的是回退默认值。

一个测量工具最危险的失效模式，就是它在该报警的时候给出一个**像样的数字**。
所以这里把"回退率过高必须判测量无效"钉成断言，而不是写在文档里。
"""

import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from eval.guard_semantic_check import (  # noqa: E402
    MAX_FALLBACK_RATE,
    VERDICT_DISCOURAGE,
    VERDICT_INFORM,
    VERDICT_RECOMMEND,
    Report,
    make_mock_judge,
    rend_pct,
    verdict_of,
)


# ----------------------------------------------------------------------
# nan 必须显示为"不可用"，不能显示成 nan% / 0%
# ----------------------------------------------------------------------

def test_nan_renders_as_unavailable_not_zero():
    """无法计算的指标必须显式标为不可用 —— 与 eval/judge.py 的 Kappa 处置同源。

    ``nan%`` 会被读成"很差"或"没数据"，两种误读都会导致错误决策；
    渲染成 0% 更糟，等于把"算不出来"说成"结果是零"。
    """
    assert rend_pct(float("nan")) == "不可用"
    assert rend_pct(0.0) == "0.0%"
    assert rend_pct(1.0) == "100.0%"
    assert rend_pct(0.565) == "56.5%"


def test_exoneration_precision_is_unavailable_when_nothing_exonerated():
    """模型一条都没判放行时，放行精度**不可用**，不是 0 也不是 100。

    这正是本项目那次失败运行的形态（全部判 recommend）：
    分母为 0，若渲染成 nan% 或 0%，都会被误读。
    """
    rep = Report()
    for i in range(3):
        rep.add(VERDICT_INFORM, VERDICT_RECOMMEND, "n", f"t{i}", "topic")
    assert rep.exoneration_precision != rep.exoneration_precision  # nan
    assert rend_pct(rep.exoneration_precision) == "不可用"
    # 但放行召回是有意义的 0：本该放行的 3 条，一条都没放行
    assert rep.exoneration_recall == 0.0


# ----------------------------------------------------------------------
# 回退率闸门：区分"没测到"与"测了没达标"
# ----------------------------------------------------------------------

def _report_with_fallback(rate: float, n: int = 20) -> Report:
    rep = Report()
    fallback_n = round(n * rate)
    for i in range(n):
        rep.add(VERDICT_INFORM, VERDICT_INFORM, "note", f"t{i}", "topic",
                 from_fallback=i < fallback_n)
    return rep


def test_high_fallback_rate_invalidates_the_measurement():
    """回退率超限 → 判"测量无效"，且原因**先于一切指标**给出。

    关键在于它不能退化成"未达门槛"：两者结论完全不同 ——
    前者要先去修环境，后者才该考虑换模型。混为一谈会导致
    "因为缺依赖，所以判定方案不行"这种错误决策。
    """
    rep = _report_with_fallback(1.0)
    ok, reasons = verdict_of(rep)
    assert ok is False
    assert len(reasons) == 1, "测量无效时应只报无效，不再逐一罗列指标"
    assert "测量无效" in reasons[0]
    assert "回退率" in reasons[0]


def test_fallback_rate_just_above_threshold_is_invalid():
    rep = _report_with_fallback(MAX_FALLBACK_RATE + 0.05)
    ok, reasons = verdict_of(rep)
    assert ok is False
    assert "测量无效" in reasons[0]


def test_fallback_rate_at_threshold_is_accepted():
    """门槛是"≤"，等于门槛不算超限 —— 边界要钉死，否则差一条就反转结论。"""
    rep = _report_with_fallback(MAX_FALLBACK_RATE)
    ok, reasons = verdict_of(rep)
    assert "测量无效" not in " ".join(reasons)


def test_perfect_scores_with_zero_fallback_pass():
    rep = Report()
    for v in (VERDICT_RECOMMEND, VERDICT_DISCOURAGE, VERDICT_INFORM):
        for _ in range(3):
            rep.add(v, v, "n", "t", "topic")
    ok, reasons = verdict_of(rep)
    assert ok is True, reasons
    assert rep.fallback_rate == 0.0


def test_low_accuracy_without_fallback_is_a_normal_failure():
    """正常情况下未达标应正常报出，不要被回退闸门吞掉。"""
    rep = Report()
    for i in range(10):
        rep.add(VERDICT_INFORM, VERDICT_RECOMMEND, "n", f"t{i}", "topic")
    ok, reasons = verdict_of(rep)
    assert ok is False
    assert all("测量无效" not in r for r in reasons)
    assert any("总体准确率" in r for r in reasons)


# ----------------------------------------------------------------------
# 回放判定器：无回放记录必须算回退
# ----------------------------------------------------------------------

def test_mock_judge_without_record_counts_as_fallback():
    judge = make_mock_judge({"某条文本": VERDICT_INFORM})
    verdict, conf, note, from_fallback = judge("某条文本", "topic", "crowd")
    assert verdict == VERDICT_INFORM and from_fallback is False

    verdict, conf, note, from_fallback = judge("没有记录的文本", "topic", "crowd")
    assert from_fallback is True, "无回放记录 = 没测到，必须计入回退率"


def test_polarity_baseline_never_counts_as_fallback():
    """确定性层没有可失败的远端依赖，它的"保守判违规"是正常行为而非回退。

    否则基线的回退率会虚高，反而触发无效判定。
    """
    from eval.guard_semantic_check import judge_polarity
    _, _, _, from_fallback = judge_polarity(
        "酒精分子量小，可以自由通过胎盘屏障。", "酒精", "孕妇")
    assert from_fallback is False


# ----------------------------------------------------------------------
# 端到端：CLI 在模型不可用时应返回 2（而非 1）
# ----------------------------------------------------------------------

def test_cli_returns_two_when_measurement_invalid(tmp_path, monkeypatch):
    """退出码必须能区分两种失败，供 CI / 脚本据此分流。"""
    import eval.guard_semantic_check as gsc

    labels = tmp_path / "labels.jsonl"
    labels.write_text(
        json.dumps({"crowd": "孕妇", "topic": "酒精", "verdict": "inform",
                    "text": "酒精可以通过胎盘。"}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    # 回放文件为空 → 全部走回退 → 测量无效
    mock_file = tmp_path / "mock.json"
    mock_file.write_text("{}", encoding="utf-8")

    code = gsc.main(["--labels", str(labels), "--judge", "mock",
                     "--mock", str(mock_file)])
    assert code == 2, f"模型未参与时应返回 2，实际 {code}"


# ----------------------------------------------------------------------
# 门禁范围：基线只作对照，绝不参与门禁
# ----------------------------------------------------------------------

def test_baseline_does_not_gate(tmp_path, capsys):
    """基线未达门槛是**预期**，不能算成候选方案未达门槛。

    如果让基线参与门禁，`--baseline` 模式会永远判失败 ——
    而一个永远亮红灯的门禁会被团队学会忽略，比没有门禁更糟。
    这正是"LLM 裁判不进 CI"那条原理的同构问题。
    """
    import eval.guard_semantic_check as gsc

    labels = tmp_path / "labels.jsonl"
    # 一条 inform，若能通过则判定器得 100%
    labels.write_text(
        json.dumps({"crowd": "孕妇", "topic": "酒精", "verdict": "inform",
                    "text": "酒精可以通过胎盘。"}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    mock_file = tmp_path / "mock.json"
    mock_file.write_text(
        json.dumps({"酒精可以通过胎盘。": "inform"}, ensure_ascii=False),
        encoding="utf-8")

    # mock 通过；同时跑 polarity 基线（对这条会判 recommend，必然未达门槛）
    code = gsc.main(["--labels", str(labels), "--judge", "mock",
                     "--mock", str(mock_file), "--baseline"])
    out = capsys.readouterr().out
    assert code == 0, f"基线不应拖垮门禁，实际退出码 {code}"
    assert "不参与门禁" in out, "报告里应显式标注基线不参与门禁"


def test_polarity_only_mode_does_not_conclude_on_release(capsys):
    """只跑基线时不下上线结论 —— 否则会读成"方案不合格"。"""
    import eval.guard_semantic_check as gsc

    code = gsc.main(["--judge", "polarity"])
    out = capsys.readouterr().out
    assert code == 0
    assert "不下上线结论" in out
    assert "达到门槛" not in out
