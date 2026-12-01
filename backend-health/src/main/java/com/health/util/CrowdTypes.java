package com.health.util;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/**
 * 人群类型（crowd_type）的唯一合法取值表。
 *
 * <p><b>为什么需要这个类</b>：{@code user.crowd_type} 在库里有 CHECK 约束
 * {@code IN ('普通人','健身','老年','孕妇','青少年','糖尿病')}。改造前
 * service 层对入参不做任何校验，直接 {@code setCrowdType(入参)} —— 一旦客户端
 * 传 "普通人群" / "三高人群" / 空串，就会在 flush 时抛
 * {@code GenericJDBCException: could not execute statement}，用户只看到
 * "服务暂时不可用"，排障也看不出是人群类型不合法（实测于 2026-10-18）。</p>
 *
 * <p>这里把「合法值 + 归一 + 校验」收敛到一处：DB 约束、前端 CROWD_OPTIONS、
 * AI 侧 canonical_crowd 三处必须同源，任何一处新增人群都要同步本表。</p>
 */
public final class CrowdTypes {

    /** 与数据库 CHECK 约束逐字、同序一致（顺序只影响报错提示里的枚举顺序） */
    public static final List<String> ALLOWED = Collections.unmodifiableList(
            Arrays.asList("普通人", "健身", "老年", "孕妇", "青少年", "糖尿病"));

    private CrowdTypes() {
    }

    /**
     * 归一 + 校验。
     *
     * @param raw 客户端传入的人群类型
     * @return {@code null} 表示"未提供/空白"（调用方应保持原值不覆盖）；否则为合法值
     * @throws IllegalArgumentException 提供了非空但不在白名单内的值
     */
    public static String normalize(String raw) {
        if (raw == null) {
            return null;
        }
        String value = raw.trim();
        if (value.isEmpty()) {
            // 空串按"未提供"处理：注册时保留默认值，更新资料时不覆盖
            return null;
        }
        if (!ALLOWED.contains(value)) {
            throw new IllegalArgumentException(
                    "人群类型不支持：" + value + "（可选：" + String.join("/", ALLOWED) + "）");
        }
        return value;
    }
}
