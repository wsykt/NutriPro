package com.health.security;

import com.health.config.GlobalExceptionHandler;
import com.health.dto.ApiResponse;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.ResponseEntity;

import static org.junit.jupiter.api.Assertions.assertEquals;

/**
 * 拒绝原因 → HTTP 状态 + errorCode 的映射测试（docs/203）。
 *
 * <p>需求要求"拒绝要可区分"：未登录 401、无权限 403、关系已失效 403 但
 * errorCode 不同、授权校验不可用 503。这里把映射钉住，防止后续被统一成
 * 一个错误。</p>
 */
class SubjectAccessDenialMappingTest {

    private final GlobalExceptionHandler handler = new GlobalExceptionHandler();

    private ResponseEntity<ApiResponse<Object>> map(SubjectAccessDecision decision) {
        return handler.handleSubjectAccessDenied(new SubjectAccessDeniedException(decision));
    }

    @Test
    @DisplayName("未登录 → 401 + UNAUTHORIZED")
    void unauthenticated() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(null, 2, AccessAction.READ, AccessDenialReason.UNAUTHENTICATED));
        assertEquals(401, res.getStatusCodeValue());
        assertEquals("UNAUTHORIZED", res.getBody().getErrorCode());
    }

    @Test
    @DisplayName("无关系越权 → 403 + SUBJECT_NOT_RELATED")
    void notRelated() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(1, 9, AccessAction.READ, AccessDenialReason.NOT_RELATED));
        assertEquals(403, res.getStatusCodeValue());
        assertEquals("SUBJECT_NOT_RELATED", res.getBody().getErrorCode());
    }

    @Test
    @DisplayName("关系未确认 → 403 + RELATION_PENDING")
    void pending() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(1, 2, AccessAction.READ, AccessDenialReason.RELATION_PENDING));
        assertEquals(403, res.getStatusCodeValue());
        assertEquals("RELATION_PENDING", res.getBody().getErrorCode());
    }

    @Test
    @DisplayName("关系已失效 → 403 + RELATION_REVOKED（与普通越权区分）")
    void revoked() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(1, 2, AccessAction.WRITE, AccessDenialReason.RELATION_REVOKED));
        assertEquals(403, res.getStatusCodeValue());
        assertEquals("RELATION_REVOKED", res.getBody().getErrorCode());
    }

    @Test
    @DisplayName("动作越界 → 403 + ACTION_NOT_IN_SCOPE")
    void actionOutOfScope() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(1, 2, AccessAction.MANAGE_RELATION,
                        AccessDenialReason.ACTION_NOT_IN_SCOPE));
        assertEquals(403, res.getStatusCodeValue());
        assertEquals("ACTION_NOT_IN_SCOPE", res.getBody().getErrorCode());
    }

    @Test
    @DisplayName("授权校验不可用 → 503 + AUTH_CHECK_UNAVAILABLE（不是无权）")
    void lookupUnavailable() {
        ResponseEntity<ApiResponse<Object>> res = map(
                SubjectAccessDecision.deny(1, 2, AccessAction.READ, AccessDenialReason.LOOKUP_UNAVAILABLE));
        assertEquals(503, res.getStatusCodeValue());
        assertEquals("AUTH_CHECK_UNAVAILABLE", res.getBody().getErrorCode());
    }
}
