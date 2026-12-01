package com.health.util;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 技术检查四态（S2.1，2026-10-26）。
 *
 * 背景：旧实现把「技术检查结论」和「专业审核结论」挤在同一个 {@code status} 里，
 * 而且审核动作把 {@code gateStatus == published} 当成放行前提。后果：
 *
 * 1. **分数 55 的稿子过不了审** —— 它被判定为 {@code pending_review}，
 *    而审核通过要求 {@code published}。可它恰恰是最需要人判断的那一类。
 * 2. **「检查没跑成」和「检查不通过」混在一起** —— AI 报告缺失时也归进
 *    {@code pending_review}，人工队列里分不清"要改内容"还是"要重跑检查"。
 *
 * 这组用例钉住新拆出来的四态口径。注意此时**旧 status 的语义一个字没改**，
 * 只是并行多存一个维度（A+B 块不改准入行为）。
 */
class ArticlePublishGateTechnicalStatusTest {

    private static ArticleSplitUtil.ValidationResult result(int score, String... errors) {
        List<String> list = new ArrayList<String>(Arrays.asList(errors));
        boolean passed = list.isEmpty() && score >= ArticlePublishGate.MIN_SCORE;
        return new ArticleSplitUtil.ValidationResult(passed, score, list);
    }

    private static Map<String, Object> aiValidation(Object... kv) {
        Map<String, Object> map = new LinkedHashMap<String, Object>();
        for (int i = 0; i + 1 < kv.length; i += 2) {
            map.put(String.valueOf(kv[i]), kv[i + 1]);
        }
        return map;
    }

    // ---------------------------------------------------------------- passed

    @Test
    @DisplayName("全部通过 → technical=passed")
    void cleanIsPassed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), aiValidation("pass", true));
        assertEquals(ArticlePublishGate.TECH_PASSED, d.getTechnicalStatus());
        assertTrue(d.canEnterReview());
    }

    @Test
    @DisplayName("低分（55）→ technical 仍是 passed，只是旧 status 进待审")
    void lowScoreIsStillTechnicallyPassed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(55), aiValidation("pass", true));

        // 旧字段保持原语义：低分进人工复核
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
        // 新字段：分数低不是技术失败 —— 这是本次拆分的核心修正
        assertEquals(ArticlePublishGate.TECH_PASSED, d.getTechnicalStatus(),
                "低分只表示值得人看，不表示技术不过");
        assertTrue(d.canEnterReview(), "低分稿件必须允许进入专业审核，否则最需要人判断的稿子反而过不了审");
    }

    @Test
    @DisplayName("核心论断待审 → technical=passed（那是审核范畴，不是技术问题）")
    void claimReviewRequiredIsTechnicallyPassed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(
                result(100), aiValidation("pass", true, "claim_requires_review", true));
        assertEquals(ArticlePublishGate.TECH_PASSED, d.getTechnicalStatus());
        assertTrue(d.canEnterReview());
    }

    // ---------------------------------------------------------------- failed

    @Test
    @DisplayName("硬阻断（敏感话术）→ technical=failed")
    void blockersMeanFailed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(
                result(100, "敏感话术：根治"), aiValidation("pass", true));
        assertEquals(ArticlePublishGate.TECH_FAILED, d.getTechnicalStatus());
        assertFalse(d.canEnterReview(), "技术失败的稿件应先改内容，不能进入专业审核");
    }

    @Test
    @DisplayName("AI 明确判不通过（pass=false）→ technical=failed")
    void aiExplicitFailIsFailed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), aiValidation("pass", false));
        assertEquals(ArticlePublishGate.TECH_FAILED, d.getTechnicalStatus());
        assertFalse(d.canEnterReview());
    }

    // ----------------------------------------------------------------- error

    @Test
    @DisplayName("AI 报告缺失 → technical=error（不是 failed，也不是 passed）")
    void missingAiReportIsError() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), null);
        assertEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus());
        assertFalse(d.canEnterReview(), "检查没跑成时不能进入审核，应先重跑");
    }

    @Test
    @DisplayName("AI 报告里没有 pass 字段 → technical=error")
    void missingPassFieldIsError() {
        // 用真实的空 List（Jackson 反序列化 JSON 数组的结果），不要传字符串 "[]"
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(
                result(100), aiValidation("chart_errors", new ArrayList<String>()));
        assertEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus());
        assertTrue(d.getBlockers().isEmpty(), "空错误列表不该产生阻断项");
    }

    @Test
    @DisplayName("已知宽松处理：chart_errors 传字符串 \"[]\" 会被当成一个错误项")
    void stringArrayIsTreatedAsSingleError() {
        // asStringList 对非 List 值走 `out.add(String.valueOf(o))`，本意是容忍
        // AI 返回单个字符串。副作用是 "" 或 "[]" 这种"空"值也会变成一个阻断项。
        // 真实链路里 Jackson 会反序列化成 List，所以这里记录的是既有行为，
        // 不在 A+B 块里改（改了会动判定结果）。待 C 块评估是否收紧。
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(
                result(100), aiValidation("chart_errors", "[]"));
        assertEquals(ArticlePublishGate.TECH_FAILED, d.getTechnicalStatus());
        assertEquals(1, d.getBlockers().size());
        assertTrue(d.getBlockers().get(0).contains("图表问题"));
    }

    @Test
    @DisplayName("pass 字段类型异常（对象）→ technical=error")
    void wrongTypePassIsError() {
        Map<String, Object> weird = new LinkedHashMap<String, Object>();
        weird.put("pass", new Object());
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), weird);
        assertEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus());
    }

    @Test
    @DisplayName("pass 是字符串 \"true\" 也能识别（AI 侧偶发返回字符串）")
    void stringTrueIsAccepted() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), aiValidation("pass", "true"));
        assertEquals(ArticlePublishGate.TECH_PASSED, d.getTechnicalStatus());
    }

    // ---------------------------------------------------------------- 一致性

    @Test
    @DisplayName("technical=failed 与旧 status=rejected 保持一致（兼容窗口内不打架）")
    void failedAlignsWithRejected() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(
                result(100, "异常数值"), aiValidation("pass", true));
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
        assertEquals(ArticlePublishGate.TECH_FAILED, d.getTechnicalStatus());
    }

    @Test
    @DisplayName("旧 status=published 时 technical 必然是 passed")
    void publishedImpliesPassed() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), aiValidation("pass", true));
        assertTrue(d.isPublished());
        assertEquals(ArticlePublishGate.TECH_PASSED, d.getTechnicalStatus());
    }

    @Test
    @DisplayName("未完成或未知技术状态不能进入审核")
    void incompleteOrUnknownCannotEnterReview() {
        for (String status : new String[] { null, "", "not_run", "unexpected", "PASSED" }) {
            ArticlePublishGate.Decision decision = new ArticlePublishGate.Decision(
                    ArticlePublishGate.STATUS_REVIEW, status, 90, null, null);
            assertFalse(decision.canEnterReview(), "must reject status: " + status);
        }
    }
}
