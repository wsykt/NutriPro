package com.health.controller;

import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.ExerciseRecord;
import com.health.entity.Food;
import com.health.repository.BodyMetricsHistoryRepository;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FoodRepository;
import com.health.repository.RecipeIngredientRepository;
import com.health.repository.RecipeRepository;
import com.health.repository.UserRepository;
import com.health.service.DietService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * InternalToolsController 的只读端点测试（WP-04 扩展部分）。
 *
 * <p>重点验证三件容易"看起来对但数字错"的事：</p>
 * ① {@code endDate} 真的把窗口钉在指定日期（"昨天吃了什么"的地基）；
 * ② 依从性的覆盖率/连续天数/断档日口径（断档=既无饮食也无运动）；
 * ③ 历史对比的上期窗口紧邻本期之前，且无记录时日均返回 null 而不是 0。
 */
@DisplayName("内部只读工具控制器测试（endDate/依从性/历史对比）")
class InternalToolsControllerTest {

    private DietMealRepository dietMealRepository;
    private DietItemRepository dietItemRepository;
    private FoodRepository foodRepository;
    private ExerciseRecordRepository exerciseRecordRepository;
    private InternalToolsController controller;

    @BeforeEach
    void setUp() {
        dietMealRepository = mock(DietMealRepository.class);
        dietItemRepository = mock(DietItemRepository.class);
        foodRepository = mock(FoodRepository.class);
        exerciseRecordRepository = mock(ExerciseRecordRepository.class);
        controller = new InternalToolsController(
                dietMealRepository, dietItemRepository, foodRepository,
                exerciseRecordRepository, mock(BodyMetricsHistoryRepository.class),
                mock(RecipeRepository.class), mock(RecipeIngredientRepository.class),
                mock(UserRepository.class), mock(com.health.repository.FamilyRelationRepository.class),
                mock(DietService.class));
        setToken("secret-tok");
    }

    private void setToken(String value) {
        try {
            java.lang.reflect.Field f =
                    InternalToolsController.class.getDeclaredField("internalToken");
            f.setAccessible(true);
            f.set(controller, value);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    // ---------------- 夹具 ----------------

    private static DietMeal meal(int id, String date, String type) {
        DietMeal m = new DietMeal();
        m.setMealId(id);
        m.setUserId(7);
        m.setEatDate(date);
        m.setMealType(type);
        return m;
    }

    private static DietItem item(int mealId, int foodId, String weight) {
        DietItem it = new DietItem();
        it.setMealId(mealId);
        it.setFoodId(foodId);
        it.setEatWeight(new BigDecimal(weight));
        return it;
    }

    private static Food food(int id, String name, String kcal) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName(name);
        f.setCalorie(new BigDecimal(kcal));
        f.setProtein(new BigDecimal("10"));
        f.setFat(new BigDecimal("5"));
        f.setCarb(new BigDecimal("60"));
        return f;
    }

    private static ExerciseRecord exercise(String date, String status) {
        ExerciseRecord r = new ExerciseRecord();
        r.setUserId(7);
        r.setExerciseType("跑步");
        r.setDurationMin(30);
        r.setCaloriesBurned(300.0);
        r.setRecordDate(LocalDate.parse(date));
        r.setStatus(status);
        return r;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> data(ResponseEntity<Map<String, Object>> resp) {
        assertEquals(HttpStatus.OK, resp.getStatusCode());
        Map<String, Object> body = resp.getBody();
        assertNotNull(body);
        assertEquals(Boolean.TRUE, body.get("ok"));
        return (Map<String, Object>) body.get("data");
    }

    // ---------------- 令牌 ----------------

    @Test
    @DisplayName("新增只读端点：令牌为空/错误一律 401（fail-closed）")
    void newEndpointsRejectBadToken() {
        setToken("");
        assertEquals(HttpStatus.UNAUTHORIZED,
                controller.dietCompare("x", 7, 7, 0, null).getStatusCode());
        assertEquals(HttpStatus.UNAUTHORIZED,
                controller.adherenceStats("x", 7, 30, 5, null).getStatusCode());

        setToken("secret-tok");
        assertEquals(HttpStatus.UNAUTHORIZED,
                controller.dietCompare("wrong", 7, 7, 0, null).getStatusCode());
        assertEquals(HttpStatus.UNAUTHORIZED,
                controller.adherenceStats("wrong", 7, 30, 5, null).getStatusCode());
    }

    // ---------------- endDate ----------------

    @Test
    @DisplayName("diet-recent：endDate 把窗口钉在指定日期，跨日记录不串窗")
    void dietRecentHonoursEndDate() {
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(Arrays.asList(
                meal(1, "2026-11-12", "早餐"),
                meal(2, "2026-11-12", "午餐"),
                meal(3, "2026-11-11", "晚餐")));
        when(dietItemRepository.findByMealIdIn(any())).thenReturn(Collections.singletonList(
                item(2, 100, "200")));
        when(foodRepository.findAllById(any())).thenReturn(Collections.singletonList(
                food(100, "米饭", "500")));

        Map<String, Object> data = data(controller.dietRecent("secret-tok", 7, 1, "2026-11-12"));

        assertEquals("2026-11-12", data.get("until"));
        assertEquals("2026-11-12", data.get("since"));
        assertEquals(2, data.get("meal_count"));
        assertEquals(1, data.get("recorded_days"));
        // 只有 meal 2 有 items：200g × 500kcal/100g = 1000 kcal
        @SuppressWarnings("unchecked")
        Map<String, Object> totals = (Map<String, Object>) data.get("totals");
        assertEquals(0, new BigDecimal("1000.0").compareTo((BigDecimal) totals.get("kcal")));
    }

    @Test
    @DisplayName("diet-recent：非法 endDate 回落今天而不是 400")
    void dietRecentFallsBackOnBadEndDate() {
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(new ArrayList<>());
        Map<String, Object> data = data(controller.dietRecent("secret-tok", 7, 7, "2026-13-99"));
        assertEquals(LocalDate.now().toString(), data.get("until"));
    }

    // ---------------- 依从性 ----------------

    @Test
    @DisplayName("adherence-stats：覆盖率按天去重，连续天数含昨天起算，断档日只列最近 7 天")
    void adherenceStatsCountsDistinctDays() {
        LocalDate end = LocalDate.parse("2026-11-13");
        // 11-13 / 11-12 有饮食（11-12 两餐只算一天），11-11 断档
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(Arrays.asList(
                meal(1, "2026-11-13", "早餐"),
                meal(2, "2026-11-12", "早餐"),
                meal(3, "2026-11-12", "午餐")));
        when(dietItemRepository.findByMealIdIn(any())).thenReturn(new ArrayList<>());
        when(exerciseRecordRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(anyInt(), any(), any()))
                .thenReturn(Collections.singletonList(exercise("2026-11-11", "approved")));

        Map<String, Object> data = data(
                controller.adherenceStats("secret-tok", 7, 30, 5, "2026-11-13"));

        @SuppressWarnings("unchecked")
        Map<String, Object> diet = (Map<String, Object>) data.get("diet");
        assertEquals(2, diet.get("recorded_days"));
        assertEquals(0.067, (Double) diet.get("coverage"), 1e-9); // 2/30 保留三位
        assertEquals(2, diet.get("current_streak_days"));

        @SuppressWarnings("unchecked")
        Map<String, Object> ex = (Map<String, Object>) data.get("exercise");
        assertEquals(1, ex.get("recorded_days"));
        assertEquals(22, ex.get("target_days")); // ceil(30 * 5 / 7) = 22
        assertEquals(Boolean.FALSE, ex.get("met_target"));

        @SuppressWarnings("unchecked")
        List<String> missing = (List<String>) data.get("missing_recent_days");
        assertTrue(missing.contains("2026-11-10"));
        assertFalse(missing.contains("2026-11-11"), "有运动记录的一天不算断档");
        assertFalse(missing.contains("2026-11-13"), "饮食有记录的一天不算断档");
        assertFalse(missing.contains("2026-11-06"), "只列最近 7 天，窗口更早的日子不列");
        assertEquals(4, missing.size()); // 11-13~11-07 共 7 天，其中 3 天有记录
        assertEquals(30, ((Number) data.get("days")).intValue());
        assertEquals("2026-11-13", data.get("until"));
    }

    // ---------------- 历史对比 ----------------

    @Test
    @DisplayName("diet-compare：上期紧邻本期之前；有一期无记录时差值为 null")
    void dietCompareUsesAdjacentPreviousWindow() {
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(Arrays.asList(
                meal(1, "2026-11-12", "午餐"),
                meal(2, "2026-11-10", "午餐"),
                meal(3, "2026-11-04", "午餐")));
        when(dietItemRepository.findByMealIdIn(any())).thenReturn(Collections.singletonList(
                item(1, 100, "100")));
        when(foodRepository.findAllById(any())).thenReturn(Collections.singletonList(
                food(100, "米饭", "500")));

        Map<String, Object> data = data(
                controller.dietCompare("secret-tok", 7, 7, 7, "2026-11-13"));

        @SuppressWarnings("unchecked")
        Map<String, Object> cur = (Map<String, Object>) data.get("current");
        @SuppressWarnings("unchecked")
        Map<String, Object> prev = (Map<String, Object>) data.get("previous");
        assertEquals("2026-11-07", cur.get("since"));
        assertEquals("2026-11-13", cur.get("until"));
        assertEquals("2026-10-31", prev.get("since"));
        assertEquals("2026-11-06", prev.get("until"));
        assertEquals(2, cur.get("recorded_days"));
        assertEquals(1, prev.get("recorded_days"));
        // 本期两条记录里只有一条有食物明细（500 kcal），日均按"有记录日"= 2 天摊
        assertEquals(250.0, (Double) cur.get("avg_kcal_per_recorded_day"), 1e-9);
        // 上期有记录但无明细：日均是 0（有记录日存在），不是 null
        assertEquals(0.0, (Double) prev.get("avg_kcal_per_recorded_day"), 1e-9);

        @SuppressWarnings("unchecked")
        Map<String, Object> delta = (Map<String, Object>) data.get("delta");
        assertEquals(250.0, (Double) delta.get("avg_kcal_per_recorded_day"), 1e-9);
        assertEquals(1, delta.get("recorded_days"));
    }

    @Test
    @DisplayName("diet-compare：两期都无记录 → 日均 null（不是 0）")
    void dietCompareReturnsNullAverageWhenNoRecords() {
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(new ArrayList<>());

        Map<String, Object> data = data(
                controller.dietCompare("secret-tok", 7, 7, 7, "2026-11-13"));

        @SuppressWarnings("unchecked")
        Map<String, Object> cur = (Map<String, Object>) data.get("current");
        assertNull(cur.get("avg_kcal_per_recorded_day"));
        @SuppressWarnings("unchecked")
        Map<String, Object> delta = (Map<String, Object>) data.get("delta");
        assertNull(delta.get("avg_kcal_per_recorded_day"));
    }

    @Test
    @DisplayName("adherence-stats：空窗口不抛错，覆盖率为 0")
    void adherenceStatsHandlesEmptyData() {
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(7)).thenReturn(new ArrayList<>());
        when(exerciseRecordRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(anyInt(), any(), any()))
                .thenReturn(new ArrayList<>());

        Map<String, Object> data = data(
                controller.adherenceStats("secret-tok", 7, 30, 5, "2026-11-13"));

        @SuppressWarnings("unchecked")
        Map<String, Object> diet = (Map<String, Object>) data.get("diet");
        assertEquals(0, diet.get("recorded_days"));
        assertEquals(0.0, (Double) diet.get("coverage"), 1e-9);
        assertEquals(0, diet.get("current_streak_days"));
    }
}
