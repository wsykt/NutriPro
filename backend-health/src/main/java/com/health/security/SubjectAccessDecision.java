package com.health.security;

/**
 * 一次"actor 能否对 subject 执行 action"的判定结果。
 *
 * <p>不可变值对象：判定与执行分离，调用方可以先把结论拿在手里（例如长任务
 * 启动时），在真正写库前再判一次做对比——撤销必须能让在途任务停下来。</p>
 */
public final class SubjectAccessDecision {

    private final Integer actorId;
    private final Integer subjectId;
    private final AccessAction action;
    private final boolean allowed;
    private final AccessDenialReason reason;

    private SubjectAccessDecision(Integer actorId, Integer subjectId, AccessAction action,
                                  boolean allowed, AccessDenialReason reason) {
        this.actorId = actorId;
        this.subjectId = subjectId;
        this.action = action;
        this.allowed = allowed;
        this.reason = reason;
    }

    static SubjectAccessDecision allow(Integer actorId, Integer subjectId, AccessAction action) {
        return new SubjectAccessDecision(actorId, subjectId, action, true, AccessDenialReason.NONE);
    }

    static SubjectAccessDecision deny(Integer actorId, Integer subjectId, AccessAction action,
                                      AccessDenialReason reason) {
        return new SubjectAccessDecision(actorId, subjectId, action, false, reason);
    }

    public Integer getActorId() {
        return actorId;
    }

    /** 判定通过时的数据归属人；被拒绝时仍回填请求指向的 subject（便于日志）。 */
    public Integer getSubjectId() {
        return subjectId;
    }

    public AccessAction getAction() {
        return action;
    }

    public boolean isAllowed() {
        return allowed;
    }

    public AccessDenialReason getReason() {
        return reason;
    }

    /** 是否"未登录"，用于 401 与 403 的分流。 */
    public boolean isUnauthenticated() {
        return !allowed && reason == AccessDenialReason.UNAUTHENTICATED;
    }

    @Override
    public String toString() {
        return "SubjectAccessDecision{actor=" + actorId + ", subject=" + subjectId
                + ", action=" + action + ", allowed=" + allowed + ", reason=" + reason + '}';
    }
}
