package com.health.util.nutrition;

import com.health.entity.Food;

import java.math.BigDecimal;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 食物营养字段的统一视图。
 *
 * <p>字段缺失（null）必须保持"缺失"，不能变成 0 —— 0 是一个有效数值，
 * 会把"没有数据"伪装成"该营养素为零"。汇总与覆盖率都依赖这一点。</p>
 */
public final class FoodNutrients {

    private FoodNutrients() {}

    /** 可加总的营养素字段（GI 不是可加总量，单独处理，不在此列）。 */
    public static final List<String> KEYS = Collections.unmodifiableList(Arrays.asList(
            "calorie", "protein", "fat", "carb", "dietFiber", "calcium", "dha", "folicAcid"));

    /** 展示单位。 */
    public static String unitOf(String key) {
        if ("calorie".equals(key)) return "kcal";
        if ("calcium".equals(key)) return "mg";
        if ("folicAcid".equals(key)) return "µg";
        if ("dha".equals(key)) return "mg";
        return "g";
    }

    /** 取出所有非 null 的字段值；null 字段直接不放进 map。 */
    public static Map<String, BigDecimal> of(Food food) {
        Map<String, BigDecimal> values = new LinkedHashMap<String, BigDecimal>();
        if (food == null) return values;
        put(values, "calorie", food.getCalorie());
        put(values, "protein", food.getProtein());
        put(values, "fat", food.getFat());
        put(values, "carb", food.getCarb());
        put(values, "dietFiber", food.getDietFiber());
        put(values, "calcium", food.getCalcium());
        put(values, "dha", food.getDha());
        put(values, "folicAcid", food.getFolicAcid());
        return values;
    }

    private static void put(Map<String, BigDecimal> values, String key, BigDecimal value) {
        if (value != null) values.put(key, value);
    }
}
