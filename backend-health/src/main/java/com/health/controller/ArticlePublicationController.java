package com.health.controller;

import com.health.entity.Article;
import com.health.entity.ArticlePublication;
import com.health.repository.ArticlePublicationRepository;
import com.health.service.ArticleCandidateService;
import com.health.util.AuthUtil;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

/**
 * 发布历史与回滚（T5，2026-10-27）。
 *
 * 单独一个 Controller 而不是塞进候选接口：发布记录不只来自候选
 * （将来预览发布、紧急人工发布也会写进来），挂在候选下语义会歪。
 */
@RestController
@RequestMapping("/api/articles/{articleId}/publications")
@PreAuthorize("hasRole('ADMIN')")
public class ArticlePublicationController {

    private final ArticlePublicationRepository publications;
    private final ArticleCandidateService candidateService;

    public ArticlePublicationController(ArticlePublicationRepository publications,
                                        ArticleCandidateService candidateService) {
        this.publications = publications;
        this.candidateService = candidateService;
    }

    /** 发布/回滚历史，最新在前 */
    @GetMapping
    public List<ArticlePublication> history(@PathVariable Integer articleId) {
        return publications.findByArticleIdOrderByPublishedAtDesc(articleId);
    }

    /**
     * 撤回（下线）当前已发布版本。
     *
     * 与回滚不同：回滚换内容是"继续公开"，撤回是"公开面消失"，
     * 文章状态推进到 withdrawn，公开读取路径（列表/详情/搜索/相关推荐）都不再返回。
     * 必须填写原因；同一次撤回重放请带同一个 idempotencyKey。
     */
    @PostMapping("/withdraw")
    public Article withdraw(@PathVariable Integer articleId,
                            @RequestBody(required = false) Map<String, Object> body,
                            @RequestParam(required = false) Long expectedArticleRevision,
                            @RequestParam(required = false) String idempotencyKey,
                            Authentication authentication) {
        String reason = body == null ? null : str(body.get("reason"));
        Long expected = expectedArticleRevision;
        if (expected == null && body != null && body.get("expectedArticleRevision") instanceof Number) {
            expected = ((Number) body.get("expectedArticleRevision")).longValue();
        }
        String key = idempotencyKey;
        if (key == null && body != null) key = str(body.get("idempotencyKey"));

        return candidateService.withdraw(articleId, expected, reason, key,
                AuthUtil.username(authentication));
    }

    /**
     * 回滚到某次发布之前的内容。
     *
     * 只允许"当前版本仍是那次发布产出"的情况 —— 发布后又被编辑过就拒绝，
     * 避免把别人的修改一起抹掉。
     */
    @PostMapping("/{publicationId}/rollback")
    public Article rollback(@PathVariable Integer articleId,
                            @PathVariable Integer publicationId,
                            @RequestBody(required = false) Map<String, Object> body,
                            @RequestParam(required = false) Long expectedArticleRevision,
                            @RequestParam(required = false) String idempotencyKey,
                            Authentication authentication) {
        String reason = body == null ? null : str(body.get("reason"));
        Long expected = expectedArticleRevision;
        if (expected == null && body != null && body.get("expectedArticleRevision") instanceof Number) {
            expected = ((Number) body.get("expectedArticleRevision")).longValue();
        }
        String key = idempotencyKey;
        if (key == null && body != null) key = str(body.get("idempotencyKey"));

        return candidateService.rollback(articleId, publicationId, expected, reason, key,
                AuthUtil.username(authentication));
    }

    private static String str(Object o) {
        return o == null ? null : String.valueOf(o);
    }
}
