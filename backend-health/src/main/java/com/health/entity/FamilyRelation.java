package com.health.entity;

import javax.persistence.*;
import java.time.LocalDateTime;

@Entity
@Table(name = "family_relation", uniqueConstraints = {
        @UniqueConstraint(columnNames = {"guardian_id", "ward_id"})
})
public class FamilyRelation {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer relationId;

    @Column(name = "guardian_id", nullable = false)
    private Integer guardianId;

    @Column(name = "ward_id", nullable = false)
    private Integer wardId;

    @Column(name = "status", columnDefinition = "TEXT DEFAULT 'pending' CHECK(status IN ('pending', 'confirmed', 'rejected'))")
    private String status = "pending";

    @Column(name = "created_at")
    private LocalDateTime createdAt = LocalDateTime.now();

    /**
     * 可代管的动作范围（逗号分隔的 {@code AccessAction} 名称）。
     *
     * <p>null 表示历史行，按旧的全量范围处理；空串表示显式不授权任何动作。
     * 新建邀请必须显式给出非空范围。</p>
     */
    @Column(name = "scope", length = 255)
    private String scope;

    /** 授权生效起点；确认时若为空则取确认时间。 */
    @Column(name = "effective_from")
    private LocalDateTime effectiveFrom;

    /** 授权失效终点；为空表示不设终点（仍可被撤销）。 */
    @Column(name = "effective_until")
    private LocalDateTime effectiveUntil;

    /** 被监护人确认授权的时间：证明"谁在什么时候同意"。 */
    @Column(name = "authorized_at")
    private LocalDateTime authorizedAt;

    /** 确认授权的被监护人 userId。 */
    @Column(name = "authorized_by")
    private Integer authorizedBy;

    /** 撤销/拒绝时间：与 status=rejected 一起构成撤销证据。 */
    @Column(name = "revoked_at")
    private LocalDateTime revokedAt;

    /** 执行撤销/拒绝的当事人 userId（监护人主动解除或被监护人撤销）。 */
    @Column(name = "revoked_by")
    private Integer revokedBy;

    // 以下三个字段不存表，仅用于序列化返回前端
    @Transient
    private String guardianUsername;

    @Transient
    private String wardUsername;

    @Transient
    private Boolean isGuardianOfCurrentUser;

    public FamilyRelation() {}

    public Integer getRelationId() { return relationId; }
    public void setRelationId(Integer relationId) { this.relationId = relationId; }

    public Integer getGuardianId() { return guardianId; }
    public void setGuardianId(Integer guardianId) { this.guardianId = guardianId; }

    public Integer getWardId() { return wardId; }
    public void setWardId(Integer wardId) { this.wardId = wardId; }

    public String getStatus() { return status; }
    public void setStatus(String status) { this.status = status; }

    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }

    public String getScope() { return scope; }
    public void setScope(String scope) { this.scope = scope; }

    public LocalDateTime getEffectiveFrom() { return effectiveFrom; }
    public void setEffectiveFrom(LocalDateTime effectiveFrom) { this.effectiveFrom = effectiveFrom; }

    public LocalDateTime getEffectiveUntil() { return effectiveUntil; }
    public void setEffectiveUntil(LocalDateTime effectiveUntil) { this.effectiveUntil = effectiveUntil; }

    public LocalDateTime getAuthorizedAt() { return authorizedAt; }
    public void setAuthorizedAt(LocalDateTime authorizedAt) { this.authorizedAt = authorizedAt; }

    public Integer getAuthorizedBy() { return authorizedBy; }
    public void setAuthorizedBy(Integer authorizedBy) { this.authorizedBy = authorizedBy; }

    public LocalDateTime getRevokedAt() { return revokedAt; }
    public void setRevokedAt(LocalDateTime revokedAt) { this.revokedAt = revokedAt; }

    public Integer getRevokedBy() { return revokedBy; }
    public void setRevokedBy(Integer revokedBy) { this.revokedBy = revokedBy; }

    public String getGuardianUsername() { return guardianUsername; }
    public void setGuardianUsername(String guardianUsername) { this.guardianUsername = guardianUsername; }

    public String getWardUsername() { return wardUsername; }
    public void setWardUsername(String wardUsername) { this.wardUsername = wardUsername; }

    public Boolean getIsGuardianOfCurrentUser() { return isGuardianOfCurrentUser; }
    public void setIsGuardianOfCurrentUser(Boolean isGuardianOfCurrentUser) { this.isGuardianOfCurrentUser = isGuardianOfCurrentUser; }
}
