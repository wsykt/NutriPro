package com.health.security;

/**
 * 对某个 subject（数据归属人）可执行的动作。
 *
 * <p>代管授权不是"是监护人就能做任何事"，而是<b>逐动作</b>判定。这里的
 * {@link #guardianAllowed} 就是代管动作矩阵的唯一声明处：新增动作默认
 * 拒绝代管，必须在矩阵里显式打开——避免"加了个新接口，监护人顺带就有了权限"。</p>
 *
 * <p>2026-11-14 的矩阵取值与改造前已实现的行为保持一致（读、写、改、删、
 * 导出原本都允许已确认监护人），因此不构成行为回归；差异在于现在每次判定
 * 都显式过一遍矩阵，{@link #MANAGE_RELATION} 这类"处置关系本身"的动作
 * 明确不开放给代管方。</p>
 */
public enum AccessAction {

    /** 读取健康数据（档案、饮食、运动、指标、咨询历史等）。 */
    READ(true),

    /** 新增记录（代录饮食/运动、写入身体指标等）。 */
    WRITE(true),

    /** 修改既有资料或记录。 */
    UPDATE(true),

    /** 删除记录。 */
    DELETE(true),

    /** 把数据导出/分享给第三方（分享链接）。 */
    EXPORT(true),

    /**
     * 处置亲属关系本身（确认/拒绝/解除）。
     *
     * <p>只属于关系当事人本人：监护人不能用代管身份替被监护人确认或解除
     * 另一段关系，否则"代管"会变成"接管"。</p>
     */
    MANAGE_RELATION(false);

    private final boolean guardianAllowed;

    AccessAction(boolean guardianAllowed) {
        this.guardianAllowed = guardianAllowed;
    }

    /** 已确认的代管关系是否包含该动作。 */
    public boolean isGuardianAllowed() {
        return guardianAllowed;
    }
}
