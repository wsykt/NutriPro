package com.health.service;

import com.health.dto.AddMealRequest;
import com.health.entity.DietMeal;
import com.health.entity.DelegationAuditLog;
import com.health.entity.FamilyRelation;
import com.health.repository.FamilyRelationRepository;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.DelegationDeniedException;
import com.health.security.DelegationGrant;
import org.springframework.dao.DataAccessException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import javax.persistence.EntityManager;
import javax.persistence.PersistenceContext;
import java.time.LocalDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * 家属代管：按 relationId 进行服务端判定与操作。
 *
 * <p>与旧 {@code targetUserId} 入口的区别：本入口<b>不接受任何 subject 参数</b>，
 * 数据归属人只能由服务端从关系行推导。关系不存在/不属于当前登录人一律同一个
 * 404，不泄露"这个 relationId 存在但你没权"。</p>
 *
 * <p>撤销即时生效：每次判定都重新读库，并在写入前再判一次。读库前清除
 * JPA 一级缓存，避免同一请求内拿到撤销前的旧快照。</p>
 */
@Service
public class DelegationService {

    private final FamilyRelationRepository relationRepository;
    private final FamilyRelationService relationService;
    private final DelegationAuditService auditService;
    private final DietService dietService;

    @PersistenceContext
    private EntityManager entityManager;

    public DelegationService(FamilyRelationRepository relationRepository,
                             FamilyRelationService relationService,
                             DelegationAuditService auditService,
                             DietService dietService) {
        this.relationRepository = relationRepository;
        this.relationService = relationService;
        this.auditService = auditService;
        this.dietService = dietService;
    }

    /**
     * 监护人发起带范围与生效期的邀请；被监护人确认后授权才成立。
     */
    public FamilyRelation createInvitation(Integer guardianId, String wardUsername,
                                           List<String> scope, LocalDateTime effectiveFrom,
                                           LocalDateTime effectiveUntil) {
        String scopeText;
        if (scope == null || scope.isEmpty()) {
            throw DelegationDeniedException.invalid("代管范围不能为空");
        }
        StringBuilder sb = new StringBuilder();
        for (String item : scope) {
            if (item == null || item.trim().isEmpty()) continue;
            if (sb.length() > 0) sb.append(',');
            sb.append(item.trim());
        }
        scopeText = sb.toString();
        if (scopeText.isEmpty()) {
            throw DelegationDeniedException.invalid("代管范围不能为空");
        }
        return relationService.addRelation(guardianId, wardUsername, scopeText, effectiveFrom, effectiveUntil);
    }

    /** 被监护人确认邀请：写入授权时间与授权人，形成"谁在什么时候同意"的证据。 */
    public FamilyRelation confirm(Integer wardId, Integer relationId) {
        return relationService.confirmRelation(wardId, relationId);
    }

    /**
     * 监护人主动解除或被监护人撤销；撤销时间与撤销人写入关系行。
     *
     * <p>SQLite 写锁竞争下撤销可能瞬时失败（docs/333 SEC-05）。撤销本身幂等
     * （{@code FamilyRelationService.deleteRelation} 对已撤销行直接返回），
     * 这里做有限次退避重试，尽量让"撤销一次必成"；重试耗尽仍失败则原样抛出，
     * 由 {@code GlobalExceptionHandler} 统一映射为 503 {@code RETRY_LATER}。</p>
     */
    public void revoke(Integer actorId, Integer relationId) {
        for (int attempt = 1; ; attempt++) {
            try {
                relationService.deleteRelation(actorId, relationId);
                return;
            } catch (DataAccessException e) {
                if (!isLockBusy(e) || attempt >= REVOKE_MAX_ATTEMPTS) {
                    throw e;
                }
                long backoff = REVOKE_BACKOFF_BASE_MS * attempt;
                log.warn("撤销代管关系遇到写锁竞争 relationId={} attempt={}，{}ms 后重试",
                        relationId, attempt, backoff);
                try {
                    Thread.sleep(backoff);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
            }
        }
    }

    /**
     * 服务端判定并返回授权快照；失败抛 {@link DelegationDeniedException}。
     *
     * <p>不存在与不属于自己共用同一个 404；只有关系确实属于当前登录人时，
     * 才会区分"未生效/已过期/动作越界/已撤销"。</p>
     */
    public DelegationGrant requireGrant(Integer actorId, Integer relationId, AccessAction action) {
        return requireGrant(actorId, relationId, action, null);
    }

    public DelegationGrant requireGrant(Integer actorId, Integer relationId, AccessAction action,
                                        String requestId) {
        FamilyRelation relation = loadFresh(relationId);
        if (relation == null || !Objects.equals(actorId, relation.getGuardianId())) {
            throw DelegationDeniedException.notFound();
        }
        DelegationGrant grant = DelegationGrant.from(relation);
        AccessDenialReason reason = grant.evaluate(LocalDateTime.now(), action);
        if (reason != AccessDenialReason.NONE) {
            auditDenial(grant, action, reason, requestId);
            throw DelegationDeniedException.from(reason);
        }
        return grant;
    }

    /**
     * 代管读取：subject 来自关系行，不接受请求体/查询参数自报。
     */
    public Map<String, Object> context(Integer actorId, Integer relationId, String requestId) {
        DelegationGrant grant = requireGrant(actorId, relationId, AccessAction.READ, requestId);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("relationId", grant.getRelationId());
        data.put("subjectId", grant.getWardId());
        data.put("status", grant.getStatus());
        data.put("scope", grant.scopeText());
        data.put("effectiveFrom", grant.getEffectiveFrom());
        data.put("effectiveUntil", grant.getEffectiveUntil());
        data.put("authorizedAt", grant.getAuthorizedAt());
        data.put("authorizedBy", grant.getAuthorizedBy());
        auditAllow(grant, AccessAction.READ, requestId, "context");
        return data;
    }

    /**
     * 代管读取被监护人的饮食记录。
     */
    public List<Map<String, Object>> readDiet(Integer actorId, Integer relationId, String date,
                                              String requestId) {
        DelegationGrant grant = requireGrant(actorId, relationId, AccessAction.READ, requestId);
        List<Map<String, Object>> meals = dietService.getMealsByDate(grant.getWardId(), date);
        auditAllow(grant, AccessAction.READ, requestId,
                "diet;date=" + date + ";count=" + (meals == null ? 0 : meals.size()));
        return meals;
    }

    /**
     * 代管写入一餐。
     *
     * <p>落库前重新判定一次：即使请求开始时关系还有效，只要在写入前已被撤销，
     * 本次写入也必须失败。归属人全程取关系推导值，不取请求里的任何 ID。</p>
     */
    @Transactional
    public DietMeal writeMeal(Integer actorId, Integer relationId, AddMealRequest request,
                              String requestId) {
        // 第一次判定：快速拒绝明显无效的请求
        requireGrant(actorId, relationId, AccessAction.WRITE, requestId);
        // 落库前复查：撤销/过期在两次判定之间发生时，这里会拒绝
        DelegationGrant grant = requireGrant(actorId, relationId, AccessAction.WRITE, requestId);
        DietMeal meal = dietService.addMeal(grant.getWardId(), request);
        // 审计与业务写入同事务（docs/333 SEC-04）：审计失败则业务一起回滚，
        // 不会出现"数据已写、审计缺失"的不可举证状态。
        auditAllow(grant, AccessAction.WRITE, requestId,
                "diet;mealId=" + (meal == null ? null : meal.getMealId()));
        return meal;
    }

    /**
     * 审计查询：只允许关系双方；其他人一律与"不存在"同构。
     */
    public List<DelegationAuditLog> listAudit(Integer actorId, Integer relationId) {
        FamilyRelation relation = loadFresh(relationId);
        if (relation == null
                || (!Objects.equals(actorId, relation.getGuardianId())
                && !Objects.equals(actorId, relation.getWardId()))) {
            throw DelegationDeniedException.notFound();
        }
        return auditService.listByRelation(relationId);
    }

    /**
     * 供长任务在落库前复查使用：不返回数据，只做判定。
     */
    public void recheck(Integer actorId, Integer relationId, AccessAction action, String requestId) {
        requireGrant(actorId, relationId, action, requestId);
    }

    // —— 内部工具 ——

    private static final org.slf4j.Logger log =
            org.slf4j.LoggerFactory.getLogger(DelegationService.class);

    /** 撤销重试上限与退避基数（50ms、100ms）。 */
    private static final int REVOKE_MAX_ATTEMPTS = 3;
    private static final long REVOKE_BACKOFF_BASE_MS = 50L;

    /**
     * 是否是"锁冲突/忙"这类可重试的数据库错误。
     *
     * <p>与 {@code GlobalExceptionHandler.isLockBusy} 同口径：SQLite 的
     * SQLITE_BUSY 会被 Hibernate/Spring 包好几层，必须逐层看 cause。</p>
     */
    private static boolean isLockBusy(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof org.springframework.dao.CannotAcquireLockException
                    || t instanceof org.springframework.dao.PessimisticLockingFailureException
                    || t instanceof org.springframework.dao.QueryTimeoutException) {
                return true;
            }
            String msg = t.getMessage();
            if (msg != null) {
                String m = msg.toLowerCase();
                if (m.contains("sqlite_busy") || m.contains("database is locked")
                        || m.contains("database table is locked")) {
                    return true;
                }
            }
            if (t.getCause() == t) break;
        }
        return false;
    }

    /**
     * 强制从数据库读最新关系。
     *
     * <p>Spring Boot 默认开启 OpenEntityManagerInView，同一请求内两次 findById
     * 会命中一级缓存；撤销发生在两次读取之间时，第二次会拿到旧状态。写入前
     * 必须 clear 才能让"撤销即时生效"真正成立。</p>
     */
    private FamilyRelation loadFresh(Integer relationId) {
        if (relationId == null) return null;
        if (entityManager != null) {
            try {
                entityManager.clear();
            } catch (RuntimeException ignored) {
                // 没有活动持久化上下文时 clear 可能失败；后续 findById 仍会查库
            }
        }
        return relationRepository.findById(relationId).orElse(null);
    }

    private void auditAllow(DelegationGrant grant, AccessAction action, String requestId, String detail) {
        auditService.record(grant.getRelationId(), grant.getGuardianId(), grant.getWardId(),
                action.name(), "ALLOW", null, requestId, detail);
    }

    private void auditDenial(DelegationGrant grant, AccessAction action, AccessDenialReason reason,
                             String requestId) {
        try {
            auditService.record(grant.getRelationId(), grant.getGuardianId(), grant.getWardId(),
                    action.name(), "DENY", reason.name(), requestId, "denied");
        } catch (RuntimeException e) {
            // 审计失败不能把"拒绝"变成 500：拒绝仍应返回给调用方
            log.warn("代管拒绝审计写入失败 relationId={}: {}", grant.getRelationId(), e.getMessage());
        }
    }
}
