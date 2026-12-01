package com.health.util;

import com.health.service.FamilyRelationService;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * {@link AuthUtil#canViewUserData} 读权限判定契约测试（T 线，2026-10-18）。
 *
 * 背景：{@code BodyMetricsHistoryController} 的读路径原本内联
 * {@code user.getUserId().equals(target) && relationService.isConfirmedGuardian(...)}，
 * 与写路径 {@link AuthUtil#resolveOperateUserId} 同源不同实现，两个后果：
 *
 * 1. **fail-open**：内联版不 catch 异常，监护查询一抛异常（库抖动）请求直接 500，
 *    而写路径早已降级为"拒绝 + warn 留痕"；
 * 2. {@code relationService} 未判 null，null 时 NPE。
 *
 * 这些用例把统一后的口径钉住：读、写两条路径的授权语义与抗故障行为必须一致。
 */
@DisplayName("AuthUtil 读权限判定（本人/监护人/fail-closed）")
class AuthUtilCanViewUserDataTest {

    private final FamilyRelationService relationService = mock(FamilyRelationService.class);

    @Test
    @DisplayName("本人 → 允许（不查监护关系，避免无谓 IO）")
    void selfAlwaysAllowed() {
        assertTrue(AuthUtil.canViewUserData(7, 7, relationService));
    }

    @Test
    @DisplayName("已确认监护人 → 允许")
    void confirmedGuardianAllowed() {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);
        assertTrue(AuthUtil.canViewUserData(7, 9, relationService));
    }

    @Test
    @DisplayName("无监护关系 → 拒绝")
    void strangerDenied() {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(false);
        assertFalse(AuthUtil.canViewUserData(7, 9, relationService));
    }

    @Test
    @DisplayName("★ fail-closed：监护查询抛异常 → 拒绝（原内联版会变成 500）")
    void exceptionFailsClosed() {
        when(relationService.isConfirmedGuardian(7, 9))
                .thenThrow(new RuntimeException("db down"));
        assertFalse(AuthUtil.canViewUserData(7, 9, relationService));
    }

    @Test
    @DisplayName("★ relationService 为 null → 只允许看本人（原内联版会 NPE）")
    void nullServiceOnlySelf() {
        assertTrue(AuthUtil.canViewUserData(7, 7, null));
        assertFalse(AuthUtil.canViewUserData(7, 9, null));
    }

    @Test
    @DisplayName("userId 为 null → 拒绝（不猜「允许本人」）")
    void nullIdsDenied() {
        assertFalse(AuthUtil.canViewUserData(null, 7, relationService));
        assertFalse(AuthUtil.canViewUserData(7, null, relationService));
        assertFalse(AuthUtil.canViewUserData(null, null, relationService));
    }

    @Test
    @DisplayName("读、写口径一致：同一对用户在两个方法下结论相同")
    void readWriteConsistency() {
        // 监护人：读允许 + 写可代录
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);
        assertTrue(AuthUtil.canViewUserData(7, 9, relationService));
        assertEquals(9, AuthUtil.resolveOperateUserId(7, 9, relationService));

        // 陌生人：读拒绝 + 写拒绝
        when(relationService.isConfirmedGuardian(7, 11)).thenReturn(false);
        assertFalse(AuthUtil.canViewUserData(7, 11, relationService));
        assertEquals(-1, AuthUtil.resolveOperateUserId(7, 11, relationService));

        // 异常：读拒绝 + 写拒绝（都是 fail-closed，都不抛给上游）
        when(relationService.isConfirmedGuardian(7, 13))
                .thenThrow(new IllegalStateException("boom"));
        assertFalse(AuthUtil.canViewUserData(7, 13, relationService));
        assertEquals(-1, AuthUtil.resolveOperateUserId(7, 13, relationService));
    }

    @Test
    @DisplayName("验证 relationService 只在需要时被查询（本人不查）")
    void noQueryForSelf() {
        AuthUtil.canViewUserData(7, 7, relationService);
        verify(relationService, never()).isConfirmedGuardian(anyInt(), anyInt());
    }
}
