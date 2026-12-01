package com.health.controller;

import com.health.entity.User;
import com.health.entity.FamilyRelation;
import com.health.config.GlobalExceptionHandler;
import com.health.repository.FamilyRelationRepository;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.DelegationDeniedException;
import com.health.security.DelegationGrant;
import com.health.service.DelegationAuditService;
import com.health.service.DelegationService;
import com.health.service.DietService;
import com.health.service.FamilyRelationService;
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

import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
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
 * 代管周报入口：subject 只来自 relationId，每次查询/恢复都重新判定授权。
 */
@DisplayName("代管周报入口：relationId 推导 subject，撤权后不可读不可恢复")
class DelegationWeeklyControllerTest {

    private DelegationService delegationService;
    private TeamWorkflowClient client;
    private MockMvc mvc;
    private Authentication auth;

    @BeforeEach
    void setUp() {
        delegationService = mock(DelegationService.class);
        client = mock(TeamWorkflowClient.class);
        mvc = MockMvcBuilders.standaloneSetup(
                new DelegationWeeklyController(delegationService, client))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
        auth = auth(1);
    }

    @Test
    @DisplayName("未登录：401，且不进入代管判定与下游")
    void unauthenticated() throws Exception {
        mvc.perform(get("/api/delegation/10/weekly/runs/run-w1"))
                .andExpect(status().isUnauthorized());
        verifyNoInteractions(delegationService, client);
    }

    @Test
    @DisplayName("撤销代管：403 RELATION_REVOKED，不调用周报服务")
    void revokedRelationStopsBeforeUpstream() throws Exception {
        when(delegationService.requireGrant(1, 10, AccessAction.READ))
                .thenThrow(DelegationDeniedException.from(AccessDenialReason.RELATION_REVOKED));

        mvc.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_REVOKED"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("relationId 不存在/不属于自己：404 DELEGATION_NOT_FOUND")
    void notFoundIsUniform() throws Exception {
        when(delegationService.requireGrant(1, 404, AccessAction.READ))
                .thenThrow(DelegationDeniedException.notFound());

        mvc.perform(get("/api/delegation/404/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_NOT_FOUND"));
    }

    @Test
    @DisplayName("创建：subject 取关系行的 wardId，请求体不能自报 subject")
    void startUsesGrantWard() throws Exception {
        DelegationGrant grant = grant(2);
        when(delegationService.requireGrant(1, 10, AccessAction.READ)).thenReturn(grant);
        when(client.startWeeklyRun(eq(1), eq(2), any())).thenReturn(ok(runData()));

        mvc.perform(post("/api/delegation/10/weekly/runs")
                        .principal(auth)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"timezone\":\"Asia/Shanghai\",\"end_date\":\"2026-11-21\","
                                + "\"subject_id\":999}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));
        verifyNoInteractions(client);

        mvc.perform(post("/api/delegation/10/weekly/runs")
                        .principal(auth)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"timezone\":\"Asia/Shanghai\",\"end_date\":\"2026-11-21\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-w1"))
                .andExpect(jsonPath("$.data.period.since").value("2026-11-15"))
                .andExpect(jsonPath("$.data.plan_json").doesNotExist());

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> captor = ArgumentCaptor.forClass(Map.class);
        verify(client).startWeeklyRun(eq(1), eq(2), captor.capture());
        assertEquals("Asia/Shanghai", captor.getValue().get("timezone"));
    }

    @Test
    @DisplayName("查询与恢复：每次都重新 requireGrant，subject 仍取 wardId")
    void statusAndRecoverRecheckGrant() throws Exception {
        DelegationGrant grant = grant(2);
        when(delegationService.requireGrant(1, 10, AccessAction.READ)).thenReturn(grant);
        when(client.weeklyRun(1, 2, "run-w1")).thenReturn(ok(runData()));
        when(client.recoverWeeklyRun(1, 2, "run-w1")).thenReturn(ok(runData()));

        mvc.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isOk());
        mvc.perform(post("/api/delegation/10/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isOk());

        verify(delegationService, org.mockito.Mockito.times(2))
                .requireGrant(1, 10, AccessAction.READ);
        verify(client).weeklyRun(1, 2, "run-w1");
        verify(client).recoverWeeklyRun(1, 2, "run-w1");
    }

    @Test
    @DisplayName("旧 run_id 换成另一条关系：上游 404 原样为 RUN_NOT_FOUND")
    void oldRunIdWithOtherRelationIsNotFound() throws Exception {
        DelegationGrant grant = grant(3);
        when(delegationService.requireGrant(1, 11, AccessAction.READ)).thenReturn(grant);
        when(client.weeklyRun(1, 3, "run-w1"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(404,
                        error(404, "RUN_NOT_FOUND")));

        mvc.perform(get("/api/delegation/11/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("真实授权判定：撤销后查询与恢复都在调 ai_service 之前 403 RELATION_REVOKED")
    void revokedRelationBlocksQueryAndRecoverBeforeUpstream() throws Exception {
        Relations relations = new Relations();
        FamilyRelation row = relation(10, 1, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(1), LocalDateTime.now().plusDays(1));
        row.setRevokedAt(LocalDateTime.now().minusHours(1));
        row.setRevokedBy(2);
        relations.put(row);
        MockMvc real = mvcWithRealDelegation(relations);

        real.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_REVOKED"));
        real.perform(post("/api/delegation/10/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_REVOKED"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("真实授权判定：读到一半撤权，恢复立即失效且不会触发恢复调用")
    void revokeBetweenReadAndRecoverStopsRecover() throws Exception {
        Relations relations = new Relations();
        relations.put(relation(10, 1, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(1), LocalDateTime.now().plusDays(1)));
        MockMvc real = mvcWithRealDelegation(relations);
        when(client.weeklyRun(1, 2, "run-w1")).thenReturn(ok(runData()));

        real.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isOk());

        FamilyRelation revoked = relation(10, 1, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(1), LocalDateTime.now().plusDays(1));
        revoked.setRevokedAt(LocalDateTime.now());
        revoked.setRevokedBy(2);
        relations.put(revoked);

        real.perform(post("/api/delegation/10/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("RELATION_REVOKED"));

        verify(client).weeklyRun(1, 2, "run-w1");
        verify(client, never()).recoverWeeklyRun(anyInt(), anyInt(), anyString());
    }

    @Test
    @DisplayName("真实授权判定：别人的关系与不存在同构，整段响应逐字相同")
    void foreignRelationIsIsomorphicToMissing() throws Exception {
        Relations relations = new Relations();
        relations.put(relation(405, 9, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(1), LocalDateTime.now().plusDays(1)));
        MockMvc real = mvcWithRealDelegation(relations);

        String missing = real.perform(get("/api/delegation/404/weekly/runs/run-w1")
                        .principal(auth))
                .andExpect(status().isNotFound())
                .andReturn().getResponse().getContentAsString();
        String foreign = real.perform(get("/api/delegation/405/weekly/runs/run-w1")
                        .principal(auth))
                .andExpect(status().isNotFound())
                .andReturn().getResponse().getContentAsString();
        String foreignRecover = real.perform(
                        post("/api/delegation/405/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isNotFound())
                .andReturn().getResponse().getContentAsString();

        assertEquals(missing, foreign);
        assertEquals(missing, foreignRecover);
        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("真实授权判定：过期与动作越界都先于 ai_service 拒绝")
    void expiredAndOutOfScopeDeniedBeforeUpstream() throws Exception {
        Relations relations = new Relations();
        relations.put(relation(10, 1, 2, "confirmed", "READ",
                LocalDateTime.now().minusDays(10), LocalDateTime.now().minusHours(1)));
        MockMvc expiredMvc = mvcWithRealDelegation(relations);

        expiredMvc.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_EXPIRED"));
        expiredMvc.perform(post("/api/delegation/10/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_EXPIRED"));

        Relations writeOnly = new Relations();
        writeOnly.put(relation(10, 1, 2, "confirmed", "WRITE",
                LocalDateTime.now().minusDays(1), LocalDateTime.now().plusDays(1)));
        MockMvc scopedMvc = mvcWithRealDelegation(writeOnly);

        scopedMvc.perform(get("/api/delegation/10/weekly/runs/run-w1").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("ACTION_NOT_IN_SCOPE"));
        scopedMvc.perform(post("/api/delegation/10/weekly/runs/run-w1/recover").principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("ACTION_NOT_IN_SCOPE"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("补充说明：按 WRITE 判定，候选落到 wardId 且回执只投影候选字段")
    void noteUsesWriteGrantAndWardSubject() throws Exception {
        DelegationGrant grant = grantWithScope(2, "READ,WRITE");
        when(delegationService.requireGrant(1, 10, AccessAction.WRITE)).thenReturn(grant);
        Map<String, Object> candidates = new LinkedHashMap<>();
        candidates.put("stored", 1);
        candidates.put("candidate_ids", Arrays.asList("c1"));
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-w1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("memory_candidates", candidates);
        when(client.addWeeklyNote(eq(1), eq(2), eq("run-w1"), any())).thenReturn(ok(data));

        mvc.perform(post("/api/delegation/10/weekly/runs/run-w1/notes")
                        .principal(auth)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"最近胃口不好\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-w1"))
                .andExpect(jsonPath("$.data.memory_candidates.stored").value(1));

        verify(client).addWeeklyNote(eq(1), eq(2), eq("run-w1"), any());
    }

    @Test
    @DisplayName("补充说明：只读授权或撤权都在调 ai_service 之前拒绝")
    void noteRequiresWriteScope() throws Exception {
        when(delegationService.requireGrant(1, 10, AccessAction.WRITE))
                .thenThrow(DelegationDeniedException.from(AccessDenialReason.ACTION_NOT_IN_SCOPE));

        mvc.perform(post("/api/delegation/10/weekly/runs/run-w1/notes")
                        .principal(auth)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"text\":\"最近胃口不好\"}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("ACTION_NOT_IN_SCOPE"));

        verifyNoInteractions(client);
    }

    /**
     * 用真实 {@link DelegationService}（只把关系仓库换成内存行）搭入口，
     * 让撤销/过期/越界走生产判定代码，而不是在控制器测试里伪造拒绝结果。
     */
    private MockMvc mvcWithRealDelegation(Relations relations) {
        DelegationService service = new DelegationService(relations.repository,
                mock(FamilyRelationService.class), mock(DelegationAuditService.class),
                mock(DietService.class));
        return MockMvcBuilders.standaloneSetup(
                new DelegationWeeklyController(service, client))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    /** 内存关系表：按 relationId 存取，模拟"每次判定都重新读库"。 */
    private static final class Relations {
        private final FamilyRelationRepository repository =
                mock(FamilyRelationRepository.class);
        private final Map<Integer, FamilyRelation> rows = new HashMap<>();

        Relations() {
            when(repository.findById(anyInt())).thenAnswer(
                    invocation -> Optional.ofNullable(rows.get(invocation.getArgument(0))));
        }

        void put(FamilyRelation relation) {
            rows.put(relation.getRelationId(), relation);
        }
    }

    private static FamilyRelation relation(int relationId, int guardianId, int wardId,
                                           String status, String scope,
                                           LocalDateTime from, LocalDateTime until) {
        FamilyRelation relation = new FamilyRelation();
        relation.setRelationId(relationId);
        relation.setGuardianId(guardianId);
        relation.setWardId(wardId);
        relation.setStatus(status);
        relation.setScope(scope);
        relation.setEffectiveFrom(from);
        relation.setEffectiveUntil(until);
        relation.setAuthorizedAt(from);
        relation.setAuthorizedBy(wardId);
        return relation;
    }

    private static DelegationGrant grant(int wardId) {
        return grantWithScope(wardId, "READ");
    }

    private static DelegationGrant grantWithScope(int wardId, String scope) {
        FamilyRelation relation = new FamilyRelation();
        relation.setRelationId(10);
        relation.setGuardianId(1);
        relation.setWardId(wardId);
        relation.setStatus("confirmed");
        relation.setScope(scope);
        relation.setEffectiveFrom(LocalDateTime.now().minusDays(1));
        relation.setEffectiveUntil(LocalDateTime.now().plusDays(1));
        relation.setAuthorizedAt(LocalDateTime.now().minusDays(1));
        return DelegationGrant.from(relation);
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

        Map<String, Object> step = new LinkedHashMap<>();
        step.put("step_id", "diet_recent");
        step.put("status", "succeeded");

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("coverage", new LinkedHashMap<String, Object>());
        result.put("data_quality", "complete");

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-w1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("status", "succeeded");
        data.put("period", period);
        data.put("steps", Arrays.asList(step));
        data.put("result", result);
        data.put("plan_json", "SECRET");
        return data;
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
