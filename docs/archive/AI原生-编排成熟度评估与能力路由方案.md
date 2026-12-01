# AI 原生编排：成熟度评估与「能力路由 + 工具回拉」方案

> 2026-10-14 · **全部结论以代码/DB/运行实据核实**（不采信文档自述）。
> 关联文档：`P2-2与P3-优化设计方案.md`（已完成五阶段）、`AI_NATIVE.md`（四要素盘点）。

---

## 0. 一句话结论

**「请求内怎么答」已经 100% 在 AI 层；「该用哪个功能 + 该向谁要数据」这两件事还没交出去。**
这正是"编排是否完全在 AI 层"问题里缺的那半张拼图。

好消息：**能力路由的引擎（`agent/registry.py`）已经造好、有单测，只差装到车上（接线）**。

---

## 1. 成熟度评估（分层 + 证据）

### 1.1 已交到 AI 层的编排 ✅

| 决策 | 落点 | 证据 |
|---|---|---|
| 请求内路径路由（A/B/C） | `services/mode_router.py` | 真机 trace `route=A_template_local` / `C_direct` / `C_fallback` |
| 失败降级链（本地失败→规则→云端） | mode_router + `llm/router.py` | trace `local_llm_degraded` 字段 |
| 护栏 / 校验 / 事实核查 | `agent/validators/` | trace guard 字段留痕 |
| 飞轮注入（A/C 双路径） | `flywheel.recall_for_injection()` 唯一收口 | trace `flywheel_considered=231, injected=2` |
| 多轮任务状态（建/改/取消卡） | `agent/planner.py` + `tasks/store.py` | 真机 E2E 建卡→改卡→取消 |
| 主动式评估与节流 | `proactive/engine.py` | 浏览器实拍（opt-in→命中→撤回） |
| 模型选择（本地/云端） | `llm/router.py`（唯一咽喉） | token 账本 + deadline 钳制 |

### 1.2 还没交到 AI 层的 ❌

**① 能力选择（功能菜单仍写死在前端/Java）**
- 19 个 `/api/ai/*` 端点 = 19 项功能菜单；前端按钮 → 固定端点 → `orchestrator.process("<name>", ...)` 显式指定 agent（chat.py 十余处 + tasks.py 两处）。
- 聊天框自由文本**不触发任何能力 agent**（实测 `orchestrator.chat` 内无 `_agents` 调度；主路径只有 planner 任务卡拦截）。
- `agent/registry.py` 已具备：12 能力注册表 / `route()` 规则路由（歧义返回 `None` 不硬猜）/ `route_by_rules()` / `tool_schemas()` / `describe()`（能力清单文本，注释写明"可作为模型规划的上下文"）。
  **但生产调用点 = 0**（唯一引用是 orchestrator 用它填 callables 字典；`route`/`tool_schemas`/`describe` 只有单测引用）。

**② 数据获取（工具回拉缺失）**
- Java 每请求推固定快照 `health_snapshot`，AI 被动接收；快照之外的数据（近 7 天晚餐、体重趋势、指标历史、菜谱库）无法按需获取。
- 两处绕过 Java 直读 `health.db` 文件（`nlu_parser` 食物库 fallback、`proactive/engine.py`）——"AI 没有正当取数通道"的补丁式证据。

**③ 语音意图空转**
- `routers/voice.py` prompt 只让模型在 6 类**对话行为**（咨询/订计划/查记录/反馈/闲聊/其他）里选——模型**不知道系统有 12 个能力**。
- 识别结果仅用于前端提示条展示；确认后填回输入框仍走 QA——**意图未驱动任何路由**。

---

## 2. 方案一：能力路由（把"功能选择"交给 AI）

### 2.1 数据流：三级判定，规则先行

```
用户一句话（打字/语音/带图）
    ↓
① 规则路由 registry.route(query)          —— 0 成本、毫秒级
    ├─ 唯一命中 → 直接执行该能力
    └─ 歧义/未命中（不硬猜）↓
② 本地 Ollama + 能力清单 describe()      —— 输出 {capability, slots, confidence}
    ├─ 高置信 → 执行该能力
    └─ 低置信 ↓
③ 现有 QA 主链路（mode_router 照旧，完全不变）

命中能力的产物（结构化计划/分析）→ 仍走既有治理链路：
回滚门 · 任务卡 · 护栏 · trace 留痕（只改"谁来执行"，不改"怎么治理"）
```

**图片场景**：`images` 存在时优先走视觉能力（识别→并入问题），现有 `_augment_with_vision` 逻辑保留，dispatcher 只需把它视为"强制能力信号"。

### 2.2 为什么"规则先行 + 本地模型兜底"，而不是"全云端 function-calling"

- **原理④**：12 个能力是可枚举的，场景词规则更快更稳更便宜（`test_agent_registry.py` 已验证 "孕期食谱→diet / 我想运动→exercise" 等分派正确）。
- **不硬猜**：`route()` 歧义返回 `None` 是既有设计哲学——路由错了用户看到"答非所问"，比明确失败更糟。
- **本地 7B 足够**：语音意图已验证同款任务（12 选 1 + 槽位抽取远小于 7B 能力上限）；全云端 function-calling 每次多一次往返（延迟+成本），且本项目已有本地通道。
- **可归因**：每次 dispatch 决策写 trace（`dispatch_mode/dispatch_capability/dispatch_source/dispatch_confidence`），回答"这次为什么走了/没走能力"。

### 2.3 改动清单（文件级）

| 文件 | 改动 | 说明 |
|---|---|---|
| **新建** `ai_service/agent/dispatcher.py` | `dispatch(message, *, has_images, context) -> DispatchResult` | 三级判定单一收口；规则→本地模型→None；异常兜底返回 None（绝不打断主链路） |
| `ai_service/agent/orchestrator.py` | `chat()` 前置调用 dispatcher | capability 命中 → 调度 `self._agents[name]`，产物并入回答构造；qa 模式行为不变 |
| `ai_service/routers/chat.py` | dispatch 决策写 trace；与 `_attach_task_card` 协调 | 顺序：dispatcher → agent 执行 → planner 挂卡（见 2.4） |
| `ai_service/routers/voice.py` | prompt 升级为"能力清单版" | 把 `registry.describe()` 喂进 prompt；输出 `{capability, slots, normalized_query}`；降级透传不变 |
| `frontend AiConsult.vue` | 意图提示条升级 | "将执行：膳食计划（本地识别）· [确认]"；确认后随消息带 `prefer_capability` 提示（可选） |
| 测试 | `test_dispatcher.py` | 三级判定各态 / 歧义不硬猜 / 异常兜底 / trace 字段；chat 集成测；voice 新输出校验 |

### 2.4 与既有模块的先后顺序（重要，别打架）

```
用户消息
  → 【dispatcher：能力判定】（管"用哪个功能"）
  → 命中 → 执行 agent（管"怎么产出"）
  → 任务型 capability → planner 建卡挂载（管"多轮任务状态"）
  → 未命中 → mode_router QA（planner 任务卡逻辑照旧）
```
dispatcher 在最前、planner 在其后，两者职责不重叠：**dispatcher 选能力，planner 管状态**。

### 2.5 验收标准（真机）

1. "帮我排一周降糖午餐" → **直接触发 diet 能力**出结构化计划 + 任务卡（对比现状：QA 散文）
2. "糖尿病能吃香蕉吗" → 仍走 QA（不误触发能力）
3. "你好" → 闲聊路径不变；闲聊/知识类零回归（全量单测钉住）
4. trace 可回答"为什么走了/没走能力"（`dispatch_*` 字段）
5. 语音："帮我订这周午饭" → 本地识别 `capability=diet` → 前端确认 → 直接执行（不再只是填输入框）

### 2.6 工作量：~2.5 人日（dispatcher 1 + 接线/测试 0.8 + 语音升级 0.7）

---

## 3. 方案二：工具回拉（把"数据获取"交给 AI）

### 3.1 设计

- **Java 暴露内部工具端点** `/internal/tools/*`（只读、`X-Internal-Token` 保护、复用网关鉴权）：
  - `diet-recent?days=7` 近 N 天饮食（含餐次/营养汇总）
  - `exercise-recent?days=30` 运动记录
  - `body-trend?metric=weight&days=90` 体重/血压/血糖趋势
  - `recipe-search?q=` 菜谱库检索
  - `user-profile` 完整档案（现已随快照，一步到位收敛）
- **ai_service 侧** `agent/data_tools.py`：每个数据工具注册为 `tool_schema`（复用 registry 的形态与 `AgentSpec` 模式）。
- **dispatcher/能力执行前按需取数**：如 diet 能力先拉"近 7 天饮食 + 档案"再生成计划，不再依赖固定快照的完整性。
- **消除两处 `health.db` 直读**：`nlu_parser` fallback、`proactive/engine.py` 改调 Java 内部端点（数据源变更不再断链）。

### 3.2 验收

- "我这周晚餐热量是多少" → AI 自己拉数回答（不经快照）
- 主动式评估改用内部端点后行为不变（全量单测钉住）
- Java 换库/换存储对 AI 零影响

### 3.3 工作量：~2 人日（Java 端点 0.8 + AI 侧注册与接线 0.8 + 迁移两处直读 0.4）

---

## 4. 飞轮与数据量（运营维度，非代码）

**现状（核实）**：`qa_samples=237`（231 qa + 6 diet_plan，2026-10-14 回填）；真实 `feedback=2` 条；A/C 双路径注入已通；反馈 UI 在 AiConsult 页。

**三步走**（数据驱动，急不得）：
1. **积累（现在）**：让系统被真实使用——反馈入口已通（👍/👎 + 归因），样本自动入池（写入有脱敏 + 质量门 + 空 func_type 告警）。
2. **二级偏好数据（样本 ~500-1000 条时）**：从 👍/👎 + 归因字段导出偏好对（DPO 格式）；纳入评测集扩充。
3. **三级微调（偏好对 ~1000+ 且评测稳定）**：本地小模型 LoRA 或云端微调；**评测门禁先常态化**——`eval.lint` + `eval.runner`（天花板上限已验证 100%/61 题）挂成定期任务（本环境支持定时自动化），分数掉线告警。

---

## 5. 长期记忆（可选增强）

**现状**：记忆 = 会话内上下文 + 每次请求的派生上下文（BMI/TDEE/今日饮食/近 7 日运动）；**无跨会话的"用户偏好/习惯"层**。

**设计**：从对话与反馈中抽取稳定偏好（不吃香菜 / 晚上运动 / 口味清淡 / 忌口）→ 写入用户画像表 → 每轮经 `user_context` 注入。
- 与飞轮的区别：**飞轮记"答案好不好"，记忆记"用户是谁"**。
- 工作量 ~1 人日（抽取器 + 存储 + 注入 + 测试）。

---

## 6. 优先级与工作量总表

| 优先级 | 事项 | 工作量 | 依赖 | 收益 |
|---|---|---|---|---|
| **P0** | 能力路由接线（含语音升级） | ~2.5 人日 | 无（registry 已就绪） | 补齐"编排在 AI 层"的最后半张拼图：一句话直接触发对应能力 |
| **P1** | 工具回拉（Java `/internal/tools` + AI 数据工具） | ~2 人日 | 无 | AI 按需取数，消除直读瑕疵 |
| P2 | 长期记忆 | ~1 人日 | 无 | "越用越懂你"的另一半 |
| P3 | 飞轮二/三级 | 数据驱动 | 样本/偏好对积累量 | 模型层自我改进 |

**建议顺序：P0 → P1**（两者合起来约 4.5 人日，做完后"AI 原生编排"才算完整闭环：**AI 自己决定做什么、自己去拿数据、自己产出并受治理**）。

---

## 7. 防退化纪律（继承本项目既有原则）

1. **规则先行**：可枚举的问题不交给模型（原理④）；模型的用武之地是"模糊语句 → 能力候选"这一小步。
2. **不硬猜**：不确定就回退 QA/追问，绝不瞎路由。
3. **可归因**：每个 dispatch 决策进 trace；新路径全部有"防漂移"测试。
4. **治理不变量**：能力产物与 QA 产物走**同一条**治理链路（回滚门/护栏/飞轮），不为新路径单独开后门。

---

## 8. 实施记录（2026-10-14 晚 · P0 已交付）

**P0 能力路由——已完成并经三层真机验证：**

| 交付物 | 说明 |
|---|---|
| `agent/dispatcher.py`（新建） | 三级判定（规则→本地模型→回退 QA）+ 参数适配 `build_capability_call` + 文本格式化 `capability_text`；纯函数、可注入，33 项单测 |
| `agent/orchestrator.py` | `chat()` 前置接入 `_try_capability`：判定→执行（复用 `process`，治理链一条不缺席）→产物入回答；与 planner 顺序纪律落地（dispatcher 选能力 → planner 管状态） |
| `routers/chat.py` | 双路径透传 `capability_dispatch` 开关（带图片时关闭） |
| `routers/voice.py` | prompt 升级为能力清单版（`registry.describe()` 喂入），输出 `capability`；前端提示条升级为"将执行：XX" |
| trace | 新增 `dispatch_mode / dispatch_capability / dispatch_source / dispatch_ms` 四字段 |
| `agent/registry.py` | weekly 场景词移除过泛的"本周"（防抢注"帮我订本周降糖午餐计划"） |
| 配置 | `CAPABILITY_DISPATCH_ENABLED` 一键回滚开关 |

**真机证据（2026-10-14 23:31-23:39）：**
- 直连 + 全栈（Java SSE）+ 浏览器实拍三层全通：`帮我订本周降糖午餐计划` → `route=capability_diet`，结构化膳食方案（含糖尿病定制提示"低GI控血糖"）+ 任务卡 v1 同屏出现；dispatch 判定 `local_llm 1.1~1.5s`、执行总耗时 7.6~29s
- 不误触发：`糖尿病能吃香蕉吗` → `no_signal` 快路径 0ms → QA；`周二换成蒸鱼`（活跃任务）→ `skip/task_edit` 让行 planner，卡片 v2 周二=蒸鱼
- 语音：`帮我订一下这周的午饭` → `capability=diet`（本地模型）
- 全量回归 **685 passed / 0 failed**（+33 新测试）

**顺带完成——知识库填充（用户要求"多填充一点"）：**
- 新脚本 `scripts/fill_knowledge_v2.py`（幂等）：kb_literature **0→6**（限钠降压/纤维/地中海/老年蛋白/运动量/添加糖，含来源）、kb_crowd 10→16（孕期分期/老年肌少症/青少年/健身分期/减重/哺乳期）、kb_food 15→20（水果吃法/隐形盐/加餐/烹调/早餐范例）、kb_guide 20→24（餐盘量化/营养标签/误区/外食）
- 非模板内容 45 → 66 条（+47%）

**顺带修复 2 个存量 bug（均为实据发现）：**
1. **knowledge_router 合并排序静默失效**：hybrid 结果只有 RRF `score` 无 `similarity`，`sort(key=-x.get("similarity",0))` 全按 0 排序 → 候选池按集合顺序截断、后面的库整体被砍。修复后"营养标签怎么看"首条即命中新条目。
2. **weekly 场景词"本周"过泛**：会把"帮我订**本周**降糖午餐计划"抢成周报（规则命中后绕过一切判断）。移除后该类请求交给 tier2 由模型裁决。

**下一步（未做，待拍板）：P1 工具回拉**（Java `/internal/tools/*` + AI 数据工具注册），完成后"AI 自己决定做什么 → 自己去拿数据 → 自己产出并受治理"闭环彻底完整。

---

## 9. 实施记录（2026-10-15 凌晨 · P1 已交付）

**P1 工具回拉——AI 按需向 Java 拉数据，两条 health.db 直读全部消除：**

| 交付物 | 说明 |
|---|---|
| `InternalToolsController.java`（backend-health，新建） | 6 个只读内部端点：`user-profile`（含过敏/忌口/口味——快照里没有的字段）/ `diet-recent`（逐餐营养明细）/ `exercise-recent`（含 approved 汇总）/ `body-trend` / `recipe-search` / `foods`（全量成分库）；每方法校验 `X-Internal-Token`（密钥空=拒绝）；days/limit 强制钳制 |
| `SecurityConfig.java` | 放行 `/api/internal/**`（不走 JWT，由控制器自校验内部令牌） |
| `agent/data_tools.py`（ai_service，新建） | 出站 HTTP 层：X-Internal-Token + X-Trace-Id 透传、8s 超时、失败返回 None 降级；6 个工具函数 + `tool_schemas()`（function-calling 形态，供模型自主调用）；13 项单测 |
| `proactive/engine.py` | **直读 #1 消除**：规则取数全部改经 data_tools（可注入假 provider，测试重写）；工具不可用→评估整体跳过 |
| `agent/nlu_parser.py` | **直读 #2 消除**：食物库加载链从`直读 health.db`改为`本地 food.db → Java 工具端点`（实测从工具加载 1149 条、模糊匹配正常） |
| `agent/orchestrator.py` | 能力执行**按需补数** `_fill_missing_capability_data`：快照缺 today_diet_total/recent_exercise 时经工具补拉（只填空白绝不覆盖；形状映射对齐 Java 快照键名；零值不填防空文本） |

**真机证据（2026-10-15 00:0x）：**
- 端点直测：user-profile 返回完整档案（crowd_type=糖尿病/忌口/过敏）、foods 1149 条、recipe-search 命中"清蒸鲈鱼"；无令牌/错令牌 → **401** ✓
- **空快照能力执行**（最终验收）：`health_snapshot={}` 发"帮我订本周降糖午餐计划" → `route=capability_diet` 且输出完整结构化方案 —— 数据全程由 AI 经工具按需拉取 ✓
- 补数层：今日无餐 → 不填 0 值（无"0.0kcal"幻觉文本）；运动补拉键名 `total_calories_burned` 对齐 ✓
- 主动式 E2E 回归：工具取数后行为不变（admin 运动间隙 / test001 碳水连续）✓
- 全量回归 **705 passed / 0 failed**（+3 净新测试）

**调试中抓到的两个形状错配（已修）：**
1. `total_calories` vs `total_calories_burned` —— 错一个词，派生文本就显示"约消耗 0kcal"（静默失败）；
2. 今日无餐时填 0 值 → 派生文本出现"今日合计：0.0kcal"（含义错误：没记录≠没吃）。

**至此闭环完整**：AI 自己决定做什么（P0 能力路由）→ 自己去拿数据（P1 工具回拉）→ 自己产出并受治理（回滚门/护栏/飞轮）。
