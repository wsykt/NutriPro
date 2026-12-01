package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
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
 * 个人饮食建议入口（2026-11-22，第二阶段）。
 *
 * <p>链路：知衡 → 按需读档案 → 膳计出候选 → 服务端安全规则 → 用户查看候选。
 * 本控制器**没有餐次写入端点**：候选不会自动保存成餐次，也不会替换用户
 * 已选食物；用户采纳后仍走既有的饮食记录接口。</p>
 *
 * <p>采纳端点只把用户明确补充的长期偏好落成 pending 记忆候选，不写记忆事实；
 * 候选需用户在记忆面板确认后才生效。</p>
 *
 * <p>安全判定由 ai_service 的服务端规则完成；这里只做登录态、错误码映射与
 * 白名单投影。不存在与越权的 run 一律 404 {@code RUN_NOT_FOUND}，不泄露
 * “存在但无权”。</p>
 */
@RestController
@RequestMapping("/api/ai/team/personal/advice")
public class PersonalAdviceController {

    private static final List<String> RUN_FIELDS = Arrays.asList(
            "run_id", "workflow_id", "status", "display_state", "stage", "entry",
            "subject_id", "message", "error_code", "replayed",
            "created_at", "updated_at", "finished_at", "coordinator",
            "agent_states", "candidates", "safety", "high_risk", "limitations",
            "profile", "layers", "notes", "evidence", "goal", "candidate_count",
            "dispatched_roles", "recovery");

    private static final List<String> STEP_FIELDS = Arrays.asList(
            "step_id", "role_id", "status", "state", "attempt", "task_id",
            "error_code", "error_message", "summary", "has_output");

    private static final List<String> CANDIDATE_FIELDS = Arrays.asList(
            "candidate_id", "meal", "food", "portion", "weight_g", "nutrients",
            "basis", "blocked", "conflict_ids", "safety_basis");

    private static final List<String> CONTEXT_FIELDS = Arrays.asList(
            "run_id", "step_id", "role_id", "status", "state", "attempt",
            "task_id", "missing", "error_code", "message");

    private static final List<String> ADOPT_FIELDS = Arrays.asList(
            "run_id", "workflow_id", "subject_id", "adopted", "idempotent",
            "source");

    private static final List<String> MEMORY_CANDIDATE_FIELDS = Arrays.asList(
            "offered", "stored", "candidate_ids", "refused", "auto_write");

    private final TeamWorkflowClient teamWorkflowClient;

    public PersonalAdviceController(TeamWorkflowClient teamWorkflowClient) {
        this.teamWorkflowClient = teamWorkflowClient;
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
            return badRequest("ADVICE_REQUEST_INVALID", "请求体必须是 JSON 对象");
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
        Object goal = body.get("goal");
        if (goal != null && !(goal instanceof String)) {
            return badRequest("GOAL_INVALID", "goal 必须是字符串");
        }
        if (goal instanceof String && !((String) goal).trim().isEmpty()) {
            payload.put("goal", ((String) goal).trim());
        }
        Object token = body.get("client_token");
        if (token instanceof String && !((String) token).trim().isEmpty()) {
            payload.put("client_token", ((String) token).trim());
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.startAdviceRun(actorId, actorId, payload));
    }

    @GetMapping("/runs/latest")
    public ResponseEntity<ApiResponse<Object>> latest(Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.latestAdviceRun(actorId, actorId));
    }

    @GetMapping("/runs/{runId}")
    public ResponseEntity<ApiResponse<Object>> status(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.adviceRun(actorId, actorId, runId));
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
                teamWorkflowClient.adviceStepContext(actorId, actorId, runId, stepId));
    }

    // ---------------- 采纳（只落记忆候选） / 取消 / 恢复 ----------------

    @PostMapping("/runs/{runId}/adopt")
    public ResponseEntity<ApiResponse<Object>> adopt(
            @PathVariable("runId") String runId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return badRequest("ADVICE_ADOPT_INVALID", "请求体必须是 JSON 对象");
        }
        if (containsActor(body)) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        Object text = body.get("text");
        if (!(text instanceof String) || ((String) text).trim().isEmpty()) {
            return badRequest("ADOPT_TEXT_REQUIRED", "text 不能为空");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("text", ((String) text).trim());
        Object conversationId = body.get("conversation_id");
        if (conversationId instanceof String
                && !((String) conversationId).trim().isEmpty()) {
            payload.put("conversation_id", ((String) conversationId).trim());
        }
        Object turnSeq = body.get("turn_seq");
        if (turnSeq != null) {
            Long parsed = asNonNegativeInt(turnSeq);
            if (parsed == null) {
                return badRequest("TURN_SEQ_INVALID", "turn_seq 必须是非负整数");
            }
            payload.put("turn_seq", parsed);
        }
        int actorId = user.getUserId();
        return mapAdopt(teamWorkflowClient.adoptAdviceRun(actorId, actorId, runId, payload));
    }

    @PostMapping("/runs/{runId}/cancel")
    public ResponseEntity<ApiResponse<Object>> cancel(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.cancelAdviceRun(actorId, actorId, runId));
    }

    @PostMapping("/runs/{runId}/recover")
    public ResponseEntity<ApiResponse<Object>> recover(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return mapRun(teamWorkflowClient.recoverAdviceRun(actorId, actorId, runId));
    }

    // ---------------- 响应映射 ----------------

    private ResponseEntity<ApiResponse<Object>> mapRun(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (hiddenRun(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "建议任务不存在或无权访问"));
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
                            "RUN_NOT_FOUND", "建议任务不存在或无权访问"));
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

    private ResponseEntity<ApiResponse<Object>> mapAdopt(
            TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (hiddenRun(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "建议任务不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                return ResponseEntity.ok(
                        ApiResponse.success(projectAdopt((Map<?, ?>) data)));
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
                            ErrorCode.AI_SERVICE_UNAVAILABLE, "建议服务暂不可用"));
        }
        int httpStatus = (status >= 400 && status <= 599)
                ? status : HttpStatus.BAD_GATEWAY.value();
        String errorCode = detail.isEmpty() ? "ADVICE_RUN_FAILED" : detail;
        String errorMessage = message.isEmpty() ? "饮食建议任务处理失败" : message;
        return ResponseEntity.status(httpStatus)
                .body(ApiResponse.error(httpStatus, errorCode, errorMessage));
    }

    private static ResponseEntity<ApiResponse<Object>> upstreamFormatError() {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                        "ADVICE_RUN_FAILED", "建议服务返回格式异常"));
    }

    // ---------------- 白名单投影 ----------------

    private static Map<String, Object> projectRun(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, RUN_FIELDS);
        projected.put("steps", projectList(source.get("steps"), STEP_FIELDS));
        projected.put("candidates", projectList(source.get("candidates"),
                CANDIDATE_FIELDS));
        return projected;
    }

    private static Map<String, Object> projectStepContext(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, CONTEXT_FIELDS);
        projected.put("inputs", source.get("inputs"));
        projected.put("output", source.get("output"));
        projected.put("missing", source.get("missing"));
        return projected;
    }

    private static Map<String, Object> projectAdopt(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, ADOPT_FIELDS);
        Object candidates = source.get("memory_candidates");
        if (candidates instanceof Map) {
            Map<String, Object> summary = pick(candidates, MEMORY_CANDIDATE_FIELDS);
            projected.put("memory_candidates", summary);
        }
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

    /** JSON 数字转非负整数；小数、负数、布尔与非数字一律视为非法。 */
    private static Long asNonNegativeInt(Object value) {
        if (value instanceof Boolean || !(value instanceof Number)) {
            return null;
        }
        double raw = ((Number) value).doubleValue();
        if (raw < 0 || raw != Math.rint(raw) || raw > Integer.MAX_VALUE) {
            return null;
        }
        return (long) raw;
    }
}
