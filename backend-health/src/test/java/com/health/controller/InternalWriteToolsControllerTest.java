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
import com.health.security.SubjectAccessPolicy;
import com.health.security.SubjectAccessService;
import com.health.security.SubjectRelationGateway;
import com.health.service.ToolWriteIdempotencyStore;
import com.health.service.ToolWriteIdempotencyStore.Claim;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.transaction.PlatformTransactionManager;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * InternalWriteToolsController 单元测试（F-5 写回连接器的 Java 侧 + WP-05 饮食写回）。
 *
 * 覆盖四件事：① 令牌 fail-closed（空/错一律 401，绝不裸奔）；
 * ② 入参白名单校验（缺字段/超范围/坏日期全 400，不接任意字段）；
 * ③ 写入语义（pending 状态、字段映射、用户不存在 404）；
 * ④ 饮食写回：食物解析不猜、餐次白名单、幂等 token、事务回调内写入。
 */
@DisplayName("内部写回工具控制器测试")
class InternalWriteToolsControllerTest {

    @Mock
    private ExerciseRecordRepository exerciseRecordRepository;

    @Mock
    private UserRepository userRepository;

    @Mock
    private DietMealRepository dietMealRepository;

    @Mock
    private DietItemRepository dietItemRepository;

    @Mock
    private FoodRepository foodRepository;

    @Mock
    private PlatformTransactionManager transactionManager;

    @Mock
    private ToolWriteIdempotencyStore idempotencyStore;

    @Mock
    private SubjectAccessService subjectAccessService;

    @Mock
    private com.health.service.ProfileCorrectionService profileCorrectionService;

    @InjectMocks
    private InternalWriteToolsController controller;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        setToken("secret-tok");
    }

    /** @Value 字段 Mockito 不注入，用反射按测试场景设置。 */
    private void setToken(String value) {
        try {
            java.lang.reflect.Field f =
                    InternalWriteToolsController.class.getDeclaredField("internalToken");
            f.setAccessible(true);
            f.set(controller, value);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private Map<String, Object> body(String type, Integer dur, String date, String note) {
        Map<String, Object> b = new HashMap<>();
        b.put("userId", 7);
        b.put("actorId", 7);
        b.put("exerciseType", type);
        b.put("durationMin", dur);
        if (date != null) b.put("recordDate", date);
        if (note != null) b.put("note", note);
        return b;
    }

    private void stubUserExists(Integer userId, boolean exists) {
        when(userRepository.existsById(userId)).thenReturn(exists);
    }

    private void stubSave() {
        when(exerciseRecordRepository.save(any(ExerciseRecord.class))).thenAnswer(inv -> {
            ExerciseRecord r = inv.getArgument(0);
            r.setId(99);
            return r;
        });
    }

    @Test
    @DisplayName("无令牌 → 401，且一个 save 都不发")
    void missingTokenRejected() {
        stubUserExists(7, true);
        ResponseEntity<Map<String, Object>> resp =
                controller.addExercise(null, body("跑步", 30, null, null));
        assertEquals(HttpStatus.UNAUTHORIZED, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("错令牌 → 401")
    void wrongTokenRejected() {
        stubUserExists(7, true);
        ResponseEntity<Map<String, Object>> resp =
                controller.addExercise("wrong", body("跑步", 30, null, null));
        assertEquals(HttpStatus.UNAUTHORIZED, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("服务端令牌未配置（空）→ fail-closed 401")
    void emptyServerTokenRejected() {
        setToken("");
        stubUserExists(7, true);
        ResponseEntity<Map<String, Object>> resp =
                controller.addExercise("anything", body("跑步", 30, null, null));
        assertEquals(HttpStatus.UNAUTHORIZED, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("正常写入 → ok + id，记录为 pending，日期缺省今天")
    void happyPath() {
        stubUserExists(7, true);
        stubSave();
        ResponseEntity<Map<String, Object>> resp =
                controller.addExercise("secret-tok", body("跑步", 30, null, null));
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        assertEquals(Boolean.TRUE, resp.getBody().get("ok"));
        assertEquals(99, ((Map<?, ?>) resp.getBody().get("data")).get("id"));
        assertEquals("pending", ((Map<?, ?>) resp.getBody().get("data")).get("status"));

        ArgumentCaptor<ExerciseRecord> cap = ArgumentCaptor.forClass(ExerciseRecord.class);
        verify(exerciseRecordRepository).save(cap.capture());
        ExerciseRecord saved = cap.getValue();
        assertEquals(7, saved.getUserId());
        assertEquals("跑步", saved.getExerciseType());
        assertEquals(30, saved.getDurationMin());
        assertEquals("pending", saved.getStatus());
        assertEquals(LocalDate.now(), saved.getRecordDate());
    }

    @Test
    @DisplayName("指定日期按 ISO 解析落库")
    void explicitDateParsed() {
        stubUserExists(7, true);
        stubSave();
        controller.addExercise("secret-tok", body("游泳", 45, "2026-10-01", null));
        ArgumentCaptor<ExerciseRecord> cap = ArgumentCaptor.forClass(ExerciseRecord.class);
        verify(exerciseRecordRepository).save(cap.capture());
        assertEquals(LocalDate.of(2026, 10, 1), cap.getValue().getRecordDate());
    }

    @Test
    @DisplayName("用户不存在 → 404，不落库")
    void userNotFound() {
        stubUserExists(7, false);
        ResponseEntity<Map<String, Object>> resp =
                controller.addExercise("secret-tok", body("跑步", 30, null, null));
        assertEquals(HttpStatus.NOT_FOUND, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("缺 exerciseType / 超范围时长 / 坏日期 → 400，不落库")
    void invalidInputsRejected() {
        stubUserExists(7, true);
        assertEquals(HttpStatus.BAD_REQUEST, controller.addExercise(
                "secret-tok", body("", 30, null, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addExercise(
                "secret-tok", body(null, 30, null, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addExercise(
                "secret-tok", body("跑步", 0, null, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addExercise(
                "secret-tok", body("跑步", 1441, null, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addExercise(
                "secret-tok", body("跑步", 30, "10/01/2026", null)).getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("非有限数值（NaN/Infinity）→ 400，不落库")
    void nonFiniteNumbersRejected() {
        stubUserExists(7, true);
        java.util.Map<String, Object> nan = body("跑步", 30, null, null);
        nan.put("durationMin", "NaN");
        assertEquals(HttpStatus.BAD_REQUEST,
                controller.addExercise("secret-tok", nan).getStatusCode());

        java.util.Map<String, Object> infinite = body("跑步", 30, null, null);
        infinite.put("durationMin", "Infinity");
        assertEquals(HttpStatus.BAD_REQUEST,
                controller.addExercise("secret-tok", infinite).getStatusCode());

        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("缺 userId → 400（校验在查库之前，不需要桩）")
    void missingUserId() {
        Map<String, Object> b = new HashMap<>();
        b.put("exerciseType", "跑步");
        b.put("durationMin", 30);
        assertEquals(HttpStatus.BAD_REQUEST,
                controller.addExercise("secret-tok", b).getStatusCode());
    }

    @Test
    @DisplayName("超长备注截断到 500 字，不因长度拒绝整笔")
    void longNoteTruncated() {
        stubUserExists(7, true);
        stubSave();
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 600; i++) sb.append('x');
        controller.addExercise("secret-tok", body("跑步", 30, null, sb.toString()));
        ArgumentCaptor<ExerciseRecord> cap = ArgumentCaptor.forClass(ExerciseRecord.class);
        verify(exerciseRecordRepository).save(cap.capture());
        assertEquals(500, cap.getValue().getNote().length());
    }

    @Test
    @DisplayName("durationMin 传字符串数字也能解析（内部调用容错）")
    void stringDurationTolerated() {
        stubUserExists(7, true);
        stubSave();
        Map<String, Object> b = body("跑步", null, null, null);
        b.put("durationMin", "45");
        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        ArgumentCaptor<ExerciseRecord> cap = ArgumentCaptor.forClass(ExerciseRecord.class);
        verify(exerciseRecordRepository).save(cap.capture());
        assertEquals(45, cap.getValue().getDurationMin());
    }

    @Test
    @DisplayName("userRepository.findById 存在性检查用 existsById（轻量）")
    void existenceCheckUsesExistsById() {
        stubUserExists(7, true);
        stubSave();
        controller.addExercise("secret-tok", body("跑步", 30, null, null));
        verify(userRepository).existsById(7);
        verify(userRepository, never()).findById(any());
    }

    // ==================== WP-05 饮食写回 ====================

    private Map<String, Object> dietBody(String mealType, Integer foodId,
                                         String foodName, Integer weight, String date) {
        Map<String, Object> b = new HashMap<>();
        b.put("userId", 7);
        b.put("actorId", 7);
        b.put("mealType", mealType);
        if (foodId != null) b.put("foodId", foodId);
        if (foodName != null) b.put("foodName", foodName);
        b.put("eatWeight", weight);
        if (date != null) b.put("eatDate", date);
        return b;
    }

    private Food food(int id, String name) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName(name);
        f.setStatus("approved");
        return f;
    }

    private void stubDietSave() {
        when(dietMealRepository.save(any(DietMeal.class))).thenAnswer(inv -> {
            DietMeal m = inv.getArgument(0);
            m.setMealId(55);
            return m;
        });
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem i = inv.getArgument(0);
            i.setItemId(66);
            return i;
        });
    }

    @Test
    @DisplayName("饮食写回：foodId 命中 → 餐次 + 明细各写一次，返回 id")
    void dietHappyPath() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));

        ResponseEntity<Map<String, Object>> resp = controller.addDiet(
                "secret-tok", dietBody("午餐", 3, "米饭", 200, "2026-10-17"));
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        assertEquals(Boolean.TRUE, resp.getBody().get("ok"));

        Map<?, ?> data = (Map<?, ?>) resp.getBody().get("data");
        assertEquals(55, data.get("meal_id"));
        assertEquals(66, data.get("item_id"));
        assertEquals(3, data.get("food_id"));
        assertEquals(200, data.get("eat_weight"));

        ArgumentCaptor<DietMeal> mealCap = ArgumentCaptor.forClass(DietMeal.class);
        verify(dietMealRepository).save(mealCap.capture());
        assertEquals(7, mealCap.getValue().getUserId());
        assertEquals("2026-10-17", mealCap.getValue().getEatDate());
        assertEquals("午餐", mealCap.getValue().getMealType());

        ArgumentCaptor<DietItem> itemCap = ArgumentCaptor.forClass(DietItem.class);
        verify(dietItemRepository).save(itemCap.capture());
        assertEquals(55, itemCap.getValue().getMealId());
        assertEquals(3, itemCap.getValue().getFoodId());
        assertEquals(new BigDecimal("200"), itemCap.getValue().getEatWeight());
    }

    @Test
    @DisplayName("饮食写回：只给名称且精确唯一 → 解析后写入")
    void dietResolvesUniqueName() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findByNameExact("米饭"))
                .thenReturn(Collections.singletonList(food(3, "米饭")));

        ResponseEntity<Map<String, Object>> resp = controller.addDiet(
                "secret-tok", dietBody("午餐", null, "米饭", 200, null));
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        verify(dietMealRepository).save(any(DietMeal.class));
    }

    @Test
    @DisplayName("饮食写回：同名多条 → 400，不替用户猜食物，也不落库")
    void dietAmbiguousNameRejected() {
        stubUserExists(7, true);
        when(foodRepository.findByNameExact("鸡蛋"))
                .thenReturn(Arrays.asList(food(2, "鸡蛋(煮)"), food(3, "鸡蛋(炒)")));

        ResponseEntity<Map<String, Object>> resp = controller.addDiet(
                "secret-tok", dietBody("早餐", null, "鸡蛋", 100, null));
        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        verify(dietMealRepository, never()).save(any());
        verify(dietItemRepository, never()).save(any());
    }

    @Test
    @DisplayName("饮食写回：餐次/重量/日期非法 → 400，不落库")
    void dietInvalidInputsRejected() {
        stubUserExists(7, true);
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));

        assertEquals(HttpStatus.BAD_REQUEST, controller.addDiet(
                "secret-tok", dietBody("宵夜", 3, "米饭", 200, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addDiet(
                "secret-tok", dietBody("午餐", 3, "米饭", 0, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addDiet(
                "secret-tok", dietBody("午餐", 3, "米饭", 5001, null)).getStatusCode());
        assertEquals(HttpStatus.BAD_REQUEST, controller.addDiet(
                "secret-tok", dietBody("午餐", 3, "米饭", 200, "3017-01-01")).getStatusCode());
        verify(dietMealRepository, never()).save(any());
    }

    @Test
    @DisplayName("饮食写回：未授权 → 401，不落库")
    void dietMissingTokenRejected() {
        stubUserExists(7, true);
        ResponseEntity<Map<String, Object>> resp = controller.addDiet(
                null, dietBody("午餐", 3, "米饭", 200, null));
        assertEquals(HttpStatus.UNAUTHORIZED, resp.getStatusCode());
        verify(dietMealRepository, never()).save(any());
    }

    @Test
    @DisplayName("饮食写回：同一 clientToken 重复提交只写一次，第二次回放")
    void dietIdempotentByToken() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));

        AtomicBoolean done = new AtomicBoolean(false);
        AtomicReference<Map<String, Object>> stored = new AtomicReference<>();
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenAnswer(inv ->
                done.get() ? Claim.done(stored.get()) : Claim.acquired("claim-test"));
        doAnswer(inv -> {
            stored.set(new LinkedHashMap<>(inv.<Map<String, Object>>getArgument(4)));
            done.set(true);
            return null;
        }).when(idempotencyStore).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());

        Map<String, Object> b = dietBody("午餐", 3, "米饭", 200, "2026-10-17");
        b.put("clientToken", "java-token-1");
        ResponseEntity<Map<String, Object>> first = controller.addDiet("secret-tok", b);
        ResponseEntity<Map<String, Object>> second = controller.addDiet("secret-tok", b);

        assertEquals(HttpStatus.OK, first.getStatusCode());
        assertEquals(HttpStatus.OK, second.getStatusCode());
        assertEquals(Boolean.TRUE,
                ((Map<?, ?>) second.getBody().get("data")).get("deduplicated"));
        verify(dietMealRepository, times(1)).save(any(DietMeal.class));
        verify(dietItemRepository, times(1)).save(any(DietItem.class));
    }

    @Test
    @DisplayName("运动写回：同一 clientToken 重复提交只写一次，第二次回放")
    void exerciseIdempotentByToken() {
        stubUserExists(7, true);
        stubSave();

        AtomicBoolean done = new AtomicBoolean(false);
        AtomicReference<Map<String, Object>> stored = new AtomicReference<>();
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenAnswer(inv ->
                done.get() ? Claim.done(stored.get()) : Claim.acquired("claim-test"));
        doAnswer(inv -> {
            stored.set(new LinkedHashMap<>(inv.<Map<String, Object>>getArgument(4)));
            done.set(true);
            return null;
        }).when(idempotencyStore).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());

        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("clientToken", "ex-token-1");
        ResponseEntity<Map<String, Object>> first = controller.addExercise("secret-tok", b);
        ResponseEntity<Map<String, Object>> second = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.OK, first.getStatusCode());
        assertEquals(Boolean.TRUE,
                ((Map<?, ?>) second.getBody().get("data")).get("deduplicated"));
        verify(exerciseRecordRepository, times(1)).save(any(ExerciseRecord.class));
    }

    @Test
    @DisplayName("同 token 另一笔请求仍在写（claim=BUSY）→ 409，本次不落库")
    void busyClaimRejectedWithoutWrite() {
        stubUserExists(7, true);
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenReturn(Claim.busy());

        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("clientToken", "ex-token-2");
        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
        verify(idempotencyStore, never()).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());
    }

    @Test
    @DisplayName("幂等表不可用 → 503（fail-closed），绝不在无去重的情况下写入")
    void idempotencyStoreUnavailableFailsClosed() {
        stubUserExists(7, true);
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenThrow(new IllegalStateException("no such table"));

        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("clientToken", "ex-token-3");
        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, resp.getStatusCode());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("运动写回：clientToken 超过 64 字符 → 400，不认领也不落库")
    void exerciseOverlongTokenRejected() {
        stubUserExists(7, true);
        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("clientToken", repeat('a', 65));

        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        verify(idempotencyStore, never()).claim(anyInt(), anyString(), anyString(), anyString());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("前 64 位相同的两个不同 token 不会被折叠成同一次写（不再截断）")
    void tokensSharingPrefixAreNotTreatedAsDuplicate() {
        stubUserExists(7, true);
        stubSave();
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenReturn(Claim.acquired("claim-test"));

        String shared = repeat('k', 64);
        Map<String, Object> first = body("跑步", 30, null, null);
        first.put("clientToken", shared);
        Map<String, Object> second = body("跑步", 30, null, null);
        second.put("clientToken", shared + "tail");

        // 64 位整好在上限内：正常写入
        assertEquals(HttpStatus.OK, controller.addExercise("secret-tok", first).getStatusCode());
        // 多 4 位：旧实现会截断成同一个 key 并回放第一次；现在明确拒绝，且不再认领
        ResponseEntity<Map<String, Object>> rejected = controller.addExercise("secret-tok", second);
        assertEquals(HttpStatus.BAD_REQUEST, rejected.getStatusCode());
        verify(idempotencyStore, times(1)).claim(anyInt(), anyString(), anyString(), anyString());
        verify(exerciseRecordRepository, times(1)).save(any(ExerciseRecord.class));
    }

    @Test
    @DisplayName("饮食写回：clientToken 超过 64 字符 → 400，不认领也不落库")
    void dietOverlongTokenRejected() {
        stubUserExists(7, true);
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        Map<String, Object> b = dietBody("午餐", 3, "米饭", 200, "2026-10-17");
        b.put("clientToken", repeat('b', 65));

        ResponseEntity<Map<String, Object>> resp = controller.addDiet("secret-tok", b);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        verify(idempotencyStore, never()).claim(anyInt(), anyString(), anyString(), anyString());
        verify(dietMealRepository, never()).save(any());
    }

    // ==================== 内容冲突（docs/198） ====================

    @Test
    @DisplayName("运动写回：同 token 不同时长 → 409 内容冲突，不写也不回放旧值")
    void exerciseContentConflictOnDurationChange() {
        stubUserExists(7, true);
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.conflict());

        Map<String, Object> b = body("跑步", 45, null, null);
        b.put("clientToken", "ex-conflict-1");
        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        assertEquals("IDEMPOTENCY_CONTENT_CONFLICT", resp.getBody().get("code"));
        assertEquals(Boolean.TRUE, resp.getBody().get("conflict"));
        verify(exerciseRecordRepository, never()).save(any());
        verify(idempotencyStore, never()).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());
    }

    @Test
    @DisplayName("饮食写回：同 token 改份量 → 409 内容冲突，餐次/明细都不写")
    void dietContentConflictOnWeightChange() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.conflict());

        Map<String, Object> b = dietBody("午餐", 3, "米饭", 250, "2026-10-17");
        b.put("clientToken", "diet-conflict-1");
        ResponseEntity<Map<String, Object>> resp = controller.addDiet("secret-tok", b);

        assertEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        assertEquals("IDEMPOTENCY_CONTENT_CONFLICT", resp.getBody().get("code"));
        verify(dietMealRepository, never()).save(any());
        verify(dietItemRepository, never()).save(any());
        verify(idempotencyStore, never()).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());
    }

    @Test
    @DisplayName("批量饮食：同 token 改明细条数 → 409 内容冲突，整批不写")
    void batchContentConflictOnItemCountChange() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(foodRepository.findById(5)).thenReturn(Optional.of(food(5, "鸡胸肉")));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.conflict());

        ResponseEntity<Map<String, Object>> resp = controller.addDietBatch("secret-tok",
                batchBody("batch-conflict-1", item(3, 200), item(5, 150)));

        assertEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        assertEquals("IDEMPOTENCY_CONTENT_CONFLICT", resp.getBody().get("code"));
        verify(dietMealRepository, never()).save(any());
        verify(dietItemRepository, never()).save(any());
    }

    @Test
    @DisplayName("饮食写回：份量不同 → 传给幂等层的指纹不同（冲突判定的输入）")
    void dietFingerprintChangesWithWeight() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.acquired("claim-test"));

        Map<String, Object> first = dietBody("午餐", 3, "米饭", 200, "2026-10-17");
        first.put("clientToken", "diet-fp-1");
        Map<String, Object> second = dietBody("午餐", 3, "米饭", 250, "2026-10-17");
        second.put("clientToken", "diet-fp-1");

        controller.addDiet("secret-tok", first);
        controller.addDiet("secret-tok", second);

        ArgumentCaptor<String> hashes = ArgumentCaptor.forClass(String.class);
        verify(idempotencyStore, times(2))
                .claim(anyInt(), anyString(), anyString(), hashes.capture());
        assertNotEquals(hashes.getAllValues().get(0), hashes.getAllValues().get(1));
    }

    @Test
    @DisplayName("批量饮食：明细条数不同 → 传给幂等层的指纹不同（冲突判定的输入）")
    void batchFingerprintChangesWithItemCount() {
        stubUserExists(7, true);
        stubDietSave();
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(foodRepository.findById(5)).thenReturn(Optional.of(food(5, "鸡胸肉")));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.acquired("claim-test"));

        controller.addDietBatch("secret-tok", batchBody("batch-fp-1", item(3, 200)));
        controller.addDietBatch("secret-tok", batchBody("batch-fp-1", item(3, 200), item(5, 150)));

        ArgumentCaptor<String> hashes = ArgumentCaptor.forClass(String.class);
        verify(idempotencyStore, times(2))
                .claim(anyInt(), anyString(), anyString(), hashes.capture());
        assertNotEquals(hashes.getAllValues().get(0), hashes.getAllValues().get(1));
    }

    private static Map<String, Object> item(int foodId, int eatWeight) {
        Map<String, Object> it = new HashMap<>();
        it.put("foodId", foodId);
        it.put("eatWeight", eatWeight);
        return it;
    }

    @SafeVarargs
    private static Map<String, Object> batchBody(String clientToken, Map<String, Object>... items) {
        Map<String, Object> b = new HashMap<>();
        b.put("userId", 7);
        b.put("actorId", 7);
        b.put("mealType", "午餐");
        b.put("eatDate", "2026-10-17");
        b.put("clientToken", clientToken);
        b.put("items", Arrays.asList(items));
        return b;
    }

    private static String repeat(char c, int n) {
        StringBuilder sb = new StringBuilder(n);
        for (int i = 0; i < n; i++) {
            sb.append(c);
        }
        return sb.toString();
    }

    @Test
    @DisplayName("饮食写回：业务写入失败 → 释放认领（失败不缓存），异常照常上抛")
    void dietFailureReleasesClaim() {
        stubUserExists(7, true);
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(dietMealRepository.save(any(DietMeal.class)))
                .thenThrow(new RuntimeException("db down"));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenReturn(Claim.acquired("claim-test"));

        Map<String, Object> b = dietBody("午餐", 3, "米饭", 200, null);
        b.put("clientToken", "diet-token-2");
        assertThrows(RuntimeException.class, () -> controller.addDiet("secret-tok", b));

        verify(idempotencyStore).release(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, "diet-token-2",
                "claim-test");
        verify(idempotencyStore, never()).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());
    }

    @Test
    @DisplayName("饮食写回：事务回调内抛错 → 异常上抛（生产由事务整体回滚）")
    void dietWriteFailurePropagates() {
        stubUserExists(7, true);
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(dietMealRepository.save(any(DietMeal.class)))
                .thenThrow(new RuntimeException("db down"));

        assertThrows(RuntimeException.class, () -> controller.addDiet(
                "secret-tok", dietBody("午餐", 3, "米饭", 200, null)));
        verify(dietItemRepository, never()).save(any());
    }

    // ==================== 操作人贯通（docs/214） ====================

    @Test
    @DisplayName("旧调用方不带 actorId → 400 WRITEBACK_ACTOR_REQUIRED，不认领也不落库")
    void missingActorIdRejected() {
        stubUserExists(7, true);
        Map<String, Object> b = body("跑步", 30, null, null);
        b.remove("actorId");
        b.put("clientToken", "no-actor-1");

        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertEquals("WRITEBACK_ACTOR_REQUIRED", resp.getBody().get("code"));
        verify(idempotencyStore, never()).claim(anyInt(), anyString(), anyString(), anyString());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("解绑后写回 → 403 WRITEBACK_NOT_AUTHORIZED（独立于 409），不认领也不落库")
    void revokedRelationRejectedBeforeClaim() {
        stubUserExists(7, true);
        when(subjectAccessService.requireSubject(anyInt(), anyInt(), any()))
                .thenThrow(denied(AccessDenialReason.RELATION_REVOKED));
        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("actorId", 1);
        b.put("clientToken", "revoked-1");

        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
        assertEquals("WRITEBACK_NOT_AUTHORIZED", resp.getBody().get("code"));
        assertEquals("RELATION_REVOKED", resp.getBody().get("reason"));
        assertNotEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        verify(idempotencyStore, never()).claim(anyInt(), anyString(), anyString(), anyString());
        verify(exerciseRecordRepository, never()).save(any());
    }

    @Test
    @DisplayName("入口复查通过、事务内复查失败：整批回滚并释放幂等占位，不落库")
    void revokeBetweenEntryAndInsertRollsBack() {
        stubUserExists(7, true);
        when(foodRepository.findById(3)).thenReturn(Optional.of(food(3, "米饭")));
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString()))
                .thenReturn(Claim.acquired("claim-test"));
        // 第一次是入口复查（放行），第二次是事务内落库前复查（已解绑）
        when(subjectAccessService.requireSubject(anyInt(), anyInt(), any()))
                .thenReturn(7)
                .thenThrow(denied(AccessDenialReason.RELATION_REVOKED));
        Map<String, Object> b = dietBody("午餐", 3, "米饭", 200, null);
        b.put("clientToken", "race-1");

        ResponseEntity<Map<String, Object>> resp = controller.addDiet("secret-tok", b);

        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
        assertEquals("WRITEBACK_NOT_AUTHORIZED", resp.getBody().get("code"));
        verify(dietMealRepository, never()).save(any());
        verify(dietItemRepository, never()).save(any());
        verify(idempotencyStore, times(1)).release(anyInt(), anyString(), anyString(), anyString());
    }

    @Test
    @DisplayName("发起 → 解绑 → 用同一 token 再写：403，不回放旧结果、不新增记录")
    void unbindAfterFirstWriteBlocksRetry() {
        stubUserExists(7, true);
        stubSave();
        AtomicBoolean done = new AtomicBoolean(false);
        AtomicReference<Map<String, Object>> stored = new AtomicReference<>();
        when(idempotencyStore.claim(anyInt(), anyString(), anyString(), anyString())).thenAnswer(inv ->
                done.get() ? Claim.done(stored.get()) : Claim.acquired("claim-test"));
        doAnswer(inv -> {
            stored.set(new LinkedHashMap<>(inv.<Map<String, Object>>getArgument(4)));
            done.set(true);
            return null;
        }).when(idempotencyStore).markSuccess(anyInt(), anyString(), anyString(), anyString(), anyMap());

        Map<String, Object> b = body("跑步", 30, null, null);
        b.put("clientToken", "unbind-1");
        assertEquals(HttpStatus.OK, controller.addExercise("secret-tok", b).getStatusCode());

        // 解绑后：同一 token 的重试也不能回放为成功
        when(subjectAccessService.requireSubject(anyInt(), anyInt(), any()))
                .thenThrow(denied(AccessDenialReason.RELATION_REVOKED));
        b.put("actorId", 1);
        ResponseEntity<Map<String, Object>> retry = controller.addExercise("secret-tok", b);

        assertEquals(HttpStatus.FORBIDDEN, retry.getStatusCode());
        assertEquals("WRITEBACK_NOT_AUTHORIZED", retry.getBody().get("code"));
        verify(exerciseRecordRepository, times(1)).save(any(ExerciseRecord.class));
        verify(idempotencyStore, times(1)).claim(anyInt(), anyString(), anyString(), anyString());
    }

    // ==================== 档案更正留痕（docs/228） ====================

    private Map<String, Object> correctionBody() {
        Map<String, Object> one = new LinkedHashMap<>();
        one.put("field", "weight_kg");
        one.put("value", 62);
        Map<String, Object> b = new HashMap<>();
        b.put("userId", 7);
        b.put("actorId", 7);
        b.put("corrections", Collections.singletonList(one));
        b.put("sourceText", "我体重改成62kg了");
        b.put("conversationId", "conv-1");
        b.put("turnRef", "conv-1#trace-1");
        b.put("traceId", "trace-1");
        return b;
    }

    @Test
    @DisplayName("档案更正：缺少来源原话 → 400，服务层不被调用")
    void profileCorrectionWithoutSourceRejected() {
        Map<String, Object> b = correctionBody();
        b.remove("sourceText");

        ResponseEntity<Map<String, Object>> resp =
                controller.applyProfileCorrection("secret-tok", b);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertEquals("PROFILE_CORRECTION_SOURCE_REQUIRED", resp.getBody().get("code"));
        verify(profileCorrectionService, never()).apply(anyInt(), anyInt(), any(), anyString(),
                anyString(), anyString(), anyString());
    }

    @Test
    @DisplayName("档案更正：缺少轮次标识 → 400，服务层不被调用")
    void profileCorrectionWithoutTurnRejected() {
        Map<String, Object> b = correctionBody();
        b.remove("turnRef");

        ResponseEntity<Map<String, Object>> resp =
                controller.applyProfileCorrection("secret-tok", b);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertEquals("PROFILE_CORRECTION_TURN_REQUIRED", resp.getBody().get("code"));
        verify(profileCorrectionService, never()).apply(anyInt(), anyInt(), any(), anyString(),
                anyString(), anyString(), anyString());
    }

    @Test
    @DisplayName("档案更正：校验通过后原样传给服务层，返回 data")
    void profileCorrectionDelegatesToService() {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("changed", Collections.singletonList("weight_kg"));
        data.put("rejected", Collections.emptyList());
        when(profileCorrectionService.apply(eq(7), eq(7), any(), eq("我体重改成62kg了"),
                eq("conv-1"), eq("conv-1#trace-1"), eq("trace-1"))).thenReturn(data);

        ResponseEntity<Map<String, Object>> resp =
                controller.applyProfileCorrection("secret-tok", correctionBody());

        assertEquals(HttpStatus.OK, resp.getStatusCode());
        assertEquals(Boolean.TRUE, resp.getBody().get("ok"));
        assertSame(data, resp.getBody().get("data"));
    }

    private static SubjectAccessDeniedException denied(AccessDenialReason reason) {
        SubjectRelationGateway gateway = new SubjectRelationGateway() {
            @Override
            public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
                return false;
            }

            @Override
            public boolean isPendingRelation(Integer guardianId, Integer wardId) {
                return reason == AccessDenialReason.RELATION_PENDING;
            }

            @Override
            public boolean isRevokedRelation(Integer guardianId, Integer wardId) {
                return reason == AccessDenialReason.RELATION_REVOKED;
            }
        };
        return new SubjectAccessDeniedException(
                SubjectAccessPolicy.decide(1, 7, AccessAction.WRITE, gateway));
    }
}
