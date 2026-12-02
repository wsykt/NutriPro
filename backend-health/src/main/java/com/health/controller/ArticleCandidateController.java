package com.health.controller;

import com.health.entity.ArticleCandidate;
import com.health.service.ArticleCandidateService;
import com.health.service.ArticleCandidateGenerationService;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.http.HttpStatus;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.security.core.Authentication;
import javax.validation.Valid;
import javax.validation.constraints.NotNull;

@RestController
@RequestMapping("/api/articles/{articleId}/candidates")
@PreAuthorize("hasRole('ADMIN')")
public class ArticleCandidateController {
    private final ArticleCandidateService service;
    private final ArticleCandidateGenerationService generator;
    private final ObjectMapper mapper;
    public ArticleCandidateController(ArticleCandidateService service, ArticleCandidateGenerationService generator,
                                      ObjectMapper mapper) {
        this.service = service;
        this.generator = generator;
        this.mapper = mapper;
    }
    @GetMapping
    public List<ArticleCandidate> list(@PathVariable Integer articleId) { return service.list(articleId); }
    @PostMapping
    public ArticleCandidate stage(@PathVariable Integer articleId, @RequestBody Map<String, Object> payload) {
        return service.stage(articleId, payload);
    }
    /**
     * 生成候选。
     *
     * <p>请求体可带 {@code generationId}：带了就是**重试已有任务**，
     * 复用已保存的产物、不重新调用模型；不带就是新任务。</p>
     */
    @PostMapping("/generate")
    public ArticleCandidate generate(@PathVariable Integer articleId, @RequestBody Map<String, Object> request) {
        Object generationId = request.get("generationId");
        return generator.generate(articleId, request.get("foodIds"),
                generationId == null ? null : String.valueOf(generationId));
    }

    /**
     * 查询生成任务状态（docs/215）。
     *
     * <p>AI 服务重启、Java 读超时、用户取消之后，前端靠这个接口拿到真实终态，
     * 而不是一直转圈或把"还在跑"误判成"失败"。</p>
     */
    @GetMapping("/generations/{generationId}/status")
    public Map<String, Object> generationStatus(@PathVariable Integer articleId,
                                                @PathVariable String generationId) {
        return generator.generationStatus(articleId, generationId);
    }

    /**
     * 取消生成任务（docs/215）。取消后 AI 侧杀进程并丢弃结果，不会有候选写回。
     * 已保存候选的任务拒绝取消（409 GENERATION_ALREADY_COMPLETED）。
     */
    @PostMapping("/generations/{generationId}/cancel")
    public Map<String, Object> cancelGeneration(@PathVariable Integer articleId,
                                                @PathVariable String generationId) {
        return generator.cancelGeneration(articleId, generationId);
    }
    public static class ReviewRequest {
        @NotNull public Long version;
        @NotNull public Boolean accept;
        public String note;
    }
    @PostMapping("/{candidateId}/review")
    public ArticleCandidate review(@PathVariable Integer articleId, @PathVariable Integer candidateId,
                                   @Valid @RequestBody ReviewRequest request, Authentication authentication) {
        return service.review(articleId, candidateId, request.version, Boolean.TRUE.equals(request.accept),
                request.note, com.health.util.AuthUtil.username(authentication));
    }

    /**
     * 逐段审核（docs/212）：每个机器标记条目都要有 accepted/rejected 与意见。
     *
     * <p>整篇 review 只适用没有逐段条目的历史候选；本接口的通过仍走同一套
     * 技术闸门，不放宽任何既有校验。</p>
     */
    public static class LedgerReviewRequest {
        @NotNull public Long version;
        @NotNull public Boolean accept;
        public String note;
        public List<Map<String, Object>> items;
    }

    @PostMapping("/{candidateId}/review-ledger")
    public com.health.entity.ArticleReviewLedger reviewLedger(
            @PathVariable Integer articleId, @PathVariable Integer candidateId,
            @Valid @RequestBody LedgerReviewRequest request, Authentication authentication) {
        return service.reviewPerParagraph(articleId, candidateId, request.version,
                Boolean.TRUE.equals(request.accept), request.note, request.items,
                com.health.util.AuthUtil.username(authentication));
    }

    /**
     * 记录 AI 预审材料：只作辅助，不能替代人工签字。
     *
     * <p>落库为 {@code kind=ai_precheck}、{@code decision=null}，
     * 不改候选审核状态，发布闸门也不会认它。</p>
     */
    @PostMapping("/{candidateId}/ai-precheck")
    public com.health.entity.ArticleReviewLedger aiPrecheck(
            @PathVariable Integer articleId, @PathVariable Integer candidateId,
            @RequestBody(required = false) Map<String, Object> report, Authentication authentication) {
        return service.recordAiPrecheck(articleId, candidateId, report,
                com.health.util.AuthUtil.username(authentication));
    }

    @GetMapping("/{candidateId}/review-ledger")
    public List<com.health.entity.ArticleReviewLedger> reviewLedger(
            @PathVariable Integer articleId, @PathVariable Integer candidateId) {
        return service.reviewLedger(articleId, candidateId);
    }

    /**
     * 逐条论断复核包（只读）。
     *
     * <p>返回 Python 已产出的 {@code claim_binding.review_packet} 与显式的
     * 医学/发布签字状态。签字状态固定为 pending：本接口不提供签字动作，
     * 也不把机器清单当成审核结论。</p>
     */
    @GetMapping("/{candidateId}/claim-review")
    public Map<String, Object> claimReview(@PathVariable Integer articleId,
                                           @PathVariable Integer candidateId) {
        ArticleCandidate row = service.list(articleId).stream()
                .filter(item -> candidateId.equals(item.getId()))
                .findFirst()
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "候选稿不存在"));
        Map<String, Object> report = parseMap(row.getReportJson());
        Object generationContext = report.get("generationContext");
        Map<String, Object> binding = generationContext instanceof Map
                ? mapValue(((Map<?, ?>) generationContext).get("claim_binding"))
                : Collections.emptyMap();

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("candidateId", candidateId);
        out.put("claimBinding", binding);
        out.put("reviewPacket", mapValue(binding.get("review_packet")));
        out.put("hardFail", binding.get("hard_fail"));
        out.put("clinicalReviewComplete", false);
        out.put("automaticPublicationAllowed", false);
        Map<String, Object> signoff = new LinkedHashMap<>();
        signoff.put("medicalReview", "pending");
        signoff.put("publicationReview", "pending");
        signoff.put("automaticSigning", false);
        signoff.put("note", "医学审核与发布审批必须由具名人员分别留痕；程序不代签。");
        out.put("signoff", signoff);
        return out;
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> parseMap(String json) {
        if (json == null || json.trim().isEmpty()) return Collections.emptyMap();
        try {
            Object value = mapper.readValue(json, Object.class);
            return value instanceof Map ? (Map<String, Object>) value : Collections.emptyMap();
        } catch (Exception ex) {
            return Collections.emptyMap();
        }
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> mapValue(Object value) {
        return value instanceof Map ? (Map<String, Object>) value : Collections.emptyMap();
    }

    /**
     * 把审核通过的候选发布上线。
     *
     * 与 review 分开是刻意的：审核通过只是"可以发布"，发布才是"已经上线"。
     * 合成一个动作的话，营养师一点"通过"文章就对外可见，没有反悔余地。
     */
    @PostMapping("/{candidateId}/publish")
    public com.health.entity.Article publish(@PathVariable Integer articleId,
                                             @PathVariable Integer candidateId,
                                             @RequestParam(required = false) Long expectedArticleRevision,
                                             Authentication authentication) {
        return service.publish(articleId, candidateId, expectedArticleRevision,
                com.health.util.AuthUtil.username(authentication));
    }
}
