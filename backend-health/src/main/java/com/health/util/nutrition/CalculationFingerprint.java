package com.health.util.nutrition;

import com.health.entity.Food;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * 计算版本指纹：规则版本 + 食材数据批次摘要。
 *
 * <p>解决的是"同一个数在不同时间算出来可能不一样，却查不出是哪一版算法算的"。
 * 指纹由三部分决定：换算规则版本、单位/状态策略版本、参与计算的食材行内容摘要。
 * 三者任一变化，指纹就变化，旧结果不会和新结果被当成同一口径比较。</p>
 */
public final class CalculationFingerprint {

    private CalculationFingerprint() {}

    /** 对参与本次计算的食物行做内容摘要（按 foodId 排序，结果稳定可复算）。 */
    public static String foodDataDigest(Collection<Food> foods) {
        StringBuilder sb = new StringBuilder();
        if (foods != null) {
            Map<Integer, Food> sorted = new TreeMap<Integer, Food>();
            for (Food f : foods) {
                if (f != null && f.getFoodId() != null) sorted.put(f.getFoodId(), f);
            }
            for (Food f : sorted.values()) {
                sb.append(f.getFoodId()).append('|')
                        .append(nullSafe(f.getFoodName())).append('|')
                        .append(nullSafe(f.getFoodState())).append('|')
                        .append(f.getBasisMassG() == null ? "" : f.getBasisMassG().stripTrailingZeros().toPlainString()).append('|')
                        .append(nullSafe(f.getSourceVersion())).append('|')
                        .append(num(f.getCalorie())).append('|')
                        .append(num(f.getProtein())).append('|')
                        .append(num(f.getFat())).append('|')
                        .append(num(f.getCarb())).append('|')
                        .append(num(f.getDietFiber())).append('|')
                        .append(num(f.getCalcium())).append('|')
                        .append(num(f.getDha())).append('|')
                        .append(num(f.getFolicAcid())).append('\n');
            }
        }
        return "sha256:" + sha256(sb.toString());
    }

    /**
     * 记录摘要：食材数据批次 + 每条饮食记录（餐次、记录 revision、条目、食物、克重）。
     *
     * <p>与 calc_version 分工不同：calc_version 只回答"用的哪版规则和数据"，
     * 记录摘要回答"这份快照对应哪一版记录"。加菜、改份量、删菜、并发写入
     * 导致 revision 变化时，记录摘要必须变化。</p>
     */
    public static String recordDigest(String foodDataDigest, List<RecordRef> refs) {
        List<RecordRef> sorted = new ArrayList<RecordRef>();
        if (refs != null) sorted.addAll(refs);
        Collections.sort(sorted, new Comparator<RecordRef>() {
            @Override
            public int compare(RecordRef a, RecordRef b) {
                int c = compareInt(a.getMealId(), b.getMealId());
                if (c != 0) return c;
                c = compareInt(a.getItemId(), b.getItemId());
                if (c != 0) return c;
                return compareInt(a.getFoodId(), b.getFoodId());
            }
        });
        StringBuilder sb = new StringBuilder();
        sb.append("food=").append(nullSafe(foodDataDigest)).append('\n');
        for (RecordRef r : sorted) {
            sb.append(r.getMealId() == null ? "" : r.getMealId()).append('|')
                    .append(r.getMealRevision() == null ? "" : r.getMealRevision()).append('|')
                    .append(r.getItemId() == null ? "" : r.getItemId()).append('|')
                    .append(r.getFoodId() == null ? "" : r.getFoodId()).append('|')
                    .append(num(r.getEatWeightG())).append('\n');
        }
        return "sha256:" + sha256(sb.toString());
    }

    /** 一条饮食记录在快照中的不可变引用。 */
    public static final class RecordRef {
        private final Integer mealId;
        private final Long mealRevision;
        private final Integer itemId;
        private final Integer foodId;
        private final BigDecimal eatWeightG;

        public RecordRef(Integer mealId, Long mealRevision, Integer itemId, Integer foodId, BigDecimal eatWeightG) {
            this.mealId = mealId;
            this.mealRevision = mealRevision;
            this.itemId = itemId;
            this.foodId = foodId;
            this.eatWeightG = eatWeightG;
        }

        public Integer getMealId() { return mealId; }
        public Long getMealRevision() { return mealRevision; }
        public Integer getItemId() { return itemId; }
        public Integer getFoodId() { return foodId; }
        public BigDecimal getEatWeightG() { return eatWeightG; }
    }

    private static int compareInt(Integer a, Integer b) {
        if (a == null && b == null) return 0;
        if (a == null) return -1;
        if (b == null) return 1;
        return a.compareTo(b);
    }

    /** 计算版本标识：任何一部分变化都会得到不同结果。 */
    public static String calcVersion(String foodDataDigest) {
        return NutritionRules.NUTRIENT_RULES_VERSION
                + "|" + NutritionRules.UNIT_POLICY_VERSION
                + "|" + NutritionRules.STATE_POLICY_VERSION
                + "|" + (foodDataDigest == null ? "no-data" : foodDataDigest);
    }

    private static String num(java.math.BigDecimal v) {
        return v == null ? "" : v.stripTrailingZeros().toPlainString();
    }

    private static String nullSafe(String v) {
        return v == null ? "" : v;
    }

    private static String sha256(String text) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16));
                hex.append(Character.forDigit(b & 0xF, 16));
            }
            return hex.toString();
        } catch (Exception e) {
            // SHA-256 是 JDK 必备算法；到这里说明运行环境异常，宁可报错也不静默降级。
            throw new IllegalStateException("无法计算食物数据摘要", e);
        }
    }
}
