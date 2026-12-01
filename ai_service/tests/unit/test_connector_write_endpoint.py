# -*- coding: utf-8 -*-
"""F-6 写回确认端点测试：注入式 user_id / 只收 write / 治理闸门 / 失败降级。

端点安全不变量（本测试的存在理由）：
1. ``params.user_id`` 一律剥掉 —— 提议卡片在客户端手里，不可信；
2. read 连接器拒绝进入确认流（确认语义只属于写操作）；
3. ``CONNECTOR_WRITE_ENABLED`` 关闭时整体 503，不假装成功；
4. 连接器失败 → 502 + 日志，不向客户端暴露内部细节；
5. 同 client_token 重复提交只写一次（WP-05），失败不缓存、可重试。
"""

import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from config.settings import settings  # noqa: E402
from connectors import registry  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    """最小 app（只挂 connector_write router）——绕开 main.app 的内部令牌中间件。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import connector_write
    app = FastAPI()
    app.include_router(connector_write.router)
    monkeypatch.setattr(settings, "DATA_TOOLS_ENABLED", True)
    monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", True)
    return TestClient(app)


class _Resp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _stub_http(monkeypatch, data=None, status_code=200):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"] = url
        seen["json"] = json
        return _Resp(status_code, {"ok": status_code == 200, "data": data})

    monkeypatch.setattr("requests.post", fake_post)
    return seen


def _body(**over):
    b = {"user_id": 7, "actor_id": 7, "connector": "exercise_add",
         "params": {"exercise_type": "跑步", "duration_min": 30,
                    "record_date": "2026-10-17"}}
    b.update(over)
    return b


class TestConfirmWrite:
    def test_happy_path(self, client, monkeypatch):
        seen = _stub_http(monkeypatch, {"id": 99, "status": "pending"})
        resp = client.post("/api/v1/connector/write/confirm", json=_body())
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["success"] is True
        assert body["data"]["id"] == 99
        assert seen["json"] == {"userId": 7, "actorId": 7, "exerciseType": "跑步",
                                "durationMin": 30, "recordDate": "2026-10-17"}

    def test_params_user_id_stripped(self, client, monkeypatch):
        """越权写防护：params 里的 user_id 被剥掉，用请求级的。"""
        seen = _stub_http(monkeypatch, {"id": 1})
        body = _body(params={"user_id": 999, "exercise_type": "跑步",
                             "duration_min": 30})
        resp = client.post("/api/v1/connector/write/confirm", json=body)
        assert resp.status_code == 200, resp.text
        assert seen["json"]["userId"] == 7     # 请求级的，不是 999
        assert "user_id" not in seen["json"]

    def test_read_connector_rejected(self, client, monkeypatch):
        seen = _stub_http(monkeypatch, {})
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_body(connector="diet_recent"))
        assert resp.status_code == 400
        assert "不是写回类" in resp.json()["message"]
        assert seen == {}

    def test_unknown_connector_rejected(self, client):
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_body(connector="nope"))
        assert resp.status_code == 400
        assert "未知连接器" in resp.json()["message"]

    def test_bad_user_id_rejected(self, client, monkeypatch):
        seen = _stub_http(monkeypatch, {})
        for bad in (None, "", "abc", 0, -3):
            resp = client.post("/api/v1/connector/write/confirm",
                               json=_body(user_id=bad))
            assert resp.status_code == 400, (bad, resp.text)
        assert seen == {}

    def test_missing_params_rejected(self, client):
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_body(params=None))
        assert resp.status_code == 400

    def test_missing_connector_rejected(self, client):
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_body(connector=""))
        assert resp.status_code == 400

    def test_write_disabled_returns_503(self, client, monkeypatch):
        monkeypatch.setattr(settings, "CONNECTOR_WRITE_ENABLED", False)
        seen = _stub_http(monkeypatch, {})
        resp = client.post("/api/v1/connector/write/confirm", json=_body())
        assert resp.status_code == 503
        assert "未开启" in resp.json()["message"]
        assert seen == {}   # 一个请求都不发

    def test_backend_failure_returns_502(self, client, monkeypatch):
        _stub_http(monkeypatch, status_code=500)
        resp = client.post("/api/v1/connector/write/confirm", json=_body())
        assert resp.status_code == 502

    def test_missing_required_param_returns_502(self, client, monkeypatch):
        """连接器层必填校验失败 → 502（fail-closed，不落库也不假装成功）。"""
        seen = _stub_http(monkeypatch, {})
        resp = client.post("/api/v1/connector/write/confirm",
                           json=_body(params={"duration_min": 30}))
        assert resp.status_code == 502
        assert seen == {}


class TestIdempotency:
    """WP-05：确认接口按 client_token 幂等；失败不缓存，允许原地重试。"""

    def _body_with_token(self, token, **over):
        params = {"exercise_type": "跑步", "duration_min": 30,
                  "record_date": "2026-10-17", "client_token": token}
        return {"user_id": 7, "actor_id": 7, "connector": "exercise_add",
                "params": params, **over}

    def test_same_token_writes_once(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"id": 11, "status": "pending"}})

        monkeypatch.setattr("requests.post", fake_post)
        body = self._body_with_token("idem-token-repeat")
        first = client.post("/api/v1/connector/write/confirm", json=body)
        second = client.post("/api/v1/connector/write/confirm", json=body)
        assert first.status_code == 200 and second.status_code == 200
        assert calls["n"] == 1                       # 第二次没有转发写请求
        assert second.json()["data"]["deduplicated"] is True
        assert second.json()["data"]["id"] == 11     # 回放同一个结果

    def test_same_token_scoped_by_user(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"id": calls["n"]}})

        monkeypatch.setattr("requests.post", fake_post)
        token = "idem-token-scope"
        client.post("/api/v1/connector/write/confirm",
                    json=self._body_with_token(token))
        client.post("/api/v1/connector/write/confirm",
                    json=self._body_with_token(token, user_id=8))
        assert calls["n"] == 2   # 不同用户同 token 不能互相回放

    def test_failure_not_cached_then_retry_succeeds(self, client, monkeypatch):
        state = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            state["n"] += 1
            if state["n"] == 1:
                return _Resp(500, None, text="boom")
            return _Resp(200, {"ok": True, "data": {"id": 12}})

        monkeypatch.setattr("requests.post", fake_post)
        body = self._body_with_token("idem-token-retry")
        first = client.post("/api/v1/connector/write/confirm", json=body)
        second = client.post("/api/v1/connector/write/confirm", json=body)
        assert first.status_code == 502
        assert "可重试" in first.json()["message"]
        assert second.status_code == 200
        assert second.json()["data"]["id"] == 12
        assert state["n"] == 2

    def test_overlong_token_rejected_without_forward(self, client, monkeypatch):
        """超过 64 字符的 token：明确 400，不截断、不转发（docs/195）。"""
        seen = _stub_http(monkeypatch, {"id": 1})
        resp = client.post("/api/v1/connector/write/confirm",
                           json=self._body_with_token("t" * 65))
        assert resp.status_code == 400
        assert resp.json()["detail"] == "BAD_CLIENT_TOKEN"
        assert seen == {}

    def test_token_sharing_first_64_chars_not_deduplicated(self, client, monkeypatch):
        """64 位与前 64 位相同的超长 token 不是同一次写：旧实现会截断后回放（docs/195）。"""
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"id": calls["n"]}})

        monkeypatch.setattr("requests.post", fake_post)
        shared = "a" * 64
        first = client.post("/api/v1/connector/write/confirm",
                            json=self._body_with_token(shared))
        second = client.post("/api/v1/connector/write/confirm",
                             json=self._body_with_token(shared + "tail"))
        assert first.status_code == 200
        assert second.status_code == 400
        assert calls["n"] == 1              # 第二次既没转发，也没被当成重复回放
        assert second.json()["detail"] == "BAD_CLIENT_TOKEN"

    def test_same_token_changed_duration_conflicts(self, client, monkeypatch):
        """同 token 改了时长：进程内缓存也不能回放旧结果（docs/198）。"""
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"id": 11, "status": "pending"}})

        monkeypatch.setattr("requests.post", fake_post)
        base = self._body_with_token("idem-conflict-ex-1")
        first = client.post("/api/v1/connector/write/confirm", json=base)
        assert first.status_code == 200

        changed = self._body_with_token("idem-conflict-ex-1")
        changed["params"]["duration_min"] = 60
        second = client.post("/api/v1/connector/write/confirm", json=changed)

        assert second.status_code == 409
        assert second.json()["detail"] == "WRITE_CONFLICT"
        assert "不一致" in second.json()["message"]
        assert calls["n"] == 1, "冲突时不应再转发写请求"

    def test_same_token_changed_weight_conflicts(self, client, monkeypatch):
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"meal_id": 5, "item_id": 6}})

        monkeypatch.setattr("requests.post", fake_post)
        params = {"eat_date": "2026-10-17", "meal_type": "午餐",
                  "food_name": "米饭", "food_id": 3, "eat_weight": 200,
                  "client_token": "idem-conflict-diet-1"}
        first = client.post("/api/v1/connector/write/confirm",
                            json={"user_id": 7, "actor_id": 7, "connector": "diet_add", "params": dict(params)})
        assert first.status_code == 200

        params["eat_weight"] = 250
        second = client.post("/api/v1/connector/write/confirm",
                             json={"user_id": 7, "actor_id": 7, "connector": "diet_add", "params": dict(params)})

        assert second.status_code == 409
        assert second.json()["detail"] == "WRITE_CONFLICT"
        assert calls["n"] == 1

    def test_batch_item_count_change_conflicts(self, client, monkeypatch):
        """批量：明细条数从 1 变 2，同 token 必须冲突，不能回放一条的结果。"""
        from agent import write_intent
        monkeypatch.setattr(write_intent, "_load_food_catalog",
                            lambda: [{"food_id": 1, "food_name": "米饭", "calorie": 116},
                                     {"food_id": 4, "food_name": "鸡胸肉", "calorie": 133}])
        calls = {"n": 0}

        def fake_post(url, json=None, headers=None, timeout=None):
            calls["n"] += 1
            return _Resp(200, {"ok": True, "data": {"meal_id": 5, "item_ids": [6]}})

        monkeypatch.setattr("requests.post", fake_post)
        params = {"eat_date": "2026-10-17", "meal_type": "午餐",
                  "client_token": "idem-conflict-batch-1"}
        one = {"user_id": 7, "actor_id": 7, "connector": "diet_add", "params": dict(params),
               "items": [{"food_name": "米饭", "food_id": 1, "eat_weight": 200}]}
        two = {"user_id": 7, "actor_id": 7, "connector": "diet_add", "params": dict(params),
               "items": [{"food_name": "米饭", "food_id": 1, "eat_weight": 200},
                         {"food_name": "鸡胸肉", "food_id": 4, "eat_weight": 150}]}

        assert client.post("/api/v1/connector/write/confirm", json=one).status_code == 200
        second = client.post("/api/v1/connector/write/confirm", json=two)

        assert second.status_code == 409
        assert second.json()["detail"] == "WRITE_CONFLICT"
        assert calls["n"] == 1

    def test_java_content_conflict_propagates_as_409(self, client, monkeypatch):
        """Java 权威判定返回 409 + 冲突码：Python 原样上报冲突，不降级成 502。"""

        def fake_post(url, json=None, headers=None, timeout=None):
            return _Resp(409, {"ok": False, "error": "clientToken already used with different content",
                               "code": "IDEMPOTENCY_CONTENT_CONFLICT", "conflict": True})

        monkeypatch.setattr("requests.post", fake_post)
        resp = client.post("/api/v1/connector/write/confirm",
                           json=self._body_with_token("idem-conflict-java-1"))

        assert resp.status_code == 409
        assert resp.json()["detail"] == "WRITE_CONFLICT"
        assert "不一致" in resp.json()["message"]

    def test_java_busy_conflict_is_not_content_conflict(self, client, monkeypatch):
        """409 但不是内容冲突（并发进行中）仍走可重试失败，语义不混。"""

        def fake_post(url, json=None, headers=None, timeout=None):
            return _Resp(409, {"ok": False, "error": "duplicate write in progress"})

        monkeypatch.setattr("requests.post", fake_post)
        resp = client.post("/api/v1/connector/write/confirm",
                           json=self._body_with_token("idem-busy-java-1"))

        assert resp.status_code == 502
        assert resp.json()["detail"] == "WRITE_FAILED"

    def test_diet_add_params_forwarded(self, client, monkeypatch):
        """饮食写回走同一确认通道，线上参数名与声明一致。"""
        seen = _stub_http(monkeypatch, {"meal_id": 5, "item_id": 6})
        body = {
            "user_id": 7, "actor_id": 7, "connector": "diet_add",
            "params": {"eat_date": "2026-10-17", "meal_type": "午餐",
                       "food_name": "米饭", "food_id": 3, "eat_weight": 200,
                       "client_token": "diet-token-forward"},
        }
        resp = client.post("/api/v1/connector/write/confirm", json=body)
        assert resp.status_code == 200, resp.text
        assert seen["url"].endswith("/api/internal/tools-write/diet-add")
        assert seen["json"] == {"userId": 7, "actorId": 7, "eatDate": "2026-10-17",
                                "mealType": "午餐", "foodName": "米饭",
                                "foodId": 3, "eatWeight": 200,
                                "clientToken": "diet-token-forward"}
        assert resp.json()["data"]["meal_id"] == 5
