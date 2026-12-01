package com.health.util.nutrition;

import com.health.entity.Food;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 一次营养计算的不可变快照：总量、覆盖率、逐项输入与版本指纹。
 *
 * <p>用途是让历史报告"可复算、可对账"，而不是只留一个总数：</p>
 * <ul>
 *     <li>{@code calc_version} 说明用了哪版换算规则与哪批食材数据；</li>
 *     <li>{@code record_digest} 说明对应哪一版饮食记录（含餐次 revision）；</li>
 *     <li>每个条目保留原值/克重、基准质量、生熟状态、食材原始营养值，</li>
 *         即使用户之后改菜、删菜或食材库改版，旧快照仍能逐项还原。</li>
 * </ul>
 *
 * <p>不复制整张食材表，只保存本次实际用到的字段值。缺失字段保持缺失，
 * 不用 0 填充。</p>
 */
public final class NutritionSnapshot {

    public static final String SNAPSHOT_VERSION = "snap-1.0.0";

    /** 单条饮食记录的输入与结果。 */
    public static final class Entry {
        private final Integer itemId;
        private final Integer mealId;
        private final Long mealRevision;
        private final Integer foodId;
        private final String foodName;
        private final BigDecimal eatWeightG;
        private final BigDecimal resolvedGrams;
        private final BigDecimal basisMassG;
        private final boolean basisAssumed;
        private final String foodState;
        private final String preparationMethod;
        private final String sourceVersion;
        private final Boolean edibleBasis;
        private final String basisReviewStatus;
        private final String status;
        private final boolean counted;
        private final List<String> assumptions;
        private final Map<String, BigDecimal> nutrientsPerBasis;
        private final Map<String, BigDecimal> contribution;

        private Entry(Integer itemId, Integer mealId, Long mealRevision, Integer foodId, String foodName,
                      BigDecimal eatWeightG, BigDecimal resolvedGrams, BigDecimal basisMassG,
                      boolean basisAssumed, String foodState, String preparationMethod, String sourceVersion,
                      Boolean edibleBasis, String basisReviewStatus, String status, boolean counted,
                      List<String> assumptions, Map<String, BigDecimal> nutrientsPerBasis,
                      Map<String, BigDecimal> contribution) {
            this.itemId = itemId;
            this.mealId = mealId;
            this.mealRevision = mealRevision;
            this.foodId = foodId;
            this.foodName = foodName;
            this.eatWeightG = eatWeightG;
            this.resolvedGrams = resolvedGrams;
            this.basisMassG = basisMassG;
            this.basisAssumed = basisAssumed;
            this.foodState = foodState;
            this.preparationMethod = preparationMethod;
            this.sourceVersion = sourceVersion;
            this.edibleBasis = edibleBasis;
            this.basisReviewStatus = basisReviewStatus;
            this.status = status;
            this.counted = counted;
            this.assumptions = Collections.unmodifiableList(new ArrayList<String>(assumptions));
            this.nutrientsPerBasis = Collections.unmodifiableMap(new LinkedHashMap<String, BigDecimal>(nutrientsPerBasis));
            this.contribution = Collections.unmodifiableMap(new LinkedHashMap<String, BigDecimal>(contribution));
        }

        /** 由统一聚合结果构造，避免快照层再算一套。 */
        public static Entry of(Integer itemId, Integer mealId, Long mealRevision, Food food,
                               BigDecimal eatWeightG, BigDecimal basisMassG, boolean basisAssumed,
                               NutritionAggregation.Item resolved) {
            return new Entry(
                    itemId, mealId, mealRevision,
                    food == null ? resolved.getFoodId() : food.getFoodId(),
                    food == null ? resolved.getFoodName() : food.getFoodName(),
                    eatWeightG, resolved.getGrams(), basisMassG, basisAssumed,
                    resolved.getState(),
                    food == null ? null : food.getPreparationMethod(),
                    food == null ? null : food.getSourceVersion(),
                    food == null ? null : food.getEdibleBasis(),
                    food == null ? null : food.getBasisReviewStatus(),
                    resolved.getStatus(),
                    !NutritionAggregation.STATUS_UNRESOLVED.equals(resolved.getStatus()),
                    resolved.getAssumptions(),
                    FoodNutrients.of(food),
                    resolved.getNutrients());
        }

        public Integer getItemId() { return itemId; }
        public Integer getMealId() { return mealId; }
        public Long getMealRevision() { return mealRevision; }
        public Integer getFoodId() { return foodId; }
        public String getFoodName() { return foodName; }
        public BigDecimal getEatWeightG() { return eatWeightG; }
        public BigDecimal getResolvedGrams() { return resolvedGrams; }
        public BigDecimal getBasisMassG() { return basisMassG; }
        public boolean isBasisAssumed() { return basisAssumed; }
        public String getFoodState() { return foodState; }
        public String getPreparationMethod() { return preparationMethod; }
        public String getSourceVersion() { return sourceVersion; }
        public Boolean getEdibleBasis() { return edibleBasis; }
        public String getBasisReviewStatus() { return basisReviewStatus; }
        public String getStatus() { return status; }
        public boolean isCounted() { return counted; }
        public List<String> getAssumptions() { return assumptions; }
        public Map<String, BigDecimal> getNutrientsPerBasis() { return nutrientsPerBasis; }
        public Map<String, BigDecimal> getContribution() { return contribution; }

        public Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("item_id", itemId);
            m.put("meal_id", mealId);
            m.put("meal_revision", mealRevision);
            m.put("food_id", foodId);
            m.put("food_name", foodName);
            m.put("eat_weight_g", eatWeightG);
            m.put("resolved_grams", resolvedGrams);
            m.put("basis_mass_g", basisMassG);
            m.put("basis_assumed", basisAssumed);
            m.put("food_state", foodState);
            m.put("preparation_method", preparationMethod);
            m.put("source_version", sourceVersion);
            m.put("edible_basis", edibleBasis);
            m.put("basis_review_status", basisReviewStatus);
            m.put("status", status);
            m.put("counted", counted);
            m.put("assumptions", assumptions);
            m.put("nutrients_per_basis", nutrientsPerBasis);
            m.put("contribution", contribution);
            return m;
        }

        static Entry fromMap(Map<String, Object> m) {
            Map<String, BigDecimal> perBasis = readNumbers(m.get("nutrients_per_basis"));
            Map<String, BigDecimal> contribution = readNumbers(m.get("contribution"));
            List<String> assumptions = new ArrayList<String>();
            Object rawAssumptions = m.get("assumptions");
            if (rawAssumptions instanceof List) {
                for (Object o : (List<?>) rawAssumptions) assumptions.add(o == null ? null : String.valueOf(o));
            }
            String status = readString(m.get("status"));
            boolean counted = m.containsKey("counted")
                    ? Boolean.TRUE.equals(m.get("counted"))
                    : !NutritionAggregation.STATUS_UNRESOLVED.equals(status);
            return new Entry(
                    readInt(m.get("item_id")), readInt(m.get("meal_id")), readLong(m.get("meal_revision")),
                    readInt(m.get("food_id")), readString(m.get("food_name")),
                    readDecimal(m.get("eat_weight_g")), readDecimal(m.get("resolved_grams")),
                    readDecimal(m.get("basis_mass_g")), Boolean.TRUE.equals(m.get("basis_assumed")),
                    readString(m.get("food_state")), readString(m.get("preparation_method")),
                    readString(m.get("source_version")), readBoolean(m.get("edible_basis")),
                    readString(m.get("basis_review_status")),
                    status, counted, assumptions, perBasis, contribution);
        }
    }

    private final String date;
    private final String calcVersion;
    private final String recordDigest;
    private final int itemsTotal;
    private final int itemsCounted;
    private final Map<String, Object> totals;
    private final Map<String, Object> coverage;
    private final List<Entry> entries;

    private NutritionSnapshot(String date, String calcVersion, String recordDigest,
                              int itemsTotal, int itemsCounted, Map<String, Object> totals,
                              Map<String, Object> coverage, List<Entry> entries) {
        this.date = date;
        this.calcVersion = calcVersion;
        this.recordDigest = recordDigest;
        this.itemsTotal = itemsTotal;
        this.itemsCounted = itemsCounted;
        this.totals = Collections.unmodifiableMap(new LinkedHashMap<String, Object>(totals));
        this.coverage = Collections.unmodifiableMap(new LinkedHashMap<String, Object>(coverage));
        this.entries = Collections.unmodifiableList(new ArrayList<Entry>(entries));
    }

    public static NutritionSnapshot of(String date, NutritionAggregation aggregation,
                                       String recordDigest, List<Entry> entries) {
        return new NutritionSnapshot(date, aggregation.getCalcVersion(), recordDigest,
                aggregation.getItemsTotal(), aggregation.getItemsCounted(),
                aggregation.totalsMap(), aggregation.coverageMap(), entries);
    }

    public String getDate() { return date; }
    public String getCalcVersion() { return calcVersion; }
    public String getRecordDigest() { return recordDigest; }
    public int getItemsTotal() { return itemsTotal; }
    public int getItemsCounted() { return itemsCounted; }
    public Map<String, Object> getTotals() { return totals; }
    public Map<String, Object> getCoverage() { return coverage; }
    public List<Entry> getEntries() { return entries; }

    public Map<String, Object> toMap() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("snapshot_version", SNAPSHOT_VERSION);
        m.put("date", date);
        m.put("calc_version", calcVersion);
        m.put("record_digest", recordDigest);
        m.put("items_total", itemsTotal);
        m.put("items_counted", itemsCounted);
        m.put("totals", totals);
        m.put("coverage", coverage);
        List<Map<String, Object>> list = new ArrayList<Map<String, Object>>();
        for (Entry e : entries) list.add(e.toMap());
        m.put("entries", list);
        return m;
    }

    @SuppressWarnings("unchecked")
    public static NutritionSnapshot fromMap(Map<String, Object> m) {
        Map<String, Object> totals = new LinkedHashMap<String, Object>();
        Object rawTotals = m.get("totals");
        if (rawTotals instanceof Map) {
            for (Map.Entry<?, ?> e : ((Map<?, ?>) rawTotals).entrySet()) {
                totals.put(String.valueOf(e.getKey()), readDecimal(e.getValue()));
            }
        }
        Map<String, Object> coverage = new LinkedHashMap<String, Object>();
        Object rawCoverage = m.get("coverage");
        if (rawCoverage instanceof Map) {
            for (Map.Entry<?, ?> e : ((Map<?, ?>) rawCoverage).entrySet()) {
                coverage.put(String.valueOf(e.getKey()), e.getValue());
            }
        }
        List<Entry> entries = new ArrayList<Entry>();
        Object rawEntries = m.get("entries");
        if (rawEntries instanceof List) {
            for (Object o : (List<?>) rawEntries) {
                if (o instanceof Map) entries.add(Entry.fromMap((Map<String, Object>) o));
            }
        }
        return new NutritionSnapshot(
                readString(m.get("date")), readString(m.get("calc_version")), readString(m.get("record_digest")),
                readInt(m.get("items_total")) == null ? 0 : readInt(m.get("items_total")),
                readInt(m.get("items_counted")) == null ? 0 : readInt(m.get("items_counted")),
                totals, coverage, entries);
    }

    /**
     * 只用快照里保存的输入复算总量：克重 × 食材原始值 / 基准质量。
     * 不读当前食材表，因此旧快照永远得到旧结果。
     */
    public Map<String, BigDecimal> recomputeTotals() {
        Map<String, BigDecimal> out = new LinkedHashMap<String, BigDecimal>();
        for (Entry e : entries) {
            if (!e.isCounted() || e.getResolvedGrams() == null || e.getBasisMassG() == null
                    || e.getNutrientsPerBasis().isEmpty()) {
                continue;
            }
            for (Map.Entry<String, BigDecimal> n : e.getNutrientsPerBasis().entrySet()) {
                BigDecimal value = NutritionAggregator.contribution(
                        n.getValue(), e.getResolvedGrams(), e.getBasisMassG());
                if (value == null) continue;
                BigDecimal previous = out.get(n.getKey());
                out.put(n.getKey(), previous == null ? value : previous.add(value));
            }
        }
        return out;
    }

    /** 快照自校验：逐项输入复算出的总量必须与保存的总量一致。 */
    public boolean totalsMatch() {
        Map<String, BigDecimal> recomputed = recomputeTotals();
        for (String key : FoodNutrients.KEYS) {
            Object storedRaw = totals.get(key);
            BigDecimal stored = storedRaw == null ? null : readDecimal(storedRaw);
            BigDecimal recalculated = recomputed.get(key);
            if (stored == null) {
                if (recalculated != null && recalculated.signum() != 0) return false;
            } else if (recalculated == null) {
                if (stored.signum() != 0) return false;
            } else if (stored.compareTo(NutritionAggregator.round(recalculated)) != 0) {
                return false;
            }
        }
        return true;
    }

    private static Map<String, BigDecimal> readNumbers(Object value) {
        Map<String, BigDecimal> out = new LinkedHashMap<String, BigDecimal>();
        if (!(value instanceof Map)) return out;
        for (Map.Entry<?, ?> e : ((Map<?, ?>) value).entrySet()) {
            BigDecimal d = readDecimal(e.getValue());
            if (d != null) out.put(String.valueOf(e.getKey()), d);
        }
        return out;
    }

    private static BigDecimal readDecimal(Object v) {
        if (v == null) return null;
        if (v instanceof BigDecimal) return (BigDecimal) v;
        if (v instanceof Number) return new BigDecimal(v.toString());
        String s = String.valueOf(v).trim();
        return s.isEmpty() ? null : new BigDecimal(s);
    }

    private static Integer readInt(Object v) {
        BigDecimal d = readDecimal(v);
        return d == null ? null : Integer.valueOf(d.intValue());
    }

    private static Long readLong(Object v) {
        BigDecimal d = readDecimal(v);
        return d == null ? null : Long.valueOf(d.longValue());
    }

    private static String readString(Object v) {
        return v == null ? null : String.valueOf(v);
    }

    private static Boolean readBoolean(Object v) {
        return v == null ? null : Boolean.valueOf(String.valueOf(v));
    }
}
