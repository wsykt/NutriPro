package com.health.util.nutrition;

import com.health.entity.Food;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;

/**
 * 一行待计算的摄入（食物 + 份量 + 期望的生熟口径）。
 *
 * <p>两种构造方式对应两条真实入口：饮食记录里克重已定（{@link #ofGrams}），
 * 食谱食材只有「200 ml / 2 个 / 1 份」（{@link #ofAmount}）。两者都走
 * {@link #resolve()} 这同一套换算，杜绝各调用点各自近似。</p>
 */
public final class NutritionInput {

    private final Integer foodId;
    private final String foodName;
    private final String foodCategory;
    private final FoodState recordState;
    private final BigDecimal basisMassG;
    private final Boolean edibleBasis;
    private final Food food;

    private final BigDecimal grams;
    private final BigDecimal amount;
    private final String rawUnit;
    private final FoodState requestedState;
    private final String note;

    private NutritionInput(Food food, Integer foodId, String foodName, String foodCategory,
                           FoodState recordState, BigDecimal basisMassG, Boolean edibleBasis,
                           BigDecimal grams, BigDecimal amount, String rawUnit,
                           FoodState requestedState, String note) {
        this.food = food;
        this.foodId = foodId;
        this.foodName = foodName;
        this.foodCategory = foodCategory;
        this.recordState = recordState;
        this.basisMassG = basisMassG;
        this.edibleBasis = edibleBasis;
        this.grams = grams;
        this.amount = amount;
        this.rawUnit = rawUnit;
        this.requestedState = requestedState == null ? FoodState.UNKNOWN : requestedState;
        this.note = note;
    }

    /** 饮食记录：克重来自记录本身，视为精确。 */
    public static NutritionInput ofGrams(Food food, BigDecimal grams) {
        return new NutritionInput(food, foodId(food), nameOf(food), categoryOf(food),
                stateOf(food), basisOf(food), edibleOf(food),
                grams, null, null, FoodState.UNKNOWN, null);
    }

    /** 食谱食材：数量 + 单位，需要换算成克。 */
    public static NutritionInput ofAmount(Food food, BigDecimal amount, String unit) {
        return ofAmount(food, amount, unit, FoodState.UNKNOWN);
    }

    /** 食谱食材：数量 + 单位 + 期望状态（要求熟重时必须与记录状态一致或有证据）。 */
    public static NutritionInput ofAmount(Food food, BigDecimal amount, String unit, FoodState requestedState) {
        return new NutritionInput(food, foodId(food), nameOf(food), categoryOf(food),
                stateOf(food), basisOf(food), edibleOf(food),
                null, amount, unit, requestedState, null);
    }

    /** 食物在库中查不到：保留这一行，让覆盖率体现"缺失"而不是悄悄丢掉。 */
    public static NutritionInput missingFood(Integer foodId, String foodName) {
        return new NutritionInput(null, foodId, foodName, null, FoodState.UNKNOWN, null, null,
                null, null, null, FoodState.UNKNOWN, NutritionRules.CODE_FOOD_NOT_FOUND);
    }

    private static Integer foodId(Food f) { return f == null ? null : f.getFoodId(); }
    private static String nameOf(Food f) { return f == null ? null : f.getFoodName(); }
    private static String categoryOf(Food f) { return f == null ? null : f.getFoodCategory(); }
    private static FoodState stateOf(Food f) { return FoodState.fromCode(f == null ? null : f.getFoodState()); }
    private static BigDecimal basisOf(Food f) {
        if (f == null || f.getBasisMassG() == null || f.getBasisMassG().compareTo(BigDecimal.ZERO) <= 0) {
            return null;
        }
        return f.getBasisMassG();
    }
    private static Boolean edibleOf(Food f) { return f == null ? null : f.getEdibleBasis(); }

    public Food getFood() { return food; }
    public Integer getFoodId() { return foodId; }
    public String getFoodName() { return foodName; }
    public String getFoodCategory() { return foodCategory; }
    public FoodState getRecordState() { return recordState; }
    public FoodState getRequestedState() { return requestedState; }
    public String getNote() { return note; }
    public BigDecimal getBasisMassG() { return basisMassG; }

    /** 营养数值的基准质量：登记了就用自己的，没登记按 100g 并标注假设。 */
    public BigDecimal effectiveBasisMass() {
        return basisMassG != null ? basisMassG : NutritionRules.DEFAULT_BASIS_MASS_G;
    }

    public boolean basisAssumed() {
        return basisMassG == null;
    }

    public boolean basisNotDefault() {
        return basisMassG != null && basisMassG.compareTo(NutritionRules.DEFAULT_BASIS_MASS_G) != 0;
    }

    /**
     * 把本行折算成克，并给出可信度与假设码。
     * 换算不出来时返回 UNRESOLVED，绝不给默认克重。
     */
    public PortionResolution resolve() {
        if (food == null && note != null) {
            return PortionResolution.unresolved(PortionUnit.UNKNOWN, FoodState.UNKNOWN,
                    NutritionRules.CODE_FOOD_NOT_FOUND);
        }
        if (grams != null) {
            if (grams.compareTo(BigDecimal.ZERO) <= 0) {
                return PortionResolution.unresolved(PortionUnit.GRAM, recordState,
                        NutritionRules.CODE_AMOUNT_UNKNOWN);
            }
            return PortionResolution.exact(grams, PortionUnit.GRAM, recordState);
        }
        if (amount == null || amount.compareTo(BigDecimal.ZERO) <= 0) {
            return PortionResolution.unresolved(PortionUnit.parse(rawUnit), recordState,
                    NutritionRules.CODE_AMOUNT_UNKNOWN);
        }

        PortionUnit unit = PortionUnit.parse(rawUnit);
        switch (unit) {
            case GRAM:
                return PortionResolution.exact(amount, unit, recordState);
            case KILOGRAM:
                return PortionResolution.exact(amount.multiply(new BigDecimal("1000")), unit, recordState);
            case MILLILITER:
                BigDecimal density = NutritionRules.densityFor(foodName);
                if (density != null) {
                    return PortionResolution.approximate(amount.multiply(density), unit, recordState,
                            NutritionRules.CODE_DENSITY_TABLE);
                }
                // 历史上这里直接按 1:1 当克用且不告知；现在保留同一数值但必须标注为假设。
                return PortionResolution.approximate(amount, unit, recordState,
                        NutritionRules.CODE_ML_TO_G_ASSUMED_1_TO_1);
            case SERVING:
            case BOWL:
            case CUP:
            case SPOON:
            case COUNTED:
                BigDecimal perUnit = NutritionRules.servingGrams(rawUnit);
                if (perUnit == null) {
                    return PortionResolution.unresolved(unit, recordState,
                            NutritionRules.CODE_UNIT_UNRECOGNIZED);
                }
                return PortionResolution.approximate(amount.multiply(perUnit), unit, recordState,
                        NutritionRules.CODE_SERVING_ESTIMATE);
            default:
                return PortionResolution.unresolved(PortionUnit.UNKNOWN, recordState,
                        NutritionRules.CODE_UNIT_UNRECOGNIZED);
        }
    }

    /**
     * 解析「实际可用」的生熟状态。
     *
     * @param issues 收集假设/问题码
     * @return 可用状态；返回 UNKNOWN 且 issues 含 STATE_* 阻断码时表示不能参与计算
     */
    public FoodState resolveState(List<String> issues) {
        if (requestedState != FoodState.UNKNOWN) {
            if (recordState == FoodState.UNKNOWN) {
                issues.add(NutritionRules.CODE_STATE_NOT_VERIFIED);
                return FoodState.UNKNOWN;
            }
            if (recordState != requestedState) {
                // 有明确证据才换算；当前证据表为空，所以只能判定"换算不出来"。
                issues.add(NutritionRules.CODE_STATE_CONVERSION_UNAVAILABLE);
                return FoodState.UNKNOWN;
            }
            return requestedState;
        }
        if (recordState == FoodState.UNKNOWN) {
            issues.add(NutritionRules.CODE_STATE_UNKNOWN);
        }
        return recordState;
    }

    /** 记录层面的口径假设（可食部/基准质量），与份量换算分开收集。 */
    public List<String> basisAssumptions() {
        List<String> codes = new ArrayList<String>();
        if (basisAssumed()) {
            codes.add(NutritionRules.CODE_BASIS_100G_ASSUMED);
        } else if (basisNotDefault()) {
            codes.add(NutritionRules.CODE_BASIS_NOT_100G);
        }
        if (edibleBasis == null) {
            codes.add(NutritionRules.CODE_EDIBLE_BASIS_UNKNOWN);
        }
        return codes;
    }

    public boolean stateBlocked(List<String> issues) {
        return issues.contains(NutritionRules.CODE_STATE_NOT_VERIFIED)
                || issues.contains(NutritionRules.CODE_STATE_CONVERSION_UNAVAILABLE);
    }
}
