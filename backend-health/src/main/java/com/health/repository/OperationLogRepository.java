package com.health.repository;

import com.health.entity.OperationLog;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

/** 操作记录仓库（T2 / C03）。只用于"按 operationId 查证"和审计。 */
public interface OperationLogRepository extends JpaRepository<OperationLog, String> {

    Optional<OperationLog> findByOperationId(String operationId);

    /** 某人的最近操作，用于"我有哪些结果待确认" */
    List<OperationLog> findTop20ByActorIdOrderByCreatedAtDesc(Integer actorId);

    /**
     * 清理过期记录（T2 遗留：这张表会一直增长）。
     *
     * 为什么要有保留期：操作记录是审计用途，不是业务数据。
     * 无限增长会让表越来越大、查询越来越慢，而超过保留期的记录几乎不会被查。
     *
     * 保留多久由配置决定（默认 90 天）—— 太短会影响追溯，
     * 太长会拖累性能，需要按合规要求调。
     */
    @org.springframework.data.jpa.repository.Modifying
    @org.springframework.data.jpa.repository.Query(
            "DELETE FROM OperationLog o WHERE o.createdAt < :before")
    int deleteByCreatedAtBefore(@org.springframework.data.repository.query.Param("before") long before);
}
