package com.health.util;

import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;

/**
 * 带业务错误码的异常（T4，2026-10-27）。
 *
 * 与 {@code ResponseStatusException} 的区别：那个只能带 HTTP 状态 + 一句话，
 * 前端没法可靠地区分"原稿变了要刷新"和"系统繁忙要重试"。这个多带一个
 * {@link ErrorCode}，前端按码分支。
 *
 * 继承 ResponseStatusException 而不是 RuntimeException：现有测试和调用方都是按
 * {@code ResponseStatusException} 断言的，继承过来它们不用改；同时
 * GlobalExceptionHandler 按异常类型具体度匹配，仍会优先命中本类。
 */
public class BusinessException extends ResponseStatusException {

    private final String errorCode;

    /** 失败时关联的生成任务 ID（可空）。前端拿它做"重试同一任务"。 */
    private final String generationId;

    public BusinessException(HttpStatus status, String errorCode, String message) {
        this(status, errorCode, message, null);
    }

    public BusinessException(HttpStatus status, String errorCode, String message, String generationId) {
        super(status, message);
        this.errorCode = errorCode;
        this.generationId = generationId;
    }

    public String getErrorCode() { return errorCode; }

    public String getGenerationId() { return generationId; }

    /** 候选保存失败：产物已保留，调用方可用同一 generationId 重试 */
    public static BusinessException candidateSaveFailed(String generationId, String message) {
        return new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR,
                ErrorCode.CANDIDATE_SAVE_FAILED, message, generationId);
    }

    // ---------------- 常用快捷构造 ----------------

    /** 原稿在操作期间被改动 */
    public static BusinessException articleChanged(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.ARTICLE_CHANGED, message);
    }

    /** 候选版本已变 */
    public static BusinessException candidateChanged(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.CANDIDATE_CHANGED, message);
    }

    /** 审核结论失效 */
    public static BusinessException reviewStale(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.REVIEW_STALE, message);
    }

    /** 幂等键被复用到不同请求 */
    public static BusinessException idempotencyConflict(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.IDEMPOTENCY_CONFLICT, message);
    }

    /** 状态不允许（已发布、未审核、技术未过…） */
    public static BusinessException stateConflict(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.STATE_CONFLICT, message);
    }

    public static BusinessException notFound(String message) {
        return new BusinessException(HttpStatus.NOT_FOUND, ErrorCode.NOT_FOUND, message);
    }

    public static BusinessException unauthorized(String message) {
        return new BusinessException(HttpStatus.UNAUTHORIZED, ErrorCode.UNAUTHORIZED, message);
    }

    /** 检查没跑成，需要重跑 */
    public static BusinessException checkNotCompleted(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.CHECK_NOT_COMPLETED, message);
    }

    /** 候选载荷非法 */
    public static BusinessException invalidPayload(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.INVALID_CANDIDATE_PAYLOAD, message);
    }

    // ---------------- 长任务：恢复 / 取消 / 重复提交（docs/215） ----------------

    /** 同名任务已有一次在跑：不重复生成，前端等它结束或取消 */
    public static BusinessException generationInProgress(String generationId) {
        return new BusinessException(HttpStatus.CONFLICT,
                ErrorCode.GENERATION_IN_PROGRESS,
                "该生成任务正在执行中，请等待或取消后再试", generationId);
    }

    /** 执行超时：任务可能仍在跑，前端应查询任务状态而不是立刻重发 */
    public static BusinessException generationTimeout(String generationId, String message) {
        return new BusinessException(HttpStatus.GATEWAY_TIMEOUT,
                ErrorCode.GENERATION_TIMEOUT, message, generationId);
    }

    /** 排队超时：还没开始执行，稍后可用同一 generationId 重试 */
    public static BusinessException aiQueueTimeout(String generationId, String message) {
        return new BusinessException(HttpStatus.SERVICE_UNAVAILABLE,
                ErrorCode.AI_QUEUE_TIMEOUT, message, generationId);
    }

    /** 已取消：结果已丢弃，不会再写回 */
    public static BusinessException generationCancelled(String generationId) {
        return new BusinessException(HttpStatus.CONFLICT,
                ErrorCode.GENERATION_CANCELLED, "生成任务已取消，不会产生结果", generationId);
    }

    /** 服务重启导致中断：有终态，需要重新发起 */
    public static BusinessException generationInterrupted(String generationId) {
        return new BusinessException(HttpStatus.CONFLICT,
                ErrorCode.GENERATION_INTERRUPTED,
                "AI 服务重启导致任务中断，请重新发起生成", generationId);
    }

    /** 模型/流水线失败 */
    public static BusinessException generationFailed(String generationId, String message) {
        return new BusinessException(HttpStatus.BAD_GATEWAY,
                ErrorCode.GENERATION_FAILED, message, generationId);
    }

    /** AI 任务状态查询不可用：不假装成功，也不盲目重发 */
    public static BusinessException generationStatusUnknown(String generationId, String message) {
        return new BusinessException(HttpStatus.SERVICE_UNAVAILABLE,
                ErrorCode.GENERATION_STATUS_UNKNOWN, message, generationId);
    }

    // ---------------- 文章人群门禁（docs/310、docs/312） ----------------

    /**
     * 题目指向的人与声明的目标人群冲突：409，用户需要改人群或改题目。
     *
     * <p>AI 侧在检索与模型调用之前就拒绝了，所以这里没有"任务可能还在跑"的歧义，
     * 也不需要给 generationId 让前端轮询。</p>
     */
    public static BusinessException articleAudienceConflict(String message) {
        return new BusinessException(HttpStatus.CONFLICT,
                ErrorCode.ARTICLE_AUDIENCE_CONFLICT, message);
    }

    /** 人群不明 / 多目标 / 弱重叠：400，先请用户说明按哪个人群写 */
    public static BusinessException articleAudienceUnclear(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST,
                ErrorCode.ARTICLE_AUDIENCE_UNCLEAR, message);
    }

    /** 未声明目标人群：400，不允许默认按普通成人写 */
    public static BusinessException articleAudienceNotDeclared(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST,
                ErrorCode.ARTICLE_AUDIENCE_NOT_DECLARED, message);
    }
}
