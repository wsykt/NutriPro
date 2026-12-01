package com.health.service;

import com.health.entity.Food;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ChartFoodRefs;
import com.health.util.ErrorCode;
import com.health.util.FoodBasisGate;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 食物口径门禁的<b>唯一执行点</b>（docs/350、docs/351）。
 *
 * <p>为什么要有这个类：{@link FoodBasisGate} 只回答"这条状态能不能用"，而
 * "取出候选/正文引用了哪些食物 → 逐个回查 → 不合格就 409" 这段流程原来只在
 * {@code ArticleCandidateService.publish()} 里有一份。docs/351 要求人工编辑
 * ({@code updateArticle}) 与回滚 ({@code rollback}) 也受同一道门禁约束 ——
 * 如果各自再写一遍循环，就会出现第二份、第三份判据（当天 349→350 的坑就是这样）。</p>
 *
 * <p>所以：状态判定留在 {@link FoodBasisGate}，拒因措辞差异由调用方用
 * {@code subject/action} 传进来，流程只此一份。</p>
 */
@Service
public class FoodSourceGuard {

    private final FoodRepository foods;

    public FoodSourceGuard(FoodRepository foods) {
        this.foods = foods;
    }

    /**
     * 逐个回查这些食物<b>当前</b>是否仍可用于数值图表，任一不合格即 409。
     *
     * @param subject 拒因主语，如「候选引用的食物」「正文图表（content）引用的食物」
     * @param action  拒因动作，如「不能发布」「不能保存」「不能回滚」
     */
    public void requireUsable(Collection<Integer> foodIds, String subject, String action) {
        if (foodIds == null || foodIds.isEmpty()) return;
        for (Integer foodId : foodIds) {
            if (foodId == null) continue;
            FoodBasisGate.Rejection rejection = rejectionOf(foodId);
            if (rejection == null) continue;
            throw new BusinessException(HttpStatus.CONFLICT, rejection.getErrorCode(),
                    subject + "：" + foodId + " " + rejection.getDetail() + "，" + action);
        }
    }

    /**
     * 正文（markdown）里图表引用的食物能否使用。
     *
     * <p>比 {@link #requireUsable} 多一层：正文里"声称来自食物数据集却给不出
     * food_ids"的图按 fail-closed 拒绝（{@link ErrorCode#FOOD_BASIS_UNVERIFIABLE}），
     * 不能因为解析不出来就当成"没有食物引用"放过去。</p>
     *
     * @param contentsByField 字段名 → 正文，如 content / contentShort / contentLong；
     *                        值为 null 或空白的字段会被跳过
     */
    public void requireContentsUsable(Map<String, String> contentsByField, String action) {
        if (contentsByField == null || contentsByField.isEmpty()) return;
        Set<Integer> foodIds = new LinkedHashSet<>();
        List<String> unverifiable = new ArrayList<>();
        List<String> fieldsWithFoods = new ArrayList<>();
        for (Map.Entry<String, String> entry : contentsByField.entrySet()) {
            String content = entry.getValue();
            if (content == null || content.trim().isEmpty()) continue;
            ChartFoodRefs.Scan scan = ChartFoodRefs.scan(content);
            if (!scan.getUnverifiable().isEmpty()) {
                for (String reason : scan.getUnverifiable()) {
                    unverifiable.add(entry.getKey() + " " + reason);
                }
            }
            if (!scan.getFoodIds().isEmpty()) {
                fieldsWithFoods.add(entry.getKey());
                foodIds.addAll(scan.getFoodIds());
            }
        }
        if (!unverifiable.isEmpty()) {
            throw new BusinessException(HttpStatus.CONFLICT, ErrorCode.FOOD_BASIS_UNVERIFIABLE,
                    "正文图表的食物引用无法核对（" + String.join("；", unverifiable) + "），" + action);
        }
        requireUsable(foodIds, "正文图表（" + String.join("、", fieldsWithFoods) + "）引用的食物", action);
    }

    /**
     * 不可用的食物清单（只读，不抛异常）：给"已发布文章待复核"列表用。
     * 与 {@link #requireUsable} 共用同一个 {@link FoodBasisGate#reject} 判据。
     */
    public List<Map<String, Object>> staleFoods(Collection<Integer> foodIds) {
        List<Map<String, Object>> stale = new ArrayList<>();
        if (foodIds == null || foodIds.isEmpty()) return stale;
        for (Integer foodId : foodIds) {
            FoodBasisGate.Rejection rejection = rejectionOf(foodId);
            if (rejection == null) continue;
            Food food = foodId == null ? null : foods.findById(foodId).orElse(null);
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("foodId", foodId);
            row.put("foodName", food == null ? null : food.getFoodName());
            row.put("basisReviewStatus", food == null ? null : food.getBasisReviewStatus());
            row.put("errorCode", rejection.getErrorCode());
            row.put("detail", rejection.getDetail());
            stale.add(row);
        }
        return stale;
    }

    /** 回查一条记录：记录没了报 recordMissing，否则交给 FoodBasisGate；null = 可用。 */
    private FoodBasisGate.Rejection rejectionOf(Integer foodId) {
        if (foodId == null) return null;
        Food food = foods.findById(foodId).orElse(null);
        return food == null
                ? FoodBasisGate.recordMissing()
                : FoodBasisGate.reject(food.getBasisReviewStatus());
    }
}
