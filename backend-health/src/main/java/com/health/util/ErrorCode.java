package com.health.util;

/**
 * 业务错误码（T4，2026-10-27）。
 *
 * 为什么需要
 * ----------
 * 之前所有失败都是 HTTP 409 + 一句中文。前端只能靠**文案匹配**判断该做什么：
 * "原稿已被修改"要刷新、"技术检查未通过"要改内容、"系统繁忙"要重试 ——
 * 文案一改前端就崩，而且文案是给人看的，不该承担协议职责。
 *
 * 这里给每种失败一个稳定标识，前端按 code 分支，文案可以随便改。
 *
 * 与 HTTP 状态码的关系：状态码表达"大类"（4xx 客户端问题 / 5xx 服务端问题），
 * code 表达"具体是哪种"，两者互补。方案 T4 的错误表就是这么分的。
 */
public final class ErrorCode {

    private ErrorCode() {
    }

    // ---------------- 请求本身有问题 ----------------

    /** 候选载荷字段类型/篇幅值非法 */
    public static final String INVALID_CANDIDATE_PAYLOAD = "INVALID_CANDIDATE_PAYLOAD";

    /** 缺少操作身份 */
    public static final String UNAUTHORIZED = "UNAUTHORIZED";

    /** 无权操作该资源 */
    public static final String FORBIDDEN = "FORBIDDEN";

    /** 资源不存在（不披露其他对象的存在性） */
    public static final String NOT_FOUND = "NOT_FOUND";

    // ---------------- 身份与权限统一校验（docs/203，2026-11-14） ----------------

    /** 与目标用户之间没有任何关系：普通越权 */
    public static final String SUBJECT_NOT_RELATED = "SUBJECT_NOT_RELATED";

    /** 代管邀请尚未确认，关系未生效 */
    public static final String RELATION_PENDING = "RELATION_PENDING";

    /** 代管关系已被拒绝或解除，关系已失效 */
    public static final String RELATION_REVOKED = "RELATION_REVOKED";

    /** 关系有效，但该动作不在代管授权矩阵内 */
    public static final String ACTION_NOT_IN_SCOPE = "ACTION_NOT_IN_SCOPE";

    /** 授权查询本身不可用：fail-closed，可重试，不代表用户无权 */
    public static final String AUTH_CHECK_UNAVAILABLE = "AUTH_CHECK_UNAVAILABLE";

    // ---------------- 家属代管：按关系 ID 的服务端判定（docs/308，2026-11-22） ----------------

    /**
     * 关系不存在，或关系不属于当前登录人。
     *
     * <p>两种情形共用同一个 404 + 同一段文案：不披露"这个 relationId 存在但你没权"，
     * 避免被用来枚举他人关系。</p>
     */
    public static final String DELEGATION_NOT_FOUND = "DELEGATION_NOT_FOUND";

    /** 代管授权尚未到生效时间 */
    public static final String DELEGATION_NOT_YET_EFFECTIVE = "DELEGATION_NOT_YET_EFFECTIVE";

    /** 代管授权已超过有效期 */
    public static final String DELEGATION_EXPIRED = "DELEGATION_EXPIRED";

    /** 代管邀请参数非法（范围为空、时间窗倒置、动作未知等） */
    public static final String DELEGATION_INVALID = "DELEGATION_INVALID";

    /**
     * 旧入口以他人身份操作：收口后一律拒绝（docs/308 方案 A）。
     *
     * <p>与 SUBJECT_NOT_RELATED 分开：这不是"你没有关系"，而是"这个入口不再接受
     * targetUserId 代录"，调用方应改用 {@code /api/delegation/{relationId}}。</p>
     */
    public static final String DELEGATION_REQUIRED = "DELEGATION_REQUIRED";

    // ---------------- 受认证的团队任务入口（2026-11-15） ----------------

    /** 请求体出现 actor_id：操作人只能来自登录态，不静默忽略 */
    public static final String ACTOR_IN_REQUEST_BODY = "ACTOR_IN_REQUEST_BODY";

    /** 客户端自带 X-Actor-Id / X-Actor-Assertion：外部伪造身份，明确拒绝 */
    public static final String ACTOR_HEADER_NOT_ALLOWED = "ACTOR_HEADER_NOT_ALLOWED";

    /** 团队任务入参非法（subject/task_type/payload/client_token） */
    public static final String TEAM_TASK_INVALID = "TEAM_TASK_INVALID";

    /** 团队任务不存在或无权访问：不披露他人任务的存在性 */
    public static final String TASK_NOT_FOUND = "TASK_NOT_FOUND";

    /** 同一幂等键被用于不同内容 */
    public static final String TASK_IDEMPOTENCY_CONFLICT = "TASK_IDEMPOTENCY_CONFLICT";

    /** 同一幂等键的任务正在执行 */
    public static final String TASK_IDEMPOTENCY_BUSY = "TASK_IDEMPOTENCY_BUSY";

    /** 团队任务执行失败 */
    public static final String TEAM_TASK_FAILED = "TEAM_TASK_FAILED";

    // ---------------- 只读工作流状态投影（2026-11-16） ----------------

    /** run_id 不合法：只允许服务端生成所用的字符集 */
    public static final String WORKFLOW_RUN_INVALID = "WORKFLOW_RUN_INVALID";

    /** 工作流状态读取失败（上游响应格式异常等） */
    public static final String WORKFLOW_STATUS_FAILED = "WORKFLOW_STATUS_FAILED";

    /** 提交的计划体不合法：缺 plan 或不是 JSON 对象 */
    public static final String WORKFLOW_PLAN_INVALID = "WORKFLOW_PLAN_INVALID";

    /** 请求体试图携带证据可见集：可见集只能由服务端解析 */
    public static final String VISIBILITY_IN_REQUEST_BODY = "VISIBILITY_IN_REQUEST_BODY";

    /** 逐论断决定不合法：decision 只能是 adopt / reject */
    public static final String CLAIM_REVIEW_INVALID = "CLAIM_REVIEW_INVALID";

    /** 请求体试图冒充专业审核签字：本轮只记录协调方采用/驳回 */
    public static final String PROFESSIONAL_REVIEW_NOT_SUPPORTED =
            "PROFESSIONAL_REVIEW_NOT_SUPPORTED";

    // ---------------- 写回操作人贯通（docs/214，2026-11-14） ----------------

    /** 写回请求未携带操作人：旧调用方，fail-closed 拒绝，不按 userId 照写 */
    public static final String WRITEBACK_ACTOR_REQUIRED = "WRITEBACK_ACTOR_REQUIRED";

    /** 落库前复查失败：操作人此刻已无权代表 subject 写（如代管已解绑） */
    public static final String WRITEBACK_NOT_AUTHORIZED = "WRITEBACK_NOT_AUTHORIZED";

    /** 写回授权复查本身不可用：fail-closed，可重试，不代表无权 */
    public static final String WRITEBACK_AUTH_UNAVAILABLE = "WRITEBACK_AUTH_UNAVAILABLE";

    // ---------------- 档案更正留痕（docs/228，2026-11-14） ----------------

    /** 档案更正缺少来源原话：无法留痕，拒绝写入 */
    public static final String PROFILE_CORRECTION_SOURCE_REQUIRED =
            "PROFILE_CORRECTION_SOURCE_REQUIRED";

    /** 档案更正缺少轮次标识：无法追溯"哪一轮产生"，拒绝写入 */
    public static final String PROFILE_CORRECTION_TURN_REQUIRED =
            "PROFILE_CORRECTION_TURN_REQUIRED";

    // ---------------- 并发/状态冲突 ----------------

    /** 原稿在操作期间被改动 */
    public static final String ARTICLE_CHANGED = "ARTICLE_CHANGED";

    /** 候选版本已变（别人审过了，或版本号过期） */
    public static final String CANDIDATE_CHANGED = "CANDIDATE_CHANGED";

    /** 审核结论已失效：审核后内容变了，需要重新审 */
    public static final String REVIEW_STALE = "REVIEW_STALE";

    /** 同一幂等键被用于不同请求 */
    public static final String IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT";

    // ---------------- 饮食记录并发/批量（docs/221，2026-11-14） ----------------

    /** 修改/删除时缺少版本号：旧客户端，拒绝写入以避免无声覆盖 */
    public static final String DIET_MEAL_REVISION_REQUIRED = "DIET_MEAL_REVISION_REQUIRED";

    /** 这一餐已被其他客户端修改（版本号过期）：刷新后重试，不覆盖 */
    public static final String DIET_MEAL_CHANGED = "DIET_MEAL_CHANGED";

    /** 一次提交的饮食明细条数超过上限：整笔拒绝，给出上限值 */
    public static final String DIET_ITEMS_LIMIT_EXCEEDED = "DIET_ITEMS_LIMIT_EXCEEDED";

    /** 状态不允许该操作（已发布、未审核、技术未过等） */
    public static final String STATE_CONFLICT = "STATE_CONFLICT";

    // ---------------- 生成产物（docs/141） ----------------

    /**
     * 生成任务不存在。
     *
     * <p>与"产物缺失"分开：这个表示 generationId 本身没记录过（可能拼错或换了环境），
     * 那个表示任务在、但产物读不出来。前端处理不一样 ——
     * 前者应该提示"重新发起生成"，后者应该提示"联系运维/稍后重试"。</p>
     */
    public static final String GENERATION_NOT_FOUND = "GENERATION_NOT_FOUND";

    /** 同一 generationId 被用于不同文章 / 不同输入（含配置版本变化） */
    public static final String GENERATION_CONFLICT = "GENERATION_CONFLICT";

    /** 产物缺失或损坏：不自动重新生成，需用户明确重新发起 */
    public static final String ARTIFACT_MISSING = "ARTIFACT_MISSING";

    /** 候选保存失败（产物已保留，可用同一 generationId 重试） */
    public static final String CANDIDATE_SAVE_FAILED = "CANDIDATE_SAVE_FAILED";

    /** 上游 AI 服务不可用（未启动/超时/模型失败）：与"业务拒绝"必须分开 */
    public static final String AI_SERVICE_UNAVAILABLE = "AI_SERVICE_UNAVAILABLE";

    // ---------------- 长任务：恢复 / 取消 / 重复提交（docs/215） ----------------

    /** 同一生成任务已有一次在跑（并发提交/双击/重试）：不要重复生成，等它结束 */
    public static final String GENERATION_IN_PROGRESS = "GENERATION_IN_PROGRESS";

    /**
     * 执行超时：Java 读超时或 AI 侧执行超时。
     * 与"排队超时"分开：任务可能仍在跑，先查任务状态再决定是否重试。
     */
    public static final String GENERATION_TIMEOUT = "GENERATION_TIMEOUT";

    /** 排队超时（AI 并发已满，任务还没开始跑）：稍后重试，不算执行失败 */
    public static final String AI_QUEUE_TIMEOUT = "AI_QUEUE_TIMEOUT";

    /** 用户取消：结果是丢弃的，不会再有产物写回 */
    public static final String GENERATION_CANCELLED = "GENERATION_CANCELLED";

    /** AI 服务重启/崩溃导致任务中断：有终态，需要用户重新发起 */
    public static final String GENERATION_INTERRUPTED = "GENERATION_INTERRUPTED";

    /** 模型或流水线失败（可重试同一 generationId） */
    public static final String GENERATION_FAILED = "GENERATION_FAILED";

    /** 查不到 AI 侧任务状态（AI 不可达）：不要盲目重新生成，先恢复可观测性 */
    public static final String GENERATION_STATUS_UNKNOWN = "GENERATION_STATUS_UNKNOWN";

    /** 任务已完成并保存候选，不能再取消 */
    public static final String GENERATION_ALREADY_COMPLETED = "GENERATION_ALREADY_COMPLETED";

    // ---------------- 食物口径用途门禁（docs/340、docs/341） ----------------

    /**
     * 食物记录没有口径审核状态（null/空白）：拒绝生成含数值图表的候选。
     *
     * <p>与「未批」分开：这里是数据缺失（不知道该不该信），
     * pending 是明确还没审。两种情况要给不同的处置提示，不能压成一个码。</p>
     */
    public static final String FOOD_BASIS_MISSING = "FOOD_BASIS_MISSING";

    /** 口径审核状态为 pending：尚未人工确认，未批数据不能进数值图表 */
    public static final String FOOD_BASIS_PENDING = "FOOD_BASIS_PENDING";

    /** 口径审核状态为撤回类（retracted / rejected / revoked / withdrawn） */
    public static final String FOOD_BASIS_RETRACTED = "FOOD_BASIS_RETRACTED";

    /** 口径审核状态取值无法判定：fail-closed，一律按未批准处理 */
    public static final String FOOD_BASIS_UNKNOWN = "FOOD_BASIS_UNKNOWN";

    /**
     * 候选引用的食物记录已不存在（被删除）：无从判断状态，按不可用处理（docs/350）。
     *
     * <p>与 {@link #FOOD_BASIS_MISSING} 分开：那是"记录还在、状态字段为空"，
     * 这是"记录没了"。删除食物是真实产品入口，两种情况处置不同。</p>
     */
    public static final String FOOD_BASIS_FOOD_NOT_FOUND = "FOOD_BASIS_FOOD_NOT_FOUND";

    /**
     * 正文图表声称来自食物数据集，却给不出可核对的 {@code food_ids}（docs/351）。
     *
     * <p>与上面几个码分开：那些是"记录查到了、状态不行"，这是"连该查哪条记录都
     * 确定不了"。按 fail-closed 处理 —— 核不了就不放行，不能因为解析不出来就当作
     * 没有食物引用。</p>
     */
    public static final String FOOD_BASIS_UNVERIFIABLE = "FOOD_BASIS_UNVERIFIABLE";

    // ---------------- 食物口径审核状态迁移（docs/354 A、docs/355） ----------------

    /**
     * 确认/撤回缺少必填证据或理由：来源版本、可追溯定位、数值范围、口径五项
     * 任一为空即拒绝 —— 未写清依据的"已审核"不能进事件表。
     */
    public static final String FOOD_BASIS_EVIDENCE_REQUIRED = "FOOD_BASIS_EVIDENCE_REQUIRED";

    /**
     * 证据与记录对不上：来源版本与库里已登记的不一致、数值范围不包含实际数值、
     * 口径不是每 100 克可食部。这类不能"按请求覆盖"，必须先去核实来源。
     */
    public static final String FOOD_BASIS_EVIDENCE_MISMATCH = "FOOD_BASIS_EVIDENCE_MISMATCH";

    /** 撤回/失效没有写原因：留痕只剩"状态变了"，无法复核为什么。 */
    public static final String FOOD_BASIS_REASON_REQUIRED = "FOOD_BASIS_REASON_REQUIRED";

    /**
     * 状态迁移冲突：请求预期状态与当前不一致（并发被改），或当前状态不允许该动作。
     * 与 {@link #STATE_CONFLICT} 分开：前端要能针对"审批状态变了"单独刷新。
     */
    public static final String FOOD_BASIS_STATE_CONFLICT = "FOOD_BASIS_STATE_CONFLICT";

    /**
     * 审计写入失败：状态更新与审计同事务，审计没落成就整笔回滚。
     * 返回该码而不是通用 500，是为了让调用方知道"状态没有变，可以重试"。
     */
    public static final String FOOD_BASIS_AUDIT_FAILED = "FOOD_BASIS_AUDIT_FAILED";

    // ---------------- 文章人群门禁（docs/310、docs/312） ----------------

    /**
     * 题目明确指向的人群与声明的目标人群不一致：改人群或改题目都可解决。
     *
     * <p>与"需要澄清"分开，是因为前端提示完全不同：冲突要用户二选一，
     * 澄清要用户补信息。</p>
     */
    public static final String ARTICLE_AUDIENCE_CONFLICT = "ARTICLE_AUDIENCE_CONFLICT";

    /** 人群不明、多目标或弱重叠：请用户先明确写哪一个人群（不消耗模型） */
    public static final String ARTICLE_AUDIENCE_UNCLEAR = "ARTICLE_AUDIENCE_UNCLEAR";

    /** 未声明目标人群：不允许默认按普通成人写 */
    public static final String ARTICLE_AUDIENCE_NOT_DECLARED = "ARTICLE_AUDIENCE_NOT_DECLARED";

    // ---------------- 可重试 ----------------

    /** 数据库繁忙/锁冲突：保持同一幂等键重试 */
    public static final String RETRY_LATER = "RETRY_LATER";

    /** 检查未完成（报告缺失/格式异常），需要重跑检查 */
    public static final String CHECK_NOT_COMPLETED = "CHECK_NOT_COMPLETED";
}
