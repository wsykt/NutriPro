package com.health.service;

import com.health.config.AiInternalClient;
import com.health.config.RestClientConfig;
import com.health.config.TracePropagationInterceptor;
import com.health.repository.*;
import com.health.util.CircuitBreaker;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/**
 * SSE done 事件剥离逻辑（C3）：双向契约测试。
 *
 * 契约一（剥除）：管理员端元数据（耗时明细/路由/模式/token 等）不得出现在
 * 用户可见的 done 事件里 —— 这些信息既无用又有信息泄露风险。
 *
 * 契约二（透传）：**未知字段必须原样透传**。剥离是黑名单实现，
 * 任务卡（task_card）、快照（snapshot）、视觉信息（vision）都靠这条通路
 * 到达前端。若哪天被改成白名单，这些字段会被静默吞掉，而编译与运行都不报错
 * —— 唯一能抓住它的就是这个测试。
 */
@DisplayName("SSE done 元数据剥离（双向契约）")
class AiConsultStreamMetaTest {

    @Mock private UserRepository userRepository;
    @Mock private AiConversationRecordRepository recordRepository;
    @Mock private AiChatContextBuilder contextBuilder;

    private AiConsultService service;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        CircuitBreaker circuitBreaker = new CircuitBreaker();
        AiInternalClient internalClient = new AiInternalClient();
        AiChatClientService aiChatClient = new AiChatClientService(
            circuitBreaker, new RestClientConfig(new TracePropagationInterceptor(internalClient)));
        service = new AiConsultService(circuitBreaker, userRepository, recordRepository,
                                       contextBuilder, aiChatClient);
    }

    @Test
    @DisplayName("管理员元数据必须被剥除")
    void shouldStripAdminMeta() throws Exception {
        Map<String, Object> payload = new HashMap<>();
        payload.put("conversation_id", "c1");
        payload.put("response", "您好");
        payload.put("timing_breakdown", "{\"retrieval_ms\":12}");
        payload.put("elapsed_seconds", 3.2);
        payload.put("route", "C_direct");
        payload.put("mode", "high_performance");
        payload.put("provider", "deepseek");
        payload.put("retrieve_info", "[]");
        payload.put("validation", "{}");
        payload.put("_meta", "{}");
        payload.put("tokens", 1200);

        String out = service.stripStreamAdminMeta(new ObjectMapper().writeValueAsString(payload));

        for (String key : new String[]{"timing_breakdown", "elapsed_seconds", "route",
                                       "mode", "provider", "retrieve_info", "validation",
                                       "_meta", "tokens"}) {
            assertFalse(out.contains("\"" + key + "\""), "管理字段应被剥除: " + key);
        }
        assertTrue(out.contains("\"response\""), "业务字段必须保留");
    }

    @Test
    @DisplayName("retrieve_info 降级为 citations（依据可见，原始检索明细不外泄）")
    void shouldConvertRetrieveInfoToCitations() throws Exception {
        Map<String, Object> payload = new HashMap<>();
        payload.put("response", "ok");
        List<Map<String, Object>> ri = new ArrayList<>();
        Map<String, Object> hit = new HashMap<>();
        hit.put("content", "每日食盐摄入应少于 5 克，高血压人群更应严格限盐。");
        hit.put("similarity", 0.8123);
        hit.put("source", "中国居民膳食指南2022.pdf");
        hit.put("category", "高血压");
        ri.add(hit);
        payload.put("retrieve_info", ri);

        String out = service.stripStreamAdminMeta(new ObjectMapper().writeValueAsString(payload));

        assertFalse(out.contains("\"retrieve_info\""), "原始检索明细必须剥除（含内部字段）");
        assertTrue(out.contains("\"citations\""), "依据必须降级透出，否则前端依据面板永远为空");
        assertTrue(out.contains("中国居民膳食指南2022.pdf"), "来源要能看见");
        assertTrue(out.contains("0.8123"), "相似度要保留，便于判断可信度");
    }

    @Test
    @DisplayName("未知字段必须透传（任务卡/快照/视觉）")
    void shouldPassThroughUnknownFields() throws Exception {
        Map<String, Object> payload = new HashMap<>();
        payload.put("response", "ok");
        payload.put("task_card", "{\"task_type\":\"diet\"}");
        payload.put("snapshot", "{\"kcal\":1800}");
        payload.put("vision", "{\"used\":true}");

        String out = service.stripStreamAdminMeta(new ObjectMapper().writeValueAsString(payload));

        assertTrue(out.contains("\"task_card\""), "task_card 必须透传（前端任务卡全靠它）");
        assertTrue(out.contains("\"snapshot\""));
        assertTrue(out.contains("\"vision\""));
    }

    @Test
    @DisplayName("非 JSON / 空值原样返回，绝不抛异常")
    void shouldReturnAsIsOnNonJson() {
        assertEquals("", service.stripStreamAdminMeta(""));
        assertNull(service.stripStreamAdminMeta(null));
        assertEquals("not-json", service.stripStreamAdminMeta("not-json"));
    }
}
