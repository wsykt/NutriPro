package com.health.service;

import com.health.entity.Article;
import com.health.entity.ArticleGenerationRun;
import com.health.repository.ArticleGenerationRunRepository;
import com.health.repository.ArticleRepository;
import com.health.util.ArticlePublishGate;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 纠错重生成的发布闸门回归测试（2026-10-23，W-21 收尾）。
 *
 * 背景：{@code regenerateWithCorrection} 曾是绕过闸门的后门——它直接覆盖
 * 三篇正文却不碰 status，一篇已被 rejected 的文章会因"重新生成过一次"
 * 重新变得对外可见，且这次判定没有留痕。改造后与 generateAndSave 同一口径，
 * 并写一条 source=regenerate-correction 的生成记录。
 *
 * 这组用例钉住三件事：
 *   1. AI 侧图表解析失败 → 三篇全部 rejected（证明 aiValidation 真的被消费：
 *      若仍走只返回正文的旧接口，chart_errors 不可见，状态会是 published）；
 *   2. 校验全通过 → published，行为不退化成"永远待审"；
 *   3. 三档篇幅全部超限（纯字数问题）→ pending_review，而不是照常公开。
 */
@DisplayName("纠错重生成发布闸门测试")
class ArticleServiceRegenerateGateTest {

    @Mock
    private ArticleRepository articleRepository;

    @Mock
    private ArticleGenerationRunRepository generationRunRepository;

    @Mock
    private AiChatClientService aiChatClientService;

    @InjectMocks
    private ArticleService articleService;

    private static final String TOPIC = "增肌期蛋白质摄入指南";
    private static final String PERSONA = "健身人群";

    /** 同主题三篇，初始都是 published——模拟"已经在线上"的文章被重新生成 */
    private List<Article> sameGroup;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);

        Article original = new Article();
        original.setId(1);
        original.setTopic(TOPIC);
        original.setAudience(PERSONA);
        original.setTopicGroupId("tg-1");

        sameGroup = new ArrayList<Article>();
        String[] types = {"short", "medium", "long"};
        for (int i = 0; i < types.length; i++) {
            Article a = new Article();
            a.setId(10 + i);
            a.setLengthType(types[i]);
            a.setTopicGroupId("tg-1");
            a.setStatus("published");
            sameGroup.add(a);
        }

        when(articleRepository.findById(anyInt())).thenReturn(Optional.of(original));
        when(articleRepository.findByTopicGroupIdOrderByLengthTypeAsc("tg-1")).thenReturn(sameGroup);
        when(articleRepository.save(any(Article.class))).thenAnswer(inv -> inv.getArgument(0));
        when(generationRunRepository.save(any(ArticleGenerationRun.class))).thenAnswer(inv -> {
            ArticleGenerationRun run = (ArticleGenerationRun) inv.getArgument(0);
            run.setId(777);
            return run;
        });
    }

    // ========== 母稿构造 ==========

    /** 纯中文填充，规避数值/敏感词/表格/机制关键词等无关校验分支 */
    private static String pad(int n) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < n; i++) {
            sb.append('肌');
        }
        return sb.toString();
    }

    /**
     * 按 15 标记母稿格式拼一篇合法草稿。
     * 篇幅窗口对齐 ArticleSplitUtil.validate：
     * 速读=引言60+共识+结论、深度文=+拓展、综述文=+争议，均需落在 50~900 / 300~2500 / 500~4000。
     */
    private static String motherDraft(int common, int deep, int debate) {
        return "【#META#】\n"
                + "标题：增肌期蛋白质摄入指南\n"
                + "人群标签：健身人群\n"
                + "分类：运动营养\n\n"
                + "【#ALL_INTRO#】\n" + pad(60) + "\n\n"
                + "【#SUMMARY_FAST#】\n速读卡摘要\n\n"
                + "【#SUMMARY_DEEP#】\n深度文摘要\n\n"
                + "【#SUMMARY_ALL#】\n综述摘要\n\n"
                + "【#COMMON_BEGIN#】\n" + pad(common) + "\n【#COMMON_END#】\n\n"
                + "【#DEEP_PLUS_BEGIN#】\n" + pad(deep) + "\n【#DEEP_PLUS_END#】\n\n"
                + "【#DEBATE_ZONE_BEGIN#】\n" + pad(debate) + "\n【#DEBATE_ZONE_END#】\n\n"
                + "【#CONCLUDE_FAST#】\n速读结论\n\n"
                + "【#CONCLUDE_DEEP#】\n深度结论\n\n"
                + "【#CONCLUDE_ALL#】\n综述结论\n\n"
                + "【#REF_LIST#】\n"
                + "[1] 中国居民膳食指南2022\n"
                + "[2] WHO 蛋白质与氨基酸要求技术报告\n"
                + "[3] 中国食物成分表标准版第6版\n";
    }

    /** AI 服务完整响应：正文 + validation + tokens（闸门只认这个完整结构） */
    private Map<String, Object> aiData(String draft, Map<String, Object> validation) {
        Map<String, Object> data = new LinkedHashMap<String, Object>();
        data.put("response", draft);
        data.put("validation", validation);
        data.put("mode", "pipeline_v32");

        Map<String, Object> local = new LinkedHashMap<String, Object>();
        local.put("total", 100);
        local.put("model", "qwen2.5-7b-local");
        Map<String, Object> cloud = new LinkedHashMap<String, Object>();
        cloud.put("total", 200);
        cloud.put("model", "deepseek-flash");
        Map<String, Object> tokens = new LinkedHashMap<String, Object>();
        tokens.put("local", local);
        tokens.put("cloud", cloud);
        data.put("tokens", tokens);
        return data;
    }

    private Map<String, Object> validation(boolean pass, List<String> chartErrors) {
        Map<String, Object> v = new LinkedHashMap<String, Object>();
        v.put("pass", Boolean.valueOf(pass));
        v.put("chart_errors", chartErrors != null ? chartErrors : new ArrayList<String>());
        v.put("chart_warnings", new ArrayList<String>());
        v.put("missing", new ArrayList<String>());
        v.put("structure_errors", new ArrayList<String>());
        return v;
    }

    // ========== 用例 ==========

    @Test
    @DisplayName("AI 侧图表解析失败 → 三篇全部 rejected，且留痕（曾经的闸门后门）")
    void chartErrorRejectsAllThreeVersions() {
        when(aiChatClientService.generateArticleMotherDraftPayload(TOPIC, PERSONA))
                .thenReturn(aiData(motherDraft(300, 700, 300),
                        validation(false, Arrays.asList("图表 1：缺 source（数据出处）"))));

        Map<String, Object> result = articleService.regenerateWithCorrection(1);

        assertEquals(ArticlePublishGate.STATUS_REJECTED, result.get("status"));
        assertTrue(String.valueOf(result.get("message")).contains("阻断发布"));
        for (Article a : sameGroup) {
            assertEquals(ArticlePublishGate.STATUS_REJECTED, a.getStatus());
            assertEquals(Integer.valueOf(777), a.getGenerationRunId());
        }

        // 留痕与首次生成可区分：source=regenerate-correction，blockers 带图表原因
        ArgumentCaptor<ArticleGenerationRun> captor = ArgumentCaptor.forClass(ArticleGenerationRun.class);
        verify(generationRunRepository).save(captor.capture());
        ArticleGenerationRun run = captor.getValue();
        assertEquals("regenerate-correction", run.getSource());
        assertEquals("rejected", run.getDecision());
        assertTrue(run.getBlockersJson().contains("图表"));
        assertTrue(run.getAiValidationJson().contains("chart_errors"));
    }

    @Test
    @DisplayName("校验全通过 → 三篇 published（不退化成永远待审）")
    void cleanRegeneratePublishes() {
        when(aiChatClientService.generateArticleMotherDraftPayload(anyString(), anyString()))
                .thenReturn(aiData(motherDraft(300, 700, 300), validation(true, null)));

        Map<String, Object> result = articleService.regenerateWithCorrection(1);

        assertEquals(ArticlePublishGate.STATUS_PUBLISHED, result.get("status"));
        for (Article a : sameGroup) {
            assertEquals(ArticlePublishGate.STATUS_PUBLISHED, a.getStatus());
            assertEquals(Integer.valueOf(777), a.getGenerationRunId());
        }
        // 证明走的是带 validation 的完整接口，而不是只返回正文的旧包装
        verify(aiChatClientService).generateArticleMotherDraftPayload(TOPIC, PERSONA);
    }

    @Test
    @DisplayName("三档篇幅全部超限（纯字数问题）→ pending_review，不照常公开")
    void overLengthGoesToReview() {
        // 共识 3000 字：速读 3064>900、深度文 3764>2500、综述文 4064>4000，三次 -15 共 55 分
        when(aiChatClientService.generateArticleMotherDraftPayload(anyString(), anyString()))
                .thenReturn(aiData(motherDraft(3000, 700, 300), validation(true, null)));

        Map<String, Object> result = articleService.regenerateWithCorrection(1);

        assertEquals(ArticlePublishGate.STATUS_REVIEW, result.get("status"));
        assertTrue(String.valueOf(result.get("message")).contains("人工复核"));
        for (Article a : sameGroup) {
            assertEquals(ArticlePublishGate.STATUS_REVIEW, a.getStatus());
        }
    }

    @Test
    @DisplayName("重新生成的正文确实覆盖了旧内容（不是只改状态）")
    void contentIsReplaced() {
        String draft = motherDraft(300, 700, 300);
        when(aiChatClientService.generateArticleMotherDraftPayload(anyString(), anyString()))
                .thenReturn(aiData(draft, validation(true, null)));

        articleService.regenerateWithCorrection(1);

        for (Article a : sameGroup) {
            assertTrue(a.getContent().length() > 0, "内容不应为空");
            assertTrue(a.getContent().indexOf("肌") >= 0, "内容应来自新母稿");
            assertTrue(a.getSummary() != null && a.getSummary().length() > 0, "摘要应同步更新");
        }
        // 参考文献与分类从新母稿的 META / REF_LIST 提取
        assertTrue(sameGroup.get(0).getSourcesJson().contains("中国食物成分表"));
        assertEquals("运动营养", sameGroup.get(0).getCategory());
    }
}
