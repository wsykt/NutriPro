package com.health.controller;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.databind.ObjectMapper;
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

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

/**
 * AI 错误体里的机器可读码必须透到 {@code ApiResponse.errorCode}（docs/345 S7 / docs/346）。
 *
 * <p>缺陷现场：{@code REMINDER_SCHEDULE_ENABLED=false} 时 AI 返回
 * {@code 403 + {"code":403,"message":"…","detail":"FEATURE_DISABLED"}}，
 * Java 只取了 {@code code/message}，前端拿不到 {@code FEATURE_DISABLED}，
 * 只能按文案猜。
 *
 * <p>锁三件事：① 有码就透传（字符串形态 + {@code detail.error_code} 对象形态）；
 * ② 没有码就留空（不编造、不把中文话术当码）；③ {@code code}/{@code message} 逐字不变。
 */
@DisplayName("AI 上下文转发：detail 机器码透传")
class AiContextControllerErrorCodeTest {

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
    @DisplayName("detail 是字符串码：透到 errorCode，code/message 逐字保留")
    void detailStringBecomesErrorCode() {
        server.expect(requestTo(BASE_URL + "/proactive/reminders"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.FORBIDDEN)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":403,"
                                + "\"message\":\"提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）\","
                                + "\"detail\":\"FEATURE_DISABLED\"}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.updateReminder(auth, saveBody());

        assertEquals(HttpStatus.FORBIDDEN.value(), resp.getStatusCodeValue());
        assertEquals(403, resp.getBody().getCode());
        assertEquals("提醒功能未启用（REMINDER_SCHEDULE_ENABLED=false）", resp.getBody().getMessage());
        assertEquals("FEATURE_DISABLED", resp.getBody().getErrorCode());
        server.verify();
    }

    @Test
    @DisplayName("detail 是对象且带 error_code：取它作为 errorCode")
    void detailObjectErrorCodeIsPassedThrough() {
        server.expect(requestTo(BASE_URL + "/proactive/reminders"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.BAD_REQUEST)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":400,\"message\":\"channel 非法\","
                                + "\"detail\":{\"error_code\":\"INVALID_CHANNEL\",\"hint\":\"看文档\"}}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.updateReminder(auth, saveBody());

        assertEquals(400, resp.getStatusCodeValue());
        assertEquals(400, resp.getBody().getCode());
        assertEquals("channel 非法", resp.getBody().getMessage());
        assertEquals("INVALID_CHANNEL", resp.getBody().getErrorCode());
    }

    @Test
    @DisplayName("detail 是对象但没有 error_code：不编造，留空")
    void detailObjectWithoutCodeLeavesErrorCodeEmpty() {
        server.expect(requestTo(BASE_URL + "/proactive/reminders"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.CONFLICT)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":409,\"message\":\"状态冲突\","
                                + "\"detail\":{\"hint\":\"没有码\"}}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.updateReminder(auth, saveBody());

        assertEquals(409, resp.getStatusCodeValue());
        assertEquals("状态冲突", resp.getBody().getMessage());
        assertNull(resp.getBody().getErrorCode());
    }

    @Test
    @DisplayName("AI 不返回 detail：errorCode 留空，且响应体与改前逐字相同")
    void missingDetailLeavesErrorCodeEmpty() throws Exception {
        server.expect(requestTo(BASE_URL + "/proactive/reminders"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.NOT_FOUND)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":404,\"message\":\"提醒不存在\"}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.updateReminder(auth, saveBody());

        assertEquals(404, resp.getStatusCodeValue());
        assertEquals(404, resp.getBody().getCode());
        assertEquals("提醒不存在", resp.getBody().getMessage());
        assertNull(resp.getBody().getErrorCode());

        // 线上 default-property-inclusion=non_null：留空时 errorCode 键根本不出现，
        // 即改前改后的响应体逐字一致（这里把线上序列化配置复刻出来断言）。
        ObjectMapper mapper = new ObjectMapper();
        mapper.setSerializationInclusion(JsonInclude.Include.NON_NULL);
        assertEquals("{\"code\":404,\"message\":\"提醒不存在\"}",
                mapper.writeValueAsString(resp.getBody()));
    }

    @Test
    @DisplayName("detail 是中文话术：不当作 errorCode（文案不是协议）")
    void proseDetailIsNotTreatedAsCode() {
        server.expect(requestTo(BASE_URL + "/proactive/reminders"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withStatus(HttpStatus.BAD_REQUEST)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body("{\"success\":false,\"code\":400,"
                                + "\"message\":\"缺少必填参数: title\","
                                + "\"detail\":\"缺少必填参数: title\"}"));

        ResponseEntity<ApiResponse<Object>> resp =
                controller.updateReminder(auth, saveBody());

        assertEquals(400, resp.getStatusCodeValue());
        assertEquals("缺少必填参数: title", resp.getBody().getMessage());
        assertNull(resp.getBody().getErrorCode());
    }

    @Test
    @DisplayName("unwrap 分支（HTTP 200 + success=false）同样透传 detail")
    void unwrapFailureAlsoPassesCodeThrough() {
        server.expect(requestTo(BASE_URL + "/proactive/weekly-subscription?user_id=8"))
                .andExpect(method(HttpMethod.GET))
                .andRespond(withSuccess("{\"success\":false,\"code\":403,"
                        + "\"message\":\"周报未启用\",\"detail\":\"FEATURE_DISABLED\"}",
                        MediaType.APPLICATION_JSON));

        ResponseEntity<ApiResponse<Object>> resp = controller.weeklySubscription(auth);

        assertEquals(HttpStatus.FORBIDDEN.value(), resp.getStatusCodeValue());
        assertEquals(403, resp.getBody().getCode());
        assertEquals("周报未启用", resp.getBody().getMessage());
        assertEquals("FEATURE_DISABLED", resp.getBody().getErrorCode());
    }

    private static Map<String, Object> saveBody() {
        Map<String, Object> body = new HashMap<>();
        body.put("action", "save");
        body.put("title", "喝水提醒");
        body.put("message", "该喝一杯水了");
        return body;
    }
}
