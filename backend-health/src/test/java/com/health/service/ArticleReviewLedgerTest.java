package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.ArticleReviewLedger;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleRepository;
import com.health.repository.ArticleReviewLedgerRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;

import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * 审核留痕闸门（docs/212）。
 *
 * <p>核心断言：AI 预审不能替代人工签字；逐段条目必须全部有结论；
 * 发布必须能追到人工通过记录与对应版本。</p>
 */
class ArticleReviewLedgerTest {

    private static final Integer ARTICLE_ID = 10;
    private static final Integer CANDIDATE_ID = 5;

    private ArticleRepository articles;
    private ArticleCandidateRepository candidates;
    private ArticlePublicationRepository publications;
    private ArticleReviewLedgerRepository ledger;
    private ArticleCandidateService service;
    private final ObjectMapper mapper = new ObjectMapper();

    @BeforeEach
    void setUp() {
        articles = mock(ArticleRepository.class);
        candidates = mock(ArticleCandidateRepository.class);
        publications = mock(ArticlePublicationRepository.class);
        ledger = mock(ArticleReviewLedgerRepository.class);
        service = new ArticleCandidateService(articles, candidates, publications, ledger,
                new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), mapper, new TestFaultSwitch(null));

        when(ledger.save(any(ArticleReviewLedger.class))).thenAnswer(inv -> inv.getArgument(0));
        when(ledger.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(any(), any(), any()))
                .thenReturn(Optional.empty());
        when(candidates.save(any(ArticleCandidate.class))).thenAnswer(inv -> inv.getArgument(0));
        when(publications.save(any())).thenAnswer(inv -> inv.getArgument(0));
        when(publications.findByIdempotencyKey(any())).thenReturn(Optional.empty());
        when(articles.updateEvidence(any(), any())).thenReturn(1);
        when(articles.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenReturn(1);
    }

    private Article article() {
        Article a = new Article();
        a.setId(ARTICLE_ID);
        a.setTitle("标题");
        a.setLengthType("medium");
        a.setContent("旧正文");
        a.setSummary("旧摘要");
        a.setContentRevision(3);
        a.setContentHash("hash");
        a.setStatus("published");
        return a;
    }

    private ArticleCandidate candidate() {
        ArticleCandidate c = new ArticleCandidate();
        c.setId(CANDIDATE_ID);
        c.setArticleId(ARTICLE_ID);
        c.setStatus("pending_review");
        c.setTechnicalStatus("passed");
        c.setReviewStatus("pending");
        c.setPublishStatus("draft");
        c.setVersion(2L);
        c.setBaseArticleRevision(3);
        c.setQualityScore(90);
        c.setCandidatePayloadHash("payload-hash");
        c.setCandidateJson("{\"content\":\"新版正文：总蛋白 1.4–2.0 g/kg/天。\",\"summary\":\"新版摘要\","
                + "\"lengthType\":\"medium\"}");
        c.setReportJson(reportJson());
        return c;
    }

    private String reportJson() {
        return "{\"generationContext\":{\"claim_binding\":{"
                + "\"review_packet\":{\"items\":["
                + "{\"item_id\":\"cb-1\",\"code\":\"claim_citation_missing\",\"paragraph_id\":\"p1\","
                + "\"section\":\"SUMMARY_DEEP\",\"text\":\"每天总蛋白应达到1.4–2.0 g/kg。\"},"
                + "{\"item_id\":\"cb-2\",\"code\":\"tier_limit_not_retained\",\"paragraph_id\":\"p2\","
                + "\"section\":\"SUMMARY_FAST\",\"text\":\"1.4–2.0 g/kg。\"}]},"
                + "\"public_evidence\":[{"
                + "\"paragraph_id\":\"p3\",\"section\":\"SUMMARY_ALL\",\"text\":\"总蛋白范围1.4–2.0 g/kg[1]。\","
                + "\"views\":[\"medium\",\"long\"],\"source\":{\"reference\":\"1\",\"pmid\":\"28642676\","
                + "\"doi\":\"\",\"tier\":\"B_peer_reviewed\",\"tier_label\":\"同行评议文献\","
                + "\"fragment\":\"1.4-2.0 g protein/kg/day\",\"fragment_sha256\":\"abc\"},"
                + "\"verdict\":\"machine_bound_pending_human_review\",\"clinical_review_complete\":false}]"
                + "}}}";
    }

    private List<Map<String, Object>> decisions(String verdict1, String verdict2, String comment) {
        List<Map<String, Object>> rows = new ArrayList<>();
        Map<String, Object> first = new LinkedHashMap<>();
        first.put("itemId", "cb-1");
        first.put("decision", verdict1);
        first.put("comment", comment);
        rows.add(first);
        Map<String, Object> second = new LinkedHashMap<>();
        second.put("itemId", "cb-2");
        second.put("decision", verdict2);
        second.put("comment", comment);
        rows.add(second);
        return rows;
    }

    @Test
    @DisplayName("整篇通过不能绕过逐段条目")
    void wholeArticleApprovalCannotBypassItems() {
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(candidate()));
        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.review(ARTICLE_ID, CANDIDATE_ID, 2L, true, "整篇通过", "dietitian-a"));
        assertEquals(409, error.getStatus().value());
        assertTrue(String.valueOf(error.getReason()).contains("逐段"));
    }

    @Test
    @DisplayName("逐段退回必须写原因")
    void rejectedItemRequiresComment() {
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(candidate()));
        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.reviewPerParagraph(ARTICLE_ID, CANDIDATE_ID, 2L, false, "",
                        decisions("rejected", "accepted", ""), "dietitian-a"));
        assertEquals(400, error.getStatus().value());
        assertTrue(String.valueOf(error.getReason()).contains("原因"));
    }

    @Test
    @DisplayName("漏审条目不能通过")
    void missingDecisionBlocksApproval() {
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(candidate()));
        List<Map<String, Object>> onlyOne = decisions("accepted", "accepted", "已核对");
        onlyOne.remove(1);
        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.reviewPerParagraph(ARTICLE_ID, CANDIDATE_ID, 2L, true, "",
                        onlyOne, "dietitian-a"));
        assertEquals(400, error.getStatus().value());
    }

    @Test
    @DisplayName("逐段全部接受后写入人工留痕并允许发布")
    void allAcceptedCreatesHumanTrailAndPublishes() {
        ArticleCandidate c = candidate();
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(c));
        when(articles.findById(ARTICLE_ID)).thenReturn(Optional.of(article()));

        ArticleReviewLedger record = service.reviewPerParagraph(ARTICLE_ID, CANDIDATE_ID, 2L, true,
                "逐条核对原文", decisions("accepted", "accepted", "与摘要一致"), "dietitian-a");

        assertEquals(ArticleReviewLedger.KIND_HUMAN, record.getKind());
        assertEquals(ArticleReviewLedger.DECISION_APPROVED, record.getDecision());
        assertEquals(ArticleReviewLedger.GRANULARITY_PER_PARAGRAPH, record.getGranularity());
        assertEquals("payload-hash", record.getPayloadHash());
        assertEquals("dietitian-a", record.getReviewer());
        assertNotNull(record.getReviewedAt());
        assertTrue(record.getItemsJson().contains("\"human_decision\":\"accepted\""));
        assertEquals("approved", c.getReviewStatus());

        when(ledger.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(
                eq(CANDIDATE_ID), eq(ArticleReviewLedger.KIND_HUMAN), eq(ArticleReviewLedger.DECISION_APPROVED)))
                .thenReturn(Optional.of(record));

        Article published = service.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");
        assertEquals("published", published.getStatus());
        assertTrue(published.getEvidenceJson().contains("B_peer_reviewed"),
                "公开端必须带来源等级");
        assertTrue(published.getEvidenceJson().contains("1.4-2.0 g protein/kg/day"),
                "公开端必须带原文片段");
        assertFalse(published.getEvidenceJson().contains("approved"),
                "公开证据不能写成审核通过");
    }

    @Test
    @DisplayName("审核意见、审核人与受审版本可按候选查询")
    void reviewLedgerIsQueryable() {
        ArticleReviewLedger record = new ArticleReviewLedger();
        record.setId(9);
        record.setCandidateId(CANDIDATE_ID);
        record.setKind(ArticleReviewLedger.KIND_HUMAN);
        record.setDecision(ArticleReviewLedger.DECISION_APPROVED);
        record.setReviewer("dietitian-a");
        record.setReviewedAt(123L);
        record.setPayloadHash("abc123");
        record.setNote("逐条核对完成");
        when(ledger.findByCandidateIdOrderByReviewedAtDescIdDesc(CANDIDATE_ID))
                .thenReturn(Collections.singletonList(record));

        List<ArticleReviewLedger> rows = service.reviewLedger(ARTICLE_ID, CANDIDATE_ID);

        assertEquals(1, rows.size());
        assertEquals("dietitian-a", rows.get(0).getReviewer());
        assertEquals("abc123", rows.get(0).getPayloadHash());
        assertEquals("逐条核对完成", rows.get(0).getNote());
    }

    @Test
    @DisplayName("公开证据按篇幅隔离：长文专属证据不得进入中篇")
    void publicEvidenceIsScopedToLengthType() throws Exception {
        ArticleCandidate c = candidate();
        Map<String, Object> report = mapper.readValue(reportJson(), Map.class);
        Map<String, Object> generation = (Map<String, Object>) report.get("generationContext");
        Map<String, Object> binding = (Map<String, Object>) generation.get("claim_binding");
        List<Object> evidence = new ArrayList<>((List<Object>) binding.get("public_evidence"));
        Map<String, Object> longOnly = new LinkedHashMap<>();
        longOnly.put("paragraph_id", "p9");
        longOnly.put("section", "DEEP_PLUS");
        longOnly.put("text", "只应出现在长文里的证据。");
        longOnly.put("views", Collections.singletonList("long"));
        Map<String, Object> source = new LinkedHashMap<>();
        source.put("reference", "3");
        source.put("pmid", "43007655");
        source.put("doi", "");
        source.put("tier", "B_peer_reviewed");
        source.put("tier_label", "同行评议文献");
        source.put("fragment", "long-only fragment");
        source.put("fragment_sha256", "def");
        longOnly.put("source", source);
        longOnly.put("verdict", "machine_bound_pending_human_review");
        longOnly.put("clinical_review_complete", false);
        evidence.add(longOnly);
        binding.put("public_evidence", evidence);
        c.setReportJson(mapper.writeValueAsString(report));

        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(c));
        when(articles.findById(ARTICLE_ID)).thenReturn(Optional.of(article()));
        ArticleReviewLedger record = service.reviewPerParagraph(ARTICLE_ID, CANDIDATE_ID, 2L, true,
                "逐条核对", decisions("accepted", "accepted", "一致"), "dietitian-a");
        when(ledger.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(
                eq(CANDIDATE_ID), eq(ArticleReviewLedger.KIND_HUMAN), eq(ArticleReviewLedger.DECISION_APPROVED)))
                .thenReturn(Optional.of(record));

        Article published = service.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-view", "dietitian-a");
        assertTrue(published.getEvidenceJson().contains("总蛋白范围1.4–2.0 g/kg[1]。"),
                "中篇可见的证据应保留");
        assertFalse(published.getEvidenceJson().contains("只应出现在长文里的证据。"),
                "长文专属证据不得泄漏到中篇");
        assertTrue(c.getReportJson().contains("只应出现在长文里的证据。"),
                "过滤发生在发布投影，不应删掉候选里的原始材料");
    }

    @Test
    @DisplayName("AI 预审只落 ai_precheck，不改审核状态，也不能放行发布")
    void aiPrecheckNeverApproves() {
        ArticleCandidate c = candidate();
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(c));
        when(articles.findById(ARTICLE_ID)).thenReturn(Optional.of(article()));

        Map<String, Object> report = new HashMap<>();
        report.put("items", decisions("accepted", "accepted", "AI 认为一致"));
        ArticleReviewLedger record = service.recordAiPrecheck(ARTICLE_ID, CANDIDATE_ID, report, "ai");

        assertEquals(ArticleReviewLedger.KIND_AI_PRECHECK, record.getKind());
        assertNull(record.getDecision(), "AI 预审不能有通过/退回结论");
        assertEquals("pending", c.getReviewStatus(), "AI 预审不能改写人工审核状态");

        // AI 预审之后，候选仍是待审核；发布必须被挡在审核闸门之外。
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(c));
        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-9", "publisher"));
        assertEquals(409, error.getStatus().value());
    }

    @Test
    @DisplayName("留痕对应的内容哈希与当前候选不一致时判审核失效")
    void staleTrailBlocksPublish() {
        ArticleCandidate c = candidate();
        c.setReviewStatus("approved");
        c.setReviewedBy("dietitian-a");
        c.setReviewedAt(System.currentTimeMillis());
        c.setReviewedPayloadHash("old-hash");
        when(candidates.findById(CANDIDATE_ID)).thenReturn(Optional.of(c));
        when(articles.findById(ARTICLE_ID)).thenReturn(Optional.of(article()));
        ArticleReviewLedger record = new ArticleReviewLedger();
        record.setKind(ArticleReviewLedger.KIND_HUMAN);
        record.setDecision(ArticleReviewLedger.DECISION_APPROVED);
        record.setPayloadHash("old-hash");
        record.setGranularity(ArticleReviewLedger.GRANULARITY_NOTE_ONLY);
        when(ledger.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(any(), any(), any()))
                .thenReturn(Optional.of(record));

        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-2", "publisher"));
        assertEquals(409, error.getStatus().value());
        assertTrue(String.valueOf(error.getReason()).contains("失效"));
    }
}
