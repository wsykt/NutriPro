package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.service.DietService;
import com.health.service.TeamTaskClient;
import com.health.service.TeamWorkflowClient;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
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
 * 个人饮食多 Agent 入口（2026-11-17）。
 *
 * <p>链路：知衡 → 食记（解析与写回提议）→ 用户在既有确认卡保存 →
 * 回传 {@code meal_id} → 量衡（只读 Java 营养快照）→ 知衡汇总。</p>
 *
 * <p>与文章工作流的入口差异：这里是**普通登录用户**自己的记录任务，不需要
 * {@code ROLE_ADMIN}；但 actor/subject 仍然只由 JWT 决定，请求体出现即 400。
 * 浏览器不持有内网令牌，出站断言由 {@link TeamWorkflowClient} 现场签发。</p>
 *
 * <p>写库边界：本控制器**不保存任何餐次**。保存仍走既有饮食接口；这里只做
 * "把已保存餐次的 meal_id 交给协调器继续读快照"，并在转发前校验该餐次
 * 属于当前用户，避免把别人的 meal_id 接进自己的任务。</p>
 *
 * <p>响应只回传白名单字段：不返回 actor 断言、内部令牌、计划全文、角色隐藏
 * 输入与模型推理。</p>
 */
@RestController
@RequestMapping("/api/ai/team/personal/diet")
public class PersonalDietController {

    private static final List<String> RUN_FIELDS = Arrays.asList(
            "run_id", "workflow_id", "status", "display_state", "stage", "entry",
            "subject_id", "message", "error_code", "replayed",
            "created_at", "updated_at", "finished_at", "coordinator",
            "agent_states", "proposal", "pending", "blockers", "meal", "nutrition",
            "missing", "confirmed_items", "notes");

    private static final List<String> STEP_FIELDS = Arrays.asList(
            "step_id", "role_id", "status", "state", "attempt", "task_id",
            "error_code", "error_message", "summary", "has_output");

    private static final List<String> PROPOSAL_FIELDS = Arrays.asList(
            "summary", "impact", "items", "params", "client_token",
            "requires_user_confirm");

    private static final List<String> ITEM_FIELDS = Arrays.asList(
            "food_name", "eat_weight", "food_id", "match", "match_label", "candidates",
            // 估算来源与可选变体：卡片要显示"2个≈100g（估算）"并允许改选
            "amount_text", "unit", "weight_source", "weight_basis", "variants",
            // 自然份量需按食物细分：多规格时由用户在卡上选择，不在后端静默取值
            "needs_portion_confirm", "portion_options");

    private static final List<String> CONTEXT_FIELDS = Arrays.asList(
            "run_id", "step_id", "role_id", "status", "state", "attempt",
            "task_id", "missing", "blockers", "degraded", "error_code", "message");

    private static final List<String> UPSTREAM_FIELDS = Arrays.asList(
            "step_id", "role_id", "task_id", "status", "artifact_digest", "summary");

    private static final List<String> CONFIRMED_FIELDS = Arrays.asList(
            "food_id", "food_name", "eat_weight_g", "weight_source");

    private final TeamWorkflowClient teamWorkflowClient;
    private final DietService dietService;

    public PersonalDietController(TeamWorkflowClient teamWorkflowClient,
                                  DietService dietService) {
        this.teamWorkflowClient = teamWorkflowClient;
        this.dietService = dietService;
    }

    // ---------------- 发起 / 读取 ----------------

    @PostMapping("/runs")
    public ResponseEntity<ApiResponse<Object>> start(
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return badRequest("DIET_REQUEST_INVALID", "请求体必须是 JSON 对象");
        }
        if (containsActor(body)) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        Object message = body.get("message");
        if (!(message instanceof String) || ((String) message).trim().isEmpty()) {
            return badRequest("MESSAGE_REQUIRED", "message 不能为空");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("message", ((String) message).trim());
        Object token = body.get("client_token");
        if (token instanceof String && !((String) token).trim().isEmpty()) {
            payload.put("client_token", ((String) token).trim());
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.startDietRun(actorId, actorId, payload));
    }

    @GetMapping("/runs/latest")
    public ResponseEntity<ApiResponse<Object>> latest(Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.latestDietRun(actorId, actorId));
    }

    @GetMapping("/runs/by-meal/{mealId}")
    public ResponseEntity<ApiResponse<Object>> byMeal(
            @PathVariable("mealId") String mealId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int parsed;
        try {
            parsed = Integer.parseInt(mealId == null ? "" : mealId.trim());
        } catch (NumberFormatException e) {
            return badRequest("MEAL_REQUIRED", "meal_id 必须是正整数");
        }
        if (parsed <= 0) {
            return badRequest("MEAL_REQUIRED", "meal_id 必须是正整数");
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.dietRunByMeal(actorId, actorId, parsed));
    }

    @GetMapping("/runs/{runId}")
    public ResponseEntity<ApiResponse<Object>> status(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.dietRun(actorId, actorId, runId));
    }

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
        return mapStepContext(
                teamWorkflowClient.dietStepContext(actorId, actorId, runId, stepId));
    }

    // ---------------- 确认保存后续跑 / 重试 / 取消 / 恢复 ----------------

    @PostMapping("/runs/{runId}/meal")
    public ResponseEntity<ApiResponse<Object>> attachMeal(
            @PathVariable("runId") String runId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return badRequest("DIET_REQUEST_INVALID", "请求体必须是 JSON 对象");
        }
        if (containsActor(body)) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        Object rawMealId = body.get("meal_id");
        if (!(rawMealId instanceof Number)) {
            return badRequest("MEAL_REQUIRED", "meal_id 必须是正整数");
        }
        int mealId = ((Number) rawMealId).intValue();
        if (mealId <= 0) {
            return badRequest("MEAL_REQUIRED", "meal_id 必须是正整数");
        }
        // 只允许接入当前用户自己的餐次；不存在或不属于本人一律 404。
        if (dietService.analyzeMeal(user.getUserId(), mealId) == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "MEAL_NOT_FOUND", "餐次不存在或无权访问"));
        }
        List<Map<String, Object>> items = new ArrayList<>();
        Object rawItems = body.get("items");
        if (rawItems instanceof List) {
            for (Object row : (List<?>) rawItems) {
                if (row instanceof Map) {
                    @SuppressWarnings("unchecked")
                    Map<String, Object> item = (Map<String, Object>) row;
                    items.add(item);
                }
                if (items.size() >= 50) {
                    break;
                }
            }
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.attachDietMeal(actorId, actorId, runId,
                mealId, items));
    }

    @PostMapping("/runs/{runId}/retry-nutrition")
    public ResponseEntity<ApiResponse<Object>> retryNutrition(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.retryDietNutrition(actorId, actorId, runId));
    }

    @PostMapping("/runs/{runId}/cancel")
    public ResponseEntity<ApiResponse<Object>> cancel(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.cancelDietRun(actorId, actorId, runId));
    }

    @PostMapping("/runs/{runId}/recover")
    public ResponseEntity<ApiResponse<Object>> recover(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.recoverDietRun(actorId, actorId, runId));
    }

    // ---------------- 响应映射 ----------------

    private ResponseEntity<ApiResponse<Object>> mapRun(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (hiddenRun(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "饮食任务不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data == null) {
                return ResponseEntity.ok(ApiResponse.success(null));
            }
            if (data instanceof Map) {
                return ResponseEntity.ok(
                        ApiResponse.success(projectRun((Map<?, ?>) data)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private ResponseEntity<ApiResponse<Object>> mapStepContext(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (hiddenRun(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "饮食任务不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                return ResponseEntity.ok(
                        ApiResponse.success(projectStepContext((Map<?, ?>) data)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    /**
     * 不存在的 run 与越权的 run 对页面必须完全一致：
     * 403 + RUN_FORBIDDEN 也返回 404，避免泄露“存在但无权”。
     */
    private static boolean hiddenRun(int status, Map<String, Object> body) {
        if (status == 404) {
            return true;
        }
        return status == 403 && "RUN_FORBIDDEN".equals(asText(body.get("detail")));
    }

    private ResponseEntity<ApiResponse<Object>> mapError(int status,
                                                         Map<String, Object> body) {
        String detail = asText(body.get("detail"));
        String message = asText(body.get("message"));
        if (detail.startsWith("INTERNAL_") || detail.startsWith("ACTOR_ASSERTION_")) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            ErrorCode.AI_SERVICE_UNAVAILABLE, "饮食服务暂不可用"));
        }
        int httpStatus = (status >= 400 && status <= 599)
                ? status : HttpStatus.BAD_GATEWAY.value();
        String errorCode = detail.isEmpty() ? "DIET_RUN_FAILED" : detail;
        String errorMessage = message.isEmpty() ? "饮食任务处理失败" : message;
        return ResponseEntity.status(httpStatus)
                .body(ApiResponse.error(httpStatus, errorCode, errorMessage));
    }

    private static ResponseEntity<ApiResponse<Object>> upstreamFormatError() {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                        "DIET_RUN_FAILED", "饮食服务返回格式异常"));
    }

    // ---------------- 白名单投影 ----------------

    private static Map<String, Object> projectRun(Map<?, ?> source) {
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : RUN_FIELDS) {
            if (source.containsKey(field)) {
                projected.put(field, source.get(field));
            }
        }
        projected.put("steps", projectList(source.get("steps"), STEP_FIELDS));
        projected.put("proposal", projectProposal(source.get("proposal")));
        return projected;
    }

    private static Map<String, Object> projectProposal(Object raw) {
        if (!(raw instanceof Map)) {
            return null;
        }
        Map<?, ?> proposal = (Map<?, ?>) raw;
        Map<String, Object> projected = pick(proposal, PROPOSAL_FIELDS);
        projected.put("items", projectList(proposal.get("items"), ITEM_FIELDS));
        return projected;
    }

    private static Map<String, Object> projectStepContext(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, CONTEXT_FIELDS);
        projected.put("inputs", source.get("inputs"));
        projected.put("upstream", projectList(source.get("upstream"), UPSTREAM_FIELDS));
        projected.put("confirmed", projectList(source.get("confirmed"), CONFIRMED_FIELDS));
        projected.put("pending", source.get("pending"));
        projected.put("output", source.get("output"));
        return projected;
    }

    private static List<Map<String, Object>> projectList(Object raw, List<String> fields) {
        List<Map<String, Object>> rows = new ArrayList<>();
        if (!(raw instanceof List)) {
            return rows;
        }
        for (Object item : (List<?>) raw) {
            if (item instanceof Map) {
                rows.add(pick(item, fields));
            }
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

    private static boolean containsActor(Map<String, Object> body) {
        return body.containsKey("actor_id") || body.containsKey("actorId")
                || body.containsKey("subject_id") || body.containsKey("subjectId");
    }

    private static ResponseEntity<ApiResponse<Object>> badRequest(String code,
                                                                  String message) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), code, message));
    }

    private static String asText(Object value) {
        return value == null ? "" : String.valueOf(value).trim();
    }
}
