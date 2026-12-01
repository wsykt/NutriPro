package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.service.TeamTaskClient;
import com.health.service.TeamWorkflowClient;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 工作流状态投影与隔离管理试点入口（2026-11-16）。
 *
 * <p>给 Agent 办公室页面读取真实 run 状态用：catalog 与按 run_id 的查询对登录用户开放；
 * 提交与恢复是隔离管理试点入口，只允许 {@code ROLE_ADMIN}。浏览器不直接访问
 * ai_service 的内部令牌接口，身份由 JWT 登录态决定，出站断言由
 * {@link TeamWorkflowClient} 现场签发。</p>
 *
 * <p>提交请求体只接受 {@code plan} 与 {@code client_token}；actor/subject 与
 * 证据可见集必须由服务端决定，请求体出现即 400。响应只回传白名单字段：
 * 不带 admin 段、plan、文章正文、reviewer id 等。查不到 run 统一 404。</p>
 */
@RestController
@RequestMapping("/api/ai/team/workflows")
public class TeamWorkflowController {

    private static final List<String> RUN_FIELDS = Arrays.asList(
            "run_id", "workflow_id", "status", "display_state", "stage",
            "revision_count", "revision_exhausted", "publication_allowed",
            "ready_for_publish", "published", "publication_status", "review_status",
            "professional_review", "publication_gate", "claim_summary",
            "evidence_refs", "blockers",
            "replayed", "stale", "recovered", "created_at", "updated_at", "finished_at");

    private static final List<String> PACKET_FIELDS = Arrays.asList(
            "run_id", "workflow_id", "status", "display_state", "schema", "counts",
            "all_claims_adopted", "review_status", "publication_status",
            "ready_for_publish", "published", "capability_boundary");

    private static final List<String> IDENTITY_FIELDS = Arrays.asList(
            "available", "article_sha256", "article_chars", "content_version",
            "evidence_version", "evidence_pack_id", "records_sha256", "chart_digest",
            "evidence_digest", "source_refs", "source_status_digest", "pack",
            "error_code", "binding_error");

    private static final List<String> APPROVAL_REVIEW_FIELDS = Arrays.asList(
            "review_id", "decision", "note", "actor_id", "created_at", "status",
            "review_scope", "content_sha256", "content_version", "evidence_version",
            "evidence_pack_id", "evidence_digest", "source_status_digest",
            "professional_reviewer", "invalidated_reason", "invalidated_at");

    private static final List<String> CLAIM_FIELDS = Arrays.asList(
            "claim_id", "text", "section", "paragraph_id", "article_start",
            "article_end", "status", "sentence_support", "locator", "bindings",
            "finding_codes", "hard_finding_codes", "findings", "decision",
            "claim_fingerprint");

    private static final List<String> GATE_FIELDS = Arrays.asList(
            "program_allowed", "artifact_valid", "hard_blockers", "program_gate",
            "human_adoption_valid", "all_claims_adopted", "claim_counts",
            "professional_review_complete", "professional_reviewer",
            "professional_review_status", "ready_for_publish", "published",
            "publication_status", "reasons");

    private static final List<String> STEP_FIELDS = Arrays.asList(
            "step_id", "role_id", "revision", "status", "state", "task_id", "error_code");

    private static final List<String> CATALOG_WORKFLOW_FIELDS = Arrays.asList(
            "workflow_id", "group", "steps", "entry_scopes", "limits",
            "max_revision", "gate_steps", "revision_steps", "enabled");

    private static final List<String> CONTEXT_FIELDS = Arrays.asList(
            "schema", "run_id", "workflow_id", "step_id", "role_id", "revision",
            "revision_count", "status", "state", "error_code", "projected_at");

    private static final List<String> CONTEXT_INPUT_FIELDS = Arrays.asList(
            "fingerprint", "goal", "subject", "versions");

    private static final List<String> CONTEXT_EVIDENCE_FIELDS = Arrays.asList(
            "schema", "pack_id", "evidence_version", "chart_digest", "status",
            "expected_version", "version_mismatch", "counts", "citation_slots",
            "items", "items_available", "plan_refs", "revoked_refs", "visibility",
            "source", "step_id");

    private static final List<String> EVIDENCE_ITEM_FIELDS = Arrays.asList(
            "evidence_id", "ref_id", "kind", "source", "version", "locator",
            "record_digest", "citation_slot");

    private static final List<String> MISSING_FIELDS = Arrays.asList(
            "code", "message", "stage", "detail");

    private static final List<String> DEPENDENCY_FIELDS = Arrays.asList(
            "step_id", "status", "state", "revision", "task_id", "summary");

    private static final List<String> USAGE_FIELDS = Arrays.asList(
            "status", "task_id", "tokens", "calls", "step_tokens", "steps",
            "cost_cents", "cost_known", "unknown_cost", "overrun_calls", "reason");

    /** 个人周报必须走专门入口，通用工作流入口不得读取或恢复。 */
    private static final String WEEKLY_WORKFLOW_ID = "personal_weekly_report";

    private final TeamWorkflowClient teamWorkflowClient;

    public TeamWorkflowController(TeamWorkflowClient teamWorkflowClient) {
        this.teamWorkflowClient = teamWorkflowClient;
    }

    @GetMapping("/catalog")
    public ResponseEntity<ApiResponse<Object>> catalog(Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapCatalog(teamWorkflowClient.catalog(actorId, actorId));
    }

    @GetMapping("/runs/{runId}")
    public ResponseEntity<ApiResponse<Object>> status(@PathVariable("runId") String runId,
                                                      Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.status(actorId, actorId, runId));
    }

    /**
     * 单个步骤的真实上下文（只读）。
     *
     * <p>与 run 查询同一套白名单思路：只回传输入指纹、证据包版本、缺失项、
     * 依赖产物摘要与预算用量；不返回计划全文、内部路径与原始健康档案。</p>
     */
    @GetMapping("/runs/{runId}/steps/{stepId}/context")
    public ResponseEntity<ApiResponse<Object>> stepContext(
            @PathVariable("runId") String runId,
            @PathVariable("stepId") String stepId,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapStepContext(teamWorkflowClient.stepContext(actorId, actorId, runId, stepId));
    }

    /**
     * 隔离管理试点：提交一份受限计划。只接受 plan / client_token，其余字段
     * （actor、subject、visible_refs）一律拒绝，防止绕过服务端授权。
     */
    @PostMapping("/runs")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Object>> submit(
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return badRequest(ErrorCode.WORKFLOW_PLAN_INVALID, "请求体必须是 JSON 对象");
        }
        if (body.containsKey("visible_refs") || body.containsKey("visibleRefs")
                || body.containsKey("evidence_visibility")) {
            return badRequest(ErrorCode.VISIBILITY_IN_REQUEST_BODY,
                    "证据可见集由服务端决定，请求体不得指定");
        }
        if (body.containsKey("actor_id") || body.containsKey("actorId")
                || body.containsKey("subject_id") || body.containsKey("subjectId")) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        if (!(body.get("plan") instanceof Map)) {
            return badRequest(ErrorCode.WORKFLOW_PLAN_INVALID, "plan 必须是 JSON 对象");
        }

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("plan", body.get("plan"));
        Object clientToken = body.get("client_token");
        if (clientToken instanceof String) {
            String token = ((String) clientToken).trim();
            if (!token.isEmpty()) {
                payload.put("client_token", token);
            }
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.submit(actorId, actorId, payload));
    }

    /** 隔离管理试点：中断/重启后恢复同一个 run。 */
    @PostMapping("/runs/{runId}/recover")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Object>> recover(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.recover(actorId, actorId, runId));
    }

    /**
     * 逐论断审核视图（管理端只读）。
     *
     * <p>返回当前正文/证据身份、每条论断的支持状态、缺失码、定位与来源等级，
     * 以及现有批准是否仍有效。不含正文全文与内部计划。</p>
     */
    @GetMapping("/runs/{runId}/review-packet")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Object>> reviewPacket(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapReviewPacket(teamWorkflowClient.reviewPacket(actorId, actorId, runId));
    }

    /**
     * 记录单个论断的采用/驳回。只接受 decision 与 reason；actor/subject 与
     * 专业审核人字段一律拒绝，避免浏览器自报身份或冒充专业签字。
     */
    @PostMapping("/runs/{runId}/claims/{claimId}/review")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Object>> reviewClaim(
            @PathVariable("runId") String runId,
            @PathVariable("claimId") String claimId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return badRequest(ErrorCode.CLAIM_REVIEW_INVALID, "请求体必须是 JSON 对象");
        }
        if (body.containsKey("actor_id") || body.containsKey("actorId")
                || body.containsKey("subject_id") || body.containsKey("subjectId")) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        if (body.containsKey("professional_reviewer")
                || body.containsKey("professionalReviewer")
                || body.containsKey("signature")
                || body.containsKey("clinical_signature")) {
            return badRequest(ErrorCode.PROFESSIONAL_REVIEW_NOT_SUPPORTED,
                    "逐论断采用/驳回不是专业审核签字");
        }
        Object decision = body.get("decision");
        Object reason = body.get("reason");
        if (!(decision instanceof String)
                || !("adopt".equals(decision) || "reject".equals(decision))) {
            return badRequest(ErrorCode.CLAIM_REVIEW_INVALID,
                    "decision 只能是 adopt 或 reject");
        }
        if (reason != null && !(reason instanceof String)) {
            return badRequest(ErrorCode.CLAIM_REVIEW_INVALID, "reason 必须是字符串");
        }
        String reasonText = reason == null ? "" : ((String) reason).trim();
        if (reasonText.length() > 2000) {
            return badRequest(ErrorCode.CLAIM_REVIEW_INVALID, "reason 过长");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("decision", decision);
        payload.put("reason", reasonText);
        int actorId = user.getUserId();
        return mapReviewPacket(
                teamWorkflowClient.reviewClaim(actorId, actorId, runId, claimId, payload));
    }

    // ---------------- 上游响应映射 ----------------

    private ResponseEntity<ApiResponse<Object>> mapCatalog(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                return ResponseEntity.ok(ApiResponse.success(projectCatalog((Map<?, ?>) data)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private ResponseEntity<ApiResponse<Object>> mapRun(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (status == 404 || Boolean.FALSE.equals(body.get("found"))) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "工作流不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                Map<?, ?> source = (Map<?, ?>) data;
                if (isWeekly(source)) {
                    return weeklyNotFound();
                }
                return ResponseEntity.ok(ApiResponse.success(projectRun(source)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private ResponseEntity<ApiResponse<Object>> mapStepContext(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (status == 404) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "工作流不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                Map<?, ?> source = (Map<?, ?>) data;
                if (isWeekly(source)) {
                    return weeklyNotFound();
                }
                return ResponseEntity.ok(ApiResponse.success(
                        projectStepContext(source)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private ResponseEntity<ApiResponse<Object>> mapReviewPacket(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                return ResponseEntity.ok(ApiResponse.success(
                        projectReviewPacket((Map<?, ?>) data)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private ResponseEntity<ApiResponse<Object>> mapError(int status, Map<String, Object> body) {
        String detail = asText(body.get("detail"));
        String message = asText(body.get("message"));

        if (detail.startsWith("INTERNAL_") || detail.startsWith("ACTOR_ASSERTION_")) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            ErrorCode.AI_SERVICE_UNAVAILABLE, "工作流服务暂不可用"));
        }

        int httpStatus = (status >= 400 && status <= 599)
                ? status : HttpStatus.BAD_GATEWAY.value();
        String errorCode = detail.isEmpty() ? ErrorCode.WORKFLOW_STATUS_FAILED : detail;
        String errorMessage = message.isEmpty() ? "工作流状态读取失败" : message;
        return ResponseEntity.status(httpStatus)
                .body(ApiResponse.error(httpStatus, errorCode, errorMessage));
    }

    private static ResponseEntity<ApiResponse<Object>> upstreamFormatError() {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                        ErrorCode.WORKFLOW_STATUS_FAILED, "工作流服务返回格式异常"));
    }

    // ---------------- 白名单投影 ----------------

    private static Map<String, Object> projectCatalog(Map<?, ?> source) {
        Map<String, Object> projected = new LinkedHashMap<>();
        Object workflows = source.get("workflows");
        if (workflows instanceof List) {
            List<Map<String, Object>> rows = new ArrayList<>();
            for (Object item : (List<?>) workflows) {
                if (!(item instanceof Map)) {
                    continue;
                }
                Map<?, ?> workflow = (Map<?, ?>) item;
                Map<String, Object> row = new LinkedHashMap<>();
                for (String field : CATALOG_WORKFLOW_FIELDS) {
                    if (workflow.containsKey(field)) {
                        row.put(field, workflow.get(field));
                    }
                }
                rows.add(row);
            }
            projected.put("workflows", rows);
        }
        projected.put("enabled", source.get("enabled"));
        projected.put("source", source.get("source"));
        return projected;
    }

    private static Map<String, Object> projectRun(Map<?, ?> source) {
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : RUN_FIELDS) {
            if (source.containsKey(field)) {
                projected.put(field, source.get(field));
            }
        }
        projected.put("steps", projectSteps(source.get("steps")));
        projected.put("candidate", projectCandidate(source.get("candidate")));
        projected.put("review", projectReview(source.get("review")));
        return projected;
    }

    /**
     * 逐论断审核视图白名单：只回传审核所需字段，不返回正文全文、计划或
     * 内部路径。论断的 locator/bindings/findings 已是结构化摘要。
     */
    private static Map<String, Object> projectReviewPacket(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, PACKET_FIELDS);
        projected.put("identity", pick(source.get("identity"), IDENTITY_FIELDS));
        Map<String, Object> approval = new LinkedHashMap<>();
        Object rawApproval = source.get("approval");
        if (rawApproval instanceof Map) {
            Map<?, ?> approvalSource = (Map<?, ?>) rawApproval;
            approval.put("status", approvalSource.get("status"));
            approval.put("reasons", approvalSource.get("reasons"));
            approval.put("review", pick(approvalSource.get("review"),
                    APPROVAL_REVIEW_FIELDS));
        }
        projected.put("approval", approval);
        List<Map<String, Object>> claims = new ArrayList<>();
        Object rawClaims = source.get("claims");
        if (rawClaims instanceof List) {
            for (Object item : (List<?>) rawClaims) {
                if (item instanceof Map) {
                    claims.add(pick(item, CLAIM_FIELDS));
                }
            }
        }
        projected.put("claims", claims);
        projected.put("publication_gate", pick(source.get("publication_gate"),
                GATE_FIELDS));
        return projected;
    }

    private static List<Map<String, Object>> projectSteps(Object raw) {
        List<Map<String, Object>> steps = new ArrayList<>();
        if (!(raw instanceof List)) {
            return steps;
        }
        for (Object item : (List<?>) raw) {
            if (!(item instanceof Map)) {
                continue;
            }
            Map<?, ?> step = (Map<?, ?>) item;
            Map<String, Object> row = new LinkedHashMap<>();
            for (String field : STEP_FIELDS) {
                if (step.containsKey(field)) {
                    row.put(field, step.get(field));
                }
            }
            steps.add(row);
        }
        return steps;
    }

    /** 不投影 article 正文：办公室只需长度与核查摘要，避免把全文塞进状态面板。 */
    private static Map<String, Object> projectCandidate(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> candidate = (Map<?, ?>) raw;
        Map<String, Object> projected = new LinkedHashMap<>();
        projected.put("chars", candidate.get("chars"));
        projected.put("writing_task_id", candidate.get("writing_task_id"));
        projected.put("verification_task_id", candidate.get("verification_task_id"));
        Object verification = candidate.get("verification");
        if (verification instanceof Map) {
            Map<?, ?> source = (Map<?, ?>) verification;
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("state", source.get("state"));
            row.put("artifact_valid", source.get("artifact_valid"));
            row.put("summary", source.get("summary"));
            projected.put("verification", row);
        }
        return projected;
    }

    /** review 不含 actor_id：复核人身份属于内部信息，不回传给任务所有者。 */
    private static Map<String, Object> projectReview(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> review = (Map<?, ?>) raw;
        Map<String, Object> projected = new LinkedHashMap<>();
        projected.put("review_id", review.get("review_id"));
        projected.put("decision", review.get("decision"));
        projected.put("note", review.get("note"));
        projected.put("created_at", review.get("created_at"));
        return projected;
    }

    // ---------------- 步骤上下文投影 ----------------

    private static Map<String, Object> projectStepContext(Map<?, ?> source) {
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : CONTEXT_FIELDS) {
            if (source.containsKey(field)) {
                projected.put(field, source.get(field));
            }
        }
        projected.put("input", projectStepInput(source.get("input")));
        projected.put("evidence", projectStepEvidence(source.get("evidence")));
        projected.put("missing", projectList(source.get("missing"), MISSING_FIELDS));
        projected.put("dependencies",
                projectList(source.get("dependencies"), DEPENDENCY_FIELDS));
        projected.put("budget", projectStepBudget(source.get("budget")));
        return projected;
    }

    private static Map<String, Object> projectStepInput(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> input = (Map<?, ?>) raw;
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : CONTEXT_INPUT_FIELDS) {
            if (!input.containsKey(field)) {
                continue;
            }
            Object value = input.get(field);
            if ("goal".equals(field)) {
                projected.put(field, pick(value, Arrays.asList("topic", "group", "persona")));
            } else if ("subject".equals(field)) {
                projected.put(field, pick(value, Arrays.asList(
                        "subject_id", "profile_version", "access")));
            } else if ("versions".equals(field)) {
                projected.put(field, pick(value, Arrays.asList(
                        "workflow_version", "profile_version", "rule_version", "plan_digest")));
            } else {
                projected.put(field, value);
            }
        }
        return projected;
    }

    private static Map<String, Object> projectStepEvidence(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> evidence = (Map<?, ?>) raw;
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : CONTEXT_EVIDENCE_FIELDS) {
            if (!evidence.containsKey(field)) {
                continue;
            }
            Object value = evidence.get(field);
            if ("items".equals(field)) {
                projected.put(field, projectList(value, EVIDENCE_ITEM_FIELDS));
            } else if ("citation_slots".equals(field)) {
                projected.put(field, projectList(value, Arrays.asList("n", "kind", "ref_id")));
            } else if ("counts".equals(field)) {
                projected.put(field, copyScalars(value));
            } else {
                projected.put(field, value);
            }
        }
        return projected;
    }

    private static Map<String, Object> projectStepBudget(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> budget = (Map<?, ?>) raw;
        Map<String, Object> projected = new LinkedHashMap<>();
        projected.put("limits", pick(budget.get("limits"),
                Arrays.asList("max_tokens", "max_calls")));
        projected.put("declared_step_tokens", budget.get("declared_step_tokens"));
        projected.put("chain", copyScalars(budget.get("chain")));
        projected.put("usage", pick(budget.get("usage"), USAGE_FIELDS));
        return projected;
    }

    private static List<Map<String, Object>> projectList(Object raw, List<String> fields) {
        List<Map<String, Object>> rows = new ArrayList<>();
        if (!(raw instanceof List)) {
            return rows;
        }
        for (Object item : (List<?>) raw) {
            if (!(item instanceof Map)) {
                continue;
            }
            rows.add(pick(item, fields));
        }
        return rows;
    }

    private static Map<String, Object> pick(Object raw, List<String> fields) {
        Map<String, Object> row = new LinkedHashMap<>();
        if (!(raw instanceof Map)) {
            return row;
        }
        Map<?, ?> source = (Map<?, ?>) raw;
        for (String field : fields) {
            if (source.containsKey(field)) {
                row.put(field, source.get(field));
            }
        }
        return row;
    }

    /** 预算快照里只放行标量，避免把嵌套配置（角色表/规则）整块透传。 */
    private static Map<String, Object> copyScalars(Object raw) {
        Map<String, Object> row = new LinkedHashMap<>();
        if (!(raw instanceof Map)) {
            return row;
        }
        for (Map.Entry<?, ?> entry : ((Map<?, ?>) raw).entrySet()) {
            Object value = entry.getValue();
            if (value == null || value instanceof Number
                    || value instanceof Boolean || value instanceof String) {
                row.put(String.valueOf(entry.getKey()), value);
            }
        }
        return row;
    }

    private static boolean isWeekly(Map<?, ?> source) {
        return WEEKLY_WORKFLOW_ID.equals(asText(source.get("workflow_id")));
    }

    private static ResponseEntity<ApiResponse<Object>> weeklyNotFound() {
        return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                        "RUN_NOT_FOUND", "工作流不存在或无权访问"));
    }

    private static ResponseEntity<ApiResponse<Object>> badRequest(
            String code, String message) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), code, message));
    }

    private static String asText(Object value) {
        return value == null ? "" : String.valueOf(value).trim();
    }
}
