package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.ArticleCandidate;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 审核准入契约（S2.1 C 块，2026-10-26）。
 *
 * 这是整个 S2 唯一**改变现有行为**的一块，所以单独成一组测试。
 *
 * 改之前：审核通过要求 {@code report.gateStatus == published && aiValidation.pass == true}。
 * 于是分数 55、或有非阻断提醒（字数异常、图表提醒）的稿子，虽然技术检查全部跑通，
 * 也永远无法被人工放行 —— 而它们恰恰是最需要人来判断的那一类。
 *
 * 改之后：只有 {@code technicalStatus} 为 failed / error 才拦。
 * 分数从"否决权"降为"参考"，但**低分放行必须留痕**（写进审核意见），
 * 否则事后无法回答"这篇当时为什么放行"。
 */
class ArticleCandidateReviewGateTest {

    private ArticleCandidateRepository candidateRepo;
    private ArticlePublicationRepository pubRepo;
    private ArticleCandidateService service;

    @BeforeEach
    void setUp() {
        candidateRepo = mock(ArticleCandidateRepository.class);
        pubRepo = mock(ArticlePublicationRepository.class);
        service = new ArticleCandidateService(mock(ArticleRepository.class), candidateRepo, pubRepo,
                mock(com.health.repository.ArticleReviewLedgerRepository.class),
                new FoodSourceGuard(mock(com.health.repository.FoodRepository.class)), new ObjectMapper(), new TestFaultSwitch());
        when(candidateRepo.save(any(ArticleCandidate.class)))
                .thenAnswer(inv -> inv.getArgument(0));
    }

    private ArticleCandidate candidate(String technicalStatus, Integer score) {
        ArticleCandidate c = new ArticleCandidate();
        c.setId(1);
        c.setArticleId(10);
        c.setStatus("pending_review");
        c.setVersion(1L);
        c.setQualityScore(score);
        c.setTechnicalStatus(technicalStatus);
        return c;
    }

    private ArticleCandidate review(ArticleCandidate c, boolean accept) {
        when(candidateRepo.findById(1)).thenReturn(Optional.of(c));
        return service.review(10, 1, 1L, accept, "营养师意见", "dietitian-a");
    }

    // ---------------------------------------------------------------- 拦截

    @Test
    @DisplayName("技术检查 failed → 审核通过被拒，提示要改内容")
    void failedBlocksApproval() {
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> review(candidate("failed", 90), true));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("未通过"), "应明确是技术未通过：" + e.getReason());
        assertTrue(e.getReason().contains("修改内容"), "应告诉审核人该做什么：" + e.getReason());
    }

    @Test
    @DisplayName("技术检查 error → 审核通过被拒，提示是重试而不是改内容")
    void errorBlocksApprovalWithRetryHint() {
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> review(candidate("error", 90), true));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("未完成"), "应说明检查没跑成：" + e.getReason());
        assertTrue(e.getReason().contains("重试"), "应提示重试：" + e.getReason());
    }

    // ---------------------------------------------------------------- 放行

    @Test
    @DisplayName("技术 passed 且分数 55 → 允许审核通过（本次核心行为变化）")
    void lowScoreCanBeApproved() {
        ArticleCandidate c = candidate("passed", 55);

        ArticleCandidate out = review(c, true);

        assertEquals("approved", out.getReviewStatus());
        assertEquals("reviewed", out.getStatus());
        // 低分放行必须留痕
        assertTrue(out.getReviewNote().contains("低分放行"),
                "低分通过必须留下可审计的标记：" + out.getReviewNote());
        assertTrue(out.getReviewNote().contains("55"), "标记里要带分数：" + out.getReviewNote());
        // 审核通过不等于发布
        assertNull(out.getPublishStatus(), "审核动作不应改动发布状态");
    }

    @Test
    @DisplayName("技术 passed 且分数够 → 正常通过，不加低分标记")
    void normalScoreApprovedWithoutMark() {
        ArticleCandidate out = review(candidate("passed", 88), true);
        assertEquals("approved", out.getReviewStatus());
        assertFalse(out.getReviewNote().contains("低分放行"));
        assertEquals("营养师意见", out.getReviewNote());
    }

    @Test
    @DisplayName("驳回不看技术状态（人可以直接否掉任何稿子）")
    void rejectWorksRegardlessOfTechnicalStatus() {
        ArticleCandidate out = review(candidate("failed", 90), false);
        assertEquals("rejected", out.getReviewStatus());
        assertEquals("rejected", out.getStatus());
    }

    // ---------------------------------------------------------------- 旧数据兼容

    @Test
    @DisplayName("technicalStatus 缺失 → 拒绝，**不再回退旧 gateStatus**")
    void legacyCandidateWithoutNewFieldIsRejected() {
        // T1 明确要求：「旧 gateStatus 只作历史展示，不能与新状态分别推导出两套权限」。
        // 所以这里刻意用一份"旧报告看起来完全合格"的数据，验证它不再能放行 ——
        // 状态缺失就是不可信，必须重新跑检查。
        ArticleCandidate c = candidate(null, 90);
        c.setReportJson("{\"gateStatus\":\"published\",\"aiValidation\":{\"pass\":true}}");

        ResponseStatusException e = assertThrows(ResponseStatusException.class, () -> review(c, true));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("尚未完成"),
                "应说明检查状态缺失，而不是让审核人去猜：" + e.getReason());
    }

    @Test
    @DisplayName("technicalStatus=not_run → 拒绝（还没检查过）")
    void notRunCannotApprove() {
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> review(candidate("not_run", 90), true));
        assertEquals(409, e.getStatus().value());
        assertTrue(e.getReason().contains("尚未完成"));
    }

    @Test
    @DisplayName("technicalStatus 为未知脏值 → 拒绝（不猜测它想表达什么）")
    void unknownTechnicalStatusIsRejected() {
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> review(candidate("PASSED_MAYBE", 90), true));
        assertEquals(409, e.getStatus().value());
    }

    @Test
    @DisplayName("旧报告 JSON 损坏 → 拒绝而不是 500")
    void brokenLegacyReportIsRejected() {
        ArticleCandidate c = candidate(null, 90);
        c.setReportJson("not-json");

        ResponseStatusException e = assertThrows(ResponseStatusException.class, () -> review(c, true));
        assertEquals(409, e.getStatus().value());
    }

    // ---------------------------------------------------------------- 其他守卫

    @Test
    @DisplayName("非 pending_review 状态不可再审核（防重复审核）")
    void alreadyReviewedIsRejected() {
        ArticleCandidate c = candidate("passed", 90);
        c.setStatus("reviewed");
        ResponseStatusException e = assertThrows(ResponseStatusException.class, () -> review(c, true));
        assertEquals(409, e.getStatus().value());
    }

    @Test
    @DisplayName("版本不匹配 → 409（乐观锁，防并发覆盖）")
    void staleVersionIsRejected() {
        ArticleCandidate c = candidate("passed", 90);
        when(candidateRepo.findById(1)).thenReturn(Optional.of(c));
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.review(10, 1, 99L, true, "意见", "dietitian-a"));
        assertEquals(409, e.getStatus().value());
    }

    @Test
    @DisplayName("审核意见为空 → 400（不能无理由放行）")
    void emptyNoteIsRejected() {
        ArticleCandidate c = candidate("passed", 90);
        when(candidateRepo.findById(1)).thenReturn(Optional.of(c));
        ResponseStatusException e = assertThrows(ResponseStatusException.class,
                () -> service.review(10, 1, 1L, true, "  ", "dietitian-a"));
        assertEquals(400, e.getStatus().value());
    }

    @Test
    @DisplayName("低分标记不会让审核意见超出 2000 字上限")
    void lowScoreMarkKeepsNoteWithinLimit() {
        ArticleCandidate c = candidate("passed", 30);
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 2000; i++) sb.append("字");
        when(candidateRepo.findById(1)).thenReturn(Optional.of(c));

        ArticleCandidate out = service.review(10, 1, 1L, true, sb.toString(), "dietitian-a");

        assertTrue(out.getReviewNote().length() <= 2000,
                "追加标记后不能超过 2000 字，实际 " + out.getReviewNote().length());
        assertTrue(out.getReviewNote().contains("低分放行"), "截断时也要保住尾部标记");
    }
}
