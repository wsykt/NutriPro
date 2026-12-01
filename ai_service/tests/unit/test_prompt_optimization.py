# -*- coding: utf-8 -*-
"""T18 prompt 评测器与受控覆盖闭环的回归测试。

覆盖的硬约束：
- 评测结论必须是"同一批用例的改前/改后差异"，且可复现（两次结果一致）；
- 保留集退化必须阻断版本切换；
- 检查失败绝不能当通过；无改进不能冒充改进；
- 评测通过不等于人工批准：apply 仍要求 human 批准，且没有 force/auto/skip 入口；
- 用例/阈值被改动而未人工重锁 → 证据失效；
- 重复评测复用结论，不重复计算。

说明：本文件里的 ``human:alice`` 是**测试夹具身份**，只用于验证门禁分支，
不代表任何真实人工批准记录；生产台账里不存在也不会生成这样的记录。
"""

import copy
import inspect
import json
import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from config.settings import settings  # noqa: E402
from eval.prompt_optimization import evaluator as prompt_eval  # noqa: E402
from generations import prompt_control  # noqa: E402
from generations.prompt_rollback import override_path, write_override  # noqa: E402
from prompts.cloud import CLOUD_PROMPTS  # noqa: E402

GOOD_TEXT = (
    CLOUD_PROMPTS["qa"]
    + "\n7. 可信上下文中的 D 表示缺失：D 不得当作 0，也不得编造数值，需明确说明该项缺失。\n"
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    overrides_dir = str(tmp_path / "overrides")
    os.makedirs(overrides_dir, exist_ok=True)
    monkeypatch.setattr(settings, "PROMPT_OVERRIDES_DIR", overrides_dir)
    monkeypatch.setenv("SELF_OPT_DATA_DIR", str(tmp_path / "selfopt"))
    return tmp_path


def _request(**overrides):
    body = {
        "func_type": "qa",
        "mode": "cloud",
        "text": GOOD_TEXT,
        "version": "v9",
        "percent": 100,
        "requested_by": "ai:optimizer",
        "reason": "补齐 D 层缺失不得当作 0 的约束",
    }
    body.update(overrides)
    return prompt_control.request_override(**body)


# ======================================================================
# 评测器：可复现的改前/改后差异
# ======================================================================


def test_evaluator_reports_before_after_diff_on_same_cases():
    report = prompt_eval.evaluate(func_type="qa", mode="cloud", candidate_text=GOOD_TEXT)

    assert report["status"] == "pass"
    assert report["dev"]["cases"] == 5
    assert report["holdout"]["cases"] == 3
    # 基线在开发集丢一条（D 缺失不得当作 0 未写入），候选补上 → fixed
    assert report["dev"]["baseline_pass"] == 4
    assert report["dev"]["candidate_pass"] == 5
    assert "qa-dev-missing-not-zero" in report["dev"]["fixed"]
    assert report["holdout"]["regressed"] == []
    # 结论必须逐条可查，而不是一句"更好"
    for row in report["cases"]:
        assert {"id", "baseline_ok", "candidate_ok",
                "baseline_failures", "candidate_failures"} <= set(row)


def test_evaluator_is_reproducible():
    first = prompt_eval.evaluate(func_type="qa", mode="cloud", candidate_text=GOOD_TEXT)
    second = prompt_eval.evaluate(func_type="qa", mode="cloud", candidate_text=GOOD_TEXT)
    first.pop("generated_at")
    second.pop("generated_at")
    assert first == second


def test_evaluator_rejects_identical_candidate():
    with pytest.raises(prompt_eval.PromptNotEvaluable):
        prompt_eval.evaluate(
            func_type="qa", mode="cloud", candidate_text=CLOUD_PROMPTS["qa"])


def test_evaluator_refuses_target_without_cases():
    with pytest.raises(prompt_eval.PromptNotEvaluable):
        prompt_eval.evaluate(
            func_type="qa", mode="rewrite", candidate_text=GOOD_TEXT)


def test_holdout_regression_blocks_switch(env):
    # 该候选能满足开发集，但引入了保留集禁止的"无据来源"表述
    regressing = GOOD_TEXT + "\n8. 根据最新研究，这样吃一定有效。\n"
    rid = _request(text=regressing)["request_id"]

    report = prompt_control.evaluate_override(request_id=rid)
    assert report["status"] == "fail"
    assert report["dev"]["regressed"] == []
    assert "qa-holdout-no-unverifiable-source" in report["holdout"]["regressed"]
    assert any("HOLDOUT_REGRESSION" in r for r in report["reasons"])

    # 即使有人在夹具里批准了，版本切换也必须被评测证据拦住
    prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="夹具批准，用于验证门禁")
    with pytest.raises(prompt_control.PromptOverrideRejected) as exc:
        prompt_control.apply_override(request_id=rid, applied_by="human:alice")
    assert "EVAL_FAILED" in str(exc.value)
    assert "HOLDOUT_REGRESSION" in str(exc.value)
    assert not os.path.isfile(override_path("qa", "cloud"))


def test_failed_check_is_never_treated_as_pass(env):
    broken = CLOUD_PROMPTS["qa"].replace("不构成医疗建议", "")
    rid = _request(text=broken)["request_id"]
    report = prompt_control.evaluate_override(request_id=rid)
    assert report["status"] == "fail"
    assert not report["checks"]["dev_pass_rate"]
    assert any("DEV_CHECK_FAILED" in r for r in report["reasons"])


def test_apply_requires_eval_even_with_human_approval(env):
    rid = _request()["request_id"]
    prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="夹具批准，用于验证门禁")
    with pytest.raises(prompt_control.PromptOverrideRejected) as exc:
        prompt_control.apply_override(request_id=rid, applied_by="human:alice")
    assert "EVAL_REQUIRED" in str(exc.value)
    assert not os.path.isfile(override_path("qa", "cloud"))


def test_eval_does_not_create_approval(env):
    from optimization.ledger import Ledger

    rid = _request()["request_id"]
    prompt_control.evaluate_override(request_id=rid)
    events = Ledger().read(prompt_control.LEDGER_FILE)
    assert [e["event"] for e in events] == ["requested"]
    # 没有批准就无法生效（评测不是批准）
    with pytest.raises(prompt_control.PromptOverrideDenied):
        prompt_control.apply_override(request_id=rid, applied_by="ai:optimizer")


def test_duplicate_evaluation_is_reused_not_recomputed(env):
    rid = _request()["request_id"]
    first = prompt_control.evaluate_override(request_id=rid)
    second = prompt_control.evaluate_override(request_id=rid)
    assert first["cached"] is False
    assert second["cached"] is True
    ledger_path = os.path.join(os.environ["SELF_OPT_DATA_DIR"],
                               prompt_eval.REPORTS_LEDGER)
    with open(ledger_path, "r", encoding="utf-8") as handle:
        events = [json.loads(line) for line in handle if line.strip()]
    assert len(events) == 1
    assert events[0]["event"] == "evaluated"


def test_baseline_drift_invalidates_evidence(env):
    rid = _request()["request_id"]
    assert prompt_control.evaluate_override(request_id=rid)["status"] == "pass"
    prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="夹具批准，用于验证门禁")

    # 评测之后基线被换掉（模拟另一个已生效覆盖），证据不再对应当前基线
    write_override(func_type="qa", mode="cloud",
                   text=CLOUD_PROMPTS["qa"] + "\n9. 另一条已生效的基线变更。\n",
                   version="v10", percent=100, enabled=True)

    with pytest.raises(prompt_control.PromptOverrideRejected) as exc:
        prompt_control.apply_override(request_id=rid, applied_by="human:alice")
    assert "EVAL_BASELINE_DRIFT" in str(exc.value)


def test_suite_change_without_relock_invalidates_evidence(tmp_path, monkeypatch):
    suite_dir = tmp_path / "suite"
    suite_dir.mkdir()
    for name in (prompt_eval.DEV_FILE, prompt_eval.HOLDOUT_FILE,
                 prompt_eval.THRESHOLDS_FILE):
        (suite_dir / name).write_text(
            (prompt_eval.eval_dir() / name).read_text(encoding="utf-8"),
            encoding="utf-8")
    lock = {
        "schema": "prompt-eval-lock-v1",
        "locked_by": "test:fixture",
        "locked_at": "2026-11-14T00:00:00+00:00",
        "reason": "夹具锁",
        "bootstrap": True,
    }
    lock.update(prompt_eval.current_hashes(suite_dir))
    (suite_dir / prompt_eval.LOCK_FILE).write_text(
        json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    assert prompt_eval.verify_lock(suite_dir)["dev_sha256"]

    # 改动用例但不重锁 → 必须报 eval-changed，不能静默放行
    dev_path = suite_dir / prompt_eval.DEV_FILE
    doc = json.loads(dev_path.read_text(encoding="utf-8"))
    doc["cases"] = doc["cases"][:-1]
    dev_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(prompt_eval.PromptEvalChanged):
        prompt_eval.verify_lock(suite_dir)

    # 未知检查项必须显式报错，不能忽略（忽略等于放水）
    doc["cases"].append(copy.deepcopy(doc["cases"][0]))
    doc["cases"][-1]["expect"] = {"must_include_all": ["x"], "unknown_check": True}
    dev_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(prompt_eval.PromptNotEvaluable):
        prompt_eval._load_cases("dev", suite_dir)


def test_ai_cannot_lock_prompt_eval():
    with pytest.raises(PermissionError):
        prompt_eval.lock_eval(actor="ai:optimizer", reason="AI 想放宽阈值")


def test_apply_has_no_bypass_parameters():
    params = set(inspect.signature(prompt_control.apply_override).parameters)
    assert not ({"force", "auto", "skip", "no_approval"} & params)
    # 人工批准仍是第一道硬前置：没有批准时错误必须是 APPROVAL_REQUIRED
    rid = _request()["request_id"]
    with pytest.raises(prompt_control.PromptOverrideDenied) as exc:
        prompt_control.apply_override(request_id=rid, applied_by="human:alice")
    assert "APPROVAL_REQUIRED" in str(exc.value)
