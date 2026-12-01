package com.health.repository;

import com.health.entity.Article;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;

@Repository
public interface ArticleRepository extends JpaRepository<Article, Integer> {

    List<Article> findByStatusOrderByCreatedAtDesc(String status);

    List<Article> findByCategoryOrderByCreatedAtDesc(String category);

    List<Article> findByAudienceOrderByCreatedAtDesc(String audience);

    @Query("SELECT a FROM Article a WHERE a.status = 'published' AND (:category IS NULL OR a.category = :category) AND (:audience IS NULL OR a.audience = :audience) ORDER BY a.createdAt DESC")
    List<Article> findByCategoryAndAudience(@Param("category") String category, @Param("audience") String audience);

    List<Article> findByTopicOrderByCreatedAtDesc(String topic);

    Optional<Article> findByTitle(String title);

    /** 按主题分组ID查询（用于获取同主题不同篇幅的文章） */
    List<Article> findByTopicGroupIdOrderByLengthTypeAsc(String topicGroupId);

    // ==================== 公开读取路径（一律只出 published） ====================
    // 背景：发布闸门（ArticlePublishGate）会把 pending_review / rejected 的文章
    // 挡在公开列表外，但下面这几个"按维度取"的入口原来不带 status 条件，
    // 被拦下的文章仍能从分类页、话题页、相关推荐里漏出去——闸门就白装了。
    // 注意：findByTopicOrderByCreatedAtDesc 故意不过滤状态，它同时服务于
    // 主题查重与自纠错收集，那些场景必须看到全部状态的文章。

    @Query("SELECT a FROM Article a WHERE a.status = 'published' AND a.category = :category ORDER BY a.createdAt DESC")
    List<Article> findPublishedByCategory(@Param("category") String category);

    @Query("SELECT a FROM Article a WHERE a.status = 'published' AND a.topic = :topic ORDER BY a.createdAt DESC")
    List<Article> findPublishedByTopic(@Param("topic") String topic);

    @Query("SELECT a FROM Article a WHERE a.status = 'published' AND a.topicGroupId = :topicGroupId ORDER BY a.lengthType ASC")
    List<Article> findPublishedByTopicGroupId(@Param("topicGroupId") String topicGroupId);

    @Query("SELECT a FROM Article a WHERE a.status = 'published' ORDER BY a.viewsCount DESC")
    List<Article> findTopByViews();

    @Query("SELECT a FROM Article a WHERE a.status = 'published' ORDER BY a.likesCount DESC")
    List<Article> findTopByLikes();

    @Query("SELECT DISTINCT a.category FROM Article a WHERE a.status = 'published'")
    List<String> findAllCategories();

    @Query("SELECT DISTINCT a.topic FROM Article a WHERE a.status = 'published'")
    List<String> findAllTopics();

    @Query("SELECT a FROM Article a WHERE a.status = 'published' AND (a.title LIKE %:keyword% OR a.content LIKE %:keyword% OR a.tags LIKE %:keyword%)")
    List<Article> searchByKeyword(@Param("keyword") String keyword);

    List<Article> findTopByStatusOrderByCreatedAtDesc(String status);

    /**
     * 内容 CAS 更新（T4，2026-10-27）。
     *
     * 为什么必须是数据库级条件更新
     * ----------------------------
     * 之前发布时是"读出来比对 revision，再 save"——这在并发下完全失效：
     * 两个请求同时读到 revision=7，都判断"匹配"，都写，后写的覆盖先写的，
     * 而且两个都返回成功。真正的 CAS 必须把条件放进 UPDATE 的 WHERE 里，
     * 由数据库保证只有一个能成功。
     *
     * 只更新内容相关字段，**不碰** viewsCount / likesCount —— 读者访问不该影响发布。
     *
     * 用 COALESCE 处理历史数据 contentRevision 为 NULL 的情况（迁移前的老行）。
     *
     * @return 受影响行数。**必须校验等于 1**，0 表示别人先改了。
     */
    @org.springframework.data.jpa.repository.Modifying(clearAutomatically = true)
    @Query("UPDATE Article a SET " +
            "a.content = :content, a.summary = :summary, " +
            "a.contentShort = :contentShort, a.contentMedium = :contentMedium, a.contentLong = :contentLong, " +
            "a.summaryShort = :summaryShort, a.summaryMedium = :summaryMedium, a.summaryLong = :summaryLong, " +
            "a.sourcesJson = :sourcesJson, a.wordCount = :wordCount, " +
            "a.contentRevision = :newRevision, a.contentHash = :newHash, " +
            "a.status = :status, a.updatedAt = :updatedAt " +
            "WHERE a.id = :id AND COALESCE(a.contentRevision, 0) = :expectedRevision")
    int casUpdateContent(@Param("id") Integer id,
                         @Param("expectedRevision") Integer expectedRevision,
                         @Param("content") String content,
                         @Param("summary") String summary,
                         @Param("contentShort") String contentShort,
                         @Param("contentMedium") String contentMedium,
                         @Param("contentLong") String contentLong,
                         @Param("summaryShort") String summaryShort,
                         @Param("summaryMedium") String summaryMedium,
                         @Param("summaryLong") String summaryLong,
                         @Param("sourcesJson") String sourcesJson,
                         @Param("wordCount") Integer wordCount,
                         @Param("newRevision") Integer newRevision,
                         @Param("newHash") String newHash,
                         @Param("status") String status,
                         @Param("updatedAt") java.time.LocalDate updatedAt);

    /** 发布/回滚时写入公开端逐段证据。证据是内容的派生结果，不参与内容哈希。 */
    @org.springframework.data.jpa.repository.Modifying(clearAutomatically = true)
    @Query("UPDATE Article a SET a.evidenceJson = :evidenceJson WHERE a.id = :id")
    int updateEvidence(@Param("id") Integer id, @Param("evidenceJson") String evidenceJson);

    /** 清空所有文章（用于重建 Demo 数据） */
    @org.springframework.data.jpa.repository.Modifying
    @org.springframework.data.jpa.repository.Query("DELETE FROM Article")
    @org.springframework.transaction.annotation.Transactional
    void deleteAllArticles();
}