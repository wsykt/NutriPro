package com.health;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.ArticlePublication;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleRepository;
import com.health.service.ArticleCandidateService;
import com.health.service.ArticleService;
import com.health.service.TestFaultSwitch;
import com.health.util.ContentHash;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.springframework.web.server.ResponseStatusException;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * WP-01 闭环验收：发布 → 公开阅读 → 导出（发布版本即候选内容）→ 撤回 → 再次公开访问。
 *
 * 这里不是连数据库的集成测试，而是用"有状态的内存替身"把 repository 层接起来，
 * 让 ArticleCandidateService 与 ArticleService 共用同一份文章数据：
 * 发布写进去的内容，公开读取能读到；撤回改掉的状态，公开读取立刻读不到。
 * 这正好验证真实链路依赖的契约——公开读取一律只认 status='published'。
 *
 * 导出步骤没有在这里重画 HTML：候选图表导出的取数入口是候选内容，
 * 而发布是"把候选内容原样写进文章"，所以断言"公开正文与候选内容一致"
 * 就是在钉住"导出与公开版本同源"这一条。
 */
@DisplayName("WP-01 发布→公开阅读→导出→撤回闭环")
class ArticlePublicationE2ETest {

    private static final int ARTICLE_ID = 10;
    private static final int CANDIDATE_ID = 5;

    @Mock
    private ArticleRepository articleRepo;

    @Mock
    private ArticleCandidateRepository candidateRepo;

    @Mock
    private ArticlePublicationRepository pubRepo;

    @Mock
    private com.health.repository.ArticleReviewLedgerRepository reviewLedgerRepo;

    @InjectMocks
    private ArticleService articleService;

    private ArticleCandidateService candidateService;

    private final ObjectMapper mapper = new ObjectMapper();
    private final Map<Integer, Article> articleStore = new LinkedHashMap<>();
    private final Map<Integer, ArticleCandidate> candidateStore = new LinkedHashMap<>();
    private final List<ArticlePublication> publicationStore = new ArrayList<>();
    private int publicationSeq = 0;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        articleStore.clear();
        candidateStore.clear();
        publicationStore.clear();
        publicationSeq = 0;

        when(articleRepo.findById(any())).thenAnswer(inv ->
                Optional.ofNullable(articleStore.get((Integer) inv.getArgument(0))));
        when(articleRepo.save(any(Article.class))).thenAnswer(inv -> {
            Article a = inv.getArgument(0);
            articleStore.put(a.getId(), a);
            return a;
        });
        when(articleRepo.findByStatusOrderByCreatedAtDesc(anyString())).thenAnswer(inv -> {
            String status = inv.getArgument(0);
            return articleStore.values().stream()
                    .filter(a -> status.equals(a.getStatus()))
                    .sorted(Comparator.comparing(Article::getCreatedAt,
                            Comparator.nullsLast(Comparator.reverseOrder())))
                    .collect(Collectors.toList());
        });
        // 有状态 CAS：版本不匹配返回 0 行，匹配则整行写回内存替身。
        when(articleRepo.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenAnswer(inv -> {
            Integer id = inv.getArgument(0);
            Integer expected = inv.getArgument(1);
            Article current = articleStore.get(id);
            if (current == null) return 0;
            int currentRev = current.getContentRevision() == null ? 0 : current.getContentRevision();
            if (expected == null || expected != currentRev) return 0;

            current.setContent(inv.getArgument(2));
            current.setSummary(inv.getArgument(3));
            current.setContentShort(inv.getArgument(4));
            current.setContentMedium(inv.getArgument(5));
            current.setContentLong(inv.getArgument(6));
            current.setSummaryShort(inv.getArgument(7));
            current.setSummaryMedium(inv.getArgument(8));
            current.setSummaryLong(inv.getArgument(9));
            current.setSourcesJson(inv.getArgument(10));
            current.setWordCount(inv.getArgument(11));
            current.setContentRevision(inv.getArgument(12));
            current.setContentHash(inv.getArgument(13));
            current.setStatus(inv.getArgument(14));
            current.setUpdatedAt(inv.getArgument(15));
            return 1;
        });

        when(articleRepo.updateEvidence(any(), any())).thenAnswer(inv -> {
            Article current = articleStore.get((Integer) inv.getArgument(0));
            if (current == null) return 0;
            current.setEvidenceJson(inv.getArgument(1));
            return 1;
        });
        when(candidateRepo.findById(any())).thenAnswer(inv ->
                Optional.ofNullable(candidateStore.get((Integer) inv.getArgument(0))));
        when(candidateRepo.save(any(ArticleCandidate.class))).thenAnswer(inv -> {
            ArticleCandidate c = inv.getArgument(0);
            candidateStore.put(c.getId(), c);
            return c;
        });

        when(pubRepo.save(any(ArticlePublication.class))).thenAnswer(inv -> {
            ArticlePublication pub = inv.getArgument(0);
            pub.setId(++publicationSeq);
            publicationStore.add(pub);
            return pub;
        });
        when(pubRepo.findById(any())).thenAnswer(inv ->
                publicationStore.stream()
                        .filter(p -> p.getId() != null && p.getId().equals(inv.getArgument(0)))
                        .findFirst());
        when(pubRepo.findByIdempotencyKey(anyString())).thenAnswer(inv -> {
            String key = inv.getArgument(0);
            return publicationStore.stream()
                    .filter(p -> key.equals(p.getIdempotencyKey()))
                    .findFirst();
        });
        when(pubRepo.findByArticleIdOrderByPublishedAtDesc(any())).thenAnswer(inv -> {
            Integer articleId = inv.getArgument(0);
            List<ArticlePublication> hits = publicationStore.stream()
                    .filter(p -> articleId.equals(p.getArticleId()))
                    .collect(Collectors.toList());
            List<ArticlePublication> reversed = new ArrayList<>(hits);
            java.util.Collections.reverse(reversed);
            return reversed;
        });

        candidateService = new ArticleCandidateService(
                articleRepo, candidateRepo, pubRepo, reviewLedgerRepo,
                new com.health.service.FoodSourceGuard(
                        mock(com.health.repository.FoodRepository.class)), mapper, new TestFaultSwitch(null));
        when(reviewLedgerRepo.save(any(com.health.entity.ArticleReviewLedger.class)))
                .thenAnswer(inv -> inv.getArgument(0));
        when(reviewLedgerRepo.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(
                any(), any(), any())).thenReturn(Optional.empty());
    }

    // ------------------------------------------------------------ 全链路

    @Test
    @DisplayName("发布 → 公开可读（且与候选同源）→ 撤回 → 公开彻底不可见")
    void publishReadWithdrawLoop() {
        seedPublishedArticle();
        seedApprovedCandidate();

        // 1) 发布：候选内容整篇写进文章
        Article published = candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");
        assertEquals("published", published.getStatus());
        assertEquals("新版正文：每日 300 毫克钙。", published.getContent());
        assertEquals("新版摘要", published.getSummary());

        // 2) 公开阅读：匿名按 ID 能读到；公开列表包含它
        Article publicView = articleService.getArticleByIdWithView(ARTICLE_ID, false);
        assertNotNull(publicView, "发布后公开详情必须可读");
        assertEquals(published.getContent(), publicView.getContent(),
                "公开正文必须与发布版本（导出取数同源）逐字一致");
        assertEquals(published.getSourcesJson(), publicView.getSourcesJson(),
                "引用必须与发布版本一致，不能沿用旧来源");
        // 公开端逐段证据：来源编号、等级、原文片段必须随文章一起可读。
        assertNotNull(publicView.getEvidenceJson(), "发布后公开端必须带逐段证据");
        assertTrue(publicView.getEvidenceJson().contains("\"reference\":\"1\""), "证据必须带来源编号");
        assertTrue(publicView.getEvidenceJson().contains("B_peer_reviewed"), "证据必须带来源等级");
        assertTrue(publicView.getEvidenceJson().contains("300 mg calcium per day"), "证据必须带原文片段");
        assertFalse(publicView.getEvidenceJson().contains("approved"),
                "证据状态不能写成审核通过");
        assertTrue(articleService.getPublishedArticles().stream()
                        .anyMatch(a -> a.getId() == ARTICLE_ID),
                "发布后公开列表必须包含该文章");

        // 3) 撤回（下线）
        Article withdrawn = candidateService.withdraw(ARTICLE_ID, 4L, "来源链接失效，先下线复核", "wd-1", "dietitian-a");
        assertEquals(ArticleCandidateService.STATUS_WITHDRAWN, withdrawn.getStatus());
        assertEquals(Integer.valueOf(5), withdrawn.getContentRevision(), "撤回也是一次状态写入，版本必须前进");

        // 4) 再次公开访问：按 ID 详情 404（返回 null），公开列表不再包含
        assertNull(articleService.getArticleByIdWithView(ARTICLE_ID, false),
                "撤回后匿名按 ID 读取必须不可见");
        assertFalse(articleService.getPublishedArticles().stream()
                        .anyMatch(a -> a.getId() == ARTICLE_ID),
                "撤回后公开列表必须剔除该文章");

        // 5) 管理端仍可预览（内容留档，不是物理删除）
        assertNotNull(articleService.getArticleByIdWithView(ARTICLE_ID, true),
                "撤回要保留内容供管理端审阅");

        // 6) 审计：一条 WITHDRAW 事件，带原因、操作人、候选关联
        ArticlePublication event = publicationStore.stream()
                .filter(p -> "WITHDRAW".equals(p.getEventType()))
                .findFirst().orElseThrow(() -> new AssertionError("缺少 WITHDRAW 事件"));
        assertEquals(Integer.valueOf(ARTICLE_ID), event.getArticleId());
        assertEquals(Integer.valueOf(CANDIDATE_ID), event.getCandidateId());
        assertEquals("来源链接失效，先下线复核", event.getRollbackReason());
        assertEquals("dietitian-a", event.getPublisherId());
        assertEquals(Integer.valueOf(4), event.getFromRevision());
        assertEquals(Integer.valueOf(5), event.getToRevision());

        // 7) 候选同步落成 withdrawn，管理端不再显示"已发布"
        assertEquals("withdrawn", candidateStore.get(CANDIDATE_ID).getPublishStatus());
    }

    @Test
    @DisplayName("撤回后旧候选不能凭旧基线重新发布")
    void withdrawnArticleCannotBeRepublishedWithStaleCandidate() {
        seedPublishedArticle();
        seedApprovedCandidate();

        candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");
        candidateService.withdraw(ARTICLE_ID, 4L, "内容复核", "wd-1", "dietitian-a");

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 5L, "pub-2", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("版本已变化"), e.getReason());
    }

    // ------------------------------------------------------------ 幂等与并发

    @Test
    @DisplayName("同一幂等键重复撤回 → 只写一条事件，不二次改状态")
    void withdrawIsIdempotent() {
        seedPublishedArticle();
        seedApprovedCandidate();
        candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");

        candidateService.withdraw(ARTICLE_ID, 4L, "来源复核", "wd-1", "dietitian-a");
        int eventsAfterFirst = publicationStore.size();

        Article replay = candidateService.withdraw(ARTICLE_ID, 4L, "来源复核", "wd-1", "dietitian-a");

        assertEquals(ArticleCandidateService.STATUS_WITHDRAWN, replay.getStatus());
        assertEquals(eventsAfterFirst, publicationStore.size(), "重放不能再追加事件");
    }

    @Test
    @DisplayName("幂等键复用给不同请求 → 409，不能静默成功")
    void sameKeyDifferentWithdrawRequestIsRejected() {
        seedPublishedArticle();
        seedApprovedCandidate();
        candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");
        candidateService.withdraw(ARTICLE_ID, 4L, "来源复核", "wd-1", "dietitian-a");

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, 99L, "另一件事", "wd-1", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("幂等键"), e.getReason());
    }

    @Test
    @DisplayName("版本号对不上 → 409，不改状态也不写事件")
    void staleRevisionRejectsWithdraw() {
        seedPublishedArticle();
        seedApprovedCandidate();
        candidateService.publish(ARTICLE_ID, CANDIDATE_ID, 3L, "pub-1", "dietitian-a");

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, 3L, "来源复核", "wd-1", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("已被修改"), e.getReason());
        assertEquals("published", articleStore.get(ARTICLE_ID).getStatus());
        assertTrue(publicationStore.stream().noneMatch(p -> "WITHDRAW".equals(p.getEventType())));
    }

    @Test
    @DisplayName("数据库 CAS 失败 → 409，不写 WITHDRAW 事件")
    void casConflictRejectsWithdraw() {
        seedPublishedArticle();
        when(articleRepo.casUpdateContent(any(), any(), any(), any(), any(), any(), any(), any(),
                any(), any(), any(), any(), any(), any(), any(), any())).thenReturn(0);

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, 3L, "来源复核", "wd-1", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("被他人修改"), e.getReason());
        assertTrue(publicationStore.isEmpty());
    }

    // ------------------------------------------------------------ 边界

    @Test
    @DisplayName("非公开状态不能撤回")
    void onlyPublishedCanBeWithdrawn() {
        Article draft = baseArticle();
        draft.setStatus("draft");
        articleStore.put(ARTICLE_ID, draft);

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, null, "来源复核", "wd-1", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("不是公开状态"), e.getReason());
    }

    @Test
    @DisplayName("撤回必须写原因")
    void reasonIsRequired() {
        seedPublishedArticle();

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, null, "  ", "wd-1", "dietitian-a"));
        assertEquals(400, e.getStatus().value());
        assertTrue(e.getReason().contains("原因"), e.getReason());
        verify(pubRepo, never()).save(any(ArticlePublication.class));
    }

    @Test
    @DisplayName("缺操作身份不能撤回")
    void operatorIsRequired() {
        seedPublishedArticle();

        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> candidateService.withdraw(ARTICLE_ID, null, "来源复核", "wd-1", " "));
        assertEquals(401, e.getStatus().value());
        verify(pubRepo, never()).save(any(ArticlePublication.class));
    }

    // ------------------------------------------------------------ 数据准备

    private Article baseArticle() {
        Article a = new Article();
        a.setId(ARTICLE_ID);
        a.setTitle("补钙怎么补");
        a.setTopic("老年补钙");
        a.setTopicGroupId("tg-cal");
        a.setLengthType("medium");
        a.setContent("旧版正文");
        a.setSummary("旧摘要");
        a.setCategory("老年营养");
        a.setAudience("老年人");
        a.setSourcesJson("[\"旧来源\"]");
        a.setWordCount(4);
        a.setStatus("published");
        a.setContentRevision(3);
        a.setContentHash(ContentHash.of(a));
        a.setCreatedAt(LocalDate.of(2026, 1, 1));
        a.setViewsCount(12);
        return a;
    }

    private void seedPublishedArticle() {
        Article a = baseArticle();
        articleStore.put(ARTICLE_ID, a);
    }

    private void seedApprovedCandidate() {
        ArticleCandidate c = new ArticleCandidate();
        c.setId(CANDIDATE_ID);
        c.setArticleId(ARTICLE_ID);
        c.setStatus("reviewed");
        c.setTechnicalStatus("passed");
        c.setReviewStatus("approved");
        c.setPublishStatus("draft");
        c.setBaseArticleRevision(3);
        c.setCandidatePayloadHash("payload-hash");
        c.setReviewedPayloadHash("payload-hash");
        c.setReviewedBy("dietitian-a");
        c.setReviewedAt(System.currentTimeMillis());
        c.setCandidateJson("{\"content\":\"新版正文：每日 300 毫克钙。\",\"summary\":\"新版摘要\","
                + "\"lengthType\":\"medium\",\"sources\":[\"中国居民膳食指南 2022\"]}");
        c.setReportJson("{\"generationContext\":{\"claim_binding\":{\"public_evidence\":[{"
                + "\"paragraph_id\":\"p1\",\"section\":\"SUMMARY_ALL\",\"text\":\"每日钙摄入建议 300 毫克[1]。\","
                + "\"views\":[\"medium\",\"long\"],\"source\":{\"reference\":\"1\",\"pmid\":\"123456\","
                + "\"doi\":\"\",\"tier\":\"B_peer_reviewed\",\"tier_label\":\"同行评议文献\","
                + "\"fragment\":\"300 mg calcium per day\",\"fragment_sha256\":\"sha\"},"
                + "\"verdict\":\"machine_bound_pending_human_review\",\"clinical_review_complete\":false}]}}}");
        candidateStore.put(CANDIDATE_ID, c);
    }
}
