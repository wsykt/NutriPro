package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.TraceIdFilter;
import com.health.entity.Article;
import com.health.entity.ArticleGenerationArtifact;
import com.health.repository.ArticleGenerationArtifactRepository;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.MDC;

import java.util.Collections;
import java.util.HashMap;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 生成产物的 trace 归属（docs/215 恢复补口，R04）。
 *
 * <p>补偿线程没有请求 MDC：首次调用时的 traceId 必须先落到产物行上，
 * 否则事后回放无法与 Python 侧的同一任务串起来。</p>
 */
class ArticleGenerationArtifactServiceTest {

    final ArticleGenerationArtifactRepository artifacts =
            mock(ArticleGenerationArtifactRepository.class);
    final ArticleGenerationArtifactService service =
            new ArticleGenerationArtifactService(artifacts, new ObjectMapper());

    @AfterEach
    void clearMdc() {
        MDC.clear();
    }

    private Article baseline() {
        Article article = new Article();
        article.setId(74);
        article.setContentRevision(3);
        return article;
    }

    @Test void beginStoresTraceIdFromMdc() {
        MDC.put(TraceIdFilter.TRACE_ID_MDC, "trace-begin");
        when(artifacts.findByGenerationId("gen-1")).thenReturn(Optional.empty());
        when(artifacts.save(any(ArticleGenerationArtifact.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));

        ArticleGenerationArtifact row = service.begin("gen-1", baseline(), "hash",
                Collections.singletonList(1));

        assertEquals("trace-begin", row.getTraceId());
    }

    @Test void beginWithoutMdcLeavesTraceNull() {
        when(artifacts.findByGenerationId("gen-1")).thenReturn(Optional.empty());
        when(artifacts.save(any(ArticleGenerationArtifact.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));

        ArticleGenerationArtifact row = service.begin("gen-1", baseline(), "hash",
                Collections.singletonList(1));

        assertNull(row.getTraceId());
    }

    @Test void savePayloadBackfillsTraceWhenRowHasNone() {
        ArticleGenerationArtifact existing = new ArticleGenerationArtifact();
        existing.setGenerationId("gen-1");
        existing.setCreatedAt(1L);
        when(artifacts.findByGenerationId("gen-1")).thenReturn(Optional.of(existing));
        when(artifacts.save(any(ArticleGenerationArtifact.class)))
                .thenAnswer(invocation -> invocation.getArgument(0));
        MDC.put(TraceIdFilter.TRACE_ID_MDC, "trace-payload");

        ArticleGenerationArtifact saved = service.savePayload("gen-1", baseline(), "hash",
                Collections.singletonList(1), new HashMap<String, Object>());

        assertEquals("trace-payload", saved.getTraceId());
    }
}
