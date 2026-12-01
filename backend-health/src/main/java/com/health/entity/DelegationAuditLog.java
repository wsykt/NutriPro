package com.health.entity;

import javax.persistence.*;
import java.time.LocalDateTime;

/**
 * 代管审计：关系的建立/确认/撤销，以及每一次代管操作。
 *
 * <p>一行必须能回答四个问题：谁（actor）、以谁的身份（subject）、做了什么（action）、
 * 依据哪条关系（relationId）。拒绝也留痕，便于排查"为什么被拒"与滥用行为。</p>
 *
 * <p>索引（relationId+auditId、actorId+auditId）不在此声明 {@code @Index}：
 * Hibernate + SQLite 方言对 {@code columnList} 的解析在物理列名与属性名之间不一致，
 * 会在建索引时误报 "column not found" 并中断 EntityManagerFactory 初始化。
 * 改由 {@code db/delegation_audit.sql} 与迁移脚本用物理列名显式创建。</p>
 */
@Entity
@Table(name = "delegation_audit")
public class DelegationAuditLog {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long auditId;

    @Column(name = "relation_id", nullable = false)
    private Integer relationId;

    /** 发起人：代管操作时为监护人；确认/撤销时为执行确认/撤销的当事人。 */
    @Column(name = "actor_id", nullable = false)
    private Integer actorId;

    /** 被代表的人：代管操作时为被监护人；确认时为监护人（被授权方）。 */
    @Column(name = "subject_id")
    private Integer subjectId;

    /** READ/WRITE/UPDATE/DELETE/EXPORT/RELATION_INVITED/RELATION_CONFIRMED/RELATION_REVOKED */
    @Column(name = "action", length = 32, nullable = false)
    private String action;

    /** ALLOW / DENY */
    @Column(name = "decision", length = 16, nullable = false)
    private String decision;

    /** 拒绝原因或空。 */
    @Column(name = "reason", length = 64)
    private String reason;

    /** 客户端请求 ID（可选），用于把一次 HTTP 请求与审计行对上。 */
    @Column(name = "request_id", length = 64)
    private String requestId;

    /** 补充说明：范围、时间窗、mealId 等，不写入敏感正文。 */
    @Column(name = "detail", columnDefinition = "TEXT")
    private String detail;

    @Column(name = "created_at", nullable = false)
    private LocalDateTime createdAt = LocalDateTime.now();

    public Long getAuditId() { return auditId; }
    public void setAuditId(Long auditId) { this.auditId = auditId; }

    public Integer getRelationId() { return relationId; }
    public void setRelationId(Integer relationId) { this.relationId = relationId; }

    public Integer getActorId() { return actorId; }
    public void setActorId(Integer actorId) { this.actorId = actorId; }

    public Integer getSubjectId() { return subjectId; }
    public void setSubjectId(Integer subjectId) { this.subjectId = subjectId; }

    public String getAction() { return action; }
    public void setAction(String action) { this.action = action; }

    public String getDecision() { return decision; }
    public void setDecision(String decision) { this.decision = decision; }

    public String getReason() { return reason; }
    public void setReason(String reason) { this.reason = reason; }

    public String getRequestId() { return requestId; }
    public void setRequestId(String requestId) { this.requestId = requestId; }

    public String getDetail() { return detail; }
    public void setDetail(String detail) { this.detail = detail; }

    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }
}
