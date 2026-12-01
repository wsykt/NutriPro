package com.health.entity;

import lombok.Data;
import javax.persistence.*;

/** A candidate is never an Article: public article queries cannot expose drafts. */
@Data
@Entity
@Table(name = "article_candidate")
public class ArticleCandidate {
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;
    private Integer articleId;

    /**
     * 产出这份候选的生成任务 ID（docs/141）。
     *
     * <p>两个用途：</p>
     * <ol>
     *   <li><b>防重复插入</b>：保存成功但响应丢失时，调用方拿同一个 generationId 重试，
     *       系统能认出"这份候选已经存在"并直接返回，而不是再插一条。</li>
     *   <li><b>可追溯</b>：从候选能查到它对应的产物（{@code article_generation_artifact}），
     *       回答"这份稿子是哪一次生成、用了哪版输入"。</li>
     * </ol>
     *
     * <p>可空：老候选没有这个字段；手工 stage 的候选也不经过生成任务。</p>
     */
    @Column(length = 64)
    private String generationId;

    /**
     * 旧版单一状态字段：pending_review / reviewed / rejected。
     *
     * @deprecated 它把三件事挤在一起 —— 技术检查结果、专业审核结论、发布状态。
     * 后果是「技术检查失败」和「人工驳回」都写 {@code rejected}，事后无法区分；
     * 更严重的是审核动作把 {@code gateStatus == published} 当作放行前提，
     * 导致分数偏低、恰好最需要人判断的稿子反而过不了审。
     *
     * 新代码请写下面三个字段。本字段保留用于兼容与回滚窗口，
     * 待读路径全部切换后再移除。口径见 S2.1-审核发布契约。
     */
    @Deprecated
    private String status;

    /**
     * 技术检查结果：not_run / passed / failed / error。
     *
     * <b>error 与 failed 必须分开</b>：failed 是稿件确实有问题（敏感话术、异常数值、
     * 引用不足），要改内容；error 是检查本身没跑成（AI 报告缺失、字段类型异常），
     * 此时<b>不知道有没有问题</b>，必须重试或人工兜底，不能当成"有点小毛病"。
     */
    private String technicalStatus;

    /**
     * 专业审核结论：pending / approved / rejected / stale。
     *
     * stale = 曾经批准过，但母稿/来源/拆分版本变了，旧结论不再适用，需要重审。
     * 没有它，改完稿子审核标记还是 approved，等于审核白做。
     */
    private String reviewStatus;

    /** 发布状态：draft / published / superseded / withdrawn */
    private String publishStatus;

    /** 发布时刻（毫秒）。审核时间与发布时间是两件事，分开记。 */
    private Long publishAt;

    /**
     * 生成时冻结的原稿版本与哈希。
     *
     * 生成过程可能跑很久，期间原稿可能被改。**不能**在生成结束后拿"最新原稿"
     * 回填旧候选的基线 —— 那等于假装候选是针对新原稿生成的。这里存的是开始时读到的版本。
     */
    private Integer baseArticleRevision;
    private String baseArticleHash;

    /** 候选内容自身的哈希：用来判断"这份候选和审核时看到的是不是同一份" */
    private String candidatePayloadHash;

    /**
     * 审核结论绑定的对象哈希。
     *
     * 审核通过时把当时的 {@code candidatePayloadHash} 记在这里。
     * 之后内容一变，两个哈希对不上，就说明审核失效了 —— 这是 {@code stale} 的判定依据。
     * 没有它，{@code approved} 只是一个没有指向的标签。
     */
    private String reviewedPayloadHash;

    /**
     * 发布时被覆盖的旧文章快照（JSON）。
     *
     * 候选发布是**覆盖式**写入文章内容 —— 没有它，发错了就再也回不到上一版。
     * 存一份旧内容，至少能人工回滚。
     */
    @Column(columnDefinition = "TEXT")
    private String previousArticleJson;

    private Integer qualityScore;
    private Long createdAt;
    @Version private Long version;
    private String reviewedBy;
    private Long reviewedAt;
    @Column(columnDefinition = "TEXT") private String reviewNote;
    @Column(columnDefinition = "TEXT") private String originalJson;
    @Column(columnDefinition = "TEXT") private String candidateJson;
    @Column(columnDefinition = "TEXT") private String reportJson;
}
