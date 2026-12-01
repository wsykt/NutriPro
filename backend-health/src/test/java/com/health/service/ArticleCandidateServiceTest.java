package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.repository.ArticleRepository;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;

class ArticleCandidateServiceTest {
    @Test void reviewingCannotPublishOrOverrideAStaleReview() {
        ArticleRepository articles = mock(ArticleRepository.class);
        ArticleCandidateRepository candidates = mock(ArticleCandidateRepository.class);
        ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
        ArticleCandidate row = new ArticleCandidate();
        row.setArticleId(74); row.setVersion(0L); row.setStatus("pending_review");
        // T1 之后审核准入只认 technicalStatus，且只有 passed 能过。
        // 这个用例本来测的是"审核后不能再审"，技术状态只是前置条件，显式给上即可。
        row.setTechnicalStatus("passed");
        row.setReportJson("{\"gateStatus\":\"published\",\"aiValidation\":{\"pass\":true}}");
        when(candidates.findById(1)).thenReturn(Optional.of(row));
        when(candidates.save(any())).thenAnswer(invocation -> invocation.getArgument(0));
        ArticleCandidateService service = new ArticleCandidateService(articles, candidates, pubs,
                mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), new ObjectMapper(), new TestFaultSwitch());
        assertThrows(ResponseStatusException.class, () -> service.review(75, 1, 0L, true, "通过", "admin"));
        assertThrows(ResponseStatusException.class, () -> service.review(74, 1, 9L, true, "通过", "admin"));
        ArticleCandidate reviewed = service.review(74, 1, 0L, true, "来源与适用范围已检查", "admin");
        assertEquals("reviewed", reviewed.getStatus());
        assertEquals("admin", reviewed.getReviewedBy());
        assertThrows(ResponseStatusException.class, () -> service.review(74, 1, 0L, true, "再次通过", "admin"));
        verify(articles, never()).save(any());
    }

    @Test void missingTechnicalReportCannotBeAccepted() {
        ArticleRepository articles = mock(ArticleRepository.class);
        ArticleCandidateRepository candidates = mock(ArticleCandidateRepository.class);
        ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
        ArticleCandidate row = new ArticleCandidate();
        row.setArticleId(74); row.setVersion(0L); row.setStatus("pending_review"); row.setReportJson("{}");
        when(candidates.findById(1)).thenReturn(Optional.of(row));
        ArticleCandidateService service = new ArticleCandidateService(articles, candidates, pubs,
                mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), new ObjectMapper(), new TestFaultSwitch());
        assertThrows(ResponseStatusException.class, () -> service.review(74, 1, 0L, true, "通过", "admin"));
        verify(candidates, never()).save(any());
    }
    @Test void stagingNeverOverwritesOriginalOrPublishesCandidate() {
        ArticleRepository articles = mock(ArticleRepository.class);
        ArticleCandidateRepository candidates = mock(ArticleCandidateRepository.class);
        ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
        Article original = new Article();
        original.setId(74); original.setTitle("Original"); original.setLengthType("medium");
        original.setContent("Original content"); original.setAudience("健身人群");
        original.setCreatedAt(null); original.setUpdatedAt(null);
        when(articles.findById(74)).thenReturn(Optional.of(original));
        when(candidates.save(any())).thenAnswer(invocation -> invocation.getArgument(0));
        ArticleCandidateService service = new ArticleCandidateService(articles, candidates, pubs,
                mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), new ObjectMapper(), new TestFaultSwitch());
        Map<String, Object> payload = new HashMap<>();
        payload.put("response", "【#META#】\n标题：test\n【#COMMON_BEGIN#】\n候选正文\n【#COMMON_END#】\n【#DEEP_PLUS_BEGIN#】\n深入\n【#DEEP_PLUS_END#】\n【#REF_LIST#】\n[1] 来源");
        Map<String, Object> medical = new HashMap<>();
        medical.put("configured", true);
        medical.put("source_issues", Collections.singletonList(Collections.singletonMap("code", "conflicting_source_contents")));
        medical.put("clinical_review_complete", false);
        Map<String, Object> ai = new HashMap<>();
        ai.put("pass", true);
        ai.put("claim_requires_review", true);
        ai.put("medical_interpretation_review", medical);
        payload.put("validation", ai);
        // 客户端伪造审核字段：stage 只认母稿拆分结果，审核/发布维度一律从初始态开始。
        // 这些键即使出现在请求体里，也不能写进候选。
        payload.put("reviewStatus", "approved");
        payload.put("reviewedBy", "forged-reviewer");
        payload.put("reviewedAt", System.currentTimeMillis());
        payload.put("reviewedPayloadHash", "forged-hash");
        payload.put("publishStatus", "published");
        payload.put("status", "reviewed");
        ArticleCandidate row = service.stage(74, payload);
        assertNotEquals("published", row.getStatus());
        assertEquals("pending", row.getReviewStatus());
        assertNull(row.getReviewedBy());
        assertNull(row.getReviewedAt());
        assertNull(row.getReviewedPayloadHash());
        assertEquals("draft", row.getPublishStatus());
        assertEquals("Original content", original.getContent());
        assertTrue(row.getOriginalJson().contains("Original content"));
        assertTrue(row.getCandidateJson().contains("候选正文"));
        Map stored;
        try { stored = new ObjectMapper().readValue(row.getReportJson(), Map.class); }
        catch (Exception ex) { throw new AssertionError(ex); }
        Map storedValidation = (Map) stored.get("aiValidation");
        assertEquals(medical, storedValidation.get("medical_interpretation_review"));
        assertEquals(Boolean.FALSE, stored.get("publicationAllowed"));
        verify(articles, never()).save(any());
    }

    @Test void emptyCandidateIsNotSaved() {
        ArticleRepository articles = mock(ArticleRepository.class);
        ArticleCandidateRepository candidates = mock(ArticleCandidateRepository.class);
        ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
        when(articles.findById(74)).thenReturn(Optional.of(new Article()));
        ArticleCandidateService service = new ArticleCandidateService(articles, candidates, pubs,
                mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), new ObjectMapper(), new TestFaultSwitch());
        assertThrows(ResponseStatusException.class, () -> service.stage(74, Collections.emptyMap()));
        verify(candidates, never()).save(any());
    }
}
