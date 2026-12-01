package com.health.controller;

import com.health.config.GlobalExceptionHandler;
import com.health.entity.User;
import com.health.service.TeamTaskClient;
import com.health.service.TeamWorkflowClient;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.argThat;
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
 * 只读工作流入口契约测试（2026-11-16）。
 *
 * <p>钉住：未登录不触发下游、catalog 保留 enabled=false、run 白名单投影
 * （去掉 admin / 文章正文 / reviewer id）、404 不区分不存在与无权、
 * 内部鉴权错误统一 503。</p>
 */
@DisplayName("工作流只读入口：登录态、白名单与错误映射")
class TeamWorkflowControllerTest {

    private TeamWorkflowClient client;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        client = mock(TeamWorkflowClient.class);
        mvc = MockMvcBuilders.standaloneSetup(new TeamWorkflowController(client))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @Test
    @DisplayName("未登录：401，且不触发下游调用")
    void unauthenticatedIs401() throws Exception {
        mvc.perform(get("/api/ai/team/workflows/catalog"))
                .andExpect(status().isUnauthorized());

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("catalog：enabled=false 原样返回，供页面显示 WORKFLOW_DISABLED")
    void catalogKeepsDisabledFlag() throws Exception {
        when(client.catalog(101, 101)).thenReturn(ok(catalogData(false)));

        mvc.perform(get("/api/ai/team/workflows/catalog").principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.source").value("env"))
                .andExpect(jsonPath("$.data.enabled").isArray())
                .andExpect(jsonPath("$.data.enabled").isEmpty())
                .andExpect(jsonPath("$.data.workflows[0].workflow_id")
                        .value("article_candidate_v1"))
                .andExpect(jsonPath("$.data.workflows[0].enabled").value(false))
                .andExpect(jsonPath("$.data.workflows[0].steps[0].role_id")
                        .value("research"));

        verify(client).catalog(101, 101);
    }

    @Test
    @DisplayName("run 404：RUN_NOT_FOUND，不区分不存在与无权")
    void runNotFound() throws Exception {
        when(client.status(101, 101, "missing"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(404, error(404, "RUN_NOT_FOUND")));

        mvc.perform(get("/api/ai/team/workflows/runs/missing").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("run 成功：去掉 admin、文章正文与 reviewer id")
    void runProjectionDropsInternalFields() throws Exception {
        when(client.status(101, 101, "run-1")).thenReturn(ok(runData()));

        mvc.perform(get("/api/ai/team/workflows/runs/run-1").principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-1"))
                .andExpect(jsonPath("$.data.display_state").value("pending_review"))
                .andExpect(jsonPath("$.data.steps[0].role_id").value("verification"))
                .andExpect(jsonPath("$.data.evidence_refs[0]").value("src-1"))
                .andExpect(jsonPath("$.data.admin").doesNotExist())
                .andExpect(jsonPath("$.data.candidate.article").doesNotExist())
                .andExpect(jsonPath("$.data.candidate.chars").value(42))
                .andExpect(jsonPath("$.data.review.actor_id").doesNotExist())
                .andExpect(jsonPath("$.data.review.decision").value("approve"));

        verify(client).status(eq(101), eq(101), eq("run-1"));
    }

    @Test
    @DisplayName("周报 run：通用工作流入口不得读取，统一 404")
    void weeklyRunHiddenFromGenericEntry() throws Exception {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "weekly-1");
        data.put("workflow_id", "personal_weekly_report");
        when(client.status(101, 101, "weekly-1")).thenReturn(ok(data));

        mvc.perform(get("/api/ai/team/workflows/runs/weekly-1").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("周报 run：管理员通用入口不得恢复，统一 404")
    void weeklyRunHiddenFromGenericRecover() throws Exception {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "weekly-1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("status", "needs_retry");
        when(client.recover(101, 101, "weekly-1")).thenReturn(ok(data));

        mvc.perform(post("/api/ai/team/workflows/runs/weekly-1/recover").principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("周报步骤上下文：通用入口不得读取，统一 404")
    void weeklyStepContextHiddenFromGenericEntry() throws Exception {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "weekly-1");
        data.put("workflow_id", "personal_weekly_report");
        data.put("step_id", "diet_recent");
        when(client.stepContext(101, 101, "weekly-1", "diet_recent")).thenReturn(ok(data));

        mvc.perform(get("/api/ai/team/workflows/runs/weekly-1/steps/diet_recent/context")
                        .principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("上游 WORKFLOW_DISABLED：原样透传 403 与错误码")
    void workflowDisabledPassesThrough() throws Exception {
        when(client.status(101, 101, "run-1"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        403, error(403, "WORKFLOW_DISABLED")));

        mvc.perform(get("/api/ai/team/workflows/runs/run-1").principal(auth(101)))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("WORKFLOW_DISABLED"));
    }

    @Test
    @DisplayName("上游内部鉴权错误：统一 503，不泄露内部细节")
    void internalAuthDetailIsHidden() throws Exception {
        when(client.catalog(101, 101)).thenReturn(new TeamTaskClient.UpstreamResponse(
                403, error(403, "INTERNAL_TOKEN_INVALID")));

        mvc.perform(get("/api/ai/team/workflows/catalog").principal(auth(101)))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("AI_SERVICE_UNAVAILABLE"));
    }

    // ---------------- 隔离管理试点：提交 / 恢复 ----------------

    @Test
    @DisplayName("提交：未登录 401，且不触发下游")
    void submitUnauthenticatedIs401() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"plan\":{}}"))
                .andExpect(status().isUnauthorized());

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("提交：请求体带 visible_refs 直接 400，不触发下游")
    void submitRejectsVisibilityInBody() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs").principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"plan\":{},\"visible_refs\":[\"src-1\"]}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("VISIBILITY_IN_REQUEST_BODY"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("提交：请求体自报 actor_id 直接 400，不触发下游")
    void submitRejectsActorInBody() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs").principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"plan\":{},\"actor_id\":999}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("提交：缺 plan 直接 400，不触发下游")
    void submitRequiresPlan() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs").principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"topic\":\"x\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WORKFLOW_PLAN_INVALID"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("提交：只透传 plan 与 client_token，actor 由登录态决定")
    void submitPassesOnlyPlanAndToken() throws Exception {
        when(client.submit(eq(101), eq(101), any()))
                .thenReturn(ok(runData()));

        mvc.perform(post("/api/ai/team/workflows/runs").principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"plan\":{\"workflow_id\":\"article_candidate_v1\"},"
                                + "\"client_token\":\"tok-1\",\"extra\":\"drop-me\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-1"))
                .andExpect(jsonPath("$.data.admin").doesNotExist());

        verify(client).submit(eq(101), eq(101), argThat(payload ->
                payload.size() == 2
                        && "tok-1".equals(payload.get("client_token"))
                        && payload.get("plan") instanceof Map
                        && !payload.containsKey("extra")));
    }

    @Test
    @DisplayName("恢复：非法 run_id 由客户端短路成 400")
    void recoverRejectsInvalidRunId() throws Exception {
        when(client.recover(eq(101), eq(101), eq("run@bad")))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        400, error(400, "WORKFLOW_RUN_INVALID")));

        mvc.perform(post("/api/ai/team/workflows/runs/run@bad/recover").principal(auth(101)))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("WORKFLOW_RUN_INVALID"));
    }

    @Test
    @DisplayName("恢复：成功返回同一个 run 的白名单投影")
    void recoverReturnsProjectedRun() throws Exception {
        when(client.recover(101, 101, "run-1")).thenReturn(ok(runData()));

        mvc.perform(post("/api/ai/team/workflows/runs/run-1/recover").principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-1"))
                .andExpect(jsonPath("$.data.admin").doesNotExist())
                .andExpect(jsonPath("$.data.candidate.article").doesNotExist());

        verify(client).recover(101, 101, "run-1");
    }

    @Test
    @DisplayName("恢复：上游 409 原样透传，不吞冲突")
    void recoverPassesThroughConflict() throws Exception {
        when(client.recover(101, 101, "run-1"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        409, error(409, "RUN_INPUT_DRIFT")));

        mvc.perform(post("/api/ai/team/workflows/runs/run-1/recover").principal(auth(101)))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("RUN_INPUT_DRIFT"));
    }

    // ---------------- 步骤真实上下文（P05） ----------------

    @Test
    @DisplayName("步骤上下文：保留版本/证据/缺失/用量，去掉内部路径与计划全文")
    void stepContextProjectionKeepsTruthAndDropsInternals() throws Exception {
        when(client.stepContext(101, 101, "run-1", "research")).thenReturn(ok(stepContextData()));

        mvc.perform(get("/api/ai/team/workflows/runs/run-1/steps/research/context")
                        .principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.step_id").value("research"))
                .andExpect(jsonPath("$.data.role_id").value("content.research"))
                .andExpect(jsonPath("$.data.input.fingerprint").value("fp-1"))
                .andExpect(jsonPath("$.data.input.subject.subject_id").value(201))
                .andExpect(jsonPath("$.data.input.versions.workflow_version").value("w1"))
                .andExpect(jsonPath("$.data.evidence.pack_id").value("pack-1"))
                .andExpect(jsonPath("$.data.evidence.evidence_version").value("ev-7"))
                .andExpect(jsonPath("$.data.evidence.items[0].evidence_id").value("ev-7"))
                .andExpect(jsonPath("$.data.evidence.pack_path").doesNotExist())
                .andExpect(jsonPath("$.data.evidence.items[0].record_body").doesNotExist())
                .andExpect(jsonPath("$.data.missing[0].code").value("locator_missing"))
                .andExpect(jsonPath("$.data.dependencies[0].step_id").value("research"))
                .andExpect(jsonPath("$.data.budget.usage.status").value("unavailable"))
                .andExpect(jsonPath("$.data.budget.usage.tokens").doesNotExist())
                .andExpect(jsonPath("$.data.plan").doesNotExist())
                .andExpect(jsonPath("$.data.admin").doesNotExist());

        verify(client).stepContext(101, 101, "run-1", "research");
    }

    @Test
    @DisplayName("步骤上下文 404：与 run 不存在同一错误码，便于同构处理")
    void stepContextNotFoundIsUniform() throws Exception {
        when(client.stepContext(101, 101, "run-x", "nope"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        404, error(404, "RUN_NOT_FOUND")));

        mvc.perform(get("/api/ai/team/workflows/runs/run-x/steps/nope/context")
                        .principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("步骤上下文：上游内部鉴权错误统一 503")
    void stepContextInternalAuthIsHidden() throws Exception {
        when(client.stepContext(101, 101, "run-1", "research"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        403, error(403, "INTERNAL_TOKEN_INVALID")));

        mvc.perform(get("/api/ai/team/workflows/runs/run-1/steps/research/context")
                        .principal(auth(101)))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.errorCode").value("AI_SERVICE_UNAVAILABLE"));
    }

    @Test
    @DisplayName("步骤上下文：未登录 401，不触发下游")
    void stepContextUnauthenticated() throws Exception {
        mvc.perform(get("/api/ai/team/workflows/runs/run-1/steps/research/context"))
                .andExpect(status().isUnauthorized());

        verifyNoInteractions(client);
    }

    // ---------------- 逐论断审核（P07） ----------------

    @Test
    @DisplayName("审核视图：保留论断/定位/缺失码/身份，去掉正文全文与计划")
    void reviewPacketProjectionKeepsTruthAndDropsInternals() throws Exception {
        when(client.reviewPacket(101, 101, "run-1")).thenReturn(ok(packetData()));

        mvc.perform(get("/api/ai/team/workflows/runs/run-1/review-packet")
                        .principal(auth(101)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.run_id").value("run-1"))
                .andExpect(jsonPath("$.data.review_status").value("approved"))
                .andExpect(jsonPath("$.data.publication_status")
                        .value("pending_professional_review"))
                .andExpect(jsonPath("$.data.ready_for_publish").value(false))
                .andExpect(jsonPath("$.data.published").value(false))
                .andExpect(jsonPath("$.data.identity.article_sha256").value("sha-1"))
                .andExpect(jsonPath("$.data.claims[0].claim_id").value("c1"))
                .andExpect(jsonPath("$.data.claims[0].text").value("每日饮水应达到 1500ml"))
                .andExpect(jsonPath("$.data.claims[0].locator.locator").value("p.12"))
                .andExpect(jsonPath("$.data.claims[0].finding_codes[0]")
                        .value("reference_source_not_in_evidence"))
                .andExpect(jsonPath("$.data.claims[0].decision.decision").value("adopt"))
                .andExpect(jsonPath("$.data.approval.review.actor_id").value(101))
                .andExpect(jsonPath("$.data.article").doesNotExist())
                .andExpect(jsonPath("$.data.plan").doesNotExist())
                .andExpect(jsonPath("$.data.admin").doesNotExist());

        verify(client).reviewPacket(101, 101, "run-1");
    }

    @Test
    @DisplayName("审核视图 404：保留上游 RUN_NOT_FOUND / CLAIM_NOT_FOUND")
    void reviewPacketNotFound() throws Exception {
        when(client.reviewPacket(101, 101, "run-x"))
                .thenReturn(new TeamTaskClient.UpstreamResponse(
                        404, error(404, "RUN_NOT_FOUND")));

        mvc.perform(get("/api/ai/team/workflows/runs/run-x/review-packet")
                        .principal(auth(101)))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("RUN_NOT_FOUND"));
    }

    @Test
    @DisplayName("逐论断采用：请求体带 actor_id 直接 400，不触发下游")
    void reviewClaimRejectsActorInBody() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs/run-1/claims/c1/review")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"decision\":\"adopt\",\"actor_id\":999}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("ACTOR_IN_REQUEST_BODY"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("逐论断采用：请求体冒充专业审核人直接 400，不触发下游")
    void reviewClaimRejectsProfessionalReviewer() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs/run-1/claims/c1/review")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"decision\":\"adopt\",\"professional_reviewer\":\"张三\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode")
                        .value("PROFESSIONAL_REVIEW_NOT_SUPPORTED"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("逐论断采用：decision 非 adopt/reject 直接 400")
    void reviewClaimRejectsInvalidDecision() throws Exception {
        mvc.perform(post("/api/ai/team/workflows/runs/run-1/claims/c1/review")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"decision\":\"approve\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("CLAIM_REVIEW_INVALID"));

        verifyNoInteractions(client);
    }

    @Test
    @DisplayName("逐论断采用：只透传 decision 与 reason，actor 由登录态决定")
    void reviewClaimPassesOnlyDecisionAndReason() throws Exception {
        when(client.reviewClaim(eq(101), eq(101), eq("run-1"), eq("c1"), any()))
                .thenReturn(ok(packetData()));

        mvc.perform(post("/api/ai/team/workflows/runs/run-1/claims/c1/review")
                        .principal(auth(101))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"decision\":\"adopt\",\"reason\":\"已核对原文\","
                                + "\"extra\":\"drop-me\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.claims[0].claim_id").value("c1"));

        verify(client).reviewClaim(eq(101), eq(101), eq("run-1"), eq("c1"),
                argThat(payload -> payload.size() == 2
                        && "adopt".equals(payload.get("decision"))
                        && "已核对原文".equals(payload.get("reason"))
                        && !payload.containsKey("extra")));
    }

    // ---------------- fixtures ----------------

    private static Map<String, Object> packetData() {
        Map<String, Object> locator = new LinkedHashMap<>();
        locator.put("available", true);
        locator.put("source_file", "ws-1.pdf");
        locator.put("locator", "p.12");
        locator.put("page", "12");

        Map<String, Object> claim = new LinkedHashMap<>();
        claim.put("claim_id", "c1");
        claim.put("text", "每日饮水应达到 1500ml");
        claim.put("paragraph_id", "p1");
        claim.put("status", "cited");
        claim.put("locator", locator);
        claim.put("bindings", Arrays.asList());
        claim.put("finding_codes", Arrays.asList("reference_source_not_in_evidence"));
        claim.put("hard_finding_codes", Arrays.asList("reference_source_not_in_evidence"));
        claim.put("findings", Arrays.asList());
        claim.put("claim_fingerprint", "fp-c1");
        Map<String, Object> decision = new LinkedHashMap<>();
        decision.put("status", "active");
        decision.put("decision", "adopt");
        decision.put("valid", true);
        claim.put("decision", decision);

        Map<String, Object> identity = new LinkedHashMap<>();
        identity.put("available", true);
        identity.put("article_sha256", "sha-1");
        identity.put("content_version", "r1:task-1");
        identity.put("evidence_version", "ev-1");
        identity.put("evidence_digest", "ed-1");

        Map<String, Object> review = new LinkedHashMap<>();
        review.put("review_id", "review-1");
        review.put("decision", "approve");
        review.put("actor_id", 101);
        review.put("status", "active");
        review.put("content_sha256", "sha-1");
        review.put("evidence_version", "ev-1");

        Map<String, Object> approval = new LinkedHashMap<>();
        approval.put("status", "active");
        approval.put("reasons", Arrays.asList());
        approval.put("review", review);

        Map<String, Object> gate = new LinkedHashMap<>();
        gate.put("program_gate", false);
        gate.put("human_adoption_valid", true);
        gate.put("all_claims_adopted", false);
        gate.put("professional_review_complete", false);
        gate.put("ready_for_publish", false);
        gate.put("published", false);
        gate.put("publication_status", "pending_professional_review");
        gate.put("reasons", Arrays.asList("PROGRAM_GATE_BLOCKED",
                "PROFESSIONAL_REVIEW_PENDING"));

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-1");
        data.put("workflow_id", "article_candidate_v1");
        data.put("status", "succeeded");
        data.put("display_state", "pending_review");
        data.put("review_status", "approved");
        data.put("publication_status", "pending_professional_review");
        data.put("ready_for_publish", false);
        data.put("published", false);
        data.put("identity", identity);
        data.put("approval", approval);
        data.put("claims", Arrays.asList(claim));
        data.put("publication_gate", gate);
        data.put("article", "SHOULD_NOT_LEAK");
        data.put("plan", "SHOULD_NOT_LEAK");
        data.put("admin", "SHOULD_NOT_LEAK");
        return data;
    }

    private static Map<String, Object> stepContextData() {
        Map<String, Object> goal = new LinkedHashMap<>();
        goal.put("topic", "高尿酸饮食");
        goal.put("group", "content");
        goal.put("persona", "白话");

        Map<String, Object> subject = new LinkedHashMap<>();
        subject.put("subject_id", 201);
        subject.put("profile_version", "p1");
        subject.put("access", "owner_or_granted");

        Map<String, Object> versions = new LinkedHashMap<>();
        versions.put("workflow_version", "w1");
        versions.put("profile_version", "p1");
        versions.put("rule_version", "r1");
        versions.put("plan_digest", "d1");

        Map<String, Object> input = new LinkedHashMap<>();
        input.put("fingerprint", "fp-1");
        input.put("goal", goal);
        input.put("subject", subject);
        input.put("versions", versions);
        input.put("raw_profile", "SHOULD_NOT_LEAK");

        Map<String, Object> item = new LinkedHashMap<>();
        item.put("evidence_id", "ev-7");
        item.put("ref_id", "src-1");
        item.put("version", "3");
        item.put("locator", "p.12");
        item.put("record_body", "SHOULD_NOT_LEAK");

        Map<String, Object> evidence = new LinkedHashMap<>();
        evidence.put("pack_id", "pack-1");
        evidence.put("evidence_version", "ev-7");
        evidence.put("expected_version", "ev-7");
        evidence.put("version_mismatch", false);
        evidence.put("items", Arrays.asList(item));
        evidence.put("items_available", true);
        evidence.put("visibility", "resolved");
        evidence.put("pack_path", "C:\\internal\\pack.json");

        Map<String, Object> missing = new LinkedHashMap<>();
        missing.put("code", "locator_missing");
        missing.put("message", "证据缺少页码定位");
        missing.put("stage", "research");

        Map<String, Object> dependency = new LinkedHashMap<>();
        dependency.put("step_id", "research");
        dependency.put("status", "succeeded");
        dependency.put("state", "completed");
        dependency.put("summary", new LinkedHashMap<String, Object>());

        Map<String, Object> usage = new LinkedHashMap<>();
        usage.put("status", "unavailable");
        usage.put("reason", "服务端未返回该步骤用量");

        Map<String, Object> budget = new LinkedHashMap<>();
        budget.put("limits", new LinkedHashMap<String, Object>());
        budget.put("chain", new LinkedHashMap<String, Object>());
        budget.put("usage", usage);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("schema", "team_step_context_v1");
        data.put("run_id", "run-1");
        data.put("workflow_id", "article_candidate_v1");
        data.put("step_id", "research");
        data.put("role_id", "content.research");
        data.put("revision", 1);
        data.put("status", "succeeded");
        data.put("state", "completed");
        data.put("input", input);
        data.put("evidence", evidence);
        data.put("missing", Arrays.asList(missing));
        data.put("dependencies", Arrays.asList(dependency));
        data.put("budget", budget);
        data.put("plan", "SHOULD_NOT_LEAK");
        return data;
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

    private static Map<String, Object> catalogData(boolean enabled) {
        Map<String, Object> step = new LinkedHashMap<>();
        step.put("step_id", "research");
        step.put("role_id", "research");
        step.put("depends_on", Arrays.asList());

        Map<String, Object> workflow = new LinkedHashMap<>();
        workflow.put("workflow_id", "article_candidate_v1");
        workflow.put("group", "content");
        workflow.put("steps", Arrays.asList(step));
        workflow.put("enabled", enabled);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("workflows", Arrays.asList(workflow));
        data.put("enabled", enabled ? Arrays.asList("article_candidate_v1") : Arrays.asList());
        data.put("source", "env");
        return data;
    }

    private static Map<String, Object> runData() {
        Map<String, Object> step = new LinkedHashMap<>();
        step.put("step_id", "verification");
        step.put("role_id", "verification");
        step.put("revision", 1);
        step.put("status", "succeeded");
        step.put("state", "completed_with_blockers");
        step.put("task_id", "task-1");
        step.put("internal_row_json", "should-not-leak");

        Map<String, Object> verification = new LinkedHashMap<>();
        verification.put("state", "completed_with_blockers");
        verification.put("artifact_valid", false);
        verification.put("summary", "存在硬阻断");

        Map<String, Object> candidate = new LinkedHashMap<>();
        candidate.put("article", "SHOULD_NOT_LEAK");
        candidate.put("chars", 42);
        candidate.put("verification", verification);

        Map<String, Object> review = new LinkedHashMap<>();
        review.put("review_id", "review-1");
        review.put("decision", "approve");
        review.put("note", "人工复核");
        review.put("actor_id", 999);

        Map<String, Object> admin = new LinkedHashMap<>();
        admin.put("plan", "SHOULD_NOT_LEAK");
        admin.put("actor_id", 101);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("run_id", "run-1");
        data.put("workflow_id", "article_candidate_v1");
        data.put("status", "succeeded");
        data.put("display_state", "pending_review");
        data.put("stage", "verification");
        data.put("revision_count", 1);
        data.put("evidence_refs", Arrays.asList("src-1"));
        data.put("steps", Arrays.asList(step));
        data.put("candidate", candidate);
        data.put("review", review);
        data.put("admin", admin);
        return data;
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
