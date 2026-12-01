package com.health.util.nutrition;

import com.health.entity.Food;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 营养计算可追溯性的核心行为：
 * 生熟不混用、未知状态不假定、缺失不进总量而进覆盖率、版本变化可区分。
 */
@DisplayName("营养换算与覆盖率")
class NutritionAggregatorTest {

    private Food food(int id, String name, String state, String calorie, String protein, String calcium) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName(name);
        f.setFoodCategory("测试");
        f.setFoodState(state);
        f.setBasisMassG(new BigDecimal("100"));
        f.setEdibleBasis(Boolean.TRUE);
        f.setCalorie(calorie == null ? null : new BigDecimal(calorie));
        f.setProtein(protein == null ? null : new BigDecimal(protein));
        f.setCalcium(calcium == null ? null : new BigDecimal(calcium));
        return f;
    }

    /** 八项营养素齐全的食物，用于验证"完整"与"近似"的区分。 */
    private Food fullFood(int id, String name, String state) {
        Food f = food(id, name, state, "100", "5", "50");
        f.setFat(new BigDecimal("2"));
        f.setCarb(new BigDecimal("10"));
        f.setDietFiber(new BigDecimal("1"));
        f.setDha(new BigDecimal("5"));
        f.setFolicAcid(new BigDecimal("10"));
        return f;
    }

    // ---------------- 1. 单位换算 ----------------

    @Test
    @DisplayName("克重直接使用，可信度为 EXACT")
    void gramIsExact() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(fullFood(1, "米饭", "cooked"), new BigDecimal("200"))));
        assertEquals(0, new BigDecimal("200.0").compareTo(agg.total("calorie")));
        assertEquals("EXACT", agg.getItems().get(0).getStatus());
    }

    @Test
    @DisplayName("ml 按密度表换算并显式标注，不再隐式 1:1")
    void milliliterUsesExplicitDensity() {
        // 牛奶 200ml × 1.03 = 206g；100 kcal/100g → 206 kcal
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(fullFood(2, "脱脂牛奶", "unknown"),
                        new BigDecimal("200"), "ml")));
        assertEquals(0, new BigDecimal("206").compareTo(agg.getItems().get(0).getGrams()));
        assertEquals(0, new BigDecimal("206.0").compareTo(NutritionAggregator.round(agg.total("calorie"))));
        assertTrue(agg.getItems().get(0).getAssumptions().contains(NutritionRules.CODE_DENSITY_TABLE));
        assertEquals("APPROXIMATE", agg.getItems().get(0).getStatus());
    }

    @Test
    @DisplayName("密度未知的液体：保留 1:1 但必须标注为假设，不能静默")
    void unknownLiquidMarksOneToOneAssumption() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(food(3, "自制饮品", "unknown", "40", "0", "0"),
                        new BigDecimal("100"), "ml")));
        assertEquals(0, new BigDecimal("100").compareTo(agg.getItems().get(0).getGrams()));
        assertTrue(agg.getItems().get(0).getAssumptions()
                .contains(NutritionRules.CODE_ML_TO_G_ASSUMED_1_TO_1));
    }

    @Test
    @DisplayName("个/份 走份量表；认不出的单位换算失败，不当 0")
    void countedUnitsUseServingTableAndUnknownFails() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(food(4, "鸡蛋", "cooked", "144", "13.3", "56"),
                        new BigDecimal("2"), "个"),
                NutritionInput.ofAmount(food(5, "神秘食材", "raw", "100", "0", "0"),
                        new BigDecimal("1"), "把半")));

        assertEquals(0, new BigDecimal("100").compareTo(agg.getItems().get(0).getGrams()));
        assertTrue(agg.getItems().get(0).getAssumptions().contains(NutritionRules.CODE_SERVING_ESTIMATE));

        NutritionAggregation.Item failed = agg.getItems().get(1);
        assertNull(failed.getGrams(), "认不出的单位不能给默认克重");
        assertEquals("UNRESOLVED", failed.getStatus());
        assertEquals(1, agg.getItemsUnresolved());
        // 只有鸡蛋贡献热量：2 个 = 100g → 144 kcal
        assertEquals(0, new BigDecimal("144.0").compareTo(agg.total("calorie")));
    }

    @Test
    @DisplayName("换单位不改变等价结果：200g 与 200ml 水煮同样的量口径一致")
    void equivalentPortionsAgree() {
        Food water = food(6, "水", "unknown", "0", "0", "0");
        NutritionAggregation g = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(water, new BigDecimal("200"))));
        NutritionAggregation ml = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(water, new BigDecimal("200"), "ml")));
        assertEquals(0, g.getItems().get(0).getGrams().compareTo(ml.getItems().get(0).getGrams()),
                "水密度 1.00，200g 与 200ml 应等价");
    }

    // ---------------- 2. 生熟状态 ----------------

    @Test
    @DisplayName("生熟不混用：要求熟重但记录是生重，且无转换证据 → 拒绝换算")
    void rawAndCookedAreNeverMixed() {
        Food rawRice = food(10, "大米", "raw", "346", "7.4", "13");
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(rawRice, new BigDecimal("100"), "g", FoodState.COOKED)));

        NutritionAggregation.Item item = agg.getItems().get(0);
        assertEquals("UNRESOLVED", item.getStatus());
        assertEquals("EXACT", item.getConfidence(), "份量本身已知，缺的是可用的熟重营养数据");
        assertTrue(item.getAssumptions().contains(NutritionRules.CODE_STATE_CONVERSION_UNAVAILABLE));
        assertEquals(0, BigDecimal.ZERO.compareTo(agg.total("calorie")),
                "不能用生米数据冒充熟饭");
        assertEquals(1, agg.getItemsUnresolved());
        assertFalse(agg.isComplete());
    }

    @Test
    @DisplayName("记录状态与请求状态一致时才参与计算")
    void matchingStateIsCounted() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(fullFood(11, "米饭", "cooked"), new BigDecimal("200"), "g", FoodState.COOKED)));
        assertEquals("EXACT", agg.getItems().get(0).getStatus());
        assertEquals(0, new BigDecimal("200.0").compareTo(agg.total("calorie")));
    }

    @Test
    @DisplayName("状态未知按未知处理：不假定为生或熟，且如实计入 items_state_unknown")
    void unknownStateIsNotAssumed() {
        Food unknown = food(12, "杂粮饭", null, "150", "3", "10");
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(unknown, new BigDecimal("100"))));

        NutritionAggregation.Item item = agg.getItems().get(0);
        assertEquals("unknown", item.getState());
        assertTrue(item.getAssumptions().contains(NutritionRules.CODE_STATE_UNKNOWN));
        assertEquals(1, agg.getItemsStateUnknown());
        assertEquals("PARTIAL", item.getStatus(), "状态未知 + 缺多种营养素 → 不完整");
        assertTrue(agg.coverageMap().toString().contains("STATE_UNKNOWN"));
    }

    @Test
    @DisplayName("请求了状态但记录状态未知：不能假定记录就是该状态 → 拒绝换算")
    void requestedStateAgainstUnknownRecordIsRejected() {
        Food unknown = food(13, "鸡胸肉", "unknown", "133", "19.4", "3");
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofAmount(unknown, new BigDecimal("150"), "g", FoodState.COOKED)));

        assertEquals("UNRESOLVED", agg.getItems().get(0).getStatus());
        assertTrue(agg.getItems().get(0).getAssumptions().contains(NutritionRules.CODE_STATE_NOT_VERIFIED));
        assertEquals(0, BigDecimal.ZERO.compareTo(agg.total("protein")));
    }

    // ---------------- 3. 缺失与覆盖率 ----------------

    @Test
    @DisplayName("缺失项计入覆盖率而不是补 0；已知小计照常给出")
    void missingNutrientCountsInCoverageNotAsZero() {
        Food withCalcium = food(20, "牛奶", "unknown", "54", "3.4", "120");
        Food withoutCalcium = food(21, "自制酱", "unknown", "80", "1.0", null);
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(withCalcium, new BigDecimal("100")),
                NutritionInput.ofGrams(withoutCalcium, new BigDecimal("100"))));

        // 钙只来自牛奶 120mg，不能把缺失项当 0 后声称"整餐 120mg 是完整值"
        assertEquals(0, new BigDecimal("120.0").compareTo(agg.total("calcium")));
        NutritionAggregation.Coverage c = agg.coverageOf("calcium");
        assertEquals(1, c.getKnown());
        assertEquals(1, c.getMissing());
        assertEquals(0.5d, c.ratio(2), 1e-9);
        assertFalse(agg.isNutrientComplete("calcium"));
        assertFalse(agg.isComplete());

        String limitations = agg.limitations().toString();
        assertTrue(limitations.contains("MISSING_calcium:1/2"), limitations);
    }

    @Test
    @DisplayName("某营养素整批缺失时对外是 null（未知），不是 0")
    void allMissingIsNullNotZero() {
        Food noDha = food(22, "白粥", "cooked", "46", "1.1", null);
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(noDha, new BigDecimal("300"))));

        Map<String, Object> totals = agg.totalsMap();
        assertNull(totals.get("dha"), "没有一项有 DHA 时必须表达为未知");
        assertEquals(0, new BigDecimal("138.0").compareTo(agg.total("calorie")));
        assertEquals(0d, agg.coverageOf("dha").ratio(1), 1e-9);
    }

    @Test
    @DisplayName("没有任何记录时总量为 0（确实是零摄入），与缺失区分")
    void noRecordsIsZeroNotUnknown() {
        NutritionAggregation agg = NutritionAggregator.aggregate(new ArrayList<NutritionInput>());
        assertEquals(0, BigDecimal.ZERO.compareTo(agg.total("calorie")));
        assertEquals(0, BigDecimal.ZERO.compareTo((BigDecimal) agg.totalsMap().get("calorie")));
        assertTrue(agg.limitations().contains("NO_RECORDS"));
        assertEquals("no_records", agg.coverageMap().get("state"));
    }

    @Test
    @DisplayName("mg 单位随克重等比折算：120mg/100g × 50g = 60mg")
    void milligramScalesWithGramWeight() {
        Food milk = food(40, "牛奶", "unknown", "54", "3.4", "120");
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(milk, new BigDecimal("50"))));

        assertEquals(0, new BigDecimal("60.0").compareTo(NutritionAggregator.round(agg.total("calcium"))));
        @SuppressWarnings("unchecked")
        Map<String, Object> nutrients = (Map<String, Object>) agg.coverageMap().get("nutrients");
        @SuppressWarnings("unchecked")
        Map<String, Object> calcium = (Map<String, Object>) nutrients.get("calcium");
        assertEquals("mg", calcium.get("unit"), "单位不能被当成 g 混算");
    }

    @Test
    @DisplayName("覆盖率口径固定为按条目×字段，不按质量加权")
    void coverageBasisIsDeclared() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(fullFood(41, "米饭", "cooked"), new BigDecimal("200"))));
        assertEquals("items_by_field", agg.coverageMap().get("coverage_basis"));
        assertEquals("complete", agg.coverageMap().get("state"));
    }

    @Test
    @DisplayName("查不到食物也要留痕：整行计入 unresolved 而不是消失")
    void missingFoodIsVisible() {
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.missingFood(999, "已下架食物")));
        assertEquals(1, agg.getItemsTotal());
        assertEquals(0, agg.getItemsCounted());
        assertEquals("UNRESOLVED", agg.getItems().get(0).getStatus());
        assertTrue(agg.getItems().get(0).getAssumptions().contains(NutritionRules.CODE_FOOD_NOT_FOUND));
    }

    @Test
    @DisplayName("基准质量未登记时按 100g 但标注假设，不装作已确认")
    void unconfirmedBasisIsFlagged() {
        Food f = fullFood(23, "来源未注明食材", "unknown");
        f.setBasisMassG(null);
        f.setEdibleBasis(null);
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(f, new BigDecimal("100"))));
        List<String> assumptions = agg.getItems().get(0).getAssumptions();
        assertTrue(assumptions.contains(NutritionRules.CODE_BASIS_100G_ASSUMED));
        assertTrue(assumptions.contains(NutritionRules.CODE_EDIBLE_BASIS_UNKNOWN));
        assertEquals(1, agg.getItemsBasisAssumed());
        assertEquals("APPROXIMATE", agg.getItems().get(0).getStatus());
    }

    @Test
    @DisplayName("登记了非 100g 基准时按其折算，并标注 BASIS_NOT_100G")
    void registeredBasisIsHonoured() {
        Food f = food(24, "蛋白棒", "processed", "400", "30", "200");
        f.setBasisMassG(new BigDecimal("50"));
        NutritionAggregation agg = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(f, new BigDecimal("50"))));
        assertEquals(0, new BigDecimal("400.0").compareTo(agg.total("calorie")));
        assertTrue(agg.getItems().get(0).getAssumptions().contains(NutritionRules.CODE_BASIS_NOT_100G));
    }

    // ---------------- 4. 版本可追溯 ----------------

    @Test
    @DisplayName("固定输入可复算：同样数据两次计算版本与数值一致")
    void sameInputProducesSameVersion() {
        List<NutritionInput> inputs = Arrays.asList(
                NutritionInput.ofGrams(food(30, "米饭", "cooked", "116", "2.6", "7"), new BigDecimal("200")));
        NutritionAggregation a = NutritionAggregator.aggregate(inputs);
        NutritionAggregation b = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(food(30, "米饭", "cooked", "116", "2.6", "7"), new BigDecimal("200"))));

        assertEquals(a.getCalcVersion(), b.getCalcVersion());
        assertEquals(a.getFoodDataDigest(), b.getFoodDataDigest());
        assertEquals(0, a.total("calorie").compareTo(b.total("calorie")));
        assertTrue(a.getCalcVersion().startsWith(NutritionRules.NUTRIENT_RULES_VERSION));
        assertTrue(a.getCalcVersion().contains(NutritionRules.UNIT_POLICY_VERSION));
        assertTrue(a.getCalcVersion().contains(NutritionRules.STATE_POLICY_VERSION));
    }

    @Test
    @DisplayName("食材数据改版后版本指纹变化，旧结果可区分")
    void dataRevisionChangesVersion() {
        NutritionAggregation before = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(food(31, "米饭", "cooked", "116", "2.6", "7"), new BigDecimal("200"))));
        NutritionAggregation after = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(food(31, "米饭", "cooked", "130", "2.6", "7"), new BigDecimal("200"))));

        assertNotEquals(before.getFoodDataDigest(), after.getFoodDataDigest());
        assertNotEquals(before.getCalcVersion(), after.getCalcVersion());
        assertNotEquals(0, before.total("calorie").compareTo(after.total("calorie")));
    }

    @Test
    @DisplayName("状态口径变化同样反映在摘要里（同一食材不同生熟状态不可混谈）")
    void stateRevisionChangesDigest() {
        NutritionAggregation raw = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(food(32, "米饭", "raw", "346", "7.4", "13"), new BigDecimal("200"))));
        NutritionAggregation cooked = NutritionAggregator.aggregate(Arrays.asList(
                NutritionInput.ofGrams(food(32, "米饭", "cooked", "116", "2.6", "7"), new BigDecimal("200"))));
        assertNotEquals(raw.getCalcVersion(), cooked.getCalcVersion());
    }
}
