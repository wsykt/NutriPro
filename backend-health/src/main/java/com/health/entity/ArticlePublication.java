package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 发布记录（T5，2026-10-27）。
 *
 * 为什么单独一张表
 * ----------------
 * 之前发布只在候选上留了一个 {@code previousArticleJson} 快照字段 —— 只能回滚"最近一次"，
 * 而且回滚本身也不留痕：恢复完之后，谁也说不清"这篇文章被谁在什么时候回滚过、
 * 回到了哪一版"。
 *
 * 这张表是**只追加**的事件流：每次发布、每次回滚都插入一条，永不修改、永不删除。
 * 出了问题是"发生过什么"的唯一事实来源。
 *
 * 刻意不做的事
 * ------------
 * - 不提供 update / delete 方法（Repository 也不暴露）—— 事件不可变
 * - 不级联删除文章 —— 文章删了，发布历史仍应保留
 */
@Data
@Entity
@Table(name = "article_publication",
        indexes = {
                @Index(name = "idx_pub_article", columnList = "articleId"),
                @Index(name = "idx_pub_idem", columnList = "idempotencyKey", unique = true)
        })
public class ArticlePublication {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    private Integer articleId;

    /** 发布所用候选。回滚记录的该字段为空（回滚不来自候选）。 */
    private Integer candidateId;

    /** 发布前的内容版本（回滚时这是"被恢复到的版本"的下一版，见 rollbackOf） */
    private Integer fromRevision;

    /** 发布后的内容版本 */
    private Integer toRevision;

    /** 发布前的完整内容快照（JSON）。回滚靠它还原。 */
    @Column(columnDefinition = "TEXT")
    private String beforeSnapshot;

    /** 发布后的内容快照（JSON）。留档用，便于对比。 */
    @Column(columnDefinition = "TEXT")
    private String afterSnapshot;

    private String beforeHash;
    private String afterHash;

    /**
     * 审核凭据：审核人 + 审核时绑定的内容哈希。
     *
     * 存成一条字符串而不是拆两列，是因为它只用于事后追溯展示，
     * 不参与任何判定 —— 判定用的是候选上的 reviewedPayloadHash。
     */
    private String reviewReference;

    /** 执行发布的人（来自认证上下文，不接受客户端传入） */
    private String publisherId;

    private Long publishedAt;

    /**
     * 幂等键：客户端生成，绑定"文章 + 操作 + 主体"。
     *
     * 唯一索引保证"发布成功但响应丢失"时，客户端用同一个键重发不会产生第二次发布。
     * 回滚也有自己的键。
     */
    private String idempotencyKey;

    /**
     * 请求摘要：把"这次操作到底要干什么"固化成一个哈希。
     *
     * 只有幂等键不够 —— 同一个键可能被客户端错误地复用到另一个请求上
     * （比如换了候选但忘了换键）。那时直接返回旧结果会让用户以为新请求成功了。
     * 所以键相同、请求摘要不同 → 409，明确告诉调用方"你复用了键"。
     */
    private String requestHash;

    /** 这条记录是回滚时，指向被回滚的那次发布 */
    private Integer rollbackOf;

    /** 回滚原因（发布时为空） */
    @Column(columnDefinition = "TEXT")
    private String rollbackReason;

    /** PUBLISH / ROLLBACK */
    private String eventType;
}
