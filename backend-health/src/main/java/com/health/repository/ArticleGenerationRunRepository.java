package com.health.repository;

import com.health.entity.ArticleGenerationRun;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;

@Repository
public interface ArticleGenerationRunRepository extends JpaRepository<ArticleGenerationRun, Integer> {

    List<ArticleGenerationRun> findByTopicGroupIdOrderByCreatedAtDesc(String topicGroupId);

    List<ArticleGenerationRun> findByDecisionOrderByCreatedAtDesc(String decision);

    List<ArticleGenerationRun> findAllByOrderByCreatedAtDesc();
}
