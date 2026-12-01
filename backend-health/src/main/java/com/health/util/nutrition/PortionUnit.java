package com.health.util.nutrition;

/**
 * 份量单位分类。
 *
 * <p>只区分「需要什么信息才能换算」，具体克重看
 * {@link NutritionRules#servingGrams(String)}。所有非 g/kg 的换算都是估算，
 * 调用方必须看到 {@link ConversionConfidence#APPROXIMATE} 与具体假设码。</p>
 */
public enum PortionUnit {

    GRAM("g"),
    KILOGRAM("kg"),
    MILLILITER("ml"),
    /** 个/只/颗/粒/枚/片/根/条/块/盒/瓶/罐/包/袋/把 等计数单位 */
    COUNTED("counted"),
    SERVING("份"),
    BOWL("碗"),
    CUP("杯"),
    SPOON("勺"),
    UNKNOWN("unknown");

    private final String code;

    PortionUnit(String code) {
        this.code = code;
    }

    public String getCode() {
        return code;
    }

    public static PortionUnit parse(String unit) {
        if (unit == null) return UNKNOWN;
        String v = unit.trim().toLowerCase();
        if (v.isEmpty()) return UNKNOWN;
        if ("g".equals(v) || "克".equals(v) || "克重".equals(v) || "gram".equals(v)) return GRAM;
        if ("kg".equals(v) || "千克".equals(v) || "公斤".equals(v)) return KILOGRAM;
        if ("ml".equals(v) || "毫升".equals(v) || "milliliter".equals(v)) return MILLILITER;
        if ("份".equals(v)) return SERVING;
        if (v.contains("碗")) return BOWL;
        if (v.contains("杯")) return CUP;
        if (v.contains("勺") || v.contains("茶匙")) return SPOON;
        if ("个".equals(v) || "只".equals(v) || "颗".equals(v) || "粒".equals(v) || "枚".equals(v)
                || "片".equals(v) || "根".equals(v) || "条".equals(v) || "块".equals(v)
                || "盒".equals(v) || "瓶".equals(v) || "罐".equals(v) || "包".equals(v)
                || "袋".equals(v) || "把".equals(v) || "盘".equals(v)) {
            return COUNTED;
        }
        return UNKNOWN;
    }
}
