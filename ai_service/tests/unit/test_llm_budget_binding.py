# -*- coding: utf-8 -*-
"""预算绑定到真实出站调用：逐次尝试入账、到上限不发请求、未知不当 0。

全部离线：``httpx.MockTransport`` 拦截 HTTP，账本/检查点/token 库全在
``tmp_path``。不创建真实模型客户端，不读取生产数据库。

覆盖要点（与 docs/267 P1-01 对应）：
- 步骤执行次数与真实 HTTP 生成尝试次数是两个口径；
- 每次真实尝试在发请求**之前**预扣，上限到了下一次请求根本不发出；
- usage 缺失记 unknown 并保留预扣，不写 0；
- 客户端超时 / 上游执行未知 / 明确未计费(退还) 三种状态分开；
- SDK 内部重试默认关闭；本模块循环的重试逐次入账；
- 同一链的全链上限与角色子上限跨 task 生效；
- 并发任务不串 token / 费用 / 归属；
- 重启后 reserved / unknown 状态保留；
- 检查点已完成的步骤重跑不再次调用模型。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import httpx
import pytest
from openai import OpenAI

from agent.team.budget_ledger import (
    STATUS_RESERVED,
    STATUS_TIMEOUT,
    STATUS_UNKNOWN,
    TaskBudgetLedger,
)
from agent.team.contracts import (
    BudgetExhausted,
    BudgetLimits,
)
from agent.team.team_policy import RoleBinding, RoleCatalog, TeamRunPolicy
from llm.budget_context import AttemptScope, bind_scope, clear_scope
from llm.router import LLMRouter, TokenTracker

PRICE = {"cloud": 0.001, "local": 0.001, "currency": "CNY"}


# ----------------------------------------------------------------------
# 隔离设施
# ----------------------------------------------------------------------


def make_ledger(tmp_path, *, daily=10_000_000, price=PRICE, legacy=0):
    return TaskBudgetLedger(
        db_path=str(tmp_path / "team_budget.db"),
        daily_token_limit=daily,
        price_lookup=lambda: price,
        legacy_daily_provider=lambda: legacy,
        owner={"instance_id": "test", "pid": 1, "host": "test-host"},
    )


def make_chain_db(tmp_path, mapping):
    """任务库只读来源：``trace_id`` 是服务端链路标识。"""
    conn = sqlite3.connect(tmp_path / "generation_tasks.db")
    conn.execute(
        "CREATE TABLE generation_task (task_id TEXT PRIMARY KEY, trace_id TEXT)")
    for task_id, trace_id in mapping.items():
        conn.execute(
            "INSERT INTO generation_task (task_id, trace_id) VALUES (?,?)",
            (task_id, trace_id))
    conn.commit()
    conn.close()


class Transport:
    """可编排的 mock 传输层：记录真实发出的 HTTP 请求次数。"""

    def __init__(self, handler=None):
        self.requests = []
        self.handler = handler or (lambda request, n: completion())
        self.transport = httpx.MockTransport(self._dispatch)

    def _dispatch(self, request):
        self.requests.append(request)
        return self.handler(request, len(self.requests))


def completion(content="ok", usage=(10, 5)):
    body = {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": 0,
        "model": "mock-model",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
        }],
    }
    if usage is not None:
        inp, out = usage
        body["usage"] = {
            "prompt_tokens": inp, "completion_tokens": out,
            "total_tokens": inp + out,
        }
    return httpx.Response(200, json=body)


def make_router(tmp_path, transport, monkeypatch):
    monkeypatch.setattr("config.settings.settings.RESPONSES_API_ENABLED", False)
    # 工作区 .env 是 LLM_MODE=local；这里验的是云端出站路径，强制 cloud，
    # 避免测试打到本机 Ollama 的真实模型。
    monkeypatch.setattr("config.settings.settings.LLM_MODE", "cloud")
    # 工作区 .env 可能开着聊天替身；本文件要验证真实出站路径，必须关掉。
    monkeypatch.delenv("MODEL_STUB_CHAT", raising=False)
    monkeypatch.delenv("MODEL_STUB", raising=False)
    client = OpenAI(
        api_key="test-key",
        base_url="https://mock.invalid/v1",
        http_client=httpx.Client(transport=transport.transport),
        max_retries=0,  # 隐藏重试会破坏逐次入账；这里显式关掉
    )
    tracker = TokenTracker(db_path=str(tmp_path / "token_usage.db"))
    # 旧日额度口径（``llm.router._legacy_daily_used``）读的是模块级单例；
    # 换成隔离库，避免测试读到生产 token_usage.db。
    import llm.router as router_module
    router_module.llm._token_tracker = tracker
    return LLMRouter(client=client, token_tracker=tracker)


def scope_for(ledger, task_id="t1", step_id="research", chain_id=None,
              group="default"):
    return AttemptScope(
        ledger=ledger, task_id=task_id, run_id="attempt-1", step_id=step_id,
        chain_id=chain_id, account_group=group, envelope_id="env")


@pytest.fixture(autouse=True)
def _clear_scope_after():
    yield
    clear_scope()


# ----------------------------------------------------------------------
# 1) 每次真实出站逐次入账；步骤口径与调用口径分开
# ----------------------------------------------------------------------


def test_each_http_attempt_is_recorded_once(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10))
    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)

    bind_scope(scope_for(ledger))
    for _ in range(3):
        assert router.chat([{"role": "user", "content": "查文献"}],
                           max_retries=0) == "ok"

    snap = ledger.snapshot("t1")
    assert len(transport.requests) == 3          # 真实 HTTP 次数
    assert snap["calls"] == 3
    assert snap["http_attempts"] == 3
    assert snap["steps"] == 0                    # 没有步骤容器，只有真实尝试
    assert [a["attempt_no"] for a in snap["attempts"]] == [1, 2, 3]
    assert all(a["status"] == "settled" for a in snap["attempts"])
    assert all(a["usage_status"] == "provider_reported" for a in snap["attempts"])
    assert snap["used_tokens"] == 45


def test_step_container_and_http_attempt_use_separate_counters(tmp_path, monkeypatch):
    """执行器的步骤预扣不算模型调用；真实出站单独计数。"""
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10))

    step = ledger.reserve("t1", run_id="attempt-1", step_id="research",
                          tokens=500, model="agent-adapter")
    assert step.kind == "step"

    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)
    bind_scope(scope_for(ledger))
    router.chat([{"role": "user", "content": "写一节"}], max_retries=0)

    snap = ledger.snapshot("t1")
    assert snap["steps"] == 1        # 步骤执行 1 次
    assert snap["calls"] == 1        # 真实调用 1 次
    assert len(transport.requests) == 1
    # 步骤口径的 token 与调用的 token 不互相覆盖
    assert snap["step_tokens"] == 500
    assert snap["used_tokens"] == 15


# ----------------------------------------------------------------------
# 2) 到上限后，下一次请求根本不发出
# ----------------------------------------------------------------------


def test_cap_rejects_before_request_is_sent(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=1))
    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)

    bind_scope(scope_for(ledger))
    router.chat([{"role": "user", "content": "第一次"}], max_retries=0)
    assert len(transport.requests) == 1

    with pytest.raises(BudgetExhausted):
        router.chat([{"role": "user", "content": "第二次"}], max_retries=0)

    assert len(transport.requests) == 1, "预算拒单后不得再发 HTTP"
    assert ledger.snapshot("t1")["calls"] == 1


# ----------------------------------------------------------------------
# 3) usage 未知 = unknown，不是 0，也不释放预扣
# ----------------------------------------------------------------------


def test_missing_usage_is_unknown_not_zero(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=5))
    transport = Transport(lambda request, n: completion(usage=None))
    router = make_router(tmp_path, transport, monkeypatch)

    bind_scope(scope_for(ledger))
    assert router.chat([{"role": "user", "content": "无 usage"}],
                       max_retries=0) == "ok"

    snap = ledger.snapshot("t1")
    row = snap["attempts"][0]
    assert row["status"] == "unknown"
    assert row["usage_status"] == "unknown"
    assert row["actual_tokens"] is None, "未知不能写成实测 0"
    assert snap["used_tokens"] == row["reserved_tokens"] > 0, "预扣必须继续占用"
    assert snap["used_cents"] is None


# ----------------------------------------------------------------------
# 4) 客户端超时 / 上游未知 / 明确未计费 三态分开
# ----------------------------------------------------------------------


def _raise(exc):
    def handler(*_args):
        raise exc
    return handler


def test_timeout_unknown_and_released_are_distinct(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10))
    router = make_router(tmp_path, Transport(), monkeypatch)
    bind_scope(scope_for(ledger))

    # 客户端读超时：请求已发出，上游是否执行未知 → timeout
    router._client = OpenAI(
        api_key="k", base_url="https://mock.invalid/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(
            _raise(httpx.ReadTimeout("read timed out")))),
        max_retries=0)
    with pytest.raises(Exception):
        router.chat([{"role": "user", "content": "慢"}], max_retries=0)

    # 5xx：上游执行结果未知 → unknown
    router._client = OpenAI(
        api_key="k", base_url="https://mock.invalid/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(
            lambda *_: httpx.Response(500, text="boom"))),
        max_retries=0)
    with pytest.raises(Exception):
        router.chat([{"role": "user", "content": "炸"}], max_retries=0)

    # 4xx：上游明确拒绝、未产生生成费用 → released（退还预扣）
    router._client = OpenAI(
        api_key="k", base_url="https://mock.invalid/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(
            lambda *_: httpx.Response(400, text="bad request"))),
        max_retries=0)
    with pytest.raises(Exception):
        router.chat([{"role": "user", "content": "坏"}], max_retries=0)

    rows = ledger.snapshot("t1")["rows"]
    assert [r["status"] for r in rows] == [STATUS_TIMEOUT, STATUS_UNKNOWN, "released"]
    assert ledger.snapshot("t1")["calls"] == 2, "released 不计入真实调用"
    assert all(r["error_code"] for r in rows)


# ----------------------------------------------------------------------
# 5) SDK 重试默认 0；本模块循环的重试逐次入账
# ----------------------------------------------------------------------


def test_sdk_retries_are_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_SDK_MAX_RETRIES", raising=False)
    monkeypatch.setattr("config.settings.settings.DEEPSEEK_API_KEY", "test-key")
    tracker = TokenTracker(db_path=str(tmp_path / "token_usage.db"))

    router = LLMRouter(token_tracker=tracker)
    assert router._sdk_max_retries() == 0
    assert router.client.max_retries == 0, "SDK 隐藏重试默认必须关闭"

    monkeypatch.setenv("LLM_SDK_MAX_RETRIES", "2")
    router._client = None
    assert router._sdk_max_retries() == 2
    assert router.client.max_retries == 2, "显式配置后仍按配置透传"


def test_router_level_retry_counts_each_attempt(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10))

    def handler(request, n):
        return httpx.Response(500, text="flaky") if n == 1 else completion()

    transport = Transport(handler)
    router = make_router(tmp_path, transport, monkeypatch)
    bind_scope(scope_for(ledger))

    assert router.chat([{"role": "user", "content": "重试"}],
                       max_retries=1) == "ok"
    snap = ledger.snapshot("t1")
    assert len(transport.requests) == 2
    assert snap["calls"] == 2
    assert [a["status"] for a in snap["attempts"]] == [STATUS_UNKNOWN, "settled"]


def test_chat_json_exception_worst_case_is_three_http_and_three_rows(
        tmp_path, monkeypatch):
    """chat_json 遇到面包屑异常时立即返回 {}：真实上限是 3 次 HTTP。

    文档里的"9 次"是"外层 3 × 内层 3"的理论包络；当前代码在 chat 抛异常后
    直接 return {}，不再进入外层下一轮。本用例据实锁定 3 次，并证明每一次
    HTTP 都一一对应一条账本行，SDK 重试默认 0。
    """

    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=1_000_000, max_calls=50))
    transport = Transport(lambda request, n: httpx.Response(500, text="boom"))
    router = make_router(tmp_path, transport, monkeypatch)
    bind_scope(scope_for(ledger))

    assert router.chat_json([{"role": "user", "content": "全失败"}],
                            max_retries=2) == {}

    snap = ledger.snapshot("t1")
    assert len(transport.requests) == 3, "chat 内层 max_retries=2 → 3 次 HTTP"
    assert snap["calls"] == 3
    assert len(snap["attempts"]) == 3, "每次 HTTP 必须一一对应账本行"
    assert [a["attempt_no"] for a in snap["attempts"]] == [1, 2, 3]
    assert all(a["status"] == STATUS_UNKNOWN for a in snap["attempts"])


# ----------------------------------------------------------------------
# 6) 全链上限 + 角色子上限：拆 task 不可绕过
# ----------------------------------------------------------------------


def test_chain_cap_cannot_be_bypassed_by_extra_tasks(tmp_path, monkeypatch):
    from tasks.budget import Budget

    monkeypatch.setattr(
        "tasks.budget.chain_budget_for",
        lambda task_type: Budget(max_seconds=900, max_model_calls=3,
                                 max_tokens=1_000_000))
    make_chain_db(tmp_path, {"a": "chain-1", "b": "chain-1"})
    ledger = make_ledger(tmp_path)
    for task in ("a", "b"):
        ledger.open_task(task, "team_chain_v1",
                         BudgetLimits(max_tokens=1_000_000, max_calls=10))

    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)

    bind_scope(scope_for(ledger, task_id="a", step_id="research"))
    router.chat([{"role": "user", "content": "a1"}], max_retries=0)
    router.chat([{"role": "user", "content": "a2"}], max_retries=0)

    bind_scope(scope_for(ledger, task_id="b", step_id="research"))
    router.chat([{"role": "user", "content": "b1"}], max_retries=0)

    with pytest.raises(BudgetExhausted) as exc_info:
        router.chat([{"role": "user", "content": "b2"}], max_retries=0)

    assert exc_info.value.code == "BUDGET_CHAIN_EXHAUSTED"
    assert len(transport.requests) == 3
    assert ledger.chain_snapshot("chain-1")["calls"] == 3


def test_role_cap_applies_across_tasks_in_same_chain(tmp_path, monkeypatch):
    from tasks.budget import Budget

    monkeypatch.setattr(
        "tasks.budget.chain_budget_for",
        lambda task_type: Budget(max_seconds=900, max_model_calls=10,
                                 max_tokens=1_000_000))
    make_chain_db(tmp_path, {"a": "chain-2", "b": "chain-2"})
    ledger = make_ledger(tmp_path)
    # 第一个 task 把角色子预算登记为 1 次；第二个 task 额度更大也不能突破它。
    ledger.open_task("a", "team_chain_v1",
                     BudgetLimits(max_tokens=1_000_000, max_calls=1))
    ledger.open_task("b", "team_chain_v1",
                     BudgetLimits(max_tokens=1_000_000, max_calls=10))

    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)

    bind_scope(scope_for(ledger, task_id="a", step_id="writing"))
    router.chat([{"role": "user", "content": "a"}], max_retries=0)

    bind_scope(scope_for(ledger, task_id="b", step_id="writing"))
    with pytest.raises(BudgetExhausted) as exc_info:
        router.chat([{"role": "user", "content": "b"}], max_retries=0)

    assert exc_info.value.code == "BUDGET_ROLE_EXHAUSTED"
    assert len(transport.requests) == 1


# ----------------------------------------------------------------------
# 7) 并发任务不串 token / 费用 / 归属
# ----------------------------------------------------------------------


def test_concurrent_tasks_keep_attribution_separate(tmp_path, monkeypatch):
    ledger = make_ledger(tmp_path)
    ledger.open_task("a", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10),
                     account_group="group-a")
    ledger.open_task("b", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10),
                     account_group="group-b")
    transport = Transport()
    # 每个线程一套 router/token 库（生产里也是每进程一套）；共享的只有账本，
    # 这一点正是本用例要验证的并发归属。
    monkeypatch.setattr("config.settings.settings.RESPONSES_API_ENABLED", False)
    monkeypatch.setattr("config.settings.settings.LLM_MODE", "cloud")
    monkeypatch.delenv("MODEL_STUB_CHAT", raising=False)
    monkeypatch.delenv("MODEL_STUB", raising=False)
    barrier = threading.Barrier(2)
    errors = []

    def worker(task_id, group):
        try:
            router = LLMRouter(
                client=OpenAI(
                    api_key="test-key", base_url="https://mock.invalid/v1",
                    http_client=httpx.Client(transport=transport.transport),
                    max_retries=0),
                token_tracker=TokenTracker(
                    db_path=str(tmp_path / f"token-{task_id}.db")))
            bind_scope(scope_for(ledger, task_id=task_id, step_id="research",
                                 group=group))
            barrier.wait(timeout=10)
            for _ in range(2):
                router.chat([{"role": "user", "content": task_id}],
                            max_retries=0)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            clear_scope()

    threads = [threading.Thread(target=worker, args=("a", "group-a")),
               threading.Thread(target=worker, args=("b", "group-b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert errors == []
    assert len(transport.requests) == 4
    for task_id, group in (("a", "group-a"), ("b", "group-b")):
        snap = ledger.snapshot(task_id)
        assert snap["calls"] == 2
        assert snap["used_tokens"] == 30
        assert {row["task_id"] for row in snap["rows"]} == {task_id}
        assert {row["account_group"] for row in snap["rows"]} == {group}


# ----------------------------------------------------------------------
# 8) 重启后预扣与 unknown 状态保留
# ----------------------------------------------------------------------


def test_restart_preserves_reserved_and_unknown(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=5))
    reserved = ledger.reserve_attempt(
        "t1", run_id="attempt-1", step_id="s1", tokens=40, model="m")
    unknown = ledger.reserve_attempt(
        "t1", run_id="attempt-1", step_id="s2", tokens=30, model="m")
    assert ledger.settle_unknown(unknown.ledger_id, reason="USAGE_MISSING")

    reopened = make_ledger(tmp_path)
    snap = reopened.snapshot("t1")
    statuses = {row["ledger_id"]: row["status"] for row in snap["rows"]}
    assert statuses[reserved.ledger_id] == STATUS_RESERVED
    assert statuses[unknown.ledger_id] == STATUS_UNKNOWN
    assert snap["calls"] == 2
    assert snap["used_tokens"] == 70, "unknown 继续占用预扣，不因重启释放"
    assert reopened.daily_snapshot()["calls"] == 2


# ----------------------------------------------------------------------
# 9) 0 次模型调用的确定性角色：真实调用账本为 0
# ----------------------------------------------------------------------


def test_deterministic_role_records_zero_calls(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.open_task("t1", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=5))

    reservation = ledger.reserve(
        "t1", run_id="attempt-1", step_id="diet_plan", tokens=200,
        model="agent-adapter")
    assert reservation.kind == "step"
    ledger.settle(reservation.ledger_id, actual_tokens=0, model="agent-adapter")

    snap = ledger.snapshot("t1")
    assert snap["calls"] == 0, "确定性角色没有真实出站，调用数必须是 0"
    assert snap["http_attempts"] == 0
    assert snap["steps"] == 1
    assert snap["used_tokens"] == 0


# ----------------------------------------------------------------------
# 10) 检查点已完成：重跑复用产物，不重复调用模型
# ----------------------------------------------------------------------


def _job(tmp_path, adapter_calls, *, attempt=1, resume_guard=None):
    ledger_db = str(tmp_path / "team_budget.db")
    job = {
        "task_id": "runner-task",
        "attempt": attempt,
        "result_path": str(tmp_path / f"result-{attempt}.json"),
        "ledger_db": ledger_db,
        "checkpoint_db": str(tmp_path / "checkpoint.db"),
        "execution_log": str(tmp_path / "execution.jsonl"),
        "daily_token_limit": 10_000_000,
        "work_dir": str(tmp_path),
        "access": {"allowed": True, "policy_version": "test-fixture",
                   "actor_id": 1, "subject_id": 2, "action": "READ"},
        "steps": [{
            "step_id": "research", "role_id": "research", "tokens": 10,
            "inputs": {"prompt": "离线"},
        }],
    }
    if resume_guard is not None:
        job["resume_guard"] = resume_guard
    return job


@pytest.fixture()
def synthetic_runner(tmp_path, monkeypatch):
    """一个真实的 runner 作业：适配器内部走 LLMRouter（mock 传输层）。"""
    ledger = make_ledger(tmp_path)
    ledger.open_task("runner-task", "team_chain_v1",
                     BudgetLimits(max_tokens=100_000, max_calls=10))
    transport = Transport()
    router = make_router(tmp_path, transport, monkeypatch)

    def adapter(inputs, context):
        text = router.chat([{"role": "user", "content": inputs["prompt"]}],
                           max_retries=0)
        return {"output": {"text": text}, "usage": {"tokens": 15, "calls": 1}}

    catalog = RoleCatalog.from_bindings([
        RoleBinding(agent_id="content.research", group="content",
                    role_id="research", spec_enabled=True,
                    adapter_module="synthetic_adapter", adapter_entry="run"),
    ])
    policy = TeamRunPolicy.isolated({"content.research"})
    return {
        "ledger": ledger, "transport": transport,
        "loader": lambda module, entry: adapter,
        "catalog": catalog, "policy": policy,
    }


def test_checkpoint_rerun_reuses_artifact_without_model_call(
        tmp_path, synthetic_runner):
    # 延迟导入：执行层的 runner_core 由另一路并行维护，避免其暂时不一致时
    # 影响本文件其余预算用例的收集。
    from agent.team.roles import runner_core

    first = _job(tmp_path, synthetic_runner["transport"])
    path = tmp_path / "job-1.json"
    path.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")

    code = runner_core.run_job(
        path, group="content", policy=synthetic_runner["policy"],
        catalog=synthetic_runner["catalog"], loader=synthetic_runner["loader"])
    assert code == 0
    assert len(synthetic_runner["transport"].requests) == 1
    first_calls = synthetic_runner["ledger"].snapshot("runner-task")["calls"]
    assert first_calls == 1

    second = _job(tmp_path, synthetic_runner["transport"], attempt=2,
                  resume_guard={"reauthorized": True})
    path2 = tmp_path / "job-2.json"
    path2.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
    code = runner_core.run_job(
        path2, group="content", policy=synthetic_runner["policy"],
        catalog=synthetic_runner["catalog"], loader=synthetic_runner["loader"])

    assert code == 0
    assert len(synthetic_runner["transport"].requests) == 1, \
        "检查点已完成的步骤不得再次调用模型"
    assert synthetic_runner["ledger"].snapshot("runner-task")["calls"] == first_calls
    assert synthetic_runner["ledger"].snapshot("runner-task")["steps"] == 1
    events = [json.loads(line)["event"] for line in
              (tmp_path / "execution.jsonl").read_text(
                  encoding="utf-8").splitlines()]
    assert "step_skipped" in events
