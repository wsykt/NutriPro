"""AI 服务主入口（v2 — 使用 AgentOrchestrator）

改造点：
- 所有 API 端点统一通过 orchestrator 调度，不硬编码 Agent
- lifespan 初始化全部依赖
- 新增 /api/v1/agent/stats 统计接口
- 新增 /api/v1/food/recommend 食材菜谱推荐
- 新增 /api/v1/exercise/advice 运动建议
- 新增全局入参校验中间件
- 新增 /api/v1/knowledge/stats 知识库统计
- 新增 /api/v1/agent/stats/export 数据导出
- loguru 结构化日志

架构收敛拆分（v2.1）：
- 本文件仅保留：app 创建、CORS、全局中间件（validate_request_middleware /
  trace_id_middleware）、lifespan、/health 健康检查、路由器注册与运行入口。
- 全部 API 端点按业务域拆分至 routers/ 子模块（chat / tasks / ollama /
  knowledge / agent / quality / dashboard），端点路径、方法、请求参数、
  返回结构、SSE 格式与日志关键词均与原实现完全一致。
"""

import json
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.background import BackgroundTask
from config.settings import settings
from utils.log_config import get_logger

# 内部调用鉴权（X-Internal-Token）
from utils.internal_auth import internal_auth_middleware, validate_internal_auth_config

# 可观测：请求级 trace 持久化 + Prometheus 指标
from observability import current_fields, end_trace, render_metrics, start_trace

# 运行时预算：端到端 deadline（防各阶段超时叠加）
from runtime import end_deadline, remaining_seconds, start_deadline

# 全局编排器
from agent.orchestrator import orchestrator

# 异步任务服务（阶段一·举措5）：lifespan 关闭时回收线程池
from services.async_task_service import (
    async_task_service,
    TaskQueueFullError,
    TaskQueueTimeoutError,
)

# 请求校验配置
MAX_MESSAGE_LENGTH = 2000
MAX_USER_ID = 2 ** 31 - 1


def normalize_user_id(value: Any) -> Optional[int]:
    """把请求体里的 `user_id` 规范成非负整数，不合法返回 None。

    **为什么要在入口做**：`user_id` 决定读谁的数据（记忆/健康快照/饮食记录），
    是授权边界上的值。下游有的地方写了 `isinstance(uid, int) and uid > 0` 兜底，
    但不是所有路径都有 —— 入口统一挡掉，比指望每处都记得校验可靠。

    拒绝：负数、小数、布尔、非 ASCII 数字字符串、超长、超范围。
    允许 `0`：现有代码用它表示"匿名/未登录"，不是越权。

    注意：这里**只做类型与范围**，不判断"这个 user_id 是否属于当前 actor"。
    后者由 Java 认证 + 内部令牌保证（Vue→Java→AI，AI 不接受浏览器直连）。

    ⚠️ 两个曾经漏掉的坑（2026-11-01 修）：
    1. `"²".isdigit()` 为 True，但 `int("²")` 抛 ValueError —— `isdigit()` 认
       Unicode 上标数字、全角数字、阿拉伯数字，而 `int()` 只认一部分。
       所以必须同时要求 `isascii()`。
    2. 5000 位数字串会让 `int()` 撞上 Python 3.11+ 的整数转换长度限制
       （默认 4300 位）而抛 ValueError。先限长度，再转换。
    这两类输入以前会**抛出未捕获异常**（500），而不是干净地返回 400。
    """
    if isinstance(value, bool):        # bool 是 int 的子类，必须先排除
        return None
    if isinstance(value, int):
        return value if 0 <= value <= MAX_USER_ID else None
    if isinstance(value, str):
        s = value.strip()
        # 只认 ASCII 数字：排除 `²`/`１２３`/`١٢٣` 这类 isdigit 为真但含义不同的字符。
        # 长度先卡死（2^31-1 是 10 位），避免 int() 撞上大整数转换限制。
        if s.isascii() and s.isdigit() and len(s) <= 10:
            v = int(s)
            return v if v <= MAX_USER_ID else None
    return None
MAX_TEXT_LENGTH = 500
REQUIRED_POST_FIELDS = {
    "/api/v1/chat": ["message"],
    "/api/v1/chat/stream": ["message"],
    "/api/v1/nutrition/analyze": ["user_profile"],
    "/api/v1/food/audit": ["food_name"],
    "/api/v1/article/generate": ["topic"],
    "/api/v1/diet/plan": ["user_profile"],
    "/api/v1/food/recommend": ["ingredients"],
    "/api/v1/exercise/advice": ["user_profile"],
    "/api/v1/report/weekly-summary": ["user_profile"],
    "/api/v1/meal/parse": ["text"],
}


# ============================================================
# 生命周期管理
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    startup_logger = get_logger("startup")
    startup_logger.info(f"AICore v2 启动中... (并发上限: {settings.MAX_LLM_CONCURRENCY})")

    # 0. 鉴权配置自检：生产环境缺少内部令牌直接失败，避免"假安全"
    validate_internal_auth_config()
    # 0b. 替身自检：生产环境发现 MODEL_STUB* 就拒绝启动
    #     （替身返回固定文本、不调模型；生产误开 = 用户拿到假回答且无报错）
    settings.validate_model_stub_config()
    # 0c. 生产开关自检：写回/答题存储等开发档开关不得带上生产
    settings.validate_prod_config()

    # 1. 初始化 LLM
    from llm.router import llm
    startup_logger.info(f"LLM 模式: {settings.LLM_MODE}, 超时: {settings.LLM_TIMEOUT}s")

    # 2. 初始化向量库
    from vector.retriever import retriever
    try:
        retriever.ensure_initial_data()
        startup_logger.info(f"向量知识库就绪，记录数: {retriever.count()}")
    except Exception as e:
        startup_logger.warning(f"向量知识库初始化失败: {e}")

    # 2.5 启动对账：SQLite 模板库与 ChromaDB 双写一致性校验
    try:
        from services.template_store import template_store
        result = template_store.reconcile(retriever)
        startup_logger.info(f"模板库对账结果: {result}")
    except Exception as e:
        startup_logger.warning(f"模板库对账失败（非关键）: {e}")

    # 2.6 索引就绪：逐集合加载检查 + 回放预热（P05，docs/282）
    #
    # 为什么必须在启动阶段做：
    #   ① 非 ASCII 路径下 4 个持久集合必失败（Error loading hnsw index），
    #      以前要到第一次检索才暴露，且会被其它集合的候选掩盖；
    #   ② kb_templates 等有未落盘 WAL 的集合，头 ~2 秒的查询 top-1 会抖动
    #      （0.461401 / 0.446969），不能把这段窗口留给第一个用户请求。
    # 预热只查询，不写库、不 compaction（见 docs/282 §7）。
    try:
        from services.index_readiness import index_readiness
        index_state = index_readiness.warmup(retriever)
        if index_state["status"] == "ok":
            startup_logger.info(
                f"索引就绪：{len(index_state['collections'])} 个集合，"
                f"预热 {(index_state.get('warmup') or {}).get('duration_ms', 0)} ms"
            )
        else:
            startup_logger.warning(
                f"索引状态={index_state['status']}，失败集合={index_state['failed_collections']}，"
                f"不稳定集合={index_state['unstable_collections']}"
                f"（/ready 将返回 {200 if index_state['ready'] else 503}）"
            )
    except RuntimeError as e:
        # 仅 INDEX_READINESS_FAIL_FAST=true 时走到这里：索引硬故障 → 中止启动
        startup_logger.error(f"索引未就绪且已开启 fail-fast，启动中止: {e}")
        raise
    except Exception as e:  # noqa: BLE001 - 预热自身出错不能拖垮主服务
        startup_logger.warning(f"索引预热异常（非关键，/ready 会显示 unknown）: {e}")
        # 不能用"异常就当没问题"：状态置 unknown，/ready 返回 503 直到重启复核
        try:
            from services.index_readiness import index_readiness
            index_readiness.mark_warmup_failed(f"{type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001 - 记录失败也不影响主服务
            pass

    # 3. 初始化对话存储
    from conversation.store import store

    # 4. 记忆系统：v1.0 旧 memory_extract 已于 2026-10-15 下线（传 None）
    # 下线原因：① 设计缺陷——把"问病"错标成"得病"（用户问"糖尿病能吃
    # 香蕉吗"会被打上糖尿病标签）；② 与 P2 新 memory/ 包功能重叠
    # （偏好/禁忌/目标/习惯 + 健康标签）。
    # 旧系统的健康标签规则已按"只认第一人称声明"折叠进 memory/extractor.py；
    # 旧模块文件保留仅供追溯，不再装配、不再写库。
    memory_extractor = None

    # 5. 初始化离线引擎
    from local_fallback_engine import fallback_engine

    # 6. 初始化编排器（注入所有依赖）
    orchestrator.init(
        llm=llm,
        retriever=retriever,
        store=store,
        memory_extractor=memory_extractor,
        local_engine=fallback_engine,
    )
    startup_logger.info("AgentOrchestrator 就绪")

    # 7. 长任务恢复：上一个进程遗留的 queued/running 任务必须在这里判终态，
    #    否则前端会对着一条永远不会动的"生成中"一直等下去。
    try:
        from services.generation_tasks import get_generation_task_service
        recovered = get_generation_task_service().recovered
        if recovered:
            startup_logger.warning(f"长任务恢复：{len(recovered)} 条遗留任务已判终态 {recovered}")
        else:
            startup_logger.info("长任务恢复：无遗留任务")
    except Exception as e:  # noqa: BLE001 - 恢复失败不能让服务起不来
        startup_logger.warning(f"长任务恢复失败（非关键）: {e}")

    startup_logger.info("AICore v2 启动完成")

    # 8. 主动式持续服务（P10）：周报与用户提醒共用一条线程，各自默认关闭。
    #    多实例安全靠各自的 job 租约，不依赖"只部署一个进程"的假设。
    try:
        from proactive.scheduler import start_default_scheduler
        from proactive.engine import proactive_engine
        scheduler = start_default_scheduler(proactive_engine.store)
        if scheduler:
            # 如实打印：只有一个开关开启时，不能谎称"周报已启用"。
            startup_logger.info(
                "主动式调度器已启用 interval=%.1fs weekly=%s reminders=%s",
                scheduler.interval_seconds,
                scheduler.weekly_enabled,
                scheduler.reminder_dispatcher is not None,
            )
        else:
            startup_logger.info(
                "主动式调度器未启用（WEEKLY_DISPATCH_SCHEDULE_ENABLED=false、"
                "REMINDER_SCHEDULE_ENABLED=false）")
    except Exception as e:  # noqa: BLE001 - 调度起不来不能拖垮主服务
        startup_logger.warning(f"主动式调度器启动失败（非关键）: {e}")

    yield
    startup_logger.info("AICore 正在关闭...")
    try:
        from proactive.scheduler import stop_default_scheduler
        stop_default_scheduler()
    except Exception as e:  # noqa: BLE001
        startup_logger.warning(f"周报调度器关闭失败: {e}")
    try:
        from services.generation_tasks import get_generation_task_service
        get_generation_task_service().shutdown()
    except Exception as e:  # noqa: BLE001
        startup_logger.warning(f"长任务关闭清理失败: {e}")
    async_task_service.shutdown()


app = FastAPI(title="AI Core - 个人健康管理系统 v2", version="2.0.0", lifespan=lifespan)


# ============================================================
# 队列过载：可区分的 503（与"模型超时""参数错误"分开）
# ============================================================

@app.exception_handler(TaskQueueFullError)
async def handle_task_queue_full(request: Request, exc: TaskQueueFullError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc), "code": exc.code},
    )


@app.exception_handler(TaskQueueTimeoutError)
async def handle_task_queue_timeout(request: Request, exc: TaskQueueTimeoutError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc), "code": exc.code},
    )

app.add_middleware(
    CORSMiddleware,
    # 浏览器流量均经后端(:8082)代理，AI 服务 CORS 仅影响其自带 dashboard；
    # "*" 与 allow_credentials=True 是无效且有风险的组合（浏览器会拒绝通配+凭证），
    # 认证走 Bearer 头（非 Cookie），改 allow_credentials=False 即可。
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    # 浏览器调用方默认读不到自定义响应头（CORS 安全限制）。
    # X-Index-Status 是降级信号（docs/282），必须显式暴露，否则前端"看不见"降级。
    expose_headers=[
        "X-Trace-ID",
        "X-Response-Time",
        "X-Route",
        "X-Prompt-Version",
        "X-Deadline-Remaining-Ms",
        "X-Index-Status",
    ],
)


# ============================================================
# 全局入参校验中间件
# ============================================================

@app.middleware("http")
async def validate_request_middleware(request: Request, call_next):
    """全局参数校验：空值拦截 + 超长文本截断"""
    if request.method != "POST":
        return await call_next(request)

    def _reject(status_code: int, code: str, detail: str) -> JSONResponse:
        """拒绝请求时把原因写进 trace。

        原实现只返回 400，trace 行里 status=400 但 error 为空 ——
        事后只知道"失败了"，不知道"为什么失败"（只能去翻日志文本）。
        """
        try:
            from observability import add_trace_fields
            add_trace_fields(error=f"{code}: {detail}", stage="validation")
        except Exception:  # pragma: no cover - 观测不得影响业务
            pass
        return JSONResponse(status_code=status_code, content={
            "detail": detail, "code": code,
        })

    try:
        body = await request.json()
    except Exception:
        return _reject(400, "INVALID_JSON", "请求体必须为合法 JSON 格式")

    path = request.url.path

    # 1. 必填字段校验
    required = REQUIRED_POST_FIELDS.get(path, [])
    for field in required:
        val = body.get(field)
        if val is None or (isinstance(val, (str, list)) and len(val) == 0):
            return _reject(400, "MISSING_FIELD", f"缺少必填参数: {field}")

    # 2. 超长文本截断
    for text_field in ["message", "query", "text", "topic", "question"]:
        if text_field in body and isinstance(body[text_field], str):
            if len(body[text_field]) > MAX_TEXT_LENGTH:
                body[text_field] = body[text_field][:MAX_TEXT_LENGTH]
                body["_truncated"] = True

    # 3. subject 校验：`user_id` 必须是「0 或正整数」。
    #
    # 它决定读谁的数据（长期记忆、健康快照、饮食记录），是**授权边界上的值**。
    # 这里只做类型与范围约束，不做"这个 user_id 是否属于当前 actor"的判断 ——
    # 后者由 Java 侧认证 + 内部令牌保证（Vue→Java→AI，AI 不接受浏览器直连）。
    if "user_id" in body:
        normalized = normalize_user_id(body["user_id"])
        if normalized is None:
            return _reject(400, "INVALID_SUBJECT", "user_id 必须是非负整数")
        body["user_id"] = normalized

    # 4. 非 POST 校验接口走正常流程
    request.state.validated_body = body
    request._body = json.dumps(body).encode()

    return await call_next(request)


# ============================================================
# TraceID 中间件
# ============================================================

async def _finalize_stream_trace(method: str, path: str, start_time: float) -> None:
    """SSE 流结束后的 trace 收尾（由 Starlette BackgroundTask 在 body 发完后执行）。

    为什么必须推迟：SSE 的 body 在中间件返回**之后**才被消费 —— 若在中间件里
    立即 end_trace，落库时 route / prompt_version / guard_* / vision_* / flywheel_*
    等"流内字段"全部还是空的，生产主路径（流式对话）的观测等于瞎的；
    且 end_deadline 提前执行会让流式生成彻底失去预算钳制。
    """
    end_trace(
        method=method,
        path=path,
        status=200,  # 能开始发流即已 200；流内错误由各 endpoint 自记
        elapsed_ms=int((time.time() - start_time) * 1000),
    )
    end_deadline()


@app.middleware("http")
async def trace_id_middleware(request: Request, call_next):
    """全局 TraceID 中间件：生成/承接追踪 ID + 开启端到端预算 + 结构化落库。

    TraceID 承接顺序（端到端贯通的关键）：
      1. 优先使用上游（backend-health / 前端）传入的 ``X-Trace-ID`` ——
         这样"一次用户操作"在前端、Java、AI 三段日志里是同一个 ID；
      2. 上游未传时自行生成（保持对直接调用者的兼容）。

    同时开启**端到端 deadline 预算**（``runtime/deadline.py``）：
    改造前各阶段各自设超时（云端 30s + 本地 300s）会叠加成数分钟；
    现在所有阶段从同一条预算里取，超时即进降级、不再重试。

    SSE 特例：流式响应的落库与预算释放**推迟到流结束**（见 _finalize_stream_trace）。
    """
    trace_id = request.headers.get("X-Trace-ID", "").strip()
    if not trace_id:
        trace_id = uuid.uuid4().hex[:12]
    request.state.trace_id = trace_id

    # 绑定到当前请求上下文（contextvars，并发安全）
    start_trace(trace_id)
    start_deadline()

    logger = get_logger(trace_id)
    start = time.time()

    path = request.url.path
    method = request.method
    logger.info(f"[REQUEST] {method} {path}")

    error_text = None
    finalized = False
    stream_deferred = False
    try:
        try:
            response = await call_next(request)
        except HTTPException:
            raise
        except Exception as e:
            logger.exception(f"[ERROR] {method} {path}: {e}")
            error_text = str(e)
            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal Server Error", "trace_id": trace_id},
            )

        elapsed = time.time() - start
        logger.info(f"[RESPONSE] {method} {path} -> {response.status_code} ({elapsed:.2f}s)")

        # 先取字段快照（end_trace 会清空上下文），用于回写响应头
        fields = current_fields()

        if response.headers.get("content-type", "").startswith("text/event-stream"):
            # SSE：body 稍后才消费（生成器在中间件返回之后才跑）。
            # 立即收尾会把流内字段全部落成空值、并让流式生成失去预算钳制；
            # 因此把收尾挂到响应完成后执行（背景任务在 body 发完后运行）。
            # 代价：客户端中途断连时该请求不会留下 trace 行（可接受的取舍：
            # 完整流有完整行 > 任何请求都有空行）。
            response.background = BackgroundTask(
                _finalize_stream_trace, method, path, start)
            stream_deferred = True
        else:
            # 结构化落库（异步，不阻塞响应）+ 指标派生（end_trace 内的单一收口点）
            end_trace(
                method=method,
                path=path,
                status=response.status_code,
                elapsed_ms=int(elapsed * 1000),
                # 非 2xx 至少留下可归因的状态码；已被业务/校验写入的具体原因
                # 优先保留（否则 "http_400" 会覆盖 "MISSING_FIELD: ..."，
                # 反而把已知原因冲掉）。
                error=error_text or fields.get("error") or (
                    f"http_{response.status_code}"
                    if response.status_code >= 400 else None),
            )
        finalized = True

        # 响应头注入 TraceID 与剩余预算（便于前端与调用方排查"为什么被降级"）
        response.headers["X-Trace-ID"] = trace_id
        response.headers["X-Response-Time"] = f"{elapsed:.2f}s"
        if fields.get("route"):
            # 实际执行路径（含降级路径），前端可据此提示"当前为简化回答"
            response.headers["X-Route"] = str(fields["route"])
        if fields.get("prompt_version"):
            # 本次答案由哪一版 prompt 产出 —— 评测脚本与灰度对比都需要它
            response.headers["X-Prompt-Version"] = str(fields["prompt_version"])
        remaining = remaining_seconds()
        if remaining is not None:
            response.headers["X-Deadline-Remaining-Ms"] = str(max(0, int(remaining * 1000)))
        # 索引就绪信号（docs/282）：调用方无需额外请求 /ready 就能知道
        # 本次回答是在"索引完整"还是"缺集合降级"下产生的。
        # 只读状态快照，失败绝不能影响业务响应。
        try:
            from services.index_readiness import index_readiness
            response.headers["X-Index-Status"] = str(index_readiness.get_state()["status"])
        except Exception:  # noqa: BLE001 - 观测不得影响业务
            pass
        return response
    finally:
        # 无论正常返回还是异常穿透，都必须清理请求级上下文，
        # 否则 contextvars 会泄漏到复用该线程的下一个请求。
        # SSE 由背景任务收尾（那里才拿得到流内字段），此处两件事都不做。
        if not finalized:
            end_trace(
                method=method,
                path=path,
                elapsed_ms=int((time.time() - start) * 1000),
                error="unhandled_exception",
            )
        if not stream_deferred:
            end_deadline()


# ============================================================
# 内部调用鉴权中间件（最外层，尽早拒绝未授权请求）
# ============================================================

app.middleware("http")(internal_auth_middleware)


# ============================================================
# 健康检查
# ============================================================

@app.get("/health")
async def health():
    """存活检查（liveness）：进程活着就返回 200。

    索引是否可用**不改变** HTTP 状态码（否则容器会被误杀、也无法区分
    "进程挂了"与"知识库缺集合"）。索引状态放在 ``knowledge_index`` 字段，
    并由 ``status`` 反映（ok / degraded）。严格的就绪判定看 ``/ready``。
    """
    stats = orchestrator.get_stats()
    try:
        from services.index_readiness import index_readiness
        index_state = index_readiness.get_state()
    except Exception as e:  # noqa: BLE001 - 健康检查自身不能抛
        index_state = {"status": "unknown", "ready": False, "error": str(e)}
    index_ok = index_state.get("status") == "ok"
    return {
        "status": "ok" if index_ok else "degraded",
        "version": "2.0.0",
        "agents_available": list(orchestrator._agents.keys()),
        "stats": stats,
        "knowledge_index": index_state,
    }


@app.get("/ready")
async def ready():
    """就绪检查（readiness）：索引不可用时返回 503，摘流量但不杀进程。

    - 200：所有活跃集合已加载；``status=ok`` 或 ``degraded``（降级但仍可服务）
    - 503：``failed``（硬故障，如非 ASCII 路径下持久索引无法加载）、
      ``pending``/``warming``（启动预热未完成）、``unknown``（预热自身出错）
    """
    from services.index_readiness import index_readiness
    state = index_readiness.get_state()
    return JSONResponse(status_code=index_readiness.http_status(), content=state)


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics():
    """Prometheus 抓取端点（文本格式，零依赖自实现）。

    指标全部由 trace 字段派生（见 ``observability/metrics.record_from_trace``），
    因此这里不需要任何业务代码配合埋点。

    **安全说明**：本端点只输出聚合计数与耗时分布，**不含任何用户数据**，
    因此列在内部令牌白名单中，便于 Prometheus 直接抓取。
    如需收紧，可在部署侧对该路径单独做网络层限制；或设置
    ``METRICS_ENABLED=false`` 关闭。
    """
    if not settings.METRICS_ENABLED:
        raise HTTPException(status_code=404, detail="metrics disabled")
    return PlainTextResponse(
        content=render_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


# ============================================================
# 路由器注册（端点按业务域拆分至 routers/ 子模块）
# ============================================================

from routers import chat, tasks, ollama, knowledge, knowledge_review, agent, quality, dashboard, observability, feedback, generations, voice, proactive, memory, conversation, connector_write, food_library, generation_tasks, team_tasks, team_workflows, personal_diet, personal_advice

app.include_router(chat.router)
app.include_router(tasks.router)
app.include_router(ollama.router)
app.include_router(knowledge.router)
app.include_router(knowledge_review.router)
app.include_router(food_library.router)
app.include_router(agent.router)
app.include_router(quality.router)
app.include_router(dashboard.router)
app.include_router(observability.router)
app.include_router(feedback.router)
app.include_router(generations.router)
app.include_router(voice.router)
app.include_router(proactive.router)
app.include_router(memory.router)
app.include_router(conversation.router)
app.include_router(connector_write.router)
app.include_router(generation_tasks.router)
app.include_router(team_tasks.router)
app.include_router(team_workflows.router)
app.include_router(personal_diet.router)
app.include_router(personal_advice.router)
from routers import personal_weekly

app.include_router(personal_weekly.router)


if __name__ == "__main__":
    import uvicorn
    # 默认仅监听回环，避免同网段直连绕过 backend-health 的身份与权限校验。
    # 容器内需要对外提供服务时，通过 AI_SERVICE_HOST=0.0.0.0 显式放开。
    uvicorn.run(app, host=settings.AI_SERVICE_HOST, port=settings.AI_SERVICE_PORT)
