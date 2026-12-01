package com.health.security;

/**
 * 授权拒绝异常：携带可区分的拒绝原因，由 {@code GlobalExceptionHandler}
 * 统一映射为 401 / 403 / 503 + 机器可读 errorCode。
 */
public class SubjectAccessDeniedException extends RuntimeException {

    private static final long serialVersionUID = 1L;

    private final AccessDenialReason reason;

    public SubjectAccessDeniedException(SubjectAccessDecision decision) {
        this(decision.getReason());
    }

    /**
     * 按拒绝原因直接构造。
     *
     * <p>用于入口级拦截：调用方不需要、也拿不到 {@link SubjectAccessDecision}
     * （其构造/deny 是包私有）。</p>
     */
    public SubjectAccessDeniedException(AccessDenialReason reason) {
        super(reason.getDefaultMessage());
        this.reason = reason;
    }

    public AccessDenialReason getReason() {
        return reason;
    }
}
