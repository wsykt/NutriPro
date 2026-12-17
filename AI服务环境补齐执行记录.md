# AI 服务环境补齐执行记录

> 执行时间：2026-12-17
> 仓库：`NutriPro`，分支 `trae/agent-78b2859e63664ba1`
> 范围：仅补齐 `ai_service` 运行环境与生成物；**未修改任何业务代码**；正式知识库与模板库内容未改。

---

## 1. 结果概览

| 项目 | 状态 |
|---|---|
| 独立 venv（Python 3.11.16） | 完成 |
| CPU 版 torch + requirements.lock + requests/bs4 | 完成 |
| BGE 嵌入模型 | 完成（391MB，加载验证 768 维） |
| `.env` | 已创建，`DEEPSEEK_API_KEY` 留空待补 |
| 向量库重建 | 完成：30 条种子 + 1433 张模板卡 = **1463** 条 |
| 服务启动与冒烟 | 完成（health / stats / retrieve / chat） |
| reranker | 按确认**未安装**（自动降级） |
| 原始 PDF 权威知识库 | **不可恢复**（源文件不在仓库） |
| 云端问答 | **降级中**（key 未配置） |

---

## 2. 实测版本与安装数字

| 组件 | 版本 |
|---|---|
| Python | 3.11.16（uv 安装的独立 CPython） |
| torch | 2.13.0+cpu（`cuda_available=False`） |
| fastapi | 0.141.1 |
| uvicorn | 0.52.1 |
| openai | 2.53.0 |
| chromadb | 1.5.9 |
| sentence-transformers | 5.7.0 |
| transformers | 5.27.1 |
| pydantic | 2.13.4 |
| loguru | 0.7.3 |
| python-dotenv | 1.2.2 |
| markdown | 3.3.6（代码未引用，保留以对齐锁文件） |
| requests | 2.34.2（锁文件未声明，已补装） |
| beautifulsoup4 | 4.15.0（锁文件未声明，已补装） |
| numpy | 2.4.6 |

安装耗时：CPU torch 约 40s；`requirements.lock` 约 82s；bs4 约 3s；模型下载约 28s。

磁盘占用：

| 项 | 实测 |
|---|---|
| `ai_service/.venv` | **1.7GB** |
| `ai_service/models/bge-base-zh-v1.5` | **391MB**（10 个推理文件） |
| `ai_service/knowledge/chroma_db_storage` | **37MB** |
| `ai_service` 总计 | **2.2GB** |

> 安装网络说明：本机 pip 默认源为 `mirrors.volces.com`，缺少 `uvicorn==0.52.1`，首次安装失败；改用 `--index-url https://pypi.org/simple` 后成功。`huggingface.co` 直连 TLS 失败，模型改从 `hf-mirror.com` 下载；该镜像仓库只提供 `pytorch_model.bin`（无 safetensors），已按实际文件落盘。

---

## 3. 新增/改动清单

### 3.1 新增（均已被 `.gitignore` 排除，不会入库）

| 路径 | 说明 |
|---|---|
| `ai_service/.venv/` | Python 3.11.16 独立虚拟环境（1.7GB） |
| `ai_service/models/bge-base-zh-v1.5/` | 10 个推理文件：`config.json`、`pytorch_model.bin`、`tokenizer.json`、`tokenizer_config.json`、`vocab.txt`、`modules.json`、`sentence_bert_config.json`、`config_sentence_transformers.json`、`special_tokens_map.json`、`1_Pooling/config.json` |
| `ai_service/knowledge/chroma_db_storage/` | 重建的向量库（5 个集合，1463 条，cosine 空间，37MB） |
| `ai_service/.env` | 本机配置；`DEEPSEEK_MODEL=deepseek-chat`、`RESPONSES_API_ENABLED=false`、`DEEPSEEK_API_KEY=` 留空 |

### 3.2 未改动

- 业务代码：**0 处修改**。
- `ai_service/data/templates.db`：执行前后 SHA-256 一致（`7167de97…b5571`）。
- `ai_service/data/*.db`：冒烟产生的写入已回退，`git status` 干净。
- 后端、前端：未触碰。

---

## 4. 向量库重建详情

### 4.1 写入内容

| 来源 | 条数 | 目标集合 |
|---|---|---|
| 代码内置种子（`ensure_initial_data`） | 30 | kb_food 10 / kb_guide 15 / kb_crowd 5 |
| `data/templates.db` 的 `ai_templates` | 1433 | kb_templates 1433 |
| **合计** | **1463** | kb_literature 0 |

- 顺序：先种子、后模板（避免 `count()>0` 跳过种子）。
- 模板读取用只读连接；写入期间禁用 Chroma→SQLite 双写，**保证 templates.db 一个字节未改**。
- 耗时：批量嵌入 1433 条约 **424.5s（7 分 05 秒）**，CPU 推理。

### 4.2 重建中发现并处理的问题：Chroma 距离空间

**现象**：首次按默认方式建库后，`/api/v1/retrieve` 对“成人蛋白质推荐摄入量”返回的是“不良脂肪来源”，相似度为负值。

**根因**：`chromadb` 新建集合默认使用 **L2** 距离，而代码把 `distance` 当作 `1 - cosine` 使用（`vector/retriever.py` 中 `similarity = 1 - distances`，阈值 0.15/0.45/0.70 也按余弦设计）；BGE 输出已归一化。L2 下正交文本相似度会变成负数，被 `MIN_SIMILARITY_THRESHOLD=0.15` 全部过滤。

**处理**：未改代码，仅在建库阶段把 5 个集合以 `hnsw:space=cosine` 创建，导出已有向量后重新写入（迁移耗时约 17s，无需重新嵌入）。

**验证**（直接调用检索器）：

| 查询 | 修复前（L2） | 修复后（cosine） |
|---|---|---|
| 成人蛋白质推荐摄入量 | 返回“不良脂肪来源”，相似度 -0.07 | 首条为“成人蛋白质推荐摄入量”，cosine **0.7054** |
| 每天应该喝多少水 | — | 首条为“每日饮水建议”，cosine **0.6937** |
| 糖尿病患者的饮食建议 | — | 首条为“糖尿病患者膳食建议”，cosine **0.7153**（模板库） |

**遗留注意**：`vector/retriever.py` 的 `clear()` 会用不带 `metadata` 的 `get_or_create_collection` 重建集合，若运行期调用 `clear()`，集合会退回 L2。本次按要求未改代码，已在此标注。

---

## 5. 冒烟结果（当前运行实例）

服务地址：`http://localhost:8002`，进程 PID `36677`。

| 端点 | 结果 |
|---|---|
| `GET /health` | HTTP 200，2.2ms；12 个 Agent 全部注册 |
| `GET /api/v1/knowledge/stats` | `total_docs=1463`；`kb_food=10, kb_guide=15, kb_crowd=5, kb_literature=0, kb_templates=1433` |
| `POST /api/v1/retrieve`（“糖尿病患者的饮食建议”） | 200；3 条；首条为“糖尿病患者膳食建议” |
| `POST /api/v1/chat`（“每天应该喝多少水？”） | 200，0.135s；`provider=local_fallback`、`route=A_template_local`、`mode=normal` |

关于 `/retrieve` 的 `score`：返回的是 RRF 融合分（约 0.008–0.02），不是余弦相似度；这是现有 `utils/retrieval_utils.py` 的实现口径，本次未改动。

关于 `/chat` 降级：`DEEPSEEK_API_KEY` 为空，云端调用不可用，返回离线引擎内容（“AI 健康助手（离线模式）”）。**补齐 key 后需重启服务**，预期 `provider` 恢复为 `deepseek`。

---

## 6. 启动 / 停止方式

### 6.1 当前实例（隔离运行数据，避免改动仓库内演示库）

```bash
cd ai_service
DATA_DIR=/tmp/nutripro_runtime_data \
CACHE_DB_PATH=/tmp/nutripro_runtime_data/cache.db \
MEMORY_DB_PATH=/tmp/nutripro_runtime_data/user_memory.db \
TOKEN_USAGE_DB=/tmp/nutripro_runtime_data/token_usage.db \
TEMPLATES_DB_PATH=/tmp/nutripro_runtime_data/templates.db \
./.venv/bin/python main.py
```

> 当前运行实例使用 `/tmp/nutripro_runtime_data` 的数据副本，因此 `git status` 保持干净。若按标准方式 `./.venv/bin/python main.py` 直接启动，会使用 `./data`，SQLite 会删除仓库中已跟踪的 `*-shm`/`*-wal` 旁路文件（`.db` 内容不变），停止后可用 `git restore ai_service/data` 还原。

### 6.2 停止

```bash
kill $(pgrep -f "^\./\.venv/bin/python main\.py$")
```

### 6.3 补齐 key 后

编辑 `ai_service/.env` 填入 `DEEPSEEK_API_KEY=...`，重启服务即可。

---

## 7. 未完成项与阻塞

| # | 事项 | 状态 / 说明 |
|---|---|---|
| 1 | `DEEPSEEK_API_KEY` | **待用户提供**；当前云端问答降级为离线兜底 |
| 2 | 原始 PDF 权威知识库 | **不可恢复**：仓库只有 `knowledge/knowledge_base.md`（统计摘要），原始 PDF/全文目录被 gitignore 且不在仓库。当前 `kb_guide` 仅 15 条种子，`kb_literature` 为 0；`knowledge_base.md` 记录的约 662 个 PDF 片段无法重建 |
| 3 | reranker | 按确认未安装；精排自动降级。若后续安装，目录必须包含 `pytorch_model.bin`，否则 `vector/reranker.py` 会静默判定不可用 |
| 4 | Ollama | 未安装；`LLM_MODE=cloud` 下仅影响本地改写/文章框架能力 |
| 5 | Chroma 距离空间 | 已用建库阶段配置修正；`clear()` 会退回 L2 的代码级隐患未改（遵守“不改业务代码”） |
| 6 | 仓库内 SQLite 旁路文件 | 标准启动会删除已跟踪的 `*-shm`/`*-wal`；当前实例已隔离，仓库保持干净 |

---

## 8. 回退方式

无需回退代码（未改代码）。如需撤销环境：

```bash
# 1) 停止服务
kill $(pgrep -f "^\./\.venv/bin/python main\.py$") 2>/dev/null

# 2) 删除本次新增的生成物（均为 gitignore 项）
rm -rf ai_service/.venv \
       ai_service/models \
       ai_service/knowledge/chroma_db_storage \
       ai_service/.env

# 3) 若曾用标准方式启动导致旁路文件变化，恢复演示库
cd /workspace/NutriPro-dbnghnkm
git restore -- ai_service/data

# 4) 清理临时副本
rm -rf /tmp/nutripro_runtime_data /tmp/chroma_db_storage_l2_backup
```

`ai_service/data/templates.db` 全程未被修改；重新执行本记录第 4 节即可再次生成向量库。

---

## 9. 关键文件索引

| 主题 | 文件 |
|---|---|
| 环境变量 | `ai_service/.env`、`ai_service/.env.template` |
| 配置读取 | `ai_service/config/settings.py` |
| 模型加载 | `ai_service/vector/embedder.py` |
| 向量库与种子 | `ai_service/vector/retriever.py` |
| 模板库 | `ai_service/services/template_store.py`、`ai_service/data/templates.db` |
| 依赖 | `ai_service/requirements.lock` |
| 运行日志 | `/tmp/ai_service_8002.log` |
