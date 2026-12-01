package com.health.security;

/**
 * 授权判定所需的最小关系查询能力。
 *
 * <p>抽成接口而不是直接依赖 {@code FamilyRelationService}：策略本身保持纯函数，
 * 既能在 Spring 里用真实服务，也能在单测里用最小桩；同时避免 security 包
 * 与 service 包相互引用。</p>
 */
public interface SubjectRelationGateway {

    /** 是否为已确认的监护人（guardian 可代管 ward）。 */
    boolean isConfirmedGuardian(Integer guardianId, Integer wardId);

    /**
     * 取关系的完整授权快照（含动作范围、生效期、撤销时间）。
     *
     * <p>默认返回 null，表示调用方只提供旧的布尔能力；此时
     * {@link SubjectAccessPolicy} 回退到 {@link #isConfirmedGuardian} 的旧口径，
     * 保证既有桩与测试无需改动。</p>
     */
    default DelegationGrant findGrant(Integer guardianId, Integer wardId) {
        return null;
    }

    /** 是否存在尚未确认的代管邀请。默认视为没有。 */
    default boolean isPendingRelation(Integer guardianId, Integer wardId) {
        return false;
    }

    /** 关系是否已被拒绝或解除。默认视为没有。 */
    default boolean isRevokedRelation(Integer guardianId, Integer wardId) {
        return false;
    }
}
