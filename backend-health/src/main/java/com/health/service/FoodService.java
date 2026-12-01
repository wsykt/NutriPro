package com.health.service;

import com.health.dto.FoodDTO;
import com.health.entity.Food;
import com.health.repository.FoodRepository;
import org.springframework.cache.annotation.CacheEvict;
import org.springframework.cache.annotation.Cacheable;
import org.springframework.cache.annotation.Caching;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.HashMap;
import java.util.Set;
import java.util.LinkedHashMap;
import java.util.Comparator;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Sort;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import java.util.stream.Collectors;

import lombok.extern.slf4j.Slf4j;

@Slf4j
@Service
public class FoodService {

    private final FoodRepository foodRepository;
    private final FoodBasisReviewService basisReviewService;

    public FoodService(FoodRepository foodRepository, FoodBasisReviewService basisReviewService) {
        this.foodRepository = foodRepository;
        this.basisReviewService = basisReviewService;
    }

    public Map<String, Object> browseCatalog(String keyword, String category, int page, int size) {
        keyword = keyword == null ? "" : keyword.trim();
        category = category == null ? "" : category.trim();
        if (page < 0 || size < 1 || size > 100 || keyword.length() > 80 || category.length() > 80)
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "分页或筛选参数超出范围");
        Page<Food> result = foodRepository.browseApproved(keyword, category,
                PageRequest.of(page, size, Sort.by(Sort.Order.desc("priority"), Sort.Order.asc("foodId"))));
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("items", result.getContent().stream().map(this::toDTO).collect(Collectors.toList()));
        response.put("page", page); response.put("size", size);
        response.put("total", result.getTotalElements()); response.put("totalPages", result.getTotalPages());
        response.put("categories", foodRepository.approvedCategories());
        response.put("basis", "每100克可食部");
        return response;
    }

    public Map<String, Object> catalogDetail(Integer foodId) {
        Food food = foodRepository.findById(foodId).orElse(null);
        if (food == null || !"approved".equals(food.getStatus()))
            throw new ResponseStatusException(HttpStatus.NOT_FOUND, "食材不存在或尚未公开");
        List<Food> category = foodRepository.findByCategory(food.getFoodCategory());
        List<BigDecimal> calories = category.stream().map(Food::getCalorie)
                .filter(value -> value != null && value.signum() >= 0).sorted().collect(Collectors.toList());
        Map<String, Object> stats = new LinkedHashMap<>();
        stats.put("totalCount", category.size()); stats.put("validCalorieCount", calories.size());
        BigDecimal current = food.getCalorie();
        stats.put("rank", current == null || current.signum() < 0 ? null :
                calories.stream().filter(value -> value.compareTo(current) > 0).count() + 1);
        stats.put("min", calories.isEmpty() ? null : calories.get(0));
        stats.put("max", calories.isEmpty() ? null : calories.get(calories.size() - 1));
        BigDecimal median = null;
        if (!calories.isEmpty()) {
            int mid = calories.size() / 2;
            median = calories.size() % 2 == 1 ? calories.get(mid)
                    : calories.get(mid - 1).add(calories.get(mid)).divide(new BigDecimal("2"));
        }
        stats.put("median", median);
        stats.put("average", calories.isEmpty() ? null : calories.stream().reduce(BigDecimal.ZERO, BigDecimal::add)
                .divide(BigDecimal.valueOf(calories.size()), 2, java.math.RoundingMode.HALF_UP));
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("food", toDTO(food)); response.put("categoryStats", stats);
        response.put("neighbors", category.stream().filter(item -> !item.getFoodId().equals(foodId))
                .limit(6).map(this::toDTO).collect(Collectors.toList()));
        response.put("basis", "每100克可食部");
        response.put("sourceLabel", "食物成分数据库；原始来源记录待补齐");
        return response;
    }

    @Cacheable(cacheNames = "foodSearch", key = "#keyword")
    public List<FoodDTO> searchFoods(String keyword) {
        log.info("开始搜索食物, keyword={}", keyword);
        List<Food> foods;
        if (keyword == null || keyword.trim().isEmpty()) {
            foods = foodRepository.findAllApproved();
        } else {
            foods = foodRepository.searchByName(keyword);
        }
        return foods.stream().map(this::toDTO).collect(Collectors.toList());
    }

    @Cacheable(cacheNames = "foodCategory", key = "#category")
    public List<FoodDTO> getFoodsByCategory(String category) {
        List<Food> foods = foodRepository.findByCategory(category);
        return foods.stream().map(this::toDTO).collect(Collectors.toList());
    }

    @Cacheable(cacheNames = "foodAllApproved")
    public List<FoodDTO> getAllApprovedFoods() {
        List<Food> foods = foodRepository.findAllApproved();
        return foods.stream().map(this::toDTO).collect(Collectors.toList());
    }

    @Cacheable(cacheNames = "foodById", key = "#foodId")
    public FoodDTO getFoodById(Integer foodId) {
        Food food = foodRepository.findById(foodId).orElse(null);
        return food != null ? toDTO(food) : null;
    }

    @Caching(evict = {
            @CacheEvict(cacheNames = "foodSearch", allEntries = true),
            @CacheEvict(cacheNames = "foodCategory", allEntries = true),
            @CacheEvict(cacheNames = "foodAllApproved", allEntries = true),
            @CacheEvict(cacheNames = "foodById", allEntries = true)
    })
    public Food addFood(Food food) {
        food.setStatus("pending");
        return foodRepository.save(food);
    }

    @Caching(evict = {
            @CacheEvict(cacheNames = "foodSearch", allEntries = true),
            @CacheEvict(cacheNames = "foodCategory", allEntries = true),
            @CacheEvict(cacheNames = "foodAllApproved", allEntries = true),
            @CacheEvict(cacheNames = "foodById", allEntries = true)
    })
    public Food approveFood(Integer foodId) {
        Food food = foodRepository.findById(foodId).orElseThrow(() -> new RuntimeException("食物不存在"));
        food.setStatus("approved");
        return foodRepository.save(food);
    }

    @Caching(evict = {
            @CacheEvict(cacheNames = "foodSearch", allEntries = true),
            @CacheEvict(cacheNames = "foodCategory", allEntries = true),
            @CacheEvict(cacheNames = "foodAllApproved", allEntries = true),
            @CacheEvict(cacheNames = "foodById", allEntries = true)
    })
    public Food rejectFood(Integer foodId) {
        Food food = foodRepository.findById(foodId).orElseThrow(() -> new RuntimeException("食物不存在"));
        food.setStatus("rejected");
        return foodRepository.save(food);
    }

    public List<FoodDTO> getPendingFoods() {
        List<Food> foods = foodRepository.findByStatus("pending");
        return foods.stream().map(this::toDTO).collect(Collectors.toList());
    }

    public List<Food> getAllFoods() {
        return foodRepository.findAll();
    }

    public Food updateFood(Integer foodId, Food updated) {
        return updateFood(foodId, updated, null, null);
    }

    /**
     * 通用食物编辑（docs/354 A、docs/355）。
     *
     * <p>这里<b>刻意不复制</b> {@code basisReviewStatus}：审批状态只能走
     * {@link FoodBasisReviewService}，"改分类"不能顺手把记录标成已确认。</p>
     *
     * <p>但来源或关键数值被改动时，既有确认必须失效：否则一条被确认过的记录
     * 可以在改完数字后继续以 confirmed 身份进数值图表，审核就名存实亡。
     * 失效与审计由 {@link FoodBasisReviewService#invalidateIfConfirmed} 在同一事务里完成。</p>
     */
    @Transactional
    @Caching(evict = {
            @CacheEvict(cacheNames = "foodSearch", allEntries = true),
            @CacheEvict(cacheNames = "foodCategory", allEntries = true),
            @CacheEvict(cacheNames = "foodAllApproved", allEntries = true),
            @CacheEvict(cacheNames = "foodById", allEntries = true)
    })
    public Food updateFood(Integer foodId, Food updated, Integer operatorId, String operatorName) {
        Food food = foodRepository.findById(foodId).orElseThrow(() -> new RuntimeException("食物不存在"));
        List<String> changed = new ArrayList<>();
        if (updated.getFoodName() != null) food.setFoodName(updated.getFoodName());
        if (updated.getFoodCategory() != null) food.setFoodCategory(updated.getFoodCategory());
        if (changedNumeric(food.getCalorie(), updated.getCalorie())) changed.add("calorie");
        if (updated.getCalorie() != null) food.setCalorie(updated.getCalorie());
        if (changedNumeric(food.getProtein(), updated.getProtein())) changed.add("protein");
        if (updated.getProtein() != null) food.setProtein(updated.getProtein());
        if (changedNumeric(food.getFat(), updated.getFat())) changed.add("fat");
        if (updated.getFat() != null) food.setFat(updated.getFat());
        if (changedNumeric(food.getCarb(), updated.getCarb())) changed.add("carb");
        if (updated.getCarb() != null) food.setCarb(updated.getCarb());
        if (changedNumeric(food.getDietFiber(), updated.getDietFiber())) changed.add("dietFiber");
        if (updated.getDietFiber() != null) food.setDietFiber(updated.getDietFiber());
        if (changedNumeric(food.getGiValue(), updated.getGiValue())) changed.add("giValue");
        if (updated.getGiValue() != null) food.setGiValue(updated.getGiValue());
        if (changedNumeric(food.getCalcium(), updated.getCalcium())) changed.add("calcium");
        if (updated.getCalcium() != null) food.setCalcium(updated.getCalcium());
        if (changedNumeric(food.getDha(), updated.getDha())) changed.add("dha");
        if (updated.getDha() != null) food.setDha(updated.getDha());
        if (changedNumeric(food.getFolicAcid(), updated.getFolicAcid())) changed.add("folicAcid");
        if (updated.getFolicAcid() != null) food.setFolicAcid(updated.getFolicAcid());
        // 来源版本属于"事实"而不是"审批状态"，编辑路径可以改；
        // 但改了就说明此前的确认基于另一版来源，必须失效重审。
        String newSource = updated.getSourceVersion();
        if (newSource != null && !newSource.trim().equals(trimToNull(food.getSourceVersion()))) {
            changed.add("sourceVersion");
            food.setSourceVersion(newSource);
        }
        if (updated.getStatus() != null) food.setStatus(updated.getStatus());
        foodRepository.save(food);
        if (!changed.isEmpty() && basisReviewService.invalidateIfConfirmed(food, changed, operatorId, operatorName)) {
            // 失效后 DB 已是 pending；返回对象同步一下，避免响应里还写着 confirmed。
            food.setBasisReviewStatus("pending");
        }
        return food;
    }

    private static boolean changedNumeric(BigDecimal current, BigDecimal incoming) {
        return incoming != null && (current == null || current.compareTo(incoming) != 0);
    }

    private static String trimToNull(String value) {
        if (value == null) return null;
        String trimmed = value.trim();
        return trimmed.isEmpty() ? null : trimmed;
    }

    @Caching(evict = {
            @CacheEvict(cacheNames = "foodSearch", allEntries = true),
            @CacheEvict(cacheNames = "foodCategory", allEntries = true),
            @CacheEvict(cacheNames = "foodAllApproved", allEntries = true),
            @CacheEvict(cacheNames = "foodById", allEntries = true)
    })
    public void deleteFood(Integer foodId) {
        if (!foodRepository.existsById(foodId)) throw new RuntimeException("食物不存在");
        foodRepository.deleteById(foodId);
    }

    private FoodDTO toDTO(Food food) {
        FoodDTO dto = new FoodDTO();
        dto.setFoodId(food.getFoodId());
        dto.setFoodName(food.getFoodName());
        dto.setFoodCategory(food.getFoodCategory());
        dto.setCalorie(food.getCalorie());
        dto.setProtein(food.getProtein());
        dto.setFat(food.getFat());
        dto.setCarb(food.getCarb());
        dto.setDietFiber(food.getDietFiber());
        dto.setGiValue(food.getGiValue());
        dto.setCalcium(food.getCalcium());
        dto.setDha(food.getDha());
        dto.setFolicAcid(food.getFolicAcid());
        dto.setShowGi(food.getShowGi());
        dto.setShowDha(food.getShowDha());
        dto.setShowFolicAcid(food.getShowFolicAcid());
        // 口径审核状态（docs/340）：原样透传，null 不兜底成 pending/confirmed ——
        // "为空"和"未批"是两种状态，AI 侧要能用不同错误码分开报。
        dto.setBasisReviewStatus(food.getBasisReviewStatus());
        return dto;
    }

    /**
     * 批量根据食材名称从数据库查找匹配的食材。
     *
     * <p><b>2026-10-18 收敛 N+1</b>：原实现对每个名字先查精确、再查模糊，
     * N 个食材最多 2N 次查询（一顿饭 20 种食材 = 40 次往返）。
     * 现改为：① 名字去重；② 精确匹配一次 IN 查询全部取回；③ 只对精确未命中的
     * 名字逐条模糊搜索（LIKE 无法批量，这部分不可避免）。
     * 语义保持不变：同名多条取优先级最高者；精确优先于模糊。</p>
     */
    public Map<String, FoodDTO> batchLookup(List<String> ingredientNames) {
        Map<String, FoodDTO> result = new HashMap<>();
        if (ingredientNames == null || ingredientNames.isEmpty()) {
            return result;
        }

        // ① 归一 + 去重，保持首次出现顺序（与原逐条实现的结果一致）
        Set<String> names = new LinkedHashSet<>();
        for (String name : ingredientNames) {
            if (name == null) continue;
            String trimmed = name.trim();
            if (!trimmed.isEmpty()) names.add(trimmed);
        }
        if (names.isEmpty()) {
            return result;
        }

        // ② 精确匹配：一次查询搞定（原 N 次）
        List<Food> exactHits = foodRepository.findByFoodNameIn(names);
        Map<String, Food> exactByName = new HashMap<>();
        for (Food food : exactHits) {
            // 同名可能有多条（不同形态/来源），结果已按 priority DESC 排序，取首条
            if (!exactByName.containsKey(food.getFoodName())) {
                exactByName.put(food.getFoodName(), food);
            }
        }
        for (String name : names) {
            Food hit = exactByName.get(name);
            if (hit != null) {
                result.put(name, toDTO(hit));
            }
        }

        // ③ 仅对精确未命中的名字做模糊搜索
        for (String name : names) {
            if (result.containsKey(name)) continue;
            List<Food> foods = foodRepository.searchByName(name);
            if (!foods.isEmpty()) {
                result.put(name, toDTO(foods.get(0)));
            }
        }
        return result;
    }
}
