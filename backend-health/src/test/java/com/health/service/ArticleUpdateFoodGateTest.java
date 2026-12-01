package com.health.service;

import com.health.entity.Article;
import com.health.entity.Food;
import com.health.repository.ArticleRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 人工编辑路径的食物口径门禁（docs/351）。
 *
 * <p>背景：docs/350 把来源回查装在了候选发布链（publish）上，但
 * {@code PUT /api/articles/{id}} 与 {@code PUT /api/admin/articles/{id}} 都直接调
 * {@code updateArticle}，可以整篇覆盖已发布正文且**完全不查 food 表** ——
 * 门禁刚装上就有现成的绕道。这组用例钉住四件事：</p>
 * <ol>
 *   <li>改出未批 / 已撤回食物 → 409，且文章一个字节都没写；</li>
 *   <li>正文图表的食物引用解析不出来 → fail-closed，不当作"没有食物引用"；</li>
 *   <li>"只传 status: published" 不能绕过（会把已有的带图正文直接推上线）；</li>
 *   <li>正向路径不被误伤：正常正文能改，只改标题也能改。</li>
 * </ol>
 */
class ArticleUpdateFoodGateTest {

    private ArticleRepository articleRepository;
    private FoodRepository foodRepository;
    private ArticleService service;

    @BeforeEach
    void setUp() {
        articleRepository = mock(ArticleRepository.class);
        foodRepository = mock(FoodRepository.class);
        service = new ArticleService();
        // ArticleService 是字段注入；这里只装配 updateArticle 这条路径真正用到的两个依赖。
        set(service, "articleRepository", articleRepository);
        set(service, "foodSourceGuard", new FoodSourceGuard(foodRepository));
        when(articleRepository.save(any(Article.class))).thenAnswer(inv -> inv.getArgument(0));
    }

    // ---------------------------------------------------------------- 夹具

    private Article article(String status, String content) {
        Article a = new Article();
        a.setId(74);
        a.setTitle("标题");
        a.setLengthType("medium");
        a.setContent(content);
        a.setContentMedium(content);
        a.setStatus(status);
        a.setContentRevision(2);
        return a;
    }

    private Food food(int id, String basisStatus) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName("夹具食物" + id);
        f.setBasisReviewStatus(basisStatus);
        return f;
    }

    /** 正文里的食物图表块（与 ai_service 生成侧同格式）。 */
    private String chart(String foodIds) {
        return "开头一句。\n```chart\ntype: bar\ntitle: 蛋白质对比\nunit: g\nbasis: 每100克可食部\n"
                + "source: 食物数据库\ndataset_id: food-dataset:test\nnutrient: protein\n"
                + "food_ids: " + foodIds + "\n菠菜 | 2.6\n米饭 | 2.6\n```\n结尾一句。";
    }

    private Article details(String content, String status) {
        Article d = new Article();
        d.setContent(content);
        d.setStatus(status);
        return d;
    }

    // ---------------------------------------------------------------- 拦截

    @Test
    @DisplayName("已发布文章改出 pending 食物 → 409 FOOD_BASIS_PENDING，文章不落库")
    void pendingFoodCannotEnterPublishedContent() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", "旧正文")));
        when(foodRepository.findById(358)).thenReturn(Optional.of(food(358, "pending")));

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.updateArticle(74, details(chart("358"), null)));

        assertEquals(409, e.getStatus().value());
        assertEquals(ErrorCode.FOOD_BASIS_PENDING, e.getErrorCode());
        assertTrue(e.getReason().contains("358"), e.getReason());
        assertTrue(e.getReason().contains("不能写入公开正文"), e.getReason());
        verify(articleRepository, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("已发布文章改出已撤回食物 → 409 FOOD_BASIS_RETRACTED")
    void retractedFoodCannotEnterPublishedContent() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", "旧正文")));
        when(foodRepository.findById(358)).thenReturn(Optional.of(food(358, "retracted")));

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.updateArticle(74, details(chart("358"), null)));

        assertEquals(ErrorCode.FOOD_BASIS_RETRACTED, e.getErrorCode());
        assertTrue(e.getReason().contains("358"), e.getReason());
        verify(articleRepository, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("图表声称来自食物数据集却给不出可核 ID → 409 FOOD_BASIS_UNVERIFIABLE（fail-closed）")
    void unparseableFoodIdsFailClosed() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", "旧正文")));

        Article d = details(chart("待补"), null);
        BusinessException e = assertThrows(BusinessException.class, () -> service.updateArticle(74, d));

        assertEquals(409, e.getStatus().value());
        assertEquals(ErrorCode.FOOD_BASIS_UNVERIFIABLE, e.getErrorCode());
        assertTrue(e.getReason().contains("food_ids"), e.getReason());
        verify(articleRepository, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("只传 status: published 也不能把带撤回食物的草稿推上线")
    void statusOnlyCannotBypassExistingContent() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("draft", chart("358"))));
        when(foodRepository.findById(358)).thenReturn(Optional.of(food(358, "retracted")));

        Article d = new Article();
        d.setStatus("published");
        BusinessException e = assertThrows(BusinessException.class, () -> service.updateArticle(74, d));

        assertEquals(ErrorCode.FOOD_BASIS_RETRACTED, e.getErrorCode());
        verify(articleRepository, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("改 lengthType 会让另一版正文变成当前展示版本 → 也要查")
    void lengthTypeSwitchChecksTheOtherVersion() {
        Article current = article("published", "旧正文");
        current.setContentLong(chart("287"));
        when(articleRepository.findById(74)).thenReturn(Optional.of(current));
        when(foodRepository.findById(287)).thenReturn(Optional.of(food(287, "retracted")));

        Article d = new Article();
        d.setLengthType("long");

        BusinessException e = assertThrows(BusinessException.class, () -> service.updateArticle(74, d));

        assertEquals(ErrorCode.FOOD_BASIS_RETRACTED, e.getErrorCode());
        assertTrue(e.getReason().contains("contentLong"), e.getReason());
        verify(articleRepository, never()).save(any(Article.class));
    }

    // ---------------------------------------------------------------- 放行

    @Test
    @DisplayName("已批食物 + 正常正文 → 照常保存（门禁不是全拦）")
    void confirmedFoodStillSaves() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", "旧正文")));
        when(foodRepository.findById(358)).thenReturn(Optional.of(food(358, "confirmed")));

        String content = chart("358");
        Article out = service.updateArticle(74, details(content, null));

        assertEquals(content, out.getContent());
        verify(articleRepository).save(any(Article.class));
    }

    @Test
    @DisplayName("只改标题 → 不查正文，历史遗留正文不会让整篇文章不能动")
    void titleOnlyEditIsNotBlockedByLegacyContent() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", chart("358"))));
        // 故意不给 358 任何状态：一旦门禁被触发就会报 FOOD_BASIS_FOOD_NOT_FOUND 而失败
        Article d = new Article();
        d.setTitle("改个错别字");

        Article out = service.updateArticle(74, d);

        assertEquals("改个错别字", out.getTitle());
        verify(articleRepository).save(any(Article.class));
        verify(foodRepository, never()).findById(any());
    }

    @Test
    @DisplayName("草稿不算公开面：未批食物可以先进草稿，发布时再拦")
    void draftIsNotGated() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("draft", "旧草稿")));

        String content = chart("358");
        Article out = service.updateArticle(74, details(content, null));

        assertEquals(content, out.getContent());
        assertNotNull(out.getStatus());
        assertEquals("draft", out.getStatus());
        verify(articleRepository).save(any(Article.class));
        verify(foodRepository, never()).findById(any());
    }

    @Test
    @DisplayName("正文没有图表 / 图表不是食物图 → 不查 food 表")
    void nonFoodContentIsNotGated() {
        when(articleRepository.findById(74)).thenReturn(Optional.of(article("published", "旧正文")));

        String guideline = "```chart\ntype: range\ntitle: 每日推荐摄入量\nunit: g\nbasis: 每日\n"
                + "source: 中国居民膳食指南2022\n蛋白质 | 55 | 65\n```";
        Article out = service.updateArticle(74, details(guideline, null));

        assertEquals(guideline, out.getContent());
        verify(foodRepository, never()).findById(any());
    }

    // ---------------------------------------------------------------- 工具

    private static void set(Object target, String field, Object value) {
        try {
            java.lang.reflect.Field f = target.getClass().getDeclaredField(field);
            f.setAccessible(true);
            f.set(target, value);
        } catch (ReflectiveOperationException e) {
            throw new AssertionError("无法装配字段 " + field, e);
        }
    }
}
