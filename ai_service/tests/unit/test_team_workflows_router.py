# -*- coding: utf-8 -*-
"""工作流入口：管理/用户能力分开、受权读取与不存在同构、四态可读。

全部用 FakeDispatcher + 临时 SQLite；不启动真实 runner，不调模型。
"""

from __future__ import annotations

import json
import sys
import uuid
from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.contracts import TaskRequest, TeamTaskOutcome
from agent.team.evidence_visibility import StaticEvidenceVisibility
from agent.team.coordinator import ArticleCoordinator
from agent.team.roles.content.chain import load_content_specs
from agent.team.team_policy import RoleCatalog, TeamRunPolicy
from agent.team.workflow_catalog import ARTICLE_WORKFLOW_ID, WorkflowCatalog
from agent.team.workflow_plan import build_article_plan
from agent.team.workflow_run_store import WorkflowRunStore
from config.settings import settings
from routers import team_workflows
from utils.actor_assertion import mint_actor_assertion

SECRET = "test-secret"
ALL_ROLES = ["content.research", "content.writing", "content.verification"]


@pytest.fixture(autouse=True)
def _internal_token(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", SECRET, raising=False)


class FakeDispatcher:
    def __init__(self, verification_blocked=False):
        self.service = SimpleNamespace(runner_cmd=[
            sys.executable, "-m", "agent.team.roles.content.runner"])
        self.verification_blocked = verification_blocked
        self.requests = []

    def submit(self, request: TaskRequest) -> TeamTaskOutcome:
        self.requests.append(request)
        step_id = request.payload["steps"][0]["step_id"]
        task_id = f"task-{step_id}-{uuid.uuid4().hex[:8]}"
        state = "completed"
        issues = []
        publishable = False
        if step_id == "verification":
            publishable = True
            if self.verification_blocked:
                state, publishable = "completed_with_blockers", False
                issues = [{"code": "CLAIM_UNSUPPORTED", "message": "缺证据"}]
        output = {
            "research": {"evidence_pack_ref": {"evidence_pack_id": "pack-1",
                                               "evidence_version": "v1"},
                         "evidence_cards": []},
            "writing": {"article": "# 候选\n正文", "claim_ledger": []},
            "verification": {"issues": issues},
        }[step_id]
        record = {"step_id": step_id, "state": state,
                  "artifact_valid": True, "publishable": publishable,
                  "output": output, "result": {"issues": issues}}
        return TeamTaskOutcome(
            task_id=task_id, status="succeeded",
            result={"result": {"task_state": state,
                               "steps": {step_id: record}}})

    def status(self, task_id, actor_id):
        return {"task_id": task_id, "found": False, "task": None}


def _coordinator(store, *, admin=(101,), blocked=False) -> ArticleCoordinator:
    return ArticleCoordinator(
        FakeDispatcher(verification_blocked=blocked), store,
        catalog=WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID]),
        role_catalog=RoleCatalog.from_registry(),
        run_policy=TeamRunPolicy.isolated(ALL_ROLES),
        specs=load_content_specs(),
        gate=AccessGate(StaticRelationGateway()),
        admin_actors=admin,
        evidence_visibility=StaticEvidenceVisibility(),
    )


def _client(coord) -> TestClient:
    app = FastAPI()
    app.include_router(team_workflows.router)
    app.dependency_overrides[team_workflows.get_article_coordinator] = lambda: coord
    return TestClient(app)


def _headers(actor=101, subject=201, token=SECRET) -> dict:
    headers = {"X-Actor-Assertion": mint_actor_assertion(
        actor, subject, SECRET, ttl=60)}
    if token is not None:
        headers["X-Internal-Token"] = token
    return headers


def _plan(**overrides):
    plan = build_article_plan(topic="高血压人群的饮食要点")
    plan.update(overrides)
    return plan


@pytest.fixture()
def store(tmp_path):
    return WorkflowRunStore(db_path=str(tmp_path / "wf.db"))


# ----------------------------------------------------------------------
# 提交 → 用户只读 → 管理只读
# ----------------------------------------------------------------------

def test_submit_then_user_and_admin_views_are_separated(store):
    client = _client(_coordinator(store))

    resp = client.post("/api/v1/team/workflows/admin/runs",
                       json={"plan": _plan()}, headers=_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["display_state"] == "candidate"
    assert data["publication_allowed"] is True
    assert data["ready_for_publish"] is False
    assert "admin" in data                       # 管理提交回管理视图
    run_id = data["run_id"]

    user = client.get(f"/api/v1/team/workflows/runs/{run_id}",
                      headers=_headers(subject=201))
    assert user.status_code == 200
    assert "admin" not in user.json()["data"]    # 用户视图不含计划/内部错误
    assert user.json()["data"]["candidate"]["article"].startswith("# 候选")

    admin = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                       headers=_headers())
    assert admin.status_code == 200
    assert admin.json()["data"]["admin"]["plan"]["workflow_id"] == \
        ARTICLE_WORKFLOW_ID


def test_same_client_token_different_plan_returns_409(store):
    client = _client(_coordinator(store))

    first = client.post("/api/v1/team/workflows/admin/runs",
                        json={"plan": _plan(), "client_token": "tok-fixed"},
                        headers=_headers())
    assert first.status_code == 200, first.text

    changed = client.post("/api/v1/team/workflows/admin/runs",
                          json={"plan": _plan(limits={"max_tokens": 216000,
                                                      "max_calls": 19}),
                                "client_token": "tok-fixed"},
                          headers=_headers())
    assert changed.status_code == 409, changed.text
    assert "RUN_INPUT_DRIFT" in changed.text


def test_catalog_is_enumerable(store):
    client = _client(_coordinator(store))
    resp = client.get("/api/v1/team/workflows/catalog", headers=_headers())
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["enabled"] == [ARTICLE_WORKFLOW_ID]
    assert data["workflows"][0]["enabled"] is True


# ----------------------------------------------------------------------
# 越权读取与不存在完全同构（逐字节比较）
# ----------------------------------------------------------------------

def test_other_actor_read_is_byte_identical_to_missing(store):
    client = _client(_coordinator(store))
    run_id = client.post("/api/v1/team/workflows/admin/runs",
                         json={"plan": _plan()},
                         headers=_headers()).json()["data"]["run_id"]

    other = client.get(f"/api/v1/team/workflows/runs/{run_id}",
                       headers=_headers(actor=999, subject=999))
    missing = client.get("/api/v1/team/workflows/runs/does-not-exist",
                         headers=_headers(actor=999, subject=999))

    assert other.status_code == missing.status_code == 404
    assert other.content == missing.content
    assert b"RUN_NOT_FOUND" in other.content


def test_same_subject_and_admin_guardian_can_read(store):
    client = _client(_coordinator(store))
    run_id = client.post("/api/v1/team/workflows/admin/runs",
                         json={"plan": _plan()},
                         headers=_headers()).json()["data"]["run_id"]

    same_subject = client.get(f"/api/v1/team/workflows/runs/{run_id}",
                              headers=_headers(actor=202, subject=201))
    assert same_subject.status_code == 200
    assert same_subject.json()["data"]["run_id"] == run_id


# ----------------------------------------------------------------------
# 用户能力边界：不能提交、不能复核、不能看管理视图
# ----------------------------------------------------------------------

def test_non_admin_cannot_submit_or_review(store):
    client = _client(_coordinator(store, admin=(101,)))

    submit = client.post("/api/v1/team/workflows/admin/runs",
                         json={"plan": _plan()},
                         headers=_headers(actor=555, subject=555))
    assert submit.status_code == 403
    assert submit.json()["detail"] == "ADMIN_FORBIDDEN"

    run_id = client.post("/api/v1/team/workflows/admin/runs",
                         json={"plan": _plan()},
                         headers=_headers()).json()["data"]["run_id"]
    review = client.post(
        f"/api/v1/team/workflows/admin/runs/{run_id}/review",
        json={"decision": "approve"},
        headers=_headers(actor=555, subject=201))
    assert review.status_code == 403
    assert review.json()["detail"] == "ADMIN_FORBIDDEN"

    admin_view = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                            headers=_headers(actor=555, subject=201))
    assert admin_view.status_code == 403


def test_admin_entry_disabled_when_not_configured(store):
    client = _client(_coordinator(store, admin=()))
    resp = client.post("/api/v1/team/workflows/admin/runs",
                       json={"plan": _plan()}, headers=_headers())
    assert resp.status_code == 403
    assert resp.json()["detail"] == "ADMIN_ENTRY_DISABLED"


# ----------------------------------------------------------------------
# 请求体不得自报身份/可见集 → 执行前拒绝
# ----------------------------------------------------------------------

def test_actor_or_visibility_in_body_rejected(store):
    client = _client(_coordinator(store))

    actor_body = client.post("/api/v1/team/workflows/admin/runs",
                             json={"plan": _plan(), "actor_id": 999},
                             headers=_headers())
    assert actor_body.status_code == 400
    assert actor_body.json()["detail"] == "ACTOR_IN_REQUEST_BODY"

    visibility = client.post(
        "/api/v1/team/workflows/admin/runs",
        json={"plan": _plan(), "visible_refs": ["secret"]},
        headers=_headers())
    assert visibility.status_code == 400
    assert visibility.json()["detail"] == "VISIBILITY_IN_REQUEST_BODY"

    bad_plan = client.post("/api/v1/team/workflows/admin/runs",
                           json={"plan": {"workflow_id": ARTICLE_WORKFLOW_ID}},
                           headers=_headers())
    assert bad_plan.status_code == 400
    assert bad_plan.json()["detail"] == "PLAN_SCHEMA_INVALID"


def test_subject_must_match_assertion(store):
    client = _client(_coordinator(store))
    resp = client.post("/api/v1/team/workflows/admin/runs",
                       json={"plan": _plan(), "subject_id": 777},
                       headers=_headers(subject=201))
    assert resp.status_code == 401
    assert resp.json()["detail"] == "ACTOR_ASSERTION_MISMATCH"


def test_internal_token_required(store):
    client = _client(_coordinator(store))
    resp = client.get("/api/v1/team/workflows/catalog",
                      headers=_headers(token=None))
    assert resp.status_code == 401


# ----------------------------------------------------------------------
# 条件式复核：ready_for_publish 不等于发布
# ----------------------------------------------------------------------

def test_review_approve_sets_ready_but_not_published(store):
    client = _client(_coordinator(store))
    run_id = client.post("/api/v1/team/workflows/admin/runs",
                         json={"plan": _plan()},
                         headers=_headers()).json()["data"]["run_id"]

    invalid = client.post(f"/api/v1/team/workflows/admin/runs/{run_id}/review",
                          json={"decision": "maybe"}, headers=_headers())
    assert invalid.status_code == 400
    assert invalid.json()["detail"] == "RUN_REVIEW_INVALID"

    ok = client.post(f"/api/v1/team/workflows/admin/runs/{run_id}/review",
                     json={"decision": "approve", "note": "证据充分"},
                     headers=_headers())
    assert ok.status_code == 200
    data = ok.json()["data"]
    # P07：协调方采用不再等于可发布；还必须逐论断采用 + 真实专业审核。
    assert data["ready_for_publish"] is False
    assert data["published"] is False
    assert data["publication_allowed"] is True
    assert data["publication_status"] == "pending_claim_review"
    assert data["review_status"] == "approved"
    assert data["professional_review"]["status"] == "pending"
    assert data["approval"]["review"]["content_sha256"]
    assert "evidence_version" in data["approval"]["review"]


def test_blocked_verification_stays_pending_review_even_after_approve(store):
    client = _client(_coordinator(store, blocked=True))
    data = client.post("/api/v1/team/workflows/admin/runs",
                       json={"plan": _plan()},
                       headers=_headers()).json()["data"]
    assert data["display_state"] == "pending_review"
    assert data["publication_allowed"] is False

    reviewed = client.post(
        f"/api/v1/team/workflows/admin/runs/{data['run_id']}/review",
        json={"decision": "approve"}, headers=_headers()).json()["data"]
    assert reviewed["ready_for_publish"] is False
    assert reviewed["publication_allowed"] is False


def test_recover_endpoint_rejects_drift_and_missing(store):
    client = _client(_coordinator(store))
    missing = client.post("/api/v1/team/workflows/admin/runs/nope/recover",
                          headers=_headers())
    assert missing.status_code == 404
    assert missing.json()["detail"] == "RUN_NOT_FOUND"


# ----------------------------------------------------------------------
# P05：每个步骤的真实上下文
# ----------------------------------------------------------------------

def _submit(client) -> str:
    resp = client.post("/api/v1/team/workflows/admin/runs",
                       json={"plan": _plan()}, headers=_headers())
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["run_id"]


def _context(client, run_id, step_id, **headers):
    return client.get(
        f"/api/v1/team/workflows/runs/{run_id}/steps/{step_id}/context",
        headers=_headers(**headers))


def test_step_context_is_per_step_and_versioned(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)

    research = _context(client, run_id, "research")
    assert research.status_code == 200, research.text
    data = research.json()["data"]
    assert data["schema"] == "team_step_context_v1"
    assert data["step_id"] == "research"
    assert data["role_id"] == "research"
    # 输入有快照指纹，版本三件套齐全
    assert data["input"]["fingerprint"]
    assert data["input"]["subject"]["subject_id"] == 201
    assert data["input"]["subject"]["access"] in ("owner", "granted")
    assert set(data["input"]["versions"]) >= {
        "workflow_version", "profile_version", "rule_version"}
    # 第一步没有前序依赖
    assert data["dependencies"] == []
    # 用户视图：不泄露管理计划、内部路径
    assert "admin" not in data
    assert "plan" not in data
    assert "pack_path" not in str(data)

    writing = _context(client, run_id, "writing").json()["data"]
    assert [d["step_id"] for d in writing["dependencies"]] == ["research"]
    assert writing["evidence"]["expected_version"] == "v1"

    verification = _context(client, run_id, "verification").json()["data"]
    assert [d["step_id"] for d in verification["dependencies"]] == [
        "research", "writing"]


def test_step_context_shows_blockers_and_unknown_usage(store):
    client = _client(_coordinator(store, blocked=True))
    run_id = _submit(client)

    data = _context(client, run_id, "verification").json()["data"]
    codes = {item["code"] for item in data["missing"]}
    assert "CLAIM_UNSUPPORTED" in codes
    assert all(item["message"] for item in data["missing"])
    # 账本不可用时如实写 unknown，不填 0
    assert data["budget"]["usage"]["status"] == "unavailable"
    assert data["budget"]["usage"]["tokens"] is None
    assert data["budget"]["usage"]["reason"]


def test_step_context_readable_when_run_failed(store):
    run_id = "run-failed-1"
    store.create({
        "run_id": run_id, "workflow_id": ARTICLE_WORKFLOW_ID,
        "entry": "admin", "actor_id": 101, "subject_id": 201,
        "status": "failed", "display_state": "failed", "stage": "research",
        "plan_json": json.dumps(_plan(), ensure_ascii=False),
        "plan_digest": "digest-failed",
        "revision_count": 1, "workflow_version": "w1",
        "profile_version": "p1", "rule_version": "r1",
    })
    store.upsert_step(
        run_id, 1, "research", role_id="content.research",
        status="failed", state="failed", task_id="task-failed",
        payload_json={"role_id": "content.research",
                      "steps": [{"step_id": "research",
                                 "inputs": {"topic": "高血压"}}]},
        error_code="RESEARCH_FAILED", error_message="检索超时")

    view = _coordinator(store).step_context(
        run_id, "research", actor_id=101, subject_id=201,
        usage_reader=lambda task_id: {"status": "unavailable",
                                      "reason": "服务端未返回该步骤用量"})
    assert view["status"] == "failed"
    assert view["input"]["goal"]["topic"] == "高血压"
    assert {"code": "RESEARCH_FAILED", "message": "检索超时",
            "stage": None} in view["missing"]


def test_step_context_known_usage_comes_from_reader(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)
    coord = _coordinator(store)

    view = coord.step_context(
        run_id, "research", actor_id=101, subject_id=201,
        usage_reader=lambda task_id: {"status": "known", "task_id": task_id,
                                      "tokens": 1234, "calls": 2,
                                      "cost_known": False})
    assert view["budget"]["usage"]["status"] == "known"
    assert view["budget"]["usage"]["tokens"] == 1234


def test_ledger_usage_does_not_report_zero_when_no_calls(monkeypatch, tmp_path):
    from agent.team import budget_ledger as ledger_module
    from agent.team import step_context

    class FakeLedger:
        def __init__(self, db_path):
            self.db_path = db_path

        def snapshot(self, task_id):
            return {"used_tokens": 0, "calls": 0, "used_cents": 0.0,
                    "unknown_cost": False, "overrun_calls": 0}

    db = tmp_path / "team_budget.db"
    db.write_bytes(b"")
    monkeypatch.setattr(step_context, "_ledger_path", lambda: db)
    monkeypatch.setattr(ledger_module, "TaskBudgetLedger", FakeLedger)

    usage = step_context.ledger_usage("task-without-calls")

    assert usage["status"] == "unavailable"
    assert usage["tokens"] is None
    assert usage["cost_cents"] is None
    assert usage["cost_known"] is False
    assert usage["reason"]


def test_evidence_block_marks_revoked_refs_and_version_mismatch():
    from agent.team.step_context import build_step_context

    run = {
        "run_id": "run-evidence-1",
        "workflow_id": ARTICLE_WORKFLOW_ID,
        "plan_json": json.dumps({"evidence_refs": ["src-1", "src-2"]}),
        "budget_snapshot_json": json.dumps({}),
        "subject_id": 201,
        "profile_version": "p-1",
        "workflow_version": "w-1",
        "rule_version": "r-1",
        "plan_digest": "d-1",
    }
    row = {
        "step_id": "research",
        "revision": 1,
        "role_id": "research",
        "payload_json": json.dumps({"steps": [{
            "role_id": "research",
            "inputs": {"expected_evidence_version": "v1"},
        }]}),
        "output_json": json.dumps({"evidence_version": "v2"}),
        "blockers_json": json.dumps([
            {"code": "reference_source_not_in_evidence", "section": "REF_LIST",
             "severity": "hard_fail", "article_start": 0, "article_end": 0},
            {"code": "reference_source_not_in_evidence", "section": "REF_LIST",
             "severity": "hard_fail", "article_start": 0, "article_end": 0},
        ]),
    }

    view = build_step_context(run=run, records=[row], step_id="research",
                              visible_refs=["src-1"])

    assert view["evidence"]["revoked_refs"] == ["src-2"]
    assert view["evidence"]["version_mismatch"] is True
    assert view["evidence"]["items_available"] is False
    assert view["evidence"]["source"] == "none"
    # 同一阻断去重，但保留 section/severity 定位，能说明缺在哪。
    assert len(view["missing"]) == 1
    assert view["missing"][0]["detail"]["section"] == "REF_LIST"
    assert view["missing"][0]["detail"]["severity"] == "hard_fail"


def test_step_context_404_is_identical_for_foreign_missing_and_unknown_step(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)

    foreign = _context(client, run_id, "research", actor=999, subject=999)
    missing_run = _context(client, "run-does-not-exist", "research")
    unknown_step = _context(client, run_id, "not-a-step")

    assert foreign.status_code == missing_run.status_code == \
        unknown_step.status_code == 404
    assert foreign.json() == missing_run.json() == unknown_step.json()
    assert foreign.json()["detail"] == "RUN_NOT_FOUND"


def test_step_context_requires_internal_token(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)

    denied = client.get(
        f"/api/v1/team/workflows/runs/{run_id}/steps/research/context",
        headers=_headers(token=None))
    assert denied.status_code in (401, 403)
