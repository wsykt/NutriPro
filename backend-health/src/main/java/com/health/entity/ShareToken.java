package com.health.entity;

import javax.persistence.*;
import java.time.LocalDateTime;

/**
 * 健康数据分享令牌（G-4 加密协作网络的最小闭环）。
 *
 * <p>用途：用户把某一范围内的健康数据以**只读、限期、可撤销**的方式分享给
 * 第三方（家人、医生），对方无需注册账号。</p>
 *
 * <p><b>"加密"的诚实落点</b>：令牌只以 <b>SHA-256 哈希</b>形式落库
 * （{@code tokenHash}），原文只在创建响应里出现一次、服务端不可反查。
 * 这是真正可验证的安全属性（库被拖走也拿不到可用令牌），
 * 而不是把"加密"当营销词。传输层加密由 HTTPS 承担，不在应用层重复实现。</p>
 *
 * <p>治理字段：{@code scopes}（范围白名单）、{@code expiresAt}（期限）、
 * {@code revoked}（主动撤销）、{@code accessCount}/{@code lastAccessedAt}（访问审计）。</p>
 */
@Entity
@Table(name = "share_token", indexes = {
        @Index(name = "idx_share_hash", columnList = "token_hash", unique = true),
        @Index(name = "idx_share_owner", columnList = "owner_user_id")
})
public class ShareToken {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    /** 令牌 SHA-256（hex）。**原文不落库**。 */
    @Column(name = "token_hash", nullable = false, unique = true, length = 64)
    private String tokenHash;

    @Column(name = "owner_user_id", nullable = false)
    private Integer ownerUserId;

    /** 被分享者的数据归属用户（默认等于 owner；监护人代分享时可指向被监护人）。 */
    @Column(name = "subject_user_id", nullable = false)
    private Integer subjectUserId;

    /** 范围白名单，逗号分隔（profile_basic,body_metrics,diet_summary,exercise_summary）。 */
    @Column(name = "scopes", nullable = false, length = 200)
    private String scopes;

    /** 创建者给这份分享起的备注（如"给张医生看血糖"）。 */
    @Column(name = "note", length = 100)
    private String note;

    @Column(name = "expires_at", nullable = false)
    private LocalDateTime expiresAt;

    @Column(name = "revoked", nullable = false)
    private Boolean revoked = false;

    @Column(name = "access_count", nullable = false)
    private Integer accessCount = 0;

    @Column(name = "last_accessed_at")
    private LocalDateTime lastAccessedAt;

    @Column(name = "created_at")
    private LocalDateTime createdAt = LocalDateTime.now();

    public ShareToken() {}

    public Integer getId() { return id; }
    public void setId(Integer id) { this.id = id; }
    public String getTokenHash() { return tokenHash; }
    public void setTokenHash(String tokenHash) { this.tokenHash = tokenHash; }
    public Integer getOwnerUserId() { return ownerUserId; }
    public void setOwnerUserId(Integer ownerUserId) { this.ownerUserId = ownerUserId; }
    public Integer getSubjectUserId() { return subjectUserId; }
    public void setSubjectUserId(Integer subjectUserId) { this.subjectUserId = subjectUserId; }
    public String getScopes() { return scopes; }
    public void setScopes(String scopes) { this.scopes = scopes; }
    public String getNote() { return note; }
    public void setNote(String note) { this.note = note; }
    public LocalDateTime getExpiresAt() { return expiresAt; }
    public void setExpiresAt(LocalDateTime expiresAt) { this.expiresAt = expiresAt; }
    public Boolean getRevoked() { return revoked; }
    public void setRevoked(Boolean revoked) { this.revoked = revoked; }
    public Integer getAccessCount() { return accessCount; }
    public void setAccessCount(Integer accessCount) { this.accessCount = accessCount; }
    public LocalDateTime getLastAccessedAt() { return lastAccessedAt; }
    public void setLastAccessedAt(LocalDateTime lastAccessedAt) { this.lastAccessedAt = lastAccessedAt; }
    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }

    /** 是否仍然有效（未撤销且未过期）。 */
    public boolean isActive(LocalDateTime now) {
        return !Boolean.TRUE.equals(revoked) && expiresAt != null && expiresAt.isAfter(now);
    }
}
