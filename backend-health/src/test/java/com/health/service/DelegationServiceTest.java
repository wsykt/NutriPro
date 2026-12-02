package com.health.service;

import com.health.dto.AddMealRequest;
import com.health.entity.DelegationAuditLog;
import com.health.entity.DietMeal;
import com.health.entity.FamilyRelation;
import com.health.repository.FamilyRelationRepository;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.DelegationDeniedException;
import com.health.security.DelegationGrant;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;

import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doNothing;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import org.springframework.dao.CannotAcquireLockException;

/**
 * 代管服务端判定：subject 推导、范围/时间窗、撤销复查、同构拒绝、审计。
 */
class DelegationServiceTest {

    private FamilyRelationRepository relationRepository;
    private FamilyRelationService relationService;
    private DelegationAuditService auditService;
    private DietService dietService;
    private DelegationService service;

    @BeforeEach
    void setUp() {
        relationRepository = mock(FamilyRelationRepository.class);
        relationService = mock(FamilyRelationService.class);
        auditService = mock(DelegationAuditService.class);
        dietService = mock(DietService.class);
        service = new DelegationService(relationRepository, relationService, auditService, dietService);
    }

    private static FamilyRelation relation(int relationId, int guardianId, int wardId,
                                           String status, String scope,
                                           LocalDateTime from, LocalDateTime until,
                                           LocalDateTime revokedAt) {
        FamilyRelation r = new FamilyRelation();
        r.setRelationId(relationId);
        r.setGuardianId(guardianId);
        r.setWardId(wardId);
        r.setStatus(status);
        r.setScope(scope);
        r.setEffectiveFrom(from);
        r.setEffectiveUntil(until);
        r.setRevokedAt(revokedAt);
        r.setAuthorizedAt(from);
        r.setAuthorizedBy(wardId);
        return r;
    }

    private static AddMealRequest meal() {
        AddMealRequest request = new AddMealRequest();
        request.setEatDate("2026-11-22");
        request.setMealType("lunch");
        request.setItems(Collections.emptyList());
        return request;
    }

    @Test
    @DisplayName("代管读取：subject 由关系推导，审计记录依据哪条关系")
    void contextDerivesSubjectAndAudits() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "READ",
                        LocalDateTime.now().minusDays(1), null, null)));

        Map<String, Object> data = service.context(1, 10, "req-1");

        assertEquals(2, data.get("subjectId"));
        assertEquals(10, data.get("relationId"));
        verify(auditService).record(eq(10), eq(1), eq(2), eq("READ"), eq("ALLOW"),
                eq(null), eq("req-1"), anyString());
    }

    @Test
    @DisplayName("不存在与不属于自己：同状态码、同错误码、同文案")
    void unknownAndForeignAreIsomorphic() {
        when(relationRepository.findById(404)).thenReturn(Optional.empty());
        when(relationRepository.findById(405)).thenReturn(Optional.of(
                relation(405, 9, 2, "confirmed", "READ",
                        LocalDateTime.now().minusDays(1), null, null)));

        DelegationDeniedException missing = assertThrows(DelegationDeniedException.class,
                () -> service.context(1, 404, "r1"));
        DelegationDeniedException foreign = assertThrows(DelegationDeniedException.class,
                () -> service.context(1, 405, "r2"));

        assertEquals(HttpStatus.NOT_FOUND, missing.getStatus());
        assertEquals(HttpStatus.NOT_FOUND, foreign.getStatus());
        assertEquals("DELEGATION_NOT_FOUND", missing.getErrorCode());
        assertEquals(missing.getErrorCode(), foreign.getErrorCode());
        assertEquals(missing.getMessage(), foreign.getMessage());
        assertEquals(DelegationDeniedException.NOT_FOUND_MESSAGE, foreign.getReason());
    }

    @Test
    @DisplayName("关系过期：403 DELEGATION_EXPIRED，并留下 DENY 审计")
    void expiredIsDeniedAndAudited() {
        FamilyRelation r = relation(10, 1, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(2), LocalDateTime.now().minusDays(1), null);
        when(relationRepository.findById(10)).thenReturn(Optional.of(r));

        DelegationDeniedException e = assertThrows(DelegationDeniedException.class,
                () -> service.context(1, 10, "req-expired"));

        assertEquals(HttpStatus.FORBIDDEN, e.getStatus());
        assertEquals("DELEGATION_EXPIRED", e.getErrorCode());
        assertEquals(AccessDenialReason.RELATION_EXPIRED, e.getDenialReason());
        verify(auditService).record(eq(10), eq(1), eq(2), eq("READ"), eq("DENY"),
                eq("RELATION_EXPIRED"), eq("req-expired"), eq("denied"));
    }

    @Test
    @DisplayName("尚未生效：403 DELEGATION_NOT_YET_EFFECTIVE")
    void notYetEffectiveIsDenied() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "READ",
                        LocalDateTime.now().plusDays(1), null, null)));

        DelegationDeniedException e = assertThrows(DelegationDeniedException.class,
                () -> service.context(1, 10, null));

        assertEquals("DELEGATION_NOT_YET_EFFECTIVE", e.getErrorCode());
    }

    @Test
    @DisplayName("动作越界：只授 READ 时 WRITE 被拒")
    void actionOutsideScopeIsDenied() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "READ",
                        LocalDateTime.now().minusDays(1), null, null)));

        DelegationDeniedException e = assertThrows(DelegationDeniedException.class,
                () -> service.writeMeal(1, 10, meal(), "req-scope"));

        assertEquals("ACTION_NOT_IN_SCOPE", e.getErrorCode());
        verify(dietService, never()).addMeal(anyInt(), any());
    }

    @Test
    @DisplayName("落库前复查：两次判定之间被撤销，写入必须失败")
    void revocationBetweenChecksBlocksWrite() {
        FamilyRelation valid = relation(10, 1, 2, "confirmed", "WRITE",
                LocalDateTime.now().minusDays(1), null, null);
        FamilyRelation revoked = relation(10, 1, 2, "rejected", "WRITE",
                LocalDateTime.now().minusDays(1), null, LocalDateTime.now());
        when(relationRepository.findById(10))
                .thenReturn(Optional.of(valid))
                .thenReturn(Optional.of(revoked));

        DelegationDeniedException e = assertThrows(DelegationDeniedException.class,
                () -> service.writeMeal(1, 10, meal(), "req-inflight"));

        assertEquals("RELATION_REVOKED", e.getErrorCode());
        verify(dietService, never()).addMeal(anyInt(), any());
    }

    @Test
    @DisplayName("代管写入：归属人取关系推导值，不取请求里的任何 ID")
    void writeMealUsesDerivedWard() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "WRITE",
                        LocalDateTime.now().minusDays(1), null, null)));
        DietMeal saved = new DietMeal();
        saved.setMealId(99);
        saved.setUserId(2);
        saved.setEatDate("2026-11-22");
        saved.setMealType("lunch");
        when(dietService.addMeal(eq(2), any(AddMealRequest.class))).thenReturn(saved);

        AddMealRequest request = meal();
        DietMeal result = service.writeMeal(1, 10, request, "req-write");

        assertEquals(99, result.getMealId());
        verify(dietService).addMeal(eq(2), eq(request));
        verify(auditService).record(eq(10), eq(1), eq(2), eq("WRITE"), eq("ALLOW"),
                eq(null), eq("req-write"), eq("diet;mealId=99"));
    }

    @Test
    @DisplayName("审计查询：非关系双方与不存在同构")
    void auditQueryIsLimitedToParties() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "READ",
                        LocalDateTime.now().minusDays(1), null, null)));

        DelegationDeniedException e = assertThrows(DelegationDeniedException.class,
                () -> service.listAudit(3, 10));
        assertEquals("DELEGATION_NOT_FOUND", e.getErrorCode());
    }

    @Test
    @DisplayName("审计查询：关系双方可读")
    void auditQueryAllowsBothParties() {
        when(relationRepository.findById(10)).thenReturn(Optional.of(
                relation(10, 1, 2, "confirmed", "READ",
                        LocalDateTime.now().minusDays(1), null, null)));
        when(auditService.listByRelation(10)).thenReturn(Arrays.asList(new DelegationAuditLog()));

        List<DelegationAuditLog> rows = service.listAudit(2, 10);

        assertEquals(1, rows.size());
    }

    @Test
    @DisplayName("撤销遇到 SQLite 写锁：退避后重试成功（docs/333 SEC-05）")
    void revokeRetriesOnTransientWriteLock() {
        doThrow(new CannotAcquireLockException("database is locked"))
                .doNothing()
                .when(relationService).deleteRelation(1, 10);

        service.revoke(1, 10);

        verify(relationService, times(2)).deleteRelation(1, 10);
    }

    @Test
    @DisplayName("撤销写锁持续冲突：重试耗尽后原样抛出，由全局处理器映射 503")
    void revokeRethrowsAfterRetriesExhausted() {
        doThrow(new CannotAcquireLockException("database is locked"))
                .when(relationService).deleteRelation(1, 10);

        assertThrows(CannotAcquireLockException.class, () -> service.revoke(1, 10));
        verify(relationService, times(3)).deleteRelation(1, 10);
    }

    @Test
    @DisplayName("授权快照：观察范围与时间窗原样返回")
    void grantSnapshotExposesTerms() {
        LocalDateTime from = LocalDateTime.now().minusDays(1);
        LocalDateTime until = LocalDateTime.now().plusDays(1);
        DelegationGrant grant = DelegationGrant.from(
                relation(10, 1, 2, "confirmed", "READ,WRITE", from, until, null));
        assertTrue(grant.isAllowed(LocalDateTime.now(), AccessAction.WRITE));
        assertEquals(from, grant.getEffectiveFrom());
        assertEquals(until, grant.getEffectiveUntil());
        assertEquals(2, grant.getWardId());
    }
}
