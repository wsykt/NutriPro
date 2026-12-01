package com.health.util;

import com.health.entity.User;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.security.core.Authentication;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 从认证上下文取用户名（2026-10-27，E2E 发现）。
 *
 * 背景：端到端跑一遍才发现，发布记录里的操作人字段存的是
 * {@code com.health.entity.User@59b79836} —— 因为 {@code JwtFilter} 放进
 * Authentication 的 principal 是 **User 实体**，而
 * {@code AbstractAuthenticationToken.getName()} 的实现是
 * {@code getPrincipal().toString()}，实体没重写 toString。
 *
 * 单元测试里一直传 {@code "dietitian-a"} 这种字符串，把问题完全掩盖了。
 * 这组用例钉住"从真实 principal 取名字"这条路径。
 */
class AuthUtilUsernameTest {

    private static User user(String username) {
        User u = new User();
        u.setUsername(username);
        return u;
    }

    @Test
    @DisplayName("principal 是 User 实体 → 取 username（不是对象哈希）")
    void principalIsUser() {
        Authentication auth = mock(Authentication.class);
        when(auth.getPrincipal()).thenReturn(user("admin"));
        // 故意让 getName 返回实体 toString，模拟真实 JwtFilter 下的行为
        when(auth.getName()).thenReturn("com.health.entity.User@59b79836");

        assertEquals("admin", AuthUtil.username(auth));
    }

    @Test
    @DisplayName("principal 是 User 但用户名为空 → 回退到 getName")
    void blankUsernameFallsBack() {
        Authentication auth = mock(Authentication.class);
        when(auth.getPrincipal()).thenReturn(user("  "));
        when(auth.getName()).thenReturn("someone");

        assertEquals("someone", AuthUtil.username(auth));
    }

    @Test
    @DisplayName("兜底：拿到实体 toString 时返回 null，绝不把对象哈希写进审计字段")
    void entityToStringIsRejected() {
        Authentication auth = mock(Authentication.class);
        when(auth.getPrincipal()).thenReturn("anonymous");
        when(auth.getName()).thenReturn("com.health.entity.User@59b79836");

        assertNull(AuthUtil.username(auth),
                "宁可为空，也不要让审计字段变成一串看不懂的哈希");
    }

    @Test
    @DisplayName("authentication 为 null → null（不抛异常）")
    void nullAuth() {
        assertNull(AuthUtil.username(null));
    }

    @Test
    @DisplayName("普通字符串 principal 正常返回")
    void stringPrincipal() {
        Authentication auth = mock(Authentication.class);
        when(auth.getPrincipal()).thenReturn("admin");
        when(auth.getName()).thenReturn("admin");
        assertEquals("admin", AuthUtil.username(auth));
    }
}
