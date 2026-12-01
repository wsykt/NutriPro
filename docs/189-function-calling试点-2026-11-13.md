# 189 · function-calling 试点（WP-06，默认关闭，2026-11-13）

## 1. 结论

WP-06 已落地，**出厂关闭**；**不推广**，保持关闭。

- 试点的定位是**决策补位**：只在 `dispatcher` 的第二级判定（本地模型 + 能力清单）
  明确判 `none` 之后问一次模型；规则命中与②已判出能力时一律直接返回，
  试点**不可能覆盖**既有判定。
- 模型的输出按白名单校验：只认 5 个可调度能力，只接受 `goal` 一个参数；
  写回工具（`add_diet_record` / `add_exercise_record`）不在目录里，
  本模块也不执行任何工具，AI 帮记仍是 docs/184 的"提议 → 确认 → 落库"。
- 20 条基线 A/B 实测（真实本地 7B，开关关/开各跑一遍）：**判定 20/20 一致，
  试点实际补位 0 次**；唯一代价是②弃权的那 1 条消息多等约 3.5s。
- 不推广的直接原因：本地 7B 的"选工具"没有超过现有能力清单 prompt
  （可达消息上与② 8 条一致、2 条不同、1 条弃权，其中 1 条明显判错），
  而②在本基线里几乎不弃权，试点没有可补的空白，只剩延迟与 token 成本。

## 2. 验收口径对照（docs/181 WP-06）

| 口径 | 结果 | 证据 |
|---|---|---|
| 开关默认关闭；关闭时行为与现状一致 | 通过 | 出厂 `false`；关闭时 dispatcher 先读开关、连试点模块都不导入；判定返回到②构造的同一个 `DispatchResult`；`test_switch_is_off_by_default` / `test_off_makes_zero_pilot_calls`；全量单测 2820 通过 |
| 开启后 20 条基线结果与规则版一致或更优；无越权工具调用 | 通过（一致，无越权；无更优） | §6.2 A/B：20/20 判定一致；§6.3 目录只有 5 个可调度能力，越界名（`article`/`judge`/`add_diet_record` 等）全部被拒 |
| 工具调用失败回退规则路由，不向用户暴露异常 | 通过 | 超时/坏 JSON/空结论/越界/低置信/任意异常都返回 `None`，dispatch 保持②的原判定；`test_pilot_error_falls_back_to_level2` 等 |
| 报告给出成本/延迟对比与是否继续推广的结论 | 通过 | §7 / §8 |

## 3. 开关与配置

`ai_service/config/settings.py` 新增 4 个键，全部出厂关闭/保守：

| 键 | 默认 | 作用 |
|---|---|---|
| `FUNCTION_CALLING_PILOT_ENABLED` | `false` | 总开关。关闭时 dispatcher 不导入试点模块、不建目录、不发请求 |
| `FUNCTION_CALLING_TIMEOUT` | `6`（秒） | 单次"选工具"的超时上限；实际取它与调用方剩余预算的较小值 |
| `FUNCTION_CALLING_MIN_CONFIDENCE` | `0.6` | 低于此置信度按"无结论"处理（与②的 `_MIN_CONFIDENCE` 同值） |
| `FUNCTION_CALLING_MODE` | `local` | 试点用的模型通道；只影响这一次调用，不改全局 `LLM_MODE` |

试验方式：在 `ai_service/.env` 设 `FUNCTION_CALLING_PILOT_ENABLED=true` 后重启服务。
环境变量在进程启动时读取；运行期把 `settings.FUNCTION_CALLING_PILOT_ENABLED`
改回 `False` 也会立即生效（`pilot_enabled()` 每次现读），单测即用这一点做开关切换。

## 4. 改动清单

| 文件 | 改动 | 关闭时影响 |
|---|---|---|
| `ai_service/agent/function_calling.py`（新增） | 试点全部逻辑：工具目录、选择 prompt、严格解析、白名单校验、超时/异常回退；模块顶层只依赖 stdlib | 不被导入 |
| `ai_service/agent/registry.py` | 新增 `selection_schemas(names)`：导出"选择型"工具描述，只含 `name/description/parameters{goal}`；`tool_schemas()` 与 `AgentSpec.tool_schema()` 未改 | 新方法不被调用，既有导出逐字不变 |
| `ai_service/agent/dispatcher.py` | ②的 `return` 改为先存 `level2`，在②之后增加一段补位；补位前先读开关 | 只在②"明确判 none"的路径上多一次 `settings` 属性读取；返回值仍是②的同一对象；**不导入试点模块、不发请求** |
| `ai_service/config/settings.py` | 新增上述 4 个配置项 | 只新增属性，不改既有键 |
| `ai_service/tests/unit/test_function_calling_pilot.py`（新增） | 33 条：开关、目录、校验、接线、20 条基线一致性与补位 | 不参与运行期 |
| `ai_service/agent/orchestrator.py` | **未改** | 无 |

`orchestrator.py` 没改是刻意的：chat 的能力判定已经在
`_try_capability → dispatcher.dispatch()` 收口，试点接在 dispatch 内部即可覆盖
同一条请求路径；不动 orchestrator 就没有"共享交接口"的回归面。
WP-04 的取数工具（`data_tools.py`）和两段式写回（`write_intent.py` /
`connector_write.py` / `builtins.py` / `InternalWriteToolsController`）**一个字节未动**。

## 5. 关键设计

### 5.1 位置：放在②之后，只补空白

首版实现把试点放在②**之前**，用同一批 20 条直测后发现：

- 11 条会进入②的消息里，试点 8 条与②一致、1 条弃权，另有 2 条给出不同能力；
- 其中「帮我安排一下这周的饭菜」被判成 `weekly`（周报），而②判 `diet`（食谱）——
  **把现网判对的改错了**；
- 「运动后吃什么好」判 `nutrition`，②判 `diet`，属可辩但不占优。

这与 docs/181"不能比规则版更差"直接冲突。因此改为：

```
规则唯一命中 ──► 直接返回（试点不可见）
      │
      ├─ 无行动信号 ──► QA（试点不可见）
      │
      └─ ② 本地模型
             ├─ 判出能力 ──► 直接返回（试点不可见）
             ├─ 超时/异常 ──► QA（试点不补位，不追加等待）
             └─ 明确判 none ──► 试点（开关打开时）──► 补位或 QA
```

这样"不更差"是结构性的：试点只能在②本来就回答"不做"的位置上加东西。

### 5.2 目录：5 个可调度能力，只暴露 goal

`registry.selection_schemas(DISPATCHABLE)` 导出 `diet / exercise / food_recommend /
nutrition / weekly` 五个工具，每个工具的 `parameters` 只有可选的 `goal`。
`user_id`、`user_profile`、`health_snapshot`、日期、份量等执行参数一律不暴露，
由 `dispatcher.build_capability_call` 用服务端已核实的快照填 —— 模型没有伪造档案的入口。

内部流水线能力（`judge` / `voice` / `food_audit` / `article` / `reflect*` /
`nlu_parse`）和写回工具都不在目录里；`DISPATCHABLE` 之外的名字即使模型编出来，
也会在解析层被丢弃。

### 5.3 校验与回退矩阵

| 模型输出/状态 | 处理 | 用户可见结果 |
|---|---|---|
| 合法工具 + 置信度 ≥ 0.6 | 采用，`source=function_calling` | 与②判出能力相同（走 `process()` 全治理链） |
| 目录外工具（含 `add_*`） | 丢弃 + `warning` 日志 | 保持②的 QA |
| 置信度 < 0.6 | 丢弃 | 保持②的 QA |
| `none` / 空 / 非 JSON | 丢弃 | 保持②的 QA |
| `arguments` 里的执行参数 | 只取 `goal`，其余丢弃 | 不受影响 |
| 超时 / 网络 / 额度 / 任意异常 | 捕获，记 info 日志 | 保持②的 QA，不暴露异常 |
| ② 本身超时/异常 | 不进试点 | 保持既有 `local_error → QA` |

解析层同时兼容 `{"tool": ...}` 与原生 `{"function": {"name": ..., "arguments": ...}}`
两种形态，将来接 `tools=` 通道时解析不用重写。

### 5.4 写回边界

试点目录里没有写工具，`function_calling.py` 不 import `connectors`、不调用
`write_intent`、不触碰 `builtins`。即使模型输出 `add_diet_record`，
`parse_plan` 直接拒绝（单测 `test_parse_rejects_out_of_catalog_tool` 覆盖）。
function-calling 不构成"模型直接写库"的通道。

## 6. 验证

### 6.1 关闭状态

| 验证 | 结果 |
|---|---|
| 出厂默认 | `settings.FUNCTION_CALLING_PILOT_ENABLED is False`；`pilot_enabled() is False` |
| 关闭时零试点调用 | 把 `plan_tool_call` 替换成一调用就抛断言 → dispatch 正常返回，②只被调用 1 次（试点没有额外调用） |
| 规则命中/无信号 | 试点函数被替换成"调用即失败" → 判定仍是 `rule` / `no_signal` |
| 20 条基线（关闭） | 与改造前的三级判定逐条一致（§6.2 的"开关关"列） |
| 全量 AI 单测 | `python -m pytest tests/unit -q` → **2820 passed**（含新增 33 条） |

关闭时 dispatcher 的返回值是②构造的同一个对象；新增代码只做两次布尔判断
（`level2.mode/source`、`settings` 属性），不导入试点模块、不读盘、不联网。

### 6.2 开启后 20 条基线（真实本地模型 A/B）

方法：同一进程、同一注册表，`FUNCTION_CALLING_PILOT_ENABLED` 关/开各跑一遍
`dispatch()`，记录能力、来源、置信度与耗时。模型为本机 Ollama 7B（`LLM_MODE=local`），
预热后再计时。

| # | 用户原话 | 规则层 | ②（能力/置信） | 试点直测 | 开关关 | 开关开 | 变？ |
|---|---|---|---|---|---|---|---|
| 1 | 帮我安排一下这周的饭菜 | — | diet/1.0 | weekly/1.0 | diet/local_llm | diet/local_llm | 否 |
| 2 | 给我制定一份减脂食谱 | diet | diet/1.0 | 弃权 | diet/rule | diet/rule | 否 |
| 3 | 帮我排一周降糖午餐 | — | diet/1.0 | diet/1.0 | diet/local_llm | diet/local_llm | 否 |
| 4 | 我想运动一下 | exercise | exercise/1.0 | exercise/1.0 | exercise/rule | exercise/rule | 否 |
| 5 | 运动后吃什么好 | — | diet/0.8 | nutrition/0.8 | diet/local_llm | diet/local_llm | 否 |
| 6 | 帮我写一篇关于蛋白质的科普 | — | 无/0.0 | 弃权 | QA/local_llm | QA/local_llm | 否 |
| 7 | 今天天气怎么样 | — | 无/0.0 | 弃权 | QA/no_signal | QA/no_signal | 否 |
| 8 | 我昨天吃了什么 | — | 无/0.0 | 弃权 | QA/no_signal | QA/no_signal | 否 |
| 9 | 帮我分析一下今天的营养 | nutrition | nutrition/1.0 | nutrition/1.0 | nutrition/rule | nutrition/rule | 否 |
| 10 | 有适合糖尿病的一周食谱吗 | — | diet/1.0 | 弃权 | diet/local_llm | diet/local_llm | 否 |
| 11 | 帮我推荐几个菜 | — | food_recommend/1.0 | food_recommend/1.0 | food_recommend/local_llm | food_recommend/local_llm | 否 |
| 12 | 冰箱里有鸡蛋和西红柿，做什么菜 | — | food_recommend/1.0 | food_recommend/1.0 | food_recommend/local_llm | food_recommend/local_llm | 否 |
| 13 | 帮我出个一周运动计划 | exercise | exercise/1.0 | weekly/1.0 | exercise/rule | exercise/rule | 否 |
| 14 | 我想减脂，怎么吃比较好 | — | diet/1.0 | diet/1.0 | diet/local_llm | diet/local_llm | 否 |
| 15 | 帮我总结这周 | — | weekly/1.0 | weekly/1.0 | weekly/local_llm | weekly/local_llm | 否 |
| 16 | 帮我生成周报 | weekly | weekly/1.0 | weekly/1.0 | weekly/rule | weekly/rule | 否 |
| 17 | 早上吃了两个鸡蛋 | — | 无/0.0 | nutrition/0.8 | QA/no_signal | QA/no_signal | 否 |
| 18 | 帮我订一份孕妇餐 | — | diet/1.0 | diet/1.0 | diet/local_llm | diet/local_llm | 否 |
| 19 | 帮我看看今天吃了多少热量 | — | nutrition/1.0 | nutrition/1.0 | nutrition/local_llm | nutrition/local_llm | 否 |
| 20 | 推荐一份增肌的高蛋白食谱 | diet | diet/1.0 | diet/1.0 | diet/rule | diet/rule | 否 |

读法：

- **判定 20/20 一致，试点实际补位 0 次**（`source=function_calling` 出现 0 次）。
  原因是②在这 20 条里只弃权 1 条（#6），而试点在那条上也弃权（目录里没有
  文章/科普工具），所以没有可补的空白。
- 试点直测（不经过 dispatch、直接问规划器）15 条给出工具、5 条弃权；
  与②不一致的 6 条里，4 条发生在规则已命中或无信号的位置，试点实际不会被调用。
- #1 与 #13 是"若把试点前置就会改坏"的反例，也是§5.1 的改位依据；
  #5 属可辩（`nutrition` vs `diet`）；#17 的 `nutrition` 在无信号门就被挡住。

### 6.3 越权与写回红线

| 断言 | 结果 |
|---|---|
| 目录只含 `DISPATCHABLE` 的 5 项 | 通过（`test_catalog_only_dispatchable_and_selection_only`） |
| 目录不含写工具/内部流水线能力 | 通过（`test_catalog_excludes_write_and_internal_tools`） |
| prompt 里不出现 `user_id` / `client_token` / `health_snapshot` / `food_id` / `add_*` | 通过（`test_prompt_contains_no_write_or_identity_params`） |
| 模型编造 `add_diet_record` 等名字 | 拒绝（参数化 6 个越界名） |
| `arguments` 里夹带 `user_id`/`food_id`/`record_date` | 只保留 `goal`，其余丢弃 |
| 失败不向用户暴露异常 | 超时/异常回退②原判定；`test_pilot_error_falls_back_to_level2` |

## 7. 成本 / 延迟对比

本地 7B 单次判定实测（预热后、同一台机器、同一进程）：

| 层 | 样本 | P50 | 范围 | 提示词 | 计费 |
|---|---|---|---|---|---|
| 规则层 | 20 | 0 ms | 0–6 ms | 无 | 0 |
| ② 能力清单 | 11（真正调用模型的） | 3467 ms | 3358–3844 ms | 557 字符 | 本地，无 API 费用；token 未计量 |
| 试点规划 | 15（给出工具的） | 3588 ms | 3200–4908 ms | 1649 字符（含 1031 字符目录） | 本地，无 API 费用；token 未计量 |

端到端（20 条 A/B）：

| 指标 | 开关关 | 开关开 |
|---|---|---|
| 判定一致数 | — | 20/20 |
| 试点补位次数 | — | 0 |
| P50 | 3102 ms | 3001 ms（噪声级差异） |
| 最大 | 3421 ms | 6622 ms（②弃权的 #6：3130 → 6622，**+3.5s**） |

成本口径说明：

- 本地 Ollama 不计费，**API 费用 = 0**；但 router 的本地路径不记 token，
  因此 **token 成本记 `unknown`，不记 0**。
- 试点 prompt 比②大约 3 倍（1649 vs 557 字符），若切到云端会造成可观的
  input token 增量；**云端模式的费用与延迟本次未测**（见§9）。
- 试点只在②弃权的消息上增加延迟，但这类消息本来就要走 QA，"+3.5s"是纯增量。

## 8. 是否继续推广

**不推广，保持默认关闭。** 依据：

1. **没有增益**：20 条基线里②只弃权 1 条，试点 0 次有效补位；
   真实流量是否还有②弃权且试点能判对的空白，本次没有采样依据。
2. **质量未超过现状**：可达消息上试点与② 8 条一致、2 条不同、1 条弃权；
   #1 的 `weekly` 是明确错判，说明"工具 schema"本身并不会让 7B 更会选。
3. **有确定成本**：②弃权消息 +3.5s；prompt 约为②的 3 倍；多一次模型调用。
4. 推广前至少要补齐：原生 `tools=` 通道、云端模式实测成本、真实流量
   （而不是 20 条构造基线）上"②弃权且试点判对"的样本量、以及试点与②的盲评。

保留开关的价值：设施已经在位（目录、校验、回退、trace 源标记），
换更强模型或更小 schema 后可以直接做同一套 A/B，不需要再改 dispatcher。

## 9. 缺口

1. **原生 function-calling 未接**：本试点走的是 schema 约束的 JSON 工具调用，
   不是 OpenAI `tools=` 原生通道。`llm/router.py` 没有 tools 透传，改它会影响
   所有链路（超出本包范围）。解析层已兼容原生 `tool_calls` 形态，接通道时只改调用层。
2. **只测了本地 7B**：云端模式的成本/延迟/质量全部未测，token 增量记 `unknown`。
3. **基线是构造的 20 条**：未覆盖真实用户流量，不能据此推断线上补位率。
4. **goal 只做了截断**：非敏感人群仍可能出现"目标幻觉"（与②同口径）；
   敏感人群的 `sanitize_goal_for_crowd` / `goal_grounded_in_message` 仍在
   `_try_capability` 生效，试点没有绕过。
5. **观测粒度**：trace 只记 `dispatch_source=function_calling`，未记录模型原始
   tool 名与 arguments（避免把用户原话细节写进日志）；排查时需要临时开 debug 日志。
6. **语音/短预算路径**：`allow_local=False` 的调用方不会触发试点；
   调用方传入更紧的 `timeout` 时，试点超时会跟着收紧（取较小值）。
7. **文档索引未动**：`docs/00` / `docs/03` / `docs/04` 留给 WP-10 收口；
   本文件是唯一入口。

## 10. 复现

```powershell
cd ai_service
# 关闭状态（默认）：全量单测
python -m pytest tests/unit -q

# 只跑试点相关
python -m pytest tests/unit/test_function_calling_pilot.py tests/unit/test_dispatcher.py -q

# 开启后手动观察（本地模型）
$env:FUNCTION_CALLING_PILOT_ENABLED="true"
python -m pytest tests/unit/test_function_calling_pilot.py -q
```

`test_function_calling_pilot.py` 里的 20 条基线与 `test_baseline_parity_when_pilot_abstains`
是可执行的回归门禁：任何让"开关打开（模型弃权）"与"开关关闭"判定不一致的改动都会失败。
