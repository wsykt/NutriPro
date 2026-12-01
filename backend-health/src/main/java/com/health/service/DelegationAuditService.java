package com.health.service;

import com.health.entity.DelegationAuditLog;
import com.health.repository.DelegationAuditLogRepository;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;

/**
 * 代管审计写入与读取的唯一入口。
 *
 * <p>写方法默认加入调用方事务：关系确认/撤销与审计行一起提交，
 * 不会出现"关系变了但没留痕"的中间态。</p>
 */
@Service
public class DelegationAuditService {

    private final DelegationAuditLogRepository repository;

    public DelegationAuditService(DelegationAuditLogRepository repository) {
        this.repository = repository;
    }

    @Transactional
    public DelegationAuditLog record(Integer relationId, Integer actorId, Integer subjectId,
                                     String action, String decision, String reason,
                                     String requestId, String detail) {
        DelegationAuditLog log = new DelegationAuditLog();
        log.setRelationId(relationId);
        log.setActorId(actorId);
        log.setSubjectId(subjectId);
        log.setAction(action);
        log.setDecision(decision);
        log.setReason(reason);
        log.setRequestId(requestId);
        log.setDetail(detail);
        return repository.save(log);
    }

    public List<DelegationAuditLog> listByRelation(Integer relationId) {
        return repository.findByRelationIdOrderByAuditIdAsc(relationId);
    }

    public long countByRelation(Integer relationId) {
        return repository.countByRelationId(relationId);
    }
}
