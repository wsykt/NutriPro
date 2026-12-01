package com.health.security;

import com.health.entity.FamilyRelation;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 代管授权的范围/生效期/撤销判定（docs/308）。
 *
 * <p>与 {@link SubjectAccessPolicyTest} 的分工：那个验证旧布尔矩阵，
 * 这个验证"关系快照"口径，确保范围与时间窗不是摆设。</p>
 */
class DelegationGrantPolicyTest {

    private static FamilyRelation relation(String status, String scope,
                                           LocalDateTime from, LocalDateTime until,
                                           LocalDateTime revokedAt) {
        FamilyRelation r = new FamilyRelation();
        r.setRelationId(10);
        r.setGuardianId(1);
        r.setWardId(2);
        r.setStatus(status);
        r.setScope(scope);
        r.setEffectiveFrom(from);
        r.setEffectiveUntil(until);
        r.setRevokedAt(revokedAt);
        r.setAuthorizedAt(from);
        r.setAuthorizedBy(2);
        return r;
    }

    private static SubjectRelationGateway gateway(FamilyRelation relation) {
        DelegationGrant grant = DelegationGrant.from(relation);
        return new SubjectRelationGateway() {
            @Override
            public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
                return false;
            }

            @Override
            public DelegationGrant findGrant(Integer guardianId, Integer wardId) {
                if (guardianId == null || wardId == null) return null;
                return (guardianId == 1 && wardId == 2) ? grant : null;
            }
        };
    }

    @Test
    @DisplayName("本人操作优先：即使存在代管关系也不查关系、不改归属")
    void selfOperationWins() {
        SubjectRelationGateway broken = new SubjectRelationGateway() {
            @Override
            public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
                throw new AssertionError("本人操作不应查询代管关系");
            }

            @Override
            public DelegationGrant findGrant(Integer guardianId, Integer wardId) {
                throw new AssertionError("本人操作不应查询代管关系");
            }
        };
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(2, 2, AccessAction.WRITE, broken);
        assertTrue(decision.isAllowed());
        assertEquals(2, decision.getSubjectId());
    }

    @Test
    @DisplayName("范围只含 READ：读允许，写拒绝 ACTION_NOT_IN_SCOPE")
    void scopeIsEnforced() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", "READ",
                LocalDateTime.now().minusDays(1), null, null));

        assertTrue(SubjectAccessPolicy.decide(1, 2, AccessAction.READ, gateway).isAllowed());

        SubjectAccessDecision write = SubjectAccessPolicy.decide(1, 2, AccessAction.WRITE, gateway);
        assertEquals(AccessDenialReason.ACTION_NOT_IN_SCOPE, write.getReason());
    }

    @Test
    @DisplayName("即使把 MANAGE_RELATION 写进范围，也不能代管关系本身")
    void manageRelationIsNeverDelegated() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", "READ,WRITE,MANAGE_RELATION",
                LocalDateTime.now().minusDays(1), null, null));
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.MANAGE_RELATION, gateway);
        assertEquals(AccessDenialReason.ACTION_NOT_IN_SCOPE, decision.getReason());
    }

    @Test
    @DisplayName("生效期未到：RELATION_NOT_YET_EFFECTIVE")
    void notYetEffective() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", "READ",
                LocalDateTime.now().plusDays(1), null, null));
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ, gateway);
        assertEquals(AccessDenialReason.RELATION_NOT_YET_EFFECTIVE, decision.getReason());
    }

    @Test
    @DisplayName("有效期已过：RELATION_EXPIRED")
    void expired() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", "READ",
                LocalDateTime.now().minusDays(2), LocalDateTime.now().minusDays(1), null));
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ, gateway);
        assertEquals(AccessDenialReason.RELATION_EXPIRED, decision.getReason());
    }

    @Test
    @DisplayName("撤销时间已写入：即使状态仍是 confirmed 也立即拒绝")
    void revokedAtWinsOverStatus() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", "READ",
                LocalDateTime.now().minusDays(1), null, LocalDateTime.now()));
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ, gateway);
        assertEquals(AccessDenialReason.RELATION_REVOKED, decision.getReason());
    }

    @Test
    @DisplayName("历史行 scope=null：按旧全量范围处理，升级不突然降权")
    void legacyNullScopeKeepsFullMatrix() {
        SubjectRelationGateway gateway = gateway(relation("confirmed", null,
                LocalDateTime.now().minusDays(1), null, null));
        for (AccessAction action : new AccessAction[]{
                AccessAction.READ, AccessAction.WRITE, AccessAction.UPDATE,
                AccessAction.DELETE, AccessAction.EXPORT}) {
            assertTrue(SubjectAccessPolicy.decide(1, 2, action, gateway).isAllowed(), action + " 应保持允许");
        }
    }

    @Test
    @DisplayName("待确认：RELATION_PENDING")
    void pending() {
        SubjectRelationGateway gateway = gateway(relation("pending", "READ", null, null, null));
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ, gateway);
        assertEquals(AccessDenialReason.RELATION_PENDING, decision.getReason());
    }
}
