# 342 · SEC-03 五个控制器 `targetUserId` 核实

> 对象：[docs/333](333-已知问题汇总与待裁定清单-2026-11-30.md) SEC-03（P0，卡 D15）——
> `ProfileController` / `AiConsultController` / `BodyMetricsHistoryController` /
> `NutritionReportController` / `ExerciseRecordController`。
>
> 本轮**只做核实，不改代码**：未跑 `mvn`、未动 `target/`、未启动服务、未改库、未改前端。
> 全部结论来自源码只读检索（`Grep` / `Read`）。找不到的写"找不到"。

---

## 0. 结论摘要

| 问题 | 结论 |
|---|---|
| 5 个控制器是否仍接受 `targetUserId` | **是，全部仍是**，且全部直连 `AuthUtil.requireOperateUserId` → `SubjectAccessPolicy`，不要求 `relationId`、不写 `delegation_audit` |
| 前端是否已按饮食那样迁移 | **否。这 5 个一处都没改。** 全仓 `skipActAs` 只出现在 `api/index.ts` 的饮食入口与代管入口共 12 处，没有一处属于这 5 个控制器 |
| 后端有没有对应的 `/api/delegation/{relationId}/...` 入口 | **没有。** 代管端点只覆盖 邀请/确认/撤销/上下文/饮食读/饮食写/审计/周报，5 个控制器一个都没有 |
| 照 `DietController` 一刀切的后果 | 本人场景**不断**；代录场景**全断**（5 个控制器在前端的全部调用点是 11 个页面/组件），且没有任何替代入口 |

两个必须先知道的坑（第 4 节详述）：

1. **只抄 `@RequestParam targetUserId` 的判定拦不住 `metrics` 的三个路径参数端点**
   （`/history/{userId}`、`/history/{userId}/range`、`/predict/{userId}`）——它们今天根本不读
   `targetUserId`（`BodyMetricsHistoryController.java:38 / :50 / :64` 用的是 path 变量）。
2. **拒绝码必须是 `DELEGATION_REQUIRED`**：该码已在前端"保留登录态"白名单里
   （`utils/apiError.ts:143-156`），用别的 403 码会在代管态点一下就把监护人踢回登录页
   （`api/index.ts:228-236`）。

---

## 1. 端点清单

### 1.1 `ProfileController` — `backend-health/src/main/java/com/health/controller/ProfileController.java`

基路径 `/api/profile`（`:21`）。**4 个端点全部接受 `targetUserId`。**

| 方法 | 路径 | 方法行号 | `targetUserId` 行号 | 动作 | 判定行号 |
|---|---|---|---:|---|---:|
| GET | `/api/profile/info` | `:36-52` | `:39` | READ | `:44` |
| PUT | `/api/profile/update` | `:54-66` | `:57` | UPDATE | `:63` |
| PUT | `/api/profile/dietary` | `:68-80` | `:71` | UPDATE | `:77` |
| POST | `/api/profile/snapshot` | `:86-99` | `:89` | WRITE | `:95` |

判定的统一出口是同文件 `:102-104` → `AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, relationService)`。

---

### 1.2 `AiConsultController` — `.../controller/AiConsultController.java`

基路径 `/api/ai`（`:42`）。18 个端点，**9 个接受 `targetUserId`**（与 docs/333 记的 9 处一致）。

| 方法 | 路径 | 方法行号 | `targetUserId` 行号 | 动作 | 判定行号 |
|---|---|---|---:|---|---:|
| POST | `/api/ai/consult` | `:89-146` | `:92` | WRITE | `:101` |
| POST | `/api/ai/consult/stream` | `:148-236` | `:151` | WRITE | `:171-184`（`decide`，SSE 就地拒绝） |
| POST | `/api/ai/voice/intent` | `:249-280` | — | — | 只有登录态 |
| POST | `/api/ai/voice/parse` | `:282-309` | — | — | 只有登录态 |
| POST | `/api/ai/nutrition/analyze` | `:311-331` | `:314` | READ | `:321` |
| GET | `/api/ai/food/quality-audit` | `:340-355` | — | — | 只有登录态 |
| POST | `/api/ai/food/audit` | `:357-380` | — | — | 只有登录态 |
| POST | `/api/ai/report/weekly` | `:382-402` | `:385` | WRITE | `:392` |
| POST | `/api/ai/article/generate` | `:404-433` | — | — | 只有登录态 |
| POST | `/api/ai/meal/parse` | `:435-464` | — | — | 只有登录态 |
| POST | `/api/ai/diet/plan` | `:466-489` | `:469` | WRITE | `:477` |
| POST | `/api/ai/generate-recipe` | `:491-554` | — | — | 用 `current` 自身档案拼提示词（`:508-519`） |
| POST | `/api/ai/recipe/recommend` | `:556-574` | — | — | 固定 `current.getUserId()`（`:567`） |
| POST | `/api/ai/exercise/advice` | `:576-597` | `:579` | WRITE | `:587` |
| POST | `/api/ai/knowledge/retrieve` | `:603-690` | — | — | 人群上下文取 `current`（`:639-648`） |
| GET | `/api/ai/conversation/turns` | `:702-759` | `:706` | READ | `:714` |
| GET | `/api/ai/conversation/turn` | `:767-827` | `:772` | READ | `:779` |
| POST | `/api/ai/connector/write/confirm` | `:887-968` | `:890` | WRITE | `:897` |

判定出口：同文件 `:84-87`。流式端点特殊——`Authentication` 拿到后走 `AuthUtil.decide`，
拒绝时**通过 SSE `error` 事件**下发 `errorCode`（`:170-183`），不是 HTTP 403 响应体。

---

### 1.3 `BodyMetricsHistoryController` — `.../controller/BodyMetricsHistoryController.java`

基路径 `/api/metrics`（`:20`）。5 个端点，**2 个用 `targetUserId`，3 个用路径参数**。

| 方法 | 路径 | 方法行号 | 哪个参数点名 subject | 行号 | 动作 | 判定行号 |
|---|---|---|---|---|---:|---:|
| GET | `/api/metrics/history/{userId}` | `:32-40` | **path `userId`** | `:35` | READ | `:38` |
| GET | `/api/metrics/history/{userId}/range` | `:42-52` | **path `userId`** | `:45` | READ | `:50` |
| GET | `/api/metrics/predict/{userId}` | `:57-67` | **path `userId`** | `:60` | READ | `:64` |
| POST | `/api/metrics/save` | `:73-91` | `targetUserId` | `:77` | WRITE | `:80` |
| DELETE | `/api/metrics/delete` | `:93-103` | `targetUserId` | `:97` | DELETE | `:100` |

**关键事实**：前 3 个端点的方法签名里没有 `targetUserId`，`targetUserId` 即使被前端附带
（见 2.1）也**不会被读取**，判定与取数都用 path 变量。所以"照 DietController 抄一份
`@RequestParam` 判定"对这三个端点等于没加。

---

### 1.4 `NutritionReportController` — `.../controller/NutritionReportController.java`

基路径 `/api/report`（`:21`）。**5 个端点全部接受 `targetUserId`。**

| 方法 | 路径 | 方法行号 | `targetUserId` 行号 | 动作 | 判定行号 | 备注 |
|---|---|---|---:|---|---:|---|
| POST | `/api/report/save` | `:36-50` | `:40` | WRITE | `:43` | **隐蔽副作用**：`:46` 再写一条身体指标快照（异常被 `catch` 吞掉，`:47-48`） |
| GET | `/api/report/date/{date}` | `:52-63` | `:56` | READ | `:59` | |
| GET | `/api/report/list` | `:65-74` | `:68` | READ | `:71` | |
| GET | `/api/report/range` | `:76-88` | `:81` | READ | `:84` | |
| DELETE | `/api/report/{reportId}` | `:90-100` | `:94` | DELETE | `:97` | |

---

### 1.5 `ExerciseRecordController` — `.../controller/ExerciseRecordController.java`

基路径 `/api/exercise`（`:21`）。9 个端点，**8 个接受 `targetUserId`**，`/types` 不涉及。

| 方法 | 路径 | 方法行号 | `targetUserId` 行号 | 动作 | 判定行号 |
|---|---|---|---:|---|---:|
| POST | `/api/exercise/add` | `:49-75` | `:52` | WRITE | `:60` |
| POST | `/api/exercise/add-with-date` | `:77-105` | `:80` | WRITE | `:88` |
| GET | `/api/exercise/records` | `:107-121` | `:110` | READ | `:117` |
| GET | `/api/exercise/records/today` | `:123-137` | `:126` | READ | `:133` |
| GET | `/api/exercise/records/range` | `:139-156` | `:142` | READ | `:151` |
| GET | `/api/exercise/stats/today` | `:158-172` | `:161` | READ | `:168` |
| GET | `/api/exercise/stats/week` | `:174-188` | `:177` | READ | `:184` |
| DELETE | `/api/exercise/record/{id}` | `:190-205` | `:193` | DELETE | `:201` |
| GET | `/api/exercise/types` | `:207-226` | — | — | 无用户数据 |

判定出口：同文件 `:45-47`。

---

## 2. 前端现状

### 2.1 拦截器仍在给这 5 个控制器补 `targetUserId`

`frontend-health/src/api/index.ts`：

| 位置 | 内容 |
|---|---|
| `:57-107` | 全局请求拦截器 |
| `:93-94` | `const skipActAs = config.skipActAs === true; const actAs = skipActAs ? null : resolveActAsUserId()` |
| `:95-104` | `actAs != null` 时：GET 塞 `config.params.targetUserId`，非 GET 拼进 URL 查询串 |
| `:463-467` | SSE 流式另走 `fetch`，**显式** `url += '?targetUserId=' + actAs` |
| `utils/storage.ts:216-223` | `resolveActAsUserId()`：`actAs` 存在且 ≠ 当前登录人时才返回 |

即：**只要顶栏切到"替 XX 操作"**（`views/Dashboard.vue:23-31` 的 `<select>` → `stores/user.ts:230-236`
`setActAs` → `utils/storage.ts:200-209`），上述 5 个控制器的**所有**调用都会带 `targetUserId`。

### 2.2 饮食那条已经改过，这 5 个没改

| 入口 | 现状 | 位置 |
|---|---|---|
| 饮食本人入口 | **已加 `skipActAs`**（6 个调用点） | `api/index.ts:272、273、274、281、285、288` |
| 代管饮食入口 | 走 `/delegation/{relationId}/diet/*` | `api/index.ts:292-303` |
| 代管读/写切换 | store 层按 `actAs` 二选一，缺关系直接抛错不回退本人 | `stores/diet.ts:87-96`（读）、`:108-117`（写） |
| 代管改/删 | **本地拒绝**，不发请求 | `stores/diet.ts:126`、`:160` |
| 代管营养分析 | **本地跳过**，置空 | `stores/diet.ts:188-193` |
| 周报 | 已按 `relationId` 切 base | `api/personalWeekly.ts:80-84` |

**这 5 个控制器的全部前端调用点，一处 `skipActAs` 都没有。** 逐条如下。

### 2.3 逐控制器调用点

**ProfileController**

| API 定义 | 视图 / store 调用点 | 场景 |
|---|---|---|
| `api.profile.getInfo`（`api/index.ts:306`） | `stores/user.ts:112`（`init`，`:110-111` 临时清空 `actAs`，**安全**）；`stores/user.ts:210`（`loadUserProfile`，未清空）；`views/dashboard/Profile.vue:489`；`views/dashboard/DietaryProfile.vue:235` | 资料页、饮食偏好页、`update` 后回读 |
| `api.profile.update`（`api/index.ts:307`） | `views/Onboarding.vue:253`；`views/dashboard/Profile.vue:440`、`:463` | 保存资料（会级联写今日快照） |
| `api.profile.updateDietary`（`api/index.ts:309-310`） | `views/dashboard/DietaryProfile.vue:255` | 保存过敏/忌口/口味 |
| `api.profile.snapshot`（`api/index.ts:311`） | `views/dashboard/FeatureHub.vue:224`；`views/dashboard/HomePageDashboard.vue:823` | **`onMounted` 自动调用**，不是用户点击 |

**AiConsultController**

| API 定义 | 调用点 |
|---|---|
| `api.ai.consult`（`:418-423`） | `views/dashboard/TrainingPlan.vue:430` |
| `api.ai.consultStream`（`:431` 起，URL `:464-467`） | `views/dashboard/AiConsult.vue:1180`；`src/ainative/views/ChatView.vue:116`；`src/ainative/views/CanvasView.vue:55`（后者是独立 HTML 入口 `ainative.html`，不在主路由） |
| `api.ai.nutritionAnalyze`（`:650`） | `views/dashboard/AiConsult.vue:2111` |
| `api.ai.dietPlan`（`:660`） | `views/dashboard/AiConsult.vue:2115` |
| `api.ai.weeklyReport`（`:656`） | `views/dashboard/AiConsult.vue:2119` |
| `api.ai.exerciseAdvice`（`:665-670`） | `views/dashboard/AiConsult.vue:2123`；`views/dashboard/TrainingPlan.vue:313` |
| `api.ai.conversationTurns`（`:643`） | `views/dashboard/AiConsult.vue:1042`、`:1064` |
| `api.ai.confirmWrite`（`:646-647`） | **找不到视图调用点**（只有定义） |

**BodyMetricsHistoryController**

| API 定义 | 调用点 |
|---|---|
| `api.metrics.history`（`:392`） | `views/dashboard/MetricsHistory.vue:233`（`uid` 取自 `userStore.activeUserId`，`:229`） |
| `api.metrics.range`（`:393-394`） | `views/dashboard/HealthReport.vue:528`；`views/dashboard/HomePageDashboard.vue:826` |
| `api.metrics.save`（`:395`） | `views/dashboard/MetricsHistory.vue:507` |
| `api.metrics.deleteByDate`（`:396`） | `views/dashboard/MetricsHistory.vue:526` |
| `api.metrics.predict`（`:397`） | `views/dashboard/HealthReport.vue:529`；`views/dashboard/HomePageDashboard.vue:828` |

**NutritionReportController**

| API 定义 | 调用点 |
|---|---|
| `api.report.list`（`:345`） | `views/dashboard/FeatureHub.vue:225`；`views/dashboard/HomePageDashboard.vue:824` |
| `api.report.save`（`:343`） | **找不到视图调用点** |
| `api.report.getByDate`（`:344`） | **找不到视图调用点** |
| `api.report.range`（`:346`） | **找不到视图调用点** |
| `api.report.delete`（`:347`） | **找不到视图调用点** |

**ExerciseRecordController**

| API 定义 | 调用点 |
|---|---|
| `api.exercise.getRecords`（`:401`） | `composables/useWorkoutRecords.ts:161`（被 `views/dashboard/TrainingPlan.vue:235`、`views/dashboard/MuscleChart.vue:416` 使用） |
| `api.exercise.recordsRange`（`:402-403`） | `views/dashboard/HealthReport.vue:526`、`:527`；`views/dashboard/HomePageDashboard.vue:829` |
| `api.exercise.add`（`:407-412`） | `composables/useWorkoutRecords.ts:271` |
| `api.exercise.remove`（`:414`） | `composables/useWorkoutRecords.ts:300` |
| `api.exercise.statsWeek`（`:404`） | **找不到视图调用点**（只有单测桩：`__tests__/composables/useWorkoutRecords.test.ts:29`） |
| `api.exercise.statsToday`（`:405`） | **找不到视图调用点**（同上 `:30`） |

---

## 3. 代管端点

**有，但只覆盖饮食与周报；本节 5 个控制器一个都没有。**

### 3.1 `DelegationController`（`.../controller/DelegationController.java`，基路径 `/api/delegation`，`:32`）

| 方法 | 路径 | 行号 | 判定 |
|---|---|---|---|
| POST | `/api/delegation/invitations` | `:42-55` | 监护人建邀请（不涉及 subject） |
| POST | `/api/delegation/{relationId}/confirm` | `:58-65` | `delegationService.confirm` |
| POST | `/api/delegation/{relationId}/revoke` | `:68-78` | `delegationService.revoke` |
| GET | `/api/delegation/{relationId}/context` | `:81-89` | `requireGrant(..., READ)` → `DelegationService.java:114-115` |
| GET | `/api/delegation/{relationId}/diet/{date}` | `:92-102` | `requireGrant(..., READ)` → `DelegationService.java:132-134` |
| POST | `/api/delegation/{relationId}/diet/meals` | `:110-127` | `requireGrant(..., WRITE)` **两次**（`DelegationService.java:150` 与 `:152`） |
| GET | `/api/delegation/{relationId}/audit` | `:130-137` | `listAudit` |

### 3.2 `DelegationWeeklyController`（`.../controller/DelegationWeeklyController.java`，`:34`）

| 方法 | 路径 | 行号 | 判定 |
|---|---|---|---|
| POST | `/api/delegation/{relationId}/weekly/runs` | `:46-73` | `requireGrant(..., READ)` `:55-56`；请求体带 actor/subject 直接 400 `:61-64` |
| GET | `/api/delegation/{relationId}/weekly/runs/{runId}` | `:75-88` | `requireGrant(..., READ)` `:84-85` |
| POST | `/api/delegation/{relationId}/weekly/runs/{runId}/recover` | `:90-103` | `requireGrant(..., READ)` `:99-100` |

### 3.3 判定口径（`DelegationService.java:92-96` → `DelegationGrant.evaluate` / `SubjectAccessPolicy`）

- 关系不存在 / 不属于当前登录人：**404 同构**（同一段正文，不泄露存在性）；
- `pending` / `revoked` / 未生效 / 已过期 / 动作越界：**403 + 各自 `errorCode`**；
- 每次 ALLOW 写 `delegation_audit`（`DelegationService.java:200-205`），DENY 也留痕；
- subject 只来自关系行，URL/请求体里的 `targetUserId`、`subjectId` 不采信（`DelegationController.java:25-29`、`:107-108`）。

### 3.4 本节 5 个控制器

| 控制器 | 代管端点 |
|---|---|
| `ProfileController` | **无** |
| `AiConsultController` | **无**（`/ai/report/weekly` 有功能等价替身 `/delegation/{relationId}/weekly/runs`，但两者不是同一实现） |
| `BodyMetricsHistoryController` | **无** |
| `NutritionReportController` | **无** |
| `ExerciseRecordController` | **无** |

---

## 4. 一刀切的后果（照 `DietController.java:149-155` 那样：`targetUserId != null && != 自己` → 403）

### 4.1 本人场景：不断

放行条件与饮食一致（`DietController.java:150`）：`targetUserId == null` 或 `== currentUserId`。
本人态下拦截器根本不附加参数（`utils/storage.ts:216-223`），`skipActAs` 与否都一样。
**唯一需要留意的例外**：`api.profile.getInfo` 在前端是"开发模式 403 不跳登录"的探针豁免
（`api/index.ts:225`），换成别的接口没有这个豁免，但这不影响本人路径。

### 4.2 代录场景：5 个控制器在前端的调用点全断

按页面/操作列，全部是"监护人切到替亲属操作之后"：

| 页面 / 组件 | 会断的操作 | 断在哪一行 | 表现 |
|---|---|---|---|
| 首页 `HomePageDashboard.vue` | 打开页面即发 4 个请求：`profile.snapshot`、`report.list`、`metrics.range`、`metrics.predict`、`exercise.recordsRange` | `:823-829` | `Promise.allSettled` 吞掉失败 → 体重/BMI 卡、报告卡、趋势预测、运动卡**静默变空**，不报错 |
| 功能中心 `FeatureHub.vue` | 打开页面即发 `profile.snapshot` + `report.list` | `:224-225` | 同上，概览卡空；且 `snapshot` 是**写操作**，被拦后连"给亲人补今日快照"也没了 |
| 资料页 `Profile.vue` | 加载资料、气泡改身高/体重、基础属性保存 | `:489`、`:440`、`:463` | 页面加载 `showToast('资料加载失败…')`；保存提示"当前账号没有记录权限"（`utils/apiError.ts:188`） |
| 饮食偏好 `DietaryProfile.vue` | 加载过敏/忌口、保存 | `:235`、`:255` | 加载失败只 `console.error`（`:247`），保存弹失败提示 |
| 健康档案·身体指标 `MetricsHistory.vue` | 读历史、补录快照、删除快照 | `:233`、`:507`、`:526` | 列表空 + 两个操作各弹一次失败提示 |
| 健康报告 `HealthReport.vue` | 生成本周/本月报告时取运动区间、指标区间、体重预测 | `:526-529` | 全部 `.catch(() => [])` → 报告里运动/指标/预测段位变成"数据缺失"，不会明确说"被拒" |
| 运动·围度 / 训练计划 `MuscleChart.vue`、`TrainingPlan.vue`（经 `useWorkoutRecords`） | 读运动记录、新增、删除 | `useWorkoutRecords.ts:161`、`:271`、`:300` | 记录列表空；新增/删除走 `syncError` 提示（`TrainingPlan.vue:325-327`） |
| 训练计划 `TrainingPlan.vue` | AI 运动建议、AI 咨询 | `:313`、`:430` | 生成失败提示 |
| AI 咨询 `AiConsult.vue` | 流式提问、营养分析、膳食计划、周报（旧入口）、运动建议、对话回溯 | `:1180`、`:2111`、`:2115`、`:2119`、`:2123`、`:1042`、`:1064` | 流式：SSE `error` 事件把 `message` 显示成一条 AI 回复（`:1350` 一类的错误落点）；其余：`[错误] xxx`（`:2130-2132`） |
| `ainative.html`（独立入口） | 流式提问 | `ChatView.vue:116`、`CanvasView.vue:55` | 同 SSE error |

**不会断的**（前端无调用点或本来就无 subject）：`report.save` / `report.getByDate` /
`report.range` / `report.delete`、`exercise.statsToday` / `statsWeek`、`ai.confirmWrite`、
`profile.update` 的引导页调用（`Onboarding.vue:253` 只在首次引导，代管态不会走到）、
`/exercise/types`、`/ai/generate-recipe`、`/ai/recipe/recommend`、`/ai/meal/parse`、
`/ai/knowledge/retrieve` 等无 `targetUserId` 的端点。

### 4.3 四个具体陷阱

1. **拒绝码选错会把人踢出登录。** 前端只在 403 且 `errorCode ∈ {RELATION_REVOKED, RELATION_PENDING,
   DELEGATION_EXPIRED, DELEGATION_NOT_YET_EFFECTIVE, ACTION_NOT_IN_SCOPE, DELEGATION_REQUIRED}`
   时保留登录态（`utils/apiError.ts:143-156` + `api/index.ts:228`）；其余 403 一律
   `clearSession()` 并跳 `#/login`（`:229-235`）。沿用在用的 `LEGACY_TARGET_NOT_SUPPORTED → 403 + DELEGATION_REQUIRED`
   映射（`AccessDenialHttp.java:52-53`）才安全；自定义新码等于"代管态点任何页面都被踢下线"。
2. **只抄 `@RequestParam` 判定会漏 3 个端点。** `metrics/history/{userId}`、`.../range`、`predict/{userId}`
   读的是 path 变量（`BodyMetricsHistoryController.java:38 / :50 / :64`）。要收口必须把判定改成
   对 path 变量判，否则"加了拦截"是错觉。
3. **`profile.snapshot` 与 `report.save` 都带写副作用**（`ProfileController.java:64` 的
   `updateProfileWithSnapshot`、`NutritionReportController.java:46` 的快照写入）。一刀切会连带关掉
   这两个副作用——对"代管态打开首页就替亲人写一条快照"这种行为，关掉是好事，但首页卡片会同步变空。
4. **流式端点没有 HTTP 403。** 它只能通过 SSE `error` 事件拒绝（`AiConsultController.java:170-183`），
   前端把 `message` 当一条回答渲染。如果只做"HTTP 403"这一种验收，流式会被漏测。

---

## 5. 汇总表

| 控制器 | 需收口端点 | 前端调用点 | 代管端点 | 一刀切后果（代管态） |
|---|---:|---|---|---|
| `ProfileController` | 4（`/info` `/update` `/dietary` `/snapshot`） | 4 个 API → 6 处调用（含首页/功能中心自动调用） | 无 | 资料页、饮食偏好页、首页概览、功能中心概览全断；代管态看不到也改不了亲人档案 |
| `AiConsultController` | 9（`/consult` `/consult/stream` `/nutrition/analyze` `/report/weekly` `/diet/plan` `/exercise/advice` `/conversation/turns` `/conversation/turn` `/connector/write/confirm`） | 7 个 API → 10 处调用（其中 `/connector/write/confirm` 无视图调用） | 无（周报有等价替身） | AI 咨询页、训练计划 AI 段全断；流式表现为"AI 回复一条错误文案" |
| `BodyMetricsHistoryController` | 5（3 个 path 变量 + `/save` `/delete`） | 5 个 API → 7 处调用 | 无 | 身体指标页、健康报告、首页趋势全断；**但只抄 `@RequestParam` 判定时 3 个读端点不会断（等于没拦）** |
| `NutritionReportController` | 5（`/save` `/date` `/list` `/range` `DELETE /{id}`） | 1 个 API → 2 处调用（`/list`），其余 4 个无视图调用 | 无 | 首页报告卡、功能中心报告概览变空；4 个无调用端点可先拦、零功能损失 |
| `ExerciseRecordController` | 8（`/add` `/add-with-date` 4 个读 `/record/{id}`） | 4 个 API → 6 处调用（`statsToday/statsWeek` 无视图调用） | 无 | 围度/训练计划/健康报告/首页运动段全断；代管态不能给亲人加运动记录 |

---

## 6. 建议分批顺序

分档依据只有一条：**这一批拦下去，代管态会不会立刻少一块功能，以及少了以后有没有替代路径。**

### 第 0 批（前置，不是收口，是先把口径定死）

- 决定 path 变量那 3 个 `metrics` 端点算不算本次范围（第 4.3 第 2 条）。不算就明确写"未收口"，不要写成已拦。
- 确认拒绝语义统一用 `LEGACY_TARGET_NOT_SUPPORTED → 403 + DELEGATION_REQUIRED`（第 4.3 第 1 条）。
- 这批仍卡 D15（docs/333）：试点前清零，还是书面接受。

### 第 1 批：可以先拦，零功能损失（前端没有调用点）

| 端点 | 位置 |
|---|---|
| `POST /api/ai/connector/write/confirm` | `AiConsultController.java:887` |
| `POST /api/report/save` | `NutritionReportController.java:36` |
| `GET /api/report/date/{date}` | `NutritionReportController.java:52` |
| `GET /api/report/range` | `NutritionReportController.java:76` |
| `DELETE /api/report/{reportId}` | `NutritionReportController.java:90` |
| `GET /api/exercise/stats/today` | `ExerciseRecordController.java:158` |
| `GET /api/exercise/stats/week` | `ExerciseRecordController.java:174` |

理由：这些只有 API 定义与单测桩，没有页面在调（2.3 逐条已核）。拦掉只是关旁路，用户看不到变化。
注意：**`/api/report/list` 不在这批**，它在首页和功能中心被调用。

### 第 2 批：前端先本地绕开/隐藏，再拦（不需要新后端端点）

| 端点 | 前端要同步做的事 |
|---|---|
| `POST /api/metrics/save`（`:73`）、`DELETE /api/metrics/delete`（`:93`） | 代管态隐藏"补录 / 删除快照"按钮（可照 `stores/diet.ts:126`、`:160` 的本地拒绝写法） |
| `POST /api/profile/snapshot`（`:86`） | 首页/功能中心在代管态不再自动调（`HomePageDashboard.vue:823`、`FeatureHub.vue:224`），否则代管态一开首页就为亲人写快照 |
| `POST /api/exercise/add`、`/add-with-date`、`DELETE /record/{id}` | 代管态禁用运动记录的新增/删除 |
| `GET /api/exercise/records`、`/records/today`、`/records/range` | 代管态运动页显示"代管暂不支持运动记录"，不落成空列表 |

理由：这几项**没有后端代管替身**，前端也没有"代管态本该显示亲人运动/指标"的设计。
先让前端在代管态明确不支持（照 `stores/diet.ts:188-193` 营养分析那种"直接跳过 + 说明"），
拦后端才不会变成"静默空列表"。

### 第 3 批：必须先补后端代管端点，才能拦

| 端点 | 需要的代管入口（当前不存在） |
|---|---|
| `GET /api/profile/info`、`PUT /api/profile/update`、`PUT /api/profile/dietary` | `/api/delegation/{relationId}/profile`（GET/PUT）。档案是代管最核心的读，没有它等于代管不可用 |
| `GET /api/metrics/history/{userId}`、`/range`、`/predict/{userId}` | `/api/delegation/{relationId}/metrics/**` |
| `GET /api/report/list` | `/api/delegation/{relationId}/reports` |
| `GET /api/ai/conversation/turns`、`/turn` | `/api/delegation/{relationId}/conversations/**` |
| `POST /api/ai/consult`、`/consult/stream`、`/nutrition/analyze`、`/diet/plan`、`/exercise/advice` | 先定"代管是否支持 AI 咨询"。若不支持，按第 2 批做法在前端代管态隐藏 AI 区再拦；若支持，逐个补代管端点（流式那条最难，SSE 也要带 relationId） |
| `POST /api/ai/report/weekly` | **可以不等新端点**：先让前端代管态只走 `/delegation/{relationId}/weekly/runs`（`AiConsult.vue:1361-1412` 已实现），切完即可拦旧入口 |

理由：这些是代管态**正在用**的能力（监护人今天真能看亲人档案、指标、报告、问 AI），
直接拦是功能回退而不是安全收口。

### 一条额外建议

`api/personalWeekly.ts:80-90` 的周报代管入口用的是同一个 `instance`，但**没有 `skipActAs`**，
所以代管态调它时拦截器仍会往 URL 上加 `?targetUserId=<ward>`（后端代管入口忽略该参数，
因此不报错）。这是"已经能用但口径不干净"的一处，改动量极小，可与第 2 批一起清。

---

## 7. 找不到 / 未核实项

| 项 | 状态 |
|---|---|
| `api.ai.confirmWrite` 的页面调用点 | **找不到**（全仓只有 `api/index.ts:646-647` 定义） |
| `api.report.save` / `getByDate` / `range` / `delete` 的页面调用点 | **找不到** |
| `api.exercise.statsToday` / `statsWeek` 的页面调用点 | **找不到**（只有 `__tests__` 里的桩） |
| 5 个控制器是否有对应的 E2E / 浏览器实测 | 本轮未验证（按要求不启动服务） |
| 代管态下这些页面当前的真实报错文案 | 未实测（只按前端代码推断错误落点） |
| `docs/04` 路线图是否需要同步 | 本轮未改；仅在 `docs/00` 索引登记本条 |

---

## 8. 本轮边界

未改任何业务代码、前端代码、`target/`、数据库与 `targetUserId` 相关测试；
未跑 `mvn`、未启动服务、未调用模型。本文只做源码级核实，所有行号以当前工作区文件为准。
