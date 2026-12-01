package com.health.repository;

import com.health.entity.ArticleCandidate;
import org.springframework.data.jpa.repository.JpaRepository;
import java.util.List;
import java.util.Optional;

public interface ArticleCandidateRepository extends JpaRepository<ArticleCandidate, Integer> {
    List<ArticleCandidate> findByArticleIdOrderByCreatedAtDesc(Integer articleId);

    /**
     * 按生成任务查候选 —— 用于"保存成功但响应丢失"后的重试去重。
     *
     * <p>用 Optional 而不是 List：一个 generationId 只该产出一份候选。
     * 如果数据库里真有多条，说明去重逻辑曾经失效过，这时抛异常比随便挑一条好。</p>
     */
    Optional<ArticleCandidate> findFirstByGenerationId(String generationId);

    /**
     * 按发布状态查候选 —— 用于已发布文章的来源待复核清单（docs/350）。
     *
     * <p>只读扫描：撤回后不自动下架，靠这个查询把"引用了非 confirmed 食物"的文章找出来。</p>
     */
    List<ArticleCandidate> findByPublishStatus(String publishStatus);
}
