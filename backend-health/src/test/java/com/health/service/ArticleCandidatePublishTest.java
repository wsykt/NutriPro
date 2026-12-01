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

import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 候选发布链路（S2 D 块，2026-10-26）。
 *
 * 背景：在此之前「审核通过」之后**没有任何后续动作** —— 候选停在 article_candidate 表里，
 * 管理员要上线得手动点"编辑"、把内容贴进文章、再保存。前端按钮上写着
 * "审核通过（不发布）"，但"发布"这个动作压根没有实现。
 *
 * 这组用例钉住发布链路的四条边界：
 *   1. 没审核通过不能发；2. 技术没过不能发；3. 不能重复发；4. 发之前要留旧版快照。
 */
class ArticleCandidatePublishTest {

    private ArticleCandidateRepository candidateRepo;
    private ArticlePublicationRepository pubRepo;
    private ArticleRepository articleRepo;
    private com.health.repository.ArticleReviewLedgerRepository ledgerRepo;
    private com.health.repository.FoodRepository foodRepo;
    private ArticleCandidateService service;

    @BeforeEach
    void setUp() {
        candidateRepo = mock(ArticleCandidateRepository.class);
        pubRepo = mock(ArticlePublicationRepository.class);
        articleRepo = mock(ArticleRepository.class);
        ledgerRepo = mock(com.health.repository.ArticleReviewLedgerRepository.class);
        foodRepo = mock(com.health.repository.FoodRepository.class);
        when(ledgerRepo.save(any(com.health.entity.ArticleReviewLedger.class)))
                .thenAnswer(inv -> inv.getArgument(0));
        service = new ArticleCandidateService(articleRepo, candidateRepo, pubRepo, ledgerRepo,
                new FoodSourceGuard(foodRepo), new ObjectMapper(), new TestFaultSwitch());
        when(candidateRepo.save(any(ArticleCandidate.class))).thenAnswer(inv -> inv.getArgument(0));
        when(articleRepo.save(any(Article.class))).thenAnswer(inv -> inv.getArgument(0));
        when(articleRepo.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenReturn(1);
        when(pubRepo.save(any(ArticlePublication.class))).thenAnswer(inv -> inv.getArgument(0));
        when(pubRepo.findByIdempotencyKey(any())).thenReturn(java.util.Optional.empty());
    }

    private ArticleCandidate candidate(String tech, String review, String publish) {
        ArticleCandidate c = new ArticleCandidate();
        c.setId(5);
        c.setArticleId(10);
        c.setStatus("reviewed");
        c.setTechnicalStatus(tech);
        c.setReviewStatus(review);
        c.setPublishStatus(publish);
        c.setCandidateJson("{\"content\":\"新的正文内容\",\"summary\":\"新摘要\",\"lengthType\":\"medium\"}");
        if ("approved".equals(review)) {
            // 审核通过必须能追到"谁、何时、针对哪一版"；缺任何一项都不再允许发布。
            c.setReviewedBy("dietitian-a");
            c.setReviewedAt(System.currentTimeMillis());
            c.setCandidatePayloadHash("payload-hash");
            c.setReviewedPayloadHash("payload-hash");
        }
        return c;
    }

    private Article article() {
        Article a = new Article();
        a.setId(10);
        a.setTitle("原标题");
        a.setContent("旧的正文");
        a.setSummary("旧摘要");
        a.setLengthType("medium");
        a.setStatus("draft");
        return a;
    }

    /** 带 foodDataset 的候选：发布前回查的就是这里冻结的 food_id（docs/350）。 */
    private ArticleCandidate candidateWithFoods(String publishStatus, Integer... foodIds) {
        ArticleCandidate c = candidate("passed", "approved", publishStatus);
        StringBuilder rows = new StringBuilder();
        for (Integer foodId : foodIds) {
            if (rows.length() > 0) rows.append(",");
            rows.append("{\"food_id\":").append(foodId).append(",\"name\":\"夹具食物\"}");
        }
        c.setReportJson("{\"foodDataset\":{\"dataset_id\":\"food-dataset:test\","
                + "\"basis\":\"每100克可食部\",\"rows\":[" + rows + "]}}");
        return c;
    }

    private com.health.entity.Food food(Integer id, String basisStatus) {
        com.health.entity.Food f = new com.health.entity.Food();
        f.setFoodId(id);
        f.setFoodName("夹具食物" + id);
        f.setStatus("approved");
        f.setBasisReviewStatus(basisStatus);
        return f;
    }

    private Article publish(ArticleCandidate c) {
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
        return service.publish(10, 5, "dietitian-a");
    }

    // ---------------------------------------------------------------- 拦截

    @Test
    @DisplayName("未通过专业审核 → 不能发布")
    void pendingReviewCannotPublish() {
        ArticleCandidate c = candidate("passed", "pending", "draft");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("专业审核"));
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("技术检查未通过 → 不能发布")
    void failedTechnicalCannotPublish() {
        ArticleCandidate c = candidate("failed", "approved", "draft");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("技术检查"));
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("已发布过的候选 → 不能重复发布")
    void alreadyPublishedCannotPublishAgain() {
        ArticleCandidate c = candidate("passed", "approved", "published");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("已发布"));
    }

    @Test
    @DisplayName("候选不属于该文章 → 404")
    void wrongArticleIsNotFound() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setArticleId(99);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(404, e.getStatus().value());
    }

    @Test
    @DisplayName("候选内容为空 → 不能发布（不能把文章清空）")
    void emptyContentCannotPublish() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("{\"content\":\"   \",\"summary\":\"x\",\"lengthType\":\"medium\"}");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(400, e.getStatus().value());
        verify(articleRepo, never()).save(any(Article.class));
    }

    // ---------------------------------------------------------------- 成功

    @Test
    @DisplayName("审核通过 + 技术通过 → 内容写入文章并上线")
    void approvedCandidatePublishes() {
        Article out = publish(candidate("passed", "approved", "draft"));

        assertEquals("新的正文内容", out.getContent());
        assertEquals("新摘要", out.getSummary());
        assertEquals("新的正文内容", out.getContentMedium(), "按 lengthType 写入对应篇幅字段");
        assertEquals("published", out.getStatus());
        assertNotNull(out.getUpdatedAt());
    }

    @Test
    @DisplayName("发布后候选标记 published，并记录发布时刻")
    void candidateMarkedPublished() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        service.publish(10, 5, "dietitian-a");

        assertEquals("published", c.getPublishStatus());
        assertNotNull(c.getPublishAt());
    }

    @Test
    @DisplayName("发布前保存旧文章快照（覆盖式写入，发错了要能回滚）")
    void previousArticleSnapshotIsSaved() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        service.publish(10, 5, "dietitian-a");

        String snapshot = c.getPreviousArticleJson();
        assertNotNull(snapshot, "必须留下旧版本");
        assertTrue(snapshot.contains("旧的正文"), "快照里要能看到被覆盖的旧内容：" + snapshot);
    }

    @Test
    @DisplayName("长篇幅候选写入 long 字段而不是 medium")
    void longCandidateWritesLongField() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("{\"content\":\"长文正文\",\"summary\":\"长摘要\",\"lengthType\":\"long\"}");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        Article out = service.publish(10, 5, "dietitian-a");

        assertEquals("长文正文", out.getContentLong());
        assertNull(out.getContentMedium(), "不该动 medium 字段");
    }

    @Test
    @DisplayName("候选内容 JSON 损坏 → 409，不改文章")
    void brokenCandidateJsonIsRejected() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("not-json");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(400, e.getStatus().value());
        verify(articleRepo, never()).save(any(Article.class));
    }

    // ---------------------------------------------------------------- 审核失效与 CAS

    @Test
    @DisplayName("审核后候选内容变了 → 发布被拒，并标记 stale")
    void staleReviewBlocksPublish() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidatePayloadHash("hash-now");
        c.setReviewedPayloadHash("hash-when-reviewed");   // 审核针对的是旧内容
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("失效"), e.getReason());
        assertEquals("stale", c.getReviewStatus(), "审核已失效，不能继续挂着 approved");
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("候选基线与当前原稿版本不一致 → 发布被拒（原稿在这期间被改过）")
    void staleBaseRevisionBlocksPublish() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setBaseArticleRevision(3);          // 生成时候的原稿是第 3 版
        Article a = article();
        a.setContentRevision(5);              // 现在已经第 5 版了
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("原稿版本已变化"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("前端传入的 expectedArticleRevision 与当前不一致 → 409")
    void expectedRevisionMismatchIsRejected() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        Article a = article();
        a.setContentRevision(5);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, 4L, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("已被修改"), e.getReason());
    }

    @Test
    @DisplayName("发布成功后文章版本递增（CAS 才有意义）")
    void publishBumpsContentRevision() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        Article a = article();
        a.setContentRevision(2);
        a.setContentHash("old-hash");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        Article out = service.publish(10, 5, "dietitian-a");

        assertEquals(3, out.getContentRevision(), "发布是内容写入，必须递增版本");
        assertNotEquals("old-hash", out.getContentHash());
    }

    // ---------------------------------------------------------------- 发布记录

    @Test
    @DisplayName("发布写一条 PUBLISH 事件，记录前后版本与哈希")
    void publishWritesPublicationRecord() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        Article a = article();
        a.setContentRevision(4);
        a.setContentHash("hash-before");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        service.publish(10, 5, "dietitian-a");

        ArgumentCaptor<ArticlePublication> captor = ArgumentCaptor.forClass(ArticlePublication.class);
        verify(pubRepo).save(captor.capture());
        ArticlePublication event = captor.getValue();
        assertEquals("PUBLISH", event.getEventType());
        assertEquals(Integer.valueOf(10), event.getArticleId());
        assertEquals(Integer.valueOf(5), event.getCandidateId());
        assertEquals(Integer.valueOf(4), event.getFromRevision(), "记录发布前的版本");
        assertEquals(Integer.valueOf(5), event.getToRevision(), "发布后版本递增");
        assertEquals("hash-before", event.getBeforeHash());
        assertNotNull(event.getBeforeSnapshot(), "必须留快照才能回滚");
        assertEquals("dietitian-a", event.getPublisherId());
    }

    @Test
    @DisplayName("同一幂等键重复发布 → 不执行第二次")
    void publishIsIdempotent() {
        ArticlePublication done = new ArticlePublication();
        done.setArticleId(10);
        when(pubRepo.findByIdempotencyKey("k-1")).thenReturn(java.util.Optional.of(done));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        service.publish(10, 5, null, "k-1", "dietitian-a");

        verify(articleRepo, never()).save(any(Article.class));
        verify(candidateRepo, never()).save(any(ArticleCandidate.class));
    }

    // ---------------------------------------------------------------- 引用同步（T4）

    @Test
    @DisplayName("候选带 sources → 写入文章的 sourcesJson")
    void candidateSourcesAreWritten() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("{\"content\":\"正文[1]\",\"summary\":\"s\",\"lengthType\":\"medium\","
                + "\"sources\":[\"中国居民膳食指南 2022\"]}");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        Article out = service.publish(10, 5, "dietitian-a");

        assertNotNull(out.getSourcesJson());
        assertTrue(out.getSourcesJson().contains("中国居民膳食指南"), out.getSourcesJson());
    }

    @Test
    @DisplayName("候选无 sources 且正文无引用标记 → 明确写空数组，不沿用旧引用")
    void noSourcesWritesEmptyArray() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("{\"content\":\"这段正文没有引用标记\",\"summary\":\"s\",\"lengthType\":\"medium\"}");
        Article a = article();
        a.setSourcesJson("[\"旧来源 A\",\"旧来源 B\"]");   // 旧文章本来有引用
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        Article out = service.publish(10, 5, "dietitian-a");

        assertEquals("[]", out.getSourcesJson(),
                "正文没引用了，旧引用不能留着 —— 否则读者会看到对不上的出处");
    }

    @Test
    @DisplayName("正文有 [1] 标记但候选没给来源 → 拒绝发布")
    void citationsWithoutSourcesAreRejected() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setCandidateJson("{\"content\":\"研究表明[1]摄入量应控制\",\"summary\":\"s\",\"lengthType\":\"medium\"}");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(400, e.getStatus().value());
        assertTrue(e.getReason().contains("引用"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
    }

    // ---------------------------------------------------------------- CAS 并发

    @Test
    @DisplayName("CAS 冲突：数据库返回 0 行受影响 → 409，且不写发布记录")
    void casConflictIsRejected() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
        // 模拟"另一个请求先改了"：条件更新匹配不到任何行
        when(articleRepo.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenReturn(0);

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("被他人修改"), e.getReason());
        verify(pubRepo, never()).save(any(ArticlePublication.class));
        verify(candidateRepo, never()).save(any(ArticleCandidate.class));
    }

    @Test
    @DisplayName("CAS 用 expectedRevision 做条件（不是无条件更新）")
    void casUsesExpectedRevision() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        Article a = article();
        a.setContentRevision(7);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(a));

        service.publish(10, 5, "dietitian-a");

        ArgumentCaptor<Integer> expected = ArgumentCaptor.forClass(Integer.class);
        verify(articleRepo).casUpdateContent(any(), expected.capture(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any(), any(), any());
        assertEquals(Integer.valueOf(7), expected.getValue(),
                "WHERE 条件必须是读到的那个版本，否则并发下挡不住");
    }

    @Test
    @DisplayName("同键但请求不同 → 409（不能静默返回旧结果）")
    void sameKeyDifferentRequestIsRejected() {
        ArticlePublication done = new ArticlePublication();
        done.setArticleId(10);
        done.setRequestHash("hash-of-another-request");   // 和本次请求摘要对不上
        when(pubRepo.findByIdempotencyKey("k-1")).thenReturn(java.util.Optional.of(done));

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.publish(10, 5, null, "k-1", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("幂等键"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
    }

    // ---------------------------------------------------------------- 来源撤回后回查（docs/350）

    /**
     * docs/349 §4.4 的缺陷：候选生成时 confirmed、之后来源被撤回，旧候选照样能发布。
     * 这里钉住"发布前回查"这一道 —— 撤回之后必须拦住，并点名是哪条食物挡住的。
     */
    @Test
    @DisplayName("来源撤回后旧候选不能发布：FOOD_BASIS_RETRACTED，并点名 food_id")
    void retractedSourceBlocksPublish() {
        ArticleCandidate c = candidateWithFoods("draft", 358);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
        when(foodRepo.findById(358)).thenReturn(Optional.of(food(358, "retracted")));

        com.health.util.BusinessException e = assertThrows(com.health.util.BusinessException.class,
                () -> service.publish(10, 5, "dietitian-a"));

        assertEquals(409, e.getStatus().value(), "来源状态不是本次请求的问题，是数据已变，按冲突处理");
        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_RETRACTED, e.getErrorCode());
        assertTrue(e.getReason().contains("358"), "必须点名挡住的 food_id：" + e.getReason());
        assertTrue(e.getReason().contains("retracted"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
        verify(candidateRepo, never()).save(any(ArticleCandidate.class));
        assertEquals("draft", c.getPublishStatus(), "被拦下时不能把候选标成已发布");
    }

    @Test
    @DisplayName("其余非 confirmed 状态逐种拦住，错误码各自独立")
    void everyNonConfirmedStatusBlocksWithItsOwnCode() {
        String[][] cases = {
                {"pending", com.health.util.ErrorCode.FOOD_BASIS_PENDING},
                {null, com.health.util.ErrorCode.FOOD_BASIS_MISSING},
                {"   ", com.health.util.ErrorCode.FOOD_BASIS_MISSING},
                {"rejected", com.health.util.ErrorCode.FOOD_BASIS_RETRACTED},
                {"withdrawn", com.health.util.ErrorCode.FOOD_BASIS_RETRACTED},
                {"approved", com.health.util.ErrorCode.FOOD_BASIS_UNKNOWN},
        };
        for (String[] row : cases) {
            ArticleCandidate c = candidateWithFoods("draft", 287);
            when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
            when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
            when(foodRepo.findById(287)).thenReturn(Optional.of(food(287, row[0])));

            com.health.util.BusinessException e = assertThrows(com.health.util.BusinessException.class,
                    () -> service.publish(10, 5, "dietitian-a"), "取值=" + row[0]);

            assertEquals(row[1], e.getErrorCode(), "取值=" + row[0]);
            assertTrue(e.getReason().contains("287"), "取值=" + row[0] + "：" + e.getReason());
        }
    }

    @Test
    @DisplayName("引用的食物记录已删除 → FOOD_BASIS_FOOD_NOT_FOUND，不当作状态为空")
    void deletedFoodBlocksPublish() {
        ArticleCandidate c = candidateWithFoods("draft", 999);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
        when(foodRepo.findById(999)).thenReturn(Optional.empty());

        com.health.util.BusinessException e = assertThrows(com.health.util.BusinessException.class,
                () -> service.publish(10, 5, "dietitian-a"));

        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_FOOD_NOT_FOUND, e.getErrorCode());
        assertTrue(e.getReason().contains("999"), e.getReason());
        verify(articleRepo, never()).save(any(Article.class));
    }

    @Test
    @DisplayName("状态仍是 confirmed → 照常发布（门禁不能把正常发布也拦下）")
    void confirmedSourceStillPublishes() {
        ArticleCandidate c = candidateWithFoods("draft", 358, 287);
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));
        when(foodRepo.findById(358)).thenReturn(Optional.of(food(358, "confirmed")));
        when(foodRepo.findById(287)).thenReturn(Optional.of(food(287, " Confirmed ")));

        Article out = service.publish(10, 5, "dietitian-a");

        assertEquals("published", out.getStatus());
        assertEquals("published", c.getPublishStatus());
    }

    @Test
    @DisplayName("候选没选食物（无 foodDataset）→ 没有可回查的来源，照常发布")
    void candidateWithoutFoodDatasetStillPublishes() {
        ArticleCandidate c = candidate("passed", "approved", "draft");
        c.setReportJson("{\"technicalStatus\":\"passed\"}");
        when(candidateRepo.findById(5)).thenReturn(Optional.of(c));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        Article out = service.publish(10, 5, "dietitian-a");

        assertEquals("published", out.getStatus());
        verify(foodRepo, never()).findById(any());
    }

    /**
     * 已发布文章不自动下架（误伤面太大），但要能查出来：哪些已发布候选引用了
     * 非 confirmed 的食物。清单只读，不改文章、不改候选。
     */
    @Test
    @DisplayName("已发布文章引用了非 confirmed 食物 → 进待复核清单，且状态一律不动")
    void publishedCandidateWithStaleSourceIsListed() {
        ArticleCandidate stale = candidateWithFoods("published", 358);
        stale.setId(5);
        stale.setPublishAt(1700000000000L);
        ArticleCandidate healthy = candidateWithFoods("published", 287);
        healthy.setId(6);
        healthy.setArticleId(11);
        ArticleCandidate draft = candidateWithFoods("draft", 358);   // 未发布，不在清单里
        draft.setId(7);
        when(candidateRepo.findByPublishStatus("published"))
                .thenReturn(java.util.Arrays.asList(stale, healthy));
        when(foodRepo.findById(358)).thenReturn(Optional.of(food(358, "retracted")));
        when(foodRepo.findById(287)).thenReturn(Optional.of(food(287, "confirmed")));
        when(articleRepo.findById(10)).thenReturn(Optional.of(article()));

        Map<String, Object> report = service.publishedSourcesNeedingReview();

        assertEquals(2, report.get("scannedCandidates"));
        assertEquals(1, report.get("affectedCandidates"));
        assertEquals(1, report.get("affectedArticles"));
        java.util.List<Map<String, Object>> items =
                (java.util.List<Map<String, Object>>) report.get("items");
        assertEquals(1, items.size());
        assertEquals(10, items.get(0).get("articleId"));
        assertEquals(5, items.get(0).get("candidateId"));
        java.util.List<Map<String, Object>> staleFoods =
                (java.util.List<Map<String, Object>>) items.get(0).get("staleFoods");
        assertEquals(1, staleFoods.size());
        assertEquals(358, staleFoods.get(0).get("foodId"));
        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_RETRACTED, staleFoods.get(0).get("errorCode"));
        // 只读：不自动下架、不改候选状态
        verify(articleRepo, never()).save(any(Article.class));
        verify(candidateRepo, never()).save(any(ArticleCandidate.class));
        verify(articleRepo, never()).casUpdateContent(any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any(), any());
    }

    @Test
    @DisplayName("清单里食物已删除也计入，且与状态为空分开报码")
    void reviewListReportsDeletedFoodSeparately() {
        ArticleCandidate c = candidateWithFoods("published", 999);
        when(candidateRepo.findByPublishStatus("published"))
                .thenReturn(java.util.Collections.singletonList(c));
        when(foodRepo.findById(999)).thenReturn(Optional.empty());

        Map<String, Object> report = service.publishedSourcesNeedingReview();
        java.util.List<Map<String, Object>> items =
                (java.util.List<Map<String, Object>>) report.get("items");

        assertEquals(1, items.size());
        Map<String, Object> row = ((java.util.List<Map<String, Object>>) items.get(0).get("staleFoods")).get(0);
        assertEquals(com.health.util.ErrorCode.FOOD_BASIS_FOOD_NOT_FOUND, row.get("errorCode"));
    }
}
