package com.health.repository;

import com.health.entity.ArticleGenerationArtifact;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;
import java.util.Optional;

public interface ArticleGenerationArtifactRepository
        extends JpaRepository<ArticleGenerationArtifact, Integer> {

    Optional<ArticleGenerationArtifact> findByGenerationId(String generationId);

    /** 补偿任务：扫描"登记了但长时间没有结果"的任务（updatedAt 是毫秒时间戳）。 */
    List<ArticleGenerationArtifact> findByStatusAndUpdatedAtBefore(String status, long cutoff);

    /**
     * 原子领取一条待补偿任务。
     *
     * <p>用 {@code updatedAt} 做乐观锁：只有当前实例读到的还是那个旧时间戳时才更新成功。
     * 用户手动重试或别的实例先领走时返回 0，本次跳过，避免同一个任务被重复回放。</p>
     */
    @Modifying
    @Transactional
    @Query("update ArticleGenerationArtifact a set a.updatedAt = :now "
            + "where a.generationId = :generationId and a.status = :status and a.updatedAt = :expected")
    int claimForRecovery(@Param("generationId") String generationId,
                         @Param("status") String status,
                         @Param("expected") long expected,
                         @Param("now") long now);
}
