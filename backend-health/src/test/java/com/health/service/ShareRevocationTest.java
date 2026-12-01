package com.health.service;

import com.health.entity.FamilyRelation;
import com.health.entity.ShareToken;
import com.health.entity.User;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.ShareTokenRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessDenialReason;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 分享链接与撤权失效（docs/227，2026-11-14）。
 *
 * <p>漏洞：创建分享时按 {@code EXPORT} 判定一次代管权限，读取时不再复查。
 * 监护人把被监护人的数据分享出去后，即使代管被解除，链接仍能读到数据。</p>
 *
 * <p>修复后的契约：代分享链接（owner != subject）每次读取都按当前关系复查
 * {@code EXPORT}；本人分享（owner == subject）不查关系；拒绝原因可区分，
 * 且被拒绝的读取不计入访问审计。</p>
 */
@DisplayName("分享链接与撤权失效")
class ShareRevocationTest {

    private ShareTokenRepository shareTokenRepository;
    private UserRepository userRepository;
    private ExerciseRecordRepository exerciseRecordRepository;
    private FamilyRelationRepository relationRepository;

    private FamilyRelationService relationService;
    private ShareService shareService;

    private FamilyRelation relation;
    private ShareToken stored;

    @BeforeEach
    void setUp() {
        shareTokenRepository = mock(ShareTokenRepository.class);
        userRepository = mock(UserRepository.class);
        exerciseRecordRepository = mock(ExerciseRecordRepository.class);
        relationRepository = mock(FamilyRelationRepository.class);

        // 关系状态是可变事实：解除关系会把它写成 rejected
        relation = new FamilyRelation();
        relation.setRelationId(100);
        relation.setGuardianId(1);
        relation.setWardId(7);
        relation.setStatus("confirmed");

        when(relationRepository.findById(100)).thenReturn(Optional.of(relation));
        when(relationRepository.findByGuardianIdAndWardId(1, 7)).thenReturn(Optional.of(relation));
        when(relationRepository.existsByGuardianIdAndWardIdAndStatus(1, 7, "confirmed"))
                .thenAnswer(inv -> "confirmed".equals(relation.getStatus()));
        when(relationRepository.save(any(FamilyRelation.class))).thenAnswer(inv -> inv.getArgument(0));

        User guardian = new User();
        guardian.setUserId(1);
        guardian.setUsername("guardian");
        User ward = new User();
        ward.setUserId(7);
        ward.setUsername("ward");
        ward.setAge(34);
        ward.setGender("女");
        ward.setHeight(162.0);
        ward.setWeight(55.0);
        ward.setAllergicFoods("花生");
        when(userRepository.findById(1)).thenReturn(Optional.of(guardian));
        when(userRepository.findById(7)).thenReturn(Optional.of(ward));

        when(shareTokenRepository.save(any(ShareToken.class))).thenAnswer(inv -> {
            ShareToken st = inv.getArgument(0);
            if (st.getId() == null) st.setId(1);
            stored = st;
            return st;
        });
        when(shareTokenRepository.findByTokenHash(any(String.class)))
                .thenAnswer(inv -> Optional.ofNullable(stored)
                        .filter(st -> st.getTokenHash().equals(inv.getArgument(0))));

        relationService = new FamilyRelationService(relationRepository, userRepository);
        shareService = new ShareService(shareTokenRepository, userRepository,
                exerciseRecordRepository, relationService);
    }

    private String createGuardianShare() {
        return (String) shareService.create(
                1, 7, Arrays.asList("profile_basic"), 24, "给张医生").get("token");
    }

    @Test
    @DisplayName("撤权后读取被拒：链接本身有效，但分享者已无 EXPORT 权限")
    void deniedAfterRelationRevoked() {
        String token = createGuardianShare();

        // 被监护人解除代管：关系写终态 rejected，监护人身份立即消失
        relationService.deleteRelation(7, 100);
        assertFalse(relationService.isConfirmedGuardian(1, 7));

        ShareService.ShareAccessDeniedException e = assertThrows(
                ShareService.ShareAccessDeniedException.class, () -> shareService.view(token));
        assertEquals(AccessDenialReason.RELATION_REVOKED, e.getReason(), "拒绝原因必须可区分");
        assertTrue(e.getMessage().contains("授权已失效"));
        assertEquals(0, stored.getAccessCount(), "被拒绝的读取不应计入访问审计");
        assertNull(stored.getLastAccessedAt());
    }

    @Test
    @DisplayName("未撤权时正常可读（对照组，证明上面的拒绝不是因桩失效）")
    void readableWhileRelationConfirmed() {
        String token = createGuardianShare();

        @SuppressWarnings("unchecked")
        Map<String, Object> data = (Map<String, Object>) shareService.view(token).get("data");
        assertNotNull(data.get("profile"));
        assertEquals(1, stored.getAccessCount());
        assertNotNull(stored.getLastAccessedAt());
    }

    @Test
    @DisplayName("本人分享不受影响：owner == subject 不查关系，代管撤销后照常可读")
    void selfShareUnaffectedByRelationState() {
        // 本人 7 分享自己的数据
        String token = (String) shareService.create(
                7, 7, Arrays.asList("profile_basic"), 24, "给自己").get("token");

        // 即便 7 与 1 的关系是 rejected，也与本人分享无关
        relation.setStatus("rejected");
        @SuppressWarnings("unchecked")
        Map<String, Object> data = (Map<String, Object>) shareService.view(token).get("data");
        assertNotNull(data.get("profile"));

        verify(relationRepository, never())
                .existsByGuardianIdAndWardIdAndStatus(anyInt(), anyInt(), anyString());
    }

    @Test
    @DisplayName("读取中途撤权：两次复查之间关系被解除，不返回已取到的数据")
    void revokedWhileReading() {
        String token = createGuardianShare();

        AtomicInteger checks = new AtomicInteger();
        // 第 1 次复查仍有效（放行取数）；第 2 次复查时关系已被解除。
        // 新口径用 findGrant 一次拿到状态+范围+生效期，因此把撤权模拟挂在
        // findByGuardianIdAndWardId 上，仍保持"取数前后各复查一次"的语义。
        when(relationRepository.findByGuardianIdAndWardId(1, 7))
                .thenAnswer(inv -> {
                    int n = checks.incrementAndGet();
                    if (n >= 2) relation.setStatus("rejected");
                    return Optional.of(relation);
                });

        ShareService.ShareAccessDeniedException e = assertThrows(
                ShareService.ShareAccessDeniedException.class, () -> shareService.view(token));
        assertEquals(AccessDenialReason.RELATION_REVOKED, e.getReason());
        assertEquals(2, checks.get(), "取数前后各复查一次，才能挡住中途撤权");
        assertEquals(0, stored.getAccessCount(), "中途被拒同样不计数");
    }

    @Test
    @DisplayName("历史链接：关系仅 pending 时读取被拒，原因区别于 NOT_RELATED")
    void pendingRelationGetsItsOwnReason() {
        relation.setStatus("pending");
        String token = createGuardianShare();

        ShareService.ShareAccessDeniedException e = assertThrows(
                ShareService.ShareAccessDeniedException.class, () -> shareService.view(token));
        assertEquals(AccessDenialReason.RELATION_PENDING, e.getReason());
    }

    @Test
    @DisplayName("关系查询故障：fail-closed 拒绝，原因为 LOOKUP_UNAVAILABLE（不是 500/放行）")
    void lookupFailureFailsClosed() {
        String token = createGuardianShare();
        when(relationRepository.findByGuardianIdAndWardId(1, 7))
                .thenThrow(new RuntimeException("db down"));

        ShareService.ShareAccessDeniedException e = assertThrows(
                ShareService.ShareAccessDeniedException.class, () -> shareService.view(token));
        assertEquals(AccessDenialReason.LOOKUP_UNAVAILABLE, e.getReason());
    }

    @Test
    @DisplayName("无关系：关系行不存在时读取被拒，原因为 NOT_RELATED")
    void noRelationGetsNotRelatedReason() {
        String token = createGuardianShare();
        // 关系行消失（历史脏数据/物理删除），既非 confirmed 也非 pending/rejected
        when(relationRepository.findByGuardianIdAndWardId(1, 7)).thenReturn(Optional.empty());
        when(relationRepository.existsByGuardianIdAndWardIdAndStatus(1, 7, "confirmed"))
                .thenReturn(false);

        ShareService.ShareAccessDeniedException e = assertThrows(
                ShareService.ShareAccessDeniedException.class, () -> shareService.view(token));
        assertEquals(AccessDenialReason.NOT_RELATED, e.getReason());
        assertEquals(0, stored.getAccessCount());
    }

    @Test
    @DisplayName("重新确认授权后旧链接复活（当前语义：链接跟随当前授权），新链接亦可读")
    void oldTokenRevivesAfterReauthorization() {
        String oldToken = createGuardianShare();
        relationService.deleteRelation(7, 100);
        assertThrows(ShareService.ShareAccessDeniedException.class, () -> shareService.view(oldToken));

        // ward 解除后，guardian 重新发起邀请，ward 确认
        User ward = userRepository.findById(7).get();
        when(userRepository.findByUsername("ward")).thenReturn(Optional.of(ward));
        when(relationRepository.findByGuardianIdAndWardId(7, 1)).thenReturn(Optional.empty());
        relationService.addRelation(1, "ward");
        relationService.confirmRelation(7, 100);
        assertTrue(relationService.isConfirmedGuardian(1, 7));

        @SuppressWarnings("unchecked")
        Map<String, Object> revived = (Map<String, Object>) shareService.view(oldToken).get("data");
        assertNotNull(revived.get("profile"), "旧链接跟随当前授权重新可用");
        assertEquals(1, stored.getAccessCount());

        String newToken = createGuardianShare();
        @SuppressWarnings("unchecked")
        Map<String, Object> fresh = (Map<String, Object>) shareService.view(newToken).get("data");
        assertNotNull(fresh.get("profile"), "重新授权后新建链接可用");
    }
}
