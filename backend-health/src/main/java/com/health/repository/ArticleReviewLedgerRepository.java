package com.health.repository;

import com.health.entity.ArticleReviewLedger;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface ArticleReviewLedgerRepository extends JpaRepository<ArticleReviewLedger, Integer> {

    List<ArticleReviewLedger> findByCandidateIdOrderByReviewedAtDescIdDesc(Integer candidateId);

    List<ArticleReviewLedger> findByArticleIdOrderByReviewedAtDescIdDesc(Integer articleId);

    /** 发布闸门只认人工通过记录；ai_precheck 不在查询范围内。 */
    Optional<ArticleReviewLedger> findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(
            Integer candidateId, String kind, String decision);
}
