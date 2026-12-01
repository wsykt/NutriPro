import os
from dotenv import load_dotenv

load_dotenv()

# ai_service 根目录（本文件在 config/ 下）。相对路径一律按它解析，
# 避免脚本从不同 CWD 启动时各自落到不同的库。
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resolve_chroma_db_path() -> str:
    """Chroma 向量库落盘路径的唯一解析入口（服务与离线脚本共用）。

    规则：优先读环境变量 CHROMA_DB_PATH；缺省回落到旧相对路径
    ``./knowledge/chroma_db_storage``。相对路径按 ai_service 根解析，
    返回规范化后的绝对路径。

    为什么必须收敛到一个入口：Chroma 1.5.9 的 Rust 段读取器在非 ASCII
    （中文）路径下无法加载持久化 HNSW（docs/270）。换库位置只能改这一处；
    若离线脚本继续硬编码旧相对路径，它们会静默读写旧库并产出错误结果。
    """
    raw = os.getenv("CHROMA_DB_PATH") or "./knowledge/chroma_db_storage"
    raw = os.path.expanduser(raw)
    if not os.path.isabs(raw):
        raw = os.path.join(_BASE_DIR, raw)
    return os.path.normpath(raw)


class Settings:
    # ---- LLM 配置 ----
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_API_BASE = os.getenv("DEEPSEEK_API_BASE", "https://api.deepseek.com/v1")
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    LLM_MODE = os.getenv("LLM_MODE", "cloud")  # cloud / local
    LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "30"))          # LLM 请求超时秒数（旧口径，保留兼容）
    LLM_TIMEOUT_HIGH_PERF = int(os.getenv("LLM_TIMEOUT_HIGH_PERF", "45"))  # 高性能模式（演示）云端超时放宽

    # ---- 拆分超时（docs/147）----
    # 一个"30 秒超时"说不清是连不上、还是读不完。评估时要能把两者分开记：
    #   connect 失败 = 请求没到服务端（大概率没产生费用）
    #   read 超时   = 请求已发出、响应没读完 → **上游执行结果未知**，可能仍在生成，也可能已计费
    # 所以三项必须分开配置、分开记录，不能合并成一个数。
    LLM_CONNECT_TIMEOUT = float(os.getenv("LLM_CONNECT_TIMEOUT", "10"))
    # 读取超时：120s 是**待验证配置**，不是"已证明能解决问题"的取值
    LLM_READ_TIMEOUT = float(os.getenv("LLM_READ_TIMEOUT", "120"))
    # 总任务预算：一次调用的墙钟上限，含连接+重试+读取。
    # 2026-11-14 起由 llm/router.py 真正读取（此前只定义、无人使用）：
    # 每次 chat()/vision() 进入时记一个硬截止时间，重试与单次读取都不能越过它。
    LLM_TOTAL_BUDGET = float(os.getenv("LLM_TOTAL_BUDGET", "300"))
    # 输出上限：deepseek-chat 默认 max_tokens=4096，长报告（周报分析/科普文章）会被硬截断，显式放宽到上限 8192
    LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "8192"))
    MAX_LLM_CONCURRENCY = int(os.getenv("MAX_LLM_CONCURRENCY", "5"))  # 最大并发数
    LLM_DAILY_TOKEN_LIMIT = int(os.getenv("LLM_DAILY_TOKEN_LIMIT", "1000000"))  # 每日 token 阈值

    # ---- 后台任务队列上限（2026-11-14）----
    # 改造前 ThreadPoolExecutor 的队列无界：模型慢时请求会无限排队，
    # 调用方一直等、进程内存一直涨，且没有任何可区分的失败信号。
    # 现在容量 = 工作线程数 + AI_TASK_QUEUE_MAX，满了直接返回 503（AI_QUEUE_FULL）。
    # AI_TASK_QUEUE_MAX=0 表示"只允许正在执行的任务"，一点排队都不接受。
    AI_TASK_QUEUE_MAX = int(os.getenv("AI_TASK_QUEUE_MAX", "50"))
    # 等待空位的最长时间（秒），超时返回 503（AI_QUEUE_TIMEOUT）。
    # 只约束"排队等待"，不限制任务本身的执行时长。
    AI_TASK_QUEUE_TIMEOUT = float(os.getenv("AI_TASK_QUEUE_TIMEOUT", "5"))

    # ---- DeepSeek Responses API（方案1：语义化流式，默认关闭，验证跑通后再切换）----
    # 开关：false 走原有 Chat Completions；true 走 Responses API（仅 deepseek-v4-flash）
    RESPONSES_API_ENABLED = os.getenv("RESPONSES_API_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    RESPONSES_MODEL = os.getenv("RESPONSES_MODEL", "deepseek-v4-flash")              # 目前仅支持 v4-flash
    # 流式结束语义：completed 正常 / incomplete 截断 / failed 失败，前端据此区分结束态

    # ---- DeepSeek 视觉模型（P3-P3 多模态，图片输入）----
    # 官方规范名 `deepseek-flash`（V4.1-Flash，原生多模态）；旧名 deepseek-v4-flash 会临时路由到它。
    # 复用同一 DEEPSEEK_API_KEY。只负责"图片 → 客观描述"，
    # 最终建议仍回主链路（知识库检索 + 护栏 + trace + 飞轮一条不少）。
    DEEPSEEK_VISION_MODEL = os.getenv("DEEPSEEK_VISION_MODEL", "deepseek-flash")

    # ---- Ollama 本地大模型配置 ----
    OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5-7b-local")
    # 上下文窗口：用户实测最大约 13000 token（6G RTX 3060）
    # 2048 → 8192，容纳复杂 prompt（知识库检索+健康快照+NLU）
    OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
    OLLAMA_TEMPERATURE = float(os.getenv("OLLAMA_TEMPERATURE", "0.7"))
    # 本地模式独立超时：本地大模型（qwen2.5-7b）在复杂 prompt 下耗时较长，
    # 放宽到 300s 以避免普通模式（A方案本地改写/Stage1框架）被超时误杀。
    OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "300"))  # 5分钟兜底
    # 推理完成后模型在显存中的驻留时长（Ollama keep_alive，秒；"0"=立即卸载）。
    # 默认 "0"：本机 6G 显存，Ollama 默认驻留 5 分钟会一直占着约 4G，
    # 期间 bge-reranker（CrossEncoder 自动上 GPU）predict 会原生 SIGSEGV，
    # except 捕不住、直接带走进程（2026-10-23 实证）。推理后立即卸载，
    # 下次调用重新加载（7B Q4 走 OS 页缓存，约数秒）。设为 "300" 可换回常驻。
    # 母稿流水线（pipeline_v32）用这个值——两段推理间隔分钟级，即卸载零成本。
    OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "0")
    # 聊天链路（llm/router）单独档：默认 120s。keep_alive=0 会让每次聊天都
    # 冷启动重载 4.7G 模型（数秒），叠加 CPU 版 rerank 的耗时，端到端预算
    # （约 16s）必超时（2026-10-23 实证 ReadTimeout 退规则引擎）。
    # 120s：连续对话复用热模型，闲置 2 分钟后自动卸载，不长期占显存。
    # 注意 Ollama 的 keep_alive 是 Go duration 字符串，必须带单位（"0"除外）。
    OLLAMA_CHAT_KEEP_ALIVE = os.getenv("OLLAMA_CHAT_KEEP_ALIVE", "120s")
    # 卸载到 GPU 的层数上限（Ollama options.num_gpu）。空=不限制（默认全层上 GPU）；
    # 显存紧张时可设小（如 "20"）让部分层走 CPU，牺牲速度换不 OOM。
    OLLAMA_NUM_GPU = os.getenv("OLLAMA_NUM_GPU", "").strip()

    # ---- 向量模型 ----
    # 模型来源。解析顺序：① 存在的本地目录 → ② 当作 HF 仓库 id → ③ 用 EMBEDDING_MODEL_REPO 兜底。
    # 原实现只认本地目录，而默认目录 ./models/bge-base-zh-v1.5 在本机不存在，
    # 于是嵌入模型加载失败、**整条向量检索链路在启动时就断了**（模型其实在 HF 缓存里）。
    EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "./models/bge-base-zh-v1.5")
    EMBEDDING_MODEL_REPO = os.getenv("EMBEDDING_MODEL_REPO", "BAAI/bge-base-zh-v1.5")

    # ---- 存储路径 ----
    CHROMA_DB_PATH = resolve_chroma_db_path()
    DATA_DIR = os.getenv("DATA_DIR", "./data")
    CACHE_DB_PATH = os.getenv("CACHE_DB_PATH", "./data/cache.db")   # 持久化缓存路径
    MEMORY_DB_PATH = os.getenv("MEMORY_DB_PATH", "./data/user_memory.db")  # 用户记忆库
    TOKEN_USAGE_DB = os.getenv("TOKEN_USAGE_DB", "./data/token_usage.db")  # Token 用量库
    TEMPLATES_DB_PATH = os.getenv("TEMPLATES_DB_PATH", "./data/templates.db")  # AI 模板库（SQLite 双写）

    # ---- 服务端口与监听地址 ----
    AI_SERVICE_PORT = int(os.getenv("AI_SERVICE_PORT", "8002"))  # 与 start_all.ps1 一致
    # 监听地址：默认仅绑定回环（127.0.0.1），防止同网段主机直接调用 AI 服务绕过后端鉴权。
    # 容器化部署（Dockerfile/CONTAINER）需显式设置 AI_SERVICE_HOST=0.0.0.0。
    AI_SERVICE_HOST = os.getenv("AI_SERVICE_HOST", "127.0.0.1")

    # ---- 内部调用鉴权 ----
    # ai_service 定位为「内部服务」，只应由 backend-health 在内网调用。
    # 调用方需携带 X-Internal-Token 请求头，值与此处配置一致。
    INTERNAL_API_TOKEN = os.getenv("AI_INTERNAL_TOKEN", "")

    # ---- 可观测（Trace）----
    # 请求级结构化追踪：记录命中 agent、检索文档、模型来源、token、耗时、护栏裁决。
    # 关闭后仅保留原有的文本日志，不写 SQLite。
    TRACE_ENABLED = os.getenv("TRACE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    TRACE_DB_PATH = os.getenv("TRACE_DB_PATH", "./data/trace.db")
    TRACE_RETENTION_DAYS = int(os.getenv("TRACE_RETENTION_DAYS", "30"))
    # 长任务（docs/215）终态结果文件保留期：超期只删结果文件，保留终态行以便审计。
    # 0 表示不自动清理（用于需要长期回放旧任务的部署）。
    GENERATION_TASK_RETENTION_DAYS = int(os.getenv("GENERATION_TASK_RETENTION_DAYS", "30"))

    # 是否把问答正文落进 trace。默认 **否** —— 健康问答属敏感个人信息，
    # 只落结构化字段（route / prompt_version / 检索条数 / 护栏裁决）即可完成绝大多数归因。
    # 需要人工复盘时临时开启，并按合规要求记录访问审计。
    TRACE_STORE_CONTENT = os.getenv("TRACE_STORE_CONTENT", "false").lower() in ("1", "true", "yes", "on")

    # ---- 成本估算单价（默认不配置）----
    # 单位：币种/每 token。**不配置时成本状态为 unknown，金额为 None，绝不按 0 计**。
    # 配置后也只代表"按假设单价估算"，不是供应商账单；真实账单走
    # POST /api/v1/observability/cost/bill 导入（见 observability/cost.py）。
    CLOUD_PRICE_PER_TOKEN = os.getenv("CLOUD_PRICE_PER_TOKEN", "")
    LOCAL_PRICE_PER_TOKEN = os.getenv("LOCAL_PRICE_PER_TOKEN", "")
    COST_CURRENCY = os.getenv("COST_CURRENCY", "CNY")

    # ---- Prometheus 指标 ----
    METRICS_ENABLED = os.getenv("METRICS_ENABLED", "true").lower() in ("1", "true", "yes", "on")

    # ---- 检索索引启动预热与就绪（P05，docs/282）----
    # 冷启动时 kb_templates 等有未落盘 WAL 向量的集合，头 ~2 秒的查询会抖动；
    # 启动阶段先等回放窗口再跑一次查询，避免第一个用户请求承担抖动。
    INDEX_WARMUP_ENABLED = os.getenv("INDEX_WARMUP_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # 回放窗口静置秒数。P05 实测 2 秒后 5/5 稳定；调小会重新暴露抖动。
    INDEX_WARMUP_SETTLE_SECONDS = float(os.getenv("INDEX_WARMUP_SETTLE_SECONDS", "2.0"))
    # 单轮预热的总超时（秒）；超时仍不稳定 → 该集合标记 unstable（degraded），不阻塞启动。
    INDEX_WARMUP_TIMEOUT_SECONDS = float(os.getenv("INDEX_WARMUP_TIMEOUT_SECONDS", "20"))
    # 任一活跃集合加载失败时，就绪检查是否返回 503（默认是：非 ASCII 路径的硬故障必须显式失败）。
    # 设为 false 时降级为 degraded + HTTP 200，但仍会在 /ready 里列出失败集合。
    INDEX_REQUIRE_ALL_COLLECTIONS = os.getenv("INDEX_REQUIRE_ALL_COLLECTIONS", "true").lower() in ("1", "true", "yes", "on")
    # 索引未就绪时是否直接中止启动。默认 false：保留 /ready 可观测，由编排层判定不摘流量。
    INDEX_READINESS_FAIL_FAST = os.getenv("INDEX_READINESS_FAIL_FAST", "false").lower() in ("1", "true", "yes", "on")


    # ---- 端到端 deadline 预算（秒）----
    # 改造前各调用点各自设超时（云端 30s / 本地 300s），最坏情况叠加后远超前端等待阈值。
    # 现在改为：一次请求有一条总预算，各阶段从剩余预算里取，超时即进下一级降级、
    # **不再重试** —— 快速失败优于让用户对着转圈等 5 分钟。
    # 端到端总预算。**原值 25s 在本地模式下不够**：本地 7B 生成一段完整
    # QA 回答实测 15~25s，加上检索（≤3s）后总请求会顶到 28s+，
    # 于是本地阶段的 remaining 被提前掐断 —— 与 STAGE_DEADLINE_LOCAL
    # 那次是同一个病根：预算值拍脑袋定得比实测需要小。
    # 40s = 检索 3s + 本地生成 30s + 余量 7s。云端模式有 CLOUD cap 管着，
    # 不会真的等满 40s。
    REQUEST_DEADLINE_SECONDS = float(os.getenv("REQUEST_DEADLINE_SECONDS", "40"))
    # ⚠️ 生效范围受限（2026-11-14 核实）：该值只作为「是否继续发起下一个检索源」的
    # 闸门（knowledge_router.parallel_retrieve 每次循环前检查）。底层 Chroma 查询、
    # embedding、rerank 都是同步库调用，没有可中断的超时参数 —— 已经开始的那一次
    # 仍可能超出本预算。不要把这里当成硬超时；检索链路真正的端到端兜底是
    # REQUEST_DEADLINE_SECONDS（由调用方/线程池侧约束）。
    STAGE_DEADLINE_RETRIEVAL = float(os.getenv("STAGE_DEADLINE_RETRIEVAL", "3"))
    STAGE_DEADLINE_CLOUD = float(os.getenv("STAGE_DEADLINE_CLOUD", "20"))
    # 本地阶段预算。**原值 12s 是拍脑袋定的，实测把它调到了 30s** ——
    # 线上实测：本地 7B（qwen2.5-7b-local）生成一段完整的 QA 回答需要
    # 15~25 秒（冷启更久），而 12s 的 cap 让 ``clamp_timeout("local", ...)``
    # 把每次调用都掐断在超时上 → LLM 阶段 2/3 概率直接失败、退规则引擎兜底。
    # 预算系统的本意是"防止无限等待"，但**设得比实际需要还紧时，
    # 它就在主动制造失败**，而且失败看起来很像模型质量问题。
    # 教训与 ngram 阈值那次相同：这类数值必须实测，不能凭直觉。
    STAGE_DEADLINE_LOCAL = float(os.getenv("STAGE_DEADLINE_LOCAL", "30"))
    # 护栏阶段上限。取值必须 ≥ GUARD_SEMANTIC_TIMEOUT × GUARD_SEMANTIC_VOTES，
    # 否则"投票 N 遍"在预算里根本跑不完，配置项就退化成了装饰
    # （由 tests/unit/test_guard_budget.py 断言钉死）。
    #
    # 历史问题：原值 2s，而唯一的护栏调用点把阶段名写成了 "guard_semantic" ——
    # 名字在 stage_caps 表里不存在，cap 恒为 None，**这条配置从来没被读过**。
    # 现在调用点用 "guard"，配置才真正生效。
    #
    # 注意 30 > REQUEST_DEADLINE_SECONDS(25)：实际仍会被剩余预算钳到更小，
    # 这是对的（端到端预算是硬约束）。但也就意味着**一次完整的 3 遍投票
    # 装不进默认的 25s 请求预算** —— 这是开启本层前必须解决的约束，
    # 不是可以忽略的细节。当前处于验证阶段，出厂开关关闭，故先取宽。
    STAGE_DEADLINE_GUARD = float(os.getenv("STAGE_DEADLINE_GUARD", "30"))

    # ---- 用户反馈采集（数据飞轮入口）----
    FEEDBACK_ENABLED = os.getenv("FEEDBACK_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    FEEDBACK_DB_PATH = os.getenv("FEEDBACK_DB_PATH", "./data/feedback.db")

    # ---- AI 生成物版本化 / 回滚门（P3-P0）----
    # 所有对外生成物（主动提醒 / 任务卡 / 回答）落库以便召回 / 替换。
    GENERATIONS_DB_PATH = os.getenv("GENERATIONS_DB_PATH", "./data/generations.db")

    # ---- 会话态任务卡（P3-P1 多轮任务闭环）----
    # 对话内持续任务的存储：随每轮对话演进、可一句话修改、变更走回滚门。
    # 与 async_task_service 的"后台长任务"是两套状态机，不可混用（见 tasks/store.py）。
    TASK_CARDS_DB_PATH = os.getenv("TASK_CARDS_DB_PATH", "./data/task_cards.db")

    # ---- 主动式触达（P3-P2）----
    # 三件套兜底：opt-in + 频控 + 回滚门（generations）。
    # 任何一条主动提醒都是 generations 记录，可被 recall；前端横幅呈现。
    PROACTIVE_ENABLED = os.getenv("PROACTIVE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # 是否要求用户显式开启（opt-in）。默认 true——主动触达必须用户同意。
    PROACTIVE_OPT_IN_REQUIRED = os.getenv("PROACTIVE_OPT_IN_REQUIRED", "true").lower() in ("1", "true", "yes", "on")
    PROACTIVE_FREQ_CAP = int(os.getenv("PROACTIVE_FREQ_CAP", "2"))            # 每用户每日最多推送条数
    PROACTIVE_DEDUP_HOURS = int(os.getenv("PROACTIVE_DEDUP_HOURS", "48"))    # 同一规则不重复触达窗口
    PROACTIVE_EVAL_COOLDOWN_MIN = int(os.getenv("PROACTIVE_EVAL_COOLDOWN_MIN", "30"))  # 评估冷却（免频繁扫库）
    PROACTIVE_NOTIFICATION_TTL_HOURS = int(os.getenv("PROACTIVE_NOTIFICATION_TTL_HOURS", "24"))  # 横幅有效期
    PROACTIVE_DB_PATH = os.getenv("PROACTIVE_DB_PATH", "./data/proactive.db")
    # 行为提醒：仅在当天该小时之后才检查"今天还没有饮食记录"，避免早晨轰炸。
    PROACTIVE_NO_RECORD_HOUR = int(os.getenv("PROACTIVE_NO_RECORD_HOUR", "20"))
    # ---- 周报（docs/213）----
    # 少于该天数只描述已记录部分，不做整周摄入高低判断。
    WEEKLY_REPORT_MIN_RECORDED_DAYS = int(os.getenv("WEEKLY_REPORT_MIN_RECORDED_DAYS", "3"))
    WEEKLY_REPORT_TIMEZONE = os.getenv("WEEKLY_REPORT_TIMEZONE", "Asia/Shanghai")
    # ---- 周报持续服务（P10）----
    # 进程内常驻调度默认关闭：部署侧显式开启后才扫描，避免测试/本地被后台线程打扰。
    WEEKLY_DISPATCH_SCHEDULE_ENABLED = os.getenv(
        "WEEKLY_DISPATCH_SCHEDULE_ENABLED", "false").strip().lower() in (
            "1", "true", "yes", "on")
    WEEKLY_DISPATCH_INTERVAL_SECONDS = int(
        os.getenv("WEEKLY_DISPATCH_INTERVAL_SECONDS", "300"))
    # 单实例租约时长：必须大于一次生成+投递的预期耗时，避免同周被重复认领。
    WEEKLY_DISPATCH_LEASE_SECONDS = int(
        os.getenv("WEEKLY_DISPATCH_LEASE_SECONDS", "120"))
    # 可重试失败的最大尝试次数（含首次）；超过后进死信，不再无限重生成。
    WEEKLY_DISPATCH_MAX_ATTEMPTS = int(
        os.getenv("WEEKLY_DISPATCH_MAX_ATTEMPTS", "3"))
    WEEKLY_DISPATCH_BACKOFF_BASE_SECONDS = int(
        os.getenv("WEEKLY_DISPATCH_BACKOFF_BASE_SECONDS", "60"))
    WEEKLY_DISPATCH_BACKOFF_MAX_SECONDS = int(
        os.getenv("WEEKLY_DISPATCH_BACKOFF_MAX_SECONDS", "3600"))
    # ---- 用户定时提醒（personal.reminder）----
    # 默认关闭：只有隔离/显式配置才启用创建入口与常驻调度。启用后复用周报
    # 同一条调度线程与租约/退避/死信机制，不新建第二套调度器。
    REMINDER_SCHEDULE_ENABLED = os.getenv(
        "REMINDER_SCHEDULE_ENABLED", "false").strip().lower() in (
            "1", "true", "yes", "on")
    # 到点后仍允许触发的迟到窗口：超过即记 missed，不补发过去的时点。
    REMINDER_LATE_WINDOW_SECONDS = int(
        os.getenv("REMINDER_LATE_WINDOW_SECONDS", "300"))
    # 数据源：经内部工具端点（agent/data_tools，P1 工具回拉）取数 ——
    # 原 PROACTIVE_HEALTH_DB 直读文件方式已随 P1 移除。

    # ---- 能力路由（P0：把"该用哪个功能"交给 AI 层）----
    # 自由文本先经三级判定（规则→本地模型→回退 QA），命中能力直接执行。
    # 关闭开关即回到旧行为（纯 QA），便于一键回滚。
    CAPABILITY_DISPATCH_ENABLED = os.getenv("CAPABILITY_DISPATCH_ENABLED", "true").lower() in ("1", "true", "yes", "on")

    # ---- function-calling 试点（WP-06，出厂关闭）----
    # 定位：**只替换"选哪个能力"这一步**，执行仍走 process() 的完整治理链。
    # 关闭时 dispatcher 连分支都不进（不建目录、不发请求），行为与改造前一致。
    # 开启后也只补位：规则与②都已有结论时一律不覆盖（结构性保证"不更差"），
    # 仅当②明确判 none 时才问一次模型；越界工具/低置信/坏 JSON/超时一律回退问答。
    FUNCTION_CALLING_PILOT_ENABLED = os.getenv(
        "FUNCTION_CALLING_PILOT_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    # 单次规划调用的超时（秒）。必须远小于端到端预算，超时即回退规则路由。
    FUNCTION_CALLING_TIMEOUT = float(os.getenv("FUNCTION_CALLING_TIMEOUT", "6"))
    # 置信度下限：低于此值按"无结论"处理，不用模型的模糊判断覆盖规则/问答。
    FUNCTION_CALLING_MIN_CONFIDENCE = float(os.getenv("FUNCTION_CALLING_MIN_CONFIDENCE", "0.6"))
    # 试点模型通道：local（默认，与既有二级判定同源、零额外费用）/ cloud。
    # 只影响一次"选工具"调用，不改变其它链路的模型选择。
    FUNCTION_CALLING_MODE = os.getenv("FUNCTION_CALLING_MODE", "local").strip().lower()

    # ---- 长期记忆（P2：跨会话沉淀"用户是谁"）----
    # 偏好/禁忌/习惯/目标 —— 规则抽取沉着，随 A/C 两条 prompt 路径注入。
    # 记忆 = "用户是谁"（对话沉淀）；飞轮 = "答案好不好"（评审沉淀）。
    # 关闭开关即回到无记忆行为（一键回滚）。
    MEMORY_ENABLED = os.getenv("MEMORY_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # ⚠️ 键名纪律：不能用 MEMORY_DB_PATH —— 那是 v1.0 旧记忆模块
    # （conversation/memory_extract.py，默认 ./data/user_memory.db）的键。
    # 同类设置键在后定义会静默覆盖先定义（2026-10-15 真实踩过：旧模块被
    # 改指到新库文件，两个 schema 混进同一个 db）。新系统必须用独立键。
    LONG_TERM_MEMORY_DB_PATH = os.getenv("LONG_TERM_MEMORY_DB_PATH", "./data/memories.db")
    MEMORY_MAX_INJECT = int(os.getenv("MEMORY_MAX_INJECT", "6"))

    # ---- 记忆 V2.1（划块 + 热冷分层 + 按需检索）----
    # 背景：v1.1 是"全量取最近 N 条按优先级截断"。记忆一多（>20 条/用户），
    # 不相关记忆会抢注意力、prompt 线性变长。V2.1 把记忆按主题划成块，
    # 只对本次问题检索相关块（与 few-shot 的 recall_for_injection 同构）。
    # 关掉即回到 v1.1 全量注入（一键回滚）。
    MEMORY_V2_ENABLED = os.getenv("MEMORY_V2_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # 热层：近 N 天沉淀 / 命中次数 ≥ M 的记忆，无条件全注（最近聊过的和常被用上的优先）
    MEMORY_HOT_DAYS = int(os.getenv("MEMORY_HOT_DAYS", "3"))
    MEMORY_HOT_HITS = int(os.getenv("MEMORY_HOT_HITS", "3"))
    MEMORY_HOT_MAX = int(os.getenv("MEMORY_HOT_MAX", "3"))
    # 冷层：记忆条数超过阈值才启用按需检索（少记忆时全注更准，检索反而可能漏）
    MEMORY_COLD_MIN = int(os.getenv("MEMORY_COLD_MIN", "8"))
    MEMORY_COLD_BLOCKS = int(os.getenv("MEMORY_COLD_BLOCKS", "2"))
    # 冷层预留位置（2026-10-16）：旧算法冷层只剩 1 位且首条必被安全层占走，
    # 导致"按需召回等于白做"。改成冷层先预留，安全/热层瓜分剩下的。
    MEMORY_COLD_RESERVE = int(os.getenv("MEMORY_COLD_RESERVE", "2"))
    # ---- 记忆 V2.2（惰性归并，单用户超阈值才触发）----
    # 背景：V2.1 解决了"注入哪几条"，但记忆本身会随时间越积越多（>20 条/用户）。
    # V2.2 在单用户记忆超过阈值时，把同主题、非安全类的冗余记忆归并成一条摘要，
    # 降低总条数、减轻注入与维护负担。阈值以下完全不触发（零成本、零风险）。
    MEMORY_V2_CONSOLIDATE_THRESHOLD = int(os.getenv("MEMORY_V2_CONSOLIDATE_THRESHOLD", "20"))

    # ---- 记忆 P0 止损开关 ----
    # 背景：对话侧自动抽取/归并在无人工确认时会直接写库，错误推断一旦落库
    # 会污染之后所有回答。两个开关默认关闭：
    # - MEMORY_AUTO_WRITE=False：只抽取候选并写 trace，不落库（零写库）；
    # - MEMORY_AUTO_CONSOLIDATE=False：只做归并 dry-run 统计，不合并/不退休。
    # 打开即恢复旧的自动写入/归并行为（一键回滚）。
    MEMORY_AUTO_WRITE = os.getenv("MEMORY_AUTO_WRITE", "false").lower() in ("1", "true", "yes", "on")
    MEMORY_AUTO_CONSOLIDATE = os.getenv("MEMORY_AUTO_CONSOLIDATE", "false").lower() in ("1", "true", "yes", "on")

    # 回答存档+标号+多分支（07 §5，2026-10-16 接线）：把每轮 user/assistant 两节点
    # 挂进对话树（conversation/turn_store.py）。纯增量写入、失败静默，一键回滚用此开关。
    TURN_ARCHIVE_ENABLED = os.getenv("TURN_ARCHIVE_ENABLED", "true").lower() in ("1", "true", "yes", "on")

    # ---- 数据工具层（P1 工具回拉：AI 按需向 Java 拉数据）----
    # 出站方向（ai_service → backend-health）：只读内部工具端点，X-Internal-Token 保护。
    # 密钥复用出站/入站同一个 AI_INTERNAL_TOKEN（见 INTERNAL_API_TOKEN）。
    BACKEND_BASE_URL = os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8082").rstrip("/")
    DATA_TOOLS_ENABLED = os.getenv("DATA_TOOLS_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    DATA_TOOLS_TIMEOUT = int(os.getenv("DATA_TOOLS_TIMEOUT", "8"))  # 秒
    # 代管关系查询超时（docs/265）：分派前鉴权是**前置门禁**，不是增益数据，
    # 因此超时必须短、且失败一律 fail-closed（查不到就拒绝，绝不退化成放行）。
    RELATION_LOOKUP_TIMEOUT = float(os.getenv("RELATION_LOOKUP_TIMEOUT", "3"))
    # ---- 连接器治理（P0：声明式连接器注册表）----
    # 工具端点收敛到 connectors 包后，读写分级在此统一治理：
    # read 连接器随时可调；write 连接器（AI 帮记饮食/运动等写回类工具，
    # 未来落地）默认拒绝 —— 需本开关 + 调用方显式 confirm=True 双重确认。
    # 当前 6 个内置连接器全部是 read，此开关为写回工具预置的治理闸门。
    CONNECTOR_WRITE_ENABLED = os.getenv("CONNECTOR_WRITE_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    # ---- 档案更正落库（docs/228）----
    # 与 CONNECTOR_WRITE_ENABLED 分开：这里写的不是 AI 新造的业务记录，而是
    # "用户本轮明确说过的话"在当前档案上的生效值（体重/身高/年龄，低风险、
    # 可逆、带来源与轮次留痕）。仅 explicit 陈述会触发，模型推断/单位换算/
    # 默认值一律不写；高风险字段（过敏原/疾病）在服务端白名单直接拒绝。
    # 默认开启：关闭意味着更正只能在本轮生效，下一轮又回到旧值。
    PROFILE_CORRECTION_WRITE_ENABLED = os.getenv(
        "PROFILE_CORRECTION_WRITE_ENABLED", "true").lower() in ("1", "true", "yes", "on")

    # ---- 全自动优化闭环（自进化系统）----
    # LLM 只写 prompts/overrides/*.json（数据，不改代码）；确定性门禁决定留/撤。
    # 2026-11-14 起自动应用通道默认关闭：本开关只是必要条件之一，
    # 还需 EVOLUTION_AUTO_APPLY_ACK=1 + 人工一次性票据，生产环境永久拒绝。
    # 闸门实现见 evolution/gate.py。
    EVOLUTION_ENABLED = os.getenv("EVOLUTION_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    # 每轮最少需要多少条差评才动手（1 条个案不足以改全量模板）
    EVOLUTION_MIN_BAD = int(os.getenv("EVOLUTION_MIN_BAD", "2"))
    EVOLUTION_DB_PATH = os.getenv("EVOLUTION_DB_PATH", "./data/evolution.db")
    # 是否允许用本地弱模型做优化。**默认 false**：实测 qwen2.5-7b 会把差评样例里的
    # 具体问题硬写进系统模板（语义过拟合），而占位符校验与测试都发现不了。
    # 云端不可用时宁可跳过本轮（fail-closed），也不让弱模型改生产提示词。
    EVOLUTION_ALLOW_LOCAL_MODEL = os.getenv("EVOLUTION_ALLOW_LOCAL_MODEL", "false").lower() in ("1", "true", "yes", "on")

    # ---- 知识检索：轻量重排权重 ----
    # 交叉编码重排（bge-reranker）模型缺失时，用"查询二元组覆盖率 + RRF"做确定性重排，
    # 压掉字面噪声（"咸菜" vs "剩菜"）。0 = 关闭，回到纯 RRF 顺序。
    # 默认值由 scripts/eval_retrieval.py 扫参得出。
    KB_LEXICAL_RERANK_WEIGHT = float(os.getenv("KB_LEXICAL_RERANK_WEIGHT", "0.35"))
    # 是否允许用本地弱模型做优化。**默认 false**：实测 qwen2.5-7b 会把差评样例里的
    # 具体问题硬写进系统模板（语义过拟合），而占位符校验与测试都发现不了。
    # 云端不可用时宁可跳过本轮（fail-closed），也不让弱模型改生产提示词。
    EVOLUTION_ALLOW_LOCAL_MODEL = os.getenv("EVOLUTION_ALLOW_LOCAL_MODEL", "false").lower() in ("1", "true", "yes", "on")

    # ---- 数据飞轮 ----
    # 三级产出：一级 few-shot 注入 / 二级偏好数据 / 三级微调。
    # 一级不需要训练也不需要 GPU，明天就能见效，所以默认只开一级。
    FLYWHEEL_ENABLED = os.getenv("FLYWHEEL_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # 样本库路径。**独立于 traces / feedback** —— 那两张表刻意不存问答正文
    #（隐私前置条件），飞轮要用的文本必须有自己的存储与留存策略。
    FLYWHEEL_DB_PATH = os.getenv("FLYWHEEL_DB_PATH", "./data/flywheel.db")
    # 是否把问答原文存入样本库。默认 **false**：存原文会扩大敏感数据的落库面，
    # 必须由部署方显式确认后才开（开了才能建 few-shot 库）。
    FLYWHEEL_STORE_ANSWERS = os.getenv(
        "FLYWHEEL_STORE_ANSWERS", "false").lower() in ("1", "true", "yes", "on")
    # 样本留存天数（与 trace 留存同源策略）
    # 相似度后端：bge（真实向量，需 sentence_transformers + 模型）/
    # ngram（字符 n-gram 余弦，零依赖，确定性，用于离线与降级）
    FLYWHEEL_SIM_BACKEND = os.getenv("FLYWHEEL_SIM_BACKEND", "bge").strip().lower()
    # few-shot 注入：最多注入几条、相似度门槛（**仅对 bge 后端生效** ——
    # 两个后端分数量纲不同，阈值不能混用，见 flywheel/similarity.py）
    FLYWHEEL_FEWSHOT_TOPK = int(os.getenv("FLYWHEEL_FEWSHOT_TOPK", "2"))
    FLYWHEEL_FEWSHOT_MIN_DIRECT_SIM = float(os.getenv("FLYWHEEL_FEWSHOT_MIN_DIRECT_SIM", "0.72"))

    # ---- 隐私脱敏 ----
    PII_REDACTION_ENABLED = os.getenv("PII_REDACTION_ENABLED", "true").lower() in ("1", "true", "yes", "on")

    # ---- Prompt 版本化与灰度 ----
    # 覆盖目录：允许不重新发版就替换某个模板（放 JSON 文件即可），也是回滚手段。
    PROMPT_OVERRIDES_DIR = os.getenv("PROMPT_OVERRIDES_DIR", "./prompts/overrides")
    # 灰度配置（JSON）：{"qa": {"cloud": {"version": "v2", "percent": 10}}}
    # percent 表示按 user_id 哈希落进该比例的流量使用指定版本；留空则全部走当前版本。
    PROMPT_CANARY_JSON = os.getenv("PROMPT_CANARY_JSON", "")

    # ---- 环境配置 ----
    ENV_MODE = os.getenv("ENV_MODE", "dev")  # dev / demo / prod

    # ---- 知识库自增长配置（mode_router 的 C 方案结果自动入库） ----
    KB_AUTO_INGEST_C_RESULTS = os.getenv("KB_AUTO_INGEST_C_RESULTS", "true").lower() in ("1", "true", "yes", "on")
    KB_DUP_SIMILARITY_THRESHOLD = float(os.getenv("KB_DUP_SIMILARITY_THRESHOLD", "0.45"))

    # ---- 知识库去重配置（四层漏斗） ----
    KB_DEDUP_HIGH_THRESHOLD = float(os.getenv("KB_DEDUP_HIGH_THRESHOLD", "0.75"))       # 高相似→云端合并
    KB_DEDUP_MEDIUM_THRESHOLD = float(os.getenv("KB_DEDUP_MEDIUM_THRESHOLD", "0.50"))   # 中相似→标记变体
    KB_DEDUP_TOP_K_CANDIDATES = int(os.getenv("KB_DEDUP_TOP_K_CANDIDATES", "5"))         # 候选集大小

    # ---- 知识库双层智能聚类配置（kb_cluster.py） ----
    KB_CLUSTER_ENABLED = os.getenv("KB_CLUSTER_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    KB_CLUSTER_HIGH_THRESHOLD = float(os.getenv("KB_CLUSTER_HIGH_THRESHOLD", "0.70"))   # BGE 高相似→直接归簇
    KB_CLUSTER_LOW_THRESHOLD = float(os.getenv("KB_CLUSTER_LOW_THRESHOLD", "0.40"))     # BGE 低相似→直接无关

    # ---- 文献智能合并配置（literature_merge.py） ----
    KB_MERGE_ENABLED = os.getenv("KB_MERGE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    KB_MERGE_TARGET_WORDS = int(os.getenv("KB_MERGE_TARGET_WORDS", "500"))              # 复合卡片目标字数

    # ---- 学术争议识别配置（dispute_detect.py） ----
    KB_DISPUTE_ENABLED = os.getenv("KB_DISPUTE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    KB_DISPUTE_MIN_CARDS = int(os.getenv("KB_DISPUTE_MIN_CARDS", "2"))                  # 至少卡片数才判争议

    # ---- 知识库内容长度配置 ----
    KB_CONTENT_MAX_LENGTH = int(os.getenv("KB_CONTENT_MAX_LENGTH", "500"))   # 单篇内容上限（字）
    KB_CONTENT_DISPLAY_LENGTH = int(os.getenv("KB_CONTENT_DISPLAY_LENGTH", "200"))  # 精简展示版长度

    # ---- 上下文预算（context/budget.py）----
    # 注入 prompt 的知识库上下文长度上限（字符）。改造前该上限散落为
    # [:800] / [:600] / [:300] 三个魔数且格式不一，现统一由本配置控制。
    # 超预算时截到句子边界并留痕，不做静默硬截。
    KB_CONTEXT_BUDGET_CHARS = int(os.getenv("KB_CONTEXT_BUDGET_CHARS", "1200"))

    # ---- 双层存储配置 ----
    KB_DUAL_LAYER_STORAGE = os.getenv("KB_DUAL_LAYER_STORAGE", "true").lower() in ("1", "true", "yes", "on")

    # ---- 冷数据清理（比赛阶段默认关闭） ----
    KB_AUTO_COLD_CLEANUP = os.getenv("KB_AUTO_COLD_CLEANUP", "false").lower() in ("1", "true", "yes", "on")

    # ---- 本地大模型相关性校验 ----
    KB_LOCAL_RELEVANCE_CHECK = os.getenv("KB_LOCAL_RELEVANCE_CHECK", "true").lower() in ("1", "true", "yes", "on")

    # ---- RAG 动态 top_k 检索（阈值按实际相似度分布校准，可配置）----
    # 分段策略：≥ HIGH 取 RAG_TOPK_HIGH_COUNT 条；[LOW, HIGH) 取 RAG_TOPK_LOW_COUNT 条；更低按 default_top_k
    RAG_DYNAMIC_TOPK_ENABLED = os.getenv("RAG_DYNAMIC_TOPK_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    RAG_TOPK_HIGH_THRESHOLD = float(os.getenv("RAG_TOPK_HIGH_THRESHOLD", "0.70"))   # 高相似度阈值
    RAG_TOPK_LOW_THRESHOLD = float(os.getenv("RAG_TOPK_LOW_THRESHOLD", "0.45"))     # 低相似度阈值
    RAG_TOPK_HIGH_COUNT = int(os.getenv("RAG_TOPK_HIGH_COUNT", "5"))                # 高相似段取条数
    RAG_TOPK_LOW_COUNT = int(os.getenv("RAG_TOPK_LOW_COUNT", "3"))                  # 中相似段取条数
    RAG_TOPK_CANDIDATE_MULTIPLIER = int(os.getenv("RAG_TOPK_CANDIDATE_MULTIPLIER", "2"))  # 候选集倍数

    # ---- 本地 reranker 重排序（bge-reranker 交叉编码精排） ----
    # Candidate selection trial: no live activation by default.
    EVIDENCE_SELECTION_ENABLED = os.getenv("EVIDENCE_SELECTION_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    RERANKER_ENABLED = os.getenv("RERANKER_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    RERANKER_MODEL_PATH = os.getenv("RERANKER_MODEL_PATH", "./models/bge-reranker-base")
    RERANKER_CANDIDATE_MULTIPLIER = int(os.getenv("RERANKER_CANDIDATE_MULTIPLIER", "3"))  # 候选集 = top_k × 倍数
    # CrossEncoder 运行设备。空=sentence_transformers 自动选择（有 GPU 上 GPU）。
    # 显存被 Ollama 占满时 GPU 推理会原生 SIGSEGV（except 捕不住），
    # 可设 "cpu" 绕开（慢 ~13s/次）。默认保持自动：配合 OLLAMA_KEEP_ALIVE=0
    # 让 Ollama 推理后即卸载，通常无需手动切 CPU。
    RERANKER_DEVICE = os.getenv("RERANKER_DEVICE", "").strip()

    # ---- 模板召回 ----
    # 阈值**按实测分布定**（cosine space 修复后的数据）：
    #   相关查询（同义/近义变体）：0.626 ~ 0.740
    #   不相关查询（天气/数学/泛任务）：0.435 ~ 0.520
    # 取 0.55：落在不相关上沿 0.52 与相关下沿 0.63 之间，两侧留余量。
    #
    # ⚠️ 历史教训（本阈值改过三次，每次都是"没实测"）：
    #   ① 原值 0.40 —— 在 L2/cosine 语义错配下偏低，同义变体大量漏召；
    #   ② 改 0.25 —— 那是按 1-L2 错误值定的，cosine 修复后会过低，
    #      把"今天天气怎么样"（0.435）也召回来；
    #   ③ 现按 cosine 实测分布定为 0.55。
    # 根上的教训：**语义修复后所有下游阈值都要重新校**，否则只是
    # 把错误从一处搬到另一处。
    TEMPLATE_MIN_SIMILARITY = float(os.getenv("TEMPLATE_MIN_SIMILARITY", "0.55"))
    TEMPLATE_MATCH_SKIP_LLM_THRESHOLD = float(os.getenv("TEMPLATE_MATCH_SKIP_LLM_THRESHOLD", "0.95"))  # 极高匹配直接返回模板，跳过 LLM 改写

    # ---- 权威文献数据源配置 ----
    TRIP_DATABASE_API_KEY = os.getenv("TRIP_DATABASE_API_KEY", "")  # Trip Database 公开API Key（可选，无Key时跳过该源）
    PUBMED_EUTILS_EMAIL = os.getenv("PUBMED_EUTILS_EMAIL", "")      # NCBI E-utilities 要求提供邮箱（可选）

    # ---- 校验组件配置（事实校验/数值检查/安全拦截） ----
    VALIDATOR_ENABLED = os.getenv("VALIDATOR_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    VALIDATOR_BLOCK_SAFETY = os.getenv("VALIDATOR_BLOCK_SAFETY", "true").lower() in ("1", "true", "yes", "on")  # 安全风险BLOCK时替换响应

    # ---- 护栏 B 层：话题型命中的语义复核（本地小模型） ----
    # **出厂默认关闭**，且这不是保守而是纪律：整套设计成立的前提是
    # 「本地模型真能区分推荐/劝阻/科普」，该前提必须先用
    # `python -m eval.guard_semantic_check --judge llm` 量出混淆矩阵，
    # 达到门槛（recommend 召回 ≥95%、放行精度 ≥90%、总准确率 ≥85%）才可打开。
    # 未验证就打开，等于用延迟 + 新失败模式换一个不比正则更准的判定器。
    GUARD_SEMANTIC_REVIEW_ENABLED = os.getenv(
        "GUARD_SEMANTIC_REVIEW_ENABLED", "false").lower() in ("1", "true", "yes", "on")
    # 语义复核**单次**调用超时（秒）。实际取值还会被 deadline 剩余预算钳制。
    #
    # 从 3s 放宽到 10s 的依据：实测本地 7B 热态 1.6~3.4s、冷加载 78s。
    # 原值 3s 落在热态延迟的上沿、低于冷启动一个数量级，
    # 意味着"有时能过、有时莫名超时" —— 这正是最难排查的一类间歇失效。
    # 验证阶段取宽，先确认判定本身正确；确认之后再回来收紧。
    GUARD_SEMANTIC_TIMEOUT = float(os.getenv("GUARD_SEMANTIC_TIMEOUT", "10"))
    # 语义复核的判定模型来源：local（默认，走本地 Ollama 7B，护栏必须在
    # 云端不可用时也能工作）/ cloud（走云端 DeepSeek，判定质量显著更高，
    # 实测见 eval/reports/guard_semantic_threshold.md）。
    # 注意：云端判定每次多烧一次 API 调用，生产环境默认仍走 local；
    # 仅在"本地判定质量卡住护栏阈值"的场景（如标注集准确率上不去）打开 cloud。
    GUARD_SEMANTIC_MODE = os.getenv("GUARD_SEMANTIC_MODE", "local")
    # 同一段文本跑几遍再聚合。大模型判定是采样过程，单次方差会直接变成
    # 护栏的方差（一条红线这遍拦、下遍不拦）。3 是最小的可用点数：
    # 2 票平票只能倒向保守、等于没投。
    GUARD_SEMANTIC_VOTES = int(os.getenv("GUARD_SEMANTIC_VOTES", "3"))
    # 多遍结论的聚合规则：any_recommend（任一票推荐即拦，默认、最保守）
    # / majority（过半）/ unanimous（全票）。三条规则的取舍见
    # guardrails/semantic_review.py 的 AGGREGATIONS 注释。
    GUARD_SEMANTIC_AGGREGATION = os.getenv(
        "GUARD_SEMANTIC_AGGREGATION", "any_recommend").strip().lower()
    # 跨轮打乱的基准种子。打乱让"重复采样"真的拿到不同输入（同一 prompt
    # 连发 N 遍基本得到同一个答案，压不出方差）；固定种子保证结果可复现。
    GUARD_SEMANTIC_SHUFFLE_SEED = int(os.getenv("GUARD_SEMANTIC_SHUFFLE_SEED", "20261013"))
    # 一"批"包含几条。批是**迭代与打乱的边界**（一批全发完才发下一批，
    # 全部批发完才进下一轮），不是"一个 prompt 塞几句" —— 默认一次只发一句。
    GUARD_SEMANTIC_GROUP_SIZE = int(os.getenv("GUARD_SEMANTIC_GROUP_SIZE", "3"))
    # 仅当开启 batch 模式（把多条塞进一个 prompt）时的容量上限。
    # 实测 10 条一个 prompt 时 7B 会漏编号 → 整批一起判不了，故默认关闭。
    GUARD_SEMANTIC_BATCH = os.getenv(
        "GUARD_SEMANTIC_BATCH", "false").lower() in ("1", "true", "yes", "on")
    GUARD_SEMANTIC_MAX_BATCH_ITEMS = int(os.getenv("GUARD_SEMANTIC_MAX_BATCH_ITEMS", "4"))
    # 窗口半径：命中句前后各取几句（±2 → 共 3~5 句）。

    @property
    def is_prod(self) -> bool:
        return self.ENV_MODE == "prod"

    @property
    def is_demo(self) -> bool:
        return self.ENV_MODE == "demo"

    @property
    def model_stub_enabled(self) -> bool:
        """是否有任何模型替身开关被打开。"""
        keys = ("MODEL_STUB", "MODEL_STUB_CHAT")
        for k in keys:
            v = os.getenv(k, "").strip().lower()
            if v in ("1", "true", "yes", "on"):
                return True
        return False

    def validate_model_stub_config(self) -> None:
        """启动自检：**生产环境发现替身开关就拒绝启动**。

        替身会返回固定文本、完全不调模型。如果生产误开，用户会拿到假回答，
        而且没有任何报错 —— 这类"静默降级到假数据"比直接崩溃危险得多。
        所以宁可在启动时炸掉。
        """
        if self.is_prod and self.model_stub_enabled:
            raise RuntimeError(
                "ENV_MODE=prod 不允许开启模型替身（MODEL_STUB / MODEL_STUB_CHAT）。\n"
                "替身返回固定文本、不调用真实模型；生产开启会让用户拿到假回答。\n"
                "请清除这些环境变量后重启。")

    def validate_prod_config(self) -> None:
        """生产启动自检：ENV_MODE=prod 时，危险开关必须为关。

        与 validate_model_stub_config 同一定位：这些开关在开发环境有用，
        但带上生产会把"训练/演示行为"当成默认行为，且大多**不会报错**：
        - CONNECTOR_WRITE_ENABLED=true：AI 可绕过人工确认直接写业务库；
        - FLYWHEEL_STORE_ANSWERS=true：把健康问答原文落进样本库，扩大敏感数据面。

        只检查"是否为开"，不改变开关语义；开发/演示环境完全不受影响。
        """
        if not self.is_prod:
            return
        problems = []
        if self.CONNECTOR_WRITE_ENABLED:
            problems.append(
                "CONNECTOR_WRITE_ENABLED=true（生产不允许 AI 直接写回业务库）")
        if self.FLYWHEEL_STORE_ANSWERS:
            problems.append(
                "FLYWHEEL_STORE_ANSWERS=true（生产不允许默认落问答原文）")
        if problems:
            raise RuntimeError(
                "ENV_MODE=prod 启动自检未通过：\n- " + "\n- ".join(problems)
                + "\n请在 .env/部署环境中显式设为 false 后重启。")

    @property
    def require_internal_token(self) -> bool:
        """是否强制校验内部调用令牌。

        优先级：显式开关 AI_REQUIRE_INTERNAL_TOKEN > 环境判定。
        生产环境强制开启；开发/演示环境默认关闭，避免阻断本地联调。
        """
        explicit = os.getenv("AI_REQUIRE_INTERNAL_TOKEN", "").strip().lower()
        if explicit in ("1", "true", "yes", "on"):
            return True
        if explicit in ("0", "false", "no", "off"):
            return False
        return self.is_prod

    @property
    def cache_ttl(self) -> int:
        """环境感知的缓存 TTL"""
        if self.is_demo:
            return 86400  # 演示环境 24h
        return 3600  # 开发环境 1h


settings = Settings()