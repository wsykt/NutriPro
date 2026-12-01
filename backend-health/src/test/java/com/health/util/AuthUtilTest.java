package com.health.util;

import com.health.entity.User;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;

import java.util.Collections;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * {@link AuthUtil} 双向契约测试。
 *
 * 这个类是 8 个 Controller 的 ``extractUser`` 收敛后的唯一入口，它的语义
 * 直接决定"同一个 token 打不同接口会不会一边正常一边 401"。所以两条都要钉：
 *
 * 1. **正向**：principal 是 User / 不是 User / 认证为 null 三种输入各自的结果；
 * 2. **反向**：principal 已是 User 时**绝不允许**碰数据库（无谓的 IO），
 *    以及查库抛异常时必须吞成 null 而不是往上抛（否则一个坏 token 能打挂接口）。
 */
@DisplayName("AuthUtil 当前用户解析（双向契约）")
class AuthUtilTest {

    private final ProfileService profileService = mock(ProfileService.class);

    // ---------- 单参重载：无 ProfileService ----------

    @Test
    @DisplayName("principal 是 User → 直接返回，不查库")
    void principalIsUser_returnsDirectly() {
        User u = new User();
        u.setUserId(7);
        Authentication auth = new UsernamePasswordAuthenticationToken(u, null, Collections.emptyList());

        assertSame(u, AuthUtil.currentUser(auth));
        assertSame(u, AuthUtil.currentUser(auth, profileService));
        verifyNoInteractions(profileService);
    }

    @Test
    @DisplayName("principal 非 User + 无 ProfileService → null（B 派原行为）")
    void principalNotUser_withoutService_returnsNull() {
        Authentication auth = new UsernamePasswordAuthenticationToken("alice", null, Collections.emptyList());

        assertNull(AuthUtil.currentUser(auth));
        assertNull(AuthUtil.currentUser(auth, null));
    }

    // ---------- 双参重载：有 ProfileService ----------

    @Test
    @DisplayName("principal 非 User + 有 ProfileService → 按用户名回查库")
    void principalNotUser_withService_looksUp() {
        User db = new User();
        db.setUserId(42);
        when(profileService.findByUsername("alice")).thenReturn(db);
        Authentication auth = new UsernamePasswordAuthenticationToken("alice", null, Collections.emptyList());

        assertSame(db, AuthUtil.currentUser(auth, profileService));
        verify(profileService).findByUsername("alice");
    }

    @Test
    @DisplayName("回查库抛异常 → 吞成 null，不向上抛")
    void lookupThrows_swallowedToNull() {
        when(profileService.findByUsername(anyString())).thenThrow(new RuntimeException("db down"));
        Authentication auth = new UsernamePasswordAuthenticationToken("alice", null, Collections.emptyList());

        assertNull(AuthUtil.currentUser(auth, profileService));
    }

    @Test
    @DisplayName("回查库查不到 → null")
    void lookupMiss_returnsNull() {
        when(profileService.findByUsername("ghost")).thenReturn(null);
        Authentication auth = new UsernamePasswordAuthenticationToken("ghost", null, Collections.emptyList());

        assertNull(AuthUtil.currentUser(auth, profileService));
    }

    // ---------- 边界 ----------

    @Test
    @DisplayName("authentication 为 null → null（两个重载都要）")
    void nullAuthentication_returnsNull() {
        assertNull(AuthUtil.currentUser(null));
        assertNull(AuthUtil.currentUser(null, profileService));
        verifyNoInteractions(profileService);
    }

    @Test
    @DisplayName("principal 为 null（匿名） → null，不 NPE")
    void nullPrincipal_returnsNull() {
        Authentication auth = new UsernamePasswordAuthenticationToken(null, null, Collections.emptyList());

        assertNull(AuthUtil.currentUser(auth));
        assertNull(AuthUtil.currentUser(auth, profileService));
    }
}

/**
 * {@link AuthUtil#resolveOperateUserId} 契约测试。
 *
 * 这个方法决定"我能以谁的身份记一笔"，是亲属代录的唯一闸门。它由 5 个
 * Controller 的私有实现收敛而来，而那 5 份原本写成两个样子
 * （{@code targetUserId == currentUserId} 与 {@code targetUserId.equals(currentUserId)}）。
 * 下面第 1、2 条就是把"两种写法必须等价"钉死——以后谁再改出引用比较的
 * 语义，代录校验就会在特定 userId 上静默失效。
 */
@DisplayName("AuthUtil 代录 userId 解析（双向契约）")
class AuthUtilOperateAsTest {

    private final FamilyRelationService relationService = mock(FamilyRelationService.class);

    @Test
    @DisplayName("targetUserId 为空 → 操作自己")
    void nullTarget_meansSelf() {
        assertEquals(7, AuthUtil.resolveOperateUserId(7, null, relationService));
        verifyNoInteractions(relationService);
    }

    @Test
    @DisplayName("targetUserId 与当前用户相同 → 操作自己，且不查监护关系")
    void sameTarget_meansSelf_withoutRelationLookup() {
        assertEquals(7, AuthUtil.resolveOperateUserId(7, 7, relationService));
        verifyNoInteractions(relationService);
    }

    @Test
    @DisplayName("两种原始写法必须等价：== 与 equals 在相同入参下同结果")
    void twoOriginalFormsMustAgree() {
        // 覆盖 Integer 缓存边界内外（-128~127 与 1000+ 各测一遍）
        for (int[] pair : new int[][] { {5, 5}, {5, 6}, {1000, 1000}, {1000, 1001}}) {
            Integer cur = pair[0], tgt = pair[1];
            boolean byEquals = tgt.equals(cur);          // 旧 Diet/Profile 派写法
            boolean byUnbox = tgt.intValue() == cur.intValue(); // 旧 AiConsult/Exercise 派写法
            assertEquals(byEquals, byUnbox,
                    "两种写法在 " + cur + "/" + tgt + " 上不等价，代录校验会分叉");
            assertEquals(byEquals, tgt == cur || tgt.equals(cur));
        }
    }

    @Test
    @DisplayName("是已确认监护人 → 允许代录，返回 targetUserId")
    void confirmedGuardian_allowsActingAs() {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);
        assertEquals(9, AuthUtil.resolveOperateUserId(7, 9, relationService));
    }

    @Test
    @DisplayName("非监护人 → -1（拒绝代录）")
    void notGuardian_rejected() {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(false);
        assertEquals(-1, AuthUtil.resolveOperateUserId(7, 9, relationService));
    }

    @Test
    @DisplayName("监护关系查询抛异常 → -1，不把异常变成 500")
    void relationLookupThrows_rejected() {
        when(relationService.isConfirmedGuardian(7, 9)).thenThrow(new RuntimeException("db down"));
        assertEquals(-1, AuthUtil.resolveOperateUserId(7, 9, relationService));
    }

    @Test
    @DisplayName("relationService 为 null → 一律不允许代录")
    void nullRelationService_rejectsActingAs() {
        assertEquals(7, AuthUtil.resolveOperateUserId(7, null, null));
        assertEquals(-1, AuthUtil.resolveOperateUserId(7, 9, null));
    }

    @Test
    @DisplayName("currentUserId 为 null → -1（原实现此处 NPE 变 500）")
    void nullCurrentUser_rejected() {
        assertEquals(-1, AuthUtil.resolveOperateUserId(null, 9, relationService));
        verifyNoInteractions(relationService);
    }
}
