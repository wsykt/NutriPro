package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.security.AccessDenialReason;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
import com.health.service.ShareService;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;

import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 分享端点：鉴权与错误语义（401 / 400 / 410）。
 *
 * 410 而非 404 是刻意的：链接"曾经存在但已不可用"与"根本不存在"
 * 对用户是两种不同信息 —— 前者要提示"已过期/已撤销"，后者提示"链接错误"。
 */
@DisplayName("健康数据分享端点测试")
class ShareControllerTest {

    @Mock
    private ShareService shareService;
    @Mock
    private ProfileService profileService;
    @Mock
    private FamilyRelationService familyRelationService;

    @InjectMocks
    private ShareController controller;

    private Authentication auth(int userId) {
        Authentication a = mock(Authentication.class);
        User u = new User();
        u.setUserId(userId);
        u.setUsername("u" + userId);
        when(a.getPrincipal()).thenReturn(u);
        return a;
    }

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
    }

    @Test
    @DisplayName("创建：未登录 → 401")
    void createRequiresLogin() {
        Authentication anon = mock(Authentication.class);
        when(anon.getPrincipal()).thenReturn("anonymous");
        when(profileService.findByUsername(anyString())).thenReturn(null);
        ResponseEntity<ApiResponse<Map<String, Object>>> resp =
                controller.create(anon, new HashMap<>());
        assertEquals(HttpStatus.UNAUTHORIZED, resp.getStatusCode());
    }

    @Test
    @DisplayName("创建：范围非法 → 400（服务层拒绝透传）")
    void createInvalidScopes() {
        when(shareService.create(anyInt(), anyInt(), any(), any(), any()))
                .thenThrow(new ShareService.ShareInvalidException("至少选择一个分享范围"));
        Map<String, Object> body = new HashMap<>();
        body.put("scopes", Collections.emptyList());
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.create(auth(7), body);
        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertTrue(resp.getBody().getMessage().contains("分享范围"));
    }

    @Test
    @DisplayName("创建：代分享他人数据但非监护人 → 403")
    void createOtherSubjectForbidden() {
        when(familyRelationService.isConfirmedGuardian(7, 9)).thenReturn(false);
        Map<String, Object> body = new HashMap<>();
        body.put("subjectUserId", 9);
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.create(auth(7), body);
        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
    }

    @Test
    @DisplayName("创建：监护人可代分享（subject 校验通过）")
    void createOtherSubjectAllowedForGuardian() {
        when(familyRelationService.isConfirmedGuardian(7, 9)).thenReturn(true);
        Map<String, Object> out = new HashMap<>();
        out.put("token", "t");
        when(shareService.create(7, 9, null, null, null)).thenReturn(out);
        Map<String, Object> body = new HashMap<>();
        body.put("subjectUserId", 9);
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.create(auth(7), body);
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        assertEquals("t", resp.getBody().getData().get("token"));
    }

    @Test
    @DisplayName("创建：撤权后再代分享 → 403 + RELATION_REVOKED，且不落库")
    void createDelegatedAfterRevocationForbidden() {
        when(familyRelationService.isConfirmedGuardian(7, 9)).thenReturn(false);
        when(familyRelationService.isPendingRelation(7, 9)).thenReturn(false);
        when(familyRelationService.isRevokedRelation(7, 9)).thenReturn(true);
        Map<String, Object> body = new HashMap<>();
        body.put("subjectUserId", 9);
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.create(auth(7), body);
        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
        assertEquals(ErrorCode.RELATION_REVOKED, resp.getBody().getErrorCode());
        verify(shareService, never()).create(anyInt(), anyInt(), any(), any(), any());
    }

    @Test
    @DisplayName("查看：分享者撤权 → 403 + RELATION_REVOKED（不是 410，也不是 500）")
    void viewDeniedAfterRevocation() {
        when(shareService.view("revoked"))
                .thenThrow(new ShareService.ShareAccessDeniedException(AccessDenialReason.RELATION_REVOKED));
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.view("revoked");
        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
        assertEquals(ErrorCode.RELATION_REVOKED, resp.getBody().getErrorCode());
        assertTrue(resp.getBody().getMessage().contains("授权已失效"));
    }

    @Test
    @DisplayName("查看：授权查询不可用 → 503 + AUTH_CHECK_UNAVAILABLE（不伪装成无权）")
    void viewLookupUnavailable() {
        when(shareService.view("busy"))
                .thenThrow(new ShareService.ShareAccessDeniedException(AccessDenialReason.LOOKUP_UNAVAILABLE));
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.view("busy");
        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, resp.getStatusCode());
        assertEquals(ErrorCode.AUTH_CHECK_UNAVAILABLE, resp.getBody().getErrorCode());
    }

    @Test
    @DisplayName("查看：令牌失效 → 410（不是 404）")
    void viewGone() {
        when(shareService.view("bad"))
                .thenThrow(new ShareService.ShareInvalidException("分享已过期"));
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.view("bad");
        assertEquals(HttpStatus.GONE, resp.getStatusCode());
        assertTrue(resp.getBody().getMessage().contains("过期"));
    }

    @Test
    @DisplayName("查看：正常返回数据块")
    void viewOk() {
        Map<String, Object> out = new HashMap<>();
        out.put("scopes", Collections.singletonList("profile_basic"));
        when(shareService.view("good")).thenReturn(out);
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.view("good");
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        assertEquals(out, resp.getBody().getData());
    }

    @Test
    @DisplayName("列表：未登录 → 401")
    void myRequiresLogin() {
        Authentication anon = mock(Authentication.class);
        when(anon.getPrincipal()).thenReturn("anonymous");
        when(profileService.findByUsername(anyString())).thenReturn(null);
        assertEquals(HttpStatus.UNAUTHORIZED, controller.my(anon).getStatusCode());
    }

    @Test
    @DisplayName("撤销：他人的分享 → 400（服务层拒绝）")
    void revokeOthersRejected() {
        when(shareService.revoke(8, 1))
                .thenThrow(new ShareService.ShareInvalidException("无权撤销他人的分享"));
        ResponseEntity<ApiResponse<Map<String, Object>>> resp = controller.revoke(auth(8), 1);
        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertTrue(resp.getBody().getMessage().contains("无权"));
    }
}
