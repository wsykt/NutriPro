package com.health.service;

import com.health.entity.Article;
import com.health.repository.ArticleGenerationRunRepository;
import com.health.repository.ArticleRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 文章公开读取路径的可见性契约测试（2026-10-23，W-21 收尾）。
 *
 * 背景：发布闸门（ArticlePublishGate）能把 pending_review / rejected 的文章挡在
 * 列表外，但"按分类取 / 按话题取 / 按主题组取 / 相关推荐"这四个入口原来直接用
 * 不带 status 条件的派生查询，被拦下的文章仍能从这些路径漏出去——闸门等于只装了
 * 一半。现在这四个入口统一走 status='published' 的查询。
 *
 * 这组用例不连数据库，钉住的是"调用了哪个查询"这一契约：
 * 公开 getter 必须用带 published 过滤的查询，且不得再用不过滤状态的旧查询。
 * （旧查询仍保留给主题查重与自纠错收集——那些场景必须看到全部状态。）
 */
@DisplayName("文章公开读取路径测试")
class ArticleVisibilityTest {

    @Mock
    private ArticleRepository articleRepository;

    @Mock
    private ArticleGenerationRunRepository generationRunRepository;

    @Mock
    private AiChatClientService aiChatClientService;

    @InjectMocks
    private ArticleService articleService;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
    }

    @Test
    @DisplayName("分类入口只读 published")
    void categoryPathOnlyReadsPublished() {
        articleService.getArticlesByCategory("运动营养");
        verify(articleRepository).findPublishedByCategory("运动营养");
        verify(articleRepository, never()).findByCategoryOrderByCreatedAtDesc(anyString());
    }

    @Test
    @DisplayName("话题入口只读 published")
    void topicPathOnlyReadsPublished() {
        articleService.getArticlesByTopic("老年补钙");
        verify(articleRepository).findPublishedByTopic("老年补钙");
        verify(articleRepository, never()).findByTopicOrderByCreatedAtDesc(anyString());
    }

    @Test
    @DisplayName("主题组三版切换只读 published")
    void topicGroupPathOnlyReadsPublished() {
        articleService.getArticlesByTopicGroup("tg-cal");
        verify(articleRepository).findPublishedByTopicGroupId("tg-cal");
        verify(articleRepository, never()).findByTopicGroupIdOrderByLengthTypeAsc(anyString());
    }

    @Test
    @DisplayName("相关推荐只推荐 published 的版本")
    void relatedPathOnlyRecommendsPublished() {
        Article a1 = new Article();
        a1.setId(1);
        Article a2 = new Article();
        a2.setId(2);
        when(articleRepository.findPublishedByTopicGroupId("tg-cal"))
                .thenReturn(new ArrayList<Article>(Arrays.asList(a1, a2)));

        List<Article> related = articleService.getRelatedArticles("tg-cal", 1);

        assertEquals(1, related.size());
        assertEquals(Integer.valueOf(2), related.get(0).getId());
        verify(articleRepository, never()).findByTopicGroupIdOrderByLengthTypeAsc(anyString());
    }
    @Test
    void hiddenDetailIsNotReturnedOrCountedAsAView() {
        for (String status : Arrays.asList("pending_review", "rejected", "draft", null)) {
            Article hidden = new Article(); hidden.setId(74); hidden.setStatus(status); hidden.setViewsCount(3);
            when(articleRepository.findById(74)).thenReturn(java.util.Optional.of(hidden));
            org.junit.jupiter.api.Assertions.assertNull(articleService.getArticleByIdWithView(74));
            assertEquals(Integer.valueOf(3), hidden.getViewsCount());
        }
        verify(articleRepository, never()).save(org.mockito.ArgumentMatchers.any());
    }

    @Test
    void publishedDetailAndExplicitAdminPreviewRemainAvailable() {
        Article article = new Article(); article.setId(74); article.setStatus("published");
        when(articleRepository.findById(74)).thenReturn(java.util.Optional.of(article));
        assertEquals(article, articleService.getArticleByIdWithView(74));
        assertEquals(Integer.valueOf(1), article.getViewsCount());
        article.setStatus("pending_review");
        assertEquals(article, articleService.getArticleByIdWithView(74, true));
        assertEquals(Integer.valueOf(2), article.getViewsCount());
    }

}
