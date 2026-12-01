# -*- coding: utf-8 -*-
"""记忆端到端生命周期测试（docs/08-记忆测试方案.md 剧本 A-D）。

与 test_memory.py 的分工：
- test_memory.py 是**隔离单元**（逐函数、逐边界）；
- 本文件把"用户完整对话 → 沉淀 → 注入 prompt → 撤销 → 退休 → 删除"
  串成**确定性故事线**，不依赖真实 LLM，CI 必跑。

关键断言升级：不只看 injection_block 返回了字符串，而是走
mode_router._build_prompt_params 完整路径，验证记忆真进了发给模型的
prompt 参数（user_derived_context）。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from memory import store as mstore  # noqa: E402
from memory.extractor import extract_and_store  # noqa: E402
from memory.store import (  # noqa: E402
    KIND_CONSTRAINT,
    KIND_GOAL,
    KIND_HABIT,
    KIND_HEALTH,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    MemoryStore,
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = MemoryStore(db_path=str(tmp_path / "mem_lifecycle.db"))
    monkeypatch.setattr(mstore, "memory_store", s)
    return s


def _router():
    # 绕过 __init__（依赖注入为 None 不影响上下文拼装）
    from services.mode_router import ModeRouter
    return ModeRouter.__new__(ModeRouter)


def _prompt_context(uid, question=""):
    """走完整 prompt 参数构造，返回最终拼入的 user_derived_context。"""
    r = _router()
    params = r._build_prompt_params(
        "qa", "", user_id=uid, question=question)
    return params["user_derived_context"]


# ============================================================
# 剧本 D：记忆生命周期闭环（新增→去重→命中→退休→删除）
# ============================================================

class TestLifecycleLoop:
    def test_add_dedup_hit_retire_delete(self, store):
        uid = "u_life"
        # 1) 新增（经抽取→落库）
        assert extract_and_store("我对花生过敏", user_id=uid) == 1
        # 2) 重复同句幂等：不新增
        assert extract_and_store("我对花生过敏", user_id=uid) == 0
        assert store.stats(uid)["active"] == 1

        # 3) 注入命中计数
        ctx = _prompt_context(uid, question="推荐零食")
        mem = store.list(uid, kind=KIND_CONSTRAINT)[0]
        assert mem["hit_count"] >= 1

        # 4) 退休后不再注入
        assert store.retire(mem["id"]) is True
        assert store.list(uid, kind=KIND_CONSTRAINT) == []
        assert "花生" not in _prompt_context(uid, question="推荐零食")

        # 5) 隐私删除
        store.add(uid, "正在减脂", KIND_GOAL)
        assert store.delete_user(uid) >= 1
        assert store.stats(uid)["total"] == 0


# ============================================================
# 剧本 A：花生过敏 → 推荐场景注入
# ============================================================

class TestAllergyScenario:
    def test_allergy_reaches_prompt(self, store):
        uid = "u_allergy"
        extract_and_store("我对花生过敏", user_id=uid)
        # 用户问的是"零食"，字面没提过敏；安全底线必须无条件注入
        ctx = _prompt_context(uid, question="推荐个零食")
        assert "花生过敏" in ctx
        assert "【用户长期记忆】" in ctx

    def test_allergy_not_revoked_by_taste_change(self, store):
        uid = "u_allergy2"
        extract_and_store("我对花生过敏", user_id=uid)
        # 改口味 / 撤销全部忌口都不该动过敏（医学事实）
        extract_and_store("我现在不忌口了", user_id=uid)
        active = store.list(uid, kind=KIND_CONSTRAINT)
        assert len(active) == 1
        assert "过敏" in active[0]["content"]


# ============================================================
# 剧本 B：用户改主意（矛盾消解）
# ============================================================

class TestChangeOfMind:
    def test_revoke_retires_old_constraint(self, store):
        uid = "u_mind"
        extract_and_store("我不吃香菜", user_id=uid)
        # 陈述句撤销
        extract_and_store("我现在吃香菜了", user_id=uid)
        assert store.list(uid, kind=KIND_CONSTRAINT) == []
        assert "香菜" not in _prompt_context(uid, question="推荐个菜")

    def test_question_form_does_not_revoke(self, store):
        uid = "u_mind2"
        extract_and_store("我不吃香菜", user_id=uid)
        # 问句不撤销
        extract_and_store("香菜可以吃了吗", user_id=uid)
        active = store.list(uid, kind=KIND_CONSTRAINT)
        assert len(active) == 1

    def test_alt_phrasing_revoke(self, store):
        uid = "u_mind3"
        extract_and_store("我不吃牛肉", user_id=uid)
        extract_and_store("牛肉现在可以吃了", user_id=uid)
        assert store.list(uid, kind=KIND_CONSTRAINT) == []


# ============================================================
# 剧本 C：问病不得病（回归点）
# ============================================================

class TestQuestionNotDisease:
    def test_asking_about_disease_not_tagged(self, store):
        uid = "u_q"
        # 提问不得病
        assert extract_and_store("糖尿病能吃香蕉吗", user_id=uid) == 0
        assert store.list(uid, kind=KIND_HEALTH) == []

    def test_first_person_declaration_tagged(self, store):
        uid = "u_d"
        assert extract_and_store("我查出了糖尿病", user_id=uid) == 1
        health = store.list(uid, kind=KIND_HEALTH)
        assert len(health) == 1
        assert "糖尿病" in health[0]["content"]


# ============================================================
# 补充：多类记忆同存时安全记忆不被挤出
# ============================================================

class TestSafetyNotFlooded:
    def test_constraint_survives_habit_flood(self, store, monkeypatch):
        """习惯灌入很多条，过敏/禁忌仍须注入（安全面=注入面）。"""
        from config.settings import settings
        uid = "u_flood"
        store.add(uid, "对花生过敏", KIND_CONSTRAINT)
        # 灌入 ≥ cold_min 条习惯，触发热冷分层
        for i in range(10):
            store.add(uid, f"习惯晚上吃水果{i}", KIND_HABIT)
        ctx = _prompt_context(uid, question="推荐个零食")
        assert "花生过敏" in ctx
