package com.health.dto;

import java.util.List;

/**
 * 家属代管邀请。动作范围与生效期是授权的一部分，不能只给一个布尔开关。
 */
public class DelegationInvitationRequest {

    private String wardUsername;

    /** READ/WRITE/UPDATE/DELETE/EXPORT 的子集；必填且不能为空。 */
    private List<String> scope;

    /** ISO-8601，如 2026-11-22T00:00:00；为空表示确认时生效。 */
    private String effectiveFrom;

    /** ISO-8601；为空表示不设终点（仍可撤销）。 */
    private String effectiveUntil;

    public String getWardUsername() { return wardUsername; }
    public void setWardUsername(String wardUsername) { this.wardUsername = wardUsername; }

    public List<String> getScope() { return scope; }
    public void setScope(List<String> scope) { this.scope = scope; }

    public String getEffectiveFrom() { return effectiveFrom; }
    public void setEffectiveFrom(String effectiveFrom) { this.effectiveFrom = effectiveFrom; }

    public String getEffectiveUntil() { return effectiveUntil; }
    public void setEffectiveUntil(String effectiveUntil) { this.effectiveUntil = effectiveUntil; }
}
