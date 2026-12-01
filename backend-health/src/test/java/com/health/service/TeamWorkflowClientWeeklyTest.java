package com.health.service;

import com.health.config.RestClientConfig;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;

import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

/**
 * 周报出站客户端：URL、断言头与 subject 透传（2026-11-29）。
 */
@DisplayName("周报客户端：/team/personal/weekly 路径与 actor/subject 断言")
class TeamWorkflowClientWeeklyTest {

    private static final String BASE_URL = "http://localhost:8002/api/v1";

    private TeamWorkflowClient client;
    private MockRestServiceServer server;

    @BeforeEach
    void setUp() {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn(BASE_URL);
        RestTemplate template = new RestTemplate();
        server = MockRestServiceServer.bindTo(template).build();
        client = new TeamWorkflowClient(template, config,
                new TeamActorAssertion("test-secret"));
    }

    @Test
    @DisplayName("创建：POST 周报路径，带断言头，body 不含 actor/subject")
    void startWeeklyRunSignsAssertion() {
        server.expect(requestTo(BASE_URL + "/team/personal/weekly/runs"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(header("X-Actor-Assertion",
                        org.hamcrest.Matchers.not(org.hamcrest.Matchers.isEmptyString())))
                .andExpect(jsonPath("$.timezone").value("Asia/Shanghai"))
                .andExpect(jsonPath("$.end_date").value("2026-11-21"))
                .andExpect(jsonPath("$.actor_id").doesNotExist())
                .andExpect(jsonPath("$.subject_id").doesNotExist())
                .andRespond(withSuccess(
                        "{\"code\":200,\"data\":{\"run_id\":\"w1\"}}",
                        MediaType.APPLICATION_JSON));

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("timezone", "Asia/Shanghai");
        payload.put("end_date", "2026-11-21");
        TeamTaskClient.UpstreamResponse response = client.startWeeklyRun(1, 2, payload);

        server.verify();
        assertEquals(200, response.getStatus());
    }

    @Test
    @DisplayName("查询与恢复：GET/POST 固定路径，subject 仍来自调用方")
    void statusAndRecoverPaths() {
        server.expect(requestTo(BASE_URL + "/team/personal/weekly/runs/w1"))
                .andExpect(method(HttpMethod.GET))
                .andRespond(withSuccess(
                        "{\"code\":200,\"data\":{\"run_id\":\"w1\"}}",
                        MediaType.APPLICATION_JSON));
        server.expect(requestTo(BASE_URL + "/team/personal/weekly/runs/w1/recover"))
                .andExpect(method(HttpMethod.POST))
                .andRespond(withSuccess(
                        "{\"code\":200,\"data\":{\"run_id\":\"w1\"}}",
                        MediaType.APPLICATION_JSON));

        assertEquals(200, client.weeklyRun(1, 2, "w1").getStatus());
        assertEquals(200, client.recoverWeeklyRun(1, 2, "w1").getStatus());
        server.verify();
    }

    @Test
    @DisplayName("补充说明：POST notes 固定路径，body 只带用户陈述")
    void addNotePostsToNotesPath() {
        server.expect(requestTo(BASE_URL + "/team/personal/weekly/runs/w1/notes"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(jsonPath("$.text").value("晚上不吃主食"))
                .andExpect(jsonPath("$.actor_id").doesNotExist())
                .andExpect(jsonPath("$.subject_id").doesNotExist())
                .andRespond(withSuccess(
                        "{\"code\":200,\"data\":{\"run_id\":\"w1\"}}",
                        MediaType.APPLICATION_JSON));

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("text", "晚上不吃主食");
        TeamTaskClient.UpstreamResponse response = client.addWeeklyNote(1, 2, "w1", payload);

        server.verify();
        assertEquals(200, response.getStatus());
    }

    @Test
    @DisplayName("非法 run_id：本地 400，不发 HTTP")
    void invalidRunIdShortCircuits() {
        TeamTaskClient.UpstreamResponse response = client.weeklyRun(1, 2, "../etc/passwd");
        assertEquals(400, response.getStatus());
        assertEquals("WORKFLOW_RUN_INVALID", response.getBody().get("detail"));
        server.verify();
    }
}
