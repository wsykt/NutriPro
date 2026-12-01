# 检索组 Agent（consult / research / knowledge）

本目录是 docs/264 检索/证据/知识用途这条线的落地：**声明式配置 + 薄适配器**。
所有业务判断（检索、路由、用途门禁、来源分级、清单、评测）都留在既有模块里，
这里只做「转参数 → 调真实函数 → 转输出」。

```
configs/*.json     声明式规格：动作、预算上限、工具白名单、适配器入口
spec.py            加载 + 校验（角色、只读动作、工具 target 可 import、预算为正）
adapters/          三个薄适配器 + 共用信封/证据卡字段搬运
runner.py          复用 tasks/team_runner.py 的鉴权/预算/检查点，只把模拟调用换成调适配器
tests/             25 项测试（配置校验 + 适配器行为 + runner + dispatch 端到端）
```

## 1. 覆盖的 Agent

| Agent | 职责 | 动作 | 预算上限 | 适配器 |
|---|---|---|---|---|
| `consult` 健康服务顾问 | 用途允许的知识检索 + 有出处的解释材料、范围、边界、澄清问题 | READ | 8000 tokens / 1 call | `adapters/consult.py` |
| `research` 证据研究员 | 可按用途追溯的证据卡、论断候选、冲突、缺口、来源登记 | READ | 24000 tokens / 4 calls | `adapters/research.py` |
| `knowledge` 知识资产专员 | 原件清单、候选质量事实、来源谱系、影响面、影子评测读数 | READ | 12000 tokens / 2 calls | `adapters/knowledge.py` |

三个角色都属于 docs/264 §16.2 / §16.8 / §16.9，权限动作全部是 `READ`，
落在 docs/203 矩阵内（guardian 允许 READ；本组不涉及 WRITE / UPDATE / DELETE /
EXPORT / MANAGE_RELATION，配置里用断言固化了这一点：非 READ 会在校验阶段报错）。

## 2. 引用的真实路径（全部可 import、可调用，由 `spec.py` 逐条校验）

| 工具 ID | 真实落点 |
|---|---|
| `knowledge_search_for_purpose` | `services.retrieval_service.retrieve_knowledge` |
| `knowledge_usage_gate` | `services.knowledge_policy.filter_hits` |
| `source_usage_resolve` | `services.knowledge_policy.resolve_record` |
| `retrieval_status` / `_text` / `_degraded` | `services.retrieval_contract.decide_status` / `status_message` / `is_degraded` |
| `source_artifact_registry` | `services.article_claim_binding.build_source_registry` |
| `conflict_detect_local` | `services.dispute_detect.DisputeDetector`（`use_llm=False` 走本地规则） |
| `allowlisted_literature_read` | `pipeline_v32.search_literature_online`（唯一联网边界） |
| `pmid_verify` | `pipeline_v32.verify_pmids_in_article` |
| `source_inventory_read` | `services.knowledge_review_catalog.KnowledgeReviewCatalog` |
| `candidate_quality_read` | `services.food_staging.batch_report` |
| `shadow_eval_dataset_read` / `shadow_eval_read` | `eval.knowledge_gate.load_dataset` / `evaluate` |
| `release_diff_preview` | `services.knowledge_lifecycle.scan_article_impact` |
| `policy_read` | `services.knowledge_policy.load_policy` |

没有为任何 Agent 复制检索/过滤/排序/分级逻辑；`adapters/__init__.py` 里的
`evidence_card` 只搬字段，`cannot_conclude` 直接由政策算出的 `approved_usages`
反推，不是模型生成结论。

## 3. 与 contracts / dispatch / team_runner 的对接

- 适配器返回 `agent.team.roles.retrieval.adapters.envelope()`：
  `{"role_id", "output", "usage": {"tokens", "calls"}, "notes"}`；
  `runner.py` 落盘后 `result.json` 为 `{"result": {"task_id", "attempt", "group",
  "steps": {...}, "total_tokens"}}`，`generation_tasks` 用 `result` 键读取，直接可用。
- 已实测的真链路：
  `TeamDispatcher.submit() → generation_tasks 子进程 → retrieval.runner → knowledge 适配器 → result.json`，
  端到端 `outcome.status == "succeeded"`。

与 docs/264 结果字段不一致、且**没有改契约**的地方（都写进了输出里，便于上游判断）：

1. `consult.answer` 是原文摘录拼接（`answer_mode="grounded_extract"`,
   `answer_generated_by_model=false`）。适配器不发模型调用，自然语言解释应由后续
   模型步骤基于 `evidence_refs` 生成。
2. `knowledge.shadow_eval` 只有显式提供 `dataset_path + results` 才运行，
   否则返回 `status="not_run"`。不提供数据就不出分数，避免把桩数据当结论。
3. `knowledge.release_diff` 在未提供 `targets` 时返回 `computed=false`，并说明
   release manifest 的冻结/重锁属于 `scripts/relock_rag_freeze.py` 的独立运行边界。
4. `research.independence.status="unknown"`：同源家族片段不合并计为多份独立佐证，
   独立性未经核验就如实标 unknown。
5. `consult` 不做意图路由/角色转交（`handoff_request` 原样透传上游），
   避免用关键词规则替代 `ModeRouter`/chief 的路由职责。

## 4. 桩掉了什么、边界在哪

| 桩 | 类型 | 说明 |
|---|---|---|
| `vector.retriever.retriever` | 外部基础设施（Chroma + BM25 句柄） | 桩只返回固定命中，并注入真实实现同样会写的 `_document_id`；路由、合并、排序、用途门禁、来源分级全部走真实代码 |
| `vector.reranker` | 外部模型推理（交叉编码精排） | 桩为原样返回；不加载模型、不联网 |
| `pipeline_v32.search_literature_online` | 联网抓取 | 只在 `allow_literature=True` 分支出现，测试里替换为固定返回 |
| `KnowledgeReviewCatalog` 指向空目录 | 数据缺失分支 | 用来验证「清单不可用」的降级路径，不伪造任何记录 |

真实执行、未被替换的：`retrieve_knowledge`、`KnowledgeRouter.parallel_retrieve`、
`filter_hits`、`resolve_record`、`scan_article_impact`、`build_source_registry`、
`load_dataset`、`evaluate`、`TaskBudgetLedger`、`CheckpointStore`、`TeamDispatcher`。

未覆盖：真实 BGE 嵌入与精排模型、真实 Chroma 数据下的排序质量、真实联网文献、
Europe-PMC 的 PMID 复核。这些属于模型/数据质量，不属于适配器接线，本轮不冒充已验证。

## 5. 实测数字

| 运行 | 结果 |
|---|---|
| `pytest agent/team/roles/retrieval/tests/` | **25 passed**（多次复跑 33.2s / 36.0s / 36.3s；配置 9 / 适配器 8 / runner+dispatch 8） |
| 既有检索与评测链路（11 个测试文件：retrieval_deadline / failure_observability / manifest / report / knowledge_router / eval_rag_trust / rag_freeze_relock / knowledge_gate / knowledge_governance / knowledge_review_catalog / shadow_retrieval） | **155 passed in 35.87s**（基线） |
| 同一批测试，把 `roles/retrieval/` 整体移出工作区后 | **155 passed in 35.06s**，`import services.retrieval_service / pipeline_v32 / article_claim_binding / eval.knowledge_gate` 正常 |
| 恢复目录后 | 目录 14 个文件齐全（含本说明），测试仍 25 passed |

真实数据读数（`knowledge` 适配器读仓库审阅批次，未造数）：457 条记录、全部
`pending_review`、142 条无 `source_url`、14 条未分类、`publication_available=false`、
`live_index_checked=false`（清单只覆盖 review_batch 文件）。

删除性验证方式：`Move-Item agent\team\roles\retrieval → %TEMP%`，跑同一批既有测试，
再 `Move-Item` 还原；并已确认工作区其他 `.py` 中没有 `roles.retrieval` 的引用。

## 6. 取舍与理由

1. **research 与内容组重名**：内容组的 `roles/content` 已有一份 W3 文章链的 research
   适配器（本地 KB → 联网文献 → 证据包 → 引用槽位）。本组这份服务 docs/264 §16.8
   的岗位职责（按用途取现有允许证据、逐卡标注等级与可用用途、冲突与缺口），两者
   共用真实模块但输入输出与产物不同。注册表只能按工作流绑定一个，见遗留问题。
2. **自带 spec 加载器与 runner**：公共底座本轮只读，跨组 import 会让任一路删目录
   时带崩另一路；runner 只复用底座函数（`_validate_access` / `_write_json` /
   `_fail` / `_append_log` / `TaskBudgetLedger` / `CheckpointStore`），没有另造执行模型。
3. **runner 额外两条收紧**：逐步预扣不得超过角色配置的 `budget.max_tokens`
   （超了直接失败，不先预扣）；凭据里的 `action` 必须与角色配置一致（防止用 WRITE
   凭据抬高只读岗位权限）。底座原样保留，未修改。
4. **不做新算法**：冲突识别用现成 `DisputeDetector(use_llm=False)`；缺口来自
   `unverified` 字段搬运；没有引入新的检索、重排或评级逻辑。

## 7. 遗留问题

1. `agent_registry.json` 由注册表那一路维护，本组未写。两条链路都有 `research`
   适配入口，注册表需按工作流二选一（建议：W3 文章链绑 `content.research`，
   F06 证据卡与咨询绑 `retrieval.research`）。若注册表按 `role_id` 唯一约束，
   这一项必须先决策。
2. `knowledge` 清单只读 `review_batches` 文件，不核对运行中索引
   （`live_index_checked=false` 已作为 gap 输出）。索引与清单是否一致需要另做核对。
3. 现有知识卡普遍缺 `locator` / `version`（尤其 `kb_guide`），证据卡会把它们记入
   `unverified` 与 `gaps`；要变成可核对引用，需要补齐抽取阶段的定位字段，本轮不补。
4. `consult` 的 `subject_snapshot_read` 在 Java 侧（docs/265 I03：共享内部 token
   下无法做工具级 actor 授权），本适配器只接收服务端注入的 `snapshot`，没有 Python
   侧真实读取路径，因此该工具类别未列入 `tools` 白名单。
5. 预算上限只在 runner 入口强制执行；绕过 runner 直接调适配器不会有预算拦截
   （适配器本身不发模型调用，风险限于确定性计算）。
