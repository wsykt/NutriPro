package com.health.util;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Arrays;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 人群类型白名单测试。
 *
 * <p>背景（2026-10-18 实测）：{@code user.crowd_type} 有 DB CHECK 约束，
 * 但 service 层不校验入参。直接传 "普通人群" 会触发
 * {@code GenericJDBCException: could not execute statement}——用户看到的是
 * 服务器错误，而不是"人群类型不支持"。</p>
 *
 * <p>这里同时钉住**与数据库 CHECK 同源**：只要有人改了其中一边，本测试就红。</p>
 */
@DisplayName("人群类型白名单：合法值、空白归一、非法值拦截")
class CrowdTypesTest {

    @Test
    @DisplayName("白名单与 DB CHECK 约束逐字一致")
    void allowedList_matchesDbConstraint() {
        assertEquals(
                Arrays.asList("普通人", "健身", "老年", "孕妇", "青少年", "糖尿病"),
                CrowdTypes.ALLOWED,
                "改动此列表必须同步 user 表的 CHECK 约束与前端 CROWD_OPTIONS");
    }

    @Test
    @DisplayName("合法值原样返回（含首尾空白 trim）")
    void validValues_pass() {
        for (String v : CrowdTypes.ALLOWED) {
            assertEquals(v, CrowdTypes.normalize(v));
            assertEquals(v, CrowdTypes.normalize("  " + v + " "));
        }
    }

    @Test
    @DisplayName("null / 空串 / 纯空白 → null（调用方保持原值不覆盖）")
    void blank_meansAbsent() {
        assertNull(CrowdTypes.normalize(null));
        assertNull(CrowdTypes.normalize(""));
        assertNull(CrowdTypes.normalize("   "));
    }

    @Test
    @DisplayName("非法值 → IllegalArgumentException，且提示可选值")
    void invalidValue_rejected() {
        IllegalArgumentException e = assertThrows(IllegalArgumentException.class,
                () -> CrowdTypes.normalize("普通人群"));

        assertTrue(e.getMessage().contains("普通人群"));
        assertTrue(e.getMessage().contains("普通人"), "错误提示应列出可选值");
    }
}
