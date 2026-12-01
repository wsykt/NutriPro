package com.health.util.nutrition;

import java.math.BigDecimal;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 营养换算的唯一事实源：版本号、单位口径、估算表。
 *
 * <p>历史问题：ml 被各调用点按 1:1 当克用（没有任何标注）；菜的「个/份」
 * 在食谱营养里被当成 100g 基准（ratio=1.0），300g 西兰花只算 100g。
 * 现在所有换算都必须经过本类，并且每一种估算都带一个可查的假设码。</p>
 *
 * <p><b>专业确认边界</b>：本类里的密度与份量表只是「工程估算」，用于让
 * 数字可复算、可标注，不是营养学标准。需要营养/临床专业方确认后才能
 * 升级为正式口径（见 docs/205）。</p>
 */
public final class NutritionRules {

    private NutritionRules() {}

    // ==================== 版本 ====================

    /** 营养素换算与汇总规则版本。改动 factor/精度/字段口径时递增。 */
    public static final String NUTRIENT_RULES_VERSION = "nc-1.0.0";

    /** 单位与精度策略版本。改动单位表/密度表/舍入策略时递增。 */
    public static final String UNIT_POLICY_VERSION = "units-1.0.0";

    /** 生熟状态策略版本。新增生熟转换证据时递增。 */
    public static final String STATE_POLICY_VERSION = "state-1.0.0";

    /** 食物表营养数值的基准质量（g）。当前食物表口径为每 100g；逐条 basis_mass 未确认。 */
    public static final BigDecimal DEFAULT_BASIS_MASS_G = new BigDecimal("100");

    /** 计算中间精度：克重折算系数的保留位数（与既有实现一致，避免结果漂移）。 */
    public static final int FACTOR_SCALE = 4;

    /** 对外展示精度（热量/克数保留 1 位）。 */
    public static final int DISPLAY_SCALE = 1;

    // ==================== 假设码 ====================

    public static final String CODE_ML_TO_G_ASSUMED_1_TO_1 = "ML_TO_G_ASSUMED_1_TO_1";
    public static final String CODE_DENSITY_TABLE = "DENSITY_TABLE";
    public static final String CODE_SERVING_ESTIMATE = "SERVING_ESTIMATE";
    public static final String CODE_BASIS_100G_ASSUMED = "BASIS_100G_ASSUMED";
    public static final String CODE_BASIS_NOT_100G = "BASIS_NOT_100G";
    public static final String CODE_EDIBLE_BASIS_UNKNOWN = "EDIBLE_BASIS_UNKNOWN";
    public static final String CODE_STATE_UNKNOWN = "STATE_UNKNOWN";
    public static final String CODE_STATE_NOT_VERIFIED = "STATE_NOT_VERIFIED";
    public static final String CODE_STATE_CONVERSION_UNAVAILABLE = "STATE_CONVERSION_UNAVAILABLE";
    public static final String CODE_UNIT_UNRECOGNIZED = "UNIT_UNRECOGNIZED";
    public static final String CODE_AMOUNT_UNKNOWN = "AMOUNT_UNKNOWN";
    public static final String CODE_FOOD_NOT_FOUND = "FOOD_NOT_FOUND";

    // ==================== 液体密度（g/ml，工程估算） ====================

    /** 常见液体密度估算表；键按「食物名包含」匹配。数值用于换算，不是营养学标准。 */
    private static final Map<String, BigDecimal> DENSITY_G_PER_ML;

    static {
        Map<String, BigDecimal> m = new LinkedHashMap<String, BigDecimal>();
        m.put("牛奶", new BigDecimal("1.03"));
        m.put("羊奶", new BigDecimal("1.03"));
        m.put("豆浆", new BigDecimal("1.03"));
        m.put("果汁", new BigDecimal("1.05"));
        m.put("可乐", new BigDecimal("1.04"));
        m.put("啤酒", new BigDecimal("1.01"));
        m.put("食用油", new BigDecimal("0.92"));
        m.put("花生油", new BigDecimal("0.92"));
        m.put("橄榄油", new BigDecimal("0.92"));
        m.put("香油", new BigDecimal("0.92"));
        m.put("酱油", new BigDecimal("1.15"));
        m.put("生抽", new BigDecimal("1.15"));
        m.put("老抽", new BigDecimal("1.15"));
        m.put("香醋", new BigDecimal("1.01"));
        m.put("醋", new BigDecimal("1.01"));
        m.put("蜂蜜", new BigDecimal("1.42"));
        m.put("水", new BigDecimal("1.00"));
        m.put("茶", new BigDecimal("1.00"));
        m.put("咖啡", new BigDecimal("1.00"));
        DENSITY_G_PER_ML = Collections.unmodifiableMap(m);
    }

    /** 计数/体积类单位的默认克重（实测无来源时的工程估算，不是营养标准）。 */
    private static final Map<String, BigDecimal> SERVING_GRAMS;

    static {
        Map<String, BigDecimal> m = new LinkedHashMap<String, BigDecimal>();
        m.put("个", new BigDecimal("50"));
        m.put("只", new BigDecimal("50"));
        m.put("颗", new BigDecimal("20"));
        m.put("粒", new BigDecimal("10"));
        m.put("枚", new BigDecimal("50"));
        m.put("份", new BigDecimal("150"));
        m.put("碗", new BigDecimal("200"));
        m.put("大碗", new BigDecimal("350"));
        m.put("小碗", new BigDecimal("150"));
        m.put("半碗", new BigDecimal("100"));
        m.put("杯", new BigDecimal("250"));
        m.put("大杯", new BigDecimal("350"));
        m.put("小杯", new BigDecimal("150"));
        m.put("勺", new BigDecimal("15"));
        m.put("汤勺", new BigDecimal("15"));
        m.put("茶匙", new BigDecimal("5"));
        m.put("小勺", new BigDecimal("10"));
        m.put("片", new BigDecimal("15"));
        m.put("根", new BigDecimal("75"));
        m.put("条", new BigDecimal("100"));
        m.put("块", new BigDecimal("50"));
        m.put("盒", new BigDecimal("250"));
        m.put("瓶", new BigDecimal("500"));
        m.put("罐", new BigDecimal("330"));
        m.put("包", new BigDecimal("100"));
        m.put("袋", new BigDecimal("100"));
        m.put("盘", new BigDecimal("250"));
        m.put("把", new BigDecimal("100"));
        SERVING_GRAMS = Collections.unmodifiableMap(m);
    }

    /**
     * 生熟转换证据表：raw/cooked 记录之间的换算系数。
     *
     * <p><b>故意为空</b>：方案明确「不设全局统一生熟比」。没有针对某食材的
     * 明确证据时，请求熟重而库里只有生重（或反之）只能判为无法换算，
     * 不能用 0.75/1.3 之类的经验值硬凑。</p>
     */
    private static final Map<String, BigDecimal> STATE_CONVERSIONS = Collections.emptyMap();

    /** 某单位对应的默认克重；认不出时返回 null（不猜）。 */
    public static BigDecimal servingGrams(String rawUnit) {
        if (rawUnit == null) return null;
        return SERVING_GRAMS.get(rawUnit.trim());
    }

    /** 液体密度；认不出返回 null，由调用方显式按 1:1 近似并标注。 */
    public static BigDecimal densityFor(String foodName) {
        if (foodName == null) return null;
        String name = foodName.trim();
        for (Map.Entry<String, BigDecimal> e : DENSITY_G_PER_ML.entrySet()) {
            if (name.contains(e.getKey())) return e.getValue();
        }
        return null;
    }

    /**
     * 生熟换算系数。当前没有任何登记证据，永远返回 null。
     * 保留方法是为了让「缺证据」显式化，而不是让调用方各写一段 if。
     */
    public static BigDecimal rawCookedFactor(String foodName, FoodState from, FoodState to) {
        if (from == null || to == null || from == to) return BigDecimal.ONE;
        BigDecimal f = STATE_CONVERSIONS.get(foodName + "|" + from.getCode() + ">" + to.getCode());
        return f;
    }
}
