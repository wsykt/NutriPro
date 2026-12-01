package com.health.entity;

import javax.persistence.*;

/**
 * 用户档案更正留痕（docs/228）。
 *
 * <p>只记录<b>用户在对话里明确陈述</b>且已生效的低风险数值字段
 * （体重/身高/年龄）。每行就是一次"旧值 → 新值"的变更事实，包含来源原话、
 * 产生该更正的会话与轮次、以及操作人。</p>
 *
 * <p>表由开发环境 {@code ddl-auto=update} 建；生产必须执行
 * {@code db/migration/2026-11-14-t05-profile-correction-log.sql}。</p>
 */
@Entity
@Table(name = "profile_correction_log")
public class ProfileCorrectionLog {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    /** 档案归属人。 */
    @Column(name = "user_id", nullable = false)
    private Integer userId;

    /** 发起这次更正的人（当前等于 user_id，即用户本人）。 */
    @Column(name = "actor_id", nullable = false)
    private Integer actorId;

    /** 字段名：weight_kg / height_cm / age。 */
    @Column(name = "field", nullable = false, length = 32)
    private String field;

    /** 更改前的值（字符串保留原始精度，便于追溯）。 */
    @Column(name = "old_value", length = 64)
    private String oldValue;

    /** 更改后的值（仅字面陈述，不含单位换算/推断）。 */
    @Column(name = "new_value", nullable = false, length = 64)
    private String newValue;

    /** 用户本轮原话（截断到 200 字）。 */
    @Column(name = "source_text", length = 200)
    private String sourceText;

    /** 来源渠道，目前固定 chat。 */
    @Column(name = "source_channel", nullable = false, length = 16)
    private String sourceChannel;

    /** 产生更正的会话 id。 */
    @Column(name = "conversation_id", length = 64)
    private String conversationId;

    /** 产生更正的轮次标识：conversation_id#trace_id。 */
    @Column(name = "turn_ref", length = 96)
    private String turnRef;

    /** 链路 trace id，便于与 AI 日志对齐。 */
    @Column(name = "trace_id", length = 64)
    private String traceId;

    /** 落库时间（ISO-8601 字符串，跨 SQLite/MySQL 口径一致）。 */
    @Column(name = "created_at", nullable = false, length = 40)
    private String createdAt;

    public Integer getId() { return id; }
    public void setId(Integer id) { this.id = id; }

    public Integer getUserId() { return userId; }
    public void setUserId(Integer userId) { this.userId = userId; }

    public Integer getActorId() { return actorId; }
    public void setActorId(Integer actorId) { this.actorId = actorId; }

    public String getField() { return field; }
    public void setField(String field) { this.field = field; }

    public String getOldValue() { return oldValue; }
    public void setOldValue(String oldValue) { this.oldValue = oldValue; }

    public String getNewValue() { return newValue; }
    public void setNewValue(String newValue) { this.newValue = newValue; }

    public String getSourceText() { return sourceText; }
    public void setSourceText(String sourceText) { this.sourceText = sourceText; }

    public String getSourceChannel() { return sourceChannel; }
    public void setSourceChannel(String sourceChannel) { this.sourceChannel = sourceChannel; }

    public String getConversationId() { return conversationId; }
    public void setConversationId(String conversationId) { this.conversationId = conversationId; }

    public String getTurnRef() { return turnRef; }
    public void setTurnRef(String turnRef) { this.turnRef = turnRef; }

    public String getTraceId() { return traceId; }
    public void setTraceId(String traceId) { this.traceId = traceId; }

    public String getCreatedAt() { return createdAt; }
    public void setCreatedAt(String createdAt) { this.createdAt = createdAt; }
}
