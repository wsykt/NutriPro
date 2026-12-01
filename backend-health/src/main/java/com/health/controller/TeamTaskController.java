package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.security.AccessAction;
import com.health.security.SubjectAccessDecision;
import com.health.service.FamilyRelationService;
import com.health.service.TeamTaskClient;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigDecimal;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 受认证的团队任务提交入口（2026-11-15）。
 *
 * <p>身份边界：{@code actor_id} 只来自 JWT principal，请求体/入站请求头里的
 * 任何操作人信息都明确拒绝（不是静默忽略）。{@code subject_id} 可指定，
 * 但每次都要过 {@link AuthUtil#decide} 的代管动作矩阵。</p>
 *
 * <p>响应只回传白名单字段：不泄露 result / payload / 预算明细 / owner 等。
 * 状态查询查不到任务时统一 404 + 空 data，不区分"不存在"与"无权"。</p>
 */
@RestController
@RequestMapping("/api/ai/team")
public class TeamTaskController {

    private static final String DEFAULT_TASK_TYPE = "team_chain_v1";

    private static final Pattern TASK_ID_PATTERN = Pattern.compile("[A-Za-z0-9_-]{1,128}");

    /** 提交/状态响应允许回传给用户的字段（白名单，顺序即输出顺序） */
    private static final List<String> PROJECTED_FIELDS = Arrays.asList(
            "task_id", "status", "sub_status", "stage", "attempt", "action",
            "retryable", "replayed", "recovered", "error_code", "error_message",
            "created_at", "started_at", "finished_at", "queue_ms", "exec_ms");

    private final FamilyRelationService familyRelationService;
    private final TeamTaskClient teamTaskClient;

    public TeamTaskController(FamilyRelationService familyRelationService,
                              TeamTaskClient teamTaskClient) {
        this.familyRelationService = familyRelationService;
        this.teamTaskClient = teamTaskClient;
    }

    @PostMapping("/tasks")
    public ResponseEntity<ApiResponse<Object>> submit(
            @RequestBody(required = false) Map<String, Object> body,
            @RequestHeader(value = "X-Actor-Id", required = false) String inboundActorId,
            @RequestHeader(value = "X-Actor-Assertion", required = false) String inboundAssertion,
            Authentication authentication) {

        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();

        // 操作人身份头只能由服务端出站时注入；客户端自带即为伪造，明确拒绝
        if (inboundActorId != null || inboundAssertion != null) {
            return badRequest(ErrorCode.ACTOR_HEADER_NOT_ALLOWED,
                    "操作人身份只认登录态，禁止携带 X-Actor-Id / X-Actor-Assertion");
        }
        if (body == null) {
            return badRequest(ErrorCode.TEAM_TASK_INVALID, "请求体不能为空");
        }
        if (body.containsKey("actor_id") || body.containsKey("actorId")) {
            return badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor_id 只能来自登录态，不能在请求体中指定");
        }

        Integer subjectId = parseSubject(body.get("subject_id"), actorId);
        if (subjectId == null) {
            return badRequest(ErrorCode.TEAM_TASK_INVALID, "subject_id 必须是正整数");
        }

        String taskType = parseTaskType(body.get("task_type"));
        if (taskType == null) {
            return badRequest(ErrorCode.TEAM_TASK_INVALID, "task_type 只支持 team_chain_v1");
        }

        Map<String, Object> payload = parsePayload(body.get("payload"));
        if (payload == null) {
            return badRequest(ErrorCode.TEAM_TASK_INVALID, "payload 必须是 JSON 对象");
        }

        Object rawToken = body.get("client_token");
        String clientToken = null;
        if (rawToken != null) {
            if (!(rawToken instanceof String)) {
                return badRequest(ErrorCode.TEAM_TASK_INVALID, "client_token 必须是字符串");
            }
            String value = ((String) rawToken).trim();
            if (!value.isEmpty()) {
                if (value.length() > 128) {
                    return badRequest(ErrorCode.TEAM_TASK_INVALID,
                            "client_token 长度必须在 1-128 字符之间");
                }
                clientToken = value;
            }
        }

        SubjectAccessDecision decision =
                AuthUtil.decide(actorId, subjectId, AccessAction.WRITE, familyRelationService);
        if (!decision.isAllowed()) {
            return AuthUtil.denied(decision);
        }

        // 转发体只含数据字段：actor 永远不进入 body
        Map<String, Object> forwardBody = new LinkedHashMap<>();
        forwardBody.put("subject_id", subjectId);
        forwardBody.put("task_type", taskType);
        forwardBody.put("payload", payload);
        if (clientToken != null) {
            forwardBody.put("client_token", clientToken);
        }

        return mapUpstream(teamTaskClient.submit(actorId, subjectId, forwardBody), false);
    }

    @GetMapping("/tasks/{taskId}")
    public ResponseEntity<ApiResponse<Object>> status(@PathVariable("taskId") String taskId,
                                                      Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (taskId == null || !TASK_ID_PATTERN.matcher(taskId).matches()) {
            return badRequest(ErrorCode.TEAM_TASK_INVALID, "任务标识不合法");
        }
        int actorId = user.getUserId();
        // subject 传 actor：状态查询只按 actor 归属判定，不查他人任务
        return mapUpstream(teamTaskClient.status(actorId, actorId, taskId), true);
    }

    // ---------------- 入参解析 ----------------

    private static Integer parseSubject(Object raw, int actorId) {
        if (raw == null) {
            return actorId;
        }
        if (!(raw instanceof Number)) {
            return null;
        }
        try {
            int value = new BigDecimal(raw.toString()).intValueExact();
            return value >= 1 ? value : null;
        } catch (ArithmeticException e) {
            return null;
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static String parseTaskType(Object raw) {
        String taskType = DEFAULT_TASK_TYPE;
        if (raw != null) {
            if (!(raw instanceof String)) {
                return null;
            }
            String value = ((String) raw).trim();
            if (!value.isEmpty()) {
                taskType = value;
            }
        }
        return DEFAULT_TASK_TYPE.equals(taskType) ? taskType : null;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> parsePayload(Object raw) {
        if (raw == null) {
            return new LinkedHashMap<>();
        }
        if (!(raw instanceof Map)) {
            return null;
        }
        return (Map<String, Object>) raw;
    }

    // ---------------- 上游响应映射 ----------------

    private ResponseEntity<ApiResponse<Object>> mapUpstream(
            TeamTaskClient.UpstreamResponse upstream, boolean statusQuery) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();

        if (statusQuery && isNotFound(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            ErrorCode.TASK_NOT_FOUND, "任务不存在或无权访问"));
        }

        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data instanceof Map) {
                return ResponseEntity.ok(ApiResponse.success(project(data)));
            }
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                            ErrorCode.TEAM_TASK_FAILED, "团队任务服务返回格式异常"));
        }

        String detail = asText(body.get("detail"));
        String message = asText(body.get("message"));

        // 内部鉴权细节不外泄：对前端统一表现为服务暂不可用
        if (detail.startsWith("INTERNAL_") || detail.startsWith("ACTOR_ASSERTION_")) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            ErrorCode.AI_SERVICE_UNAVAILABLE, "团队任务服务暂不可用"));
        }

        int httpStatus = (status >= 400 && status <= 599) ? status : HttpStatus.BAD_GATEWAY.value();
        String errorCode = detail.isEmpty() ? ErrorCode.TEAM_TASK_FAILED : detail;
        String errorMessage = message.isEmpty() ? "团队任务执行失败" : message;
        return ResponseEntity.status(httpStatus)
                .body(ApiResponse.error(httpStatus, errorCode, errorMessage));
    }

    private static boolean isNotFound(int status, Map<String, Object> body) {
        if (status == 404) {
            return true;
        }
        if (Boolean.FALSE.equals(body.get("found"))) {
            return true;
        }
        Object data = body.get("data");
        return data instanceof Map && Boolean.FALSE.equals(((Map<?, ?>) data).get("found"));
    }

    /** 白名单投影：剥离 result / payload / budget / owner_* / result_path 等。 */
    @SuppressWarnings("unchecked")
    private static Map<String, Object> project(Object data) {
        Map<String, Object> source = (Map<String, Object>) data;
        Map<String, Object> projected = new LinkedHashMap<>();
        for (String field : PROJECTED_FIELDS) {
            if (source.containsKey(field)) {
                projected.put(field, source.get(field));
            }
        }
        return projected;
    }

    private static String asText(Object value) {
        return value == null ? "" : String.valueOf(value).trim();
    }

    private static ResponseEntity<ApiResponse<Object>> badRequest(String errorCode, String message) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), errorCode, message));
    }
}
