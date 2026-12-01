package com.health.util;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 发布闸门契约测试（2026-10-23，W-21）。
 *
 * 背景：改造前 {@code saveOneVersion} 写死 status="published"，
 * 质量分只进响应体、不参与决策 —— 也就是说**生成完成就等于公开**。
 *
 * 这组用例钉住三条线：
 *   1. 安全/数值/溯源类问题必须阻断（rejected），不能被"结构写得漂亮"抵消；
 *   2. 只是字数或图表提醒的，不该卡住发布；
 *   3. 低分（< 60）进人工复核，而不是直接上线。
 *
 * 反面断言同样重要：`图表提醒` 若被误判成阻断，人工队列会被噪音淹没。
 */
class ArticlePublishGateTest {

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

    @Test
    @DisplayName("全部通过 → published")
    void cleanShouldPublish() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), aiValidation("pass", true));
        assertEquals(ArticlePublishGate.STATUS_PUBLISHED, d.getStatus());
        assertTrue(d.getBlockers().isEmpty());
        assertTrue(d.isPublished());
    }

    @Test
    @DisplayName("敏感话术 → rejected（安全风险不能被分数抵消）")
    void riskyWordingBlocks() {
        ArticlePublishGate.Decision d =
                ArticlePublishGate.evaluate(result(75, "敏感话术：根治"), null);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
        assertTrue(d.isRejected());
        assertTrue(d.getBlockers().get(0).contains("敏感话术"));
    }

    @Test
    @DisplayName("异常数值 → rejected")
    void abnormalValueBlocks() {
        ArticlePublishGate.Decision d =
                ArticlePublishGate.evaluate(result(90, "异常数值：9999 mg"), null);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
    }

    @Test
    @DisplayName("参考文献不足 → rejected（无法溯源）")
    void missingRefsBlocks() {
        ArticlePublishGate.Decision d =
                ArticlePublishGate.evaluate(result(85, "参考文献不足3条"), null);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
    }

    @Test
    @DisplayName("字数异常只是提醒，不阻断")
    void lengthWarningDoesNotBlock() {
        ArticlePublishGate.Decision d =
                ArticlePublishGate.evaluate(result(85, "深度文字数120异常"), aiValidation("pass", true));
        assertEquals(ArticlePublishGate.STATUS_PUBLISHED, d.getStatus());
        assertFalse(d.getWarnings().isEmpty());
    }

    @Test
    @DisplayName("分数低于 60 → pending_review")
    void lowScoreGoesToReview() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(45), null);
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
        assertFalse(d.isPublished());
    }

    @Test
    @DisplayName("AI 侧图表解析失败 → rejected（前端会退化成裸露文本）")
    void chartErrorsBlock() {
        Map<String, Object> ai = aiValidation(
                "pass", Boolean.FALSE,
                "chart_errors", Arrays.asList("图表 1：缺 source（数据出处）"),
                "chart_warnings", new ArrayList<String>());
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
        assertTrue(d.getBlockers().get(0).contains("图表"));
    }

    @Test
    @DisplayName("母稿缺板块 → rejected（三篇都会缺内容）")
    void missingSectionsBlock() {
        Map<String, Object> ai = aiValidation(
                "pass", Boolean.FALSE,
                "missing", Arrays.asList("【#DEBATE_ZONE_BEGIN#】"),
                "chart_errors", new ArrayList<String>(),
                "structure_errors", new ArrayList<String>());
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
        assertTrue(d.getBlockers().get(0).contains("缺少板块"));
    }

    @Test
    @DisplayName("只有图表提醒 → 仍然发布，提醒记录下来")
    void chartWarningsOnlyStillPublish() {
        Map<String, Object> ai = aiValidation(
                "pass", Boolean.TRUE,
                "chart_errors", new ArrayList<String>(),
                "chart_warnings", Arrays.asList("bar 图建议写 unit"));
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertEquals(ArticlePublishGate.STATUS_PUBLISHED, d.getStatus());
        assertTrue(d.getWarnings().stream().anyMatch(w -> w.contains("图表提醒")));
    }

    @Test
    @DisplayName("AI 侧校验未过但没给出细分原因 → 待审")
    void unspecifiedAiFailureRequiresReview() {
        Map<String, Object> ai = aiValidation("pass", Boolean.FALSE);
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(80), ai);
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
        assertFalse(d.getWarnings().isEmpty());
    }

    @Test
    @DisplayName("AI 侧结果为空（导入路径）不抛异常")
    void nullAiValidationIsSafe() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), null);
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
    }

    @Test
    void coreClaimReviewOverridesCleanTechnicalScore() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100),
                aiValidation("pass", true, "claim_requires_review", true));
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
        assertFalse(d.isPublished());
        assertTrue(d.getWarnings().stream().anyMatch(w -> w.contains("核心论断")));
    }

    @Test
    void explicitFalseClaimFlagPreservesExistingPolicy() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100),
                aiValidation("pass", true, "claim_requires_review", "false"));
        assertEquals(ArticlePublishGate.STATUS_PUBLISHED, d.getStatus());
    }

    @Test
    void hardFailureStillRejectsWhenClaimsNeedReview() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100, "敏感话术：根治"),
                aiValidation("pass", true, "claim_requires_review", true));
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
    }

    @Test
    void stringTrueClaimFlagAlsoRequiresReview() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100),
                aiValidation("pass", true, "claim_requires_review", "true"));
        assertEquals(ArticlePublishGate.STATUS_REVIEW, d.getStatus());
    }
    @Test void malformedOrMissingPassCannotPublish() {
        // 注意：字符串 "true" 已从这份"畸形值"名单里移除。
        // 方案 T1 要求「为了兼容现有生产者，可显式接受字符串 true/false 并记录
        // compatibility_warning」—— 所以它现在是**被接受的合法输入**，
        // 只是会留一条兼容标记（见 stringTrueIsAcceptedWithWarning）。
        // 仍然不能发布的是：缺失、明确 false、数字、结构化对象。
        for (Object value : new Object[]{null, "false", 1, new ArrayList<Object>()}) {
            assertEquals(ArticlePublishGate.STATUS_REVIEW,
                    ArticlePublishGate.evaluate(result(100), aiValidation("pass", value)).getStatus(),
                    "畸形值 " + value + " 不能放行发布");
        }
    }

    // ---------------------------------------------------------------- 布尔解析（2026-10-27）

    @Test
    @DisplayName("pass 是字符串 \"true\" → 识别为通过，并记兼容标记")
    void stringTrueIsAcceptedWithWarning() {
        ArticleSplitUtil.ValidationResult v = result(90);
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(v, aiValidation("pass", "true"));

        assertNotEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus(),
                "字符串 true 不该被当成\"检查没跑成\"");
        assertTrue(d.getWarnings().stream().anyMatch(w -> w.contains("兼容模式")),
                "接受不规范载荷时必须留痕，否则上游永远不知道要改：" + d.getWarnings());
    }

    @Test
    @DisplayName("pass 是未知字符串 \"yes\" → 视为 error，不是 failed")
    void unknownStringIsErrorNotFailed() {
        // Boolean.valueOf("yes") 会返回 false —— 那等于说"检查明确不通过"，
        // 让人去改内容；实际上我们不知道它想表达什么，应该是"检查没跑成"。
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(90), aiValidation("pass", "yes"));
        assertEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus(),
                "未知字符串应视为检查未完成，而不是检查不通过");
    }

    @Test
    @DisplayName("pass 是数字 1 → 视为 error（不猜测）")
    void numberIsError() {
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(90), aiValidation("pass", 1));
        assertEquals(ArticlePublishGate.TECH_ERROR, d.getTechnicalStatus());
    }

    @Test
    @DisplayName("字符串 \"true\" 与布尔 true 得出相同的技术状态（不能两套口径）")
    void stringAndBooleanAgree() {
        ArticlePublishGate.Decision byBool = ArticlePublishGate.evaluate(result(90), aiValidation("pass", Boolean.TRUE));
        ArticlePublishGate.Decision byStr = ArticlePublishGate.evaluate(result(90), aiValidation("pass", "true"));
        assertEquals(byBool.getTechnicalStatus(), byStr.getTechnicalStatus());
        assertEquals(byBool.getStatus(), byStr.getStatus(),
                "同一份语义的载荷不能因为类型不同走到不同状态");
    }
    // ================= 引用编号（2026-10-31 补） =================
    //
    // 背景：Python 侧 `pipeline_v32.py:1607` 算了 `reference_missing`
    // （正文引用了、但参考文献里没有的编号），可它既不进 `pass`，
    // 闸门也不读 —— 只在控制台打一行提示。也就是说**引用错位不会阻断发布**。
    //
    // 下面三条：先复现"拦不住"，再钉住修复后的行为，最后保证旧载荷不被误伤。

    @Test
    @DisplayName("正文引用了不存在的参考文献编号 → 阻断发布，不能只打印")
    void missingReferenceBlocksPublish() {
        Map<String, Object> ai = aiValidation("pass", Boolean.TRUE,
                "reference_missing", Arrays.asList(4, 7));
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus(),
                "引用编号对不上是内容错误，必须阻断");
        assertTrue(d.getBlockers().toString().contains("参考文献编号"),
                "阻断原因要说清是引用问题：" + d.getBlockers());
    }

    @Test
    @DisplayName("reference_missing 为空 → 不误伤")
    void emptyReferenceMissingDoesNotBlock() {
        Map<String, Object> ai = aiValidation("pass", Boolean.TRUE,
                "reference_missing", new ArrayList<Object>());
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertNotEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus());
    }

    @Test
    @DisplayName("旧载荷没有 reference_missing 字段 → 行为不变（兼容）")
    void legacyPayloadWithoutReferenceMissing() {
        Map<String, Object> ai = aiValidation("pass", Boolean.TRUE);
        ArticlePublishGate.Decision d = ArticlePublishGate.evaluate(result(100), ai);
        assertNotEquals(ArticlePublishGate.STATUS_REJECTED, d.getStatus(),
                "没有这个字段的历史载荷不能被新规则拦住");
    }
}
