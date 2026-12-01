# 数据与个人组（知衡多 Agent）

覆盖 docs/264 里"个人数据读取 / 饮食写回 / 记忆 / 周报"这条线的 9 个 Agent。
全部是「声明式配置 + 薄适配器」：适配器只做 转参数 → 调现有模块 → 转输出，
不含任何业务实现。共享底座（`contracts.py`、`dispatch.py`、`access_gate.py`、
`budget_ledger.py`、`idempotency.py`、`team_runner.py`、`agent_registry.json`）
一行未改。

其中 `diet_plan`、`exercise`、`reminder` 是注册表对齐后补齐的三个角色，
落点与受阻情况见第 6 节。

## 1. 角色一览

| role | 职责 | 动作 | 预算（tokens / calls） | 适配器 |
|---|---|---|---|---|
| `consult` | 健康服务顾问：本人数据 + 已授权知识回答 | READ | 6000 / 2 | `adapters/consult.py` |
| `context` | 个人数据上下文：取数、冲突、缺失清单 | READ | 8000 / 1 | `adapters/context.py` |
| `diet_plan` | 食谱与配餐：按过敏/禁忌裁剪的一日方案 | READ | 20000 / 2 | `adapters/diet_plan.py` |
| `exercise` | 运动建议：周计划 + 人群/慢病安全提示 | READ | 6000 / 2 | `adapters/exercise.py` |
| `intake` | 记录与写回提议（只提议，不落库） | READ | 8000 / 2 | `adapters/intake.py` |
| `nutrition` | 营养汇总与参考区间判定 | READ | 5000 / 1 | `adapters/nutrition.py` |
| `reminder` | 提醒管家：订阅/通知/通道现状 + 缺口清单 | READ | 3000 / 1 | `adapters/reminder.py` |
| `report` | 周报事实与覆盖边界 | READ | 6000 / 1 | `adapters/report.py` |
| `memory` | 事实与记忆管家（只读 + 待审候选） | READ | 5000 / 1 | `adapters/memory.py` |

配置在 `configs/*.json`，`spec.py` 负责结构校验、权限动作校验和**工具路径真实存在**校验
（点分路径会逐段 `getattr` 走到末端并确认可调用）。预算数值就是上表，与 docs/266 一致。

## 2. 引用的真实路径

| 角色 | 真实复用点 |
|---|---|
| consult | `agent.data_tools.build_personal_data_context`、`agent.data_tools.render_answer`、`services.retrieval_service.retrieve_knowledge`、`services.knowledge_policy.filter_hits` |
| context | `agent.data_tools.resolve_query`、`build_personal_data_context`、`user_profile`、`context.trust.build_envelope`、`memory.store.MemoryStore.active_for`、`blocks_for`、`memory.retrieval.select_blocks` |
| diet_plan | `agent.diet_plan.DietPlanAgent.generate`（内部 `_validate_plan` 做过敏/禁忌裁剪）、`agent.data_tools.user_profile`、`agent.base.BaseAgent.add_disclaimer` |
| exercise | `agent.exercise_advice.ExerciseAdviceAgent.advise`（内部 `services.safety_precautions.ensure_crowd_precautions` 确定性补齐安全提示）、`agent.data_tools.user_profile` |
| intake | `agent.write_intent.detect_write_intent`、`validate_diet_items`、`agent.data_tools.foods`、`guardrails.hard_constraints.enforce_hard_constraints` |
| nutrition | `services.nutrition_calc.sum_nutrients_with_coverage`、`daily_limits`、`check_intake`、`agent.data_tools.user_profile` |
| reminder | `proactive.store.ProactiveStore.get_state / get_weekly_subscription / list_weekly_subscriptions / latest_weekly_deliveries`、`proactive.engine.ProactiveEngine.visible_notifications`、`proactive.weekly_dispatch.due_state`、`proactive.channels.all_channel_statuses / channel_status` |
| report | `agent.weekly_stats.build_weekly_stats`、`agent.weekly_report.WeeklyReportSummaryAgent.generate`（默认不调用）、`agent.data_tools.user_profile`、`memory.store.MemoryStore.list`（只取已确认目标/禁忌，默认 5 条） |
| memory | `memory.store.MemoryStore.list / active_for / stats / blocks_for`、`memory.retrieval.select_blocks`、`memory.extractor.extract / detect_revocations`、`guardrails.hard_constraints.load_hard_constraints` |

Java 侧没有新增调用：读取仍经 `connectors.call`；写回仍只经
`routers/connector_write.py` → `DietMealWriteService` / `ToolWriteIdempotencyStore`。
后端是 Java 8，本组没有新增 Java 代码，也没有使用 Java 9+ API。

## 3. 输出契约

适配器返回（与 `roles/content` 的信封逐字一致，runner 无需分支）：

```json
{"role_id": "...", "output": {...}, "usage": {"tokens": 0, "calls": 0}, "notes": ["..."]}
```

- `output` 内含 docs/264 §15.8 的 AgentResult 公共字段：`schema_version=1.0`、
  `status`（complete / partial / blocked）、`evidence_refs`、`missing`、`issues`、
  `proposed_actions`、`publication_allowed`；
- runner 落盘的 `{"result": {...,"steps": {...}}}` 满足
  `services.generation_tasks._required_result_key("team_chain_v1") == "result"`，
  `dispatch`/`team_runner` 原样可消费；
- **契约没有任何改动**。差异只有一处：`output` 比内容组多带上述 AgentResult
  字段（内容组把这些放在自己产物里），属于新增键，不破坏既有读取方。

`envelope()` 会做一次 JSON 安全收敛（`date`/`Decimal` → 字符串）。原因：现有
`context.trust`、`weekly_stats` 产物含 `date` 对象，直接交给
`team_runner._write_json` 会抛 `TypeError`（首轮实测踩到）。

## 4. 写回闸门（一条都没绕）

1. **先确认后写**：`intake` 只产出 `proposed_actions`，`write_performed=false`，
   `confirmation_owner=routers.connector_write.confirm_write`。真正落库仍只有那个
   端点，且 `confirm=True` 写死在服务端，客户端与 Agent 都传不进来。
2. **幂等**：`client_token` 来自 `detect_write_intent`，重试复用；内容指纹
   `_content_fingerprint` 由写端在确认时计算，适配器不重复实现。
3. **revision 乐观并发**：实测现有实现里只有删除（`DietMealWriteService.deleteMeal`
   的 `expectedRevision`）带版本号，**新增饮食没有 revision 字段**。`intake` 不发起
   删除，因此 `revision.required=false` 并附说明，没有伪造版本号。
4. 适配器内不存在任何 `confirm`、写连接器或自动写入分支；测试里一旦调用写连接器
   就直接判失败。

## 5. 测试

```
cd ai_service
python -m pytest agent/team/roles/personal/tests -q
```

实测结果：**24 passed in 66.89s**（Python 3.12.10，pytest 9.1.1）。补齐三个角色前为
17 passed；新增 7 条（diet_plan 2、exercise 2、reminder 3）。

### 桩了什么、边界在哪

- **外部后端 HTTP**：只替换 `agent.data_tools._connector_call` /
  `_connector_call_tool`（即 `connectors.call` 在 data_tools 的绑定）。这是"Java
  后端"这一处外部边界的替身，用内存表返回档案/饮食/运动/食物库。
- **外部模型**：仅 `diet_plan` / `exercise` 需要，替换 `DietPlanAgent.chat_json` /
  `ExerciseAdviceAgent.chat_json`（`BaseAgent` 的模型出口）返回固定 JSON。过敏与
  禁忌裁剪、人群安全提示补齐、免责声明拼接全部走既有实现，没有替身。
- **进程边界**：分派测试把 `subprocess.Popen` 换成"就地调用同一个 `runner.main`"。
  任务的落库、鉴权、幂等、预扣、检查点、终态仍是生产代码。
- **本地库**：记忆库与主动式库都用 `tmp_path` 独立 sqlite（替换
  `LONG_TERM_MEMORY_DB_PATH` / `PROACTIVE_DB_PATH` / `DATA_DIR`），不碰
  `data/*.db`。

**不桩**（真跑）：`build_personal_data_context`、`detect_write_intent`、
`validate_diet_items`、`build_weekly_stats`、`sum_nutrients_with_coverage`、
`check_intake`、`MemoryStore`、`extract`、`detect_revocations`、
`retrieve_knowledge`、`filter_hits`、`build_envelope`、`DietPlanAgent._validate_plan`、
`ensure_crowd_precautions`、`ProactiveStore`、`due_state`。

### 覆盖到的关键断言

- 9 份配置全部通过校验，动作均为 READ，工具路径全部可 import 且可调用；
- `WRITE` 动作被 spec 拒绝；`WRITE_CONFIRM` 这类矩阵外动作在解析阶段就失败；
- 无写回意图时不产生提议、不触达任何连接器；
- 有写回意图时 `requires_confirmation=true`、`write_performed=false`、写连接器零调用；
- 食物库里没有的条目 → `status=blocked`，不进入确认流程；
- 后端全挂 → `status=partial`、`degraded=true`、`missing` 如实列出，不伪造数据；
- 营养计算缺失值不补 0（`calorie` 只汇总已知项）；缺性别/年龄不做达标判定；
- 周报默认 `narrative_skipped=true`、`usage` 0/0，覆盖结论原样透传；
- 记忆只读：运行前后条数不变，撤回表述只进待审候选（`applied=false`）；
- `diet_plan`：模型给的"牛奶"被过敏剔除、素食的"牛肉"替换为豆腐，`usage` 记 1 次
  调用且 `model_usage.unattributed=true`；无档案时在调模型之前就抛错；
- `exercise`：模型原有 precautions 不被删除，慢病"糖尿病"由
  `ensure_crowd_precautions` 补齐"监测血糖"；缺 BMI 如实进 `missing`；
- `reminder`：`due_state` 复用调度器判定；订阅 `email` 到期但通道未接通时
  `skip_reasons=["channel_not_connected:email"]`；`blocked` 两条分别标
  `not_implemented` 与 `other_process`；工具白名单里没有 `deliver` / 任何
  `set_*/save_*/record_*/mark_*`；
- 端到端：`run_personal_flow(intent="nutrition")` 与 `intent="reminder"` 经
  `TeamDispatcher` → `GenerationTaskService` → 组内 runner → 适配器，落盘结果被正确读出；
- 越权读取他人数据在 `AccessGate` 处抛 `AccessDenied`。

## 6. 三个补齐角色的「已建 / 受阻」

| 角色 | 结论 | 依据 |
|---|---|---|
| `diet_plan` | **已建** | 真实落点 `agent.diet_plan.DietPlanAgent.generate`（含 `_validate_plan` 过敏/禁忌裁剪）+ `agent.data_tools.user_profile` + `BaseAgent.add_disclaimer`；三者都能 import、可调用，spec 校验通过 |
| `exercise` | **已建** | 真实落点 `agent.exercise_advice.ExerciseAdviceAgent.advise`（含 `ensure_crowd_precautions`）+ `user_profile`；均可调用，spec 校验通过 |
| `reminder` | **部分已建** | 订阅/通知/到期判定/通道状态全部有真实只读落点；但两个动作**没有**可引用的实现，单独列 blocked |

`reminder` 的两个缺口（不写进工具白名单，也不假装已发送）：

1. **站外通道发送 —— 没有实现**（`state=not_implemented`）。
   证据：`proactive/channels.py::CONNECTED_CHANNELS` 只有 `in_app`；
   `deliver("email"/"sms"/"push", ...)` 固定返回
   `{"status": "not_connected", "reason": "未接通真实渠道：缺少供应商凭据/适配器"}`。
   缺的是供应商凭据与真实发送适配器，本仓库里不存在，所以不能建，也不能用占位函数
   把它标绿。
2. **站内周报下发 —— 在别的进程里**（`state=other_process`）。
   证据：`proactive/weekly_dispatch.py` 只提供幂等 `dispatch`，由外部 cron 调
   `POST /api/v1/proactive/weekly-report/dispatch` 触发；服务进程内没有常驻调度。
   这不是"缺实现"，而是职责在外部调度器，Agent 不代调该入口。

另外，`reminder` 没有接 `evaluate_rules`：该函数内部把异常吞掉并返回 `[]`
（`proactive/engine.py`），调用方无法区分"没有命中"和"数据工具挂了"。接进 Agent 会让
"评估失败"看起来像"今天没有提醒"，所以只暴露真实可见的 `visible_notifications`。

## 7. 删除性验证

```
python agent/team/roles/personal/tests/verify_deletion.py
```

实测：**DELETION_OK**，`probe_sha256=6ec90366baa661ca7bd672ba8a9960f4dcaff0c3dcb57c081e3aa35f9b5cd9ea`。

做法：探针只 import 现有业务模块（`build_personal_data_context` / `render_answer` /
`detect_write_intent` / `_idempotency_key` / `build_weekly_stats`）；先跑一次记指纹，
把 `roles/personal` 整体移到临时目录后再跑一次，两次输出逐字节一致，`finally` 移回。
即：**把本组目录删掉，原有个人数据读取与写回链路照常工作**。

## 8. 需要取舍的地方（已决定，理由在此）

1. **`report` 默认不调模型**。`WeeklyReportSummaryAgent.generate` 在覆盖完整时会走
   共享 LLM 路由，而该路由不带任务上下文（docs/265 M08），token 无法计入本次任务
   账本：记 0 会漏记，记上限会虚增。默认只出确定性事实，`allow_model=true` 时才调，
   并在输出里标 `model_usage.unattributed=true`。
2. **`intake` 不接 `NLUParser.parse`**。它内部直接调共享 LLM 路由，同样无法做任务级
   token 记账。等路由支持任务上下文后再加，不在本轮偷偷产生无账可查的调用。
3. **`consult` 只给确定性答案**。纯取数问句用 `render_answer` 直出；其余问句返回
   `answer_text=null` + `needs_model_answer=true`，交回既有问答链路（那里有账本和
   免责声明链路），避免适配器里出现第二条无记账的模型路径。
4. **`group.py` 不做串行链**。内容组是强依赖链，个人组 9 个角色彼此不传半成品，
   所以按意图分派独立任务；`answer` 意图只是先 context 后 consult 两次任务。
5. **`revision` 如实写 false**。新增饮食确实没有版本字段；不为了"看起来有闸门"而
   编一个。
6. **组内 runner 与内容组 runner 同构**（约 150 行重复）。原因是底座 runner 只模拟
   步骤、且本轮不允许改共享文件。建议后续把这层合并进 `tasks/team_runner.py`，
   由配置声明适配器，届时两组各删一份。
7. **未写 `agent_registry.json`**。按分工由注册表那一路统一维护；本组只提供
   `configs/*.json` 与 `spec.validate_all()` 的可校验结果。
8. **`diet_plan` / `exercise` 的模型调用不记 token**。这两个角色的职责本身就要模型
   产方案，无法像 report 那样默认关掉；`generate` / `advise` 走同一个共享路由（M08），
   token 归不到任务账本。适配器如实输出 `model_usage={tokens:0, calls:1,
   unattributed:true}` 并在 notes 里说明"这一次花费没有被记账"，不把 0 当成免费。
   预算 `max_calls=2` 覆盖"一次生成 + 一次重试"。
9. **`diet_plan` / `exercise` 无档案就不生成**。缺过敏/禁忌或年龄/BMI 时直接抛错交给
   runner 记失败，不用默认值凑一份"看起来安全"的方案。已有模型回退（`DEFAULT_MEALS`）
   照旧继承，适配器不复制也不改写。
10. **`reminder` 只读且不接 `deliver`**。订阅开关、规则开关、发送都是用户动作或外部
    cron 的事；工具白名单不含 `deliver`，测试固定断言这一点。

## 9. 遗留问题

- 共享 LLM 路由缺任务上下文（M08），导致 report/consult/diet_plan/exercise 的模型
  路径无法参与本组预算结算（前两个默认不走模型，后两个如实标 unattributed）。
- `_idempotency_key` 在写开关关闭时返回 `None`（删除性验证里记录的就是这个现状）；
  写开关打开后需要补一条"确认 → 重放同一 client_token 不重复落库"的集成用例。
- `memory` 的候选只到"待审"为止，真正的记忆落库仍由既有入口负责，本轮没有打通
  "候选 → 用户确认 → 落库"的端到端。
- `context` 的冲突项依赖 `context.trust.to_dict()` 里的 `key` 字段，若该结构变更，
  需同步改 `adapters/context.py` 的 issues 文案（测试会先失败）。


## 2026-12-01：记忆 P2 第二批边界（周报 / 饮食记录 / 文章链路）

- **周报**：`report` 只把**已确认**的 `constraint`/`goal`（默认 `memory_limit=5`，
  上限 10）作为提示词的「长期目标与禁忌」单独一节；`weekly_stats` 仍是唯一数据源，
  覆盖规则（未记录日不是 0、`coverage<1` 不判达标）优先级高于记忆，且记忆读取失败
  只标 `read_ok=false`、不阻断统计。
- **饮食记录**：`intake` 解析阶段不读任何记忆（过敏/忌口不参与食物识别）；确认卡
  通过协调器 `view.proposal.known_constraints` 展示已确认禁忌（`display_only`，
  不阻断/不改写解析）；确认写入后只落 `memory_candidates`（`auto_write=false`），
  `MEMORY_AUTO_WRITE` 也影响不到这条链。
- **文章生成**：content 包明确不注入个人记忆/档案，`test_content_agents.py`
  静态断言 11 个运行时文件 0 次 import `memory` / `services.subject_facts` 等模块。

## 2026-11-17：一餐服务口径修正（覆盖早期说明）

intake记录实际已吃食物，不调用推荐过敏阻断；未选生熟变体是partial待选择而非永久blocked。nutrition新增scope/complete_day，单餐/不完整日不判全天达标；GI不求和。详见docs/288。角色仍默认关闭，本轮使用真实适配器＋既有写回链作隔离验证，没有新增个人工作流run/办公室注册。当前测试数字与环境边界以288为准，旧24项是历史记录。
