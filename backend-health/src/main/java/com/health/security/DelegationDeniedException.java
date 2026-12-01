package com.health.security;

import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;

/**
 * 按 relationId 发起代管操作时的拒绝异常。
 *
 * <p>与 {@link SubjectAccessDeniedException} 的分工：那个用于"actor 能否操作 subject"
 * 的通用判定；这个用于"当前登录人能否使用这条 relationId"的入口判定。
 * 不存在与不属于自己必须是<b>同构</b>响应，不能借错误码/文案区分。</p>
 */
public class DelegationDeniedException extends BusinessException {

    private static final long serialVersionUID = 1L;

    /** 不存在与越权共用的文案：不泄露 relationId 是否存在。 */
    public static final String NOT_FOUND_MESSAGE = "代管关系不存在或无权访问";

    private final AccessDenialReason reason;

    private DelegationDeniedException(HttpStatus status, String errorCode, String message,
                                      AccessDenialReason reason) {
        super(status, errorCode, message);
        this.reason = reason;
    }

    public AccessDenialReason getDenialReason() {
        return reason;
    }

    /** 关系不存在、或关系不属于当前登录人：同一个 404。 */
    public static DelegationDeniedException notFound() {
        return new DelegationDeniedException(HttpStatus.NOT_FOUND,
                ErrorCode.DELEGATION_NOT_FOUND, NOT_FOUND_MESSAGE, AccessDenialReason.NOT_RELATED);
    }

    /** 关系存在且属于当前登录人，但当前状态/时间窗/动作范围不允许。 */
    public static DelegationDeniedException from(AccessDenialReason reason) {
        String errorCode;
        switch (reason) {
            case RELATION_PENDING:
                errorCode = ErrorCode.RELATION_PENDING;
                break;
            case RELATION_REVOKED:
                errorCode = ErrorCode.RELATION_REVOKED;
                break;
            case RELATION_NOT_YET_EFFECTIVE:
                errorCode = ErrorCode.DELEGATION_NOT_YET_EFFECTIVE;
                break;
            case RELATION_EXPIRED:
                errorCode = ErrorCode.DELEGATION_EXPIRED;
                break;
            case ACTION_NOT_IN_SCOPE:
                errorCode = ErrorCode.ACTION_NOT_IN_SCOPE;
                break;
            case LOOKUP_UNAVAILABLE:
                return new DelegationDeniedException(HttpStatus.SERVICE_UNAVAILABLE,
                        ErrorCode.AUTH_CHECK_UNAVAILABLE,
                        AccessDenialReason.LOOKUP_UNAVAILABLE.getDefaultMessage(), reason);
            case NOT_RELATED:
            default:
                return notFound();
        }
        return new DelegationDeniedException(HttpStatus.FORBIDDEN, errorCode,
                reason.getDefaultMessage(), reason);
    }

    public static BusinessException invalid(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.DELEGATION_INVALID, message);
    }
}
