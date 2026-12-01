# -*- coding: utf-8 -*-
"""对话回溯读取端点 + ref_seq 召回测试（07 §5 多分支）。

纪律：一律落临时库，**绝不**污染真实 data/turns.db。
"""
import pytest


@pytest.fixture
def client_and_store(tmp_path, monkeypatch):
    """把 turn_store.store 重定向到临时库，并构造只挂 conversation.router 的 app。"""
    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    ts = TurnStore(db_path=str(tmp_path / "turns_test.db"))
    monkeypatch.setattr(ts_mod, "store", ts)

    # 授权改造后（2026-11-01）：会话必须先在 conversation store 里存在，
    # 否则 authorize 返回"会话不存在"→ 403。测试也要建会话。
    from config.settings import settings
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))
    from conversation.store import ConversationStore
    import conversation.store as cs_mod
    monkeypatch.setattr(cs_mod, "store", ConversationStore())
    from fastapi import FastAPI
    from routers import conversation
    app = FastAPI()
    app.include_router(conversation.router)
    from fastapi.testclient import TestClient
    return TestClient(app), ts


def test_list_turns_empty(client_and_store):
    client, ts = client_and_store
    from conversation.store import store as cs
    conv = cs.create_conversation(user_id=7)
    r = client.get("/api/v1/conversation/turns",
                   params={"conversation_id": conv, "user_id": 7})
    assert r.status_code == 200
    body = r.json()
    assert body["data"]["count"] == 0
    assert body["data"]["turns"] == []


def test_list_turns_structure(client_and_store):
    client, ts = client_and_store
    from conversation.store import store as cs
    conv = cs.create_conversation(user_id=7)
    ts.append(conv, "user", "u1")
    ts.append(conv, "assistant", "a1", capability="diet", goal="减脂")
    ts.append(conv, "user", "u2", parent_seq=2)
    ts.append(conv, "assistant", "a2", parent_seq=3, branch_label="b1")
    r = client.get("/api/v1/conversation/turns",
                   params={"conversation_id": conv, "user_id": 7})
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["count"] == 4
    # assistant 轮必须带 capability/goal/parent_seq/branch_label 字段（前端面板依赖）
    assert all({"capability", "goal", "parent_seq", "branch_label"} <= set(t) for t in d["turns"])


def test_get_turn_by_seq(client_and_store):
    client, ts = client_and_store
    from conversation.store import store as cs
    conv = cs.create_conversation(user_id=7)
    ts.append(conv, "user", "u1")
    ts.append(conv, "assistant", "历史回答内容", capability="diet", goal="减脂")
    r = client.get("/api/v1/conversation/turn",
                   params={"conversation_id": conv, "seq": 2, "user_id": 7})
    assert r.status_code == 200
    assert r.json()["data"]["content"] == "历史回答内容"
    assert r.json()["data"]["capability"] == "diet"


def test_get_turn_not_found(client_and_store):
    client, ts = client_and_store
    r = client.get("/api/v1/conversation/turn", params={"conversation_id": "cN", "seq": 99})
    # 授权在查存在性之前：不区分"没有权限"和"不存在"，避免用 404/403 探测会话
    assert r.status_code == 403


def test_resolve_ref_message_no_ref(tmp_path, monkeypatch):
    """无引用时原样返回 message，ref_info 为 None。"""
    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    monkeypatch.setattr(ts_mod, "store", TurnStore(db_path=str(tmp_path / "t.db")))
    from routers.chat import _resolve_ref_message
    assert _resolve_ref_message("你好", "c", None) == ("你好", None)
    assert _resolve_ref_message("你好", "c", "abc") == ("你好", None)  # 非数字 seq 视为无引用


def test_resolve_ref_message_with_ref(tmp_path, monkeypatch):
    """有引用时把历史回答原文并回待发消息，ref_info 带回编号与能力。"""
    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    ts = TurnStore(db_path=str(tmp_path / "t.db"))
    monkeypatch.setattr(ts_mod, "store", ts)
    from routers.chat import _resolve_ref_message
    ts.append("cR", "user", "u")
    ts.append("cR", "assistant", "上周给你的降糖食谱A", capability="diet")
    eff, info = _resolve_ref_message("把午餐换成低卡", "cR", 2)
    assert info == {"seq": 2, "capability": "diet"}
    assert "上周给你的降糖食谱A" in eff
    assert "把午餐换成低卡" in eff
    # 不存在的 seq 视为无引用
    eff2, info2 = _resolve_ref_message("x", "cR", 999)
    assert info2 is None and eff2 == "x"


# ============================================================
# 归属校验（2026-10-17 补：网关必须转发 user_id）
# ============================================================

@pytest.fixture
def owned_client(tmp_path, monkeypatch):
    """临时会话库 + 一条归属 user 7 的会话；返回 (client, conv_id)。"""
    from config.settings import settings
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))  # 落临时库，绝不碰真实 data/
    from conversation.store import ConversationStore
    import conversation.store as cs_mod
    _cs = ConversationStore()
    monkeypatch.setattr(cs_mod, "store", _cs)
    conv_id = _cs.create_conversation(user_id=7)

    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    _ts = TurnStore(db_path=str(tmp_path / "turns_owned.db"))
    monkeypatch.setattr(ts_mod, "store", _ts)
    _ts.append(conv_id, "user", "你好")

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import conversation
    app = FastAPI()
    app.include_router(conversation.router)
    return TestClient(app), conv_id


def test_turns_owner_can_read(owned_client):
    client, conv_id = owned_client
    r = client.get("/api/v1/conversation/turns",
                   params={"conversation_id": conv_id, "user_id": 7})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["count"] == 1


def test_turns_non_owner_forbidden(owned_client):
    """越权读他人会话 → 403（此前无任何校验，纯靠"id 不透明"的假设）。"""
    client, conv_id = owned_client
    r = client.get("/api/v1/conversation/turns",
                   params={"conversation_id": conv_id, "user_id": 8})
    assert r.status_code == 403
    assert "无权" in r.json()["message"]


def test_turns_without_user_id_rejected(owned_client):
    """不带 user_id 现在**拒绝**（2026-11-01 改造）。

    旧行为是"不传就跳过归属检查"，等于任何人拿到 conversation_id 就能读。
    现在必须有有效调用者上下文 —— fail closed。
    """
    client, conv_id = owned_client
    r = client.get("/api/v1/conversation/turns", params={"conversation_id": conv_id})
    assert r.status_code == 403
    assert "缺少调用者身份" in r.json()["message"]


def test_turns_legacy_conversation_rejected(tmp_path, monkeypatch):
    """无凭证的历史会话**不再开放读取**（2026-11-01 改造）。

    旧逻辑是"无归属记录就不拦"，等于所有老会话裸奔。
    现在：没有 anon_token_hash 的匿名会话一律拒绝，前端应提示新建会话。
    """
    from config.settings import settings
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))
    from conversation.store import ConversationStore
    import conversation.store as cs_mod
    _cs = ConversationStore()
    monkeypatch.setattr(cs_mod, "store", _cs)

    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    _ts = TurnStore(db_path=str(tmp_path / "turns_legacy.db"))
    monkeypatch.setattr(ts_mod, "store", _ts)
    _ts.append("legacy-conv", "user", "旧数据")

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import conversation
    app = FastAPI()
    app.include_router(conversation.router)
    r = TestClient(app).get("/api/v1/conversation/turns",
                            params={"conversation_id": "legacy-conv", "user_id": 8})
    assert r.status_code == 403
