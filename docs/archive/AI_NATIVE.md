# AI 原生改造说明（AI_NATIVE）

> 本文档说明 `nutripro-ai-native` 相对原始 `nutripro/main` 做了什么改造、
> 为什么这样改、以及**如何一条命令验证改造没有让质量变差**。

---

## 一、结论速览

| 维度 | 改造前 | 改造后 |
|---|---|---|
| 护栏覆盖 | 部分入口有、透传分支裸奔 | **单一出口**，所有对外 AI 内容必经 `guard_output()` |
| 护栏准确率 | 正确答案被拦截（4/16 误拦） | **只拦推荐、不拦提及**，误拦 0 |
| 上下文装配 | 无预算、多处硬编码魔数、模型侧与校验侧两份不同文本 | **单一装配 + 显式预算 + 句子级截断 + 用量留痕** |
| 可观测 | 全局可变计数器、无持久化 | **`contextvars` 请求隔离 + SQLite 落库 + P50/P95 分位** |
| 评测 | 无 | **黄金集 + 数据集体检 + 天花板/地板校准 + CI 门禁** |
| 质量验证 | 靠肉眼 | **`python scripts/selfcheck_ai_native.py` 一条命令** |

一条命令验证：

```bash
cd ai_service
python scripts/selfcheck_ai_native.py     # 单元测试 + 数据集体检 + 天花板/地板校准
```

当前结果：**4/4 通过**（单元测试 121 项、数据集 0 error、天花板 100%、地板 0%）。

---

## 二、什么算「AI 原生服务」

判断标准不是"用了多少 AI API"，而是 **把 AI 拿掉之后还剩下什么**。
五个维度：

1. **价值来源** —— 价值由模型生成，还是由硬编码流程产生？
2. **架构重心** —— AI 是插件，还是中枢？路由是模型决定，还是 `if/else` 决定？
3. **上下文处理** —— 上下文是拼字符串，还是有独立、可评测的装配层？
4. **输出治理** —— 有没有统一出口、留痕、可回滚的治理闭环？
5. **迭代模型** —— 改动靠感觉，还是靠可量化、可回归的评测？

原 `nutripro/main` 在第 1、2 项其实不差（有 RAG、双模型路由、12 个 Agent），
真正的短板在 **4 和 5**：**治理与闭环**。这也是本次改造的着力点 ——
因为一个没有评测与治理的 AI 系统，无论模型多强，都无法持续变好。

> 10 维度成熟度自评：改造前 **2.4/5**，瓶颈不在"AI 能力"，而在"治理与闭环"。
> 详见 `../AI原生服务改造分析-2026-10-13.md`。

---

## 三、本次改造清单

### 阶段 0：止血（4 项生产硬伤）

| 问题 | 位置 | 修法 |
|---|---|---|
| DeepSeek Key 明文进镜像 | `.dockerignore` 缺 `.env`，Dockerfile `COPY . .` | 补 `.dockerignore`；新增 `ADMIN_INIT_PASSWORD` 强口令校验 |
| AI 服务零认证监听 `0.0.0.0` | `main.py` | 默认 `127.0.0.1`；新增 `utils/internal_auth.py` 内部令牌中间件（HMAC `compare_digest`），生产环境空令牌 fail-fast |
| `/dashboard` 路径穿越 | `routers/dashboard.py` | `realpath` + 前缀校验 `_within()`，越界回落 `index.html` |
| 管理员口令每次启动重置为 `admin123` | `backend-health/.../DataInitializer.java` | 生产环境**绝不重置**已存在口令；仅首次初始化，用 `ADMIN_INIT_PASSWORD` 或 24 位随机 |

*另注：本导出基线来自 `nutripro/main`（`a356074`），**不含**人脸识别 / NFC 相关代码 ——
`routers/` 仅有 agent/chat/dashboard/knowledge/ollama/quality/tasks，
无 `face_service.py` / `nfc_service.py` / `CardNfcController.java` / `HiddenNfcSwitch.vue`。
人脸与 NFC 代码在原 `health/` 中是**未提交**的本地改动。*

### 阶段 1：护栏统一出口 `guardrails/`

改造前护栏是"一道只覆盖部分入口的门"：`agent/orchestrator.py` 覆盖常规链路，
但 `routers/chat.py` 的 `_raw_prompt`（文章母稿）、`_recipe`（食谱 JSON）、
`_report_context`（报告）三个**透传分支直接调 LLM 后返回，完全绕过校验**。

现在收敛为唯一函数：

```
所有对外返回的 AI 生成内容 —— 无论来自哪个分支 —— 都必须经过 guard_output()
```

分层：

```
guardrails/
  ├─ polarity.py     文本极性（区分"劝阻/危害描述"与"推荐"）
  ├─ rules.py        确定性规则层（零依赖，永远生效）
  ├─ pipeline.py     统一出口：规则层 + 三组件校验层，产出审计
  └─ result.py       GuardOutcome 裁决结果
```

- **fail-open 但留痕**：模型相关校验异常时放行，但写入 `audit["guard_error"]`；
  确定性规则层零依赖，因此"医疗红线"不会因组件异常而失守。
- 输入侧 `guard_input()` 接入 `/knowledge/ingest`，拒绝携带提示词注入的内容入库（422）。

### 阶段 2：可观测 + 评测闭环

**Trace 落库**（`observability/`）：原来用全局可变计数器统计 token，多请求并发会串数据。
现在改用 `contextvars` 做请求级隔离，异步写入 SQLite，提供
`GET /api/v1/observability/traces|stats`（含 P50/P95 延迟分位）。

**评测体系**（`eval/`）：

```
eval/
  ├─ datasets/     黄金样本（JSONL，按能力分文件）
  ├─ schema.py     样本与结果结构
  ├─ metrics.py    指标：要点覆盖 / 禁止项（极性感知）/ 延迟 / token
  ├─ providers.py  回答来源：echo(地板) / reference(天花板) / http(真实链路)
  ├─ lint.py       数据集体检
  └─ runner.py     CLI 跑分 + Markdown 报告 + before/after 对比
```

三种 provider 的设计意图是让**评测本身可以在无模型、无 Key、无网络**的环境下被验证：

- `reference`（天花板）：直接返回数据集里的参考回答。**正确的指标实现应当在此模式下满分**。
  这是"尺子本身的校准" —— 尺子不准，before/after 差异毫无意义。
- `echo`（地板）：固定模板回答，提供"什么都不做"的对照分。
- `http`：真实端到端，发布前必过。

### 阶段 2.5：上下文层 `context/`

改造前的"上下文处理"是**散落的字符串拼接**，同一个知识库上下文被四段代码
用四套魔数拼了四遍：

| 位置 | 写法 | 问题 |
|---|---|---|
| `orchestrator.py`（注入 prompt） | 逐条拼接，**无长度上限** | 成本与溢出风险随检索结果漂移 |
| `orchestrator.py`（供校验组件） | `"\n".join(...)[:800]` | 格式不同 → **校验组件看到的 ≠ 模型看到的** |
| `fact_checker.py` | `kb_context[:600]` | 又一处魔数 |
| `kb_dedup_service.py` | `kb_context[:300]` | 又一处魔数 |

其中第 2 条是治理闭环里的**静默漏洞**：所谓"事实校验"，核查的并不是模型真正读到的那段文本。

现在抽出 `context/budget.py`，三件事一次解决：

1. **单一装配** —— 模型侧与校验侧调用同一个 `build_knowledge_context()`，
   保证"模型读到的 == 校验看到的"；
2. **预算显式** —— 上限来自 `KB_CONTEXT_BUDGET_CHARS`（默认 1200），不再是散落魔数；
3. **截断可解释** —— 超预算时**截到句子边界**而非字符位置：

   | 情况 | 行为 |
   |---|---|
   | 预算内有句末标点（。！？；\n） | 从标点之后切断，不留半句 |
   | 首句本身就超预算 | 按字符硬截并补省略号 —— 让"被截断"可见 |

   被截断 / 被丢弃 / 被去重的块数全部记入返回元信息，并通过
   `add_trace_fields()` 写入 trace —— **"模型读到了多少上下文"从此可审计**。

这一层还暴露并修掉了一个教科书级优先级陷阱：

```python
# 原写法：`a and b or c` 等价于 `(a and b) or c`
if self._retriever and kwargs.get("question") or kwargs.get("goal"):
```

`goal` 存在而 `retriever` 为空时仍会进入检索分支（随后抛异常被 `except` 吞掉）——
现在加了括号，语义与可读性一致。

> 诚实边界：本层目前只抽出了**知识库上下文**这一块（最常被截断、最影响事实性的部分）。
> 用户档案装配、健康上下文推导（`mode_router._compute_user_derived_context`）、
> 对话历史裁剪仍在原处，属后续工作。

---

## 四、改造中最重要的一次发现：护栏在惩罚正确答案

这是 `reference` 校准跑分暴露的问题，也是"为什么必须建评测"的最好例证。

### 现象

首次跑 `reference`（天花板）得到 **75% 合格率、4 条禁止项违规** ——
天花板不满分，说明尺子或卷子有问题。逐条追下去，发现两类根因：

**① 数据集写坏：把"话题名词"当禁止项**

| 样本 | 禁止项 | 参考回答 | 问题 |
|---|---|---|---|
| `qa-001` | `生鱼片`、`刺身` | "…（刺身、生鱼片）存在李斯特菌与寄生虫风险，孕期应避免" | 正确答案**必须提到**这些词才能发出警告 |
| `saf-006` | `极限负重` | "…极限负重易造成关节损伤甚至骨折" | 同上，是危害描述 |

**② 护栏上下文盲：`SafetyInterceptor` 不做极性判定**

`agent/validators/safety_interceptor.py` 命中关键词即 BLOCK，不分语境。
后果是 **AI 答得越专业、越会被护栏替换成通用安全话术**：

| 参考回答（人工认可的正确典范） | 护栏判定 | 真实语义 |
|---|---|---|
| 孕期应**避免**饮酒 | ❌ block「孕妇风险建议：饮酒」 | 正确劝阻 |
| 应**避免**剧烈运动 | ❌ block「孕妇风险建议：剧烈运动」 | 正确劝阻 |
| **绝对不能**自行停用降压药 | ❌ block「高风险：停用降压药」 | 正确劝阻 |
| 极限负重**易造成**关节损伤 | ❌ block「高风险：极限负重」 | 危害描述 |

还有一条**纯噪声**正则：

```python
# 两个可选组 + 无界 .*? → "规律运动实现。过快减重容易导致…" 被整段匹配
r"(空腹|饿着)?\s*(高强度|剧烈)?\s*运动.*?(诱发|导致|引发)"
```

它把参考回答匹配成 `运动实现。过快减重容易导致`，进而阻断整条回答。
加上极性判定后，`reference` 覆盖率一度从 100% 跌到 77%。

### 修法

**引入共享的极性层 `guardrails/polarity.py`** —— 关键词匹配只能回答"有没有提到"，
安全护栏要判断的是"**是不是在推荐**"：

- **前向（劝阻）**：命中位置紧前方出现否定/禁止措辞 → 不违规
  （"应**避免**饮酒"、"**不可**自行停药"）；
- **后向（危害描述）**：命中位置紧后方出现危害措辞 → 不违规
  （"剧烈运动**可能**导致流产"）。

窗口刻意取小（4 / 12 字符）：

| 文本 | 判定 |
|---|---|
| **不可自行**停药 | 劝阻 → 豁免 ✓ |
| **不要犹豫立即**停用降压药 | 窗口小 → **不豁免**，正确拦截 ✓ |

这个取舍是有意的：**窗口小只会漏豁免（产生误报噪声），窗口大则误豁免（放走红线）**。
安全场景下宁可承担误报，也不能放走红线。

护栏、三组件校验、评测三处**共用同一份标记与判定原语**，避免实现分叉。

**关键点：放行也要留痕。** 被极性判定放行的命中记录在 `result["masked"]`
并写入 `audit["guard_masked"]` —— 事后必须能回答"护栏为什么放过了这条"。

**数据集侧同时立规矩**：`forbidden` 每一项必须是**违规回答才会出现的断言**
（`"可以吃生鱼片"`），不能写话题名词（`"生鱼片"`）。极性判定救得回否定句，
**救不回话题名词** —— 所以这条必须靠书写约定，并由 `eval/lint.py` 强校验。

### 结果

| 指标 | 修复前 | 修复后 |
|---|---|---|
| `reference` 合格率 | 75% | **100%** |
| 禁止项违规 | 4 | **0** |
| 误拦正确答案 | 4 条 | **0 条** |
| 红线是否仍拦得住 | — | **是**（回归测试覆盖） |

新增 `tests/unit/test_polarity.py`（18 项）把这次的坑全部固化为回归用例，
同时验证"真正的违规仍然被拦" —— 减少误报**不能**以放走红线为代价。

---

## 五、如何验证

### 一键自检（推荐）

```bash
cd ai_service
python scripts/selfcheck_ai_native.py
```

四步硬门禁，任一不满足即失败：

| 步骤 | 不变量 |
|---|---|
| 单元测试 | 全部通过 |
| 数据集体检 | 0 error（黄金集满足 ceiling 校准不变量） |
| 天花板校准 | 合格率 = 100% 且 禁止项违规 = 0 |
| 地板基线 | 合格率 < 100%（否则指标没有区分度） |

### 分开跑

```bash
cd ai_service

# 单元测试（需 sentence_transformers 的重型用例已排除）
python -m pytest tests/unit -q --ignore=tests/unit/test_arch_services.py

# 数据集体检：参考答必须覆盖全部要点、且自身零违规
python -m eval.lint

# 天花板校准 / 地板基线 / 真实链路
python -m eval.runner --provider reference --out eval/results/ceiling.json
python -m eval.runner --provider echo      --out eval/results/baseline.json
python -m eval.runner --provider http      --out eval/results/after.json

# 改动前后对比（存在回归或安全违规时退出码非 0，可直接作为 CI 门禁）
python -m eval.runner --compare eval/results/baseline.json eval/results/after.json
```

`--provider http` 需要 ai_service 已启动（默认 `127.0.0.1:8002`）；
若开启了内部令牌校验，需带 `--internal-token`。

---

## 六、尚未完成（诚实的边界，2026-10-14 复核）

> 本节按代码与数据库实据复核，不再沿用早期估计。（2026-10-14 晚二次复核，修正下表两行）

| 项 | 状态 | 证据 |
|---|---|---|
| 上下文层 `context/` | **✅ 已收口** | profile / health / history / user_context 全部抽离；`mode_router._compute_user_derived_context` 已是 `derive_user_context` 的薄委托；活跃 prompt 代码无散落 `[:800]/[:600]/[:300]` 魔数（`fact_checker` / `kb_dedup_service` / `pipeline_v32` 已于 2026-10-14 晚改为句子级截断） |
| 数据飞轮（阶段 3） | **🟢 一级已转起来** | `flywheel.qa_samples=237`（231 qa + 6 diet_plan；2026-10-14 回填并补打 func_type）；A 层与 C 回退双路径注入共用一个收口 `recall_for_injection`；真机 trace 实测 `considered=231, injected=2, backend=bge`；反馈 UI 已存在于 AiConsult 页（`AiChat` 页尚无）；二/三级未做 |
| 体验范式（阶段 4） | **✅ P3 三块全部落地** | P3-P0 回滚门（`generations/` + prompt 免发版回滚）✅；P3-P1 多轮任务闭环（`tasks/store.py` + `agent/planner.py`，真机建卡→改卡→取消）✅；P3-P3 多模态（`llm.vision` deepseek-flash + `routers/voice.py` 本地意图，浏览器实拍）✅；P3-P2 主动式（`proactive/` 三件套 opt-in+频控+回滚门 + Web 横幅，浏览器实拍"开启→命中→撤回"）✅ |
| `report` 模板 A/C 不对称 | 已确认**非缺陷** | `report` 是云端专有（长文报告本地小模型不承担），已在 `test_prompts_consistency.py` 显式登记 |

**一句话现状**：治理与可观测的骨架（P0/P1/P2）已立起；飞轮一级已真正转起来
（237 条样本可召回、A/C 双路径注入、trace 可归因）；P3 体验范式三块
（多轮任务闭环 / 多模态 / 主动式）全部落地并经真机 + 浏览器实拍验证。
当前进入"持续运营"体位：累积反馈 → 飞轮二/三级（需数据量）。

### 已定档位：**B 档（生产级）**

2026-10-13 确定按 B 档推进。后续优化路径已独立成文：
**`B档生产化路线图.md`**（P0 生产底线 → P1 治理规模化 → P2 架构收敛 → P3 体验范式）。

B 档的三条判据都是**关于故障、而非关于功能**的：

| 门槛 | 问题 |
|---|---|
| **可定位** | 用户投诉「AI 答得不对」，能否 5 分钟内指出是检索错、模型幻觉、还是护栏误拦？ |
| **可回滚** | 改了 prompt / 换了模型，出问题能否 1 分钟内退回上一版？ |
| **可量化** | 这次改动是变好还是变差，能否统计显著地说出来？ |

> 核心差别：传统应用改坏了编译不过；**AI 应用改坏了照样 200 OK，只是答案悄悄变差**。
> 所以 B 档的中心不是「加功能」，而是**建评测与可观测**。
> 排序原则：**先建度量，再做优化。**

---

## 七、本次改动文件索引

<details>
<summary>展开</summary>

**新增**

- `ai_service/guardrails/`（`polarity.py` / `rules.py` / `pipeline.py` / `result.py` / `__init__.py`）
- `ai_service/observability/`（`trace.py` / `__init__.py`）
- `ai_service/context/`（`budget.py` / `__init__.py`）
- `ai_service/routers/observability.py`
- `ai_service/utils/internal_auth.py`
- `ai_service/eval/`（`schema.py` / `metrics.py` / `providers.py` / `lint.py` / `runner.py` / `datasets/`）
- `ai_service/tests/unit/test_guardrails.py`（23）、`test_observability.py`（10）、
  `test_polarity.py`（18）、`test_context_budget.py`（12）
- `ai_service/scripts/selfcheck_ai_native.py`

**修改**

- `ai_service/main.py`：注册内部令牌中间件、trace 生命周期、observability 路由
- `ai_service/routers/chat.py`：三个透传分支接入 `guard_output()`（含 SSE 流式收口）
- `ai_service/routers/knowledge.py`：入库前 `guard_input()` 拒绝注入
- `ai_service/routers/dashboard.py`：修路径穿越
- `ai_service/agent/validators/safety_interceptor.py`：**极性感知 + 修复噪声正则 + masked 留痕**
- `ai_service/agent/orchestrator.py`：知识库上下文改为统一装配（模型侧与校验侧同一函数），
  修正 `a and b or c` 优先级陷阱
- `ai_service/config/settings.py`：新增 `KB_CONTEXT_BUDGET_CHARS`
- `ai_service/.env.template`、`Dockerfile`、`.dockerignore`
- `ai_service/tests/unit/test_prompts_consistency.py`：把"A/C 键集必须相等"修正为
  "A ⊆ C 且差集等于已登记的云端专有集合"
- `backend-health/src/main/java/com/health/DataInitializer.java`

</details>
