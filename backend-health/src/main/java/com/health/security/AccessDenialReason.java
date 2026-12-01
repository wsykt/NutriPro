package com.health.security;

/**
 * 授权拒绝的具体原因。
 *
 * <p>需求要求"拒绝要可区分"：未登录、无权、关系已失效不能被压成同一个错误。
 * 调用方（前端/内部服务）按 {@code errorCode} 分支，不解析文案。</p>
 */
public enum AccessDenialReason {

    /** 允许，不是拒绝。 */
    NONE(""),

    /** 没有认证态：应提示重新登录（HTTP 401）。 */
    UNAUTHENTICATED("请先登录"),

    /** 与目标用户之间没有任何（含历史）关系：普通越权（HTTP 403）。 */
    NOT_RELATED("无权操作该用户的数据"),

    /** 代管邀请尚未被目标用户确认：关系未生效（HTTP 403）。 */
    RELATION_PENDING("代管关系尚未确认，暂不能操作该用户的数据"),

    /** 代管关系已被拒绝或解除：关系已失效（HTTP 403）。 */
    RELATION_REVOKED("代管关系已失效，请重新确认授权"),

    /** 关系已确认，但约定的生效时间还没到（HTTP 403）。 */
    RELATION_NOT_YET_EFFECTIVE("代管授权尚未生效"),

    /** 关系已确认，但约定的有效期已过（HTTP 403）。 */
    RELATION_EXPIRED("代管授权已过期，请重新确认"),

    /** 关系有效，但该动作不在代管授权范围内（HTTP 403）。 */
    ACTION_NOT_IN_SCOPE("当前代管授权不包含该操作"),

    /**
     * 旧入口带 {@code targetUserId} 以他人身份操作：收口后一律拒绝（HTTP 403）。
     *
     * <p>与被监护人本人无关，也与具体关系状态无关：调用方应改用
     * {@code /api/delegation/{relationId}}，由服务端从关系推导 subject。</p>
     */
    LEGACY_TARGET_NOT_SUPPORTED("该入口不支持以他人身份操作，请改用 /api/delegation/{relationId}"),

    /**
     * 授权查询本身不可用（数据库等）：fail-closed 拒绝（HTTP 503）。
     *
     * <p>与"无权"分开：这是"现在判断不了"，不是"你不配"。混成 403 会让
     * 用户以为自己被取消了权限，运维也看不到基础设施故障。</p>
     */
    LOOKUP_UNAVAILABLE("暂时无法校验授权，请稍后重试");

    private final String defaultMessage;

    AccessDenialReason(String defaultMessage) {
        this.defaultMessage = defaultMessage;
    }

    public String getDefaultMessage() {
        return defaultMessage;
    }
}
