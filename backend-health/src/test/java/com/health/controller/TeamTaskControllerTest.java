package com.health.controller;

import com.health.config.GlobalExceptionHandler;
import com.health.entity.User;
import com.health.service.FamilyRelationService;
import com.health.service.TeamTaskClient;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.LinkedHashMap;
import java.util.Map;

import static org.hamcrest.Matchers.nullValue;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 团队任务入口的路由层契约测试。
 *
 * <p>重点钉住：actor 只来自登录态（body 字段与入站身份头都必须显式拒绝）、
 * 代管动作矩阵映射、上游错误码映射，以及 404 不泄露任务内容。</p>
 */
@DisplayName("团队任务入口：身份来源、授权与上游映射")
class TeamTaskControllerTest {

    private FamilyRelationService relationService;
    private TeamTaskClient teamTaskClient;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        relationService = mock(FamilyRelationService.class);
        teamTaskClient = mock(TeamTaskClient.class);
        mvc = MockMvcBuilders.standaloneSetup(new TeamTaskController(relationService, teamTaskClient))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @Test
    @DisplayName("未登录：401，且不触发任何下游调用")
    void unauthenticatedIs401() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isUnauthorized());

        verifyNoInteractions(teamTaskClient, relationService);
    }

    @Test
    @DisplayName("body 带 actor_id：400 ACTOR_IN_REQUEST_BODY，client 未被调用")
    void actorIdInBodyIsRejected() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"actor_id\":202,\"subject_id\":202}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("body 带 actorId：400 ACTOR_IN_REQUEST_BODY")
    void actorIdCamelInBodyIsRejected() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"actorId\":202}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("客户端自带 X-Actor-Id：400 ACTOR_HEADER_NOT_ALLOWED")
    void inboundActorHeaderIsRejected() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .header("X-Actor-Id", "202")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_HEADER_NOT_ALLOWED"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("客户端自带 X-Actor-Assertion：400 ACTOR_HEADER_NOT_ALLOWED")
    void inboundAssertionHeaderIsRejected() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .header("X-Actor-Assertion", "forged")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_HEADER_NOT_ALLOWED"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @SuppressWarnings("unchecked")
    @DisplayName("本人提交（无 subject）：actor=subject=101，转发体不含 actor")
    void selfSubmitUsesLoginIdentity() throws Exception {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("task_id", "task-abc");
        data.put("status", "succeeded");
        data.put("attempt", 1);
        data.put("result", "must-be-hidden");
        data.put("payload", "must-be-hidden");
        data.put("budget", 100);
        data.put("owner_id", 999);
        when(teamTaskClient.submit(eq(101), eq(101), anyMap())).thenReturn(ok(data));

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"payload\":{\"steps\":[]}}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.task_id").value("task-abc"))
                .andExpect(jsonPath("$.data.status").value("succeeded"))
                .andExpect(jsonPath("$.data.result").doesNotExist())
                .andExpect(jsonPath("$.data.payload").doesNotExist())
                .andExpect(jsonPath("$.data.budget").doesNotExist())
                .andExpect(jsonPath("$.data.owner_id").doesNotExist());

        ArgumentCaptor<Map<String, Object>> captor =
                (ArgumentCaptor<Map<String, Object>>) (ArgumentCaptor<?>) ArgumentCaptor.forClass(Map.class);
        verify(teamTaskClient).submit(eq(101), eq(101), captor.capture());
        Map<String, Object> forwarded = captor.getValue();
        assertEquals(101, forwarded.get("subject_id"));
        assertEquals("team_chain_v1", forwarded.get("task_type"));
        assertTrue(forwarded.get("payload") instanceof Map);
        assertFalse(forwarded.containsKey("actor_id"));
        assertFalse(forwarded.containsKey("actorId"));
    }

    @Test
    @DisplayName("已确认代管：actor=101, subject=202")
    void confirmedGuardianSubmitsForSubject() throws Exception {
        when(relationService.isConfirmedGuardian(101, 202)).thenReturn(true);
        when(teamTaskClient.submit(eq(101), eq(202), anyMap())).thenReturn(ok(simpleData()));

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202,\"client_token\":\"stable-key-001\"}"))
                .andExpect(status().isOk());

        ArgumentCaptor<Map<String, Object>> captor =
                (ArgumentCaptor<Map<String, Object>>) (ArgumentCaptor<?>) ArgumentCaptor.forClass(Map.class);
        verify(teamTaskClient).submit(eq(101), eq(202), captor.capture());
        assertEquals("stable-key-001", captor.getValue().get("client_token"));
        assertFalse(captor.getValue().containsKey("actor_id"));
    }

    @Test
    @DisplayName("代管待确认：403 RELATION_PENDING，client 未被调用")
    void pendingRelationIsForbidden() throws Exception {
        when(relationService.isConfirmedGuardian(101, 202)).thenReturn(false);
        when(relationService.isPendingRelation(101, 202)).thenReturn(true);

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_PENDING"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("代管已解除：403 RELATION_REVOKED，client 未被调用")
    void revokedRelationIsForbidden() throws Exception {
        when(relationService.isConfirmedGuardian(101, 202)).thenReturn(false);
        when(relationService.isPendingRelation(101, 202)).thenReturn(false);
        when(relationService.isRevokedRelation(101, 202)).thenReturn(true);

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_REVOKED"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("无关系：403 SUBJECT_NOT_RELATED，client 未被调用")
    void unrelatedSubjectIsForbidden() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("SUBJECT_NOT_RELATED"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("关系查询异常：503 AUTH_CHECK_UNAVAILABLE（fail-closed）")
    void relationLookupFailureIsUnavailable() throws Exception {
        when(relationService.isConfirmedGuardian(101, 202))
                .thenThrow(new RuntimeException("db down"));

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"subject_id\":202}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("AUTH_CHECK_UNAVAILABLE"));

        verifyNoInteractions(teamTaskClient);
    }

    @Test
    @DisplayName("状态查询上游 404：404 TASK_NOT_FOUND 且 data 为空")
    void statusUpstream404HasNoData() throws Exception {
        when(teamTaskClient.status(101, 101, "task-abc"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(404, errorBody(404, "TASK_NOT_FOUND")));

        mvc.perform(get("/api/ai/team/tasks/task-abc").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TASK_NOT_FOUND"))
                .andExpect(jsonPath("$.data").value(nullValue()));
    }

    @Test
    @DisplayName("状态查询上游 200 但 found=false：同样 404 且 data 为空")
    void statusFoundFalseHasNoData() throws Exception {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("found", false);
        body.put("data", simpleData());
        when(teamTaskClient.status(101, 101, "task-abc"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(200, body));

        mvc.perform(get("/api/ai/team/tasks/task-abc").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TASK_NOT_FOUND"))
                .andExpect(jsonPath("$.data").value(nullValue()));
    }

    @Test
    @DisplayName("上游 401 INTERNAL_TOKEN_INVALID：503 AI_SERVICE_UNAVAILABLE，不泄露内部细节")
    void upstreamInternalTokenFailureIsMasked() throws Exception {
        when(teamTaskClient.submit(eq(101), eq(101), anyMap()))
                .thenReturn(new TeamTaskClient.UpstreamResponse(401, errorBody(401, "INTERNAL_TOKEN_INVALID")));

        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("AI_SERVICE_UNAVAILABLE"));
    }

    @Test
    @DisplayName("task_type 非 team_chain_v1：400 TEAM_TASK_INVALID")
    void unsupportedTaskTypeIsRejected() throws Exception {
        mvc.perform(post("/api/ai/team/tasks")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"task_type\":\"other_chain\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("TEAM_TASK_INVALID"));

        verify(teamTaskClient, never()).submit(anyInt(), anyInt(), anyMap());
    }

    private static TeamTaskClient.UpstreamResponse ok(Map<String, Object> data) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("code", 200);
        body.put("message", "success");
        body.put("data", data);
        return new TeamTaskClient.UpstreamResponse(200, body);
    }

    private static Map<String, Object> simpleData() {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("task_id", "task-abc");
        data.put("status", "queued");
        return data;
    }

    private static Map<String, Object> errorBody(int code, String detail) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", false);
        body.put("code", code);
        body.put("message", "upstream error");
        body.put("detail", detail);
        return body;
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
