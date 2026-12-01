# -*- coding: utf-8 -*-
"""subject 校验的**真实 HTTP 入口**测试（docs/99 N1）。

为什么函数级测试不够
------------------
`normalize_user_id()` 返回 None 只说明"这个值不合法"，不说明"请求经过中间件
之后一定得到 400"。中间件可能在更早的地方返回别的错误码（比如必填字段校验
先命中），也可能根本没跑到这段代码。

所以这里用 ASGI transport **真的发请求**，断言的是响应状态码与错误码。

用 `httpx.ASGITransport` 而不是 `TestClient`：前者不触发 lifespan，
不会去连数据库/加载模型，测试更干净。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx  # noqa: E402

import main as app_module  # noqa: E402
from config.settings import settings  # noqa: E402


def _internal_headers() -> dict:
    """模拟 Java 内部调用：带上 X-Internal-Token。

    不带的话请求会先被鉴权中间件 401 —— 那证明鉴权在工作，但测不到
    subject 校验这一段。两段都要覆盖，所以这里把令牌带上。
    """
    token = (settings.INTERNAL_API_TOKEN or "").strip()
    return {"X-Internal-Token": token} if token else {}


@pytest.fixture(scope="module")
def client():
    transport = httpx.ASGITransport(app=app_module.app)
    return httpx.AsyncClient(transport=transport, base_url="http://test",
                             headers=_internal_headers())


@pytest.mark.anyio
@pytest.mark.parametrize("bad_uid, why", [
    ("²", "上标数字：isdigit 为真但 int() 会抛错"),
    ("³", "同上"),
    ("1" * 5000, "超长数字串：会撞 int 转换长度限制"),
    ("１２３", "全角数字"),
    ("١٢٣", "阿拉伯数字"),
    ("abc", "非数字"),
    ("1 OR 1=1", "注入尝试"),
    (-1, "负数"),
    (1.5, "小数"),
    (True, "布尔（int 子类）"),
    (2 ** 31, "超范围"),
])
async def test_invalid_subject_rejected_at_entry(client, bad_uid, why):
    """非法 user_id 必须在**中间件**被拦下，返回 400 INVALID_SUBJECT。"""
    r = await client.post("/api/v1/chat",
                          json={"message": "你好", "user_id": bad_uid})
    assert r.status_code == 400, f"{why}：期望 400，实际 {r.status_code} {r.text[:120]}"
    body = r.json()
    assert body.get("code") == "INVALID_SUBJECT", f"{why}：错误码不对 {body}"
    assert "user_id" in body.get("detail", ""), f"{why}：提示没说清是哪个字段"


@pytest.mark.anyio
async def test_missing_message_still_reported_first(client):
    """必填字段校验在前 —— 顺序不能乱，否则用户看不出真正的问题。"""
    r = await client.post("/api/v1/chat", json={"user_id": "²"})
    assert r.status_code == 400
    assert r.json().get("code") == "MISSING_FIELD", \
        f"缺 message 应该先报 MISSING_FIELD，实际 {r.json()}"


@pytest.mark.anyio
async def test_valid_subject_passes_the_gate(client):
    """合法 subject 不应被入口拦下（后续业务可能失败，但不是 INVALID_SUBJECT）。"""
    r = await client.post("/api/v1/chat",
                          json={"message": "你好", "user_id": "42"})
    if r.status_code == 400:
        assert r.json().get("code") != "INVALID_SUBJECT", \
            f"合法 user_id 被入口拦了：{r.json()}"
