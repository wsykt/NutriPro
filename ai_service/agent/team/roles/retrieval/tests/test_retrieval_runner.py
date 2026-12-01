# -*- coding: utf-8 -*-
"""检索组 runner：预算预扣、鉴权动作、检查点恢复，以及与 dispatch 的端到端接线。

桩边界
------
绝大多数用例直接用真实 ``knowledge`` 适配器（读仓库里的审阅批次文件，只读）。
只有 consult 一步需要向量库句柄桩（同 ``test_retrieval_adapters`` 的边界），
用来验证 runner 能把适配器的真实输出写进检查点与结果文件。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[4]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.roles.retrieval import runner as retrieval_runner  # noqa: E402
from agent.team.team_policy import TeamRunPolicy  # noqa: E402

# 隔离测试授权：只放行本组三个角色，且不回写任何生产配置
ISOLATED = TeamRunPolicy.isolated(
    ["retrieval.consult", "retrieval.research", "retrieval.knowledge"])


def _access(action: str = "READ", allowed: bool = True) -> dict:
    return {"allowed": allowed, "action": action, "policy_version": "test-policy/1",
            "actor_id": 101, "subject_id": 202}


def _write_job(tmp_path: Path, steps, *, access=None, task_id="task-r1") -> Path:
    job = {
        "task_id": task_id,
        "attempt": 1,
        "result_path": str(tmp_path / "result.json"),
        "execution_log": str(tmp_path / "execution.jsonl"),
        "checkpoint_db": str(tmp_path / "checkpoint.db"),
        "ledger_db": str(tmp_path / "ledger.db"),
        "daily_token_limit": 100000,
        "access": access if access is not None else _access(),
        "run_policy": ISOLATED.stamp(),
        # 恢复守卫由服务端写入；这里模拟分派器的重新鉴权结论
        "resume_guard": {"reauthorized": True, "required_evidence_refs": []},
        "steps": steps,
    }
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    return path


def _open_task(tmp_path: Path, task_id: str = "task-r1", max_tokens: int = 100000) -> None:
    """模拟 TeamDispatcher 在分派前登记任务预算（runner 自己不建任务预算）。"""
    from agent.team.budget_ledger import TaskBudgetLedger
    from agent.team.contracts import BudgetLimits

    TaskBudgetLedger(db_path=str(tmp_path / "ledger.db"),
                     daily_token_limit=100000,
                     legacy_daily_provider=lambda: 0).open_task(
        task_id, "team_chain", BudgetLimits(max_tokens=max_tokens),
        actor_id=101, subject_id=202)


def _ledger_rows(tmp_path: Path) -> list:
    path = tmp_path / "ledger.db"
    if not path.exists():
        return []
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT step_id, status FROM llm_call_ledger").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def test_job_runs_real_adapter_and_settles_zero_tokens(tmp_path):
    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "knowledge", "tokens": 500,
        "inputs": {"size": 2},
    }])
    _open_task(tmp_path)
    assert retrieval_runner.main([str(job)]) == 0

    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["result"]
    step = result["steps"]["s1"]
    assert step["role_id"] == "knowledge"
    assert step["tokens"] == 0, "适配器不发模型调用，settle 必须是真实用量 0"
    assert step["calls"] == 0
    assert step["output"]["scope"]["read_only"] is True
    assert step["output"]["candidate_package"]["total"] > 0

    log = [json.loads(line) for line in
           (tmp_path / "execution.jsonl").read_text(encoding="utf-8").splitlines()]
    events = [row["event"] for row in log]
    assert events[0] == "attempt_start" and events[-1] == "attempt_success"
    assert "step_done" in events


def test_committed_step_is_not_repeated_on_resume(tmp_path):
    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "knowledge", "tokens": 100, "inputs": {"size": 1},
    }])
    _open_task(tmp_path)
    assert retrieval_runner.main([str(job)]) == 0
    assert retrieval_runner.main([str(job)]) == 0

    log = [json.loads(line) for line in
           (tmp_path / "execution.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["event"] for row in log].count("step_done") == 1
    assert [row["event"] for row in log].count("step_skipped") == 1
    assert len(_ledger_rows(tmp_path)) == 1, "恢复不得重复预扣/结算"


def test_step_budget_above_config_cap_is_rejected(tmp_path):
    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "knowledge", "tokens": 999999, "inputs": {},
    }])
    assert retrieval_runner.main([str(job)]) == 2
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "BUDGET_OVER_CONFIG_CAP"
    assert _ledger_rows(tmp_path) == [], "超过配置上限时不得先预扣"


def test_write_stamp_cannot_drive_read_only_role(tmp_path):
    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "knowledge", "tokens": 10, "inputs": {},
    }], access=_access(action="WRITE"))
    assert retrieval_runner.main([str(job)]) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "ACCESS_STAMP_INVALID"
    assert _ledger_rows(tmp_path) == []


def test_missing_access_stamp_fails_before_any_side_effect(tmp_path):
    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "knowledge", "tokens": 10, "inputs": {},
    }], access={"allowed": False, "action": "READ", "policy_version": "x"})
    assert retrieval_runner.main([str(job)]) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["error_code"] == "ACCESS_STAMP_INVALID"
    assert _ledger_rows(tmp_path) == []


def test_unknown_role_is_rejected(tmp_path):
    job = _write_job(tmp_path, [{"step_id": "s1", "role_id": "ghost", "tokens": 1}])
    assert retrieval_runner.main([str(job)]) == 3
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    # 未登记角色在执行前就被服务端注册目录拒绝（不再等到 spec 加载才失败）
    assert payload["error_code"] == "ROLE_UNKNOWN"


def test_consult_step_through_runner_with_retriever_stub(tmp_path, monkeypatch):
    """向量库句柄桩（外部边界），其余全部真实：用于验证 consult 输出可落盘。"""
    import services.knowledge_router as router
    import services.retrieval_service as retrieval_service

    hit = {
        "id": "g1", "content": "成人每天应摄入蔬菜 300-500 克。",
        "metadata": {"_document_id": "g1", "source": "中国居民膳食指南（2022）",
                     "provenance": "official_primary", "review_status": "approved",
                     "verification_status": "verified", "locator": "p.12",
                     "version": "2022", "target_crowd": "成人"},
        "score": 0.9,
    }

    class OneHitRetriever:
        def count(self): return 1
        def hybrid_retrieve(self, query, **kwargs): return [dict(hit)]
        def search(self, query, **kwargs): return [dict(hit)]

    fake = OneHitRetriever()
    monkeypatch.setattr(router, "retriever", fake, raising=True)
    monkeypatch.setattr(retrieval_service, "retriever", fake, raising=True)
    import types
    reranker_module = types.ModuleType("vector.reranker")
    reranker_module.reranker = type("R", (), {"rerank": lambda self, q, pool, top_k=10: list(pool)})
    monkeypatch.setitem(sys.modules, "vector.reranker", reranker_module)

    job = _write_job(tmp_path, [{
        "step_id": "s1", "role_id": "consult", "tokens": 1000,
        "inputs": {"question": "成人每天吃多少蔬菜", "usage": "assist_explanation"},
    }])
    _open_task(tmp_path)
    assert retrieval_runner.main([str(job)]) == 0
    step = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["result"]["steps"]["s1"]
    assert step["output"]["evidence_refs"], "应带着出处落盘"
    assert step["output"]["answer_generated_by_model"] is False


def test_dispatch_can_consume_retrieval_runner(tmp_path):
    """端到端：TeamDispatcher → generation_tasks 子进程 → 检索组 runner。"""
    from agent.team.access_gate import AccessGate, StaticRelationGateway
    from agent.team.budget_ledger import TaskBudgetLedger
    from agent.team.contracts import AccessAction, BudgetLimits, TaskRequest
    from agent.team.dispatch import TeamDispatcher
    from services.generation_tasks import (
        TASK_TYPE_TEAM_CHAIN, GenerationTaskService, GenerationTaskStore,
    )

    ledger = TaskBudgetLedger(db_path=str(tmp_path / "team_budget.db"),
                              daily_token_limit=100000,
                              legacy_daily_provider=lambda: 0)
    store = GenerationTaskStore(db_path=str(tmp_path / "generation_tasks.db"))
    service = GenerationTaskService(
        store=store,
        runner_cmd=[sys.executable, "-m", "agent.team.roles.retrieval.runner"],
        result_root=str(tmp_path / "generation-tasks"))
    gateway = StaticRelationGateway(confirmed={(101, 202)})
    dispatcher = TeamDispatcher(service, ledger, AccessGate(gateway),
                                checkpoint_db=str(tmp_path / "ckpt.db"),
                                run_policy=ISOLATED)

    request = TaskRequest(
        actor_id=101, subject_id=202, action=AccessAction.READ,
        task_type=TASK_TYPE_TEAM_CHAIN,
        payload={"steps": [{"step_id": "s1", "role_id": "knowledge", "tokens": 100,
                            "inputs": {"size": 2}}]},
        limits=BudgetLimits(max_tokens=1000), client_token="ct-retrieval-1")

    outcome = dispatcher.submit(request)
    assert outcome.status == "succeeded", (outcome.error_code, outcome.error_message)
    steps = outcome.result["result"]["steps"]
    assert steps["s1"]["role_id"] == "knowledge"
    assert steps["s1"]["output"]["candidate_package"]["total"] > 0
