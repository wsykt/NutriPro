package com.health.entity;

import javax.persistence.Column;
import javax.persistence.Entity;
import javax.persistence.GeneratedValue;
import javax.persistence.GenerationType;
import javax.persistence.Id;
import javax.persistence.Table;
import java.time.LocalDateTime;

/**
 * 一次文章生成的运行记录（含质量报告）。
 *
 * 为什么要单独一张表：改造前"文章"是唯一留痕对象，生成用了哪个模型、检索到哪些来源、
 * 校验发现了什么问题，全都没有落库。文章写坏了只能靠人回忆当时怎么跑的。
 *
 * 这张表把"生成"和"内容"解耦：
 *   - 一次生成 → 一行 run，三篇正文通过 article.generation_run_id 指回来
 *   - 质量判定（decision / score / blockers / warnings）随 run 一起存，
 *     而不是只塞进接口响应的 message 里
 *
 * 字段刻意不拆成 quality_report 独立表：MVP 阶段一次生成只有一份报告，
 * 拆表只增加 join 成本。等出现"一个版本多轮评审"时再拆。
 */
@Entity
@Table(name = "article_generation_run")
public class ArticleGenerationRun {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    /** 同主题三篇共享，便于一次性取回整次生成 */
    @Column(name = "topic_group_id")
    private String topicGroupId;

    @Column(name = "topic")
    private String topic;

    @Column(name = "persona")
    private String persona;

    /** pipeline_v32 / import-mother */
    @Column(name = "source")
    private String source = "pipeline_v32";

    /** 本地框架模型与云端外扩模型（AI 服务返回，缺省留空） */
    @Column(name = "model_local")
    private String modelLocal;

    @Column(name = "model_cloud")
    private String modelCloud;

    /** 提示词/流水线版本，便于以后回溯"哪次改动之后变差了" */
    @Column(name = "prompt_version")
    private String promptVersion;

    /** published / pending_review / rejected —— 与 article.status 一致 */
    @Column(name = "decision")
    private String decision;

    @Column(name = "quality_score")
    private Integer qualityScore;

    /** 阻断发布的问题（JSON 数组） */
    @Column(name = "blockers_json", columnDefinition = "TEXT")
    private String blockersJson;

    /** 不阻断但需记录的问题（JSON 数组） */
    @Column(name = "warnings_json", columnDefinition = "TEXT")
    private String warningsJson;

    /** 分阶段检查结果（JSON 对象：字数/参考文献/数值/敏感词/图表数） */
    @Column(name = "checks_json", columnDefinition = "TEXT")
    private String checksJson;

    /** AI 服务 stage3 的原始校验结果（JSON），排障时不用再翻日志 */
    @Column(name = "ai_validation_json", columnDefinition = "TEXT")
    private String aiValidationJson;

    @Column(name = "tokens_local")
    private Integer tokensLocal;

    @Column(name = "tokens_cloud")
    private Integer tokensCloud;

    /** 本次检索到的来源条数（知识库卡片 + 联网文献） */
    @Column(name = "source_count")
    private Integer sourceCount;

    @Column(name = "created_at")
    private LocalDateTime createdAt = LocalDateTime.now();

    public Integer getId() { return id; }
    public void setId(Integer id) { this.id = id; }
    public String getTopicGroupId() { return topicGroupId; }
    public void setTopicGroupId(String topicGroupId) { this.topicGroupId = topicGroupId; }
    public String getTopic() { return topic; }
    public void setTopic(String topic) { this.topic = topic; }
    public String getPersona() { return persona; }
    public void setPersona(String persona) { this.persona = persona; }
    public String getSource() { return source; }
    public void setSource(String source) { this.source = source; }
    public String getModelLocal() { return modelLocal; }
    public void setModelLocal(String modelLocal) { this.modelLocal = modelLocal; }
    public String getModelCloud() { return modelCloud; }
    public void setModelCloud(String modelCloud) { this.modelCloud = modelCloud; }
    public String getPromptVersion() { return promptVersion; }
    public void setPromptVersion(String promptVersion) { this.promptVersion = promptVersion; }
    public String getDecision() { return decision; }
    public void setDecision(String decision) { this.decision = decision; }
    public Integer getQualityScore() { return qualityScore; }
    public void setQualityScore(Integer qualityScore) { this.qualityScore = qualityScore; }
    public String getBlockersJson() { return blockersJson; }
    public void setBlockersJson(String blockersJson) { this.blockersJson = blockersJson; }
    public String getWarningsJson() { return warningsJson; }
    public void setWarningsJson(String warningsJson) { this.warningsJson = warningsJson; }
    public String getChecksJson() { return checksJson; }
    public void setChecksJson(String checksJson) { this.checksJson = checksJson; }
    public String getAiValidationJson() { return aiValidationJson; }
    public void setAiValidationJson(String aiValidationJson) { this.aiValidationJson = aiValidationJson; }
    public Integer getTokensLocal() { return tokensLocal; }
    public void setTokensLocal(Integer tokensLocal) { this.tokensLocal = tokensLocal; }
    public Integer getTokensCloud() { return tokensCloud; }
    public void setTokensCloud(Integer tokensCloud) { this.tokensCloud = tokensCloud; }
    public Integer getSourceCount() { return sourceCount; }
    public void setSourceCount(Integer sourceCount) { this.sourceCount = sourceCount; }
    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }
}
