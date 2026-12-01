package com.health.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.TraceIdFilter;
import com.health.entity.ArticleGenerationArtifact;
import com.health.repository.ArticleGenerationArtifactRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * 长任务补偿（docs/215 缺口 1）。
 *
 * <p>Java 读超时后不会自动落库：请求线程已经失败，但 AI 侧可能已经跑完。
 * 用户不手动重试时，结果会一直悬着。这里按固定周期扫描"登记了但长时间没结果"
 * 的 {@code generating} 行，先去 AI 侧确认真实状态，再把已完成的结果回放落库。</p>
 *
 * <p>设计约束：</p>
 * <ul>
 *   <li><b>只补偿未知，不改写确定结果</b>：AI 说 running/queued 就跳过，下一轮再看；
 *       说 succeeded 才回放；说 failed/cancelled/interrupted 才落终态。</li>
 *   <li><b>不在本机猜</b>：状态一律以 AI 侧任务存储为准。</li>
 *   <li><b>不重复领任务</b>：用 {@code updatedAt} 乐观锁领取，用户重试或多实例并发时
 *       只有一方能领到。</li>
 *   <li><b>延迟大于读超时</b>：默认 600s，必须大于 Java 调 AI 的读超时，
 *       否则会把仍在执行的任务误判为可补偿。</li>
 * </ul>
 */
@Service
public class ArticleGenerationRecoveryService {

    private static final Logger log = LoggerFactory.getLogger(ArticleGenerationRecoveryService.class);

    private final ArticleGenerationArtifactRepository artifacts;
    private final ArticleGenerationArtifactService artifactService;
    private final ArticleCandidateGenerationService generator;
    private final AiChatClientService ai;
    private final ObjectMapper objectMapper;
    private final boolean enabled;
    private final long delayMillis;

    public ArticleGenerationRecoveryService(ArticleGenerationArtifactRepository artifacts,
                                            ArticleGenerationArtifactService artifactService,
                                            ArticleCandidateGenerationService generator,
                                            AiChatClientService ai,
                                            ObjectMapper objectMapper,
                                            @Value("${article-generation.recovery-enabled:true}") boolean enabled,
                                            @Value("${article-generation.recovery-delay-seconds:600}") long delaySeconds) {
        this.artifacts = artifacts;
        this.artifactService = artifactService;
        this.generator = generator;
        this.ai = ai;
        this.objectMapper = objectMapper;
        this.enabled = enabled;
        this.delayMillis = Math.max(60L, delaySeconds) * 1000L;
    }

    @Scheduled(cron = "${article-generation.recovery-cron:0 */5 * * * ?}")
    public void recoverStaleGenerations() {
        if (!enabled) return;
        long cutoff = System.currentTimeMillis() - delayMillis;
        List<ArticleGenerationArtifact> stale =
                artifacts.findByStatusAndUpdatedAtBefore(ArticleGenerationArtifactService.STATUS_GENERATING, cutoff);
        if (stale.isEmpty()) return;
        int recovered = 0;
        int skipped = 0;
        int failed = 0;
        for (ArticleGenerationArtifact artifact : stale) {
            try {
                Outcome outcome = recoverOne(artifact);
                if (outcome == Outcome.RECOVERED) recovered++;
                else if (outcome == Outcome.FAILED) failed++;
                else skipped++;
            } catch (Exception e) {
                skipped++;
                log.warn("补偿任务异常 generationId={}: {}", artifact.getGenerationId(), e.getMessage());
            }
        }
        log.info("长任务补偿完成 scanned={} recovered={} failed={} skipped={}",
                stale.size(), recovered, failed, skipped);
    }

    /** 单条补偿；包级可见便于测试。 */
    Outcome recoverOne(ArticleGenerationArtifact artifact) {
        String generationId = artifact.getGenerationId();
        if (generationId == null || generationId.trim().isEmpty()) return Outcome.SKIPPED;

        // 先领取：用户刚手动重试、或另一个实例已在处理时，这里会更新失败
        int claimed = artifacts.claimForRecovery(generationId,
                ArticleGenerationArtifactService.STATUS_GENERATING,
                artifact.getUpdatedAt() == null ? 0L : artifact.getUpdatedAt(),
                System.currentTimeMillis());
        if (claimed == 0) return Outcome.SKIPPED;

        Map<String, Object> status;
        try {
            status = ai.fetchGenerationTaskStatus(generationId, artifact.getArticleId());
        } catch (BusinessException e) {
            if (ErrorCode.GENERATION_NOT_FOUND.equals(e.getErrorCode())) {
                artifactService.markGenerationTerminal(generationId,
                        ArticleGenerationArtifactService.STATUS_GENERATION_FAILED,
                        "AI 侧无此任务（请求可能从未送达）");
                return Outcome.FAILED;
            }
            // AI 不可达 / 状态未知：保留 generating，等下一轮
            return Outcome.SKIPPED;
        }

        String taskStatus = status.get("status") == null ? "" : String.valueOf(status.get("status"));
        switch (taskStatus) {
            case "succeeded":
                return replayCompleted(artifact);
            case "failed":
            case "interrupted":
                artifactService.markGenerationTerminal(generationId,
                        ArticleGenerationArtifactService.STATUS_GENERATION_FAILED,
                        describeTerminal(status));
                return Outcome.FAILED;
            case "cancelled":
                artifactService.markGenerationTerminal(generationId,
                        ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED,
                        describeTerminal(status));
                return Outcome.FAILED;
            case "running":
            case "queued":
            case "cancel_requested":
                // 正常在跑（或取消已受理），下一轮再看
                return Outcome.SKIPPED;
            default:
                // 状态不可识别：不能当失败，也不能当完成
                log.warn("补偿遇到未知任务状态 generationId={} status={}", generationId, taskStatus);
                return Outcome.SKIPPED;
        }
    }

    /** AI 说已成功：用同一个 generationId 回放取回并落库（不会重新生成）。 */
    private Outcome replayCompleted(ArticleGenerationArtifact artifact) {
        String generationId = artifact.getGenerationId();
        List<Integer> foodIds = parseFoodIds(artifact.getFoodIdsJson());
        String previousTrace = MDC.get(TraceIdFilter.TRACE_ID_MDC);
        String recoveryTrace = artifact.getTraceId();
        if (recoveryTrace != null && !recoveryTrace.trim().isEmpty()) {
            MDC.put(TraceIdFilter.TRACE_ID_MDC, recoveryTrace);
        }
        try {
            generator.generate(artifact.getArticleId(), foodIds, generationId);
            log.info("补偿回放成功 generationId={} articleId={}", generationId, artifact.getArticleId());
            return Outcome.RECOVERED;
        } catch (RuntimeException e) {
            if (isIndeterminate(e)) {
                log.warn("补偿回放结果仍未知 generationId={}: {}", generationId, e.getMessage());
                return Outcome.SKIPPED;
            }
            // 原稿已变更 / 输入冲突 / 产物损坏：明确无法落库，落终态避免无限重试
            artifactService.markGenerationTerminal(generationId,
                    ArticleGenerationArtifactService.STATUS_GENERATION_FAILED,
                    "补偿回放失败 " + errorCodeOf(e) + ": " + e.getMessage());
            return Outcome.FAILED;
        } finally {
            if (recoveryTrace != null && !recoveryTrace.trim().isEmpty()) {
                if (previousTrace == null) {
                    MDC.remove(TraceIdFilter.TRACE_ID_MDC);
                } else {
                    MDC.put(TraceIdFilter.TRACE_ID_MDC, previousTrace);
                }
            }
        }
    }

    private List<Integer> parseFoodIds(String json) {
        if (json == null || json.trim().isEmpty()) return Collections.emptyList();
        try {
            return objectMapper.readValue(json, new TypeReference<List<Integer>>() {});
        } catch (Exception e) {
            return Collections.emptyList();
        }
    }

    private static String describeTerminal(Map<String, Object> status) {
        Object code = status.get("error_code");
        Object message = status.get("message");
        return (code == null ? "AI_TERMINAL" : String.valueOf(code))
                + (message == null ? "" : ": " + message);
    }

    private static boolean isIndeterminate(RuntimeException e) {
        if (e instanceof AiServiceUnavailableException) return true;
        if (e instanceof BusinessException) {
            String code = ((BusinessException) e).getErrorCode();
            return ErrorCode.GENERATION_TIMEOUT.equals(code)
                    || ErrorCode.GENERATION_IN_PROGRESS.equals(code)
                    || ErrorCode.GENERATION_STATUS_UNKNOWN.equals(code);
        }
        return false;
    }

    private static String errorCodeOf(RuntimeException e) {
        return e instanceof BusinessException
                ? ((BusinessException) e).getErrorCode()
                : e.getClass().getSimpleName();
    }

    enum Outcome { RECOVERED, FAILED, SKIPPED }
}
