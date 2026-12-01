# -*- coding: utf-8 -*-
"""内置连接器声明（8 个只读 + 2 个写回内部工具端点）。

这一份声明就是工具层的唯一事实源：``agent/data_tools.py`` 的兼容函数、
``tool_schemas()`` 目录、参数装配全部由这里推导。

新增一个工具 = 在这里加一条 ConnectorSpec，不用再改第三个地方。
"""

from connectors.registry import register
from connectors.spec import ConnectorSpec, ParamSpec

_UID = ParamSpec("user_id", "userId", "integer", required=True, description="用户 ID")
# 操作人（docs/214）：发起这次写回的人，必须与 subject 一并送写端，供落库前复查授权。
# 与 user_id 分开：user_id 是数据归属人，actor_id 是"此刻代表他写的人"。
_ACTOR = ParamSpec("actor_id", "actorId", "integer", required=True,
                   description="发起写回的操作人用户 ID（写端落库前复查授权）")
# 结束日期（可选）：不传 = 到今天。用于"昨天吃了什么"这类**指定日期/区间**取数，
# 而不是只能从"今天"往回数 N 天（WP-04）。
_END_DATE = ParamSpec("end_date", "endDate", "string",
                      description="结束日期 YYYY-MM-DD，默认今天")
# 幂等令牌（WP-05）：提议卡生成时一次分配，确认与重试都携带同一个值。
# 写入端（Java）按 token 去重，超时后重试不会产生第二条记录。
_CLIENT_TOKEN = ParamSpec("client_token", "clientToken", "string",
                          description="幂等令牌，来源提议卡；重复提交只写一次")

register(ConnectorSpec(
    name="user_profile",
    tool_name="get_user_profile",
    path="/api/internal/tools/user-profile",
    description="读取用户完整档案：年龄/身高体重/BMI/人群类型/过敏食物/饮食禁忌/口味偏好",
    params=(_UID,),
))

register(ConnectorSpec(
    name="diet_recent",
    tool_name="get_diet_recent",
    path="/api/internal/tools/diet-recent",
    description="读取用户近 N 天饮食记录：逐餐逐食物的营养明细与汇总（热量/蛋白/脂肪/碳水）",
    params=(
        _UID,
        ParamSpec("days", "days", "integer", default=7, description="天数，默认 7，上限 90"),
        _END_DATE,
    ),
))

register(ConnectorSpec(
    name="exercise_recent",
    tool_name="get_exercise_recent",
    path="/api/internal/tools/exercise-recent",
    description="读取用户近 N 天运动记录：每次运动类型/时长/消耗与汇总",
    params=(
        _UID,
        ParamSpec("days", "days", "integer", default=30, description="天数，默认 30，上限 180"),
        _END_DATE,
    ),
))

register(ConnectorSpec(
    name="body_trend",
    tool_name="get_body_trend",
    path="/api/internal/tools/body-trend",
    description="读取用户近 N 天身体指标趋势：体重/BMI/BMR 序列与首末对比",
    params=(
        _UID,
        ParamSpec("days", "days", "integer", default=90, description="天数，默认 90，上限 365"),
        _END_DATE,
    ),
))

register(ConnectorSpec(
    name="recipe_search",
    tool_name="search_recipes",
    path="/api/internal/tools/recipe-search",
    description="检索食谱库：按菜名或标签搜索，返回热量/三大营养素与配料",
    params=(
        ParamSpec("q", "q", "string", required=True, description="搜索词（菜名或标签）"),
        ParamSpec("limit", "limit", "integer", default=5, description="条数，默认 5，上限 20"),
    ),
))

register(ConnectorSpec(
    name="foods",
    tool_name="get_foods",
    path="/api/internal/tools/foods",
    description="读取食物成分参考库（全量，成分/热量/GI）",
    params=(),
))

# 单餐营养快照（多 Agent 饮食链路）：保存成功后按 meal_id 精确回读，
# 与饮食分析页同一口径（Java DietService.analyzeMeal），不另算一套数值。
register(ConnectorSpec(
    name="diet_meal_analysis",
    tool_name="get_diet_meal_analysis",
    path="/api/internal/tools/diet-meal-analysis",
    description="读取一条已保存餐次的营养快照：逐食物明细 + 总量 + 覆盖率 + 版本摘要",
    params=(
        ParamSpec("subject_id", "subjectId", "integer", required=True,
                  description="数据归属人用户 ID"),
        _ACTOR,
        ParamSpec("meal_id", "mealId", "integer", required=True, description="餐次 ID"),
    ),
))

# ---- P2 只读工具扩展（WP-04）：历史对比 / 依从性 ----
# 与上面 6 个读工具同级：GET + /tools/ 前缀 + 默认放行；
# 都不含任何写字段，tool_schemas(access="read") 可安全整体交给模型。
register(ConnectorSpec(
    name="diet_compare",
    tool_name="get_diet_compare",
    path="/api/internal/tools/diet-compare",
    description="对比饮食记录：最近 N 天与之前 M 天的热量/蛋白/脂肪/碳水与记录天数",
    params=(
        _UID,
        ParamSpec("days", "days", "integer", default=7, description="本期天数，默认 7，上限 90"),
        ParamSpec("compare_days", "compareDays", "integer",
                  description="上期天数，默认与本期相同，上限 90"),
        _END_DATE,
    ),
))

register(ConnectorSpec(
    name="adherence_stats",
    tool_name="get_adherence_stats",
    path="/api/internal/tools/adherence-stats",
    description="读取记录依从性：近 N 天饮食/运动有记录的天数、覆盖率、连续记录与断档日",
    params=(
        _UID,
        ParamSpec("days", "days", "integer", default=30, description="天数，默认 30，上限 90"),
        ParamSpec("exercise_target_per_week", "exerciseTargetPerWeek", "integer",
                  default=5, description="每周运动目标次数，默认 5，上限 7"),
        _END_DATE,
    ),
))

# ---- 写回类连接器（F-5：AI 帮记运动）----
# 治理：access=write，默认拒绝——需 CONNECTOR_WRITE_ENABLED=true 且调用方
# confirm=True 双条件（见 client.call）。URL 前缀与读端点分离
# （/api/internal/tools-write），Java 侧 InternalWriteToolsController。
# 记录以 pending 状态落库，与用户手动录入同口径，后续审核流不变。
register(ConnectorSpec(
    name="exercise_add",
    tool_name="add_exercise_record",
    path="/api/internal/tools-write/exercise-add",
    description="写回一条运动记录（AI 帮记运动）：类型/时长/日期/备注，落库为待审核状态",
    method="POST",
    access="write",
    params=(
        _UID,
        _ACTOR,
        ParamSpec("exercise_type", "exerciseType", "string", required=True,
                  description="运动类型，如 跑步/游泳/力量训练"),
        ParamSpec("duration_min", "durationMin", "integer", required=True,
                  description="时长（分钟），1~1440"),
        ParamSpec("record_date", "recordDate", "string",
                  description="日期 YYYY-MM-DD，默认今天"),
        ParamSpec("note", "note", "string", description="备注，最长 500 字"),
        _CLIENT_TOKEN,
    ),
))

# ---- 饮食写回（WP-05：F-8 饮食写回 + 两段式确认）----
# 与 exercise_add 同治理（write + POST + /tools-write 前缀）。
# food_id 由 AI 侧提议时解析（见 agent/write_intent），解析不唯一时提议卡带
# candidates 让用户选，绝不默认猜一个食物；确认时把选中的 food_id 带回。
register(ConnectorSpec(
    name="diet_add",
    tool_name="add_diet_record",
    path="/api/internal/tools-write/diet-add",
    description="写回一条饮食记录（AI 帮记饮食）：日期/餐次/食物/克重，落库为一条餐次明细",
    method="POST",
    access="write",
    params=(
        _UID,
        _ACTOR,
        ParamSpec("eat_date", "eatDate", "string", description="日期 YYYY-MM-DD，默认今天"),
        ParamSpec("meal_type", "mealType", "string", required=True,
                  description="餐次：早餐/午餐/晚餐/加餐/未分类"),
        ParamSpec("food_name", "foodName", "string", required=True,
                  description="食物名称（用户原话或选定候选的名称）"),
        ParamSpec("food_id", "foodId", "integer",
                  description="食物库 ID；解析唯一时由 AI 注入，候选选择后由前端带入"),
        ParamSpec("eat_weight", "eatWeight", "integer", required=True,
                  description="食用重量（克），1~5000"),
        ParamSpec("note", "note", "string", description="备注，最长 500 字"),
        _CLIENT_TOKEN,
    ),
))

# ---- 档案更正落库（docs/228：对话中的明确更正持久化）----
# 不暴露给模型的工具目录（access=write 会被 tool_schemas(access="read") 过滤）；
# 由 context/profile_persistence 在"已确认是用户本轮明确陈述"后直接调用。
# 治理不走 CONNECTOR_WRITE_ENABLED：它不是 AI 帮用户新造业务记录，而是把用户
# 自己说的话生效到档案上；专用开关 PROFILE_CORRECTION_WRITE_ENABLED 控制。
register(ConnectorSpec(
    name="profile_correction",
    tool_name="apply_profile_correction",
    path="/api/internal/tools-write/profile-correction",
    description="档案更正落库：仅用户明确陈述的体重/身高/年龄，带来源原话与轮次留痕",
    method="POST",
    access="write",
    params=(
        _UID,
        _ACTOR,
        ParamSpec("corrections", "corrections", "array", required=True,
                  description="更正数组，每项 {field, value}；field 仅 weight_kg/height_cm/age"),
        ParamSpec("source_text", "sourceText", "string", required=True,
                  description="用户本轮原话（留痕用，最长 200 字）"),
        ParamSpec("conversation_id", "conversationId", "string",
                  description="产生更正的会话 id"),
        ParamSpec("turn_ref", "turnRef", "string", required=True,
                  description="产生更正的轮次：conversation_id#trace_id"),
        ParamSpec("trace_id", "traceId", "string", description="链路 trace id"),
    ),
))

# ---- 饮食批量写回（docs/194：一条消息多食物）----
# 与 diet_add 的唯一区别是事务边界：Java 侧把 1 个餐次 + N 条明细放在同一个
# 事务里写，任一条失败整批回滚。items 是数组参数，元素沿用 Java 端点的
# camelCase 字段：{foodId, foodName, eatWeight}。
register(ConnectorSpec(
    name="diet_add_batch",
    tool_name="add_diet_records_batch",
    path="/api/internal/tools-write/diet-add-batch",
    description="批量写回一餐的多条饮食记录：同一事务写入，任一条失败整批回滚",
    method="POST",
    access="write",
    params=(
        _UID,
        _ACTOR,
        ParamSpec("eat_date", "eatDate", "string", description="日期 YYYY-MM-DD，默认今天"),
        ParamSpec("meal_type", "mealType", "string", required=True,
                  description="餐次：早餐/午餐/晚餐/加餐/未分类"),
        ParamSpec("items", "items", "array", required=True,
                  description="明细数组，每项 {foodId, foodName, eatWeight}"),
        ParamSpec("note", "note", "string", description="备注，最长 500 字"),
        _CLIENT_TOKEN,
    ),
))
