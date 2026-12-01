package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.RestClientConfig;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withException;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

/**
 * 团队任务出站客户端：断言签名、状态码透传与不可用降级。
 */
@DisplayName("团队任务客户端：签名断言与上游状态透传")
class TeamTaskClientTest {

    private static final String BASE_URL = "http://localhost:8002/api/v1";

    private TeamTaskClient client;
    private MockRestServiceServer server;

    @BeforeEach
    void setUp() {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn(BASE_URL);
        RestTemplate template = new RestTemplate();
        server = MockRestServiceServer.bindTo(template).build();
        client = new TeamTaskClient(template, config, new TeamActorAssertion("test-secret"));
    }

    @Test
    @DisplayName("POST 带非空 X-Actor-Assertion，body 不含 actor_id")
    void submitSignsActorAndDoesNotLeakActorIntoBody() throws Exception {
        final String[] assertion = new String[1];

        server.expect(requestTo(BASE_URL + "/team/tasks"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(request -> assertion[0] =
                        request.getHeaders().getFirst("X-Actor-Assertion"))
                .andExpect(header("Content-Type", "application/json"))
                .andExpect(jsonPath("$.subject_id").value(202))
                .andExpect(jsonPath("$.actor_id").doesNotExist())
                .andExpect(jsonPath("$.actorId").doesNotExist())
                .andRespond(withSuccess(
                        "{\"code\":200,\"data\":{\"task_id\":\"t1\",\"status\":\"succeeded\"}}",
                        MediaType.APPLICATION_JSON));

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("subject_id", 202);
        body.put("task_type", "team_chain_v1");
        body.put("payload", new LinkedHashMap<String, Object>());

        TeamTaskClient.UpstreamResponse response = client.submit(101, 202, body);

        server.verify();
        assertEquals(200, response.getStatus());
        assertEquals("t1", asMap(response.getBody().get("data")).get("task_id"));

        assertNotNull(assertion[0], "出站请求必须携带签名断言");
        String[] parts = assertion[0].split("\\.");
        assertEquals(2, parts.length, "断言应为 payload.signature 两段");
        Map<String, Object> payload = new ObjectMapper().readValue(
                new String(Base64.getUrlDecoder().decode(parts[0]), StandardCharsets.UTF_8),
                Map.class);
        assertEquals(101, ((Number) payload.get("actor_id")).intValue());
        assertEquals(202, ((Number) payload.get("subject_id")).intValue());
        assertFalse(assertion[0].isEmpty());
    }

    @Test
    @DisplayName("GET 同样带断言，404 原样带回")
    void statusCarriesAssertionAndPassesThrough404() throws Exception {
        final String[] assertion = new String[1];

        server.expect(requestTo(BASE_URL + "/team/tasks/task-abc"))
                .andExpect(method(HttpMethod.GET))
                .andExpect(request -> assertion[0] =
                        request.getHeaders().getFirst("X-Actor-Assertion"))
                .andRespond(withStatus(HttpStatus.NOT_FOUND)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":404,\"detail\":\"TASK_NOT_FOUND\"}"));

        TeamTaskClient.UpstreamResponse response = client.status(101, 101, "task-abc");

        server.verify();
        assertNotNull(assertion[0]);
        assertEquals(2, assertion[0].split("\\.").length);
        assertEquals(404, response.getStatus());
        assertEquals("TASK_NOT_FOUND", response.getBody().get("detail"));
    }

    @Test
    @DisplayName("上游 403 原样带回状态与响应体")
    void upstream403IsPassedThrough() {
        server.expect(requestTo(BASE_URL + "/team/tasks"))
                .andRespond(withStatus(HttpStatus.FORBIDDEN)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":403,\"detail\":\"RELATION_PENDING\"}"));

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("subject_id", 202);
        TeamTaskClient.UpstreamResponse response = client.submit(101, 202, body);

        server.verify();
        assertEquals(403, response.getStatus());
        assertEquals("RELATION_PENDING", response.getBody().get("detail"));
    }

    @Test
    @DisplayName("内部令牌未配置：签发断言失败也降级为 503，不抛 500")
    void unconfiguredSecretFailsClosed() {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn(BASE_URL);
        TeamTaskClient noSecret = new TeamTaskClient(
                new RestTemplate(), config, new TeamActorAssertion(""));

        TeamTaskClient.UpstreamResponse response =
                noSecret.submit(101, 101, new LinkedHashMap<String, Object>());

        assertEquals(503, response.getStatus());
        assertEquals(false, response.getBody().get("success"));
        assertEquals("AI_SERVICE_UNAVAILABLE", response.getBody().get("detail"));
    }

    @Test
    @DisplayName("连接异常：503 + AI_SERVICE_UNAVAILABLE")
    void connectionFailureIsUnavailable() {
        server.expect(requestTo(BASE_URL + "/team/tasks"))
                .andRespond(withException(new IOException("connection refused")));

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("subject_id", 101);
        TeamTaskClient.UpstreamResponse response = client.submit(101, 101, body);

        server.verify();
        assertEquals(503, response.getStatus());
        assertEquals(false, response.getBody().get("success"));
        assertEquals("AI_SERVICE_UNAVAILABLE", response.getBody().get("detail"));
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asMap(Object value) {
        return (Map<String, Object>) value;
    }
}
