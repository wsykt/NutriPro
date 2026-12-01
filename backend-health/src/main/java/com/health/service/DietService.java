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
import com.health.util.NutritionCalculator;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import com.health.util.nutrition.CalculationFingerprint;
import com.health.util.nutrition.NutritionAggregation;
import com.health.util.nutrition.NutritionAggregator;
import com.health.util.nutrition.NutritionInput;
import com.health.util.nutrition.NutritionSnapshot;
import com.health.vo.DietItemVO;
import com.health.vo.DietMealVO;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import lombok.extern.slf4j.Slf4j;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.*;
import java.util.stream.Collectors;

@Slf4j
@Service
public class DietService {

    /**
     * 单餐明细条数上限（docs/221）。
     *
     * <p>取值依据：一顿饭的食材种类现实中极少超过 20 种（docs/05 V-6 也以
     * 「一顿饭 20 种食材」为上限示例）；上限存在的目的不是限制正常使用，
     * 而是拦住 AI 解析异常/前端循环提交导致的超大批量，避免一次请求写入
     * 上千条明细。超限整笔拒绝，不做静默截断（截断会悄悄丢用户记录）。</p>
     */
    public static final int MAX_MEAL_ITEMS = 20;

    private final DietMealRepository dietMealRepository;
    private final DietItemRepository dietItemRepository;
    private final FoodRepository foodRepository;
    private final UserRepository userRepository;

    public DietService(DietMealRepository dietMealRepository, DietItemRepository dietItemRepository,
                       FoodRepository foodRepository, UserRepository userRepository) {
        this.dietMealRepository = dietMealRepository;
        this.dietItemRepository = dietItemRepository;
        this.foodRepository = foodRepository;
        this.userRepository = userRepository;
    }

    /**
     * 按日期倒序取某用户最近 maxDates 个不同的饮食日期（按日期去重，最多 maxDates 个）。
     * 供管理员「流程演示」取近两日饮食记录使用。
     */
    public List<String> getRecentDietDates(Integer userId, int maxDates) {
        List<DietMeal> meals = dietMealRepository.findByUserIdOrderByEatDateDesc(userId);
        LinkedHashSet<String> dates = new LinkedHashSet<>();
        if (meals != null) {
            for (DietMeal m : meals) {
                if (m.getEatDate() != null) {
                    dates.add(m.getEatDate());
                    if (dates.size() >= maxDates) break;
                }
            }
        }
        return new ArrayList<>(dates);
    }

    @Transactional
    public DietMeal addMeal(Integer userId, AddMealRequest request) {
        requireItemLimit(request == null ? null : request.getItems());
        DietMeal meal = new DietMeal();
        meal.setUserId(userId);
        meal.setEatDate(request.getEatDate());
        meal.setMealType(request.getMealType());
        meal.setRemark(request.getRemark());
        meal = dietMealRepository.save(meal);

        for (AddMealRequest.MealItem item : request.getItems()) {
            DietItem dietItem = new DietItem();
            dietItem.setMealId(meal.getMealId());
            dietItem.setFoodId(item.getFoodId());
            dietItem.setEatWeight(item.getEatWeight());
            dietItemRepository.save(dietItem);
        }

        return meal;
    }

    /**
     * 删除一餐（级联删除其下所有 diet_item）。只有归属用户本人或其监护人可以删除。
     *
     * <p>必须携带读取时得到的 {@code expectedRevision}（docs/221）：版本不一致
     * 说明这一餐已被其他客户端改过/删过，明确拒绝而不是静默删除别人的修改。
     * 删除走 {@code @Version} 的带版本 DELETE，读取后若被别人抢先修改，删除影响
     * 0 行并抛乐观锁异常，由调用方翻译成 409。</p>
     *
     * @return 被删除行删除前的版本号（即校验通过的那个值）；记录不存在/无权限返回 null
     */
    @Transactional
    public Long deleteMeal(Integer operateAs, Integer mealId, Long expectedRevision) {
        DietMeal meal = dietMealRepository.findById(mealId).orElse(null);
        if (meal == null || meal.getUserId() == null || !meal.getUserId().equals(operateAs)) {
            return null;
        }
        long currentRevision = requireRevisionMatches(meal, expectedRevision);
        List<DietItem> items = dietItemRepository.findByMealId(mealId);
        if (items != null && !items.isEmpty()) dietItemRepository.deleteAll(items);
        dietMealRepository.delete(meal);
        return currentRevision;
    }

    /**
     * 修改刚记录（或任意本人）的一餐：换食物、改份量、改餐次。
     *
     * <p>整餐替换式更新：先删旧明细再写新明细，和餐次字段更新在同一个事务里，
     * 任一步失败整体回滚，不会留下"旧明细删了、新明细没写成"的半条脏数据。
     * 份量/食物/日期在写库前全部校验，校验失败一个字节都不落库。</p>
     *
     * <p>日期口径：请求不带 eatDate 时沿用原日期（跨零点修改不会把昨晚的餐
     * 悄悄挪到今天）；带了则必须是合法日期且不能晚于服务器今天。</p>
     *
     * <p>并发口径（docs/221）：必须携带读取时得到的 {@code expectedRevision}。
     * 版本不一致说明这一餐在两个客户端之间已经被改过，抛出 409 而不是覆盖。</p>
     *
     * @return 更新后的餐次快照（含实算营养与新版本号）；餐次不存在或不属于该用户时返回 null
     */
    @Transactional
    public Map<String, Object> updateMeal(Integer operateAs, Integer mealId, AddMealRequest request) {
        DietMeal meal = dietMealRepository.findById(mealId).orElse(null);
        if (meal == null || meal.getUserId() == null || !meal.getUserId().equals(operateAs)) {
            return null;
        }
        long currentRevision = requireRevisionMatches(meal, request.getExpectedRevision());

        String mealType = request.getMealType() == null ? "" : request.getMealType().trim();
        if (mealType.isEmpty()) {
            // 只改份量/食物时不必强制带餐次，沿用原值而不是报错或清空
            mealType = meal.getMealType();
        }
        if (mealType == null || mealType.trim().isEmpty()) {
            throw new IllegalArgumentException("餐次不能为空");
        }
        if (mealType.length() > 20) {
            throw new IllegalArgumentException("餐次名称过长");
        }

        List<AddMealRequest.MealItem> items = request.getItems();
        if (items == null || items.isEmpty()) {
            throw new IllegalArgumentException("至少保留一个食物；要整餐撤销请使用删除");
        }
        requireItemLimit(items);
        Set<Integer> foodIds = new LinkedHashSet<>();
        for (AddMealRequest.MealItem item : items) {
            if (item == null || item.getFoodId() == null) {
                throw new IllegalArgumentException("食物不能为空");
            }
            if (item.getEatWeight() == null
                    || item.getEatWeight().compareTo(BigDecimal.ZERO) <= 0
                    || item.getEatWeight().compareTo(new BigDecimal("5000")) > 0) {
                throw new IllegalArgumentException("份量需在 1~5000 克之间");
            }
            foodIds.add(item.getFoodId());
        }
        List<Food> foods = foodRepository.findAllById(foodIds);
        Map<Integer, Food> foodMap = new HashMap<>();
        if (foods != null) {
            for (Food food : foods) {
                foodMap.put(food.getFoodId(), food);
            }
        }
        if (foodMap.size() < foodIds.size()) {
            throw new IllegalArgumentException("食物不存在或已下架，未保存任何修改");
        }
        // 只允许换成可用食物，避免把未审核/停用食物写进营养统计
        for (Food food : foodMap.values()) {
            if (food.getStatus() != null && !"approved".equalsIgnoreCase(food.getStatus())) {
                throw new IllegalArgumentException("包含未通过审核的食物，未保存任何修改");
            }
        }

        String eatDate = request.getEatDate() == null ? "" : request.getEatDate().trim();
        if (!eatDate.isEmpty()) {
            try {
                LocalDate parsed = LocalDate.parse(eatDate, DateTimeFormatter.ISO_LOCAL_DATE);
                if (parsed.isAfter(LocalDate.now())) {
                    throw new IllegalArgumentException("不能记录未来日期");
                }
            } catch (DateTimeParseException e) {
                throw new IllegalArgumentException("日期格式不正确");
            }
        } else {
            eatDate = meal.getEatDate();
        }

        // 未传备注时保留原备注，避免"只改份量"把备注清空
        String remark = request.getRemark() != null ? request.getRemark() : meal.getRemark();

        // 先做版本 CAS：字段更新与 revision+1 在同一条 UPDATE 里完成，影响 0 行说明
        // 读取之后已被别的客户端改过，直接 409，此时还没有删除/写入任何明细。
        int updated = dietMealRepository.casUpdateMeal(mealId, currentRevision, eatDate, mealType, remark);
        if (updated != 1) {
            throw new BusinessException(HttpStatus.CONFLICT,
                    ErrorCode.DIET_MEAL_CHANGED, "这一餐已被修改，请刷新后重试");
        }

        List<DietItem> oldItems = dietItemRepository.findByMealId(mealId);
        if (oldItems != null && !oldItems.isEmpty()) {
            dietItemRepository.deleteAll(oldItems);
        }

        List<DietItem> saved = new ArrayList<>();
        for (AddMealRequest.MealItem item : items) {
            DietItem dietItem = new DietItem();
            dietItem.setMealId(mealId);
            dietItem.setFoodId(item.getFoodId());
            dietItem.setEatWeight(item.getEatWeight());
            saved.add(dietItemRepository.save(dietItem));
        }

        log.info("饮食记录已修改: userId={} mealId={} mealType={} items={} revision={}->{}",
                operateAs, mealId, mealType, saved.size(), currentRevision, currentRevision + 1);

        // 用本次实际提交的值构造快照：revision 就是 CAS 成功后的库内值（old+1），
        // 不再依赖 Hibernate 提交阶段的内部自增，避免返回值与库内偏差。
        DietMeal committed = new DietMeal();
        committed.setMealId(mealId);
        committed.setUserId(operateAs);
        committed.setEatDate(eatDate);
        committed.setMealType(mealType);
        committed.setRemark(remark);
        committed.setRevision(currentRevision + 1);
        return mealSnapshot(committed, saved);
    }

    /** 单餐营养快照：与饮食分析/工具端点共用同一套聚合口径。 */
    public Map<String, Object> analyzeMeal(Integer operateAs, Integer mealId) {
        DietMeal meal = dietMealRepository.findById(mealId).orElse(null);
        if (meal == null || meal.getUserId() == null || !meal.getUserId().equals(operateAs)) {
            return null;
        }
        List<DietItem> items = dietItemRepository.findByMealId(mealId);
        return mealSnapshot(meal, items == null ? Collections.<DietItem>emptyList() : items);
    }

    /**
     * 用这次实际写入的明细重算，返回餐次 + 总量 + 覆盖率 + 计算版本。
     * 缺失食物/缺失营养素如实体现在 coverage/limitations 中，不补 0。
     */
    private Map<String, Object> mealSnapshot(DietMeal meal, List<DietItem> items) {
        Map<Integer, Food> foodMap = new HashMap<>();
        Set<Integer> foodIds = new HashSet<>();
        for (DietItem item : items) {
            if (item.getFoodId() != null) foodIds.add(item.getFoodId());
        }
        if (!foodIds.isEmpty()) {
            List<Food> foods = foodRepository.findAllById(foodIds);
            if (foods != null) {
                for (Food food : foods) {
                    foodMap.put(food.getFoodId(), food);
                }
            }
        }

        long revision = revisionOf(meal);
        SnapshotBuild built = buildSnapshot(meal.getEatDate(), items, foodMap,
                Collections.singletonMap(meal.getMealId(), revision));
        NutritionAggregation agg = built.aggregation;

        List<Map<String, Object>> itemList = new ArrayList<>();
        for (NutritionSnapshot.Entry entry : built.snapshot.getEntries()) {
            Map<String, Object> one = new LinkedHashMap<>();
            one.put("item_id", entry.getItemId());
            one.put("food_id", entry.getFoodId());
            one.put("food_name", entry.getFoodName());
            one.put("eat_weight_g", entry.getEatWeightG());
            one.put("status", entry.getStatus());
            itemList.add(one);
        }

        Map<String, Object> nutrition = new LinkedHashMap<>();
        nutrition.put("totals", agg.totalsMap());
        nutrition.put("coverage", agg.coverageMap());
        nutrition.put("calculation", agg.calculationMap());
        nutrition.put("assumptions", agg.assumptionCodes());

        Map<String, Object> snapshot = new LinkedHashMap<>();
        snapshot.put("meal_id", meal.getMealId());
        snapshot.put("eat_date", meal.getEatDate());
        snapshot.put("meal_type", meal.getMealType());
        snapshot.put("remark", meal.getRemark());
        snapshot.put("revision", revision);
        snapshot.put("snapshot_digest", built.snapshot.getRecordDigest());
        snapshot.put("items", itemList);
        snapshot.put("nutrition", nutrition);
        return snapshot;
    }

    /**
     * 某日完整营养快照（含逐项输入与记录摘要），供报告留存与历史复算。
     * 只读，不改变任何记录。
     */
    public NutritionSnapshot snapshotDay(Integer userId, String date) {
        DayData day = loadDay(userId, date);
        return buildSnapshot(date, day.allItems, day.foodMap, revisionsOf(day)).snapshot;
    }

    /** 共用一次解析/聚合，保证展示、报告与快照同源。 */
    private SnapshotBuild buildSnapshot(String date, List<DietItem> items, Map<Integer, Food> foodMap,
                                        Map<Integer, Long> revisions) {
        List<NutritionInput> inputs = new ArrayList<>();
        List<NutritionSnapshot.Entry> entries = new ArrayList<>();
        List<CalculationFingerprint.RecordRef> refs = new ArrayList<>();
        for (DietItem item : items) {
            Food food = foodMap.get(item.getFoodId());
            NutritionInput input = food == null
                    ? NutritionInput.missingFood(item.getFoodId(), null)
                    : NutritionInput.ofGrams(food, item.getEatWeight());
            inputs.add(input);

            NutritionAggregation.Item resolved = NutritionAggregator.resolveOne(input);
            Long revision = revisions.get(item.getMealId());
            entries.add(NutritionSnapshot.Entry.of(item.getItemId(), item.getMealId(), revision, food,
                    item.getEatWeight(), input.effectiveBasisMass(), input.basisAssumed(), resolved));
            refs.add(new CalculationFingerprint.RecordRef(item.getMealId(), revision,
                    item.getItemId(), item.getFoodId(), item.getEatWeight()));
        }
        NutritionAggregation agg = NutritionAggregator.aggregate(inputs);
        String recordDigest = CalculationFingerprint.recordDigest(agg.getFoodDataDigest(), refs);
        return new SnapshotBuild(agg, NutritionSnapshot.of(date, agg, recordDigest, entries));
    }

    private static Map<Integer, Long> revisionsOf(DayData day) {
        Map<Integer, Long> revisions = new HashMap<>();
        for (Map<String, Object> meal : day.mealMaps) {
            Object id = meal.get("mealId");
            if (!(id instanceof Number)) continue;
            Object revision = meal.get("revision");
            revisions.put(((Number) id).intValue(),
                    revision instanceof Number ? ((Number) revision).longValue() : 0L);
        }
        return revisions;
    }

    private static final class SnapshotBuild {
        private final NutritionAggregation aggregation;
        private final NutritionSnapshot snapshot;

        private SnapshotBuild(NutritionAggregation aggregation, NutritionSnapshot snapshot) {
            this.aggregation = aggregation;
            this.snapshot = snapshot;
        }
    }

    public List<Map<String, Object>> getMealsByDate(Integer userId, String date) {
        return loadDay(userId, date).mealMaps;
    }

    /** 当天餐次/明细/食物的唯一加载入口：展示与营养汇总共用，避免两套口径。 */
    private DayData loadDay(Integer userId, String date) {
        List<DietMeal> meals = dietMealRepository.findByUserIdAndEatDate(userId, date);
        List<Map<String, Object>> result = new ArrayList<>();
        if (meals == null || meals.isEmpty()) {
            return new DayData(result, Collections.emptyList(), Collections.emptyMap());
        }

        // 批量加载所有餐次的明细与食物（避免 N+1 查询）
        List<Integer> mealIds = new ArrayList<>();
        for (DietMeal meal : meals) {
            mealIds.add(meal.getMealId());
        }
        Map<Integer, List<DietItem>> itemsByMeal = new HashMap<>();
        List<DietItem> allItems = dietItemRepository.findByMealIdIn(mealIds);
        if (allItems == null) allItems = Collections.emptyList();
        for (DietItem item : allItems) {
            itemsByMeal.computeIfAbsent(item.getMealId(), k -> new ArrayList<>()).add(item);
        }
        Map<Integer, Food> foodMap = new HashMap<>();
        Set<Integer> foodIds = new HashSet<>();
        for (List<DietItem> list : itemsByMeal.values()) {
            for (DietItem item : list) {
                foodIds.add(item.getFoodId());
            }
        }
        if (!foodIds.isEmpty()) {
            for (Food food : foodRepository.findAllById(foodIds)) {
                foodMap.put(food.getFoodId(), food);
            }
        }

        for (DietMeal meal : meals) {
            Map<String, Object> mealData = new HashMap<>();
            mealData.put("mealId", meal.getMealId());
            mealData.put("eatDate", meal.getEatDate());
            mealData.put("mealType", meal.getMealType());
            mealData.put("remark", meal.getRemark());
            // 修改/删除时原样带回，后端据此判断这一餐是否已被别人改过（docs/221）
            mealData.put("revision", revisionOf(meal));

            List<DietItem> items = itemsByMeal.getOrDefault(meal.getMealId(), Collections.emptyList());
            List<Map<String, Object>> itemList = new ArrayList<>();

            for (DietItem item : items) {
                Food food = foodMap.get(item.getFoodId());
                if (food != null) {
                    Map<String, Object> itemData = new HashMap<>();
                    itemData.put("itemId", item.getItemId());
                    itemData.put("foodId", food.getFoodId());
                    itemData.put("foodName", food.getFoodName());
                    itemData.put("foodCategory", food.getFoodCategory());
                    itemData.put("eatWeight", item.getEatWeight());
                    itemData.put("calorie", food.getCalorie());
                    itemData.put("protein", food.getProtein());
                    itemData.put("fat", food.getFat());
                    itemData.put("carb", food.getCarb());
                    itemData.put("dietFiber", food.getDietFiber());
                    itemData.put("giValue", food.getGiValue());
                    itemData.put("calcium", food.getCalcium());
                    itemData.put("dha", food.getDha());
                    itemData.put("folicAcid", food.getFolicAcid());
                    itemList.add(itemData);
                }
            }
            mealData.put("items", itemList);
            result.add(mealData);
        }

        return new DayData(result, allItems, foodMap);
    }

    /** 版本号缺失按旧数据 0 处理（启动时已把历史行回填为 0）。 */
    private static long revisionOf(DietMeal meal) {
        return meal.getRevision() == null ? 0L : meal.getRevision();
    }

    /**
     * 校验修改/删除请求携带的版本号。
     *
     * @return 当前版本号；不一致抛 409 {@link ErrorCode#DIET_MEAL_CHANGED}
     */
    private static long requireRevisionMatches(DietMeal meal, Long expectedRevision) {
        return requireRevisionMatches(revisionOf(meal), expectedRevision);
    }

    /** 版本号校验（数值版）：缺失 400，不一致 409，返回当前版本。 */
    private static long requireRevisionMatches(long currentRevision, Long expectedRevision) {
        if (expectedRevision == null) {
            // 旧客户端不传版本号：拒绝，否则仍会静默覆盖别人的修改
            throw new BusinessException(HttpStatus.BAD_REQUEST,
                    ErrorCode.DIET_MEAL_REVISION_REQUIRED, "缺少记录版本号，请刷新后重试");
        }
        if (expectedRevision.longValue() != currentRevision) {
            throw new BusinessException(HttpStatus.CONFLICT,
                    ErrorCode.DIET_MEAL_CHANGED, "这一餐已被修改，请刷新后重试");
        }
        return currentRevision;
    }

    /** 明细条数上限校验：超限整笔拒绝（不截断），返回可区分错误码与上限值。 */
    public static void requireItemLimit(List<?> items) {
        requireItemLimit(items == null ? 0 : items.size());
    }

    public static void requireItemLimit(int count) {
        if (count > MAX_MEAL_ITEMS) {
            throw new BusinessException(HttpStatus.BAD_REQUEST,
                    ErrorCode.DIET_ITEMS_LIMIT_EXCEEDED,
                    "一次最多记录 " + MAX_MEAL_ITEMS + " 条食物，当前 " + count + " 条");
        }
    }

    /** 当天数据的加载结果（含未匹配到食物的明细，供覆盖率统计）。 */
    private static final class DayData {
        private final List<Map<String, Object>> mealMaps;
        private final List<DietItem> allItems;
        private final Map<Integer, Food> foodMap;

        private DayData(List<Map<String, Object>> mealMaps, List<DietItem> allItems, Map<Integer, Food> foodMap) {
            this.mealMaps = mealMaps;
            this.allItems = allItems;
            this.foodMap = foodMap;
        }
    }

    /**
     * 按日期查询餐次，返回 VO 列表（供前端直接使用）。
     */
    public List<DietMealVO> getMealsVO(Integer userId, String date) {
        List<DietMeal> meals = dietMealRepository.findByUserIdAndEatDate(userId, date);
        List<Food> allFoods = foodRepository.findAll();
        List<DietMealVO> result = new ArrayList<>();

        for (DietMeal meal : meals) {
            List<DietItem> items = dietItemRepository.findByMealId(meal.getMealId());
            List<Food> matchedFoods = new ArrayList<>();
            if (items != null) {
                for (DietItem item : items) {
                    Food food = allFoods.stream()
                            .filter(f -> f.getFoodId().equals(item.getFoodId()))
                            .findFirst().orElse(null);
                    matchedFoods.add(food);
                }
            }
            result.add(DietMealVO.fromEntity(meal, items, matchedFoods));
        }

        return result;
    }

    public Map<String, Object> analyzeDiet(Integer userId, String date) {
        User user = userRepository.findById(userId).orElseThrow(() -> new RuntimeException("用户不存在"));
        DayData day = loadDay(userId, date);
        List<Map<String, Object>> meals = day.mealMaps;

        // 统一走营养聚合：克重口径、缺失项、生熟状态与版本都在一处落地。
        SnapshotBuild built = buildSnapshot(date, day.allItems, day.foodMap, revisionsOf(day));
        NutritionAggregation agg = built.aggregation;

        BigDecimal totalCalorie = agg.total("calorie");
        BigDecimal totalProtein = agg.total("protein");
        BigDecimal totalFat = agg.total("fat");
        BigDecimal totalCarb = agg.total("carb");
        BigDecimal totalDietFiber = agg.total("dietFiber");
        BigDecimal totalCalcium = agg.total("calcium");
        BigDecimal totalDha = agg.total("dha");
        BigDecimal totalFolicAcid = agg.total("folicAcid");

        double bmr = NutritionCalculator.calculateBMR(user.getWeight(), user.getHeight(), user.getAge(), user.getGender());
        double intakeBmrRatio = totalCalorie.doubleValue() / bmr;

        Map<String, double[]> nutrientRecs = getNutrientRecommendations(user.getCrowdType());
        Map<String, Object> result = new HashMap<>();

        Map<String, Object> userMap = new HashMap<>();
        userMap.put("weight", user.getWeight());
        userMap.put("height", user.getHeight());
        userMap.put("age", user.getAge());
        userMap.put("gender", user.getGender());
        userMap.put("crowdType", user.getCrowdType());
        userMap.put("bmr", bmr);
        userMap.put("intakeBmrRatio", intakeBmrRatio);
        userMap.put("recommendCalorieMin", bmr * getActivityMultiplier(user.getCrowdType())[0]);
        userMap.put("recommendCalorieMax", bmr * getActivityMultiplier(user.getCrowdType())[1]);
        result.put("user", userMap);

        Map<String, Object> totalMap = agg.totalsMap();
        result.put("total", totalMap);

        double weight = user.getWeight() != null ? user.getWeight() : 65;
        Map<String, Object> recMap = new HashMap<>();
        recMap.put("proteinMin", (nutrientRecs.get("protein")[0] * weight));
        recMap.put("proteinMax", (nutrientRecs.get("protein")[1] * weight));
        recMap.put("proteinPerKg", nutrientRecs.get("protein"));
        recMap.put("fatMin", (nutrientRecs.get("fat")[0] * weight));
        recMap.put("fatMax", (nutrientRecs.get("fat")[1] * weight));
        recMap.put("fatPerKg", nutrientRecs.get("fat"));
        recMap.put("carbMin", (nutrientRecs.get("carb")[0] * weight));
        recMap.put("carbMax", (nutrientRecs.get("carb")[1] * weight));
        recMap.put("carbPerKg", nutrientRecs.get("carb"));

        Map<String, Object> microRecs = getMicroNutrientRecommendations(user.getCrowdType());
        recMap.putAll(microRecs);
        result.put("recommendations", recMap);

        Map<String, Object> statusMap = new HashMap<>();
        statusMap.put("protein", nutrientStatus(agg, "protein", totalProtein.doubleValue(), nutrientRecs.get("protein")[0] * weight, nutrientRecs.get("protein")[1] * weight));
        statusMap.put("fat", nutrientStatus(agg, "fat", totalFat.doubleValue(), nutrientRecs.get("fat")[0] * weight, nutrientRecs.get("fat")[1] * weight));
        statusMap.put("carb", nutrientStatus(agg, "carb", totalCarb.doubleValue(), nutrientRecs.get("carb")[0] * weight, nutrientRecs.get("carb")[1] * weight));
        statusMap.put("calcium", nutrientStatus(agg, "calcium", totalCalcium.doubleValue(), ((Number) microRecs.get("calciumMin")).doubleValue(), ((Number) microRecs.get("calciumMax")).doubleValue()));
        statusMap.put("folicAcid", nutrientStatus(agg, "folicAcid", totalFolicAcid.doubleValue(), ((Number) microRecs.get("folicAcidMin")).doubleValue(), ((Number) microRecs.get("folicAcidMax")).doubleValue()));
        statusMap.put("dietFiber", nutrientStatus(agg, "dietFiber", totalDietFiber.doubleValue(), ((Number) microRecs.get("dietFiberMin")).doubleValue(), ((Number) microRecs.get("dietFiberMax")).doubleValue()));
        statusMap.put("dha", nutrientStatus(agg, "dha", totalDha.doubleValue(), ((Number) microRecs.get("dhaMin")).doubleValue(), ((Number) microRecs.get("dhaMax")).doubleValue()));
        result.put("status", statusMap);

        Map<String, String> warningsMap = new HashMap<>();
        addWarnings(warningsMap, "protein", statusMap.get("protein").toString(), totalProtein.doubleValue());
        addWarnings(warningsMap, "fat", statusMap.get("fat").toString(), totalFat.doubleValue());
        addWarnings(warningsMap, "carb", statusMap.get("carb").toString(), totalCarb.doubleValue());
        addWarnings(warningsMap, "calcium", statusMap.get("calcium").toString(), totalCalcium.doubleValue());
        addWarnings(warningsMap, "folicAcid", statusMap.get("folicAcid").toString(), totalFolicAcid.doubleValue());
        addWarnings(warningsMap, "dietFiber", statusMap.get("dietFiber").toString(), totalDietFiber.doubleValue());
        addWarnings(warningsMap, "dha", statusMap.get("dha").toString(), totalDha.doubleValue());

        // 覆盖率不完整时，明确说明"已知小计不是完整摄入量"，覆盖掉通用的摄入不足提示。
        Map<String, Object> statusBasis = new LinkedHashMap<>();
        for (String key : new String[]{"protein", "fat", "carb", "calcium", "folicAcid", "dietFiber", "dha"}) {
            String basis = statusBasis(agg, key);
            statusBasis.put(key, basis);
            if (!"complete".equals(basis) && !"no_records".equals(basis)) {
                warningsMap.put(key, dataGapWarning(key, basis, agg));
            }
        }
        result.put("warnings", warningsMap);

        Map<String, Object> judgement = new LinkedHashMap<>();
        judgement.put("complete", agg.isComplete());
        judgement.put("status_basis", statusBasis);
        judgement.put("limitations", agg.limitations());
        judgement.put("rule", "partial_totals_not_used_for_deficiency");
        result.put("intake_judgement", judgement);

        result.put("coverage", agg.coverageMap());
        result.put("calculation", agg.calculationMap());
        result.put("snapshot_version", NutritionSnapshot.SNAPSHOT_VERSION);
        result.put("snapshot_digest", built.snapshot.getRecordDigest());

        result.put("meals", meals);

        String coverageState = agg.getItemsTotal() == 0 ? "no_records"
                : (agg.isComplete() ? "complete" : "partial");
        log.info("饮食分析完成, userId={}, totalCalorie={}, coverageState={}",
                userId, totalCalorie, coverageState);
        return result;
    }

    /** 有数据才做达标判断；整项缺失时返回 unknown，而不是按 0 判成"不足"。 */
    private String nutrientStatus(NutritionAggregation agg, String key, double intake, double min, double max) {
        if (agg.getItemsTotal() == 0 || !agg.hasKnown(key)) return "unknown";
        return checkStatus(intake, min, max);
    }

    /** 判断所依据的数据完整度：complete / partial / no_data / no_records。 */
    private String statusBasis(NutritionAggregation agg, String key) {
        if (agg.getItemsTotal() == 0) return "no_records";
        if (!agg.hasKnown(key)) return "no_data";
        if (!agg.isNutrientComplete(key)) return "partial";
        return "complete";
    }

    /** 数据缺口提示：不掩盖不确定性，也不把已知小计说成完整摄入量。 */
    private String dataGapWarning(String key, String basis, NutritionAggregation agg) {
        if ("no_data".equals(basis)) {
            return "本日没有可用的" + nutrientLabel(key) + "数据，不作摄入判断";
        }
        int missing = agg.coverageOf(key) == null ? 0 : agg.coverageOf(key).getMissing();
        return "本日数据不完整（" + missing + " 项缺" + nutrientLabel(key)
                + "），已知小计 " + agg.total(key).setScale(1, BigDecimal.ROUND_HALF_UP)
                + " 仅供参考，不作摄入不足判断";
    }

    private String nutrientLabel(String key) {
        switch (key) {
            case "protein": return "蛋白质";
            case "fat": return "脂肪";
            case "carb": return "碳水";
            case "calcium": return "钙";
            case "folicAcid": return "叶酸";
            case "dietFiber": return "膳食纤维";
            case "dha": return "DHA";
            default: return key;
        }
    }

    private double[] getActivityMultiplier(String crowdType) {
        switch (crowdType) {
            case "健身": return new double[]{1.6, 1.8};
            case "青少年": return new double[]{1.5, 1.7};
            case "孕妇": return new double[]{1.3, 1.5};
            case "老年": return new double[]{1.2, 1.4};
            case "糖尿病": return new double[]{1.2, 1.4};
            default: return new double[]{1.2, 1.5};
        }
    }

    private Map<String, double[]> getNutrientRecommendations(String crowdType) {
        Map<String, double[]> recs = new HashMap<>();
        switch (crowdType) {
            case "健身":
                recs.put("protein", new double[]{1.6, 2.2});
                recs.put("fat", new double[]{0.8, 1.0});
                recs.put("carb", new double[]{3.5, 5.0});
                break;
            case "青少年":
                recs.put("protein", new double[]{1.2, 1.5});
                recs.put("fat", new double[]{0.9, 1.1});
                recs.put("carb", new double[]{4.0, 5.0});
                break;
            case "老年":
                recs.put("protein", new double[]{1.2, 1.4});
                recs.put("fat", new double[]{0.7, 0.9});
                recs.put("carb", new double[]{2.0, 3.0});
                break;
            case "孕妇":
                recs.put("protein", new double[]{1.3, 1.6});
                recs.put("fat", new double[]{0.9, 1.1});
                recs.put("carb", new double[]{3.0, 4.0});
                break;
            case "糖尿病":
                recs.put("protein", new double[]{1.1, 1.3});
                recs.put("fat", new double[]{0.7, 0.9});
                recs.put("carb", new double[]{1.5, 2.5});
                break;
            default:
                recs.put("protein", new double[]{1.0, 1.2});
                recs.put("fat", new double[]{0.8, 1.0});
                recs.put("carb", new double[]{3.0, 4.0});
        }
        return recs;
    }

    private Map<String, Object> getMicroNutrientRecommendations(String crowdType) {
        Map<String, Object> recs = new HashMap<>();
        switch (crowdType) {
            case "孕妇":
                recs.put("calciumMin", 1000); recs.put("calciumMax", 1500);
                recs.put("folicAcidMin", 400); recs.put("folicAcidMax", 800);
                recs.put("dietFiberMin", 25); recs.put("dietFiberMax", 35);
                recs.put("dhaMin", 200); recs.put("dhaMax", 600);
                break;
            case "青少年":
                recs.put("calciumMin", 1000); recs.put("calciumMax", 1500);
                recs.put("folicAcidMin", 200); recs.put("folicAcidMax", 400);
                recs.put("dietFiberMin", 20); recs.put("dietFiberMax", 30);
                recs.put("dhaMin", 200); recs.put("dhaMax", 400);
                break;
            case "老年":
                recs.put("calciumMin", 1000); recs.put("calciumMax", 1500);
                recs.put("folicAcidMin", 200); recs.put("folicAcidMax", 400);
                recs.put("dietFiberMin", 25); recs.put("dietFiberMax", 35);
                recs.put("dhaMin", 200); recs.put("dhaMax", 400);
                break;
            case "糖尿病":
                recs.put("calciumMin", 800); recs.put("calciumMax", 1200);
                recs.put("folicAcidMin", 200); recs.put("folicAcidMax", 400);
                recs.put("dietFiberMin", 25); recs.put("dietFiberMax", 40);
                recs.put("dhaMin", 200); recs.put("dhaMax", 400);
                break;
            case "健身":
                recs.put("calciumMin", 800); recs.put("calciumMax", 1200);
                recs.put("folicAcidMin", 200); recs.put("folicAcidMax", 400);
                recs.put("dietFiberMin", 25); recs.put("dietFiberMax", 35);
                recs.put("dhaMin", 200); recs.put("dhaMax", 500);
                break;
            default:
                recs.put("calciumMin", 800); recs.put("calciumMax", 1200);
                recs.put("folicAcidMin", 200); recs.put("folicAcidMax", 400);
                recs.put("dietFiberMin", 20); recs.put("dietFiberMax", 35);
                recs.put("dhaMin", 100); recs.put("dhaMax", 300);
        }
        return recs;
    }

    private String checkStatus(double intake, double min, double max) {
        if (intake < min * 0.8) return "low";
        if (intake > max * 1.2) return "high";
        return "normal";
    }

    private void addWarnings(Map<String, String> warnings, String nutrient, String status, double intake) {
        String warning = "";
        switch (nutrient) {
            case "protein":
                if ("low".equals(status)) warning = "蛋白质摄入不足：肌肉流失、免疫力下降、运动恢复差";
                else if ("high".equals(status)) warning = "蛋白质摄入超标：加重肾脏负担、诱发痛风、热量过剩";
                break;
            case "fat":
                if ("low".equals(status)) warning = "脂肪摄入不足：脂溶性维生素吸收受阻、激素合成原料缺失";
                else if ("high".equals(status)) warning = "脂肪摄入超标：热量爆炸、高血脂、心血管负担增加";
                break;
            case "carb":
                if ("low".equals(status)) warning = "碳水摄入不足：大脑供能不足、头晕、运动无力、肌肉分解";
                else if ("high".equals(status)) warning = "碳水摄入超标：血糖波动、胰岛素抵抗、内脏脂肪堆积";
                break;
            case "calcium":
                if ("low".equals(status)) warning = "钙摄入不足：骨骼发育差、骨质疏松、腰酸背痛、抽筋";
                else if ("high".equals(status)) warning = "钙摄入超标：肾结石、血管钙化、影响铁锌吸收";
                break;
            case "folicAcid":
                if ("low".equals(status)) warning = "叶酸摄入不足：巨幼细胞贫血、口腔溃疡频发、脱发";
                else if ("high".equals(status)) warning = "叶酸摄入超标：掩盖B12缺乏、恶心腹胀、影响锌吸收";
                break;
            case "dietFiber":
                if ("low".equals(status)) warning = "膳食纤维不足：便秘、餐后血糖飙升、饱腹感弱";
                else if ("high".equals(status)) warning = "膳食纤维超标：腹胀排气多、矿物质吸收受阻";
                break;
            case "dha":
                if ("low".equals(status)) warning = "DHA摄入不足：记忆力下降、视力模糊、情绪调节变差";
                else if ("high".equals(status)) warning = "DHA摄入超标：出血风险上升、肠胃不适、恶心";
                break;
        }
        warnings.put(nutrient, warning);
    }
}