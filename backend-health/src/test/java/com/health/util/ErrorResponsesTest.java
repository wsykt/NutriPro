package com.health.util;

import com.health.dto.ApiResponse;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import java.sql.SQLException;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 控制器 catch 分支的错误口径测试。
 *
 * <p>背景（2026-10-18 实测）：注册接口在数据库写入失败时把
 * {@code "could not execute statement; nested exception is
 * org.hibernate.exception.GenericJDBCException: ..."} 原样返回给前端。
 * 这类响应同时暴露了 ORM 框架与异常路径，且 HTTP 400 / body code 500 自相矛盾。</p>
 *
 * <p>不变量：</p>
 * <ol>
 *   <li>业务异常（校验/未找到）：400 + 原文案（用户需要知道原因）；</li>
 *   <li>基础设施异常（ORM/JDBC），即使在 cause 链深处：500 + 固定文案，
 *       **响应里不得出现 SQL / 表名 / 框架类名**；</li>
 *   <li>空 message 不得变成 400 + null。</li>
 * </ol>
 */
@DisplayName("错误响应口径：业务异常保留文案，基础设施异常隐藏细节")
class ErrorResponsesTest {

    private String bodyText(ResponseEntity<ApiResponse<Object>> resp) {
        assertNotNull(resp.getBody());
        return String.valueOf(resp.getBody().getMessage());
    }

    @Test
    @DisplayName("业务异常 → 400 + 原文案（行为与改造前一致）")
    void businessException_keepsMessage() {
        ResponseEntity<ApiResponse<Object>> resp =
                ErrorResponses.of("注册", new RuntimeException("用户名已被占用"));

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertEquals(400, resp.getBody().getCode(), "HTTP 与 body code 必须一致");
        assertEquals("用户名已被占用", bodyText(resp));
    }

    @Test
    @DisplayName("Spring DataAccessException → 500 + 固定文案")
    void dataAccessException_isHidden() {
        ResponseEntity<ApiResponse<Object>> resp = ErrorResponses.of("注册",
                new DataAccessResourceFailureException("SQL [insert into users ...] failed"));

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertEquals(500, resp.getBody().getCode());
        assertFalse(bodyText(resp).contains("SQL"), "不得回显 SQL");
        assertFalse(bodyText(resp).contains("users"), "不得回显表名");
    }

    @Test
    @DisplayName("JDBC 异常藏在 cause 链深处 → 仍判为基础设施异常")
    void nestedSqlException_isDetected() {
        Exception wrapped = new RuntimeException("could not execute statement",
                new RuntimeException("nested",
                        new SQLException("database is locked", "HY000")));

        ResponseEntity<ApiResponse<Object>> resp = ErrorResponses.of("注册", wrapped);

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertFalse(bodyText(resp).contains("database is locked"));
    }

    @Test
    @DisplayName("Hibernate 异常（按类名识别）→ 500")
    void hibernateException_isHidden() {
        Exception hibernate = new org.hibernate.HibernateException(
                "could not execute statement; SQL [insert into users]");

        ResponseEntity<ApiResponse<Object>> resp = ErrorResponses.of("注册", hibernate);

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertFalse(bodyText(resp).contains("insert"));
    }

    @Test
    @DisplayName("空 message → 400 + 通用文案，不能是 null")
    void nullMessage_fallsBack() {
        ResponseEntity<ApiResponse<Object>> resp = ErrorResponses.of("注册", new RuntimeException());

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertNotNull(bodyText(resp));
        assertFalse(bodyText(resp).isEmpty());
        assertNotEquals("null", bodyText(resp));
    }
}
