package com.health.security;

import lombok.extern.slf4j.Slf4j;

import java.time.LocalDateTime;

/**
 * 身份与权限判定的<b>唯一策略</b>（纯函数，无 Spring 依赖）。
 *
 * <p>四种情形在这里一次说清：</p>
 * <ol>
 *   <li><b>本人</b>：actor == subject（含未指定 subject）→ 允许；</li>
 *   <li><b>代管</b>：必须是<b>已确认</b>关系，且动作在
 *       {@link AccessAction#isGuardianAllowed()} 矩阵内；</li>
 *   <li><b>撤销/未生效</b>：pending、rejected/已解除分别给出不同原因，
 *       每次调用都重新查关系——撤销后下一次请求立即失效；</li>
 *   <li><b>越权</b>：无关系、动作越界、或查询失败（fail-closed）一律拒绝，
 *       且原因可区分。</li>
 * </ol>
 *
 * <p>判定顺序上先问"是否已确认"再问拒绝原因，是为了兼容既有调用方的
 * 关系查询口径（{@code isConfirmedGuardian}）：确认通过 = 关系有效，
 * 不通过时才回查 pending / revoked 以给出更准确的原因。</p>
 */
@Slf4j
public final class SubjectAccessPolicy {

    private SubjectAccessPolicy() {
    }

    /**
     * @param actorId   当前登录用户（不得为 null 表示未登录）
     * @param subjectId 数据归属人；null 表示"操作自己"
     * @param action    本次要执行的动作
     * @param gateway   关系查询；为 null 时只允许本人（fail-closed）
     */
    public static SubjectAccessDecision decide(Integer actorId, Integer subjectId,
                                               AccessAction action,
                                               SubjectRelationGateway gateway) {
        if (actorId == null) {
            return SubjectAccessDecision.deny(null, subjectId, action, AccessDenialReason.UNAUTHENTICATED);
        }
        // 未指定 subject 视为操作自己（既有 targetUserId 可选的语义）
        if (subjectId == null || subjectId.intValue() == actorId.intValue()) {
            return SubjectAccessDecision.allow(actorId, actorId, action);
        }
        if (gateway == null) {
            return SubjectAccessDecision.deny(actorId, subjectId, action, AccessDenialReason.NOT_RELATED);
        }

        try {
            // 新口径：关系带动作范围 + 生效期 + 撤销时间，一次快照判完。
            DelegationGrant grant = gateway.findGrant(actorId, subjectId);
            if (grant != null) {
                AccessDenialReason reason = grant.evaluate(LocalDateTime.now(), action);
                if (reason == AccessDenialReason.NONE) {
                    return SubjectAccessDecision.allow(actorId, subjectId, action);
                }
                return SubjectAccessDecision.deny(actorId, subjectId, action, reason);
            }
            // 兼容旧桩：只有布尔能力时按旧口径判定
            if (gateway.isConfirmedGuardian(actorId, subjectId)) {
                if (action.isGuardianAllowed()) {
                    return SubjectAccessDecision.allow(actorId, subjectId, action);
                }
                return SubjectAccessDecision.deny(actorId, subjectId, action,
                        AccessDenialReason.ACTION_NOT_IN_SCOPE);
            }
            // 未确认：区分"还没确认"与"已经失效"，两者对用户的处置不同。
            if (gateway.isPendingRelation(actorId, subjectId)) {
                return SubjectAccessDecision.deny(actorId, subjectId, action,
                        AccessDenialReason.RELATION_PENDING);
            }
            if (gateway.isRevokedRelation(actorId, subjectId)) {
                return SubjectAccessDecision.deny(actorId, subjectId, action,
                        AccessDenialReason.RELATION_REVOKED);
            }
            return SubjectAccessDecision.deny(actorId, subjectId, action, AccessDenialReason.NOT_RELATED);
        } catch (Exception e) {
            // 查不了关系就不能授权：宁可拒绝，也不 fail-open
            log.warn("授权关系查询失败，按拒绝处理 (actor={}, subject={}, action={}): {}",
                    actorId, subjectId, action, e.getMessage());
            return SubjectAccessDecision.deny(actorId, subjectId, action,
                    AccessDenialReason.LOOKUP_UNAVAILABLE);
        }
    }
}
