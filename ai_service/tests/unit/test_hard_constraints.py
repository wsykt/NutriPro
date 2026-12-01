# -*- coding: utf-8 -*-
"""硬约束与记忆生命周期（docs/216）。

覆盖验收链路：
1. 记住过敏 → 含过敏原食谱被拦（说明约束 + 命中食材）
2. 删除记忆 → 不再拦该过敏原；档案硬约束仍然生效
3. 失效/到期记忆不参与推理
4. 约束读取失败 → 保守拒绝
5. 写入留来源与时间；支持更正/删除/失效
"""
import pytest

from guardrails.hard_constraints import (
    constraint_fingerprint,
    enforce_hard_constraints,
)
from guardrails.pipeline import GuardrailPipeline
from memory import store as store_module
from memory.store import MemoryStore

UID = "u216"


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    instance = MemoryStore(tmp_path / "memory.db")
    monkeypatch.setattr(store_module, "memory_store", instance)
    return instance


def _peanut_meal():
    return {
        "meal_plan": [{
            "name": "花生酱拌面",
            "ingredients": [{"name": "花生酱"}, {"name": "面条"}],
        }],
        "tips": ["花生过敏者请避开花生制品"],
    }


def test_allergy_memory_blocks_and_explains(mem):
    rec = mem.add(UID, "对花生过敏", "constraint",
                  source="chat_statement", source_text="我对花生过敏")
    assert rec and rec["source_text"] == "我对花生过敏"
    assert rec["created_at"]

    result = enforce_hard_constraints(
        _peanut_meal(), user_id=UID, func_type="food_recommend")
    assert result.blocked is True
    assert result.reason == "violation"
    assert "对花生过敏" in result.message
    assert "花生" in result.message
    assert any(v.ingredient == "花生" for v in result.violations)


def test_safe_warning_is_not_blocked(mem):
    mem.add(UID, "对花生过敏", "constraint")
    safe = "您对花生过敏，建议避免花生及其制品，可用瓜子替代。"
    result = enforce_hard_constraints(safe, user_id=UID, func_type="qa")
    assert result.blocked is False

    unsafe = "可以试试花生酱拌面，味道很好。"
    result = enforce_hard_constraints(unsafe, user_id=UID, func_type="qa")
    assert result.blocked is True


def test_delete_memory_stops_blocking_but_profile_constraint_remains(mem):
    """演示链路：记忆删除只移除该来源，硬约束引擎本身仍然生效。"""
    profile = {"allergic_foods": "海鲜"}
    rec = mem.add(UID, "对花生过敏", "constraint")
    assert enforce_hard_constraints(
        _peanut_meal(), user_id=UID, user_profile=profile,
        func_type="food_recommend").blocked is True

    assert mem.delete(rec["id"], user_id=UID) is True

    # 花生不再被拦截（记忆已删除）
    assert enforce_hard_constraints(
        _peanut_meal(), user_id=UID, user_profile=profile,
        func_type="food_recommend").blocked is False

    # 档案里的海鲜过敏仍在拦截 → 证明硬约束不是靠记忆开关
    shrimp = {"meal_plan": [{"name": "白灼虾", "ingredients": ["虾"]}]}
    result = enforce_hard_constraints(
        shrimp, user_id=UID, user_profile=profile, func_type="food_recommend")
    assert result.blocked is True
    assert "海鲜" in result.message


def test_expired_memory_not_used(mem):
    rec = mem.add(UID, "对花生过敏", "constraint")
    assert mem.expire(rec["id"], user_id=UID, reason="已确认误记")
    assert enforce_hard_constraints(
        _peanut_meal(), user_id=UID, func_type="food_recommend").blocked is False
    # 列表默认不再展示失效记忆
    assert all(r["id"] != rec["id"] for r in mem.list(UID))


def test_fail_closed_when_store_unavailable(mem, monkeypatch):
    mem.add(UID, "对花生过敏", "constraint")

    def boom(*args, **kwargs):
        raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(mem, "list", boom)
    result = enforce_hard_constraints(
        _peanut_meal(), user_id=UID, func_type="food_recommend")
    assert result.blocked is True
    assert result.reason == "constraint_unavailable"
    assert "保守拒绝" in result.message


def test_disease_contraindication(mem):
    mem.add(UID, "患有糖尿病", "health")
    payload = {"daily_plan": [{"food": "蜂蜜柚子茶"}]}
    result = enforce_hard_constraints(
        payload, user_id=UID, func_type="diet_plan")
    assert result.blocked is True
    assert "糖尿病" in result.message
    assert "蜂蜜" in result.message


def test_unknown_allergen_still_checked(mem):
    mem.add(UID, "对腰果过敏", "constraint")
    assert enforce_hard_constraints(
        {"meal_plan": [{"name": "腰果鸡丁"}]},
        user_id=UID, func_type="food_recommend").blocked is True


def test_update_memory_and_ownership(mem):
    rec = mem.add(UID, "不吃香菜", "constraint")
    updated = mem.update(rec["id"], user_id=UID, content="对香菜过敏")
    assert updated and updated["content"] == "对香菜过敏"
    assert updated["updated_at"]
    assert mem.update(rec["id"], user_id="other", content="对葱过敏") is None

    # 更正后立即参与硬约束
    assert enforce_hard_constraints(
        {"meal_plan": [{"name": "香菜拌牛肉"}]},
        user_id=UID, func_type="food_recommend").blocked is True


def test_delete_requires_owner(mem):
    rec = mem.add(UID, "对花生过敏", "constraint")
    assert mem.delete(rec["id"], user_id="other") is False
    assert mem.delete(rec["id"], user_id=UID) is True
    assert mem.get(rec["id"]) is None


def test_cache_fingerprint_changes_after_delete(mem):
    before = constraint_fingerprint(UID)
    rec = mem.add(UID, "对花生过敏", "constraint")
    with_memory = constraint_fingerprint(UID)
    assert before != with_memory
    mem.delete(rec["id"], user_id=UID)
    assert constraint_fingerprint(UID) == before


def test_orchestrator_and_dispatcher_surface_block_message(mem):
    """输出点接线：编排层返回拦截结构，聊天正文拿到可读说明。"""
    from agent.dispatcher import capability_text
    from agent.orchestrator import AgentOrchestrator

    mem.add(UID, "对花生过敏", "constraint")
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch._validator = None
    blocked = orch._validate_and_guard(
        "food_recommend", "food_recommend", _peanut_meal(),
        False, None, {"user_id": UID})
    assert blocked["hard_constraint_blocked"] is True
    text = capability_text("food_recommend", blocked)
    assert text and "对花生过敏" in text and "花生" in text


def test_guardrail_pipeline_blocks_and_keeps_message(mem):
    mem.add(UID, "对花生过敏", "constraint")
    pipeline = GuardrailPipeline(validator=None)
    pipeline._validator_resolved = True
    pipeline._validator = None
    outcome = pipeline.guard_output(
        _peanut_meal(), func_type="food_recommend", user_id=UID,
        source="test")
    assert outcome.blocked is True
    assert "对花生过敏" in str(outcome.payload)
    assert outcome.audit["hard_constraint"]["reason"] == "violation"

    # 通用护栏开关关闭时，硬约束仍然不能被降级
    off = GuardrailPipeline(validator=None, enabled=False)
    off._validator_resolved = True
    off_outcome = off.guard_output(
        _peanut_meal(), func_type="food_recommend", user_id=UID,
        source="test_disabled")
    assert off_outcome.blocked is True
