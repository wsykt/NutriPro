package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.service.TeamTaskClient;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import java.time.LocalDate;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 个人周报 HTTP 入口的公共校验、白名单投影与错误映射（2026-11-29）。
 *
 * <p>周报是独立 workflow run，不经过文章协调器；这里只做登录态之后的
 * 请求体校验和响应投影，授权判定仍由调用方（本人或 relationId）完成。</p>
 */
final class WeeklyRunHttpSupport {

    static final String WORKFLOW_ID = "personal_weekly_report";

    private static final List<String> ALLOWED_BODY_FIELDS =
            Arrays.asList("timezone", "end_date");
    private static final List<String> RUN_FIELDS =
            Arrays.asList("run_id", "workflow_id", "status");
    private static final List<String> PERIOD_FIELDS =
            Arrays.asList("since", "until", "window_days", "timezone");
    private static final List<String> STEP_FIELDS =
            Arrays.asList("step_id", "status", "error_code");
    private static final List<String> RESULT_FIELDS =
            Arrays.asList("report", "coverage", "data_quality");

    private WeeklyRunHttpSupport() {
    }

    static final class WeeklyRequestException extends RuntimeException {
        private final String code;

        WeeklyRequestException(String code, String message) {
            super(message);
            this.code = code;
        }

        String getCode() {
            return code;
        }
    }

    /**
     * 只接受 timezone 与 end_date；actor/subject 与未知字段一律拒绝，
     * 避免浏览器把归属人夹带进任务。
     */
    static Map<String, Object> payload(Map<String, Object> body) {
        for (String key : body.keySet()) {
            if (!ALLOWED_BODY_FIELDS.contains(key)) {
                throw new WeeklyRequestException("WEEKLY_REQUEST_INVALID",
                        "不支持的字段：" + key);
            }
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        Object timezone = body.get("timezone");
        if (timezone != null) {
            if (!(timezone instanceof String)) {
                throw new WeeklyRequestException("WEEKLY_REQUEST_INVALID",
                        "timezone 必须是字符串");
            }
            String text = ((String) timezone).trim();
            if (text.isEmpty() || text.length() > 100) {
                throw new WeeklyRequestException("WEEKLY_PERIOD_INVALID",
                        "请输入有效的 IANA 时区");
            }
            payload.put("timezone", text);
        }
        Object endDate = body.get("end_date");
        if (endDate != null) {
            if (!(endDate instanceof String)) {
                throw new WeeklyRequestException("WEEKLY_PERIOD_INVALID",
                        "end_date 格式应为 yyyy-MM-dd");
            }
            String text = ((String) endDate).trim();
            try {
                LocalDate.parse(text);
            } catch (DateTimeParseException e) {
                throw new WeeklyRequestException("WEEKLY_PERIOD_INVALID",
                        "end_date 格式应为 yyyy-MM-dd");
            }
            payload.put("end_date", text);
        }
        return payload;
    }

    static boolean containsActor(Map<String, Object> body) {
        return body.containsKey("actor_id") || body.containsKey("actorId")
                || body.containsKey("subject_id") || body.containsKey("subjectId");
    }

    static ResponseEntity<ApiResponse<Object>> badRequest(String code, String message) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), code, message));
    }

    static ResponseEntity<ApiResponse<Object>> map(TeamTaskClient.UpstreamResponse upstream) {
        int status = upstream.getStatus();
        Map<String, Object> body = upstream.getBody();
        if (hiddenRun(status, body)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(),
                            "RUN_NOT_FOUND", "周报任务不存在或无权访问"));
        }
        if (status >= 200 && status < 300) {
            Object data = body.get("data");
            if (data == null) {
                return ResponseEntity.ok(ApiResponse.success(null));
            }
            if (data instanceof Map) {
                return ResponseEntity.ok(ApiResponse.success(project((Map<?, ?>) data)));
            }
            return upstreamFormatError();
        }
        return mapError(status, body);
    }

    private static boolean hiddenRun(int status, Map<String, Object> body) {
        if (status == 404) {
            return true;
        }
        return status == 403 && "RUN_FORBIDDEN".equals(asText(body.get("detail")));
    }

    private static ResponseEntity<ApiResponse<Object>> mapError(int status,
                                                                 Map<String, Object> body) {
        String detail = asText(body.get("detail"));
        String message = asText(body.get("message"));
        if (detail.startsWith("INTERNAL_") || detail.startsWith("ACTOR_ASSERTION_")) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            "AI_SERVICE_UNAVAILABLE", "周报服务暂不可用"));
        }
        int httpStatus = (status >= 400 && status <= 599)
                ? status : HttpStatus.BAD_GATEWAY.value();
        String errorCode = detail.isEmpty() ? "WEEKLY_RUN_FAILED" : detail;
        String errorMessage = message.isEmpty() ? "周报任务处理失败" : message;
        return ResponseEntity.status(httpStatus)
                .body(ApiResponse.error(httpStatus, errorCode, errorMessage));
    }

    private static ResponseEntity<ApiResponse<Object>> upstreamFormatError() {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                        "WEEKLY_RUN_FAILED", "周报服务返回格式异常"));
    }

    private static Map<String, Object> project(Map<?, ?> source) {
        Map<String, Object> projected = pick(source, RUN_FIELDS);
        Object period = source.get("period");
        projected.put("period", period instanceof Map
                ? pick(period, PERIOD_FIELDS) : null);
        projected.put("steps", projectList(source.get("steps"), STEP_FIELDS));
        Object result = source.get("result");
        projected.put("result", result instanceof Map
                ? pick(result, RESULT_FIELDS) : null);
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

    private static String asText(Object value) {
        return value == null ? "" : String.valueOf(value).trim();
    }
}
