package com.health.controller;

import com.health.entity.User;
import com.health.service.TeamTaskClient;
import com.health.service.TeamWorkflowClient;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 个人周报本人入口：登录态、请求体边界、白名单投影与错误映射（2026-11-29）。
 */
@DisplayName("个人周报入口：actor 只来自登录态，周报字段白名单")
class PersonalWeeklyControllerTest {

    private TeamWorkflowClient client;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        client = mock(TeamWorkflowClient.class);
        mvc = MockMvcBuilders.standaloneSetup(new PersonalWeeklyController(client)).build();
    }

    @Test
    @DisplayName("未登录：401，且不触发下游")
    void unauthenticated() throws Exception {
        mvc.perform(get("/api/ai/team/personal/weekly/runs/run-w1"))
                .andExpect(status().isUnauthorized());
        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("请求体出现 actor/subject：400，且不触发下游")
    void actorInBodyRejected() throws Exception {
        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));
        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("未知字段、空时区、非法日期：在本地拒绝")
    void invalidBodyRejected() throws Exception {
        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"foo\":1}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_REQUEST_INVALID"));

        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"timezone\":\"  \"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_PERIOD_INVALID"));

        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"end_date\":\"2026-13-01\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_PERIOD_INVALID"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("创建：actor 与 subject 都取自登录态，只透传时区与截止日")
    void startUsesLoginIdentity() throws Exception {
        when(client.startWeeklyRun(eq(101), eq(101), any()))
                .thenReturn(ok(runData()));

        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"timezone\":\"Asia/Shanghai\",\"end_date\":\"2026-11-21\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-w1"))
                .andExpect(jsonPath("$.data.period.since").value("2026-11-15"))
                .andExpect(jsonPath("$.data.period.until").value("2026-11-21"))
                .andExpect(jsonPath("$.data.period.extra").doesNotExist())
                .andExpect(jsonPath("$.data.steps[0].step_id").value("diet_recent"))
                .andExpect(jsonPath("$.data.steps[0].role_id").doesNotExist())
                .andExpect(jsonPath("$.data.result.coverage.recorded_days").value(7))
                .andExpect(jsonPath("$.data.result.internal").doesNotExist())
                .andExpect(jsonPath("$.data.plan_json").doesNotExist())
                .andExpect(jsonPath("$.data.actor_id").doesNotExist());

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> captor = ArgumentCaptor.forClass(Map.class);
        verify(client).startWeeklyRun(eq(101), eq(101), captor.capture());
        assertEquals("Asia/Shanghai", captor.getValue().get("timezone"));
        assertEquals("2026-11-21", captor.getValue().get("end_date"));
        assertEquals(2, captor.getValue().size());
    }

    @Test
    @DisplayName("查询与恢复：都用登录态 actor/subject")
    void statusAndRecoverUseLoginIdentity() throws Exception {
        when(client.weeklyRun(101, 101, "run-w1")).thenReturn(ok(runData()));
        when(client.recoverWeeklyRun(101, 101, "run-w1")).thenReturn(ok(runData()));

        mvc.perform(get("/api/ai/team/personal/weekly/runs/run-w1").principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-w1"));
        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/recover")
                        .principal(auth(101)))
                .andExpect(status().isOk());

        verify(client).weeklyRun(101, 101, "run-w1");
        verify(client).recoverWeeklyRun(101, 101, "run-w1");
    }

    @Test
    @DisplayName("上游 404 / 403 RUN_FORBIDDEN：统一 404 RUN_NOT_FOUND")
    void notFoundIsUniform() throws Exception {
        when(client.weeklyRun(101, 101, "missing"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(404, error(404, "RUN_NOT_FOUND")));
        when(client.weeklyRun(101, 101, "forbidden"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(403, error(403, "RUN_FORBIDDEN")));

        mvc.perform(get("/api/ai/team/personal/weekly/runs/missing").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
        mvc.perform(get("/api/ai/team/personal/weekly/runs/forbidden").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("上游 400 周期错误原样透传；内部鉴权错误统一 503")
    void upstreamErrorsMapped() throws Exception {
        when(client.startWeeklyRun(eq(101), eq(101), any()))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        400, error(400, "WEEKLY_PERIOD_INVALID")))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        503, error(503, "INTERNAL_TOKEN_INVALID")));

        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_PERIOD_INVALID"));

        mvc.perform(post("/api/ai/team/personal/weekly/runs")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("AI_SERVICE_UNAVAILABLE"));
    }

    @Test
    @DisplayName("补充说明：text 只来自用户，回执投影候选字段且不泄漏内部字段")
    void noteForwardsAndProjectsCandidates() throws Exception {
        Map<String, Object> candidates = new LinkedHashMap<>();
        candidates.put("offered", 1);
        candidates.put("stored", 1);
        candidates.put("candidate_ids", Arrays.asList("c1"));
        candidates.put("refused", "");
        candidates.put("auto_write", false);
        candidates.put("internal", "SHOULD_NOT_LEAK");
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-w1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("memory_candidates", candidates);
        data.put("plan_json", "SECRET");
        when(client.addWeeklyNote(eq(101), eq(101), eq("run-w1"), any()))
                .thenReturn(ok(data));

        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/notes")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"最近改成晚上不吃主食\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-w1"))
                .andExpect(jsonPath("$.data.memory_candidates.stored").value(1))
                .andExpect(jsonPath("$.data.memory_candidates.candidate_ids[0]").value("c1"))
                .andExpect(jsonPath("$.data.memory_candidates.internal").doesNotExist())
                .andExpect(jsonPath("$.data.plan_json").doesNotExist());

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> captor = ArgumentCaptor.forClass(Map.class);
        verify(client).addWeeklyNote(eq(101), eq(101), eq("run-w1"), captor.capture());
        assertEquals("最近改成晚上不吃主食", captor.getValue().get("text"));
    }

    @Test
    @DisplayName("补充说明：空文本/未知字段/自报 subject 在本地拒绝")
    void noteRejectsInvalidBody() throws Exception {
        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/notes")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"  \"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_NOTE_INVALID"));

        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/notes")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"不吃香菜\",\"foo\":1}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WEEKLY_NOTE_INVALID"));

        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/notes")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"不吃香菜\",\"subject_id\":202}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("补充说明：未完成/已取消的 409 原样透传")
    void noteConflictPreserved() throws Exception {
        when(client.addWeeklyNote(eq(101), eq(101), eq("run-w1"), any()))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        409, error(409, "RUN_NOT_READY")));

        mvc.perform(post("/api/ai/team/personal/weekly/runs/run-w1/notes")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"不吃香菜\"}"))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_READY"));
    }

    private static TeamTaskClient.UpstreamResponse ok(Map<String, Object> data) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", true);
        body.put("code", 200);
        body.put("data", data);
        return new TeamTaskClient.UpstreamResponse(200, body);
    }

    private static Map<String, Object> error(int code, String detail) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", false);
        body.put("code", code);
        body.put("message", "upstream");
        body.put("detail", detail);
        return body;
    }

    private static Map<String, Object> runData() {
        Map<String, Object> period = new LinkedHashMap<>();
        period.put("since", "2026-11-15");
        period.put("until", "2026-11-21");
        period.put("window_days", 7);
        period.put("timezone", "Asia/Shanghai");
        period.put("extra", "SHOULD_NOT_LEAK");

        Map<String, Object> step = new LinkedHashMap<>();
        step.put("step_id", "diet_recent");
        step.put("status", "succeeded");
        step.put("role_id", "personal.diet");

        Map<String, Object> coverage = new LinkedHashMap<>();
        coverage.put("recorded_days", 7);
        Map<String, Object> report = new LinkedHashMap<>();
        report.put("summary", "本周记录完整");
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("report", report);
        result.put("coverage", coverage);
        result.put("data_quality", "complete");
        result.put("internal", "SHOULD_NOT_LEAK");

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-w1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("status", "needs_retry");
        data.put("period", period);
        data.put("steps", Arrays.asList(step));
        data.put("result", result);
        data.put("plan_json", "SECRET");
        data.put("actor_id", 101);
        data.put("subject_id", 101);
        return data;
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
