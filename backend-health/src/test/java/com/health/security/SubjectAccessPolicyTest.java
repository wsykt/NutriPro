package com.health.security;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 统一授权策略单测（docs/203）。
 *
 * <p>覆盖四种情形：本人、已确认代管（逐动作矩阵）、关系未生效/已撤销、越权。
 * 这些都是纯函数级证据，不依赖 Spring 上下文。</p>
 */
class SubjectAccessPolicyTest {

    /** 只承认 guardian=1 / ward=2 这一段关系的最小桩。 */
    private static SubjectRelationGateway gateway(boolean confirmed, boolean pending, boolean revoked) {
        return new SubjectRelationGateway() {
            @Override
            public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
                return confirmed && guardianId == 1 && wardId == 2;
            }

            @Override
            public boolean isPendingRelation(Integer guardianId, Integer wardId) {
                return pending && guardianId == 1 && wardId == 2;
            }

            @Override
            public boolean isRevokedRelation(Integer guardianId, Integer wardId) {
                return revoked && guardianId == 1 && wardId == 2;
            }
        };
    }

    @Test
    @DisplayName("本人操作自己的数据：允许，且不查关系")
    void selfIsAllowed() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(7, 7, AccessAction.DELETE, null);
        assertTrue(decision.isAllowed());
        assertEquals(7, decision.getSubjectId());

        // targetUserId 缺省 = 操作自己（既有接口语义）
        SubjectAccessDecision noTarget = SubjectAccessPolicy.decide(7, null, AccessAction.READ, null);
        assertTrue(noTarget.isAllowed());
        assertEquals(7, noTarget.getSubjectId());
    }

    @Test
    @DisplayName("未登录：拒绝原因为 UNAUTHENTICATED")
    void unauthenticatedIsDistinguishable() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(null, 7, AccessAction.READ,
                gateway(true, false, false));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.UNAUTHENTICATED, decision.getReason());
        assertTrue(decision.isUnauthenticated());
    }

    @Test
    @DisplayName("已确认代管：读/写/改/删/导出按矩阵允许")
    void confirmedGuardianFollowsActionMatrix() {
        SubjectRelationGateway gateway = gateway(true, false, false);
        for (AccessAction action : new AccessAction[]{
                AccessAction.READ, AccessAction.WRITE, AccessAction.UPDATE,
                AccessAction.DELETE, AccessAction.EXPORT}) {
            SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, action, gateway);
            assertTrue(decision.isAllowed(), action + " 应在代管矩阵内");
            assertEquals(2, decision.getSubjectId());
        }
    }

    @Test
    @DisplayName("代管不是全放开：处置关系本身（MANAGE_RELATION）被拒")
    void guardianCannotManageRelation() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.MANAGE_RELATION,
                gateway(true, false, false));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.ACTION_NOT_IN_SCOPE, decision.getReason());
    }

    @Test
    @DisplayName("代管越界：只能操作有已确认关系的那个 subject")
    void guardianCannotActOnOtherSubject() {
        // 1 是 2 的监护人，但不能借此访问 9
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 9, AccessAction.READ,
                gateway(true, false, false));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.NOT_RELATED, decision.getReason());
    }

    @Test
    @DisplayName("待确认邀请：拒绝原因为 RELATION_PENDING（不是普通越权）")
    void pendingRelationIsDistinguishable() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ,
                gateway(false, true, false));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.RELATION_PENDING, decision.getReason());
    }

    @Test
    @DisplayName("撤销/拒绝后：拒绝原因为 RELATION_REVOKED（立即失效）")
    void revokedRelationIsDistinguishable() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.WRITE,
                gateway(false, false, true));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.RELATION_REVOKED, decision.getReason());
    }

    @Test
    @DisplayName("关系查询异常：fail-closed，原因是 LOOKUP_UNAVAILABLE 而不是无权")
    void lookupFailureFailsClosed() {
        SubjectRelationGateway broken = new SubjectRelationGateway() {
            @Override
            public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
                throw new IllegalStateException("db down");
            }
        };
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(1, 2, AccessAction.READ, broken);
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.LOOKUP_UNAVAILABLE, decision.getReason());
    }

    @Test
    @DisplayName("没有任何关系：NOT_RELATED")
    void unrelatedIsDenied() {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(3, 4, AccessAction.READ,
                gateway(false, false, false));
        assertFalse(decision.isAllowed());
        assertEquals(AccessDenialReason.NOT_RELATED, decision.getReason());
    }
}
