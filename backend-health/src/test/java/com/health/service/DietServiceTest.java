package com.health.service;

import com.health.dto.AddMealRequest;
import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.Food;
import com.health.entity.User;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.FoodRepository;
import com.health.repository.UserRepository;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import com.health.util.nutrition.NutritionAggregator;
import com.health.util.nutrition.NutritionSnapshot;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.math.BigDecimal;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * DietService 单元测试
 * 覆盖添加/删除饮食记录、按日期查询、营养分析
 */
@DisplayName("膳食服务测试")
class DietServiceTest {

    @Mock
    private DietMealRepository dietMealRepository;
    @Mock
    private DietItemRepository dietItemRepository;
    @Mock
    private FoodRepository foodRepository;
    @Mock
    private UserRepository userRepository;

    @InjectMocks
    private DietService dietService;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        // 修改路径用单语句 CAS（字段 + revision+1），默认认为版本仍匹配、影响 1 行
        when(dietMealRepository.casUpdateMeal(anyInt(), anyLong(), any(), any(), any()))
                .thenReturn(1);
    }

    private Food createFood(Integer id, String name, double calorie, double protein, double fat, double carb) {
        Food food = new Food();
        food.setFoodId(id);
        food.setFoodName(name);
        food.setFoodCategory("测试");
        food.setCalorie(BigDecimal.valueOf(calorie));
        food.setProtein(BigDecimal.valueOf(protein));
        food.setFat(BigDecimal.valueOf(fat));
        food.setCarb(BigDecimal.valueOf(carb));
        food.setDietFiber(BigDecimal.valueOf(2));
        food.setCalcium(BigDecimal.valueOf(50));
        food.setDha(BigDecimal.valueOf(10));
        food.setFolicAcid(BigDecimal.valueOf(20));
        return food;
    }

    private User createUser(Integer id, String name, double weight, double height, int age, String gender, String crowdType) {
        User user = new User();
        user.setUserId(id);
        user.setUsername(name);
        user.setWeight(weight);
        user.setHeight(height);
        user.setAge(age);
        user.setGender(gender);
        user.setCrowdType(crowdType);
        return user;
    }

    // ========== 添加饮食记录 ==========

    @Test
    @DisplayName("添加饮食记录 - 成功保存")
    void addMeal_Success() {
        AddMealRequest request = new AddMealRequest();
        request.setEatDate("2026-07-26");
        request.setMealType("早餐");
        request.setRemark("测试早餐");

        AddMealRequest.MealItem item = new AddMealRequest.MealItem();
        item.setFoodId(1);
        item.setEatWeight(BigDecimal.valueOf(200));
        request.setItems(Arrays.asList(item));

        when(dietMealRepository.save(any(DietMeal.class))).thenAnswer(inv -> {
            DietMeal m = inv.getArgument(0);
            m.setMealId(100);
            return m;
        });

        DietMeal result = dietService.addMeal(1, request);

        assertNotNull(result);
        assertEquals(100, result.getMealId());
        assertEquals("早餐", result.getMealType());
        verify(dietMealRepository).save(any(DietMeal.class));
        verify(dietItemRepository).save(any(DietItem.class));
    }

    @Test
    @DisplayName("添加饮食记录 - 多个食物项")
    void addMeal_MultipleItems() {
        AddMealRequest request = new AddMealRequest();
        request.setEatDate("2026-07-26");
        request.setMealType("午餐");

        AddMealRequest.MealItem item1 = new AddMealRequest.MealItem();
        item1.setFoodId(1);
        item1.setEatWeight(BigDecimal.valueOf(200));
        AddMealRequest.MealItem item2 = new AddMealRequest.MealItem();
        item2.setFoodId(2);
        item2.setEatWeight(BigDecimal.valueOf(150));
        request.setItems(Arrays.asList(item1, item2));

        when(dietMealRepository.save(any(DietMeal.class))).thenAnswer(inv -> {
            DietMeal m = inv.getArgument(0);
            m.setMealId(101);
            return m;
        });

        DietMeal result = dietService.addMeal(1, request);

        verify(dietItemRepository, times(2)).save(any(DietItem.class));
    }

    // ========== 删除饮食记录 ==========

    @Test
    @DisplayName("删除饮食记录 - 本人操作成功")
    void deleteMeal_ByOwner() {
        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(1);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(dietItemRepository.findByMealId(100)).thenReturn(Collections.emptyList());

        Long result = dietService.deleteMeal(1, 100, 0L);

        assertEquals(0L, result.longValue(), "返回被删除行删除前的版本号");
        verify(dietMealRepository).delete(meal);
    }

    @Test
    @DisplayName("删除饮食记录 - 非本人操作返回 null")
    void deleteMeal_ByOtherUser() {
        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(2);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        Long result = dietService.deleteMeal(1, 100, 0L);

        assertNull(result);
        verify(dietMealRepository, never()).delete(any());
    }

    @Test
    @DisplayName("删除饮食记录 - 记录不存在返回 null")
    void deleteMeal_NotFound() {
        when(dietMealRepository.findById(999)).thenReturn(Optional.empty());

        Long result = dietService.deleteMeal(1, 999, 0L);

        assertNull(result);
    }

    @Test
    @DisplayName("删除饮食记录 - 级联删除子项")
    void deleteMeal_CascadeDeleteItems() {
        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(1);
        List<DietItem> items = Arrays.asList(new DietItem(), new DietItem());
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(dietItemRepository.findByMealId(100)).thenReturn(items);

        Long result = dietService.deleteMeal(1, 100, 0L);

        assertEquals(0L, result.longValue());
        verify(dietItemRepository).deleteAll(items);
        verify(dietMealRepository).delete(meal);
    }

    // ========== 按日期查询 ==========

    @Test
    @DisplayName("按日期查询 - 返回完整饮食数据")
    void getMealsByDate_WithData() {
        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(1);
        meal.setEatDate("2026-07-26");
        meal.setMealType("早餐");

        DietItem item = new DietItem();
        item.setItemId(1);
        item.setMealId(100);
        item.setFoodId(10);
        item.setEatWeight(BigDecimal.valueOf(200));

        Food food = createFood(10, "苹果", 52, 0.3, 0.2, 14);

        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26")).thenReturn(Arrays.asList(meal));
        when(dietItemRepository.findByMealIdIn(anyList())).thenReturn(Arrays.asList(item));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(food));

        List<Map<String, Object>> result = dietService.getMealsByDate(1, "2026-07-26");

        assertEquals(1, result.size());
        assertEquals("早餐", result.get(0).get("mealType"));
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> items = (List<Map<String, Object>>) result.get(0).get("items");
        assertEquals(1, items.size());
        assertEquals("苹果", items.get(0).get("foodName"));
    }

    @Test
    @DisplayName("按日期查询 - 无数据返回空列表")
    void getMealsByDate_Empty() {
        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-01-01")).thenReturn(Collections.emptyList());

        List<Map<String, Object>> result = dietService.getMealsByDate(1, "2026-01-01");

        assertTrue(result.isEmpty());
    }

    // ========== 营养分析 ==========

    @Test
    @DisplayName("营养分析 - 正常计算")
    void analyzeDiet_Success() {
        User user = createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人");
        when(userRepository.findById(1)).thenReturn(Optional.of(user));

        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(1);
        meal.setEatDate("2026-07-26");
        meal.setMealType("早餐");

        DietItem item = new DietItem();
        item.setMealId(100);
        item.setFoodId(10);
        item.setEatWeight(BigDecimal.valueOf(200));

        Food food = createFood(10, "苹果", 52, 0.3, 0.2, 14);

        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26")).thenReturn(Arrays.asList(meal));
        when(dietItemRepository.findByMealIdIn(anyList())).thenReturn(Arrays.asList(item));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(food));

        Map<String, Object> result = dietService.analyzeDiet(1, "2026-07-26");

        assertNotNull(result);
        assertTrue(result.containsKey("user"));
        assertTrue(result.containsKey("total"));
        assertTrue(result.containsKey("recommendations"));
        assertTrue(result.containsKey("status"));
        assertTrue(result.containsKey("warnings"));
    }

    @Test
    @DisplayName("营养分析 - 用户不存在抛异常")
    void analyzeDiet_UserNotFound() {
        when(userRepository.findById(999)).thenReturn(Optional.empty());

        assertThrows(RuntimeException.class, () -> dietService.analyzeDiet(999, "2026-07-26"));
    }

    @Test
    @DisplayName("营养分析 - 无饮食记录返回零值")
    void analyzeDiet_NoMeals() {
        User user = createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人");
        when(userRepository.findById(1)).thenReturn(Optional.of(user));
        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-01-01")).thenReturn(Collections.emptyList());

        Map<String, Object> result = dietService.analyzeDiet(1, "2026-01-01");

        assertNotNull(result);
        @SuppressWarnings("unchecked")
        Map<String, Object> total = (Map<String, Object>) result.get("total");
        assertEquals(0, ((BigDecimal) total.get("calorie")).intValue());
        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) result.get("coverage");
        assertEquals("no_records", coverage.get("state"), "无记录不能被说成'覆盖完整'");
    }

    // ========== 营养计算可追溯性 ==========

    private DietMeal mealOf(int mealId) {
        DietMeal meal = new DietMeal();
        meal.setMealId(mealId);
        meal.setUserId(1);
        meal.setEatDate("2026-07-26");
        meal.setMealType("早餐");
        meal.setRevision(0L);
        return meal;
    }

    private DietItem itemOf(int mealId, int foodId, double weight) {
        DietItem item = new DietItem();
        item.setMealId(mealId);
        item.setFoodId(foodId);
        item.setEatWeight(BigDecimal.valueOf(weight));
        return item;
    }

    @Test
    @DisplayName("营养分析 - 对外暴露覆盖率与计算版本")
    void analyzeDiet_ExposesCoverageAndCalculation() {
        when(userRepository.findById(1)).thenReturn(Optional.of(
                createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人")));
        Food food = createFood(10, "苹果", 52, 0.3, 0.2, 14);
        food.setBasisMassG(new BigDecimal("100"));
        food.setEdibleBasis(Boolean.TRUE);
        food.setFoodState("raw");

        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 200)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(food));

        Map<String, Object> result = dietService.analyzeDiet(1, "2026-07-26");

        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) result.get("coverage");
        assertNotNull(coverage);
        assertEquals(1, coverage.get("items_total"));
        assertEquals(1, coverage.get("items_counted"));
        assertEquals(0, coverage.get("items_unresolved"));
        assertEquals(Boolean.TRUE, coverage.get("complete"));
        assertEquals("items_by_field", coverage.get("coverage_basis"));
        assertEquals("complete", coverage.get("state"));
        assertTrue(((String) result.get("snapshot_digest")).startsWith("sha256:"));

        @SuppressWarnings("unchecked")
        Map<String, Object> calculation = (Map<String, Object>) result.get("calculation");
        assertNotNull(calculation);
        String version = (String) calculation.get("calc_version");
        assertTrue(version.startsWith("nc-"), version);
        assertTrue(version.contains("units-"), version);
        assertTrue(((String) calculation.get("food_data_digest")).startsWith("sha256:"));

        @SuppressWarnings("unchecked")
        Map<String, Object> judgement = (Map<String, Object>) result.get("intake_judgement");
        assertEquals(Boolean.TRUE, judgement.get("complete"));
    }

    @Test
    @DisplayName("营养分析 - 食物查不到时不消失，计入 unresolved 且总量为未知")
    void analyzeDiet_MissingFoodIsVisibleNotZero() {
        when(userRepository.findById(1)).thenReturn(Optional.of(
                createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人")));

        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 404, 150)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Collections.emptyList());

        Map<String, Object> result = dietService.analyzeDiet(1, "2026-07-26");

        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) result.get("coverage");
        assertEquals(1, coverage.get("items_total"));
        assertEquals(0, coverage.get("items_counted"));
        assertEquals(1, coverage.get("items_unresolved"));
        assertEquals(Boolean.FALSE, coverage.get("complete"));

        @SuppressWarnings("unchecked")
        Map<String, Object> total = (Map<String, Object>) result.get("total");
        assertNull(total.get("calorie"), "没有可用的食物数据时总量必须是未知，不能是 0");
    }

    @Test
    @DisplayName("营养分析 - 单项营养素缺失进覆盖率，总量只含已知项")
    void analyzeDiet_MissingNutrientCountedInCoverage() {
        when(userRepository.findById(1)).thenReturn(Optional.of(
                createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人")));

        Food apple = createFood(10, "苹果", 52, 0.3, 0.2, 14);
        apple.setDha(null);
        Food sauce = createFood(11, "自制酱", 80, 1.0, 0.5, 5);
        sauce.setCalcium(null);
        sauce.setDha(null);

        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 100), itemOf(100, 11, 100)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(apple, sauce));

        Map<String, Object> result = dietService.analyzeDiet(1, "2026-07-26");

        @SuppressWarnings("unchecked")
        Map<String, Object> total = (Map<String, Object>) result.get("total");
        // 钙只来自苹果（50mg），缺失项不当 0 摊进"完整摄入量"
        assertEquals(0, new BigDecimal("50.0").compareTo((BigDecimal) total.get("calcium")));

        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) result.get("coverage");
        @SuppressWarnings("unchecked")
        Map<String, Object> nutrients = (Map<String, Object>) coverage.get("nutrients");
        @SuppressWarnings("unchecked")
        Map<String, Object> calcium = (Map<String, Object>) nutrients.get("calcium");
        assertEquals(1, calcium.get("known"));
        assertEquals(1, calcium.get("missing"));
        assertEquals(Boolean.FALSE, coverage.get("complete"));

        @SuppressWarnings("unchecked")
        Map<String, String> warnings = (Map<String, String>) result.get("warnings");
        assertTrue(warnings.get("calcium").contains("数据不完整"), warnings.get("calcium"));

        @SuppressWarnings("unchecked")
        Map<String, Object> status = (Map<String, Object>) result.get("status");
        assertEquals("unknown", status.get("dha"), "整项缺失不能判成摄入不足");
    }

    @Test
    @DisplayName("营养分析 - 同样输入得到同一计算版本")
    void analyzeDiet_VersionIsStable() {
        when(userRepository.findById(1)).thenReturn(Optional.of(
                createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人")));
        Food food = createFood(10, "苹果", 52, 0.3, 0.2, 14);
        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 200)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(food));

        Map<String, Object> first = dietService.analyzeDiet(1, "2026-07-26");
        Map<String, Object> second = dietService.analyzeDiet(1, "2026-07-26");

        @SuppressWarnings("unchecked")
        String v1 = (String) ((Map<String, Object>) first.get("calculation")).get("calc_version");
        @SuppressWarnings("unchecked")
        String v2 = (String) ((Map<String, Object>) second.get("calculation")).get("calc_version");
        assertEquals(v1, v2);
    }

    // ========== 历史快照与修改传播（docs/T04） ==========

    private Food stableFood(int id, String name) {
        Food food = createFood(id, name, 52, 0.3, 0.2, 14);
        food.setBasisMassG(new BigDecimal("100"));
        food.setEdibleBasis(Boolean.TRUE);
        food.setFoodState("raw");
        return food;
    }

    @Test
    @DisplayName("日快照 - 加菜/改份量/删菜都会改变记录摘要与总量")
    void snapshotDay_ChangesWhenRecordsChange() {
        Food apple = stableFood(10, "苹果");
        Food milk = stableFood(11, "牛奶");
        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(apple, milk));

        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 100)));
        NutritionSnapshot one = dietService.snapshotDay(1, "2026-07-26");

        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 100), itemOf(100, 11, 100)));
        NutritionSnapshot added = dietService.snapshotDay(1, "2026-07-26");

        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Arrays.asList(itemOf(100, 10, 200)));
        NutritionSnapshot changed = dietService.snapshotDay(1, "2026-07-26");

        when(dietItemRepository.findByMealIdIn(anyList()))
                .thenReturn(Collections.emptyList());
        NutritionSnapshot deleted = dietService.snapshotDay(1, "2026-07-26");

        assertEquals(1, one.getItemsTotal());
        assertEquals(2, added.getItemsTotal());
        assertEquals(0, deleted.getItemsTotal());
        assertEquals(1, one.getCoverage().get("items_total"));
        assertEquals(2, added.getCoverage().get("items_total"));
        assertEquals(0, deleted.getCoverage().get("items_total"));
        assertEquals("complete", one.getCoverage().get("state"));
        assertEquals("no_records", deleted.getCoverage().get("state"));

        assertNotEquals(one.getRecordDigest(), added.getRecordDigest(), "加一条食物必须换摘要");
        assertNotEquals(one.getRecordDigest(), changed.getRecordDigest(), "改份量必须换摘要");
        assertNotEquals(one.getRecordDigest(), deleted.getRecordDigest(), "删一条必须换摘要");

        assertNotEquals(one.getTotals().get("calorie"), added.getTotals().get("calorie"));
        assertNotEquals(one.getTotals().get("calorie"), changed.getTotals().get("calorie"));
        assertEquals(0, new BigDecimal("0.0").compareTo((BigDecimal) deleted.getTotals().get("calorie")));

        // calc_version 回答"用哪版规则+哪批食材"，份量变化不该改它；
        // "这份快照对应哪版记录"由 record_digest 回答，两者不能混用。
        assertEquals(one.getCalcVersion(), changed.getCalcVersion(),
                "只改份量不改变算法/数据版本，变化由 record_digest 体现");
    }

    @Test
    @DisplayName("日快照 - 序列化后可逐项复算，且与保存总量一致")
    void snapshotDay_RoundTripRecomputes() throws Exception {
        Food apple = stableFood(10, "苹果");
        DietItem item = itemOf(100, 10, 200);
        item.setItemId(7);
        // 缺食材行保留在快照里，但 counted=false，不能计入复算。
        DietItem missing = itemOf(100, 99, 50);
        missing.setItemId(8);
        when(dietMealRepository.findByUserIdAndEatDate(1, "2026-07-26"))
                .thenReturn(Arrays.asList(mealOf(100)));
        when(dietItemRepository.findByMealIdIn(anyList())).thenReturn(Arrays.asList(item, missing));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(apple));

        NutritionSnapshot snapshot = dietService.snapshotDay(1, "2026-07-26");
        assertTrue(snapshot.totalsMatch(), "刚生成的快照必须自校验通过");
        assertEquals(2, snapshot.getItemsTotal());
        assertEquals(1, snapshot.getItemsCounted());
        assertEquals(2, snapshot.getEntries().size());
        assertFalse(snapshot.getEntries().get(1).isCounted(), "缺食材行不能进入复算");
        assertEquals(0, new BigDecimal("200").compareTo(snapshot.getEntries().get(0).getResolvedGrams()));
        assertEquals(0, new BigDecimal("100").compareTo(snapshot.getEntries().get(0).getBasisMassG()));

        ObjectMapper mapper = new ObjectMapper();
        String json = mapper.writeValueAsString(snapshot.toMap());
        @SuppressWarnings("unchecked")
        Map<String, Object> parsed = mapper.readValue(json, Map.class);
        NutritionSnapshot replay = NutritionSnapshot.fromMap(parsed);

        assertTrue(replay.totalsMatch(), "序列化往返后仍能用存档输入复算");
        assertEquals(snapshot.getRecordDigest(), replay.getRecordDigest());
        assertEquals(0, new BigDecimal("104.0").compareTo((BigDecimal) replay.getTotals().get("calorie")));
        assertEquals(0, NutritionAggregator.round(replay.recomputeTotals().get("calorie"))
                .compareTo((BigDecimal) replay.getTotals().get("calorie")));
    }

    @Test
    @DisplayName("日期口径 - 日期字符串跨时区不做 UTC 换算")
    void analyzeDiet_DateIsNotShiftedByTimezone() {
        TimeZone original = TimeZone.getDefault();
        try {
            TimeZone.setDefault(TimeZone.getTimeZone("UTC"));
            when(userRepository.findById(1)).thenReturn(Optional.of(
                    createUser(1, "测试", 70.0, 175.0, 30, "男", "普通人")));
            when(dietMealRepository.findByUserIdAndEatDate(1, "2026-03-08"))
                    .thenReturn(Collections.emptyList());

            dietService.analyzeDiet(1, "2026-03-08");
            verify(dietMealRepository).findByUserIdAndEatDate(1, "2026-03-08");
            assertEquals("2026-03-08", dietService.snapshotDay(1, "2026-03-08").getDate());
        } finally {
            TimeZone.setDefault(original);
        }
    }

    // ========== 记录之后的修改 / 撤销（docs/209） ==========

    private AddMealRequest updateRequest(String mealType, double weight) {
        AddMealRequest request = new AddMealRequest();
        request.setMealType(mealType);
        // 默认基于版本 0 修改（docs/221：不传版本号会被拒绝）
        request.setExpectedRevision(0L);
        AddMealRequest.MealItem item = new AddMealRequest.MealItem();
        item.setFoodId(10);
        item.setEatWeight(BigDecimal.valueOf(weight));
        request.setItems(Arrays.asList(item));
        return request;
    }

    @Test
    @DisplayName("修改记录 - 本人修改成功并返回实算营养与计算版本")
    void updateMeal_SuccessRecomputesNutrition() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(dietItemRepository.findByMealId(100)).thenReturn(Arrays.asList(itemOf(100, 10, 100)));
        Food apple = createFood(10, "苹果", 52, 0.3, 0.2, 14);
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(apple));
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem saved = inv.getArgument(0);
            saved.setItemId(900);
            return saved;
        });

        AddMealRequest request = updateRequest("午餐", 200);
        Map<String, Object> result = dietService.updateMeal(1, 100, request);

        assertEquals(100, result.get("meal_id"));
        assertEquals("午餐", result.get("meal_type"));
        assertEquals("2026-07-26", result.get("eat_date"), "不传日期时沿用原日期，跨零点不漂移");
        assertEquals(1L, result.get("revision"), "修改成功后返回下一个版本号");

        @SuppressWarnings("unchecked")
        Map<String, Object> nutrition = (Map<String, Object>) result.get("nutrition");
        @SuppressWarnings("unchecked")
        Map<String, Object> totals = (Map<String, Object>) nutrition.get("totals");
        @SuppressWarnings("unchecked")
        Map<String, Object> calculation = (Map<String, Object>) nutrition.get("calculation");
        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) nutrition.get("coverage");

        assertEquals(0, new BigDecimal("104.0").compareTo((BigDecimal) totals.get("calorie")));
        assertTrue(((String) calculation.get("calc_version")).startsWith("nc-"));
        assertEquals(Boolean.TRUE, coverage.get("complete"));
        verify(dietItemRepository).deleteAll(anyList());
        // 版本自增由 CAS 语句完成，不再走 save/@Version；返回的 revision 必须是 old+1
        verify(dietMealRepository).casUpdateMeal(100, 0L, "2026-07-26", "午餐", null);
        assertEquals(1L, result.get("revision"));
    }

    @Test
    @DisplayName("修改记录 - 非本人返回 null，不删不写")
    void updateMeal_ForeignMealRejected() {
        DietMeal meal = mealOf(100);
        meal.setUserId(2);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        Map<String, Object> result = dietService.updateMeal(1, 100, updateRequest("午餐", 200));

        assertNull(result);
        verify(dietItemRepository, never()).deleteAll(anyList());
        verify(dietItemRepository, never()).save(any());
    }

    @Test
    @DisplayName("修改记录 - 份量为 0 直接拒绝，旧明细一条不删")
    void updateMeal_RejectsZeroWeightWithoutWriting() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        assertThrows(IllegalArgumentException.class,
                () -> dietService.updateMeal(1, 100, updateRequest("午餐", 0)));

        verify(dietItemRepository, never()).deleteAll(anyList());
        verify(dietItemRepository, never()).save(any());
    }

    @Test
    @DisplayName("修改记录 - 食物不存在时整笔拒绝，不留下删了旧明细的空餐")
    void updateMeal_RejectsMissingFoodWithoutWriting() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Collections.emptyList());

        assertThrows(IllegalArgumentException.class,
                () -> dietService.updateMeal(1, 100, updateRequest("午餐", 200)));

        verify(dietItemRepository, never()).deleteAll(anyList());
        verify(dietItemRepository, never()).save(any());
    }

    @Test
    @DisplayName("修改记录 - 空明细要求走删除，不允许改成 0 个食物的餐")
    void updateMeal_RejectsEmptyItems() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        AddMealRequest request = updateRequest("午餐", 200);
        request.setItems(Collections.emptyList());

        assertThrows(IllegalArgumentException.class,
                () -> dietService.updateMeal(1, 100, request));

        verify(dietItemRepository, never()).deleteAll(anyList());
    }

    @Test
    @DisplayName("修改记录 - 未来日期被拒绝")
    void updateMeal_RejectsFutureDate() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        AddMealRequest request = updateRequest("午餐", 200);
        request.setEatDate(java.time.LocalDate.now().plusDays(1).toString());

        assertThrows(IllegalArgumentException.class,
                () -> dietService.updateMeal(1, 100, request));

        verify(dietItemRepository, never()).deleteAll(anyList());
    }

    @Test
    @DisplayName("修改记录 - 只改份量时保留原餐次与原备注，不清空")
    void updateMeal_KeepsMealTypeAndRemarkWhenOmitted() {
        DietMeal meal = mealOf(100);
        meal.setRemark("原备注");
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(dietItemRepository.findByMealId(100)).thenReturn(Arrays.asList(itemOf(100, 10, 100)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(
                createFood(10, "苹果", 52, 0.3, 0.2, 14)));
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem saved = inv.getArgument(0);
            saved.setItemId(901);
            return saved;
        });

        AddMealRequest request = updateRequest(null, 250);
        Map<String, Object> result = dietService.updateMeal(1, 100, request);

        assertEquals("早餐", result.get("meal_type"), "不传餐次时沿用原餐次");
        assertEquals("原备注", result.get("remark"), "不传备注时不能把原备注清空");
        assertEquals(1L, result.get("revision"));
    }

    @Test
    @DisplayName("单餐营养快照 - 缺失食物进覆盖率，总量为未知而不是 0")
    void analyzeMeal_ExposesCoverageAndVersion() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(dietItemRepository.findByMealId(100)).thenReturn(Arrays.asList(itemOf(100, 404, 150)));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Collections.emptyList());

        Map<String, Object> result = dietService.analyzeMeal(1, 100);

        @SuppressWarnings("unchecked")
        Map<String, Object> nutrition = (Map<String, Object>) result.get("nutrition");
        @SuppressWarnings("unchecked")
        Map<String, Object> totals = (Map<String, Object>) nutrition.get("totals");
        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) nutrition.get("coverage");
        @SuppressWarnings("unchecked")
        Map<String, Object> calculation = (Map<String, Object>) nutrition.get("calculation");

        assertNull(totals.get("calorie"), "没有可用食物时总量必须是未知");
        assertEquals(1, coverage.get("items_unresolved"));
        assertEquals(Boolean.FALSE, coverage.get("complete"));
        assertTrue(((String) calculation.get("calc_version")).startsWith("nc-"));
    }

    // ========== 并发控制与批量上限（docs/221） ==========

    @Test
    @DisplayName("修改记录 - 版本号过期返回 DIET_MEAL_CHANGED，不写任何数据")
    void updateMeal_RejectsStaleRevision() {
        DietMeal meal = mealOf(100);
        meal.setRevision(2L);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        AddMealRequest request = updateRequest("午餐", 200);
        request.setExpectedRevision(1L);

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.updateMeal(1, 100, request));

        assertEquals(ErrorCode.DIET_MEAL_CHANGED, e.getErrorCode());
        assertEquals(409, e.getStatus().value());
        verify(dietItemRepository, never()).deleteAll(any());
        verify(dietItemRepository, never()).save(any(DietItem.class));
        verify(dietMealRepository, never()).casUpdateMeal(anyInt(), anyLong(), any(), any(), any());
    }

    @Test
    @DisplayName("修改记录 - 读到旧版本后被人抢先改：CAS 影响 0 行，返回 409 且不动明细")
    void updateMeal_RejectsCasMissWithoutWriting() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(
                createFood(10, "苹果", 52, 0.3, 0.2, 14)));
        when(dietMealRepository.casUpdateMeal(anyInt(), anyLong(), any(), any(), any())).thenReturn(0);

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.updateMeal(1, 100, updateRequest("午餐", 200)));

        assertEquals(ErrorCode.DIET_MEAL_CHANGED, e.getErrorCode());
        assertEquals(409, e.getStatus().value());
        verify(dietItemRepository, never()).deleteAll(any());
        verify(dietItemRepository, never()).save(any(DietItem.class));
    }

    @Test
    @DisplayName("修改记录 - 缺少版本号返回 DIET_MEAL_REVISION_REQUIRED")
    void updateMeal_RejectsMissingRevision() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        AddMealRequest request = updateRequest("午餐", 200);
        request.setExpectedRevision(null);

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.updateMeal(1, 100, request));

        assertEquals(ErrorCode.DIET_MEAL_REVISION_REQUIRED, e.getErrorCode());
        verify(dietMealRepository, never()).casUpdateMeal(anyInt(), anyLong(), any(), any(), any());
    }

    @Test
    @DisplayName("修改记录 - 超过 20 条明细整笔拒绝，不落库")
    void updateMeal_RejectsTooManyItems() {
        DietMeal meal = mealOf(100);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        AddMealRequest request = new AddMealRequest();
        request.setExpectedRevision(0L);
        request.setMealType("午餐");
        List<AddMealRequest.MealItem> items = new ArrayList<>();
        for (int i = 0; i < DietService.MAX_MEAL_ITEMS + 1; i++) {
            AddMealRequest.MealItem item = new AddMealRequest.MealItem();
            item.setFoodId(10);
            item.setEatWeight(BigDecimal.valueOf(100));
            items.add(item);
        }
        request.setItems(items);

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.updateMeal(1, 100, request));

        assertEquals(ErrorCode.DIET_ITEMS_LIMIT_EXCEEDED, e.getErrorCode());
        assertTrue(e.getReason().contains(String.valueOf(DietService.MAX_MEAL_ITEMS)));
        verify(dietItemRepository, never()).deleteAll(any());
        verify(dietItemRepository, never()).save(any(DietItem.class));
    }

    @Test
    @DisplayName("新增记录 - 超过 20 条明细整笔拒绝，不落库")
    void addMeal_RejectsTooManyItems() {
        AddMealRequest request = new AddMealRequest();
        request.setEatDate("2026-07-26");
        request.setMealType("午餐");
        List<AddMealRequest.MealItem> items = new ArrayList<>();
        for (int i = 0; i < DietService.MAX_MEAL_ITEMS + 1; i++) {
            AddMealRequest.MealItem item = new AddMealRequest.MealItem();
            item.setFoodId(10);
            item.setEatWeight(BigDecimal.valueOf(100));
            items.add(item);
        }
        request.setItems(items);

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.addMeal(1, request));

        assertEquals(ErrorCode.DIET_ITEMS_LIMIT_EXCEEDED, e.getErrorCode());
        verify(dietMealRepository, never()).save(any(DietMeal.class));
    }

    @Test
    @DisplayName("删除记录 - 版本号过期返回 DIET_MEAL_CHANGED，不删除")
    void deleteMeal_RejectsStaleRevision() {
        DietMeal meal = new DietMeal();
        meal.setMealId(100);
        meal.setUserId(1);
        meal.setRevision(3L);
        when(dietMealRepository.findById(100)).thenReturn(Optional.of(meal));

        BusinessException e = assertThrows(BusinessException.class,
                () -> dietService.deleteMeal(1, 100, 2L));

        assertEquals(ErrorCode.DIET_MEAL_CHANGED, e.getErrorCode());
        verify(dietItemRepository, never()).deleteAll(any());
        verify(dietMealRepository, never()).delete(any(DietMeal.class));
    }
}
