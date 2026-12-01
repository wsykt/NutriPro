# -*- coding: utf-8 -*-
"""全自动优化闭环测试（collector / proposer / verify / applier / loop / store）。

最关键的断言：**占位符不一致的提案必须在写入前被拒**。
线上症状是 ``.format()`` KeyError → 500，而现有单测全绿（覆盖文件此前无任何校验）。
"""

import json
import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from evolution.applier import apply_and_verify, override_path  # noqa: E402
from evolution.collector import Signal, aggregate, redact  # noqa: E402
from evolution.gate import (  # noqa: E402
    AutoApplyDenied,
    ProductionAutoApplyForbidden,
    authorize_auto_apply,
)
from evolution.loop import pick_target, run_once  # noqa: E402
from evolution.proposer import (  # noqa: E402
    Proposal,
    ProposalRejected,
    allowed_targets,
    baseline_text,
    parse_proposal,
    placeholders,
)
from evolution.store import EvolutionStore  # noqa: E402
from evolution.verify import verify_override_files, verify_text  # noqa: E402


# ============================================================
# 1. 采集
# ============================================================

class TestCollector:
    def test_redact_pii(self):
        assert "1**********" in redact("电话13800138000")
        assert "@" not in redact("邮箱 a.b@example.com") or "***@***" in redact("a.b@example.com")
        assert redact("x" * 500).__len__() <= 240

    def test_aggregate_by_func_type_with_aliases(self):
        records = [
            {"func_type": "qa", "question": "q1", "answer": "a1", "reason": "答非所问"},
            {"capability": "qa", "question": "q2", "answer": "a2", "reason": "答非所问"},
            {"type": "diet_plan", "question": "q3", "answer": "a3", "reason": "热量不对"},
        ]
        sigs = aggregate(records)
        assert set(sigs) == {"qa", "diet_plan"}
        assert sigs["qa"].bad_count == 2
        assert sigs["qa"].reasons["答非所问"] == 2
        assert sigs["diet_plan"].bad_count == 1

    def test_examples_capped(self):
        sig = Signal(func_type="qa")
        for i in range(10):
            sig.add(f"q{i}", f"a{i}", "r")
        assert sig.bad_count == 10
        assert len(sig.examples) == 4


# ============================================================
# 2. 提案（含占位符硬守卫）
# ============================================================

def _baseline(func="qa", mode="cloud"):
    return baseline_text(func, mode)


def _valid_text(func="qa", mode="cloud"):
    """在基线末尾追加一句（保留占位符、长度够）。"""
    return _baseline(func, mode) + "\n\n补充要求：先复述用户的问题，再给出三条可执行建议。"


class TestProposer:
    def test_allowed_targets_from_real_prompts(self):
        targets = allowed_targets()
        assert "qa" in targets and "cloud" in targets["qa"]
        assert "report" in targets and "rewrite" not in targets["report"]

    def test_valid_proposal_accepted(self):
        p = parse_proposal(json.dumps({"text": _valid_text(), "rationale": "r"}),
                           func_type="qa", mode="cloud")
        assert p.version().startswith("evo-")
        assert len(p.text) > 200

    def test_code_fence_tolerated(self):
        raw = "```json\n" + json.dumps({"text": _valid_text()}) + "\n```"
        assert parse_proposal(raw, func_type="qa", mode="cloud").text

    def test_placeholder_missing_rejected(self):
        """最关键的守卫：少一个占位符 → 线上 KeyError。"""
        base = _baseline()
        ph = sorted(placeholders(base))
        assert ph, "基线应有占位符"
        broken = _valid_text().replace("{" + ph[0] + "}", "【占位符】")
        with pytest.raises(ProposalRejected) as ei:
            parse_proposal(json.dumps({"text": broken}), func_type="qa", mode="cloud")
        assert "占位符不一致" in str(ei.value)

    def test_placeholder_extra_rejected(self):
        with pytest.raises(ProposalRejected):
            parse_proposal(json.dumps({"text": _valid_text() + "\n{unknown_param}"}),
                           func_type="qa", mode="cloud")

    def test_escaped_braces_not_counted(self):
        """{{json}} 是转义括号，不能被当成占位符。"""
        assert placeholders("输出 {{\"k\": 1}} 与 {real}") == {"real"}

    def test_rejects_short_long_same_and_garbage(self):
        with pytest.raises(ProposalRejected):
            parse_proposal(json.dumps({"text": "太短"}), func_type="qa", mode="cloud")
        with pytest.raises(ProposalRejected):
            parse_proposal(json.dumps({"text": "x" * 9000}), func_type="qa", mode="cloud")
        with pytest.raises(ProposalRejected):
            parse_proposal(json.dumps({"text": _baseline()}), func_type="qa", mode="cloud")
        with pytest.raises(ProposalRejected):
            parse_proposal("这不是 JSON", func_type="qa", mode="cloud")
        with pytest.raises(ProposalRejected):
            parse_proposal(json.dumps({"text": _valid_text()}), func_type="nope", mode="cloud")


# ============================================================
# 3. 覆盖文件校验
# ============================================================

class TestVerify:
    def test_verify_text_catches_missing_placeholder(self):
        base = _baseline()
        ph = sorted(placeholders(base))[0]
        problems = verify_text("qa", "cloud",
                               _valid_text().replace("{" + ph + "}", "X"))
        assert any("KeyError" in p for p in problems)

    def test_verify_ok_for_valid_text(self):
        assert verify_text("qa", "cloud", _valid_text()) == []

    def test_verify_dir_flags_bad_files(self, tmp_path):
        (tmp_path / "qa.cloud.json").write_text(
            json.dumps({"text": _valid_text(), "percent": 100}), encoding="utf-8")
        d = str(tmp_path)
        ok, msgs = verify_override_files(d)
        assert ok, msgs

        (tmp_path / "qa.cloud.json").write_text(
            json.dumps({"text": "短", "percent": 100}), encoding="utf-8")
        ok, msgs = verify_override_files(d)
        assert not ok and any("qa.cloud.json" in m for m in msgs)

        # 非白名单目标
        (tmp_path / "qa.cloud.json").unlink()
        (tmp_path / "nope.cloud.json").write_text(
            json.dumps({"text": _valid_text(), "percent": 100}), encoding="utf-8")
        ok, _ = verify_override_files(d)
        assert not ok

    def test_verify_dir_skips_disabled(self, tmp_path):
        (tmp_path / "qa.cloud.json").write_text(
            json.dumps({"text": "短", "percent": 0}), encoding="utf-8")
        ok, msgs = verify_override_files(str(tmp_path))
        assert ok and any("已停用" in m for m in msgs)


# ============================================================
# 4. 应用与门禁（留/撤）
# ============================================================

def _proposal(text=None):
    return Proposal(func_type="qa", mode="cloud", text=text or _valid_text(),
                    rationale="测试", expected_effect="减少答非所问")


def _grant(tmp_path, monkeypatch):
    """测试用人工授权票据（非生产 + 双重开关 + human actor）。"""
    monkeypatch.setenv("EVOLUTION_ENABLED", "true")
    monkeypatch.setenv("EVOLUTION_AUTO_APPLY_ACK", "1")
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("SELF_OPT_DATA_DIR", str(tmp_path / "gate"))
    return authorize_auto_apply(
        actor="human:test", reason="单测：验证应用与回滚")


class TestApplier:
    def test_gate_pass_keeps_file(self, tmp_path, monkeypatch):
        d = str(tmp_path / "ov")
        os.makedirs(d, exist_ok=True)
        res = apply_and_verify(_proposal(), overrides_dir=d,
                               runner=lambda cmd: (True, "all green"),
                               auto_apply_ticket=_grant(tmp_path, monkeypatch))
        assert res.status == "kept" and res.ok
        payload = json.loads(open(override_path(d, _proposal()), encoding="utf-8").read())
        assert payload["percent"] == 100
        assert payload["version"].startswith("evo-")
        assert payload["rationale"] == "测试"

    def test_gate_fail_reverts_new_file(self, tmp_path, monkeypatch):
        d = str(tmp_path / "ov")
        os.makedirs(d, exist_ok=True)
        res = apply_and_verify(_proposal(), overrides_dir=d,
                               runner=lambda cmd: (False, "FAILED test_x"),
                               auto_apply_ticket=_grant(tmp_path, monkeypatch))
        assert res.status == "reverted"
        assert not os.path.exists(override_path(d, _proposal()))
        assert "门禁未通过" in res.reason

    def test_gate_fail_restores_previous_override(self, tmp_path, monkeypatch):
        d = str(tmp_path / "ov")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "qa.cloud.json")
        original = json.dumps({"text": _valid_text() + "\n旧版本", "percent": 50},
                              ensure_ascii=False)
        open(path, "w", encoding="utf-8").write(original)

        res = apply_and_verify(_proposal(), overrides_dir=d,
                               runner=lambda cmd: (False, "boom"),
                               auto_apply_ticket=_grant(tmp_path, monkeypatch))
        assert res.status == "reverted"
        assert open(path, encoding="utf-8").read() == original, "必须逐字恢复上一版"

    def test_bad_placeholder_rejected_before_write(self, tmp_path):
        d = str(tmp_path / "ov")
        os.makedirs(d, exist_ok=True)
        ph = sorted(placeholders(_baseline()))[0]
        bad = Proposal(func_type="qa", mode="cloud",
                       text=_valid_text().replace("{" + ph + "}", "X"))
        res = apply_and_verify(bad, overrides_dir=d, runner=lambda cmd: (True, ""))
        assert res.status == "rejected"
        assert not os.path.exists(os.path.join(d, "qa.cloud.json"))

    def test_runtime_smoke_failure_reverts(self, tmp_path, monkeypatch):
        """覆盖文件写对了，但 registry 读不出来 → 也回滚。"""
        d = str(tmp_path / "ov")
        os.makedirs(d, exist_ok=True)
        monkeypatch.setattr("evolution.applier.runtime_smoke",
                            lambda f, m, user_id=1: (False, "取不到模板"))
        res = apply_and_verify(_proposal(), overrides_dir=d,
                               runner=lambda cmd: (True, ""),
                               auto_apply_ticket=_grant(tmp_path, monkeypatch))
        assert res.status == "reverted"
        assert "冒烟失败" in res.reason


# ============================================================
# 4.5 旧自动应用通道：默认关闭 / 生产禁止 / 一次性人工票据
# ============================================================

class TestLegacyAutoApplyGate:
    def test_default_config_blocks_without_ticket(self, tmp_path, monkeypatch):
        monkeypatch.delenv("EVOLUTION_ENABLED", raising=False)
        monkeypatch.delenv("EVOLUTION_AUTO_APPLY_ACK", raising=False)
        d = str(tmp_path / "ov")
        res = apply_and_verify(_proposal(), overrides_dir=d,
                               runner=lambda cmd: (True, "green"))
        assert res.status == "blocked"
        assert not os.path.exists(override_path(d, _proposal()))
        assert "EVOLUTION_AUTO_APPLY_DISABLED" in res.reason

    def test_production_cannot_be_opened(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EVOLUTION_ENABLED", "true")
        monkeypatch.setenv("EVOLUTION_AUTO_APPLY_ACK", "1")
        monkeypatch.setenv("APP_ENV", "prod")
        with pytest.raises(ProductionAutoApplyForbidden):
            authorize_auto_apply(actor="human:alice", reason="生产想开",
                                 data_dir=str(tmp_path / "gate"))
        res = apply_and_verify(_proposal(), overrides_dir=str(tmp_path / "ov"),
                               runner=lambda cmd: (True, ""),
                               auto_apply_ticket={"ticket_id": "x"})
        assert res.status == "blocked"
        assert "PRODUCTION_FORBIDDEN" in res.reason

    def test_explicit_ack_required_even_when_enabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EVOLUTION_ENABLED", "true")
        monkeypatch.delenv("EVOLUTION_AUTO_APPLY_ACK", raising=False)
        monkeypatch.delenv("APP_ENV", raising=False)
        with pytest.raises(AutoApplyDenied) as exc:
            authorize_auto_apply(actor="human:alice", reason="x",
                                 data_dir=str(tmp_path / "gate"))
        assert "EXPLICIT_ACK_REQUIRED" in str(exc.value)

    def test_ai_cannot_authorize(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EVOLUTION_ENABLED", "true")
        monkeypatch.setenv("EVOLUTION_AUTO_APPLY_ACK", "1")
        with pytest.raises(PermissionError):
            authorize_auto_apply(actor="ai:optimizer", reason="模型自己批准",
                                 data_dir=str(tmp_path / "gate"))

    def test_ticket_is_single_use_and_audited(self, tmp_path, monkeypatch):
        ticket = _grant(tmp_path, monkeypatch)
        d = str(tmp_path / "ov")
        first = apply_and_verify(_proposal(), overrides_dir=d,
                                 runner=lambda cmd: (True, "green"),
                                 auto_apply_ticket=ticket)
        assert first.status == "kept"
        second = apply_and_verify(_proposal(), overrides_dir=d,
                                  runner=lambda cmd: (True, "green"),
                                  auto_apply_ticket=ticket)
        assert second.status == "blocked"
        assert "TICKET_ALREADY_CONSUMED" in second.reason

        audit = (tmp_path / "gate" / "legacy_auto_apply.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        events = [json.loads(line) for line in audit]
        assert [e["event"] for e in events] == ["authorized", "consumed"]
        assert all(e["actor"] == "human:test" for e in events)

    def test_run_once_records_blocked_without_ticket(self, tmp_path, monkeypatch):
        monkeypatch.delenv("EVOLUTION_ENABLED", raising=False)
        monkeypatch.delenv("EVOLUTION_AUTO_APPLY_ACK", raising=False)
        import evolution.loop as loop_mod
        monkeypatch.setattr(loop_mod, "collect_from_stores", lambda limit=200: aggregate([
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3))
        d = str(tmp_path / "ov")
        store = _tmp_store(tmp_path)
        out = run_once(min_bad=1, overrides_dir=d,
                       llm_call=lambda m: json.dumps({"text": _valid_text()}),
                       runner=lambda cmd: (True, "green"), store=store)
        assert out["status"] == "blocked"
        assert "EVOLUTION_AUTO_APPLY_DISABLED" in out["reason"]
        assert not os.path.exists(os.path.join(d, "qa.cloud.json"))
        assert store.stats().get("blocked") == 1


# ============================================================
# 5. 循环编排
# ============================================================

def _tmp_store(tmp_path):
    """审计表落临时库 —— 绝不污染真实 data/evolution.db。"""
    return EvolutionStore(db_path=str(tmp_path / "evo_test.db"))


class TestLoop:
    def _patch_stores(self, monkeypatch, records):
        import evolution.loop as loop_mod
        monkeypatch.setattr(loop_mod, "collect_from_stores",
                            lambda limit=200: aggregate(records))

    def test_no_signal_when_below_threshold(self, monkeypatch, tmp_path):
        self._patch_stores(monkeypatch, [
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}])
        out = run_once(min_bad=5, store=_tmp_store(tmp_path))
        assert out["status"] == "no_signal"

    def test_dry_run_does_not_write(self, monkeypatch, tmp_path):
        self._patch_stores(monkeypatch, [
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3)
        d = str(tmp_path / "ov")
        out = run_once(min_bad=1, dry_run=True, overrides_dir=d,
                       llm_call=lambda m: json.dumps({"text": _valid_text()}),
                       store=_tmp_store(tmp_path))
        assert out["status"] == "proposed"
        assert not os.path.exists(os.path.join(d, "qa.cloud.json"))

    def test_kept_cycle(self, monkeypatch, tmp_path):
        self._patch_stores(monkeypatch, [
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3)
        d = str(tmp_path / "ov")
        out = run_once(min_bad=1, overrides_dir=d,
                       llm_call=lambda m: json.dumps({"text": _valid_text()}),
                       runner=lambda cmd: (True, "green"),
                       auto_apply_ticket=_grant(tmp_path, monkeypatch),
                       store=_tmp_store(tmp_path))
        assert out["status"] == "kept"

    def test_rejected_cycle_records_audit(self, monkeypatch, tmp_path):
        self._patch_stores(monkeypatch, [
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3)
        store = _tmp_store(tmp_path)
        out = run_once(min_bad=1, overrides_dir=str(tmp_path / "ov"),
                       llm_call=lambda m: "模型胡言乱语", store=store)
        assert out["status"] == "rejected"
        assert store.stats().get("rejected") == 1

    def test_llm_failure_does_not_raise(self, monkeypatch, tmp_path):
        self._patch_stores(monkeypatch, [
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3)

        def boom(_m):
            raise RuntimeError("API down")
        out = run_once(min_bad=1, overrides_dir=str(tmp_path / "ov"),
                       llm_call=boom, store=_tmp_store(tmp_path))
        assert out["status"] == "llm_failed"

    def test_pick_target_prefers_most_bad(self):
        sigs = {"qa": Signal("qa", bad_count=2),
                "diet_plan": Signal("diet_plan", bad_count=5)}
        assert pick_target(sigs, min_bad=1).func_type == "diet_plan"
        assert pick_target(sigs, min_bad=1, only="qa").func_type == "qa"


# ============================================================
# 6. 审计表
# ============================================================

class TestStore:
    def test_record_and_query(self, tmp_path):
        st = EvolutionStore(db_path=str(tmp_path / "evo.db"))
        st.record(func_type="qa", mode="cloud", version="evo-abc",
                  status="kept", bad_count=3, rationale="r1")
        st.record(func_type="qa", mode="cloud", version="evo-def",
                  status="reverted", bad_count=4, reason="门禁未通过")
        rows = st.recent(10)
        assert len(rows) == 2 and rows[0]["status"] == "reverted"
        assert st.kept_versions("qa", "cloud") == ["evo-abc"]
        assert st.stats() == {"kept": 1, "reverted": 1}


# ============================================================
# 7. 质量守卫（门禁抓不到的语义问题）
# ============================================================

class TestGuards:
    def test_verbatim_copy_rejected(self):
        """照抄样例（连续 ≥16 字）→ 拒。"""
        from evolution.guards import check_no_verbatim_copy
        long_q = "高血压患者能不能每天吃三个鸡蛋并且喝两杯牛奶"
        problems = check_no_verbatim_copy(
            "请参考这条：" + long_q + "。", [{"question": long_q, "answer": ""}])
        assert problems and "照抄" in problems[0]

    def test_paraphrase_passes_copy_guard(self):
        """改写不算照抄（守卫只抓连续长片段，不做语义判断）。"""
        from evolution.guards import check_no_verbatim_copy
        problems = check_no_verbatim_copy(
            _valid_text(), [{"question": "高血压能吃鸡蛋吗", "answer": "不能吃"}])
        assert problems == []

    def test_length_delta_rejected(self):
        from evolution.guards import check_length_delta
        base = _baseline()
        assert check_length_delta(base + "短补充", base) == []
        assert check_length_delta(base * 3, base), "整篇重写应被拒"

    def test_quality_gate_blocks_overfit_cycle(self, monkeypatch, tmp_path):
        """过拟合提案在写入前被质量守卫拦下（占位符正确，只有守卫能拦）。"""
        import evolution.loop as loop_mod
        long_q = "高血压患者能不能每天吃三个鸡蛋并且喝两杯牛奶"
        monkeypatch.setattr(loop_mod, "collect_from_stores", lambda limit=200: aggregate([
            {"func_type": "qa", "question": long_q, "answer": "可以", "reason": "错"}] * 3))
        overfit = _baseline() + "\n" + long_q + "\n"
        out = run_once(min_bad=1, overrides_dir=str(tmp_path / "ov"),
                       llm_call=lambda m: json.dumps({"text": overfit}),
                       store=_tmp_store(tmp_path))
        assert out["status"] == "rejected"
        assert "照抄" in out["detail"]
        assert not os.path.exists(os.path.join(str(tmp_path / "ov"), "qa.cloud.json"))

    def test_optimizer_unavailable_is_recorded(self, monkeypatch, tmp_path):
        """云端不可用 → llm_unavailable（不回落弱模型、不写文件）。"""
        import evolution.loop as loop_mod
        monkeypatch.setattr(loop_mod, "collect_from_stores", lambda limit=200: aggregate([
            {"func_type": "qa", "question": "q", "answer": "a", "reason": "r"}] * 3))

        def boom(_m):
            raise loop_mod.OptimizerUnavailable("云端 402 余额不足")
        out = run_once(min_bad=1, overrides_dir=str(tmp_path / "ov"),
                       llm_call=boom, store=_tmp_store(tmp_path))
        assert out["status"] == "llm_unavailable"
        assert not os.path.exists(os.path.join(str(tmp_path / "ov"), "qa.cloud.json"))


def test_repo_override_files_are_valid():
    """仓库里的 prompts/overrides/*.json 必须合法。

    这道断言此前完全缺失：覆盖文件写错占位符会让线上 .format() 抛 KeyError → 500，
    而所有单测全绿。现在它进常规套件，手工放的覆盖文件也会被守护。
    """
    d = os.path.join(PROJ_ROOT, "prompts", "overrides")
    ok, messages = verify_override_files(d)
    assert ok, "覆盖文件不合法：" + "；".join(messages)
