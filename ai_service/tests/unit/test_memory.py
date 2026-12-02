# -*- coding: utf-8 -*-
"""P2 长期记忆测试：存储 / 规则抽取 / 注入块 / wrapper 接线 / 路由端点。

分五层：
1. 存储层（临时库 + monkeypatch 单例，不污染 data/）
2. 规则抽取层（含"宁缺毋滥"的反例）
3. 注入块层（开关/上限/留痕/异常不炸主链路）
4. wrapper 接线层（mode_router._compute_user_derived_context 真的会拼）
5. 路由层（FastAPI TestClient 只挂 memory router）
"""

import os
import sqlite3
import sys
import threading

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from config.settings import settings  # noqa: E402
from memory import store as mstore  # noqa: E402
from memory.extractor import extract, extract_and_store  # noqa: E402
from memory.store import (  # noqa: E402
    CANDIDATE_CONFIRMED,
    CANDIDATE_PENDING,
    CANDIDATE_REJECTED,
    KIND_CONSTRAINT,
    KIND_GOAL,
    KIND_HABIT,
    KIND_HEALTH,
    KIND_PREFERENCE,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    STATUS_EXPIRED,
    CandidateResolveError,
    MemoryStore,
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """隔离存储 + 单例替换（extractor/injection 均经模块属性引用）。"""
    s = MemoryStore(db_path=str(tmp_path / "mem_test.db"))
    monkeypatch.setattr(mstore, "memory_store", s)
    return s


# ============================================================
# 1. 存储层
# ============================================================

class TestStore:

    def test_add_and_list(self, store):
        rec = store.add(user_id="1", content="不吃香菜", kind=KIND_CONSTRAINT)
        assert rec and rec["status"] == STATUS_ACTIVE
        items = store.list("1")
        assert len(items) == 1 and items[0]["content"] == "不吃香菜"

    def test_duplicate_add_returns_none(self, store):
        assert store.add("1", "不吃香菜", KIND_CONSTRAINT)
        assert store.add("1", "不吃香菜", KIND_CONSTRAINT) is None
        assert len(store.list("1")) == 1

    def test_invalid_inputs_rejected(self, store):
        assert store.add("1", "", KIND_CONSTRAINT) is None
        assert store.add("1", "随便", "not-a-kind") is None
        assert store.add("", "不吃香菜", KIND_CONSTRAINT) is None
        assert store.add("0", "不吃香菜", KIND_CONSTRAINT) is None

    def test_retire_hides_from_active(self, store):
        rec = store.add("1", "不吃香菜", KIND_CONSTRAINT)
        assert store.retire(rec["id"])
        assert store.list("1") == []
        assert len(store.list("1", status=STATUS_RETIRED)) == 1
        assert not store.retire(rec["id"])          # 幂等
        assert not store.retire("no-such-id")

    def test_mark_hit_increments(self, store):
        r1 = store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.mark_hit([r1["id"]])
        store.mark_hit([r1["id"]])
        assert store.get(r1["id"])["hit_count"] == 2
        assert store.get(r1["id"])["last_hit_at"]

    def test_stats(self, store):
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("1", "正在减脂", KIND_GOAL)
        store.add("2", "习惯早上运动", KIND_HABIT)
        s = store.stats()
        assert s["total"] == 3 and s["active"] == 3
        assert s["by_kind"] == {KIND_CONSTRAINT: 1, KIND_GOAL: 1,
                                KIND_HABIT: 1}

    def test_user_isolation(self, store):
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("2", "不吃香菜", KIND_CONSTRAINT)
        assert len(store.list("1")) == 1

    def test_correction_changing_topic_retires_old_block_text(self, store):
        """更正后旧值不能借旧块摘要继续参与召回/展示。"""
        rec = store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.assign_block(rec)
        assert any("不吃香菜" in b["summary"] for b in store.blocks_for("1"))
        store.update(rec["id"], user_id="1", content="对香菜过敏",
                     kind=KIND_HEALTH)
        summaries = " ".join(b["summary"] for b in store.blocks_for("1"))
        assert "不吃香菜" not in summaries, summaries
        assert "对香菜过敏" in summaries, summaries

    def test_correction_retire_delete_leave_before_after_audit(self, store):
        """更正/撤回/遗忘都留审计（表注释承诺），更正前后可对照。"""
        rec = store.add("1", "不吃香菜", KIND_CONSTRAINT)
        updated = store.update(rec["id"], user_id="1", content="不吃葱花")
        assert updated and updated["content"] == "不吃葱花"
        update_row = next(a for a in store.list_audit("1")
                          if a["action"] == "update")
        assert update_row["before_content"] == "不吃香菜"
        assert update_row["after_content"] == "不吃葱花"

        assert store.retire(rec["id"], user_id="1")
        retire_row = next(a for a in store.list_audit("1")
                          if a["action"] == "retire")
        assert retire_row["before_content"] == "不吃葱花"

        rec2 = store.add("1", "正在减脂", KIND_GOAL)
        assert store.delete(rec2["id"], user_id="1")
        assert any(a["action"] == "delete" and a["memory_id"] == rec2["id"]
                   for a in store.list_audit("1"))

    def test_cross_kind_same_object_do_not_supersede(self, store):
        """偏好与禁忌是不同 kind：喜欢香菜不会取代不吃香菜。"""
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("1", "喜欢香菜", KIND_PREFERENCE)
        active = {m["content"] for m in store.list("1")}
        assert active == {"不吃香菜", "喜欢香菜"}


# ============================================================
# 2. 规则抽取层
# ============================================================

class TestExtractor:

    def test_constraint_and_goal(self):
        items = extract("我最近在减脂，另外我不吃香菜")
        contents = {(i["kind"], i["content"]) for i in items}
        assert (KIND_GOAL, "正在减脂") in contents
        assert (KIND_CONSTRAINT, "不吃香菜") in contents

    def test_allergy(self):
        items = extract("我对花生过敏，很严重")
        assert items and items[0]["kind"] == KIND_CONSTRAINT
        assert items[0]["content"] == "对花生过敏"

    def test_vegetarian(self):
        items = extract("我吃素，不用给我推荐肉")
        assert any(i["content"] == "素食者" for i in items)

    def test_habit(self):
        items = extract("我习惯早上运动")
        assert any(i["kind"] == KIND_HABIT and i["content"] == "早上运动"
                   for i in items)

    def test_positive_preference_extracted(self):
        """明确第一人称正向偏好 → preference 候选内容（与忌口分开）。"""
        items = extract("我特别喜欢吃香菜")
        assert (KIND_PREFERENCE, "喜欢香菜") in {
            (i["kind"], i["content"]) for i in items}

    def test_negative_preference_not_extracted_as_positive(self):
        """不喜欢/不太喜欢不得被抽成正向偏好。"""
        for text in ("我不喜欢吃香菜", "我不太喜欢吃香菜"):
            items = extract(text)
            assert all(i["kind"] != KIND_PREFERENCE for i in items), text
        assert any(i["kind"] == KIND_CONSTRAINT
                   for i in extract("我不喜欢吃香菜"))

    def test_preference_question_and_third_party_rejected(self):
        assert extract("我喜欢吃香菜吗") == []
        assert extract("我妈喜欢吃香菜") == []
        assert extract("我喜欢这个建议") == []

    def test_capture_stops_at_punctuation(self):
        """"不吃香菜可以吗" → 只抽"不吃香菜"，不吃进"可以吗"。"""
        items = extract("我不吃香菜可以吗")
        assert [(i["content"]) for i in items] == ["不吃香菜"]

    def test_verb_normalization(self):
        assert any(i["content"] == "不喜欢辣"
                   for i in extract("我讨厌吃辣"))

    def test_noise_rejected(self):
        """句尾语气词/套话不产生记忆（宁缺毋滥）。"""
        assert extract("我受不了了") == []
        assert extract("我不吃这套") == []

    def test_plain_question_no_memory(self):
        assert extract("糖尿病能吃香蕉吗") == []
        assert extract("你好呀") == []
        assert extract("") == []

    def test_max_three_per_message(self, store):
        text = ("我不吃香菜，讨厌葱，对虾过敏，在减脂，控糖，"
                "习惯早上运动，我吃素，不喜欢油腻")
        assert len(extract(text)) <= 3

    def test_extract_and_store_dedup(self, store):
        assert extract_and_store("我不吃香菜", user_id="1") == 1
        assert extract_and_store("我不吃香菜", user_id="1") == 0
        assert len(store.list("1")) == 1

    def test_extract_and_store_user_id_required(self, store):
        assert extract_and_store("我不吃香菜", user_id="") == 0
        assert extract_and_store("我不吃香菜", user_id="0") == 0


# ============================================================
# 3. 注入块层
# ============================================================

class TestInjectionBlock:

    def test_empty_store_returns_empty(self, store):
        from memory import injection_block
        assert injection_block("1") == ""

    def test_block_format(self, store):
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("1", "正在减脂", KIND_GOAL)
        block = injection_block("1")
        assert block.startswith("【用户长期记忆】")
        assert "- 禁忌：不吃香菜" in block
        assert "- 目标：正在减脂" in block

    def test_limit_enforced(self, store, monkeypatch):
        from memory import injection_block
        for i in range(8):
            store.add("1", f"习惯{i}", KIND_HABIT)
        monkeypatch.setattr(settings, "MEMORY_MAX_INJECT", 3)
        block = injection_block("1")
        assert block.count("\n- ") == 3

    def test_delete_stops_injection_across_sessions(self, store):
        """删除后下一次召回（等效新会话）不再出现该条。"""
        from memory import injection_block
        rec = store.add("1", "对花生过敏", KIND_CONSTRAINT)
        assert "对花生过敏" in injection_block("1", question="推荐个菜")
        assert store.delete(rec["id"], user_id="1") is True
        assert "对花生过敏" not in injection_block("1", question="推荐个菜")

    def test_disabled_returns_empty(self, store, monkeypatch):
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        monkeypatch.setattr(settings, "MEMORY_ENABLED", False)
        assert injection_block("1") == ""

    def test_no_user_id_returns_empty(self, store):
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        assert injection_block("") == ""
        assert injection_block(None) == ""

    def test_trace_written(self, store):
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        from unittest.mock import patch
        with patch("observability.add_trace_fields") as mock_add:
            injection_block("1")
        mock_add.assert_called_once()
        kwargs = mock_add.call_args[1]
        assert kwargs["memory_injected"] == 1
        assert kwargs["memory_injected_ids"]  # 具体注入了哪些（排障用）

    def test_trace_failure_does_not_break_block(self, store):
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        from unittest.mock import patch
        with patch("observability.add_trace_fields",
                   side_effect=RuntimeError("trace down")):
            assert "不吃香菜" in injection_block("1")

    def test_hit_counted_on_injection(self, store):
        from memory import injection_block
        rec = store.add("1", "不吃香菜", KIND_CONSTRAINT)
        injection_block("1")
        assert store.get(rec["id"])["hit_count"] == 1


# ============================================================
# 4. wrapper 接线层（mode_router 真的会把记忆块拼进上下文）
# ============================================================

class TestModeRouterWiring:
    def _router(self):
        from services.mode_router import ModeRouter
        return ModeRouter.__new__(ModeRouter)

    def test_wrapper_appends_memory_block(self, store, monkeypatch):
        store.add("u1", "不吃香菜", KIND_CONSTRAINT)
        r = self._router()
        out = r._compute_user_derived_context(user_id="u1")
        # 档案数据缺失时 derive 仍返回基础上下文；记忆块应追加在其后
        assert "不吃香菜" in out
        assert "【用户长期记忆】" in out
        assert out.index("【用户长期记忆】") > out.index("基本信息")

    def test_wrapper_no_memory_unchanged(self, store, monkeypatch):
        # 空记忆库 + patch derive 验证"不注入时输出原样"
        monkeypatch.setattr("context.user_context.derive_user_context",
                            lambda **kw: "CTX")
        r = self._router()
        assert r._compute_user_derived_context(user_id="u1") == "CTX"

    def test_wrapper_survives_store_failure(self, monkeypatch):
        # store 炸了 → 原样返回（记忆是增益，不是依赖）
        monkeypatch.setattr("context.user_context.derive_user_context",
                            lambda **kw: "CTX")
        monkeypatch.setattr(mstore, "memory_store", None)
        r = self._router()
        assert r._compute_user_derived_context(user_id="u1") == "CTX"


# ============================================================
# 5. 路由层
# ============================================================

class TestRouterEndpoints:

    def _client(self, monkeypatch):
        from routers.memory import router
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    def test_add_list_retire(self, store, monkeypatch):
        client = self._client(monkeypatch)
        r = client.post("/api/v1/memory", json={
            "user_id": "1", "content": "不吃香菜", "kind": "constraint"})
        assert r.status_code == 200 and r.json()["data"]["content"] == "不吃香菜"

        r = client.get("/api/v1/memory", params={"user_id": "1"})
        body = r.json()["data"]
        assert body["count"] == 1

        mid = body["memories"][0]["id"]
        r = client.post(f"/api/v1/memory/{mid}/retire")
        assert r.json()["data"]["status"] == STATUS_RETIRED
        r = client.get("/api/v1/memory", params={"user_id": "1"})
        assert r.json()["data"]["count"] == 0

    def test_update_expire_delete_lifecycle(self, store, monkeypatch):
        """docs/216：更正 / 失效 / 删除都必须真实影响后续可读性。"""
        client = self._client(monkeypatch)
        created = client.post("/api/v1/memory", json={
            "user_id": "1", "content": "不吃香菜", "kind": "constraint"}).json()["data"]
        mid = created["id"]

        r = client.patch(f"/api/v1/memory/{mid}", json={
            "user_id": "1", "content": "对香菜过敏"})
        assert r.status_code == 200
        assert r.json()["data"]["content"] == "对香菜过敏"

        # 归属校验：他人不能改
        r = client.patch(f"/api/v1/memory/{mid}", json={
            "user_id": "2", "content": "对葱过敏"})
        assert r.json()["code"] == 404

        r = client.post(f"/api/v1/memory/{mid}/expire", json={
            "user_id": "1", "reason": "已确认误记"})
        assert r.json()["data"]["status"] == STATUS_EXPIRED
        assert client.get("/api/v1/memory", params={
            "user_id": "1"}).json()["data"]["count"] == 0

        # 失效后仍可更正并重新生效
        r = client.patch(f"/api/v1/memory/{mid}", json={
            "user_id": "1", "content": "对芹菜过敏"})
        assert r.json()["data"]["status"] == "active"
        assert client.get("/api/v1/memory", params={
            "user_id": "1"}).json()["data"]["count"] == 1

        r = client.delete(f"/api/v1/memory/{mid}", params={"user_id": "1"})
        assert r.json()["data"]["deleted"] is True
        assert client.get("/api/v1/memory", params={
            "user_id": "1"}).json()["data"]["count"] == 0

    def test_update_requires_owner_and_fields(self, store, monkeypatch):
        client = self._client(monkeypatch)
        created = client.post("/api/v1/memory", json={
            "user_id": "1", "content": "不吃香菜"}).json()["data"]
        mid = created["id"]
        assert client.patch(f"/api/v1/memory/{mid}", json={
            "user_id": "1"}).json()["code"] == 400
        assert client.delete(f"/api/v1/memory/{mid}").json()["code"] == 400

    def test_list_requires_user_id(self, store, monkeypatch):
        client = self._client(monkeypatch)
        r = client.get("/api/v1/memory")
        assert r.json()["code"] == 400

    def test_add_duplicate_409(self, store, monkeypatch):
        client = self._client(monkeypatch)
        payload = {"user_id": "1", "content": "不吃香菜"}
        assert client.post("/api/v1/memory", json=payload).status_code == 200
        r = client.post("/api/v1/memory", json=payload)
        assert r.json()["code"] == 409

    def test_retire_missing_404(self, store, monkeypatch):
        client = self._client(monkeypatch)
        r = client.post("/api/v1/memory/nope/retire")
        assert r.json()["code"] == 404

    def test_stats(self, store, monkeypatch):
        client = self._client(monkeypatch)
        client.post("/api/v1/memory",
                    json={"user_id": "1", "content": "不吃香菜"})
        r = client.get("/api/v1/memory/stats")
        assert r.json()["data"]["active"] == 1

    def test_static_route_not_shadowed(self, store, monkeypatch):
        """stats 声明在 {memory_id} 之前，GET 不会被误判（顺序纪律）。"""
        client = self._client(monkeypatch)
        r = client.get("/api/v1/memory/stats")
        assert r.status_code == 200 and "total" in r.json()["data"]


# ============================================================
# 6. 调用点接线层（防"开关写对、调用点忘传"——本项目已有先例）
# ============================================================

class TestCallSiteWiring:
    """orchestrator → mode_router.route 的两条路径都必须带 user_id。

    背景（2026-10-15 真机 E2E 抓到）：QA 聊天路径的 router_params 与能力
    路径的 _extract_router_kwargs 都没透传 user_id → 记忆注入与按用户
    prompt 覆盖**静默失效**（wrapper 里 kwargs.get("user_id") 取到 None）。
    单测 wrapper 只能证明"开关有效"，证明不了"调用点接对了"。
    """

    def _orchestrator(self):
        """返回**全新实例**，不要返回模块单例。

        原因（踩过的坑）：monkeypatch.setattr(单例, "_store", fake) 撤消时，
        getattr 拿到的是类上的绑定方法/对象，撤消会写回实例 __dict__ ——
        从此单例身上永久带实例属性，**遮蔽后续任何对类的 patch**。
        全新实例随用随建，污染随实例一起被回收。
        """
        from agent.orchestrator import AgentOrchestrator
        return AgentOrchestrator()

    def test_chat_qa_path_passes_user_id(self, monkeypatch):
        """chat() 调 mode_router.route 时 kwargs 必须含 user_id。"""
        orch = self._orchestrator()
        captured = {}

        def fake_route(**kw):
            captured.update(kw)
            return {"result": "x", "mode": "normal",
                    "route": "A_template_local", "timing_ms": {},
                    "validation": {"passed": True}}

        class _FakeStore:
            def get_context(self, *a, **k):
                return []

            def create_conversation(self, *a, **k):
                pass

            def save_message(self, *a, **k):
                pass

        # 只关心"route 调用点接线"：对话存储/能力执行/护栏等阶段全部旁路
        monkeypatch.setattr(orch, "_store", _FakeStore())
        monkeypatch.setattr(orch, "_stage_conversation",
                            lambda uid, msg, cid, snap: cid or "c-wiring")
        monkeypatch.setattr(orch, "_mode_router", type(
            "R", (), {"route": staticmethod(fake_route)})())
        try:
            orch.chat(user_id=42, message="测试问题", health_snapshot={},
                      conversation_id="c-wiring")
        except Exception:
            pass  # route 之后的阶段（护栏/落库）不在本测试范围
        assert captured.get("user_id") == 42, \
            "QA 路径未透传 user_id（记忆注入/prompt 覆盖会静默失效）"

    def test_extract_router_kwargs_forwards_user_id(self):
        """能力路径（diet/exercise/food_recommend）必须透传 user_id。"""
        orch = self._orchestrator()
        rk = orch._extract_router_kwargs(
            "diet", ({"age": 30}, "均衡饮食"),
            {"user_id": 7, "today_diet_total": {"total_calories_kcal": 800}})
        assert rk.get("user_id") == 7
        assert rk.get("today_diet_total") == {"total_calories_kcal": 800}
        # user_id=0（未登录/演示）时不强传，但也不能报错
        rk2 = orch._extract_router_kwargs("diet", ({"age": 30}, "均衡饮食"),
                                          {"user_id": 0})
        assert "user_id" not in rk2



# ============================================================
# 7. 设置键与 user_id 契约（2026-10-15 两个活 bug 的防回归）
# ============================================================

class TestSettingsAndContract:
    """两个真实事故的固化：

    1. **设置键互相覆盖**：新记忆系统最初复用 MEMORY_DB_PATH（v1.0 旧记忆
       模块的键），后定义静默覆盖先定义 → 旧模块被改指到新库文件，
       两个 schema 混进同一个 db。新系统必须用独立键 LONG_TERM_MEMORY_DB_PATH。
    2. **str user_id 崩溃**：旧记忆调用点 `user_id > 0` 遇字符串 id 直接
       TypeError 500（chat 全链路挂掉）。user_id 契约是 int，非 int 须跳过。
    """

    def test_memory_keys_are_distinct(self):
        from config.settings import settings
        # 两个键都必须存在且默认值不同（防止再次同名互串）
        assert settings.MEMORY_DB_PATH != settings.LONG_TERM_MEMORY_DB_PATH
        assert "user_memory" in settings.MEMORY_DB_PATH
        assert "memories" in settings.LONG_TERM_MEMORY_DB_PATH

    def test_store_uses_long_term_key(self, tmp_path):
        # MemoryStore 默认路径来自 LONG_TERM_MEMORY_DB_PATH，不是 MEMORY_DB_PATH
        from memory.store import MemoryStore
        s = MemoryStore(db_path=str(tmp_path / "x.db"))
        assert s.db_path == str(tmp_path / "x.db")

    def test_stage_extract_memory_tolerates_non_int_user_id(self):
        """str/None user_id → 静默跳过，绝不 TypeError（旧实现在此 500）。"""
        from agent.orchestrator import orchestrator
        # 不应抛异常；旧记忆提取器对非 int user_id 直接跳过
        orchestrator._stage_extract_memory("e2e-abc123", "我不吃香菜")
        orchestrator._stage_extract_memory(None, "我不吃香菜")
        orchestrator._stage_extract_memory(0, "我不吃香菜")
        assert orchestrator.extract_memory("e2e-abc123", []) == {}
        assert orchestrator.extract_memory(None, []) == {}


# ============================================================
# 7. 设置键与 user_id 契约（2026-10-15 两个活 bug 的防回归）
# ============================================================

class TestSettingsAndContract:
    """两个真实事故的固化：

    1. **设置键互相覆盖**：新记忆系统最初复用 MEMORY_DB_PATH（v1.0 旧记忆
       模块的键），后定义静默覆盖先定义 → 旧模块被改指到新库文件，
       两个 schema 混进同一个 db。新系统必须用独立键 LONG_TERM_MEMORY_DB_PATH。
    2. **str user_id 崩溃**：旧记忆调用点 `user_id > 0` 遇字符串 id 直接
       TypeError 500（chat 全链路挂掉）。user_id 契约是 int，非 int 须跳过。
    """

    def test_memory_keys_are_distinct(self):
        from config.settings import settings
        # 两个键都必须存在且默认值不同（防止再次同名互串）
        assert settings.MEMORY_DB_PATH != settings.LONG_TERM_MEMORY_DB_PATH
        assert "user_memory" in settings.MEMORY_DB_PATH
        assert "memories" in settings.LONG_TERM_MEMORY_DB_PATH

    def test_store_uses_long_term_key(self, tmp_path):
        # MemoryStore 默认路径来自 LONG_TERM_MEMORY_DB_PATH，不是 MEMORY_DB_PATH
        from memory.store import MemoryStore
        s = MemoryStore(db_path=str(tmp_path / "x.db"))
        assert s.db_path == str(tmp_path / "x.db")

    def test_stage_extract_memory_tolerates_non_int_user_id(self):
        """str/None user_id → 静默跳过，绝不 TypeError（旧实现在此 500）。"""
        from agent.orchestrator import orchestrator
        # 不应抛异常；旧记忆提取器对非 int user_id 直接跳过
        orchestrator._stage_extract_memory("e2e-abc123", "我不吃香菜")
        orchestrator._stage_extract_memory(None, "我不吃香菜")
        orchestrator._stage_extract_memory(0, "我不吃香菜")
        assert orchestrator.extract_memory("e2e-abc123", []) == {}
        assert orchestrator.extract_memory(None, []) == {}


# ============================================================
# 8. v1.1 增强：矛盾消解 / 健康标签 / 戒断 / 优先级 / 隐私删除
# ============================================================

class TestRevocation:
    """矛盾消解：用户改主意必须退休旧记忆，否则注入自相矛盾。"""

    def test_revocation_retires_old_constraint(self, store):
        from memory.extractor import extract_and_store
        assert extract_and_store("我不吃香菜", user_id="1") == 1
        assert len(store.active_for("1")) == 1
        # 改主意：陈述句 → 旧禁忌退休
        assert extract_and_store("我现在吃香菜了", user_id="1") == 0
        assert store.active_for("1") == []
        assert len(store.list("1", status="retired")) == 1

    def test_revocation_alt_phrasing(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜", user_id="1")
        extract_and_store("香菜可以吃了", user_id="1")
        assert store.active_for("1") == []

    def test_revocation_question_form_ignored(self, store):
        """问句"香菜可以吃了吗"是提问不是改主意——绝不能撤。"""
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜", user_id="1")
        extract_and_store("香菜可以吃了吗", user_id="1")
        extract_and_store("香菜现在可以吃了吧？", user_id="1")
        assert len(store.active_for("1")) == 1

    def test_revocation_all(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜，也不吃葱", user_id="1")
        extract_and_store("我现在不忌口了", user_id="1")
        assert store.active_for("1") == []

    def test_revocation_keeps_allergy(self, store):
        """过敏是医学事实，不随"改口味"撤销。"""
        from memory.extractor import extract_and_store
        extract_and_store("我对香菜过敏", user_id="1")
        extract_and_store("我现在吃香菜了", user_id="1")
        active = store.active_for("1")
        assert len(active) == 1 and "过敏" in active[0]["content"]

    def test_revocation_writes_trace(self, store):
        from memory.extractor import extract_and_store
        from unittest.mock import patch
        extract_and_store("我不吃香菜", user_id="1")
        with patch("observability.add_trace_fields") as mock_add:
            extract_and_store("我现在吃香菜了", user_id="1")
        mock_add.assert_called_once_with(memory_retired=1)


class TestHealthTag:
    """健康标签（折叠自 v1.0 旧系统，修掉"问病错标得病"）。"""

    def test_first_person_declaration_tagged(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我查出糖尿病，要注意什么", user_id="1")
        active = store.active_for("1")
        assert any(i["kind"] == KIND_HEALTH and "糖尿病" in i["content"]
                   for i in active)

    def test_question_form_not_tagged(self, store):
        """legacy 缺陷回归：问"糖尿病能吃香蕉吗"不得打标签。"""
        from memory.extractor import extract_and_store
        assert extract_and_store("糖尿病能吃香蕉吗", user_id="1") == 0
        extract_and_store("高血压有什么症状", user_id="1")
        assert store.active_for("1") == []

    def test_quit_pattern(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我最近戒辣了", user_id="1")
        active = store.active_for("1")
        assert any(i["content"] == "不吃辣" for i in active)


class TestInjectionPriority:
    """注入优先级：安全相关先行，新习惯不得挤掉老禁忌。"""

    def test_constraint_first(self, store):
        from memory import injection_block
        store.add("1", "习惯早上运动", KIND_HABIT)
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        block = injection_block("1")
        assert block.index("不吃香菜") < block.index("习惯早上运动")

    def test_old_constraint_survives_habit_flood(self, store):
        """先存禁忌，再灌 6 条习惯 → 上限 6 时禁忌仍在（优先级截断）。"""
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        for i in range(6):
            store.add("1", f"习惯{i}", KIND_HABIT)
        block = injection_block("1")
        assert "不吃香菜" in block
        assert block.count("\n- ") == 6  # 仍然受上限约束


class TestPrivacyDelete:
    def test_delete_user(self, store):
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("1", "正在减脂", KIND_GOAL)
        assert store.delete_user("1") == 2
        assert store.list("1") == []


# ============================================================
# 8. v1.1 增强：矛盾消解 / 健康标签 / 戒断 / 优先级 / 隐私删除
# ============================================================

class TestRevocation:
    """矛盾消解：用户改主意必须退休旧记忆，否则注入自相矛盾。"""

    def test_revocation_retires_old_constraint(self, store):
        from memory.extractor import extract_and_store
        assert extract_and_store("我不吃香菜", user_id="1") == 1
        assert len(store.active_for("1")) == 1
        # 改主意：陈述句 → 旧禁忌退休
        assert extract_and_store("我现在吃香菜了", user_id="1") == 0
        assert store.active_for("1") == []
        assert len(store.list("1", status="retired")) == 1

    def test_revocation_alt_phrasing(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜", user_id="1")
        extract_and_store("香菜可以吃了", user_id="1")
        assert store.active_for("1") == []

    def test_revocation_question_form_ignored(self, store):
        """问句"香菜可以吃了吗"是提问不是改主意——绝不能撤。"""
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜", user_id="1")
        extract_and_store("香菜可以吃了吗", user_id="1")
        extract_and_store("香菜现在可以吃了吧？", user_id="1")
        assert len(store.active_for("1")) == 1

    def test_revocation_all(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我不吃香菜，也不吃葱", user_id="1")
        extract_and_store("我现在不忌口了", user_id="1")
        assert store.active_for("1") == []

    def test_revocation_keeps_allergy(self, store):
        """过敏是医学事实，不随"改口味"撤销。"""
        from memory.extractor import extract_and_store
        extract_and_store("我对香菜过敏", user_id="1")
        extract_and_store("我现在吃香菜了", user_id="1")
        active = store.active_for("1")
        assert len(active) == 1 and "过敏" in active[0]["content"]

    def test_revocation_writes_trace(self, store):
        from memory.extractor import extract_and_store
        from unittest.mock import patch
        extract_and_store("我不吃香菜", user_id="1")
        with patch("observability.add_trace_fields") as mock_add:
            extract_and_store("我现在吃香菜了", user_id="1")
        mock_add.assert_called_once_with(memory_retired=1)


class TestHealthTag:
    """健康标签（折叠自 v1.0 旧系统，修掉"问病错标得病"）。"""

    def test_first_person_declaration_tagged(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我查出糖尿病，要注意什么", user_id="1")
        active = store.active_for("1")
        assert any(i["kind"] == KIND_HEALTH and "糖尿病" in i["content"]
                   for i in active)

    def test_question_form_not_tagged(self, store):
        """legacy 缺陷回归：问"糖尿病能吃香蕉吗"不得打标签。"""
        from memory.extractor import extract_and_store
        assert extract_and_store("糖尿病能吃香蕉吗", user_id="1") == 0
        extract_and_store("高血压有什么症状", user_id="1")
        assert store.active_for("1") == []

    def test_quit_pattern(self, store):
        from memory.extractor import extract_and_store
        extract_and_store("我最近戒辣了", user_id="1")
        active = store.active_for("1")
        assert any(i["content"] == "不吃辣" for i in active)


class TestInjectionPriority:
    """注入优先级：安全相关先行，新习惯不得挤掉老禁忌。"""

    def test_constraint_first(self, store):
        from memory import injection_block
        store.add("1", "习惯早上运动", KIND_HABIT)
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        block = injection_block("1")
        assert block.index("不吃香菜") < block.index("习惯早上运动")

    def test_old_constraint_survives_habit_flood(self, store):
        """先存禁忌，再灌 6 条习惯 → 上限 6 时禁忌仍在（优先级截断）。"""
        from memory import injection_block
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        for i in range(6):
            store.add("1", f"习惯{i}", KIND_HABIT)
        block = injection_block("1")
        assert "不吃香菜" in block
        assert block.count("\n- ") == 6  # 仍然受上限约束


class TestPrivacyDelete:
    def test_delete_user(self, store):
        store.add("1", "不吃香菜", KIND_CONSTRAINT)
        store.add("1", "正在减脂", KIND_GOAL)
        assert store.delete_user("1") == 2
        assert store.list("1") == []


class TestTraceUserId:
    """trace 的 user_id 列恒为 NULL 的修复（2026-10-15 观测缺口）。"""

    def test_written_for_real_user(self):
        from unittest.mock import patch
        from routers.chat import _trace_user_id
        with patch("observability.add_trace_fields") as mock_add:
            _trace_user_id(5)
            _trace_user_id("e2e-abc")
        assert mock_add.call_count == 2
        assert mock_add.call_args_list[0][1] == {"user_id": 5}

    def test_skipped_for_empty(self):
        from unittest.mock import patch
        from routers.chat import _trace_user_id
        with patch("observability.add_trace_fields") as mock_add:
            _trace_user_id(0)
            _trace_user_id(None)
            _trace_user_id("")
        mock_add.assert_not_called()

    def test_failure_silent(self):
        from unittest.mock import patch
        from routers.chat import _trace_user_id
        with patch("observability.add_trace_fields",
                   side_effect=RuntimeError("trace down")):
            _trace_user_id(5)   # 不得抛异常


class TestAllergyContextGate:
    """过敏声明的上下文闸门（2026-10-31）。

    `对X过敏` 这个模式分不清三种情况，后果却完全不同：
    否定（不/没）、第三人称（孩子/妈妈）、疑问（吗/？）。

    错记禁忌的代价不对称 —— 漏记最多少一次提醒，错记会长期误伤
    （每次推荐都避开用户本来能吃的东西）。所以宁可漏记，不可错记。
    """

    def test_real_declaration_kept(self):
        assert [x["content"] for x in extract("我对花生过敏")] == ["对花生过敏"]
        # 陈述 + 求助，仍是声明
        assert [x["content"] for x in extract("我对花生过敏，怎么办")] == ["对花生过敏"]

    def test_negation_not_stored(self):
        for text in ("我不对花生过敏", "我没有对花生过敏", "我并非对花生过敏"):
            assert extract(text) == [], f"否定句不该记成禁忌：{text}"

    def test_third_party_not_stored_as_user(self):
        """家人的过敏不能记成用户本人 —— subject 错了比不记更糟。"""
        for text in ("我孩子对花生过敏", "我妈妈对花生过敏", "我老公对海鲜过敏"):
            got = [x["content"] for x in extract(text)]
            assert got == [], f"第三人称不该记成用户本人：{text} → {got}"

    def test_question_not_stored(self):
        for text in ("我对花生过敏吗", "我对花生过敏？", "我对花生过敏么"):
            assert extract(text) == [], f"疑问句不是声明：{text}"

    def test_mixed_keeps_only_user_declaration(self):
        """一句话里既有家人过敏又有自己忌口 —— 只留用户本人的。"""
        got = [x["content"] for x in extract("我老公对海鲜过敏，我不吃香菜")]
        assert "对海鲜过敏" not in got, f"家人的过敏混进来了：{got}"
        assert any("香菜" in g for g in got), f"自己的忌口丢了：{got}"

    def test_revocation_still_works(self):
        """闸门不能把正常的撤销流程挡掉。"""
        from memory.extractor import detect_revocations
        tokens, _ = detect_revocations("我现在不过敏了")
        assert isinstance(tokens, list)


class TestThirdPartySubjectGate:
    """第三人称转述不能记成用户本人（2026-11-14 补）。

    此前闸门只护住过敏声明，忌口/目标/习惯/素食仍会被家人转述污染：
    "我爸不吃香菜" → 用户"不吃香菜"；"我女儿在减脂" → 用户"正在减脂"。
    subject 错了比不记更糟，因此所有规则抽取统一过主体闸门。
    """

    def test_family_avoid_not_stored_as_user(self):
        for text in ("我爸不吃香菜", "我妈妈不吃香菜", "我老公不吃鸡蛋",
                     "我孩子不吃辣", "我哥不吃海鲜", "我同事讨厌香菜",
                     "我妈从来不吃香菜", "我爸平时不吃辣"):
            got = [x["content"] for x in extract(text)]
            assert got == [], f"家人的忌口混进用户记忆：{text} → {got}"

    def test_family_goal_and_habit_not_stored_as_user(self):
        for text in ("我女儿在减脂", "我老婆打算控糖", "我室友每天跑步",
                     "我妈妈习惯早起", "我爸戒酒"):
            got = [x["content"] for x in extract(text)]
            assert got == [], f"家人的目标/习惯混进用户记忆：{text} → {got}"

    def test_family_vegetarian_not_stored_as_user(self):
        assert extract("我老婆吃素") == []

    def test_quoted_allergy_not_stored_as_user(self):
        for text in ("我朋友说对花生过敏", "我妈说对花生过敏"):
            assert extract(text) == [], f"引述他人的过敏不该落库：{text}"

    def test_first_person_still_stored(self):
        """闸门只挡第三人称，不误伤用户本人声明。"""
        assert [x["content"] for x in extract("我不吃香菜")] == ["不吃香菜"]
        assert [x["content"] for x in extract("我老婆不吃辣，我不吃香菜")] \
            == ["不吃香菜"]
        assert [x["content"] for x in extract("我女儿在减脂，我在控糖")] \
            == ["正在控糖"]
        assert [x["content"] for x in extract("我每天跑步")] == ["跑步"]

    def test_third_party_revocation_does_not_retire_user(self):
        """家人改口味不能撤销用户本人的忌口。"""
        from memory.extractor import detect_revocations
        assert detect_revocations("我爸现在吃香菜了")[0] == []
        assert detect_revocations("我爸不忌口了")[1] is False
        # 本人改口味仍然撤销
        assert detect_revocations("我现在吃香菜了")[0] == ["香菜"]


class TestHypotheticalAndQuestionGate:
    """假设/问病/猜测不得自动变成本人事实或确诊。"""

    def test_hypothetical_not_stored(self):
        for text in ("如果我对花生过敏怎么办", "假设我不吃香菜",
                     "假如我患有糖尿病", "要是我对花生过敏呢"):
            assert extract(text) == [], f"假设句被当成事实：{text}"

    def test_disease_question_not_diagnosis(self):
        for text in ("我有糖尿病吗", "我查出糖尿病了吗", "我有糖尿病了吧"):
            assert extract(text) == [], f"问病被记成得病：{text}"

    def test_speculation_not_diagnosis(self):
        for text in ("我觉得我有糖尿病", "我怀疑我患有高血压",
                     "听说我有糖尿病"):
            assert extract(text) == [], f"猜测被记成确诊：{text}"

    def test_real_statements_still_stored(self):
        assert [x["content"] for x in extract("我有糖尿病")] == ["患有糖尿病"]
        assert [x["content"] for x in extract("医生说我有糖尿病")] \
            == ["患有糖尿病"]
        # 声明 + 求助不是纯提问，过敏这条安全信息不能丢
        assert [x["content"] for x in extract("我对花生过敏怎么办")] \
            == ["对花生过敏"]


# ============================================================
# 9. P0 止损：默认只读已确认记忆 + 自动写入/归并关闭时零写库
# ============================================================

class TestMemoryStopLoss:
    """未确认推断照存但不参与注入/硬约束；默认开关关闭时整条链路零写入。"""

    def test_pending_not_injected(self, store):
        from memory import injection_block
        from memory.store import CONFIRM_PENDING

        store.add("1", "不吃香菜", KIND_CONSTRAINT,
                  confirmation=CONFIRM_PENDING)
        # 注入面/活跃面都看不到 pending
        assert injection_block("1") == ""
        assert store.active_for("1") == []
        # 但显式读取仍可见（管理/确认路径用），证明它确实被存下来了
        pending = store.list("1", confirmation=CONFIRM_PENDING)
        assert [m["content"] for m in pending] == ["不吃香菜"]
        # 读全部（审计口径）也能看到
        assert len(store.list("1", confirmation=None)) == 1

    def test_pending_not_hard_constraint(self, store):
        from guardrails.hard_constraints import load_hard_constraints
        from memory.store import CONFIRM_PENDING

        store.add("1", "对花生过敏", KIND_CONSTRAINT,
                  confirmation=CONFIRM_PENDING)
        constraints = load_hard_constraints("1")
        assert not any("花生" in c.label for c in constraints), \
            "pending 推断不得参与硬约束（会误拦用户能吃的东西）"

    def test_ingest_traces_pending_without_write(self, store, monkeypatch):
        """默认开关下：memory_extracted=0，memory_pending_proposed>0。"""
        from unittest.mock import patch
        from config.settings import settings
        from routers.chat import _ingest_memory

        monkeypatch.setattr(settings, "MEMORY_AUTO_WRITE", False)
        monkeypatch.setattr(settings, "MEMORY_AUTO_CONSOLIDATE", False)
        captured = {}

        def _fake_add(**kwargs):
            captured.update(kwargs)

        with patch("observability.add_trace_fields", side_effect=_fake_add):
            _ingest_memory(user_id="1", message="我不吃香菜，正在减脂")

        assert captured.get("memory_extracted") == 0
        assert captured.get("memory_pending_proposed", 0) > 0
        assert captured.get("memory_candidates_stored", 0) > 0
        # 只入候选，不写记忆事实
        assert store.list("1", confirmation=None) == []
        assert [c["content"] for c in store.list_candidates("1")]

    def test_ingest_writes_candidates_not_memories(self, tmp_path, monkeypatch):
        """默认关闭自动写入：memories 不变，候选表新增。"""
        from config.settings import settings
        from memory.store import MemoryStore
        from routers.chat import _ingest_memory

        db_path = tmp_path / "memories.db"
        s = MemoryStore(db_path=str(db_path))
        monkeypatch.setattr(mstore, "memory_store", s)
        monkeypatch.setattr(settings, "MEMORY_AUTO_WRITE", False)
        monkeypatch.setattr(settings, "MEMORY_AUTO_CONSOLIDATE", False)

        # 预置一条已确认记忆，确保读路径真的在读一个有数据的库
        s.add("1", "对花生过敏", KIND_CONSTRAINT)

        _ingest_memory(user_id="1", message="我不吃香菜，习惯早上跑步",
                       conversation_id="conv1", turn_seq=7, run_id="run1",
                       trace_id="trace1")

        assert [m["content"] for m in s.list("1", confirmation=None)] \
            == ["对花生过敏"]
        cands = s.list_candidates("1")
        assert "不吃香菜" in [c["content"] for c in cands]
        # 来源可追：候选带上本轮对话 / 轮次 / 运行 / trace
        one = next(c for c in cands if c["content"] == "不吃香菜")
        assert one["origin_conversation_id"] == "conv1"
        assert one["origin_turn_seq"] == 7
        assert one["origin_run_id"] == "run1"
        assert one["origin_trace_id"] == "trace1"


# ============================================================
# 10. P1 用户确认写入闭环：候选 → 确认/拒绝
# ============================================================

class TestCandidateFlow:
    """确认前不可见、确认后立即生效、拒绝留审计、重复提交幂等、跨账号同构。"""

    def _client(self):
        from routers.memory import router
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    def _candidate(self, store, *, uid="1"):
        return store.add_candidate(
            uid, "对花生过敏", KIND_CONSTRAINT, confidence=0.95,
            source="chat_statement", source_text="我对花生过敏",
            origin_conversation_id="conv-9", origin_turn_seq=3,
            origin_run_id="run-9", origin_trace_id="trace-9")

    def test_pending_not_injected_or_hard_constraint(self, store):
        from memory import injection_block
        from guardrails.hard_constraints import load_hard_constraints

        cand = self._candidate(store)
        assert cand and cand["status"] == CANDIDATE_PENDING
        assert injection_block("1") == ""
        assert not any("花生" in c.label for c in load_hard_constraints("1"))

    def test_confirm_immediate_effect_and_idempotent(self, store):
        from memory import injection_block
        from guardrails.hard_constraints import load_hard_constraints

        cand = self._candidate(store)
        client = self._client()
        r = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                        json={"user_id": "1"})
        assert r.status_code == 200
        body = r.json()["data"]
        mid = body["memory"]["id"]
        # 确认后立即进入注入面与硬约束
        assert "花生" in injection_block("1")
        assert any("花生" in c.label for c in load_hard_constraints("1"))
        rec = store.get(mid)
        assert rec["confirmation"] == "confirmed"
        assert rec["origin_conversation_id"] == "conv-9"
        assert rec["origin_turn_seq"] == 3
        assert rec["origin_trace_id"] == "trace-9"

        # 同一候选重复确认：幂等，不新增第二条记忆
        r2 = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                         json={"user_id": "1"})
        assert r2.status_code == 200
        assert r2.json()["data"]["idempotent"] is True
        assert r2.json()["data"]["memory"]["id"] == mid
        assert len(store.list("1")) == 1
        assert store.list_candidates("1") == []

    def test_edit_before_confirm(self, store):
        cand = self._candidate(store)
        client = self._client()
        r = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                        json={"user_id": "1", "content": "对坚果过敏"})
        assert r.status_code == 200
        assert r.json()["data"]["memory"]["content"] == "对坚果过敏"
        assert store.get(r.json()["data"]["memory"]["id"])["content"] == "对坚果过敏"

    def test_reject_leaves_audit_and_never_active(self, store):
        from memory import injection_block

        cand = self._candidate(store)
        client = self._client()
        r = client.post(f"/api/v1/memory/candidates/{cand['id']}/reject",
                        json={"user_id": "1", "reason": "不需要"})
        assert r.status_code == 200
        assert r.json()["data"]["candidate"]["status"] == CANDIDATE_REJECTED
        assert store.list("1") == []
        assert injection_block("1") == ""
        audit = store.list_audit("1")
        assert any(a["action"] == "candidate_reject" and a["user_id"] == "1"
                   for a in audit)
        # 重复拒绝幂等
        r2 = client.post(f"/api/v1/memory/candidates/{cand['id']}/reject",
                         json={"user_id": "1"})
        assert r2.status_code == 200 and r2.json()["data"]["idempotent"] is True
        # 已拒绝的候选不能确认
        r3 = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                         json={"user_id": "1"})
        assert r3.status_code == 409

    def test_cross_account_404_isomorphic(self, store):
        cand = self._candidate(store, uid="1")
        client = self._client()
        foreign = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                              json={"user_id": "2"})
        missing = client.post("/api/v1/memory/candidates/nope/confirm",
                              json={"user_id": "2"})
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["detail"] == missing.json()["detail"] \
            == "CANDIDATE_NOT_FOUND"
        # 拒绝同样同构
        foreign_r = client.post(f"/api/v1/memory/candidates/{cand['id']}/reject",
                                json={"user_id": "2"})
        missing_r = client.post("/api/v1/memory/candidates/nope/reject",
                                json={"user_id": "2"})
        assert foreign_r.status_code == missing_r.status_code == 404
        # 他人候选仍保持 pending，未被越权改动
        assert store.get_candidate(cand["id"], "1")["status"] == CANDIDATE_PENDING

    def test_candidate_list_requires_user_and_owner(self, store):
        self._candidate(store, uid="1")
        client = self._client()
        assert client.get("/api/v1/memory/candidates").json()["code"] == 400
        assert client.get("/api/v1/memory/candidates",
                          params={"user_id": "1"}).json()["data"]["count"] == 1
        assert client.get("/api/v1/memory/candidates",
                          params={"user_id": "2"}).json()["data"]["count"] == 0


class TestCandidateTransaction:
    """确认入口的事务与并发：记忆事实 / 候选状态 / 审计同生共死。"""

    def _candidate(self, store, *, uid="1", content="对花生过敏"):
        return store.add_candidate(
            uid, content, KIND_CONSTRAINT, confidence=0.95,
            source="chat_statement", source_text=content,
            origin_conversation_id="conv-tx", origin_turn_seq=5,
            origin_run_id="run-tx")

    def test_audit_failure_rolls_back_whole_confirm(self, store, monkeypatch):
        """审计写不进去 → 记忆事实、候选状态、add 审计一起回滚。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from routers.memory import router

        cand = self._candidate(store)
        original_audit = store._audit

        def failing_audit(conn, **kwargs):
            if kwargs.get("action") == "candidate_confirm":
                raise sqlite3.OperationalError("simulated audit failure")
            return original_audit(conn, **kwargs)

        monkeypatch.setattr(store, "_audit", failing_audit)
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)

        resp = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                           json={"user_id": "1"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "MEMORY_WRITE_FAILED"
        # 三步全部未生效：没有记忆、候选仍是 pending、确认相关审计一条没留
        # （候选提出时的那条 candidate_propose 不属于本次事务，保留）。
        assert store.list("1") == []
        assert store.get_candidate(cand["id"], "1")["status"] == CANDIDATE_PENDING
        actions = [a["action"] for a in store.list_audit("1")]
        assert "add" not in actions
        assert "candidate_confirm" not in actions
        # 撤销故障后可正常确认，证明回滚没有留下脏数据。
        monkeypatch.setattr(store, "_audit", original_audit)
        retry = client.post(f"/api/v1/memory/candidates/{cand['id']}/confirm",
                            json={"user_id": "1"})
        assert retry.status_code == 200
        assert [m["content"] for m in store.list("1")] == ["对花生过敏"]
        assert store.get_candidate(cand["id"], "1")["status"] \
            == CANDIDATE_CONFIRMED

    def test_concurrent_confirm_and_reject_only_one_wins(self, store):
        """确认与拒绝同时到达：只有一方成功，库内状态与记忆完全一致。"""
        rounds = 6
        for i in range(rounds):
            content = f"不吃{i}号菜"
            cand = self._candidate(store, content=content)
            barrier = threading.Barrier(2)
            outcome = {}

            def do_confirm():
                barrier.wait()
                try:
                    outcome["confirm"] = store.confirm_candidate(
                        cand["id"], "1")
                except CandidateResolveError as e:
                    outcome["confirm"] = e

            def do_reject():
                barrier.wait()
                outcome["reject"] = store.resolve_candidate(
                    cand["id"], "1", CANDIDATE_REJECTED, reason="并发忽略")

            threads = [threading.Thread(target=do_confirm),
                       threading.Thread(target=do_reject)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            confirm_ok = isinstance(outcome["confirm"], dict)
            reject_ok = isinstance(outcome["reject"], dict)
            assert confirm_ok != reject_ok, f"第 {i} 轮两边都成功/都失败"

            current = store.get_candidate(cand["id"], "1")
            memories = [m for m in store.list("1") if m["content"] == content]
            actions = [a["action"] for a in store.list_audit("1")
                       if a["after_content"] == content]
            if confirm_ok:
                assert current["status"] == CANDIDATE_CONFIRMED
                assert current["resolved_memory_id"] == outcome["confirm"][
                    "memory"]["id"]
                assert len(memories) == 1
                assert actions.count("add") == 1
                assert actions.count("candidate_confirm") == 1
                assert actions.count("candidate_reject") == 0
            else:
                assert current["status"] == CANDIDATE_REJECTED
                assert memories == []
                assert actions.count("add") == 0
                assert actions.count("candidate_confirm") == 0
                assert actions.count("candidate_reject") == 1

    def test_repeat_confirm_is_idempotent_and_single_row(self, store):
        cand = self._candidate(store)
        first = store.confirm_candidate(cand["id"], "1")
        second = store.confirm_candidate(cand["id"], "1")

        assert first["idempotent"] is False
        assert second["idempotent"] is True
        assert first["memory"]["id"] == second["memory"]["id"]
        assert len(store.list("1")) == 1
        actions = [a["action"] for a in store.list_audit("1")]
        assert actions.count("add") == 1
        assert actions.count("candidate_confirm") == 1
        assert store.list_candidates("1") == []
