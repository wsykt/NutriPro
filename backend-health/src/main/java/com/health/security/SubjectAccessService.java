package com.health.security;

import com.health.service.FamilyRelationService;
import org.springframework.stereotype.Service;

/**
 * Spring 外壳：把 {@link SubjectAccessPolicy} 接到真实的亲属关系数据上。
 *
 * <p>需要"先查一次、稍后再查一次"的场景（长任务、批量循环）应通过本服务，
 * 而不是各自内联关系判断——撤销能否即时生效，取决于所有写入点是否都
 * 在落库前重新走这里。</p>
 */
@Service
public class SubjectAccessService {

    private final FamilyRelationService relationService;

    public SubjectAccessService(FamilyRelationService relationService) {
        this.relationService = relationService;
    }

    public SubjectAccessDecision check(Integer actorId, Integer subjectId, AccessAction action) {
        return SubjectAccessPolicy.decide(actorId, subjectId, action, relationService);
    }

    /**
     * 判定并在拒绝时抛出 {@link SubjectAccessDeniedException}。
     *
     * @return 判定通过时的数据归属人
     */
    public int requireSubject(Integer actorId, Integer subjectId, AccessAction action) {
        SubjectAccessDecision decision = check(actorId, subjectId, action);
        if (!decision.isAllowed()) {
            throw new SubjectAccessDeniedException(decision);
        }
        return decision.getSubjectId();
    }
}
