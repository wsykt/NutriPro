"""Contract tests for the public retrieval route with an isolated retriever stand-in.

这道门禁有两条路径，必须分别锁住：
1. **无服务端快照**：请求体自报的 ``target_crowd`` 不可信，试点证据一律扣留；
2. **有服务端快照**：与问答链路共用 ``resolve_population_context`` +
   ``apply_scenario_gate``，明确命中放行、不明确澄清扣留、超范围排除。
"""
from importlib import import_module

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from services.scenario_identity import OBESITY_MEALS_LEGACY_IDS


# 固定门禁夹具：不读真实 config/scenario_applicability.json，
# 避免线上试点范围调整把接口契约测试带崩。
FAKE_CONFIG = {
    "version": "test-fx-retrieve",
    "fallback_document_prefixes": ["pilot-20261121", "pdf_成人肥胖食养指南"],
    "rules": [
        {
            "id": "fx-obesity-meals",
            "enabled": True,
            "selector": {"document_id_group": "obesity_meals"},
            "required_population_tags": ["成人肥胖"],
            "excluded_population_tags": [
                "体重正常", "超重", "孕妇", "哺乳期", "青少年", "慢性肾病", "糖尿病",
            ],
            "allowed_topics": ["meal_adjustment", "weight_management"],
            "excluded_topics": [
                "medication", "prescription", "disease_nutrition_therapy",
            ],
        },
    ],
}


@pytest.fixture
def endpoint():
    module = import_module("routers.chat")
    app = FastAPI()
    app.include_router(module.router)
    with TestClient(app) as client:
        yield client, module


@pytest.fixture(autouse=True)
def isolated_gate_config(monkeypatch):
    """让门禁读固定夹具，而不是仓库里的真实试点配置。"""
    monkeypatch.setattr(
        "services.scenario_applicability.load_config", lambda path=None: FAKE_CONFIG,
    )


def _scoped_hits():
    return [
        {"_id": value, "content": "scoped-marker"}
        for value in sorted(OBESITY_MEALS_LEGACY_IDS)
    ] + [{"metadata": {"_document_id": "pilot-20261121-timing"}, "content": "scoped-marker"}]


@pytest.mark.parametrize(("upstream", "expected"), [
    ("ok", "governance_blocked"),
    ("partial_failure", "partial_failure"),
])
def test_retrieve_withholds_scoped_evidence_without_snapshot(
    endpoint, monkeypatch, upstream, expected,
):
    """只有自报 target_crowd、没有服务端快照 → 试点证据一律不下发。"""
    client, module = endpoint
    hits = _scoped_hits()

    def retrieve(query, *, persona, top_k, doc_level, diagnostics):
        assert persona == "成人肥胖"
        diagnostics.update(status=upstream, kept_hits=len(hits))
        return hits

    monkeypatch.setattr(module, "retrieve_knowledge", retrieve)
    response = client.post("/api/v1/retrieve", json={
        "query": "减重期三餐怎么搭配", "target_crowd": "成人肥胖",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["results"] == [] and body["total"] == 0
    assert "scoped-marker" not in response.text
    assert body["status"] == expected == body["diagnostics"]["status"]
    assert body["diagnostics"]["kept_hits"] == 0
    assert body["diagnostics"]["scenario_gate"] == {
        "withheld_count": 5, "code": "population_context_unclear",
    }
    assert body["diagnostics"].get("scenario_gate_source") is None
    assert body["degraded"] == (upstream == "partial_failure")


def test_retrieve_allows_scoped_evidence_with_trusted_population(endpoint, monkeypatch):
    """服务端快照明确成人肥胖 + 三餐主题 → 试点证据放行。"""
    client, module = endpoint
    hits = _scoped_hits()
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)

    body = client.post("/api/v1/retrieve", json={
        "query": "减重期三餐怎么搭配",
        "target_crowd": "成人肥胖",
        "health_snapshot": {"profile": {
            "age": 35, "height_cm": 168, "weight_kg": 92, "crowd_type": "成人肥胖",
        }},
    }).json()

    assert body["total"] == 5
    assert body["results"] == hits
    assert body["status"] == "ok"
    assert body["diagnostics"]["scenario_gate_source"] == "server_snapshot"
    assert "scenario_gate" not in body["diagnostics"]


def test_retrieve_withholds_when_snapshot_population_unclear(endpoint, monkeypatch):
    """快照缺体重（算不出 BMI）、也没有人群标签 → 澄清扣留，不默认放行。"""
    client, module = endpoint
    hits = _scoped_hits()
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)

    body = client.post("/api/v1/retrieve", json={
        "query": "减重期三餐怎么搭配",
        "health_snapshot": {"profile": {"age": 30, "height_cm": 170}},
    }).json()

    assert body["results"] == []
    assert body["status"] == "governance_blocked"
    assert body["diagnostics"]["scenario_gate"]["withheld_count"] == 5
    assert body["diagnostics"]["scenario_gate"]["code"] == "population_context_unclear"
    assert body["diagnostics"]["scenario_gate_source"] == "server_snapshot"


def test_retrieve_excludes_out_of_scope_population(endpoint, monkeypatch):
    """快照判定体重正常、却命中肥胖食养试点 → 明确超范围，给排除码。"""
    client, module = endpoint
    hits = _scoped_hits()
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)

    body = client.post("/api/v1/retrieve", json={
        "query": "减重期三餐怎么搭配",
        "health_snapshot": {"profile": {
            "age": 30, "height_cm": 165, "weight_kg": 55,
        }},
    }).json()

    assert body["results"] == []
    assert body["status"] == "governance_blocked"
    assert body["diagnostics"]["scenario_gate"]["code"] == "population_out_of_scope"
    assert body["diagnostics"]["status_message"] == "检索命中的证据不适用于当前人群或主题"


def test_retrieve_excludes_out_of_scope_topic(endpoint, monkeypatch):
    """人群命中但问的是用药剂量 → 主题超范围，试点指南不能当用药依据。"""
    client, module = endpoint
    hits = _scoped_hits()
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)

    body = client.post("/api/v1/retrieve", json={
        "query": "减重期吃二甲双胍的剂量怎么定",
        "health_snapshot": {"profile": {
            "age": 35, "height_cm": 168, "weight_kg": 92, "crowd_type": "成人肥胖",
        }},
    }).json()

    assert body["results"] == []
    assert body["diagnostics"]["scenario_gate"]["code"] == "out_of_scope_topic"


def test_retrieve_fails_closed_when_gate_raises(endpoint, monkeypatch):
    """门禁判定抛异常 → 退回"无快照"口径扣留，不能因为出错就放行。"""
    client, module = endpoint
    hits = _scoped_hits()
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)

    def boom(*args, **kwargs):
        raise RuntimeError("gate broke")

    monkeypatch.setattr(
        "services.scenario_applicability.resolve_population_context", boom,
    )
    body = client.post("/api/v1/retrieve", json={
        "query": "减重期三餐怎么搭配",
        "health_snapshot": {"profile": {"age": 35, "weight_kg": 92}},
    }).json()

    assert body["results"] == []
    assert body["status"] == "governance_blocked"
    assert body["diagnostics"]["scenario_gate"]["code"] == "population_context_unclear"


def test_retrieve_preserves_unrestricted_hits_in_order(endpoint, monkeypatch):
    client, module = endpoint
    hits = [
        {"_id": "unrestricted-first", "content": "first"},
        {"_id": "pilot-20261121-scope", "content": "scoped-marker"},
        {"_id": "pdf_成人肥胖食养指南_2024年版__9", "content": "neighbour"},
    ]
    monkeypatch.setattr(module, "retrieve_knowledge", lambda *args, **kwargs: hits)
    body = client.post("/api/v1/retrieve", json={"query": "三餐搭配"}).json()
    assert body["status"] == "ok"
    assert body["results"] == [hits[0], hits[2]]
    assert body["total"] == body["diagnostics"]["kept_hits"] == 2
    assert body["diagnostics"]["scenario_gate"]["withheld_count"] == 1
