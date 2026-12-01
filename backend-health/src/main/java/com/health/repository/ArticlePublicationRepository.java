package com.health.repository;

import com.health.entity.ArticlePublication;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

/**
 * 发布记录仓库。
 *
 * 刻意**不**暴露 delete / deleteAll —— 这是只追加的事件流，删掉就无法回答
 * "这篇文章被谁在什么时候改过"。
 */
public interface ArticlePublicationRepository extends JpaRepository<ArticlePublication, Integer> {

    /** 文章的全部发布/回滚历史，最新的在前 */
    List<ArticlePublication> findByArticleIdOrderByPublishedAtDesc(Integer articleId);

    /** 幂等查询：同一个键只应有一条记录 */
    Optional<ArticlePublication> findByIdempotencyKey(String idempotencyKey);
}
