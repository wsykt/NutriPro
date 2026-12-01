package com.health.entity;

import lombok.Data;
import javax.persistence.*;

/**
 * 一次生成的**产物**：模型返回的完整载荷，先落库、再保存候选。
 *
 * <p>为什么需要这张表（docs/141）：</p>
 *
 * <p>改造前 {@code generate()} 的流程是「调模型 → 直接 stageSnapshot()」。
 * 如果 stageSnapshot 失败（数据库忙、约束冲突、进程被杀），
 * <b>模型已经跑过、钱已经花了，但产物只在方法栈上</b> ——
 * 用户重试就是再跑一次模型，重复付费，而且两次结果可能不同。</p>
 *
 * <p>现在的顺序是「调模型 → 落产物 → 保存候选」。
 * 候选保存失败时产物还在，用同一个 {@code generationId} 重试可以<b>跳过模型调用</b>，
 * 直接用原产物保存候选。</p>
 *
 * <p><b>为什么产物和候选不能放在同一个事务里</b>：如果一起回滚，
 * 候选保存失败会把产物一起撤销，那就退回到"重试必重新生成"。
 * 产物必须先于候选<b>独立提交</b>。</p>
 */
@Data
@Entity
@Table(name = "article_generation_artifact",
        uniqueConstraints = @UniqueConstraint(name = "uk_generation_id", columnNames = "generationId"),
        indexes = @Index(name = "idx_generation_article", columnList = "articleId"))
public class ArticleGenerationArtifact {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    /**
     * 稳定的生成任务 ID（UUID）。**重试必须带同一个**，否则就是新任务。
     *
     * <p>不用自增主键当任务 ID：自增 ID 在"还没插入"时不存在，
     * 而我们需要在调用模型<b>之前</b>就有一个可以告诉调用方的标识 ——
     * 否则模型跑完才发现要报 ID，中途崩溃就无迹可查。</p>
     */
    @Column(nullable = false, length = 64)
    private String generationId;

    @Column(nullable = false)
    private Integer articleId;

    /**
     * 生成开始时读到的原稿版本与哈希。
     *
     * <p>重试时用它做 CAS：原稿改过了就不能把旧产物套到新版本上。
     * 这跟候选上的 {@code baseArticleRevision} 是两个用途 ——
     * 那个是给审核看的"候选基于哪一版"，这个是给重试看的"产物基于哪一版"。</p>
     */
    private Integer baseArticleRevision;
    private String baseArticleHash;

    /**
     * 请求指纹：主题 + 受众 + 篇幅 + 食物ID + 生成配置版本。
     *
     * <p>同一个 generationId 换了输入（比如换了食物），必须报冲突而不是
     * 悄悄用旧产物 —— 否则用户以为按新输入生成了，实际拿到的是旧的。</p>
     */
    @Column(length = 64)
    private String requestHash;

    /** 生成配置版本（提示词/流水线口径），参与 requestHash */
    @Column(length = 64)
    private String pipelineConfigVersion;

    /** 选中的食物ID（JSON 数组），留作审计与冲突提示 */
    @Column(columnDefinition = "TEXT")
    private String foodIdsJson;

    /** 模型返回的完整载荷（JSON）。正文、validation、checkpoint_id 都在里面。 */
    @Column(columnDefinition = "TEXT")
    private String payloadJson;

    /** 载荷自身的 sha256：用来发现"存进去的和读出来的不是同一份" */
    @Column(length = 64)
    private String payloadSha256;

    /** 母稿正文的 sha256，便于与候选上的 motherDraftSha256 对账 */
    @Column(length = 64)
    private String motherDraftSha256;

    /** Python 侧检查点目录名（若有）。只记录，不作为恢复依据。 */
    @Column(length = 128)
    private String checkpointId;

    /**
     * 本次生成链路的 traceId（docs/215 恢复补口）。
     *
     * <p>补偿任务是后台线程发起的，没有用户请求的 MDC；回放时要把这里
     * 存下的原 traceId 放回 MDC，才能让"首次调用"和"事后补偿"在 Java 与
     * Python 两侧的日志里串成同一条链路。</p>
     */
    @Column(length = 64)
    private String traceId;

    /**
     * 产物状态：
     * <ul>
     *   <li>{@code generating} —— 已登记、模型结果未收到（读超时/响应丢失/进程重启），待重试或补偿</li>
     *   <li>{@code payload_saved} —— 产物已保存，候选尚未保存（或保存失败）</li>
     *   <li>{@code candidate_saved} —— 候选已保存，{@code candidateId} 有效</li>
     *   <li>{@code candidate_failed} —— 候选保存失败，产物仍在，可重试</li>
     *   <li>{@code generation_failed} —— AI 明确失败/中断，没有可复用产物</li>
     *   <li>{@code generation_cancelled} —— 已被取消，结果不会写回</li>
     * </ul>
     */
    @Column(length = 32)
    private String status;

    /** 关联的候选 ID（candidate_saved 时非空） */
    private Integer candidateId;

    /** 失败原因摘要（对外不展示，仅审计/排障） */
    @Column(columnDefinition = "TEXT")
    private String lastError;

    private Long createdAt;
    private Long updatedAt;
}
