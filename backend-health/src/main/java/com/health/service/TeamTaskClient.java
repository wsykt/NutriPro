package com.health.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.RestClientConfig;
import com.health.config.TraceIdFilter;
import com.health.util.ErrorCode;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Service;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.util.UriComponentsBuilder;

import java.io.IOException;
import java.net.URI;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 团队任务服务（ai_service）出站客户端。
 *
 * <p>身份不使用入站请求头：每次调用都用 {@link TeamActorAssertion} 现场签发
 * 短时断言，只带 {@code X-Actor-Assertion}；内部令牌与 traceId 由已有的
 * {@code TracePropagationInterceptor} 自动补齐。入站请求头一律不转发。</p>
 */
@Service
public class TeamTaskClient {

    private static final Logger log = LoggerFactory.getLogger(TeamTaskClient.class);

    private static final String ACTOR_ASSERTION_HEADER = "X-Actor-Assertion";

    /** 任务标识只允许这些字符，避免路径注入 */
    private static final Pattern TASK_ID_PATTERN = Pattern.compile("[A-Za-z0-9_-]{1,128}");

    private final RestTemplate restTemplate;
    private final RestClientConfig restClientConfig;
    private final TeamActorAssertion actorAssertion;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public TeamTaskClient(@Qualifier("aiRestTemplate") RestTemplate restTemplate,
                          RestClientConfig restClientConfig,
                          TeamActorAssertion actorAssertion) {
        this.restTemplate = restTemplate;
        this.restClientConfig = restClientConfig;
        this.actorAssertion = actorAssertion;
    }

    /** 提交团队任务；上游状态码与响应体原样带回，由调用方映射。 */
    public UpstreamResponse submit(int actorId, int subjectId, Map<String, Object> body) {
        String url = restClientConfig.getAiBaseUrl() + "/team/tasks";
        try {
            // 断言签发也在 try 内：内部令牌未配置时必须 fail-closed 成 503，
            // 不能把 IllegalStateException 漏给上层变成 500。
            HttpEntity<Map<String, Object>> entity =
                    new HttpEntity<>(body, headers(actorId, subjectId));
            ResponseEntity<String> response =
                    restTemplate.exchange(url, HttpMethod.POST, entity, String.class);
            return new UpstreamResponse(response.getStatusCodeValue(), parseBody(response.getBody()));
        } catch (HttpStatusCodeException e) {
            return new UpstreamResponse(e.getRawStatusCode(), parseBodyQuietly(e.getResponseBodyAsString()));
        } catch (ResourceAccessException e) {
            log.warn("团队任务服务不可达: {}", e.getMessage());
            return unavailable();
        } catch (IllegalStateException e) {
            log.warn("团队任务出站断言不可用: {}", e.getMessage());
            return unavailable();
        } catch (IOException e) {
            log.warn("团队任务服务响应解析失败: {}", e.getMessage());
            return unavailable();
        } catch (Exception e) {
            log.warn("团队任务提交失败: {}", e.getMessage());
            return unavailable();
        }
    }

    /** 查询任务状态；subject 固定为 actor（用户入口只允许查自己发起的任务）。 */
    public UpstreamResponse status(int actorId, int subjectId, String taskId) {
        if (taskId == null || !TASK_ID_PATTERN.matcher(taskId).matches()) {
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("success", false);
            body.put("code", 400);
            body.put("message", "任务标识不合法");
            body.put("detail", ErrorCode.TEAM_TASK_INVALID);
            return new UpstreamResponse(400, body);
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl() + "/team/tasks/" + taskId)
                .build()
                .encode()
                .toUri();
        try {
            HttpEntity<Void> entity = new HttpEntity<>(headers(actorId, subjectId));
            ResponseEntity<String> response =
                    restTemplate.exchange(uri, HttpMethod.GET, entity, String.class);
            return new UpstreamResponse(response.getStatusCodeValue(), parseBody(response.getBody()));
        } catch (HttpStatusCodeException e) {
            return new UpstreamResponse(e.getRawStatusCode(), parseBodyQuietly(e.getResponseBodyAsString()));
        } catch (ResourceAccessException e) {
            log.warn("团队任务服务不可达: {}", e.getMessage());
            return unavailable();
        } catch (IllegalStateException e) {
            log.warn("团队任务出站断言不可用: {}", e.getMessage());
            return unavailable();
        } catch (IOException e) {
            log.warn("团队任务服务响应解析失败: {}", e.getMessage());
            return unavailable();
        } catch (Exception e) {
            log.warn("团队任务状态查询失败: {}", e.getMessage());
            return unavailable();
        }
    }

    /** 每次新建请求头：不转发任何入站请求头，只带本次签发的断言。 */
    private HttpHeaders headers(int actorId, int subjectId) {
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        headers.set(ACTOR_ASSERTION_HEADER,
                actorAssertion.mint(actorId, subjectId, MDC.get(TraceIdFilter.TRACE_ID_MDC)));
        return headers;
    }

    private Map<String, Object> parseBody(String raw) throws IOException {
        if (raw == null || raw.trim().isEmpty()) {
            return new LinkedHashMap<>();
        }
        Map<String, Object> parsed =
                objectMapper.readValue(raw, new TypeReference<Map<String, Object>>() { });
        return parsed == null ? new LinkedHashMap<String, Object>() : parsed;
    }

    /** 上游错误体不保证是 JSON：解析失败时退化为空 map，保留原始状态码。 */
    private Map<String, Object> parseBodyQuietly(String raw) {
        try {
            return parseBody(raw);
        } catch (Exception e) {
            return new LinkedHashMap<>();
        }
    }

    private static UpstreamResponse unavailable() {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", false);
        body.put("code", 503);
        body.put("message", "团队任务服务暂不可用");
        body.put("detail", ErrorCode.AI_SERVICE_UNAVAILABLE);
        return new UpstreamResponse(503, body);
    }

    /** 上游响应：status 与 body 原样保留，映射交给 Controller。 */
    public static final class UpstreamResponse {

        private final int status;
        private final Map<String, Object> body;

        public UpstreamResponse(int status, Map<String, Object> body) {
            this.status = status;
            this.body = body == null ? new LinkedHashMap<String, Object>() : body;
        }

        public int getStatus() {
            return status;
        }

        public Map<String, Object> getBody() {
            return body;
        }
    }
}
