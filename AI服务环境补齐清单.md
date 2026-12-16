# AI 服务环境补齐清单（只读核对版）

> 核对对象：主仓 `NutriPro`，当前分支 `trae/agent-78b2859e63664ba1`。
> 核对方式：仅读取 `ai_service/` 代码、配置、依赖与本地数据；**未安装、未下载、未创建 `.env`、未修改任何代码**。
> 所有结论均标注对应文件与行号，便于逐条复核。

---

## 0. 结论先行

| 事项 | 实测结论 |
|---|---|
| 最小可启动条件 | Python 3.10/3.11 虚拟环境 + 10 个锁定包（含 CPU 版 torch）+ `bge-base-zh-v1.5` 权重 + 可写的 `ai_service/data/` + `.env`（至少含 `DEEPSEEK_API_KEY`） |
| 缺 BGE 权重 | **不是运行时降级，而是导入期直接崩溃**：`vector/embedder.py` 在模块导入时即实例化模型（第 31 行），`vector/retriever.py` 同样在导入时实例化（第 692 行），且 `main.py` 第 224 行导入 routers 时就会触发整条链 |
| 缺 `DEEPSEEK_API_KEY` | 服务可启动，`/health` 正常；`/api/v1/chat` 降级为 `local_fallback` 并带“AI 服务认证失败”前缀；流式接口返回异常文本 |
| 向量库现状 | `ai_service/knowledge/chroma_db_storage/` **仓库中不存在**（被 `.gitignore` 第 48 行排除），首次启动会自动建空库 |
| 能否重建 | 1433 张模板卡可从 `data/templates.db` 重建（需一次性写入授权，无需改代码）；原始 PDF 权威知识库**无法从仓库重建**（源文件不在仓库） |
| Python 版本 | 本机为 3.13.5；`Dockerfile` 用 `python:3.10-slim`。建议用 3.10/3.11 建 venv，降低锁定包无 cp313 轮子的风险 |

---

## 1. 环境变量清单

加载方式：`config/settings.py` 第 2–4 行 `load_dotenv()`，默认从**当前工作目录向上**查找 `.env`。因此必须 `cd ai_service` 后再启动，否则相对路径与 `.env` 都会找错。

### 1.1 必须/建议配置

| 变量 | 必需性 | 用途 | 模板值 / 代码默认值 | 机密 | 缺省或错误配置时的行为 | 出处 |
|---|---|---|---|---|---|---|
| `DEEPSEEK_API_KEY` | **必须**（云端主链路） | DeepSeek 鉴权 | 模板 `your-deepseek-api-key`；代码默认 `""` | **是** | 启动不受影响；首次云端调用抛 `ValueError: DEEPSEEK_API_KEY is not configured`，被 orchestrator 捕获后走本地兜底，回答前缀“AI 服务认证失败，已切换至本地知识库回答” | `config/settings.py:9`、`llm/router.py:191-197`、`agent/orchestrator.py:549-564` |
| `DEEPSEEK_API_BASE` | 建议 | 云端 API 地址 | 两者均 `https://api.deepseek.com/v1` | 否 | 缺失用默认值 | `settings.py:10` |
| `DEEPSEEK_MODEL` | 建议 | 云端模型名 | 模板 `deepseek-v4-flash`；**代码默认 `deepseek-chat`** | 否 | 不写 `.env` 时用 `deepseek-chat`；照抄模板则用 `deepseek-v4-flash`（**两处默认值不一致，需显式确认**） | `settings.py:11`、`.env.template:10` |
| `RESPONSES_API_ENABLED` | 建议显式设置 | 是否走 DeepSeek Responses API | 模板 `true`；**代码默认 `false`** | 否 | 照抄模板会开启，但仅 `deepseek-v4-flash` 支持；模型不支持时云端调用失败并降级。**建议先显式设 `false`** | `settings.py:22`、`.env.template:13` |
| `RESPONSES_API_BASE` | 可选 | Responses API 地址 | `https://api.deepseek.com` | 否 | 用默认 | `settings.py:23` |
| `RESPONSES_MODEL` | 可选 | Responses 模型 | `deepseek-v4-flash` | 否 | 用默认 | `settings.py:24` |
| `LLM_MODE` | 建议 | `cloud` / `local` | 两者均 `cloud` | 否 | 缺失=cloud；设 `local` 则必须有 Ollama，否则所有 LLM 调用失败并兜底 | `settings.py:12`、`.env.template:18` |
| `OLLAMA_MODEL` | 仅 local 需要 | 本地模型名 | 模板 `qwen2.5-7b-local:latest`；代码默认 `qwen2.5-7b-local` | 否 | cloud 模式下不生效；local 模式下模型不存在则调用失败 | `settings.py:29`、`.env.template:21` |
| `OLLAMA_BASE_URL` | 可选 | Ollama 地址 | `http://localhost:11434`（模板未列，settings 有） | 否 | 用默认 | `settings.py:28` |
| `EMBEDDING_MODEL_NAME` | **必须** | BGE 权重目录 | `./models/bge-base-zh-v1.5` | 否 | **目录缺失时进程起不来**（`local_files_only=True`，不会联网下载），报 `OSError/HFValidationError` 类错误 | `settings.py:39`、`vector/embedder.py:14-18` |
| `EMBEDDING_DIM` | 无需配置 | 向量维度 | 模板写 `768`，但**代码硬编码 `768`，不读该变量** | 否 | 配了也不生效；换模型会维度不匹配 | `settings.py:40` |
| `CHROMA_DB_PATH` | 建议 | Chroma 持久化目录 | `./knowledge/chroma_db_storage` | 否 | 目录不存在会自动创建；目录不可写则启动失败 | `settings.py:43`、`vector/retriever.py:68-71` |
| `DATA_DIR` | 建议 | SQLite 数据目录 | `./data` | 否 | 缺失/不可写会在导入期失败（`llm/router.py:707` 单例在导入时初始化 TokenTracker 并建库） | `settings.py:44`、`llm/router.py:47-98` |
| `AI_SERVICE_PORT` | 可选 | 服务端口 | `8002` | 否 | 用默认 | `settings.py:51`、`.env.template:37` |

### 1.2 可选调优项（不配即可用）

| 变量 | 默认值 | 作用 |
|---|---|---|
| `LLM_TIMEOUT` | `30` | 云端单次超时（秒） |
| `LLM_TIMEOUT_HIGH_PERF` | `45` | 高性能模式放宽超时 |
| `LLM_MAX_TOKENS` | `8192` | 输出上限 |
| `MAX_LLM_CONCURRENCY` | `5` | 并发上限 |
| `LLM_DAILY_TOKEN_LIMIT` | `1000000` | 每日 token 阈值，超过抛限流异常 |
| `RERANKER_ENABLED` | `true` | 是否启用本地精排 |
| `RERANKER_MODEL_PATH` | `./models/bge-reranker-base` | 精排模型目录 |
| `TRIP_DATABASE_API_KEY` | `""` | **机密**；文献源可选，不配则跳过 Trip Database |
| `PUBMED_EUTILS_EMAIL` | `""` | 可选；NCBI 建议提供联系邮箱 |
| `ENV_MODE` | `dev` | `dev/demo/prod`，影响缓存 TTL |
| `KB_*` / `RAG_*` / `TEMPLATE_*` / `VALIDATOR_*` | 见 `settings.py:56-117` | 去重、聚类、动态 top_k、校验开关等，默认值可直接用 |

### 1.3 模板中存在但代码未使用的项

- `QWEN_API_KEY` / `QWEN_API_BASE` / `QWEN_VL_MODEL`：`.env.template:23-26` 为注释项，全仓 `grep QWEN` **0 处代码引用**，可不配。
- 爬虫用的 `USDA_API_KEY`（`crawler/food_crawler.py:102`）不在模板中，且不属于服务启动/对话链路。

### 1.4 机密项汇总

以下只放 `.env` 或环境变量，**禁止写入代码或提交**：`DEEPSEEK_API_KEY`、`TRIP_DATABASE_API_KEY`、`QWEN_API_KEY`（若启用）、`USDA_API_KEY`（若跑爬虫）。

---

## 2. 模型与数据文件

### 2.1 权重模型

| 项目 | 内容 |
|---|---|
| 模型 | `BAAI/bge-base-zh-v1.5`，768 维，中文检索指令前缀已在代码中内置（`vector/embedder.py:23`） |
| 目标目录 | `ai_service/models/bge-base-zh-v1.5/`（相对 `ai_service` 运行时 CWD） |
| 关键文件 | `config.json`、`model.safetensors`（或 `pytorch_model.bin`）、`tokenizer.json`、`tokenizer_config.json`、`vocab.txt` |
| 体积 | 推理必需的 fp32 权重约 **0.4GB**；README 标注完整仓库约 **1.4GB**（含多格式文件） |
| 必需性 | **必需**。缺失则 `python main.py` 在导入阶段直接失败 |
| 来源 | README `README.md:66-90` 给出 HF 官方 / `hf-mirror.com` / `huggingface-cli` 三种方式 |

| 项目 | 内容 |
|---|---|
| 模型 | `BAAI/bge-reranker-base`（交叉编码精排） |
| 目标目录 | `ai_service/models/bge-reranker-base/` |
| 体积 | 约 **1.1GB**（fp32） |
| 必需性 | **可选**。缺失自动降级为原排序，不影响启动 |
| 注意 | `vector/reranker.py:30-33` 的就绪判断**只认 `pytorch_model.bin`**；若只放了 `model.safetensors`，会被静默判定为不可用 |

### 2.2 ChromaDB 持久化目录

- 路径：`ai_service/knowledge/chroma_db_storage/`
- 仓库现状：**不存在**（`.gitignore:48` 排除）。`README.md:166` 写“已包含在仓库中，无需重建”，**与仓库实际不符**，以代码与目录为准。
- 集合：`kb_food`、`kb_guide`、`kb_crowd`、`kb_literature`、`kb_templates`，另有只读旧集合 `health_knowledge`（`vector/retriever.py:29-37`）。
- 空库启动时：`main.py:71` 调 `ensure_initial_data()`，在 `count()==0` 时写入 **30 条内置基础健康知识**（`vector/retriever.py:557-689`）。

### 2.3 仓库内已有数据（实测）

| 文件 | 大小 | 行数 | 说明 |
|---|---|---|---|
| `ai_service/data/templates.db` | 6.7MB | 1433 | `ai_templates` 表；分 `diet_plan 356 / exercise 354 / food_recommend 356 / qa 367`，正文合计约 196 万字符；**已被 git 跟踪** |
| `ai_service/data/conversations.db` | 1.35MB | 1137 | 会话历史 |
| `ai_service/data/token_usage.db` | 12KB | — | Token 用量 |
| `ai_service/data/user_memory.db` | 8KB | — | 用户记忆 |
| `ai_service/data/cache.db` | 61KB | 0 | 空缓存表 |
| `ai_service/data/food.db` | **0 字节** | — | 空文件，不含食物数据 |

### 2.4 重建向量库的输入、可行性与代价

| 数据部分 | 可用输入 | 可行性 | 代价 |
|---|---|---|---|
| 30 条基础健康知识 | 代码内置（`retriever.py:561-682`） | **自动**，首次启动即写入 | 可忽略 |
| 1433 张 AI 模板卡 | `data/templates.db`（`ai_templates`，含 `template_type=ai_template`） | **可行**，但仓库**没有反向导入脚本**（`services/template_store.py:166-208` 的 `reconcile` 只做 Chroma→SQLite 单向上补）。需一次性内联脚本：读表 → `retriever.add(...)`，会自动路由到 `kb_templates` 并回写 SQLite（幂等） | 约 196 万字符嵌入；CPU 上粗估 **5–15 分钟**；向量+索引约 **20–50MB** |
| 原始 PDF 权威知识库（约 662 个片段） | **无**。`knowledge/knowledge_base.md` 只是统计摘要，不是可入库全文；原始 PDF/文本目录被 `.gitignore:49-50` 排除 | **不可行**（仓库内无源文件）。只能从原始资料重新导入，或接受缺失 | 取决于外部资料获取与解析，无法从本仓估算 |

**操作顺序注意**：`ensure_initial_data()` 以 `count()==0` 为前提。若先灌 1433 张模板卡，30 条基础知识将**不会**被自动写入。正确顺序：先空库启动一次完成种子写入，再灌模板卡。

---

## 3. 安装范围

### 3.1 锁定依赖（`requirements.lock`）

| 包 | 锁定版本 | 启动必需 | 用途 |
|---|---|---|---|
| fastapi | 0.141.1 | 是 | Web 框架 |
| uvicorn | 0.52.1 | 是 | ASGI 服务器 |
| openai | 2.53.0 | 是 | DeepSeek 客户端 |
| chromadb | 1.5.9 | **是** | 向量库；`vector/retriever.py:1` 导入期即用 |
| sentence-transformers | 5.7.0 | **是** | BGE / reranker；`vector/embedder.py:8` 导入期即用 |
| torch | 2.13.0 | **是** | ST 后端 |
| pydantic | 2.13.4 | 是 | FastAPI 模型 |
| loguru | 0.7.3 | 建议 | 结构化日志；缺失时 `utils/log_config.py:16-18` 降级 stdlib |
| python-dotenv | 1.2.2 | 是 | 读取 `.env` |
| markdown | 3.3.6 | 否 | **全仓无 import**，可保留以对齐锁文件，最小启动可省 |

### 3.2 代码实际使用但锁文件未声明的包

| 包 | 使用情况 | 是否影响最小启动 |
|---|---|---|
| `requests` | 21 处直接 `import`（如 `llm/router.py:15`） | 实际由 chromadb / openai 传递依赖带入的概率高，但**未显式声明**，建议显式安装 |
| `numpy` | 3 处（`vector/retriever.py:10`） | 随 torch/chromadb 安装 |
| `beautifulsoup4` | 延迟导入，仅 `/api/v1/knowledge/acquire`（`routers/knowledge.py:469`）与 `/api/v1/agent/fact-check`（`routers/agent.py:245`） | 不影响启动与聊天，只影响这两个端点 |
| `PyPDF2` | 仅 `scripts/` 下 PDF 导入脚本 | 不影响服务运行 |

### 3.3 torch：必须用 CPU 版

默认从 PyPI 安装 `torch` 在 Linux 会拉 CUDA 依赖（数 GB）。CPU 版安装方式：

```bash
# 先装 CPU 轮子（版本与锁文件一致）
python -m pip install "torch==2.13.0" --index-url https://download.pytorch.org/whl/cpu
# 再装其余锁定依赖（已满足的 torch 不会重复安装）
python -m pip install -r requirements.lock
```

- CPU 轮子下载约 **180–250MB**，安装后约 **0.8–1.0GB**。
- `requirements.txt` 的 `torch>=2.0.0` 不带 CPU 约束，**不要**直接用它装 torch。

### 3.4 预计磁盘占用

| 项 | 估算 |
|---|---|
| venv（CPU torch + ST + chromadb 全栈） | 约 1.3–1.8GB |
| BGE 嵌入模型 | 0.4GB（完整仓库约 1.4GB） |
| BGE reranker（可选） | 约 1.1GB |
| ChromaDB（30 + 1433 条） | 约 20–50MB |
| **合计** | **约 1.8GB（不装 reranker）/ 约 3GB（装 reranker）** |

当前 `/workspace` 可用空间约 1.4TB，空间不是阻塞项。

### 3.5 版本风险

本机 Python **3.13.5**，而 `Dockerfile:7` 使用 `python:3.10-slim`、README 要求 3.10+。锁文件在 3.13 下能否全部找到轮子无法离线验证（尤其 chromadb 1.5.9 的依赖链、torch 2.13.0 的 cp313 轮子）。**建议新建 3.10 或 3.11 venv**；若坚持 3.13，需接受个别包源码编译失败的可能。

---

## 4. 启动与冒烟验证

### 4.1 启动前置

1. `ai_service/models/bge-base-zh-v1.5/` 文件齐全；
2. `ai_service/data/` 可写；
3. `.env` 已按第 1 节填写（至少 `DEEPSEEK_API_KEY`；建议显式 `RESPONSES_API_ENABLED=false`）；
4. 工作目录必须是 `ai_service`（相对路径 `./models`、`./knowledge`、`./data` 均以此为准）。

```bash
cd ai_service
python main.py
```

成功标志：日志出现 `AICore v2 启动完成`（`main.py:102`），端口 `8002` 监听。

### 4.2 冒烟端点（AI 服务自身无鉴权中间件，可直接调用）

| 方法/路径 | 验证内容 | 期望 |
|---|---|---|
| `GET /health` | 进程、编排器、Agent 注册 | `{"status":"ok","version":"2.0.0","agents_available":[...],"stats":{...}}`，agents 应含 `judge/voice/nutrition/food_audit/diet/weekly/article/reflect/reflect_health/food_recommend/exercise/nlu_parse` |
| `GET /api/v1/knowledge/stats` | 向量库是否就绪 | `data.total_docs >= 30`（完成种子后） |
| `POST /api/v1/retrieve` | 检索链路 | body `{"query":"成人蛋白质推荐摄入量","top_k":3}`，`results` 非空 |
| `POST /api/v1/chat` | LLM 主链路 | body `{"message":"每天应该喝多少水？"}`，`success=true` 且 `data.provider="deepseek"`；缺 key 时为 `local_fallback` |
| `POST /api/v1/chat/stream` | SSE 流式 | 依次收到 `thinking` / `delta` / `done` 事件 |
| `GET /docs` | OpenAPI 文档 | 正常渲染 |

```bash
curl -s http://localhost:8002/health
curl -s -X POST http://localhost:8002/api/v1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"每天应该喝多少水？"}'
curl -s http://localhost:8002/api/v1/knowledge/stats
```

### 4.3 前置/可选服务

| 服务 | 是否阻塞 AI 启动 | 说明 |
|---|---|---|
| 后端 8082 | 否 | 仅影响端到端联调；后端通过 `AI_SERVICE_URL`（默认 `http://localhost:8002`）调用 AI，见 `backend-health/src/main/resources/application.yml:39-40` |
| Ollama | 否（cloud 模式） | `LLM_MODE=cloud` 下缺失只影响“本地改写/文章框架”，自动降级云端；`LLM_MODE=local` 下**必需** |
| DeepSeek 云端 | 否 | 缺 key 仍可启动，问答走本地兜底，质量明显下降 |

### 4.4 典型失败特征对照

| 现象 | 原因 |
|---|---|
| `ModuleNotFoundError: No module named 'chromadb' / 'sentence_transformers' / 'torch'` | 依赖未装 |
| `OSError` / `HFValidationError`，提示 `bge-base-zh-v1.5` 不是本地目录 | 权重缺失或路径不对（`local_files_only=True` 不会联网） |
| 启动即报 `unable to open database file` | 工作目录错误或 `data/` 不可写 |
| 服务正常但回答带“AI 服务认证失败” | `DEEPSEEK_API_KEY` 未配置/失效 |
| 云端调用 4xx/超时并降级 | `RESPONSES_API_ENABLED=true` 但模型不是 `deepseek-v4-flash`，或模型名与账号权限不匹配 |
| 检索有结果但模板召回失效 | `kb_templates` 为空，需按 2.4 重建 |

---

## 5. 分工清单

### A. 我可以自己完成（拿到授权后执行）

1. 新建 Python 3.10/3.11 虚拟环境（不动系统 Python 3.13）。
2. 按 3.3 安装 CPU torch + `requirements.lock`，并补装 `requests`（如需）。
3. 创建 `ai_service/models/bge-base-zh-v1.5/` 目录，把用户提供的权重解压/放置到位并校验文件清单。
4. （可选）放置 `bge-reranker-base`，并确认存在 `pytorch_model.bin` 以免静默禁用。
5. 由 `.env.template` 复制生成 `ai_service/.env`，填入用户提供的密钥；显式设置 `RESPONSES_API_ENABLED=false`（或按用户确认的值）。
6. 启动服务，完成 `/health`、`/knowledge/stats`、`/retrieve`、`/chat` 冒烟。
7. 首次启动完成 30 条种子写入后，用一次性内联脚本把 `templates.db` 的 1433 张卡灌入 `kb_templates`（不改仓库代码），再复核 `knowledge/stats`。
8. 输出安装/启动/冒烟记录与体积、耗时实测。

### B. 需要你提供或授权

| # | 事项 | 需要你给出的内容 |
|---|---|---|
| 1 | **DeepSeek 密钥** | `DEEPSEEK_API_KEY` 实际值；以及是否允许写入本机 `ai_service/.env`（不提交、不入库） |
| 2 | **云端模型口径** | 用 `deepseek-chat` 还是 `deepseek-v4-flash`；`RESPONSES_API_ENABLED` 设 `false`（推荐）还是 `true` |
| 3 | **BGE 权重来源** | 允许从 HuggingFace / `hf-mirror.com` 下载，还是你提供离线压缩包；目标目录 `ai_service/models/bge-base-zh-v1.5/` |
| 4 | **是否装 reranker** | 装（+1.1GB，质量更好）或不装（自动降级） |
| 5 | **安装授权** | 允许执行 `pip install`（CPU torch + 锁定依赖），预计磁盘 1.8–3GB；是否接受新建 venv（推荐 3.10/3.11） |
| 6 | **`.env` 创建授权** | 允许创建 `ai_service/.env`（内容仅本机，不入库） |
| 7 | **向量库重建授权** | 允许生成 `knowledge/chroma_db_storage/` 并写入 30 条种子 + 1433 张模板卡；确认接受“原始 PDF 权威知识库无法从仓库恢复”这一限制 |
| 8 | **可选密钥** | 是否需要 `TRIP_DATABASE_API_KEY`、`PUBMED_EUTILS_EMAIL`、`USDA_API_KEY` |
| 9 | **Ollama** | 是否安装（cloud 模式可不装；不装则本地改写/文章框架能力不可用） |

---

## 附：关键文件索引

| 主题 | 文件 |
|---|---|
| 环境变量模板 | `ai_service/.env.template` |
| 配置读取 | `ai_service/config/settings.py` |
| 向量模型加载 | `ai_service/vector/embedder.py` |
| 精排模型 | `ai_service/vector/reranker.py` |
| 向量库与种子数据 | `ai_service/vector/retriever.py` |
| 模板 SQLite | `ai_service/services/template_store.py` |
| LLM 路由与密钥校验 | `ai_service/llm/router.py` |
| 启动与生命周期 | `ai_service/main.py` |
| 依赖 | `ai_service/requirements.txt`、`ai_service/requirements.lock` |
| 模型下载说明 | `README.md:62-102` |
| 后端调用地址 | `backend-health/src/main/resources/application.yml:39-40` |
