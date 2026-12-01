package com.health.service;

import com.health.controller.OperationLogController;
import com.health.dto.ResetPasswordRequest;
import com.health.entity.PasswordAuditLog;
import com.health.entity.User;
import com.health.repository.OperationLogRepository;
import com.health.repository.PasswordAuditLogRepository;
import com.health.repository.UserRepository;
import com.health.security.JwtUtil;
import com.health.util.BusinessException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.springframework.http.HttpStatus;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.crypto.password.PasswordEncoder;

import java.util.Arrays;
import java.util.Collections;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * 口令变更审计（WP-08）。
 *
 * 覆盖三件事：
 * 1. 改密成功 / 各类失败都要留下审计，且失败原因归类稳定；
 * 2. 审计本身出错不能影响改密主流程；
 * 3. 审计条目里不能出现旧口令、新口令或哈希。
 *
 * 另外覆盖查询接口的权限：普通用户 403，管理员可查。
 */
@DisplayName("口令变更审计测试")
class PasswordChangeAuditTest {

    @Mock
    private UserRepository userRepository;

    @Mock
    private PasswordEncoder passwordEncoder;

    @Mock
    private JwtUtil jwtUtil;

    @Mock
    private PasswordAuditLogRepository passwordAuditLogRepository;

    @InjectMocks
    private AuthService authService;

    private AutoCloseable mocks;

    @BeforeEach
    void setUp() {
        mocks = MockitoAnnotations.openMocks(this);
    }

    @AfterEach
    void tearDown() throws Exception {
        SecurityContextHolder.clearContext();
        mocks.close();
    }

    private static User user(int id, String username, String passwordHash) {
        User u = new User(username, passwordHash);
        u.setUserId(id);
        u.setRole("user");
        return u;
    }

    private static void loginAs(User actor, String role) {
        UsernamePasswordAuthenticationToken token = new UsernamePasswordAuthenticationToken(
                actor, null, Collections.singletonList(new SimpleGrantedAuthority("ROLE_" + role)));
        SecurityContextHolder.getContext().setAuthentication(token);
    }

    private static ResetPasswordRequest request(String username, String oldPassword, String newPassword) {
        ResetPasswordRequest req = new ResetPasswordRequest();
        req.setUsername(username);
        req.setOldPassword(oldPassword);
        req.setNewPassword(newPassword);
        return req;
    }

    private PasswordAuditLog captureAudit() {
        ArgumentCaptor<PasswordAuditLog> captor = ArgumentCaptor.forClass(PasswordAuditLog.class);
        verify(passwordAuditLogRepository, atLeastOnce()).save(captor.capture());
        return captor.getValue();
    }

    @Test
    @DisplayName("改密成功 - 记 SUCCESS，并带上操作人")
    void successWritesAuditWithActor() {
        User target = user(2, "testuser", "$2a$old");
        User actor = user(1, "admin", "$2a$actor");

        when(userRepository.findByUsername("testuser")).thenReturn(Optional.of(target));
        when(passwordEncoder.matches("oldpass123", "$2a$old")).thenReturn(true);
        when(passwordEncoder.encode("newpass123")).thenReturn("$2a$new");

        loginAs(actor, "ADMIN");
        authService.resetPassword(request("testuser", "oldpass123", "newpass123"));

        PasswordAuditLog audit = captureAudit();
        assertEquals(Boolean.TRUE, audit.getSuccess());
        assertEquals("SUCCESS", audit.getReasonCode());
        assertEquals("testuser", audit.getTargetUsername());
        assertEquals(2, audit.getTargetUserId());
        assertEquals(1, audit.getActorId());
        assertEquals("admin", audit.getActorUsername());
        assertNotNull(audit.getCreatedAt());
    }

    @Test
    @DisplayName("旧口令错误 - 记 OLD_PASSWORD_MISMATCH 且不落新口令")
    void oldPasswordMismatchIsAudited() {
        User target = user(2, "testuser", "$2a$old");
        when(userRepository.findByUsername("testuser")).thenReturn(Optional.of(target));
        when(passwordEncoder.matches("wrongold", "$2a$old")).thenReturn(false);

        RuntimeException ex = assertThrows(RuntimeException.class,
                () -> authService.resetPassword(request("testuser", "wrongold", "newpass123")));
        assertEquals("旧密码不正确", ex.getMessage());

        PasswordAuditLog audit = captureAudit();
        assertEquals(Boolean.FALSE, audit.getSuccess());
        assertEquals("OLD_PASSWORD_MISMATCH", audit.getReasonCode());
        assertEquals("testuser", audit.getTargetUsername());
        verify(userRepository, never()).save(any(User.class));
    }

    @Test
    @DisplayName("用户不存在 - 记 USER_NOT_FOUND")
    void userNotFoundIsAudited() {
        when(userRepository.findByUsername("nouser")).thenReturn(Optional.empty());

        assertThrows(RuntimeException.class,
                () -> authService.resetPassword(request("nouser", "oldpass123", "newpass123")));

        PasswordAuditLog audit = captureAudit();
        assertEquals(Boolean.FALSE, audit.getSuccess());
        assertEquals("USER_NOT_FOUND", audit.getReasonCode());
        assertEquals("nouser", audit.getTargetUsername());
        assertNull(audit.getTargetUserId());
    }

    @Test
    @DisplayName("新口令过短 - 记 INVALID_NEW_PASSWORD，且不查库")
    void shortNewPasswordIsAudited() {
        assertThrows(RuntimeException.class,
                () -> authService.resetPassword(request("testuser", "oldpass123", "123")));

        PasswordAuditLog audit = captureAudit();
        assertEquals("INVALID_NEW_PASSWORD", audit.getReasonCode());
        verify(userRepository, never()).findByUsername(anyString());
    }

    @Test
    @DisplayName("审计写入失败 - 改密仍然成功（审计不阻断主流程）")
    void auditFailureDoesNotBreakPasswordChange() {
        User target = user(2, "testuser", "$2a$old");
        when(userRepository.findByUsername("testuser")).thenReturn(Optional.of(target));
        when(passwordEncoder.matches("oldpass123", "$2a$old")).thenReturn(true);
        when(passwordEncoder.encode("newpass123")).thenReturn("$2a$new");
        when(passwordAuditLogRepository.save(any(PasswordAuditLog.class)))
                .thenThrow(new RuntimeException("db is down"));

        Map<String, Object> result = authService.resetPassword(
                request("testuser", "oldpass123", "newpass123"));

        assertEquals("密码重置成功", result.get("message"));
        verify(userRepository).save(target);
    }

    @Test
    @DisplayName("审计条目不含明文口令与哈希")
    void auditEntryHasNoPasswordMaterial() {
        User target = user(2, "testuser", "$2a$oldhash");
        when(userRepository.findByUsername("testuser")).thenReturn(Optional.of(target));
        when(passwordEncoder.matches("oldpass123", "$2a$oldhash")).thenReturn(true);
        when(passwordEncoder.encode("newpass123")).thenReturn("$2a$newhash");

        authService.resetPassword(request("testuser", "oldpass123", "newpass123"));

        // Lombok @Data 的 toString 会输出全部字段，用它做一次"全字段快照"式的泄漏检查
        String dump = captureAudit().toString();
        assertFalse(dump.contains("oldpass123"), "审计条目不应出现旧口令");
        assertFalse(dump.contains("newpass123"), "审计条目不应出现新口令");
        assertFalse(dump.contains("$2a$oldhash"), "审计条目不应出现旧哈希");
        assertFalse(dump.contains("$2a$newhash"), "审计条目不应出现新哈希");
    }

    // ==================== 查询接口权限 ====================

    @Test
    @DisplayName("口令审计查询 - 普通用户 403")
    void passwordAuditRejectsNonAdmin() {
        OperationLogController controller = new OperationLogController(
                mock(OperationLogRepository.class), passwordAuditLogRepository);

        Authentication normalUser = new UsernamePasswordAuthenticationToken(
                user(3, "bob", "$2a$bob"), null,
                Collections.singletonList(new SimpleGrantedAuthority("ROLE_USER")));

        BusinessException ex = assertThrows(BusinessException.class,
                () -> controller.passwordAudit(null, normalUser));
        assertEquals(HttpStatus.FORBIDDEN, ex.getStatus());
        verify(passwordAuditLogRepository, never()).findTop50ByOrderByCreatedAtDesc();
    }

    @Test
    @DisplayName("口令审计查询 - 管理员可按账号筛选")
    void passwordAuditAllowsAdminWithFilter() {
        OperationLogController controller = new OperationLogController(
                mock(OperationLogRepository.class), passwordAuditLogRepository);

        PasswordAuditLog entry = new PasswordAuditLog();
        entry.setTargetUsername("testuser");
        when(passwordAuditLogRepository.findTop50ByTargetUsernameOrderByCreatedAtDesc("testuser"))
                .thenReturn(Collections.singletonList(entry));

        Authentication admin = new UsernamePasswordAuthenticationToken(
                user(1, "admin", "$2a$admin"), null,
                Arrays.asList(new SimpleGrantedAuthority("ROLE_ADMIN")));

        assertEquals(1, controller.passwordAudit(" testuser ", admin).size());
        verify(passwordAuditLogRepository).findTop50ByTargetUsernameOrderByCreatedAtDesc("testuser");
    }
}
