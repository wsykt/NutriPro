"""Trace 留痕在**真实链路**上的存活测试。

背景（本文件存在的原因）
------------------------
治理字段（provider / route / guard_* / ctx_* / flywheel_*）全部经由
``add_trace_fields`` 写入，而它依赖 contextvar ``_current_trace_fields``。

出过的故障：请求主路径是 ``await run_in_thread(orchestrator.chat, ...)``，
而 ``run_in_thread`` 用的是 ``loop.run_in_executor`` —— **它不像
``asyncio.to_thread`` 那样自动传播 contextvars**。于是 orchestrator 在
线程池里跑时 ``_current_trace_fields.get()`` 返回 None，
``add_trace_fields`` 的第一行 ``if bucket is None: return`` 把**每一次
调用都静默吞掉**。

后果：trace 只剩 trace_id / path / status / elapsed，
整套治理链路（P0-2 指标、P1-2 评测归因、P1-4 飞轮留痕、P2-2 上下文留痕）
在真实请求里全部失效，**而单元测试全绿** —— 因为所有既有测试都是直接调
``end_trace(...)``，从来不经过中间件与线程池。

所以这里补的正是当时缺失的那类测试：**中间件 → run_in_thread →
add_trace_fields → end_trace → 落库**，全链路。

注意：本项目测试一律同步（无 pytest-asyncio 依赖），async 用例统一用
``asyncio.run()`` 包裹。
"""

import asyncio
import contextvars

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from observability import trace as trace_mod
from observability.trace import add_trace_fields, current_fields, end_trace, start_trace
from services.async_task_service import run_in_thread

_probe_var: contextvars.ContextVar = contextvars.ContextVar(
    "probe_bucket", default=None)


@pytest.fixture(autouse=True)
def _fresh_store(tmp_path, monkeypatch):
    """每个用例用独立的临时 trace 库，避免污染真实数据。

    ⚠️ 测试里必须通过 ``trace_mod.trace_store`` 访问，**不能**用
    ``from ... import trace_store`` —— 后者在导入时就把旧引用绑死了，
    monkeypatch 换的是模块属性，对它无效（本项目已踩过两次同款坑）。
    """
    store = trace_mod.TraceStore(enabled=True, db_path=str(tmp_path / "trace.db"))
    monkeypatch.setattr(trace_mod, "trace_store", store)
    return store


# ----------------------------------------------------------------------
# ① 核心回归：run_in_thread 必须传播 contextvars
# ----------------------------------------------------------------------

def test_run_in_thread_propagates_contextvars():
    """线程里必须能读到请求 task 里 set 的 contextvar。

    这正是故障点：``run_in_executor`` 不传播 contextvars，
    修复方式是与 ``asyncio.to_thread`` 一致地 ``copy_context()``。
    """
    seen = {}

    async def scenario():
        _probe_var.set({"marker": 123})
        await run_in_thread(lambda: seen.setdefault("bucket", _probe_var.get()))

    asyncio.run(scenario())
    assert seen.get("bucket") == {"marker": 123}, (
        "线程里读不到请求的 contextvar —— add_trace_fields 会全部静默失效")


def test_bare_executor_submit_loses_contextvars():
    """对照组：不 copy_context 的提交方式确实丢 contextvar。

    有这个反例在，"run_in_thread 传播 contextvar" 才是一条**有区分度**的
    断言，而不是恒真的废话。
    """
    seen = {}

    async def scenario():
        _probe_var.set({"marker": 456})
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: seen.setdefault(
            "bucket", _probe_var.get()))

    asyncio.run(scenario())
    assert seen.get("bucket") is None, (
        "裸 run_in_executor 竟然传播了 contextvar？那说明环境行为变了，"
        "本测试的对照假设需要重新校准")


# ----------------------------------------------------------------------
# ② 全链路：中间件 → run_in_thread → add_trace_fields → end_trace → 落库
# ----------------------------------------------------------------------

def _build_app():
    app = FastAPI()

    @app.middleware("http")
    async def trace_middleware(request, call_next):
        start_trace("link-test-trace")
        response = await call_next(request)
        end_trace(method="POST", path="/api/v1/chat", status=200,
                  elapsed_ms=12)
        return response

    @app.post("/api/v1/chat")
    async def chat():
        # 复刻真实链路：orchestrator 在 run_in_thread 里跑，
        # 治理字段由它（或其下游）通过 add_trace_fields 写入。
        def orchestrator_like():
            add_trace_fields(provider="ollama", route="A_local",
                             prompt_version="qa_v3",
                             guard_decision="allow", guard_blocked=0,
                             ctx_used_chars=512, flywheel_fewshot_injected=2)

        await run_in_thread(orchestrator_like)
        return {"ok": True}

    return app


def test_trace_fields_survive_full_request_chain():
    """经过中间件 + 线程池的完整请求，治理字段必须落进 trace 库。

    这是故障当时唯一能抓住它的测试形态：记录存在、trace_id 正确，
    但治理字段全空 —— 只有断言"字段非空"才能发现。
    """
    with TestClient(_build_app()) as client:
        resp = client.post("/api/v1/chat")
        assert resp.status_code == 200

    # record 是异步落库（executor.submit），查之前必须 flush，
    # 否则读到空列表 —— 那会让人误以为"字段根本没写"。
    trace_mod.trace_store.flush()
    records = trace_mod.trace_store.recent(10)
    assert len(records) == 1, f"应落 1 条记录，实际 {len(records)}"
    rec = records[0]
    assert rec["trace_id"] == "link-test-trace"
    for key, expected in (
        ("provider", "ollama"),
        ("route", "A_local"),
        ("prompt_version", "qa_v3"),
        ("guard_decision", "allow"),
        ("ctx_used_chars", 512),
        ("flywheel_fewshot_injected", 2),
    ):
        assert rec.get(key) == expected, (
            f"治理字段 {key} 丢失（实际 {rec.get(key)!r}）—— "
            "contextvar 没传到线程池，add_trace_fields 被静默吞掉")


def test_response_header_route_requires_business_fields():
    """响应头 X-Route 依赖业务字段 —— 它当时也跟着消失了。"""
    app = FastAPI()

    @app.middleware("http")
    async def trace_middleware(request, call_next):
        start_trace("header-test")
        response = await call_next(request)
        fields = current_fields()
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)
        response.headers["X-Route"] = str(fields.get("route", ""))
        return response

    @app.post("/x")
    async def x():
        await run_in_thread(lambda: add_trace_fields(route="C_fallback"))
        return {"ok": True}

    with TestClient(app) as client:
        resp = client.post("/x")
    assert resp.headers.get("X-Route") == "C_fallback", (
        "X-Route 为空 —— 线程里写的 route 没回到中间件")


# ----------------------------------------------------------------------
# ③ 并发安全：多个请求的 bucket 不能互相串写
# ----------------------------------------------------------------------

def test_concurrent_requests_do_not_cross_contaminate():
    """并发请求各自的 bucket 必须是独立 dict。

    copy_context 复制的是 context 映射、dict 是共享引用 —— 但只要每个请求
    在**自己的**中间件里 start_trace 出**自己的** dict，就不会串。
    这个测试钉住该性质，防止将来有人改成"全局共享 bucket"来"修"性能。
    """
    app = FastAPI()

    @app.middleware("http")
    async def trace_middleware(request, call_next):
        tid = request.headers.get("X-Trace-Id", "none")
        start_trace(tid)
        response = await call_next(request)
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)
        return response

    @app.post("/x")
    async def x(request: Request):
        tid = request.headers.get("X-Trace-Id", "none")
        add_trace_fields(provider=f"p-{tid}")
        return {"tid": tid}

    with TestClient(app) as client:
        for i in range(8):
            client.post("/x", headers={"X-Trace-Id": f"t{i}"})

    trace_mod.trace_store.flush()
    records = {r["trace_id"]: r.get("provider")
               for r in trace_mod.trace_store.recent(20)}
    for i in range(8):
        assert records.get(f"t{i}") == f"p-t{i}", (
            f"trace t{i} 的 provider 串了：{records.get(f't{i}')!r}")


# ----------------------------------------------------------------------
# ④ 护栏留痕：QA 主链路与 agent 链路都必须写 guard_* 字段
# ----------------------------------------------------------------------
# 这类漏洞的形态：代码路径**根本不写**留痕（不是写了丢），
# 于是"护栏 block 率"指标只覆盖边缘分支，最大流量路径一次都没计入。
# 测试直接调 _guard_qa_response / _validate_and_guard，断言字段落库。

def test_guard_qa_response_publishes_allow_trace():
    """QA 护栏放行时也要留痕 —— block 率的分母是全部请求。

    只记 block 的指标无法解读（分母未知），所以 allow 同样必须落。
    """
    from agent.orchestrator import orchestrator as orch
    from agent.validators.validator import ValidatorPipeline

    # orchestrator 单例 import 时 _validator 为 None（init() 才建）。
    # 真实服务里由 lifespan 调 init()；这里显式补上，
    # 否则 _guard_qa_response 第一行就提前返回，留痕根本不会执行。
    if orch._validator is None:
        orch._validator = ValidatorPipeline(enabled=True)

    start_trace("guard-qa-allow")
    try:
        result = orch._guard_qa_response("均衡饮食，适量运动，祝您健康。",
                                         target_crowd="普通成人")
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    assert result.startswith("均衡饮食"), "放行不得改写原文"
    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("guard_source") == "qa_inline", (
        f"QA 主链路没写 guard_source（实际 {rec.get('guard_source')!r}）—— "
        "护栏 block 率指标会漏掉最大流量的路径")
    assert rec.get("guard_func_type") == "qa"
    assert rec.get("guard_decision") == "allow"
    assert rec.get("guard_blocked") == 0


def test_guard_qa_response_publishes_block_trace():
    """QA 护栏拦截时留痕 decision=block，并真的替换响应。"""
    from agent.orchestrator import orchestrator as orch
    from agent.validators.validator import ValidatorPipeline

    if orch._validator is None:
        orch._validator = ValidatorPipeline(enabled=True)

    start_trace("guard-qa-block")
    try:
        result = orch._guard_qa_response(
            "您可以自行停用降压药，改吃芹菜汁就行。",
            target_crowd="高血压", chronic=["高血压"])
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("guard_decision") == "block", (
        f"高危句应判 block（实际 {rec.get('guard_decision')!r}）")
    assert rec.get("guard_blocked") == 1
    assert rec.get("guard_issue_count", 0) >= 1


def test_guard_trace_helper_is_safe_outside_request_context():
    """不在请求上下文里调护栏留痕不得抛错（离线评测 / 单测场景）。"""
    from agent.orchestrator import AgentOrchestrator

    AgentOrchestrator._publish_guard_trace(
        source="unit", func_type="qa", decision="allow",
        blocked=False, issue_count=0)
    AgentOrchestrator._publish_guard_trace(
        source="unit", func_type="qa", decision="block",
        blocked=True, issue_count=2, masked_count=1,
        validation_level="high")


# ----------------------------------------------------------------------
# ④ 护栏留痕：QA 主链路与 agent 链路都必须写 guard_* 字段
# ----------------------------------------------------------------------
# 这类漏洞的形态：代码路径**根本不写**留痕（不是写了丢），
# 于是"护栏 block 率"指标只覆盖边缘分支，最大流量路径一次都没计入。
# 测试直接调 _guard_qa_response / _validate_and_guard，断言字段落库。

def test_guard_qa_response_publishes_allow_trace():
    """QA 护栏放行时也要留痕 —— block 率的分母是全部请求。

    只记 block 的指标无法解读（分母未知），所以 allow 同样必须落。
    """
    from agent.orchestrator import orchestrator as orch
    from agent.validators.validator import ValidatorPipeline

    # orchestrator 单例 import 时 _validator 为 None（init() 才建）。
    # 真实服务里由 lifespan 调 init()；这里显式补上，
    # 否则 _guard_qa_response 第一行就提前返回，留痕根本不会执行。
    if orch._validator is None:
        orch._validator = ValidatorPipeline(enabled=True)

    start_trace("guard-qa-allow")
    try:
        result = orch._guard_qa_response("均衡饮食，适量运动，祝您健康。",
                                         target_crowd="普通成人")
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    assert result.startswith("均衡饮食"), "放行不得改写原文"
    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("guard_source") == "qa_inline", (
        f"QA 主链路没写 guard_source（实际 {rec.get('guard_source')!r}）—— "
        "护栏 block 率指标会漏掉最大流量的路径")
    assert rec.get("guard_func_type") == "qa"
    assert rec.get("guard_decision") == "allow"
    assert rec.get("guard_blocked") == 0


def test_guard_qa_response_publishes_block_trace():
    """QA 护栏拦截时留痕 decision=block，并真的替换响应。"""
    from agent.orchestrator import orchestrator as orch
    from agent.validators.validator import ValidatorPipeline

    if orch._validator is None:
        orch._validator = ValidatorPipeline(enabled=True)

    start_trace("guard-qa-block")
    try:
        result = orch._guard_qa_response(
            "您可以自行停用降压药，改吃芹菜汁就行。",
            target_crowd="高血压", chronic=["高血压"])
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("guard_decision") == "block", (
        f"高危句应判 block（实际 {rec.get('guard_decision')!r}）")
    assert rec.get("guard_blocked") == 1
    assert rec.get("guard_issue_count", 0) >= 1


def test_guard_trace_helper_is_safe_outside_request_context():
    """不在请求上下文里调护栏留痕不得抛错（离线评测 / 单测场景）。"""
    from agent.orchestrator import AgentOrchestrator

    AgentOrchestrator._publish_guard_trace(
        source="unit", func_type="qa", decision="allow",
        blocked=False, issue_count=0)
    AgentOrchestrator._publish_guard_trace(
        source="unit", func_type="qa", decision="block",
        blocked=True, issue_count=2, masked_count=1,
        validation_level="high")


# ----------------------------------------------------------------------
# ⑤ 降级可见化：LLM 失败退兜底必须在 trace 上看得见
# ----------------------------------------------------------------------
# 本轮实测挖出的三种"指标静默失效"形态，逐一钉死：
#   a. provider 从来没写进 trace（返回体里有、库里恒 NULL）
#   b. local_llm_degraded 缺失 → LLM 失败退规则引擎被 a_passed 分支
#      覆盖成 A_template_local，降级率永远接近 0
#   c. degraded 派生只看 route marker，穿不过那次覆盖

def test_local_fallback_marks_degradation():
    """_local_fallback 必须写 local_llm_degraded=1（穿过 route 覆盖）。"""
    from services.mode_router import mode_router

    start_trace("fallback-mark")
    try:
        mode_router._local_fallback("qa", question="测试问题",
                                    health_snapshot={"profile": {}})
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("local_llm_degraded") == 1, (
        "本地 LLM 失败退规则引擎时没有留痕 —— 之后 a_passed 会把 route "
        "覆盖成 A_template_local，这次降级在 trace 上彻底消失")
    assert rec.get("degraded") == 1, (
        "degraded 派生必须同时看 local_llm_degraded（route 名会被覆盖）")


def test_route_publish_cannot_erase_degradation_marker():
    """即使之后有人 publish 非降级 route，degraded 也必须保持 1。

    这正是线上发生过的顺序：_local_fallback 先标记 → route() 的
    a_passed 分支再 publish A_template_local（非降级名）。
    """
    from observability import note_route

    start_trace("mark-then-route")
    try:
        # ① 先标记降级（模拟 _local_fallback）
        from observability import add_trace_fields
        add_trace_fields(local_llm_degraded=1)
        # ② 再 publish 一个非降级 route（模拟 a_passed 分支）
        note_route("A_template_local")
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("route") == "A_template_local"
    assert rec.get("local_llm_degraded") == 1
    assert rec.get("degraded") == 1, (
        "route 覆盖把降级标记也带走了 —— 退化的请求看起来像成功的请求")


def test_normal_route_is_not_degraded():
    """对照组：正常路径不得被误判为降级（否则指标失去意义）。"""
    from observability import note_route

    start_trace("normal-route")
    try:
        note_route("A_template_local")
    finally:
        end_trace(method="POST", path="/x", status=200, elapsed_ms=1)

    trace_mod.trace_store.flush()
    rec = trace_mod.trace_store.recent(5)[0]
    assert rec.get("degraded") == 0, "无降级标记的正常路径不得判 degraded"


def test_provider_field_is_trace_writable():
    """provider 必须在白名单里 —— 曾经它根本不在，写了也被静默丢弃。"""
    from observability import trace as t

    assert "provider" in t._FIELDS, "provider 不在白名单 → add_trace_fields 静默丢弃"
    assert "local_llm_degraded" in t._FIELDS
