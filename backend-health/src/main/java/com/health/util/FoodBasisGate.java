package com.health.util;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Locale;

/**
 * 食物口径审核状态的<b>唯一判据</b>（docs/340 §4.2、docs/341、docs/350）。
 *
 * <p>为什么抽出来：同一条记录要判两次 —— 生成候选时判一次，发布候选时再判一次。
 * 两处各写一套 if 链，迟早出现"生成拦住、发布放行"这类判据漂移（docs/349 §4.5
 * 就是这么漏的）。换口径（比如将来把 approved 也算已核）只改这里。</p>
 *
 * <p>本类只回答"这条状态能不能用于数值图表"，不负责措辞与 HTTP 状态码：
 * 调用方各自拼"不能生成数值图表"/"不能发布"的后缀，错误码保持一致。</p>
 */
public final class FoodBasisGate {

    /** 可用于数值图表的唯一取值。 */
    public static final String CONFIRMED = "confirmed";

    /** 撤回类取值：与 Python 侧 {@code WITHDRAWN_STATUSES} 同一组。 */
    public static final List<String> WITHDRAWN = Collections.unmodifiableList(
            Arrays.asList("retracted", "rejected", "revoked", "withdrawn"));

    private FoodBasisGate() {}

    /** 去空白并转小写；null / 空白一律折成 null（= 状态缺失，不是"已批准"）。 */
    public static String normalize(String rawStatus) {
        if (rawStatus == null) return null;
        String status = rawStatus.trim().toLowerCase(Locale.ROOT);
        return status.isEmpty() ? null : status;
    }

    /**
     * 判一条食物记录的状态能不能用于数值图表。
     *
     * @return {@code null} 表示放行（{@link #CONFIRMED}）；否则返回错误码与原因说明
     */
    public static Rejection reject(String rawStatus) {
        String status = normalize(rawStatus);
        if (status == null)
            return new Rejection(ErrorCode.FOOD_BASIS_MISSING, "缺少口径审核状态（字段为空）");
        if (CONFIRMED.equals(status)) return null;
        if ("pending".equals(status))
            return new Rejection(ErrorCode.FOOD_BASIS_PENDING, "的口径尚未审核（pending）");
        if (WITHDRAWN.contains(status))
            return new Rejection(ErrorCode.FOOD_BASIS_RETRACTED,
                    "的口径审核状态为 " + status + "（已撤回/驳回）");
        return new Rejection(ErrorCode.FOOD_BASIS_UNKNOWN,
                "的口径审核状态 " + status + " 无法判定，按未批准处理");
    }

    /**
     * 记录本身不存在（被删除）。
     *
     * <p>与"状态缺失"分开：{@code DELETE /api/admin/food/{id}} 是真实产品入口，
     * 已发布候选引用的食物可能整个消失，那时连状态都没有，不能报成"字段为空"。</p>
     */
    public static Rejection recordMissing() {
        return new Rejection(ErrorCode.FOOD_BASIS_FOOD_NOT_FOUND, "已不存在（记录缺失）");
    }

    /** 判据结果：错误码 + 不含动作后缀的说明。 */
    public static final class Rejection {
        private final String errorCode;
        private final String detail;

        Rejection(String errorCode, String detail) {
            this.errorCode = errorCode;
            this.detail = detail;
        }

        public String getErrorCode() { return errorCode; }

        public String getDetail() { return detail; }
    }
}
