package com.health.security;

import com.health.dto.ApiResponse;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

/**
 * 授权拒绝 → HTTP 响应的唯一映射处。
 *
 * <p>由全局异常处理器（抛异常路径）与需要就地返回的 Controller（如 SSE、
 * 直接构造 ResponseEntity 的接口）共用，避免两处各写一份状态码/错误码而漂移。</p>
 */
public final class AccessDenialHttp {

    private AccessDenialHttp() {
    }

    public static <T> ResponseEntity<ApiResponse<T>> toResponse(SubjectAccessDeniedException e) {
        AccessDenialReason reason = e.getReason();
        if (reason == AccessDenialReason.UNAUTHENTICATED) {
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED)
                    .body(ApiResponse.error(HttpStatus.UNAUTHORIZED.value(),
                            ErrorCode.UNAUTHORIZED, e.getMessage()));
        }
        if (reason == AccessDenialReason.LOOKUP_UNAVAILABLE) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            ErrorCode.AUTH_CHECK_UNAVAILABLE, e.getMessage()));
        }
        return ResponseEntity.status(HttpStatus.FORBIDDEN)
                .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(), errorCode(reason), e.getMessage()));
    }

    /** 拒绝原因 → 机器可读错误码。 */
    public static String errorCode(AccessDenialReason reason) {
        switch (reason) {
            case UNAUTHENTICATED:
                return ErrorCode.UNAUTHORIZED;
            case RELATION_PENDING:
                return ErrorCode.RELATION_PENDING;
            case RELATION_REVOKED:
                return ErrorCode.RELATION_REVOKED;
            case RELATION_NOT_YET_EFFECTIVE:
                return ErrorCode.DELEGATION_NOT_YET_EFFECTIVE;
            case RELATION_EXPIRED:
                return ErrorCode.DELEGATION_EXPIRED;
            case ACTION_NOT_IN_SCOPE:
                return ErrorCode.ACTION_NOT_IN_SCOPE;
            case LOOKUP_UNAVAILABLE:
                return ErrorCode.AUTH_CHECK_UNAVAILABLE;
            case LEGACY_TARGET_NOT_SUPPORTED:
                return ErrorCode.DELEGATION_REQUIRED;
            case NOT_RELATED:
            default:
                return ErrorCode.SUBJECT_NOT_RELATED;
        }
    }
}
