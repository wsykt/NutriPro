package com.health.controller;

import com.health.config.RestClientConfig;
import com.health.dto.ApiResponse;
import com.health.entity.User;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.not;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.content;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

/**
 * P1 记忆候选代理：归属只认登录态，AI 的 4xx 原样保留。
 *
 * <p>锁三件事：① 列表查询只用登录 user_id；② 确认/拒绝覆盖请求体自报的
 * user_id；③ 跨账号与不存在同为 404（{@code CANDIDATE_NOT_FOUND}），
 * 不被折成 502，前端才能做一致判定。
 */
@DisplayName("记忆候选代理：登录态归属与 404 同构")
class AiContextControllerMemoryCandidateTest {

    private static final String BASE_URL = "http://localhost:8012/api/v1";

    private AiContextController controller;
    private MockRestServiceServer server;
    private Authentication auth;

    @BeforeEach
    void setUp() {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn(BASE_URL);
        RestTemplate template = new RestTemplate();
        server = MockRestServiceServer.bindTo(template).build();
        controller = new AiContextController(template, config);
        User user = new User();
        user.setUserId(8);
        auth = new UsernamePasswordAuthenticationToken(user, null, Collections.emptyList());
    }

    @Test
    @DisplayName("候选列表只用登录态 user_id")
    void listUsesLoginUser() {
        server.expect(requestTo(BASE_URL + "/memory/candidates?user_id=8&status=pending"))
                .andExpect(method(HttpMethod.GET))
                .andRespond(withSuccess("{\"success\":true,\"data\":{\"count\":0,"
                        + "\"candidates\":[]}}", MediaType.APPLICATION_JSON));

        ResponseEntity<ApiResponse<Object>> resp = controller.memoryCandidates(auth, "pending");

        assertEquals(200, resp.getStatusCodeValue());
        server.verify();
    }

    @Test
    @DisplayName("确认覆盖请求体 user_id，编辑字段照常透传")
    void confirmOverridesBodyUserId() {
        server.expect(requestTo(BASE_URL + "/memory/candidates/c1/confirm"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(content().string(containsString("\"user_id\":\"8\"")))
                .andExpect(content().string(containsString("对坚果过敏")))
                .andExpect(content().string(not(containsString("999"))))
                .andRespond(withSuccess("{\"success\":true,\"data\":{\"idempotent\":false}}",
                        MediaType.APPLICATION_JSON));

        Map<String, Object> body = new HashMap<>();
        body.put("user_id", 999);
        body.put("content", "对坚果过敏");
        body.put("kind", "constraint");

        ResponseEntity<ApiResponse<Object>> resp =
                controller.memoryCandidateConfirm(auth, "c1", body);

        assertEquals(200, resp.getStatusCodeValue());
        server.verify();
    }

    @Test
    @DisplayName("跨账号/不存在同为 404，且 detail 透到 errorCode")
    void crossAccount404IsPreserved() {
        server.expect(requestTo(BASE_URL + "/memory/candidates/c1/confirm"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.NOT_FOUND)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":404,"
                                + "\"message\":\"候选不存在\","
                                + "\"detail\":\"CANDIDATE_NOT_FOUND\"}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.memoryCandidateConfirm(auth, "c1", new HashMap<>());

        assertEquals(404, resp.getStatusCodeValue());
        assertEquals("CANDIDATE_NOT_FOUND", resp.getBody().getErrorCode());
        server.verify();
    }

    @Test
    @DisplayName("拒绝同样覆盖 user_id，并保留 AI 的 409")
    void rejectOverridesUserAndPreservesConflict() {
        server.expect(requestTo(BASE_URL + "/memory/candidates/c1/reject"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(content().string(containsString("\"user_id\":\"8\"")))
                .andRespond(withStatus(HttpStatus.CONFLICT)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":409,"
                                + "\"message\":\"候选已确认，不能再拒绝\","
                                + "\"detail\":\"CANDIDATE_ALREADY_CONFIRMED\"}"));

        Map<String, Object> body = new HashMap<>();
        body.put("user_id", 999);
        body.put("reason", "用户忽略");

        ResponseEntity<ApiResponse<Object>> resp =
                controller.memoryCandidateReject(auth, "c1", body);

        assertEquals(409, resp.getStatusCodeValue());
        assertEquals("CANDIDATE_ALREADY_CONFIRMED", resp.getBody().getErrorCode());
        assertTrue(resp.getBody().getMessage().contains("不能再拒绝"));
        server.verify();
    }

    @Test
    @DisplayName("更正失败保留 404 与机器码，不折成 502")
    void updatePreservesNotFound() {
        server.expect(requestTo(BASE_URL + "/memory/m1"))
                .andExpect(method(HttpMethod.PATCH))
                .andExpect(content().string(containsString("\"user_id\":\"8\"")))
                .andRespond(withStatus(HttpStatus.NOT_FOUND)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":404,"
                                + "\"message\":\"记忆不存在、归属不符或内容重复\","
                                + "\"detail\":\"NOT_FOUND_OR_DUPLICATE\"}"));

        Map<String, Object> body = new HashMap<>();
        body.put("content", "不吃葱花");

        ResponseEntity<ApiResponse<Object>> resp =
                controller.memoryUpdate(auth, "m1", body);

        assertEquals(404, resp.getStatusCodeValue());
        assertEquals("NOT_FOUND_OR_DUPLICATE", resp.getBody().getErrorCode());
        server.verify();
    }

    @Test
    @DisplayName("撤回已退休记忆保留 404，前端可区分幂等状态")
    void retirePreservesNotFound() {
        server.expect(requestTo(BASE_URL + "/memory/m1/retire"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.NOT_FOUND)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":404,"
                                + "\"message\":\"记忆不存在或已退休\","
                                + "\"detail\":\"NOT_FOUND\"}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.memoryRetire(auth, "m1");

        assertEquals(404, resp.getStatusCodeValue());
        assertEquals("NOT_FOUND", resp.getBody().getErrorCode());
        server.verify();
    }
}
