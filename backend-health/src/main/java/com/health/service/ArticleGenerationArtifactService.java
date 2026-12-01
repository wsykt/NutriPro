package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.TraceIdFilter;
import com.health.entity.Article;
import com.health.entity.ArticleGenerationArtifact;
import com.health.repository.ArticleGenerationArtifactRepository;
import com.health.util.BusinessException;
import com.health.util.ContentHash;
import com.health.util.ErrorCode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;

/**
 * 生成产物的持久化（docs/141）。
 *
 * <p>这一层的职责只有一个：**模型跑完之后，产物立刻独立落库**，
 * 让"保存候选失败"不再等于"钱白花、必须重新生成"。</p>
 *
 * <p>它刻意<b>不</b>和候选保存共用一个事务：产物必须先提交，
 * 候选保存失败时产物才留得下来。所以这里的方法都是
 * {@code Propagation.REQUIRES_NEW}，用自己的事务边界。</p>
 */
@Service
public class ArticleGenerationArtifactService {

    private static final Logger log = LoggerFactory.getLogger(ArticleGenerationArtifactService.class);

    /**
     * 生成侧配置口径版本。
     *
     * <p>它参与 {@code requestHash}：改了提示词/流水线选择策略时，同一个
     * generationId 重试应该被判为"输入变了"，而不是静默复用旧产物。</p>
     */
    public static final String CONFIG_VERSION = "mother-draft/v32";

    /**
     * 任务已登记、模型尚未返回（docs/215 补口）。
     *
     * <p>为什么要先落这一行：Java 读超时后，进程里已经没有这次调用的任何记录，
     * 只能等调用方用同一个 generationId 再试一次。先登记之后，即使本次请求的
     * 响应永远丢失，后台补偿任务也能按这条记录去 AI 侧查真实状态并取回结果。</p>
     */
    public static final String STATUS_GENERATING = "generating";
    public static final String STATUS_PAYLOAD_SAVED = "payload_saved";
    public static final String STATUS_CANDIDATE_SAVED = "candidate_saved";
    public static final String STATUS_CANDIDATE_FAILED = "candidate_failed";
    /** AI 侧已明确失败/中断，且没有可复用产物 */
    public static final String STATUS_GENERATION_FAILED = "generation_failed";
    /** AI 侧已取消，结果不会写回 */
    public static final String STATUS_GENERATION_CANCELLED = "generation_cancelled";

    private final ArticleGenerationArtifactRepository artifacts;
    private final ObjectMapper mapper;

    public ArticleGenerationArtifactService(ArticleGenerationArtifactRepository artifacts,
                                            ObjectMapper mapper) {
        this.artifacts = artifacts;
        this.mapper = mapper;
    }

    // ---------------- 任务标识与请求指纹 ----------------

    public static String newGenerationId() {
        return UUID.randomUUID().toString();
    }

    /**
     * 请求指纹：同样的输入必须算出同样的值，输入变了必须变。
     *
     * <p>参与字段：主题、受众、篇幅、排序后的食物ID、配置版本。
     * 食物ID <b>排序</b>：用户勾选顺序不该产生两个不同任务。</p>
     */
    public String requestHash(String topic, String audience, String lengthType, List<Integer> foodIds) {
        List<Integer> sorted = new ArrayList<>(foodIds == null ? Collections.emptyList() : foodIds);
        Collections.sort(sorted);
        StringBuilder sb = new StringBuilder();
        sb.append("config=").append(CONFIG_VERSION).append('\n');
        sb.append("topic=").append(normalize(topic)).append('\n');
        sb.append("audience=").append(normalize(audience)).append('\n');
        sb.append("length=").append(normalize(lengthType)).append('\n');
        sb.append("foods=");
        for (int i = 0; i < sorted.size(); i++) {
            if (i > 0) sb.append(',');
            sb.append(sorted.get(i));
        }
        return sha256(sb.toString());
    }

    private static String normalize(String v) {
        if (v == null) return "\u0000NULL";
        String t = v.trim();
        return t.isEmpty() ? "\u0000EMPTY" : t;
    }

    // ---------------- 写入 ----------------

    /**
     * 调用模型<b>之前</b>登记任务意图：generationId + 请求指纹 + 原稿基线。
     *
     * <p>这一行是"Java 未收到"窗口的兜底：请求在网络上丢失、Java 读超时、
     * 进程重启，只要这行在，后台补偿就能凭 generationId 去 AI 侧确认
     * "到底跑没跑完"，而不是把未知状态当成没执行。</p>
     *
     * <p>幂等：同一个 generationId 已存在时原样返回，不覆盖已有产物。</p>
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public ArticleGenerationArtifact begin(String generationId, Article baseline,
                                           String requestHash, List<Integer> foodIds) {
        ArticleGenerationArtifact existing = artifacts.findByGenerationId(generationId).orElse(null);
        if (existing != null) return existing;
        long now = System.currentTimeMillis();
        ArticleGenerationArtifact row = new ArticleGenerationArtifact();
        row.setGenerationId(generationId);
        row.setArticleId(baseline.getId());
        row.setBaseArticleRevision(baseline.getContentRevision() == null ? 0 : baseline.getContentRevision());
        row.setBaseArticleHash(ContentHash.of(baseline));
        row.setRequestHash(requestHash);
        row.setPipelineConfigVersion(CONFIG_VERSION);
        row.setFoodIdsJson(writeJson(foodIds == null ? Collections.emptyList() : foodIds));
        row.setStatus(STATUS_GENERATING);
        row.setTraceId(currentTraceId());
        row.setCreatedAt(now);
        row.setUpdatedAt(now);
        return artifacts.save(row);
    }

    /**
     * 保存模型产物。**必须在调用 stageSnapshot 之前、且独立提交。**
     *
     * <p>如果 {@link #begin} 已经登记过同一条任务，这里做更新而不是再插一行
     * （generationId 是唯一键）。</p>
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public ArticleGenerationArtifact savePayload(String generationId, Article baseline,
                                                 String requestHash, List<Integer> foodIds,
                                                 Map<String, Object> payload) {
        ArticleGenerationArtifact row = artifacts.findByGenerationId(generationId).orElse(null);
        long now = System.currentTimeMillis();
        if (row == null) {
            row = new ArticleGenerationArtifact();
            row.setGenerationId(generationId);
            row.setCreatedAt(now);
        }
        if (row.getTraceId() == null) {
            row.setTraceId(currentTraceId());
        }
        row.setArticleId(baseline.getId());
        row.setBaseArticleRevision(baseline.getContentRevision() == null ? 0 : baseline.getContentRevision());
        row.setBaseArticleHash(ContentHash.of(baseline));
        row.setRequestHash(requestHash);
        row.setPipelineConfigVersion(CONFIG_VERSION);
        row.setFoodIdsJson(writeJson(foodIds == null ? Collections.emptyList() : foodIds));
        String payloadJson = writeJson(payload);
        row.setPayloadJson(payloadJson);
        row.setPayloadSha256(sha256(payloadJson));
        row.setMotherDraftSha256(motherDraftOf(payload));
        Object checkpoint = payload == null ? null : payload.get("checkpoint_id");
        row.setCheckpointId(checkpoint == null ? null : truncate(String.valueOf(checkpoint), 128));
        row.setStatus(STATUS_PAYLOAD_SAVED);
        row.setUpdatedAt(now);
        ArticleGenerationArtifact saved = artifacts.save(row);
        log.info("生成产物已保存 generationId={} articleId={} bytes={}",
                generationId, baseline.getId(), payloadJson.length());
        return saved;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void markCandidateSaved(ArticleGenerationArtifact artifact, Integer candidateId) {
        artifact.setStatus(STATUS_CANDIDATE_SAVED);
        artifact.setCandidateId(candidateId);
        artifact.setLastError(null);
        artifact.setUpdatedAt(System.currentTimeMillis());
        artifacts.save(artifact);
    }

    /**
     * 标记候选保存失败。
     *
     * <p>注意<b>不清空 payload</b>：这正是恢复能力所在。只记录失败原因。</p>
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void markCandidateFailed(ArticleGenerationArtifact artifact, String error) {
        artifact.setStatus(STATUS_CANDIDATE_FAILED);
        artifact.setLastError(truncate(error, 2000));
        artifact.setUpdatedAt(System.currentTimeMillis());
        artifacts.save(artifact);
    }

    /**
     * 登记一条没有可复用产物的终态（AI 明确失败 / 中断 / 取消）。
     *
     * <p>只允许从 {@code generating} 迁移：任务已经被用户重试并拿到产物时，
     * 迟到的终态不能把 {@code payload_saved}/{@code candidate_saved} 覆盖掉。</p>
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public boolean markGenerationTerminal(String generationId, String status, String error) {
        ArticleGenerationArtifact row = artifacts.findByGenerationId(generationId).orElse(null);
        if (row == null || !STATUS_GENERATING.equals(row.getStatus())) return false;
        row.setStatus(status);
        row.setLastError(truncate(error, 2000));
        row.setUpdatedAt(System.currentTimeMillis());
        artifacts.save(row);
        return true;
    }

    // ---------------- 读取 ----------------

    public ArticleGenerationArtifact find(String generationId) {
        return artifacts.findByGenerationId(generationId).orElse(null);
    }

    public ArticleGenerationArtifact require(String generationId) {
        ArticleGenerationArtifact found = find(generationId);
        if (found == null) {
            throw new BusinessException(HttpStatus.NOT_FOUND, ErrorCode.GENERATION_NOT_FOUND,
                    "生成任务不存在：请用新的生成请求，或确认 generationId 是否正确");
        }
        return found;
    }

    /**
     * 读回产物并校验完整性。
     *
     * <p>产物缺失/损坏时<b>明确失败</b>，不自动重新生成 ——
     * 自动重生成意味着一次"重试"可能悄悄花掉第二次钱，
     * 而且用户拿到的结果与他以为的那次不是同一次。</p>
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> loadPayload(ArticleGenerationArtifact artifact) {
        String json = artifact.getPayloadJson();
        if (json == null || json.trim().isEmpty()) {
            throw new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.ARTIFACT_MISSING,
                    "生成产物缺失，无法复用；请重新发起生成");
        }
        String actual = sha256(json);
        if (artifact.getPayloadSha256() != null && !artifact.getPayloadSha256().equals(actual)) {
            log.error("生成产物哈希不一致 generationId={} expected={} actual={}",
                    artifact.getGenerationId(), artifact.getPayloadSha256(), actual);
            throw new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.ARTIFACT_MISSING,
                    "生成产物已损坏（哈希不一致），无法复用；请重新发起生成");
        }
        try {
            Object parsed = mapper.readValue(json, Map.class);
            if (!(parsed instanceof Map)) throw new IllegalStateException("产物不是对象");
            return (Map<String, Object>) parsed;
        } catch (Exception e) {
            log.error("生成产物反序列化失败 generationId={}", artifact.getGenerationId(), e);
            throw new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.ARTIFACT_MISSING,
                    "生成产物无法解析，无法复用；请重新发起生成");
        }
    }

    // ---------------- 小工具 ----------------

    private static String currentTraceId() {
        String traceId = MDC.get(TraceIdFilter.TRACE_ID_MDC);
        return traceId == null || traceId.trim().isEmpty() ? null : traceId;
    }

    private String writeJson(Object value) {
        try {
            return mapper.writeValueAsString(value);
        } catch (Exception e) {
            throw new IllegalStateException("生成产物序列化失败", e);
        }
    }

    private static String motherDraftOf(Map<String, Object> payload) {
        if (payload == null) return null;
        Object raw = payload.get("response");
        if (!(raw instanceof String)) return null;
        return sha256((String) raw);
    }

    static String sha256(String text) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder(digest.length * 2);
            for (byte b : digest) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException("SHA-256 不可用", e);
        }
    }

    private static String truncate(String v, int max) {
        if (v == null) return null;
        return v.length() <= max ? v : v.substring(0, max);
    }
}
