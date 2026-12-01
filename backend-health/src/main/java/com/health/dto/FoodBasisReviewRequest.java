package com.health.dto;

import java.math.BigDecimal;
import java.util.Map;

/**
 * 食物口径审核请求（docs/354 A、docs/355）。
 *
 * <p><b>刻意没有 operator / reviewedBy / actorId 字段</b>：操作者只能来自
 * 服务端认证上下文，请求不能替他人签字。客户端即使多传这些键也不会被读取。</p>
 */
public class FoodBasisReviewRequest {

    /** confirm / retract */
    public String action;

    /** 原因：确认与撤回都必填，撤回尤其需要（留痕只剩"状态变了"无法复核）。 */
    public String reason;

    /**
     * 调用方读到的当前状态（可选）。传了就做 CAS 校验：与实际不一致直接 409，
     * 不覆盖别人刚做的迁移。
     */
    public String expectedCurrentStatus;

    /** 确认时必填；撤回时可为空（撤回沿用记录上已绑定的证据版本）。 */
    public Evidence evidence;

    public static class Evidence {
        /** 审核员确认的来源版本（成分表版次 / 标签日期） */
        public String sourceVersion;
        /** 可追溯定位：表号 / 页码 / 行号 */
        public String locator;
        /** 审核员给出的数值范围：字段名 → [min, max]，必须包含记录中的实际值 */
        public Map<String, NumericRange> numericRange;
        /** 口径：生熟、加工、可食部、单位、分母 */
        public Basis basis;
    }

    public static class NumericRange {
        public BigDecimal min;
        public BigDecimal max;
    }

    public static class Basis {
        public String foodState;
        public String preparationMethod;
        public Boolean edibleBasis;
        public String unit;
        public String denominator;
    }
}
