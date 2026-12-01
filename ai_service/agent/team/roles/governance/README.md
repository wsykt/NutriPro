# 治理与运维组（governance）

本目录是「预算与台账 / 审计与留痕 / 审核发布闸门 / 自优化 / 部署与就绪」这一线的
Agent 实现：每个角色 = 一份声明式配置（`configs/*.json`）+ 一个薄适配器
（`adapters/*.py`）。适配器只做「转参数 → 调已有模块 → 转输出」，没有复制业务实现。

## 1. 覆盖的 Agent

| role_id | docs/264 归属 | kind | 职责 | 预算上限 |
|---|---|---|---|---|
| `budget_ledger` | ops | deterministic | 任务级预扣、日额度、成本口径汇总 | 1000 tokens / 1 call |
| `audit_trace` | ops | deterministic | trace、代际任务、后台任务的留痕与异常 | 1500 tokens / 1 call |
| `release_gate` | ops | deterministic | 四类目标的发布前置条件核验（不批准） | 2000 tokens / 1 call |
| `improvement` | improvement | agent | 点踩归因、候选评审、评测差异 | 10000 tokens / 2 calls |
| `ops` | ops | agent | 指标、观测库、任务库、备份/迁移/健康的事实汇总 | 4000 tokens / 1 call |

`catalog_role` 只取 docs/264 已有的 `improvement` / `ops`；`kind=deterministic`
的三个角色是 docs/264 第 26 行「制度与财务由程序执行，不由 Agent 投票决定」的
程序侧检查，**没有新增逻辑人格**，也没有写 `agent_registry.json`。

运行期动作全部是 `READ`（docs/266 §1.1）。`publication_allowed` 在信封里硬编码为
`false`，任何角色都不可能输出"可发布"。

## 2. 引用的真实路径

- `agent/team/budget_ledger.py` → `TaskBudgetLedger.daily_snapshot / list_tasks / snapshot`
- `observability/trace.py` → `TraceStore.stats / recent`
- `observability/metrics.py` → `render_all`
- `services/generation_tasks.py` → `GenerationTaskStore.list_recent`
- `tasks/background_store.py` → `BackgroundTaskStore.list_recent`
- `feedback/store.py` → `FeedbackStore.stats / badcases`
- `optimization/candidates.py` → `CandidateStore.list / load`
- `optimization/ledger.py` → `Ledger.read_json`
- `optimization/approval.py` → `latest_precheck / human_approval_for`
- `optimization/service.py` → `SelfOptimizationService.candidate_status / history`
- `eval/self_optimization/evaluation.py` → `evaluate / verify_lock`
- `eval/runner.py` → `run_eval`（仅注入 provider 时）
- `generations/prompt_control.py` → `load_request / eval_evidence_for / human_approval_for`
- `scripts/kb_approval.py` → `status / list_files`（只读，不调用 `decide`）
- `backend-health/src/main/java/com/health/util/ArticlePublishGate.java`（外部事实）
- `backend-health/src/main/java/com/health/controller/HealthController.java`（外部事实）
- `backend-health/src/main/java/com/health/config/ProductionStartupGuard.java`（外部事实）
- `backend-health/db/migration/run_migrations.py`（存在但不可 import）

`spec.py` 会逐个 import 并检查 `tools[].target` 可调用；`external_evidence` 检查文件存在。

## 3. 人工门禁（没有任何自动口子）

- `release_gate`：只读核对哈希、评测证据、预审、人工批准；输出
  `ready_for_human_action`，但 `publication_allowed=false`。禁止调用
  `approve_override / apply_override / rollback_override / kb_approval.decide /
  approval.approve / apply_approved_candidate`。
- `improvement`：建议值只有 `reject` / `needs_human`，**没有 `approve` 分支**；
  不写候选、不写预审、不写批准、不改提示词。
- `spec.scan_adapter_sources()` 扫描适配器源码里的已知写入口，命中即判配置不合法；
  测试 `test_adapters_have_no_write_or_approval_calls` 固化该约束。
- `docs/265` 判定做不成的条目不硬造：
  - 文章发布门禁在 Java 进程内 → `release_gate` 明确返回 `blocked`；
  - `run_migrations.py` 在带连字符目录、无法 import → `ops` 标 `unverified`；
  - `db_backup.list_versions` 会写 `schema_meta` → 不执行，备份项保持 `unverified`；
  - `refresh_review_metadata` 依赖 Chroma、`relock_rag_freeze` 会重写冻结锁 → 不暴露。

## 4. 测试与桩

命令：`python -m pytest agent/team/roles/governance/tests -q`
结果：**15 passed**。

桩的边界只有一处：`GenerationTaskService` 原本 spawn 子进程执行 runner，测试把
`Popen` 换成「同进程调用同一个 `runner.main`」。鉴权、预扣、检查点、终态、台账
全部走生产代码。自优化评测用仓库自带的离线 `ReferenceProvider`，不调用任何模型；
其余模块都是真实读写本地 SQLite / JSONL。

## 5. 删除性验证

把整个 `roles/governance/` 移到临时目录后：

- `tests/unit/test_team_*.py`、`test_observability*.py`、`test_feedback.py`、
  `test_self_optimization.py`、`test_prompt_optimization.py`：**138 passed**；
- `agent/team/roles/content/tests`：**5 passed**；
- 真实链路脚本：`TraceStore.stats`=1 条、`render_all`=30 行、
  `TaskBudgetLedger.list_tasks`=1 条、`prompt_control` 请求=1 条、
  `kb_approval` 可导入、`TeamDispatcher`/`team_runner` 可导入。

移回后治理组测试再次 **15 passed**。结论：原审计/就绪/发布链路不依赖本目录。

## 6. 取舍与遗留

1. **只建 2 个逻辑角色、5 个执行角色**：docs/264 的 16 角色表里治理线只有
   `improvement` 与 `ops`；把预算/审计/闸门做成 `kind=deterministic` 的程序检查，
   避免为了"数量"新增人格，也避免与注册表那一路冲突。
2. **升级目标只记录、不自动分派**：`improvement.escalate_to=reviewer`、
   `ops.escalate_to=chief`，但 reviewer/chief 属于其它并行路线，本组不 import、
   不写它们的文件；因此用 `partial + escalate_to`，而非 `handoff`。
3. **`audit_trace` 强制脱敏**：trace 的 `meta/error/retrieved_ids` 可能含用户原文，
   审计件只保留白名单标量字段。
4. **`ops` 永远不会在未核验外部项时给出 `ready`**：默认是 `degraded`，
   只有调用方通过 `external_verified` 显式提供备份/迁移/Java 健康结果才会是 `ready`。
5. **遗留**：`kb_approval` 的 registry 路径必须由调用方传入，未提供时返回
   `blocked`，不从默认值猜生产库；文章发布与迁移仍需 Java/运维侧的真实执行，
   本组只能给证据，不能替它们判定通过。
