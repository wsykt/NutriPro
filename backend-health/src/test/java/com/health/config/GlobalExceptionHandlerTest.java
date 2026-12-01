package com.health.config;

import com.health.dto.ApiResponse;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.AccessDeniedException;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 全局异常处理器的「语义不被兜底吞掉」测试。
 *
 * <p>背景（2026-10-18 修复）：{@code @RestControllerAdvice} 里
 * {@code @ExceptionHandler(RuntimeException.class)} 会优先于 Spring Security 的
 * 异常翻译链生效。而 {@link AccessDeniedException} 恰好继承 RuntimeException，
 * 于是所有 {@code @PreAuthorize} 拒绝都被映射成 **HTTP 400**（而不是 403），
 * 前端"403 才提示无权限"的分支永远走不到。</p>
 *
 * <p>同理 {@link org.springframework.dao.DataAccessException} 也会走兜底，
 * 把含 SQL/表名的 {@code e.getMessage()} 原样返回给客户端。</p>
 */
@DisplayName("全局异常处理：403/500 语义与信息泄漏")
class GlobalExceptionHandlerTest {

    private final GlobalExceptionHandler handler = new GlobalExceptionHandler();

    @Test
    @DisplayName("@PreAuthorize 拒绝 → 403（不能被 RuntimeException 兜成 400）")
    void accessDenied_mapsTo403() {
        ResponseEntity<ApiResponse<Object>> resp =
                handler.handleAccessDenied(new AccessDeniedException("Access is denied"));

        assertEquals(HttpStatus.FORBIDDEN, resp.getStatusCode());
        assertNotNull(resp.getBody());
        assertEquals(403, resp.getBody().getCode());
        assertFalse(String.valueOf(resp.getBody().getMessage()).contains("Access is denied"),
                "不应回显框架原始英文消息");
    }

    @Test
    @DisplayName("数据库异常 → 500，且不回显 SQL / 表名")
    void dataAccess_doesNotLeakSql() {
        ResponseEntity<ApiResponse<Object>> resp = handler.handleDataAccess(
                new DataAccessResourceFailureException(
                        "could not execute statement; SQL [select * from users]; nested exception is ..."));

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertNotNull(resp.getBody());
        assertEquals(500, resp.getBody().getCode());
        String msg = String.valueOf(resp.getBody().getMessage());
        assertFalse(msg.contains("select"), "不得回显 SQL 片段");
        assertFalse(msg.contains("users"), "不得回显表名");
    }

    @Test
    @DisplayName("业务 RuntimeException 行为保持不变：400 + 原文案")
    void runtime_keepsBusinessMessage() {
        ResponseEntity<ApiResponse<Object>> resp = handler.handleRuntime(new RuntimeException("食物不存在"));

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertNotNull(resp.getBody());
        assertEquals("食物不存在", resp.getBody().getMessage());
    }

    @Test
    @DisplayName("空指针 → 500 且不伪装成未登录")
    void npe_isServerError() {
        ResponseEntity<ApiResponse<Object>> resp = handler.handleNPE(new NullPointerException("boom"));

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertNotNull(resp.getBody());
        assertEquals(500, resp.getBody().getCode());
    }
}
