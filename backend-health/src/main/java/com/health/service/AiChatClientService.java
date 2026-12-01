package com.health.service;

import com.health.config.RestClientConfig;
import com.health.util.BusinessException;
import com.health.util.CircuitBreaker;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.*;
import org.springframework.stereotype.Service;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestTemplate;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * AI 服务 HTTP 客户端：封装对 Python AI 服务（FastAPI :8002）的调用。
 *
 * 从原 AiChatService 拆分出的「HTTP 通信域」：
 * - postForMap：通用 POST 调用（熔断检查 + 空响应 + 错误文案包装），供各业务服务复用
 * - callAiService / callRecipeApi：/chat 编排层特殊调用（返回文本，错误时抛出）
 * - escapeJson / readAll：SSE 透传辅助
 *
 * 职责单一：只负责与 AI 服务的网络通信，不做任何业务数据组装。
 */
@Slf4j
@Service
public class AiChatClientService {

    /** 与 ai_service 母稿任务路由约定的文章归属头（查询/取消必须带）。 */
    public static final String ARTICLE_ID_HEADER = "X-Article-Id";

    private final CircuitBreaker circuitBreaker;
    private final RestClientConfig restClientConfig;
    private final ObjectMapper objectMapper;

    @Autowired
    @Qualifier("aiRestTemplate")
    private RestTemplate restTemplate;

    @Autowired
    @Qualifier("aiRestTemplateLong")
    private RestTemplate restTemplateLong;

    // 长任务状态查询/取消专用。设为非必需：只装配部分 Bean 的切片测试
    // （如 KnowledgeReviewControllerTest）不提供该 Bean，缺失时不拖垮上下文；
    // 真用到时下方显式返回 GENERATION_STATUS_UNKNOWN，不会假装任务不存在。
    @Autowired(required = false)
    @Qualifier("aiRestTemplateFast")
    private RestTemplate restTemplateFast;

    public AiChatClientService(CircuitBreaker circuitBreaker, RestClientConfig restClientConfig) {
        this.circuitBreaker = circuitBreaker;
        this.restClientConfig = restClientConfig;
        this.objectMapper = new ObjectMapper();
    }

    public CircuitBreaker getCircuitBreaker() {
        return circuitBreaker;
    }

    public RestClientConfig getRestClientConfig() {
        return restClientConfig;
    }

    public ObjectMapper getObjectMapper() {
        return objectMapper;
    }

    /**
     * 通用 POST 调用 AI 服务（带熔断保护），返回解析后的 Map。
     *
     * 熔断打开时直接返回错误文案 Map（不发起请求）；
     * 调用失败时返回「{@code errorLabel}失败: ...」错误 Map（与拆分前行为一致）。
     *
     * @param path         AI 服务相对路径（如 /voice/parse）
     * @param requestBody  请求体
     * @param errorLabel   错误前缀（如「语音解析」）
     */
    /**
     * 普通用户链路统一走本方法：返回前剥离管理员端元数据（_meta 决策链 / tokens 消耗明细），
     * 保证用户看不到后端流水线信息（成功/失败断点、token 消耗、耗时），只有管理员流水线可见。
     */
    public Map<String, Object> postForMap(String path, Map<String, Object> requestBody, String errorLabel) {
        return postForMap(path, requestBody, errorLabel, false, false);
    }

    /**
     * 长耗时版 postForMap：运动建议等需本地 Ollama 推理的功能使用 300s 长超时模板，
     * 避免 30s socket 超时导致本地 LLM 生成中途断开。同样剥离管理员端元数据。
     */
    public Map<String, Object> postForMapLong(String path, Map<String, Object> requestBody, String errorLabel) {
        return postForMap(path, requestBody, errorLabel, true, false);
    }

    /**
     * 管理员流水线专用：保留完整响应（含 _meta.trace / tokens），供 AiPipelineController 展开断点与展示 token。
     */
    public Map<String, Object> postForMapKeepMeta(String path, Map<String, Object> requestBody, String errorLabel) {
        return postForMap(path, requestBody, errorLabel, false, true);
    }

    /**
     * 管理员流水线专用（长超时版）：保留完整响应（含 _meta.trace / tokens）。
     */
    public Map<String, Object> postForMapLongKeepMeta(String path, Map<String, Object> requestBody, String errorLabel) {
        return postForMap(path, requestBody, errorLabel, true, true);
    }

    /**
     * 写回确认专用：保留上游 HTTP 状态码。
     *
     * <p>普通 {@link #postForMap} 会把一切非 2xx 降级成 {@code {"error": ...}}，控制器只能回 502，
     * 前端就无法区分"已写入"和"同 token 内容不一致"。本方法把 409 原样带出，
     * 让冲突在 Java 转发层不被吞掉（docs/198）。</p>
     */
    public UpstreamResult postForMapWithStatus(String path, Map<String, Object> requestBody, String errorLabel) {
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过{}调用", errorLabel);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", circuitBreaker.buildBreakerMessage());
            return new UpstreamResult(503, errorMap);
        }
        try {
            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);
            ResponseEntity<String> response = restTemplate.postForEntity(
                    restClientConfig.getAiBaseUrl() + path, entity, String.class);

            Map<String, Object> result = response.getBody() == null
                    ? new LinkedHashMap<String, Object>()
                    : objectMapper.readValue(response.getBody(), Map.class);
            circuitBreaker.recordSuccess();
            stripAdminMeta(result);
            return new UpstreamResult(response.getStatusCodeValue(), result);
        } catch (HttpStatusCodeException e) {
            // 上游有明确响应（含 409 冲突）：服务可用，不计熔断失败；保留状态码与原始 body
            circuitBreaker.recordSuccess();
            Map<String, Object> result = null;
            String raw = e.getResponseBodyAsString();
            if (raw != null && !raw.isEmpty()) {
                try {
                    result = objectMapper.readValue(raw, Map.class);
                } catch (Exception ignored) {
                    // 非 JSON body：下面补 error 文案
                }
            }
            if (result == null) {
                result = new LinkedHashMap<>();
            }
            result.putIfAbsent("error", errorLabel + "失败: HTTP " + e.getRawStatusCode());
            stripAdminMeta(result);
            return new UpstreamResult(e.getRawStatusCode(), result);
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务调用失败: {}", e.getMessage(), e);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", errorLabel + "失败: " + e.getMessage());
            return new UpstreamResult(502, errorMap);
        }
    }

    /** 上游响应：HTTP 状态码 + 解析后的 body。 */
    public static final class UpstreamResult {
        private final int status;
        private final Map<String, Object> body;

        UpstreamResult(int status, Map<String, Object> body) {
            this.status = status;
            this.body = body;
        }

        public int getStatus() {
            return status;
        }

        public Map<String, Object> getBody() {
            return body;
        }
    }

    /**
     * GET 版调用：只读端点（统计 / 体检类）没有请求体，不必走 POST。
     *
     * <p>与 {@code postForMap} 同一套熔断 / 异常降级语义：失败时返回
     * {@code {"error": "..."}} 而不抛出，调用方据此给前端降级文案。</p>
     */
    public Map<String, Object> getForMap(String path, String errorLabel) {
        return getForMap(path, errorLabel, false);
    }

    /** Already encoded paths must use URI to avoid RestTemplate encoding percent signs twice. */
    public Map<String, Object> getForEncodedMap(String path, String errorLabel) {
        return getForMap(path, errorLabel, true);
    }

    private Map<String, Object> getForMap(String path, String errorLabel, boolean alreadyEncoded) {
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过{}调用", errorLabel);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", circuitBreaker.buildBreakerMessage());
            return errorMap;
        }
        try {
            ResponseEntity<String> response = alreadyEncoded
                    ? restTemplate.getForEntity(java.net.URI.create(restClientConfig.getAiBaseUrl() + path), String.class)
                    : restTemplate.getForEntity(restClientConfig.getAiBaseUrl() + path, String.class);
            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }
            Map<String, Object> result = objectMapper.readValue(response.getBody(), Map.class);
            circuitBreaker.recordSuccess();
            stripAdminMeta(result);
            return result;
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务调用失败: {}", e.getMessage(), e);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", errorLabel + "失败: " + e.getMessage());
            return errorMap;
        }
    }

    private Map<String, Object> postForMap(String path, Map<String, Object> requestBody, String errorLabel,
                                           boolean useLongTimeout, boolean keepAdminMeta) {
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过{}调用", errorLabel);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", circuitBreaker.buildBreakerMessage());
            return errorMap;
        }
        try {
            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);

            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            ResponseEntity<String> response = (useLongTimeout ? restTemplateLong : restTemplate).postForEntity(
                    restClientConfig.getAiBaseUrl() + path, entity, String.class);

            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }

            Map<String, Object> result = objectMapper.readValue(response.getBody(), Map.class);
            circuitBreaker.recordSuccess();
            if (!keepAdminMeta) {
                stripAdminMeta(result);
            }
            return result;
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务调用失败: {}", e.getMessage(), e);
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", errorLabel + "失败: " + e.getMessage());
            return errorMap;
        }
    }

    /**
     * 剥离管理员端元数据：移除 AI 服务响应中供管理员流水线展示的内部信息
     * （_meta 决策链 trace/route/mode/timing、token 消耗明细、provider 来源、耗时、检索明细、校验结果）。
     * 普通用户只保留业务字段（conversation_id / response / meal_plan 等）。
     */
    @SuppressWarnings("unchecked")
    private void stripAdminMeta(Map<String, Object> result) {
        if (result == null) return;
        result.remove("_meta");
        Object dataObj = result.get("data");
        if (dataObj instanceof Map) {
            Map<String, Object> data = (Map<String, Object>) dataObj;
            data.remove("tokens");
            data.remove("_meta");
            data.remove("route");
            data.remove("mode");
            data.remove("provider");
            data.remove("validation");
            data.remove("elapsed_seconds");
            data.remove("retrieve_info");
            data.remove("timing_breakdown");
            data.remove("high_performance");
        }
    }

    /**
     * 调用 AI 服务 /chat 端点生成科普文章母稿（带 【#TAG#】 标记的文本）。
     * 错误时抛出异常（由调用方决定如何处理），与拆分前行为一致。
     */
    public String generateArticleMotherDraft(String prompt) {
        log.info("开始生成文章母稿, promptSize={}", prompt != null ? prompt.length() : 0);
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过文章母稿生成");
            throw new RuntimeException(circuitBreaker.buildBreakerMessage());
        }
        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("message", prompt);
            requestBody.put("user_id", 0);
            // 母稿为带标记的完整 prompt，走 AI 服务透传通道（_raw_prompt），避免被健康咨询管线重新包装导致标记丢失
            requestBody.put("_raw_prompt", true);

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);

            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            // 母稿生成属长文本任务，使用 300s 长超时模板（本地 Ollama 生成长文可能超过 30s）
            ResponseEntity<String> response = restTemplateLong.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/chat", entity, String.class);

            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }

            Map<String, Object> responseMap = objectMapper.readValue(response.getBody(), Map.class);
            // AI 服务统一响应结构：{success, code, message, data:{response,...}}，正文在 data.response
            String content = null;
            Object dataObj = responseMap.get("data");
            if (dataObj instanceof Map) {
                Object resp = ((Map<?, ?>) dataObj).get("response");
                content = resp != null ? String.valueOf(resp) : null;
            }
            if (content == null) {
                // 兼容旧的顶层 response 字段
                Object topResp = responseMap.get("response");
                if (topResp != null) {
                    content = String.valueOf(topResp);
                }
            }
            circuitBreaker.recordSuccess();
            log.info("文章母稿生成完成, contentSize={}", content != null ? content.length() : 0);
            return content != null ? content : "";
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务调用失败: {}", e.getMessage(), e);
            throw new RuntimeException("调用 AI 生成母稿失败: " + e.getMessage(), e);
        }
    }

    /**
     * 调用 AI 服务 /articles/mother-draft 端点生成科普文章母稿（B方案双模型流水线）。
     * <p>后端只传 topic 与目标人群，母稿由 AI 服务内 pipeline_v32 完成三阶段：
     * 本地 Ollama 出框架 → 云端 DeepSeek 外扩 → 本地格式校验（含五道质量闸门）。
     * 错误时抛出异常（由调用方决定如何处理）。
     */
    public String generateArticleMotherDraftB(String topic, String persona) {
        return generateArticleMotherDraftB(topic, persona, null);
    }

    /**
     * 带 PubMed 关键词的 B方案母稿生成。
     *
     * @param keywords PubMed 检索关键词列表，可为 null（由 AI 服务按人群默认映射）
     */
    public String generateArticleMotherDraftB(String topic, String persona, List<String> keywords) {
        Map<String, Object> data = generateArticleMotherDraftPayload(topic, persona, keywords);
        Object content = data.get("response");
        return content == null ? "" : String.valueOf(content);
    }

    /** 只要正文的调用方用上面那个；发布闸门需要完整 data（validation / tokens / models） */
    public Map<String, Object> generateArticleMotherDraftPayload(String topic, String persona) {
        return generateArticleMotherDraftPayload(topic, persona, null);
    }

    /**
     * 生成母稿并返回 AI 服务的完整 data 段。
     *
     * 改造前这里只把 `data.response` 取出来，`data.validation`（含 stage3 的
     * chart_errors / missing 等）和 `data.tokens` 全部被丢掉——于是"图表块解析失败"
     * 这类硬问题在 Java 侧根本无从判断，文章照样发布。
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> generateArticleMotherDraftPayload(String topic, String persona, List<String> keywords) {
        return generateArticleMotherDraftPayload(topic, persona, keywords, null);
    }

    /** Explicit food IDs are resolved by Python through the public Java catalog, never by name guesses. */
    @SuppressWarnings("unchecked")
    public Map<String, Object> generateArticleMotherDraftPayload(String topic, String persona,
                                                                List<String> keywords, List<Integer> foodIds) {
        return generateArticleMotherDraftPayload(topic, persona, keywords, foodIds, null, null);
    }

    /** 兼容旧调用方：不绑定文章归属（仅创建，不参与作用域查询）。 */
    public Map<String, Object> generateArticleMotherDraftPayload(String topic, String persona,
                                                                List<String> keywords, List<Integer> foodIds,
                                                                String taskId) {
        return generateArticleMotherDraftPayload(topic, persona, keywords, foodIds, taskId, null);
    }

    /**
     * 带长任务 ID 的母稿生成（docs/215）。
     *
     * <p>{@code taskId} 就是后端的 {@code generationId}：AI 服务用它做单飞与
     * 结果回放。超时后 Java 不再只是抛一句"失败"，而是带上这个 ID 让前端
     * 查询/取消/用同一 ID 重试（重试会直接回放已完成结果，不重复生成）。</p>
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> generateArticleMotherDraftPayload(String topic, String persona,
                                                                List<String> keywords, List<Integer> foodIds,
                                                                String taskId, Integer articleId) {
        log.info("开始生成文章母稿(B方案), taskId={}, articleId={}", taskId, articleId);
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过文章母稿(B方案)生成");
            throw new RuntimeException(circuitBreaker.buildBreakerMessage());
        }
        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("topic", topic);
            requestBody.put("target_crowd", persona);
            if (taskId != null && !taskId.trim().isEmpty()) requestBody.put("task_id", taskId.trim());
            if (keywords != null && !keywords.isEmpty()) {
                requestBody.put("keywords", keywords);
            }
            if (foodIds != null && !foodIds.isEmpty()) requestBody.put("food_ids", foodIds);

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            // 任务归属：AI 侧据此判定查询/取消是否有权访问这条任务。
            if (articleId != null && articleId > 0) {
                headers.set(ARTICLE_ID_HEADER, String.valueOf(articleId));
            }

            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            // B方案含本地 Ollama 推理（Stage1 框架 + Stage3 校验），耗时较长，使用 300s 长超时模板
            ResponseEntity<String> response = restTemplateLong.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/articles/mother-draft", entity, String.class);

            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }

            Map<String, Object> responseMap = objectMapper.readValue(response.getBody(), Map.class);
            // AI 服务统一响应结构：{success, code, message, data:{response, validation, tokens, ...}}
            Map<String, Object> data = new LinkedHashMap<String, Object>();
            Object dataObj = responseMap.get("data");
            if (dataObj instanceof Map) {
                data.putAll((Map<String, Object>) dataObj);
            }
            if (data.get("response") == null) {
                Object topResp = responseMap.get("response");
                if (topResp != null) {
                    data.put("response", topResp);
                }
            }
            if (data.get("response") == null) {
                throw new RuntimeException("AI 服务未返回母稿正文");
            }
            if (responseMap.get("task_status") != null) {
                data.put("taskStatus", responseMap.get("task_status"));
            }
            if (responseMap.get("replayed") != null) {
                data.put("replayed", responseMap.get("replayed"));
            }
            if (responseMap.get("recovered") != null) {
                data.put("recovered", responseMap.get("recovered"));
            }
            circuitBreaker.recordSuccess();
            log.info("文章母稿(B方案)生成完成, contentSize={}, validation={}",
                    String.valueOf(data.get("response")).length(),
                    data.get("validation") != null ? "有" : "无");
            return data;
        } catch (HttpStatusCodeException e) {
            throw mapGenerationHttpError(e, taskId);
        } catch (ResourceAccessException e) {
            circuitBreaker.recordFailure();
            if (isSocketTimeout(e)) {
                log.error("AI 母稿生成读超时（任务可能仍在 AI 侧执行）taskId={}: {}", taskId, e.getMessage());
                throw BusinessException.generationTimeout(taskId,
                        "AI 生成超过等待上限，任务可能仍在执行；请查询任务状态或稍后用同一任务重试");
            }
            log.error("AI服务(B方案)连接失败 taskId={}: {}", taskId, e.getMessage());
            throw new AiServiceUnavailableException("AI 服务暂时不可用，请稍后重试", e);
        } catch (BusinessException | AiServiceUnavailableException e) {
            throw e;
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务(B方案)调用失败: {}", e.getMessage(), e);
            throw new RuntimeException("调用 AI 生成母稿(B方案)失败: " + e.getMessage(), e);
        }
    }

    /** Java 读超时：HttpClient 的 SocketTimeoutException 藏在多层 cause 里。 */
    private static boolean isSocketTimeout(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof java.net.SocketTimeoutException) return true;
            if (t.getCause() == t) break;
        }
        return false;
    }

    /**
     * 把 AI 服务的 4xx/5xx 映射成可区分的业务错误码。
     *
     * <p>以前这里一律包成 RuntimeException → 400 + 一句话，前端无法区分
     * "已有一次在跑（等/取消）"、"排队超时（稍后重试）"、"模型失败（可重试）"。</p>
     */
    @SuppressWarnings("unchecked")
    private BusinessException mapGenerationHttpError(HttpStatusCodeException e, String taskId) {
        String detail = "";
        String message = e.getResponseBodyAsString();
        try {
            Map<String, Object> body = objectMapper.readValue(e.getResponseBodyAsString(), Map.class);
            if (body.get("detail") != null) detail = String.valueOf(body.get("detail"));
            if (body.get("message") != null) message = String.valueOf(body.get("message"));
            if (taskId == null && body.get("task_id") != null) {
                taskId = String.valueOf(body.get("task_id"));
            }
        } catch (Exception ignore) {
            // 非 JSON 错误体：保留原始文本
        }
        String safeMessage = message == null || message.isEmpty() ? "AI 生成失败" : message;
        BusinessException audienceError = mapArticleAudienceError(e.getStatusCode(), detail, safeMessage);
        if (audienceError != null) {
            // 写作门禁按预期工作，说明上游可用。不能让题目冲突触发共享熔断。
            circuitBreaker.recordSuccess();
            log.info("文章人群门禁拒绝 taskId={} detail={} http={}", taskId, detail, e.getRawStatusCode());
            return audienceError;
        }
        circuitBreaker.recordFailure();
        log.warn("AI 母稿生成失败 taskId={} detail={} http={}", taskId, detail, e.getRawStatusCode());
        switch (detail) {
            case "TASK_ALREADY_RUNNING":
                return BusinessException.generationInProgress(taskId);
            case "TASK_INPUT_CONFLICT":
                return new BusinessException(HttpStatus.CONFLICT,
                        com.health.util.ErrorCode.GENERATION_CONFLICT,
                        "同一 generationId 对应了不同输入，拒绝复用", taskId);
            case "CANCELLED":
                return BusinessException.generationCancelled(taskId);
            case "EXECUTION_TIMEOUT":
                return BusinessException.generationTimeout(taskId,
                        "AI 生成执行超时，任务已终止；可重新发起");
            case "QUEUE_TIMEOUT":
            case "AI_QUEUE_TIMEOUT":
            case "AI_QUEUE_FULL":
                return BusinessException.aiQueueTimeout(taskId,
                        "AI 并发已满，任务尚未开始执行；请稍后重试");
            case "INTERRUPTED":
                return BusinessException.generationInterrupted(taskId);
            default:
                return BusinessException.generationFailed(taskId, safeMessage);
        }
    }

    private static BusinessException mapArticleAudienceError(HttpStatus status, String detail, String message) {
        switch (detail) {
            case "article_audience_conflict":
            case "article_persona_conflict":
                return status == HttpStatus.CONFLICT ? BusinessException.articleAudienceConflict(message) : null;
            case "article_audience_unclear_target":
            case "article_audience_multi_target":
            case "article_persona_unclear":
                return status == HttpStatus.BAD_REQUEST ? BusinessException.articleAudienceUnclear(message) : null;
            case "article_audience_not_declared":
                return status == HttpStatus.BAD_REQUEST ? BusinessException.articleAudienceNotDeclared(message) : null;
            default:
                return null;
        }
    }

    /**
     * 查询 AI 侧长任务状态（不生成、不写库）。
     *
     * <p>返回 {@code status/stage/action/retryable/error_code/…}。
     * AI 不可达时抛 503 + GENERATION_STATUS_UNKNOWN —— 不能假装"没这个任务"。</p>
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> fetchGenerationTaskStatus(String taskId, Integer articleId) {
        try {
            HttpHeaders headers = new HttpHeaders();
            if (articleId != null && articleId > 0) {
                headers.set(ARTICLE_ID_HEADER, String.valueOf(articleId));
            }
            ResponseEntity<String> response = restTemplateFast.exchange(
                    restClientConfig.getAiBaseUrl() + "/articles/mother-draft/tasks/" + taskId,
                    HttpMethod.GET, new HttpEntity<>(headers), String.class);
            return extractData(response.getBody());
        } catch (HttpStatusCodeException e) {
            if (e.getRawStatusCode() == 404) {
                throw new BusinessException(HttpStatus.NOT_FOUND,
                        com.health.util.ErrorCode.GENERATION_NOT_FOUND,
                        "AI 侧没有这个任务（可能从未提交成功）", taskId);
            }
            throw BusinessException.generationStatusUnknown(taskId,
                    "查询 AI 任务状态失败：HTTP " + e.getRawStatusCode());
        } catch (Exception e) {
            throw BusinessException.generationStatusUnknown(taskId,
                    "AI 服务不可达，无法确认任务状态：" + e.getMessage());
        }
    }

    /** 取消 AI 侧长任务。已终态时 AI 会原样返回（幂等）。 */
    @SuppressWarnings("unchecked")
    public Map<String, Object> cancelGenerationTask(String taskId, Integer articleId) {
        try {
            // AI 服务要求 POST 必须带合法 JSON 体（全局中间件校验），空体发 {} 而不是 null
            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            if (articleId != null && articleId > 0) {
                headers.set(ARTICLE_ID_HEADER, String.valueOf(articleId));
            }
            ResponseEntity<String> response = restTemplateFast.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/articles/mother-draft/tasks/" + taskId + "/cancel",
                    new HttpEntity<>("{}", headers), String.class);
            return extractData(response.getBody());
        } catch (HttpStatusCodeException e) {
            if (e.getRawStatusCode() == 404) {
                throw new BusinessException(HttpStatus.NOT_FOUND,
                        com.health.util.ErrorCode.GENERATION_NOT_FOUND,
                        "AI 侧没有这个任务", taskId);
            }
            throw BusinessException.generationStatusUnknown(taskId,
                    "取消 AI 任务失败：HTTP " + e.getRawStatusCode());
        } catch (Exception e) {
            throw BusinessException.generationStatusUnknown(taskId,
                    "AI 服务不可达，无法取消任务：" + e.getMessage());
        }
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> extractData(String body) {
        if (body == null) return new LinkedHashMap<>();
        try {
            Map<String, Object> root = objectMapper.readValue(body, Map.class);
            Object data = root.get("data");
            return data instanceof Map ? (Map<String, Object>) data : new LinkedHashMap<>();
        } catch (Exception e) {
            throw new AiServiceUnavailableException("AI 任务状态响应不是合法 JSON", e);
        }
    }

    /**
     * 让 AI 推荐「每100克食物对比图」的候选食物（docs/143）。
     *
     * <p>返回结构由 ai_service 决定：`items / unmatched / execution`。
     * Java 只做透传，不解释、不重排 —— 数值都在 items 里，且**全部来自食物库**，
     * 模型只贡献"挑哪些、为什么"。</p>
     *
     * <p>上游不可用时抛 {@link AiServiceUnavailableException} → 503，
     * 不能伪装成"没有推荐"。前端据此提示"暂时无法推荐，请手动搜索"。</p>
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> suggestChartFoods(String topic, String persona, int limit) {
        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("topic", topic);
            if (persona != null && !persona.trim().isEmpty()) requestBody.put("persona", persona.trim());
            requestBody.put("limit", limit);

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            // 推荐要调一次模型，用长超时模板；它比母稿生成快得多，但不是瞬时
            ResponseEntity<String> response = restTemplateLong.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/food/chart-suggest", entity, String.class);
            if (response.getBody() == null) {
                throw new AiServiceUnavailableException("AI 服务返回空响应", null);
            }
            Map<String, Object> body = objectMapper.readValue(response.getBody(), Map.class);
            Object data = body.get("data");
            if (!(data instanceof Map)) {
                throw new AiServiceUnavailableException("AI 服务未返回推荐结果", null);
            }
            circuitBreaker.recordSuccess();
            return (Map<String, Object>) data;
        } catch (org.springframework.web.client.HttpClientErrorException e) {
            // 上游明确拒绝（400 参数问题）原样上抛，不要转成"服务不可用"
            throw e;
        } catch (AiServiceUnavailableException e) {
            circuitBreaker.recordFailure();
            throw e;
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("图表食物推荐调用失败: {}", e.getMessage(), e);
            throw new AiServiceUnavailableException("食物推荐暂时不可用，请手动搜索", e);
        }
    }

    /**
     * 调用 AI 服务编排层生成食谱（走 Agent 编排层，享受知识库检索+记忆+降级）。
     * 错误时抛出异常（由调用方决定如何处理），与拆分前行为一致。
     */
    public String callRecipeApi(String systemPrompt, String userQuestion) {
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过食谱生成调用");
            throw new RuntimeException(circuitBreaker.buildBreakerMessage());
        }
        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("message", systemPrompt + "\n\n" + userQuestion);
            requestBody.put("user_id", 0);
            // 标记为食谱生成请求：AI 服务 /chat 走 JSON 直出通道（recipe_direct），
            // 避免通用 qa 管线强制 Markdown 输出破坏食谱 JSON 结构
            requestBody.put("_recipe", true);

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);

            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            // 食谱生成走云端 Agent 编排，实测约 47s，必须用 300s 长超时模板，否则 30s 即超时并误触发熔断
            ResponseEntity<String> response = restTemplateLong.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/chat", entity, String.class);

            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }

            Map<String, Object> responseMap = objectMapper.readValue(response.getBody(), Map.class);
            // AI 服务统一响应结构：{success, code, message, data:{response,...}}，正文在 data.response
            String content = (String) responseMap.get("response");
            if (content == null) {
                Object dataObj = responseMap.get("data");
                if (dataObj instanceof Map) {
                    Object resp = ((Map<?, ?>) dataObj).get("response");
                    content = resp != null ? String.valueOf(resp) : null;
                }
            }
            circuitBreaker.recordSuccess();
            return content != null ? content : "未返回有效内容";

        } catch (Exception e) {
            circuitBreaker.recordFailure();
            throw new RuntimeException("调用AI服务生成食谱失败: " + e.getMessage(), e);
        }
    }

    /**
     * 调用 AI 服务 /chat 端点（普通健康咨询，无 SSE），返回回复文本。
     *
     * 与通用 postForMap 不同：本方法返回纯文本回复，并对「连接拒绝 / 超时」给出
     * 面向用户的友好提示（与拆分前行为一致）；错误不抛出。
     *
     * 架构收敛（RAG 职责归 AI 服务）：不再发送 Java 侧 system_prompt ——
     * AI 服务 /chat 不读取该字段，其内部 orchestrator 自行完成知识库检索与
     * 系统提示词组装（health_snapshot 已携带全部用户上下文）。
     */
    /**
     * 上一次调用的完整响应（含 conversation_id / anon_token）。
     *
     * <p>为什么不用返回值改签名：`callAiService` 有多个调用方只关心正文，
     * 改签名会波及它们。用 ThreadLocal 保存"本次调用的完整结果"，
     * 需要续写的调用方（consult）再取 —— 线程内单次调用，不会串号。</p>
     */
    private final ThreadLocal<Map<String, Object>> lastFullResultHolder = new ThreadLocal<>();

    public Map<String, Object> takeLastFullResult() {
        Map<String, Object> v = lastFullResultHolder.get();
        lastFullResultHolder.remove();
        return v;
    }

    public String callAiService(Integer userId, String question, Map<String, Object> healthSnapshot,
                                boolean highPerformance) {
        return callAiService(userId, question, healthSnapshot, highPerformance, null, null);
    }

    public String callAiService(Integer userId, String question, Map<String, Object> healthSnapshot,
                                boolean highPerformance, String anonToken) {
        return callAiService(userId, question, healthSnapshot, highPerformance, anonToken, null);
    }

    /**
     * 带匿名会话凭证与会话 id 的调用。
     *
     * <p>凭证只放 header（匿名会话的续写授权在 ai_service 侧做，Java 不判断
     * "这个 token 对不对"，只负责原样透传）；会话 id 放 body（Python 靠它判断
     * 是新建还是续写）。</p>
     */
    public String callAiService(Integer userId, String question, Map<String, Object> healthSnapshot,
                                boolean highPerformance, String anonToken, String conversationId) {
        // 断路器检查：熔断时快速失败
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过健康咨询调用");
            return circuitBreaker.buildBreakerMessage();
        }

        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("message", question);
            requestBody.put("user_id", userId);
            requestBody.put("health_snapshot", healthSnapshot);
            requestBody.put("high_performance", highPerformance);
            // 会话 id 必须透传：不透传的话 ai_service 每次都新建会话，
            // 表现为"续写变成新开一段"、"历史面板永远只有一轮"、
            // 更糟的是**越权续写也会成功**（因为它根本没碰别人的会话，而是新建了一个）
            if (conversationId != null && !conversationId.trim().isEmpty()) {
                requestBody.put("conversation_id", conversationId.trim());
            }

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            // 匿名会话凭证：只走 header，不进 body/URL
            if (anonToken != null && !anonToken.trim().isEmpty()) {
                headers.set("X-Anon-Token", anonToken.trim());
            }

            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            // 健康咨询为长调用（云端 DeepSeek 生成常超 30s），必须使用 300s 长超时模板
            ResponseEntity<String> response = restTemplateLong.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/chat", entity, String.class);

            if (response.getBody() == null) {
                throw new RuntimeException("AI 服务返回空响应");
            }

            Map<String, Object> responseMap = objectMapper.readValue(response.getBody(), Map.class);
            lastFullResultHolder.set(responseMap);
            // AI 服务统一响应结构：{success, code, message, data:{response,...}}，正文在 data.response
            String reply = (String) responseMap.get("response");
            if (reply == null) {
                Object dataObj = responseMap.get("data");
                if (dataObj instanceof Map) {
                    Object resp = ((Map<?, ?>) dataObj).get("response");
                    reply = resp != null ? String.valueOf(resp) : null;
                }
            }
            circuitBreaker.recordSuccess();
            return reply != null ? reply : "未返回有效内容";

        } catch (org.springframework.web.client.HttpClientErrorException e) {
            // 上游**明确拒绝**（403 越权、400 参数错）：必须原样抛出去。
            // 不能像下面那样转成"⚠️ AI 服务未启动"之类的兜底话术 ——
            // 那会把"你没权限"伪装成"服务有问题"，调用方还会当成正常回复返回 200。
            circuitBreaker.recordFailure();
            log.warn("AI服务拒绝调用: status={}, body={}", e.getRawStatusCode(),
                    e.getResponseBodyAsString());
            throw e;
        } catch (Exception e) {
            circuitBreaker.recordFailure();
            log.error("AI服务调用失败: {}", e.getMessage(), e);
            String errorMsg = e.getMessage();
            // ⚠️ 以前这里 return 一句"⚠️ AI 服务未启动…"当正文，调用方再包成 200。
            // 结果是：**模型根本没跑，接口却报成功**，前端把它当正常回答展示，
            // 历史里还多了一条"AI 说它没启动"的假对话。
            // 现在改成抛异常，由上层返回 503 + 同样的提示语 —— 状态诚实，话术不变。
            if (errorMsg != null && errorMsg.contains("Connection refused")) {
                throw new AiServiceUnavailableException(
                        "AI 服务未启动，请先启动 Python AI 服务（端口 8002）。", e);
            }
            if (errorMsg != null && errorMsg.contains("timeout")) {
                throw new AiServiceUnavailableException("AI 服务响应超时，请稍后重试。", e);
            }
            throw new AiServiceUnavailableException("AI 服务暂时不可用，请稍后重试。", e);
        }
    }

    /** 简单 JSON 字符串转义，防止错误消息破坏 SSE data 格式 */
    public String escapeJson(String s) {
        if (s == null) return "";
        return s.replace("\\", "\\\\").replace("\"", "\\\"")
                .replace("\n", "\\n").replace("\r", "\\r");
    }

    /** 读取输入流全部字节 */
    public byte[] readAll(java.io.InputStream in) throws Exception {
        java.io.ByteArrayOutputStream buffer = new java.io.ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) != -1) {
            buffer.write(chunk, 0, n);
        }
        return buffer.toByteArray();
    }
}
