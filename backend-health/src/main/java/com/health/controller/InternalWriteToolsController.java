package com.health.controller;

import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.ExerciseRecord;
import com.health.entity.Food;
import com.health.entity.User;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FoodRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDeniedException;
import com.health.security.SubjectAccessService;
import com.health.service.ProfileCorrectionService;
import com.health.service.ToolWriteIdempotencyStore;
import com.health.service.ToolWriteIdempotencyStore.Claim;
import com.health.util.ErrorCode;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.bind.annotation.*;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * AI 写回工具端点（F-5：连接器协议化的写侧）。
 *
 * <p>背景：P1 工具回拉只解决了"AI 按需读数据"。AI 帮记饮食/运动这类写回场景
 * 需要一条对称的写通道，但写操作的风险量级完全不同，因此：</p>
 *
 * <p><b>与读端点刻意分离</b>：读端点在 {@code /api/internal/tools}（InternalToolsController，
 * 全类只读是写死的不变量），写端点在本类 {@code /api/internal/tools-write}——
 * URL 前缀不同，治理边界在路径上就看得见，审计时按前缀分流。</p>
 *
 * <p><b>双重确认治理</b>：本端点验证"调用方是有令牌的内部服务"；
 * "这次写是否经过用户确认"由 AI 侧裁决（connectors 包 write 连接器默认拒绝，
 * 需 CONNECTOR_WRITE_ENABLED + confirm=True 双条件）。Java 侧不依赖前端会话，
 * 而是信任 AI 侧透传的 {@code actorId} 并用本地策略复查——因为请求可能在
 * AI 队列里停留，入口处的授权不能代表落库时仍然有效（docs/214）。</p>
 *
 * <p><b>安全模型与读端点一致</b>：密钥未配置（空）直接拒绝，绝不裸奔；
 * 写入字段全部白名单校验（类型/范围/长度），不接客户端任意字段。</p>
 *
 * <p><b>操作人贯通（docs/214）</b>：写端不再只认 {@code userId}（数据归属人），
 * 还必须收到 {@code actorId}（发起这次写回的人）。落库前用
 * {@link SubjectAccessService} 复查"此人此刻是否仍有权代表该 subject 写"——
 * AI 侧队列中已排队、但用户随后解绑的写回会在这里被拒绝，且不产生任何写入。
 * 缺少 actorId 一律 fail-closed（400 {@code WRITEBACK_ACTOR_REQUIRED}），
 * 不做"无身份放行"。</p>
 */
@Slf4j
@RestController
@RequestMapping("/api/internal/tools-write")
public class InternalWriteToolsController {

    /** 运动时长上限（分钟）：超过 24 小时视为异常输入，防呆。 */
    private static final int MAX_DURATION_MIN = 1440;
    /** 备注长度上限（字符）。 */
    private static final int MAX_NOTE_LEN = 500;
    /** 运动类型长度上限（字符）。 */
    private static final int MAX_TYPE_LEN = 50;
    /** 食用重量上限（克）：超过 5kg 视为异常输入。 */
    private static final int MAX_EAT_WEIGHT = 5000;
    /** 餐次白名单：与前端/饮食记录页保持同一口径，未知值不落库。 */
    private static final Set<String> MEAL_TYPES =
            new HashSet<>(Arrays.asList("早餐", "午餐", "晚餐", "加餐", "未分类"));
    /** 幂等令牌长度上限（与幂等表 client_token 列宽一致）。 */
    private static final int MAX_TOKEN_LEN = 64;

    @Value("${health.ai-service.internal-token:}")
    private String internalToken;

    private final ExerciseRecordRepository exerciseRecordRepository;
    private final UserRepository userRepository;
    private final DietMealRepository dietMealRepository;
    private final DietItemRepository dietItemRepository;
    private final FoodRepository foodRepository;
    private final TransactionTemplate transactionTemplate;
    /** 写端持久化幂等（WP-11）：token → 首次成功结果，跨实例/重启有效。 */
    private final ToolWriteIdempotencyStore idempotencyStore;
    /** 与前台同一套主体授权策略（docs/203）：写端在落库前复查操作人权限。 */
    private final SubjectAccessService subjectAccessService;
    /** 对话中用户明确陈述的档案更正落库（docs/228）。 */
    private final ProfileCorrectionService profileCorrectionService;

    public InternalWriteToolsController(ExerciseRecordRepository exerciseRecordRepository,
                                        UserRepository userRepository,
                                        DietMealRepository dietMealRepository,
                                        DietItemRepository dietItemRepository,
                                        FoodRepository foodRepository,
                                        PlatformTransactionManager transactionManager,
                                        ToolWriteIdempotencyStore idempotencyStore,
                                        SubjectAccessService subjectAccessService,
                                        ProfileCorrectionService profileCorrectionService) {
        this.exerciseRecordRepository = exerciseRecordRepository;
        this.userRepository = userRepository;
        this.dietMealRepository = dietMealRepository;
        this.dietItemRepository = dietItemRepository;
        this.foodRepository = foodRepository;
        this.transactionTemplate = new TransactionTemplate(transactionManager);
        this.idempotencyStore = idempotencyStore;
        this.subjectAccessService = subjectAccessService;
        this.profileCorrectionService = profileCorrectionService;
    }

    private boolean denied(String token) {
        return internalToken == null || internalToken.isEmpty()
                || token == null || !internalToken.equals(token);
    }

    private static Map<String, Object> ok(Map<String, Object> data) {
        Map<String, Object> r = new LinkedHashMap<>();
        r.put("ok", true);
        r.put("data", data);
        return r;
    }

    private static Map<String, Object> fail(String msg) {
        Map<String, Object> r = new LinkedHashMap<>();
        r.put("ok", false);
        r.put("error", msg);
        return r;
    }

    /** 带机器可读错误码的失败响应（docs/221：超限要能被调用方区分）。 */
    private static Map<String, Object> fail(String code, String msg) {
        Map<String, Object> r = new LinkedHashMap<>();
        r.put("ok", false);
        r.put("code", code);
        r.put("error", msg);
        return r;
    }

    // ==================== 操作人贯通与落库前授权复查（docs/214） ====================

    /** 旧调用方未带操作人：明确拒绝（fail-closed），不提供"无身份照写"分支。 */
    private static ResponseEntity<Map<String, Object>> actorRequired() {
        Map<String, Object> r = fail("missing actorId (writeback actor identity is required)");
        r.put("code", ErrorCode.WRITEBACK_ACTOR_REQUIRED);
        return ResponseEntity.badRequest().body(r);
    }

    private static Integer actorOf(Map<String, Object> body) {
        Integer actorId = toInt(body.get("actorId"));
        return (actorId == null || actorId <= 0) ? null : actorId;
    }

    /** 落库前的授权复查：与前台同一套策略，保证"解绑即时生效"。 */
    private void authorizeWrite(Integer actorId, Integer userId) {
        subjectAccessService.requireSubject(actorId, userId, AccessAction.WRITE);
    }

    /**
     * 身份校验失败 → 独立 HTTP 状态 + 独立机器码。
     *
     * <p>与幂等语义刻意分开：内容冲突是 409 {@code IDEMPOTENCY_CONTENT_CONFLICT}，
     * 重复写入是 409 {@code duplicate write in progress}，这里分别是
     * 403 {@code WRITEBACK_NOT_AUTHORIZED} / 503 {@code WRITEBACK_AUTH_UNAVAILABLE} /
     * 400 {@code WRITEBACK_ACTOR_REQUIRED}——调用方按 code 分支，不会误当成可重试的内容问题。</p>
     */
    private static ResponseEntity<Map<String, Object>> writebackDenied(AccessDenialReason reason) {
        HttpStatus status;
        String code;
        switch (reason) {
            case LOOKUP_UNAVAILABLE:
                status = HttpStatus.SERVICE_UNAVAILABLE;
                code = ErrorCode.WRITEBACK_AUTH_UNAVAILABLE;
                break;
            case UNAUTHENTICATED:
                status = HttpStatus.UNAUTHORIZED;
                code = ErrorCode.WRITEBACK_ACTOR_REQUIRED;
                break;
            default:
                status = HttpStatus.FORBIDDEN;
                code = ErrorCode.WRITEBACK_NOT_AUTHORIZED;
                break;
        }
        Map<String, Object> r = fail("writeback not authorized: " + reason.name());
        r.put("code", code);
        r.put("reason", reason.name());
        return ResponseEntity.status(status).body(r);
    }

    // ==================== 幂等（WP-11：持久化表） ====================

    /**
     * 取幂等令牌（仅 trim，<b>绝不截断</b>）。
     *
     * <p>旧实现把超过 64 字符的 token 截成前 64 位，导致"前 64 位相同的两个不同 token"
     * 被唯一索引判成同一次写，第二次请求会被错误地回放第一次的结果。超长现在由
     * {@link #tokenTooLong(String)} 明确拒绝（docs/195）。</p>
     */
    private static String tokenOf(Map<String, Object> body) {
        return str(body.get("clientToken")).trim();
    }

    /**
     * 超长令牌直接 400。
     *
     * <p>选择"拒绝"而不是"改存摘要"：库中已有 token 都是 32 位 uuid hex，
     * 原样存原样查，升级后旧行照常命中；若把所有 token 改成摘要，旧行会全部失配，
     * 重试会绕过幂等表再写一条。拒绝只影响本就不受支持的超长令牌，且错误明确。</p>
     */
    private static ResponseEntity<Map<String, Object>> tokenTooLong(String clientToken) {
        if (clientToken.length() <= MAX_TOKEN_LEN) {
            return null;
        }
        return ResponseEntity.badRequest()
                .body(fail("clientToken too long (max " + MAX_TOKEN_LEN + " chars)"));
    }

    /**
     * 幂等表不可用：fail-closed 返回 503，而不是"照写"。
     *
     * <p>"照写"会在重试/多实例下写出重复记录，而这正是本包要消除的问题；
     * 宁可让调用方拿到明确的可重试错误。</p>
     */
    private static ResponseEntity<Map<String, Object>> idempotencyUnavailable(String endpoint, RuntimeException e) {
        log.error("写端幂等存储不可用（{}）: {}", endpoint, e.getMessage());
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .body(fail("idempotency store unavailable"));
    }

    /** 已写过的 token：回放首次成功结果，并显式标记这是去重响应。 */
    private static ResponseEntity<Map<String, Object>> replay(Claim claim) {
        Map<String, Object> data = claim.data();
        data.put("deduplicated", true);
        return ResponseEntity.ok(ok(data));
    }

    /** 同 token 的另一笔请求仍在写（等待超时）：本次不写，让调用方稍后用同一 token 重试。 */
    private static ResponseEntity<Map<String, Object>> inProgress(String endpoint) {
        log.warn("内部写回端点同 token 并发重复提交（{}），本次不写", endpoint);
        return ResponseEntity.status(HttpStatus.CONFLICT).body(fail("duplicate write in progress"));
    }

    /**
     * 同 token 已写入过<b>不同内容</b>：本次既不能写、也不能回放旧结果（docs/198）。
     *
     * <p>用 409 + 机器可读 {@code code} 与非 409 的"并发进行中"区分开；
     * Python/前端按 {@code code} 分支，不靠文案匹配。</p>
     */
    private static ResponseEntity<Map<String, Object>> contentConflict(String endpoint) {
        log.warn("内部写回端点同 token 内容冲突（{}），本次不写、不回放", endpoint);
        Map<String, Object> r = fail("clientToken already used with different content");
        r.put("code", "IDEMPOTENCY_CONTENT_CONFLICT");
        r.put("conflict", true);
        return ResponseEntity.status(HttpStatus.CONFLICT).body(r);
    }

    // ==================== 内容指纹（docs/198） ====================

    /** 运动写回的实际落库内容。 */
    private static Map<String, Object> exerciseFingerprint(Integer userId, String exerciseType,
                                                          Integer durationMin, LocalDate recordDate,
                                                          String note) {
        Map<String, Object> fp = new LinkedHashMap<>();
        fp.put("userId", userId);
        fp.put("exerciseType", exerciseType);
        fp.put("durationMin", durationMin);
        fp.put("recordDate", recordDate.toString());
        fp.put("note", note);
        return fp;
    }

    /** 单条饮食写回的实际落库内容（food 用解析后的 id，不用可能变化的名称）。 */
    private static Map<String, Object> dietFingerprint(Integer userId, String eatDate, String mealType,
                                                      Integer foodId, Integer eatWeight, String note) {
        Map<String, Object> fp = new LinkedHashMap<>();
        fp.put("userId", userId);
        fp.put("eatDate", eatDate);
        fp.put("mealType", mealType);
        fp.put("foodId", foodId);
        fp.put("eatWeight", eatWeight);
        fp.put("note", note);
        return fp;
    }

    /** 批量饮食写回：明细条数与每条的 (食物, 份量) 都进指纹。 */
    private static Map<String, Object> dietBatchFingerprint(Integer userId, String eatDate, String mealType,
                                                            String note, List<DietLine> lines) {
        List<Map<String, Object>> items = new ArrayList<>();
        for (DietLine line : lines) {
            Map<String, Object> one = new LinkedHashMap<>();
            one.put("foodId", line.foodId);
            one.put("eatWeight", line.eatWeight);
            items.add(one);
        }
        Map<String, Object> fp = new LinkedHashMap<>();
        fp.put("userId", userId);
        fp.put("eatDate", eatDate);
        fp.put("mealType", mealType);
        fp.put("note", note);
        fp.put("items", items);
        return fp;
    }

    /**
     * 写回一条运动记录（AI 帮记运动的下半段）。
     *
     * <p>入参全部白名单：userId / exerciseType / durationMin / recordDate / note，
     * 以及幂等令牌 clientToken（可选，旧客户端不带时保持原有行为）。</p>
     */
    @PostMapping("/exercise-add")
    public ResponseEntity<Map<String, Object>> addExercise(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestBody(required = false) Map<String, Object> body) {
        if (denied(token)) {
            log.warn("内部写回端点拒绝未授权访问: /exercise-add");
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        }
        if (body == null) {
            return ResponseEntity.badRequest().body(fail("missing body"));
        }

        Integer userId = toInt(body.get("userId"));
        if (userId == null || userId <= 0) {
            return ResponseEntity.badRequest().body(fail("invalid userId"));
        }
        Integer actorId = actorOf(body);
        if (actorId == null) {
            return actorRequired();
        }
        try {
            authorizeWrite(actorId, userId);
        } catch (SubjectAccessDeniedException e) {
            return writebackDenied(e.getReason());
        }
        if (!userRepository.existsById(userId)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(fail("user not found"));
        }

        String exerciseType = str(body.get("exerciseType")).trim();
        if (exerciseType.isEmpty()) {
            return ResponseEntity.badRequest().body(fail("missing exerciseType"));
        }
        if (exerciseType.length() > MAX_TYPE_LEN) {
            return ResponseEntity.badRequest().body(fail("exerciseType too long"));
        }

        Integer durationMin = toInt(body.get("durationMin"));
        if (durationMin == null || durationMin <= 0 || durationMin > MAX_DURATION_MIN) {
            return ResponseEntity.badRequest().body(fail("invalid durationMin"));
        }

        LocalDate recordDate = LocalDate.now();
        String dateStr = str(body.get("recordDate")).trim();
        if (!dateStr.isEmpty()) {
            try {
                recordDate = LocalDate.parse(dateStr, DateTimeFormatter.ISO_LOCAL_DATE);
            } catch (DateTimeParseException e) {
                return ResponseEntity.badRequest().body(fail("invalid recordDate"));
            }
        }

        String note = str(body.get("note")).trim();
        if (note.length() > MAX_NOTE_LEN) {
            note = note.substring(0, MAX_NOTE_LEN);
        }

        String clientToken = tokenOf(body);
        ResponseEntity<Map<String, Object>> tokenError = tokenTooLong(clientToken);
        if (tokenError != null) {
            return tokenError;
        }
        Claim claim = null;
        if (!clientToken.isEmpty()) {
            String contentHash = ToolWriteIdempotencyStore.fingerprint(
                    exerciseFingerprint(userId, exerciseType, durationMin, recordDate, note));
            try {
                claim = idempotencyStore.claim(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, clientToken, contentHash);
            } catch (RuntimeException e) {
                return idempotencyUnavailable("/exercise-add", e);
            }
            if (claim.isDone()) {
                return replay(claim);
            }
            if (claim.isConflict()) {
                return contentConflict("/exercise-add");
            }
            if (claim.isBusy()) {
                return inProgress("/exercise-add");
            }
        }

        Map<String, Object> data = new LinkedHashMap<>();
        final LocalDate writeDate = recordDate;
        final String writeNote = note;
        final String claimId = claim == null ? null : claim.claimId();
        if (claim == null) {
            try {
                ExerciseRecord saved = saveExercise(actorId, userId, exerciseType, durationMin,
                        writeDate, writeNote);
                fillExerciseData(data, saved);
            } catch (SubjectAccessDeniedException e) {
                return writebackDenied(e.getReason());
            }
        } else {
            try {
                // 业务写入 + 幂等标记同一事务：标记失败则记录一起回滚，不会"写了但说没写"
                transactionTemplate.execute(status -> {
                    ExerciseRecord saved = saveExercise(actorId, userId, exerciseType, durationMin,
                            writeDate, writeNote);
                    fillExerciseData(data, saved);
                    idempotencyStore.markSuccess(userId,
                            ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, clientToken, claimId, data);
                    return null;
                });
            } catch (SubjectAccessDeniedException e) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, clientToken, claimId);
                return writebackDenied(e.getReason());
            } catch (RuntimeException e) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, clientToken, claimId);
                throw e;
            }
        }
        log.info("内部写回运动记录: userId={} type={} dur={} id={}",
                userId, exerciseType, durationMin, data.get("id"));
        return ResponseEntity.ok(ok(data));
    }

    private static void fillExerciseData(Map<String, Object> data, ExerciseRecord saved) {
        data.put("id", saved.getId());
        data.put("user_id", saved.getUserId());
        data.put("exercise_type", saved.getExerciseType());
        data.put("duration_min", saved.getDurationMin());
        data.put("record_date", saved.getRecordDate() == null ? null : saved.getRecordDate().toString());
        data.put("status", saved.getStatus());
    }

    private ExerciseRecord saveExercise(Integer actorId, Integer userId, String exerciseType,
                                        Integer durationMin, LocalDate recordDate, String note) {
        // 落库前最后一次复查：即使请求在排队期间被解绑，也不会写出这一条
        authorizeWrite(actorId, userId);
        ExerciseRecord rec = new ExerciseRecord();
        rec.setUserId(userId);
        rec.setExerciseType(exerciseType);
        rec.setDurationMin(durationMin);
        rec.setRecordDate(recordDate);
        rec.setNote(note);
        rec.setStatus("pending");
        return exerciseRecordRepository.save(rec);
    }

    /**
     * 写回一条饮食记录（AI 帮记饮食的下半段，WP-05）。
     *
     * <p>一条记录 = 1 个餐次（diet_meal）+ 1 个明细（diet_item）。两者放在同一
     * 事务里：任何一步失败都整体回滚，不会留下"有餐次没明细"的半条记录。</p>
     *
     * <p>食物解析：优先 foodId（AI 提议时解析唯一值，或用户在候选里选定）；
     * 只给名称时仅接受"精确同名且唯一"，同名多条一律拒绝——**不替用户猜食物**。</p>
     */
    @PostMapping("/diet-add")
    public ResponseEntity<Map<String, Object>> addDiet(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestBody(required = false) Map<String, Object> body) {
        if (denied(token)) {
            log.warn("内部写回端点拒绝未授权访问: /diet-add");
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        }
        if (body == null) {
            return ResponseEntity.badRequest().body(fail("missing body"));
        }

        Integer userId = toInt(body.get("userId"));
        if (userId == null || userId <= 0) {
            return ResponseEntity.badRequest().body(fail("invalid userId"));
        }
        Integer actorId = actorOf(body);
        if (actorId == null) {
            return actorRequired();
        }
        try {
            authorizeWrite(actorId, userId);
        } catch (SubjectAccessDeniedException e) {
            return writebackDenied(e.getReason());
        }
        if (!userRepository.existsById(userId)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(fail("user not found"));
        }

        String mealType = str(body.get("mealType")).trim();
        if (!MEAL_TYPES.contains(mealType)) {
            return ResponseEntity.badRequest().body(fail("invalid mealType"));
        }

        String eatDate = str(body.get("eatDate")).trim();
        if (eatDate.isEmpty()) {
            eatDate = LocalDate.now().toString();
        }
        LocalDate eatDateValue;
        try {
            eatDateValue = LocalDate.parse(eatDate, DateTimeFormatter.ISO_LOCAL_DATE);
        } catch (DateTimeParseException e) {
            return ResponseEntity.badRequest().body(fail("invalid eatDate"));
        }
        if (eatDateValue.isAfter(LocalDate.now())) {
            return ResponseEntity.badRequest().body(fail("eatDate is in the future"));
        }

        Integer eatWeight = toInt(body.get("eatWeight"));
        if (eatWeight == null || eatWeight <= 0 || eatWeight > MAX_EAT_WEIGHT) {
            return ResponseEntity.badRequest().body(fail("invalid eatWeight"));
        }

        Integer foodId = toInt(body.get("foodId"));
        String foodName = str(body.get("foodName")).trim();
        Food food;
        if (foodId != null) {
            food = foodRepository.findById(foodId).orElse(null);
            if (food == null) {
                return ResponseEntity.badRequest().body(fail("food not found"));
            }
        } else {
            if (foodName.isEmpty()) {
                return ResponseEntity.badRequest().body(fail("missing food"));
            }
            List<Food> exact = foodRepository.findByNameExact(foodName);
            if (exact == null || exact.isEmpty()) {
                return ResponseEntity.badRequest().body(fail("food not found"));
            }
            if (exact.size() > 1) {
                // 同名多条：要求调用方先让用户选（AI 侧候选），这里不猜
                return ResponseEntity.badRequest().body(fail("food ambiguous, foodId required"));
            }
            food = exact.get(0);
        }
        if ("pending".equals(food.getStatus())) {
            return ResponseEntity.badRequest().body(fail("food not approved"));
        }

        String note = str(body.get("note")).trim();
        if (note.length() > MAX_NOTE_LEN) {
            note = note.substring(0, MAX_NOTE_LEN);
        }

        String clientToken = tokenOf(body);
        ResponseEntity<Map<String, Object>> tokenError = tokenTooLong(clientToken);
        if (tokenError != null) {
            return tokenError;
        }
        Claim claim = null;
        if (!clientToken.isEmpty()) {
            String contentHash = ToolWriteIdempotencyStore.fingerprint(
                    dietFingerprint(userId, eatDate, mealType, food.getFoodId(), eatWeight, note));
            try {
                claim = idempotencyStore.claim(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, contentHash);
            } catch (RuntimeException e) {
                return idempotencyUnavailable("/diet-add", e);
            }
            if (claim.isDone()) {
                return replay(claim);
            }
            if (claim.isConflict()) {
                return contentConflict("/diet-add");
            }
            if (claim.isBusy()) {
                return inProgress("/diet-add");
            }
        }

        Map<String, Object> data = new LinkedHashMap<>();
        final String writeEatDate = eatDate;
        final String writeNote = note;
        final String claimId = claim == null ? null : claim.claimId();
        Integer[] ids;
        if (claim == null) {
            try {
                ids = saveDiet(actorId, userId, writeEatDate, mealType, writeNote,
                        food.getFoodId(), eatWeight);
            } catch (SubjectAccessDeniedException e) {
                return writebackDenied(e.getReason());
            }
        } else {
            try {
                // 餐次 + 明细 + 幂等标记同一事务：任一步失败整体回滚，不留半条记录/假成功标记
                ids = transactionTemplate.execute(status -> {
                    Integer[] written = writeDiet(actorId, userId, writeEatDate, mealType, writeNote,
                            food.getFoodId(), eatWeight);
                    fillDietData(data, userId, writeEatDate, mealType, food, eatWeight, written);
                    idempotencyStore.markSuccess(userId,
                            ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId, data);
                    return written;
                });
            } catch (SubjectAccessDeniedException e) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId);
                return writebackDenied(e.getReason());
            } catch (RuntimeException e) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId);
                throw e;
            }
        }
        if (ids == null) {
            log.error("内部写回饮食记录失败（事务回滚）: userId={} foodId={}", userId, food.getFoodId());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(fail("write failed"));
        }
        if (claim == null) {
            fillDietData(data, userId, writeEatDate, mealType, food, eatWeight, ids);
        }

        log.info("内部写回饮食记录: userId={} date={} meal={} foodId={} weight={}g mealId={}",
                userId, writeEatDate, mealType, food.getFoodId(), eatWeight, ids[0]);
        return ResponseEntity.ok(ok(data));
    }

    /**
     * 批量饮食写回：一次确认的多条明细在同一事务里写（一个餐次 + N 条明细）。
     *
     * 与 /diet-add 的差别只有事务边界：所有明细共用一个 transactionTemplate.execute，
     * 任一条保存失败整体回滚，不会留下前 N-1 条。幂等键仍是 CONNECTOR_DIET_ADD +
     * 同一 clientToken，重试直接回放首次成功结果（含整批明细），不会写出两份。
     */
    @PostMapping("/diet-add-batch")
    public ResponseEntity<Map<String, Object>> addDietBatch(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestBody(required = false) Map<String, Object> body) {
        if (denied(token)) {
            log.warn("内部写回端点拒绝未授权访问: /diet-add-batch");
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        }
        if (body == null) {
            return ResponseEntity.badRequest().body(fail("missing body"));
        }

        Integer userId = toInt(body.get("userId"));
        if (userId == null || userId <= 0) {
            return ResponseEntity.badRequest().body(fail("invalid userId"));
        }
        Integer actorId = actorOf(body);
        if (actorId == null) {
            return actorRequired();
        }
        try {
            authorizeWrite(actorId, userId);
        } catch (SubjectAccessDeniedException e) {
            return writebackDenied(e.getReason());
        }
        if (!userRepository.existsById(userId)) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(fail("user not found"));
        }

        String mealType = str(body.get("mealType")).trim();
        if (!MEAL_TYPES.contains(mealType)) {
            return ResponseEntity.badRequest().body(fail("invalid mealType"));
        }

        String eatDate = str(body.get("eatDate")).trim();
        if (eatDate.isEmpty()) {
            eatDate = LocalDate.now().toString();
        }
        LocalDate eatDateValue;
        try {
            eatDateValue = LocalDate.parse(eatDate, DateTimeFormatter.ISO_LOCAL_DATE);
        } catch (DateTimeParseException e) {
            return ResponseEntity.badRequest().body(fail("invalid eatDate"));
        }
        if (eatDateValue.isAfter(LocalDate.now())) {
            return ResponseEntity.badRequest().body(fail("eatDate is in the future"));
        }

        Object rawItems = body.get("items");
        if (!(rawItems instanceof List) || ((List<?>) rawItems).isEmpty()) {
            return ResponseEntity.badRequest().body(fail("missing items"));
        }
        if (((List<?>) rawItems).size() > com.health.service.DietService.MAX_MEAL_ITEMS) {
            // 超限整批拒绝：不截断、不静默丢弃用户记录（docs/221）
            return ResponseEntity.badRequest().body(fail(ErrorCode.DIET_ITEMS_LIMIT_EXCEEDED,
                    "一次最多记录 " + com.health.service.DietService.MAX_MEAL_ITEMS
                            + " 条食物，当前 " + ((List<?>) rawItems).size() + " 条"));
        }
        List<DietLine> lines = new ArrayList<>();
        int index = 0;
        for (Object raw : (List<?>) rawItems) {
            index++;
            if (!(raw instanceof Map)) {
                return ResponseEntity.badRequest().body(fail("invalid item #" + index));
            }
            Map<?, ?> item = (Map<?, ?>) raw;
            Integer eatWeight = toInt(item.get("eatWeight"));
            if (eatWeight == null || eatWeight <= 0 || eatWeight > MAX_EAT_WEIGHT) {
                return ResponseEntity.badRequest().body(fail("invalid eatWeight at item #" + index));
            }
            Integer foodId = toInt(item.get("foodId"));
            String foodName = str(item.get("foodName")).trim();
            Food food;
            if (foodId != null) {
                food = foodRepository.findById(foodId).orElse(null);
                if (food == null) {
                    return ResponseEntity.badRequest().body(fail("food not found at item #" + index));
                }
            } else {
                if (foodName.isEmpty()) {
                    return ResponseEntity.badRequest().body(fail("missing food at item #" + index));
                }
                List<Food> exact = foodRepository.findByNameExact(foodName);
                if (exact == null || exact.isEmpty()) {
                    return ResponseEntity.badRequest().body(fail("food not found at item #" + index));
                }
                if (exact.size() > 1) {
                    // 同名多条：要求调用方先让用户选（AI 侧候选），这里不猜
                    return ResponseEntity.badRequest()
                            .body(fail("food ambiguous, foodId required at item #" + index));
                }
                food = exact.get(0);
            }
            if ("pending".equals(food.getStatus())) {
                return ResponseEntity.badRequest().body(fail("food not approved at item #" + index));
            }
            lines.add(new DietLine(food.getFoodId(), food.getFoodName(), eatWeight));
        }

        String note = str(body.get("note")).trim();
        if (note.length() > MAX_NOTE_LEN) {
            note = note.substring(0, MAX_NOTE_LEN);
        }

        String clientToken = tokenOf(body);
        ResponseEntity<Map<String, Object>> tokenError = tokenTooLong(clientToken);
        if (tokenError != null) {
            return tokenError;
        }
        Claim claim = null;
        if (!clientToken.isEmpty()) {
            String contentHash = ToolWriteIdempotencyStore.fingerprint(
                    dietBatchFingerprint(userId, eatDate, mealType, note, lines));
            try {
                claim = idempotencyStore.claim(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, contentHash);
            } catch (RuntimeException e) {
                return idempotencyUnavailable("/diet-add-batch", e);
            }
            if (claim.isDone()) {
                return replay(claim);
            }
            if (claim.isConflict()) {
                return contentConflict("/diet-add-batch");
            }
            if (claim.isBusy()) {
                return inProgress("/diet-add-batch");
            }
        }

        final String writeEatDate = eatDate;
        final String writeNote = note;
        final List<DietLine> writeLines = lines;
        final Claim writeClaim = claim;
        final String claimId = claim == null ? null : claim.claimId();
        Map<String, Object> data;
        try {
            // 全部明细 + 幂等标记同一事务：第二条失败时第一条也一起回滚，不留半批
            data = transactionTemplate.execute(status -> {
                Map<String, Object> written = writeDietBatch(actorId, userId, writeEatDate, mealType,
                        writeNote, writeLines);
                if (writeClaim != null) {
                    idempotencyStore.markSuccess(userId,
                            ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId, written);
                }
                return written;
            });
        } catch (SubjectAccessDeniedException e) {
            if (writeClaim != null) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId);
            }
            return writebackDenied(e.getReason());
        } catch (RuntimeException e) {
            if (writeClaim != null) {
                idempotencyStore.release(userId,
                        ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, clientToken, claimId);
            }
            log.error("内部批量写回饮食记录失败（整批回滚）: userId={} items={}",
                    userId, writeLines.size(), e);
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(fail("write failed"));
        }
        if (data == null) {
            log.error("内部批量写回饮食记录失败（事务回滚）: userId={} items={}", userId, writeLines.size());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(fail("write failed"));
        }

        log.info("内部批量写回饮食记录: userId={} date={} meal={} items={} mealId={}",
                userId, writeEatDate, mealType, writeLines.size(), data.get("meal_id"));
        return ResponseEntity.ok(ok(data));
    }

    /** 事务回调体：一个餐次 + N 条明细；任一条保存抛错由外层事务整体回滚。 */
    private Map<String, Object> writeDietBatch(Integer actorId, Integer userId, String eatDate,
                                               String mealType, String note, List<DietLine> lines) {
        // 落库前最后一次复查：解绑后整批拒绝，不会留下餐次或任何一条明细
        authorizeWrite(actorId, userId);
        DietMeal meal = new DietMeal();
        meal.setUserId(userId);
        meal.setEatDate(eatDate);
        meal.setMealType(mealType);
        meal.setRemark(note);
        meal = dietMealRepository.save(meal);

        List<Map<String, Object>> items = new ArrayList<>();
        for (DietLine line : lines) {
            DietItem item = new DietItem();
            item.setMealId(meal.getMealId());
            item.setFoodId(line.foodId);
            item.setEatWeight(BigDecimal.valueOf(line.eatWeight));
            item = dietItemRepository.save(item);

            Map<String, Object> one = new LinkedHashMap<>();
            one.put("item_id", item.getItemId());
            one.put("food_id", line.foodId);
            one.put("food_name", line.foodName);
            one.put("eat_weight", line.eatWeight);
            items.add(one);
        }

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("meal_id", meal.getMealId());
        data.put("user_id", userId);
        data.put("eat_date", eatDate);
        data.put("meal_type", mealType);
        data.put("total", lines.size());
        data.put("written", items.size());
        data.put("items", items);
        data.put("status", "created");
        return data;
    }

    /** 批量写回的一条已校验明细（食物 + 份量）。 */
    private static final class DietLine {
        final Integer foodId;
        final String foodName;
        final Integer eatWeight;

        DietLine(Integer foodId, String foodName, Integer eatWeight) {
            this.foodId = foodId;
            this.foodName = foodName;
            this.eatWeight = eatWeight;
        }
    }

    private static void fillDietData(Map<String, Object> data, Integer userId, String eatDate, String mealType,
                                     Food food, Integer eatWeight, Integer[] ids) {
        data.put("meal_id", ids[0]);
        data.put("item_id", ids[1]);
        data.put("user_id", userId);
        data.put("eat_date", eatDate);
        data.put("meal_type", mealType);
        data.put("food_id", food.getFoodId());
        data.put("food_name", food.getFoodName());
        data.put("eat_weight", eatWeight);
        data.put("status", "created");
    }

    /**
     * 餐次 + 明细同事务写入，返回 [mealId, itemId]；失败抛出由事务回滚。
     */
    private Integer[] saveDiet(Integer actorId, Integer userId, String eatDate, String mealType,
                               String note, Integer foodId, Integer eatWeight) {
        return transactionTemplate.execute(status ->
                writeDiet(actorId, userId, eatDate, mealType, note, foodId, eatWeight));
    }

    /** 事务回调体：写 meal + item，返回两个主键。 */
    private Integer[] writeDiet(Integer actorId, Integer userId, String eatDate, String mealType,
                                String note, Integer foodId, Integer eatWeight) {
        // 落库前最后一次复查：解绑发生在排队期间时，这里拒绝且事务整体回滚
        authorizeWrite(actorId, userId);
        DietMeal meal = new DietMeal();
        meal.setUserId(userId);
        meal.setEatDate(eatDate);
        meal.setMealType(mealType);
        meal.setRemark(note);
        meal = dietMealRepository.save(meal);

        DietItem item = new DietItem();
        item.setMealId(meal.getMealId());
        item.setFoodId(foodId);
        item.setEatWeight(BigDecimal.valueOf(eatWeight));
        item = dietItemRepository.save(item);

        return new Integer[]{meal.getMealId(), item.getItemId()};
    }

    /**
     * 用户档案更正落库（docs/228）：对话里"我体重改成 62"这类明确陈述的持久化下半段。
     *
     * <p>与业务记录写回的区别：这里写的是<b>用户当前生效的事实</b>，
     * 不是 AI 新造的业务记录。仍然走操作人复查与白名单，且要求带
     * 来源原话（sourceText）与轮次（turnRef）——没有来源就无法留痕，直接拒绝。</p>
     *
     * <p>只有低风险数值字段（weight_kg / height_cm / age）会被写入；
     * 过敏原、疾病等在 {@link ProfileCorrectionService} 里按
     * {@code PROFILE_FIELD_NOT_WRITABLE} 拒绝，不做静默修改。</p>
     */
    @PostMapping("/profile-correction")
    public ResponseEntity<Map<String, Object>> applyProfileCorrection(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestBody(required = false) Map<String, Object> body) {
        if (denied(token)) {
            log.warn("内部写回端点拒绝未授权访问: /profile-correction");
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        }
        if (body == null) {
            return ResponseEntity.badRequest().body(fail("missing body"));
        }

        Integer userId = toInt(body.get("userId"));
        if (userId == null || userId <= 0) {
            return ResponseEntity.badRequest().body(fail("invalid userId"));
        }
        Integer actorId = actorOf(body);
        if (actorId == null) {
            return actorRequired();
        }
        try {
            authorizeWrite(actorId, userId);
        } catch (SubjectAccessDeniedException e) {
            return writebackDenied(e.getReason());
        }

        String sourceText = str(body.get("sourceText")).trim();
        if (sourceText.isEmpty()) {
            return ResponseEntity.badRequest().body(fail(ErrorCode.PROFILE_CORRECTION_SOURCE_REQUIRED,
                    "missing sourceText (correction must keep the user's own words)"));
        }
        String turnRef = str(body.get("turnRef")).trim();
        if (turnRef.isEmpty()) {
            return ResponseEntity.badRequest().body(fail(ErrorCode.PROFILE_CORRECTION_TURN_REQUIRED,
                    "missing turnRef (correction must say which turn produced it)"));
        }

        Object rawCorrections = body.get("corrections");
        if (!(rawCorrections instanceof List) || ((List<?>) rawCorrections).isEmpty()) {
            return ResponseEntity.badRequest().body(fail("missing corrections"));
        }
        List<?> rawList = (List<?>) rawCorrections;
        if (rawList.size() > ProfileCorrectionService.MAX_CORRECTIONS) {
            return ResponseEntity.badRequest().body(fail("too many corrections"));
        }
        List<Map<String, Object>> corrections = new ArrayList<>();
        for (Object raw : rawList) {
            if (!(raw instanceof Map)) {
                return ResponseEntity.badRequest().body(fail("invalid correction item"));
            }
            Map<?, ?> item = (Map<?, ?>) raw;
            Map<String, Object> one = new LinkedHashMap<>();
            one.put("field", item.get("field"));
            one.put("value", item.get("value"));
            corrections.add(one);
        }

        try {
            Map<String, Object> data = profileCorrectionService.apply(
                    userId, actorId, corrections, sourceText,
                    str(body.get("conversationId")), turnRef, str(body.get("traceId")));
            log.info("档案更正请求处理完成: userId={} changed={} rejected={}",
                    userId, ((List<?>) data.get("changed")).size(),
                    ((List<?>) data.get("rejected")).size());
            return ResponseEntity.ok(ok(data));
        } catch (IllegalArgumentException e) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(fail(e.getMessage()));
        } catch (RuntimeException e) {
            log.error("档案更正落库失败（事务回滚，档案保持原值）: userId={} turn={}", userId, turnRef, e);
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(fail("profile correction write failed"));
        }
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    private static Integer toInt(Object o) {
        if (o == null) return null;
        try {
            return (int) Double.parseDouble(String.valueOf(o).trim());
        } catch (NumberFormatException e) {
            return null;
        }
    }
}
