package com.health.util.nutrition;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 一次营养计算的结果：已知总量 + 覆盖率 + 逐项口径 + 版本指纹。
 *
 * <p>核心纪律：{@code totals} 只累加"真实存在"的数值；缺失项不补 0。
 * 某营养素一个有效值都没有时，对外表达为 null（未知），而不是 0。</p>
 */
public final class NutritionAggregation {

    public static final String STATUS_EXACT = "EXACT";
    public static final String STATUS_APPROXIMATE = "APPROXIMATE";
    public static final String STATUS_PARTIAL = "PARTIAL";
    public static final String STATUS_UNRESOLVED = "UNRESOLVED";

    /** 单项计算结果。 */
    public static final class Item {
        private final Integer foodId;
        private final String foodName;
        private final BigDecimal grams;
        private final String unitCode;
        private final String confidence;
        private final String state;
        private final String status;
        private final List<String> assumptions;
        private final Map<String, BigDecimal> nutrients;

        Item(Integer foodId, String foodName, BigDecimal grams, String unitCode, String confidence,
             String state, String status, List<String> assumptions, Map<String, BigDecimal> nutrients) {
            this.foodId = foodId;
            this.foodName = foodName;
            this.grams = grams;
            this.unitCode = unitCode;
            this.confidence = confidence;
            this.state = state;
            this.status = status;
            this.assumptions = Collections.unmodifiableList(new ArrayList<String>(assumptions));
            this.nutrients = Collections.unmodifiableMap(new LinkedHashMap<String, BigDecimal>(nutrients));
        }

        public Integer getFoodId() { return foodId; }
        public String getFoodName() { return foodName; }
        public BigDecimal getGrams() { return grams; }
        public String getStatus() { return status; }
        public String getState() { return state; }
        public String getConfidence() { return confidence; }
        public List<String> getAssumptions() { return assumptions; }
        public Map<String, BigDecimal> getNutrients() { return nutrients; }

        public Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("food_id", foodId);
            m.put("food_name", foodName);
            m.put("grams", grams == null ? null : NutritionAggregator.round(grams));
            m.put("unit", unitCode);
            m.put("basis_confidence", confidence);
            m.put("food_state", state);
            m.put("status", status);
            m.put("assumptions", assumptions);
            Map<String, Object> n = new LinkedHashMap<String, Object>();
            for (Map.Entry<String, BigDecimal> e : nutrients.entrySet()) {
                n.put(e.getKey(), NutritionAggregator.round(e.getValue()));
            }
            m.put("nutrients", n);
            return m;
        }
    }

    /** 某营养素的覆盖情况。 */
    public static final class Coverage {
        private final int known;
        private final int missing;
        private final int approximate;

        Coverage(int known, int missing, int approximate) {
            this.known = known;
            this.missing = missing;
            this.approximate = approximate;
        }

        public int getKnown() { return known; }
        public int getMissing() { return missing; }
        public int getApproximate() { return approximate; }

        public double ratio(int counted) {
            if (counted <= 0) return 0d;
            return Math.round((known * 1000d / counted)) / 1000d;
        }

        public Map<String, Object> toMap(int counted, String nutrientKey) {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("known", known);
            m.put("missing", missing);
            m.put("approximate", approximate);
            m.put("coverage", ratio(counted));
            m.put("unit", FoodNutrients.unitOf(nutrientKey));
            return m;
        }
    }

    private final List<Item> items;
    private final Map<String, BigDecimal> totals;
    private final Map<String, Coverage> coverage;
    private final int itemsTotal;
    private final int itemsCounted;
    private final int itemsApproximate;
    private final int itemsStateUnknown;
    private final int itemsBasisAssumed;
    private final String foodDataDigest;

    NutritionAggregation(List<Item> items, Map<String, BigDecimal> totals, Map<String, Coverage> coverage,
                         int itemsTotal, int itemsCounted, int itemsApproximate,
                         int itemsStateUnknown, int itemsBasisAssumed, String foodDataDigest) {
        this.items = Collections.unmodifiableList(new ArrayList<Item>(items));
        this.totals = Collections.unmodifiableMap(new LinkedHashMap<String, BigDecimal>(totals));
        this.coverage = Collections.unmodifiableMap(new LinkedHashMap<String, Coverage>(coverage));
        this.itemsTotal = itemsTotal;
        this.itemsCounted = itemsCounted;
        this.itemsApproximate = itemsApproximate;
        this.itemsStateUnknown = itemsStateUnknown;
        this.itemsBasisAssumed = itemsBasisAssumed;
        this.foodDataDigest = foodDataDigest;
    }

    public List<Item> getItems() { return items; }
    public int getItemsTotal() { return itemsTotal; }
    public int getItemsCounted() { return itemsCounted; }
    public int getItemsUnresolved() { return itemsTotal - itemsCounted; }
    public int getItemsApproximate() { return itemsApproximate; }
    public int getItemsStateUnknown() { return itemsStateUnknown; }
    public int getItemsBasisAssumed() { return itemsBasisAssumed; }
    public String getFoodDataDigest() { return foodDataDigest; }

    /** 已知值合计；没有有效值时为 0（调用方需结合 {@link #hasKnown} 判断是否可展示）。 */
    public BigDecimal total(String key) {
        BigDecimal v = totals.get(key);
        return v == null ? BigDecimal.ZERO : v;
    }

    public boolean hasKnown(String key) {
        Coverage c = coverage.get(key);
        return c != null && c.getKnown() > 0;
    }

    public Coverage coverageOf(String key) {
        return coverage.get(key);
    }

    /** 是否所有行都能算、且所有营养素都不缺。 */
    public boolean isComplete() {
        if (itemsTotal == 0) return true;
        if (itemsCounted < itemsTotal) return false;
        for (Coverage c : coverage.values()) {
            if (c.getMissing() > 0) return false;
        }
        return true;
    }

    /** 该营养素是否覆盖全部已计入的行。 */
    public boolean isNutrientComplete(String key) {
        Coverage c = coverage.get(key);
        return c == null || c.getMissing() == 0;
    }

    /** 汇总口径说明：为什么这个总量不是完整摄入量。 */
    public List<String> limitations() {
        List<String> out = new ArrayList<String>();
        if (itemsTotal == 0) {
            out.add("NO_RECORDS");
            return out;
        }
        if (itemsCounted < itemsTotal) {
            out.add("UNRESOLVED_ITEMS:" + (itemsTotal - itemsCounted) + "/" + itemsTotal);
        }
        for (Map.Entry<String, Coverage> e : coverage.entrySet()) {
            if (e.getValue().getMissing() > 0) {
                out.add("MISSING_" + e.getKey() + ":" + e.getValue().getMissing() + "/" + itemsCounted);
            }
        }
        if (itemsStateUnknown > 0) out.add("STATE_UNKNOWN:" + itemsStateUnknown);
        if (itemsApproximate > 0) out.add("APPROXIMATE_ITEMS:" + itemsApproximate);
        if (itemsBasisAssumed > 0) out.add("BASIS_ASSUMED:" + itemsBasisAssumed);
        return out;
    }

    /** 参与本次计算的全部假设码（去重）。 */
    public List<String> assumptionCodes() {
        Set<String> codes = new LinkedHashSet<String>();
        for (Item it : items) {
            codes.addAll(it.getAssumptions());
        }
        return new ArrayList<String>(codes);
    }

    public String getCalcVersion() {
        return CalculationFingerprint.calcVersion(foodDataDigest);
    }

    /** 计算版本块（可直接放进接口响应/报告快照）。 */
    public Map<String, Object> calculationMap() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("calc_version", getCalcVersion());
        m.put("rules_version", NutritionRules.NUTRIENT_RULES_VERSION);
        m.put("unit_policy_version", NutritionRules.UNIT_POLICY_VERSION);
        m.put("state_policy_version", NutritionRules.STATE_POLICY_VERSION);
        m.put("food_data_digest", foodDataDigest);
        return m;
    }

    /** 覆盖率块：多少项真实、多少项缺失、多少项近似。 */
    public Map<String, Object> coverageMap() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("items_total", itemsTotal);
        m.put("items_counted", itemsCounted);
        m.put("items_unresolved", getItemsUnresolved());
        m.put("items_approximate", itemsApproximate);
        m.put("items_state_unknown", itemsStateUnknown);
        m.put("items_basis_assumed", itemsBasisAssumed);
        // 口径固定为"按条目×字段"，不按质量加权；调用方不得把两种口径混用。
        m.put("coverage_basis", "items_by_field");
        m.put("state", itemsTotal == 0 ? "no_records" : (isComplete() ? "complete" : "partial"));
        m.put("complete", isComplete());
        Map<String, Object> nutrients = new LinkedHashMap<String, Object>();
        for (Map.Entry<String, Coverage> e : coverage.entrySet()) {
            nutrients.put(e.getKey(), e.getValue().toMap(itemsCounted, e.getKey()));
        }
        m.put("nutrients", nutrients);
        m.put("limitations", limitations());
        return m;
    }

    /** 总量（仅已知部分）；未知营养素为 null，不用 0 冒充。 */
    public Map<String, Object> totalsMap() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        for (String key : FoodNutrients.KEYS) {
            if (itemsTotal == 0) {
                m.put(key, NutritionAggregator.rounded(BigDecimal.ZERO));
            } else if (hasKnown(key)) {
                m.put(key, NutritionAggregator.rounded(total(key)));
            } else {
                m.put(key, null);
            }
        }
        return m;
    }

    public Map<String, Object> toMap(boolean includeItems) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.putAll(calculationMap());
        m.put("totals", totalsMap());
        m.put("coverage", coverageMap());
        m.put("assumptions", assumptionCodes());
        if (includeItems) {
            List<Map<String, Object>> list = new ArrayList<Map<String, Object>>();
            for (Item it : items) list.add(it.toMap());
            m.put("items", list);
        }
        return m;
    }
}
