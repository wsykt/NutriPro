package com.health.security;

import com.health.entity.FamilyRelation;

import java.time.LocalDateTime;
import java.util.Collections;
import java.util.EnumSet;
import java.util.Set;

/**
 * 一次代管授权的不可变快照：谁把哪些动作、在什么时间窗内委托给了谁。
 *
 * <p>关系表本身是"谁在什么时候授权"的证据，本类只负责把它翻译成判定结果。
 * 判定规则集中在这里，{@link SubjectAccessPolicy}（旧入口）与
 * {@code DelegationService}（按 relationId 的新入口）共用同一份口径。</p>
 */
public final class DelegationGrant {

    /** 历史数据没有 scope 时的兼容值：与旧行为一致，读、写、改、删、导出都允许。 */
    public static final String LEGACY_FULL_SCOPE = "READ,WRITE,UPDATE,DELETE,EXPORT";

    private final Integer relationId;
    private final Integer guardianId;
    private final Integer wardId;
    private final String status;
    private final Set<AccessAction> scope;
    private final LocalDateTime effectiveFrom;
    private final LocalDateTime effectiveUntil;
    private final LocalDateTime authorizedAt;
    private final Integer authorizedBy;
    private final LocalDateTime revokedAt;
    private final Integer revokedBy;

    private DelegationGrant(FamilyRelation relation) {
        this.relationId = relation.getRelationId();
        this.guardianId = relation.getGuardianId();
        this.wardId = relation.getWardId();
        this.status = relation.getStatus();
        this.scope = parseScope(relation.getScope());
        this.effectiveFrom = relation.getEffectiveFrom();
        this.effectiveUntil = relation.getEffectiveUntil();
        this.authorizedAt = relation.getAuthorizedAt();
        this.authorizedBy = relation.getAuthorizedBy();
        this.revokedAt = relation.getRevokedAt();
        this.revokedBy = relation.getRevokedBy();
    }

    public static DelegationGrant from(FamilyRelation relation) {
        return relation == null ? null : new DelegationGrant(relation);
    }

    /**
     * 解析动作范围。null 表示历史行（按旧的全量范围处理）；空串表示显式不授权。
     */
    public static Set<AccessAction> parseScope(String raw) {
        if (raw == null) {
            return parseScope(LEGACY_FULL_SCOPE);
        }
        String text = raw.trim();
        if (text.isEmpty()) {
            return Collections.emptySet();
        }
        Set<AccessAction> actions = EnumSet.noneOf(AccessAction.class);
        for (String token : text.split(",")) {
            String name = token.trim().toUpperCase();
            if (name.isEmpty()) continue;
            try {
                actions.add(AccessAction.valueOf(name));
            } catch (IllegalArgumentException ignored) {
                // 未知动作不授予任何权限：宁可少授权，也不因拼写错误放行
            }
        }
        return actions;
    }

    public static String normalizeScope(String raw) {
        Set<AccessAction> actions = parseScope(raw);
        if (actions.isEmpty()) return "";
        StringBuilder sb = new StringBuilder();
        for (AccessAction action : actions) {
            if (sb.length() > 0) sb.append(',');
            sb.append(action.name());
        }
        return sb.toString();
    }

    /**
     * 按当前时间判定该授权能否执行指定动作；{@link AccessDenialReason#NONE} 表示允许。
     *
     * <p>顺序有意义：先判断关系是否成立/是否已撤销，再判断时间窗，最后判断动作范围。
     * 已撤销的关系无论时间窗多宽都不再有效。</p>
     */
    public AccessDenialReason evaluate(LocalDateTime now, AccessAction action) {
        if ("pending".equals(status)) {
            return AccessDenialReason.RELATION_PENDING;
        }
        if (revokedAt != null || "rejected".equals(status)) {
            return AccessDenialReason.RELATION_REVOKED;
        }
        if (!"confirmed".equals(status)) {
            return AccessDenialReason.NOT_RELATED;
        }
        if (effectiveFrom != null && now.isBefore(effectiveFrom)) {
            return AccessDenialReason.RELATION_NOT_YET_EFFECTIVE;
        }
        if (effectiveUntil != null && now.isAfter(effectiveUntil)) {
            return AccessDenialReason.RELATION_EXPIRED;
        }
        if (action == null || !action.isGuardianAllowed() || !scope.contains(action)) {
            return AccessDenialReason.ACTION_NOT_IN_SCOPE;
        }
        return AccessDenialReason.NONE;
    }

    public boolean isAllowed(LocalDateTime now, AccessAction action) {
        return evaluate(now, action) == AccessDenialReason.NONE;
    }

    public Integer getRelationId() { return relationId; }
    public Integer getGuardianId() { return guardianId; }
    public Integer getWardId() { return wardId; }
    public String getStatus() { return status; }
    public Set<AccessAction> getScope() { return Collections.unmodifiableSet(scope); }
    public LocalDateTime getEffectiveFrom() { return effectiveFrom; }
    public LocalDateTime getEffectiveUntil() { return effectiveUntil; }
    public LocalDateTime getAuthorizedAt() { return authorizedAt; }
    public Integer getAuthorizedBy() { return authorizedBy; }
    public LocalDateTime getRevokedAt() { return revokedAt; }
    public Integer getRevokedBy() { return revokedBy; }

    public String scopeText() {
        if (scope.isEmpty()) return "";
        StringBuilder sb = new StringBuilder();
        for (AccessAction action : scope) {
            if (sb.length() > 0) sb.append(',');
            sb.append(action.name());
        }
        return sb.toString();
    }
}
