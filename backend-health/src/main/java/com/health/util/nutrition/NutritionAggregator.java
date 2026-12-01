package com.health.util.nutrition;

import com.health.entity.Food;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 营养汇总入口：饮食记录与食谱食材都必须走这里，避免"各页面各算一套"。
 *
 * <p>行为约定：</p>
 * <ul>
 *     <li>缺失营养素不进总量、不补 0，只计入覆盖率；</li>
 *     <li>换算不出克重的行不进总量，计入 items_unresolved；</li>
 *     <li>生熟状态未知时如实标 unknown；请求状态与记录状态不符且无证据时
 *         拒绝换算（不设全局生熟比）；</li>
 *     <li>结果带 calc_version，可追溯规则版本与食材数据批次。</li>
 * </ul>
 */
public final class NutritionAggregator {

    private NutritionAggregator() {}

    public static NutritionAggregation aggregate(List<NutritionInput> inputs) {
        List<NutritionAggregation.Item> items = new ArrayList<NutritionAggregation.Item>();
        Map<String, BigDecimal> totals = new LinkedHashMap<String, BigDecimal>();
        Map<String, int[]> counters = new LinkedHashMap<String, int[]>(); // key -> [known, missing, approximate]
        for (String key : FoodNutrients.KEYS) {
            totals.put(key, BigDecimal.ZERO);
            counters.put(key, new int[]{0, 0, 0});
        }

        int counted = 0;
        int approximateItems = 0;
        int stateUnknownItems = 0;
        int basisAssumedItems = 0;
        Set<Food> usedFoods = new LinkedHashSet<Food>();

        List<NutritionInput> safe = inputs == null ? new ArrayList<NutritionInput>() : inputs;
        for (NutritionInput input : safe) {
            List<String> issues = new ArrayList<String>();
            PortionResolution portion = input.resolve();
            FoodState state = input.resolveState(issues);
            List<String> assumptions = new ArrayList<String>();
            assumptions.addAll(portion.getAssumptions());
            assumptions.addAll(issues);
            assumptions.addAll(input.basisAssumptions());

            boolean blocked = !portion.isUsable() || input.stateBlocked(issues);
            Map<String, BigDecimal> values = new LinkedHashMap<String, BigDecimal>();
            String status;

            if (blocked) {
                // 换算不出来/状态无法核实：整行不进总量，只在 items_unresolved 体现。
                status = NutritionAggregation.STATUS_UNRESOLVED;
            } else {
                counted++;
                Food food = input.getFood();
                if (food != null) usedFoods.add(food);
                Map<String, BigDecimal> raw = FoodNutrients.of(food);
                BigDecimal basis = input.effectiveBasisMass();
                BigDecimal factor = factor(portion.getGrams(), basis);

                boolean anyMissing = false;
                boolean approximateValue = portion.getConfidence() == ConversionConfidence.APPROXIMATE
                        || input.basisAssumed() || input.basisNotDefault()
                        || input.getFood() == null;
                for (String key : FoodNutrients.KEYS) {
                    BigDecimal v = raw.get(key);
                    if (v == null) {
                        anyMissing = true;
                        counters.get(key)[1]++;
                        continue;
                    }
                    BigDecimal contribution = v.multiply(factor);
                    values.put(key, contribution);
                    totals.put(key, totals.get(key).add(contribution));
                    counters.get(key)[0]++;
                    if (approximateValue) counters.get(key)[2]++;
                }

                if (anyMissing) {
                    status = NutritionAggregation.STATUS_PARTIAL;
                } else if (approximateValue) {
                    status = NutritionAggregation.STATUS_APPROXIMATE;
                } else {
                    status = NutritionAggregation.STATUS_EXACT;
                }
                if (approximateValue) approximateItems++;
                if (input.basisAssumed()) basisAssumedItems++;
                if (state == FoodState.UNKNOWN) stateUnknownItems++;
            }

            items.add(new NutritionAggregation.Item(
                    input.getFoodId(), input.getFoodName(), portion.getGrams(),
                    portion.getUnit() == null ? PortionUnit.UNKNOWN.getCode() : portion.getUnit().getCode(),
                    portion.getConfidence().name(), state.getCode(), status, assumptions, values));
        }

        Map<String, NutritionAggregation.Coverage> coverage =
                new LinkedHashMap<String, NutritionAggregation.Coverage>();
        for (String key : FoodNutrients.KEYS) {
            int[] c = counters.get(key);
            coverage.put(key, new NutritionAggregation.Coverage(c[0], c[1], c[2]));
        }

        return new NutritionAggregation(items, totals, coverage, safe.size(), counted,
                approximateItems, stateUnknownItems, basisAssumedItems,
                CalculationFingerprint.foodDataDigest(usedFoods));
    }

    /** 单行解析（供需要逐项展示、又要统一口径的调用方使用）。 */
    public static NutritionAggregation.Item resolveOne(NutritionInput input) {
        return aggregate(java.util.Collections.singletonList(input)).getItems().get(0);
    }

    /** 份量换算系数：克重 / 基准质量。快照复算复用同一系数，避免两套算法。 */
    public static BigDecimal factor(BigDecimal grams, BigDecimal basisMassG) {
        return grams.divide(basisMassG, NutritionRules.FACTOR_SCALE, RoundingMode.HALF_UP);
    }

    /** 单条记录对某营养素的贡献值（未四舍五入），快照复算复用。 */
    public static BigDecimal contribution(BigDecimal perBasisValue, BigDecimal grams, BigDecimal basisMassG) {
        return perBasisValue == null ? null : perBasisValue.multiply(factor(grams, basisMassG));
    }

    /** 统一展示精度（1 位小数）。 */
    public static BigDecimal round(BigDecimal v) {
        return v == null ? null : v.setScale(NutritionRules.DISPLAY_SCALE, RoundingMode.HALF_UP);
    }

    /** 与 {@link #round} 同义，供聚合结果内部使用。 */
    static BigDecimal rounded(BigDecimal v) {
        return round(v);
    }
}
