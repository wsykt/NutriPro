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
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 工作流客户端（2026-11-16）。
 *
 * <p>办公室页面的目录与状态读取是只读投影；提交与恢复是隔离管理试点入口，
 * 只由 {@code TeamWorkflowController} 在 {@code ROLE_ADMIN} 下调用。浏览器
 * 不持有内网令牌：身份由 JWT 登录态决定，出站时现场签发
 * {@code X-Actor-Assertion}，内部令牌由 TracePropagationInterceptor 补齐。</p>
 */
@Service
public class TeamWorkflowClient {

    private static final Logger log = LoggerFactory.getLogger(TeamWorkflowClient.class);

    private static final String ACTOR_ASSERTION_HEADER = "X-Actor-Assertion";

    /** run_id 由服务端生成（十六进制），这里限制字符集避免路径注入 */
    private static final Pattern RUN_ID_PATTERN = Pattern.compile("[A-Za-z0-9_-]{1,128}");

    /** step_id 由工作流定义给出（如 research / verification） */
    private static final Pattern STEP_ID_PATTERN = Pattern.compile("[A-Za-z0-9_.-]{1,64}");

    /** claim_id 由核查产物给出；允许冒号/短横线，仍限制字符集避免路径注入 */
    private static final Pattern CLAIM_ID_PATTERN = Pattern.compile("[A-Za-z0-9_.:-]{1,128}");

    private final RestTemplate restTemplate;
    private final RestClientConfig restClientConfig;
    private final TeamActorAssertion actorAssertion;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public TeamWorkflowClient(@Qualifier("aiRestTemplate") RestTemplate restTemplate,
                              RestClientConfig restClientConfig,
                              TeamActorAssertion actorAssertion) {
        this.restTemplate = restTemplate;
        this.restClientConfig = restClientConfig;
        this.actorAssertion = actorAssertion;
    }

    /** 读取工作流目录；关闭的工作流也会返回，enabled=false 由前端如实展示。 */
    public TeamTaskClient.UpstreamResponse catalog(int actorId, int subjectId) {
        String url = restClientConfig.getAiBaseUrl() + "/team/workflows/catalog";
        try {
            HttpEntity<Void> entity = new HttpEntity<>(headers(actorId, subjectId));
            ResponseEntity<String> response =
                    restTemplate.exchange(url, HttpMethod.GET, entity, String.class);
            return new TeamTaskClient.UpstreamResponse(
                    response.getStatusCodeValue(), parseBody(response.getBody()));
        } catch (HttpStatusCodeException e) {
            return new TeamTaskClient.UpstreamResponse(
                    e.getRawStatusCode(), parseBodyQuietly(e.getResponseBodyAsString()));
        } catch (ResourceAccessException e) {
            log.warn("工作流服务不可达: {}", e.getMessage());
            return unavailable();
        } catch (IllegalStateException e) {
            log.warn("工作流出站断言不可用: {}", e.getMessage());
            return unavailable();
        } catch (IOException e) {
            log.warn("工作流服务响应解析失败: {}", e.getMessage());
            return unavailable();
        } catch (Exception e) {
            log.warn("工作流目录查询失败: {}", e.getMessage());
            return unavailable();
        }
    }

    /** 按 run_id 读取状态；subject 固定为 actor（用户入口只读自己发起的 run）。 */
    public TeamTaskClient.UpstreamResponse status(int actorId, int subjectId, String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("success", false);
            body.put("code", 400);
            body.put("message", "run_id 不合法");
            body.put("detail", ErrorCode.WORKFLOW_RUN_INVALID);
            return new TeamTaskClient.UpstreamResponse(400, body);
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl() + "/team/workflows/runs/" + runId)
                .build()
                .encode()
                .toUri();
        return get(uri, actorId, subjectId, "工作流状态查询");
    }

    /**
     * 读取单个步骤的真实上下文（只读）。
     *
     * <p>step_id 与 run_id 同样限制字符集；非法值在本地短路成 400，
     * 不去探测上游是否存在该步骤。</p>
     */
    public TeamTaskClient.UpstreamResponse stepContext(int actorId, int subjectId,
                                                       String runId, String stepId) {
        if (stepId == null || !STEP_ID_PATTERN.matcher(stepId).matches()) {
            return invalid("step_id 不合法");
        }
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl()
                        + "/team/workflows/runs/" + runId + "/steps/" + stepId + "/context")
                .build()
                .encode()
                .toUri();
        return get(uri, actorId, subjectId, "工作流步骤上下文查询");
    }

    private TeamTaskClient.UpstreamResponse get(URI uri, int actorId, int subjectId,
                                                String label) {
        try {
            HttpEntity<Void> entity = new HttpEntity<>(headers(actorId, subjectId));
            ResponseEntity<String> response =
                    restTemplate.exchange(uri, HttpMethod.GET, entity, String.class);
            return new TeamTaskClient.UpstreamResponse(
                    response.getStatusCodeValue(), parseBody(response.getBody()));
        } catch (HttpStatusCodeException e) {
            return new TeamTaskClient.UpstreamResponse(
                    e.getRawStatusCode(), parseBodyQuietly(e.getResponseBodyAsString()));
        } catch (ResourceAccessException e) {
            log.warn("工作流服务不可达: {}", e.getMessage());
            return unavailable();
        } catch (IllegalStateException e) {
            log.warn("工作流出站断言不可用: {}", e.getMessage());
            return unavailable();
        } catch (IOException e) {
            log.warn("工作流服务响应解析失败: {}", e.getMessage());
            return unavailable();
        } catch (Exception e) {
            log.warn("{}失败: {}", label, e.getMessage());
            return unavailable();
        }
    }

    private static TeamTaskClient.UpstreamResponse invalid(String message) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", false);
        body.put("code", 400);
        body.put("message", message);
        body.put("detail", ErrorCode.WORKFLOW_RUN_INVALID);
        return new TeamTaskClient.UpstreamResponse(400, body);
    }

    /**
     * 提交一份受限计划。只由管理入口调用；actor/subject 由 JWT 登录态决定，
     * 请求体只携带 plan 与 client_token，证据可见集由 Python 服务端解析。
     */
    public TeamTaskClient.UpstreamResponse submit(int actorId, int subjectId,
                                                  Map<String, Object> payload) {
        String url = restClientConfig.getAiBaseUrl() + "/team/workflows/admin/runs";
        return post(url, actorId, subjectId, payload);
    }

    /** 中断/重启后恢复同一个 run；重复调用只复用已成功步骤。 */
    public TeamTaskClient.UpstreamResponse recover(int actorId, int subjectId, String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("success", false);
            body.put("code", 400);
            body.put("message", "run_id 不合法");
            body.put("detail", ErrorCode.WORKFLOW_RUN_INVALID);
            return new TeamTaskClient.UpstreamResponse(400, body);
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl()
                        + "/team/workflows/admin/runs/" + runId + "/recover")
                .build()
                .encode()
                .toUri();
        return post(uri, actorId, subjectId, new LinkedHashMap<>());
    }

    /** 逐论断审核视图（管理端只读）。 */
    public TeamTaskClient.UpstreamResponse reviewPacket(int actorId, int subjectId,
                                                       String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl()
                        + "/team/workflows/admin/runs/" + runId + "/review-packet")
                .build()
                .encode()
                .toUri();
        return get(uri, actorId, subjectId, "逐论断审核视图查询");
    }

    /** 记录单个论断的采用/驳回；只由 ROLE_ADMIN 入口调用。 */
    public TeamTaskClient.UpstreamResponse reviewClaim(int actorId, int subjectId,
                                                       String runId, String claimId,
                                                       Map<String, Object> payload) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        if (claimId == null || !CLAIM_ID_PATTERN.matcher(claimId).matches()) {
            return invalid("claim_id 不合法");
        }
        URI uri = UriComponentsBuilder
                .fromHttpUrl(restClientConfig.getAiBaseUrl()
                        + "/team/workflows/admin/runs/" + runId
                        + "/claims/" + claimId + "/review")
                .build()
                .encode()
                .toUri();
        return post(uri, actorId, subjectId, payload);
    }

    private TeamTaskClient.UpstreamResponse post(String url, int actorId, int subjectId,
                                                 Map<String, Object> payload) {
        return post(URI.create(url), actorId, subjectId, payload);
    }

    // ---------------- 个人饮食多 Agent（2026-11-17） ----------------

    /** 发起一次饮食记录与分析 run；返回 食记 的真实解析结果与等待项。 */
    public TeamTaskClient.UpstreamResponse startDietRun(int actorId, int subjectId,
                                                        Map<String, Object> payload) {
        return post(restClientConfig.getAiBaseUrl() + "/team/personal/diet/runs",
                actorId, subjectId, payload);
    }

    /** 当前账号最近一条饮食 run；没有时上游返回 data=null。 */
    public TeamTaskClient.UpstreamResponse latestDietRun(int actorId, int subjectId) {
        return get(URI.create(restClientConfig.getAiBaseUrl()
                + "/team/personal/diet/runs/latest"), actorId, subjectId, "饮食任务查询");
    }

    public TeamTaskClient.UpstreamResponse dietRun(int actorId, int subjectId,
                                                   String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return get(URI.create(restClientConfig.getAiBaseUrl()
                + "/team/personal/diet/runs/" + runId), actorId, subjectId, "饮食任务查询");
    }

    /** 从已保存餐次反查对应 run；不存在与越权由上游同为 404。 */
    public TeamTaskClient.UpstreamResponse dietRunByMeal(int actorId, int subjectId,
                                                         int mealId) {
        return get(URI.create(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/by-meal/" + mealId),
                actorId, subjectId, "饮食任务查询");
    }

    public TeamTaskClient.UpstreamResponse dietStepContext(int actorId, int subjectId,
                                                           String runId, String stepId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        if (stepId == null || !STEP_ID_PATTERN.matcher(stepId).matches()) {
            return invalid("step_id 不合法");
        }
        return get(URI.create(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/" + runId + "/steps/" + stepId + "/context"),
                actorId, subjectId, "饮食步骤上下文查询");
    }

    /** 用户已在确认卡保存成功：回传 meal_id 让 量衡 只读快照。 */
    public TeamTaskClient.UpstreamResponse attachDietMeal(int actorId, int subjectId,
                                                          String runId, int mealId) {
        return attachDietMeal(actorId, subjectId, runId, mealId, null);
    }

    /**
     * 附带卡上最终确认值（含估算/用户指定来源）：只进任务审计，不参与写库。
     */
    public TeamTaskClient.UpstreamResponse attachDietMeal(int actorId, int subjectId,
                                                          String runId, int mealId,
                                                          List<Map<String, Object>> items) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("meal_id", mealId);
        if (items != null && !items.isEmpty()) {
            payload.put("items", items);
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/" + runId + "/meal",
                actorId, subjectId, payload);
    }

    public TeamTaskClient.UpstreamResponse retryDietNutrition(int actorId, int subjectId,
                                                              String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/" + runId + "/retry-nutrition",
                actorId, subjectId, new LinkedHashMap<>());
    }

    public TeamTaskClient.UpstreamResponse cancelDietRun(int actorId, int subjectId,
                                                         String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/" + runId + "/cancel",
                actorId, subjectId, new LinkedHashMap<>());
    }

    public TeamTaskClient.UpstreamResponse recoverDietRun(int actorId, int subjectId,
                                                          String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/diet/runs/" + runId + "/recover",
                actorId, subjectId, new LinkedHashMap<>());
    }

    // ---------------- 个人饮食建议（2026-11-22，只读候选） ----------------

    public TeamTaskClient.UpstreamResponse startAdviceRun(int actorId, int subjectId,
                                                          Map<String, Object> payload) {
        return post(restClientConfig.getAiBaseUrl() + "/team/personal/advice/runs",
                actorId, subjectId, payload);
    }

    public TeamTaskClient.UpstreamResponse latestAdviceRun(int actorId, int subjectId) {
        return get(URI.create(restClientConfig.getAiBaseUrl()
                + "/team/personal/advice/runs/latest"), actorId, subjectId, "饮食建议查询");
    }

    public TeamTaskClient.UpstreamResponse adviceRun(int actorId, int subjectId,
                                                     String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return get(URI.create(restClientConfig.getAiBaseUrl()
                        + "/team/personal/advice/runs/" + runId),
                actorId, subjectId, "饮食建议查询");
    }

    public TeamTaskClient.UpstreamResponse adviceStepContext(int actorId, int subjectId,
                                                             String runId, String stepId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        if (stepId == null || !STEP_ID_PATTERN.matcher(stepId).matches()) {
            return invalid("step_id 不合法");
        }
        return get(URI.create(restClientConfig.getAiBaseUrl()
                        + "/team/personal/advice/runs/" + runId
                        + "/steps/" + stepId + "/context"),
                actorId, subjectId, "饮食建议步骤上下文查询");
    }

    public TeamTaskClient.UpstreamResponse cancelAdviceRun(int actorId, int subjectId,
                                                           String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/advice/runs/" + runId + "/cancel",
                actorId, subjectId, new LinkedHashMap<>());
    }

    public TeamTaskClient.UpstreamResponse recoverAdviceRun(int actorId, int subjectId,
                                                            String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/advice/runs/" + runId + "/recover",
                actorId, subjectId, new LinkedHashMap<>());
    }

    /** 采纳建议后的明确补充：只落 pending 记忆候选，不写记忆事实、不写餐次。 */
    public TeamTaskClient.UpstreamResponse adoptAdviceRun(int actorId, int subjectId,
                                                          String runId,
                                                          Map<String, Object> payload) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/advice/runs/" + runId + "/adopt",
                actorId, subjectId, payload);
    }

    // ---------------- 个人独立周报（2026-11-29） ----------------

    /** 发起一次带冻结区间的周报 run；subject 由调用方（本人或 relationId）决定。 */
    public TeamTaskClient.UpstreamResponse startWeeklyRun(int actorId, int subjectId,
                                                           Map<String, Object> payload) {
        return post(restClientConfig.getAiBaseUrl() + "/team/personal/weekly/runs",
                actorId, subjectId, payload);
    }

    public TeamTaskClient.UpstreamResponse weeklyRun(int actorId, int subjectId,
                                                      String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return get(URI.create(restClientConfig.getAiBaseUrl()
                        + "/team/personal/weekly/runs/" + runId),
                actorId, subjectId, "周报任务查询");
    }

    public TeamTaskClient.UpstreamResponse recoverWeeklyRun(int actorId, int subjectId,
                                                             String runId) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/weekly/runs/" + runId + "/recover",
                actorId, subjectId, new LinkedHashMap<>());
    }

    /** 周报补充说明：只把用户明确陈述转成记忆候选，不直接写记忆事实。 */
    public TeamTaskClient.UpstreamResponse addWeeklyNote(int actorId, int subjectId,
                                                         String runId,
                                                         Map<String, Object> payload) {
        if (runId == null || !RUN_ID_PATTERN.matcher(runId).matches()) {
            return invalid("run_id 不合法");
        }
        return post(restClientConfig.getAiBaseUrl()
                        + "/team/personal/weekly/runs/" + runId + "/notes",
                actorId, subjectId, payload);
    }

    private TeamTaskClient.UpstreamResponse post(URI uri, int actorId, int subjectId,
                                                 Map<String, Object> payload) {
        try {
            HttpEntity<Object> entity = new HttpEntity<>(payload, headers(actorId, subjectId));
            ResponseEntity<String> response =
                    restTemplate.exchange(uri, HttpMethod.POST, entity, String.class);
            return new TeamTaskClient.UpstreamResponse(
                    response.getStatusCodeValue(), parseBody(response.getBody()));
        } catch (HttpStatusCodeException e) {
            return new TeamTaskClient.UpstreamResponse(
                    e.getRawStatusCode(), parseBodyQuietly(e.getResponseBodyAsString()));
        } catch (ResourceAccessException e) {
            log.warn("工作流服务不可达: {}", e.getMessage());
            return unavailable();
        } catch (IllegalStateException e) {
            log.warn("工作流出站断言不可用: {}", e.getMessage());
            return unavailable();
        } catch (IOException e) {
            log.warn("工作流服务响应解析失败: {}", e.getMessage());
            return unavailable();
        } catch (Exception e) {
            log.warn("工作流写入口调用失败: {}", e.getMessage());
            return unavailable();
        }
    }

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

    private Map<String, Object> parseBodyQuietly(String raw) {
        try {
            return parseBody(raw);
        } catch (Exception e) {
            return new LinkedHashMap<>();
        }
    }

    private static TeamTaskClient.UpstreamResponse unavailable() {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("success", false);
        body.put("code", 503);
        body.put("message", "工作流服务暂不可用");
        body.put("detail", ErrorCode.AI_SERVICE_UNAVAILABLE);
        return new TeamTaskClient.UpstreamResponse(503, body);
    }
}
