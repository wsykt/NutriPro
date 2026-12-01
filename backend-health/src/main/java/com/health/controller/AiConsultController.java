package com.health.controller;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.config.RestClientConfig;
import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.service.AiChatClientService;
import com.health.service.AiConsultService;
import com.health.service.AiContentService;
import com.health.service.AiExerciseService;
import com.health.service.AiNutritionService;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.client.HttpStatusCodeException;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import lombok.extern.slf4j.Slf4j;
import com.health.security.AccessAction;
import com.health.security.AccessDenialHttp;
import com.health.security.SubjectAccessDecision;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;

@Slf4j
@RestController
@RequestMapping("/api/ai")
@CrossOrigin
public class AiConsultController {

    /** 语音意图分析单次最大字符数（超出截断）：本地模型推理成本与文本长度正相关 */
    private static final int VOICE_INTENT_MAX_CHARS = 500;

    private final ProfileService profileService;
    private final FamilyRelationService familyRelationService;
    private final AiChatClientService aiChatClientService;
    private final AiConsultService aiConsultService;
    private final AiNutritionService aiNutritionService;
    private final AiExerciseService aiExerciseService;
    private final AiContentService aiContentService;
    private final RestClientConfig restClientConfig;
    private final RestTemplate aiRestTemplate;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public AiConsultController(ProfileService profileService,
                               FamilyRelationService familyRelationService,
                               AiChatClientService aiChatClientService,
                               AiConsultService aiConsultService,
                               AiNutritionService aiNutritionService,
                               AiExerciseService aiExerciseService,
                               AiContentService aiContentService,
                               RestClientConfig restClientConfig,
                               @Qualifier("aiRestTemplate") RestTemplate aiRestTemplate) {
        this.profileService = profileService;
        this.familyRelationService = familyRelationService;
        this.aiChatClientService = aiChatClientService;
        this.aiConsultService = aiConsultService;
        this.aiNutritionService = aiNutritionService;
        this.aiExerciseService = aiExerciseService;
        this.aiContentService = aiContentService;
        this.restClientConfig = restClientConfig;
        this.aiRestTemplate = aiRestTemplate;
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication, profileService);
    }

    /** 统一授权判定（docs/203），拒绝时抛出带原因的异常由全局处理器映射。 */
    private int requireOperateUserId(Integer currentUserId, Integer subjectId, AccessAction action) {
        return AuthUtil.requireOperateUserId(currentUserId, subjectId, action, familyRelationService);
    }

    @PostMapping("/consult")
    public ResponseEntity<ApiResponse<Map<String, Object>>> consult(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestHeader(name = "X-Anon-Token", required = false) String anonToken,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        String question = null;
        boolean highPerformance = false;
        if (body != null) {
            if (body.get("question") != null) {
                question = String.valueOf(body.get("question")).trim();
            }
            // 前端统一传 high_performance（蛇形）；兼容历史 highPerformance（驼峰）
            Object hp = body.get("high_performance");
            if (hp == null) hp = body.get("highPerformance");
            highPerformance = hp != null && Boolean.parseBoolean(String.valueOf(hp));
        }
        if (question == null || question.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请填写问题"));
        }

        try {
            String conversationId = body != null && body.get("conversation_id") != null
                    ? String.valueOf(body.get("conversation_id")) : null;
            Map<String, Object> result = aiConsultService.consult(current.getUserId(), targetId, question,
                    highPerformance, anonToken, conversationId);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (org.springframework.web.client.HttpClientErrorException e) {
            // 上游 4xx 还原成同样的状态码（越权就是 403，不是 500 也不是 200）
            int st = e.getRawStatusCode();
            HttpStatus hs = HttpStatus.resolve(st);
            return ResponseEntity.status(hs != null ? hs : HttpStatus.FORBIDDEN)
                    .body(ApiResponse.error(st, "无权访问该会话"));
        } catch (com.health.service.AiServiceUnavailableException e) {
            // 上游模型没跑成功 → 503。**不能包成 200**，否则前端把提示语当回答展示，
            // 历史里还会多一条"AI 说它没启动"的假对话。
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            e.getMessage()));
        } catch (com.health.security.SubjectAccessDeniedException e) {
            // 任务执行期间授权失效（docs/203）：原样抛出，由全局处理器映射 401/403/503，
            // 不能被下面的 Exception 兜底成 500。
            throw e;
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "AI 咨询失败：" + e.getMessage()));
        }
    }

    @PostMapping("/consult/stream")
    public SseEmitter consultStream(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestHeader(name = "X-Anon-Token", required = false) String anonToken,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        // P0-3：流式咨询链路长（快照构建 + AI 生成），120s 常误杀正常请求；
        // Service 侧已注册 onTimeout/onError 主动掐断上游，超时不再泄漏线程。
        SseEmitter emitter = new SseEmitter(300000L);
        if (current == null || current.getUserId() == null) {
            try {
                emitter.send(SseEmitter.event().name("error").data("{\"message\":\"请先登录\"}"));
            } catch (Exception e) {
                log.warn("SSE 发送登录错误事件失败: {}", e.getMessage());
            }
            emitter.complete();
            return emitter;
        }

        // 流式接口无法用统一异常返回 JSON，因此就地判定并把 errorCode 透传到 SSE error 事件，
        // 前端仍能区分"未登录 / 无关 / 关系已失效"（docs/203）。
        SubjectAccessDecision access = AuthUtil.decide(current.getUserId(), targetUserId,
                AccessAction.WRITE, familyRelationService);
        if (!access.isAllowed()) {
            try {
                emitter.send(SseEmitter.event().name("error").data(
                        "{\"message\":\"" + access.getReason().getDefaultMessage()
                                + "\",\"errorCode\":\"" + AccessDenialHttp.errorCode(access.getReason()) + "\"}"));
            } catch (Exception e) {
                log.warn("SSE 发送越权错误事件失败: {}", e.getMessage());
            }
            emitter.complete();
            return emitter;
        }
        int targetId = access.getSubjectId();

        String question = null;
        boolean highPerformance = false;
        List<String> images = null;
        Map<String, Object> capabilityHint = null;
        if (body != null) {
            if (body.get("question") != null) {
                question = String.valueOf(body.get("question")).trim();
            }
            Object hp = body.get("high_performance");
            if (hp == null) hp = body.get("highPerformance");
            highPerformance = hp != null && Boolean.parseBoolean(String.valueOf(hp));
            // P3-P3 多模态：图片 dataURL 列表（前端压缩后发送），缺省不传。
            // 此前这里从未提取 —— 前端一直发、ai_service 一直收，唯独 Java 层
            // 把 images 丢了，导致带图咨询静默退化成纯文本。
            Object imgObj = body.get("images");
            if (imgObj instanceof List) {
                List<String> parsed = new ArrayList<>();
                for (Object item : (List<?>) imgObj) {
                    if (item != null && !String.valueOf(item).isEmpty()) {
                        parsed.add(String.valueOf(item));
                    }
                }
                images = parsed.isEmpty() ? null : parsed;
            }
            // P3-P3 语音贯通：语音预览承诺的能力提示，仅作参考 —— ai_service 侧
            // 有规则闸门，冲突时服务端可否决。
            Object hintObj = body.get("capability_hint");
            if (hintObj instanceof Map) {
                Map<String, Object> parsed = new HashMap<>();
                for (Map.Entry<?, ?> e : ((Map<?, ?>) hintObj).entrySet()) {
                    parsed.put(String.valueOf(e.getKey()), e.getValue());
                }
                capabilityHint = parsed.isEmpty() ? null : parsed;
            }
        }
        if (question == null || question.isEmpty()) {
            try {
                emitter.send(SseEmitter.event().name("error").data("{\"message\":\"请填写问题\"}"));
            } catch (Exception e) {
                log.warn("SSE 发送参数缺失错误事件失败: {}", e.getMessage());
            }
            emitter.complete();
            return emitter;
        }

        String streamConvId = body != null && body.get("conversation_id") != null
                ? String.valueOf(body.get("conversation_id")) : null;
        aiConsultService.consultStream(emitter, targetId, question, highPerformance,
                images, capabilityHint, anonToken, streamConvId);
        return emitter;
    }

    /**
     * 语音转写文本 → 结构化意图（P3-P3）。
     *
     * <p>前端浏览器 STT 拿到 transcript 后调用本端点，由 AI 服务走本地 Ollama
     * 解析出 capability / slots / normalized_query，再回填输入框并随消息回传。</p>
     *
     * <p><b>2026-10-18 修复</b>：service 方法 {@code AiConsultService.voiceIntent()}
     * 早已写好，但没有任何 Controller 映射它——前端一直调
     * {@code POST /api/ai/voice/intent} 得到 404，catch 后静默降级成"直接填入原始
     * 转写文本"，语音能力路由整条链路实际从未生效（属于"写了没接线"类缺陷）。</p>
     */
    @PostMapping("/voice/intent")
    public ResponseEntity<ApiResponse<Map<String, Object>>> voiceIntent(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        Object raw = body != null ? body.get("transcript") : null;
        String transcript = raw != null ? String.valueOf(raw).trim() : "";
        if (transcript.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供语音转写文本"));
        }
        // 该链路会触发本地模型推理：限制单次输入长度（正常一句话远小于此），防超长文本拖垮本地模型
        if (transcript.length() > VOICE_INTENT_MAX_CHARS) {
            transcript = transcript.substring(0, VOICE_INTENT_MAX_CHARS);
        }

        try {
            Map<String, Object> result = aiConsultService.voiceIntent(transcript);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            // 不回显 e.getMessage()：可能含下游地址/堆栈细节
            log.error("语音意图分析失败: userId={}", current.getUserId(), e);
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "语音意图分析失败，请稍后重试"));
        }
    }

    @PostMapping("/voice/parse")
    public ResponseEntity<ApiResponse<Map<String, Object>>> parseVoice(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        String text = null;
        if (body != null && body.get("text") != null) {
            text = String.valueOf(body.get("text")).trim();
        }
        if (text == null || text.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供语音文本"));
        }

        try {
            Map<String, Object> result = aiNutritionService.parseVoice(current.getUserId(), text);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "语音解析失败：" + e.getMessage()));
        }
    }

    @PostMapping("/nutrition/analyze")
    public ResponseEntity<ApiResponse<Map<String, Object>>> analyzeNutrition(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);

        try {
            Map<String, Object> result = aiNutritionService.analyzeNutrition(targetId);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "营养分析失败：" + e.getMessage()));
        }
    }

    /**
     * 食物库体检看板：分类分布 + 数据质量（能量守恒）判定。
     *
     * <p>只读聚合端点。质量判据**只有一份**——AI 侧 {@code agent/food_quality.py}
     * 的 Atwater 双阈值 + 酒精豁免；Java 这里不做任何重算，只做登录校验与透传，
     * 避免"看板说这 14 条有问题、AI 却当它是好的"这种自相矛盾。</p>
     */
    @GetMapping("/food/quality-audit")
    public ResponseEntity<ApiResponse<Map<String, Object>>> foodQualityAudit(Authentication authentication) {
        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            Map<String, Object> result = aiChatClientService.getForMap("/food/library-audit", "食物库体检");
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            log.error("食物库体检失败: {}", e.getMessage(), e);
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "食物库体检失败，请稍后重试"));
        }
    }

    @PostMapping("/food/audit")
    public ResponseEntity<ApiResponse<Map<String, Object>>> auditFood(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        if (body == null || body.get("food_name") == null) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供食物名称"));
        }

        try {
            Map<String, Object> result = aiNutritionService.auditFood(body);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "食物审核失败：" + e.getMessage()));
        }
    }

    @PostMapping("/report/weekly")
    public ResponseEntity<ApiResponse<Map<String, Object>>> generateWeeklyReport(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        try {
            Map<String, Object> result = aiContentService.generateWeeklyReport(targetId);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "周报生成失败：" + e.getMessage()));
        }
    }

    @PostMapping("/article/generate")
    public ResponseEntity<ApiResponse<Map<String, Object>>> generateArticle(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        String topic = null;
        if (body != null && body.get("topic") != null) {
            topic = String.valueOf(body.get("topic")).trim();
        }
        if (topic == null || topic.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供文章主题"));
        }

        String targetCrowd = body != null ? String.valueOf(body.getOrDefault("target_crowd", "")) : "";

        try {
            Map<String, Object> result = aiContentService.generateArticle(topic, targetCrowd);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "文章生成失败：" + e.getMessage()));
        }
    }

    @PostMapping("/meal/parse")
    public ResponseEntity<ApiResponse<Map<String, Object>>> parseMeal(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        String text = null;
        if (body != null && body.get("text") != null) {
            text = String.valueOf(body.get("text")).trim();
        }
        if (text == null || text.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供饮食描述文本"));
        }

        String mealType = body != null ? String.valueOf(body.getOrDefault("meal_type", "")) : "";

        try {
            Map<String, Object> result = aiNutritionService.parseMeal(text, mealType);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "饮食解析失败：" + e.getMessage()));
        }
    }

    @PostMapping("/diet/plan")
    public ResponseEntity<ApiResponse<Map<String, Object>>> generateDietPlan(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        String goal = body != null ? String.valueOf(body.getOrDefault("goal", "")) : "";

        try {
            Map<String, Object> result = aiNutritionService.generateDietPlan(targetId, goal);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "膳食计划生成失败：" + e.getMessage()));
        }
    }

    @PostMapping("/generate-recipe")
    public ResponseEntity<ApiResponse<String>> generateRecipe(
            Authentication authentication,
            @RequestBody Map<String, Object> request) {

        User user = extractUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        String prompt = String.valueOf(request.getOrDefault("prompt", ""));
        if (prompt.trim().isEmpty()) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "请输入食谱需求"));
        }

        // 构建用户上下文
        StringBuilder userContext = new StringBuilder();
        userContext.append("用户类型：").append(user.getCrowdType() != null ? user.getCrowdType() : "普通用户").append("\n");
        if (user.getAge() != null) userContext.append("年龄：").append(user.getAge()).append("岁\n");
        if (user.getGender() != null) userContext.append("性别：").append(user.getGender()).append("\n");
        if (user.getWeight() != null) userContext.append("体重：").append(user.getWeight()).append("kg\n");
        if (user.getHeight() != null) userContext.append("身高：").append(user.getHeight()).append("cm\n");
        if (user.getAllergicFoods() != null && !user.getAllergicFoods().trim().isEmpty())
            userContext.append("过敏食材：").append(user.getAllergicFoods()).append("\n");
        if (user.getDietaryRestrictions() != null && !user.getDietaryRestrictions().trim().isEmpty())
            userContext.append("饮食限制：").append(user.getDietaryRestrictions()).append("\n");
        if (user.getTastePreference() != null && !user.getTastePreference().trim().isEmpty() &&
                !"清淡".equals(user.getTastePreference()))
            userContext.append("口味偏好：").append(user.getTastePreference()).append("\n");

        // 更完善的系统提示，包含烹饪步骤，去除图片相关
        String systemPrompt = "你是一位专业营养师，请根据用户需求生成一份健康食谱。\n\n" +
                "【用户信息】\n" + userContext.toString() + "\n" +
                "【用户需求】" + prompt + "\n\n" +
                "请严格按以下JSON格式输出（不要包含markdown代码块标记，仅输出纯JSON）：\n" +
                "{\n" +
                "  \"name\": \"食谱名称\",\n" +
                "  \"description\": \"简短描述\",\n" +
                "  \"calories\": 总热量(整数),\n" +
                "  \"protein\": 蛋白质克数(整数),\n" +
                "  \"fat\": 脂肪克数(整数),\n" +
                "  \"carbs\": 碳水化合物克数(整数),\n" +
                "  \"fiber\": 膳食纤维克数(整数),\n" +
                "  \"tags\": [\"标签1\", \"标签2\"],\n" +
                "  \"ingredients\": [\n" +
                "    {\"ingredient_name\": \"食材名\", \"amount\": 用量, \"unit\": \"单位\"}\n" +
                "  ],\n" +
                "  \"steps\": [\"步骤1描述\", \"步骤2描述\", \"步骤3描述\"]\n" +
                "}\n" +
                "注意：营养素单位为每份克数，热量为kcal。" +
                "tags中至少包含1个与用户类型匹配的标签。" +
                "确保食材适合该用户（如过敏、饮食限制等）。\n";

        try {
            String reply = aiChatClientService.callRecipeApi(systemPrompt, prompt);
            return ResponseEntity.ok(ApiResponse.success(reply));
        } catch (Exception e) {
            // 安全加固：不再兜底返回假食谱（避免把 AI 失败伪装成成功结果误导用户），
            // 如实返回错误（含熔断提示），由前端展示失败状态。
            log.error("AI生成食谱失败: {}", e.getMessage(), e);
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), "AI生成食谱失败：" + e.getMessage()));
        }
    }

    @PostMapping("/recipe/recommend")
    public ResponseEntity<ApiResponse<Map<String, Object>>> recommendRecipe(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        try {
            Map<String, Object> result = aiNutritionService.recommendRecipe(current.getUserId(), body);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "菜谱推荐失败：" + e.getMessage()));
        }
    }

    @PostMapping("/exercise/advice")
    public ResponseEntity<ApiResponse<Map<String, Object>>> adviseExercise(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        try {
            Map<String, Object> result = aiExerciseService.adviseExercise(targetId, body);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "运动建议生成失败：" + e.getMessage()));
        }
    }

    /**
     * 本地知识库检索：供前端 AI 分析周报/月报时，按营养问题（蛋白质超标/碳水不足等）检索知识卡片，
     * 将命中内容注入提示词后发给大模型。透传调用 AI 服务 /api/v1/retrieve。
     */
    @PostMapping("/knowledge/retrieve")
    public ResponseEntity<ApiResponse<Map<String, Object>>> retrieveKnowledge(
            Authentication authentication,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        String query = body != null ? String.valueOf(body.getOrDefault("query", "")).trim() : "";
        if (query.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "请提供检索关键词"));
        }
        int topK = 3;
        if (body != null && body.get("top_k") != null) {
            try {
                topK = Integer.parseInt(String.valueOf(body.get("top_k")));
            } catch (Exception e) {
                log.debug("top_k 参数解析失败，使用默认值 {}: {}", topK, e.getMessage());
            }
        }
        if (topK < 1 || topK > 10) topK = 3;
        String crowd = body != null ? String.valueOf(body.getOrDefault("target_crowd", "")) : "";

        try {
            Map<String, Object> requestBody = new LinkedHashMap<>();
            requestBody.put("query", query);
            requestBody.put("top_k", topK);
            requestBody.put("target_crowd", crowd);

            // 场景适用性门禁需要**服务端可信**的人群上下文：这里只从登录用户档案
            // 组装 age/height_cm/weight_kg/crowd_type（BMI 由 AI 侧按身高体重算，
            // 不在两处各写一份公式）。不传请求体自报的 target_crowd 当人群依据 ——
            // 前端可伪造；AI 侧没有快照时仍对试点证据一律扣留，属预期保守口径。
            Map<String, Object> scenarioProfile = new LinkedHashMap<>();
            scenarioProfile.put("age", current.getAge());
            scenarioProfile.put("height_cm", current.getHeight());
            scenarioProfile.put("weight_kg", current.getWeight());
            if (current.getCrowdType() != null && !current.getCrowdType().trim().isEmpty()) {
                scenarioProfile.put("crowd_type", current.getCrowdType());
            }
            Map<String, Object> healthSnapshot = new LinkedHashMap<>();
            healthSnapshot.put("profile", scenarioProfile);
            requestBody.put("health_snapshot", healthSnapshot);

            HttpHeaders headers = new HttpHeaders();
            headers.setContentType(MediaType.APPLICATION_JSON);
            HttpEntity<String> entity = new HttpEntity<>(objectMapper.writeValueAsString(requestBody), headers);

            ResponseEntity<String> resp = aiRestTemplate.postForEntity(
                    restClientConfig.getAiBaseUrl() + "/retrieve", entity, String.class);
            Map<String, Object> aiResult = objectMapper.readValue(resp.getBody(), Map.class);

            // 精简透传：只保留 content 与来源，控制响应体积
            List<Map<String, Object>> items = new ArrayList<>();
            Object rawResults = aiResult.get("results");
            if (rawResults instanceof List) {
                for (Object o : (List<?>) rawResults) {
                    if (!(o instanceof Map)) continue;
                    Map<?, ?> m = (Map<?, ?>) o;
                    Object content = m.get("content");
                    if (content == null || String.valueOf(content).trim().isEmpty()) continue;
                    Map<String, Object> item = new LinkedHashMap<>();
                    item.put("content", String.valueOf(content).trim());
                    Object meta = m.get("metadata");
                    String source = "";
                    if (meta instanceof Map) {
                        Object s = ((Map<?, ?>) meta).get("source");
                        if (s != null) source = String.valueOf(s);
                    }
                    item.put("source", source);
                    items.add(item);
                }
            }

            Map<String, Object> result = new LinkedHashMap<>();
            result.put("query", query);
            result.put("total", items.size());
            result.put("results", items);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                            "知识库检索失败：" + e.getMessage()));
        }
    }

    /**
     * 对话回溯：拉取某会话的带标号轮次 + 分叉点（07 §5 多分支的读取侧）。
     *
     * <p>⚠️ 文档与代码漂移修复（2026-10-17）：docs/04 第 12 轮声称本端点已交付，
     * 但 Java 侧实际从未落地 —— 前端 {@code api.conversationTurns} 一直调
     * {@code /ai/conversation/turns} 并静默降级为空面板。本轮补齐。</p>
     *
     * <p>归属校验双层：本层做登录态 + 亲属越权（targetUserId），
     * ai_service 层用 conversations 表归属记录再校验一次（defense in depth）。</p>
     */
    @GetMapping("/conversation/turns")
    public ResponseEntity<ApiResponse<Map<String, Object>>> conversationTurns(
            Authentication authentication,
            @RequestParam(name = "conversation_id") String conversationId,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            // 匿名会话凭证：**只走 header**，不进 URL（URL 会进访问日志/referer）
            @RequestHeader(name = "X-Anon-Token", required = false) String anonToken) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);
        if (conversationId == null || conversationId.trim().isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 conversation_id"));
        }

        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/conversation/turns?conversation_id={cid}&user_id={uid}";
            Map<?, ?> payload = exchangeWithAnonToken(url, anonToken,
                    conversationId, targetId);
            if (payload == null) {
                return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), "对话回溯服务无响应"));
            }
            // 上游 4xx/5xx 被 exchangeWithAnonToken 转成了普通 Map，
            // 这里把**原状态码**还原成 HTTP 语义（403 就是 403，500 就是 500）
            Object upstream = payload.get("_upstream_status");
            if (upstream != null) {
                int st = Integer.parseInt(String.valueOf(upstream));
                HttpStatus hs = HttpStatus.resolve(st);
                return ResponseEntity.status(hs != null ? hs : HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(st, String.valueOf(payload.get("message"))));
            }
            Object code = payload.get("code");
            if (code != null && "403".equals(String.valueOf(code))) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(), "无权查看该会话"));
            }
            if (Boolean.FALSE.equals(payload.get("success"))) {
                return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                                String.valueOf(payload.get("message"))));
            }
            Object data = payload.get("data");
            @SuppressWarnings("unchecked")
            Map<String, Object> result = data instanceof Map
                    ? (Map<String, Object>) data : new HashMap<>();
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            log.warn("对话回溯转发失败: conversationId={}, error={}", conversationId, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                            "对话回溯暂时不可用"));
        }
    }

    /**
     * 单条回答召回（按 #编号）。
     *
     * <p>与列表端点**共用同一套归属校验**：只保护"查看列表"却漏掉"单条召回"，
     * 等于留了个后门（docs/115）。</p>
     */
    @GetMapping("/conversation/turn")
    public ResponseEntity<ApiResponse<Map<String, Object>>> conversationTurn(
            Authentication authentication,
            @RequestParam(name = "conversation_id") String conversationId,
            @RequestParam(name = "seq") Integer seq,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestHeader(name = "X-Anon-Token", required = false) String anonToken) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);
        if (conversationId == null || conversationId.trim().isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 conversation_id"));
        }
        if (seq == null || seq <= 0) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少有效的 seq"));
        }

        try {
            String url = restClientConfig.getAiBaseUrl()
                    + "/conversation/turn?conversation_id={cid}&seq={seq}&user_id={uid}";
            Map<?, ?> payload = exchangeWithAnonToken(url, anonToken,
                    conversationId, seq, targetId);
            if (payload == null) {
                return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), "对话回溯服务无响应"));
            }
            Object upstream = payload.get("_upstream_status");
            if (upstream != null) {
                int st = Integer.parseInt(String.valueOf(upstream));
                HttpStatus hs = HttpStatus.resolve(st);
                return ResponseEntity.status(hs != null ? hs : HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(st, String.valueOf(payload.get("message"))));
            }
            Object code = payload.get("code");
            if (code != null && "403".equals(String.valueOf(code))) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(), "无权查看该回答"));
            }
            if (Boolean.FALSE.equals(payload.get("success"))) {
                return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                                String.valueOf(payload.get("message"))));
            }
            Object data = payload.get("data");
            @SuppressWarnings("unchecked")
            Map<String, Object> result = data instanceof Map
                    ? (Map<String, Object>) data : new HashMap<>();
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            log.warn("单条召回转发失败: conversationId={}, seq={}, error={}",
                    conversationId, seq, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                            "单条召回暂时不可用"));
        }
    }

    /**
     * 带匿名凭证转发。**凭证只放 header**，绝不拼进 URL。
     *
     * <p>没有凭证时也照常转发 —— 登录会话不需要它，由 ai_service 按归属校验；
     * 匿名会话缺凭证会得到 403，这层不替它做决定。</p>
     */
    @SuppressWarnings({"rawtypes", "unchecked"})
    private Map<?, ?> exchangeWithAnonToken(String url, String anonToken, Object... vars) {
        HttpHeaders headers = new HttpHeaders();
        if (anonToken != null && !anonToken.trim().isEmpty()) {
            headers.set("X-Anon-Token", anonToken.trim());
        }
        try {
            ResponseEntity<Map> resp = aiRestTemplate.exchange(
                    url, HttpMethod.GET, new HttpEntity<Void>(headers), Map.class, vars);
            return resp.getBody();
        } catch (HttpStatusCodeException e) {
            // RestTemplate 默认把 4xx/5xx 当异常抛。但 ai_service 的 403 是**业务语义**
            // （无权查看该会话），必须原样交给上层判断，不能一律翻成 502。
            // 不这么做的话，越权访问会被报成"服务不可用"，把安全问题伪装成故障。
            int upstreamStatus = e.getRawStatusCode();
            Map<String, Object> err = new HashMap<>();
            err.put("success", false);
            err.put("code", upstreamStatus);
            // 上游状态码原样保留：上层据此返回**同样的** HTTP 状态，
            // 不能把 500 也报成 403，也不能把 403 包成 200。
            err.put("_upstream_status", upstreamStatus);
            // 只回填可对外的话术；上游正文可能含内部路径/堆栈，不直接抛给调用方
            String body = e.getResponseBodyAsString();
            String safeMsg = "对话回溯服务返回 " + upstreamStatus;
            if (body != null) {
                int idx = body.indexOf("\"message\":\"");
                if (idx >= 0) {
                    int start = idx + 11;
                    int end = body.indexOf('"', start);
                    if (end > start) {
                        String m = body.substring(start, end);
                        // 长度和字符都收一下，避免把上游内部信息整段透出去
                        if (m.length() <= 60 && m.indexOf('/') < 0 && m.indexOf('\\') < 0) {
                            safeMsg = m;
                        }
                    }
                }
            }
            err.put("message", safeMsg);
            log.info("对话回溯上游返回 {}：{}", upstreamStatus,
                    body != null && body.length() > 200 ? body.substring(0, 200) : body);
            return err;
        }
    }

    /**
     * 写回确认（F-6 两段式写回流的第二段）：用户确认后才落库。
     *
     * <p>安全口径：① 登录态 + 亲属越权；② **user_id 由本层注入**（请求体里的
     * user_id 一律剥掉）—— 提议卡片在客户端手里，其字段不可信；
     * ③ ai_service 侧的 CONNECTOR_WRITE_ENABLED 闸门仍然生效。</p>
     */
    @PostMapping("/connector/write/confirm")
    public ResponseEntity<ApiResponse<Map<String, Object>>> confirmWrite(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);
        if (body == null || body.get("connector") == null
                || String.valueOf(body.get("connector")).trim().isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 connector"));
        }
        if (!(body.get("params") instanceof Map)) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), "缺少 params"));
        }

        // 防越权写：客户端传来的 user_id / actor_id 一律剥离，用本层解析出的身份
        Map<String, Object> forward = new LinkedHashMap<>(body);
        forward.remove("user_id");
        forward.remove("actor_id");
        forward.remove("actorId");
        @SuppressWarnings("unchecked")
        Map<String, Object> params = new LinkedHashMap<>((Map<String, Object>) body.get("params"));
        params.remove("user_id");
        params.remove("actor_id");
        params.remove("actorId");
        forward.put("params", params);
        forward.put("user_id", targetId);
        // 操作人贯通（docs/214）：AI 侧排队期间若解绑，内部写端会用同一个 id 复查权限
        forward.put("actor_id", current.getUserId());

        try {
            // 用户链路同样剥离管理员元数据；用带状态的版本，保证 409 内容冲突不被吞成 502
            AiChatClientService.UpstreamResult upstream = aiChatClientService.postForMapWithStatus(
                    "/connector/write/confirm", forward, "写回确认");
            Map<String, Object> result = upstream.getBody();
            if (upstream.getStatus() == HttpStatus.CONFLICT.value()) {
                Object message = result == null ? null : result.get("message");
                return ResponseEntity.status(HttpStatus.CONFLICT)
                        .body(ApiResponse.error(HttpStatus.CONFLICT.value(),
                                "IDEMPOTENCY_CONTENT_CONFLICT",
                                message == null
                                        ? "这次提交的内容和上次不一致，未写入任何记录"
                                        : String.valueOf(message)));
            }
            // 写回授权复查失败（docs/214）：保留独立状态码与机器码，不能伪装成 502/500
            Object errorCode = result == null ? null : result.get("detail");
            String message = result == null || result.get("message") == null
                    ? "这次写回没有通过授权复查，未写入任何记录"
                    : String.valueOf(result.get("message"));
            if (ErrorCode.WRITEBACK_NOT_AUTHORIZED.equals(errorCode)) {
                return ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(),
                                ErrorCode.WRITEBACK_NOT_AUTHORIZED, message));
            }
            if (ErrorCode.WRITEBACK_ACTOR_REQUIRED.equals(errorCode)) {
                return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                        .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(),
                                ErrorCode.WRITEBACK_ACTOR_REQUIRED, message));
            }
            if (ErrorCode.WRITEBACK_AUTH_UNAVAILABLE.equals(errorCode)) {
                return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                        .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                                ErrorCode.WRITEBACK_AUTH_UNAVAILABLE, message));
            }
            if (upstream.getStatus() >= 400 || (result != null && result.get("error") != null)) {
                return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                        .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(),
                                String.valueOf(result == null ? "AI 服务返回空响应" : result.get("error"))));
            }
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            log.warn("写回确认转发失败: targetId={}, error={}", targetId, e.getMessage());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY)
                    .body(ApiResponse.error(HttpStatus.BAD_GATEWAY.value(), "写回确认暂时不可用"));
        }
    }
}
