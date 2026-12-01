package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.Food;
import com.health.repository.ArticleRepository;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.FoodRepository;
import org.junit.jupiter.api.Test;
import org.mockito.InOrder;
import org.springframework.http.HttpStatus;
import com.health.entity.ArticleGenerationArtifact;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.springframework.web.server.ResponseStatusException;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;

class ArticleCandidateGenerationServiceTest {
    final ArticleRepository articles = mock(ArticleRepository.class);
    final ArticleCandidateRepository candidates = mock(ArticleCandidateRepository.class);
    final ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
    final FoodRepository foods = mock(FoodRepository.class);
    final AiChatClientService ai = mock(AiChatClientService.class);
    final ArticleGenerationArtifactService artifacts = mock(ArticleGenerationArtifactService.class);
    final ObjectMapper mapper = new ObjectMapper().findAndRegisterModules();
    final ArticleCandidateService staging = new ArticleCandidateService(articles, candidates, pubs,
            mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(foods), mapper, new TestFaultSwitch());
    final ArticleCandidateGenerationService service = new ArticleCandidateGenerationService(articles, foods, ai, staging,
            artifacts, mapper);

    Article baseline() {
        Article article = new Article();
        article.setId(74); article.setTitle("蛋白质"); article.setTopic("健身蛋白质");
        article.setAudience("健身"); article.setContent("生成前正文"); article.setLengthType("medium");
        when(articles.findById(74)).thenReturn(Optional.of(article));
        return article;
    }

    Map<String, Object> payload() {
        Map<String, Object> data = new HashMap<>();
        data.put("response", "【#COMMON_BEGIN#】\n候选正文\n【#COMMON_END#】\n【#DEEP_PLUS_BEGIN#】\n深入\n【#DEEP_PLUS_END#】\n【#REF_LIST#】\n[1] 来源");
        Map<String, Object> dataset = new HashMap<>();
        dataset.put("dataset_id", "food-dataset:hash"); dataset.put("basis", "每100克可食部");
        dataset.put("rows", Collections.singletonList(Collections.singletonMap("food_id", 1)));
        data.put("food_dataset", dataset); data.put("pipeline_version", "food-evidence-v1");
        return data;
    }

    @Test void exactIdsAndPreGenerationSnapshotAreKeptWithoutPublishing() {
        Article original = baseline();
        Food food = new Food(); food.setFoodId(1); food.setStatus("approved");
        // 用途门禁（docs/341）：入口只放行 confirmed 的口径状态。这里给夹具显式标状态，
        // 不是放宽判据 —— 未批/缺失/撤回各有独立反例，见 FoodBasisStatusGateTest。
        food.setBasisReviewStatus("confirmed");
        when(foods.findById(1)).thenReturn(Optional.of(food));
        when(candidates.save(any())).thenAnswer(call -> call.getArgument(0));
        when(ai.generateArticleMotherDraftPayload(eq("健身蛋白质"), eq("健身"), isNull(),
                eq(Arrays.asList(1)), anyString(), eq(74))).thenAnswer(call -> {
            original.setContent("模型请求期间另一次编辑");
            return payload();
        });
        ArticleCandidate row = service.generate(74, Arrays.asList(1, 1));
        assertTrue(row.getOriginalJson().contains("生成前正文"));
        assertFalse(row.getOriginalJson().contains("另一次编辑"));
        assertTrue(row.getReportJson().contains("food-dataset:hash"));
        assertNotEquals("published", row.getStatus());
        verify(foods, times(1)).findById(1);
        verify(articles, never()).save(any());
    }

    @Test void unpublishedFoodIsRejectedBeforeAnyModelCall() {
        baseline();
        Food food = new Food(); food.setStatus("pending_review");
        when(foods.findById(1)).thenReturn(Optional.of(food));
        assertEquals(400, assertThrows(ResponseStatusException.class, () -> service.generate(74, Arrays.asList(1))).getRawStatusCode());
        verifyNoInteractions(ai, candidates);
    }

    @Test void oldAiCannotSilentlyIgnoreSelectedFoodIds() {
        baseline();
        Food food = new Food(); food.setStatus("approved");
        food.setBasisReviewStatus("confirmed"); // 用途门禁夹具，见 FoodBasisStatusGateTest
        when(foods.findById(1)).thenReturn(Optional.of(food));
        Map<String, Object> data = payload(); data.remove("food_dataset");
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74))).thenReturn(data);
        assertEquals(502, assertThrows(ResponseStatusException.class, () -> service.generate(74, Arrays.asList(1))).getRawStatusCode());
        verifyNoInteractions(candidates);
        data.put("food_dataset", payload().get("food_dataset"));
        ((Map) data.get("food_dataset")).put("rows", Arrays.asList(Collections.singletonMap("food_id", 2)));
        assertThrows(ResponseStatusException.class, () -> service.generate(74, Arrays.asList(1)));
        verifyNoInteractions(candidates);
    }

    @Test void malformedIdsCannotBeCoercedIntoDatabaseIds() {
        for (Object ids : Arrays.asList("1", Arrays.asList(true), Arrays.asList("1"), Arrays.asList(1.5), Arrays.asList(0), Collections.nCopies(13, 1)))
            assertThrows(ResponseStatusException.class, () -> service.generate(74, ids));
        verifyNoInteractions(articles, foods, ai, candidates);
    }

    @Test void invalidLengthStopsBeforeModelCost() {
        baseline().setLengthType("unexpected");
        assertEquals(400, assertThrows(ResponseStatusException.class,
                () -> service.generate(74, null)).getRawStatusCode());
        verifyNoInteractions(ai, candidates);
    }

    @Test void missingPayloadIsAnExplicitUpstreamFailure() {
        baseline();
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74))).thenReturn(null);
        assertEquals(502, assertThrows(ResponseStatusException.class,
                () -> service.generate(74, null)).getRawStatusCode());
        verifyNoInteractions(candidates);
    }

    @Test void candidatePreservesMotherDraftAndEvidenceContext() throws Exception {
        Article original = baseline();
        when(candidates.save(any())).thenAnswer(call -> call.getArgument(0));
        Map<String, Object> data = payload();
        data.put("checkpoint_id", "run-fixture");
        data.put("input_sha256", "input-hash");
        data.put("medical_interpretation_review", Collections.singletonMap("requires_review", true));
        data.put("claim_ledger", Collections.singletonMap("configured", true));
        data.put("article_plan", Collections.singletonMap("topic", "健身蛋白质"));
        data.put("output_file", "/private/report.txt");
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74))).thenReturn(data);
        ArticleCandidate row = service.generate(74, null);
        Map report = mapper.readValue(row.getReportJson(), Map.class);
        Map context = (Map) report.get("generationContext");
        assertNotNull(context);
        assertEquals(data.get("medical_interpretation_review"), context.get("medical_interpretation_review"));
        assertEquals(data.get("response"), report.get("motherDraft"));
        assertEquals(com.health.util.ContentHash.sha256((String)data.get("response")), report.get("motherDraftSha256"));
        assertEquals(data.get("claim_ledger"), context.get("claim_ledger"));
        assertEquals("run-fixture", context.get("checkpoint_id"));
        assertFalse(context.containsKey("output_file"));
        assertEquals(Integer.valueOf(0), row.getBaseArticleRevision());
        assertEquals(com.health.util.ContentHash.of(original), row.getBaseArticleHash());
        verify(articles, never()).save(any());
    }

    // ---------- docs/215：发起前登记 + 超时恢复 ----------

    @Test void intentIsPersistedBeforeModelCall() {
        baseline();
        when(candidates.save(any())).thenAnswer(call -> call.getArgument(0));
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74)))
                .thenReturn(payload());
        service.generate(74, null);
        InOrder order = inOrder(artifacts, ai);
        order.verify(artifacts).begin(anyString(), any(Article.class), any(), anyList());
        order.verify(ai).generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74));
    }

    @Test void readTimeoutKeepsIntentForBackgroundRecovery() {
        baseline();
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74)))
                .thenThrow(new BusinessException(HttpStatus.GATEWAY_TIMEOUT,
                        ErrorCode.GENERATION_TIMEOUT, "read timeout"));
        assertThrows(BusinessException.class, () -> service.generate(74, null));
        verify(artifacts).begin(anyString(), any(Article.class), any(), anyList());
        // 结果未知：不能落终态，否则任务会被当成"没执行"而丢失
        verify(artifacts, never()).markGenerationTerminal(anyString(), anyString(), anyString());
        verifyNoInteractions(candidates);
    }

    @Test void definiteAiFailureIsMarkedTerminal() {
        baseline();
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74)))
                .thenThrow(new BusinessException(HttpStatus.BAD_GATEWAY,
                        ErrorCode.GENERATION_FAILED, "model failed"));
        assertThrows(BusinessException.class, () -> service.generate(74, null));
        verify(artifacts).markGenerationTerminal(anyString(),
                eq(ArticleGenerationArtifactService.STATUS_GENERATION_FAILED), contains("model failed"));
    }

    @Test void generatingIntentReplaysWithSameGenerationId() {
        baseline();
        when(candidates.save(any())).thenAnswer(call -> call.getArgument(0));
        ArticleGenerationArtifact intent = new ArticleGenerationArtifact();
        intent.setGenerationId("gen-retry");
        intent.setArticleId(74);
        intent.setBaseArticleRevision(0);
        intent.setStatus(ArticleGenerationArtifactService.STATUS_GENERATING);
        when(artifacts.find("gen-retry")).thenReturn(intent);
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), eq("gen-retry"), eq(74)))
                .thenReturn(payload());
        service.generate(74, null, "gen-retry");
        verify(ai).generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), eq("gen-retry"), eq(74));
        verify(artifacts).savePayload(eq("gen-retry"), any(Article.class), any(), anyList(), anyMap());
        verify(artifacts, never()).begin(anyString(), any(Article.class), any(), anyList());
    }

    private ArticleGenerationArtifact terminalArtifact(String id, String status, String lastError) {
        ArticleGenerationArtifact artifact = new ArticleGenerationArtifact();
        artifact.setGenerationId(id);
        artifact.setArticleId(74);
        artifact.setBaseArticleRevision(0);
        artifact.setStatus(status);
        artifact.setLastError(lastError);
        when(artifacts.find(id)).thenReturn(artifact);
        return artifact;
    }

    @Test void audienceRejectionRemainsTerminalAfterReloadWithoutAnAiTask() {
        baseline();
        terminalArtifact("gen-denied", ArticleGenerationArtifactService.STATUS_GENERATION_FAILED,
                "ARTICLE_AUDIENCE_CONFLICT: upstream detail with private paths");

        Map<String, Object> status = service.generationStatus(74, "gen-denied");
        assertEquals("failed", status.get("status"));
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_CONFLICT, status.get("errorCode"));
        assertEquals(Boolean.FALSE, status.get("retryable"));
        assertFalse(String.valueOf(status.get("message")).contains("private paths"));
        BusinessException error = assertThrows(BusinessException.class,
                () -> service.generate(74, null, "gen-denied"));
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_CONFLICT, error.getErrorCode());
        assertEquals(409, error.getRawStatusCode());
        verify(artifacts, never()).loadPayload(any());
        verifyNoInteractions(ai, candidates);
    }

    @Test void cancelledIntentDoesNotReadPayloadOrCallAiAgain() {
        baseline();
        terminalArtifact("gen-cancelled", ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED, "用户取消");

        assertEquals("cancelled", service.generationStatus(74, "gen-cancelled").get("status"));
        assertEquals("cancelled", service.cancelGeneration(74, "gen-cancelled").get("status"));
        BusinessException error = assertThrows(BusinessException.class,
                () -> service.generate(74, null, "gen-cancelled"));
        assertEquals(ErrorCode.GENERATION_CANCELLED, error.getErrorCode());
        verify(artifacts, never()).loadPayload(any());
        verifyNoInteractions(ai, candidates);
    }

    @Test void priorTerminalStatusDoesNotBypassArticleOrInputChecks() {
        Article original = baseline();
        ArticleGenerationArtifact artifact = terminalArtifact("gen-failed",
                ArticleGenerationArtifactService.STATUS_GENERATION_FAILED, "legacy diagnostic");
        assertEquals(ErrorCode.GENERATION_FAILED, service.generationStatus(74, "gen-failed").get("errorCode"));
        assertEquals(ErrorCode.GENERATION_CONFLICT, assertThrows(BusinessException.class,
                () -> service.generationStatus(75, "gen-failed")).getErrorCode());

        artifact.setRequestHash("a-different-request");
        assertEquals(ErrorCode.GENERATION_CONFLICT, assertThrows(BusinessException.class,
                () -> service.generate(74, null, "gen-failed")).getErrorCode());

        original.setContentRevision(2);
        assertEquals(ErrorCode.ARTICLE_CHANGED, assertThrows(BusinessException.class,
                () -> service.generate(74, null, "gen-failed")).getErrorCode());
        verify(artifacts, never()).loadPayload(any());
        verifyNoInteractions(ai, candidates);
    }
}
