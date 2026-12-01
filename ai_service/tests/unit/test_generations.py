# -*- coding: utf-8 -*-
"""P3-P0 回滚门测试：生成物存储 / Prompt 即时回滚 / 路由端点。

分三层：
1. 存储层（纯逻辑，用临时库，不污染 data/）
2. Prompt 层（覆盖请求停在待批准 / 人工批准后才落盘 / 回退需人工+原因，用临时目录）
3. 路由层（FastAPI TestClient 只挂 generations router，避免加载 orchestrator）
"""

import json
import os
import sys

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from config.settings import settings  # noqa: E402
from generations import prompt_control  # noqa: E402
from generations.prompt_rollback import (  # noqa: E402
    list_overrides,
    override_path,
    remove_override,
    write_override,
)
from generations.store import (  # noqa: E402
    STATUS_ACTIVE,
    STATUS_RECALLED,
    STATUS_REPLACED,
    GenerationStore,
)
from prompts.cloud import CLOUD_PROMPTS  # noqa: E402

# 候选覆盖文本 = 现基线 + 一条"缺失不得当作 0"的补充要求。
# 它是真实候选（不是占位串）：结构评测要求开发集全部通过，占位串必然被拦。
_QA_OVERRIDE_TEXT = (
    CLOUD_PROMPTS["qa"]
    + "\n7. 可信上下文中的 D 表示缺失：D 不得当作 0，也不得编造数值，需明确说明该项缺失。\n"
)


# ============================================================
# 1. 存储层
# ============================================================

def _store(tmp_path):
    return GenerationStore(db_path=str(tmp_path / "gen_test.db"))


def test_record_creates_active_generation(tmp_path):
    s = _store(tmp_path)
    rec = s.record("proactive_notification", "你今天该运动了", user_id=12,
                   prompt_version="h123", meta={"route": "C"})
    assert rec["status"] == STATUS_ACTIVE
    assert rec["type"] == "proactive_notification"
    assert rec["user_id"] == 12
    assert rec["prompt_version"] == "h123"
    assert rec["meta"] == {"route": "C"}
    assert rec["generation_id"]
    assert rec["version"]  # 内容哈希自动派生


def test_record_rejects_empty(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(ValueError):
        s.record("", "x")
    with pytest.raises(ValueError):
        s.record("chat", "")


def test_get_nonexistent_returns_none(tmp_path):
    s = _store(tmp_path)
    assert s.get("nope") is None


def test_recall_makes_inactive_and_idempotent(tmp_path):
    s = _store(tmp_path)
    rec = s.record("proactive_notification", "错误提醒", user_id=12)
    gid = rec["generation_id"]
    r1 = s.recall(gid, reason="误触达")
    assert r1["status"] == STATUS_RECALLED
    assert r1["recall_reason"] == "误触达"
    assert s.is_active(gid) is False
    # 幂等：再次 recall 已撤回的记录不报错，返回当前态
    r2 = s.recall(gid)
    assert r2["status"] == STATUS_RECALLED


def test_recall_nonexistent_raises(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(KeyError):
        s.recall("ghost")


def test_recall_user_id_mismatch_forbidden(tmp_path):
    s = _store(tmp_path)
    rec = s.record("proactive_notification", "x", user_id=12)
    with pytest.raises(PermissionError):
        s.recall(rec["generation_id"], user_id=99)


def test_replace_creates_new_and_links_old(tmp_path):
    s = _store(tmp_path)
    old = s.record("proactive_notification", "旧内容", user_id=12)
    gid = old["generation_id"]
    new = s.replace(gid, "更正后的内容", prompt_version="h999")
    assert new["status"] == STATUS_ACTIVE
    assert new["generation_id"] != gid
    assert new["meta"]["replaces"] == gid
    # 旧记录被标 replaced，并指向新记录
    old_after = s.get(gid)
    assert old_after["status"] == STATUS_REPLACED
    assert old_after["replaced_by"] == new["generation_id"]
    # 旧记录不再 active，新记录 active
    assert s.is_active(gid) is False
    assert s.is_active(new["generation_id"]) is True


def test_replace_requires_active(tmp_path):
    s = _store(tmp_path)
    old = s.record("proactive_notification", "x", user_id=12)
    gid = old["generation_id"]
    s.recall(gid)
    with pytest.raises(ValueError):
        s.replace(gid, "更正")


def test_replace_nonexistent_raises(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(KeyError):
        s.replace("ghost", "new")


def test_list_for_user_filters(tmp_path):
    s = _store(tmp_path)
    s.record("proactive_notification", "a", user_id=12)
    s.record("proactive_notification", "b", user_id=99)
    s.record("chat", "c", user_id=12)
    by12 = s.list_for_user(user_id=12)
    assert len(by12) == 2
    by12_proactive = s.list_for_user(user_id=12, gen_type="proactive_notification")
    assert len(by12_proactive) == 1
    all_ = s.list_for_user()  # 不传 user_id 返回全部
    assert len(all_) == 3


# ============================================================
# 2. Prompt 层即时回滚
# ============================================================

@pytest.fixture
def temp_overrides(tmp_path, monkeypatch):
    d = str(tmp_path / "overrides")
    os.makedirs(d, exist_ok=True)
    monkeypatch.setattr(settings, "PROMPT_OVERRIDES_DIR", d)
    return d


def test_write_override_creates_file_and_reloads(temp_overrides):
    res = write_override("qa", "cloud", "新模板文本", version="v2", percent=10)
    assert res["action"] == "written"
    assert os.path.isfile(res["file"])
    items = list_overrides()
    assert any(i["file"] == "qa.cloud.json" for i in items)
    assert any(i.get("version") == "v2" for i in items)


def test_mode_normalization_in_filename(temp_overrides):
    # local 应归一为 rewrite（与 registry 一致）
    res = write_override("qa", "local", "文本")
    assert os.path.basename(res["file"]) == "qa.rewrite.json"


def test_remove_override_rolls_back(temp_overrides):
    write_override("qa", "cloud", "文本")
    assert any(i["file"] == "qa.cloud.json" for i in list_overrides())
    res = remove_override("qa", "cloud")
    assert res["action"] == "removed"
    assert res["existed"] is True
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_remove_nonexistent_override_is_noop(temp_overrides):
    res = remove_override("qa", "cloud")
    assert res["existed"] is False
    assert res["removed"] is False


def test_override_filename_rejects_path_traversal(temp_overrides):
    with pytest.raises(ValueError):
        write_override("../evil", "cloud", "x")
    with pytest.raises(ValueError):
        write_override("", "cloud", "x")


# ============================================================
# 3. 路由层（只挂 generations router）
# ============================================================

@pytest.fixture
def client(tmp_path, monkeypatch):
    from generations import store as store_mod
    import routers.generations as gen_router

    s = GenerationStore(db_path=str(tmp_path / "gen_router.db"))
    monkeypatch.setattr(store_mod, "generation_store", s)
    monkeypatch.setattr(gen_router, "generation_store", s)

    # prompt 回滚用临时目录
    od = str(tmp_path / "overrides")
    os.makedirs(od, exist_ok=True)
    monkeypatch.setattr(settings, "PROMPT_OVERRIDES_DIR", od)

    # prompt 覆盖的批准/生效台账与自优化共用同一目录（受 SELF_OPT_DATA_DIR 控制）
    monkeypatch.setenv("SELF_OPT_DATA_DIR", str(tmp_path / "selfopt"))

    app = FastAPI()
    app.include_router(gen_router.router)
    return TestClient(app)


def test_api_create_and_get(client):
    r = client.post("/api/v1/generations", json={
        "type": "proactive_notification", "content": "提醒内容", "user_id": 7})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    gid = body["data"]["generation_id"]
    g = client.get(f"/api/v1/generations/{gid}")
    assert g.json()["data"]["content"] == "提醒内容"


def test_api_create_missing_fields(client):
    r = client.post("/api/v1/generations", json={"content": "x"})
    assert r.status_code == 400
    r2 = client.post("/api/v1/generations", json={"type": "chat"})
    assert r2.status_code == 400


def test_api_recall_flow(client):
    gid = client.post("/api/v1/generations", json={
        "type": "proactive_notification", "content": "误发"}).json()["data"]["generation_id"]
    r = client.post(f"/api/v1/generations/{gid}/recall",
                    json={"reason": "测试撤回"})
    assert r.json()["data"]["status"] == STATUS_RECALLED
    # 撤回后 is_active 反映在 get 里
    g = client.get(f"/api/v1/generations/{gid}").json()["data"]
    assert g["status"] == STATUS_RECALLED


def test_api_replace_flow(client):
    gid = client.post("/api/v1/generations", json={
        "type": "proactive_notification", "content": "旧"}).json()["data"]["generation_id"]
    r = client.post(f"/api/v1/generations/{gid}/replace",
                    json={"content": "新更正"})
    body = r.json()
    assert body["data"]["replaces"] == gid
    new_id = body["data"]["generation_id"]
    old = client.get(f"/api/v1/generations/{gid}").json()["data"]
    new = client.get(f"/api/v1/generations/{new_id}").json()["data"]
    assert old["status"] == STATUS_REPLACED
    assert old["replaced_by"] == new_id
    assert new["status"] == STATUS_ACTIVE


def test_api_list_filter(client):
    client.post("/api/v1/generations", json={
        "type": "chat", "content": "a", "user_id": 5})
    client.post("/api/v1/generations", json={
        "type": "chat", "content": "b", "user_id": 6})
    r = client.get("/api/v1/generations", params={"user_id": 5})
    assert r.json()["data"]["count"] == 1


def _override_request(client, **overrides):
    body = {"func_type": "qa", "mode": "cloud", "text": _QA_OVERRIDE_TEXT,
            "version": "v9",
            "percent": 100, "reason": "演练：替换问答模板"}
    body.update(overrides)
    return client.post("/api/v1/generations/prompt-overrides", json=body)


def _eval(request_id):
    """跑独立结构评测（AI 可执行，只产出证据，不产生批准）。"""
    return prompt_control.evaluate_override(request_id=request_id)


def _apply(client, request_id, approval_id, applied_by="human:alice"):
    return client.post("/api/v1/generations/prompt-overrides", json={
        "request_id": request_id, "approval_id": approval_id,
        "applied_by": applied_by})


def test_api_prompt_override_without_approval_stays_pending(client):
    before = list_overrides()
    r = _override_request(client)
    assert r.status_code == 202
    data = r.json()["data"]
    assert data["status"] == "pending_approval"
    assert data["request_id"]
    # 关键：没有批准就不落盘，覆盖文件列表与改动前完全一致
    assert list_overrides() == before
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_api_prompt_override_requires_reason(client):
    r = _override_request(client, reason="")
    assert r.status_code == 400
    assert r.json()["detail"] == "INVALID_INPUT"
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_api_prompt_override_apply_without_approval_denied(client):
    rid = _override_request(client).json()["data"]["request_id"]
    # 只有 request_id 没有 approval_id：直接 400，不进入生效分支
    r = client.post("/api/v1/generations/prompt-overrides", json={
        "request_id": rid, "applied_by": "human:alice"})
    assert r.status_code == 400
    # 伪造 approval_id：台账里找不到人工批准 → 403
    r2 = _apply(client, rid, "pova-not-exist")
    assert r2.status_code == 403
    assert r2.json()["detail"] == "APPROVAL_REQUIRED"
    assert "APPROVAL_REQUIRED" in r2.json()["message"]
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_ai_cannot_approve_prompt_override(client):
    rid = _override_request(client).json()["data"]["request_id"]
    with pytest.raises(PermissionError):
        prompt_control.approve_override(
            request_id=rid, approver="ai:optimizer", reason="AI 想直接放行")
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_ai_apply_denied_even_with_human_approval(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对后同意")
    r = _apply(client, rid, approval["approval_id"], applied_by="ai:optimizer")
    assert r.status_code == 403
    assert r.json()["detail"] == "APPROVAL_REQUIRED"
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_api_prompt_override_applies_only_after_human_approval(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对模板后同意")
    report = _eval(rid)
    assert report["status"] == "pass"
    r = _apply(client, rid, approval["approval_id"])
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["status"] == "applied"
    assert data["approval_id"] == approval["approval_id"]
    assert os.path.isfile(override_path("qa", "cloud"))


def test_content_change_after_approval_is_rejected(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对后同意")
    path = os.path.join(
        os.environ["SELF_OPT_DATA_DIR"], "prompt_override_requests", f"{rid}.json")
    with open(path, "r", encoding="utf-8") as handle:
        doc = json.load(handle)
    doc["payload"]["text"] = "批准之后被替换的文本"
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False)
    r = _apply(client, rid, approval["approval_id"])
    assert r.status_code == 400
    assert "content_hash" in r.json()["message"]
    assert not any(i["file"] == "qa.cloud.json" for i in list_overrides())


def test_api_prompt_override_rollback_requires_human_and_reason(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对后同意")
    assert _eval(rid)["status"] == "pass"
    assert _apply(client, rid, approval["approval_id"]).status_code == 200
    assert os.path.isfile(override_path("qa", "cloud"))

    # 缺 actor/reason：拒绝，文件仍在
    assert client.delete("/api/v1/generations/prompt-overrides/qa/cloud").status_code == 403
    # AI 身份：拒绝
    r = client.delete("/api/v1/generations/prompt-overrides/qa/cloud",
                      params={"actor": "ai:optimizer", "reason": "AI 想回退"})
    assert r.status_code == 403
    assert os.path.isfile(override_path("qa", "cloud"))
    # 人工 + 原因：回退成功
    r2 = client.delete("/api/v1/generations/prompt-overrides/qa/cloud",
                       params={"actor": "human:alice", "reason": "演练回退到基线"})
    assert r2.status_code == 200
    assert not os.path.isfile(override_path("qa", "cloud"))


def test_approval_is_one_shot_so_rollback_cannot_be_undone_silently(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对后同意")
    assert _eval(rid)["status"] == "pass"
    assert _apply(client, rid, approval["approval_id"]).status_code == 200
    r = client.delete("/api/v1/generations/prompt-overrides/qa/cloud",
                      params={"actor": "human:alice", "reason": "人工回退"})
    assert r.status_code == 200
    # 旧批准已被用掉：不能拿它把回退悄悄撤销
    again = _apply(client, rid, approval["approval_id"])
    assert again.status_code == 403
    assert "APPROVAL_CONSUMED" in again.json()["message"]
    assert not os.path.isfile(override_path("qa", "cloud"))


def test_prompt_override_ledger_is_the_shared_self_optimization_ledger(client):
    rid = _override_request(client).json()["data"]["request_id"]
    approval = prompt_control.approve_override(
        request_id=rid, approver="human:alice", reason="核对后同意")
    assert _eval(rid)["status"] == "pass"
    _apply(client, rid, approval["approval_id"])
    client.delete("/api/v1/generations/prompt-overrides/qa/cloud",
                  params={"actor": "human:alice", "reason": "演练回退"})

    ledger_path = os.path.join(os.environ["SELF_OPT_DATA_DIR"], "prompt_overrides.jsonl")
    with open(ledger_path, "r", encoding="utf-8") as handle:
        events = [json.loads(line) for line in handle if line.strip()]
    kinds = [e["event"] for e in events]
    assert kinds == ["requested", "approved", "applied", "rolled_back"]
    approved = events[1]
    assert approved["approver_type"] == "human"
    assert approved["ai_precheck_is_basis"] is False
    assert approved["content_hash"] == events[2]["content_hash"]
    assert events[2]["approval_id"] == approved["approval_id"]
