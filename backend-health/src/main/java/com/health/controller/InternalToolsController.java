package com.health.controller;

import com.health.entity.*;
import com.health.repository.*;
import com.health.util.nutrition.NutritionAggregation;
import com.health.util.nutrition.NutritionAggregator;
import com.health.util.nutrition.NutritionInput;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.stream.Collectors;

/**
 * AI 服务专属的「内部工具端点」（P1 工具回拉）。
 *
 * <p>背景：改造前 AI 侧要用数据只能靠两条路——① Java 每请求推固定快照（AI 被动）；
 * ② 直接读 {@code health.db} 文件（绕过 Java 的补丁，换库即断）。本控制器提供
 * 第三条路：<b>AI 按需向 Java 拉只读数据</b>，与"编排在 AI 层"的演进方向一致。</p>
 *
 * <p>安全模型：数据不出了认证网关——本组端点在 SecurityConfig 中 permitAll，
 * 但每个方法头部校验 {@code X-Internal-Token}（与出站方向同一个密钥，
 * 走 {@code health.ai-service.internal-token} 配置）。密钥未配置（空）时
 * <b>直接拒绝</b>——宁可内部工具不可用，不可裸奔。</p>
 *
 * <p>只读纪律：本控制器没有任何写方法；查询上限（days/limit）在方法内钳制，
 * 防止 AI 侧传参与预期不符时把大表全量拖出来。写回类端点在
 * {@link InternalWriteToolsController}（{@code /api/internal/tools-write}），
 * 读写按 URL 前缀分离，治理边界在路径上可见。</p>
 */
@Slf4j
@RestController
@RequestMapping("/api/internal/tools")
public class InternalToolsController {

    @Value("${health.ai-service.internal-token:}")
    private String internalToken;

    private final DietMealRepository dietMealRepository;
    private final DietItemRepository dietItemRepository;
    private final FoodRepository foodRepository;
    private final ExerciseRecordRepository exerciseRecordRepository;
    private final BodyMetricsHistoryRepository bodyMetricsHistoryRepository;
    private final RecipeRepository recipeRepository;
    private final RecipeIngredientRepository recipeIngredientRepository;
    private final UserRepository userRepository;
    private final FamilyRelationRepository familyRelationRepository;
    private final com.health.service.DietService dietService;

    public InternalToolsController(DietMealRepository dietMealRepository,
                                   DietItemRepository dietItemRepository,
                                   FoodRepository foodRepository,
                                   ExerciseRecordRepository exerciseRecordRepository,
                                   BodyMetricsHistoryRepository bodyMetricsHistoryRepository,
                                   RecipeRepository recipeRepository,
                                   RecipeIngredientRepository recipeIngredientRepository,
                                   UserRepository userRepository,
                                   FamilyRelationRepository familyRelationRepository,
                                   com.health.service.DietService dietService) {
        this.dietMealRepository = dietMealRepository;
        this.dietItemRepository = dietItemRepository;
        this.foodRepository = foodRepository;
        this.exerciseRecordRepository = exerciseRecordRepository;
        this.bodyMetricsHistoryRepository = bodyMetricsHistoryRepository;
        this.recipeRepository = recipeRepository;
        this.recipeIngredientRepository = recipeIngredientRepository;
        this.userRepository = userRepository;
        this.familyRelationRepository = familyRelationRepository;
        this.dietService = dietService;
    }

    // ================================================================
    // 通用：令牌校验与响应包装
    // ================================================================

    private boolean denied(String token) {
        return internalToken == null || internalToken.trim().isEmpty()
                || !internalToken.equals(token);
    }

    private static Map<String, Object> fail(String error) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", false);
        m.put("error", error);
        return m;
    }

    private static Map<String, Object> ok(Object data) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", true);
        m.put("data", data);
        return m;
    }

    private static String todayStr() {
        return LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE);
    }

    /**
     * 解析可选的 endDate（WP-04：即时取数需要"指定日期/区间"，不能只从今天往回数）。
     * 缺省或格式非法一律回落今天——读端点是增益语义，宁可给默认窗，不报 400。
     */
    private static String resolveEndDate(String endDate) {
        if (endDate == null || endDate.trim().isEmpty()) {
            return todayStr();
        }
        try {
            return LocalDate.parse(endDate.trim(), DateTimeFormatter.ISO_LOCAL_DATE)
                    .format(DateTimeFormatter.ISO_LOCAL_DATE);
        } catch (Exception e) {
            log.warn("内部工具 endDate 非法({})，回落今天", endDate);
            return todayStr();
        }
    }

    /** 以 endDate 为终点、向前 days 天的起点（含当天）。 */
    private static String windowStart(String endDate, int days) {
        return LocalDate.parse(endDate).minusDays(Math.max(0, days - 1))
                .format(DateTimeFormatter.ISO_LOCAL_DATE);
    }

    // ================================================================
    // 1. 用户档案（完整版：含过敏/忌口/口味，快照里没有的字段）
    // ================================================================

    @GetMapping("/user-profile")
    public ResponseEntity<Map<String, Object>> userProfile(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        User u = userRepository.findById(userId).orElse(null);
        if (u == null) return ResponseEntity.status(HttpStatus.NOT_FOUND).body(fail("user not found"));

        Map<String, Object> p = new LinkedHashMap<>();
        p.put("user_id", u.getUserId());
        p.put("username", u.getUsername());
        p.put("gender", u.getGender());
        p.put("age", u.getAge());
        p.put("height_cm", u.getHeight());
        p.put("weight_kg", u.getWeight());
        p.put("crowd_type", u.getCrowdType());
        p.put("taste_preference", u.getTastePreference());
        p.put("dietary_restrictions", u.getDietaryRestrictions());
        p.put("allergic_foods", u.getAllergicFoods());
        p.put("elderly_mode", u.getElderlyMode());
        double bmi = 0;
        if (u.getHeight() != null && u.getWeight() != null && u.getHeight() > 0) {
            double h = u.getHeight() / 100.0;
            bmi = Math.round(u.getWeight() / (h * h) * 10.0) / 10.0;
        }
        p.put("bmi", bmi);
        return ResponseEntity.ok(ok(p));
    }

    // ================================================================
    // 2. 近 N 天饮食记录（含逐餐营养汇总 —— 主动式/膳食能力的按需数据源）
    // ================================================================

    @GetMapping("/diet-recent")
    public ResponseEntity<Map<String, Object>> dietRecent(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId,
            @RequestParam(value = "days", defaultValue = "7") int days,
            @RequestParam(value = "endDate", required = false) String endDate) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        days = Math.max(1, Math.min(days, 90));
        String until = resolveEndDate(endDate);
        String since = windowStart(until, days);

        DietPeriod period = dietPeriod(userId, since, until);
        Map<String, Object> totals = new LinkedHashMap<>();
        totals.put("kcal", totalFor(period.aggregation, "calorie"));
        totals.put("protein_g", totalFor(period.aggregation, "protein"));
        totals.put("fat_g", totalFor(period.aggregation, "fat"));
        totals.put("carb_g", totalFor(period.aggregation, "carb"));

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("days", days);
        data.put("since", since);
        data.put("until", until);
        data.put("meal_count", period.meals.size());
        data.put("recorded_days", period.recordedDays.size());
        data.put("meals", period.meals);
        data.put("totals", totals);
        data.put("coverage", period.aggregation.coverageMap());
        data.put("calculation", period.aggregation.calculationMap());
        return ResponseEntity.ok(ok(data));
    }

    /** 一个时间窗的饮食聚合结果（diet-recent / diet-compare 共用同一口径）。 */
    private static final class DietPeriod {
        private final List<Map<String, Object>> meals = new ArrayList<>();
        private final Set<String> recordedDays = new TreeSet<>();
        private NutritionAggregation aggregation;
    }

    /**
     * 按日期区间聚合饮食（含逐餐逐食物明细）。
     *
     * <p>抽出来的原因：{@code diet-recent} 与 {@code diet-compare} 必须看同一套
     * 口径（同一份 items/food 批量装载、同一个 factor 换算），否则"对比页和
     * 明细页数字不一致"这种问题只能靠肉眼发现。</p>
     */
    private DietPeriod dietPeriod(Integer userId, String since, String until) {
        DietPeriod period = new DietPeriod();
        List<DietMeal> all = dietMealRepository.findByUserIdOrderByEatDateDesc(userId);
        List<DietMeal> meals = new ArrayList<>();
        if (all != null) {
            for (DietMeal m : all) {
                if (m.getEatDate() != null
                        && m.getEatDate().compareTo(since) >= 0
                        && m.getEatDate().compareTo(until) <= 0) {
                    meals.add(m);
                    period.recordedDays.add(m.getEatDate());
                }
            }
        }

        // 批量取 items 与 food（避免 N+1）
        Map<Integer, List<DietItem>> itemsByMeal = new HashMap<>();
        Map<Integer, Food> foodMap = new HashMap<>();
        if (!meals.isEmpty()) {
            List<Integer> mealIds = meals.stream().map(DietMeal::getMealId).collect(Collectors.toList());
            List<DietItem> items = dietItemRepository.findByMealIdIn(mealIds);
            Set<Integer> foodIds = new HashSet<>();
            if (items != null) {
                for (DietItem it : items) {
                    itemsByMeal.computeIfAbsent(it.getMealId(), k -> new ArrayList<>()).add(it);
                    if (it.getFoodId() != null) foodIds.add(it.getFoodId());
                }
            }
            if (!foodIds.isEmpty()) {
                for (Food f : foodRepository.findAllById(foodIds)) {
                    foodMap.put(f.getFoodId(), f);
                }
            }
        }

        List<NutritionInput> periodInputs = new ArrayList<>();
        for (DietMeal m : meals) {
            List<NutritionInput> mealInputs = new ArrayList<>();
            for (DietItem it : itemsByMeal.getOrDefault(m.getMealId(), Collections.emptyList())) {
                Food f = foodMap.get(it.getFoodId());
                if (f == null) {
                    // 食物被删除/下架：保留这一行，让覆盖率体现"缺失"，不再静默丢弃。
                    mealInputs.add(NutritionInput.missingFood(it.getFoodId(), null));
                } else {
                    mealInputs.add(NutritionInput.ofGrams(f, it.getEatWeight()));
                }
            }
            NutritionAggregation mealAgg = NutritionAggregator.aggregate(mealInputs);
            periodInputs.addAll(mealInputs);

            List<Map<String, Object>> itemList = new ArrayList<>();
            for (NutritionAggregation.Item item : mealAgg.getItems()) {
                Map<String, Object> out = new LinkedHashMap<>();
                out.put("food_id", item.getFoodId());
                out.put("food_name", item.getFoodName());
                out.put("eat_weight_g", item.getGrams());
                out.put("food_state", item.getState());
                out.put("status", item.getStatus());
                out.put("assumptions", item.getAssumptions());
                out.put("kcal", oneOrNull(item.getNutrients().get("calorie")));
                out.put("protein_g", oneOrNull(item.getNutrients().get("protein")));
                out.put("fat_g", oneOrNull(item.getNutrients().get("fat")));
                out.put("carb_g", oneOrNull(item.getNutrients().get("carb")));
                itemList.add(out);
            }

            Map<String, Object> meal = new LinkedHashMap<>();
            meal.put("meal_id", m.getMealId());
            meal.put("eat_date", m.getEatDate());
            meal.put("meal_type", m.getMealType());
            meal.put("kcal", totalFor(mealAgg, "calorie"));
            meal.put("protein_g", totalFor(mealAgg, "protein"));
            meal.put("fat_g", totalFor(mealAgg, "fat"));
            meal.put("carb_g", totalFor(mealAgg, "carb"));
            meal.put("coverage", mealAgg.coverageMap());
            meal.put("calculation", mealAgg.calculationMap());
            meal.put("items", itemList);
            period.meals.add(meal);
        }

        period.aggregation = NutritionAggregator.aggregate(periodInputs);
        return period;
    }

    // ================================================================
    // 3. 近 N 天运动记录
    // ================================================================

    @GetMapping("/exercise-recent")
    public ResponseEntity<Map<String, Object>> exerciseRecent(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId,
            @RequestParam(value = "days", defaultValue = "30") int days,
            @RequestParam(value = "endDate", required = false) String endDate) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        days = Math.max(1, Math.min(days, 180));
        LocalDate end = LocalDate.parse(resolveEndDate(endDate));
        LocalDate start = end.minusDays(days - 1);
        List<ExerciseRecord> records = exerciseRecordRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(userId, start, end);

        List<Map<String, Object>> list = new ArrayList<>();
        Set<String> recordedDays = new HashSet<>();
        int approvedSessions = 0;
        int approvedMinutes = 0;
        double approvedCalories = 0;
        if (records != null) {
            for (ExerciseRecord r : records) {
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("record_date", r.getRecordDate() != null ? r.getRecordDate().toString() : null);
                item.put("exercise_type", r.getExerciseType());
                item.put("duration_min", r.getDurationMin());
                item.put("calories_burned", r.getCaloriesBurned());
                item.put("status", r.getStatus());
                list.add(item);
                if (r.getRecordDate() != null) {
                    recordedDays.add(r.getRecordDate().toString());
                }
                if ("approved".equals(r.getStatus())) {
                    approvedSessions++;
                    if (r.getDurationMin() != null) approvedMinutes += r.getDurationMin();
                    if (r.getCaloriesBurned() != null) approvedCalories += r.getCaloriesBurned();
                }
            }
        }
        Map<String, Object> summary = new LinkedHashMap<>();
        summary.put("sessions", list.size());
        summary.put("recorded_days", recordedDays.size());
        summary.put("approved_sessions", approvedSessions);
        summary.put("approved_duration_min", approvedMinutes);
        summary.put("approved_calories_burned", Math.round(approvedCalories * 10.0) / 10.0);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("days", days);
        data.put("since", start.format(DateTimeFormatter.ISO_LOCAL_DATE));
        data.put("until", end.format(DateTimeFormatter.ISO_LOCAL_DATE));
        data.put("records", list);
        data.put("summary", summary);
        return ResponseEntity.ok(ok(data));
    }

    // ================================================================
    // 4. 身体指标趋势（体重/BMI/BMR）
    // ================================================================

    @GetMapping("/body-trend")
    public ResponseEntity<Map<String, Object>> bodyTrend(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId,
            @RequestParam(value = "days", defaultValue = "90") int days,
            @RequestParam(value = "endDate", required = false) String endDate) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        days = Math.max(1, Math.min(days, 365));
        String until = resolveEndDate(endDate);
        String since = windowStart(until, days);
        List<BodyMetricsHistory> rows = bodyMetricsHistoryRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(userId, since, until);

        List<Map<String, Object>> series = new ArrayList<>();
        Double firstWeight = null, lastWeight = null;
        if (rows != null) {
            for (BodyMetricsHistory h : rows) {
                Map<String, Object> point = new LinkedHashMap<>();
                point.put("date", h.getRecordDate());
                point.put("weight_kg", h.getWeight());
                point.put("bmr", h.getBmr());
                double bmi = 0;
                if (h.getHeight() != null && h.getWeight() != null && h.getHeight() > 0) {
                    double hh = h.getHeight() / 100.0;
                    bmi = Math.round(h.getWeight() / (hh * hh) * 10.0) / 10.0;
                }
                point.put("bmi", bmi);
                series.add(point);
            }
            if (!rows.isEmpty()) {
                // rows 为倒序：末尾是最早
                lastWeight = rows.get(0).getWeight();
                firstWeight = rows.get(rows.size() - 1).getWeight();
            }
        }
        Map<String, Object> summary = new LinkedHashMap<>();
        summary.put("points", series.size());
        summary.put("first_weight_kg", firstWeight);
        summary.put("last_weight_kg", lastWeight);
        if (firstWeight != null && lastWeight != null) {
            summary.put("delta_weight_kg", Math.round((lastWeight - firstWeight) * 10.0) / 10.0);
        }

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("days", days);
        data.put("since", since);
        data.put("until", until);
        data.put("series", series);
        data.put("summary", summary);
        return ResponseEntity.ok(ok(data));
    }

    // ================================================================
    // 4b. 饮食历史对比（P2 只读工具扩展：最近 N 天 vs 之前 M 天）
    // ================================================================

    @GetMapping("/diet-compare")
    public ResponseEntity<Map<String, Object>> dietCompare(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId,
            @RequestParam(value = "days", defaultValue = "7") int days,
            @RequestParam(value = "compareDays", required = false, defaultValue = "0") int compareDays,
            @RequestParam(value = "endDate", required = false) String endDate) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        days = Math.max(1, Math.min(days, 90));
        compareDays = compareDays <= 0 ? days : Math.min(compareDays, 90);
        String until = resolveEndDate(endDate);
        String currentSince = windowStart(until, days);
        // 上期紧邻本期之前：until 往前推 days 天作为上期终点
        String previousUntil = LocalDate.parse(until).minusDays(days)
                .format(DateTimeFormatter.ISO_LOCAL_DATE);
        String previousSince = windowStart(previousUntil, compareDays);

        DietPeriod current = dietPeriod(userId, currentSince, until);
        DietPeriod previous = dietPeriod(userId, previousSince, previousUntil);

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("days", days);
        data.put("compare_days", compareDays);
        data.put("current", periodSummary(currentSince, until, current));
        data.put("previous", periodSummary(previousSince, previousUntil, previous));

        Map<String, Object> delta = new LinkedHashMap<>();
        Double curAvg = avgKcal(current);
        Double prevAvg = avgKcal(previous);
        delta.put("avg_kcal_per_recorded_day",
                (curAvg == null || prevAvg == null) ? null
                        : Math.round((curAvg - prevAvg) * 10.0) / 10.0);
        delta.put("recorded_days", current.recordedDays.size() - previous.recordedDays.size());
        data.put("delta", delta);
        return ResponseEntity.ok(ok(data));
    }

    private static Map<String, Object> periodSummary(String since, String until, DietPeriod p) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("since", since);
        m.put("until", until);
        m.put("meal_count", p.meals.size());
        m.put("recorded_days", p.recordedDays.size());
        m.put("avg_kcal_per_recorded_day", avgKcal(p));
        Map<String, Object> totals = new LinkedHashMap<>();
        totals.put("kcal", totalFor(p.aggregation, "calorie"));
        totals.put("protein_g", totalFor(p.aggregation, "protein"));
        totals.put("fat_g", totalFor(p.aggregation, "fat"));
        totals.put("carb_g", totalFor(p.aggregation, "carb"));
        m.put("totals", totals);
        m.put("coverage", p.aggregation.coverageMap());
        m.put("calculation", p.aggregation.calculationMap());
        return m;
    }

    /** 有记录日的日均热量；没有记录日时返回 null（不是 0——0 会被读成"没吃"）。 */
    private static Double avgKcal(DietPeriod p) {
        if (p.recordedDays.isEmpty() || p.aggregation == null) return null;
        if (p.aggregation.getItemsTotal() > 0 && !p.aggregation.hasKnown("calorie")) return null;
        return Math.round(p.aggregation.total("calorie").doubleValue() / p.recordedDays.size() * 10.0) / 10.0;
    }

    // ================================================================
    // 4c. 记录依从性（P2 只读工具扩展：有记录的天数/覆盖率/连续/断档）
    // ================================================================

    @GetMapping("/adherence-stats")
    public ResponseEntity<Map<String, Object>> adherenceStats(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam("userId") Integer userId,
            @RequestParam(value = "days", defaultValue = "30") int days,
            @RequestParam(value = "exerciseTargetPerWeek", required = false, defaultValue = "5")
            int exerciseTargetPerWeek,
            @RequestParam(value = "endDate", required = false) String endDate) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        days = Math.max(1, Math.min(days, 90));
        exerciseTargetPerWeek = Math.max(1, Math.min(exerciseTargetPerWeek, 7));
        String until = resolveEndDate(endDate);
        String since = windowStart(until, days);
        LocalDate end = LocalDate.parse(until);
        LocalDate start = LocalDate.parse(since);

        // 饮食：有记录的日期集合（不区分餐次，一天多餐算一天）
        DietPeriod diet = dietPeriod(userId, since, until);
        Set<String> dietDays = new TreeSet<>(diet.recordedDays);

        // 运动：有记录的日期集合（pending 也算"记了"，approved 另计）
        List<ExerciseRecord> records = exerciseRecordRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(userId, start, end);
        Set<String> exerciseDays = new TreeSet<>();
        int approvedSessions = 0;
        if (records != null) {
            for (ExerciseRecord r : records) {
                if (r.getRecordDate() == null) continue;
                exerciseDays.add(r.getRecordDate().toString());
                if ("approved".equals(r.getStatus())) approvedSessions++;
            }
        }

        Map<String, Object> dietBlock = new LinkedHashMap<>();
        dietBlock.put("recorded_days", dietDays.size());
        dietBlock.put("coverage", ratio(dietDays.size(), days));
        dietBlock.put("current_streak_days", streak(dietDays, end));
        dietBlock.put("meal_count", diet.meals.size());
        dietBlock.put("avg_kcal_per_recorded_day", avgKcal(diet));
        Map<String, Object> dietTotals = new LinkedHashMap<>();
        dietTotals.put("kcal", totalFor(diet.aggregation, "calorie"));
        dietTotals.put("protein_g", totalFor(diet.aggregation, "protein"));
        dietTotals.put("fat_g", totalFor(diet.aggregation, "fat"));
        dietTotals.put("carb_g", totalFor(diet.aggregation, "carb"));
        dietBlock.put("totals", dietTotals);
        dietBlock.put("data_quality", diet.aggregation.coverageMap());
        dietBlock.put("calculation", diet.aggregation.calculationMap());

        int exerciseTargetDays = (int) Math.ceil(days * exerciseTargetPerWeek / 7.0);
        Map<String, Object> exerciseBlock = new LinkedHashMap<>();
        exerciseBlock.put("recorded_days", exerciseDays.size());
        exerciseBlock.put("coverage", ratio(exerciseDays.size(), days));
        exerciseBlock.put("approved_sessions", approvedSessions);
        exerciseBlock.put("target_sessions_per_week", exerciseTargetPerWeek);
        exerciseBlock.put("target_days", exerciseTargetDays);
        exerciseBlock.put("met_target", exerciseDays.size() >= exerciseTargetDays);
        exerciseBlock.put("current_streak_days", streak(exerciseDays, end));

        // 最近 7 天（窗口内）既无饮食也无运动的日期：明确列出，便于回答"哪天断了"
        Set<String> recordedAny = new TreeSet<>(dietDays);
        recordedAny.addAll(exerciseDays);
        List<String> missingRecent = new ArrayList<>();
        int recentSpan = (int) Math.min(7, days);
        for (int i = 0; i < recentSpan; i++) {
            String d = end.minusDays(i).format(DateTimeFormatter.ISO_LOCAL_DATE);
            if (!recordedAny.contains(d)) missingRecent.add(d);
        }

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("days", days);
        data.put("since", since);
        data.put("until", until);
        data.put("diet", dietBlock);
        data.put("exercise", exerciseBlock);
        data.put("missing_recent_days", missingRecent);
        data.put("note", "没记录≠没吃/没运动；覆盖率只反映记录行为");
        return ResponseEntity.ok(ok(data));
    }

    private static double ratio(int part, int whole) {
        if (whole <= 0) return 0;
        return Math.round(part * 1000.0 / whole) / 1000.0;
    }

    /**
     * 连续记录天数：从 end 往前数。今天没记录时从昨天起算
     * （当天还没结束，不能因为"今天还没记"把连续天数清零）。
     */
    private static int streak(Set<String> daysWithRecord, LocalDate end) {
        LocalDate cursor = end;
        if (!daysWithRecord.contains(cursor.format(DateTimeFormatter.ISO_LOCAL_DATE))) {
            cursor = cursor.minusDays(1);
        }
        int streak = 0;
        while (cursor != null && daysWithRecord.contains(cursor.format(DateTimeFormatter.ISO_LOCAL_DATE))) {
            streak++;
            cursor = cursor.minusDays(1);
        }
        return streak;
    }

    // ================================================================
    // 5. 食谱库检索（按名称/标签）
    // ================================================================

    @GetMapping("/recipe-search")
    public ResponseEntity<Map<String, Object>> recipeSearch(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam(value = "q", required = false) String q,
            @RequestParam(value = "limit", defaultValue = "5") int limit) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        String query = q == null ? "" : q.trim();
        if (query.isEmpty()) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(fail("q is required"));
        }
        limit = Math.max(1, Math.min(limit, 20));
        List<Recipe> recipes = recipeRepository
                .findByRecipeNameContainingOrTagsContaining(query, query);

        List<Map<String, Object>> list = new ArrayList<>();
        if (recipes != null) {
            for (Recipe r : recipes) {
                if (list.size() >= limit) break;
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("recipe_id", r.getRecipeId());
                item.put("name", r.getRecipeName());
                item.put("description", r.getDescription());
                item.put("calories", r.getCalories());
                item.put("protein", r.getProtein());
                item.put("fat", r.getFat());
                item.put("carbs", r.getCarbs());
                item.put("tags", r.getTags());
                List<Map<String, Object>> ings = new ArrayList<>();
                List<RecipeIngredient> ingredients = recipeIngredientRepository.findByRecipeId(r.getRecipeId());
                if (ingredients != null) {
                    for (RecipeIngredient ing : ingredients) {
                        Map<String, Object> i = new LinkedHashMap<>();
                        i.put("name", ing.getIngredientName());
                        i.put("amount", ing.getAmount());
                        i.put("unit", ing.getUnit());
                        ings.add(i);
                    }
                }
                item.put("ingredients", ings);
                list.add(item);
            }
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("query", query);
        data.put("count", list.size());
        data.put("recipes", list);
        return ResponseEntity.ok(ok(data));
    }

    // ================================================================
    // 6. 食物成分全量（参考数据；nlu_parser 的解析缓存数据源）
    // ================================================================

    @GetMapping("/foods")
    public ResponseEntity<Map<String, Object>> foods(
            @RequestHeader(value = "X-Internal-Token", required = false) String token) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        List<Food> rows = foodRepository.findAllApproved();
        List<Map<String, Object>> list = new ArrayList<>();
        if (rows != null) {
            for (Food f : rows) {
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("food_name", f.getFoodName());
                item.put("food_category", f.getFoodCategory());
                item.put("food_id", f.getFoodId());
                item.put("source_record_id", "food:" + f.getFoodId());
                item.put("nutrition_basis", "每100克可食部");
                item.put("calorie", f.getCalorie());
                item.put("protein", f.getProtein());
                item.put("carb", f.getCarb());
                item.put("fat", f.getFat());
                item.put("diet_fiber", f.getDietFiber());
                item.put("gi_value", f.getGiValue());
                item.put("calcium", f.getCalcium());
                item.put("folic_acid", f.getFolicAcid());
                item.put("dha", f.getDha());
                item.put("priority", f.getPriority());
                list.add(item);
            }
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("count", list.size());
        data.put("foods", list);
        return ResponseEntity.ok(ok(data));
    }

    // ================================================================
    // 7. 代管关系查询（AI 服务分派前鉴权的数据源）
    // ================================================================

    /**
     * 查询 actor 是否为 subject 的代管人，以及关系状态。
     *
     * <p>为什么需要它：AI 服务在分派前必须独立判定一次权限（执行后再回滚不是
     * 前置拒绝），而关系数据的唯一真相源在 Java。AI 侧不能直连数据库，只能通过
     * 本端点取一个**单对**关系结论。</p>
     *
     * <p>安全边界：与其它内部工具一样要求 {@code X-Internal-Token}（未配置则
     * 一律 401）。只接受 {@code (actorId, subjectId)} 这一对显式参数，不提供
     * 按用户列出关系的形态，因此不能用于批量枚举。查询本身只读、无副作用。</p>
     *
     * @return {@code relation}: self / confirmed / pending / rejected / none
     */
    @GetMapping("/relation")
    public ResponseEntity<Map<String, Object>> relation(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam(value = "actorId", required = false) Integer actorId,
            @RequestParam(value = "subjectId", required = false) Integer subjectId) {
        if (denied(token)) {
            return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        }
        // 两个 id 都必须显式给出：缺一个就拒绝，避免"只给 subject"被解释成任意 actor。
        if (actorId == null || actorId.intValue() <= 0
                || subjectId == null || subjectId.intValue() <= 0) {
            Map<String, Object> body = fail("actorId and subjectId are required");
            body.put("code", "RELATION_QUERY_INVALID_ARGUMENT");
            return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(body);
        }

        String relation;
        boolean exists;
        if (actorId.equals(subjectId)) {
            relation = "self";
            exists = false;
        } else {
            FamilyRelation r = familyRelationRepository
                    .findByGuardianIdAndWardId(actorId, subjectId).orElse(null);
            exists = r != null;
            relation = "none";
            if (r != null) {
                String status = r.getStatus();
                if ("confirmed".equals(status) || "pending".equals(status) || "rejected".equals(status)) {
                    relation = status;
                }
            }
        }

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("actor_id", actorId);
        data.put("subject_id", subjectId);
        data.put("relation", relation);
        data.put("exists", exists);
        data.put("guardian", "confirmed".equals(relation));
        return ResponseEntity.ok(ok(data));
    }

    // ================================================================
    // 8. 单餐营养快照（多 Agent 饮食链路的「膳衡」读取入口）
    // ================================================================

    /**
     * 读取一条已保存餐次的营养快照，供 AI 侧「膳衡」解释记录范围内的结果。
     *
     * <p>为什么单独加这个端点：{@link #dietRecent} 只按日期窗聚合、不保证包含
     * 刚写入的那一餐，也没有餐次版本号。多 Agent 链路需要"保存成功后按 meal_id
     * 精确回读"，且必须与饮食分析页同一口径，因此这里直接复用
     * {@code DietService.analyzeMeal}，不另算一套数值。</p>
     *
     * <p>授权：数据归属人是 {@code subjectId}，调用人是 {@code actorId}。仅允许
     * 本人或已确认代管关系；两者都不满足返回 403。餐次不属于 subjectId 时返回
     * 404（不暴露餐次是否存在）。只读、无副作用。</p>
     */
    @GetMapping("/diet-meal-analysis")
    public ResponseEntity<Map<String, Object>> dietMealAnalysis(
            @RequestHeader(value = "X-Internal-Token", required = false) String token,
            @RequestParam(value = "actorId", required = false) Integer actorId,
            @RequestParam(value = "subjectId", required = false) Integer subjectId,
            @RequestParam(value = "mealId", required = false) Integer mealId) {
        if (denied(token)) return ResponseEntity.status(HttpStatus.UNAUTHORIZED).body(fail("invalid internal token"));
        if (actorId == null || subjectId == null || mealId == null
                || actorId.intValue() <= 0 || subjectId.intValue() <= 0 || mealId.intValue() <= 0) {
            Map<String, Object> body = fail("actorId, subjectId and mealId are required");
            body.put("code", "MEAL_ANALYSIS_INVALID_ARGUMENT");
            return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(body);
        }
        if (!canReadSubject(actorId, subjectId)) {
            Map<String, Object> body = fail("actor cannot read this subject");
            body.put("code", "SUBJECT_FORBIDDEN");
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body(body);
        }
        Map<String, Object> snapshot = dietService.analyzeMeal(subjectId, mealId);
        if (snapshot == null) {
            Map<String, Object> body = fail("meal not found");
            body.put("code", "MEAL_NOT_FOUND");
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body(body);
        }
        Map<String, Object> data = new LinkedHashMap<>(snapshot);
        data.put("actor_id", actorId);
        data.put("subject_id", subjectId);
        return ResponseEntity.ok(ok(data));
    }

    /** 本人，或已确认的代管人。缺一不可，避免把"有关系"当成"可读"。 */
    private boolean canReadSubject(Integer actorId, Integer subjectId) {
        if (actorId == null || subjectId == null) return false;
        if (actorId.equals(subjectId)) return true;
        FamilyRelation r = familyRelationRepository
                .findByGuardianIdAndWardId(actorId, subjectId).orElse(null);
        return r != null && "confirmed".equals(r.getStatus());
    }

    // ---------------- 小工具 ----------------

    private static BigDecimal one(BigDecimal v) {
        return v == null ? BigDecimal.ZERO : v.setScale(1, BigDecimal.ROUND_HALF_UP);
    }

    /** 缺失的营养素对外是 null（未知），不写 0。 */
    private static BigDecimal oneOrNull(BigDecimal v) {
        return v == null ? null : v.setScale(1, BigDecimal.ROUND_HALF_UP);
    }

    /** 区间/餐次合计：无记录时 0，有记录但该项全缺时为 null。 */
    private static BigDecimal totalFor(NutritionAggregation agg, String key) {
        if (agg == null) return null;
        if (agg.getItemsTotal() == 0) return one(BigDecimal.ZERO);
        return agg.hasKnown(key) ? one(agg.total(key)) : null;
    }
}
