package com.health.service;

import com.health.entity.FamilyRelation;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.UserRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 家庭监护关系授权契约测试（S1.1，2026-10-26）。
 *
 * 为什么这块最要紧
 * ---------------
 * 整个项目的读权限判定最终都落到 {@code isConfirmedGuardian}：
 * `AuthUtil.canViewUserData` 和 `AuthUtil.resolveOperateUserId` 都依赖它。
 * 也就是说 —— **谁能确认一条监护关系，谁就获得了对另一个人健康数据的访问权**。
 *
 * 审计时发现这里实现是对的（只有被监护人能确认、pending 不算数、防自己加自己、
 * 防双向嵌套、删除需是关系一方），但**一条测试都没有**。任何人改坏其中一行，
 * 现有 230 项测试全绿，而后果是任意登录用户可给自己授权看别人的数据。
 *
 * 这里把五条边界钉住，并且**验证被拒时不落库** —— 只抛异常但已经 save 了，
 * 等于没拦住。
 */
@DisplayName("家庭监护关系授权（权限体系的根基）")
class FamilyRelationAuthorizationTest {

    private FamilyRelationRepository relationRepo;
    private UserRepository userRepo;
    private FamilyRelationService service;

    @BeforeEach
    void setUp() {
        relationRepo = mock(FamilyRelationRepository.class);
        userRepo = mock(UserRepository.class);
        service = new FamilyRelationService(relationRepo, userRepo);
        // withNames 会回填用户名，这里不关心，统一返回空
        when(userRepo.findById(anyInt())).thenReturn(Optional.empty());
    }

    private FamilyRelation relation(int guardianId, int wardId, String status) {
        FamilyRelation r = new FamilyRelation();
        r.setRelationId(100);
        r.setGuardianId(guardianId);
        r.setWardId(wardId);
        r.setStatus(status);
        return r;
    }

    // ---------------------------------------------------------------- 确认

    @Test
    @DisplayName("只有被监护人能确认邀请；监护人自己确认被拒且不落库")
    void onlyWardCanConfirm() {
        when(relationRepo.findById(100)).thenReturn(Optional.of(relation(1, 2, "pending")));

        // 监护人 1 想自己确认（把 pending 变 confirmed 就能看数据了）→ 必须拒绝
        RuntimeException e = assertThrows(RuntimeException.class,
                () -> service.confirmRelation(1, 100));
        assertTrue(e.getMessage().contains("被监护人"), "应明确告知只有被监护人可确认");
        verify(relationRepo, never()).save(any());
    }

    @Test
    @DisplayName("无关第三方不能确认邀请")
    void strangerCannotConfirm() {
        when(relationRepo.findById(100)).thenReturn(Optional.of(relation(1, 2, "pending")));

        assertThrows(RuntimeException.class, () -> service.confirmRelation(99, 100));
        verify(relationRepo, never()).save(any());
    }

    @Test
    @DisplayName("被监护人确认成功 → 状态变 confirmed")
    void wardConfirmsSuccessfully() {
        FamilyRelation pending = relation(1, 2, "pending");
        when(relationRepo.findById(100)).thenReturn(Optional.of(pending));
        when(relationRepo.save(any())).thenAnswer(inv -> inv.getArgument(0));

        FamilyRelation result = service.confirmRelation(2, 100);

        assertEquals("confirmed", result.getStatus());
        verify(relationRepo).save(any());
    }

    @Test
    @DisplayName("非 pending 状态不可确认（防重复确认/已拒绝的再确认）")
    void onlyPendingCanBeConfirmed() {
        when(relationRepo.findById(100)).thenReturn(Optional.of(relation(1, 2, "rejected")));

        assertThrows(RuntimeException.class, () -> service.confirmRelation(2, 100));
        verify(relationRepo, never()).save(any());
    }

    @Test
    @DisplayName("关系不存在 → 报错而不是静默成功")
    void missingRelationThrows() {
        when(relationRepo.findById(404)).thenReturn(Optional.empty());
        assertThrows(RuntimeException.class, () -> service.confirmRelation(2, 404));
    }

    // ---------------------------------------------------------------- 拒绝

    @Test
    @DisplayName("只有被监护人能拒绝邀请")
    void onlyWardCanReject() {
        when(relationRepo.findById(100)).thenReturn(Optional.of(relation(1, 2, "pending")));

        assertThrows(RuntimeException.class, () -> service.rejectRelation(1, 100));
        verify(relationRepo, never()).save(any());
    }

    // ---------------------------------------------------------------- 创建

    @Test
    @DisplayName("不能把自己添加为亲属")
    void cannotAddSelf() {
        com.health.entity.User me = new com.health.entity.User();
        me.setUserId(1);
        me.setUsername("me");
        when(userRepo.findByUsername("me")).thenReturn(Optional.of(me));

        RuntimeException e = assertThrows(RuntimeException.class,
                () -> service.addRelation(1, "me"));
        assertTrue(e.getMessage().contains("自己"));
        verify(relationRepo, never()).save(any());
    }

    @Test
    @DisplayName("禁止双向嵌套：对方已把我加为亲属时不允许反向再建")
    void noBidirectionalNesting() {
        com.health.entity.User ward = new com.health.entity.User();
        ward.setUserId(2);
        ward.setUsername("ward");
        when(userRepo.findByUsername("ward")).thenReturn(Optional.of(ward));
        // 2 号已经把 1 号加为亲属（pending 或 confirmed 都算）
        when(relationRepo.findByGuardianIdAndWardId(2, 1))
                .thenReturn(Optional.of(relation(2, 1, "pending")));

        RuntimeException e = assertThrows(RuntimeException.class,
                () -> service.addRelation(1, "ward"));
        assertTrue(e.getMessage().contains("双向"));
        verify(relationRepo, never()).save(any());
    }

    @Test
    @DisplayName("用户名不存在 → 报错，不创建空关系")
    void unknownWardRejected() {
        when(userRepo.findByUsername("ghost")).thenReturn(Optional.empty());
        assertThrows(RuntimeException.class, () -> service.addRelation(1, "ghost"));
        verify(relationRepo, never()).save(any());
    }

    // ---------------------------------------------------------------- 删除

    @Test
    @DisplayName("与关系无关的第三方不能删除")
    void strangerCannotDelete() {
        when(relationRepo.findById(100)).thenReturn(Optional.of(relation(1, 2, "confirmed")));

        assertThrows(RuntimeException.class, () -> service.deleteRelation(99, 100));
        verify(relationRepo, never()).save(any());
        verify(relationRepo, never()).delete(any());
    }

    @Test
    @DisplayName("监护人可解除关系：写终态 rejected（不物理删除，保留撤销证据）")
    void guardianCanDelete() {
        FamilyRelation rel = relation(1, 2, "confirmed");
        when(relationRepo.findById(100)).thenReturn(Optional.of(rel));
        service.deleteRelation(1, 100);
        assertEquals("rejected", rel.getStatus(), "解除后关系必须落到终态，isConfirmedGuardian 立即为 false");
        verify(relationRepo).save(rel);
        verify(relationRepo, never()).delete(any());
    }

    @Test
    @DisplayName("被监护人也可解除关系：同样写终态 rejected")
    void wardCanDelete() {
        FamilyRelation rel = relation(1, 2, "confirmed");
        when(relationRepo.findById(100)).thenReturn(Optional.of(rel));
        service.deleteRelation(2, 100);
        assertEquals("rejected", rel.getStatus());
        verify(relationRepo).save(rel);
        verify(relationRepo, never()).delete(any());
    }

    @Test
    @DisplayName("解除后立即失效：confirmed=false，且原因可区分（rejected）")
    void revokedRelationIsImmediatelyInvalid() {
        when(relationRepo.existsByGuardianIdAndWardIdAndStatus(1, 2, "confirmed")).thenReturn(false);
        when(relationRepo.findByGuardianIdAndWardId(1, 2))
                .thenReturn(Optional.of(relation(1, 2, "rejected")));

        assertFalse(service.isConfirmedGuardian(1, 2));
        assertTrue(service.isRevokedRelation(1, 2), "拒绝/解除必须能被识别为已失效，而不是当作从未有关系");
        assertFalse(service.isPendingRelation(1, 2));
    }


    @Test
    @DisplayName("只有 confirmed 才算监护人：pending 不算")
    void pendingIsNotGuardian() {
        when(relationRepo.existsByGuardianIdAndWardIdAndStatus(1, 2, "confirmed"))
                .thenReturn(false);

        assertFalse(service.isConfirmedGuardian(1, 2),
                "pending 邀请不能直接授予数据访问权");
    }

    @Test
    @DisplayName("confirmed 才算监护人")
    void confirmedIsGuardian() {
        when(relationRepo.existsByGuardianIdAndWardIdAndStatus(1, 2, "confirmed"))
                .thenReturn(true);
        assertTrue(service.isConfirmedGuardian(1, 2));
    }

    @Test
    @DisplayName("入参为 null 时返回 false（不抛异常、不查库）")
    void nullSafe() {
        assertFalse(service.isConfirmedGuardian(null, 2));
        assertFalse(service.isConfirmedGuardian(1, null));
        verify(relationRepo, never()).existsByGuardianIdAndWardIdAndStatus(anyInt(), anyInt(), eq("confirmed"));
    }
}
