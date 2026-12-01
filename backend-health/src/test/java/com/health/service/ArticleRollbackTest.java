package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.ArticlePublication;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.web.server.ResponseStatusException;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/**
 * 发布记录与回滚（T5，2026-10-27）。
 *
 * 发布是覆盖式写入 —— 没有回滚能力，发错一次就只能去数据库里手工翻旧内容。
 * 这组用例钉住四条规则：
 *   1. 只能回滚到"某次发布之前"，且当前版本必须仍是那次发布的产出
 *   2. 发布后又被编辑过就不能直接回滚（否则会抹掉别人的修改）
 *   3. 回滚本身写一条 ROLLBACK 事件，不抹掉"曾经发布过"这个事实
 *   4. 回滚不回退浏览量、点赞
 */
class ArticleRollbackTest {

    private ArticleRepository articleRepo;
    private ArticleCandidateRepository candidateRepo;
    private ArticlePublicationRepository pubRepo;
    private com.health.repository.FoodRepository foodRepo;
    private ArticleCandidateService service;

    @BeforeEach
    void setUp() {
        articleRepo = mock(ArticleRepository.class);
        candidateRepo = mock(ArticleCandidateRepository.class);
        pubRepo = mock(ArticlePublicationRepository.class);
        foodRepo = mock(com.health.repository.FoodRepository.class);
        service = new ArticleCandidateService(articleRepo, candidateRepo, pubRepo,
                mock(com.health.repository.ArticleReviewLedgerRepository.class),
                new FoodSourceGuard(foodRepo),
                new ObjectMapper(), new TestFaultSwitch());
        when(articleRepo.save(any(Article.class))).thenAnswer(inv -> inv.getArgument(0));
        when(articleRepo.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenReturn(1);
        when(pubRepo.save(any(ArticlePublication.class))).thenAnswer(inv -> inv.getArgument(0));
        when(pubRepo.findByIdempotencyKey(any())).thenReturn(Optional.empty());
    }

    private Article currentArticle(String content, int revision) {
        Article a = new Article();
        a.setId(10);
        a.setTitle("标题");
        a.setLengthType("medium");
        a.setContent(content);
        a.setSummary("当前摘要");
        a.setContentMedium(content);
        a.setStatus("published");
        a.setContentRevision(revision);
        a.setContentHash("hash-" + content);
        a.setViewsCount(500);
        a.setLikesCount(20);
        return a;
    }

    private ArticlePublication publication(String beforeContent, Integer toRevision) {
        ArticlePublication p = new ArticlePublication();
        p.setId(7);
        p.setArticleId(10);
        p.setCandidateId(5);
        p.setFromRevision(toRevision == null ? null : toRevision - 1);
        p.setToRevision(toRevision);
        p.setBeforeSnapshot(beforeContent == null ? null
                : "{\"content\":\"" + beforeContent + "\",\"summary\":\"旧摘要\",\"lengthType\":\"medium\"}");
        p.setEventType("PUBLISH");
        return p;
    }

    // ---------------------------------------------------------------- 成功

    @Test
    @DisplayName("回滚恢复上一次发布前的内容")
    void rollbackRestoresPreviousContent() {
        Article a = currentArticle("新正文", 3);
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        Article out = service.rollback(10, 7, null, "发错了", null, "admin");

        assertEquals("旧正文", out.getContent());
        assertEquals("旧摘要", out.getSummary());
    }

    @Test
    @DisplayName("回滚是一次新写入：版本继续往前走，不回退版本号")
    void rollbackBumpsRevisionForward() {
        Article a = currentArticle("新正文", 3);
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        Article out = service.rollback(10, 7, null, "回滚", null, "admin");

        assertEquals(4, out.getContentRevision(), "回滚不能让版本倒退，否则历史事件无法排序");
    }

    @Test
    @DisplayName("回滚写一条 ROLLBACK 事件并指向被回滚的发布")
    void rollbackWritesEvent() {
        Article a = currentArticle("新正文", 3);
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        service.rollback(10, 7, null, "内容有误", null, "admin");

        ArgumentCaptor<ArticlePublication> captor = ArgumentCaptor.forClass(ArticlePublication.class);
        verify(pubRepo).save(captor.capture());
        ArticlePublication event = captor.getValue();
        assertEquals("ROLLBACK", event.getEventType());
        assertEquals(Integer.valueOf(7), event.getRollbackOf());
        assertEquals("内容有误", event.getRollbackReason());
        assertEquals("admin", event.getPublisherId());
        assertNotNull(event.getBeforeSnapshot(), "回滚也要留快照，方便再滚回来");
    }

    @Test
    @DisplayName("回滚不动浏览量和点赞")
    void rollbackKeepsMetrics() {
        Article a = currentArticle("新正文", 3);
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        Article out = service.rollback(10, 7, null, "回滚", null, "admin");

        assertEquals(Integer.valueOf(500), out.getViewsCount());
        assertEquals(Integer.valueOf(20), out.getLikesCount());
    }

    // ---------------------------------------------------------------- 拦截

    @Test
    @DisplayName("发布后又被编辑过 → 不能直接回滚（会抹掉别人的修改）")
    void rollbackBlockedWhenEditedAfterPublish() {
        Article a = currentArticle("别人又改过", 5);       // 当前第 5 版
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));  // 那次产出第 3 版
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "admin"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("又被修改过"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("发布记录没有快照 → 不能回滚（历史数据缺恢复信息）")
    void rollbackBlockedWithoutSnapshot() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication(null, 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "admin"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("快照"), e.getReason());
    }

    @Test
    @DisplayName("发布记录不属于该文章 → 404")
    void rollbackWrongArticle() {
        ArticlePublication p = publication("旧正文", 3);
        p.setArticleId(99);
        when(pubRepo.findById(7)).thenReturn(Optional.of(p));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "admin"));
        assertEquals(404, e.getStatus().value());
    }

    @Test
    @DisplayName("expectedArticleRevision 与当前不符 → 409")
    void rollbackRevisionMismatch() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.rollback(10, 7, 9L, "回滚", null, "admin"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("已被修改"), e.getReason());
    }

    @Test
    @DisplayName("缺少操作身份 → 401")
    void rollbackWithoutOperator() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "  "));
        assertEquals(401, e.getStatus().value());
    }

    // ---------------------------------------------------------------- 幂等

    @Test
    @DisplayName("同一幂等键重复回滚 → 不重复执行")
    void rollbackIsIdempotent() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publication("旧正文", 3)));
        when(pubRepo.findByIdempotencyKey("k-1")).thenReturn(Optional.of(publication("旧正文", 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));

        service.rollback(10, 7, null, "回滚", "k-1", "admin");

        verify(articleRepo, never()).save(any(Article.class));
    }

    // ------------------------------------------------ 回滚正文的食物口径门禁（docs/351）

    /** 快照正文里带图表：用 ObjectMapper 拼 JSON，避免手写转义把换行写坏。 */
    private ArticlePublication publicationWithContent(String content, Integer toRevision) {
        ArticlePublication p = new ArticlePublication();
        p.setId(7);
        p.setArticleId(10);
        p.setCandidateId(5);
        p.setFromRevision(toRevision == null ? null : toRevision - 1);
        p.setToRevision(toRevision);
        try {
            Map<String, Object> snapshot = new LinkedHashMap<>();
            snapshot.put("content", content);
            snapshot.put("summary", "旧摘要");
            snapshot.put("lengthType", "medium");
            p.setBeforeSnapshot(new ObjectMapper().writeValueAsString(snapshot));
        } catch (Exception e) {
            throw new AssertionError(e);
        }
        p.setEventType("PUBLISH");
        return p;
    }

    private String chart(String foodIdsLine) {
        return "旧正文\n```chart\ntype: bar\ntitle: 蛋白质对比\nunit: g\nbasis: 每100克可食部\n"
                + "source: 食物数据库\ndataset_id: food-dataset:test\nnutrient: protein\n"
                + foodIdsLine + "\n菠菜 | 2.6\n米饭 | 2.6\n```";
    }

    private com.health.entity.Food food(int id, String basisStatus) {
        com.health.entity.Food f = new com.health.entity.Food();
        f.setFoodId(id);
        f.setFoodName("夹具食物" + id);
        f.setBasisReviewStatus(basisStatus);
        return f;
    }

    @Test
    @DisplayName("回滚到的历史正文引用了已撤回食物 → 409 FOOD_BASIS_RETRACTED，什么都不写")
    void rollbackBlockedWhenHistoryUsesRetractedFood() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publicationWithContent(chart("food_ids: 358"), 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));
        when(foodRepo.findById(358)).thenReturn(Optional.of(food(358, "retracted")));

        com.health.util.BusinessException e = assertThrows(com.health.util.BusinessException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "admin"));

        assertEquals(409, e.getStatus().value());
        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_RETRACTED, e.getErrorCode());
        assertTrue(e.getReason().contains("358"), e.getReason());
        assertTrue(e.getReason().contains("不能回滚"), e.getReason());
        verify(articleRepo, never()).casUpdateContent(any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any(), any());
        verify(articleRepo, never()).save(any(Article.class));
        verify(pubRepo, never()).save(any(ArticlePublication.class));
    }

    @Test
    @DisplayName("回滚到的历史正文声称食物数据集却没有可核 food_ids → 409 FOOD_BASIS_UNVERIFIABLE")
    void rollbackBlockedWhenHistoryFoodIdsUnverifiable() {
        when(pubRepo.findById(7)).thenReturn(Optional.of(publicationWithContent(chart("源: 见文末表格"), 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));

        com.health.util.BusinessException e = assertThrows(com.health.util.BusinessException.class,
                () -> service.rollback(10, 7, null, "回滚", null, "admin"));

        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_UNVERIFIABLE, e.getErrorCode());
        assertTrue(e.getReason().contains("没有 food_ids"), e.getReason());
        verify(articleRepo, never()).casUpdateContent(any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any(), any());
    }

    @Test
    @DisplayName("历史正文引用的食物仍 confirmed → 正常回滚（门禁不是把回滚全锁死）")
    void rollbackAllowsConfirmedHistory() {
        String history = chart("food_ids: 358");
        when(pubRepo.findById(7)).thenReturn(Optional.of(publicationWithContent(history, 3)));
        when(articleRepo.findById(10)).thenReturn(Optional.of(currentArticle("新正文", 3)));
        when(foodRepo.findById(358)).thenReturn(Optional.of(food(358, "confirmed")));

        Article out = service.rollback(10, 7, null, "回滚", null, "admin");

        assertEquals(history, out.getContent());
        assertEquals(4, out.getContentRevision());
    }
}
