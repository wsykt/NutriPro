package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 审核留痕（docs/212，2026-11-14）。
 *
 * <p>只追加，不更新：一条记录就是"谁在什么时候、针对哪一版、逐段做了什么决定"。
 * 不把审核结论折叠进候选表，是因为候选表只保留"最近一次"，
 * 无法回答"这篇稿子被退回过几次、退了什么"。</p>
 *
 * <p><b>AI 预审不是审核。</b> {@code kind=ai_precheck} 的记录
 * {@code decision} 永远为空，发布闸门按 kind 过滤，只有
 * {@code kind=human_review} 且 {@code decision=approved} 才可能放行。</p>
 */
@Data
@Entity
@Table(name = "article_review_ledger")
public class ArticleReviewLedger {

    public static final String KIND_HUMAN = "human_review";
    public static final String KIND_AI_PRECHECK = "ai_precheck";

    public static final String DECISION_APPROVED = "approved";
    public static final String DECISION_REJECTED = "rejected";

    /** note_only=只给整篇意见（旧接口/历史数据）；per_paragraph=逐段条目全部有决定 */
    public static final String GRANULARITY_NOTE_ONLY = "note_only";
    public static final String GRANULARITY_PER_PARAGRAPH = "per_paragraph";

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    private Integer articleId;
    private Integer candidateId;

    /** human_review / ai_precheck */
    @Column(nullable = false, length = 24)
    private String kind;

    /** approved / rejected；ai_precheck 必须为 null */
    @Column(length = 16)
    private String decision;

    @Column(length = 128)
    private String reviewer;

    private Long reviewedAt;

    /** 审核针对的候选内容哈希；与候选当前哈希不一致即视为审核失效 */
    @Column(length = 64)
    private String payloadHash;

    /** note_only / per_paragraph */
    @Column(length = 24)
    private String granularity;

    @Column(columnDefinition = "TEXT")
    private String note;

    /** 逐段决定：[{itemId, paragraphId, section, decision, comment}] */
    @Column(columnDefinition = "TEXT")
    private String itemsJson;

    /** AI 预审材料：只作辅助，不能替代人工签字 */
    @Column(columnDefinition = "TEXT")
    private String aiPrecheckJson;

    @Column(length = 8)
    private Integer schemaVersion = 1;
}
