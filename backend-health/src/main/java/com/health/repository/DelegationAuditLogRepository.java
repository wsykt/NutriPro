package com.health.repository;

import com.health.entity.DelegationAuditLog;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface DelegationAuditLogRepository extends JpaRepository<DelegationAuditLog, Long> {

    List<DelegationAuditLog> findByRelationIdOrderByAuditIdAsc(Integer relationId);

    long countByRelationId(Integer relationId);
}
