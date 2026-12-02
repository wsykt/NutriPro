package com.health.controller;

import com.health.config.RestClientConfig;
import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.util.AuthUtil;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.RestTemplate;

import java.util.HashMap;
import java.util.Map;

/**
 * AI 上下文控制器：把「主动提醒 / 长期记忆 / 反馈」三类 AI 原生能力透出给前端。
 *
 * <p>为什么需要它：这三组能力在 ai_service 里早已落地（{@code /api/v1/proactive/*}、
 * {@code /api/v1/memory*}、{@code /api/v1/feedback}），但 Java 后端从未暴露对应路径 ——
 * 前端 {@code api/index.ts} 里的 {@code proactiveNotifications} / {@code memoryList}
 * 一直在打 {@code /api/ai/proactive/notifications}、{@code /api/ai/memory}，实测返回 404，
 * 且被页面里的 try/catch 静默吞掉：表现为「主动提醒永远不出现、记忆页永远为空」。
 *
 * <p>本控制器只做三件事，不掺业务：
 * <ol>
 *   <li>从登录态取 {@code user_id}（绝不信任前端传的值）；</li>
 *   <li>带上内部令牌转发到 AI 服务（令牌由 {@code TracePropagationInterceptor} 统一注入）；</li>
 *   <li>把 AI 的 {@code {success,data}} 信封解包成项目统一的 {@code ApiResponse}。</li>
 * </ol>
 */
@Slf4j
@RestController
@RequestMapping("/api/ai")
public class AiContextController {

    private final RestTemplate aiRestTemplate;
    private final RestClientConfig restClientConfig;

    /** 机器可读码的形态：首字符是字母，其余是字母/数字/下划线/点/短横。 */
    private static final java.util.regex.Pattern MACHINE_CODE =
            java.util.regex.Pattern.compile("[A-Za-z][A-Za-z0-9_.-]{1,63}");

    public AiContextController(@Qualifier("aiRestTemplate") RestTemplate aiRestTemplate,
                               RestClientConfig restClientConfig) {
        this.aiRestTemplate = aiRestTemplate;
        this.restClientConfig = restClientConfig;
    }

    // ------------------------------------------------------------------
    // 主动提醒（P3-P2）：opt-in → 拉取 → 知道了/撤回
    // ------------------------------------------------------------------

    @GetMapping("/proactive/notifications")
    public ResponseEntity<ApiResponse<Object>> proactiveNotifications(
            Authentication authentication,
            @RequestParam(name = "force", required = false) Boolean force) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/proactive/notifications?user_id={uid}&force={force}";
            Map<?, ?> resp = aiRestTemplate.getForObject(
                    url, Map.class, current.getUserId(), Boolean.TRUE.equals(force));
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("主动提醒拉取失败（降级为空）: {}", e.getMessage());
            // 主动提醒是增益能力：AI 侧故障不应让首页报错
            Map<String, Object> empty = new HashMap<>();
            empty.put("enabled", false);
            empty.put("opt_in_required", true);
            empty.put("opt_in", false);
            empty.put("evaluated", false);
            empty.put("notifications", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/proactive/opt-in")
    public ResponseEntity<ApiResponse<Object>> proactiveOptIn(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = new HashMap<>();
        payload.put("user_id", current.getUserId());
        payload.put("enabled", body != null && Boolean.TRUE.equals(body.get("enabled")));
        return forwardPost("/proactive/opt-in", payload, "主动提醒开关");
    }

    @PostMapping("/proactive/action")
    public ResponseEntity<ApiResponse<Object>> proactiveAction(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("notification_id") == null) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 notification_id"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        payload.put("user_id", current.getUserId());
        return forwardPost("/proactive/action", payload, "主动提醒操作");
    }

    // ------------------------------------------------------------------
    // 长期记忆（P2）：列表 / 手动添加 / 退役
    // ------------------------------------------------------------------

    @GetMapping("/memory")
    public ResponseEntity<ApiResponse<Object>> memoryList(
            Authentication authentication,
            @RequestParam(name = "status", required = false, defaultValue = "active") String status,
            @RequestParam(name = "kind", required = false, defaultValue = "") String kind) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/memory?user_id={uid}&status={status}&kind={kind}";
            Map<?, ?> resp = aiRestTemplate.getForObject(
                    url, Map.class, current.getUserId(), status, kind);
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("记忆列表拉取失败: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("count", 0);
            empty.put("memories", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    // ------------------------------------------------------------------
    // 记忆候选（P1）：抽取只入 pending，用户确认后才成为记忆事实
    // ------------------------------------------------------------------

    @GetMapping("/memory/candidates")
    public ResponseEntity<ApiResponse<Object>> memoryCandidates(
            Authentication authentication,
            @RequestParam(name = "status", required = false, defaultValue = "pending") String status) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/memory/candidates?user_id={uid}&status={status}";
            Map<?, ?> resp = aiRestTemplate.getForObject(
                    url, Map.class, current.getUserId(), status);
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("记忆候选拉取失败（降级为空）: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("count", 0);
            empty.put("candidates", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/memory/candidates/{candidateId}/confirm")
    public ResponseEntity<ApiResponse<Object>> memoryCandidateConfirm(
            Authentication authentication,
            @PathVariable("candidateId") String candidateId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        // 只透传允许用户编辑的字段；user_id 一律以登录态为准
        Map<String, Object> payload = new HashMap<>();
        if (body != null) {
            if (body.get("content") != null) payload.put("content", body.get("content"));
            if (body.get("kind") != null) payload.put("kind", body.get("kind"));
        }
        payload.put("user_id", String.valueOf(current.getUserId()));
        // 保留 AI 的 4xx：跨账号与不存在同为 404，前端才能得到一致结果
        return forwardPostPreservingStatus(
                "/memory/candidates/" + candidateId + "/confirm",
                payload, "确认记忆候选");
    }

    @PostMapping("/memory/candidates/{candidateId}/reject")
    public ResponseEntity<ApiResponse<Object>> memoryCandidateReject(
            Authentication authentication,
            @PathVariable("candidateId") String candidateId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = new HashMap<>();
        if (body != null && body.get("reason") != null) {
            payload.put("reason", body.get("reason"));
        }
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPostPreservingStatus(
                "/memory/candidates/" + candidateId + "/reject",
                payload, "忽略记忆候选");
    }

    @PostMapping("/memory")
    public ResponseEntity<ApiResponse<Object>> memoryAdd(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("content") == null
                || String.valueOf(body.get("content")).trim().isEmpty()) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 content"));
        }
        Map<String, Object> payload = new HashMap<>();
        payload.put("user_id", current.getUserId());
        payload.put("content", String.valueOf(body.get("content")).trim());
        payload.put("kind", body.get("kind") == null ? "preference" : body.get("kind"));
        payload.put("source", "manual");
        return forwardPost("/memory", payload, "添加记忆");
    }

    @PatchMapping("/memory/{memoryId}")
    public ResponseEntity<ApiResponse<Object>> memoryUpdate(
            Authentication authentication,
            @PathVariable("memoryId") String memoryId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || (body.get("content") == null
                && body.get("kind") == null && body.get("expires_at") == null)) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(),
                            "content/kind/expires_at 至少提供一项"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        // 归属只认登录态，防止改他人记忆
        payload.put("user_id", String.valueOf(current.getUserId()));
        // 更正失败的原因对用户可判定（重复/归属不符为 404）；不能折成 502。
        return forwardExchangePreservingStatus(HttpMethod.PATCH, "/memory/" + memoryId,
                payload, "更正记忆");
    }

    @PostMapping("/memory/{memoryId}/expire")
    public ResponseEntity<ApiResponse<Object>> memoryExpire(
            Authentication authentication,
            @PathVariable("memoryId") String memoryId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = body == null ? new HashMap<>() : new HashMap<>(body);
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPost("/memory/" + memoryId + "/expire", payload, "失效记忆");
    }

    @DeleteMapping("/memory/{memoryId}")
    public ResponseEntity<ApiResponse<Object>> memoryDelete(
            Authentication authentication,
            @PathVariable("memoryId") String memoryId) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        String path = "/memory/" + memoryId + "?user_id="
                + urlEncode(String.valueOf(current.getUserId()));
        return forwardExchangePreservingStatus(HttpMethod.DELETE, path, null, "删除记忆");
    }

    @PostMapping("/memory/{memoryId}/retire")
    public ResponseEntity<ApiResponse<Object>> memoryRetire(
            Authentication authentication,
            @PathVariable("memoryId") String memoryId) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = new HashMap<>();
        payload.put("user_id", current.getUserId());
        // 已退休再撤回是幂等 404；保留 4xx 让前端能区分"已撤回"和"服务故障"。
        return forwardExchangePreservingStatus(HttpMethod.POST,
                "/memory/" + memoryId + "/retire", payload, "退役记忆");
    }

    // ------------------------------------------------------------------
    // 反馈飞轮（P3）：👍/👎 回流 few-shot 与 badcase
    // ------------------------------------------------------------------

    @PostMapping("/feedback")
    public ResponseEntity<ApiResponse<Object>> feedback(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("rating") == null) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 rating"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        payload.put("user_id", current.getUserId());
        return forwardPost("/feedback", payload, "反馈");
    }

    // ------------------------------------------------------------------
    // 生成物回滚门（P3-P0）：工件落库 / 版本链 / 撤回
    // ------------------------------------------------------------------

    @GetMapping("/generations")
    public ResponseEntity<ApiResponse<Object>> generations(
            Authentication authentication,
            @RequestParam(name = "type", required = false, defaultValue = "artifact") String type,
            @RequestParam(name = "status", required = false, defaultValue = "") String status,
            @RequestParam(name = "limit", required = false, defaultValue = "200") Integer limit) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            StringBuilder url = new StringBuilder(restClientConfig.getAiBaseUrl())
                    .append("/generations?user_id=").append(current.getUserId())
                    .append("&type=").append(urlEncode(type))
                    .append("&limit=").append(limit == null ? 200 : Math.min(Math.max(limit, 1), 500));
            if (status != null && !status.trim().isEmpty()) {
                url.append("&status=").append(urlEncode(status));
            }
            Map<?, ?> resp = aiRestTemplate.getForObject(url.toString(), Map.class);
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("生成物列表拉取失败: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("items", new java.util.ArrayList<>());
            empty.put("count", 0);
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/generations")
    public ResponseEntity<ApiResponse<Object>> createGeneration(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("content") == null
                || String.valueOf(body.get("content")).trim().isEmpty()) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 content"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        // user_id 统一用字符串：AI 侧列表查询按字符串比对，混用 int/str 会查不到
        payload.put("user_id", String.valueOf(current.getUserId()));
        payload.putIfAbsent("type", "artifact");
        return forwardPost("/generations", payload, "生成物落库");
    }

    @PostMapping("/generations/{generationId}/recall")
    public ResponseEntity<ApiResponse<Object>> recallGeneration(
            Authentication authentication,
            @PathVariable("generationId") String generationId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = body == null ? new HashMap<>() : new HashMap<>(body);
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPost("/generations/" + generationId + "/recall", payload, "撤回生成物");
    }

    @PostMapping("/generations/{generationId}/replace")
    public ResponseEntity<ApiResponse<Object>> replaceGeneration(
            Authentication authentication,
            @PathVariable("generationId") String generationId,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("content") == null
                || String.valueOf(body.get("content")).trim().isEmpty()) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 content"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPost("/generations/" + generationId + "/replace", payload, "生成物更正");
    }

    // ------------------------------------------------------------------
    // 周报订阅 / 提醒偏好（docs/213）
    // ------------------------------------------------------------------

    @GetMapping("/weekly-subscription")
    public ResponseEntity<ApiResponse<Object>> weeklySubscription(Authentication authentication) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/proactive/weekly-subscription?user_id={uid}";
            Map<?, ?> resp = aiRestTemplate.getForObject(url, Map.class, current.getUserId());
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("周报订阅读取失败: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("subscription", null);
            empty.put("channels", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/weekly-subscription")
    public ResponseEntity<ApiResponse<Object>> updateWeeklySubscription(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = body == null ? new HashMap<>() : new HashMap<>(body);
        // 订阅归属只认登录态，绝不信任前端传的 user_id
        payload.put("user_id", String.valueOf(current.getUserId()));
        // actor_id 同样由服务端注入（本人订阅即 actor=user）。当前代理没有
        // 代管人代订入口，Python 侧仍按 actor!=user 时投递前复查关系实现。
        payload.put("actor_id", String.valueOf(current.getUserId()));
        return forwardPost("/proactive/weekly-subscription", payload, "周报订阅");
    }

    @GetMapping("/weekly-reports")
    public ResponseEntity<ApiResponse<Object>> weeklyReports(
            Authentication authentication,
            @RequestParam(name = "limit", required = false, defaultValue = "5") Integer limit) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/proactive/weekly-reports?user_id={uid}&limit={limit}";
            Map<?, ?> resp = aiRestTemplate.getForObject(
                    url, Map.class, current.getUserId(),
                    limit == null ? 5 : Math.min(Math.max(limit, 1), 20));
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("周报投递记录读取失败: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("deliveries", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/weekly-report/dispatch")
    public ResponseEntity<ApiResponse<Object>> dispatchWeeklyReports(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = body == null ? new HashMap<>() : new HashMap<>(body);
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPost("/proactive/weekly-report/dispatch", payload, "周报下发");
    }

    @PostMapping("/proactive/rule-pref")
    public ResponseEntity<ApiResponse<Object>> proactiveRulePref(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null || body.get("rule_id") == null) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 rule_id"));
        }
        Map<String, Object> payload = new HashMap<>(body);
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPost("/proactive/rule-pref", payload, "提醒偏好");
    }

    // ------------------------------------------------------------------
    // 用户定时提醒（personal.reminder）
    // ------------------------------------------------------------------

    @GetMapping("/reminders")
    public ResponseEntity<ApiResponse<Object>> reminders(
            Authentication authentication,
            @RequestParam(name = "limit", required = false, defaultValue = "20") Integer limit) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/proactive/reminders?user_id={uid}&limit={limit}";
            Map<?, ?> resp = aiRestTemplate.getForObject(
                    url, Map.class, current.getUserId(),
                    limit == null ? 20 : Math.min(Math.max(limit, 1), 50));
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("提醒列表拉取失败（降级为空）: {}", e.getMessage());
            Map<String, Object> empty = new HashMap<>();
            empty.put("enabled", false);
            empty.put("reminders", new java.util.ArrayList<>());
            empty.put("channels", new java.util.ArrayList<>());
            return ResponseEntity.ok(ApiResponse.success(empty));
        }
    }

    @PostMapping("/reminders")
    public ResponseEntity<ApiResponse<Object>> updateReminder(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = AuthUtil.currentUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        Map<String, Object> payload = body == null ? new HashMap<>() : new HashMap<>(body);
        // 归属只认登录态：前端传的 user_id 一律覆盖。
        payload.put("user_id", String.valueOf(current.getUserId()));
        return forwardPostPreservingStatus(
                "/proactive/reminders", payload, "提醒操作");
    }

    // ------------------------------------------------------------------
    // 内部工具
    // ------------------------------------------------------------------

    private static String urlEncode(String raw) {
        try {
            return java.net.URLEncoder.encode(raw == null ? "" : raw, "UTF-8");
        } catch (Exception e) {
            return "";
        }
    }

    /**
     * 从 AI 错误体里取机器可读码，填进 {@code ApiResponse.errorCode}。
     *
     * <p>AI 侧（{@code utils/response_utils.error_response}）把码放在 {@code detail}：
     * 本项目绝大多数调用点都把它当码用（{@code PersonalDietController.mapError}、
     * {@code WeeklyRunHttpSupport.mapError}、{@code AiChatClientService}），
     * 只有本控制器此前只取 {@code code/message}，把 {@code detail} 丢了 ——
     * 「功能未开启」时前端只能拿到 403 文案，拿不到 {@code FEATURE_DISABLED}（docs/345 S7）。
     *
     * <p>两种形态都认：{@code detail} 是字符串（当前实现），或 {@code detail} 是对象且带
     * {@code error_code}。字符串形态只在「整串就是个标识符」时采信：校验中间件会把中文话术
     * 写进 {@code detail}（"缺少必填参数: message"），原样透出去等于把文案当协议。
     * 都取不到就返回 {@code null}（序列化时该字段被 {@code non_null} 省掉，与改前逐字相同），
     * 不编造兜底码。
     */
    private static String machineCodeOf(Map<?, ?> body) {
        if (body == null) {
            return null;
        }
        Object detail = body.get("detail");
        if (detail instanceof Map) {
            return asMachineCode(((Map<?, ?>) detail).get("error_code"));
        }
        return asMachineCode(detail);
    }

    /** 只接受形如 {@code FEATURE_DISABLED} / {@code article_audience_conflict} 的标识符。 */
    private static String asMachineCode(Object raw) {
        if (raw == null) {
            return null;
        }
        String code = String.valueOf(raw).trim();
        return MACHINE_CODE.matcher(code).matches() ? code : null;
    }

    /** 转发一个 POST 到 AI 服务，并把返回信封解包。 */
    private ResponseEntity<ApiResponse<Object>> forwardPost(String path, Map<String, Object> payload, String what) {
        try {
            Map<?, ?> resp = aiRestTemplate.postForObject(
                    restClientConfig.getAiBaseUrl() + path,
                    new HttpEntity<>(payload), Map.class);
            return unwrap(resp);
        } catch (Exception e) {
            log.warn("{}失败: {}", what, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), what + "失败：" + e.getMessage()));
        }
    }

    /**
     * 转发 POST 并保留 AI 的 4xx 状态码。
     *
     * <p>提醒的取消/完成要求“越权与不存在同构”：AI 侧对两者都返回同一个
     * 404，这里不能再折成 502，否则前端无法得到一致的可判定结果。
     *
     * <p>状态码与 {@code message} 原样保留；{@code detail} 里的机器可读码经
     * {@link #machineCodeOf} 透到 {@code ApiResponse.errorCode}（docs/345 S7：
     * 关闭开关时 AI 返回 403 + {@code detail=FEATURE_DISABLED}，此前这个码被丢掉）。
     */
    @SuppressWarnings("unchecked")
    private ResponseEntity<ApiResponse<Object>> forwardPostPreservingStatus(
            String path, Map<String, Object> payload, String what) {
        try {
            Map<?, ?> resp = aiRestTemplate.postForObject(
                    restClientConfig.getAiBaseUrl() + path,
                    new HttpEntity<>(payload), Map.class);
            return unwrap(resp);
        } catch (HttpStatusCodeException e) {
            int code = e.getRawStatusCode();
            String message = what + "失败";
            Map<?, ?> body = null;
            try {
                body = new com.fasterxml.jackson.databind.ObjectMapper()
                        .readValue(e.getResponseBodyAsString(), Map.class);
                if (body != null && body.get("message") != null) {
                    message = String.valueOf(body.get("message"));
                }
            } catch (Exception ignored) {
                // 解析失败时仍保留状态码，消息用兜底文案
            }
            log.warn("{}失败({}): {}", what, code, message);
            return ResponseEntity.status(code >= 400 && code < 600 ? code : 502)
                    .body(ApiResponse.error(code, machineCodeOf(body), message));
        } catch (Exception e) {
            log.warn("{}失败: {}", what, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), what + "失败：" + e.getMessage()));
        }
    }

    /**
     * 转发 PATCH/DELETE/POST 并保留 AI 的 4xx 状态码。
     *
     * <p>更正与撤回需要区分「归属不符/重复/已撤回」这类可判定结果；
     * 折成 502 会让前端把用户操作失败误判成服务故障。机器码同样经
     * {@link #machineCodeOf} 透出。
     */
    @SuppressWarnings("unchecked")
    private ResponseEntity<ApiResponse<Object>> forwardExchangePreservingStatus(
            HttpMethod method, String path, Map<String, Object> payload, String what) {
        try {
            HttpEntity<Object> entity = payload == null ? null : new HttpEntity<>(payload);
            Map<?, ?> resp = aiRestTemplate.exchange(
                    restClientConfig.getAiBaseUrl() + path, method, entity, Map.class).getBody();
            return unwrap(resp);
        } catch (HttpStatusCodeException e) {
            int code = e.getRawStatusCode();
            String message = what + "失败";
            Map<?, ?> body = null;
            try {
                body = new com.fasterxml.jackson.databind.ObjectMapper()
                        .readValue(e.getResponseBodyAsString(), Map.class);
                if (body != null && body.get("message") != null) {
                    message = String.valueOf(body.get("message"));
                }
            } catch (Exception ignored) {
                // 解析失败时仍保留状态码，消息用兜底文案
            }
            log.warn("{}失败({}): {}", what, code, message);
            return ResponseEntity.status(code >= 400 && code < 600 ? code : 502)
                    .body(ApiResponse.error(code, machineCodeOf(body), message));
        } catch (Exception e) {
            log.warn("{}失败: {}", what, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), what + "失败：" + e.getMessage()));
        }
    }

    /**
     * 把 AI 服务的 {@code {success, code, message, data}} 解包成 {@code ApiResponse}。
     *
     * <p>失败分支除 {@code code/message} 外，还会把 {@code detail} 里的机器可读码
     * 透到 {@code errorCode}（见 {@link #machineCodeOf}）；取不到就不填。
     */
    @SuppressWarnings("unchecked")
    private ResponseEntity<ApiResponse<Object>> unwrap(Map<?, ?> resp) {
        if (resp == null) {
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), "AI 服务无响应"));
        }
        Object success = resp.get("success");
        boolean ok = success == null || Boolean.TRUE.equals(success)
                || "true".equalsIgnoreCase(String.valueOf(success));
        if (!ok) {
            int code = 500;
            Object rawCode = resp.get("code");
            if (rawCode instanceof Number) {
                code = ((Number) rawCode).intValue();
            }
            String message = resp.get("message") == null ? "AI 服务返回失败" : String.valueOf(resp.get("message"));
            return ResponseEntity.status(code >= 400 && code < 600 ? code : 500)
                    .body(ApiResponse.error(code, machineCodeOf(resp), message));
        }
        return ResponseEntity.ok(ApiResponse.success((Object) resp.get("data")));
    }
}
