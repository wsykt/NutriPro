package com.health;

import com.health.entity.User;
import com.health.repository.UserRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.core.env.Environment;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;

import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * 管理员口令初始化（docs/175）。
 *
 * <p>要守住的三件事：</p>
 * <ol>
 *   <li>账号已存在 → 重复启动**不重置**口令</li>
 *   <li>固定演示口令只在显式开启演示播种时使用</li>
 *   <li>生产环境不回退到固定口令</li>
 * </ol>
 */
class AdminPasswordInitTest {

    private UserRepository userRepository;
    private PasswordEncoder passwordEncoder;
    private Environment env;
    private DataInitializer initializer;

    @BeforeEach
    void setUp() {
        userRepository = mock(UserRepository.class);
        passwordEncoder = new BCryptPasswordEncoder();
        env = mock(Environment.class);

        // 默认：非生产、未开启演示播种
        when(env.getActiveProfiles()).thenReturn(new String[0]);
        when(env.getProperty("app.env")).thenReturn(null);
        when(env.getProperty("ENV_MODE")).thenReturn(null);
        when(env.getProperty("app.demo-seed")).thenReturn(null);
        when(env.getProperty("APP_DEMO_SEED")).thenReturn(null);

        initializer = new DataInitializer(
                userRepository, null, null, null, null, null, null,
                passwordEncoder, mock(JdbcTemplate.class), env);
    }

    private User existingAdmin(String rawPassword) {
        User user = new User();
        user.setUsername("admin");
        user.setRole("admin");
        user.setPassword(passwordEncoder.encode(rawPassword));
        return user;
    }

    @Test
    @DisplayName("已有 admin 账号：重复启动不重置口令")
    void existingAdminPasswordIsNeverReset() throws Exception {
        User admin = existingAdmin("MyOwnPassword!2026");
        String before = admin.getPassword();
        when(userRepository.findByUsername("admin")).thenReturn(Optional.of(admin));

        invokeInitAdminUser();

        // 既没保存过，也没改过口令
        verify(userRepository, never()).save(any(User.class));
        assertEquals(before, admin.getPassword(), "口令不得被改写");
        assertTrue(passwordEncoder.matches("MyOwnPassword!2026", admin.getPassword()));
        assertFalse(passwordEncoder.matches("admin123", admin.getPassword()),
                "绝不能变成固定演示口令");
    }

    @Test
    @DisplayName("未开启演示播种：新建 admin 用随机口令，不用 admin123")
    void newAdminWithoutDemoSeedGetsRandomPassword() throws Exception {
        when(userRepository.findByUsername("admin")).thenReturn(Optional.empty());

        invokeInitAdminUser();

        ArgumentCaptor<User> captor = ArgumentCaptor.forClass(User.class);
        verify(userRepository).save(captor.capture());
        User saved = captor.getValue();
        assertEquals("admin", saved.getUsername());
        assertEquals("admin", saved.getRole());
        assertFalse(passwordEncoder.matches("admin123", saved.getPassword()),
                "默认不得使用固定演示口令");
    }

    @Test
    @DisplayName("显式开启演示播种：才使用 admin123")
    void demoSeedFlagEnablesFixedPassword() throws Exception {
        when(userRepository.findByUsername("admin")).thenReturn(Optional.empty());
        when(env.getProperty("app.demo-seed")).thenReturn("true");

        invokeInitAdminUser();

        ArgumentCaptor<User> captor = ArgumentCaptor.forClass(User.class);
        verify(userRepository).save(captor.capture());
        assertTrue(passwordEncoder.matches("admin123", captor.getValue().getPassword()));
    }

    @Test
    @DisplayName("生产环境：已存在账号也不重置，即使演示播种开着")
    void prodNeverResetsEvenWithDemoFlag() throws Exception {
        when(env.getActiveProfiles()).thenReturn(new String[]{"prod"});
        when(env.getProperty("app.demo-seed")).thenReturn("true");

        User admin = existingAdmin("ProdSecret!2026");
        String before = admin.getPassword();
        when(userRepository.findByUsername("admin")).thenReturn(Optional.of(admin));

        invokeInitAdminUser();

        verify(userRepository, never()).save(any(User.class));
        assertEquals(before, admin.getPassword());
        assertFalse(passwordEncoder.matches("admin123", admin.getPassword()));
    }

    @Test
    @DisplayName("生产环境：不存在账号时创建，但不用固定口令")
    void prodCreatesWithoutFixedPassword() throws Exception {
        when(env.getActiveProfiles()).thenReturn(new String[]{"prod"});
        when(userRepository.findByUsername("admin")).thenReturn(Optional.empty());

        invokeInitAdminUser();

        ArgumentCaptor<User> captor = ArgumentCaptor.forClass(User.class);
        verify(userRepository).save(captor.capture());
        assertFalse(passwordEncoder.matches("admin123", captor.getValue().getPassword()));
    }

    @Test
    @DisplayName("启动自检：已有 admin 仍用公开演示口令时能检出，且不改口令")
    void detectsKnownDemoPasswordWithoutChangingIt() {
        User admin = existingAdmin("admin123");
        String before = admin.getPassword();

        assertTrue(initializer.usesKnownDemoPassword(admin), "应检出公开演示口令");

        assertEquals(before, admin.getPassword(), "自检只读，不得改写口令");
        verify(userRepository, never()).save(any(User.class));
    }

    @Test
    @DisplayName("启动自检：已有 admin 用强口令时不误报")
    void strongPasswordIsNotFlagged() {
        User admin = existingAdmin("MyOwnPassword!2026");

        assertFalse(initializer.usesKnownDemoPassword(admin));
    }

    @Test
    @DisplayName("启动自检：账号不存在或口令为空时不报错")
    void missingOrEmptyAdminIsSafe() {
        assertFalse(initializer.usesKnownDemoPassword(null));

        User empty = new User();
        empty.setUsername("admin");
        assertFalse(initializer.usesKnownDemoPassword(empty));
    }

    private void invokeInitAdminUser() throws Exception {
        java.lang.reflect.Method method =
                DataInitializer.class.getDeclaredMethod("initAdminUser");
        method.setAccessible(true);
        method.invoke(initializer);
    }
}
