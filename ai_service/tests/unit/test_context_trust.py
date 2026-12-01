# -*- coding: utf-8 -*-
"""上下文可信度分层（docs/204）关键行为测试。

覆盖三条硬约束：
1. 用户更正覆盖旧记忆/旧档案，且覆盖有据可查；
2. 缺失不被推断填成具体值（缺失不等于 0 / 没有）；
3. 四类内容在模型上下文中可区分，并可观测。
"""

import pytest

from context.trust import (
    MISSING_FETCH_FAILED,
    TIER_CONFIRMED_MEMORY,
    TIER_DERIVED,
    TIER_MISSING,
    TIER_USER_STATED,
    ContextEnvelope,
    apply_user_corrections,
    build_envelope,
    build_router_context,
)


SNAPSHOT = {
    "profile": {
        "gender": "男",
        "age": 30,
        "height_cm": 175,
        "weight_kg": 70,
        "crowd_type": "普通成人",
        "allergic_foods": ["花生"],
    }
}


def _sections(text: str) -> dict:
    """把渲染文本按【...】小节切分，便于断言"旧值只出现在冲突裁决里"。"""
    result, current = {}, ""
    for line in text.splitlines():
        if line.startswith("【") and line.endswith("】"):
            current = line.strip("【】")
            result[current] = []
        elif current:
            result[current].append(line)
    return {k: "\n".join(v) for k, v in result.items()}


def test_four_tiers_are_distinguishable():
    env = build_envelope(
        message="我体重62kg，最近想减脂",
        health_snapshot=SNAPSHOT,
        memory_block="【用户长期记忆】\n- 禁忌：不吃香菜\n- 目标：减脂",
        inject_memory=False,
    )
    text = env.render()
    sections = _sections(text)
    assert "A 用户明确陈述/记录" in sections
    assert "B 已确认记忆" in sections
    assert "C 系统推导（不是用户事实）" in sections
    assert "D 缺失（未记录/未取到）" in sections
    # A/B/C/D 各自内容不串层
    assert "本轮陈述：体重=62kg" in sections["A 用户明确陈述/记录"]
    assert "不吃香菜" in sections["B 已确认记忆"]
    assert "BMI=" in sections["C 系统推导（不是用户事实）"]
    assert "今日饮食" in sections["D 缺失（未记录/未取到）"]
    assert "本轮陈述：" not in sections["B 已确认记忆"]


def test_user_correction_overrides_old_memory_with_audit_trail():
    env = build_envelope(
        message="我现在吃香菜了",
        health_snapshot=SNAPSHOT,
        memory_block="【用户长期记忆】\n- 禁忌：不吃香菜",
        inject_memory=False,
    )
    text = env.render()
    before_conflict = text.split("【冲突裁决（有据可查）】")[0]

    # 旧记忆不能继续出现在生效区（B 层）
    assert "不吃香菜" not in before_conflict
    # 但冲突裁决必须说明被覆盖的旧值与规则
    assert "不吃香菜" in text
    conflict = next(c for c in env.conflicts if c.key == "diet.avoid.香菜")
    assert conflict.decision == "override"
    assert conflict.rule == "user_correction_over_memory"
    assert conflict.winner.tier == TIER_USER_STATED
    assert conflict.loser.tier == TIER_CONFIRMED_MEMORY


def test_user_correction_overrides_old_profile_and_rederives():
    env = build_envelope(
        message="我体重改成62kg了",
        health_snapshot=SNAPSHOT,
        inject_memory=False,
    )
    text = env.render()
    sections = _sections(text)
    # 生效区只保留新值，推导也按新值
    assert "体重62" in sections["A 用户明确陈述/记录"]
    assert "体重：70kg" not in sections["A 用户明确陈述/记录"]
    assert "BMI=20.2" in sections["C 系统推导（不是用户事实）"]
    # 旧值与规则进冲突裁决
    conflict = next(c for c in env.conflicts if c.key == "profile.weight_kg")
    assert conflict.decision == "override"
    assert float(conflict.loser.value) == 70.0
    assert float(conflict.winner.value) == 62.0
    assert conflict.rule in ("explicit_over_implicit", "newer_over_older")


def test_missing_is_explicit_and_never_filled_with_zero():
    snapshot = {"profile": {"gender": "男", "age": 30, "height_cm": 175, "weight_kg": 70}}
    env = build_envelope(message="我今天吃了什么？", health_snapshot=snapshot,
                         inject_memory=False)
    text = env.render()
    sections = _sections(text)
    missing = sections["D 缺失（未记录/未取到）"]
    assert "无记录" in missing or "未采集" in missing
    assert "空记录不等于 0 摄入" in missing
    assert "不代表 0 次运动" in missing
    # 不允许把缺失写成 0 次 / 0 摄入
    assert "0次" not in text
    assert "0 次运动" not in text.replace("不代表 0 次运动", "")
    # 推导可以存在，但必须标注输入不完整/默认值
    derived = sections["C 系统推导（不是用户事实）"]
    assert "默认 1.2" in derived
    assert "不是观测结果" in derived


def test_derived_value_cannot_clear_missing_flag():
    env = ContextEnvelope()
    env.add(TIER_DERIVED, "derived.tdee", value=1800,
            text="TDEE≈1800kcal", source="derived", scope="derived")
    env.add_missing("derived.tdee", "fetch_failed", scope="derived",
                    text="近7日运动：未取到（工具失败）")
    env.resolve()
    text = env.render()
    assert "未取到" in text
    # 缺失项仍在 D 层；推导项被标记 incomplete
    missing_items = [it for it in env.items if it.tier == TIER_MISSING]
    assert missing_items
    derived = next(it for it in env.items if it.key == "derived.tdee")
    assert derived.incomplete is True


def test_health_restriction_conflict_requires_confirmation():
    env = build_envelope(
        message="我现在能吃花生了",
        health_snapshot=SNAPSHOT,
        memory_block="【用户长期记忆】\n- 禁忌：对花生过敏",
        inject_memory=False,
    )
    text = env.render()
    assert "需人工确认" in text
    conflicts = [c for c in env.conflicts if c.key == "health.allergy.花生"]
    assert conflicts
    assert all(c.decision == "needs_confirmation" for c in conflicts)
    # 过敏限制不能被静默解除：旧约束仍可见
    assert "对花生过敏" in text
    assert "现在可以吃花生" in text


def test_agreeing_profile_and_memory_is_not_a_current_contradiction():
    """档案与记忆表述同一过敏原，不是"本轮相反表述"，不得伪造冲突留痕。"""
    env = build_envelope(
        message="今天吃什么好",
        health_snapshot=SNAPSHOT,
        memory_block="【用户长期记忆】\n- 禁忌：对花生过敏",
        inject_memory=False,
    )
    text = env.render()
    assert "本轮出现相反表述" not in text
    assert "health_restriction_conflict_requires_confirmation" not in [
        c.rule for c in env.conflicts]
    # 过敏在 A 层只出现一次（冲突裁决里引用旧记忆不算重复注入）
    a_section = text.split("【A 用户明确陈述/记录】", 1)[1].split("【B", 1)[0]
    assert a_section.count("过敏食物：花生") == 1
    assert "对花生过敏" not in a_section


def test_tool_failure_does_not_erase_user_statement():
    """工具失败只进 D 层，不能抹掉用户本轮声明。"""
    env = build_envelope(
        message="我体重62kg",
        health_snapshot=SNAPSHOT,
        personal={"meta": {"failed": ["diet"]}, "context_text": ""},
        memory_block="", inject_memory=False,
    )
    text = env.render()
    assert "体重=62kg" in text
    assert "本次未取到（工具失败，不等于没有）" in text
    assert MISSING_FETCH_FAILED in [
        it.state for it in env.items if it.tier == TIER_MISSING]


def test_report_entry_gets_same_four_tier_context():
    """周报入口走同一装配函数，且能接收本轮更正。"""
    from services.mode_router import mode_router

    fixed, applied = apply_user_corrections(SNAPSHOT, "我体重改成62kg了")
    text = mode_router._build_trusted_user_context(
        user_id=1, current_message="我体重改成62kg了",
        user_profile=fixed.get("profile", {}), health_snapshot=fixed,
        applied_corrections=applied, inject_memory=False,
    )
    assert "【A 用户明确陈述/记录】" in text
    assert "体重62.0kg" in text.split("【冲突裁决", 1)[0]


def test_apply_user_corrections_does_not_mutate_input():
    original = {"profile": dict(SNAPSHOT["profile"])}
    fixed, corrections = apply_user_corrections(original, "我体重改成62kg了")
    assert original["profile"]["weight_kg"] == 70  # 入参不被改
    assert fixed["profile"]["weight_kg"] == 62
    assert corrections[0]["old"] == 70
    assert corrections[0]["new"] == 62


def test_hypothetical_statement_is_not_written_to_profile():
    fixed, corrections = apply_user_corrections(
        SNAPSHOT, "体重70kg的人每天需要多少热量？")
    assert fixed is SNAPSHOT
    assert corrections == []


def test_envelope_is_observable():
    env = build_envelope(
        message="我体重62kg",
        health_snapshot=SNAPSHOT,
        memory_block="【用户长期记忆】\n- 目标：减脂",
        inject_memory=False,
    )
    data = env.to_dict(include_render=True)
    assert data["tiers"][TIER_USER_STATED] >= 1
    assert data["tiers"][TIER_CONFIRMED_MEMORY] >= 1
    assert data["tiers"][TIER_DERIVED] >= 1
    assert data["tiers"][TIER_MISSING] >= 1
    assert data["fingerprint"]
    assert data["rendered"] == env.render()
    trace = env.to_trace_fields()
    assert trace["ctx_trust_fingerprint"] == data["fingerprint"]
    assert trace["ctx_trust_conflicts"] == len(env.conflicts)


def test_build_router_context_injects_memory_once(monkeypatch):
    calls = []

    def fake_injection_block(user_id, question=""):
        calls.append((user_id, question))
        return "【用户长期记忆】\n- 禁忌：不吃香菜"

    monkeypatch.setattr("memory.injection_block", fake_injection_block)
    text = build_router_context(
        user_id=7,
        current_message="我现在吃香菜了",
        health_snapshot=SNAPSHOT,
        user_profile=SNAPSHOT["profile"],
    )
    assert calls and calls[0][0] == 7
    assert "【A 用户明确陈述/记录】" in text
    assert "【B 已确认记忆】" in text
    assert "【C 系统推导（不是用户事实）】" in text
    assert "【D 缺失（未记录/未取到）】" in text
    # 旧忌口被本轮更正覆盖：只允许出现在冲突裁决
    head = text.split("【冲突裁决（有据可查）】")[0]
    assert "不吃香菜" not in head
    assert "不吃香菜" in text


def test_orchestrator_build_context_returns_text_with_envelope():
    from agent.orchestrator import AgentOrchestrator

    orch = AgentOrchestrator()
    ctx = orch._build_context(
        0, SNAPSHOT, message="我体重改成62kg了", inject_memory=False)
    # 保持 str 契约，同时可拿到信封观测
    assert isinstance(ctx, str)
    assert "【A 用户明确陈述/记录】" in ctx
    assert getattr(ctx, "envelope", None) is not None
    meta = orch._context_trust_meta()
    assert meta and meta["fingerprint"]
    assert meta["rendered"] == ctx


def test_same_input_same_revision_is_reproducible():
    """同输入同版本 → 相同渲染与指纹（可复现，不随调用顺序漂移）。"""
    kwargs = dict(message="我体重62kg", health_snapshot=SNAPSHOT,
                  memory_block="【用户长期记忆】\n- 目标：减脂",
                  inject_memory=False)
    a, b = build_envelope(**kwargs), build_envelope(**kwargs)
    assert a.render() == b.render()
    assert a.fingerprint() == b.fingerprint()
    assert a.to_dict()["tiers"] == b.to_dict()["tiers"]


def test_different_subject_does_not_mix_memory(monkeypatch):
    """换 subject 不串记忆：记忆按 user_id 检索，信封标注 subject。"""
    def fake_injection_block(user_id, question=""):
        return ("【用户长期记忆】\n- 目标：减脂" if int(user_id) == 1
                else "【用户长期记忆】\n- 目标：增肌")

    monkeypatch.setattr("memory.injection_block", fake_injection_block)
    t1 = build_router_context(user_id=1, current_message="我想怎么吃",
                              health_snapshot=SNAPSHOT,
                              user_profile=SNAPSHOT["profile"])
    t2 = build_router_context(user_id=2, current_message="我想怎么吃",
                              health_snapshot=SNAPSHOT,
                              user_profile=SNAPSHOT["profile"])
    assert "减脂" in t1 and "增肌" not in t1
    assert "增肌" in t2 and "减脂" not in t2
    from context.trust import get_last_envelope
    assert get_last_envelope().subject_id == 2


def test_today_period_uses_business_timezone_across_midnight(monkeypatch):
    """UTC 16:30 = 东八区次日 00:30：日期必须取东八区当天，不能写成昨天。"""
    from datetime import datetime as real_datetime, timezone as real_timezone
    from context import trust as trust_mod

    class FakeDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = real_datetime(2026, 11, 13, 16, 30, tzinfo=real_timezone.utc)
            return fixed.astimezone(tz) if tz else fixed

    monkeypatch.setattr(trust_mod, "datetime", FakeDateTime)
    period = trust_mod._today_period({})
    assert period["start"] == "2026-11-14"
    assert period["end"] == "2026-11-14"
    assert period["timezone"] == "Asia/Shanghai"
