package com.health.util;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * 发布闸门：决定一篇刚生成的文章能不能直接对外可见。
 *
 * 为什么需要它
 * ------------
 * 改造前 `ArticleService.saveOneVersion` 里写死了 `status = "published"`，
 * 也就是说**只要流水线返回了文本，文章就会自动公开**。质量分只写进了响应，
 * 不参与任何决策——这是"低分文章仍会入库并可见"的直接原因。
 *
 * 现在的口径（与《改进设计方案》第一期一致）：
 *   1. 严重问题（安全话术、异常数值、参考文献不足、图表不可渲染、板块缺失）→ rejected
 *   2. 其余问题或质量分不到线 → pending_review（人工看过才能发布）
 *   3. 都没问题 → published
 *
 * 刻意不做的两件事：
 *   - **不把 warning 当阻断**。图表少写单位、行数偏多这类问题记录下来给审核者看，
 *     但不该让文章卡住——否则每条都会停在待审，人工队列会失去意义。
 *   - **不用总分成对错**。分数只用来判断"要不要人看一眼"，不判断"内容对不对"。
 */
public final class ArticlePublishGate {

    public static final String STATUS_PUBLISHED = "published";
    public static final String STATUS_REVIEW = "pending_review";
    public static final String STATUS_REJECTED = "rejected";

    /**
     * 技术检查结果的四态（S2.1 契约）。
     *
     * 与旧的 {@code STATUS_*} 并行输出，**不改旧字段语义** —— 这一步只是把
     * 「检查结论」从混装状态里拆出来，准入逻辑仍按旧 {@code status} 走。
     *
     * {@code ERROR} 必须独立存在：AI 报告缺失、字段类型异常时，我们
     * <b>不知道稿件有没有问题</b>，这跟"确定有问题"（{@code FAILED}）是两码事。
     * 旧实现把两者都归进 {@code pending_review}，人工队列里分不清
     * "要改内容" 还是 "要重跑检查"。
     */
    public static final String TECH_NOT_RUN = "not_run";
    public static final String TECH_PASSED = "passed";
    public static final String TECH_FAILED = "failed";
    public static final String TECH_ERROR = "error";

    /** 与 ArticleSplitUtil.validate 的通过线一致 */
    public static final int MIN_SCORE = 60;

    private ArticlePublishGate() {
    }

    /** 判定结果。status 直接写进 article.status */
    public static class Decision {
        private final String status;
        private final String technicalStatus;
        private final int score;
        private final List<String> blockers;
        private final List<String> warnings;

        Decision(String status, String technicalStatus, int score,
                 List<String> blockers, List<String> warnings) {
            this.status = status;
            this.technicalStatus = technicalStatus;
            this.score = score;
            this.blockers = blockers == null ? new ArrayList<String>() : blockers;
            this.warnings = warnings == null ? new ArrayList<String>() : warnings;
        }

        public String getStatus() { return status; }

        /** 技术检查四态，见 {@link #TECH_PASSED} 等常量 */
        public String getTechnicalStatus() { return technicalStatus; }

        public int getScore() { return score; }
        public List<String> getBlockers() { return Collections.unmodifiableList(blockers); }
        public List<String> getWarnings() { return Collections.unmodifiableList(warnings); }

        public boolean isPublished() { return STATUS_PUBLISHED.equals(status); }
        public boolean isRejected() { return STATUS_REJECTED.equals(status); }

        /** 能否进入专业审核：只接受明确技术通过；低分不单独阻断，缺失或未知状态不放行 */
        public boolean canEnterReview() {
            return TECH_PASSED.equals(technicalStatus);
        }
    }

    /**
     * @param validation    Java 侧的五条规则校验（可为空）
     * @param aiValidation  AI 服务 stage3 的校验结果（含 chart_errors / missing 等，可为空）
     */
    public static Decision evaluate(ArticleSplitUtil.ValidationResult validation,
                                    Map<String, Object> aiValidation) {
        List<String> blockers = new ArrayList<String>();
        List<String> warnings = new ArrayList<String>();

        if (validation != null) {
            for (String err : validation.errors) {
                if (isHardBlock(err)) {
                    blockers.add(err);
                } else {
                    warnings.add(err);
                }
            }
        }

        Boolean passValue = aiValidation == null ? null : asBoolean(aiValidation.get("pass"));
        if (aiValidation != null) {
            Boolean pass = passValue;
            // 兼容标记：上游仍在传字符串 "true"/"false"。能识别，但要留痕 ——
            // 否则这种不规范的载荷会一直存在，没人知道该去改上游。
            if (aiValidation.get("pass") instanceof String) {
                warnings.add("报告 pass 字段是字符串（兼容模式已接受），建议上游改为布尔值");
            }
            // 母稿缺板块 = 拆出来的三篇都会缺内容，属于结构性硬伤
            List<String> missing = asStringList(aiValidation.get("missing"));
            if (!missing.isEmpty()) {
                blockers.add("母稿缺少板块：" + join(missing));
            }
            // 正文引用了、但参考文献里没有的编号。
            //
            // Python 侧一直在算这个字段（`pipeline_v32.py:1607`），但它既不进
            // `pass`，这里也不读 —— 结果就是**引用错位一路走到"可发布"**，
            // 只在控制台打一行提示。读者会看到不存在的参考文献，是内容错误。
            // 旧载荷没有这个字段时 `asStringList` 返回空表，行为不变。
            List<String> refMissing = asStringList(aiValidation.get("reference_missing"));
            if (!refMissing.isEmpty()) {
                blockers.add("正文引用了不存在的参考文献编号：" + join(refMissing));
            }
            for (String e : asStringList(aiValidation.get("structure_errors"))) {
                blockers.add("结构问题：" + e);
            }
            // 图表块解析失败时前端会退化成一段裸露的反引号文本，不能算"可发布"
            for (String e : asStringList(aiValidation.get("chart_errors"))) {
                blockers.add("图表问题：" + e);
            }
            for (String w : asStringList(aiValidation.get("chart_warnings"))) {
                warnings.add("图表提醒：" + w);
            }
            if (Boolean.FALSE.equals(pass) && missing.isEmpty()
                    && asStringList(aiValidation.get("structure_errors")).isEmpty()
                    && asStringList(aiValidation.get("chart_errors")).isEmpty()) {
                warnings.add("AI 侧格式校验未通过，原因未细分");
            }
        }

        boolean claimReviewRequired = aiValidation != null
                && Boolean.TRUE.equals(asBoolean(aiValidation.get("claim_requires_review")));
        if (claimReviewRequired) {
            warnings.add("核心论断仍待审核；格式通过不代表证据与医学内容通过");
        }
        // 必须和上面的 pass 用同一个解析结果。之前这里直接用原始值比较，
        // 上游传字符串 "true" 时这里判 false、上面判 true —— 同一份数据两套结论，
        // 文章会被莫名降级到待审，提示还写着"AI 校验缺失"，误导审核人。
        boolean aiChecksPassed = Boolean.TRUE.equals(passValue);
        if (!aiChecksPassed) warnings.add("AI 校验缺失、格式异常或未通过，必须人工复核");
        int score = validation != null ? validation.score : 0;
        String status;
        if (!blockers.isEmpty()) {
            status = STATUS_REJECTED;
        } else if (claimReviewRequired || !aiChecksPassed) {
            status = STATUS_REVIEW;
        } else if (score < MIN_SCORE) {
            status = STATUS_REVIEW;
            warnings.add("质量分 " + score + " 低于 " + MIN_SCORE + "，需人工复核");
        } else {
            status = STATUS_PUBLISHED;
        }

        // ---- 技术状态四态（S2.1）----
        // 关键区分：blockers 非空 = 确定有问题 → failed；
        // aiValidation 为 null 或 pass 字段缺失/类型异常 = 检查没跑成 → error；
        // pass == false = 检查跑了但结论不通过 → failed。
        //
        // 注意 score < MIN_SCORE 在这里是 passed —— 分数低不是技术失败，
        // 按契约它只是"值得人看一眼"，不该否决人工审核的资格。
        // 这正是当前实现最需要修正的地方（旧逻辑拿它当审核放行的硬前置）。
        String technicalStatus;
        if (!blockers.isEmpty()) {
            technicalStatus = TECH_FAILED;
        } else if (aiValidation == null) {
            technicalStatus = TECH_ERROR;
        } else {
            Boolean pass = asBoolean(aiValidation.get("pass"));
            if (pass == null) {
                technicalStatus = TECH_ERROR;
            } else if (!pass.booleanValue()) {
                technicalStatus = TECH_FAILED;
            } else {
                technicalStatus = TECH_PASSED;
            }
        }

        return new Decision(status, technicalStatus, score, blockers, warnings);
    }

    /**
     * 三类问题按"硬阻断"处理，判据来自 ArticleSplitUtil.validate 的错误文案前缀：
     *   敏感话术（治愈/根治/秘方）→ 安全风险
     *   异常数值（超出单位合理范围的数）→ 事实风险
     *   参考文献不足 → 溯源风险
     * 字数异常只影响可读性，进 warnings，交人工判断。
     */
    static boolean isHardBlock(String err) {
        if (err == null) return false;
        return err.startsWith("敏感话术") || err.startsWith("异常数值") || err.startsWith("参考文献不足");
    }

    /**
     * 解析布尔字段。
     *
     * **只认 true/false**（忽略大小写）。其他字符串一律返回 null。
     *
     * 不能用 {@code Boolean.valueOf(s)} —— 它对任何非 "true" 的字符串都返回 false，
     * 于是 "yes"、"1"、"PASS" 这些会被当成"检查明确不通过"（failed），
     * 而实际上我们根本不知道它想表达什么，应该算"检查没跑成"（error）。
     * 这两种状态对用户的意义完全不同：一个要改内容，一个要重跑检查。
     */
    private static Boolean asBoolean(Object o) {
        if (o instanceof Boolean) return (Boolean) o;
        if (o instanceof String) {
            String v = ((String) o).trim();
            if ("true".equalsIgnoreCase(v)) return Boolean.TRUE;
            if ("false".equalsIgnoreCase(v)) return Boolean.FALSE;
            return null;
        }
        return null;
    }

    @SuppressWarnings("unchecked")
    private static List<String> asStringList(Object o) {
        List<String> out = new ArrayList<String>();
        if (o instanceof List) {
            for (Object item : (List<Object>) o) {
                if (item != null) out.add(String.valueOf(item));
            }
        } else if (o != null) {
            out.add(String.valueOf(o));
        }
        return out;
    }

    private static String join(List<String> items) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < items.size(); i++) {
            if (i > 0) sb.append("、");
            sb.append(items.get(i));
        }
        return sb.toString();
    }
}
