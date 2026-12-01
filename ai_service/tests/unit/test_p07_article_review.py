# -*- coding: utf-8 -*-
"""P07：逐论断审核、批准版本绑定与自动失效。

全部使用 FakeDispatcher + 临时 SQLite + 静态可见集；不启动真实 runner，
不调用模型，不写正式库。
"""

from __future__ import annotations

import sys
import uuid
from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.contracts import TaskRequest, TeamTaskOutcome
from agent.team.coordinator import ArticleCoordinator
from agent.team.evidence_visibility import StaticEvidenceVisibility
from agent.team.roles.content.chain import load_content_specs
from agent.team.team_policy import RoleCatalog, TeamRunPolicy
from agent.team.workflow_catalog import ARTICLE_WORKFLOW_ID, WorkflowCatalog
from agent.team.workflow_plan import build_article_plan
from agent.team.workflow_run_store import WorkflowRunStore
from config.settings import settings
from routers import team_workflows
from services.article_claim_binding import bind_article_claims
from services.article_review import content_identity, sha256_text
from utils.actor_assertion import mint_actor_assertion

SECRET = "p07-secret"
ALL_ROLES = ["content.research", "content.writing", "content.verification"]
REF = "【#REF_LIST#】"

ARTICLE = (
    "【#SUMMARY_FAST#】\n阻力训练者需要更高蛋白摄入[1]。\n"
    "【#SUMMARY_DEEP#】\n研究显示，阻力训练者需要更高的蛋白摄入[1]。\n"
    "【#SUMMARY_ALL#】\n研究显示，阻力训练者需要更高的蛋白摄入[1]。\n"
    f"{REF}\n[1] 阻力训练蛋白需求研究. PMID: 28642676\n"
)
RECORDS = [{
    "pmid": "28642676",
    "title": "阻力训练蛋白需求研究",
    "content": "研究显示，阻力训练者需要更高的蛋白摄入。",
    "source_file": "paper.pdf",
    "locator": "local-abc",
    "page": "3",
}]


def _verification_output(article=ARTICLE, records=None, version="ev-1"):
    records = RECORDS if records is None else records
    binding = bind_article_claims(article, records, [])
    return {
        "article_sha256": sha256_text(article),
        "evidence_version": version,
        "evidence_identity": {
            "pack_id": "pack-1",
            "evidence_version": version,
            "records_sha256": "records-1",
            "chart_digest": "chart-1",
        },
        "claim_reviews": binding.get("claims") or [],
        "blockers": [],
        "summary": "机械核查完成",
    }


class ReviewDispatcher:
    def __init__(self, *, blocked=False):
        self.service = SimpleNamespace(runner_cmd=[
            sys.executable, "-m", "agent.team.roles.content.runner"])
        self.blocked = blocked

    def submit(self, request: TaskRequest) -> TeamTaskOutcome:
        step_id = request.payload["steps"][0]["step_id"]
        state = "completed"
        issues = []
        publishable = False
        if step_id == "verification":
            publishable = not self.blocked
            if self.blocked:
                state = "completed_with_blockers"
                issues = [{"code": "CLAIM_UNSUPPORTED", "message": "缺证据"}]
        output = {
            "research": {
                "evidence_pack_ref": {"evidence_pack_id": "pack-1",
                                      "evidence_version": "ev-1"},
                "evidence_cards": RECORDS,
            },
            "writing": {
                "article": ARTICLE,
                "claim_ledger": [],
                "evidence_records": {"kb_cards": RECORDS, "web_materials": []},
            },
            "verification": _verification_output(),
        }[step_id]
        record = {
            "step_id": step_id, "state": state, "artifact_valid": True,
            "publishable": publishable, "output": output,
            "result": {"issues": issues},
        }
        return TeamTaskOutcome(
            task_id=f"task-{step_id}-{uuid.uuid4().hex[:8]}",
            status="succeeded",
            result={"result": {"task_state": state,
                               "steps": {step_id: record}}})

    def status(self, task_id, actor_id):
        return {"task_id": task_id, "found": False, "task": None}


@pytest.fixture(autouse=True)
def _internal_token(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", SECRET, raising=False)


@pytest.fixture()
def store(tmp_path):
    return WorkflowRunStore(db_path=str(tmp_path / "p07.db"))


def _plan():
    plan = build_article_plan(topic="阻力训练者的蛋白质摄入")
    plan["evidence_refs"] = ["src-1"]
    return plan


def _coordinator(store, *, blocked=False, admin=(101,)) -> ArticleCoordinator:
    return ArticleCoordinator(
        ReviewDispatcher(blocked=blocked), store,
        catalog=WorkflowCatalog.isolated([ARTICLE_WORKFLOW_ID]),
        role_catalog=RoleCatalog.from_registry(),
        run_policy=TeamRunPolicy.isolated(ALL_ROLES),
        specs=load_content_specs(),
        gate=AccessGate(StaticRelationGateway()),
        admin_actors=admin,
        evidence_visibility=StaticEvidenceVisibility(["src-1"]),
    )


def _client(coord) -> TestClient:
    app = FastAPI()
    app.include_router(team_workflows.router)
    app.dependency_overrides[team_workflows.get_article_coordinator] = lambda: coord
    return TestClient(app)


def _headers(actor=101, subject=201) -> dict:
    return {
        "X-Actor-Assertion": mint_actor_assertion(actor, subject, SECRET, ttl=60),
        "X-Internal-Token": SECRET,
    }


def _submit(client) -> dict:
    response = client.post("/api/v1/team/workflows/admin/runs",
                           json={"plan": _plan()}, headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _approve(client, run_id) -> dict:
    response = client.post(
        f"/api/v1/team/workflows/admin/runs/{run_id}/review",
        json={"decision": "approve", "note": "协调方采用"},
        headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _packet(client, run_id, headers=None) -> dict:
    response = client.get(
        f"/api/v1/team/workflows/admin/runs/{run_id}/review-packet",
        headers=headers or _headers())
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ----------------------------------------------------------------------
# 逐论断视图
# ----------------------------------------------------------------------

def test_claim_packet_lists_support_missing_and_locator(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]

    packet = _packet(client, run_id)
    assert packet["schema"] == "article_review_packet_v1"
    assert packet["claims"], "应至少有一条可审核论断"
    assert packet["identity"]["article_sha256"]
    assert packet["identity"]["evidence_version"] == "ev-1"
    assert "不是语义蕴含或医学审核" in packet["capability_boundary"]

    located = [claim for claim in packet["claims"]
               if claim["locator"].get("available")]
    assert located, "论断应带定位，不能只给页码猜测"
    claim = located[0]
    assert claim["locator"]["source_file"] == "paper.pdf"
    assert claim["locator"]["locator"] == "local-abc"
    assert claim["locator"]["page"] == "3"
    assert claim["sentence_support"]["is_semantic_review"] is False
    assert claim["decision"]["status"] == "pending"


def test_approve_binds_content_and_evidence_versions(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    data = _approve(client, run_id)

    review = data["approval"]["review"]
    assert data["approval"]["status"] == "active"
    assert review["content_sha256"] == data["identity"]["article_sha256"]
    assert review["content_version"]
    assert review["evidence_version"] == "ev-1"
    assert review["evidence_digest"] == data["identity"]["evidence_digest"]
    assert review["source_status_digest"]
    assert data["review_status"] == "approved"
    assert data["publication_status"] == "pending_claim_review"
    assert data["ready_for_publish"] is False
    assert data["published"] is False
    assert data["professional_review"]["status"] == "pending"


# ----------------------------------------------------------------------
# 旧批准失效
# ----------------------------------------------------------------------

def test_content_change_invalidates_old_approval(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    _approve(client, run_id)

    row = store.get_step(run_id, 0, "writing")
    output = __import__("json").loads(row["output_json"])
    output["article"] = output["article"] + "\n追加一句未核查内容。"
    store.upsert_step(run_id, 0, "writing", output_json=output)

    data = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                      headers=_headers()).json()["data"]
    assert data["approval"]["status"] == "invalidated"
    assert "CONTENT_CHANGED" in data["approval"]["reasons"]
    assert data["review_status"] == "invalidated"
    assert data["ready_for_publish"] is False
    assert data["publication_status"] == "approval_invalidated"


def test_evidence_version_or_digest_change_invalidates(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    _approve(client, run_id)

    row = store.get_step(run_id, 0, "verification")
    output = __import__("json").loads(row["output_json"])
    output["evidence_version"] = "ev-2"
    output["evidence_identity"]["evidence_version"] = "ev-2"
    output["evidence_identity"]["records_sha256"] = "records-2"
    store.upsert_step(run_id, 0, "verification", output_json=output)

    data = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                      headers=_headers()).json()["data"]
    assert data["approval"]["status"] == "invalidated"
    assert "EVIDENCE_VERSION_CHANGED" in data["approval"]["reasons"]
    assert "EVIDENCE_DIGEST_CHANGED" in data["approval"]["reasons"]
    assert data["ready_for_publish"] is False


def test_source_withdrawal_invalidates_old_approval(store):
    coord = _coordinator(store)
    client = _client(coord)
    run_id = _submit(client)["run_id"]
    _approve(client, run_id)

    # 来源被撤回/降级后，服务端台账不再返回 src-1；旧批准必须 fail-closed。
    coord._evidence_visibility = StaticEvidenceVisibility([])

    data = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                      headers=_headers()).json()["data"]
    assert data["approval"]["status"] == "invalidated"
    assert "SOURCE_REVOKED_OR_DOWNGRADED" in data["approval"]["reasons"]
    assert data["ready_for_publish"] is False


# ----------------------------------------------------------------------
# 重复采用与越权
# ----------------------------------------------------------------------

def test_repeated_adoption_keeps_one_active_decision(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    packet = _packet(client, run_id)
    claim_id = packet["claims"][0]["claim_id"]

    url = f"/api/v1/team/workflows/admin/runs/{run_id}/claims/{claim_id}/review"
    first = client.post(url, json={"decision": "adopt", "reason": "第一次"},
                        headers=_headers())
    assert first.status_code == 200, first.text
    second = client.post(url, json={"decision": "adopt", "reason": "重复采用"},
                         headers=_headers())
    assert second.status_code == 200, second.text

    rows = store.claim_reviews(run_id)
    active = [row for row in rows if row["status"] == "active"]
    superseded = [row for row in rows if row["status"] == "superseded"]
    assert len(rows) == 2
    assert len(active) == 1
    assert len(superseded) == 1
    assert active[0]["reason"] == "重复采用"
    assert active[0]["actor_id"] == 101
    assert active[0]["content_sha256"] == packet["identity"]["article_sha256"]
    assert active[0]["evidence_version"] == "ev-1"
    view = second.json()["data"]
    item = next(c for c in view["claims"] if c["claim_id"] == claim_id)
    assert item["decision"]["status"] == "active"
    assert item["decision"]["content_version"] == packet["identity"]["content_version"]
    assert item["decision"]["evidence_version"] == "ev-1"


def test_non_admin_claim_review_is_forbidden(store):
    client = _client(_coordinator(store, admin=(101,)))
    run_id = _submit(client)["run_id"]
    claim_id = _packet(client, run_id)["claims"][0]["claim_id"]

    url = f"/api/v1/team/workflows/admin/runs/{run_id}/claims/{claim_id}/review"
    denied = client.post(url, json={"decision": "adopt"},
                         headers=_headers(actor=202))
    assert denied.status_code == 403
    assert denied.json()["detail"] == "ADMIN_FORBIDDEN"
    assert store.claim_reviews(run_id) == []


def test_unknown_claim_is_404(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    response = client.post(
        f"/api/v1/team/workflows/admin/runs/{run_id}/claims/nope/review",
        json={"decision": "adopt"}, headers=_headers())
    assert response.status_code == 404
    assert response.json()["detail"] == "CLAIM_NOT_FOUND"
    assert store.claim_reviews(run_id) == []


def test_professional_reviewer_field_is_rejected(store):
    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    claim_id = _packet(client, run_id)["claims"][0]["claim_id"]

    response = client.post(
        f"/api/v1/team/workflows/admin/runs/{run_id}/claims/{claim_id}/review",
        json={"decision": "adopt", "professional_reviewer": "张三"},
        headers=_headers())
    assert response.status_code == 400
    assert response.json()["detail"] == "PROFESSIONAL_REVIEW_NOT_SUPPORTED"
    assert store.claim_reviews(run_id) == []


# ----------------------------------------------------------------------
# 双门禁：没有专业审核记录不能发布
# ----------------------------------------------------------------------

def test_test_only_professional_review_unlocks_publish_gate(store):
    """TEST-ONLY：用显式测试记录验证门禁，不代表任何真实专业签字。"""

    client = _client(_coordinator(store))
    run_id = _submit(client)["run_id"]
    _approve(client, run_id)
    packet = _packet(client, run_id)
    claim_id = packet["claims"][0]["claim_id"]
    response = client.post(
        f"/api/v1/team/workflows/admin/runs/{run_id}/claims/{claim_id}/review",
        json={"decision": "adopt", "reason": "TEST-ONLY 逐论断采用"},
        headers=_headers())
    assert response.status_code == 200, response.text

    # 继续采用剩余论断，让人工门禁满足。
    for claim in packet["claims"][1:]:
        client.post(
            f"/api/v1/team/workflows/admin/runs/{run_id}/claims/"
            f"{claim['claim_id']}/review",
            json={"decision": "adopt", "reason": "TEST-ONLY"},
            headers=_headers())

    run = store.get(run_id)
    identity = content_identity(run, store.steps(run_id))
    store.add_review(
        run_id, actor_id=999, decision="approve",
        note="TEST-ONLY：测试夹具，不是真实专业签字",
        content_sha256=identity["article_sha256"],
        content_version=identity["content_version"],
        evidence_version=identity["evidence_version"],
        evidence_pack_id=identity["evidence_pack_id"],
        evidence_digest=identity["evidence_digest"],
        review_scope="professional",
        professional_reviewer="TEST-ONLY",
    )

    data = client.get(f"/api/v1/team/workflows/admin/runs/{run_id}",
                      headers=_headers()).json()["data"]
    assert data["professional_review"]["complete"] is True
    assert data["professional_review"]["reviewer"] == "TEST-ONLY"
    assert data["publication_status"] == "ready"
    assert data["ready_for_publish"] is True
    assert data["published"] is False


def test_program_blocked_wins_over_pending_human_steps():
    """程序门禁是硬阻断，不能被“待采用/待专业审核”的措辞盖住。"""
    from services.article_review import publication_gate

    gate = publication_gate(
        program_allowed=False,
        artifact_valid=True,
        hard_blockers=5,
        approval={"status": "none"},
        claim_packet={"counts": {}, "all_claims_adopted": False},
    )
    assert gate["publication_status"] == "program_blocked"
    assert "PROGRAM_GATE_BLOCKED" in gate["reasons"]
    assert gate["ready_for_publish"] is False
    assert gate["published"] is False
