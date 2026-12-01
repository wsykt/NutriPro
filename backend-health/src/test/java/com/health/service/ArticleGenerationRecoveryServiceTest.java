package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.TraceIdFilter;
import com.health.entity.ArticleGenerationArtifact;
import com.health.repository.ArticleGenerationArtifactRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.MDC;
import org.springframework.http.HttpStatus;

import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.Mockito.*;

/**
 * 长任务补偿（docs/215 缺口 1）。
 *
 * 原则：只补偿"未知"，不改写"确定"；AI 说 running 就等，说 succeeded 才回放。
 */
class ArticleGenerationRecoveryServiceTest {

    final ArticleGenerationArtifactRepository artifacts = mock(ArticleGenerationArtifactRepository.class);
    final ArticleGenerationArtifactService artifactService = mock(ArticleGenerationArtifactService.class);
    final ArticleCandidateGenerationService generator = mock(ArticleCandidateGenerationService.class);
    final AiChatClientService ai = mock(AiChatClientService.class);
    final ArticleGenerationRecoveryService service = new ArticleGenerationRecoveryService(
            artifacts, artifactService, generator, ai, new ObjectMapper(), true, 600);

    @AfterEach
    void clearMdc() {
        MDC.clear();
    }

    private ArticleGenerationArtifact generating() {
        ArticleGenerationArtifact artifact = new ArticleGenerationArtifact();
        artifact.setGenerationId("gen-1");
        artifact.setArticleId(74);
        artifact.setFoodIdsJson("[1]");
        artifact.setStatus(ArticleGenerationArtifactService.STATUS_GENERATING);
        artifact.setUpdatedAt(1000L);
        return artifact;
    }

    private Map<String, Object> status(String value) {
        Map<String, Object> map = new HashMap<>();
        map.put("status", value);
        return map;
    }

    @Test void succeededReplaysWithSameGenerationId() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("succeeded"));

        assertEquals(ArticleGenerationRecoveryService.Outcome.RECOVERED, service.recoverOne(generating()));

        verify(generator).generate(74, Arrays.asList(1), "gen-1");
        verify(artifactService, never()).markGenerationTerminal(anyString(), anyString(), anyString());
    }

    @Test void runningIsLeftForNextRound() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("running"));

        assertEquals(ArticleGenerationRecoveryService.Outcome.SKIPPED, service.recoverOne(generating()));

        verifyNoInteractions(generator);
        verify(artifactService, never()).markGenerationTerminal(anyString(), anyString(), anyString());
    }

    @Test void cancelledMarksTerminalWithoutReplay() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("cancelled"));

        assertEquals(ArticleGenerationRecoveryService.Outcome.FAILED, service.recoverOne(generating()));

        verify(artifactService).markGenerationTerminal(eq("gen-1"),
                eq(ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED), anyString());
        verifyNoInteractions(generator);
    }

    @Test void lostClaimIsSkipped() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(0);

        assertEquals(ArticleGenerationRecoveryService.Outcome.SKIPPED, service.recoverOne(generating()));

        verifyNoInteractions(ai, generator, artifactService);
    }

    @Test void aiNeverReceivedTheRequestMarksFailed() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenThrow(new BusinessException(
                HttpStatus.NOT_FOUND, ErrorCode.GENERATION_NOT_FOUND, "no such task"));

        assertEquals(ArticleGenerationRecoveryService.Outcome.FAILED, service.recoverOne(generating()));

        verify(artifactService).markGenerationTerminal(eq("gen-1"),
                eq(ArticleGenerationArtifactService.STATUS_GENERATION_FAILED), contains("无此任务"));
    }

    @Test void articleChangedDuringReplayStopsRetrying() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("succeeded"));
        when(generator.generate(eq(74), anyList(), eq("gen-1"))).thenThrow(new BusinessException(
                HttpStatus.CONFLICT, ErrorCode.ARTICLE_CHANGED, "原稿已变更"));

        assertEquals(ArticleGenerationRecoveryService.Outcome.FAILED, service.recoverOne(generating()));

        verify(artifactService).markGenerationTerminal(eq("gen-1"),
                eq(ArticleGenerationArtifactService.STATUS_GENERATION_FAILED), contains("ARTICLE_CHANGED"));
    }

    @Test void unparsableFoodIdsFallBackToEmptyList() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("succeeded"));
        ArticleGenerationArtifact artifact = generating();
        artifact.setFoodIdsJson("not-json");

        service.recoverOne(artifact);

        verify(generator).generate(74, Collections.emptyList(), "gen-1");
    }

    @Test void replayUsesOriginalTraceIdAndRestoresMdc() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("succeeded"));
        ArticleGenerationArtifact artifact = generating();
        artifact.setTraceId("trace-r04");
        final String[] seen = new String[1];
        when(generator.generate(eq(74), anyList(), eq("gen-1"))).thenAnswer(invocation -> {
            seen[0] = MDC.get(TraceIdFilter.TRACE_ID_MDC);
            return null;
        });

        assertEquals(ArticleGenerationRecoveryService.Outcome.RECOVERED, service.recoverOne(artifact));

        assertEquals("trace-r04", seen[0]);
        assertNull(MDC.get(TraceIdFilter.TRACE_ID_MDC));
    }

    @Test void replayKeepsOuterTraceIdWhenArtifactHasNone() {
        when(artifacts.claimForRecovery(anyString(), anyString(), anyLong(), anyLong())).thenReturn(1);
        when(ai.fetchGenerationTaskStatus("gen-1", 74)).thenReturn(status("succeeded"));
        MDC.put(TraceIdFilter.TRACE_ID_MDC, "outer-trace");

        assertEquals(ArticleGenerationRecoveryService.Outcome.RECOVERED, service.recoverOne(generating()));

        assertEquals("outer-trace", MDC.get(TraceIdFilter.TRACE_ID_MDC));
    }
}
