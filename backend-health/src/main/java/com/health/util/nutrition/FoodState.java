package com.health.util.nutrition;

/**
 * 食材的生熟/加工状态。
 *
 * <p>存在这个枚举的原因是：同一食材「生重」与「熟重」的营养数据不能混用。
 * 数据库里当前绝大多数食物并没有经过口径确认，所以 {@link #UNKNOWN} 是
 * <b>真实状态</b>而不是占位符——调用方必须把 unknown 当作「不知道」处理，
 * 不能悄悄按 raw 或 cooked 解释。</p>
 */
public enum FoodState {

    RAW("raw"),
    COOKED("cooked"),
    PROCESSED("processed"),
    UNKNOWN("unknown");

    private final String code;

    FoodState(String code) {
        this.code = code;
    }

    public String getCode() {
        return code;
    }

    /** 从库里的字符串解析；空值/无法识别一律返回 UNKNOWN（不猜）。 */
    public static FoodState fromCode(String raw) {
        if (raw == null) return UNKNOWN;
        String v = raw.trim().toLowerCase();
        if (v.isEmpty()) return UNKNOWN;
        if ("raw".equals(v) || "生".equals(v) || "生重".equals(v) || "uncooked".equals(v)) return RAW;
        if ("cooked".equals(v) || "熟".equals(v) || "熟重".equals(v)) return COOKED;
        if ("processed".equals(v) || "加工".equals(v)) return PROCESSED;
        return UNKNOWN;
    }
}
