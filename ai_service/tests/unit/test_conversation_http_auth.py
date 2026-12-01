# -*- coding: utf-8 -*-
"""匿名会话凭证的 **HTTP 层**验证（docs/99 N1 收尾）。

为什么不挂 main.app
------------------
`main.app` 的 lifespan 才会给 `orchestrator` 注入 store/llm/retriever，
用 ASGITransport 不跑 lifespan，`orchestrator._store` 就是 None。
为了测两个只读端点去拉起整套编排器不划算。

所以这里**只挂 `conversation.router`**，会话和凭证用 store 直接造 ——
测的是端点本身的授权语义（HTTP 状态码、错误码、header 优先级）。
"chat 创建会话时下发 token" 由 `test_anon_conversation_http.py` 里的
端到端用例单独覆盖（需要完整 app）。

存储全部指向 tmp，不碰真实库。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from config.settings import settings
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path))

    from conversation.store import ConversationStore
    import conversation.store as cs_mod
    cs = ConversationStore()
    monkeypatch.setattr(cs_mod, "store", cs)

    from conversation.turn_store import TurnStore
    import conversation.turn_store as ts_mod
    ts = TurnStore(db_path=str(tmp_path / "turns.db"))
    monkeypatch.setattr(ts_mod, "store", ts)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import conversation
    app = FastAPI()
    app.include_router(conversation.router)
    return TestClient(app), cs, ts


def _mk_anon(store, ts, text="内容"):
    conv, token = store.create_conversation_ex(0)
    ts.append(conv, "user", "问")
    ts.append(conv, "assistant", text)
    return conv, token


# ---------------------------------------------------------------- 列表端点

def test_list_with_header_token_ok(client):
    c, store, ts = client
    conv, token = _mk_anon(store, ts)
    r = c.get("/api/v1/conversation/turns", params={"conversation_id": conv},
              headers={"X-Anon-Token": token})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["data"]["count"] == 2


def test_list_without_token_forbidden(client):
    c, store, ts = client
    conv, _ = _mk_anon(store, ts)
    r = c.get("/api/v1/conversation/turns", params={"conversation_id": conv})
    assert r.status_code == 403
    assert "缺少匿名会话凭证" in r.json()["message"]


def test_list_cross_anonymous_forbidden(client):
    """匿名 A 的凭证打不开 B —— 核心反例。"""
    c, store, ts = client
    ca, ta = _mk_anon(store, ts, "A 的内容")
    cb, tb = _mk_anon(store, ts, "B 的内容")
    r = c.get("/api/v1/conversation/turns", params={"conversation_id": cb},
              headers={"X-Anon-Token": ta})
    assert r.status_code == 403
    assert "不匹配" in r.json()["message"]
    # 各自的能读
    for cid, tok in ((ca, ta), (cb, tb)):
        assert c.get("/api/v1/conversation/turns",
                     params={"conversation_id": cid},
                     headers={"X-Anon-Token": tok}).status_code == 200


def test_header_wins_over_query(client):
    """header 与 query 同时给时以 header 为准（token 不该出现在 URL）。"""
    c, store, ts = client
    ca, ta = _mk_anon(store, ts)
    cb, tb = _mk_anon(store, ts)
    # query 放 B 的 token、header 放 A 的 → 应该用 A 的，读 A 成功
    r = c.get("/api/v1/conversation/turns",
              params={"conversation_id": ca, "anon_token": tb},
              headers={"X-Anon-Token": ta})
    assert r.status_code == 200, "header 没优先于 query"


def test_unknown_conversation_forbidden_not_404(client):
    """会话不存在 → 403，不用 404 暴露"这个 id 是否存在"。"""
    c, store, ts = client
    r = c.get("/api/v1/conversation/turns", params={"conversation_id": "nope"})
    assert r.status_code == 403


# ---------------------------------------------------------------- 单条端点

def test_single_turn_with_token_ok(client):
    c, store, ts = client
    conv, token = _mk_anon(store, ts, "单条内容")
    r = c.get("/api/v1/conversation/turn",
              params={"conversation_id": conv, "seq": 2},
              headers={"X-Anon-Token": token})
    assert r.status_code == 200, r.text[:200]
    assert r.json()["data"]["content"] == "单条内容"


def test_single_turn_without_token_forbidden(client):
    """旧代码这里完全没有归属检查。"""
    c, store, ts = client
    conv, _ = _mk_anon(store, ts)
    r = c.get("/api/v1/conversation/turn",
              params={"conversation_id": conv, "seq": 2})
    assert r.status_code == 403


def test_single_turn_cross_anonymous_forbidden(client):
    c, store, ts = client
    ca, ta = _mk_anon(store, ts, "A")
    cb, tb = _mk_anon(store, ts, "B")
    r = c.get("/api/v1/conversation/turn",
              params={"conversation_id": cb, "seq": 2},
              headers={"X-Anon-Token": ta})
    assert r.status_code == 403


# ---------------------------------------------------------------- 登录会话

def test_logged_in_owner_only(client):
    c, store, ts = client
    conv = store.create_conversation(user_id=7)
    ts.append(conv, "user", "问")
    assert c.get("/api/v1/conversation/turns",
                 params={"conversation_id": conv, "user_id": 7}).status_code == 200
    assert c.get("/api/v1/conversation/turns",
                 params={"conversation_id": conv, "user_id": 8}).status_code == 403
    assert c.get("/api/v1/conversation/turns",
                 params={"conversation_id": conv}).status_code == 403
