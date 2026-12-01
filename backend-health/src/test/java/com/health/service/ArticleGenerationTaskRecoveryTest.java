package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.RestClientConfig;
import com.health.entity.ArticleGenerationArtifact;
import com.health.repository.ArticleRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.CircuitBreaker;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.client.ExpectedCount;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.*;
import static org.springframework.test.web.client.response.MockRestResponseCreators.*;

/**
 * 长任务的跨服务契约（docs/215）：
 * task_id 必须透传；AI 侧 409/503/504 要映射成不同 errorCode；
 * 状态查询失败不能假装"没这个任务"；已保存候选的任务不能取消。
 */
class ArticleGenerationTaskRecoveryTest {

    private AiChatClientService clientWith(MockRestServiceServer[] holder, RestTemplate[] templates) {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn("http://localhost:8002/api/v1");
        AiChatClientService client = new AiChatClientService(new CircuitBreaker(), config);
        RestTemplate longTemplate = new RestTemplate();
        RestTemplate fastTemplate = new RestTemplate();
        ReflectionTestUtils.setField(client, "restTemplateLong", longTemplate);
        ReflectionTestUtils.setField(client, "restTemplateFast", fastTemplate);
        holder[0] = MockRestServiceServer.bindTo(longTemplate).build();
        holder[1] = MockRestServiceServer.bindTo(fastTemplate).build();
        templates[0] = longTemplate;
        templates[1] = fastTemplate;
        return client;
    }

    @Test
    void generationIdIsSentAsTaskId() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andExpect(header("X-Article-Id", "74"))
                .andExpect(content().json("{\"topic\":\"蛋白质\",\"target_crowd\":\"健身\",\"task_id\":\"gen-1\"}"))
                .andRespond(withSuccess("{\"code\":200,\"data\":{\"response\":\"母稿\"},\"task_status\":\"succeeded\"}",
                        MediaType.APPLICATION_JSON));
        Map<String, Object> data = client.generateArticleMotherDraftPayload(
                "蛋白质", "健身", null, null, "gen-1", 74);
        assertEquals("母稿", data.get("response"));
        assertEquals("succeeded", data.get("taskStatus"));
        servers[0].verify();
    }

    @Test
    void concurrentDuplicateMapsToGenerationInProgress() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.CONFLICT).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"detail\":\"TASK_ALREADY_RUNNING\","
                                + "\"message\":\"running\",\"task_id\":\"gen-1\",\"status\":\"running\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("蛋白质", "健身", null, null, "gen-1"));
        assertEquals(ErrorCode.GENERATION_IN_PROGRESS, e.getErrorCode());
        assertEquals("gen-1", e.getGenerationId());
        assertEquals(409, e.getRawStatusCode());
    }

    @Test
    void queueTimeoutAndExecutionTimeoutAreDifferentCodes() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.SERVICE_UNAVAILABLE).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"QUEUE_TIMEOUT\",\"message\":\"queue full\"}"));
        BusinessException queue = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("蛋白质", "健身", null, null, "gen-q"));
        assertEquals(ErrorCode.AI_QUEUE_TIMEOUT, queue.getErrorCode());

        MockRestServiceServer[] servers2 = new MockRestServiceServer[2];
        RestTemplate[] templates2 = new RestTemplate[2];
        AiChatClientService client2 = clientWith(servers2, templates2);
        servers2[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.GATEWAY_TIMEOUT).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"EXECUTION_TIMEOUT\",\"message\":\"too slow\"}"));
        BusinessException exec = assertThrows(BusinessException.class,
                () -> client2.generateArticleMotherDraftPayload("蛋白质", "健身", null, null, "gen-t"));
        assertEquals(ErrorCode.GENERATION_TIMEOUT, exec.getErrorCode());
    }

    @Test
    void cancelledMapsToCancelledNotSuccess() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.CONFLICT).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"CANCELLED\",\"message\":\"cancelled\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("蛋白质", "健身", null, null, "gen-c"));
        assertEquals(ErrorCode.GENERATION_CANCELLED, e.getErrorCode());
    }

    @Test
    void statusQueryReturnsAiStateAndDistinguishesMissingTask() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[1].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft/tasks/gen-9"))
                .andExpect(header("X-Article-Id", "74"))
                .andRespond(withSuccess("{\"code\":200,\"data\":{\"task_id\":\"gen-9\","
                        + "\"status\":\"interrupted\",\"action\":\"RETRY_SAME_TASK\","
                        + "\"retryable\":true}}", MediaType.APPLICATION_JSON));
        Map<String, Object> view = client.fetchGenerationTaskStatus("gen-9", 74);
        assertEquals("interrupted", view.get("status"));
        assertEquals("RETRY_SAME_TASK", view.get("action"));

        MockRestServiceServer[] servers2 = new MockRestServiceServer[2];
        RestTemplate[] templates2 = new RestTemplate[2];
        AiChatClientService client2 = clientWith(servers2, templates2);
        servers2[1].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft/tasks/gen-x"))
                .andExpect(header("X-Article-Id", "74"))
                .andRespond(withStatus(HttpStatus.NOT_FOUND).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"TASK_NOT_FOUND\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client2.fetchGenerationTaskStatus("gen-x", 74));
        assertEquals(ErrorCode.GENERATION_NOT_FOUND, e.getErrorCode());
    }

    @Test
    void cancelRefusesWhenCandidateAlreadySaved() {
        ArticleRepository articles = mock(ArticleRepository.class);
        FoodRepository foods = mock(FoodRepository.class);
        AiChatClientService ai = mock(AiChatClientService.class);
        ArticleCandidateService candidates = mock(ArticleCandidateService.class);
        ArticleGenerationArtifactService artifacts = mock(ArticleGenerationArtifactService.class);
        ArticleCandidateGenerationService service = new ArticleCandidateGenerationService(
                articles, foods, ai, candidates, artifacts, new ObjectMapper());

        ArticleGenerationArtifact artifact = new ArticleGenerationArtifact();
        artifact.setGenerationId("gen-done");
        artifact.setArticleId(74);
        artifact.setStatus(ArticleGenerationArtifactService.STATUS_CANDIDATE_SAVED);
        when(artifacts.find("gen-done")).thenReturn(artifact);

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.cancelGeneration(74, "gen-done"));
        assertEquals(ErrorCode.GENERATION_ALREADY_COMPLETED, e.getErrorCode());
        verifyNoInteractions(ai);
    }

    @Test
    void successfulCancelMarksGeneratingIntentTerminal() {
        ArticleRepository articles = mock(ArticleRepository.class);
        FoodRepository foods = mock(FoodRepository.class);
        AiChatClientService ai = mock(AiChatClientService.class);
        ArticleCandidateService candidates = mock(ArticleCandidateService.class);
        ArticleGenerationArtifactService artifacts = mock(ArticleGenerationArtifactService.class);
        ArticleCandidateGenerationService service = new ArticleCandidateGenerationService(
                articles, foods, ai, candidates, artifacts, new ObjectMapper());

        ArticleGenerationArtifact artifact = new ArticleGenerationArtifact();
        artifact.setGenerationId("gen-cancel");
        artifact.setArticleId(74);
        artifact.setStatus(ArticleGenerationArtifactService.STATUS_GENERATING);
        when(artifacts.find("gen-cancel")).thenReturn(artifact);
        Map<String, Object> cancelled = new HashMap<>();
        cancelled.put("status", "cancelled");
        when(ai.cancelGenerationTask("gen-cancel", 74)).thenReturn(cancelled);

        Map<String, Object> view = service.cancelGeneration(74, "gen-cancel");

        assertEquals("cancelled", view.get("status"));
        // 取消生效后必须立即落终态，避免补偿任务再把迟到结果拉回来
        verify(artifacts).markGenerationTerminal("gen-cancel",
                ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED, "用户取消");
    }

    @Test
    void statusKeepsLocalArtifactAndMarksUnknownWhenAiUnreachable() {
        ArticleRepository articles = mock(ArticleRepository.class);
        FoodRepository foods = mock(FoodRepository.class);
        AiChatClientService ai = mock(AiChatClientService.class);
        ArticleCandidateService candidates = mock(ArticleCandidateService.class);
        ArticleGenerationArtifactService artifacts = mock(ArticleGenerationArtifactService.class);
        ArticleCandidateGenerationService service = new ArticleCandidateGenerationService(
                articles, foods, ai, candidates, artifacts, new ObjectMapper());

        ArticleGenerationArtifact artifact = new ArticleGenerationArtifact();
        artifact.setGenerationId("gen-9");
        artifact.setArticleId(74);
        artifact.setStatus("payload_saved");
        when(artifacts.find("gen-9")).thenReturn(artifact);
        when(ai.fetchGenerationTaskStatus("gen-9", 74)).thenThrow(
                BusinessException.generationStatusUnknown("gen-9", "down"));

        Map<String, Object> view = service.generationStatus(74, "gen-9");
        assertEquals("unknown", view.get("status"));
        assertEquals("payload_saved", view.get("localArtifactStatus"));
        assertEquals(ErrorCode.GENERATION_STATUS_UNKNOWN, view.get("errorCode"));
        assertEquals("RESTORE_OBSERVABILITY", view.get("action"));
    }

    /**
     * 写作前人群门禁（docs/310、docs/312）：AI 侧在检索与模型调用之前拒绝，
     * Java 必须把"冲突"和"需要澄清"透成不同 errorCode —— 都压成 GENERATION_FAILED
     * 的话，前端只能显示"生成失败"，用户不知道该改人群还是补信息。
     */
    @Test
    void audienceConflictMapsToConflictCodeAnd409() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.CONFLICT).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"detail\":\"article_audience_conflict\","
                                + "\"message\":\"题目指向的人（孕妇）与文章声明的目标人群（普通成人）不一致\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("孕妇怎么安排三餐", "普通成人", null, null, "gen-a"));
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_CONFLICT, e.getErrorCode());
        assertEquals(409, e.getRawStatusCode());
        assertTrue(String.valueOf(e.getReason()).contains("孕妇"));
    }

    @Test
    void personaConflictUsesSameAudienceConflictCode() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.CONFLICT).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"article_persona_conflict\",\"message\":\"persona 越界\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("三餐怎么搭", "普通成人", null, null, "gen-p"));
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_CONFLICT, e.getErrorCode());
        assertEquals(409, e.getRawStatusCode());
    }

    @Test
    void audienceUnclearMapsToUnclearCodeAnd400() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.BAD_REQUEST).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"article_audience_multi_target\",\"message\":\"请说明以哪个人群为主\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("比较两类人群", "普通成人", null, null, "gen-u"));
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_UNCLEAR, e.getErrorCode());
        assertEquals(400, e.getRawStatusCode());
    }

    @Test
    void audienceNotDeclaredHasItsOwnCode() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.BAD_REQUEST).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"article_audience_not_declared\",\"message\":\"未声明文章目标人群\"}"));
        BusinessException e = assertThrows(BusinessException.class,
                () -> client.generateArticleMotherDraftPayload("三餐怎么搭", "", null, null, "gen-n"));
        // 与"需要澄清"分开：未声明人群是表单缺项，不是语义歧义
        assertEquals(ErrorCode.ARTICLE_AUDIENCE_NOT_DECLARED, e.getErrorCode());
        assertEquals(400, e.getRawStatusCode());
    }

    @Test
    void repeatedPersonaClarificationsKeepTheSharedCircuitClosed() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(ExpectedCount.times(3), requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.BAD_REQUEST).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"article_persona_unclear\",\"message\":\"请确认写作对象\"}"));
        servers[0].expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withSuccess("{\"data\":{\"response\":\"修正人群后的母稿\"}}", MediaType.APPLICATION_JSON));

        for (int attempt = 0; attempt < 3; attempt++) {
            BusinessException e = assertThrows(BusinessException.class, () ->
                    client.generateArticleMotherDraftPayload("三餐怎么搭", "普通成人", null, null, "gen-unclear"));
            assertEquals(ErrorCode.ARTICLE_AUDIENCE_UNCLEAR, e.getErrorCode());
            assertEquals(400, e.getRawStatusCode());
        }
        Map<String, Object> corrected = client.generateArticleMotherDraftPayload(
                "三餐怎么搭", "普通成人", null, null, "gen-corrected");
        assertEquals("修正人群后的母稿", corrected.get("response"));
        servers[0].verify();
    }

    @Test
    void aServerFailureWithAnAudienceDetailStillCountsTowardTheCircuitBreaker() {
        MockRestServiceServer[] servers = new MockRestServiceServer[2];
        RestTemplate[] templates = new RestTemplate[2];
        AiChatClientService client = clientWith(servers, templates);
        servers[0].expect(ExpectedCount.times(3), requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andRespond(withStatus(HttpStatus.SERVICE_UNAVAILABLE).contentType(MediaType.APPLICATION_JSON)
                        .body("{\"detail\":\"article_persona_unclear\",\"message\":\"上游不可用\"}"));

        for (int attempt = 0; attempt < 3; attempt++) {
            BusinessException e = assertThrows(BusinessException.class, () ->
                    client.generateArticleMotherDraftPayload("三餐怎么搭", "普通成人", null, null, "gen-down"));
            assertEquals(ErrorCode.GENERATION_FAILED, e.getErrorCode());
        }
        RuntimeException open = assertThrows(RuntimeException.class, () ->
                client.generateArticleMotherDraftPayload("三餐怎么搭", "普通成人", null, null, "gen-open"));
        assertTrue(open.getMessage().contains("熔断"));
        servers[0].verify();
    }
}
