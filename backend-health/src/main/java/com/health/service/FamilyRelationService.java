package com.health.service;

import com.health.entity.FamilyRelation;
import com.health.entity.User;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessAction;
import com.health.security.DelegationDeniedException;
import com.health.security.DelegationGrant;
import com.health.security.SubjectRelationGateway;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;
import java.util.Set;

import lombok.extern.slf4j.Slf4j;

@Slf4j
@Service
public class FamilyRelationService implements SubjectRelationGateway {

    private final FamilyRelationRepository relationRepository;
    private final UserRepository userRepository;
    private final DelegationAuditService auditService;

    /**
     * 保留两参构造：既有单测直接 new，不依赖审计表。
     * Spring 使用下面的三参构造。
     */
    public FamilyRelationService(FamilyRelationRepository relationRepository, UserRepository userRepository) {
        this(relationRepository, userRepository, null);
    }

    @Autowired
    public FamilyRelationService(FamilyRelationRepository relationRepository,
                                 UserRepository userRepository,
                                 DelegationAuditService auditService) {
        this.relationRepository = relationRepository;
        this.userRepository = userRepository;
        this.auditService = auditService;
    }

    /**
     * 当前用户发出邀请："我(guardian) 想要监护 wardUsername 这个亲属"。
     *
     * <p>兼容旧入口：未指定范围时按历史全量范围处理。</p>
     */
    @Transactional
    public FamilyRelation addRelation(Integer guardianUserId, String wardUsername) {
        return addRelation(guardianUserId, wardUsername, null, null, null);
    }

    /**
     * 带授权范围与生效期的邀请。
     *
     * @param scope          逗号分隔的 {@link AccessAction}；null 表示历史全量范围
     * @param effectiveFrom  生效起点；null 表示确认时取确认时间
     * @param effectiveUntil 失效终点；null 表示不设终点
     */
    @Transactional
    public FamilyRelation addRelation(Integer guardianUserId, String wardUsername, String scope,
                                      LocalDateTime effectiveFrom, LocalDateTime effectiveUntil) {
        log.info("开始添加亲属关系, guardianId={}, wardUsername={}, scope={}", guardianUserId, wardUsername, scope);
        if (wardUsername == null || wardUsername.trim().isEmpty()) {
            throw new RuntimeException("亲属用户名不能为空");
        }
        String normalizedScope = normalizeInvitationScope(scope);
        if (effectiveFrom != null && effectiveUntil != null && !effectiveUntil.isAfter(effectiveFrom)) {
            throw DelegationDeniedException.invalid("代管有效期必须晚于生效时间");
        }
        User ward = userRepository.findByUsername(wardUsername.trim())
                .orElseThrow(() -> new RuntimeException("该用户名不存在"));
        if (ward.getUserId().equals(guardianUserId)) {
            throw new RuntimeException("不能将自己添加为亲属");
        }
        // 禁止双向嵌套：如果 ward 已经把 guardian 加为亲属，则不允许
        Optional<FamilyRelation> reverse = relationRepository.findByGuardianIdAndWardId(
                ward.getUserId(), guardianUserId);
        if (reverse.isPresent() && !"rejected".equals(reverse.get().getStatus())) {
            throw new RuntimeException("对方已将您添加为亲属，不允许建立双向监护关系");
        }
        // 不允许重复添加；已生效的关系不能被监护人单方面改范围
        Optional<FamilyRelation> existing = relationRepository.findByGuardianIdAndWardId(
                guardianUserId, ward.getUserId());
        if (existing.isPresent()) {
            FamilyRelation r = existing.get();
            if ("confirmed".equals(r.getStatus())) {
                return withNames(r);
            }
            r.setStatus("pending");
            r.setScope(normalizedScope);
            r.setEffectiveFrom(effectiveFrom);
            r.setEffectiveUntil(effectiveUntil);
            r.setAuthorizedAt(null);
            r.setAuthorizedBy(null);
            r.setRevokedAt(null);
            r.setRevokedBy(null);
            FamilyRelation saved = relationRepository.save(r);
            auditInvitation(saved, "reissued");
            return withNames(saved);
        }
        FamilyRelation relation = new FamilyRelation();
        relation.setGuardianId(guardianUserId);
        relation.setWardId(ward.getUserId());
        relation.setStatus("pending");
        relation.setScope(normalizedScope);
        relation.setEffectiveFrom(effectiveFrom);
        relation.setEffectiveUntil(effectiveUntil);
        FamilyRelation saved = relationRepository.save(relation);
        auditInvitation(saved, "created");
        return withNames(saved);
    }

    @Transactional
    public FamilyRelation confirmRelation(Integer userId, Integer relationId) {
        FamilyRelation r = relationRepository.findById(relationId)
                .orElseThrow(() -> new RuntimeException("关系不存在"));
        if (!r.getWardId().equals(userId)) {
            throw new RuntimeException("只有被监护人可以确认邀请");
        }
        if (!"pending".equals(r.getStatus())) {
            throw new RuntimeException("当前状态不可确认");
        }
        LocalDateTime now = LocalDateTime.now();
        r.setStatus("confirmed");
        r.setAuthorizedAt(now);
        r.setAuthorizedBy(userId);
        r.setRevokedAt(null);
        r.setRevokedBy(null);
        if (r.getEffectiveFrom() == null) {
            r.setEffectiveFrom(now);
        }
        FamilyRelation saved = relationRepository.save(r);
        audit(saved, userId, r.getGuardianId(), "RELATION_CONFIRMED", "ALLOW", null,
                "scope=" + safeScope(r) + ";from=" + r.getEffectiveFrom() + ";until=" + r.getEffectiveUntil());
        return withNames(saved);
    }

    @Transactional
    public FamilyRelation rejectRelation(Integer userId, Integer relationId) {
        FamilyRelation r = relationRepository.findById(relationId)
                .orElseThrow(() -> new RuntimeException("关系不存在"));
        if (!r.getWardId().equals(userId)) {
            throw new RuntimeException("只有被监护人可以拒绝邀请");
        }
        LocalDateTime now = LocalDateTime.now();
        r.setStatus("rejected");
        r.setRevokedAt(now);
        r.setRevokedBy(userId);
        FamilyRelation saved = relationRepository.save(r);
        audit(saved, userId, r.getGuardianId(), "RELATION_REJECTED", "ALLOW", null, "by=ward");
        return withNames(saved);
    }

    public List<FamilyRelation> getMyWards(Integer guardianId) {
        return withNames(relationRepository.findByGuardianIdAndStatus(guardianId, "confirmed"));
    }

    public List<FamilyRelation> getMyGuardians(Integer wardId) {
        return withNames(relationRepository.findByWardIdAndStatus(wardId, "confirmed"));
    }

    public List<FamilyRelation> getPendingInvitations(Integer userId) {
        return withNames(relationRepository.findByWardIdAndStatus(userId, "pending"));
    }

    /**
     * 解除代管关系。
     *
     * <p>2026-11-14 起由"物理删除"改为<b>写终态</b>（{@code rejected}）：
     * 删除后无法回答"是从来没有关系，还是授权被撤销了"，而这正是拒绝原因
     * 需要区分的地方。终态行本身也让 {@link #isConfirmedGuardian} 立即返回
     * false —— 撤销后下一次请求、以及在途任务落库前的复查都会失败。</p>
     *
     * <p>保留状态值 {@code rejected} 而不新增 {@code revoked}：家庭关系表的
     * CHECK 约束只允许 pending / confirmed / rejected，新增枚举值需要改表，
     * 而本包不改 schema。语义上 {@code rejected} 统一表示"关系未成立或已终止"。</p>
     */
    @Transactional
    public void deleteRelation(Integer userId, Integer relationId) {
        FamilyRelation r = relationRepository.findById(relationId)
                .orElseThrow(() -> new RuntimeException("关系不存在"));
        if (!r.getGuardianId().equals(userId) && !r.getWardId().equals(userId)) {
            throw new RuntimeException("无权操作此关系");
        }
        // 撤销幂等：重复撤销不刷新首次撤销时间，也不重复写审计
        if ("rejected".equals(r.getStatus()) && r.getRevokedAt() != null) {
            return;
        }
        LocalDateTime now = LocalDateTime.now();
        r.setStatus("rejected");
        r.setRevokedAt(now);
        r.setRevokedBy(userId);
        FamilyRelation saved = relationRepository.save(r);
        boolean byGuardian = userId.equals(r.getGuardianId());
        Integer subjectId = byGuardian ? r.getWardId() : r.getGuardianId();
        audit(saved, userId, subjectId, "RELATION_REVOKED", "ALLOW", null,
                "by=" + (byGuardian ? "guardian" : "ward"));
        log.info("解除代管关系: relationId={}, guardianId={}, wardId={}, by={}",
                relationId, r.getGuardianId(), r.getWardId(), userId);
    }

    /**
     * 取关系的完整授权快照。注意：Mockito 未打桩时 {@code findBy...} 可能返回 null，
     * 这里按"没有快照"处理，让策略回退到旧的布尔判定。
     */
    @Override
    public DelegationGrant findGrant(Integer guardianId, Integer wardId) {
        if (guardianId == null || wardId == null) return null;
        Optional<FamilyRelation> relation = relationRepository.findByGuardianIdAndWardId(guardianId, wardId);
        if (relation == null) return null;
        return relation.map(DelegationGrant::from).orElse(null);
    }

    /**
     * 判断 guardianId 是否是 wardId 的已确认监护人。
     *
     * <p>保留旧口径给没有 {@link #findGrant} 能力的调用方；带范围/生效期/撤销
     * 的完整判定走 {@link DelegationGrant#evaluate}。</p>
     */
    @Override
    public boolean isConfirmedGuardian(Integer guardianId, Integer wardId) {
        if (guardianId == null || wardId == null) return false;
        return relationRepository.existsByGuardianIdAndWardIdAndStatus(guardianId, wardId, "confirmed");
    }

    /** 是否存在尚未确认的代管邀请（用于区分"关系未生效"与"无关"）。 */
    @Override
    public boolean isPendingRelation(Integer guardianId, Integer wardId) {
        if (guardianId == null || wardId == null) return false;
        Optional<FamilyRelation> relation = relationRepository.findByGuardianIdAndWardId(guardianId, wardId);
        return relation != null && relation.isPresent() && "pending".equals(relation.get().getStatus());
    }

    /** 关系是否已被拒绝或被当事人解除（用于区分"关系已失效"与"无关"）。 */
    @Override
    public boolean isRevokedRelation(Integer guardianId, Integer wardId) {
        if (guardianId == null || wardId == null) return false;
        Optional<FamilyRelation> relation = relationRepository.findByGuardianIdAndWardId(guardianId, wardId);
        return relation != null && relation.isPresent() && "rejected".equals(relation.get().getStatus());
    }

    // —— 工具方法 ——

    /**
     * 邀请范围校验：null 表示旧入口（历史全量），显式空串/未知动作/关系管理动作一律拒绝。
     */
    private String normalizeInvitationScope(String scope) {
        if (scope == null) {
            return DelegationGrant.LEGACY_FULL_SCOPE;
        }
        if (scope.trim().isEmpty()) {
            throw DelegationDeniedException.invalid("代管范围不能为空");
        }
        if (scope.toUpperCase().contains(AccessAction.MANAGE_RELATION.name())) {
            throw DelegationDeniedException.invalid("关系管理动作不能委托给代管人");
        }
        Set<AccessAction> actions = DelegationGrant.parseScope(scope);
        if (actions.isEmpty()) {
            throw DelegationDeniedException.invalid("代管范围不包含任何已知动作");
        }
        return DelegationGrant.normalizeScope(scope);
    }

    private void auditInvitation(FamilyRelation relation, String phase) {
        audit(relation, relation.getGuardianId(), relation.getWardId(), "RELATION_INVITED", "ALLOW", null,
                phase + ";scope=" + safeScope(relation) + ";from=" + relation.getEffectiveFrom()
                        + ";until=" + relation.getEffectiveUntil());
    }

    private void audit(FamilyRelation relation, Integer actorId, Integer subjectId,
                       String action, String decision, String reason, String detail) {
        if (auditService == null || relation == null || relation.getRelationId() == null) {
            return;
        }
        auditService.record(relation.getRelationId(), actorId, subjectId, action, decision, reason,
                null, detail);
    }

    private String safeScope(FamilyRelation relation) {
        return relation.getScope() == null ? DelegationGrant.LEGACY_FULL_SCOPE : relation.getScope();
    }

    // —— 工具方法：填充用户名返回前端 ——
    private FamilyRelation withNames(FamilyRelation r) {
        if (r == null) return null;
        userRepository.findById(r.getGuardianId()).ifPresent(u -> r.setGuardianUsername(u.getUsername()));
        userRepository.findById(r.getWardId()).ifPresent(u -> r.setWardUsername(u.getUsername()));
        return r;
    }

    private List<FamilyRelation> withNames(List<FamilyRelation> list) {
        for (FamilyRelation r : list) withNames(r);
        return list;
    }
}
